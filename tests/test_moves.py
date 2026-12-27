"""What `tests/packages/move.py` refuses, so that no test gets lost on its way from Python to btrc."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent / "packages"))
import literal  # noqa: E402
import move  # noqa: E402
import own  # noqa: E402


class Moves(unittest.TestCase):
    def setUp(self):
        room = tempfile.TemporaryDirectory()
        self.addCleanup(room.cleanup)
        self.folder = Path(room.name)
        (self.folder / "Net").mkdir()
        (self.folder / "notes.toml").write_text("[written]\n[stays]\n")

    def test_a_test_that_can_no_longer_move_is_an_error_before_anything_is_written(self):
        """What it was once written to is gone if this only leaves it out: that took a security test of the driver's paths."""
        (self.folder / "Net" / "moved.toml").write_text('[moved]\n"test_net_codes.Codes.test_old" = { digest = "1", tests = ["Net old"] }\n[left]\n')
        (self.folder / "Net" / "OldTest.btrc").write_text(f"{move.OURS}test_net_codes.Codes.\n\n@test void old() {{}}\n")
        before = {path: path.read_text() for path in self.folder.rglob("*") if path.is_file()}
        for tests, why in (([], "tests/ no longer has it"),
                           ([literal.Literal("test_net_codes.Codes.test_old", why=["reads large files"])], "reads large files")):
            with (mock.patch.object(move, "PACKAGES", self.folder), mock.patch.object(move, "OWN", own.Own(self.folder)),
                  mock.patch.object(move.losses, "watch"), mock.patch.object(literal, "every", lambda *_: tests),
                  self.assertRaises(SystemExit) as error):
                move.main("Net", [])
            self.assertIn("nothing was written", str(error.exception))
            self.assertIn(f"test_net_codes.Codes.test_old: {why}", str(error.exception))
            self.assertEqual({path: path.read_text() for path in self.folder.rglob("*") if path.is_file()}, before)

    def test_a_test_that_somebody_added_to_a_moved_module_is_named(self):
        (self.folder / "Net" / "CodesTest.btrc").write_text(f"{move.OURS}test_net_codes.Codes.\n\n@test void old() {{}}\n\n"
                                                            "@test(timeoutMs = 5) void new() {}\n\n@test void parts2() {}\n")
        known = {"moved": {"test_net_codes.Codes.test_old": {"tests": ["Net old"]}}, "left": {"test_net_codes.Codes.test_parts": "why"}}
        with mock.patch.object(move, "PACKAGES", self.folder), mock.patch.object(move, "ROOT", self.folder):
            self.assertEqual(move.strangers("Net", known), ["  Net/CodesTest.btrc: new was written by hand. Put it into a module of its own"])

    def test_a_program_that_runs_again_is_a_function_that_the_test_calls(self):
        """Each start has its arguments and its exit code, and the output of all is compared in one piece."""
        source = "i32 main(Vector<string> args) {\n\tConsole.print(args[0]);\n\treturn 0;\n}\n"
        made = literal.Made("App", {"Main.btrc": source}, ["Library.Core"], [], 1, errors=[], owner="TestNumbersOfTen")
        made.runs = [literal.Run(made, ["one", "2"], ["one"], [], 0), literal.Run(made, ["other"], ["other"], ["why"], 3)]
        new = move.program(literal.Literal("test_a.TestNumbersOfTen.test_b"), made, "b")
        self.assertEqual(new.items[-1].text, source.replace("main", "numbersOfTenProgram").strip("\n"))
        self.assertEqual(new.function, """@test void b() {
	Test.prints(["one", "other"]);
	Test.printsErrors(["why"]);
	Expect.equal(numbersOfTenProgram(["one", "2"]), i32(0));
	Expect.equal(numbersOfTenProgram(["other"]), i32(3));
}""")

    def test_each_package_has_notes_of_its_own(self):
        own_notes = self.folder / "Net" / "notes.toml"
        own_notes.write_text('[written]\n"test_a.B.test_c" = ["Net c"]\n')
        self.assertEqual(literal.notes(self.folder), {"written": {"test_a.B.test_c": ["Net c"]}, "stays": {}})
        own_notes.write_text('[writen]\n"test_a.B.test_c" = ["Net c"]\n')
        with self.assertRaisesRegex(SystemExit, "there's no table 'writen'. The tables are written, stays"):
            literal.notes(self.folder)


if __name__ == "__main__":
    unittest.main()
