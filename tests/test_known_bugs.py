"""Known bugs. Each test is the smallest program that shows one, and says what should happen.

Every test is marked expectedFailure, so the tests pass while the bug is there and fail the day it
is fixed. The fix moves the test to test_language.py or test_build.py without the mark. The comment
on each mark is what happens today.
"""

import unittest

import test_language_files
from test_build import Workspace
from test_language import Case


class KnownBugs(Case):
    @unittest.expectedFailure  # E0900: the linker finds Hello__Geo___one twice
    def test_two_functions_never_get_the_same_name_in_c(self):
        self.prints(["1", "2"], "Console.print(_one());", "Console.print(one());",
                    before="import Hello.Geo;\nimport Hello.Geo_;\n\n",
                    Geo="public i32 _one() {\n\treturn 1;\n}\n", Geo_="public i32 one() {\n\treturn 2;\n}\n")

    @unittest.expectedFailure  # E0900: the check job fails, and names no file or line
    def test_an_expression_whose_type_is_no_type_is_an_error_where_it_is_written(self):
        # With a generic type of the language's own, `Pair<T>`: a pair of two calls that return nothing.
        files = test_language_files.LanguageFiles
        workspace = Workspace(self)
        folder = workspace.own_language()
        for name, text in (("btrc.btrd", files.PAIR), ("c.btrd", "".join(files.PAIR_C))):
            with (folder / name).open("a") as file:
                file.write(text)
        workspace.main("pair(Console.print(true), Console.print(true));")
        self.assertEqual(workspace.build().diagnostics,
                         ["Program.btrc:2:2: error E0102: 'pair of void' is no type: void has no values"])

    @unittest.expectedFailure  # every declaration is checked again, and every module compiled
    def test_a_comment_edit_in_the_language_checks_nothing_again(self):
        workspace = Workspace(self)
        language = workspace.own_language() / "btrc.btrd"
        workspace.build()
        language.write_text(language.read_text().replace("/// Negation.", "/// Negation of a number."))
        self.assertEqual([step for step in workspace.build().ran() if step.startswith("check ")], [])


if __name__ == "__main__":
    unittest.main()
