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


if __name__ == "__main__":
    unittest.main()
