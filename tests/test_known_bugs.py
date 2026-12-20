"""Known bugs. Each test is the smallest program that shows one, and says what should happen.

Every test is marked expectedFailure, so the tests pass while the bug is there and fail the day it
is fixed. The fix moves the test to test_language.py, test_build.py or a file next to them, without
the mark. The comment on each mark is what happens today.
"""

import unittest

from test_build import Workspace
from test_language import COUNTERS, Case


class KnownBugs(Case):
    @unittest.expectedFailure  # E0900: the linker finds Hello__Geo___one twice
    def test_two_functions_never_get_the_same_name_in_c(self):
        self.prints(["1", "2"], "Console.print(_one());", "Console.print(one());",
                    before="import Hello.Geo;\nimport Hello.Geo_;\n\n",
                    Geo="public i32 _one() {\n\treturn 1;\n}\n", Geo_="public i32 one() {\n\treturn 2;\n}\n")

    @unittest.expectedFailure  # E0900: the linker finds no main, since only the instance for Counter has the error
    def test_a_generic_function_cant_assign_a_parameter_that_can_be_an_object(self):
        other = "T other<T : object>(T a, T b) {\n\ta = b;\n\treturn a;\n}\n\n"
        self.reports("Program.btrc:4:2: error E0108: 'a' borrows its object from the caller, so it can't be "
                     "assigned; copy it into a variable first", "Counter c = other(Counter(1), Counter(5));",
                     before=COUNTERS + other, corpus="Objects")

    @unittest.expectedFailure  # every declaration is checked again, and every module compiled
    def test_a_comment_edit_in_the_language_checks_nothing_again(self):
        workspace = Workspace(self)
        language = workspace.own_language() / "btrc.btrd"
        workspace.build()
        language.write_text(language.read_text().replace("/// Negation.", "/// Negation of a number."))
        self.assertEqual([step for step in workspace.build().ran() if step.startswith("check ")], [])


if __name__ == "__main__":
    unittest.main()
