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

    @unittest.expectedFailure  # each of these builds: the second word is ignored, and so is `public` on an import
    def test_a_declaration_says_once_who_can_use_it(self):
        twice = "a declaration says once who can use it, and '{}' says it again"
        for expected, before in (
                ("2:9: error E0122: " + twice.format("private"), "class Box {\n\tpublic private i32 n = 1;\n}\n\n"),
                ("2:10: error E0122: " + twice.format("public"), "class Box {\n\tprivate public i32 n = 1;\n}\n\n"),
                ("2:9: error E0122: " + twice.format("public"),
                 "class Box {\n\tpublic public i32 one() {\n\t\treturn 1;\n\t}\n}\n\n"),
                ("1:8: error E0122: " + twice.format("public"), "public public i32 one() {\n\treturn 1;\n}\n\n"),
                ("1:1: error E0122: 'public' is for a declaration with a name, which other code can use",
                 "public import Hello.Geometry;\n\n")):
            with self.subTest(before):
                self.reports(f"Program.btrc:{expected}", "Console.print(true);", before=before)


if __name__ == "__main__":
    unittest.main()
