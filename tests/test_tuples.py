"""Tuples and destructuring: variadic Tuple<T...>, var (a, b) = ..., and _ discards.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest test_tuples
"""

import unittest

from test_language import Case

TRACKED = (
    "class Tracked {\n"
    "\tpublic i64 id;\n"
    "\tpublic Tracked(i64 id) { self.id = id; }\n"
    "\t~Tracked() { Console.print(-self.id); }\n"
    "}\n\n"
)


class Tuples(Case):
    def test_returning_and_destructuring_tuples(self):
        before = (
            "(i64, string) parseHeader() {\n\treturn (7, \"riff\");\n}\n\n"
            "(i64, string, bool) describe() {\n\treturn (42, \"ok\", true);\n}\n\n"
            "(i8, string, bool, i64) quad() {\n\treturn (3, \"four\", false, 99);\n}\n\n"
        )
        self.prints(
            ["7", "riff", "42", "ok", "true", "3", "four", "false", "99"],
            "var (version, kind) = parseHeader();",
            "Console.print(version);",
            "Console.print(kind);",
            "var (code, label, ready) = describe();",
            "Console.print(code);",
            "Console.print(label);",
            "Console.print(ready);",
            "var (a, b, c, d) = quad();",
            "Console.print(a);",
            "Console.print(b);",
            "Console.print(c);",
            "Console.print(d);",
            before=before,
            corpus="Gallery",
        )

    def test_plain_tuples_emit_no_rc_helpers(self):
        before = "(i64, bool) pair() {\n\treturn (9, true);\n}\n\n"
        workspace = self.prints(
            ["9", "true"],
            "var p = pair();",
            "var q = p;",
            "var (a, b) = q;",
            "Console.print(a);",
            "Console.print(b);",
            before=before,
        )
        c_text = workspace.c("Hello.Program")
        self.assertIn("typedef struct Tuple__2__i64__0__bool__0", c_text)
        self.assertNotIn("Tuple__2__i64__0__bool__0__retain__", c_text)
        self.assertNotIn("Tuple__2__i64__0__bool__0__release__", c_text)

    def test_discard_releases_reference_counted_elements_immediately(self):
        before = TRACKED + (
            "(Tracked, Tracked) makePair(i64 a, i64 b) {\n\treturn (Tracked(a), Tracked(b));\n}\n\n"
            "(Tracked, i64, Tracked) makeTriple() {\n\treturn (Tracked(3), 10, Tracked(4));\n}\n\n"
        )
        self.prints(
            ["-2", "100", "1", "-5", "-6", "200", "-3", "-4", "300", "10", "-1"],
            "var (kept, _) = makePair(1, 2);",
            "Console.print(i64(100));",
            "Console.print(kept.id);",
            "var (_, _) = makePair(5, 6);",
            "Console.print(i64(200));",
            "var (_, mid, _) = makeTriple();",
            "Console.print(i64(300));",
            "Console.print(mid);",
            before=before,
        )

    def test_rc_tuple_copy_reassign_temporary_and_field_retention(self):
        before = TRACKED + (
            "class Holder {\n"
            "\tpublic (i64, Tracked) pair;\n"
            "\tpublic Holder(i64 n, Tracked t) { self.pair = (n, t); }\n"
            "}\n\n"
            "i64 inspect(Holder h, (i64, Tracked) arg) {\n"
            "\th.pair = (99, Tracked(9));\n"
            "\tvar (n, t) = arg;\n"
            "\treturn n + t.id;\n"
            "}\n\n"
        )
        self.prints(
            ["-1", "10", "-2", "4", "-9"],
            "(i64(1), Tracked(1));",
            "Console.print(i64(10));",
            "var h = Holder(2, Tracked(2));",
            "var total = inspect(h, h.pair);",
            "Console.print(total);",
            before=before,
        )

    def test_nested_tuples_and_deferred_literal_inference(self):
        before = (
            "(i8, (u16, f32)) nested() {\n\treturn (1, (2, 3));\n}\n\n"
            "(i64, (i64, string)) deep() {\n\treturn (5, (6, \"hi\"));\n}\n\n"
        )
        self.prints(
            ["1", "2", "3", "5", "6", "hi"],
            "var (a, inner) = nested();",
            "var (b, c) = inner;",
            "Console.print(a);",
            "Console.print(b);",
            "Console.print(c);",
            "var (x, rest) = deep();",
            "var (y, s) = rest;",
            "Console.print(x);",
            "Console.print(y);",
            "Console.print(s);",
            before=before,
            corpus="Gallery",
        )

    def test_tuples_with_optionals_collections_generics_and_modules(self):
        helper = (
            "public (i64, string) header(i64 v) {\n\treturn (v, \"wav\");\n}\n"
        )
        before = (
            "import Gallery.Helper;\n\n"
            "(T, i64) tag<T>(T value) {\n\treturn (value, 1);\n}\n\n"
            "T firstOf<T, U>((T, U) pair) {\n\tvar (first, _) = pair;\n\treturn first;\n}\n\n"
            "class Box<T> {\n\tpublic T item;\n\tpublic Box(T item) { self.item = item; }\n}\n\n"
            "(i64, string)? maybe(bool ok) {\n\treturn ok ? (8, \"yes\") : null;\n}\n\n"
        )
        self.prints(
            ["7", "wav", "9", "1", "hi", "1", "yes", "8", "10", "20", "3", "box"],
            "var (v, kind) = header(7);",
            "Console.print(v);",
            "Console.print(kind);",
            "var (t1, c1) = tag(i64(9));",
            "Console.print(t1);",
            "Console.print(c1);",
            "var (t2, c2) = tag(\"hi\");",
            "Console.print(t2);",
            "Console.print(c2);",
            "var opt = maybe(true);",
            "if (opt != null) {",
            "\tvar (n, word) = opt;",
            "\tConsole.print(word);",
            "\tConsole.print(n);",
            "}",
            "Vector<(i64, string)> items = [(10, \"ten\"), (20, \"twenty\")];",
            "Console.print(firstOf(items[0]));",
            "Console.print(firstOf(items[1]));",
            "var box = Box<(i64, string)>((3, \"box\"));",
            "var (bn, bs) = box.item;",
            "Console.print(bn);",
            "Console.print(bs);",
            before=before,
            corpus="Gallery",
            Helper=helper,
        )

    def test_each_value_of_a_written_tuple_converts_by_itself(self):
        before = TRACKED + (
            "interface IShape { i64 sides(); }\n"
            "class Square implements IShape { public Square() {} public i64 sides() { return 4; } }\n"
            "(i32, i32?) pair(i32 x) { return (x, 2); }\n"
            "(i64, string?) named() { return (1, \"x\"); }\n"
            "i64 sidesOf((string, IShape) named) { var (_, shape) = named; return shape.sides(); }\n"
            "(i64, Tracked?) tracked() { return (1, Tracked(7)); }\n"
        )
        self.prints(
            ["(4, 2)", "(1, \"x\")", "(null, 2, 3)", "4", "[(\"a\", 1), (\"b\", null)]", "7", "-7"],
            "Console.print(f\"{pair(4)}\");",
            "Console.print(f\"{named()}\");",
            "(i32?, f32, u8?) three = (null, 2, 3);",
            "Console.print(f\"{three}\");",
            "Console.print(sidesOf((\"a\", Square())));",
            "Vector<(string, i64?)> all = [(\"a\", 1), (\"b\", null)];",
            "Console.print(f\"{all}\");",
            "var (_, last) = tracked();",
            "if (last != null) { Console.print(last.id); }",
            before=before,
            corpus="Gallery",
        )
        self.reports(
            "Program.btrc:6:26: error E0103: expected (i32, i32?), found (i32, i32)",
            "(i32, i32?) converted = plain;",
            before="const (i32, i32) plain = (1, 2);\n\n\n\n",
            corpus="Gallery",
        )

    def test_shadowing_destructure_reads_outer_tuple_first(self):
        before = "(i64, string) pair() {\n\treturn (11, \"ok\");\n}\n\n"
        self.prints(
            ["11", "ok", "11"],
            "var p = pair();",
            "if (true) {",
            "\tvar (p, s) = p;",
            "\tConsole.print(p);",
            "\tConsole.print(s);",
            "}",
            "var (orig, _) = p;",
            "Console.print(orig);",
            before=before,
            corpus="Gallery",
        )

    def test_tuple_errors(self):
        before = "(i64, string) pair() {\n\treturn (1, \"a\");\n}\n\n"
        self.reports(
            "Program.btrc:6:18: error E0103: expected 3 elements, found (i64, string)",
            "var (a, b, c) = pair();",
            before=before,
            corpus="Gallery",
        )
        self.reports(
            "Program.btrc:6:15: error E0103: expected a tuple, found i64",
            "var (a, b) = i64(42);",
            before=before,
            corpus="Gallery",
        )
        self.reports(
            "Program.btrc:6:10: error E0111: 'x' is already declared in this scope",
            "var (x, x) = pair();",
            before=before,
            corpus="Gallery",
        )
        self.reports(
            "Program.btrc:7:15: error E0119: this may have no value: check it with `!= null` first",
            "(i64, string)? opt = null;",
            "var (a, b) = opt;",
            before=before,
            corpus="Gallery",
        )
        self.reports(
            "Program.btrc:6:2: error E0102: '(void, i64)' is no type: void has no values",
            "(void, i64) bad = (1, 2);",
            before=before,
            corpus="Gallery",
        )
        self.reports(
            "Program.btrc:6:15: error E0104: can't infer which type this is: write out its type, such as (i64, string), "
            "or a number's, such as i64(1)",
            "var (a, b) = (1, \"a\");",
            before=before,
            corpus="Gallery",
        )
        # Tuple requires at least 2 type arguments (rejects Tuple<> and Tuple<i64> without crashing or empty struct).
        self.reports(
            "Program.btrc:6:2: error E0102: 'Tuple' takes at least 2 type arguments, not 0",
            "Tuple<> bad = (1, 2);",
            before=before,
            corpus="Gallery",
        )
        self.reports(
            "Program.btrc:6:2: error E0102: 'Tuple' takes at least 2 type arguments, not 1",
            "Tuple<i64> bad = i64(1);",
            before=before,
            corpus="Gallery",
        )
        # Deferred variadic tuple mismatch reports "a tuple", not internal pack variable names.
        self.reports(
            "Program.btrc:6:10: error E0103: expected i64, found a tuple",
            "i64 x = (i64(1), 2, 3);",
            before=before,
            corpus="Gallery",
        )

    def test_module_const_tuple_and_optional_tuple_fallback(self):
        before = TRACKED + (
            "const (i64, i64) ORIGIN = (3, 4);\n\n"
            "(i64, Tracked)? maybePair(bool ok) {\n"
            "\treturn ok ? (i64(7), Tracked(7)) : null;\n"
            "}\n\n"
        )
        self.prints(
            ["3", "4", "7", "7", "9", "9", "5", "-10", "-9", "-7", "-5"],
            "var (ox, oy) = ORIGIN;",
            "Console.print(ox);",
            "Console.print(oy);",
            "var a = maybePair(true) || (i64(8), Tracked(8));",
            "var (an, at) = a;",
            "Console.print(an);",
            "Console.print(at.id);",
            "a = (i64(0), Tracked(5));",
            "var b = maybePair(false) || (i64(9), Tracked(9));",
            "var (bn, bt) = b;",
            "Console.print(bn);",
            "Console.print(bt.id);",
            "bt = Tracked(10);",
            "Console.print(i64(5));",
            before=before,
        )


if __name__ == "__main__":
    unittest.main()
