"""What an edit of a program builds again, and helpers for other tests. What programs print and which errors wrong ones get
is in tests/packages/Language, LanguageErrors and LanguageErrorsWithoutCore. test_language_files.py has what the language's own files can declare.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_build import HELLO, ROOT, Workspace

GEOMETRY = "import Hello.Geometry;\n\n"  # with this before `main`, the first line of its body is line 4


class Case(unittest.TestCase):
    """Builds programs in a cache the whole class shares, so a module that many tests leave alone
    is compiled once."""

    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory(prefix="btrc-test-")
        cls.addClassCleanup(directory.cleanup)
        cls.store = Path(directory.name)

    def workspace(self, corpus: str = "Hello") -> Workspace:
        return Workspace(self, corpus, store=self.store)

    def program(self, lines: tuple, before: str, corpus: str, modules: dict) -> Workspace:
        workspace = self.workspace(corpus)
        for name, text in modules.items():
            workspace.write(f"{name}.btrc", text)
        workspace.main(*lines, before=before)
        return workspace

    def prints(self, expected: list[str], *lines: str, before: str = GEOMETRY, corpus: str = "Hello",
               **modules: str) -> Workspace:
        """Builds a program whose `main` has these lines, after `before`, and checks what it prints."""
        workspace = self.program(lines, before, corpus, modules)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), expected)
        return workspace

    def leaves(self, expected: list[str], *lines: str, printed: list[str] = (), before: str = "", corpus: str = "Gallery",
               **modules: str) -> None:
        """Builds a program for debugging and checks which objects it leaves that keep each other: for each kind of ring one
        line that names it and one that says what ends it. Without any, the program ends like every other."""
        workspace = self.program(lines, before, corpus, modules)
        result = workspace.build(profile="debug")
        self.assertEqual(result.diagnostics, [])
        ran = subprocess.run([result.executable], capture_output=True, text=True, timeout=60,
                             env={**os.environ, "BTRC_REPORT": "fail"})
        headline, *said = [line.strip() for line in ran.stderr.splitlines()] or [""]
        self.assertEqual((ran.stdout.splitlines(), said, headline, ran.returncode), (
            [*printed], expected, "btrc: these objects are never freed, because they keep each other:" if expected else "",
            1 if expected else 0))

    def reports(self, expected: str, *lines: str, before: str = GEOMETRY, corpus: str = "Hello", **modules: str) -> None:
        """Builds a program whose `main` has these lines, after `before`, and checks the one error
        it gets. btrc reports it, so the C compiler never sees the program."""
        result = self.program(lines, before, corpus, modules).build()
        self.assertIsNone(result.executable)
        self.assertEqual(result.diagnostics, [expected])


class Programs(Case):
    def test_a_module_of_only_imports_is_not_compiled(self):
        # C refuses a file with no declaration in it.
        workspace = self.workspace()
        workspace.write("Other.btrc", GEOMETRY)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertNotIn("compile Hello.Other", result.ran())
        self.assertEqual(workspace.output(result), HELLO)


class Statements(Case):
    """Loops, the conditional and constants."""

    LIMITS = ("public const i64 MAX_TRACKS = 128;\nconst i32 HIDDEN = 3;\n"
              "public const i64 DOUBLE = MAX_TRACKS * 2 + HIDDEN;\npublic const f64 HALF = 0.5;\n"
              "public const bool ON = true;\npublic const u8 LETTER = 'a';\n")
    IMPORT = "import Hello.Limits;\n\n"

    def test_a_new_value_for_a_constant_checks_nothing_else(self):
        workspace = self.prints(["259"], "Console.print(DOUBLE);", before=self.IMPORT, Limits=self.LIMITS)
        workspace.edit("Limits.btrc", "128", "256")
        result = workspace.build()
        self.assertEqual(result.ran(), ["parse Hello.Limits", "check Hello.Limits.MAX_TRACKS", "compile Hello.Program",
                                        "link Hello"])
        self.assertEqual(workspace.output(result), ["515"])


class Generics(Case):
    LARGER = ("\n/// The larger of two numbers.\n"
              "public T larger<T : integer>(T lhs, T rhs) {\n\tif (lhs > rhs) {\n\t\treturn lhs;\n\t}\n\treturn rhs;\n}\n\n"
              "/// The largest of three, through `larger`.\n"
              "public T largest<T : integer>(T lhs, T rhs, T c) {\n\treturn larger(larger(lhs, rhs), c);\n}\n")
    START = ("i32 small = 3;", "i64 big = 3000000000;")

    def geometry(self, more: str = LARGER) -> dict[str, str]:
        """The Geometry module with generic functions added, which start on line 17."""
        return {"Geometry": (ROOT / "tests" / "corpus" / "Hello" / "Geometry.btrc").read_text() + more}

    def test_a_new_instance_checks_only_that_instance(self):
        workspace = Workspace(self)
        workspace.write("Geometry.btrc", self.geometry()["Geometry"])
        workspace.main(*self.START, "Console.print(larger(small, 7));", before=GEOMETRY)
        self.assertEqual(workspace.build().diagnostics, [])
        workspace.main(*self.START, "Console.print(larger(small, 7));", "Console.print(larger(big, 5));", before=GEOMETRY)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(result.ran(), ["parse Hello.Program", "check Hello.Geometry.larger<i64>",
                                        "check Hello.Program.main", "compile Hello.Geometry instances",
                                        "compile Hello.Program", "link Hello"])
        self.assertEqual(workspace.output(result), ["7", "3000000000"])

    def test_a_generic_function_with_an_error_has_no_instances(self):
        # The instance for i32 has no error of its own. It is neither checked nor compiled.
        workspace = Workspace(self)
        workspace.main("i32 small = 3;", "Console.print(broken(small));",
                       before="T broken<T : integer>(T a) {\n\ti32 b = a;\n\treturn a;\n}\n\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, ["Program.btrc:2:10: error E0103: expected i32, found T"])
        self.assertEqual([step for step in result.ran() if "<" in step or "instances" in step], [])


class Classes(Case):
    """Classes. Their objects are reference counted: each is destroyed when its last reference is
    dropped."""

    def test_a_method_is_checked_by_itself(self):
        workspace = Workspace(self, "Objects")
        self.assertEqual(workspace.build().diagnostics, [])
        workspace.edit("Counters.btrc", "\t\tself.count += self.step;", "\t\tself.count += self.step * 2;")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual([step for step in result.ran() if step.startswith("check")],
                         ["check Objects.Counters.Counter.add"])


class Errors(Case):
    """Every error says its file, line, column and code, and says what is wrong in the program's
    own terms."""

    def test_a_program_cant_supply_target_code_or_use_an_unknown_annotation(self):
        self.reports("Program.btrc:1:7: error E0001: expected a type, found '\"41 + 1\"'", "Console.print(f());",
                     before='@emit("41 + 1")\ni32 f() {\n\treturn 1;\n}\n\n')
        self.reports("Program.btrc:1:2: error E0101: unknown annotation '@bogus'", "Console.print(true);",
                     before="@bogus\nvoid f() {}\n")

    def test_a_program_has_one_main(self):
        workspace = self.workspace()
        workspace.write("Other.btrc", "void main() {\n\tConsole.print(true);\n}\n")
        self.assertEqual(workspace.build().diagnostics,
                         ["error E0113: a program has one `main`, and this one has 2: Other.btrc, Program.btrc"])
        # A second `main` in one file is reported where it is written, so the C compiler never sees two.
        workspace = self.workspace()
        workspace.main("Console.print(true);", before="void main() {\n\tConsole.print(false);\n}\n\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics,
                         ["Program.btrc:5:1: error E0113: a program has one `main`, and this is one more"])
        self.assertNotIn("compile Hello.Program", result.ran())


if __name__ == "__main__":
    unittest.main()
