"""What live reload can patch in a running program, and what it can't.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_live_reload
"""

import os
import unittest
from pathlib import Path
from unittest import mock

import native_sdks
from test_build import Workspace
from tool_commands import LiveRun
from btrc.live import Edits

# A window that is open until an edit closes it. Its width can't change once it is made, and a proof can rest on that.
WINDOW = """
const i64 WIDE = 2 * 4;
public class Window {
	private i64 size;
	public Vector<i32> list = [1, 2, 3, 4];
	public Window(i64 size) { self.size = size; }
	@inline @realtime public i64 width { get => self.size; }
	public bool wide() { return self.size > WIDE; }
}
public bool open(Window window) { return true; }
public i64 plain() { return 1; }
public i64 seven() { return 7; }
"""
# Each kind of function that a patch replaces. All of them give the same number, `step` counts in what the program has once, and
# `isChild` asks for the type of an object that was made before the patch.
KINDS = """
public interface ISized { i64 size(); }
public struct Pair {
	public i64 one = 1;
	public i64 number() { return NUMBER; }
	@mut public i64 grown() { self.one = NUMBER; return self.one; }
}
public class Base implements ISized {
	public static i64 count = 0;
	public static Vector<i64> seen = [];
	public i64 size() { return NUMBER; }
	public i64 replaced() { return 0; }
	private i64 hidden() { return NUMBER; }
	public i64 shown() { return self.hidden(); }
	public i64 height { get { return NUMBER; } }
	public static i64 fixed() { return NUMBER; }
}
public class Child extends Base { public override i64 replaced() { return NUMBER; } }
public class Box<T> { public i64 number() { return NUMBER; } }
public i64 step() { Base.count += 1; Base.seen.push(NUMBER); return Base.count * 10 + Base.seen.length; }
public bool isChild(Base base) { i64 now = NUMBER; return now > 0 && (base as Child?) != null; }
public i64 version() { return NUMBER; }
"""
# A class that extends one of the program's, has a static field, and has a list for a type that the program has none for.
SQUARE = """import Gallery.Shape;

public class Square extends Shape {
	public static i64 count = 0;
	private const Vector<u16> sides = [];
	public Square(i64 side) { Square.count += 1; self.sides.push(u16(side)); }
	public override i64 size() { return i64(self.sides[0]); }
}
"""
COUNTED = "public class Box { public i64 n = 0; }\npublic i64 version() { Box box = Box(); return box.n + %d; }\n"


class LiveReload(unittest.TestCase):
    def edited(self, first: str, second: str, *lines: str, prints: str = "", **others: str) -> tuple[Workspace, LiveRun]:
        """Starts a program with a module `LiveMod`, and edits the module when it has printed this."""
        ws = Workspace(self, "Gallery")
        for name, code in {"LiveMod": first, **others}.items():
            ws.write(f"{name}.btrc", code)
        ws.main(*lines, before="import Gallery.LiveMod;\nimport Library.Core.Memory.Runtime;\nimport Library.Core.Time.Clock;\n\n")
        run = LiveRun(self, ws.package, ws.language)
        run.until_events("start")
        run.until(lambda: run.output.read_text() == prints)
        ws.write("LiveMod.btrc", second)
        run.until_events("start", "patch")
        return ws, run

    def test_a_patch_that_makes_objects(self):
        """It counts its allocations in the program's own thread-local storage."""
        _, run = self.edited(
            COUNTED % 1, COUNTED % 2, "i64 last = 0;", "i64 before = 0;", "i64 each = 0;", "while (last != 2) {",
            "\tbefore = Runtime.allocationCount();", "\ti64 now = version();", "\teach = Runtime.allocationCount() - before;",
            "\tif (now != last) { Console.print(now); Console.print(each); }", "\tlast = now;", "}", prints="1\n1\n")
        self.assertEqual(run.ended(), (0, "1\n1\n2\n1\n", ""))
        self.assertEqual(run.names(), ["start", "patch"])

    def test_a_patch_replaces_each_kind_of_function(self):
        """For objects from before it too. It uses the program's own static fields and types."""
        _, run = self.edited(
            KINDS.replace("NUMBER", "1"), KINDS.replace("NUMBER", "2"), "Base base = Child();", "ISized sized = base;", "Pair pair = Pair();",
            "Box<i64> box = Box<i64>();", "Console.print(step());", "while (version() == 1) { }", "Clock.sleepMillis(50);",
            'Console.print(f"{sized.size()} {base.replaced()} {base.shown()} {base.height} {Base.fixed()} {pair.number()} {pair.grown()} {box.number()}");',
            "Console.print(step());", "Console.print(isChild(base));", prints="11\n")
        self.assertEqual(run.ended(), (0, "11\n2 2 2 2 2 2 2 2\n22\ntrue\n", ""))
        [_, patch] = run.events()
        self.assertCountEqual(patch["changed"], ["Pair.number", "Pair.grown", "Base.size", "Base.hidden", "Base.height", "Base.fixed",
                                                 "Child.replaced", "Box.number", "step", "isChild", "version"])

    def test_a_patch_for_linux(self):
        """Only GCC refuses some C that isn't in the standard, so a patch is compiled with it on every system, but not run."""
        compiler, ws = native_sdks.gcc(self), Workspace(self, "Gallery")
        ws.write("Shape.btrc", "public class Shape { public i64 size() { return 1; } }\n")
        first = KINDS.replace("NUMBER", "1") + "public i64 made() { return Base().size(); }\n"
        ws.write("LiveMod.btrc", first)
        ws.main("Console.print(made() + Shape().size());", before="import Gallery.{LiveMod, Shape};\n\n")
        self.assertEqual(ws.build(target="linux", profile="patch").diagnostics, [])
        edits = Edits(str(ws.package), str(ws.store), str(ws.language), "linux")
        edits.next([])
        ws.write("Square.btrc", SQUARE)
        ws.write("LiveMod.btrc", "import Gallery.Square;\n" + first.replace("return 1;", "return 2;").replace("Base().size()", "Square(2).size()"))
        self.assertEqual(ws.build(target="linux", profile="patch").diagnostics, [])
        found = edits.next([])
        self.assertEqual(found["restart"], "")
        self.assertIn("Gallery.Square.c", [Path(file).name for file in found["files"]])
        with mock.patch.dict(os.environ, {"BTRC_CC": compiler}):
            self.assertIsNone(edits.patch(found["files"], str(ws.root / "patch.so"), ""))

    def test_a_patch_has_what_an_earlier_one_brought(self):
        """A function that the program doesn't have, which another module uses, also after an edit of only that module."""
        ws = Workspace(self, "Gallery")
        ws.write("Other.btrc", "public i64 one() { return 1; }\n")
        ws.write("LiveMod.btrc", "import Gallery.Other;\n\npublic i64 version() { return one(); }\n")
        ws.main("i64 last = 0;", "while (last < 4) {", "\ti64 now = version();", "\tif (now != last) { Console.print(now); }",
                "\tlast = now;", "}", before="import Gallery.LiveMod;\n\n")
        run = LiveRun(self, ws.package, ws.language)
        run.until(lambda: run.output.read_text() == "1\n")
        ws.write("Other.btrc", "public i64 one() { return 1; }\npublic i64 twice(i64 of) { return of * 2; }\n")
        ws.edit("LiveMod.btrc", "return one();", "return twice(one());")
        run.until(lambda: run.output.read_text() == "1\n2\n")
        ws.edit("LiveMod.btrc", "return twice(one());", "return twice(one()) + 2;")
        self.assertEqual(run.ended(), (0, "1\n2\n4\n", ""))
        self.assertNotIn("restart", run.names())
        self.assertEqual([Path(file).name for file in run.events()[-1]["files"]], ["Gallery.LiveMod.c"])

    def test_a_patch_brings_types(self):
        """The next patches find what the first one made: the object, its type and the static field."""
        def step(body: str) -> str:
            return f"import Gallery.{{Shape, Square}};\n\npublic i64 step(Vector<Shape> made) {{\n{body}\n}}\n"

        ws = Workspace(self, "Gallery")
        ws.write("Shape.btrc", "public class Shape { public i64 size() { return 1; } }\n")
        ws.write("Look.btrc", "import Gallery.Shape;\n\npublic i64 look(Vector<Shape> made) { return made.isEmpty ? 0 : made[0].size(); }\n")
        ws.write("LiveMod.btrc", step("\treturn 1;").replace("{Shape, Square}", "Shape"))
        ws.main("Vector<Shape> made = [];", 'string last = "";', "i64 now = 0;", "while (now < 200) {", "\tnow = step(made);",
                '\tstring text = f"{now} {look(made)}";', "\tif (text != last) { Console.print(text); }", "\tlast = text;", "}",
                before="import Gallery.{LiveMod, Look, Shape};\n\n")
        run, printed = LiveRun(self, ws.package, ws.language), "1 0\n"
        run.until(lambda: run.output.read_text() == printed)
        ws.write("Square.btrc", SQUARE)
        for name, code, line in (
                ("LiveMod", step("\tif (made.isEmpty) { made.push(Square(3)); }\n\treturn 30 + Square.count;"), "31 3"),
                ("LiveMod", step("\tSquare? square = made[0] as Square?;\n\treturn square == null ? 0 : 100 + Square.count;"), "101 3"),
                ("Square", SQUARE.replace("[0]);", "[0]) + 1;"), "101 4"),
                ("LiveMod", step("\treturn 200 + Square.count;"), "201 4")):
            ws.write(f"{name}.btrc", code)
            printed += f"{line}\n"
            run.until(lambda: run.output.read_text().endswith(f"{line}\n"))
        self.assertEqual(run.ended()[0], 0)
        self.assertNotIn("restart", run.names())
        self.assertEqual(run.output.read_text(), printed)

    def test_edits_that_start_the_program_again(self):
        """Each is made after the ones before it, in a program that has started again for those. The last one is a patch, which ends it."""
        ws = Workspace(self, "Gallery")
        code, printed = WINDOW, "4\n"
        ws.write("LiveMod.btrc", code)
        ws.main("Window window = Window(4);", "Console.print(window.width);", "while (open(window)) { }",
                "Console.print(window.list.length + 1);", before="import Gallery.LiveMod;\n\n")
        run, done = LiveRun(self, ws.package, ws.language), ["start"]
        for edit, old, new in (
                ("another field", "private i64 size;", "public i64 before = 7; private i64 size;"),
                ("a field of another type", "Vector<i32> list", "Vector<i64> list"),
                ("a field that can change now", "return self.size > WIDE;", "self.size += 0; return false;"),
                ("another method in the class's table", "public bool wide", "public void first() { } public bool wide"),
                ("a function that calls something now", "i64 plain() { return 1; }", "i64 plain() { return seven(); }"),
                ("another value of a constant", "2 * 4", "2 * 5"),
                ("what is done when an object ends", "public bool wide", "~Window() { self.size = 0; } public bool wide"),
                ("what a constructor does", "self.size = size; }", "self.size = size; self.list.push(5); self.list.pop(); }"),
                ("a field's value at the start", "= [1, 2, 3, 4]", "= [4, 3, 2, 1]"),
                ("another parameter", "seven() {", "seven(i64 more = 0) {"),
                ("what a function does", "return true;", "return false;")):
            run.until_events(*done)
            run.until(lambda: run.output.read_text() == printed)
            self.assertEqual(code.count(old), 1, edit)
            ws.write("LiveMod.btrc", code := code.replace(old, new))
            if edit != "what a function does":
                done, printed = [*done, "restart", "start"], printed + "4\n"
            with self.subTest(edit=edit):
                run.until_events(*done)
        self.assertEqual(run.ended(), (0, printed + "5\n", ""))
        self.assertEqual(run.names(), [*done, "patch"])

    def test_an_edit_of_the_main_module_starts_the_program_again(self):
        ws, run = self.edited(COUNTED % 1, COUNTED % 2, "while (version() == 1) { }",
                              "Console.print(version());", "while (version() == 2) { }")
        run.until(lambda: run.output.read_text() == "2\n")
        ws.edit("Program.btrc", "Console.print(version());", "Console.print(version() + 5);")
        run.until(lambda: run.output.read_text() == "2\n7\n")
        run.until_events("start", "patch", "restart", "start")
        ws.write("LiveMod.btrc", COUNTED % 3)
        self.assertEqual(run.ended(), (0, "2\n7\n", ""))
        self.assertEqual(run.names(), ["start", "patch", "restart", "start", "patch"])
        started = [each["process"] for each in run.events() if each["event"] == "start"]
        self.assertNotEqual(*started)

    def test_an_edit_while_the_program_starts_again(self):
        """It is one after that start, and the next look finds it."""
        ws, run = self.edited(COUNTED % 1, COUNTED % 2, "while (version() < 4) { }", "Console.print(version());")
        ws.write("LiveMod.btrc", COUNTED.replace("i64 n", "i32 n") % 3)
        run.until_events("start", "patch", "restart")
        ws.write("LiveMod.btrc", COUNTED.replace("i64 n", "i32 n") % 4)
        self.assertEqual(run.ended(), (0, "4\n", ""))
        run.until_events("start", "patch", "restart", "start")

    def test_an_edit_in_a_package_that_the_program_uses(self):
        ws = Workspace(self, "Gallery")
        shapes = ws.package.parent / "Shapes" / "Turn.btrc"
        shapes.write_text("public i64 turn() { return 1; }\n")
        ws.main("Console.print(turn());", "while (turn() == 1) { }", "Console.print(turn());",
                before="import Shapes.Turn;\n\n")
        run = LiveRun(self, ws.package, ws.language)
        run.until(lambda: run.output.read_text() == "1\n")
        shapes.write_text("public i64 turn() { return 2 }\n")  # without a `;`
        [_, wrong] = run.until_events("start", "errors")
        self.assertEqual(len(wrong["errors"]), 1)
        shapes.write_text("public i64 turn() { return 2; }\n")
        self.assertEqual(run.ended(), (0, "1\n2\n", wrong["errors"][0] + "\n"))
        self.assertEqual(run.names(), ["start", "errors", "patch"])

    def test_an_edit_that_changes_an_import_and_makes_a_mistake(self):
        """The next one takes the mistake away and changes the import again. Neither may leave an old check standing."""
        def code(module: str, size: int) -> str:
            return (f"import Gallery.{module};\n\nclass Box{module} {{\n\tpublic i64 size {{ get; set; }}\n"
                    f"\tpublic Box{module}(i64 size) {{ self.size = of{module}(size); }}\n}}\n\n"
                    f"public i64 version() {{ Box{module} box = Box{module}({size}); return box.size; }}\n")

        ws = Workspace(self, "Gallery")
        for name in ("First", "Second"):
            ws.write(f"{name}.btrc", f"public i64 of{name}(i64 size) {{ return size; }}\n")
        ws.write("LiveMod.btrc", code("First", 1))
        ws.main("i64 last = 0;", "while (last < 4) {", "\ti64 now = version();", "\tif (now != last) { Console.print(now); }",
                "\tlast = now;", "}", before="import Gallery.LiveMod;\n\n")
        run, done = LiveRun(self, ws.package, ws.language), ["start", "patch"]
        run.until(lambda: run.output.read_text() == "1\n")
        ws.write("LiveMod.btrc", code("Second", 2))
        for size, wrong, right in ((3, "First", "Second"), (4, "Second", "First")):
            run.until_events(*done)
            run.until(lambda: run.output.read_text().endswith(f"{size - 1}\n"))
            ws.write("LiveMod.btrc", code(wrong, size) + "public i64 wrong() { return true; }\n")
            done.append("errors")
            [said] = run.until_events(*done)[-1]["errors"]
            self.assertIn("error E0103", said)
            ws.write("LiveMod.btrc", code(right, size))
            done.append("patch")
        self.assertEqual(run.ended()[:2], (0, "1\n2\n3\n4\n"))
        self.assertEqual(run.names(), done)

    def test_what_is_printed_to_a_file_before_the_program_ends(self):
        """A restart ends the program from outside, so nothing may still wait in its memory by then."""
        ws = Workspace(self, "Gallery")
        ws.main('Console.print("one");', "while (true) { }")
        run = LiveRun(self, ws.package, ws.language)
        run.until(lambda: run.output.read_text() == "one\n")
        run.stop()
        self.assertEqual(run.output.read_text(), "one\n")

    def test_changed_functions_that_have_not_run(self):
        """The session names the one that only the start of the program calls, and one that is called later until then."""
        ws = Workspace(self, "Gallery")
        text = "public i64 first() { return 1; }\npublic i64 often() { return 1; }\npublic i64 late() { return 1; }\n"
        ws.write("LiveMod.btrc", text)
        ws.main("Console.print(first());", "i64 last = 0;", "i64 now = often();", "while (now < 3) {",
                "\tif (now != last) { Console.print(now); }", "\tlast = now;", "\tnow = often();", "}", "Console.print(late());",
                before="import Gallery.LiveMod;\n\n")
        run = LiveRun(self, ws.package, ws.language)
        run.until(lambda: run.output.read_text() == "1\n1\n")
        ws.write("LiveMod.btrc", text.replace("return 1", "return 2"))
        run.until(lambda: any(each["event"] == "waits" for each in run.said()))
        self.assertEqual(sorted(run.said()[-1]["functions"]), ["first", "late"])
        self.assertEqual(run.output.read_text(), "1\n1\n2\n")
        ws.write("LiveMod.btrc", text.replace("return 1", "return 3"))
        self.assertEqual(run.ended(), (0, "1\n1\n2\n3\n", ""))

    def test_a_function_that_starts_to_throw(self):
        """A loop from an earlier patch still sees the error of what it calls."""
        helper = "import Library.Core.Time.Clock;\n\npublic i64 step() { Clock.sleepMillis(5); %s }\n"
        ws, run = self.edited(
            "import Gallery.Helper;\npublic i64 turn() { while (step() == 0) { } return 1; }\n",
            "import Gallery.Helper;\npublic i64 turn() { while (step() == 0) { } return 2; }\n",
            "i64 last = 0;", "try { while (true) { i64 now = turn(); if (now != last) { Console.print(now); } last = now; } }",
            'catch (FormatError e) { Console.print("caught"); }', prints="1\n", Helper=helper % "return 1;")
        run.until(lambda: run.output.read_text() == "1\n2\n")
        ws.write("Helper.btrc", helper % 'Console.print("waits"); return 0;')
        run.until(lambda: run.output.read_text().endswith("waits\n"))
        ws.write("Helper.btrc", helper % 'throw FormatError("last");')
        code, printed, errors = run.ended()
        self.assertEqual((code, printed.replace("waits\n", ""), errors), (0, "1\n2\ncaught\n", ""))
        self.assertEqual(run.names(), ["start", "patch", "patch", "patch"])

    def test_a_program_that_ends_by_itself(self):
        """Its exit code is the command's, and an error in the code before it was ever built is 1."""
        ws = Workspace(self, "Gallery")
        ws.write("Program.btrc", "i32 main() { return 3; }\n")
        self.assertEqual(LiveRun(self, ws.package, ws.language).ended(), (3, "", ""))
        ws.write("Program.btrc", "i32 main() { return true; }\n")
        code, printed, errors = LiveRun(self, ws.package, ws.language).ended()
        self.assertEqual((code, printed), (1, ""))
        self.assertIn("error E0103", errors)


if __name__ == "__main__":
    unittest.main()
