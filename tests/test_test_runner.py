"""What a person sees of `btrc-build test`: which tests it names, why, and what it runs again.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_test_runner
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "tests" / "packages")]

from device import build  # noqa: E402
from manifests import manifest  # noqa: E402
from own import MARK, Own  # noqa: E402

import shared_tools  # noqa: E402, F401

MAIN = """import Library.Testing.TestProgram;

i32 main(Vector<string> args) {
	return TestProgram.run(@tests(), args);
}
"""
TESTS = """import Library.Core.Time.Clock;
import Library.System.File;
import Library.Testing.{Expect, Test};

class Last {
	~Last() { Console.print("gone"); }
}

i64 deeper(i64 level) {
	return level < 0 ? 0 : deeper(level + 1) + level;
}

@test void adds() { Expect.equal(i64(1) + 1, 2); }

@test void subtracts() { Expect.equal(i64(3) - 1, 1); }

@test void printsToTheEnd() {
	Test.prints(["here", "gone"]);
	Last last = Last();
	Console.print("here");
}

@test void printsSomethingElse() {
	Test.prints(["one", "two"]);
	Console.print("one\\nthree");
}

@test(timeoutMs = 300) void hangs() {
	while (true) { Clock.sleepMillis(20); }
}

@test(timeoutMs = 500) void isLateAtFirst() {
	if (File.exists("data/late")) {
		File.remove("data/late");
	} else {
		File.writeText("data/late", "");
		Clock.sleepMillis(5000);
	}
}

@test void crashes() { Console.print(deeper(0)); }

@test void readsItsData() { Expect.equal(File.readText("data/word.txt"), "hello"); }

@test void needsAScreen() {
	Test.needs(TestNeed.Window);
	Console.print("on a screen");
}

@test void needsTwoSystems() {
	Test.needs(TestNeed.Linux);
	Test.needs(TestNeed.Windows);
}

@test void warns() { Console.printError("this isn't right"); }

@test void warnsAsItSays() {
	Test.printsErrors(["this isn't right"]);
	Console.printError("this isn't right");
}

i64 sumTo(i64 count) {
	i64 sum = 0;
	for (i64 i = 0; i < count; i += 1) { sum ^= i * i; }
	return sum;
}

@test void comparesTimes() {
	i64 all = 0;
	Function<void()> plain = () => { all += sumTo(1000000); };
	Function<void()> hard = () => { all += sumTo(20000000); };
	Expect.takesAtMost(200.0, hard, plain);
	Expect.throws(() => { Expect.takesAtMost(2.0, hard, plain); }, "times the");
}

@test void measures() {
	Test.needs(TestNeed.Alone);
	Expect.isFalse(File.exists("data/busy"));
}

@test void isBusy() {
	File.writeText("data/busy", "");
	Clock.sleepMillis(300);
	File.remove("data/busy");
}
"""
WRONG = """i64 half(i64 value) { return value / 2; }

void tooMany() { half(1, 2); } // error E0103: 'half' takes 1 argument, not 2

void isRight() { half(2); } // error E0103: 'half' takes 1 argument, not 2

void nobodySaysThis() { half("a"); }

void leavesOut() { half(1, 2); } // error E0103: 'half' takes ... argument, not 2

void leavesOutTooMuch() { half(1, 2); } // error E0103: 'half' takes ... argument, not 3
"""


# In place of tests/packages/device.py: a device on which three modules don't compile, and that lacks sockets.
DEVICE = """import json

left = {f"{name}.btrc": "no module 'Library.Net.Sockets'" for name in ("Right", "Misspelled", "Silent")}
print(json.dumps({"program": "built", "left": left, "lacks": {"Sockets": "a page has no sockets"}, "exit": 0, "output": "", "errors": ""}))
"""


class TestRunner(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(prefix="btrc-runner-")
        cls.addClassCleanup(folder.cleanup)
        cls.folder = Path(folder.name)
        cls.package("Right", {"Main.btrc": MAIN, "Some.btrc": TESTS}, "Library.Core", "Library.Testing", "Library.System")
        (cls.folder / "Right" / "data").mkdir()
        (cls.folder / "Right" / "data" / "word.txt").write_text("hello")
        cls.package("Wrong", {"Some.btrc": WRONG, "Page.btrc": "void ofAPage() { half(1, 2); } // error E0103: only the check for a page has this"}, "Library.Core")
        with (cls.folder / "Wrong" / "btrc.toml").open("a") as text:
            text.write('\n[[platform.modules]]\nos = ["web"]\nmodules = ["Page.btrc"]\n')
        cls.code, cls.lines = cls.run_tests(".")

    @classmethod
    def package(cls, name: str, files: dict[str, str], *uses: str) -> None:
        (cls.folder / name).mkdir()
        for file, text in {"btrc.toml": manifest(name, *uses), **files}.items():
            (cls.folder / name / file).write_text(text)

    @classmethod
    def run_tests(cls, *words: str) -> tuple[int, list[str]]:
        ran = subprocess.run([sys.executable, "-B", "-m", "btrc.cli", "test", *words, "--store", str(cls.folder / "store")],
                             capture_output=True, text=True, timeout=1200, cwd=cls.folder,  # the first one builds from nothing
                             env={**os.environ, "PYTHONPATH": str(ROOT / "engine" / "python")})
        return ran.returncode, (ran.stdout + ran.stderr).splitlines()

    def failure(self, test: str) -> str:
        """The one line about a test that failed."""
        [line] = [each for each in self.lines if each.startswith(f"FAILED {test}: ")]
        return line

    def test_each_failure_is_one_line_with_the_command_that_repeats_it(self):
        self.assertEqual(self.code, 1)
        failed = sorted(line.split(": ")[0] for line in self.lines if line.startswith("FAILED "))
        self.assertEqual(failed, sorted(f"FAILED {each}" for each in (
            "Some.crashes", "Some.hangs", "Some.printsSomethingElse", "Some.subtracts", "Some.warns", "Some.btrc:5", "Some.btrc:7", "Some.btrc:11")),
            self.lines)
        for test in ("Some.crashes", "Some.subtracts"):
            self.assertTrue(self.failure(test).endswith(f"Again: btrc-build test ./Right {test}"), self.failure(test))

    def test_a_test_that_hangs_is_ended(self):
        self.assertIn("it didn't end in 300", self.failure("Some.hangs"))

    def test_a_test_that_writes_an_error_fails(self):
        self.assertIn("this isn't right", self.failure("Some.warns"))

    def test_a_crash_ends_only_its_own_test(self):
        self.assertRegex(self.failure("Some.crashes"), r"signal \d+ ended it|it ended with exit code \d+")

    def test_lines_are_compared_after_the_test_has_ended(self):
        self.assertIn('line 2 that it prints is "three", not "two"', self.failure("Some.printsSomethingElse"))

    def test_an_error_that_no_comment_names_fails(self):
        self.assertIn("got no error", self.failure("Some.btrc:5"))
        self.assertIn("no comment names", self.failure("Some.btrc:7"))
        self.assertIn("expected error E0103: 'half' takes ... argument, not 3, got ", self.failure("Some.btrc:11"))

    def test_a_package_that_does_not_build_is_among_the_results(self):
        self.package("Broken", {"Main.btrc": MAIN, "Some.btrc": "import Library.Testing.Test;\n\n@test void adds() { return 1; }\n"},
                     "Library.Core", "Library.Testing")
        self.addCleanup(shutil.rmtree, self.folder / "Broken")
        results = self.folder / "results.txt"
        code, lines = self.run_tests("Broken", "--results", str(results))
        self.assertEqual(code, 1)
        [failed] = [line for line in lines if line.startswith("FAILED ")]
        self.assertTrue(failed.startswith("FAILED Some.btrc:3:") and failed.endswith("Again: btrc-build test Broken"), failed)
        how, device, test, _, why = results.read_text().rstrip("\n").split("\t")
        self.assertEqual((how, device, test), ("FAILED", "", "Broken"))
        self.assertIn("Some.btrc:3:", why)

    def test_a_module_that_a_device_has_no_room_for_says_what_it_needs(self):
        """A device that lacks sockets, and a package with three modules that don't compile there: only the one whose tests all name
        what the device lacks ran nowhere. A misspelled need, and a test that names none, are failures."""
        needs = "\n".join(f"@test void {name}() {{\n\tTest.needs(TestNeed.{need});\n}}\n" for name, need in (("calls", "Sockets"), ("listens", "Sockets")))
        self.package("Repository", {})
        repository = self.folder / "Repository"
        self.addCleanup(shutil.rmtree, repository)
        self.package("Repository/Net", {"Main.btrc": MAIN, "Right.btrc": needs, "Misspelled.btrc": needs.replace("Sockets", "Sockts"),
                                        "Silent.btrc": needs + "\n@test void adds() {}\n"}, "Library.Core", "Library.Testing")
        for file, text in {"tests/devices/__init__.py": "", "tests/packages/device.py": DEVICE}.items():
            (repository / file).parent.mkdir(parents=True, exist_ok=True)
            (repository / file).write_text(text)
        code, lines = self.run_tests("Repository/Net", "--on=chrome")
        self.assertEqual(code, 1)
        self.assertEqual(sorted(line.split(":")[0] for line in lines if line.startswith("FAILED ")),
                         ["FAILED Misspelled.btrc", "FAILED Silent.btrc"], lines)
        self.assertIn("ran nowhere, needs Sockets: a page has no sockets on chrome: Repository/Net Right.btrc", lines)
        self.assertRegex(lines[-1], r"^0 passed, 2 failed, 1 ran nowhere, in ")

    def test_a_need_that_is_met_nowhere_is_listed_and_does_not_count_as_passed(self):
        self.assertTrue(any(line.startswith("ran nowhere, ") and "Some.needsTwoSystems" in line for line in self.lines), self.lines)
        self.assertRegex(self.lines[-1], r"^11 passed, 8 failed, 1 ran nowhere, in ")
        code, lines = self.run_tests("Right", "needsTwoSystems")
        self.assertEqual((code, lines[-1].split(", in ")[0]), (3, "0 passed, 0 failed, 1 ran nowhere"))
        code, lines = self.run_tests("Right", "needsAScreen", "--without", "Window")
        self.assertEqual((code, lines[-1].split(", in ")[0]), (3, "0 passed, 0 failed, 1 ran nowhere"))

    def test_an_unchanged_program_runs_again_only_where_it_failed_or_needs_something(self):
        code, lines = self.run_tests("Right")
        self.assertEqual(code, 1)
        self.assertRegex(lines[-1], r"^9 passed \(7 of them before, with the same program\), 5 failed, 1 ran nowhere, in ")
        code, lines = self.run_tests("Right", "--all")
        self.assertRegex(lines[-1], r"^9 passed, 5 failed, 1 ran nowhere, in ")
        (self.folder / "Right" / "data" / "word.txt").write_text("other")
        self.addCleanup((self.folder / "Right" / "data" / "word.txt").write_text, "hello")
        code, lines = self.run_tests("Right")
        self.assertTrue(any(line.startswith("FAILED Some.readsItsData: ") for line in lines), lines)

    def test_a_name_that_no_test_has_fails(self):
        code, lines = self.run_tests("Right", "multiplies")
        self.assertEqual((code, re.sub(" in .*", "", lines[-1])), (1, "0 passed, 0 failed,"))

    def test_only_the_words_of_an_error_are_written_into_its_comment(self):
        wrong = """i64 half(i64 value) { return value / 2; }
void words() { half(1, 2); } // 16: error E0103: an older text
void both() { half(1, 2); } void again() { half(); } // error E0103: an older text // 44: error E0103: 'half' takes 1 argument, not 0
void isNew() { half(1, 2); } void beside() { half(); } // error E0103: an older text
void isAnother() { half(1, 2); } // error E0106: an older text
void isElsewhere() { half(1, 2); } // 3: error E0103: an older text
"""
        right = wrong.replace("16: error E0103: an older text", "16: error E0103: 'half' takes 1 argument, not 2").replace(
            "half(); } // error E0103: an older text // ", "half(); } // error E0103: 'half' takes 1 argument, not 2 // ")
        self.package("Words", {"Some.btrc": wrong}, "Library.Core")
        self.addCleanup(shutil.rmtree, self.folder / "Words")
        code, lines = self.run_tests("Words", "--reword")
        self.assertEqual((self.folder / "Words" / "Some.btrc").read_text(), right, lines)
        self.assertEqual([line for line in lines if line.startswith("reworded ")], ["reworded Words/Some.btrc:2", "reworded Words/Some.btrc:3"])
        self.assertEqual(code, 1, lines)

    def test_a_run_that_only_checks_builds_and_runs_nothing(self):
        self.package("Checked", {"Main.btrc": MAIN, "Some.btrc": TESTS}, "Library.Core", "Library.Testing", "Library.System")
        self.addCleanup(shutil.rmtree, self.folder / "Checked")
        code, lines = self.run_tests("Checked", "--only-check")
        self.assertEqual((code, lines[-1].partition(", in ")[0]), (0, "1 passed, 0 failed"), lines)
        self.assertEqual([file for file in (self.folder / "Checked").rglob("*") if file.is_file() and os.access(file, os.X_OK)], [])
        (self.folder / "Checked" / "Some.btrc").write_text(TESTS + "\ni32 wrong() {\n\treturn missing;\n}\n")
        code, lines = self.run_tests("Checked", "--only-check")
        self.assertEqual((code, lines[-1].partition(", in ")[0]), (1, "0 passed, 1 failed"), lines)
        self.assertTrue([line for line in lines if line.startswith("FAILED Some.btrc:") and "missing" in line], lines)

    def test_a_run_that_is_not_repeated_leaves_no_saved_state_of_its_builds(self):
        def states() -> int:
            return len([*(self.folder / "Right" / "build").glob("state.*")])
        self.run_tests("Right", "Some.adds")
        self.assertGreater(states(), 0)
        code, lines = self.run_tests("Right", "Some.adds", "--forget")
        self.assertEqual((code, states()), (0, 0), lines)

    def test_a_full_name_means_only_that_test(self):
        code, lines = self.run_tests("Right", "Some.warns")  # and not Some.warnsAsItSays
        self.assertEqual((code, re.sub(" in .*", "", lines[-1])), (1, "0 passed, 1 failed,"))
        code, lines = self.run_tests("Right", "Some.warnsA")
        self.assertEqual((code, re.sub(" in .*", "", lines[-1])), (0, "1 passed, 0 failed,"))


class Owned(unittest.TestCase):
    """The tools beside the packages delete and overwrite only what is in the folder that they own."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="btrc-own-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        for file in ("library/Slot.btrc", "own/Some.btrc", "own/Inner/Other.btrc"):
            (self.folder / file).parent.mkdir(parents=True, exist_ok=True)
            (self.folder / file).write_text("text")

    def files(self) -> dict[str, str]:
        return {str(each.relative_to(self.folder)): each.read_text() for each in self.folder.rglob("*") if each.is_file()}

    def test_a_path_that_leads_elsewhere_is_refused(self):
        (self.folder / "own/link.btrc").symlink_to(self.folder / "library/Slot.btrc")
        (self.folder / "own/links").symlink_to(self.folder / "library")
        (self.folder / "own/inside").symlink_to(self.folder / "own/Inner")
        before, own = self.files(), Own(self.folder / "own")
        elsewhere = ("../library/Slot.btrc", "Inner/../../library/Slot.btrc", "../library", "link.btrc", "links", "links/Slot.btrc",
                     str(self.folder / "library/Slot.btrc"), "..", ".", "", "Inner/..", "/", "../own")
        for path in elsewhere:
            for change in (own.remove, lambda path: own.write(path, "new"), lambda path: own.copy(self.folder / "library", path)):
                with self.subTest(path=path), self.assertRaises(PermissionError):
                    change(path)
        self.assertRaises(PermissionError, own.remove, "inside")
        self.assertEqual(self.files(), before)

    def test_what_is_in_the_folder_is_deleted_and_written(self):
        own = Own(self.folder / "own")
        own.remove("Some.btrc")
        own.remove("Inner")
        own.remove("NotThere.btrc")
        own.write("Deep/New.btrc", "new")
        own.copy(self.folder / "library", "Copy")
        self.assertEqual(self.files(), {"library/Slot.btrc": "text", "own/Deep/New.btrc": "new", "own/Copy/Slot.btrc": "text"})

    def test_a_named_folder_is_only_replaced_if_an_earlier_run_made_it(self):
        before = self.files()
        for folder in ("own", "library", "library/inside", "."):
            with self.subTest(folder=folder), self.assertRaises(PermissionError):
                Own.copied(self.folder / "library", self.folder / folder)
        self.assertEqual(self.files(), before)
        for _ in range(2):  # the second time in place of the first copy
            Own.copied(self.folder / "library", self.folder / "copy").write("Slot.btrc", "changed")
        self.assertEqual({**before, "copy/Slot.btrc": "changed", f"copy/{MARK}": ""}, self.files())

    def test_an_error_in_a_library_deletes_nothing(self):
        """The compile error names a file of the library, by a path that leads out of the package and out of its copy."""
        store = self.folder / "store"
        package = self.folder / "repository/tests/packages/Some"
        for file in (package / "Some.btrc", self.folder / "repository/stdlib/Slot.btrc", store / "stdlib/Slot.btrc"):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("text")
        before = self.files()

        class Phone:
            name, target = "phone", "ios"

            def built(self, folder: Path) -> Path:
                raise RuntimeError("../../../stdlib/Slot.btrc:3:1: error E0101: no such name\nSome.btrc:1:1: error E0102: another")

        with mock.patch.dict(os.environ, {"BTRC_DEVICES_STORE": str(store)}), self.assertRaisesRegex(RuntimeError, "Slot.btrc:3:1: error E0101"):
            build(Phone(), package)
        self.assertEqual(self.files(), before)

    def test_only_one_file_of_the_tools_deletes_or_overwrites(self):
        for file in (ROOT / "tests/packages").glob("*.py"):
            if file.name != "own.py":
                self.assertNotRegex(file.read_text(), r"\bshutil\.\w+\(|\.(unlink|rmdir|write_text|write_bytes|rename|touch)\(|os\.(remove|unlink|rename|replace)\(", file.name)


if __name__ == "__main__":
    unittest.main()
