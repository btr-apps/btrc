"""Known bugs. Each test is the smallest program that shows one, and says what should happen.

Every test is marked expectedFailure, so the tests pass while the bug is there and fail the day it
is fixed. The fix moves the test to test_language.py, test_build.py or a file next to them, without
the mark. The comment on each mark is what happens today.
"""

import unittest

from test_language import Case


class KnownBugs(Case):
    """Regression cases waiting for a fix."""

    @unittest.expectedFailure  # E0106: no '[' takes (Square, Triangle)
    def test_a_list_of_different_classes_has_the_expected_interface(self):
        self.prints(["7"], "Vector<IShape> shapes = [Square(), Triangle()];",
                    "Console.print(shapes[0].sides() + shapes[1].sides());", before="""
        interface IShape { i64 sides(); }
        class Square implements IShape { public i64 sides() { return 4; } }
        class Triangle implements IShape { public i64 sides() { return 3; } }
        """, corpus="Gallery")


if __name__ == "__main__":
    unittest.main()
