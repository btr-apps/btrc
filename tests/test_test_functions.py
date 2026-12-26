"""Tests for `@test` and `@tests()`: which functions can be one, what the list has, and which program has them."""

from __future__ import annotations

import unittest

from test_language import Case

SUITE = """
i64 answer() { return 42; }

@test void hasAnAnswer() { Console.print(f"{answer()}"); }

class SavedTest {
    string folder = "made";
    public SavedTest(i64 size = 1) {}
    ~SavedTest() { Console.print("cleaned up"); }

    @test(timeoutMs = 2000) void changesIt() { Console.print(self.folder); self.folder = "used"; }
    @test void isNew() { Console.print(self.folder); }
}
"""


class TestFunctions(Case):
    def test_the_list_has_every_test_of_the_package(self):
        self.prints(
            ["Suite.hasAnAnswer null Gallery.Suite:4 hasAnAnswer", "42",
             "Suite.SavedTest.changesIt 2000 Gallery.Suite:11 SavedTest.changesIt", "made", "cleaned up",
             "Suite.SavedTest.isNew null Gallery.Suite:12 SavedTest.isNew", "made", "cleaned up"],
            "for test in @tests() {",
            '    Console.print(f"{test.fullName} {test.timeoutMs} {test.at} {test.at.function}");',
            "    Function<void()> body = test.body;",
            "    body();",
            "}",
            before="", corpus="Gallery", Suite=SUITE)

    def test_a_program_that_lists_no_tests_has_none(self):
        workspace = self.prints(["0"], 'Console.print("0");', before="", corpus="Gallery", Suite=SUITE)
        self.assertNotIn("hasAnAnswer", workspace.c("Gallery.Suite"))
        self.assertNotIn("isNew", workspace.c("Gallery.Suite"))

    def test_a_package_without_tests_has_an_empty_list(self):
        self.prints(["0"], 'Console.print(f"{@tests().length}");', before="", corpus="Gallery")


if __name__ == "__main__":
    unittest.main()
