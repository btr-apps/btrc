"""Static fields that are made when a program first uses them, because their values are no data.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_static_fields
"""

import unittest

from btrc.build import build
from test_fixed_arrays import Programs


class FirstUse(Programs):
    def test_a_build_says_that_a_constant_needs_itself(self):
        """The C compiler refuses the constants too, and can be first. The other cases are in tests/packages/LanguageErrors."""
        name = f"Arrays{self.made + 1}"
        package = self.package({"Main.btrc": f"import {name}.Other;\npublic const i32 A = B + 1;\nvoid main() {{ Console.print(A); }}\n",
                                "Other.btrc": f"import {name}.Main;\npublic const i32 B = A;\n"})
        self.assertEqual(build(package, self.folder / "store").diagnostics,
                         ["Main.btrc:2:8: error E0136: 'A' needs itself: B > A", "Other.btrc:2:8: error E0136: 'B' needs itself: A > B"])


if __name__ == "__main__":
    unittest.main()
