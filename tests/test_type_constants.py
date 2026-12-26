"""What a type knows about itself: `T.size`, `T.name`, `T.zero`, `T.min` and `T.max`.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import unittest

from test_language import Case

BEFORE = """enum Color : u8 { Red, Green }
struct Pixel { f32 x; u8 y; }
class Box<T> { public T item; public Box(T item) { self.item = item; } public string label() { return f"a box of {T.name}, {T.size} bytes each"; } }
class Table<T : number> {
	public Table() {}
	public T low() { return T.zero; }
	public i64 bytes() { return T.size; }
	public string label() { return T.name; }
	public T most() { return T.max; }
	public T least() { return T.min; }
}
class Own { public static i64 size = 77; public static const string name = "mine"; public Own() {} }
class Given { public static i64 max = 31; public static string name() { return "called"; } public Given() {} }
string nameOf<T>(T value) { return T.name; }
T greatest<T : number>(Vector<T> list) { T most = T.min; for each in list { if (each > most) { most = each; } } return most; }
const i32 LIMIT = i32.max;
const i64 WIDTH = f64.size;"""


class TypeConstants(Case):
    def test_a_type_knows_its_limits_its_zero_its_size_and_its_name(self):
        self.prints(
            ["-128 127 0 255 -32768 32767 65535 -2147483648 2147483647 4294967295",
             "-9223372036854775808 9223372036854775807 0 18446744073709551615",
             "-3.4028235e+38 3.4028235e+38 -1.7976931348623157e+308 1.7976931348623157e+308 65504 -65504 "
             "3.3895313892515355e+38", "0 0 0 0", "4 8 1 8 16 1", "f32 Color Pixel f32x4 string mine 77",
             "a box of i32, 4 bytes each", "true true", "a box of Color, 1 bytes each",
             "0 4 f32 3.4028235e+38 -3.4028235e+38", "0 2 u16 65535 0", "31 called 8 Vector<i64> Box<bool> 0 0 0", "-3",
             "2147483647 8 true 3"],
            'Console.print(f"{i8.min} {i8.max} {u8.min} {u8.max} {i16.min} {i16.max} {u16.max} {i32.min} {i32.max} {u32.max}");',
            'Console.print(f"{i64.min} {i64.max} {u64.min} {u64.max}");',
            'Console.print(f"{f32.min} {f32.max} {f64.min} {f64.max} {f64(f16.max)} {f64(f16.min)} {f64(bf16.max)}");',
            'Console.print(f"{i8.zero} {f64.zero} {u64.zero} {f64(f16.zero)}");',
            'Console.print(f"{f32.size} {i64.size} {Color.size} {Pixel.size} {f32x4.size} {bool.size}");',
            'Console.print(f"{f32.name} {Color.name} {Pixel.name} {f32x4.name} {string.name} {Own.name} {Own.size}");',
            'Console.print(Box(i32(3)).label());',
            # tests/packages/Language/ReferenceTest.btrc knows how many bytes a reference takes on each system.
            'string each = f"{string.size} bytes each";',
            'Console.print(f"{Box("x").label() == f"a box of string, {each}"} {Box(Box(true)).label() == f"a box of Box<bool>, {each}"}");',
            'Console.print(Box(Color.Red).label());',
            'Table<f32> table = Table<f32>();',
            'Console.print(f"{table.low()} {table.bytes()} {table.label()} {table.most()} {table.least()}");',
            'Table<u16> small = Table<u16>();',
            'Console.print(f"{small.low()} {small.bytes()} {small.label()} {small.most()} {small.least()}");',
            'Console.print(f"{Given.max} {Given.name()} {Given.size} {nameOf([i64(1)])} {nameOf(Box(true))} {f32x4.zero.w} {i32x2.zero.x} {f32x4x4.zero[1].y}");',
            'Vector<i64> list = [-5, -3, -9];',
            'Console.print(greatest(list));',
            'Console.print(f"{LIMIT} {WIDTH} {i32.name == "i32"} {i32.name.length}");',
            before=BEFORE, corpus="Gallery")

    def test_a_type_without_one_says_so(self):
        for before, message in (
                ("string f() { return string.max; }", "28: error E0101: 'string' has no member 'max'"),
                ("T f<T>(T a) { return T.max; }", "24: error E0101: 'T' has no member 'max'"),
                ("i64 f(i32 a) { return a.size; }", "25: error E0101: 'i32' has no member 'size'"),
                ("void f() { i32.max = 3; }", "15: error E0108: '=' needs an expression that can be assigned to")):
            with self.subTest(before=before):
                self.reports(f"Program.btrc:1:{message}", before=before, corpus="Gallery")

    def test_a_static_field_of_the_type_that_a_type_extends(self):
        self.prints(["78", "78", "5"], "Heir.count += 1;", "Console.print(Heir.count);", "Console.print(Own.count);",
                    "Console.print(Heir.MOST);",
                    before="class Own {\n\tpublic static i64 count = 77;\n\tpublic static const i64 MOST = 5;\n"
                           "\tpublic Own() {}\n}\nclass Heir extends Own {\n\tpublic Heir() { super(); }\n}",
                    corpus="Gallery")


if __name__ == "__main__":
    unittest.main()
