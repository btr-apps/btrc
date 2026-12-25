"""What follows a call in the C of a function: nothing where the function that it calls can't throw, a test of a variable
that the C compiler keeps in a register where that one is inline, and otherwise a test of the error that the thread is
throwing."""

import re
import unittest

from test_bounds_proofs import CLASSES, Bounds

HELPERS = """
@inline i32 clampSample(i32 v) { return v < 0 ? 0 : (v > 255 ? 255 : v); }
i32 twice(i32 v) { return v * 2; }
i32 notNegative(i32 v) { if (v < 0) { throw FormatError("negative"); } return v; }
@inline i32 small(i32 v) { if (v > 9) { throw FormatError("large"); } return v; }
@inline i32 smaller(i32 v) { return small(v) + small(v * 2); }
@inline void need(i32 v) { if (v > 9) { throw FormatError("large"); } }
class Gain {
    i32 by = 3;
    public i32 seen = 0;
    @inline public i32 of(i32 v) { return v * self.by; }
    public i32 plain(i32 v) { return v * self.by; }
    @inline public void add(i32 v) { need(v); self.seen += v; }
    @inline public i32 top {
        get { need(self.seen); return self.seen; }
        set { need(value); self.seen = value; }
    }
    @inline public static i32 low(i32 v) { need(v); return v; }
}
interface IGain {
    i32 of(i32 v);
    @noThrow i32 sure(i32 v);
}
class Loud implements IGain {
    public i32 of(i32 v) { return notNegative(v); }
    @noThrow public i32 sure(i32 v) { return v; }
}
struct Count {
    i32 n = 0;
    @inline @mut void add(i32 v) { need(v); self.n += v; }
    @inline i32 over(i32 v) { need(v); return self.n / v; }
}
struct Small {
    i32 n = 0;
    @inline public Small(i32 v) { need(v); self.n = v; }
}
"""


class Calls(Bounds):
    first = CLASSES + HELPERS

    def test_a_function_that_cannot_throw_has_no_check_after_it(self):
        self.proves(["12", "4", "28"], ["doubled(6)", "declared(Loud(), 4)", "both(7)"], """
i32 doubled(i32 v) { return twice(v); }
i32 declared(IGain g, i32 v) { return g.sure(v); }
i32 both(i32 v) { return twice(twice(v)); }
""")

    def test_a_function_that_can_throw_has_one(self):
        self.keeps(["direct(-1)", "inlined(10)", "nested(5)", "virtual(Loud(), -1)", "called(notNegative, -1)",
                    "statement(10)", "added(Gain(), 10)", "read(Gain())", "written(Gain(), 10)", "lowest(10)",
                    "counted(10)", "divided(0)", "made(10)"], """
i32 direct(i32 v) { return notNegative(v); }
i32 inlined(i32 v) { return small(v); }
i32 nested(i32 v) { return smaller(v); }
i32 virtual(IGain g, i32 v) { return g.of(v); }
i32 called(Function<i32(i32)> f, i32 v) { return f(v); }
i32 statement(i32 v) { need(v); return v; }
i32 added(Gain g, i32 v) { g.add(v); return g.seen; }
i32 read(Gain g) { g.seen = 10; return g.top; }
i32 written(Gain g, i32 v) { g.top = v; return g.seen; }
i32 lowest(i32 v) { return Gain.low(v); }
i32 counted(i32 v) { Count c = Count(); c.add(v); return c.n; }
i32 divided(i32 v) { Count c = Count(); return c.over(v); }
i32 made(i32 v) { return Small(v).n; }
""")

    def test_a_function_that_calls_one_of_its_file_throws_if_that_one_does(self):
        # Each function's declaration in C says whether it can throw, for the files that call it.
        workspace = self.prints(["8", "caught", "0"], "Console.print(quarter(2));",
                                'try { Console.print(second(-1)); } catch (IError e) { Console.print("caught"); }',
                                "Console.print(even(3));", before=CLASSES + HELPERS + """
i32 quarter(i32 v) { return twice(twice(v)); }
i32 first(i32 v) { return notNegative(v); }
i32 second(i32 v) { return first(v); }
i32 even(i32 v) { return v == 0 ? 1 : odd(v - 1); }
i32 odd(i32 v) { return v == 0 ? 0 : even(v - 1); }
""", corpus="Gallery")
        found = dict(re.findall(r"#define Gallery__Program__(\w+)__fails__ (.*)", workspace.c("Gallery.Program")))
        self.assertEqual({name: found[name] for name in ("quarter", "first", "second", "even", "odd")}, {
            "quarter": "0", "first": "btrc__failed__()", "second": "btrc__failed__()", "even": "0", "odd": "0"})

    def test_nothing_after_an_inline_call_that_threw_runs(self):
        self.prints(["9", "caught", "9", "cleaned", "caught", "handled", "3", "caught", "0"], "Gain g = Gain();", "g.add(9);",
                    "Console.print(g.seen);", 'try { g.add(10); } catch (IError e) { Console.print("caught"); }',
                    "Console.print(g.seen);", 'try { cleaned(10); } catch (IError e) { Console.print("caught"); }',
                    "Console.print(handled(10));", "MemoryRange<i32> r = range(4);",
                    'try { r[1] = r[4]; } catch (IError e) { Console.print("caught"); }', "Console.print(r[1] - 1);",
                    before=CLASSES + HELPERS + """
@inline i32 cleaned(i32 v) { try { need(v); return 1; } finally { Console.print("cleaned"); } }
@inline i32 handled(i32 v) { try { need(v); return 1; } catch (IError e) { Console.print("handled"); } return 3; }
""", corpus="Gallery")

    def test_after_an_inline_function_nothing_reads_the_error_of_the_thread(self):
        # The C compiler has the inline function's code, so it leaves the test out where nothing sets the variable.
        workspace = self.prints(["6", "255", "15"], "Console.print(unproven(range(4), 4));",
                                "Console.print(clamped(300));", "Console.print(scaled(Gain(), 5));",
                                before=CLASSES + HELPERS + """
i32 unproven(MemoryRange<i32> r, i64 n) {
    i32 sum = 0;
    for (i64 i = 0; i < n; i += 1) { sum += r[i]; }
    return sum;
}
i32 clamped(i32 v) { return clampSample(v); }
i32 scaled(Gain g, i32 v) { return g.of(v); }
""", corpus="Gallery")
        for name in ("unproven", "clamped", "scaled"):
            body = re.search(rf"Gallery__Program__{name}\([^)]*\) \{{.*?\n\}}\n", workspace.c("Gallery.Program"), re.S)[0]
            self.assertNotIn("btrc__failed__", body)
            self.assertRegex(body, r"if \(failed__\d\)")

    def test_a_body_that_starts_to_throw_changes_its_callers(self):
        part = "public i32 part(i32 v) {{ {} return v * 2; }}\n"
        lines = ('try { Console.print(part(-1)); } catch (IError e) { Console.print("caught"); }',)
        workspace = self.program(lines, "import Gallery.Part;\n\n", "Gallery", {"Part": part.format("")})
        for body, expected in (("", "-2"), ('if (v < 0) { throw FormatError("negative"); }', "caught"), ("", "-2")):
            workspace.write("Part.btrc", part.format(body))
            result = workspace.build()
            self.assertEqual(result.diagnostics, [])
            self.assertEqual(workspace.output(result), [expected])


if __name__ == "__main__":
    unittest.main()
