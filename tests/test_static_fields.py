"""Static fields that are made when a program first uses them, because their values are no data.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_static_fields
"""

import unittest

from btrc.build import build
from test_fixed_arrays import Programs


class FirstUse(Programs):
    def test_realtime_code_cannot_wait_for_a_field(self):
        self.reports("""class Table { public static Vector<i32> all = [1, 2]; }
@realtime i64 count() { return Table.all.length; }
void main() {}
""", ["Main.btrc:2:37: E0136: 'count' forbids 'throws', reached 'throws' via count > Table.all > Vector.push",
      "Main.btrc:2:37: E0136: 'count' forbids 'allocates', reached 'allocates' via count > Table.all",
      "Main.btrc:2:37: E0136: 'count' forbids 'blocks', reached 'blocks' via count > Table.all: 'Table.all' is made when it's first used, "
      "and another thread may be making it then: read it before, and give this code the object in a variable or a field"])

    def test_a_field_that_needs_itself_is_an_error(self):
        self.reports("""class Names { public static Vector<string> all = [Table.first()]; public static i64 count() { return Names.all.length; } }
class Table { public static Vector<i64> all = [Names.count()]; public static string first() { return f"{Table.all[0]}"; } }
class Alone { public static Vector<i64> all = [Alone.count()]; public static i64 count() { return Alone.all.length; } }
void main() {}
""", ["Main.btrc:1:51: E0136: 'Names.all' needs itself: Table.first > Table.all > Names.count > Names.all",
      "Main.btrc:2:48: E0136: 'Table.all' needs itself: Names.count > Names.all > Table.first > Table.all",
      "Main.btrc:3:48: E0136: 'Alone.all' needs itself: Alone.count > Alone.all"])

    def test_a_build_says_that_a_constant_needs_itself(self):
        """The C compiler refuses the constants too, and can be first. The other cases are in tests/packages/LanguageErrors."""
        name = f"Arrays{self.made + 1}"
        package = self.package({"Main.btrc": f"import {name}.Other;\npublic const i32 A = B + 1;\nvoid main() {{ Console.print(A); }}\n",
                                "Other.btrc": f"import {name}.Main;\npublic const i32 B = A;\n"})
        self.assertEqual(build(package, self.folder / "store").diagnostics,
                         ["Main.btrc:2:8: error E0136: 'A' needs itself: B > A", "Other.btrc:2:8: error E0136: 'B' needs itself: A > B"])

    def test_a_class_with_type_parameters_has_no_static_field(self):
        why = "is one value for the whole program, and 'Box' has type parameters: put it in a type without them"
        self.reports("""class Box<T> { public static i64 count = 3; public i64 length() { return Box.count; } }
class Unread<T> { public static const i64 SIZE = 3; }
void main() {}
""", [f"Main.btrc:1:23: E0118: 'count' {why}", f"Main.btrc:1:78: E0118: 'count' {why}",
      f"Main.btrc:2:26: E0118: 'SIZE' {why.replace('Box', 'Unread')}"])


if __name__ == "__main__":
    unittest.main()
