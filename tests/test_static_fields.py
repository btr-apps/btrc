"""Static fields that are made when a program first uses them, because their values are no data.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_static_fields
"""

import subprocess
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

    def test_threads_whose_fields_need_each_other_do_not_wait_for_ever(self):
        """Only the method that replaces another one shows the ring, so it's found when the program runs."""
        result = build(self.package("""import Library.Core.Concurrency.Task;
import Library.Core.Time.Clock;

class Asked { public i64 value() { return 1; } }
class AskA extends Asked { public override i64 value() { return A.all.length; } }
class AskB extends Asked { public override i64 value() { return B.all.length; } }
class A { public static Vector<i64> all = [Both.ask(AskB())]; }
class B { public static Vector<i64> all = [Both.ask(AskA())]; }
class Both { public static i64 ask(Asked one) { Clock.sleepMillis(20); return one.value(); } }

void main() {
	Task<i64> one = spawn(() => { return A.all.length; });
	Task<i64> two = spawn(() => { return B.all.length; });
	Console.print(f"{one.join() + two.join()}");
}
"""), self.folder / "store")
        self.assertEqual(result.diagnostics, [])
        done = subprocess.run([result.executable], capture_output=True, text=True, timeout=30)
        said = set(done.stderr.splitlines())  # by one thread, or by both
        self.assertEqual((done.stdout, said, done.returncode),
                         ("", {"the static field 'all' needs its own value to be made"}, 1))

    def test_a_class_with_type_parameters_has_no_static_field(self):
        why = "is one value for the whole program, and 'Box' has type parameters: put it in a type without them"
        self.reports("""class Box<T> { public static i64 count = 3; public i64 length() { return Box.count; } }
class Unread<T> { public static const i64 SIZE = 3; }
void main() {}
""", [f"Main.btrc:1:23: E0118: 'count' {why}", f"Main.btrc:1:78: E0118: 'count' {why}",
      f"Main.btrc:2:26: E0118: 'SIZE' {why.replace('Box', 'Unread')}"])


if __name__ == "__main__":
    unittest.main()
