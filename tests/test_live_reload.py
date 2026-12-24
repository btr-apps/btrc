"""What live reload can patch in a running program, and what it can't.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_live_reload
"""

import time
import unittest
import unittest.mock

from btrc import live
from test_build import Workspace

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
    def edited(self, first: str, second: str, *lines: str, **others: str) -> tuple[live.LiveSession, int]:
        """Starts a program with a module `LiveMod`, edits the module while it runs, and gives the process that
        it had at first."""
        ws = Workspace(self, "Gallery")
        for name, code in {"LiveMod": first, **others}.items():
            ws.write(f"{name}.btrc", code)
        ws.main(*lines, before="import Gallery.LiveMod;\nimport Library.Core.Memory.Runtime;\n\n")
        session = live.LiveSession(ws.package, ws.store, ws.language)
        self.addCleanup(session.stop)
        self.assertEqual(session.start(), [])
        before = session.proc.pid
        time.sleep(0.2)
        ws.write("LiveMod.btrc", second)
        self.assertEqual(session.poll(), (True, []))
        return session, before

    def test_a_patch_that_makes_objects(self):
        """It counts its allocations in the program's own thread-local storage."""
        session, before = self.edited(
            COUNTED % 1, COUNTED % 2, "i64 last = 0;", "i64 before = 0;", "i64 each = 0;", "while (last != 2) {",
            "\tbefore = Runtime.allocationCount();", "\ti64 now = version();", "\teach = Runtime.allocationCount() - before;",
            "\tif (now != last) { Console.print(now); Console.print(each); }", "\tlast = now;", "}")
        self.assertEqual((session.proc.wait(timeout=20), session.proc.pid), (0, before))
        self.assertEqual(session.stop(), ("1\n1\n2\n1\n", ""))

    def shown(self, second: str) -> tuple[bool, str]:
        """Whether the window's program is the same process after an edit, and what the process that ends has printed."""
        session, before = self.edited(WINDOW, second, "Window window = Window(4);", "Console.print(window.width);",
                                      "while (open(window)) { }", "Console.print(window.list.length + 1);")
        self.assertEqual(session.proc.wait(timeout=60), 0)
        same, (printed, errors) = session.proc.pid == before, session.stop()
        self.assertEqual(errors, "")
        return same, printed

    def test_an_edit_of_what_a_function_does_patches_it(self):
        self.assertEqual(self.shown(CLOSED.replace("return false;", "return window.width != 4;")), (True, "4\n5\n"))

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
                self.assertEqual(self.shown(CLOSED.replace(old, new)), (False, "4\n5\n"))

    def test_an_edit_of_the_main_module_starts_the_program_again(self):
        session, before = self.edited(COUNTED % 1, COUNTED % 2, "while (version() == 1) { }",
                                      "Console.print(version());", "while (version() == 2) { }")
        program = session.package / "Program.btrc"
        program.write_text(program.read_text().replace("Console.print(version());", "Console.print(version() + 5);"))
        self.assertEqual(session.poll(), (True, []))
        self.assertNotEqual(session.proc.pid, before)
        self.assertEqual(session.poll(), (False, []))
        (session.package / "LiveMod.btrc").write_text(COUNTED % 3)
        self.assertEqual(session.poll(), (True, []))
        self.assertEqual(session.proc.wait(timeout=60), 0)
        self.assertEqual(session.stop(), ("7\n", ""))

    def test_an_edit_while_the_program_starts_again(self):
        """It is one after that start, and the next look finds it."""
        session, before = self.edited(COUNTED % 1, COUNTED % 2, "while (version() < 4) { }",
                                      "Console.print(version());")
        module, built = session.package / "LiveMod.btrc", session.built

        def saved(profile: str):
            made = built(profile)
            if profile == "live":
                module.write_text(COUNTED.replace("i64 n", "i32 n") % 4)
            return made

        session.built = saved
        module.write_text(COUNTED.replace("i64 n", "i32 n") % 3)
        self.assertEqual(session.poll(), (True, []))
        self.assertNotEqual(session.proc.pid, before)
        session.built = built
        self.assertEqual(session.poll(), (True, []))
        self.assertEqual(session.proc.wait(timeout=60), 0)
        self.assertEqual(session.stop(), ("4\n", ""))

    def test_an_edit_in_a_package_that_the_program_uses(self):
        ws = Workspace(self, "Gallery")
        shapes = ws.package.parent / "Shapes" / "Turn.btrc"
        shapes.write_text("public i64 turn() { return 1; }\n")
        ws.main("Console.print(turn());", "while (turn() == 1) { }", "Console.print(turn());",
                before="import Shapes.Turn;\n\n")
        session = live.LiveSession(ws.package, ws.store, ws.language)
        self.addCleanup(session.stop)
        self.assertEqual(session.start(), [])
        before = session.proc.pid
        for text, said in (("return 2", (False, ["error"])), ("return 2;", (True, []))):  # the first misses a `;`
            shapes.write_text(f"public i64 turn() {{ {text} }}\n")
            reloaded, errors = session.poll()
            self.assertEqual((reloaded, ["error"] * bool(errors)), said)
            self.assertEqual(session.poll(), (False, []))
        self.assertEqual((session.proc.wait(timeout=60), session.proc.pid), (0, before))
        self.assertEqual(session.stop(), ("1\n2\n", ""))

    def test_what_is_printed_to_a_file_before_the_program_ends(self):
        """A restart ends the program from outside, so nothing may still wait in its memory by then."""
        ws = Workspace(self, "Gallery")
        ws.main('Console.print("one");', "while (true) { }")
        session = live.LiveSession(ws.package, ws.store, ws.language)
        out = ws.root / "out.txt"
        with out.open("w") as file:
            real = live.subprocess.Popen
            with unittest.mock.patch.object(live.subprocess, "Popen", lambda *args, **kinds: real(
                    *args, **{**kinds, "stdout": file})):
                self.assertEqual(session.start(capture=False), [])
        for _ in range(200):
            if out.read_text():
                break
            time.sleep(0.05)
        session.stop()
        self.assertEqual(out.read_text(), "one\n")

    def test_a_function_that_starts_to_throw(self):
        """A loop from an earlier patch still sees the error of what it calls."""
        helper = "public i64 step() { return %s; }\ni64 same(i64 a) { return a; }\n"
        session, before = self.edited(
            "import Gallery.Helper;\npublic i64 turn() { while (step() == 0) { } return 1; }\n",
            "import Gallery.Helper;\npublic i64 turn() { while (step() == 0) { } return 2; }\n",
            "i64 last = 1;", "Console.print(last);", "try { while (true) { last = turn(); } }",
            'catch (FormatError e) { Console.print("caught"); }', Helper=helper % "same(1)")
        package = session.package
        time.sleep(0.2)
        for code in ("same(0)", "last()"):
            (package / "Helper.btrc").write_text(helper % code + (
                'i64 last() { throw FormatError("last"); }\n' if code == "last()" else ""))
            self.assertEqual(session.poll(), (True, []))
            time.sleep(0.2)
        self.assertEqual((session.proc.wait(timeout=60), session.proc.pid), (0, before))
        self.assertEqual(session.stop(), ("1\ncaught\n", ""))


if __name__ == "__main__":
    unittest.main()
