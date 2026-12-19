"""End to end: build the Hello package, edit it the way people do, and check what reruns.

From the repository root:
    nix develop -c python3 -m unittest discover -s tests
"""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "compiler" / "python"))

from btrc.build import Result, build  # noqa: E402


class Workspace:
    """A private copy of a corpus package, with its own cache."""

    def __init__(self, test: unittest.TestCase, corpus: str = "Hello"):
        directory = tempfile.TemporaryDirectory(prefix="btrc-test-")
        test.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.package = self.root / corpus
        shutil.copytree(ROOT / "tests" / "corpus" / corpus, self.package)
        self.store = self.root / "store"
        self.language = ROOT / "language"

    def build(self, jobs: int = 1) -> Result:
        return build(self.package, self.store, jobs=jobs, language=self.language)

    def edit(self, name: str, old: str, new: str) -> None:
        path = self.package / name
        text = path.read_text()
        assert old in text, f"{old!r} isn't in {name}"
        path.write_text(text.replace(old, new, 1))

    def output(self, result: Result) -> list[str]:
        process = subprocess.run([str(result.executable)], capture_output=True, text=True, timeout=10, check=True)
        return process.stdout.splitlines()


class Incremental(unittest.TestCase):
    """After one full build, each kind of edit should rerun only the units it can affect."""

    def setUp(self):
        self.workspace = Workspace(self)
        self.first = self.workspace.build()
        self.assertEqual(self.first.diagnostics, [])

    def rebuild(self) -> list[str]:
        result = self.workspace.build()
        self.assertEqual(result.diagnostics, [])
        return result.ran()

    def test_program_prints_wrapping_arithmetic(self):
        self.assertEqual(self.workspace.output(self.first), ["385", "3000000000", "-2147483648"])

    def test_second_build_runs_nothing_and_reads_nothing(self):
        result = self.workspace.build()
        self.assertEqual(result.ran(), [])
        self.assertEqual(result.files_read, 0)

    def test_comment_edit_stops_after_parse(self):
        self.workspace.edit("Geometry.btrc", "//! Small integer helpers.", "//! Small integer helpers, edited.")
        self.assertEqual(self.rebuild(), ["parse Hello.Geometry"])

    def test_body_edit_reruns_one_function_and_its_module(self):
        self.workspace.edit("Geometry.btrc", "return x * x;", "return x * x * 1;")
        self.assertEqual(self.rebuild(), ["parse Hello.Geometry", "check Hello.Geometry.square",
                                          "compile Hello.Geometry", "link Hello"])

    def test_new_function_reaches_no_caller(self):
        self.workspace.edit("Geometry.btrc", "/// 1 + 4", "public i32 cube(i32 x) {\n\treturn x * x * x;\n}\n\n/// 1 + 4")
        self.assertEqual(self.rebuild(), ["parse Hello.Geometry", "check Hello.Geometry.cube",
                                          "compile Hello.Geometry", "link Hello"])

    def test_signature_change_reruns_only_functions_that_name_it(self):
        # Program.main calls sumOfSquares, not square, so it isn't checked again. The parameter's
        # name changes the C but not the object file, so the link is skipped too.
        self.workspace.edit("Geometry.btrc", "square(i32 x) {\n\treturn x * x;", "square(i32 value) {\n\treturn value * value;")
        self.assertEqual(self.rebuild(), ["parse Hello.Geometry", "check Hello.Geometry.square",
                                          "check Hello.Geometry.sumOfSquares", "compile Hello.Geometry"])


class Parallel(unittest.TestCase):
    def test_any_job_count_gives_the_same_c(self):
        serial, parallel = Workspace(self), Workspace(self)
        self.assertEqual(serial.build(jobs=1).diagnostics, [])
        result = parallel.build(jobs=4)
        self.assertEqual(result.diagnostics, [])
        names = sorted(path.name for path in (serial.package / "build" / "c").iterdir())
        self.assertEqual(names, ["Hello.Geometry.c", "Hello.Program.c"])
        for name in names:
            self.assertEqual((serial.package / "build" / "c" / name).read_bytes(),
                             (parallel.package / "build" / "c" / name).read_bytes())
        self.assertEqual(parallel.output(result), ["385", "3000000000", "-2147483648"])


class Declarative(unittest.TestCase):
    def test_an_operator_added_to_core_btrd_parses_checks_and_runs(self):
        workspace = Workspace(self)
        workspace.language = workspace.root / "language"
        shutil.copytree(ROOT / "language", workspace.language)
        with (workspace.language / "core.btrd").open("a") as core:
            core.write('\n/// Another spelling of "not equal", added by a test.\n'
                       '@core("a <> b", precedence = 4) @emit("({a} != {b})")\n'
                       'bool differ<T : integer>(T a, T b);\n')
        workspace.edit("Program.btrc", "void main() {",
                       "void main() {\n\ti32 one = 1;\n\ti32 two = 2;\n\tif (one <> two) {\n\t\tConsole.print(one);\n\t}")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result)[0], "1")


class Errors(unittest.TestCase):
    CASES = [
        ("i32 y = z;", "Program.btrc:2:10: error E0101: unknown name 'z'"),
        ("i32 y = 3000000000;", "Program.btrc:2:10: error E0105: 3000000000 doesn't fit in i32"),
        ("var y = 42;", "Program.btrc:2:10: error E0104:"),
        ("i32 y = true;", "Program.btrc:2:10: error E0103: expected i32, found bool"),
        ("bool b = true;\n\ti32 y = b + 1;", "Program.btrc:3:12: error E0106: no '+' takes (bool, a number)"),
        ("i32 y = ;", "Program.btrc:2:10: error E0001: expected an expression, found ';'"),
        ("Console.print(5);", "Program.btrc:2:10: error E0104:"),
        ("i32 y = cube(2);", "Program.btrc:2:10: error E0101: unknown name 'cube'"),
    ]

    def test_errors_name_the_place_and_the_problem(self):
        workspace = Workspace(self)
        for statement, expected in self.CASES:
            with self.subTest(statement):
                (workspace.package / "Program.btrc").write_text(f"void main() {{\n\t{statement}\n}}\n")
                result = workspace.build()
                self.assertEqual(len(result.diagnostics), 1, result.diagnostics)
                self.assertTrue(result.diagnostics[0].startswith(expected), result.diagnostics[0])


if __name__ == "__main__":
    unittest.main()
