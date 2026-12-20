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

    @unittest.expectedFailure  # every declaration is checked again, and every module compiled
    def test_a_comment_edit_in_the_language_checks_nothing_again(self):
        workspace = Workspace(self)
        language = workspace.own_language() / "btrc.btrd"
        workspace.build()
        language.write_text(language.read_text().replace("/// Negation.", "/// Negation of a number."))
        self.assertEqual([step for step in workspace.build().ran() if step.startswith("check ")], [])

    @unittest.expectedFailure  # E0900: the C compiler refuses the assignment to a constant
    def test_an_assignable_expression_that_follows_code_is_checked(self):
        # `target` follows a statement in this feature's pattern, so it is checked after the statement.
        workspace = self.workspace()
        folder = workspace.own_language()
        for name, added in (("btrc.btrd", '\n@core("after first store target;")\nStatement storeAfter<T : integer>('
                                          "Statement first, @assignable T target);\n"),
                            ("c.btrd", '\n@emit("{first}\\n{target} = 0;")\ncore storeAfter;\n')):
            with (folder / name).open("a") as file:
                file.write(added)
        workspace.main("const i32 b = 3;", "after i32 a = 1; store b;")
        self.assertEqual(workspace.build().diagnostics,
                         ["Program.btrc:3:25: error E0108: 'b' is a constant, so it can't be assigned"])


if __name__ == "__main__":
    unittest.main()
