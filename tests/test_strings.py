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

    def test_a_character_by_its_number(self):
        self.prints(
            ["A", "2", "a\u00e9b", "\U0001f600", "4", "x\u20acy 7", "27", "\\u{41}", "\"'\\{}\t.", "'{7}"],
            'Console.print("\\u{41}");', 'Console.print("\\u{e9}".length);', 'Console.print("a\\u{00E9}b");',
            'Console.print("\\u{1F600}");', 'Console.print("\\u{10FFFF}".length);', "i64 seven = 7;",
            'Console.print(f"x\\u{20ac}y {seven}");', "Console.print('\\u{1b}');", 'Console.print("\\\\u\\{41\\}");',
            r'''Console.print("\"\'\\\{\}\t.");''', r'''Console.print(f"\'\{{seven}\}");''',
            before="", corpus="Gallery")
        by_number = "a backslash is written '\\\\', and a character by its number '\\u{41}'"
        for text, column, why in (
                ('"\\u{110000}"', 16, "'\\u{110000}' isn't an escape: there's no character with this number"),
                ('"\\u{d800}"', 16, "'\\u{d800}' isn't an escape: there's no character with this number"),
                ('f"\\u{}"', 17, f"'\\u' isn't an escape: {by_number}"),
                ('"\\u41"', 16, f"'\\u' isn't an escape: {by_number}"),
                ('"\\u{0000041}"', 16, f"'\\u' isn't an escape: {by_number}"),
                ('"a\\d"', 17, f"'\\d' isn't an escape: {by_number}"),
                ('f"a\\d{1}"', 18, f"'\\d' isn't an escape: {by_number}"),
                ("'\\d'", 16, f"'\\d' isn't an escape: {by_number}"),
                ("'\\u{e9}'", 16, "a character in single quotes is one byte, up to '\\u{7f}'")):
            with self.subTest(text=text):
                self.reports(f"Program.btrc:2:{column + 1}: error E0001: {why}", f"Console.print({text});", before="",
                             corpus="Gallery")

    def test_strings_work_in_functions_fields_optionals_and_vectors(self):
        before = (
            "class Label {\n"
            "\tpublic string text;\n"
            "\tpublic string? note = null;\n\n"
            "\tpublic Label(string text) {\n"
            "\t\tself.text = text;\n"
            "\t}\n"
            "}\n\n"
            "string pick(string? maybe) {\n"
            '\treturn maybe || "untitled";\n'
            "}\n\n"
        )
        self.prints(
            ["kick", "untitled", "snare", "2", "hat"],
            'Label label = Label("kick");',
            "Console.print(label.text);",
            "Console.print(pick(label.note));",
            'label.note = "snare";',
            "Console.print(pick(label.note));",
            "Vector<string> names = Vector<string>(2);",
            'names.push("kick");',
            'names.push("hat");',
            "Console.print(names.length);",
            "Console.print(names.get(1));",
            before=before, corpus="Gallery")

    def test_a_programs_own_type_does_not_change_what_a_literal_means(self):
        # Even when a module declares its own `class string`, a string literal still produces the prelude's string.
        before = "class string {\n\tpublic i64 n = 7;\n}\n\n"
        self.prints(["7", "hello"], "string mine = string();", "Console.print(mine.n);",
                    'var text = "hello";', "Console.print(text);", before=before, corpus="Gallery")

    def test_string_errors_are_reported(self):
        # A package with no prelude reports E0133 when writing a string literal.
        self.reports("Program.btrc:4:10: error E0133: 'string' is needed here, and no prelude of this package "
                     "declares it: Library.Core does", 'var s = "hello";')
        # A string cannot span lines or lack a closing quote.
        self.reports("Program.btrc:2:13: error E0001: a string is in double quotes on one line",
                     'string s = "unclosed;', before="", corpus="Gallery")
        # `@bytes` returns Address<u8>, which only a @native package can use directly.
        self.reports("Program.btrc:2:10: error E0123: only a package with `native = true` can name 'Address'",
                     'var p = @bytes("hi");', before="", corpus="Gallery")
        # Type mismatches report the string type cleanly.
        self.reports("Program.btrc:2:10: error E0103: expected i64, found string",
                     'i64 x = "hello";', before="", corpus="Gallery")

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

    def test_f_string_errors_are_reported(self):
        before = "class Plain {\n\tpublic i64 n = 1;\n\tpublic void clear() {}\n}\n\n"
        # Every value has a text: an object that doesn't implement IFormattable its type's name, and a missing one "null".
        self.prints(["p=Plain n=null"], "Plain p = Plain();", "i64? n = null;", 'Console.print(f"p={p} n={n}");',
                    before=before, corpus="Gallery")
        # But what gives no value has none.
        self.reports("Program.btrc:8:19: error E0103: expected a value, found void",
                     "Plain p = Plain();", 'Console.print(f"{p.clear()}");', before=before, corpus="Gallery")
        # A bare untyped literal inside {} cannot infer its number type.
        self.reports("Program.btrc:2:21: error E0104: can't infer which number type this is",
                     'Console.print(f"{1 + 2}");', before="", corpus="Gallery")
        # Unescaped `}`, unclosed interpolation, and unclosed f-string are lex errors.
        self.reports("Program.btrc:2:20: error E0001: a '}' in a string is written '\\}'",
                     'Console.print(f"a } b");', before="", corpus="Gallery")
        self.reports("Program.btrc:2:22: error E0001: a string is in double quotes on one line",
                     'Console.print(f"a {1");', before="", corpus="Gallery")
        # A package with no prelude reports E0133.
        self.reports("Program.btrc:4:10: error E0133: 'string' is needed here, and no prelude of this package "
                     "declares it: Library.Core does", 'var s = f"hello";')


if __name__ == "__main__":
    unittest.main()
