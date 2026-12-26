"""First-class functions, arrow closures, captures, ARC, effects, and Vector functional methods."""

from __future__ import annotations

import unittest

from test_build import Workspace
from test_language import Case
from manifests import manifest


class FunctionCase(Case):
    def prints(self, expected, *lines, before="", corpus="Gallery", **modules):
        return super().prints(expected, *lines, before=before, corpus=corpus, **modules)

    def reports(self, expected, *lines, before="", corpus="Gallery", **modules):
        return super().reports(expected, *lines, before=before, corpus=corpus, **modules)


class FunctionEffectsAndRealtime(FunctionCase):
    def test_realtime_zero_allocation_static_closures_and_no_error_checks(self):
        before = (
            "@realtime i64 addOne(i64 x) { return x + 1; }\n\n"
            "class Math {\n"
            "\t@realtime public static i64 square(i64 x) { return x * x; }\n"
            "}\n\n"
            "@realtime i64 apply(@realtime Function<i64(i64)> cb, i64 v) {\n"
            "\treturn cb(v);\n"
            "}\n\n"
            "@realtime i64 runAll(i64 x) {\n"
            "\tvar a = apply((i64 v) => v * 2, x);\n"
            "\tvar b = apply(addOne, a);\n"
            "\tvar c = apply(Math.square, b);\n"
            "\treturn c;\n"
            "}\n\n"
            # Capturing closure created OUTSIDE @realtime whose body is pure can be passed INTO @realtime!
            "@realtime Function<i64(i64)> makeAdder(i64 k) {\n"
            "\treturn (i64 x) => x + k;\n"
            "}\n\n"
            "@noThrow @alloc(none) i64 stacked(@noThrow @alloc(none) Function<i64(i64)> f, i64 x) {\n"
            "\treturn f(x);\n"
            "}\n\n"
        )
        ws = self.prints(
            ["81", "15", "9"],
            "Console.print(runAll(4));",
            "var plusTen = makeAdder(10);",
            "Console.print(apply(plusTen, 5));",
            "Console.print(stacked((i64 v) => v + 2, 7));",
            before=before,
            corpus="Gallery",
        )
        c = ws.c("Gallery.Program")
        # Non-capturing lambdas and function references use static const with references__ = -1.
        self.assertIn(".references__ = -1", c)
        self.assertIn("static const Closure__", c)
        # @realtime `apply` invoking `@realtime Function<...>` emits zero `btrc__failed__()` checks!
        apply_fn = c.split("int64_t Gallery__Program__apply(")[1].split("\n}\n")[0]
        self.assertNotIn("btrc__failed__", apply_fn)

    def test_realtime_rejects_capturing_bound_and_effectful_closures_including_cross_module(self):
        # Capturing closure inside @realtime allocates -> E0136.
        self.reports(
            "Program.btrc:2:9: error E0136: '(' has effect 'allocates', forbidden here (allocates)",
            "Console.print(i64(0));",
            before="@realtime public Function<i64()> bad(i64 x) {\n\treturn () => x;\n}\n\n",
            corpus="Gallery",
        )
        # Bound method inside @realtime allocates -> E0136.
        self.reports(
            "Program.btrc:6:10: error E0136: '.' has effect 'allocates', forbidden here (allocates)",
            "Console.print(i64(0));",
            before="public class C {\n\t@realtime public i64 f() { return 1; }\n}\n\n"
                   "@realtime public Function<i64()> bad(C c) {\n\treturn c.f;\n}\n\n",
            corpus="Gallery",
        )
        # Direct lambda passed to @realtime cannot print -> E0136.
        self.reports(
            "Program.btrc:3:19: error E0136: 'Console.print' has effect 'allocates', forbidden here (allocates)",
            "Console.print(i64(0));",
            before="void run(@realtime Function<i64(i64)> f) {}\n"
                   "void bad() {\n\trun((i64 x) => { Console.print(x); return x; });\n}\n\n",
            corpus="Gallery",
        )
        # Transitive cross-module violation inside a @realtime lambda inside a plain function!
        ws = Workspace(self, "Gallery")
        ws.write("Helper.btrc", "public void noisy() { Console.print(i64(1)); }\n")
        ws.main(
            "@realtime Function<void()> cb = () => { noisy(); };",
            "cb();",
            before="import Gallery.Helper;\n\n",
        )
        diags = ws.build().diagnostics
        self.assertEqual(len(diags), 1)
        self.assertIn("error E0136:", diags[0])
        self.assertIn("noisy", diags[0])
        # Editing Helper.btrc to be pure clears the error incrementally!
        ws.write("Helper.btrc", "public void noisy() {}\n")
        self.assertEqual(ws.build().diagnostics, [])


class VectorFunctionalAndInline(FunctionCase):
    def test_incremental_nothrow_toggle_and_parallel_determinism(self):
        ws = Workspace(self, "Gallery")
        ws.write("Callee.btrc", "public i64 work(i64 x) { return x + 1; }\n")
        ws.main(
            "var f = work;",
            "Console.print(f(4));",
            before="import Gallery.Callee;\n\n",
        )
        res1 = ws.build(jobs=1)
        self.assertEqual(res1.diagnostics, [])
        c_before = ws.c("Gallery.Program")
        self.assertIn("btrc__failed__", c_before)
        # Parallel build emits byte-identical C.
        ws2 = Workspace(self, "Gallery")
        ws2.write("Callee.btrc", "public i64 work(i64 x) { return x + 1; }\n")
        ws2.main("var f = work;", "Console.print(f(4));", before="import Gallery.Callee;\n\n")
        self.assertEqual(ws2.build(jobs=4).diagnostics, [])
        self.assertEqual(c_before, ws2.c("Gallery.Program"))
        # Adding @noThrow to work removes `btrc__failed__` on `f(4)`!
        ws.write("Callee.btrc", "@noThrow public i64 work(i64 x) { return x + 1; }\n")
        self.assertEqual(ws.build().diagnostics, [])
        self.assertNotIn("btrc__failed__", ws.c("Gallery.Program"))


class FunctionErrors(FunctionCase):
    def test_control_flow_narrowing_type_and_native_errors(self):
        self.reports(
            "Program.btrc:2:33: error E0117: 'break' is only for a loop or a branch",
            "while (true) { var f = () => { break; }; break; }",
            corpus="Gallery",
        )
        self.reports(
            "Program.btrc:2:33: error E0117: 'continue' is only for the body of a loop",
            "while (true) { var f = () => { continue; }; break; }",
            corpus="Gallery",
        )
        self.reports(
            "Program.btrc:2:26: error E0109: closure returns i64, but it can reach its end without returning",
            "Function<i64(bool)> f = (b) => { if (b) { return 1; } };",
            corpus="Gallery",
        )
        self.reports(
            "Program.btrc:2:50: error E0109: can't mix empty 'return' and valued 'return' in a closure",
            "var f = (bool b) => { if (b) { return i64(1); } return; };",
            corpus="Gallery",
        )
        # Mutating an outer narrowed optional drops narrowing inside a closure -> E0119.
        self.reports(
            "Program.btrc:6:17: error E0119: this may have no value: put it in a variable, and check that with `!= null` first",
            "string? s = \"hi\";",
            "if (s != null) {",
            "\tvar f = () => s.length;",
            "\ts = null;",
            "\tConsole.print(f());",
            "}",
            corpus="Gallery",
        )
        self.reports(
            "Program.btrc:4:17: error E0121: this may have no value: call the method with `?.`, or check it with `!= null` first",
            "string? s = \"hi\";",
            "if (s != null) {",
            "\tvar f = () => s.byteAt(0);",
            "\ts = null;",
            "\tConsole.print(f());",
            "}",
            corpus="Gallery",
        )
        # Immutable outer narrowed optional stays narrowed safely!
        self.prints(
            ["2"],
            "string? s = \"hi\";",
            "if (s != null) { var f = () => s.length; Console.print(f()); }",
            corpus="Gallery",
        )
        # Calling non-callable, unchecked optional closure, bare untyped lambda, void param, invalid effect, native fn.
        self.reports(
            "Program.btrc:3:2: error E0106: no 'n' takes (a number)",
            "i64 n = 5;",
            "n(1);",
            corpus="Gallery",
        )
        self.reports(
            "Program.btrc:3:5: error E0106: no '(' takes (i64, a number)",
            "i64 n = 5;",
            "(n)(1);",
            corpus="Gallery",
        )
        self.reports(
            "Program.btrc:3:2: error E0119: this may have no value: check it with `!= null` first",
            "Function<void()>? cb = null;",
            "cb();",
            corpus="Gallery",
        )
        self.reports(
            "Program.btrc:2:10: error E0104: can't infer which type this is",
            "var f = (x) => x * 2;",
            corpus="Gallery",
        )
        self.reports(
            "Program.btrc:2:10: error E0104: can't infer which type this is",
            "var f = () => 42;",
            corpus="Gallery",
        )
        self.reports(
            "Program.btrc:2:2: error E0102: 'Function<i64(void)>' is no type: void has no values",
            "Function<i64(void)> f = () => 1;",
            corpus="Gallery",
        )
        self.reports(
            "Program.btrc:2:2: error E0139: effect qualifier on 'Function<void()>' must restrict an effect",
            "@blocking(io) Function<void()> f = () => {};",
            corpus="Gallery",
        )
        ws_nat = Workspace(self, "Gallery")
        ws_nat.write("btrc.toml", manifest("Gallery", native=True))
        ws_nat.main("var f = raw;", before="@native void raw();\n\n")
        self.assertEqual(ws_nat.build().diagnostics,
                         ["Program.btrc:4:10: error E0139: 'raw' is native and can't be used as a function value"])
        self.reports(
            "Program.btrc:4:16: error E0101: 'Box' is a type, not a variable",
            "Console.print(Box);",
            before="class Box {}\n\n",
            corpus="Gallery",
        )
        self.reports(
            "Program.btrc:1:27: error E0118: the value of a module's constant is made of numbers, texts, operators and other "
            "constants",
            "Console.print(i64(0));",
            before="const Function<i64()> F = () => 1;\n\n",
            corpus="Gallery",
        )
        self.reports(
            "Program.btrc:1:29: error E0118: the value of a module's constant is made of numbers, texts, operators and other "
            "constants",
            "Console.print(i64(0));",
            before="const i64 X = (() => i64(1))();\n\n",
            corpus="Gallery",
        )
        # @native static method -> E0139 (not E0101), Function<void?()> -> E0102, nested invalid effect -> E0139.
        ws_nat2 = Workspace(self, "Gallery")
        ws_nat2.write("btrc.toml", manifest("Gallery", native=True))
        ws_nat2.main("var f = Raw.ping;", before="class Raw {\n\t@native static void ping();\n}\n\n")
        self.assertEqual(ws_nat2.build().diagnostics,
                         ["Program.btrc:6:14: error E0139: 'Raw.ping' is native and can't be used as a function value"])
        self.reports(
            "Program.btrc:2:19: error E0102: 'Function<void?()>' is no type: void? has no values",
            "Function<void?()>? f = null;",
            corpus="Gallery",
        )
        self.reports(
            "Program.btrc:2:32: error E0139: effect qualifier on 'Function<void()>' must restrict an effect",
            "@blocking(io) Function<void()>? f = null;",
            corpus="Gallery",
        )
        # Void binding to generic type parameter (`map`, `callIt`) and `return voidExpr;` inside block lambdas -> E0103.
        self.reports(
            "Program.btrc:3:9: error E0103: expected a value, found void",
            "Vector<i64> xs = [1, 2];",
            "xs.map((x) => Console.print(x));",
            corpus="Gallery",
        )
        self.reports(
            "Program.btrc:4:9: error E0103: expected a value, found void",
            "callIt(() => {});",
            before="T callIt<T>(Function<T()> g) { T x = g(); return x; }\n\n",
            corpus="Gallery",
        )
        self.reports(
            "Program.btrc:2:30: error E0103: expected a value, found void",
            "var f = (i64 x) => { return Console.print(x); };",
            corpus="Gallery",
        )
        # Narrowing a boxed (closure-mutated) optional local is forbidden to prevent null dereference.
        self.reports(
            "Program.btrc:11:18: error E0119: this may have no value: put it in a variable, and check that with `!= null` first",
            "Box? b = Box(1);",
            "var clear = () => { b = null; };",
            "if (b != null) {",
            "\tclear();",
            "\tConsole.print(b.x);",
            "}",
            before="class Box {\n\tpublic i64 x;\n\tpublic Box(i64 x) { self.x = x; }\n}\n\n",
            corpus="Gallery",
        )


class JudgeRegressions(FunctionCase):
    def test_shadowing_context_conversions_overlapping_effects_and_no_dead_cells(self):
        before = (
            "class Base { public i64 v; public Base(i64 v) { self.v = v; } }\n\n"
            "class Sub extends Base { public Sub(i64 v) { super(v); } }\n\n"
            "i64 doubleVal(i64 x) { return x * 2; }\n\n"
            "i64 runShadowParam(Function<i64(i64)> doubleVal) { return doubleVal(5); }\n\n"
            "const i64 LIMIT = 10;\n\n"
            "i64 useDefaultShadow(Function<i64(i64)> doubleVal = doubleVal) { return doubleVal(4); }\n\n"
            "@realtime i64 runRt(@realtime @noThrow Function<i64()> f) { return f(); }\n\n"
        )
        ws = self.prints(
            ["50", "30", "70", "11", "8", "10", "7", "9", "5", "6", "12", "15", "20", "caught"],
            "Console.print(runShadowParam((x) => x * 10));",
            "Function<i64(i64)> doubleVal = (x) => x * 10;",
            "Console.print(doubleVal(3));",
            "{ var triple = doubleVal; Console.print(triple(7)); }",
            "{ i64 LIMIT = LIMIT + 1; Console.print(LIMIT); }",
            "Console.print(useDefaultShadow());",
            "{ var (LIMIT, _) = (LIMIT, i64(0)); Console.print(LIMIT); }",
            # Context-driven conversions, optional @realtime, nested @realtime, throw-only lambda.
            "Function<Base()> f1 = () => Sub(7);",
            "Console.print(f1().v);",
            "Function<IError()> f2 = () => Error(\"oops\");",
            "Console.print(f2().message().length + 5);",
            "Function<i64?()> f3 = () => i64(5);",
            "Console.print(f3() || 0);",
            "Function<i64()> f4 = () => i32(6);",
            "Console.print(f4());",
            "Function<i64(i64)> f5 = (i64 x) => i32(x + 2);",
            "Console.print(f5(10));",
            "@realtime Function<i64()>? f6 = () => i64(15);",
            "if (f6 != null) { Console.print(runRt(f6)); }",
            "@realtime Function<void()>? f6v = () => {};",
            "if (f6v != null) { f6v(); }",
            "Function<@realtime Function<i64()>()> f7 = () => () => i64(20);",
            "Console.print(runRt(f7()));",
            "@noThrow @realtime Function<void()> ov1 = () => {};",
            "@realtime @noThrow Function<void()> ov2 = () => {};",
            "ov1(); ov2();",
            "Function<i64()> f8 = () => { throw Error(\"boom\"); };",
            "try { Console.print(f8()); } catch (Error e) { Console.print(\"caught\"); }",
            before=before,
            corpus="Gallery",
        )
        # Immutable captures must not emit dead `btrc__cell__` structs.
        ws_imm = self.prints(
            ["42"],
            "i64 k = 40;",
            "var add = (i64 x) => x + k;",
            "Console.print(add(2));",
            corpus="Gallery",
        )
        self.assertNotIn("btrc__cell__", ws_imm.c("Gallery.Program"))
        # Cross-module self-shadowing `var work = work;`.
        ws_cm = Workspace(self, "Gallery")
        ws_cm.write("Mod.btrc", "public i64 work(i64 x) { return x + 1; }\n")
        ws_cm.main("var work = work;", "Console.print(work(6));", before="import Gallery.Mod;\n\n")
        res = ws_cm.build()
        self.assertEqual(res.diagnostics, [])
        self.assertEqual(ws_cm.output(res), ["7"])


if __name__ == "__main__":
    unittest.main()
