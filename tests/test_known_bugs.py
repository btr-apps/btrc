"""Known bugs. Each test is the smallest program that shows one, and says what should happen.

Every test is marked expectedFailure, so the tests pass while the bug is there and fail the day it
is fixed. The fix moves the test to test_language.py, test_build.py or a file next to them, without
the mark. The comment on each mark is what happens today.
"""

import unittest

from test_c_structs import LINKED, LINKED_MANIFEST, Interop
from test_language import Case


class OwnedStructArray(Interop):
    @unittest.expectedFailure  # An empty array exposes its placeholder as an element.
    def test_an_empty_struct_array_has_no_first_element(self):
        self.prints(["0 0", "empty"], LINKED_MANIFEST, LINKED, """void main() {
	LkOpenInfo empty = LkOpenInfo(0);
	try { Console.print(empty[0].length); }
	catch (IndexError err) { Console.print(f"{err.index} {err.length}"); }
	try { empty.length = 1; }
	catch (PlatformError err) { Console.print("empty"); }
}
""")


class KnownBugs(Case):
    """Regression cases waiting for a fix."""


if __name__ == "__main__":
    unittest.main()
