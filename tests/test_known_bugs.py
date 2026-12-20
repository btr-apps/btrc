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

    @unittest.expectedFailure  # the program builds, and the second `T` is the first
    def test_a_type_parameter_that_is_declared_twice_is_an_error(self):
        self.reports("Program.btrc:1:11: error E0111: 'T' is already declared in 'pick'", "i64 n = 5;",
                     "Console.print(pick(n, n));", before="T pick<T, T>(T a, T b) {\n\treturn a;\n}\n\n")

    @unittest.expectedFailure  # error E0103: expected an optional, found i64
    def test_a_value_goes_where_a_generic_function_takes_an_optional(self):
        self.prints(["5", "5", "2"], "i64 n = 5;", "i64? none = null;", "Console.print(orElse(n, n));",
                    "Console.print(orElse(none, n));", "Console.print(orElse(n, 2) - 3);",
                    before="T orElse<T>(T? value, T other) {\n\treturn value || other;\n}\n\n")

    @unittest.expectedFailure  # every declaration is checked again, and every module compiled
    def test_a_comment_edit_in_the_language_checks_nothing_again(self):
        workspace = Workspace(self)
        language = workspace.own_language() / "btrc.btrd"
        workspace.build()
        language.write_text(language.read_text().replace("/// Negation.", "/// Negation of a number."))
        self.assertEqual([step for step in workspace.build().ran() if step.startswith("check ")], [])


if __name__ == "__main__":
    unittest.main()
