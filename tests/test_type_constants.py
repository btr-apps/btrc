"""What a type knows about itself: `T.size`, `T.name`, `T.zero`, `T.min` and `T.max`.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import unittest

from test_language import Case


class TypeConstants(Case):
    def test_a_type_without_one_says_so(self):
        for before, message in (
                ("string f() { return string.max; }", "28: error E0101: 'string' has no member 'max'"),
                ("T f<T>(T a) { return T.max; }", "24: error E0101: 'T' has no member 'max'"),
                ("i64 f(i32 a) { return a.size; }", "25: error E0101: 'i32' has no member 'size'"),
                ("void f() { i32.max = 3; }", "15: error E0108: '=' needs an expression that can be assigned to")):
            with self.subTest(before=before):
                self.reports(f"Program.btrc:1:{message}", before=before, corpus="Gallery")


if __name__ == "__main__":
    unittest.main()
