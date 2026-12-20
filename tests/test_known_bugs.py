"""Known bugs. Each test is the smallest program that shows one, and says what should happen.

Every test is marked expectedFailure, so the tests pass while the bug is there and fail the day it
is fixed. The fix moves the test to test_language.py or test_build.py without the mark. The comment
on each mark is what happens today.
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

    @unittest.expectedFailure  # E0120: 'next' is assigned before this runs, so it can't be read as checked here
    def test_an_expression_in_parentheses_can_test_a_variable_itself(self):
        # The first test makes the checker look at narrowed reads. The parentheses then refuse the second
        # one, whose read of `next` is narrowed by the test beside it, not by anything before it.
        self.prints(["5", "3"], "i64? next = 5;", "if (next != null) {", "\tConsole.print(next);", "}", "next = null;",
                    "i64 other = (next != null ? next : 3);", "Console.print(other);")

    @unittest.expectedFailure  # every declaration is checked again, and every module compiled
    def test_a_comment_edit_in_the_language_checks_nothing_again(self):
        workspace = Workspace(self)
        language = workspace.own_language() / "btrc.btrd"
        workspace.build()
        language.write_text(language.read_text().replace("/// Negation.", "/// Negation of a number."))
        self.assertEqual([step for step in workspace.build().ran() if step.startswith("check ")], [])


if __name__ == "__main__":
    unittest.main()
