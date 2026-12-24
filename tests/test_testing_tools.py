"""The test tools tell the truth: each check here is shown failing when what it checks is wrong or was never measured.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_testing_tools.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402

CORE = ("Library.Core", "Library.System", "Library.Testing")


class Programs(unittest.TestCase):
    """Writes packages into a temporary folder, and builds and runs them against one store."""

    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        cls.store = Path(cls.folder.name) / "store"

    def package(self, name: str, files: dict[str, str], uses: tuple[str, ...] = CORE) -> Path:
        folder = Path(self.folder.name) / self.id().rsplit(".", 1)[-1] / name
        folder.mkdir(parents=True)
        lines = [f'@path("{use}")\ndependency {Path(use).name};' if "/" in use else f"dependency {use};" for use in uses]
        (folder / "package.btrd").write_text("\n".join([f"package {name};", *lines]) + "\n")
        for file, text in files.items():
            (folder / file).write_text(text)
        return folder

    def lines(self, text: str, uses: tuple[str, ...] = CORE) -> list[str]:
        """What a program prints, once it built without an error and exited with 0."""
        made = build(self.package("Program", {"Program.btrc": text}, uses), self.store, jobs=2)
        self.assertEqual(made.diagnostics, [])
        ran = subprocess.run([made.executable], capture_output=True, text=True, timeout=60)
        self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
        return ran.stdout.splitlines()


class TestCommand(Programs):
    SUITE = """import Library.Testing.Expect;
import Library.Testing.TestRunner;

i32 main(Vector<string> args) {
	TestSuite suite = TestSuite("Sums")
		.add("adds", () => { Expect.equal(i64(1) + 1, 2); })
		.add("subtracts", () => { Expect.equal(i64(3) - 1, 1); });
	TestSummary summary = TestRunner().addSuite(suite).runAll(args.isEmpty ? "" : args[0]);
	Console.print(summary.toHumanSummary());
	return summary.allPassed ? 0 : 1;
}
"""

    def command(self, package: Path, *more: str) -> tuple[int, str]:
        ran = subprocess.run([sys.executable, "-B", "-m", "btrc.cli", "test", str(package), *more,
                              "--store", str(self.store)], capture_output=True, text=True, timeout=300,
                             env={**os.environ, "PYTHONPATH": str(ROOT / "engine" / "python")})
        return ran.returncode, ran.stdout + ran.stderr

    @unittest.expectedFailure  # Today: AttributeError, 'Declaration' object has no attribute 'annotation'.
    def test_a_package_with_dependencies_and_doc_samples(self):
        self.package("Greeter", {"Greeter.btrc": 'public string greet(string name) {\n\treturn f"hello {name}";\n}\n'}, ())
        sample = "/// A sample:\n///\n/// ```btrc\n/// import {0};\n/// Console.print({1});\n/// // expect: {2}\n/// ```\n"
        polite = self.package("Polite", {"Polite.btrc": "import Greeter.Greeter;\n" + sample.format(
            "Polite.Polite", 'politely("Ada")', "hello Ada, please") + 'public string politely(string name) {\n'
            '\treturn greet(name) + ", please";\n}\n' + sample.format(
            "Greeter.Greeter", 'greet("Ada")', "hello Ada") + "public i32 one() {\n\treturn 1;\n}\n"}, ("../Greeter",))
        self.assertEqual(self.command(polite), (0, ""))
        text = (polite / "Polite.btrc").read_text()
        (polite / "Polite.btrc").write_text(text.replace("hello Ada, please", "goodbye"))
        code, output = self.command(polite)
        self.assertEqual(code, 1)
        self.assertIn("Polite.btrc:4: doc sample failed", output)

    @unittest.expectedFailure  # Today: AttributeError here too; without it, only `executable exited with 1`.
    def test_a_failing_test_is_named(self):
        code, output = self.command(self.package("Sums", {"Program.btrc": self.SUITE}))
        self.assertEqual(code, 1)
        self.assertIn("[PASS] Sums.adds", output)
        self.assertIn("[FAIL] Sums.subtracts", output)
        self.assertIn("exit code 1", output)

    @unittest.expectedFailure  # Today: the command takes no filter, and `allPassed` is true when no test ran.
    def test_a_filter_that_matches_nothing_fails(self):
        sums = self.package("Sums", {"Program.btrc": self.SUITE})
        self.assertEqual(self.command(sums, "adds")[0], 0)
        code, output = self.command(sums, "multiplies")
        self.assertEqual(code, 1)
        self.assertIn("no test ran", output)

    @unittest.expectedFailure  # Today: exits with 0 and says nothing.
    def test_a_package_with_nothing_to_test_fails(self):
        code, output = self.command(self.package("Silent", {"Silent.btrc": "public i32 one() {\n\treturn 1;\n}\n"}, ()))
        self.assertEqual(code, 1)
        self.assertIn("nothing to test", output)


if __name__ == "__main__":
    unittest.main()
