"""@inline functions, methods, operators and properties across modules and interfaces.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import unittest

from test_language import Case


class Inline(Case):
    def test_inline_functions_methods_operators_and_properties_emit_static_inline(self):
        workspace = self.workspace("Gallery")
        helper_mod = (
            "@inline public i64 square(i64 x) {\n"
            "\treturn x * x;\n"
            "}\n\n"
            "public @inline i64 cube(i64 x = 2) {\n"
            "\treturn x * square(x);\n"
            "}\n\n"
            "@inline public T larger<T : IComparable>(T a, T b) {\n"
            "\treturn a < b ? b : a;\n"
            "}\n\n"
            "public interface IRead {\n"
            "\ti64 size { get; }\n"
            "\ti64 at(i64 index);\n"
            "}\n\n"
            "public class Gauge implements IRead {\n"
            "\tprivate i64 base;\n\n"
            "\tpublic Gauge(i64 base) {\n"
            "\t\tself.base = base;\n"
            "\t}\n\n"
            "\tprivate i64 bonus() {\n"
            "\t\treturn 1;\n"
            "\t}\n\n"
            "\t@inline private i64 doubled() {\n"
            "\t\treturn self.base * 2;\n"
            "\t}\n\n"
            "\tprivate @inline i64 tripled() {\n"
            "\t\treturn self.base * 3;\n"
            "\t}\n\n"
            "\t@inline public i64 size { get => self.base; }\n\n"
            "\tpublic @inline i64 at(i64 index) {\n"
            "\t\treturn self.doubled() + self.tripled() + self.bonus() + index;\n"
            "\t}\n\n"
            "\t@inline public i64 operator [](i64 index) {\n"
            "\t\treturn self.at(index);\n"
            "\t}\n\n"
            "\t@inline public static i64 addOne(i64 x) {\n"
            "\t\treturn x + 1;\n"
            "\t}\n"
            "}\n\n"
            "public class BaseOp {\n"
            "\tpublic i64 v { get => 1; }\n"
            "\tpublic i64 step(i64 x) { return x; }\n"
            "}\n\n"
            "public class FastOp extends BaseOp {\n"
            "\tprivate i64 raw = 5;\n"
            "\t@inline public override i64 v { get => self.raw; }\n"
            "\t@inline public override i64 step(i64 x) { return x + self.raw; }\n"
            "\t@inline public i64 rw {\n"
            "\t\tget { return self.raw; }\n"
            "\t\tset { self.raw = value; }\n"
            "\t}\n"
            "\t@inline public void bump(i64 d) {\n"
            "\t\tself.raw += d;\n"
            "\t}\n"
            "}\n\n"
            "public class Note {\n"
            "\tpublic i64 id;\n"
            "\tpublic Note(i64 id) { self.id = id; }\n"
            "\t~Note() { Console.print(0 - self.id); }\n"
            "}\n\n"
            "@inline public i64 useLocal(i64 x) {\n"
            "\tNote a = Note(x);\n"
            "\tNote b = Note(x + 1);\n"
            "\treturn a.id + b.id;\n"
            "}\n\n"
            "@inline public i64 fact(i64 n) {\n"
            "\treturn n <= 1 ? 1 : n * fact(n - 1);\n"
            "}\n\n"
            "@inline public bool isEven(i64 n) {\n"
            "\treturn n == 0 ? true : isOdd(n - 1);\n"
            "}\n\n"
            "@inline public bool isOdd(i64 n) {\n"
            "\treturn n == 0 ? false : isEven(n - 1);\n"
            "}\n"
        )
        workspace.write("Math2.btrc", helper_mod)
        workspace.main(
            "Console.print(square(5));",
            "Console.print(cube());",
            "Console.print(cube(3));",
            "Console.print(larger(i64(4), i64(9)));",
            "Gauge g = Gauge(10);",
            "Console.print(g.size);",
            "Console.print(g.at(2));",
            "Console.print(g[4]);",
            "IRead r = g;",
            "Console.print(r.size);",
            "Console.print(r.at(2));",
            "Console.print(Gauge.addOne(41));",
            "Vector<i64> xs = [7, 8];",
            "Console.print(xs.length);",
            "Console.print(xs[1]);",
            "FastOp fo = FastOp();",
            "fo.rw = 10;",
            "fo.bump(2);",
            "BaseOp bo = fo;",
            "Console.print(bo.v);",
            "Console.print(bo.step(3));",
            "Console.print(useLocal(10));",
            "Console.print(fact(5));",
            "Console.print(isEven(4));",
            before="import Gallery.Math2;\n\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result),
                         ["25", "8", "27", "9", "10", "53", "55", "10", "53", "42", "2", "8",
                          "12", "15", "-11", "-10", "21", "120", "true"])
        program_c = workspace.c("Gallery.Program")
        self.assertIn("static inline int64_t Gallery__Math2__square(int64_t x) {", program_c)
        self.assertIn("static inline int64_t Gallery__Math2__cube(int64_t x) {", program_c)
        self.assertIn("static inline int64_t Gallery__Math2__Gauge__at__direct__(void *self__, int64_t index) {",
                      program_c)
        self.assertIn("static inline int64_t Library__Core__Vector__Vector__length__1__i64__0__direct__(void *self__)",
                      program_c)
        self.assertIn("return self->storage->start[index];", program_c)

    def test_editing_toggling_inline_rebuilds_callers_across_modules(self):
        workspace = self.workspace("Hello")
        workspace.write("Lib.btrc", "@inline public i64 calc(i64 x) {\n\treturn x + 1;\n}\n")
        workspace.main("Console.print(calc(10));", before="import Hello.Lib;\n\n")
        first = workspace.build()
        self.assertEqual(first.diagnostics, [])
        self.assertEqual(workspace.output(first), ["11"])

        workspace.write("Lib.btrc", "@inline public i64 calc(i64 x) {\n\treturn x + 5;\n}\n")
        second = workspace.build()
        self.assertEqual(second.diagnostics, [])
        self.assertEqual(workspace.output(second), ["15"])
        self.assertIn("compile Hello.Program", second.ran())

        workspace.write("Lib.btrc", "public i64 calc(i64 x) {\n\treturn x + 7;\n}\n")
        third = workspace.build()
        self.assertEqual(third.diagnostics, [])
        self.assertEqual(workspace.output(third), ["17"])
        self.assertNotIn("static inline int64_t Hello__Lib__calc", workspace.c("Hello.Program"))

        workspace.write("Lib.btrc", "@inline public i64 calc(i64 x) {\n\treturn x + 9;\n}\n")
        fourth = workspace.build()
        self.assertEqual(fourth.diagnostics, [])
        self.assertEqual(workspace.output(fourth), ["19"])
        self.assertIn("static inline int64_t Hello__Lib__calc", workspace.c("Hello.Program"))

    def test_sibling_invalid_inline_fields_do_not_leak_duplicate_inline_error(self):
        workspace = self.workspace("Hello")
        workspace.main("Console.print(true);",
                       before="class A {\n\t@inline public i64 x = 1;\n\t@inline public i64 y = 2;\n}\n\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [
            "Program.btrc:2:2: error E0122: '@inline' is for a function or property with a body",
            "Program.btrc:3:2: error E0122: '@inline' is for a function or property with a body"])

    def test_inline_misuses_are_reported(self):
        for expected, before, line in (
                ("Program.btrc:1:9: error E0122: '@inline' is already on this declaration",
                 "@inline @inline i64 f(i64 x) {\n\treturn x;\n}\n\n", "Console.print(true);"),
                ("Program.btrc:1:1: error E0122: '@inline' is for a function or property with a body",
                 "@inline class A {\n}\n\n", "Console.print(true);"),
                ("Program.btrc:1:1: error E0122: '@inline' is for a function or property with a body",
                 "@inline const i64 X = 1;\n\n", "Console.print(true);"),
                ("Program.btrc:2:2: error E0122: '@inline' is for a function or property with a body",
                 "class A {\n\t@inline public i64 x = 1;\n}\n\n", "Console.print(true);"),
                ("Program.btrc:2:17: error E0122: '@inline' is only for value type constructors, not 'A'",
                 "class A {\n\t@inline public A() {}\n}\n\n", "Console.print(true);"),
                ("Program.btrc:2:2: error E0122: '@inline' is for a function or property with a body",
                 "abstract class A {\n\t@inline public abstract i64 f();\n}\n\n", "Console.print(true);"),
                ("Program.btrc:2:2: error E0122: '@inline' is for a function or property with a body",
                 "class A {\n\t@inline public i64 x { get; set; } = 0;\n}\n\n", "Console.print(true);"),
                ("Program.btrc:5:22: error E0128: 'f' replaces nothing: no type that 'B' extends has a function 'f' "
                 "that can be replaced",
                 "class A {\n\t@inline public i64 f() { return 1; }\n}\n"
                 "class B extends A {\n\tpublic override i64 f() { return 2; }\n}\n\n",
                 "Console.print(true);"),
                ("Program.btrc:5:22: error E0128: 'p' replaces nothing: no type that 'B' extends has a property 'p' "
                 "that can be replaced",
                 "class A {\n\t@inline public i64 p { get => 1; }\n}\n"
                 "class B extends A {\n\tpublic override i64 p { get => 2; }\n}\n\n",
                 "Console.print(true);")):
            with self.subTest(expected):
                self.reports(expected, line, before=before)


if __name__ == "__main__":
    unittest.main()
