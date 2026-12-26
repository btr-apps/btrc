"""Which indexes and divisors the compiler proves, which it has to check when the program runs, and what a
check costs.

A program in `Proven` has no bounds or divisor check left in its C. One in `Checked` looks like it, but something makes
the index wrong for the values it is called with, so it has to throw: a proof there would read memory
that the range doesn't have.
"""

import re
import unittest

from test_language import Case

CHECK = re.compile(r"if \((?:btrc__failed__\(\)|failed__\d+)\)")

CLASSES = """
class Block {
    public MemoryRange<i32> data;
    public Vector<i32> items = [];
    public i64 at = 0;
    public Block? next = null;
    public Block(MemoryRange<i32> data) { self.data = data; }
    public i64 shorten() { while (self.items.length > 1) { self.items.pop(); } return 1; }
    public i64 half { get { self.at = 100; return 1; } }
}
struct Cursor {
    i64 x = 0;
    @mut void follow(Holder other) {
        if (self.x < 0 || self.x >= other.data.length) { return; }
        other.cursor = Cursor(100);
        other.seen = other.data[self.x];
    }
    @mut void lead(Holder other) {
        if (other.cursor.x < 0 || other.cursor.x >= other.data.length) { return; }
        self.x = 100;
        other.seen = other.data[other.cursor.x];
    }
}
class Holder {
    public MemoryRange<i32> data;
    public Cursor cursor = Cursor(0);
    public i32 seen = 0;
    public Holder(MemoryRange<i32> data) { self.data = data; }
}
MemoryRange<i32> range(i64 length) {
    var r = MemoryRange.allocate<i32>(length);
    for (i64 i = 0; i < r.length; i += 1) { r[i] = i32(i); }
    return r;
}
@range(min = 0) i64 drop(Vector<i32> v, i64 count) {
    for (i64 i = 0; i < count; i += 1) { v.pop(); }
    return 1;
}
@range(min = 100) i64 emptied(Vector<i32> v) { v.clear(); return 100; }
"""


def functions(code: str) -> dict[str, str]:
    """The functions of a piece of btrc by name. Each starts at the start of a line."""
    parts = re.split(r"(?m)^(?=[a-z]\w* \w+\()", code.strip())
    return {part[:part.index("(")].split()[1]: part for part in parts if "(" in part}


class Bounds(Case):
    first, check = CLASSES, CHECK

    def bodies(self, expected: list[str], calls: list[str], code: str) -> dict[str, str]:
        """Builds the functions, checks what their calls print and returns the C of each one."""
        lines = [f'try {{ Console.print({call}); }} catch (IError e) {{ Console.print("caught"); }}' for call in calls]
        workspace = self.prints(expected, *lines, before=self.first + code, corpus="Gallery")
        c = workspace.c("Gallery.Program")
        for name, check in re.findall(r"#define (\w+__fails__) (.*)", c):
            c = c.replace(f"if ({name})", f"if ({check})")
        bodies = {name: re.search(rf"Gallery__Program__{name}\([^)]*\) \{{.*?\n\}}\n", c, re.S) for name in functions(code)}
        self.assertNotIn(None, bodies.values(), bodies)
        return {name: found[0] for name, found in bodies.items()}

    def checks(self, expected: list[str], calls: list[str], code: str) -> dict[str, int]:
        return {name: len(self.check.findall(body)) for name, body in self.bodies(expected, calls, code).items()}

    def proves(self, expected: list[str], calls: list[str], code: str) -> None:
        found = self.checks(expected, calls, code)
        self.assertEqual(dict.fromkeys(found, 0), found)

    def keeps(self, calls: list[str], code: str) -> None:
        """Every one of these calls has an index that is out of range, or a divisor that is 0."""
        self.assertEqual([call.partition("(")[0] for call in calls], list(functions(code)))
        found = self.checks(["caught"] * len(calls), calls, code)
        self.assertEqual([], [name for name, count in found.items() if not count])


class Proven(Bounds):
    def test_one_check_before_a_loop(self):
        self.proves(["2016", "45", "2656", "72"],
                    ["constantLength(range(64))", "knownLength(range(20), 10)", "block(range(100), 10)",
                     "within(range(10), 8, 4)"], """
i32 constantLength(MemoryRange<i32> r) {
    if (r.length < 64) { return -1; }
    i32 sum = 0;
    for (i64 i = 0; i < 64; i += 1) { sum += r[i]; }
    return sum;
}
i32 knownLength(MemoryRange<i32> r, i64 n) {
    if (n > r.length) { return -1; }
    i32 sum = 0;
    for (i64 i = 0; i < n; i += 1) { sum += r[i]; }
    return sum;
}
i32 block(MemoryRange<i32> r, i64 at) {
    if (at < 0 || at > r.length - 64) { return -1; }
    i32 sum = 0;
    for (i64 i = 0; i < 64; i += 1) { sum += r[at + i]; }
    return sum;
}
i32 within(MemoryRange<i32> r, i64 a, i64 b) {
    if (a < 0 || b < 0 || a >= r.length || b >= r.length) { return -1; }
    return r[a] * (r[b] + r[b] + 1);
}
""")

    def test_an_index_that_is_a_sum(self):
        self.proves(["42", "45", "72", "28", "28"],
                    ["neighbours(range(10))", "aliased(range(10))", "ends(range(10))", "pairs(range(8))",
                     "counted(range(8), 8)"], """
i32 neighbours(MemoryRange<i32> r) {
    i32 sum = 0;
    for (i64 i = 0; i < r.length - 3; i += 1) { sum += r[i + 3]; }
    return sum;
}
i32 aliased(MemoryRange<i32> r) {
    i64 last = r.length - 1;
    i32 sum = 0;
    for (i64 i = 0; i <= last; i += 1) { sum += r[last - i]; }
    return sum;
}
i32 ends(MemoryRange<i32> r) {
    i64 n = r.length;
    if (n < 2) { return 0; }
    return r[n - 1] * r[n - 2];
}
i32 pairs(MemoryRange<i32> r) {
    i32 sum = 0;
    for (i64 i = 0; i < r.length; i += 1) {
        for (i64 j = i; j < r.length; j += 1) { if (j == i) { sum += r[j]; } }
    }
    return sum;
}
i32 counted(MemoryRange<i32> r, i64 n) {
    if (n > r.length) { return 0; }
    i32 sum = 0;
    i64 i = 0;
    while (i < n) { sum += r[i]; i += 1; }
    return sum;
}
""")

    def test_a_loop_that_counts_down_or_by_more_than_one(self):
        self.proves(["45", "45", "28", "2016", "496", "8"],
                    ["down(range(10))", "downFrom(range(20), 10)", "blocks(range(9))", "constantBlocks(range(64))",
                     "every(range(100), 32)", "conditional(range(10))"], """
i32 down(MemoryRange<i32> r) {
    i32 sum = 0;
    for (i64 i = r.length - 1; i >= 0; i -= 1) { sum += r[i]; }
    return sum;
}
i32 downFrom(MemoryRange<i32> r, i64 n) {
    if (n > r.length) { return -1; }
    i32 sum = 0;
    i64 i = n;
    while (i > 0) { i -= 1; sum += r[i]; }
    return sum;
}
i32 blocks(MemoryRange<i32> r) {
    i32 sum = 0;
    for (i64 i = 0; i <= r.length - 4; i += 4) { sum += r[i] + r[i + 1] + r[i + 2] + r[i + 3]; }
    return sum;
}
i32 constantBlocks(MemoryRange<i32> r) {
    if (r.length < 64) { return -1; }
    i32 sum = 0;
    for (i64 i = 0; i < 64; i += 8) { for (i64 j = 0; j < 8; j += 1) { sum += r[i + j]; } }
    return sum;
}
i32 every(MemoryRange<i32> r, i64 n) {
    if (n > r.length || n > 1000000) { return -1; }
    i32 sum = 0;
    for (i64 i = 0; i < n; i += 2) { sum += r[i] + r[i] + 1; }
    return sum;
}
i32 conditional(MemoryRange<i32> r) {
    i32 sum = 0;
    i64 i = 0;
    while (i < r.length - 8) { sum += r[i] + 1; if (sum > 0) { i += 1; } sum += r[i] + 1; }
    return sum;
}
""")

    def test_an_index_that_is_a_product(self):
        self.proves(["66", "66", "19"],
                    ["rows(range(12), 4, 3)", "multiplied(range(12), 4, 3)", "pixel(range(20), 5, 4, 3, 4)"], """
i32 rows(MemoryRange<i32> r, i64 stride, i64 height) {
    if (stride < 0 || height < 0 || stride > 65536 || height > 65536) { return -1; }
    if (height * stride > r.length) { return -1; }
    i32 sum = 0;
    for (i64 y = 0; y < height; y += 1) {
        for (i64 x = 0; x < stride; x += 1) { sum += r[y * stride + x]; }
    }
    return sum;
}
i32 multiplied(MemoryRange<i32> r, i32 stride, i32 height) {
    if (stride < 0 || height < 0 || i64(height) * i64(stride) > r.length) { return -1; }
    i32 sum = 0;
    for (i64 y = 0; y < i64(height); y += 1) {
        i64 row = y * i64(stride);
        for (i64 x = 0; x < i64(stride); x += 1) { sum += r[row + x]; }
    }
    return sum;
}
i32 pixel(MemoryRange<i32> r, i64 stride, i64 height, i64 y, i64 x) {
    if (stride < 1 || stride > 4096 || height < 1 || height > 4096) { return -1; }
    if (height * stride > r.length || x < 0 || x >= stride || y < 0 || y >= height) { return -1; }
    return r[y * stride + x];
}
""")

    def test_two_ranges_and_a_table(self):
        self.proves(["90", "20", "30", "6"],
                    ["both(range(10), range(10))", "shortest(range(5), range(9))", "table(range(256), range(6))",
                     "masked(range(8), 14)"], """
i32 both(MemoryRange<i32> a, MemoryRange<i32> b) {
    if (a.length != b.length) { return -1; }
    i32 sum = 0;
    for (i64 i = 0; i < a.length; i += 1) { sum += a[i] + b[i]; }
    return sum;
}
i32 shortest(MemoryRange<i32> a, MemoryRange<i32> b) {
    i32 sum = 0;
    for (i64 i = 0; i < a.length && i < b.length; i += 1) { sum += a[i] + b[i]; }
    return sum;
}
i32 table(MemoryRange<i32> t, MemoryRange<i32> r) {
    if (t.length < 256) { return -1; }
    i32 sum = 0;
    for (i64 i = 0; i < r.length; i += 1) { sum += t[i64(u8(r[i]))] * 2; }
    return sum;
}
i32 masked(MemoryRange<i32> t, i64 hash) {
    if (t.length < 8) { return -1; }
    return t[hash & 7];
}
""")

    def test_what_is_read_through_an_object(self):
        self.proves(["2016", "9", "3", "10"],
                    ["basis(Block(range(64)))", "step(Block(range(10)))", "local(range(4))", "vector([1, 2, 3, 4])"], """
i32 basis(Block b) {
    if (b.data.length < 64) { return -1; }
    i32 sum = 0;
    for (i64 y = 0; y < 8; y += 1) { for (i64 x = 0; x < 8; x += 1) { sum += b.data[y * 8 + x]; } }
    return sum;
}
i32 step(Block b) {
    i32 sum = 0;
    b.at = 0;
    while (b.at >= 0 && b.at < b.data.length) { sum = b.data[b.at]; b.at += 1; }
    return sum;
}
i32 local(MemoryRange<i32> r) {
    Cursor c = Cursor(0);
    c.x = r.length - 1;
    if (c.x < 0) { return 0; }
    return r[c.x];
}
i32 vector(Vector<i32> v) {
    i32 sum = 0;
    for (i64 i = 0; i < v.length; i += 1) { v[i] = v[i] + 0; sum += v[i]; }
    return sum;
}
""")

    def test_an_index_that_was_checked_before_a_field_was_counted_up(self):
        self.proves(["7", "-1"], ["counted(Block(range(4)), 2)", "counted(Block(range(4)), 4)"], """
i32 counted(Block b, i64 at) {
    MemoryRange<i32> data = b.data;
    if (at < 0 || at >= data.length) { return -1; }
    b.at += 1;
    data[at] = 7;
    return data[at];
}
""")

    def test_a_branch_that_leaves_the_function(self):
        calls = ["guarded(range(4), [0, 1, 2, 3])", "guarded(range(4), [1])",
                 "until(Block(range(1)), [1, 2, -1, 4])", "until(Block(range(1)), [-1])"]
        bodies = self.bodies(["6", "caught", "3", "0"], calls, """
i32 guarded(MemoryRange<i32> a, Vector<i32> b) {
    if (b.length < a.length) { throw InvalidArgumentError(f"{b.length} values for {a.length}"); }
    i32 sum = 0;
    for (i64 i = 0; i < a.length; i += 1) { sum += b[i]; }
    return sum;
}
i32 until(Block b, Vector<i32> items) {
    b.items = items;
    i32 sum = 0;
    for (i64 i = 0; i < b.items.length; i += 1) {
        i32 next = b.items[i];
        if (next < 0) { b.items.clear(); return sum; }
        sum += next;
    }
    return sum;
}
""")
        # Formatting the error and clearing the vector can throw. Count the reads directly.
        # The only Vector operator here is [], whose name in C begins with 0x.
        for name in ("guarded", "until"):
            reads = re.findall(r"Vector__(getUnchecked|get|0x[0-9a-fx]+)__", bodies[name])
            self.assertEqual(reads, ["getUnchecked"], name)

    def test_an_index_that_can_be_null(self):
        self.proves(["1", "0", "0", "2"], ["checked(range(8), 1)", "checked(range(8), null)", "checked(range(8), 8)",
                                           "stepped(range(5), 0)"], """
i32 checked(MemoryRange<i32> r, i64? i) {
    if (i != null && i >= 0 && i < r.length) { return r[i]; }
    return 0;
}
i32 stepped(MemoryRange<i32> r, i64? start) {
    i32 last = 0;
    i64? i = start;
    while (i != null && i >= 0 && i < r.length) { last = r[i]; i += 2; }
    return last - 2;
}
""")

    def test_a_divisor(self):
        self.proves(["5", "3", "4"], ["positive(10, 2)", "parts(range(9), 3)", "moved(8, 1)"], """
i64 positive(i64 a, i64 b) {
    if (b < 1) { return 0; }
    return a / b;
}
i64 parts(MemoryRange<i32> r, i64 n) {
    if (n <= 0 || r.length <= n) { return 0; }
    return r.length / n + (r.length % r.length);
}
i64 moved(i64 a, i64 b) {
    if (b < 0 || b > 1000) { return 0; }
    b += 1;
    return a / b;
}
""")


    def test_a_remainder_a_part_and_a_mask(self):
        self.proves(["2", "5", "3", "3", "3"],
                    ["ring(range(5), 7)", "after(range(5), 6)", "masked(range(4), 7)", "middle(range(6), 1, 5)",
                     "unsigned(range(8), 11)"], """
i32 ring(MemoryRange<i32> r, i64 i) {
    if (r.length < 1 || i < 0) { return -1; }
    return r[i % r.length];
}
i32 after(MemoryRange<i32> r, i64 i) {
    i64 n = r.length;
    if (n < 1 || i < 0) { return -1; }
    i64 at = i % n;
    if (at > I64_MAX - 3) { return -1; }
    return at + 1 < n ? r[at] + r[(at + 3) % n] : r[at];
}
i32 masked(MemoryRange<i32> r, i64 i) {
    i64 n = r.length;
    if (n < 1) { return -1; }
    return r[i & (n - 1)];
}
i32 middle(MemoryRange<i32> r, i64 low, i64 high) {
    if (low < 0 || high >= r.length || low > high) { return -1; }
    return r[low + (high - low) / 2];
}
i32 unsigned(MemoryRange<i32> r, u64 hash) {
    if (r.length < 8) { return -1; }
    return r[i64(hash % 8)];
}
""")

    def test_a_named_constant(self):
        self.proves(["2016", "2016", "1953"], ["named(range(64))", "renamed(range(64))", "fromConstant(range(64))"], """
const i64 SIZE = 64;
const i64 SAME = SIZE;
const i32 FIRST = 11;
i32 named(MemoryRange<i32> r) {
    if (r.length < SIZE) { return -1; }
    i32 sum = 0;
    for (i64 i = 0; i < SIZE; i += 1) { sum += r[i]; }
    return sum;
}
i32 renamed(MemoryRange<i32> r) {
    if (r.length < SAME) { return -1; }
    i32 sum = 0;
    for (i64 i = 0; i < SIZE; i += 1) { sum += r[i]; }
    return sum;
}
i32 fromConstant(MemoryRange<i32> r) {
    if (r.length < SIZE) { return -1; }
    i32 sum = -8;
    for (i32 i = FIRST; i < SIZE; i += 1) { sum += r[i]; }
    return sum;
}
""")


    def test_either_of_two_conditions(self):
        self.proves(["7", "3", "5"], ["either(range(8), 7)", "neither(range(8), 3)", "decided(range(8), 5)"], """
i32 either(MemoryRange<i32> r, i64 i) {
    if (r.length < 8 || i < 0) { return -1; }
    if (i < 4 || i < 8) { return r[i]; }
    return -2;
}
i32 neither(MemoryRange<i32> r, i64 i) {
    if (!(i >= 0 && i < r.length)) { return -1; }
    return r[i];
}
i32 decided(MemoryRange<i32> r, i64 i) {
    if (i < 0 || i >= r.length) { return -1; }
    i64 at = i + 1;
    if (i > -1) { at = i; }
    return r[at];
}
""")


class Checked(Bounds):
    def test_either_of_two_conditions(self):
        self.keeps(["wider(range(8), 8)", "other(range(8), 8)", "one(range(8), 8)", "joined(range(8), 8)"], """
i32 wider(MemoryRange<i32> r, i64 i) {
    if (r.length < 8 || i < 0) { return -1; }
    if (i < 8 || i < 9) { return r[i]; }
    return -2;
}
i32 other(MemoryRange<i32> r, i64 i) {
    if (i < 0 || i < r.length && r.length > 9) { return -1; }
    return r[i];
}
i32 one(MemoryRange<i32> r, i64 i) {
    if (i >= 0 && i > r.length) { return -1; }
    return r[i];
}
i32 joined(MemoryRange<i32> r, i64 i) {
    i64 at = 0;
    if (i > 7) { at = i; } else { at = 7; }
    if (at < 7) { return -1; }
    return r[at];
}
""")

    def test_a_remainder_a_part_and_a_mask(self):
        self.keeps(["negative(range(4), -3)", "larger(range(4), 4)", "changed(range(4), 9)", "empty(range(0), 3)",
                    "part(range(4), 9)", "own(7, 0)", "attempted(7, 0)"], """
i32 negative(MemoryRange<i32> r, i64 i) {
    if (r.length < 4) { return -1; }
    return r[i % 4];
}
i32 larger(MemoryRange<i32> r, i64 i) {
    if (r.length < 4 || i < 0) { return -1; }
    return r[i % 5];
}
i32 changed(MemoryRange<i32> r, i64 i) {
    i64 n = r.length;
    if (n < 1 || i < 0) { return -1; }
    n += 1;
    return r[i % n];
}
i32 empty(MemoryRange<i32> r, i64 i) {
    i64 n = r.length;
    return r[i & (n - 1)];
}
i32 part(MemoryRange<i32> r, i64 i) {
    if (i < 0) { return -1; }
    return r[i / 2];
}
i64 own(i64 a, i64 n) {
    if (a < 0 || n < 0) { return 0; }
    i64 sum = 0;
    for (i64 i = 0; i < 3; i += 1) { sum += a % n; }
    return sum;
}
i64 attempted(i64 a, i64 n) {
    if (a < 0 || n < 0) { return 0; }
    i64 rest = 0;
    try { rest = a % n; } catch (IError e) { rest = 1; }
    return rest + a / n;
}
""")

    def test_a_named_constant(self):
        self.keeps(["oneMore(range(63))", "last(range(64))", "whole(range(64))", "rounded(range(8), 16777217)"], """
const i64 SIZE = 64;
const i64 LESS = 63;
const f32 LARGE = 16777216;
i32 oneMore(MemoryRange<i32> r) {
    if (r.length < LESS) { return -1; }
    i32 sum = 0;
    for (i64 i = 0; i < SIZE; i += 1) { sum += r[i]; }
    return sum;
}
i32 last(MemoryRange<i32> r) {
    if (r.length < SIZE) { return -1; }
    i32 sum = 0;
    for (i64 i = 0; i <= SIZE; i += 1) { sum += r[i]; }
    return sum;
}
i32 whole(MemoryRange<i32> r) {
    if (r.length < SIZE) { return -1; }
    return r[SIZE];
}
i32 rounded(MemoryRange<i32> r, i32 at) {
    if (f32(at) > LARGE) { return -1; }
    return r[at];
}
""")

    def test_a_constant_that_gets_another_value(self):
        lines = ('try { Console.print(sum(range(64))); } catch (IError e) { Console.print("caught"); }',)
        workspace = self.program(lines, "import Gallery.Size;\n" + CLASSES + """
i32 sum(MemoryRange<i32> r) {
    if (r.length < 64) { return -1; }
    i32 sum = 0;
    for (i64 i = 0; i < SIZE; i += 1) { sum += r[i]; }
    return sum;
}
""", "Gallery", {"Size": ""})
        for size, expected in ((64, "2016"), (65, "caught"), (64, "2016")):
            workspace.write("Size.btrc", f"public const i64 SIZE = {size};\n")
            result = workspace.build()
            self.assertEqual(result.diagnostics, [])
            self.assertEqual(workspace.output(result), [expected])

    def test_a_check_that_is_not_enough(self):
        self.keeps(["constant(range(63))", "more(range(9), 10)", "negative(range(100), -1)", "late(range(73), 10)",
                    "beyond(range(9))", "before(range(9))", "last(range(9))", "either(range(9), 9)", "after(range(9))",
                    "first(range(0))"], """
i32 constant(MemoryRange<i32> r) {
    if (r.length < 63) { return 0; }
    i32 sum = 0;
    for (i64 i = 0; i < 64; i += 1) { sum += r[i]; }
    return sum;
}
i32 more(MemoryRange<i32> r, i64 n) {
    if (n > r.length + 1) { return 0; }
    i32 sum = 0;
    for (i64 i = 0; i < n; i += 1) { sum += r[i]; }
    return sum;
}
i32 negative(MemoryRange<i32> r, i64 at) {
    if (at > r.length - 64) { return 0; }
    i32 sum = 0;
    for (i64 i = 0; i < 64; i += 1) { sum += r[at + i]; }
    return sum;
}
i32 late(MemoryRange<i32> r, i64 at) {
    if (at < 0 || at > r.length - 63) { return 0; }
    i32 sum = 0;
    for (i64 i = 0; i < 64; i += 1) { sum += r[at + i]; }
    return sum;
}
i32 beyond(MemoryRange<i32> r) {
    i32 sum = 0;
    for (i64 i = 0; i < r.length; i += 1) { sum += r[i + 3]; }
    return sum;
}
i32 before(MemoryRange<i32> r) {
    i32 sum = 0;
    for (i64 i = 0; i < r.length; i += 1) { sum += r[i - 1]; }
    return sum;
}
i32 last(MemoryRange<i32> r) {
    i32 sum = 0;
    for (i64 i = 0; i <= r.length; i += 1) { sum += r[i]; }
    return sum;
}
i32 either(MemoryRange<i32> r, i64 i) {
    if (i >= 0 && (i < r.length || i < 10)) { return r[i]; }
    return 0;
}
i32 after(MemoryRange<i32> r) {
    i64 i = 0;
    while (i < r.length) { i += 1; }
    return r[i];
}
i32 first(MemoryRange<i32> r) {
    i64 i = 0;
    i32 sum = 0;
    do { sum += r[i]; i += 1; } while (i < r.length);
    return sum;
}
""")

    def test_a_remainder_after_an_addition_that_can_wrap(self):
        # If n is I64_MAX, at can be n - 2. Then at + 1 is below n but at + 3 wraps.
        found = self.checks(["5"], ["after(range(5), 6)"], """
i32 after(MemoryRange<i32> r, i64 i) {
    i64 n = r.length;
    if (n < 1 || i < 0) { return -1; }
    i64 at = i % n;
    return at + 1 < n ? r[at] + r[(at + 3) % n] : r[at];
}
""")
        self.assertEqual(found, {"after": 1})

    def test_arithmetic_that_wraps_around(self):
        self.keeps(["product(range(8), 4294967296, 4294967296)", "sum(range(8), 9223372036854775807)",
                    "narrow(range(8))", "narrowed(range(8), 4294967304)", "small(range(200))", "down(range(8))",
                    "unsigned(range(8), 0)", "backwards(range(12), -4, 3)", "difference(range(8), -9223372036854775807)"],
                   """
i32 product(MemoryRange<i32> r, i64 stride, i64 height) {
    if (stride < 0 || height < 0 || height * stride > r.length) { return 0; }
    i32 sum = 0;
    for (i64 y = 0; y < height; y += 1) { for (i64 x = 0; x < stride; x += 1) { sum += r[y * stride + x]; } }
    return sum;
}
i32 sum(MemoryRange<i32> r, i64 i) {
    if (i < 0 || i + 1 > r.length) { return 0; }
    return r[i];
}
i32 narrow(MemoryRange<i32> r) {
    i8 i = 0;
    i32 sum = 0;
    while (i < 127) { if (i < 8) { sum += r[i]; } i += 2; }
    return sum;
}
i32 narrowed(MemoryRange<i32> r, i64 n) {
    if (i64(i32(n)) > r.length || n < 0) { return 0; }
    i32 sum = 0;
    for (i64 i = 0; i < n; i += 1) { sum += r[i]; }
    return sum;
}
i32 small(MemoryRange<i32> r) {
    i32 sum = 0;
    for (i8 i = 0; i < r.length; i += 1) { sum += r[i]; }
    return sum;
}
i32 down(MemoryRange<i32> r) {
    i8 i = 7;
    i32 sum = 0;
    while (i != 100) { if (i < 8) { sum += r[i]; } i -= 1; }
    return sum;
}
i32 unsigned(MemoryRange<i32> r, u32 n) {
    i32 sum = 0;
    for (u32 i = 0; i < n - 1; i += 1) { sum += r[i]; }
    return sum;
}
i32 backwards(MemoryRange<i32> r, i64 stride, i64 height) {
    if (height * stride > r.length || height < 0 || height > 100 || stride > 100 || stride < -100) { return 0; }
    i32 sum = 0;
    for (i64 y = 0; y < height; y += 1) { sum += r[y * stride]; }
    return sum;
}
i32 difference(MemoryRange<i32> r, i64 a) {
    i64 i = 3;
    if (a - i > 0) { return r[i - a]; }
    return 0;
}
""")

    def test_a_variable_that_changes(self):
        self.keeps(["assigned(range(8), 7)", "moved(range(8), 7)", "backAndForth(range(8))", "nested(range(8))",
                    "closure(range(8))", "joined(range(8), 20)", "bound(range(8), 4)", "other(range(8))",
                    "caughtLater(range(8), 3)", "switched(range(8), 1)", "doubled(range(8))", "replaced(range(8), 5)"],
                   """
i32 assigned(MemoryRange<i32> r, i64 i) {
    if (i < 0 || i >= r.length) { return 0; }
    i = i * 2;
    return r[i];
}
i32 moved(MemoryRange<i32> r, i64 i) {
    if (i < 0 || i >= r.length) { return 0; }
    i += 1;
    return r[i];
}
i32 backAndForth(MemoryRange<i32> r) {
    i32 sum = 0;
    i64 i = 0;
    while (i < r.length) { sum += r[i]; if (sum > 1000) { i += 5; } if (sum < 1000) { i -= 3; } }
    return sum;
}
i32 nested(MemoryRange<i32> r) {
    i32 sum = 0;
    i64 i = 0;
    while (i < r.length) { for (i64 j = 0; j < 9; j += 1) { i += 1; } sum += r[i]; }
    return sum;
}
i32 closure(MemoryRange<i32> r) {
    i64 i = 0;
    var move = () => { i += 100; };
    if (i < r.length && i >= 0) { move(); return r[i]; }
    return 0;
}
i32 joined(MemoryRange<i32> r, i64 n) {
    i64 i = n;
    if (n > 100) { i = 0; } else { n = 0; }
    return r[i + n];
}
i32 bound(MemoryRange<i32> r, i64 n) {
    if (n > r.length) { return 0; }
    i32 sum = 0;
    for (i64 i = 0; i < n; i += 1) { sum += r[i]; if (n < 1000) { n += 1; } }
    return sum;
}
i32 other(MemoryRange<i32> r) {
    i32 sum = 0;
    i64 o = 0;
    for (i64 i = 0; i < r.length; i += 1) { sum += r[o]; o += 2; }
    return sum;
}
i32 caughtLater(MemoryRange<i32> r, i64 i) {
    if (i < 0 || i >= r.length) { return 0; }
    try { i = 100; throw FormatError("later"); } catch (IError e) { }
    return r[i];
}
i32 switched(MemoryRange<i32> r, i64 k) {
    i64 i = 0;
    switch (k) {
        case 1: i = 50; break;
        default: i = 1;
    }
    return r[i];
}
i32 doubled(MemoryRange<i32> r) {
    i32 sum = 0;
    for (i64 i = 0; i < r.length; i += 1) { i += 1; sum += r[i]; i += 1; sum += r[i]; }
    return sum;
}
i32 replaced(MemoryRange<i32> r, i64 i) {
    var s = r;
    if (i < 0 || i >= s.length) { return 0; }
    s = range(2);
    return s[i];
}
""")

    def test_what_a_loop_reads_before_it_ends_early(self):
        """The condition of a loop says nothing of the variables that its body changes and then leaves with."""
        self.prints(["index 3 out of range for length 0", "i is more", "index 900 out of range for length 4",
                     "index 5000 out of range for length 4", "index 5000 out of range for length 4"], """
for (i64 k = 0; k < 4; k += 1) {
    try {
        if (k == 0) { first(); } else if (k == 1) { second(); } else if (k == 2) { third(); } else { fourth(); }
    } catch (IndexError wrong) { Console.print(wrong.message()); }
}""", before="""
void first() {
    Vector<i64> v = [1, 2, 3, 4];
    i64 i = 3;
    while (v[i] != 9) { v.clear(); break; }
    Console.print(v[i]);
}
void second() {
    Vector<i64> v = [1, 2, 3, 4];
    i64 i = 0;
    while (v[i] != 9) { i = 900; break; }
    Console.print(i < 4 ? "i is less than 4" : "i is more");
    Console.print(v[i]);
}
void third() {
    Vector<i64> v = [1, 2, 3, 4];
    i64 n = 0;
    for (i64 i = 0; v[i] != 9; v[i] = 9) { i = 5000; n += 1; if (n > 2) { break; } }
    Console.print("third");
}
void fourth() {
    Vector<i64> v = [1, 2, 3, 4];
    for (i64 i = 0; v[i] != 9; v[i] = 9) { i = 5000; continue; }
    Console.print("fourth");
}
""", corpus="Gallery")
        found = self.checks(["caught"] * 6, ["shorter(range(4))", "after(range(4))", "step(range(4))", "again(range(4))",
                                             "compared(range(4))", "early(range(4))"], """
i32 shorter(MemoryRange<i32> r) {
    MemoryRange<i32> now = r;
    i64 i = 3;
    while (now[i] != 9) { now = range(0); break; }
    return now[i];
}
i32 after(MemoryRange<i32> r) {
    i64 i = 0;
    while (r[i] != 9) { i = 900; break; }
    return r[i];
}
i32 step(MemoryRange<i32> r) {
    i64 n = 0;
    for (i64 i = 0; r[i] != 9; r[i] = 9) { i = 5000; n += 1; if (n > 2) { break; } }
    return 0;
}
i32 again(MemoryRange<i32> r) {
    for (i64 i = 0; r[i] != 9; r[i] = 9) { i = 5000; continue; }
    return 0;
}
i32 compared(MemoryRange<i32> r) {
    if (r.length < 4) { return -1; }
    i64 i = 0;
    while (i < 4) { if (r[i] == 2) { i = 900; break; } i += 1; }
    return r[i];
}
i32 early(MemoryRange<i32> r) {
    if (r.length < 4) { return -1; }
    for (i64 i = 0; i < 4; r[i] = 9) { if (r[i] == 0) { i = 5000; continue; } i += 1; }
    return 0;
}
""")
        self.assertEqual({"shorter": 3, "after": 2, "step": 2, "again": 2, "compared": 2, "early": 2}, found)

    def test_an_index_that_can_be_null_and_changes(self):
        self.keeps(["assigned(range(8), 7)", "grown(range(8), 7)"], """
i32 assigned(MemoryRange<i32> r, i64? given) {
    i64? i = given;
    if (i == null || i < 0 || i >= r.length) { return 0; }
    i = 9;
    return r[i];
}
i32 grown(MemoryRange<i32> r, i64? given) {
    i64? i = given;
    if (i == null || i < 0 || i >= r.length) { return 0; }
    i += 1;
    return r[i];
}
""")

    def test_a_length_that_changes(self):
        self.keeps(["called(Block(range(8)))", "alias([1, 2, 3])", "argument([1, 2, 3])", "condition([1, 2, 3])",
                    "loop([1, 2, 3])"], """
i32 called(Block b) {
    b.items = [1, 2, 3];
    if (b.items.length < 3) { return 0; }
    b.shorten();
    return b.items[2];
}
i32 alias(Vector<i32> v) {
    var w = v;
    if (v.length < 3) { return 0; }
    w.pop();
    return v[2];
}
i32 argument(Vector<i32> v) {
    if (v.length < 3) { return 0; }
    return v[2 + drop(v, 1) - 1];
}
i32 condition(Vector<i32> v) {
    if (v.length + 1000 > emptied(v)) { return v[0]; }
    return 0;
}
i32 loop(Vector<i32> v) {
    i32 sum = 0;
    for (i64 i = 0; i < 3; i += 1) { if (v.length < 3) { sum += v[i]; } else { v.clear(); } }
    return sum;
}
""")

    def test_a_length_that_the_same_expression_changes(self):
        # The order in which C works out the two sides decides whether these throw.
        self.assertNotIn(0, self.checks([], [], """
i32 index(Vector<i32> v) {
    return v[v.length - drop(v, 2)];
}
i32 value(Vector<i32> v) {
    v[v.length - 1] = i32(drop(v, 2));
    return 0;
}
i32 difference(Vector<i32> v) {
    i64 n = v.length - drop(v, 3);
    if (n < 1) { return 0; }
    return v[n - 1];
}
i32 getter(Block b) {
    b.at = 0;
    if (b.at < b.half) { return b.data[b.at]; }
    return 0;
}
""").values())

    def test_a_field_that_changes(self):
        self.keeps(["twoNames(Block(range(8)))", "newRange(Block(range(8)))", "chained(Block(range(8)))",
                    "followed(Holder(range(8)))", "led(Holder(range(8)))", "structure(Holder(range(8)))"], """
i32 twoNames(Block b) {
    var other = b;
    if (b.at < 0 || b.at >= b.data.length) { return 0; }
    other.at = 100;
    return b.data[b.at];
}
i32 newRange(Block b) {
    if (b.data.length < 8) { return 0; }
    b.data = range(2);
    return b.data[7];
}
i32 chained(Block b) {
    b.next = Block(range(8));
    Block next = b;
    i64 i = 7;
    if (i >= next.data.length) { return 0; }
    next = Block(range(3));
    return next.data[i];
}
i32 followed(Holder h) {
    h.cursor.follow(h);
    return h.seen + h.data[8];
}
i32 led(Holder h) {
    h.cursor.lead(h);
    return h.seen + h.data[8];
}
i32 structure(Holder h) {
    if (h.cursor.x < 0 || h.cursor.x >= h.data.length) { return 0; }
    h.cursor = Cursor(100);
    return h.data[h.cursor.x];
}
""")

    def test_a_mutating_method_and_the_object_that_its_struct_is_in(self):
        for name in ("follow", "lead"):
            workspace = self.prints(["caught"], "Holder h = Holder(range(8));", f"try {{ h.cursor.{name}(h); }}",
                                    'catch (IError e) { Console.print("caught"); }', before=CLASSES, corpus="Gallery")
        self.assertIsNotNone(workspace)

    def test_a_branch_that_does_not_leave_the_function(self):
        self.keeps(["branch(Block(range(1)), Way.Stay)", "again(Block(range(1)))", "handled(Block(range(1)))"], """
enum Way { Leave, Stay }
i32 branch(Block b, Way way) {
    b.items.push(1);
    i32 sum = 0;
    for (i64 round = 0; round < 3; round += 1) {
        sum += b.items[0];
        switch (way) {
            case Way.Leave: return sum;
            case Way.Stay: b.items.clear();
        }
    }
    return sum;
}
i32 again(Block b) {
    b.items.push(1);
    i32 sum = 0;
    for (i64 round = 0; round < 3; round += 1) {
        sum += b.items[0];
        if (round == 0) { b.items.clear(); continue; }
        return sum;
    }
    return sum;
}
i32 handled(Block b) {
    b.items.push(1);
    i32 sum = 0;
    for (i64 round = 0; round < 3; round += 1) {
        sum += b.items[0];
        try { b.items.clear(); throw InvalidArgumentError("gone"); } catch (InvalidArgumentError e) { sum += 1; }
    }
    return sum;
}
""")

    def test_a_divisor(self):
        self.keeps(["changed(8, 1)", "zero(8, 0)", "loop(8)", "sum(8, 3)", "emptyLength([1, 2])"], """
i64 changed(i64 a, i64 b) {
    if (b != 0) { b -= 1; return a / b; }
    return 0;
}
i64 zero(i64 a, i64 b) {
    if (b < 0) { return 0; }
    return a / b;
}
i64 loop(i64 a) {
    i64 sum = 0;
    for (i64 i = 5; i >= 0; i -= 1) { sum += a / i; }
    return sum;
}
i64 sum(i64 a, i64 b) {
    if (b != 0) { return a / (b - 3); }
    return 0;
}
i64 emptyLength(Vector<i32> v) {
    if (v.length == 0) { return 0; }
    v.clear();
    return i64(8) / v.length;
}
""")


if __name__ == "__main__":
    unittest.main()
