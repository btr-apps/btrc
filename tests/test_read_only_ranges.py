"""`const MemoryRange<T>`: a range that its holder reads and doesn't write, and `@writes` on the methods that write.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_read_only_ranges
"""

import unittest

from test_language import Case

BEFORE = """
import Library.Core.Math;
class Held {
    const MemoryRange<f32> kept;
    public Held(MemoryRange<f32> r) { self.kept = r; }
    public const MemoryRange<f32> all { get => self.kept; }
    public const MemoryRange<f32> from(i64 at) { return self.kept.sliceFrom(at); }
}
struct Picture {
    MemoryRange<u8> bytes;
    public Picture(MemoryRange<u8> bytes) { self.bytes = bytes; }
    @writes public void clear() { self.bytes.fill(0); }
    public u8 at(i64 i) { return self.bytes[i]; }
}
struct Named { public const MemoryRange<f32> data; public const i64 at; }
interface IShape { i64 sides(); }
class Square implements IShape { public i64 sides() { return 4; } }
class Triangle implements IShape { public i64 sides() { return 3; } }
@realtime f32 peak(const MemoryRange<f32> block) {
    f32 most = 0.0;
    for (i64 i = 0; i < block.length; i += 1) { most = Math.max(most, block[i]); }
    return most;
}
f32 maybe(const MemoryRange<f32>? r = null) { return r == null ? -1.0 : r[0]; }
void takes(MemoryRange<f32> r) { }
i64 count(Vector<IShape> shapes) { i64 n = 0; for s in shapes { n += s.sides(); } return n; }
i64 total(Vector<const MemoryRange<f32>> parts) { i64 n = 0; for p in parts { n += p.length; } return n; }
"""
RANGE = "MemoryRange<f32> a = MemoryRange.allocate<f32>(4);", "a.fill(2.0);", "const MemoryRange<f32> b = a;"


class ReadOnlyRanges(Case):
    def test_a_range_goes_where_a_read_only_one_is_expected(self):
        """And a read-only one sees what is written through the other: it is the same memory."""
        self.prints(["2", "2", "-1", "2", "1", "7", "7", "8", "16", "0", "true"], *RANGE,
                    "Console.print(maybe(a));", "Console.print(maybe(b));", "Console.print(maybe());",
                    "Held h = Held(a);", "Console.print(h.all[1]);", "Console.print(h.from(3).length);", "a[0] = 7.0;",
                    "Console.print(b[0]);", "Function<f32(const MemoryRange<f32>)> f = peak;", "Console.print(f(a));",
                    "Function<f32()> g = () => b[0] + 1.0;", "Console.print(g());",
                    "Console.print(b.asBytes().length);",
                    "Picture q = Picture(MemoryRange.allocate<u8>(4));", "q.clear();", "const Picture r = q;",
                    "Console.print(r.at(0));", "Console.print(a == b && b == a);", before=BEFORE, corpus="Gallery")

    def test_a_copy_of_a_read_only_range_can_be_written(self):
        self.prints(["2", "9"], *RANGE, "MemoryRange<f32> c = b.clone();", "c[0] = 9.0;", "Console.print(b[0]);",
                    "Console.print(c[0]);", before=BEFORE, corpus="Gallery")

    def test_optionals_and_lists_of_read_only_ranges(self):
        self.prints(["2", "2", "2", "8", "4"], *RANGE, "const MemoryRange<f32>? c = a;",
                    "if (c != null) { Console.print(peak(c)); }", "MemoryRange<f32>? d = a;",
                    "Console.print(maybe(d));",
                    "Optional<const MemoryRange<f32>> e = null;", "e = b;", "Console.print(maybe(e));",
                    "Vector<const MemoryRange<f32>> list = [a];", "list.push(b);", "Console.print(total(list));",
                    "Console.print(Named(a, 1).data.length);", before=BEFORE, corpus="Gallery")

    def test_a_list_literal_has_the_element_type_that_is_expected(self):
        self.prints(["8", "7", "8"], *RANGE, "Console.print(count([Square(), Square()]));",
                    "Vector<IShape> some = [Square(), Triangle()];", "Console.print(count(some));",
                    "Console.print(total([a, b]));", before=BEFORE, corpus="Gallery")

    def test_code_that_writes_through_a_read_only_range(self):
        """Each function has one error."""
        writes, given = "E0108", "E0103"
        functions = (
            ("void f(const MemoryRange<f32> r) { r[0] = 1.0; }", writes),
            ("void f(const MemoryRange<f32> r) { r.fill(1.0); }", writes),
            ("void f(const MemoryRange<f32> r) { r.slice(0, 1).fill(1.0); }", writes),
            ("void f(const MemoryRange<f32> r) { r[0] += 1.0; }", writes),
            ("void f(const MemoryRange<f32> r) { var w = r; w.fill(1.0); }", writes),
            ("void f(const MemoryRange<f32> r) { r.asBytes()[0] = 1; }", writes),
            ("void f(MemoryRange<f32> r) { const MemoryRange<f32> c = r; c.fill(1.0); }", writes),
            ("void f(Held h) { h.all.fill(1.0); }", writes),
            ("void f(Named n) { n.data[0] = 1.0; }", writes),
            ("void f(const Picture p) { p.clear(); }", writes),
            ("void f(const MemoryRange<f32>? r) { if (r != null) { r.fill(1.0); } }", writes),
            ("void f(const MemoryRange<f32> r) { MemoryRange<f32> w = r; }", given),
            ("void f(const MemoryRange<f32> r) { takes(r); }", given),
            ("MemoryRange<f32> f(const MemoryRange<f32> r) { return r; }", given),
            ("void f(const MemoryRange<f32> r) { Vector<MemoryRange<f32>> list = [r]; }", given),
            ("void f(Vector<MemoryRange<f32>> l) { Vector<const MemoryRange<f32>> other = l; }", given),
            ("void f() { Function<void(const MemoryRange<f32>)> g = takes; }", given))
        for function, code in functions:
            with self.subTest(function):
                result = self.program(("Console.print(1);",), BEFORE + function + "\n", "Gallery", {}).build()
                self.assertEqual([each.split("error ")[1][:5] for each in result.diagnostics], [code])

    def test_a_method_that_writes_says_so(self):
        for body in ("self.bytes.fill(0);", "self.clear();"):
            with self.subTest(body):
                before = BEFORE.replace("    public u8 at(", f"    public void other() {{ {body} }}\n    public u8 at(")
                result = self.program(("Console.print(1);",), before, "Gallery", {}).build()
                self.assertEqual(len(result.diagnostics), 1, result.diagnostics)

    def test_const_goes_on_types_that_have_a_method_that_writes(self):
        result = self.program(("Console.print(1);",), "void f(const i64 n) { }\n", "Gallery", {}).build()
        self.assertEqual([each.split("error ")[1][:5] for each in result.diagnostics], ["E0102"], result.diagnostics)


if __name__ == "__main__":
    unittest.main()
