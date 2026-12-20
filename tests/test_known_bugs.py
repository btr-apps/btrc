"""Known bugs. Each test is the smallest program that shows one, and says what should happen.

Every test is marked expectedFailure, so the tests pass while the bug is there and fail the day it
is fixed. The fix moves the test to test_language.py, test_build.py or a file next to them, without
the mark. The comment on each mark is what happens today.
"""

import unittest

from test_build import Workspace
from test_language import Case


class KnownBugs(Case):
    @unittest.expectedFailure  # E0900: the linker finds Hello__Geo___one twice
    def test_two_functions_never_get_the_same_name_in_c(self):
        self.prints(["1", "2"], "Console.print(_one());", "Console.print(one());",
                    before="import Hello.Geo;\nimport Hello.Geo_;\n\n",
                    Geo="public i32 _one() {\n\treturn 1;\n}\n", Geo_="public i32 one() {\n\treturn 2;\n}\n")

    @unittest.expectedFailure  # every declaration is checked again, and every module compiled
    def test_a_comment_edit_in_the_language_checks_nothing_again(self):
        workspace = Workspace(self)
        language = workspace.own_language() / "btrc.btrd"
        workspace.build()
        language.write_text(language.read_text().replace("/// Negation.", "/// Negation of a number."))
        self.assertEqual([step for step in workspace.build().ran() if step.startswith("check ")], [])

    @unittest.expectedFailure  # E0900: the C compiler rejects each of these lines, and the function, with a warning
    def test_code_that_always_does_the_same_builds(self):
        self.prints(["true", "false", "false", "3"], "i32 small = 3;", "Console.print(small == small);",
                    "Console.print(small < 1 && small > 2);", "Console.print((small & 1) == 2);", "small = small;",
                    "Console.print(small);", before="void forever() {\n\tforever();\n}\n\n")

    @unittest.expectedFailure  # the instance for i32 has no error of its own, so it is checked and compiled
    def test_a_generic_function_with_an_error_has_no_instances(self):
        workspace = Workspace(self)
        workspace.main("i32 small = 3;", "Console.print(broken(small));",
                       before="T broken<T : integer>(T a) {\n\ti32 b = a;\n\treturn a;\n}\n\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, ["Program.btrc:2:10: error E0103: expected i32, found T"])
        self.assertEqual([step for step in result.ran() if "<" in step or "instances" in step], [])


if __name__ == "__main__":
    unittest.main()
