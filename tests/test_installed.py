"""An installed btrc knows the standard library before anybody has built with it: the graph of a check of its packages is in
a store beside it, and the first check of a package begins with that graph.

From the repository root:
    nix develop -c python3 -B -m unittest tests.test_installed
"""

from __future__ import annotations

import collections
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from manifests import manifest
from test_build import build

from btrc import ide, installed

PROGRAM = """import Hello.Numbers;

void main() {
	Vector<i64> all = [1, 2, 3];
	Console.print(f"{twice(all[1])} {all.length}");
}
"""
NUMBERS = "public i64 twice(i64 of) {\n\treturn of * 2;\n}\n"


class Installed(unittest.TestCase):
    """All tests use one graph of the package Core."""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(prefix="btrc-installed-")
        cls.addClassCleanup(folder.cleanup)
        cls.library = Path(folder.name).resolve() / "library"
        said = installed.make(os.path.join(folder.name, "work"), str(cls.library), packages=("Library.Core",))
        assert not said, said

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="btrc-test-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.package = self.root / "Hello"
        self.package.mkdir()
        self.write("btrc.toml", manifest("Hello", "Library.Core"))
        self.write("Program.btrc", PROGRAM)
        self.write("Numbers.btrc", NUMBERS)
        self.use(self.library)

    def use(self, library: Path | None) -> None:
        environment = mock.patch.dict(os.environ, {"BTRC_SHARED_STORE": str(library or "")})
        environment.start()
        self.addCleanup(environment.stop)

    def write(self, name: str, text: str) -> None:
        (self.package / name).write_text(text)

    def check(self, store: str = "store"):
        """The errors of a check, and how many jobs of each kind it ran."""
        made = build(self.package, self.root / store, check_only=True)
        return made.diagnostics, collections.Counter(each.stage for each in made.steps if each.ran)

    def test_the_first_check_does_what_is_the_programs_own(self):
        said, ran = self.check()
        self.assertEqual([], said)
        self.assertEqual(2, ran["parse"], ran)
        self.assertLessEqual(ran["check"], 4, "both functions, and what no package had with these types")

    def test_an_edit_after_the_first_check(self):
        """It has the errors that a check without the library's graph has, and the next edit has none."""
        self.check()
        for numbers, program in ((NUMBERS.replace("i64 of", "string of"), PROGRAM),
                                 (NUMBERS, PROGRAM.replace("all[1]", "all.first")), (NUMBERS, PROGRAM),
                                 (NUMBERS, PROGRAM.replace("all.length", "all.contains(2)"))):
            self.write("Numbers.btrc", numbers)
            self.write("Program.btrc", program)
            said, ran = self.check()
            self.assertLessEqual(ran["check"], 6, ran)
            with mock.patch.dict(os.environ, {"BTRC_SHARED_STORE": ""}):
                self.assertEqual(self.check("other")[0], said)

    def test_a_build_after_the_first_check_makes_the_same_program(self):
        self.check()
        made = build(self.package, self.root / "store")
        self.assertEqual([], made.diagnostics)
        program = Path(made.executable).read_bytes()
        with mock.patch.dict(os.environ, {"BTRC_SHARED_STORE": ""}):
            self.assertEqual(program, Path(build(self.package, self.root / "other").executable).read_bytes())

    def test_a_graph_that_is_damaged_or_gone_counts_as_none(self):
        """At the first check, and after it, when the state of the package still names it."""
        copied = self.root / "library"
        names = sorted(each.name for each in shutil.copytree(self.library / "graphs", copied / "graphs").iterdir())
        self.assertEqual(2, len(names), "what the graph is about, and its parts")
        self.use(copied)
        for name in names:
            whole = (copied / "graphs" / name).read_bytes()
            (copied / "graphs" / name).write_bytes(whole[:-len(whole) // 2] + bytes(len(whole) // 2))
            self.assertEqual([], self.check(f"without {name}")[0])
            (copied / "graphs" / name).write_bytes(whole)
            shutil.rmtree(self.package / "build", ignore_errors=True)
        self.assertEqual([], self.check("new")[0])
        shutil.rmtree(copied)
        self.write("Program.btrc", PROGRAM.replace("all.length", "all.contains(2)"))
        self.assertEqual([], self.check("new")[0])

    def test_an_editor_begins_with_the_graph(self):
        self.write("Program.btrc", PROGRAM.replace("all[1]", "missing"))
        editor = ide.IdeWorkspace(self.package, self.root / "store")
        self.addCleanup(editor.shutdown)
        self.assertEqual(["E0101"], [each["code"] for each in editor.diagnostics("Program.btrc")])
        editor.set_buffer("Program.btrc", PROGRAM)
        self.assertEqual([], editor.diagnostics("Program.btrc"))
        ran = collections.Counter(stage for stage, _, did in editor.prog.engine.steps if did)
        self.assertLessEqual(ran["check"], 4, ran)


if __name__ == "__main__":
    unittest.main()
