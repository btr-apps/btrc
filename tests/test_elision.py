"""Tests for Step 11 Commit 7: borrowed-local ARC elision, `@inline` devirtualization,
`@range(...)` / `@proven(...)` static interval and bounds/divisor elision, and dead-branch removal.
"""

import re
import unittest

from test_language import Case


def fn_body(c: str, name: str) -> str:
    match = re.search(rf"Gallery__Program__{name}\([^)]*\) \{{.*?\n\}}\n", c, re.S)
    assert match is not None, f"missing definition for {name}"
    return match.group(0)


class Elision(Case):
    """End-to-end C inspection, runtime behavior, and soundness tests for ARC and bounds elision."""

    def prints(self, expected: list[str], *lines: str, before: str = "", corpus: str = "Gallery", **modules: str):
        return super().prints(expected, *lines, before=before, corpus=corpus, **modules)

    def reports_code(self, code: str, *lines: str, before: str = "", corpus: str = "Gallery", **modules: str) -> str:
        result = self.program(lines, before, corpus, modules).build()
        self.assertIsNone(result.executable)
        self.assertTrue(any(f"error {code}:" in d for d in result.diagnostics),
                        f"expected {code}, got {result.diagnostics}")
        return "\n".join(result.diagnostics)

    def test_borrowed_local_arc_elision_and_soundness(self):
        before = """
        class Track {
            public string tag;
            public Track(string tag) { self.tag = tag; }
            public ~Track() { Console.print(self.tag); }
        }
        class Holder {
            public Track? item;
            public Holder(Track item) { self.item = item; }
        }
        @noThrow i64 aliasLen(Vector<i64> xs) {
            var a = xs;
            var b = a;
            return b.length;
        }
        Track returnAliasParam(Track t) {
            var a = t;
            return a;
        }
        Track returnAliasLocal() {
            Track t = Track("local-drop");
            var a = t;
            return a;
        }
        void reassignNotElided(Track t1, Track t2) {
            var a = t1;
            a = t2;
            Console.print(a.tag);
        }
        void weakNotElided(Track t) {
            @weak Track? w = t;
            var strong = w;
            if (strong != null) { Console.print(strong.tag); }
        }
        void fieldReadNotElided(Holder h) {
            Track? snap = h.item;
            h.item = null;
            if (snap != null) { Console.print(snap.tag); }
        }
        """
        ws = self.prints(
            ["len:3", "p1", "p2", "p1", "h1", "h1", "local-drop", "p2", "p1"],
            "Vector<i64> xs = [10, 20, 30];",
            'Console.print(f"len:{aliasLen(xs)}");',
            'Track t1 = Track("p1");',
            'Track t2 = Track("p2");',
            "Track r1 = returnAliasParam(t1);",
            "Console.print(r1.tag);",
            "Track r2 = returnAliasLocal();",
            "reassignNotElided(t1, t2);",
            "weakNotElided(t1);",
            'Holder h = Holder(Track("h1"));',
            "fieldReadNotElided(h);",
            before=before,
        )
        alias_c = fn_body(ws.c("Gallery.Program"), "aliasLen")
        self.assertNotIn("retain", alias_c)
        self.assertNotIn("release", alias_c)

    def test_realtime_vector_for_in_indexed_and_guarded_elision(self):
        before = """
        @realtime i64 sumForIn(Vector<i64> xs) {
            i64 total = 0;
            for x in xs {
                total += x;
            }
            return total;
        }
        @realtime i64 sumIndexed(Vector<i64> xs) {
            i64 total = 0;
            for (i64 i = 0; i < xs.length; i += 1) {
                total += xs[i];
            }
            return total;
        }
        @realtime i64 sumAliasedLength(Vector<i64> xs) {
            i64 total = 0;
            i64 n = xs.length;
            for (i64 i = 0; i < n; i += 1) {
                total += xs.get(i);
            }
            return total;
        }
        @realtime i64 sumCountdown(Vector<i64> xs) {
            i64 total = 0;
            for (i64 i = xs.length - 1; i >= 0; i -= 1) {
                total += xs[i];
            }
            return total;
        }
        @realtime void doubleInPlace(Vector<i64> xs) {
            for (i64 i = 0; i < xs.length; i += 1) {
                xs[i] = xs[i] * 2;
            }
        }
        @realtime i64 guarded(Vector<i64> xs, i64 i) {
            if (i >= 0 && i < xs.length) {
                return xs[i];
            }
            return -1;
        }
        @realtime i64 earlyExit(Vector<i64> xs, i64 i) {
            if (i < 0 || i >= xs.length) {
                return -2;
            }
            return xs[i];
        }
        """
        ws = self.prints(
            ["15", "15", "15", "15", "30", "4", "-1", "6", "-2"],
            "Vector<i64> xs = [1, 2, 3, 4, 5];",
            'Console.print(f"{sumForIn(xs)}");',
            'Console.print(f"{sumIndexed(xs)}");',
            'Console.print(f"{sumAliasedLength(xs)}");',
            'Console.print(f"{sumCountdown(xs)}");',
            "doubleInPlace(xs);",
            'Console.print(f"{sumForIn(xs)}");',
            'Console.print(f"{guarded(xs, 1)}");',
            'Console.print(f"{guarded(xs, 99)}");',
            'Console.print(f"{earlyExit(xs, 2)}");',
            'Console.print(f"{earlyExit(xs, -1)}");',
            before=before,
        )
        c = ws.c("Gallery.Program")
        for fn_name in ("sumForIn", "sumIndexed", "doubleInPlace"):
            body = fn_body(c, fn_name)
            self.assertIn("getUnchecked", body)
            self.assertNotIn("btrc__failed__", body)
            self.assertNotIn("retain", body)
            self.assertNotIn("release", body)
        self.assertIn("setUnchecked", fn_body(c, "doubleInPlace"))

    def test_bounds_elision_soundness_rejects_unproven_and_mutated(self):
        self.reports_code("E0136", before="@realtime i64 bad(Vector<i64> xs, i64 i) { return xs[i]; }")
        self.reports_code("E0136", before="""
        @realtime i64 badStep(Vector<i64> xs) {
            i64 s = 0;
            for (i64 i = 0; i < xs.length; i += 2) { s += xs[i]; }
            return s;
        }
        """)
        self.reports_code("E0136", before="""
        @realtime void touch(Vector<i64> xs) {}
        @realtime i64 badMut(Vector<i64> xs) {
            i64 s = 0;
            for (i64 i = 0; i < xs.length; i += 1) {
                touch(xs);
                s += xs[i];
            }
            return s;
        }
        """)
        self.reports_code("E0115", "Vector<i64> xs = [1];", "i64 x = xs.getUnchecked(0);")

    def test_divisor_elision_range_contracts_and_dead_branch_removal(self):
        before = """
        @realtime i64 divConst(i64 a) {
            return (a / 2) + (a % 8) + (a / -1);
        }
        @realtime i64 divGuardedPos(i64 a, i64 d) {
            if (d > 0) { return a / d; }
            return 0;
        }
        @realtime i64 divGuardedNonZero(i64 a, i64 d) {
            if (d == 0) { return 0; }
            return a / d;
        }
        @realtime i64 divGuardedSafe(i64 a, i64 d) {
            if (d != 0 && d != -1) { return a / d; }
            return 0;
        }
        @realtime u64 divUnsigned(u64 a, u64 d) {
            if (d != 0) { return a / d; }
            return 0;
        }
        @requires(d > 0)
        @realtime i64 divPre(i64 a, i64 d) {
            return a / d;
        }
        @realtime i64 divRange(i64 a, @range(min = 1) i64 d) {
            if (d == 0) { throw Error("dead"); }
            return a / d;
        }
        @realtime i64 pctValue(@range(min = 0, max = 100) i64 p) {
            return p;
        }
        @range(min = 0) @realtime i64 nonNeg(i64 x) {
            return x < 0 ? 0 : x;
        }
        """
        ws = self.prints(
            ["-6", "5", "-10", "-9223372036854775808", "4", "7", "25", "20", "50", "0", "9", "div0"],
            'Console.print(f"{divConst(20)}");',
            'Console.print(f"{divGuardedPos(25, 5)}");',
            'Console.print(f"{divGuardedNonZero(10, -1)}");',
            "i64 min64 = -9223372036854775807 - 1;",
            'Console.print(f"{divGuardedNonZero(min64, -1)}");',
            'Console.print(f"{divGuardedSafe(12, 3)}");',
            'Console.print(f"{divUnsigned(21, 3)}");',
            'Console.print(f"{divPre(100, 4)}");',
            'Console.print(f"{divRange(100, 5)}");',
            'Console.print(f"{pctValue(50)}");',
            'Console.print(f"{nonNeg(-5)}");',
            'Console.print(f"{nonNeg(9)}");',
            "try {",
            "    i64 z = i64(10) / i64(0);",
            '    Console.print(f"{z}");',
            "} catch (ArithmeticError e) {",
            '    Console.print("div0");',
            "}",
            before=before,
        )
        c = ws.c("Gallery.Program")
        for fn_name, want in (("divGuardedPos", "divideSignedUnchecked"),
                              ("divGuardedNonZero", "divideSignedNonZero"),
                              ("divGuardedSafe", "divideSignedUnchecked"),
                              ("divUnsigned", "divideUnsignedUnchecked"),
                              ("divRange", "divideSignedUnchecked")):
            body = fn_body(c, fn_name)
            self.assertIn(want, body)
            self.assertNotIn("btrc__failed__", body)
        self.reports_code("E0136", before="@realtime i64 bad(i64 a, i64 d) { return a / d; }")
        self.reports_code("E0142", "i64 x = divRange(10, 0);", before=before)
        self.reports_code("E0142", before=before + "\nvoid badArg(i64 u) { i64 x = divRange(10, u); }\n")
        self.reports_code("E0142", "i64 x = pctValue(101);", before=before)
        self.reports_code("E0142", before="@range(min = 0) i64 badRet(i64 x) { return x; }")
        self.reports_code("E0142", before="void bad(@range(min = 10, max = 5) i64 x) {}")
        self.reports_code("E0142", before="void bad(@range(min = 0) string s) {}")
        self.reports_code("E0142", before="void bad(@range(min = 300) u8 b) {}")

    def test_soundness_reassignments_switch_for_step_finally_underflow_and_overrides(self):
        before = """
        interface IGreet { i64 id(); }
        class A implements IGreet { public i64 x = 1; public A() {} @inline public i64 id() { return self.x; } }
        class B implements IGreet { public string s = "hi"; public B() {} @inline public i64 id() { return 2; } }
        i64 reassignedDevirt() {
            IGreet g = A();
            g = B();
            return g.id();
        }
        bool bump2(Vector<i64> xs) {
            xs.push(1);
            xs.push(2);
            return true;
        }
        @noThrow i64 deadReturnBranch(@range(min = 1) i64 d) {
            if (d > 0) { return d; } else { return 0; }
        }
        void mayFail() { throw Error("boom"); }
        i64 finallyAfterCatchDiv() {
            i64 d = 2;
            try { mayFail(); }
            catch (Error e) { d = 0; }
            finally {
                try { i64 x = 100 / d; return x; }
                catch (ArithmeticError ae) { Console.print("caught_fin_div0"); }
            }
            return -1;
        }
        """
        ws = self.prints(
            ["2", "live_reassign", "live_u64", "live_u8", "live_self", "live_sc", "7", "caught_fin_div0"],
            'Console.print(f"{reassignedDevirt()}");',
            'i64 rx = 1; rx = 2; if (rx == 2) { Console.print("live_reassign"); }',
            'u64 ui = 100; u64 ulen = 0; if (ui <= ulen - 1) { if (ui >= ulen) { Console.print("live_u64"); } }',
            'u8 by = 0; i64 bloc = by - 1; if (bloc >= by) { Console.print("live_u8"); }',
            'i64 sx = 5; sx = sx - 1; if (sx == sx) { Console.print("live_self"); }',
            'Vector<i64> xs = [10]; i64 idx = 2; if (idx > xs.length && bump2(xs)) { if (idx < xs.length) { Console.print("live_sc"); } }',
            'Console.print(f"{deadReturnBranch(7)}");',
            "finallyAfterCatchDiv();",
            before=before,
        )
        # @inline @realtime leaf helpers (Vector.length, getUnchecked, divideSignedUnchecked) emit zero TLS hooks.
        c = ws.c("Gallery.Program")
        for leaf in ("Library__Core__Vector__Vector__length__1__i64__0__direct__",
                     "Library__Core__Vector__Vector__getUnchecked__1__i64__0__direct__"):
            m = re.search(rf"{leaf}\([^)]*\) \{{.*?\n\}}\n", c, re.S)
            if m is not None:
                self.assertNotIn("btrc__rt_enter__", m.group(0))
        # Expression reassignments invalidate divisors, bounds, and @range proofs.
        self.reports_code("E0136", before="@realtime i64 bad() { i64 d = 2; d = 0; return 100 / d; }")
        self.reports_code("E0142", before="@noThrow i64 needPos(@range(min = 1) i64 d) { return d; }\n"
                                          "i64 bad() { i64 d = 2; d = 0; return needPos(d); }")
        self.reports_code("E0136", before="@realtime i64 bad(Vector<i64> xs) { if (xs.length > 0) { i64 i = 0; i = 999; return xs[i]; } return 0; }")
        self.reports_code("E0136", before="@realtime i64 bad(Vector<i64> xs) { i64 i = 0; while (i < xs.length) { i += 1; return xs[i]; } return 0; }")
        # switch arms must not leak facts across sibling arms.
        self.reports_code("E0136", before="""
        @realtime i64 badSwitch(i64 k, i64 d) {
            switch (k) {
                case 0: if (d == 0) { return 0; }
                default: return 100 / d;
            }
            return 0;
        }
        """)
        # for-step executes after body and must not assume cond still holds.
        self.reports_code("E0136", before="@realtime void touch(i64 x) {}\n"
                                          "@realtime void bad() { i64 d = 1; for (; d != 0; touch(100 / d)) { d = 0; } }")
        self.reports_code("E0136", before="@realtime void touch(i64 x) {}\n"
                                          "@realtime void bad(Vector<i64> xs) { i64 i = 0; for (; i >= 0 && i < xs.length; touch(xs[i])) { i = 999; } }")
        # Short-circuit mutation and user getters invalidate property bounds.
        self.reports_code("E0136", before="""
        @realtime bool mut(Vector<i64> xs) { return true; }
        @realtime i64 bad(Vector<i64> xs, bool flag) {
            i64 i = 0;
            if (i < xs.length) { bool b = flag && mut(xs); return xs[i]; }
            return 0;
        }
        """)
        self.reports_code("E0136", before="""
        class Mutator { public Mutator() {} @realtime public i64 poke { get => 1; } }
        @realtime i64 bad(Vector<i64> xs, Mutator m) {
            i64 i = 0;
            if (i < xs.length) { i64 u = m.poke; return xs[i]; }
            return 0;
        }
        """)
        # @range cannot be bypassed via function values, tighter overrides, or weaker interface returns.
        self.reports_code("E0142", before="@realtime i64 divR(i64 a, @range(min = 1) i64 d) { return a / d; }\n"
                                          "void bad() { var fn = divR; i64 x = fn(10, 0); }")
        self.reports_code("E0142", before="class Base { public Base() {} public i64 div(i64 a, i64 d) { return a; } }\n"
                                          "class Sub extends Base { public Sub() { super(); }\n"
                                          "public override i64 div(i64 a, @range(min = 1) i64 d) { return a / d; } }")
        self.reports_code("E0142", before="interface ISize { @range(min = 0) i64 size(); }\n"
                                          "class Bad implements ISize { public Bad() {} public i64 size() { return -1; } }")
        # @proven fast path must match signature.
        self.reports_code("E0142", before="""
        class BadProv {
            public static bool wrongFast(i64 a, i64 b) { return true; }
            @proven(nonzero => wrongFast) public static i64 div(i64 a, i64 b) { return a; }
        }
        """)
        # switch break exits, impure dead branches, bodyless @range, and @inline @realtime RC hooks.
        self.reports_code("E0136", before="""
        @realtime i64 switchBreakDivZero(i64 k) {
            i64 d = 2;
            switch (k) { case 0: d = 0; break; default: }
            return 100 / d;
        }
        """)
        self.reports_code("E0136", before="""
        @realtime i64 switchCondBreak(i64 k, bool flag) {
            i64 d = 2;
            switch (k) { case 0: if (flag) { d = 0; break; } default: }
            return 100 / d;
        }
        """)
        self.reports_code("E0142", before="""
        @noThrow i64 needPos(@range(min = 1) i64 d) { return d; }
        i64 bad(i64 k, bool flag) {
            i64 d = 2;
            switch (k) { case 0: if (flag) { d = 0; break; } return 1; default: return 2; }
            return needPos(d);
        }
        """)
        self.reports_code("E0142", before="interface IBad { void f(@range(min = 10, max = 5) i64 x); }")
        self.reports_code("E0136", before="""
        @realtime i64 tryFinallyBreakDivZero(i64 k) {
            i64 d = 2;
            switch (k) { case 0: try { break; } finally { d = 0; } default: return 1; }
            return 100 / d;
        }
        """)
        self.reports_code("E0142", before="""
        @noThrow i64 needPos(@range(min = 1) i64 d) { return d; }
        @noThrow i64 switchTryFinallyBreak(i64 tag) {
            i64 d = 2;
            switch (tag) { case 0: try { d = 1; break; } finally { d = 0; } default: d = 3; }
            return needPos(d);
        }
        """)
        extra_before = """
        @range(min = 0) @noThrow i64 getLen() { return 0; }
        @noThrow i64 impureDeadBoth() {
            if (getLen() >= 0) { return 1; } else { return 2; }
        }
        @noThrow i64 impureDeadSingle() {
            if (getLen() < 0) { return -1; }
            return 0;
        }
        @noThrow i64 switchBreakBranch(i64 tag) {
            i64 d = 2;
            switch (tag) { case 0: d = 0; break; default: d = 3; }
            if (d == 0) { return 999; }
            return d;
        }
        class Node { public Node? next = null; public Node() {} }
        class SubNode extends Node { public SubNode() { super(); } }
        enum Box { Hold(Node n), Empty }
        class WeakBox {
            @weak public Node? wref = null;
            public WeakBox() {}
            @inline @realtime public i64 weakRead() { return self.wref != null ? 1 : 0; }
        }
        class Reads {  // what an object's table has for each raises the realtime depth, since it can release something
            public Reads() {}
            @inline @realtime public bool hasNext(Box b) {
                switch (b) { case Box.Hold(n): return n.next != null; case Box.Empty: return false; }
            }
            @inline @realtime public i64 castCheck(Node n) { return (n as SubNode?) != null ? 1 : 0; }
            @inline @realtime
            @requires((n as SubNode?) != null)
            public i64 preCastCheck(Node n) { return 1; }
            @inline @realtime public i64 twice(i64 n) { return n * 2; }
        }
        @noThrow i64 switchTryFinallyBranch(i64 tag) {
            i64 d = 2;
            switch (tag) { case 0: try { d = 1; break; } finally { d = 0; } default: d = 3; }
            if (d == 0) { return 999; }
            return d;
        }
        """
        ws2 = self.prints(
            ["1", "0", "999", "0", "false", "1", "1", "999"],
            'Console.print(f"{impureDeadBoth()}");',
            'Console.print(f"{impureDeadSingle()}");',
            'Console.print(f"{switchBreakBranch(0)}");',
            "var wb = WeakBox();",
            'Console.print(f"{wb.weakRead()}");',
            "var nd = SubNode();",
            "var reads = Reads();",
            'Console.print(f"{reads.hasNext(Box.Hold(nd))}");',
            'Console.print(f"{reads.castCheck(nd)}");',
            'Console.print(f"{reads.preCastCheck(nd)}");',
            'Console.print(f"{switchTryFinallyBranch(0)}");',
            before=extra_before,
        )
        c2 = ws2.c("Gallery.Program")
        for fn_n, enters in (("WeakBox__weakRead", True), ("Reads__hasNext", True), ("Reads__castCheck", True),
                             ("Reads__preCastCheck", True), ("Reads__twice", False)):
            m = re.search(rf"Gallery__Program__{fn_n}__direct__\([^)]*\) \{{.*?\n\}}\n", c2, re.S)
            self.assertIsNotNone(m, f"missing {fn_n}")
            self.assertEqual("btrc__rt_enter__" in m.group(0), enters, fn_n)


if __name__ == "__main__":
    unittest.main()
