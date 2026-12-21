"""First-class functions, arrow closures, captures, ARC, effects, and Vector functional methods."""

from __future__ import annotations

import subprocess
import unittest

from test_build import Workspace
from test_language import Case


class FunctionCase(Case):
    def prints(self, expected, *lines, before="", corpus="Gallery", **modules):
        return super().prints(expected, *lines, before=before, corpus=corpus, **modules)

    def reports(self, expected, *lines, before="", corpus="Gallery", **modules):
        return super().reports(expected, *lines, before=before, corpus=corpus, **modules)


class FunctionTypesAndLambdas(FunctionCase):
    def test_types_spelling_optionals_and_containers(self):
        self.prints(
            ["10", "7", "9", "42", "5", "6", "ok"],
            "Function<i64(i64)> dbl = (i64 x) => x * 2;",
            "Function<i64()> seven = () => 7;",
            "Function<i64(i64 a, i64 b)> sum = (a, b) => a + b;",
            "Console.print(dbl(5));",
            "Console.print(seven());",
            "Console.print(sum(4, 5));",
            "Function<Function<i64(i64)>(i64)> curried = (x) => (y) => x + y;",
            "Console.print(curried(40)(2));",
            "Vector<Function<i64(i64)>> fns = [(x) => x + 1, (x) => x + 2];",
            "Console.print(fns[0](4));",
            "Console.print(fns[1](4));",
            "Function<void(string msg)>? opt = null;",
            "if (opt != null) { opt(\"no\"); }",
            "opt = (string msg) => { Console.print(msg); };",
            "if (opt != null) { opt(\"ok\"); }",
            corpus="Gallery",
        )
        # Fallback `||` on optional closures, tuple and data enum holding closures.
        self.prints(
            ["10", "20", "15"],
            "Function<i64(i64)>? maybe = null;",
            "var fn = maybe || ((i64 x) => x * 2);",
            "Console.print(fn(5));",
            "var pair = ((i64 x) => x * 4, i64(5));",
            "var (f, n) = pair;",
            "Console.print(f(n));",
            "Action act = Action.Run((x) => x * 3);",
            "switch (act) { case Action.None: Console.print(i64(0)); case Action.Run(cb): Console.print(cb(5)); }",
            before="enum Action { None, Run(Function<i64(i64)> cb) }\n\n",
            corpus="Gallery",
        )

    def test_parser_disambiguation_and_lambda_forms(self):
        self.prints(
            ["10", "3", "7", "6", "1", "2", "11", "ok"],
            "var a = (i64 x) => x * 2;",
            "var b = (i64 x, i64 y) => x + y;",
            "var c = ((i64, i64) p) => { var (x, y) = p; return x + y; };",
            "Console.print(a(5));",
            "Console.print(b(1, 2));",
            "Console.print(c((3, 4)));",
            "Console.print(((i64 x) => x + 1)(5));",
            # Parenthesized expressions, nested tuples, map-returning arrow lambda, strings with `) => `.
            "var nested = ((i64(1), i64(2)), (i64(3), i64(4)));",
            "var (left, _) = nested;",
            "var (x1, x2) = left;",
            "Console.print(x1);",
            "Console.print(x2);",
            "var mkMap = (i64 v) => {\"k\": v + 1};",
            "Console.print(mkMap(10)[\"k\"] || 0);",
            "string trick = (\") => \");",
            "var empty = () => {};",
            "empty();",
            "if (trick.length > 0) { Console.print(\"ok\"); }",
            corpus="Gallery",
        )

    def test_block_lambda_return_inference_and_conversions(self):
        self.prints(
            ["5", "0", "9", "yes"],
            "var clamp = (i64 x) => { if (x > 0) { return x; } return 0; };",
            "Console.print(clamp(5));",
            "Console.print(clamp(-3));",
            "Function<i64()> deferred = () => { return 9; };",
            "Console.print(deferred());",
            "var widenRet = (bool flag) => { if (flag) { i32 small = 1; return small; } i64 big = 2; return big; };",
            "if (widenRet(true) + widenRet(false) == 3) { Console.print(\"yes\"); }",
            corpus="Gallery",
        )


class FunctionValues(FunctionCase):
    def test_top_level_static_enum_bound_field_and_property_callables(self):
        before = (
            "i64 triple(i64 x) { return x * 3; }\n\n"
            "T id<T>(T x) { return x; }\n\n"
            "enum Edit { None, Gain(i64 amount) }\n\n"
            "interface IArea { i64 area(); }\n\n"
            "class Shape implements IArea {\n"
            "\tpublic i64 side;\n"
            "\tpublic Shape(i64 s) { self.side = s; }\n"
            "\tpublic i64 area() { return self.side * self.side; }\n"
            "\tpublic static i64 add(i64 a, i64 b) { return a + b; }\n"
            "}\n\n"
            "class TallShape extends Shape {\n"
            "\tpublic TallShape(i64 s) { super(s); }\n"
            "\tpublic override i64 area() { return self.side * 10; }\n"
            "}\n\n"
            "class Box<T> {\n"
            "\tpublic T value;\n"
            "\tpublic Box(T v) { self.value = v; }\n"
            "\tpublic static Box<T> make(T v) { return Box<T>(v); }\n"
            "}\n\n"
            "class Holder {\n"
            "\tpublic Function<i64(i64)> cb;\n"
            "\tpublic Holder(Function<i64(i64)> f) { self.cb = f; }\n"
            "\tpublic Function<i64(i64)> handler { get => self.cb; }\n"
            "\tpublic i64 run(i64 x) { return self.cb(x); }\n"
            "}\n\n"
        )
        self.prints(
            ["12", "7", "9", "5", "40", "40", "8", "18", "21", "24", "27"],
            "Function<i64(i64)> f1 = triple;",
            "Console.print(f1(4));",
            "Function<i64(i64)> f2 = id;",
            "Console.print(f2(7));",
            "var f3 = Shape.add;",
            "Console.print(f3(4, 5));",
            "Function<Edit(i64)> mkEdit = Edit.Gain;",
            "switch (mkEdit(5)) { case Edit.None: Console.print(i64(0)); case Edit.Gain(a): Console.print(a); }",
            "Shape s = TallShape(4);",
            "var boundVirtual = s.area;",
            "Console.print(boundVirtual());",
            "IArea iface = s;",
            "var boundIface = iface.area;",
            "Console.print(boundIface());",
            "Function<Box<i64>(i64)> mkBox = Box.make;",
            "Console.print(mkBox(8).value);",
            "var h = Holder(triple);",
            "Console.print(h.run(6));",
            "Console.print(h.cb(7));",
            "Console.print(h.handler(8));",
            "Holder? maybe = h;",
            "if (maybe != null) { Console.print(maybe.cb(9)); }",
            before=before,
            corpus="Gallery",
        )


class CapturesAndArc(FunctionCase):
    NOTE = (
        "class Note {\n"
        "\tpublic i64 id;\n"
        "\tpublic Note(i64 id) { self.id = id; }\n"
        "\t~Note() { Console.print(-self.id); }\n"
        "}\n\n"
    )

    def test_immutable_rc_and_self_captures_drop_once(self):
        before = (
            self.NOTE
            + "Function<i64()> makeReader(i64 id) {\n"
            "\tNote n = Note(id);\n"
            "\treturn () => n.id;\n"
            "}\n\n"
            "class Counter {\n"
            "\tpublic i64 count;\n"
            "\tpublic Counter(i64 start) { self.count = start; }\n"
            "\tpublic Function<i64(i64)> adder() {\n"
            "\t\treturn (i64 step) => { self.count += step; return self.count; };\n"
            "\t}\n"
            "\t~Counter() { Console.print(i64(-99)); }\n"
            "}\n\n"
        )
        self.prints(
            ["7", "-7", "15", "20", "-99"],
            "{ var r = makeReader(7); Console.print(r()); }",
            "{ var add = Counter(10).adder(); Console.print(add(5)); Console.print(add(5)); }",
            before=before,
            corpus="Gallery",
        )

    def test_mutable_captures_shared_cells_rc_reassignment_and_3_levels(self):
        before = (
            self.NOTE
            + "i64 callBoth(Note first, Function<i64()> mutate) {\n"
            "\ti64 after = mutate();\n"
            "\treturn first.id + after;\n"
            "}\n\n"
            "Function<i64()> makeParamCounter(i64 start) {\n"
            "\treturn () => { start += 1; return start; };\n"
            "}\n\n"
            "Function<Function<i64()>()> makeNested(i64 base) {\n"
            "\ti64 total = base;\n"
            "\treturn () => {\n"
            "\t\treturn () => { total += 10; return total; };\n"
            "\t};\n"
            "}\n\n"
        )
        self.prints(
            ["1", "1", "102", "103", "11", "12", "15", "25", "-1", "3", "-2"],
            "i64 count = 0;",
            "var inc = () => { count += 1; return count; };",
            "var peek = () => count;",
            "Console.print(inc());",
            "Console.print(peek());",
            "count = 102;",
            "Console.print(peek());",
            "Console.print(inc());",
            "var pc = makeParamCounter(10);",
            "Console.print(pc());",
            "Console.print(pc());",
            "var inner = makeNested(5)();",
            "Console.print(inner());",
            "Console.print(inner());",
            # Mutable RC local passed to a callee that invokes a closure reassigning the same cell:
            # `from_field` temporary keeps Note(1) alive across `mutate()` until call ends!
            "{ Note cur = Note(1); var swap = () => { cur = Note(2); return cur.id; }; "
            "i64 r = callBoth(cur, swap); Console.print(r); }",
            before=before,
            corpus="Gallery",
        )

    def test_mutable_capture_in_destructure_case_catch_lambda_param_and_unwind(self):
        before = (
            self.NOTE
            + "enum E { Val(i64 n) }\n\n"
            "class Boom extends Error {\n"
            "\tpublic Boom(string m) { super(m); }\n"
            "}\n\n"
        )
        self.prints(
            ["11", "21", "4", "-6", "-5", "99", "caught"],
            "var (a, _) = (i64(10), i64(0));",
            "var bumpA = () => { a += 1; return a; };",
            "Console.print(bumpA());",
            "E e = E.Val(20);",
            "switch (e) { case E.Val(v): var bumpV = () => { v += 1; return v; }; Console.print(bumpV()); }",
            "var makeLamParam = (i64 p) => { return () => { p += 1; return p; }; };",
            "var lp = makeLamParam(3);",
            "Console.print(lp());",
            # Mutable capture of catch variable & throwing inside a capturing closure with ARC unwind.
            "try {\n"
            "\tNote kept = Note(5);\n"
            "\tvar fail = () => {\n"
            "\t\tNote inner = Note(6);\n"
            "\t\tif (kept.id > 0 && inner.id > 0) { throw Boom(\"bad\"); }\n"
            "\t\treturn i64(0);\n"
            "\t};\n"
            "\tConsole.print(fail());\n"
            "} catch (Boom err) {\n"
            "\tvar reset = () => { err = Boom(\"other\"); return i64(99); };\n"
            "\tConsole.print(reset());\n"
            "\tConsole.print(\"caught\");\n"
            "}",
            before=before,
            corpus="Gallery",
        )

    def test_for_in_per_iteration_capture_and_loop_shared_capture(self):
        self.prints(
            ["10", "20", "30", "3", "3"],
            "Vector<i64> xs = [10, 20, 30];",
            "Vector<Function<i64()>> eachIter = [];",
            "for x in xs { eachIter.push(() => x); }",
            "Console.print(eachIter[0]());",
            "Console.print(eachIter[1]());",
            "Console.print(eachIter[2]());",
            "Vector<Function<i64()>> shared = [];",
            "for (i64 i = 0; i < 2; i += 1) { shared.push(() => i); }",
            "shared.push(() => 3);",
            "Console.print(shared[0]() + 1);",
            "Console.print(shared[1]() + 1);",
            corpus="Gallery",
        )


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

    def test_effect_subtyping_and_invariance(self):
        before = (
            "@realtime i64 rt(i64 x) { return x + 1; }\n\n"
            "@noThrow i64 nt(i64 x) { return x + 2; }\n\n"
            "i64 plain(i64 x) { return x + 3; }\n\n"
            "i64 callPlain(Function<i64(i64)> f, i64 x) { return f(x); }\n\n"
            "@noThrow i64 callNoThrow(@noThrow Function<i64(i64)> f, i64 x) { return f(x); }\n\n"
            "i64 callOpt(Function<i64(i64)>? f, i64 x) { return f != null ? f(x) : 0; }\n\n"
        )
        self.prints(
            ["11", "11", "12", "13", "11"],
            "Console.print(callNoThrow(rt, 10));",
            "Console.print(callPlain(rt, 10));",
            "Console.print(callPlain(nt, 10));",
            "Console.print(callPlain(plain, 10));",
            "@realtime Function<i64(i64)>? optRt = rt;",
            "Console.print(callOpt(optRt, 10));",
            before=before,
            corpus="Gallery",
        )
        # Reversing effect subtyping or breaking Vector invariance is rejected with E0103.
        self.reports(
            "Program.btrc:3:35: error E0103: expected @realtime Function<i64(i64)>, found Function<i64(i64)>",
            "Console.print(i64(0));",
            before="i64 plain(i64 x) { return x; }\nvoid bad() {\n\t@realtime Function<i64(i64)> f = plain;\n}\n\n",
            corpus="Gallery",
        )
        self.reports(
            "Program.btrc:4:6: error E0103: expected @realtime Function<i64(i64)>, found Function<i64(i64)>",
            "Console.print(i64(0));",
            before="void run(@realtime Function<i64(i64)> cb) {}\n"
                   "void bad() {\n\tvar f = (i64 x) => x;\n\trun(f);\n}\n\n",
            corpus="Gallery",
        )
        self.reports(
            "Program.btrc:3:7: error E0103: expected Vector<Function<i64(i64)>>, "
            "found Vector<@realtime Function<i64(i64)>>",
            "Console.print(i64(0));",
            before="void take(Vector<Function<i64(i64)>> v) {}\n"
                   "void bad(Vector<@realtime Function<i64(i64)>> v) {\n\ttake(v);\n}\n\n",
            corpus="Gallery",
        )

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
            before="class C {\n\t@realtime public i64 f() { return 1; }\n}\n\n"
                   "@realtime public Function<i64()> bad(C c) {\n\treturn c.f;\n}\n\n",
            corpus="Gallery",
        )
        # Direct lambda passed to @realtime cannot print -> E0136.
        self.reports(
            "Program.btrc:3:19: error E0136: 'Console.print' has effect 'blocks', forbidden here (blocks)",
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
    def test_vector_map_filter_each_reduce_and_chaining(self):
        self.prints(
            ["4", "5", "2", "12", "18", "10", "ab"],
            "var names = [\"kick\", \"snare\"];",
            "var lengths = names.map((string name) => name.length);",
            "Console.print(lengths[0]);",
            "Console.print(lengths[1]);",
            "var inferred = names.map((n) => n.length);",
            "Console.print(inferred.length);",
            "Vector<i64> xs = [1, 2, 3, 4];",
            "var evens = xs.filter((x) => x % 2 == 0).map((x) => x * 3);",
            "Console.print(evens[1]);",
            "i64 total = 0;",
            "evens.each((x) => { total += x; });",
            "Console.print(total);",
            "i64 summed = xs.reduce(0, (acc, x) => acc + x);",
            "Console.print(summed);",
            "var words = [\"a\", \"b\"];",
            "var joined = words.reduce(\"\", (acc, s) => f\"{acc}{s}\");",
            "Console.print(joined);",
            corpus="Gallery",
        )

    def test_inline_function_with_lambda_and_default_lambda_across_modules(self):
        ws = Workspace(self, "Gallery")
        ws.write(
            "Ops.btrc",
            "@inline public i64 applyPlus(i64 x, i64 k) {\n"
            "\tvar f = (i64 v) => v + k;\n"
            "\treturn f(x);\n"
            "}\n\n"
            "public i64 transform(i64 x, Function<i64(i64)> cb = (v) => v * 2) {\n"
            "\treturn cb(x);\n"
            "}\n",
        )
        ws.main(
            "Console.print(applyPlus(10, 5));",
            "Console.print(transform(6));",
            "Console.print(transform(6, (v) => v + 1));",
            before="import Gallery.Ops;\n\n",
        )
        res = ws.build()
        self.assertEqual(res.diagnostics, [])
        out = subprocess.run([str(res.executable)], capture_output=True, text=True, check=True, timeout=10)
        self.assertEqual(out.stdout.splitlines(), ["15", "12", "7"])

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
        ws_nat.write("package.btrd", "@native\npackage Gallery;\n")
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
            "Program.btrc:1:7: error E0103: expected a value, found Function<i64()>",
            "Console.print(i64(0));",
            before="const Function<i64()> F = () => 1;\n\n",
            corpus="Gallery",
        )
        self.reports(
            "Program.btrc:1:29: error E0118: the value of a module's constant is made of numbers, operators and other "
            "constants",
            "Console.print(i64(0));",
            before="const i64 X = (() => i64(1))();\n\n",
            corpus="Gallery",
        )


if __name__ == "__main__":
    unittest.main()
