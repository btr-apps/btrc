"""First-class functions, arrow closures, captures, ARC, effects, and Vector functional methods."""

from __future__ import annotations

import unittest

from test_build import Workspace, run_program
from test_language import Case
from manifests import manifest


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
            ["10", "3", "7", "6", "5", "1", "2", "11", "ok"],
            "var a = (i64 x) => x * 2;",
            "var b = (i64 x, i64 y) => x + y;",
            "var c = ((i64, i64) p) => { var (x, y) = p; return x + y; };",
            "Console.print(a(5));",
            "Console.print(b(1, 2));",
            "Console.print(c((3, 4)));",
            "Console.print(((i64 x) => x + 1)(5));",
            "Console.print(((i64? x) => x || 0)(5));",  # an argument converts to the type that the lambda writes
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

    def test_an_arrow_lambda_gives_an_optional_what_a_return_statement_gives_it(self):
        self.prints(
            ["0", "5", "null"],
            "Function<Vector<i64>?()> list = () => [];",
            "var made = list();",
            "if (made != null) { Console.print(made.length); }",
            "Function<Function<i64(i64)>?()> next = () => (x) => x + 1;",
            "var add = next();",
            "if (add != null) { Console.print(add(4)); }",
            "Function<Vector<i64>?()> none = () => null;",
            'Console.print(none() == null ? "null" : "a list");',
            corpus="Gallery",
        )
        self.reports("Program.btrc:2:45: error E0103: expected string, found a number",
                     "Function<Vector<string>?()> names = () => [1];", corpus="Gallery")
        self.reports("Program.btrc:2:40: error E0103: expected Vector<i64>?, found a closure",
                     "Function<Vector<i64>?()> list = () => (i64 x) => x;", corpus="Gallery")

    def test_a_function_that_does_not_fit_says_what_is_wrong(self):
        gives = "string g(string s) { return s; }\n"
        takes = "void take<R>(Function<R(bool)> f) { }\n"
        for expected, line, before in (
                ("2:34: error E0111: 'a' is already declared in this scope", "Function<i64(i64, i64)> f = (a, a) => a;", ""),
                ("2:31: error E0103: 'a' can't be void, which has no values", "Function<i64(i64)> f = (void a) => 1;", ""),
                ("2:13: error E0103: expected string, found a closure", "string x = (i64 a) => a;", ""),
                ("2:26: error E0103: expected Function<i64(i64)>?, found a closure", "Function<i64(i64)>? f = (a, b) => a;", ""),
                ("2:33: error E0103: expected i64, found string", "Function<i64(i64)> f = (string a) => 1;", ""),
                ("2:43: error E0103: expected Function<i64(i64)>, found a closure",
                 "Function<Function<i64(i64)>()> f = () => (a, b) => 1;", ""),
                ("2:51: error E0103: expected i64, found string",
                 "Function<Function<i64(i64)>()> f = () => (string a) => 1;", ""),
                ("3:43: error E0103: expected Function<i64(i64)>, found Function<string(string)>",
                 "Function<Function<i64(i64)>()> f = () => g;", gives),
                ("2:29: error E0103: expected void, found an optional", "Function<void()> f = () => null;", ""),
                ("2:29: error E0103: expected void, found a number", "Function<void()> f = () => 5;", ""),
                ("2:29: error E0103: expected void, found string", 'Function<void()> f = () => "a";', ""),
                ("3:54: error E0103: expected i64, found string",
                 'take((bool b) => { if (b) { return i64(1); } return "a"; });', takes),
                ("3:7: error E0104: can't infer which type this is", "take((bool b) => { return null; });", takes),
                ("3:7: error E0104: can't infer which type this is", "take((bool b) => null);", takes),
                ("3:25: error E0104: can't infer which type 'U' is: write it out in the call",
                 "Function<i64(i64)> f = count;", "i64 count<T, U>(T n) { return 1; }\n"),
                ("2:22: error E0104: can't infer the type that this is a member of", "Console.print(null?.length);", ""),
                ("2:16: error E0103: the length of this isn't known: put it in a variable first",
                 "Console.print(null.length);", "")):
            with self.subTest(line=line):
                self.reports(f"Program.btrc:{expected}", line, before=before)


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
            "@noThrow @alloc(none) i64 nt(i64 x) { return x + 2; }\n\n"
            "i64 plain(i64 x) { return x + 3; }\n\n"
            "i64 callPlain(Function<i64(i64)> f, i64 x) { return f(x); }\n\n"
            "@noThrow i64 callNoThrow(@noThrow Function<i64(i64)> f, i64 x) { return f(x); }\n\n"
            "i64 callOpt(Function<i64(i64)>? f, i64 x) { return f != null ? f(x) : 0; }\n\n"
        )
        self.prints(
            ["12", "11", "12", "13", "11"],
            "Console.print(callNoThrow(nt, 10));",
            "Console.print(callPlain(rt, 10));",
            "Console.print(callPlain(nt, 10));",
            "Console.print(callPlain(plain, 10));",
            "@realtime Function<i64(i64)>? optRt = rt;",
            "Console.print(callOpt(optRt, 10));",
            before=before,
            corpus="Gallery",
        )
        # A realtime callback defers destruction to its caller. A noThrow callback gives no such warning.
        self.reports(
            "Program.btrc:14:28: error E0103: expected @noThrow Function<i64(i64)>, found @realtime Function<i64(i64)>",
            "Console.print(callNoThrow(rt, 10));",
            before=before, corpus="Gallery",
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
            "evens.map((x) => { total += x; return x; });",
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
        out = run_program(res.executable, check=True)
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
    NOTE = (
        "class Note {\n"
        "\tpublic i64 id;\n"
        "\tpublic Note(i64 id) { self.id = id; }\n"
        "\tpublic i64 addWith(Function<i64()> mutate) {\n"
        "\t\ti64 after = mutate();\n"
        "\t\treturn self.id + after;\n"
        "\t}\n"
        "\t~Note() { Console.print(-self.id); }\n"
        "}\n\n"
    )

    def test_ctor_default_param_field_init_enum_default_and_destructure_boxing(self):
        before = (
            self.NOTE
            + "class BaseCounter {\n"
            "\tpublic i64 base;\n"
            "\tpublic BaseCounter(i64 b) { self.base = b; }\n"
            "}\n\n"
            "class Counter extends BaseCounter {\n"
            "\tpublic Function<i64()> inc;\n"
            "\tpublic i64 extra;\n"
            "\t@requires(start >= 0)\n"
            "\tpublic Counter(i64 start) {\n"
            "\t\tsuper(start);\n"
            "\t\tself.inc = () => { start += 1; return start; };\n"
            "\t\tself.extra = start + 100;\n"
            "\t}\n"
            "}\n\n"
            "class DefaultHolder {\n"
            "\tpublic Function<i64(i64)> cb = (i64 x) => x + 1;\n"
            "}\n\n"
            "enum Action { Run(Function<i64(i64)> cb = (x) => x * 2) }\n\n"
            "Function<i64()> makeDef(i64 x = 10) {\n"
            "\treturn () => { x += 1; return x; };\n"
            "}\n\n"
            "class PairFail extends Error { public PairFail(string m) { super(m); } }\n\n"
            "(i64, i64) makePair(bool boom) {\n"
            "\tif (boom) { throw PairFail(\"nope\"); }\n"
            "\treturn (30, 40);\n"
            "}\n\n"
        )
        self.prints(
            ["11", "12", "110", "8", "14", "11", "12", "-1", "3", "-3", "31", "caught"],
            "var c = Counter(10);",
            "Console.print(c.inc());",
            "Console.print(c.inc());",
            "Console.print(c.extra);",
            "Console.print(DefaultHolder().cb(7));",
            "switch (Action.Run()) { case Action.Run(cb): Console.print(cb(7)); }",
            "var df = makeDef();",
            "Console.print(df());",
            "Console.print(df());",
            "{ var (a, _) = (Note(1), i64(2)); var swap = () => { a = Note(3); return a.id; }; "
            "Console.print(swap()); }",
            "{ var (p, _) = makePair(false); var bump = () => { p += 1; return p; }; Console.print(bump()); }",
            "try { var (q, _) = makePair(true); var f = () => { q += 1; return q; }; Console.print(f()); } "
            "catch (PairFail e) { Console.print(\"caught\"); }",
            before=before,
            corpus="Gallery",
        )

    def test_callon_uaf_prevention_and_vector_throw_arc(self):
        before = (
            self.NOTE
            + "class Stop extends Error { public Stop(string m) { super(m); } }\n\n"
        )
        self.prints(
            ["1", "2", "3", "-1", "3", "-2", "-10", "-20", "caught", "ok", "-5"],
            "{ Vector<i64> xs = [1, 2, 3]; xs.map((x) => { Console.print(x); xs = []; return x; }); }",
            "{ Note cur = Note(1); var swap = () => { cur = Note(2); return cur.id; }; "
            "i64 r = cur.addWith(swap); Console.print(r); }",
            "try {\n"
            "\tVector<Note> ns = [Note(10), Note(20)];\n"
            "\tvar out = ns.map((n) => { if (n.id == 20) { throw Stop(\"stop\"); } return n.id; });\n"
            "\tConsole.print(out.length);\n"
            "} catch (Stop e) {\n"
            "\tConsole.print(\"caught\");\n"
            "}",
            # Copying a closure-mutated optional into a local allows safe narrowing.
            "Note? opt = Note(5);",
            "var clear = () => { opt = null; };",
            "{ var local = opt; if (local != null) { clear(); if (local.id == 5) { Console.print(\"ok\"); } } }",
            before=before,
            corpus="Gallery",
        )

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

    def test_round2_judge_regressions(self):
        # 1. private @inline method with closure and boxed param, plus nested boxed closure in constructor.
        # 2. Scope-aware narrowing inside closures (while cur != null) and non-poisoning shadowing.
        # 3. @blocking(io) / @allocates on declarations, methods, interfaces, properties returning Function<...>.
        # 4. @noThrow mutating closure assigned to field of boxed RC local (`b.child = swap()`).
        # 5. Block-lambda optional return mixing and conditional/vector optional closure widening.
        before = (
            self.NOTE
            + "class PrivInline {\n"
            "\tprivate @inline Function<i64(i64)> make(i64 k) {\n"
            "\t\treturn (i64 x) => { k += x; return k; };\n"
            "\t}\n"
            "\tpublic i64 go() { var f = self.make(10); return f(5); }\n"
            "}\n\n"
            "class NestedCtor {\n"
            "\tpublic Function<i64()> fn;\n"
            "\tpublic NestedCtor(i64 a) {\n"
            "\t\tself.fn = () => {\n"
            "\t\t\tvar inner = (i64 b) => { return () => { b += 1; return a + b; }; };\n"
            "\t\t\ta += 1;\n"
            "\t\t\treturn inner(10)();\n"
            "\t\t};\n"
            "\t}\n"
            "}\n\n"
            "class Node {\n"
            "\tpublic i64 val;\n"
            "\tpublic Node? next;\n"
            "\tpublic Node(i64 v, Node? n) { self.val = v; self.next = n; }\n"
            "}\n\n"
            "class Holder {\n"
            "\tpublic Note? child = null;\n"
            "\tpublic Holder() {}\n"
            "}\n\n"
            "@blocking(io) Function<i64()> makeLoader() { Console.print(i64(101)); return () => 102; }\n\n"
            "@blocking(io) @realtime Function<i64()> loadCallback() { Console.print(i64(103)); return () => 104; }\n\n"
            "@allocates Function<i64()> makeAlloc(i64 k) { return () => k + 1; }\n\n"
            "interface ILoader { @blocking(io) Function<i64()> load(); }\n\n"
            "class Loader implements ILoader {\n"
            "\t@blocking(io) public Function<i64()> load() { Console.print(i64(105)); return () => 106; }\n"
            "\t@blocking(io) public Function<i64()> prop { get => () => 107; }\n"
            "}\n\n"
            "i64? maybeSeven() { return i64(7); }\n\n"
        )
        self.prints(
            ["15", "12", "1", "2", "9", "101", "102", "103", "104", "42", "105", "106", "107",
             "-1", "-2", "-3", "2", "7", "0", "1", "2", "6", "6", "6", "6"],
            "Console.print(PrivInline().go());",
            "Console.print(NestedCtor(0).fn());",
            # Narrowing inside a closure (`cur` mutated inside same closure) & shadowed `x` not poisoning outer `x`.
            "var walk = (Node? head) => {\n"
            "\tNode? cur = head;\n"
            "\twhile (cur != null) { Console.print(cur.val); cur = cur.next; }\n"
            "};",
            "walk(Node(1, Node(2, null)));",
            "Node? x = Node(9, null);",
            "var shadow = () => { i64 x = 0; x = 1; return x; };",
            "if (x != null) { Console.print(x.val); }",
            # Producer effects on declarations returning Function<...>.
            "Console.print(makeLoader()());",
            "Console.print(loadCallback()());",
            "Console.print(makeAlloc(41)());",
            "ILoader il = Loader();",
            "Console.print(il.load()());",
            "Console.print(Loader().prop());",
            # @noThrow mutating closure assigned to field of boxed RC local (`b.child = swap()`): zero UAF/double-free.
            "{\n"
            "\tHolder b = Holder();\n"
            "\tb.child = Note(1);\n"
            "\t@noThrow Function<Note()> swap = () => { b = Holder(); return Note(2); };\n"
            "\tb.child = swap();\n"
            "\tb.child = Note(3);\n"
            "}",
            # Block-lambda optional return mixing with deferred literals.
            "i64? opt = maybeSeven();",
            "var mix1 = (bool flag) => { if (flag) { return opt; } return 2; };",
            "Console.print(mix1(false) || 0);",
            "Console.print(mix1(true) || 0);",
            "var mix2 = (i64 k) => { if (k == 0) { return i64(1); } if (k == 1) { return null; } return 2; };",
            "Console.print(mix2(1) || 0);",
            "Console.print(mix2(0) || 0);",
            "Console.print(mix2(5) || 0);",
            # Conditional and vector optional closure widening in both orders.
            "bool yes = true;",
            "var c1 = yes ? ((i64 v) => v + 1) : null;",
            "var c2 = yes ? null : ((i64 v) => v + 1);",
            "var c3 = false ? null : ((i64 v) => v + 1);",
            "if (c1 != null) { Console.print(c1(5)); }",
            "if (c3 != null) { Console.print(c3(5)); }",
            "var v1 = [(i64 v) => v + 1, null];",
            "var v2 = [null, (i64 v) => v + 1];",
            "var f1 = v1[0]; if (f1 != null) { Console.print(f1(5)); }",
            "var f2 = v2[1]; if (f2 != null) { Console.print(f2(5)); }",
            before=before,
            corpus="Gallery",
        )
        # Parenthesized `(b) = null;` inside a closure must still block narrowing -> E0119 (no SIGSEGV).
        self.reports(
            "Program.btrc:11:18: error E0119: this may have no value: put it in a variable, and check that with `!= null` first",
            "Box? b = Box(7);",
            "var clear = () => { (b) = null; };",
            "if (b != null) {",
            "\tclear();",
            "\tConsole.print(b.x);",
            "}",
            before="class Box {\n\tpublic i64 x;\n\tpublic Box(i64 x) { self.x = x; }\n}\n\n",
            corpus="Gallery",
        )
        # Nested closure mutating outer closure's optional must also block narrowing -> E0119.
        self.reports(
            "Program.btrc:12:19: error E0119: this may have no value: put it in a variable, and check that with `!= null` first",
            "var outer = () => {",
            "\tBox? b = Box(7);",
            "\tvar clear = () => { b = null; };",
            "\tif (b != null) {",
            "\t\tclear();",
            "\t\tConsole.print(b.x);",
            "\t}",
            "};",
            before="class Box {\n\tpublic i64 x;\n\tpublic Box(i64 x) { self.x = x; }\n}\n\n",
            corpus="Gallery",
        )


if __name__ == "__main__":
    unittest.main()
