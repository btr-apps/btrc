"""The language, end to end: programs that build and what they print, and the error a wrong
program gets. test_language_files.py has what the language's own files can declare.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import tempfile
import unittest
from pathlib import Path

from test_build import HELLO, ROOT, Workspace

GEOMETRY = "import Hello.Geometry;\n\n"  # with this before `main`, the first line of its body is line 4
COUNTERS = "import Objects.Counters;\n\n"
OBJECTS = ["3", "0", "1", "2", "2", "3", "10", "20", "30", "31", "true", "22", "3"]  # what the Objects package prints

GEOMETRY_C = """// Hello.Geometry, written by btrc. Don't edit.

#include <stdint.h>

int32_t Hello__Geometry__square(int32_t x);
int32_t Hello__Geometry__sumOfSquares(int32_t n);

int32_t Hello__Geometry__square(int32_t x) {
	return (int32_t)((uint32_t)x * (uint32_t)x);
}

int32_t Hello__Geometry__sumOfSquares(int32_t n) {
	int32_t total = 0;
	{
		int32_t i = 1;
		for (; i <= n; i = (int32_t)((uint32_t)i + (uint32_t)1)) {
			total = (int32_t)((uint32_t)total + (uint32_t)Hello__Geometry__square(i));
		}
	}
	return total;
}
"""


class Case(unittest.TestCase):
    """Builds programs in a cache the whole class shares, so a module that many tests leave alone
    is compiled once."""

    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory(prefix="btrc-test-")
        cls.addClassCleanup(directory.cleanup)
        cls.store = Path(directory.name)

    def workspace(self, corpus: str = "Hello") -> Workspace:
        return Workspace(self, corpus, store=self.store)

    def program(self, lines: tuple, before: str, corpus: str, modules: dict) -> Workspace:
        workspace = self.workspace(corpus)
        for name, text in modules.items():
            workspace.write(f"{name}.btrc", text)
        workspace.main(*lines, before=before)
        return workspace

    def prints(self, expected: list[str], *lines: str, before: str = GEOMETRY, corpus: str = "Hello",
               **modules: str) -> Workspace:
        """Builds a program whose `main` has these lines, after `before`, and checks what it prints."""
        workspace = self.program(lines, before, corpus, modules)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), expected)
        return workspace

    def reports(self, expected: str, *lines: str, before: str = GEOMETRY, corpus: str = "Hello", **modules: str) -> None:
        """Builds a program whose `main` has these lines, after `before`, and checks the one error
        it gets. btrc reports it, so the C compiler never sees the program."""
        result = self.program(lines, before, corpus, modules).build()
        self.assertIsNone(result.executable)
        self.assertEqual(result.diagnostics, [expected])


class Programs(Case):
    def test_c_is_written_from_the_templates(self):
        workspace = self.workspace()
        self.assertEqual(workspace.build().diagnostics, [])
        self.assertEqual(workspace.c("Hello.Geometry"), GEOMETRY_C)

    def test_an_operator_gets_parentheses_only_where_c_needs_them_or_clang_asks_for_them(self):
        workspace = self.prints(["1", "2", "false", "0", "true", "true", "5"],
                                "bool a = true;", "bool b = false;", "i32 x = 1;", "i32 y = 2;",
                                "if (a && b || x < y) {", "\tConsole.print(x);", "}",
                                "if ((a || b) && !(x == y)) {", "\tConsole.print(y);", "}",
                                "if (x < y == y < x) {", "\tConsole.print(a);", "}",
                                "Console.print(a && b || !a);", "Console.print(x - (y - x));",
                                "Console.print(x < 3 && x < 4 && (x < 5 && x < 6));", "Console.print(!(x < 1) && !!a);",
                                "Console.print(-(x - 5) * x - -x);")
        program = workspace.c("Hello.Program")
        self.assertIn("\tif ((a && b) || x < y) {\n", program)
        self.assertIn("\tif ((a || b) && !(x == y)) {\n", program)
        self.assertIn("\tif (x < y == y < x) {\n", program)
        self.assertIn('puts((a && b) || !a ? "true" : "false");', program)
        self.assertIn('puts(x < 3 && x < 4 && x < 5 && x < 6 ? "true" : "false");', program)
        # An operator right before itself gets parentheses too, so the two can't be read as one symbol.
        self.assertIn('puts(!(x < 1) && !(!a) ? "true" : "false");', program)

    def test_a_number_has_the_type_its_context_expects(self):
        self.prints(["2147483648", "-2147483648"], "i64 big = 2147483647;", "Console.print(big + 1);",
                    "i32 small = 2147483647;", "Console.print(small + 1);")
        self.prints(["5", "2.5", "255"], "var count = i64(5);", "Console.print(count);", "Console.print(f32(2.5));",
                    "var byte = u8(255);", "Console.print(byte);")

    def test_a_for_loop_has_its_own_variable(self):
        self.prints(["10", "9", "8", "3"], "i32 total = 0;",
                    "for (i32 i = 0; i < 3; i += 1) {", "\tfor (i32 j = 0; j < i; j += 1) {", "\t\ttotal += 1;", "\t}", "}",
                    "for (i32 i = 10; i > 7; i -= 1) {", "\tConsole.print(i);", "}", "Console.print(total);")

    def test_a_block_has_its_own_variables(self):
        workspace = self.prints(["11", "1"], "i32 x = 1;", "{", "\ti32 x = x + 10;", "\tConsole.print(x);", "}",
                                "Console.print(x);")
        self.assertIn("int32_t x__2 = (int32_t)((uint32_t)x + (uint32_t)10);", workspace.c("Hello.Program"))
        self.prints(["2"], "{", "\t{", "\t\ti32 x = 1;", "\t}", "}", "i32 x = 2;", "Console.print(x);")
        self.prints(["5"], "{", "\tfor (i32 i = 0; i < 1; i += 1) {", "\t}", "}", "i32 i = 5;", "Console.print(i);")

    def test_a_name_that_c_reserves_is_written_with_a_number(self):
        workspace = self.prints(["10", "true"], "i32 int = 1;", "i32 printf = 2;", "i32 EOF = 3;", "i32 puts = 4;",
                                "Console.print(int + printf + EOF + puts);", "Console.print(true);")
        for name in ("int__1", "printf__1", "EOF__1", "puts__1"):
            self.assertIn(f"int32_t {name} = ", workspace.c("Hello.Program"))

    def test_a_function_can_return_from_every_branch_or_from_a_block(self):
        self.prints(["1"], "Console.print(f(true));",
                    before="i32 f(bool b) {\n\tif (b) {\n\t\treturn 1;\n\t} else {\n\t\treturn 2;\n\t}\n}\n\n")
        self.prints(["1"], "Console.print(f());", before="i32 f() {\n\t{\n\t\treturn 1;\n\t}\n}\n\n")

    def test_a_module_of_only_imports_is_not_compiled(self):
        # C refuses a file with no declaration in it.
        workspace = self.workspace()
        workspace.write("Other.btrc", GEOMETRY)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertNotIn("compile Hello.Other", result.ran())
        self.assertEqual(workspace.output(result), HELLO)

    def test_modules_with_similar_names_get_different_names_in_c(self):
        self.prints(["1", "2"], "Console.print(x_one());", "Console.print(one());",
                    before="import Hello.Geo;\nimport Hello.Geo_x;\n\n",
                    Geo="public i32 x_one() {\n\treturn 1;\n}\n", Geo_x="public i32 one() {\n\treturn 2;\n}\n")


class Numbers(Case):
    """Numbers. Every type says its size, a number written in a program takes the type its context
    expects, a narrower number widens by itself, and narrowing is written out."""

    def test_each_integer_type_holds_its_range_and_wraps_past_it(self):
        self.prints(["-128", "-128", "0", "-32768", "-32768", "0", "-2147483648", "-2147483648", "0",
                     "-9223372036854775808", "-9223372036854775808", "0"],
                    "i8 a = -128;", "Console.print(a);", "i8 b = 127;", "Console.print(b + 1);",
                    "u8 c = 255;", "Console.print(c + 1);",
                    "i16 d = -32768;", "Console.print(d);", "i16 e = 32767;", "Console.print(e + 1);",
                    "u16 f = 65535;", "Console.print(f + 1);",
                    "i32 g = -2147483648;", "Console.print(g);", "i32 h = 2147483647;", "Console.print(h + 1);",
                    "u32 i = 4294967295;", "Console.print(i + 1);",
                    "i64 j = -9223372036854775808;", "Console.print(j);", "i64 k = 9223372036854775807;",
                    "Console.print(k + 1);", "u64 l = 18446744073709551615;", "Console.print(l + 1);")
        # Math on a type narrower than C's `int` wraps at the type's own size.
        self.prints(["1", "-128", "0", "144"], "u16 a = 65535;", "Console.print(a * a);", "i8 b = -128;",
                    "Console.print(-b);", "Console.print(b - b);", "u8 c = 200;", "u8 d = 156;", "Console.print(c - d + c + d);")

    def test_a_number_is_written_in_decimal_hexadecimal_binary_or_octal(self):
        self.prints(["255", "5", "15", "97", "10", "39", "1500", "0.001", "18446744073709551615"],
                    "i32 a = 0xFF;", "Console.print(a);", "i32 b = 0b101;", "Console.print(b);", "i32 c = 0o17;",
                    "Console.print(c);", "u8 d = 'a';", "Console.print(d);", "u8 e = '\\n';", "Console.print(e);",
                    "u8 f = '\\'';", "Console.print(f);", "f64 g = 1.5e3;", "Console.print(g);", "f64 h = 1e-3;",
                    "Console.print(h);", "u64 i = 0xFFFFFFFFFFFFFFFF;", "Console.print(i);")

    def test_a_floating_point_number_prints_with_the_fewest_digits_that_read_back(self):
        self.prints(["0.1", "0.30000000000000004", "0.1", "0.3", "3", "1e+300", "inf", "-inf", "nan",
                     "0.3333333333333333", "0.33333334", "-2.5"],
                    "f64 a = 0.1;", "Console.print(a);", "Console.print(a + 0.2);", "f32 b = 0.1;", "Console.print(b);",
                    "Console.print(b + 0.2);", "f32 c = 3;", "Console.print(c);", "f64 d = 1e300;", "Console.print(d);",
                    "Console.print(d * d);", "Console.print(-d * d);", "Console.print(d * d - d * d);",
                    "Console.print(1.0 / (a + 2.9));", "f32 e = 3.0;", "Console.print(1.0 / e);", "Console.print(-2.5 * a / a);")

    def test_a_narrower_number_widens_by_itself(self):
        before = "i64 twice(i64 n) {\n\treturn n * 2;\n}\n\nf64 half(i32 n) {\n\treturn n;\n}\n\n"
        workspace = self.prints(["3000000001", "201", "200.5", "0.75", "true", "false", "6", "400", "7", "7", "7.5"],
                                "i32 a = 1;", "i64 b = 3000000000;", "u8 c = 200;", "f32 d = 0.5;", "f64 e = 0.25;",
                                "Console.print(a + b);", "Console.print(c + a);", "Console.print(c + d);",
                                "Console.print(d + e);", "Console.print(b > a);", "Console.print(c < a);",
                                "Console.print(twice(a + 2));", "Console.print(twice(c));", "b = a + 6;",
                                "Console.print(b);", "Console.print(half(7));", "e = d;", "e += 7;", "Console.print(e);",
                                before=before)
        program = workspace.c("Hello.Program")
        self.assertIn("(int64_t)((uint64_t)(int64_t)a + (uint64_t)b)", program)
        self.assertIn("\treturn (double)n;\n", program)
        self.assertIn("\te = (double)d;\n", program)

    def test_a_number_is_never_narrowed_by_itself(self):
        start = ("i32 small = 1;", "i64 big = 2;", "u32 positive = 3;", "f32 single = 0.5;", "f64 double = 0.5;")
        for line, expected in [
                ("small = big;", "9:8: error E0106: no '=' takes (i32, i64)"),
                ("i32 x = big;", "9:10: error E0103: expected i32, found i64"),
                ("single = double;", "9:9: error E0106: no '=' takes (f32, f64)"),
                # An i64 has values that an f64 can't hold exactly, and an i32 has ones that an f32 can't.
                ("double = big;", "9:9: error E0106: no '=' takes (f64, i64)"),
                ("single = small;", "9:9: error E0106: no '=' takes (f32, i32)"),
                ("Console.print(big + double);", "9:20: error E0106: no '+' takes (i64, f64)"),
                # Neither of an i32 and a u32 holds every value of the other.
                ("Console.print(small + positive);", "9:22: error E0106: no '+' takes (i32, u32)"),
                ("Console.print(small < positive);", "9:22: error E0106: no '<' takes (i32, u32)"),
                ("small += big;", "9:8: error E0106: no '+=' takes (i32, i64)"),
                ("Console.print(square(big));", "9:23: error E0103: expected i32, found i64")]:
            with self.subTest(line):
                self.reports(f"Program.btrc:{expected}", *start, line)

    def test_narrowing_is_written_out(self):
        # Between integers it wraps around. From a floating-point number it drops the fraction and
        # stops at the type's lowest and highest value, and what is not a number gives 0.
        workspace = self.prints(["44", "44", "-1", "3", "-3", "127", "0", "9223372036854775807", "-9223372036854775808",
                                 "0", "300", "0.5", "4000000000", "18446744073709551615"],
                                "i64 wide = 300;", "Console.print(u8(wide));", "Console.print(i8(wide));",
                                "u32 all = 0xFFFFFFFF;", "Console.print(i32(all));", "f64 x = 3.99;",
                                "Console.print(i32(x));", "Console.print(i32(-x));", "Console.print(i8(x * 1000.0));",
                                "Console.print(u8(-x));", "Console.print(i64(x * 1e300));",
                                "Console.print(i64(-x * 1e300));", "Console.print(i32(x * 1e300 * 1e300 - x * 1e300 * 1e300));",
                                "Console.print(f32(wide));", "Console.print(f32(0.5 + x - x));",
                                "Console.print(i64(u32(4000000000)));", "i32 minus = -1;", "Console.print(u64(minus));")
        # What narrowing from a floating-point number needs in C is written once in the file.
        self.assertEqual(workspace.c("Hello.Program").count("static inline int32_t btrc__to__int32_t(double value) {"), 1)
        self.reports("Program.btrc:4:10: error E0106: no 'i32' takes (bool)", "i32 a = i32(true);")
        self.reports("Program.btrc:4:10: error E0106: no 'i32' takes (a number, a number)", "i32 a = i32(1, 2);")
        self.reports("Program.btrc:5:11: error E0106: no 'bool' takes (i32)", "i32 a = 1;", "bool b = bool(a);")

    def test_bits_and_shifts(self):
        self.prints(["8", "14", "6", "-13", "48", "3", "-6", "15", "224", "15", "4611686018427387904", "9223372036854775808"],
                    "i32 a = 0b1100;", "i32 b = 0b1010;", "Console.print(a & b);", "Console.print(a | b);",
                    "Console.print(a ^ b);", "Console.print(~a);", "Console.print(a << 2);", "Console.print(a >> 2);",
                    "Console.print(-a >> 1);", "u8 c = 0xF0;", "Console.print(~c);", "Console.print(c << 1);",
                    "Console.print(c >> 4);", "i64 one = 1;", "Console.print(one << 62);", "u64 top = 1;",
                    "Console.print(top << 63);")
        # A shift uses the low bits of its count, so shifting an i32 by 33 shifts it by 1.
        self.prints(["24", "1", "-64"], "i32 a = 12;", "Console.print(a << 33);", "i64 one = 1;", "Console.print(one << 64);",
                    "i8 low = -128;", "Console.print(low >> 9);")
        self.reports("Program.btrc:5:16: error E0106: no '~' takes (f64)", "f64 a = 1.5;", "Console.print(~a);")
        self.reports("Program.btrc:6:18: error E0106: no '<<' takes (i32, f64)", "i32 a = 1;", "f64 b = 1.0;",
                     "Console.print(a << b);")
        self.reports("Program.btrc:4:18: error E0103: expected f64, found an integer", "f64 a = (1 + 2) & 3;")

    def test_an_operator_binds_as_tightly_as_its_precedence_says(self):
        # From tightest: `* /`, `+ -`, `<< >>`, `&`, `^`, `|`, comparisons, `== !=`, `&&`, `||`.
        workspace = self.prints(["true", "8", "1", "13", "true", "-3"], "i32 a = 12;", "i32 b = 10;",
                                "Console.print(a & b == 8);", "Console.print(1 + 1 << 2 + a - a);",
                                "Console.print(1 | 2 ^ 6 & b + a - a);", "Console.print(a | 1 & 3 + a - a);",
                                "Console.print(a >> 1 < b || a == b && a < b);", "Console.print(-1 - 1 - 1 + a - a);")
        program = workspace.c("Hello.Program")
        self.assertIn('puts((a & b) == 8 ? "true" : "false");', program)

    def test_compound_assignment(self):
        self.prints(["13", "2.5"], "i32 a = 12;", "a <<= 1;", "a |= 1;", "a &= 0xFF;", "a ^= 3;", "a >>= 1;",
                    "Console.print(a);", "f64 b = 10.0;", "b /= 4.0;", "Console.print(b);")

    def test_a_number_that_doesnt_fit_its_type_is_an_error(self):
        for line, expected in [
                ("i8 a = 128;", "4:9: error E0105: 128 doesn't fit in i8"),
                ("i8 a = -129;", "4:10: error E0105: -129 doesn't fit in i8"),
                ("u8 a = -1;", "4:10: error E0105: -1 doesn't fit in u8"),
                ("u64 a = 18446744073709551616;", "4:10: error E0105: 18446744073709551616 doesn't fit in u64"),
                ("i32 a = 0x80000000;", "4:10: error E0105: 0x80000000 doesn't fit in i32"),
                ("i32 a = 1.5;", "4:10: error E0105: 1.5 doesn't fit in i32"),
                ("i32 a = 1e3;", "4:10: error E0105: 1e3 doesn't fit in i32"),
                ("f32 a = 1e39;", "4:10: error E0105: 1e39 doesn't fit in f32"),
                # A whole number in a floating-point type is exact, or it is an error.
                ("f32 a = 16777217;", "4:10: error E0105: 16777217 doesn't fit in f32"),
                ("f64 a = 9007199254740993;", "4:10: error E0105: 9007199254740993 doesn't fit in f64"),
                ("u32 a = -0;", None), ("f32 a = 16777216;", None), ("f64 a = 9007199254740992;", None),
                ("f32 a = 0.1;", None), ("f64 a = -1.7976931348623157e308;", None)]:
            with self.subTest(line):
                if expected is None:
                    self.prints(["true"], line, "Console.print(true);")
                else:
                    self.reports(f"Program.btrc:{expected}", line)

    def test_unary_minus_is_for_numbers_that_have_a_sign(self):
        self.prints(["-5", "-0.5", "5"], "i32 a = 5;", "Console.print(-a);", "f64 b = 0.5;", "Console.print(-b);",
                    "Console.print(- -a);")
        self.reports("Program.btrc:5:16: error E0106: no '-' takes (u32)", "u32 a = 1;", "Console.print(-a);")
        self.reports("Program.btrc:5:18: error E0106: no '/' takes (i32, i32)", "i32 a = 1;", "Console.print(a / a);")


class Statements(Case):
    """Loops, the conditional and constants."""

    LIMITS = ("public const i64 MAX_TRACKS = 128;\nconst i32 HIDDEN = 3;\n"
              "public const i64 DOUBLE = MAX_TRACKS * 2 + HIDDEN;\npublic const f64 HALF = 0.5;\n"
              "public const bool ON = true;\npublic const u8 LETTER = 'a';\n")
    IMPORT = "import Hello.Limits;\n\n"

    def test_a_do_loop_runs_its_body_before_it_checks(self):
        self.prints(["1", "2", "3"], "i32 i = 0;", "do {", "\ti++;", "\tConsole.print(i);", "} while (i < 3);")
        self.reports("Program.btrc:6:11: error E0101: unknown name 'x'", "do {", "\ti32 x = 1;", "} while (x < 3);")

    def test_break_leaves_a_loop_and_continue_goes_on_with_its_next_round(self):
        self.prints(["1", "3", "4", "500"], "i32 i = 0;", "while (true) {", "\ti++;", "\tif (i == 2) {", "\t\tcontinue;",
                    "\t}", "\tif (i > 4) {", "\t\tbreak;", "\t}", "\tConsole.print(i);", "}", "Console.print(i * 100);")
        self.prints(["0", "10", "20"], "for (i32 i = 0; i < 3; i++) {", "\tfor (i32 j = 0; j < 3; j++) {",
                    "\t\tif (j == 1) {", "\t\t\tbreak;", "\t\t}", "\t\tConsole.print(i * 10 + j);", "\t}", "}")
        self.reports("Program.btrc:4:2: error E0117: 'break' is only for the body of a loop", "break;")
        self.reports("Program.btrc:5:3: error E0117: 'continue' is only for the body of a loop", "if (true) {",
                     "\tcontinue;", "}")

    def test_continue_in_a_for_loop_still_runs_the_step(self):
        workspace = self.prints(["0", "2", "3"], "for (i32 i = 0; i < 6; i++) {", "\tif (i == 1) {", "\t\tcontinue;",
                                "\t}", "\tif (i == 4) {", "\t\tbreak;", "\t}", "\tConsole.print(i);", "}")
        self.assertIn("\t\tfor (; i < 6; i = (int32_t)((uint32_t)i + (uint32_t)1)) {\n", workspace.c("Hello.Program"))
        self.prints(["5", "4", "3"], "i32 i = 5;", "for (; i > 2; i--) {", "\tConsole.print(i);", "}")

    def test_increment_and_decrement_stand_alone(self):
        self.prints(["-0.5", "2"], "f64 x = 0.5;", "x++;", "x--;", "x--;", "Console.print(x);", "i32 i = 0;", "i++;",
                    "i++;", "Console.print(i);")
        self.reports("Program.btrc:4:2: error E0108: '++' needs an expression that can be assigned to", "5++;")
        self.reports("Program.btrc:5:14: error E0106: no '+' takes (void, a number)", "i32 i = 0;", "i32 j = i++ + 1;")

    def test_a_conditional_is_one_of_two_values(self):
        self.prints(["3", "5", "2", "0.5", "false", "4"], "i32 a = 3;", "i64 b = 5;", "Console.print(a > 2 ? a : 7);",
                    "Console.print(a > 3 ? a : b);", "i32 d = a < 2 ? 1 : a < 4 ? 2 : 3;", "Console.print(d);",
                    "f64 c = a > 2 ? 0.5 : 1;", "Console.print(c);", "Console.print(true ? false : true);",
                    "Console.print(a > 2 && a < 9 ? a + 1 : a - 1);")
        self.reports("Program.btrc:5:22: error E0106: no '?' takes (bool, i32, bool)", "i32 a = 3;",
                     "Console.print(a > 2 ? a : true);")

    def test_a_constant_names_a_value_that_is_known_when_the_program_is_built(self):
        workspace = self.prints(["128", "259", "1.5", "true", "97", "-1", "1"], "Console.print(MAX_TRACKS);",
                                "Console.print(DOUBLE);", "Console.print(HALF * 3);", "Console.print(ON);",
                                "Console.print(LETTER);", "const i32 local = 4;", "Console.print(local + OWN);",
                                "i64 MAX_TRACKS = 1;", "Console.print(MAX_TRACKS);",
                                before=self.IMPORT + "const i32 OWN = -5;\n\n", Limits=self.LIMITS)
        self.assertIn("#define Hello__Limits__MAX_TRACKS ((int64_t)128)\n", workspace.c("Hello.Program"))
        self.assertIn("\tconst int32_t local = 4;\n", workspace.c("Hello.Program"))

    def test_a_constant_is_never_assigned(self):
        modules = {"before": self.IMPORT, "Limits": self.LIMITS}
        self.reports("Program.btrc:4:2: error E0108: 'MAX_TRACKS' is a constant, so it can't be assigned",
                     "MAX_TRACKS = 5;", **modules)
        self.reports("Program.btrc:5:2: error E0108: 'local' is a constant, so it can't be assigned",
                     "const i32 local = 4;", "local += 1;")
        self.reports("Program.btrc:4:16: error E0101: unknown name 'HIDDEN'", "Console.print(HIDDEN);", **modules)
        self.reports("Program.btrc:1:16: error E0105: 256 doesn't fit in u8", before="const u8 BIG = 256;\n\n")
        self.reports("Program.btrc:2:10: error E0111: 'BIG' is already declared in Hello.Program",
                     before="const u8 BIG = 25;\nconst u8 BIG = 26;\n\n")
        self.reports("Program.btrc:3:18: error E0118: the value of a module's constant is made of numbers, operators "
                     "and other constants", before="import Hello.Geometry;\n\nconst i32 AREA = square(3);\n\n")

    def test_a_new_value_for_a_constant_checks_nothing_else(self):
        workspace = self.prints(["259"], "Console.print(DOUBLE);", before=self.IMPORT, Limits=self.LIMITS)
        workspace.edit("Limits.btrc", "128", "256")
        result = workspace.build()
        self.assertEqual(result.ran(), ["parse Hello.Limits", "check Hello.Limits.MAX_TRACKS", "compile Hello.Program",
                                        "link Hello"])
        self.assertEqual(workspace.output(result), ["515"])


class Generics(Case):
    LARGER = ("\n/// The larger of two numbers.\n"
              "public T larger<T : integer>(T a, T b) {\n\tif (a > b) {\n\t\treturn a;\n\t}\n\treturn b;\n}\n\n"
              "/// The largest of three, through `larger`.\n"
              "public T largest<T : integer>(T a, T b, T c) {\n\treturn larger(larger(a, b), c);\n}\n")
    START = ("i32 small = 3;", "i64 big = 3000000000;")

    def geometry(self, more: str = LARGER) -> dict[str, str]:
        """The Geometry module with generic functions added, which start on line 17."""
        return {"Geometry": (ROOT / "tests" / "corpus" / "Hello" / "Geometry.btrc").read_text() + more}

    def test_a_generic_function_is_instantiated_for_each_type_it_is_called_with(self):
        workspace = self.prints(["7", "3000000000"], *self.START, "Console.print(larger(small, 7));",
                                "Console.print(largest(big, 5, 4));", **self.geometry())
        instances = (workspace.package / "build" / "c" / "instances" / "Hello.Geometry.c").read_text()
        definitions = [line for line in instances.splitlines() if line.endswith("{") and not line.startswith("\t")]
        # An instance has its types in its name: how many there are, then each one.
        self.assertEqual(definitions, ["int32_t Hello__Geometry__larger__1__i32__0(int32_t a, int32_t b) {",
                                       "int64_t Hello__Geometry__larger__1__i64__0(int64_t a, int64_t b) {",
                                       "int64_t Hello__Geometry__largest__1__i64__0(int64_t a, int64_t b, int64_t c) {"])
        self.assertNotIn("larger", workspace.c("Hello.Geometry"))

    def test_an_instance_that_two_modules_use_is_generated_once(self):
        other = "import Hello.Geometry;\n\npublic i32 atLeastOne(i32 x) {\n\treturn larger(x, 1);\n}\n"
        workspace = self.prints(["7"], *self.START, "Console.print(larger(small, 7));", Other=other, **self.geometry())
        instances = (workspace.package / "build" / "c" / "instances" / "Hello.Geometry.c").read_text()
        self.assertEqual(instances.count("Hello__Geometry__larger__1__i32__0(int32_t a, int32_t b) {"), 1)

    def test_a_new_instance_checks_only_that_instance(self):
        workspace = Workspace(self)
        workspace.write("Geometry.btrc", self.geometry()["Geometry"])
        workspace.main(*self.START, "Console.print(larger(small, 7));", before=GEOMETRY)
        self.assertEqual(workspace.build().diagnostics, [])
        workspace.main(*self.START, "Console.print(larger(small, 7));", "Console.print(larger(big, 5));", before=GEOMETRY)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(result.ran(), ["parse Hello.Program", "check Hello.Geometry.larger<i64>",
                                        "check Hello.Program.main", "compile Hello.Geometry instances",
                                        "compile Hello.Program", "link Hello"])
        self.assertEqual(workspace.output(result), ["7", "3000000000"])

    def test_an_error_in_a_generic_function_is_reported_once_where_it_is_written(self):
        cases = [("T b = true;", "Geometry.btrc:18:8: error E0103: expected T, found bool"),
                 ("T b = 3000000000;", "Geometry.btrc:18:8: error E0105: 3000000000 doesn't fit in every type T can be"),
                 ("i32 b = a;", "Geometry.btrc:18:10: error E0103: expected i32, found T")]
        for statement, expected in cases:
            with self.subTest(statement):
                broken = f"\npublic T broken<T : integer>(T a) {{\n\t{statement}\n\treturn b;\n}}\n"
                self.reports(expected, *self.START, "Console.print(broken(small));", "Console.print(broken(big));",
                             **self.geometry(broken))

    def test_a_call_that_fits_no_type_is_an_error(self):
        self.reports("Program.btrc:6:30: error E0103: expected i32, found bool", *self.START,
                     "Console.print(larger(small, true));", **self.geometry())
        self.reports("Program.btrc:4:23: error E0103: expected an integer, found bool",
                     "Console.print(larger(true, false));", **self.geometry())
        self.reports("Program.btrc:4:16: error E0104: can't infer which number type this is",
                     "Console.print(larger(1, 2));", **self.geometry())
        self.reports("Program.btrc:7:30: error E0103: expected i32, found f64", *self.START, "f64 half = 0.5;",
                     "Console.print(larger(small, half));", **self.geometry())

    def test_arguments_of_two_types_give_the_type_parameter_the_wider_one(self):
        # An i32 and an i64 are both an i64, so this is `larger<i64>`, whichever comes first.
        workspace = self.prints(["3000000000", "3000000000", "3"], *self.START, "Console.print(larger(small, big));",
                                "Console.print(larger(big, small));", "u8 byte = 2;",
                                "Console.print(larger(byte, small));", **self.geometry())
        self.assertIn("Hello__Geometry__larger__1__i64__0((int64_t)small, big)", workspace.c("Hello.Program"))
        self.assertIn("Hello__Geometry__larger__1__i32__0((int32_t)byte, small)", workspace.c("Hello.Program"))
        self.reports("Geometry.btrc:17:19: error E0102: unknown category 'shape'", "Console.print(true);",
                     **self.geometry("\npublic T same<T : shape>(T a) {\n\treturn a;\n}\n"))


class Classes(Case):
    """Classes. Their objects are reference counted: each is destroyed when its last reference is
    dropped."""

    BOX = ("\npublic class Box {\n\tpublic Counter item;\n\n\tpublic Box(Counter item) {\n\t\tself.item = item;\n\t}\n\n"
           "\tpublic void replace(Counter seen) {\n\t\tself.item = Counter(99);\n\t\tConsole.print(true);\n"
           "\t\tConsole.print(seen.value());\n\t}\n}\n")

    def test_each_object_is_destroyed_when_its_last_reference_is_dropped(self):
        # A counter prints its count when it is destroyed. First the ones `rounds` makes, each when
        # the next one replaces it in the loop's condition. Then the one an assignment replaces, the
        # loop's variables, and last the program's own variables, last declared first.
        workspace = self.workspace("Objects")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), OBJECTS)

    def test_an_argument_outlives_the_field_it_was_read_from(self):
        # `replace` assigns to the field its argument came from, and then still uses the argument.
        counters = (ROOT / "tests" / "corpus" / "Objects" / "Counters.btrc").read_text()
        self.prints(["true", "1", "1", "99"], "Box box = Box(Counter(1));", "box.replace(box.item);", before=COUNTERS,
                    corpus="Objects", Counters=counters + self.BOX)

    def test_a_class_without_a_constructor_gets_one_that_takes_nothing(self):
        self.prints(["3"], "Box box = Box();", "Console.print(box.v);", before="import Hello.Shapes;\n\n",
                    Shapes="public class Box {\n\tpublic i32 v = 3;\n}\n")

    def test_classes_of_two_modules_with_one_name_are_two_types(self):
        self.reports("Program.btrc:7:20: error E0103: expected Objects.Program.Counter, found Objects.Counters.Counter",
                     "Counter counter = reaching(1, 3);", before=COUNTERS + "class Counter {\n}\n\n", corpus="Objects")

    def test_a_method_is_checked_by_itself(self):
        workspace = Workspace(self, "Objects")
        self.assertEqual(workspace.build().diagnostics, [])
        workspace.edit("Counters.btrc", "\t\tself.count += self.step;", "\t\tself.count += self.step * 2;")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual([step for step in result.ran() if step.startswith("check")],
                         ["check Objects.Counters.Counter.add"])

    PRINT = "\tConsole.print(pair.swapped);"
    ADD = "\tpublic void add() {"
    SET = "\t\tself.left = left;\n"
    ERRORS = [
        ("Program.btrc", PRINT, "\tConsole.print(counter.count);",
         "Program.btrc:19:24: error E0115: 'count' is private to 'Counter'"),
        ("Program.btrc", PRINT, "\tConsole.print(counter.missing);",
         "Program.btrc:19:24: error E0101: 'Counter' has no member 'missing'"),
        ("Program.btrc", PRINT, "\tConsole.print(counter.step());",
         "Program.btrc:19:24: error E0101: 'step' is a field of 'Counter', not a function"),
        ("Program.btrc", PRINT, "\ti32 v = counter.value;",
         "Program.btrc:19:18: error E0101: 'value' is a function of 'Counter', not a field"),
        ("Program.btrc", PRINT, "\tcounter.starting(1);",
         "Program.btrc:19:10: error E0101: 'starting' is called on 'Counter' itself, not on an object"),
        ("Program.btrc", PRINT, "\tCounter.add();",
         "Program.btrc:19:10: error E0101: 'add' is called on an object, not on 'Counter' itself"),
        ("Program.btrc", PRINT, "\ti32 n = 1;\n\tn.add();", "Program.btrc:20:2: error E0103: expected an object, found i32"),
        # A call of a member names its function too, so the error says which argument is wrong, or how many there
        # should be.
        ("Program.btrc", PRINT, "\tcounter.add(1);", "Program.btrc:19:2: error E0103: 'Counter.add' takes 0 arguments, not 1"),
        ("Program.btrc", PRINT, "\tpair.left.add(1);",
         "Program.btrc:19:11: error E0103: 'Counter.add' takes 0 arguments, not 1"),
        ("Program.btrc", PRINT, "\tCounter.starting(true);", "Program.btrc:19:19: error E0103: expected i32, found bool"),
        ("Program.btrc", PRINT, "\tConsole.print(Counter.step);",
         "Program.btrc:19:16: error E0101: 'Counter' is a type, not a variable"),
        ("Program.btrc", PRINT, "\tcounter = 5;",
         "Program.btrc:19:10: error E0106: no '=' takes (Counter, a number)"),
        ("Program.btrc", PRINT, "\tConsole.print(counter == counter);",
         "Program.btrc:19:24: error E0106: no '==' takes (Counter, Counter)"),
        ("Counters.btrc", ADD, "\tpublic void reset(Counter other) {\n\t\tother = Counter(0);\n\t}\n\n" + ADD,
         "Counters.btrc:17:3: error E0108: 'other' borrows its object from the caller, so it can't be assigned; "
         "copy it into a variable first"),
        ("Counters.btrc", ADD, "\tpublic void set(i32 self) {\n\t}\n\n" + ADD,
         "Counters.btrc:16:22: error E0111: 'self' is already declared in this scope"),
        ("Counters.btrc", "\t\tself.right = right;\n", "",
         "Counters.btrc:39:9: error E0116: the constructor must set 'right'"),
        ("Counters.btrc", SET, SET + "\t\tConsole.print(self.swapped);\n",
         "Counters.btrc:41:17: error E0116: 'self' can't be used until the constructor sets 'right'"),
        ("Counters.btrc", SET, SET + "\t\treturn;\n",
         "Counters.btrc:41:3: error E0116: the constructor returns before it sets 'right'"),
        ("Counters.btrc", "\tpublic Counter right;", "\tpublic Counter right = 5;",
         "Counters.btrc:36:25: error E0103: expected Counter, found a number"),
        ("Counters.btrc", "\tpublic Counter right;", "\tpublic Counter right;\n\tpublic i32 right;",
         "Counters.btrc:37:13: error E0111: 'right' is already declared in 'Pair'"),
        ("Counters.btrc", "\tpublic i32 step = 1;", "\tpublic i32 step = 3000000000;",
         "Counters.btrc:6:20: error E0105: 3000000000 doesn't fit in i32"),
        ("Counters.btrc", "\tpublic i32 step = 1;", "\tpublic Missing step;",
         "Counters.btrc:6:9: error E0102: unknown type 'Missing'"),
        ("Counters.btrc", "\tpublic ~Counter() {", "\tpublic ~Other() {",
         "Counters.btrc:12:10: error E0102: unknown type 'Other'"),
        ("Counters.btrc", ADD, "\tpublic static i32 total;\n\n" + ADD,
         "Counters.btrc:16:25: error E0001: expected '(', found ';'"),
    ]

    def test_leaving_a_loop_releases_what_its_body_declared(self):
        self.prints(["101", "0", "1", "103", "2", "50", "3", "4000"], "i32 i = 0;", "while (true) {",
                    "\tCounter c = Counter(i);", "\ti++;", "\tif (i == 2) {", "\t\tcontinue;", "\t}", "\tif (i == 4) {",
                    "\t\tCounter d = Counter(50);", "\t\tbreak;", "\t}", "\tConsole.print(100 + i);", "}",
                    "Console.print(i * 1000);", before=COUNTERS, corpus="Objects")
        self.prints(["10", "12", "3"], "for (Counter c = Counter(0); c.value() < 3; c.add()) {", "\tif (c.value() == 1) {",
                    "\t\tcontinue;", "\t}", "\tCounter seen = Counter(c.value() + 10);", "}", before=COUNTERS,
                    corpus="Objects")
        # A new object in a loop's condition lives until the next round makes the next one.
        self.prints(["0", "1", "2", "3", "4"], "i32 n = 0;", "while (Counter(n).value() < 2) {", "\tn++;", "}", "do {",
                    "\tn++;", "} while (Counter(n).value() < 4);", before=COUNTERS, corpus="Objects")

    def test_a_new_object_in_parentheses_lives_as_long_as_its_variable(self):
        self.prints(["1", "2", "1"], "Counter c = (Counter(1));", "Console.print(c.value());", "i32 two = 2;",
                    "Console.print(two);", before=COUNTERS, corpus="Objects")

    def test_a_conditional_of_objects_gives_one_of_them(self):
        workspace = self.prints(["10", "9", "2", "1"], "Counter a = Counter(1);", "Counter b = Counter(2);",
                                "Counter c = a.value() > 0 ? a : b;", "Counter d = a.value() > 5 ? a : Counter(9);",
                                "Console.print(c.value() + d.value());", before=COUNTERS, corpus="Objects")
        # The conditional retains the one that a variable has already, and the new one has its one reference.
        self.assertIn(" ? Objects__Counters__Counter__retain(a) : Objects__Counters__Counter__Counter(9);\n",
                      workspace.c("Objects.Program"))

    def test_an_error_in_a_class_says_where_and_what(self):
        workspace = self.workspace("Objects")
        original = {name: (workspace.package / name).read_text() for name in ("Program.btrc", "Counters.btrc")}
        for name, old, new, expected in self.ERRORS:
            with self.subTest(new):
                for each, text in original.items():
                    workspace.write(each, text)
                workspace.edit(name, old, new)
                self.assertEqual(workspace.build().diagnostics, [expected])


class Optionals(Case):
    """A `T?` is a T or no value. Every other type always has a value."""

    PICKS = ("public i64? pick(bool yes) {\n\tif (yes) {\n\t\treturn 4;\n\t}\n\treturn null;\n}\n\n"
             "public bool has(i64? value) {\n\treturn value != null;\n}\n\n"
             "public class Holder {\n\tpublic i64? count = 3;\n}\n")
    SLOT = "class Slot {\n\tpublic Counter? item = null;\n}\n\nbool full(Counter? item) {\n\treturn item != null;\n}\n\n"

    def test_an_optional_has_a_value_or_none(self):
        workspace = self.prints(["true", "false", "true", "false", "true"], "i64? a = 5;", "i64? b = null;",
                                "Console.print(a != null);", "Console.print(b != null);", "Console.print(b == null);",
                                "a = null;", "b = 7;", "Console.print(a != null);", "Console.print(b != null);")
        # In C it is the value and whether it is there. A file declares that struct once.
        c = workspace.c("Hello.Program")
        self.assertEqual(c.count("typedef struct Optional__1__i64__0 {\n\tint64_t value;\n\tbool present;\n} "
                                 "Optional__1__i64__0;\n"), 1)
        self.assertIn("\tOptional__1__i64__0 a = (Optional__1__i64__0){ .value = 5, .present = true };\n"
                      "\tOptional__1__i64__0 b = (Optional__1__i64__0){ .present = false };\n", c)

    def test_a_value_is_an_optional_where_one_is_expected(self):
        # An i32 is an i64? as well: it widens first. Each module that names the type declares its struct.
        workspace = self.prints(["true", "true", "false", "true", "false", "true"], "i32 small = 3;", "i64? wide = small;",
                                "Console.print(wide != null);", "Console.print(pick(true) != null);",
                                "Console.print(pick(false) != null);", "Console.print(has(small));",
                                "Console.print(has(null));", "Holder holder = Holder();",
                                "Console.print(holder.count != null);", before="import Hello.Picks;\n\n", Picks=self.PICKS)
        self.assertIn("Hello__Picks__has((Optional__1__i64__0){ .value = (int64_t)small, .present = true })",
                      workspace.c("Hello.Program"))
        for module in ("Hello.Program", "Hello.Picks"):
            self.assertEqual(workspace.c(module).count("typedef struct Optional__1__i64__0 {"), 1)

    def test_an_optional_of_an_optional_is_that_optional(self):
        self.prints(["true", "false"], "i64?? a = 5;", "i64? b = a;", "Console.print(b != null);", "a = null;", "b = a;",
                    "Console.print(b != null);")

    def test_an_optional_object_is_the_reference_or_none(self):
        # `b` keeps the first counter after `a` drops it, until `b` gets the second one.
        workspace = self.prints(["false", "true", "1", "7", "5"], "Counter? a = Counter(1);", "Counter? b = null;",
                                "Console.print(b != null);", "b = a;", "a = null;", "Console.print(b != null);",
                                "Counter plain = Counter(5);", "b = plain;", "i32 seven = 7;", "Console.print(seven);",
                                before=COUNTERS, corpus="Objects")
        c = workspace.c("Objects.Program")
        self.assertIn("\tObjects__Counters__Counter * b = NULL;\n", c)
        self.assertIn("\tObjects__Counters__Counter__store(&a, NULL);\n", c)
        self.assertNotIn("Optional", c)

    def test_an_optional_field_is_released_with_its_object(self):
        self.prints(["false", "true", "9", "true", "true", "true", "6", "false", "4"], "Slot slot = Slot();",
                    "Console.print(slot.item != null);", "slot.item = Counter(9);", "Console.print(slot.item != null);",
                    "Counter other = Counter(4);", "slot.item = other;", "Console.print(full(slot.item));",
                    "Console.print(full(other));", "Console.print(full(Counter(6)));", "Console.print(full(null));",
                    before=COUNTERS + self.SLOT, corpus="Objects")

    def test_an_optional_isnt_its_value(self):
        for expected, lines in (
                ("4:10: error E0103: expected i64, found an optional", ["i64 a = null;"]),
                ("4:11: error E0103: expected i64?, found bool", ["i64? a = true;"]),
                ("4:10: error E0104: can't infer which type this is", ["var a = null;"]),
                ("4:6: error E0102: 'void?' is no type: void has no values", ["void? a = null;"]),
                ("4:2: error E0102: unknown type 'Missing'", ["Missing? a = null;"])):
            with self.subTest(lines):
                self.reports(f"Program.btrc:{expected}", *lines)
        self.reports("Program.btrc:4:15: error E0103: expected Counter?, found a number", "Counter? c = 5;",
                     before=COUNTERS, corpus="Objects")

    PICK = "i64? pick(bool some) {\n\tif (some) {\n\t\treturn 5;\n\t}\n\treturn null;\n}\n\n"
    NODES = ("class Node {\n\tpublic i64 value = 0;\n\tpublic Node? next = null;\n\n\tpublic Node(i64 value) {\n"
             "\t\tself.value = value;\n\t}\n}\n\ni64 valueOf(Node? node) {\n\tif (node == null) {\n\t\treturn -1;\n\t}\n"
             "\treturn node.value;\n}\n\n")
    UNCHECKED = "error E0119: this may have no value: check it with `!= null` first"
    NO_VARIABLE = "error E0119: this may have no value: put it in a variable, and check that with `!= null` first"

    def test_a_test_narrows_a_variable(self):
        # Where `a != null` is true, `a` is an i64: in the block of an `if`, to the right of `&&`, and in the
        # first value of `?:`. Where `a == null` is false, it is one too: in an `else`, and to the right of `||`.
        workspace = self.prints(["6", "7", "5", "true", "5", "8"], "i64? a = pick(true);", "if (a != null) {",
                                "\tConsole.print(a + 1);", "}", "if (a == null) {", "\tConsole.print(false);",
                                "} else {", "\tConsole.print(a + 2);", "}", "if (a != null && a > 3) {",
                                "\tConsole.print(a);", "}", "Console.print(a == null || a > 3);",
                                "i64 b = a != null ? a : 0;", "Console.print(b);", "if (!(a == null)) {",
                                "\tConsole.print(a + 3);", "}", before=self.PICK)
        self.assertIn("\tif (a.present) {\n\t\tprintf(\"%\" PRId64 \"\\n\", (int64_t)(int64_t)((uint64_t)a.value + "
                      "(uint64_t)1));\n", workspace.c("Hello.Program"))
        for expected, lines in (
                ("10:16", ["i64? a = pick(true);", "Console.print(a + 1);"]),
                ("10:10", ["i64? a = pick(true);", "i64 b = a;"]),
                ("10:19", ["i64? a = pick(true);", "if (a != null || a > 3) {", "}"]),
                ("10:19", ["i64? a = pick(true);", "if (a == null && a > 3) {", "}"]),
                ("10:26", ["i64? a = pick(true);", "i64 b = a != null ? 0 : a + 1;"]),
                ("13:16", ["i64? a = pick(true);", "if (a != null) {", "\tConsole.print(a);", "}", "Console.print(a);"])):
            with self.subTest(lines):
                self.reports(f"Program.btrc:{expected}: {self.UNCHECKED}", *lines, before=self.PICK)

    def test_a_variable_is_narrowed_after_a_test_that_leaves_otherwise(self):
        # After an `if` a variable is narrowed if it is at the end of each path that goes on.
        self.prints(["7", "9", "3"], "i64? a = pick(true);", "i64? b = pick(false);", "if (a == null) {", "\treturn;", "}",
                    "Console.print(a + 2);", "if (b == null) {", "\tb = 4;", "} else {", "\tConsole.print(b);", "}",
                    "Console.print(a + b);", "i64? c = pick(true);", "i64? d = pick(true);",
                    "if (c == null || d == null) {", "\treturn;", "}", "Console.print(c - d + 3);", before=self.PICK)
        self.reports(f"Program.btrc:13:16: {self.UNCHECKED}", "i64? a = pick(true);", "if (a == null) {",
                     "\tConsole.print(false);", "}", "Console.print(a);", before=self.PICK)

    def test_a_variable_stays_narrowed_until_it_is_assigned(self):
        # A variable that gets a value which isn't optional is narrowed from there. So is a copy of a narrowed one.
        workspace = self.prints(["6", "9", "11", "true", "8"], "i64? a = 5;", "Console.print(a + 1);", "a += 2;", "a++;",
                                "Console.print(a + 1);", "i64? b = a;", "Console.print(b + 3);",
                                "Console.print(a != null);", "a = pick(false);", "a = 7;", "Console.print(a + 1);",
                                before=self.PICK)
        self.assertIn("\tOptional__1__i64__0 b = a;\n", workspace.c("Hello.Program"))
        for expected, lines in (("11:16", ["i64? a = 5;", "a = pick(true);", "Console.print(a);"]),
                                ("11:16", ["i64? a = 5;", "a = null;", "Console.print(a);"]),
                                ("12:17", ["i64? a = pick(true);", "if (a != null) {", "\ta = pick(true);",
                                           "\tConsole.print(a);", "}"])):
            with self.subTest(lines):
                self.reports(f"Program.btrc:{expected}: {self.UNCHECKED}", *lines, before=self.PICK)

    def test_a_loop_narrows_what_it_doesnt_assign(self):
        # The test narrows `n` for the body and for the step. A variable that was narrowed before a loop stays
        # narrowed in it if the loop doesn't assign it.
        self.prints(["6", "6", "10"], "Node head = Node(1);", "head.next = Node(2);", "Node? last = head.next;",
                    "if (last != null) {", "\tlast.next = Node(3);", "}", "i64 total = 0;",
                    "for (Node? n = head; n != null; n = n.next) {", "\ttotal += n.value;", "}", "Console.print(total);",
                    "Node? m = head;", "total = 0;", "while (m != null) {", "\ttotal += m.value;", "\tm = m.next;", "}",
                    "Console.print(total);", "i64? a = 5;", "i64 count = 0;", "while (count < 2) {", "\tcount += a;", "}",
                    "Console.print(count + a);", before=self.NODES)
        # A loop can run its code again. So what it assigns anywhere isn't narrowed in it, and what it narrows
        # isn't narrowed after it. The step and the condition of a `do` loop run after a `continue` as well.
        for expected, lines in (
                ("20:17", ["i64? a = 5;", "while (true) {", "\tConsole.print(a);", "\ta = null;", "}"]),
                ("23:16", ["i64? a = null;", "while (true) {", "\ta = 5;", "\tbreak;", "}", "Console.print(a);"]),
                ("19:39", ["i64 total = 0;", "for (i64? a = 5; a != null; total += a) {", "\ta = null;", "}"]),
                ("25:11", ["i64? a = 5;", "do {", "\ta = 6;", "\tif (true) {", "\t\ta = null;", "\t\tcontinue;", "\t}",
                           "} while (a > 5);"])):
            with self.subTest(lines):
                self.reports(f"Program.btrc:{expected}: {self.UNCHECKED}", *lines, before=self.NODES)

    def test_a_narrowed_object_is_the_object(self):
        workspace = self.prints(["4", "-1", "7", "7"], "Console.print(valueOf(Node(4)));", "Console.print(valueOf(null));",
                                "Node? node = Node(7);", "Node same = node;", "Console.print(same.value);",
                                "Console.print(valueOf(node));", before=self.NODES)
        self.assertIn("\t}\n\treturn node->value;\n}\n", workspace.c("Hello.Program"))

    def test_a_method_is_called_on_a_narrowed_variable(self):
        find = "Counter? find(bool some) {\n\tif (some) {\n\t\treturn Counter(2);\n\t}\n\treturn null;\n}\n\n"
        workspace = self.prints(["3", "3"], "Counter? counter = find(true);", "if (counter != null) {", "\tcounter.add();",
                                "\tConsole.print(counter.value());", "}", before=COUNTERS + find, corpus="Objects")
        self.assertIn("\tif (counter != NULL) {\n\t\tObjects__Counters__Counter__add(counter);\n",
                      workspace.c("Objects.Program"))
        self.reports(f"Program.btrc:12:2: {self.UNCHECKED}", "Counter? counter = find(true);", "counter.add();",
                     before=COUNTERS + find, corpus="Objects")
        self.reports("Program.btrc:12:10: error E0101: 'Counter' has no member 'reset'", "Counter? counter = find(true);",
                     "counter.reset();", before=COUNTERS + find, corpus="Objects")

    def test_an_expression_in_parentheses_can_test_a_variable_itself(self):
        # The read of `next` in the parentheses is narrowed by the test beside it, not by anything before it.
        self.prints(["5", "3", "false"], "i64? next = 5;", "if (next != null) {", "\tConsole.print(next);", "}",
                    "next = null;", "i64 other = (next != null ? next : 3);", "Console.print(other);",
                    "Console.print((next != null && (next > 3)));")
        self.reports(f"Program.btrc:7:18: {self.UNCHECKED}", "i64? next = 5;", "if (next != null) {", "\tnext = null;",
                     "\tConsole.print((next));", "}")

    def test_an_optional_or_another_value(self):
        # `a || b` is the value of `a`, or `b` where `a` has none. Only there does `b` run.
        loud = "i64 loud() {\n\tConsole.print(i64(100));\n\treturn 1;\n}\n\n"
        workspace = self.prints(["3", "5", "5", "100", "1", "9", "5", "true"], "i64? none = pick(false);",
                                "i64 x = none || 3;", "Console.print(x);", "Console.print(pick(true) || 3);",
                                "Console.print(pick(true) || loud());", "Console.print(none || loud());",
                                "Console.print(none || pick(false) || 9);", "Console.print(none || pick(true) || 9);",
                                "i64? both = none || pick(true);", "Console.print(both != null);",
                                before=self.PICK + loud)
        # A variable is read twice. What a call returns is kept in a variable of its own for the statement.
        c = workspace.c("Hello.Program")
        self.assertIn("\tint64_t x = none.present ? none.value : 3;\n", c)
        self.assertIn("\tOptional__1__i64__0 value__1;\n\tprintf(\"%\" PRId64 \"\\n\", (int64_t)(value__1 = "
                      "Hello__Program__pick(true), value__1.present ? value__1.value : 3));\n", c)
        # On a `bool?` it could mean two things, so it is refused. Two bools, and a `bool?` that a test has
        # narrowed, are the `||` of two bools.
        self.prints(["true", "true"], "bool? flag = false;", "Console.print(true || false);", "if (flag != null) {",
                    "\tConsole.print(flag || true);", "}")
        self.reports("Program.btrc:7:21: error E0121: `||` on a `bool?` is ambiguous: write `== true` to test it",
                     "bool? flag = maybe();", "Console.print(flag || false);", before="bool? maybe() {\n\treturn null;\n}\n\n")
        for expected, lines in (
                ("10:18: error E0106: no '||' takes (i64?, bool)", ["i64? a = pick(true);", "Console.print(a || true);"]),
                ("10:18: error E0106: no '||' takes (i64, a number)", ["i64 a = 2;", "Console.print(a || 3);"]),
                ("9:16: error E0104: can't infer which type this is", ["Console.print(null || 3);"])):
            with self.subTest(lines):
                self.reports(f"Program.btrc:{expected}", *lines, before=self.PICK)

    def test_an_optional_object_or_another(self):
        # The counter that `find` returns lives until its statement ends, unless a variable keeps it. A
        # field is read once, since a call could change it between the test and the read.
        find = "Counter? find(bool some) {\n\tif (some) {\n\t\treturn Counter(7);\n\t}\n\treturn null;\n}\n\n"
        workspace = self.prints(["7", "7", "1", "1", "3", "3", "7", "1"], "Counter spare = Counter(1);",
                                "Counter kept = find(true) || spare;", "Console.print((find(true) || spare).value());",
                                "Console.print((find(false) || spare).value());", "Slot slot = Slot();",
                                "Console.print((slot.item || spare).value());", "slot.item = Counter(3);",
                                "Console.print((slot.item || spare).value());", before=COUNTERS + self.SLOT + find,
                                corpus="Objects")
        self.assertIn("\tObjects__Counters__Counter * value__1 = NULL;\n\tObjects__Counters__Counter * kept = ("
                      "Objects__Counters__Counter__store(&value__1, Objects__Program__find(true)), value__1 != NULL ? "
                      "Objects__Counters__Counter__retain(value__1) : Objects__Counters__Counter__retain(spare));\n"
                      "\tObjects__Counters__Counter__store(&value__1, NULL);\n", workspace.c("Objects.Program"))

    def test_a_field_read_through_an_optional_is_an_optional(self):
        # Where there is no node, no field is read: `head.next.next.value` stops at the missing one.
        workspace = self.prints(["2", "0", "9", "2", "2"], "Node head = Node(1);", "head.next = Node(2);",
                                "Node? second = head.next;", "i64? found = second.value;", "Console.print(found || 0);",
                                "Node? none = null;", "Console.print(none.value || 0);",
                                "Console.print(head.next.next.value || 9);", "Console.print(head.next.value || 9);",
                                "if (second != null) {", "\ti64 plain = second.value;", "\tConsole.print(plain);", "}",
                                before=self.NODES)
        self.assertIn("\tOptional__1__i64__0 found = second != NULL ? (Optional__1__i64__0){ .value = second->value, "
                      ".present = true } : (Optional__1__i64__0){ .present = false };\n", workspace.c("Hello.Program"))
        for expected, line in (("19:8: error E0108: '=' needs an expression that can be assigned to", "second.value = 3;"),
                               ("19:23: error E0101: 'Node' has no member 'size'", "Console.print(second.size || 0);")):
            with self.subTest(line):
                self.reports(f"Program.btrc:{expected}", "Node? second = Node(1).next;", line, before=self.NODES)

    def test_an_optional_equals_a_value_where_it_has_that_value(self):
        more = ("bool? maybe(bool some) {\n\tif (some) {\n\t\treturn true;\n\t}\n\treturn null;\n}\n\n"
                "i64 loud() {\n\tConsole.print(i64(100));\n\treturn 5;\n}\n\n")
        workspace = self.prints(["true", "false", "false", "false", "true", "true", "false", "true", "100", "false", "5"],
                                "i64? some = pick(true);", "Console.print(some == 5);", "Console.print(some == 6);",
                                "Console.print(some != 5);", "i64? none = pick(false);", "Console.print(none == 5);",
                                "Console.print(none != 5);", "Console.print(maybe(true) == true);",
                                "Console.print(maybe(false) == true);", "Console.print(maybe(false) != false);",
                                "Console.print(none == loud());", "if (some == 5) {", "\ti64 plain = some;",
                                "\tConsole.print(plain);", "}", before=self.PICK + more)
        self.assertIn("\tputs(some.present && some.value == 5 ? \"true\" : \"false\");\n", workspace.c("Hello.Program"))
        # Two optionals aren't compared: each is checked first.
        for expected, line in ((f"11:21: {self.UNCHECKED}", "Console.print(a == b);"),
                               (f"11:21: {self.UNCHECKED}", "Console.print(5 == a);")):
            with self.subTest(line):
                self.reports(f"Program.btrc:{expected}", "i64? a = pick(true);", "i64? b = pick(true);", line,
                             before=self.PICK)

    def test_only_a_variable_is_narrowed(self):
        # A call can change a field, so a test of one tells nothing about the next read of it.
        self.prints(["7"], "Node head = Node(1);", "head.next = Node(7);", "Node? next = head.next;",
                    "if (next != null) {", "\tConsole.print(next.value);", "}", before=self.NODES)
        self.reports(f"Program.btrc:20:26: {self.NO_VARIABLE}", "Node head = Node(1);", "if (head.next != null) {",
                     "\tConsole.print(head.next.value);", "}", before=self.NODES)
        self.reports(f"Program.btrc:9:16: {self.NO_VARIABLE}", "Console.print(pick(true) + 1);", before=self.PICK)

    def test_null_as_one_value_of_a_conditional_makes_it_an_optional(self):
        self.prints(["true", "false", "true", "false"], "bool flag = true;", "i64 count = 3;",
                    "i64? a = flag ? count : null;", "Console.print(a != null);", "var b = flag ? null : count;",
                    "Console.print(b != null);", "i64? c = flag ? 3 : null;", "Console.print(c != null);",
                    "c = flag ? null : 4;", "Console.print(c != null);")
        self.reports("Program.btrc:5:15: error E0104: can't infer which type this is", "bool flag = true;",
                     "var a = flag ? 3 : null;")
        self.reports("Program.btrc:5:15: error E0103: expected i64, found an optional", "bool flag = true;",
                     "i64 a = flag ? 3 : null;")

    def test_the_error_is_at_the_first_optional_that_has_to_be_checked(self):
        both = "i64 both(i64? a, i64 b) {\n\treturn b;\n}\n\n"
        self.reports(f"Program.btrc:15:24: {self.UNCHECKED}", "i64? a = pick(true);", "i64? b = pick(true);",
                     "Console.print(both(a, b));", before=self.PICK + both)
        self.reports(f"Program.btrc:11:16: {self.UNCHECKED}", "i64? a = pick(true);", "i64? b = pick(true);",
                     "Console.print(a + b);", before=self.PICK)


class Errors(Case):
    """Every error says its file, line, column and code, and says what is wrong in the program's
    own terms."""

    def test_syntax(self):
        self.reports("Program.btrc:4:10: error E0001: expected an expression, found ';'", "i32 y = ;")
        self.reports("Program.btrc:4:19: error E0001: expected an expression, found ')'", "Console.print(1 +);")
        self.reports("Program.btrc:4:8: error E0001: expected '=', found '1'", "i32 x 1;")
        self.reports("Program.btrc:4:6: error E0001: expected a name, found 'while'", "i32 while = 1;")
        self.reports("Program.btrc:4:7: error E0001: expected '=', found ';'", "i32 x;")
        self.reports("Program.btrc:4:10: error E0001: expected an expression, found ';'", "i32 x = ;")
        self.reports("Program.btrc:4:10: error E0101: 'i32' is a type, not a variable", "i32 a = i32;")
        self.reports("Program.btrc:4:18: error E0001: nothing here starts with '$'", "Console.print(1 $ 2);")
        self.reports("Program.btrc:4:10: error E0001: '017' isn't a number", "i32 x = 017;")
        self.reports("Program.btrc:4:10: error E0001: '0b102' isn't a number", "i32 x = 0b102;")
        self.reports("Program.btrc:4:10: error E0001: '5u' isn't a number", "u32 x = 5u;")
        self.reports("Program.btrc:4:9: error E0001: a character is one character in single quotes, like 'a'",
                     "u8 x = 'ab';")
        self.reports("Program.btrc:4:6: error E0001: a name can't contain `__`", "i32 a__b = 1;")
        self.reports("Program.btrc:1:16: error E0001: expected '{', found ';'", "Console.print(cube(2));",
                     before="i32 cube(i32 x);\n\n")
        self.reports("Program.btrc:1:1: error E0001: expected a declaration, found 'static'", "Console.print(f());",
                     before="static i32 f() {\n\treturn 1;\n}\n\n")

    def test_a_program_cant_write_annotations(self):
        # Annotations are for the language's own files. A program can't add C with @emit, and can't
        # claim something that no check enforces.
        self.reports("Program.btrc:1:1: error E0001: nothing here starts with '@'", "Console.print(f());",
                     before='@emit("41 + 1")\ni32 f() {\n\treturn 1;\n}\n\n')
        self.reports("Program.btrc:1:1: error E0001: nothing here starts with '@'", "Console.print(true);",
                     before="@realtime\n")

    def test_names(self):
        self.reports("Program.btrc:4:10: error E0101: unknown name 'z'", "i32 y = z;")
        self.reports("Program.btrc:4:10: error E0101: unknown name 'cube'", "i32 y = cube(2);")
        self.reports("Program.btrc:4:16: error E0101: unknown name 'sumOfSquares'", "Console.print(sumOfSquares);")
        self.reports("Program.btrc:4:2: error E0102: unknown type 'huge'", "huge x = 1;")
        self.reports("Program.btrc:1:7: error E0102: unknown type 'huge'", "Console.print(true);",
                     before="i32 f(huge x) {\n\treturn 1;\n}\n\n")
        self.reports("Program.btrc:5:6: error E0111: 'x' is already declared in this scope", "i32 x = 1;", "i32 x = 2;")
        self.reports("Program.btrc:6:16: error E0101: unknown name 'i'",
                     "for (i32 i = 0; i < 3; i += 1) {", "}", "Console.print(i);")
        self.reports("Program.btrc:5:17: error E0101: unknown name 'missing'",
                     "for (i32 i = 0; i < 3; i += 1) {", "\tConsole.print(missing);", "}")

    def test_types(self):
        self.reports("Program.btrc:4:10: error E0103: expected i32, found bool", "i32 y = true;")
        self.reports("Program.btrc:4:6: error E0103: expected bool, found a number", "if (5) {", "}")
        self.reports("Program.btrc:5:12: error E0106: no '+' takes (bool, a number)", "bool b = true;", "i32 y = b + 1;")
        # A call names its function, so the error says which argument is wrong, or how many there should be.
        self.reports("Program.btrc:4:23: error E0103: expected i32, found bool", "Console.print(square(true));")
        self.reports("Program.btrc:4:16: error E0103: 'square' takes 1 argument, not 2", "Console.print(square(1, 2));")
        self.reports("Program.btrc:5:2: error E0106: no 'Console.print' takes (void)", "Console.print(f());",
                     before="void f() {\n}\n\n")
        self.reports("Program.btrc:4:27: error E0106: no '+=' takes (i32, bool)", "for (i32 i = 0; i < 3; i += true) {", "}")

    def test_nothing_has_the_type_void(self):
        quiet = "void quiet() {\n}\n\n"
        for expected, lines, before in (
                ("5:7: error E0103: 'x' can't be void, which has no values", ["void x = quiet();"], quiet),
                ("5:6: error E0103: 'x' can't be void, which has no values", ["var x = quiet();"], quiet),
                ("1:12: error E0103: 'x' can't be void, which has no values", ["Console.print(true);"],
                 "i64 f(void x) {\n\treturn 1;\n}\n\n"),
                ("2:14: error E0103: 'count' can't be void, which has no values", ["Console.print(true);"],
                 "class Bad {\n\tpublic void count = quiet();\n}\n\n" + quiet),
                ("5:10: error E0103: expected i64, found void", ["i64 x = quiet();"], quiet)):
            with self.subTest(lines + [before]):
                self.reports(f"Program.btrc:{expected}", *lines, before=before)

    def test_numbers(self):
        self.reports("Program.btrc:4:10: error E0105: 3000000000 doesn't fit in i32", "i32 y = 3000000000;")
        self.reports("Program.btrc:4:10: error E0104: can't infer which type this is", "var y = 42;")
        self.reports("Program.btrc:4:16: error E0104: can't infer which number type this is", "Console.print(5);")
        self.reports("Program.btrc:4:16: error E0104: can't infer which number type this is", "Console.print(1 < 2);")

    def test_assignment(self):
        # Assignment has no value, so `if (a = b)` is an error.
        self.reports("Program.btrc:5:8: error E0103: expected bool, found void", "i32 y = 1;", "if (y = 2) {", "}")
        self.reports("Program.btrc:4:2: error E0108: '=' needs an expression that can be assigned to", "5 = 6;")
        self.reports("Program.btrc:4:2: error E0108: '=' needs an expression that can be assigned to", "square(1) = 2;")

    def test_returns(self):
        self.reports("Program.btrc:4:2: error E0103: 'return' can't have a value here: this function returns nothing",
                     "return 1;")
        self.reports("Program.btrc:2:2: error E0109: 'return' needs a value here: 'f' returns i32", "Console.print(f());",
                     before="i32 f() {\n\treturn;\n}\n\n")
        self.reports("Program.btrc:2:9: error E0103: expected i32, found bool", "Console.print(half(4));",
                     before="i32 half(i32 n) {\n\treturn true;\n}\n\n")
        self.reports("Program.btrc:1:5: error E0109: 'half' returns i32, but it can reach its end without returning",
                     "Console.print(half(4));", before="i32 half(i32 n) {\n\tif (n < 1) {\n\t\treturn n;\n\t}\n}\n\n")

    def test_modules(self):
        self.reports("Program.btrc:1:8: error E0112: there's no module 'Hello.Missing'", "Console.print(true);",
                     before="import Hello.Missing;\n\n")
        self.reports("Program.btrc:5:6: error E0111: 'small' is already declared in Hello.Program",
                     "Console.print(small(1));",
                     before="bool small(i32 n) {\n\treturn true;\n}\n\nbool small(i64 n) {\n\treturn true;\n}\n\n")
        # A function without `public` belongs to its module.
        self.reports("Program.btrc:4:16: error E0101: unknown name 'hidden'", "Console.print(hidden(1));",
                     Geometry="i32 hidden(i32 x) {\n\treturn x;\n}\n")
        # An unknown type in a signature is reported once, where it is written, and not at each call.
        self.reports("Geometry.btrc:1:8: error E0102: unknown type 'huge'", "Console.print(g());",
                     Geometry="public huge g() {\n\treturn 1;\n}\n")

    def test_a_program_has_one_main(self):
        workspace = self.workspace()
        workspace.write("Other.btrc", "void main() {\n\tConsole.print(true);\n}\n")
        self.assertEqual(workspace.build().diagnostics,
                         ["error E0113: a program has one `main`, and this one has 2: Other.btrc, Program.btrc"])
        # A second `main` in one file is reported where it is written, so the C compiler never sees two.
        workspace = self.workspace()
        workspace.main("Console.print(true);", before="void main() {\n\tConsole.print(false);\n}\n\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics,
                         ["Program.btrc:5:1: error E0113: a program has one `main`, and this is one more"])
        self.assertNotIn("compile Hello.Program", result.ran())

    def test_a_package_has_a_package_file(self):
        workspace = self.workspace()
        workspace.write("package.btrd", '@version("0.1.0")\npackage Hello;\n')
        self.assertEqual(workspace.build().diagnostics, ["error E0004: package.btrd:1: there's no annotation @version"])
        (workspace.package / "package.btrd").unlink()
        self.assertEqual(workspace.build().diagnostics, ["package.btrd: error E0004: a package needs a package.btrd"])


if __name__ == "__main__":
    unittest.main()
