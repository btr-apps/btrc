"""Known bugs. Each test is the smallest program that shows one, and says what should happen.

Every test is marked expectedFailure, so the tests pass while the bug is there and fail the day it
is fixed. The fix moves the test to test_language.py, test_build.py or a file next to them, without
the mark. The comment on each mark is what happens today.
"""

import unittest

from test_language import Case


class KnownBugs(Case):
    """Regression cases waiting for a fix."""


if __name__ == "__main__":
    unittest.main()
