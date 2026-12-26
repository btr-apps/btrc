"""What live reload can patch in a running program, and what it can't.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_live_reload
"""

import time
import unittest

from test_build import Workspace
from tool_commands import LiveRun

# A window that is open until an edit closes it. Its width can't change once it is made, and a proof can rest on that.
# `open` is a function because a patch reaches no method: those are called through the table of the object's class.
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
CLOSED = WINDOW.replace("return true;", "return false;")
COUNTED = "public class Box { public i64 n = 0; }\npublic i64 version() { Box box = Box(); return box.n + %d; }\n"


class LiveReload(unittest.TestCase):
    def edited(self, first: str, second: str, *lines: str, event: str = "patch", **others: str) -> tuple[Workspace, LiveRun]:
        """Starts a program with a module `LiveMod`, and edits the module while it runs. `event` is what comes of that."""
        ws = Workspace(self, "Gallery")
        for name, code in {"LiveMod": first, **others}.items():
            ws.write(f"{name}.btrc", code)
        ws.main(*lines, before="import Gallery.LiveMod;\nimport Library.Core.Memory.Runtime;\n\n")
        run = LiveRun(self, ws.package, ws.language)
        run.until_events("start")
        time.sleep(0.2)
        ws.write("LiveMod.btrc", second)
        run.until_events("start", event)
        return ws, run

    def test_a_patch_that_makes_objects(self):
        """It counts its allocations in the program's own thread-local storage."""
        _, run = self.edited(
            COUNTED % 1, COUNTED % 2, "i64 last = 0;", "i64 before = 0;", "i64 each = 0;", "while (last != 2) {",
            "\tbefore = Runtime.allocationCount();", "\ti64 now = version();", "\teach = Runtime.allocationCount() - before;",
            "\tif (now != last) { Console.print(now); Console.print(each); }", "\tlast = now;", "}")
        self.assertEqual(run.ended(), (0, "1\n1\n2\n1\n", ""))
        self.assertEqual(run.names(), ["start", "patch"])

    def shown(self, second: str, event: str) -> tuple[list[str], str]:
        """What the command did after an edit of the window, and what the program printed."""
        _, run = self.edited(WINDOW, second, "Window window = Window(4);", "Console.print(window.width);",
                             "while (open(window)) { }", "Console.print(window.list.length + 1);", event=event)
        code, printed, errors = run.ended()
        self.assertEqual((code, errors), (0, ""))
        return run.names(), printed

    def test_an_edit_of_what_a_function_does_patches_it(self):
        self.assertEqual(self.shown(CLOSED.replace("return false;", "return window.width != 4;"), "patch"), (["start", "patch"], "4\n5\n"))

    def test_an_edit_of_what_a_type_is_starts_the_program_again(self):
        for edit, old, new in (
                ("another field", "private i64 size;", "public i64 before = 7; private i64 size;"),
                ("a field of another type", "Vector<i32> list", "Vector<i64> list"),
                ("a field that can change now", "return self.size > WIDE;", "self.size += 0; return false;"),
                ("another method in the class's table", "public bool wide", "public void first() { } public bool wide"),
                ("a function that calls something now", "i64 plain() { return 1; }", "i64 plain() { return seven(); }"),
                ("another value of a constant", "2 * 4", "2 * 5"),
                ("what a method does", "self.size > WIDE;", "self.size > 9;"),
                ("what a constructor does", "self.size = size; }", "self.size = size; self.list.push(5); self.list.pop(); }"),
                ("a field's value at the start", "= [1, 2, 3, 4]", "= [4, 3, 2, 1]"),
                ("another parameter", "open(Window window)", "open(Window window, i64 at = 0)")):
            with self.subTest(edit=edit):
                self.assertEqual(CLOSED.count(old), 1)
                # The first of the two programs has printed the width by then, and nothing else.
                self.assertEqual(self.shown(CLOSED.replace(old, new), "restart"), (["start", "restart", "start"], "4\n4\n5\n"))

    def test_an_edit_of_the_main_module_starts_the_program_again(self):
        ws, run = self.edited(COUNTED % 1, COUNTED % 2, "while (version() == 1) { }",
                              "Console.print(version());", "while (version() == 2) { }")
        run.until(lambda: run.output.read_text() == "2\n")
        ws.edit("Program.btrc", "Console.print(version());", "Console.print(version() + 5);")
        run.until(lambda: run.output.read_text() == "2\n7\n")
        time.sleep(0.2)
        self.assertEqual(run.names(), ["start", "patch", "restart", "start"])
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
        time.sleep(0.2)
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
        run, done = LiveRun(self, ws.package, ws.language), ["start"]
        run.until(lambda: run.output.read_text() == "1\n")
        ws.write("LiveMod.btrc", code("Second", 2))
        for size, wrong, right in ((3, "First", "Second"), (4, "Second", "First")):
            done.append("patch")
            run.until_events(*done)
            time.sleep(0.2)
            ws.write("LiveMod.btrc", code(wrong, size) + "public i64 wrong() { return true; }\n")
            done.append("errors")
            [said] = run.until_events(*done)[-1]["errors"]
            self.assertIn("error E0103", said)
            time.sleep(0.2)
            ws.write("LiveMod.btrc", code(right, size))
        self.assertEqual(run.ended()[:2], (0, "1\n2\n3\n4\n"))
        self.assertEqual(run.names(), [*done, "patch"])

    def test_what_is_printed_to_a_file_before_the_program_ends(self):
        """A restart ends the program from outside, so nothing may still wait in its memory by then."""
        ws = Workspace(self, "Gallery")
        ws.main('Console.print("one");', "while (true) { }")
        run = LiveRun(self, ws.package, ws.language)
        run.until(lambda: run.output.read_text() == "one\n")
        run.stop()
        self.assertEqual(run.output.read_text(), "one\n")

    def test_a_function_that_starts_to_throw(self):
        """A loop from an earlier patch still sees the error of what it calls."""
        helper = "public i64 step() { return %s; }\ni64 same(i64 a) { return a; }\n"
        ws, run = self.edited(
            "import Gallery.Helper;\npublic i64 turn() { while (step() == 0) { } return 1; }\n",
            "import Gallery.Helper;\npublic i64 turn() { while (step() == 0) { } return 2; }\n",
            "i64 last = 1;", "Console.print(last);", "try { while (true) { last = turn(); } }",
            'catch (FormatError e) { Console.print("caught"); }', Helper=helper % "same(1)")
        time.sleep(0.2)
        done = ["start", "patch"]
        for code in ("same(0)", "last()"):
            ws.write("Helper.btrc", helper % code + ('i64 last() { throw FormatError("last"); }\n' if code == "last()" else ""))
            done.append("patch")
            run.until_events(*done)
            time.sleep(0.2)
        self.assertEqual(run.ended(), (0, "1\ncaught\n", ""))
        self.assertEqual(run.names(), done)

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
