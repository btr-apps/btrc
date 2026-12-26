"""Strings and string literals: UTF-8 bytes, escaping, optionals and prelude resolution.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import unittest

from test_language import Case


class Strings(Case):
    def test_string_literals_print_escape_and_measure_utf8_bytes(self):
        workspace = self.prints(
            ["hello", "", "0", "5", "line1", "line2", "a\tb", '"quoted" \\ slash', "what??=no", "café", "5", "97"],
            'string greeting = "hello";',
            "Console.print(greeting);",
            'string empty = "";',
            "Console.print(empty);",
            "Console.print(empty.length);",
            "Console.print(greeting.length);",
            'Console.print("line1\\nline2");',
            'Console.print("a\\tb");',
            'Console.print("\\"quoted\\" \\\\ slash");',
            'Console.print("what??=no");',
            'string cafe = "café";',
            "Console.print(cafe);",
            "Console.print(cafe.length);",
            'string abc = "abc";',
            "Console.print(abc.byteAt(0));",
            before="", corpus="Gallery")
        c = workspace.c("Gallery.Program")
        # Quotes, backslashes, control characters, `?` (trigraphs) and non-ASCII bytes are octal-escaped in C.
        self.assertIn('(uint8_t *)"what\\077\\077=no", 9', c)
        self.assertIn('(uint8_t *)"caf\\303\\251", 5', c)
        self.assertIn('(uint8_t *)"line1\\012line2", 11', c)
        self.assertIn('(uint8_t *)"\\042quoted\\042 \\134 slash", 16', c)

    def test_a_text_that_is_too_long_for_quotes_in_c(self):
        long = "é\\n" + "a" * 4093 + "z"
        workspace = self.prints(
            ["4095", "4097", "z", "true", "b" * 5000 + "7"],
            f'Console.print("{"a" * 4095}".length);', f'string long = "{long}";', "Console.print(long.length);",
            "Console.print(long.sliceFrom(long.length - 1));", f'Console.print(LONG == "{long}");',
            f'Console.print(f"{"b" * 5000}{{i64(7)}}");',
            before=f'const string LONG = "{long}";\n\n', corpus="Gallery")
        c = workspace.c("Gallery.Program")
        self.assertIn(f'(uint8_t *)"{"a" * 4095}", 4095', c)
        self.assertIn("[] = {195, 169, 10, 97, 97, ", c)
        self.assertIn("97, 122, 0};", c)

    def test_f_strings_format_text_numbers_bools_and_formattable_objects(self):
        before = (
            "class Point implements IFormattable {\n"
            "\tpublic i64 x;\n"
            "\tpublic i64 y;\n\n"
            "\tpublic Point(i64 x, i64 y) {\n"
            "\t\tself.x = x;\n"
            "\t\tself.y = y;\n"
            "\t}\n\n"
            "\tpublic string toString() {\n"
            '\t\treturn f"({self.x}, {self.y})";\n'
            "\t}\n"
            "}\n\n"
        )
        workspace = self.prints(
            ["", "0", "plain", "peak 0.5 from 42, ok=true, no=false", "u=255 i=-128 big=18446744073709551615",
             "at (3, 4)", "braces {x} and \"quotes\"", "nested: inner 7!", "pick yes", "writer=9 f=5", "if 7 class",
             "got '7' here and 7'a'"],
            'string empty = f"";',
            "Console.print(empty);",
            "Console.print(empty.length);",
            'Console.print(f"plain");',
            "f32 peak = 0.5;",
            "i64 start = 42;",
            "bool ok = true;",
            "bool no = false;",
            'Console.print(f"peak {peak} from {start}, ok={ok}, no={no}");',
            "u8 byte = 255;",
            "i8 small = -128;",
            "u64 big = 18446744073709551615;",
            'Console.print(f"u={byte} i={small} big={big}");',
            "Point p = Point(3, 4);",
            'Console.print(f"at {p}");',
            'Console.print(f"braces \\{x\\} and \\"quotes\\"");',
            "i64 seven = 7;",
            'Console.print(f"nested: {f"inner {seven}"}!");',
            'Console.print(f"pick {ok ? "yes" : "no"}");',
            # Hygiene: `writer` and `f` remain free for user variables.
            "i64 writer = 9;",
            "i64 f = 5;",
            'Console.print(f"writer={writer} f={f}");',
            # Keywords and single quotes adjacent to interpolations remain literal text.
            'Console.print(f"if {seven} class");',
            'Console.print(f"got \'{seven}\' here and {seven}\'a\'");',
            before=before, corpus="Gallery")
        # Each interpolated number is written into the memory of the new string, with no text of its own.
        c = workspace.c("Gallery.Program")
        self.assertIn("Library__Core__Text__TextWriter__TextWriter__appendNumber__1__f32__0(&writer__3, NULL, peak)", c)
        self.assertIn("Library__Core__Text__TextWriter__TextWriter__appendNumber__1__i64__0(&writer__3, NULL, start__1)", c)


if __name__ == "__main__":
    unittest.main()
