"""Known bugs. Each test is the smallest program that shows one, and says what should happen.

Every test is marked expectedFailure, so the tests pass while the bug is there and fail the day it
is fixed. The fix moves the test to test_language.py, test_build.py or a file next to them, without
the mark. The comment on each mark is what happens today.
"""

import unittest

from test_language import Case
from test_build import ROOT
from btrc import bind_pp, conventions, loader


class HeaderErrors(unittest.TestCase):
    @unittest.expectedFailure  # GCC can report a malformed header at the first synthetic macro probe.
    def test_an_unfinished_macro_call_is_a_header_error_with_or_without_requested_values(self):
        self.conventions = conventions.load_conventions(loader.load(ROOT / "spec"))
        for names in ([], ["LIMIT"]):
            source = bind_pp.Source(self.conventions["posix"], "#define LIMIT 1\n#define USE(x) x\nUSE(\n", names)
            self.assertIn("unterminated", source.error)


class KnownBugs(Case):
    @unittest.expectedFailure  # E0103: expected IIterable<i32>, found Vector<T>
    def test_a_list_in_a_call_takes_the_type_of_its_items_from_an_interface(self):
        self.prints(["3"], "Console.print(sum([1, 2]));", before="""i32 sum(IIterable<i32> items) {
    i32 all = 0;
    for each in items { all += each; }
    return all;
}
""", corpus="Gallery")


if __name__ == "__main__":
    unittest.main()
