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
            "Console.print(empty.length());",
            "Console.print(greeting.length());",
            'Console.print("line1\\nline2");',
            'Console.print("a\\tb");',
            'Console.print("\\"quoted\\" \\\\ slash");',
            'Console.print("what??=no");',
            'string cafe = "café";',
            "Console.print(cafe);",
            "Console.print(cafe.length());",
            'string abc = "abc";',
            "Console.print(abc.byteAt(0));",
            before="", corpus="Gallery")
        c = workspace.c("Gallery.Program")
        # Quotes, backslashes, control characters, `?` (trigraphs) and non-ASCII bytes are octal-escaped in C.
        self.assertIn('(uint8_t *)"what\\077\\077=no", 9', c)
        self.assertIn('(uint8_t *)"caf\\303\\251", 5', c)
        self.assertIn('(uint8_t *)"line1\\012line2", 11', c)
        self.assertIn('(uint8_t *)"\\042quoted\\042 \\134 slash", 16', c)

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
            "Console.print(names.length());",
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
                     "declares it", 'var s = "hello";')
        # A string cannot span lines or lack a closing quote.
        self.reports("Program.btrc:2:13: error E0001: a string is in double quotes on one line",
                     'string s = "unclosed;', before="", corpus="Gallery")
        # `@bytes` returns Address<u8>, which only a @native package can use directly.
        self.reports("Program.btrc:2:10: error E0123: only a package that says @native can name 'Address'",
                     'var p = @bytes("hi");', before="", corpus="Gallery")
        # Type mismatches report the string type cleanly.
        self.reports("Program.btrc:2:10: error E0103: expected i64, found string",
                     'i64 x = "hello";', before="", corpus="Gallery")


if __name__ == "__main__":
    unittest.main()
