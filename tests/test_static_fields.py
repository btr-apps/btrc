"""Static fields that are made when a program first uses them, because their values are no data.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_static_fields
"""

import unittest

from btrc.build import build
from test_fixed_arrays import Programs


class FirstUse(Programs):
    def test_constants_that_need_themselves_are_an_error(self):
        files = {"Main.btrc": """import NAME.Other;
public const i32 A = B + 1;
const f64 C = C * 2.0;
const string D = E;
const string E = D;
class Row { public static const i64 a = Table.b; public static const i64 c = 2; }
struct Table { public static const i64 b = Row.c + Row.a; }
void main() { Console.print(A); }
""", "Other.btrc": "import NAME.Main;\npublic const i32 B = A;\n"}
        expected = [
            "Main.btrc:2:8: E0136: 'A' needs itself: B > A", "Main.btrc:3:1: E0136: 'C' needs itself: C",
            "Main.btrc:4:1: E0136: 'D' needs itself: E > D", "Main.btrc:5:1: E0136: 'E' needs itself: D > E",
            "Main.btrc:6:20: E0136: 'Row.a' needs itself: Table.b > Row.a",
            "Main.btrc:7:23: E0136: 'Table.b' needs itself: Row.a > Table.b",
            "Other.btrc:2:8: E0136: 'B' needs itself: A > B"]
        # A build says the same, though the C compiler refuses the constants too, and can be first.
        for check_only in (True, False):
            with self.subTest(check_only=check_only):
                name = f"Arrays{self.made + 1}"
                package = self.package({path: text.replace("NAME", name) for path, text in files.items()})
                result = build(package, self.folder / "store", check_only=check_only)
                self.assertEqual([each.replace("error ", "") for each in result.diagnostics], expected)
        self.prints("""const i32 A = B + C;
const i32 B = C * C;
const i32 C = 2;
class Row { public static const i32 a = A; public static const i32 b = Row.a + Table.c; }
struct Table { public static const i32 c = Row.a + 1; }
void main() { Console.print(f"{A} {Row.b} {Table.c}"); }
""", ["6 13 7"])


if __name__ == "__main__":
    unittest.main()
