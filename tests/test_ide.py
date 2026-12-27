"""Tests for Step 13.2: error-recovering parser, cached incremental IDE queries, and language server."""

import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import ide, outline  # noqa: E402
from manifests import tables  # noqa: E402
from test_build import Workspace  # noqa: E402


def symbols(server: ide.IdeWorkspace, path: str) -> list[dict]:
    """What the text that is being edited declares, as the pages of the documentation have it."""
    reading = server.prog.reading(server.norm(path))
    return outline.symbols(server.prog.language, reading.source, reading.declarations, reading.tokens)


class IdeTests(unittest.TestCase):
    def test_recovering_parser_keeps_valid_declarations_and_statements(self):
        ws = Workspace(self)
        ws.write("Broken.btrc", (
            "public i64 goodFirst(i64 x) {\n"
            "\treturn x + 1;\n"
            "}\n\n"
            "public i64 hasBadStmt(i64 a) {\n"
            "\ti64 ok = a + 2;\n"
            "\ti64 = ;\n"
            "\treturn ok + 3;\n"
            "}\n\n"
            "public i64 goodLast(i64 y) {\n"
            "\treturn y * 2;\n"
            "}\n"
        ))
        server = ide.IdeWorkspace(ws.package, ws.store, ws.language)
        self.addCleanup(server.shutdown)
        diags = server.diagnostics("Broken.btrc")
        self.assertTrue(any(d["code"] == "E0001" and d["line"] == 7 for d in diags), diags)
        syms = [s["name"] for s in symbols(server, "Broken.btrc")]
        self.assertIn("goodFirst", syms)
        self.assertIn("hasBadStmt", syms)
        self.assertIn("goodLast", syms)
        # Hover works on both the valid statements inside the broken function AND the function after it.
        h_in = server.hover("Broken.btrc", 6, 7)
        self.assertIsNotNone(h_in)
        self.assertEqual(h_in["type"], "i64")
        h_after = server.hover("Broken.btrc", 12, 10)
        self.assertIsNotNone(h_after)
        self.assertEqual(h_after["type"], "i64")

    def test_without_the_headers_of_a_target_the_other_files_are_checked(self):
        """What is missing stands where a file imports the binding. This computer's compiler makes no WebAssembly."""
        ws = Workspace(self)
        tables(ws.package, '[[native.bindings]]\nmodule = "Hello.Raw"\nconventions = "posix"\nsdk-header = ["unistd.h"]\n'
                           'symbols = ["getpid"]\n')
        ws.write("System.btrc", "import Hello.Raw;\n\npublic i64 number() { return i64(getpid()); }\nbool wrong() { return 1; }\n")
        ws.write("Own.btrc", "import Hello.System;\n\ni64 next() { return number() + 1; }\nbool wrong() { return next(); }\n")
        with mock.patch.dict(os.environ, SDKROOT="", BTRC_CC=""):
            server = ide.IdeWorkspace(ws.package, ws.store, ws.language, target="web")
            self.addCleanup(server.shutdown)
            [missing, own] = server.diagnostics("System.btrc")
            self.assertEqual((missing["line"], missing["column"], missing["code"]), (1, 8, "E0147"))
            self.assertEqual((own["line"], own["code"]), (4, "E0103"))
            self.assertRegex(missing["message"], "makes no programs for it: .*(?:not WebAssembly|-msimd128).*BTRC_CC=")
            self.assertEqual([(each["line"], each["code"]) for each in server.diagnostics("Own.btrc")], [(4, "E0103")])
            self.assertEqual(server.hover("Own.btrc", 3, 23)["type"], "i64 number()")
            self.assertIn("number", [each["label"] for each in server.completions("Own.btrc", 3, 21)])

    def test_one_error_for_a_broken_line_inside_a_class(self):
        ws = Workspace(self)
        before = ("public class Counter {\n\tprivate i64 count = 0;\n\tpublic i64 next(Counter other) {\n"
                  "\t\ti64 seen = other.count;\n")
        after = ("\t\tif (seen > 1) {\n\t\t\tself.count += seen;\n\t\t}\n\t\treturn self.count;\n\t}\n"
                 "\tpublic i64 last() {\n\t\treturn self.count;\n\t}\n}\n\npublic i64 one() {\n\treturn 1;\n}\n")
        labels = ["Counter", "Counter.next", "Counter.last", "one"]
        server = ide.IdeWorkspace(ws.package, ws.store, ws.language)
        self.addCleanup(server.shutdown)
        for typed, column, message in (
                ("i64 more = seen", 18, "expected ';', found 'if'"), ("self.", 8, "expected a name, found 'if'"),
                ("self.next(", 13, "expected ')', found 'if'"), ("i64 = ;", 9, "expected an expression, found ';'"),
                ("i64 more = ;", 14, "expected an expression, found ';'"),
                ("while (", 10, "expected an expression, found 'if'"), ("] ] seen", 3, "expected a statement, found ']'"),
                ("string text = \"abc;", 17, "a string is in double quotes on one line")):
            server.set_buffer("Broken.btrc", f"{before}\t\t{typed}\n{after}")
            found = [(d["line"], d["column"], d["code"], d["message"]) for d in server.diagnostics("Broken.btrc")]
            self.assertEqual(found, [(5, column, "E0001", message)], typed)
            self.assertEqual([each["name"] for each in symbols(server, "Broken.btrc")], labels, typed)
            self.assertEqual(server.hover("Broken.btrc", 9, 15)["type"], "i64", typed)  # behind the broken line
        # What only lacks a symbol is checked, so its variable is known in the lines behind it.
        server.set_buffer("Broken.btrc", f"{before}\t\ti64 more = seen\n{after}".replace("+= seen", "+= more"))
        self.assertEqual(server.hover("Broken.btrc", 7, 18)["symbol"], "more")
        # What is left out makes no errors elsewhere: here a variable, a result and a parameter.
        for typed, line in (("i64 count = \n\treturn count;", 2), ("return 1 +", 2), ("", 1)):
            server.set_buffer("Left.btrc", f"i64 left(i64 a{'' if typed else ', i64'}) {{\n\t{typed}\n\treturn a;\n}}\n\n"
                                           "i64 other() {\n\treturn left(1);\n}\n")
            self.assertEqual([d["line"] for d in server.diagnostics("Left.btrc")], [line], typed)
        # A member that isn't finished is left out, and those around it stay.
        server.set_buffer("Broken.btrc", f"{before}{after}".replace("\tpublic i64 last", "\tpublic i64\n\tpublic i64 last"))
        self.assertEqual([d["line"] for d in server.diagnostics("Broken.btrc")], [10])
        self.assertEqual([each["name"] for each in symbols(server, "Broken.btrc")], labels)

    def test_contracts_and_a_file_for_another_system(self):
        ws = Workspace(self)
        here = "macos" if sys.platform == "darwin" else "linux"
        ws.write("Elsewhere.btrc", "public i64 far(i64 x) {\n\treturn x + 1;\n}\n")
        with (ws.package / "btrc.toml").open("a") as file:
            file.write('\n[[platform.modules]]\nos = ["windows"]\nmodules = ["Elsewhere.btrc"]\n')
        ws.write("Half.btrc", "public class Half {\n\tpublic i64 n;\n\t@requires(n > 0) public Half(i64 n) {\n"
                              "\t\tself.n = n;\n\t}\n}\n")
        server = ide.IdeWorkspace(ws.package, ws.store, ws.language, here)
        self.addCleanup(server.shutdown)
        self.assertEqual(server.diagnostics("Half.btrc"), [])
        self.assertEqual(server.hover("Half.btrc", 4, 12)["type"], "i64")
        # The build for this system leaves the file out, so only its syntax is checked. One for its own system knows it.
        there = ide.IdeWorkspace(ws.package, ws.store, ws.language, "windows")
        self.addCleanup(there.shutdown)
        self.assertEqual(there.hover("Elsewhere.btrc", 2, 9)["type"], "i64")
        self.assertIsNone(server.hover("Elsewhere.btrc", 2, 9))
        self.assertIsNone(server.definition("Elsewhere.btrc", 2, 9))
        self.assertEqual(server.completions("Elsewhere.btrc", 2, 9), [])
        for each in (server, there):
            self.assertEqual(each.diagnostics("Elsewhere.btrc"), [])
            each.set_buffer("Elsewhere.btrc", "public i64 far(i64 x) {\n\treturn x +\n}\n")
            self.assertEqual([d["line"] for d in each.diagnostics("Elsewhere.btrc")], [2])

    def test_hover_definition_completions_and_symbols_across_modules(self):
        ws = Workspace(self)
        ws.write("Shapes.btrc", (
            "/// A rectangle with width and height.\n"
            "public class Rect {\n"
            "\tpublic i64 width;\n"
            "\tpublic i64 height;\n"
            "\tpublic Rect(i64 w, i64 h) { self.width = w; self.height = h; }\n"
            "\tpublic i64 area() { return self.width * self.height; }\n"
            "}\n\n"
            "/// Doubles a number.\n"
            "public i64 twice(i64 n) { return n + n; }\n"
        ))
        ws.main(
            "Rect r = Rect(3, 4);",
            "i64 a = twice(r.area());",
            "Console.print(a);",
            before="import Hello.Shapes;\n\n",
        )
        server = ide.IdeWorkspace(ws.package, ws.store, ws.language)
        self.addCleanup(server.shutdown)
        self.assertEqual(server.diagnostics("Program.btrc"), [])
        self.assertEqual(server.diagnostics("Shapes.btrc"), [])
        # Symbols include doc comments.
        syms = {s["name"]: s for s in symbols(server, "Shapes.btrc")}
        self.assertIn("Rect", syms)
        self.assertIn("rectangle", syms["Rect"]["doc"])
        self.assertIn("Doubles", syms["twice"]["doc"])
        # Hover on local variable `a` and call `twice`.
        prog_lines = (ws.package / "Program.btrc").read_text().splitlines()
        ln_a = next(i for i, l in enumerate(prog_lines, 1) if "i64 a = twice" in l)
        h_a = server.hover("Program.btrc", ln_a, prog_lines[ln_a - 1].index("a =") + 1)
        self.assertIsNotNone(h_a)
        self.assertEqual(h_a["type"], "i64")
        # Jump to cross-module definition of `twice`.
        col_twice = prog_lines[ln_a - 1].index("twice") + 1
        d_twice = server.definition("Program.btrc", ln_a, col_twice)
        self.assertIsNotNone(d_twice)
        self.assertEqual(d_twice["path"], "Shapes.btrc")
        self.assertEqual(d_twice["line"], 10)
        # Dot completions on `r.` via in-memory overlay (disk file stays untouched).
        overlay = (ws.package / "Program.btrc").read_text().replace("Console.print(a);", "r.\n\tConsole.print(a);")
        server.set_buffer("Program.btrc", overlay)
        ov_lines = overlay.splitlines()
        ln_dot = next(i for i, l in enumerate(ov_lines, 1) if l.strip() == "r.")
        comps = {c["label"]: c for c in server.completions("Program.btrc", ln_dot, ov_lines[ln_dot - 1].index("r.") + 3)}
        self.assertIn("width", comps)
        self.assertIn("height", comps)
        self.assertIn("area", comps)
        # Closing overlay restores clean diagnostics from disk.
        server.set_buffer("Program.btrc")
        self.assertEqual(server.diagnostics("Program.btrc"), [])

    def test_stdio_server(self):
        ws = Workspace(self)
        server = ide.IdeWorkspace(ws.package, ws.store, ws.language)
        self.addCleanup(server.shutdown)
        reqs = [
            {"id": 1, "query": "diagnostics", "params": {"path": "Program.btrc"}},
            {"id": 2, "query": "uses", "params": {"path": "Program.btrc", "line": 1, "column": 1}},
            {"id": 3, "query": "shutdown"},
        ]
        out = io.StringIO()
        rc = ide.serve(server, io.StringIO("\n".join(json.dumps(r) for r in reqs) + "\n"), out)
        self.assertEqual(rc, 0)
        resps = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
        self.assertEqual([r["id"] for r in resps], [1, 2, 3])
        self.assertEqual(resps[0]["result"], [])
        self.assertEqual(resps[1]["result"], [])

    def test_dropped_questions_leave_nothing_wrong(self):
        """Edits, files that come and go, and questions that end at any step because another one is there. In the end
        the errors are those that a new server finds."""
        import random
        from btrc.editing import Dropped
        used = "i64 two() {\n\treturn made(1) + 1;\n}\n"
        texts = {"Made": ["import Hello.Geometry;\n\npublic i64 made(i64 a) {\n\treturn a;\n}\n", "public i64 made(i64 a) {\n\treturn a +;\n}\n",
                          "public string made(i64 a) {\n\treturn a;\n}\n", None],
                 "Used": ["import Hello.Made;\n\n" + used, used, "import Hello.Gone;\n\n" + used.replace("1)", "a)"), None]}
        for seed in range(12):
            chosen, ws, chance, asked = random.Random(seed), Workspace(self), 0.0, []
            server = ide.IdeWorkspace(ws.package, ws.store, ws.language)
            self.addCleanup(server.shutdown)
            server.prog.engine.stops = lambda: chosen.random() < chance
            for _ in range(40):
                name = chosen.choice([*texts])
                path, text = f"{name}.btrc", chosen.choice(texts[name])
                question = chosen.choice([
                    lambda: server.set_buffer(path, text or ""), lambda: server.set_buffer(path, None),
                    lambda: server.diagnostics(path, whole=False), lambda: server.diagnostics(path),
                    lambda: server.hover("Program.btrc", 6, 5), lambda: server.hover("Made.btrc", 4, 3),
                    lambda: server.rename("Made.btrc", 3, 12, "kept"), lambda: server.rename("Made.btrc", 1, 12, "two"),
                    lambda: server.rest(path, save=True), None])
                if question is None:
                    (ws.package / path).unlink(missing_ok=True)
                    if text:
                        ws.write(path, text)
                    question = lambda: server.overlays.get(server.norm(path)) or server.set_buffer(path, None)
                asked.append((path, text))
                chance = chosen.choice([0, 0.01, 0.1])
                try:
                    question()
                except Dropped:
                    pass
            chance = 0.0
            fresh = ide.IdeWorkspace(ws.package, ws.store, ws.language)
            self.addCleanup(fresh.shutdown)
            for path, text in server.overlays.items():
                fresh.set_buffer(path, text)
            for name in (*texts, "Program"):
                self.assertEqual(server.diagnostics(f"{name}.btrc"), fresh.diagnostics(f"{name}.btrc"), (seed, asked))

    def test_a_new_name_hides_nothing(self):
        """The program has no error with these names. But a use of the name, old or new, would mean something else."""
        ws = Workspace(self)
        text = ("public i64 level() {\n\treturn 3;\n}\n\n"
                "public class Bell {\n\tpublic static i64 made = 0;\n}\n\n"
                "public class Big extends Bell {\n\tpublic static i64 own = 7;\n\n"
                "\tpublic i64 sum() {\n\t\treturn Big.made + Big.own;\n\t}\n\n"
                "\tpublic i64 call(Function<i64()> given) {\n\t\tFunction<i64()> mine = () => 5;\n"
                "\t\tif (given() > 0) {\n\t\t\ti64 near = 1;\n\t\t\treturn near + level();\n\t\t}\n\t\treturn mine();\n\t}\n}\n")
        ws.write("Bells.btrc", text)
        ws.write("Shop.btrc", "import Hello.Bells;\n\npublic i64 shop() {\n\treturn Big.made + Big().sum();\n}\n")
        server = ide.IdeWorkspace(ws.package, ws.store, ws.language)
        self.addCleanup(server.shutdown)

        def renamed(before: str, name: str) -> str:
            offset = text.index(before) + len(before)
            word = before.rpartition(" ")[2]
            return server.rename("Bells.btrc", text[:offset].count("\n") + 1, offset - len(word) - text.rfind("\n", 0, offset),
                                 name).get("why", "")

        for name in ("Bells.btrc", "Shop.btrc"):
            self.assertEqual(server.diagnostics(name), [])
        for before, name, why in (
                # The static field of a base class, from the class that hides it and from the one that it's in.
                ("i64 own", "made", "Bells.btrc:13: 'made' would mean Hello.Bells.Big.made and not Hello.Bells.Bell.made"),
                ("i64 made", "own", "Bells.btrc:13: 'own' would mean Hello.Bells.Big.own and not Hello.Bells.Bell.own"),
                # A variable, and a parameter.
                ("> mine", "level", "Bells.btrc:20: 'level' would mean the 'level' of line 17 and not Hello.Bells.level"),
                ("> given", "level", "Bells.btrc:20: 'level' would mean the 'level' of line 16 and not Hello.Bells.level"),
                ("i64 level", "mine", "Bells.btrc:20: 'mine' would mean the 'mine' of line 17 and not Hello.Bells.mine"),
                ("i64 level", "given", "Bells.btrc:20: 'given' would mean the 'given' of line 16 and not Hello.Bells.given"),
                # These hide nothing.
                ("i64 made", "level", ""), ("i64 call", "ask", ""), ("i64 near", "mine", ""), ("> mine", "own", "")):
            found = renamed(before, name)
            self.assertTrue(found.startswith(why) if why else not found, (before, name, found))

    def test_a_new_name_checks_only_what_it_can_change(self):
        """What is private to a type is looked for in no other file, and of a file only the declarations with the name are
        checked, once with each name. Nothing that somebody asks for later has to be found out again."""
        ws = Workspace(self)
        hall = ("public class Hall {\n\tprivate i64 count = 0;\n\n\tprivate i64 left() {\n\t\treturn 9 - self.count;\n\t}\n\n"
                "\tpublic i64 loud(i64 times) {\n\t\ti64 most = times * 2;\n\t\treturn most + self.left();\n\t}\n\n"
                + "".join(f"\tpublic i64 row{n}() {{\n\t\treturn {n};\n\t}}\n\n" for n in range(20)) + "}\n")
        ws.write("Hall.btrc", hall)
        ws.write("Shop.btrc", "import Hello.Hall;\n\npublic i64 shop() {\n\treturn Hall().loud(times = 3);\n}\n\n"
                              "public i64 door() {\n\ti64 count = Hall().row1();\n\ti64 left = Hall().loud(4);\n\treturn count + left;\n}\n")
        ws.write("Other.btrc", "import Hello.Hall;\n\npublic i64 count(i64 most, i64 left) {\n\ti64 times = most;\n\treturn times + left;\n}\n")
        server = ide.IdeWorkspace(ws.package, ws.store, ws.language)
        self.addCleanup(server.shutdown)
        names = "Hall.btrc", "Shop.btrc", "Other.btrc"
        for name in names:
            self.assertEqual(server.diagnostics(name), [])
        facts, checked = server.decl_facts, set()

        def noted(path: str, declared: dict) -> dict:
            checked.add((Path(path).stem, (declared["label"].partition(".")[2] or declared["label"]).replace("fresh", word)))
            return facts(path, declared)

        for before, files, bodies in (
                ("i64 left", 1, {"Hall.left", "Hall.loud"}), ("i64 count", 1, {"Hall.Hall", "Hall.left"}),
                ("i64 most", 1, {"Hall.loud"}), ("i64 times", 1, {"Hall.loud", "Shop.shop"}),
                ("i64 loud", 2, {"Hall.loud", "Shop.shop", "Shop.door"}), ("i64 row1", 2, {"Hall.row1", "Shop.door"})):
            offset, word = hall.index(before) + len(before), before[4:]
            checked.clear()
            server.prog.engine.begin()
            with mock.patch.object(server, "decl_facts", noted):
                found = server.rename("Hall.btrc", hall[:offset].count("\n") + 1, offset - hall.rfind("\n", 0, offset) - 1, "fresh")
            if word == "times":
                self.assertEqual(found, {"why": "Shop.btrc:4: 'Hall.loud' has no parameter 'times'"})
            else:
                self.assertEqual(len({each["path"] for each in found["places"]}), files, (before, found))
            self.assertEqual({".".join(each) for each in checked}, bodies, before)
            server.prog.engine.begin()
            for name in names:
                self.assertEqual(server.diagnostics(name), [])
            self.assertEqual(server.prog.engine.ran, set(), before)

    def test_a_new_name_where_a_type_inherits_from_two(self):
        """`Both` gets from `Plain` what it needs for `Drawn`, and a file for that has neither the old nor the new name."""
        ws = Workspace(self)
        ws.write("Drawn.btrc", "public interface Drawn {\n\ti64 draw();\n}\n")
        ws.write("Plain.btrc", "public class Plain {\n\tpublic i64 draw() {\n\t\treturn 1;\n\t}\n}\n")
        ws.write("Both.btrc", "import Hello.Drawn;\nimport Hello.Plain;\n\npublic class Both extends Plain implements Drawn {}\n")
        server = ide.IdeWorkspace(ws.package, ws.store, ws.language)
        self.addCleanup(server.shutdown)
        self.assertEqual(server.diagnostics("Both.btrc"), [])
        for place in (("Drawn.btrc", 2, 6), ("Plain.btrc", 2, 13)):
            found = server.rename(*place, "paint")
            self.assertEqual([(each["path"], each["line"]) for each in found.get("places", ())], [("Drawn.btrc", 2), ("Plain.btrc", 2)], found)

    def test_two_types_with_one_name(self):
        """The second one is the only error, whatever the two are. Nothing else about them is known."""
        ws = Workspace(self)
        pair = "public class Pair<T> {\n\tpublic T left;\n\n\tpublic Pair(T left) {\n\t\tself.left = left;\n\t}\n}\n"
        server = ide.IdeWorkspace(ws.package, ws.store, ws.language)
        self.addCleanup(server.shutdown)
        for first, second in ((pair, "public class Pair {}\n"), (pair, "public interface Pair {\n\ti64 left();\n}\n"),
                              (pair, "public enum Pair {\n\tSoft\n}\n")):
            for one, other in ((first, second), (second, first)):
                server.set_buffer("Kit.btrc", f"{one}\n{other}")
                self.assertEqual([(each["line"], each["code"], each["message"]) for each in server.diagnostics("Kit.btrc")],
                                 [(one.count("\n") + 2, "E0111", "'Pair' is already declared in Hello.Kit")])

    def test_two_files_go_back_to_the_disk(self):
        """A question about the one may see the other's new text first, and has to leave it for that file's own errors."""
        ws = Workspace(self)
        made = "import Hello.Used;\n\npublic class Bell {\n\tpublic static i64 one = 1;\n\tpublic static i64 two = 2;\n}\n\npublic i64 ring() {\n\treturn Bell.one;\n}\n"
        used = "import Hello.Made;\n\npublic i64 use() {\n\treturn Bell.one;\n}\n"
        ws.write("Made.btrc", made)
        ws.write("Used.btrc", used)
        server = ide.IdeWorkspace(ws.package, ws.store, ws.language)
        self.addCleanup(server.shutdown)
        for word in (None, "two", None):
            server.set_buffer("Used.btrc", word and used.replace(".one", f".{word}"))
            server.set_buffer("Made.btrc", word and made.replace(".one", f".{word}"))
            self.assertEqual(server.hover("Made.btrc", 9, 15)["symbol"], word or "one")
            self.assertEqual(server.diagnostics("Used.btrc"), [])
        server.set_buffer("Made.btrc", made.replace("two", "three"))
        self.assertEqual(server.diagnostics("Used.btrc"), [])

    def test_uses_and_another_name(self):
        """A name is found where the program means the same by it, and gets another one only if the program stays as it is."""
        ws = Workspace(self)
        texts = {
            "Animal": ("/// Can make a sound.\npublic interface Loud {\n\ti64 sound(i64 times);\n}\n\n"
                       "/// A sound is a number here.\npublic class Dog implements Loud {\n\tpublic i64 weight = 1;\n\n"
                       "\tpublic Dog(i64 weight) {\n\t\tself.weight = weight;\n\t}\n\n"
                       "\tpublic i64 sound(i64 times) {\n\t\treturn times * self.weight;\n\t}\n}\n"),
            "Radio": ("public class Radio {\n\tpublic i64 sound(i64 times) {\n\t\treturn times;\n\t}\n\n"
                      "\tpublic static i64 bark = 5;\n}\n\npublic i64 hum() {\n\treturn 1;\n}\n"),
            "Yard": ("import Hello.Animal;\nimport Hello.Radio;\n\npublic i64 noise(Loud one) {\n\treturn one.sound(2);\n}\n\n"
                     "public i64 yard() {\n\tDog dog = Dog(3); // makes a sound\n\tRadio radio = Radio();\n"
                     "\treturn dog.sound(1) + radio.sound(1) + noise(dog);\n}\n\n"
                     "i64 heavy() {\n\ti64 times = 2;\n\treturn Dog(weight = 4).sound(times) + hum();\n}\n"),
        }
        for name, text in texts.items():
            ws.write(f"{name}.btrc", text)
        server = ide.IdeWorkspace(ws.package, ws.store, ws.language)
        self.addCleanup(server.shutdown)

        def at(name: str, before: str, word: str) -> tuple[str, int, int]:
            offset = texts[name].index(before) + before.index(word)
            return f"{name}.btrc", texts[name][:offset].count("\n") + 1, offset - texts[name].rfind("\n", 0, offset)

        def lines(found: list[dict]) -> list[tuple]:
            return [(each["path"], each["line"]) for each in found]

        def renamed(place: tuple, name: str) -> dict[str, str]:
            made, changed = server.rename(*place, name), dict(texts)
            self.assertNotIn("why", made)
            for each in reversed(made["places"]):
                file = each["path"].removesuffix(".btrc")
                rows = changed[file].split("\n")
                row, column = rows[each["line"] - 1], each["column"] - 1
                self.assertEqual(row[column:column + len(made["old"])], made["old"])
                rows[each["line"] - 1] = row[:column] + name + row[column + len(made["old"]):]
                changed[file] = "\n".join(rows)
            return changed

        for name in texts:
            self.assertEqual(server.diagnostics(f"{name}.btrc"), [])
        # The member of an interface with the one that implements it, from each of its places. The radio has its own.
        sound = [("Animal.btrc", 3), ("Animal.btrc", 14), ("Yard.btrc", 5), ("Yard.btrc", 11), ("Yard.btrc", 16)]
        for place in (at("Animal", "sound(i64 times);", "sound"), at("Animal", "public i64 sound", "sound"),
                      at("Yard", "one.sound", "sound"), at("Yard", "dog.sound", "sound")):
            self.assertEqual(lines(server.uses(*place)), sound, place)
        self.assertEqual([each["line"] for each in server.uses(*at("Yard", "dog.sound", "sound")) if each["declares"]], [3, 14])
        self.assertEqual(lines(server.uses(*at("Yard", "radio.sound", "sound"))), [("Radio.btrc", 2), ("Yard.btrc", 11)])
        # A type with its constructor, a field, and a parameter with the field's name.
        self.assertEqual(lines(server.uses(*at("Yard", "= Dog(3)", "Dog"))),
                         [("Animal.btrc", 7), ("Animal.btrc", 10), ("Yard.btrc", 9), ("Yard.btrc", 9), ("Yard.btrc", 16)])
        self.assertEqual(lines(server.uses(*at("Animal", "self.weight =", "weight"))), [("Animal.btrc", each) for each in (8, 11, 15)])
        self.assertEqual(lines(server.uses(*at("Animal", "= weight;", "weight"))), [("Animal.btrc", each) for each in (10, 11)])
        self.assertEqual(server.uses(*at("Yard", "makes a", "makes")), [])

        self.assertEqual(renamed(at("Yard", "dog.sound", "sound"), "bark"), {
            "Animal": texts["Animal"].replace("i64 sound", "i64 bark"), "Radio": texts["Radio"],
            "Yard": texts["Yard"].replace("one.sound", "one.bark").replace("dog.sound", "dog.bark").replace(
                "4).sound", "4).bark")})
        self.assertEqual(renamed(at("Animal", "class Dog", "Dog"), "Wolf")["Yard"], texts["Yard"].replace("Dog", "Wolf"))
        self.assertEqual({key: each for key, each in server.rename(*at("Yard", "radio.sound", "radio")).items()
                          if key in ("old", "line", "column")}, {"old": "radio", "line": 11, "column": 24})
        self.assertEqual(renamed(at("Yard", "noise(dog)", "dog"), "aLongerName")["Yard"].count("aLongerName"), 3)
        # What stands in the way: an error, another meaning, a word of the language, no name, a file of somebody else.
        for place, name, why in (
                (at("Yard", "Dog dog", "dog"), "radio", "Yard.btrc:10:"), (at("Yard", "noise(dog)", "noise"), "yard", "yard"),
                (at("Animal", "public i64 sound", "sound"), "weight", "Animal.btrc:14: 'Dog.weight' is already declared in Hello.Animal"),
                (at("Radio", "i64 sound", "sound"), "bark", "Radio.btrc:2: 'Radio.bark' is already declared"),
                (at("Animal", "class Dog", "Dog"), "Radio", "Yard.btrc:9: expected Hello.Radio.Radio"),
                (at("Yard", "i64 yard", "yard"), "hum", "Yard.btrc:16: 'hum' would mean Hello.Yard.hum and not Hello.Radio.hum"),
                (at("Animal", "Dog(i64 weight)", "weight"), "kilos", "Yard.btrc:16: 'Dog.Dog' has no parameter 'weight'"),
                (at("Yard", "Dog dog", "dog"), "class", "can't be a name"), (at("Yard", "Dog dog", "dog"), "a b", "can't be a name"),
                (at("Yard", "makes a", "makes"), "x", "no name")):
            self.assertIn(why, server.rename(*place, name).get("why", ""), (place, name))
        # If the search ever misses a use, nothing is renamed: the error in the new text says where that use is.
        for place, line in ((at("Animal", "class Dog", "Dog"), 16), (at("Yard", "dog.sound", "sound"), 16),
                            (at("Yard", "noise(dog)", "dog"), 11)):
            found, open = server.places(*server.meant(*place))
            with mock.patch.object(server, "places", return_value=(found[:-1], open)):
                self.assertIn(f"Yard.btrc:{line}: ", server.rename(*place, "fresh")["why"])
        self.assertEqual({name: server.diagnostics(f"{name}.btrc") for name in texts}, dict.fromkeys(texts, []))
        self.assertEqual(server.overlays, {})  # the texts are what they were
        # What each name in some lines is, without the words of the language.
        self.assertEqual(server.kinds("Animal.btrc", 10, 11), [
            (10, 9, 3, "Function"), (10, 17, 6, "Argument"), (11, 8, 6, "Field"), (11, 17, 6, "Argument")])

    def test_the_next_start_begins_with_what_was_saved(self):
        """Also after an edit, and with a file whose text was never on the disk as it was when that was saved."""
        ws = Workspace(self)
        text = "class Held {\n\ti64 kept = 1;\n\n\ti64 next { get => self.kept + 1; }\n}\n"
        ws.write("Held.btrc", text)
        for edited, checked in ((True, True), (False, False)):
            server = ide.IdeWorkspace(ws.package, ws.store, ws.language)
            self.addCleanup(server.shutdown)
            for each in (text.replace("+ 1", "+ 2"), None) if edited else ():
                server.set_buffer("Held.btrc", each)
                self.assertEqual(server.diagnostics("Held.btrc"), [])
                server.rest("Program.btrc", save=True)  # nothing imports Held, so the saved graph has less of it
            for name in ("Held.btrc", "Program.btrc"):
                self.assertEqual(server.diagnostics(name), [])
            self.assertEqual(any(node[0] == "check" for node in server.prog.engine.ran), checked)
            server.prog.keep()

    def test_a_text_read_after_another_is_what_it_is_alone(self):
        """Only what changed is read again. The type has what a member alone can lack: a parameter, fields that the
        constructor is made of, and two members with one name."""
        import random
        from btrc import jobs, reading
        loaded = jobs.language({"language": str(ROOT / "spec" / "language"), "identity": "reading"})
        text = ("import Library.Core.Math;\n\nclass Box<T> {\n\tT value;\n\tprivate i64 count = 0;\n\n"
                "\ti64 add(i64 one) {\n\t\tself.count += one;\n\t\treturn self.count;\n\t}\n\n"
                "\ti64 add(i64 one, i64 two) {\n\t\treturn self.add(one) + two;\n\t}\n\n"
                "\tT held { get => self.value; }\n}\n\nvoid main() {\n\ti64 a = 1;\n\tif (a > 0) {\n\t\ta = 2;\n\t}\n}\n")
        pieces = ["x", " ", "\n", ";", "{", "}", "(", "\"", "// ", "i64 z = 3;", "i64 count = 1;\n", "void f() {}\n"]
        chosen, new, last = random.Random(7), text, None
        for step in range(150):
            last = reading.Reading(loaded, new, last)
            alone = reading.Reading(loaded, new)
            self.assertEqual((last.parsed, last.declarations), (alone.parsed, alone.declarations), new)
            at = chosen.randrange(len(new))
            new = text if step % 5 == 4 else new[:at] + chosen.choice(pieces) + new[at + chosen.randrange(3):]

    def test_recovering_parser_works_on_non_btrc_mini_language(self):
        import tempfile
        from btrc import jobs, reading
        with tempfile.TemporaryDirectory(prefix="btrc-mini-ide-") as d:
            mini = Path(d)
            (mini / "mini.btrd").write_text(
                '@root(Decl)\nlanguage mini;\nnode Decl;\nnode Stmt;\n'
                '@is(num) @range(-2147483648, 2147483647) type num;\n'
                '@irreducible("def name begin body ... finish")\n'
                'Decl fn(@declares Function<num> name, @body Stmt body);\n'
                '@irreducible("give value ~") @terminates\nStmt give(@result num value);\n'
                '@irreducible("n")\nnum lit(Number<num> n);\n'
            )
            (mini / "c.btrd").write_text(
                '@flags("-std=c11")\n@reserved("return")\n@separator("_")\n'
                '@probe("int main(void){return 0;}")\n'
                '@file("{definitions:\\n}", extension = "c")\n@header("#include <{name}>")\n'
                '@escape("[ -~]", "\\\\{octal}")\ntarget c;\n'
                '@emit("int") type num;\n'
                '@emit("int {name}(void) {{\\n\\t{body:\\n}\\n}}") irreducible fn;\n'
                '@emit("return {value};") irreducible give;\n@emit("{n}") irreducible lit;\n'
            )
            loaded = jobs.language({"language": str(mini), "identity": "mini-rec"})
            src = "def alpha begin give 1 ~ bad stuff ~ give 2 ~ finish\ndef beta begin give 3 ~ finish\n"
            parsed = reading.Reading(loaded, src).parsed
            self.assertEqual([d["label"] for d in parsed["declarations"]], ["alpha", "beta"])
            self.assertEqual(len(parsed["diagnostics"]), 1)
            self.assertEqual(parsed["diagnostics"][0][2], "E0001")

    def test_what_is_right_in_a_file_with_many_mistakes(self):
        ws = Workspace(self)
        server = ide.IdeWorkspace(ws.package, ws.store, ws.language)
        self.addCleanup(server.shutdown)
        # Only so many places of one declaration are repaired. The next one that starts with a word of the language is read.
        server.set_buffer("Two.btrc", "i64 one() {\n" + "\ti64 x = ;\n" * 40 + "}\n\nclass Later {\n\tpublic i64 n = 1;\n}\n")
        self.assertIn("Later", [each["name"] for each in symbols(server, "Two.btrc")])
        self.assertEqual({each["message"] for each in server.diagnostics("Two.btrc")}, {"expected an expression, found ';'"})
        # Two mistakes on a line are one error, and the declaration stays.
        server.set_buffer("Two.btrc", "i64 one() {\n\ti64 x = (1 + ; i64 y = [3 ;\n\treturn 1;\n}\n")
        self.assertEqual([each["name"] for each in symbols(server, "Two.btrc")], ["one"])
        self.assertEqual([(each["line"], each["column"]) for each in server.diagnostics("Two.btrc")], [(2, 15)])
        # Each wrong statement has its error, but not one that only uses what a wrong one declares. The first comes at once.
        server.set_buffer("Two.btrc", "i64 one(i64 a) {\n\ti64 x = one(\"a\");\n\tstring s = 5;\n\tif (x > 1) {\n\t\tnone();\n\t}\n"
                                      "\treturn other;\n}\n")
        found = [[(each["line"], each["whole"]) for each in server.diagnostics("Two.btrc", whole)] for whole in (False, True)]
        self.assertEqual(found, [[(2, False)], [(2, False), (3, True), (7, True)]])
        # Without a module that it imports, nothing in a file is checked, so there is nothing to show at a place.
        server.set_buffer("Two.btrc", "import Nowhere;\n\ni64 one(i64 x) { return x; }\n")
        self.assertEqual([each["code"] for each in server.diagnostics("Two.btrc")], ["E0112"])
        self.assertIsNone(server.hover("Two.btrc", 3, 25))
        self.assertEqual(ide.dispatch(server, {"id": 7, "query": "nothing"}), ({"id": 7, "error": "unknown query 'nothing'"}, False))

    def test_edit_invalidation_and_shifted_fact_cache(self):
        ws = Workspace(self)
        source = (
            "public i64 first(i64 x) { return x + 1; }\n"
            "public i64 second(i64 y) { return y + 2; }\n"
        )
        ws.write("Two.btrc", source)
        server = ide.IdeWorkspace(ws.package, ws.store, ws.language)
        self.addCleanup(server.shutdown)
        # Clean diagnostics, then open a broken overlay: Engine.done must invalidate.
        self.assertEqual(server.diagnostics("Two.btrc"), [])
        server.set_buffer("Two.btrc", "public i64 first(i64 x) { i64 = ; return x; }\n")
        broken_diags = server.diagnostics("Two.btrc")
        self.assertTrue(any(d["code"] == "E0001" for d in broken_diags), broken_diags)
        # Restore valid buffer and hover `x` on line 1.
        server.set_buffer("Two.btrc", source)
        self.assertEqual(server.diagnostics("Two.btrc"), [])
        h1 = server.hover("Two.btrc", 1, 34)
        self.assertEqual(h1["type"], "i64")
        self.assertEqual(h1["symbol"], "x")
        self.assertEqual(h1["range"], [1, 34, 1, 35])
        cached = server.facts_cache.copy()
        shifted = "\n" * 5 + source
        server.set_buffer("Two.btrc", shifted)
        h6 = server.hover("Two.btrc", 6, 34)
        self.assertEqual(h6["symbol"], "x")
        self.assertEqual(h6["range"], [6, 34, 6, 35])
        self.assertEqual(server.facts_cache, cached)
        # Editing second leaves the facts of first in the cache.
        server.set_buffer("Two.btrc", shifted.replace("y + 2", "y + 99"))
        self.assertEqual(server.hover("Two.btrc", 6, 34)["type"], "i64")
        self.assertEqual(server.facts_cache, cached)
        # Edit `first` return type from i64 to bool: hover must reflect the new type.
        server.set_buffer("Two.btrc", "public bool first(bool x) { return x; }\n")
        h_bool = server.hover("Two.btrc", 1, 36)
        self.assertEqual(h_bool["type"], "bool")

    def test_enclosing_decl_handles_default_constructor_and_fields_after_methods(self):
        ws = Workspace(self)
        ws.write("Box.btrc", (
            "public class Box {\n"
            "\tpublic i64 x = 1;\n"
            "\tpublic i64 get() {\n"
            "\t\ti64 v = self.x + 2;\n"
            "\t\treturn v;\n"
            "\t}\n"
            "\tpublic i64 y = 3;\n"
            "}\n"
        ))
        server = ide.IdeWorkspace(ws.package, ws.store, ws.language)
        self.addCleanup(server.shutdown)
        self.assertEqual(server.hover("Box.btrc", 2, 13)["type"], "i64")
        self.assertEqual(server.hover("Box.btrc", 4, 7)["type"], "i64")
        self.assertEqual(server.hover("Box.btrc", 7, 13)["type"], "i64")

    def test_utf8_and_malformed_json(self):
        ws = Workspace(self)
        server = ide.IdeWorkspace(ws.package, ws.store, ws.language)
        self.addCleanup(server.shutdown)
        req1 = json.dumps({"id": 1, "query": "text", "params": {
            "path": "Geometry.btrc", "text": "/// café\npublic i32 square(i32 x) { return x * x; }\n",
        }}, ensure_ascii=False)
        req2 = json.dumps({"id": 2, "query": "shutdown"})
        out = io.StringIO()
        self.assertEqual(ide.serve(server, io.StringIO(f"{req1}\n{req2}\n"), out), 0)
        self.assertIn('"id":1', out.getvalue())
        self.assertIn('"id":2', out.getvalue())
        # Malformed JSON and non-object JSON return an error response instead of crashing.
        bad_out = io.StringIO()
        self.assertEqual(ide.serve(server, io.StringIO("{not json\nnull\n[]\n123\n"), bad_out), 0)
        lines = [json.loads(ln) for ln in bad_out.getvalue().splitlines() if ln.strip()]
        self.assertEqual(len(lines), 4)
        for resp in lines:
            self.assertIn("invalid request", resp["error"])

    def test_interleaved_multi_file_invalidation_and_field_definition_disambiguation(self):
        ws = Workspace(self)
        ws.write("A.btrc", "public i64 fa() { return 1; }\n")
        ws.write("B.btrc", "public i64 fb() { return 2; }\n")
        ws.write("Two.btrc", (
            "public i64 first(i64 x) { return x + 1; }\n"
            "public i64 second(i64 y) { return y + 2; }\n"
        ))
        ws.write("Fields.btrc", (
            "public i64 x() { return 0; }\n"
            "public class A { public i64 x() { return 1; } }\n"
            "public class B { public i64 x = 2; }\n"
            "public i64 readB(B b) { return b.x; }\n"
        ))
        server = ide.IdeWorkspace(ws.package, ws.store, ws.language)
        self.addCleanup(server.shutdown)
        # Prime A, B, Two.first, Two.second.
        self.assertEqual(server.diagnostics("A.btrc"), [])
        self.assertEqual(server.diagnostics("B.btrc"), [])
        self.assertEqual(server.hover("Two.btrc", 1, 34)["type"], "i64")
        self.assertEqual(server.hover("Two.btrc", 2, 35)["type"], "i64")
        # Interleaved edit B -> query A -> edit A -> query B MUST see B's edit.
        server.set_buffer("B.btrc", "public i64 fb() { return true; }\n")
        self.assertEqual(server.diagnostics("A.btrc"), [])
        server.set_buffer("A.btrc", "public i64 fa() { return 9; }\n")
        b_diags = server.diagnostics("B.btrc")
        self.assertTrue(any(d["code"] == "E0103" for d in b_diags), b_diags)
        # Edit Two.second -> hover only Two.first -> edit A -> hover Two.second MUST see bool.
        server.set_buffer("Two.btrc", (
            "public i64 first(i64 x) { return x + 1; }\n"
            "public bool second(bool y) { return y; }\n"
        ))
        self.assertEqual(server.hover("Two.btrc", 1, 34)["type"], "i64")
        server.set_buffer("A.btrc", "public i64 fa() { return 10; }\n")
        self.assertEqual(server.hover("Two.btrc", 2, 37)["type"], "bool")
        # Field `b.x` jumps to class B (line 3), not top-level `x()` (line 1) or `A.x()` (line 2).
        df = server.definition("Fields.btrc", 4, 34)
        self.assertIsNotNone(df)
        self.assertEqual(df["line"], 3)
        self.assertEqual(df["symbol"], "x")
        # Hover on first character of multi-char field `r.width` selects `width`, not `.`.
        server.set_buffer("FieldHover.btrc", (
            "public class Rect { public i64 width = 5; }\n"
            "public i64 w(Rect r) { return r.width; }\n"
        ))
        fh = server.hover("FieldHover.btrc", 2, 33)
        self.assertIsNotNone(fh)
        self.assertEqual(fh["symbol"], "width")
        self.assertEqual(fh["detail"], "i64 Rect.width")


if __name__ == "__main__":
    unittest.main()
