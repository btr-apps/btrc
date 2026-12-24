"""Operands and arguments run in the order that they are written in, with every C compiler: C itself promises none."""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from btrc.build import build
from manifests import declare, here, manifest
from test_build import ROOT
from test_gpu import verify_spirv
from test_interop_safety import Interop
from test_soundness import Programs

BOX = """
class Leaf { public i64 n; public Leaf(i64 n) { self.n = n; } public i64 plus(i64 k) { return self.n * 10 + k; } }
class Key {
    public i64 n;
    public Key(i64 n) { self.n = n; }
    public i64 plus(i64 k) { return self.n * 10 + k; }
    public bool operator <(Key other) { return self.n < other.n; }
    public Key operator +(Key other) { return Key(self.n * 10 + other.n); }
}
class Box {
    public i64 n = 1;
    public string name = "a";
    public Leaf leaf = Leaf(1);
    public Vector<i64> items = [10, 20, 30];
    public i64 size { get => self.n; set { self.n = value; } }
    public Key key { get => Key(self.n); }
    public i64 bump() { self.n += 1; self.name = self.name + "b"; self.leaf = Leaf(self.n); return self.n; }
    public i64 seven() { self.n = 2; self.items[1] = 40; return 7; }
    public i64 fail() { self.bump(); throw Error("no"); }
    public Spot spot = Spot();
    public Pin pin = Pin();
    @noThrow public i64 slide() { self.spot.x += 1; self.pin.spot.x += 1; return self.spot.x; }
    public i64 shift() { return self.slide(); }
    public i64 more(i64 k) { return self.n * 100 + k; }
    public Leaf newLeaf() { self.bump(); return self.leaf; }
    public Key newKey() { self.bump(); return self.key; }
    public string longer() { self.bump(); return self.name; }
    @noThrow public i64 calm() { self.n += 1; return self.n; }
    @noThrow public Leaf quiet() { self.n += 10; return self.leaf; }
}
class Shared { public static i64 total = 1; public static i64 add() { Shared.total += 1; return Shared.total; } }
struct Spot {
    public i64 x = 1;
    public i64 y = 0;
    @mut public i64 move() { self.x += 1; return self.x; }
    @mut public i64 sum(Box b) { self.y = 1; return self.x + b.shift(); }
    @mut public i64 calm(Box b) { self.y = 1; return pair(self.x, b.slide()); }
    @mut public i64 whole(Box b) { self.y = 1; return left(self, b.shift()); }
    @mut public i64 own(Box b) { self.y = 1; return pair(self.get(), b.shift()); }
    @mut public i64 after(Function<i64()> work) { self.y = 1; return pair(self.x, work()); }
    @mut public i64 add(Box b) { self.x += b.shift(); return self.x; }
    @mut public void put(Box b) { self.y = 1; b.items[self.x] = b.shift(); }
    @mut public i64 sends(Box b) { return self.plus(b.slide()) + self.plus(self.move()); }
    @noThrow public i64 plus(i64 k) { return self.x * 10 + k; }
    public i64 get() { return self.x; }
    public i64 copied(Box b) { return self.x + b.shift(); }
}
struct Many<T : number> {
    public T x;
    public T plus(T k) { return self.x * 10 + k; }
    @mut public T set(T k) { self.x = k; return k; }
}
struct Pin {
    public Spot spot = Spot();
    public i64 y = 0;
    @mut public i64 deep(Box b) { self.y = 1; return pair(self.spot.x, b.shift()); }
}
struct Two { public i64 a; public i64 b; }
struct Both { public Leaf a; public Leaf b; }
enum Shape { None, Leaves(Leaf a, Leaf b) }
i64 pair(i64 a, i64 b) { return a * 10 + b; }
i64 left(Spot a, i64 b) { return a.x * 10 + b; }
i64 three(i64 a, i64 b = Shared.add(), i64 c = Shared.total) { return a * 100 + b * 10 + c; }
i64 ends(Leaf a, i64 k, Leaf b) { return a.n * 100 + k * 10 + b.n; }
i64 say(string text, i64 n) { Console.print(text); return n; }
"""
# Each program's lines with what they print, where `b` is a new box.
OPERANDS = [
    ("Console.print(b.n + b.bump());", "3"), ("Console.print(b.n - b.bump());", "-1"),
    ("Console.print(b.n + b.calm());", "3"), ("Console.print(b.n * 100 + b.calm() * 10 + b.n);", "122"),
    ("Console.print(b.items[b.n] + b.items[b.bump()] + b.n);", "52"),
    ("Console.print(b.name + b.longer() + b.name);", "aabab"),
    ("Console.print((b.key + b.newKey() + b.key).n);", "122"),
    ("Console.print(b.n == b.bump());", "false"), ("Console.print(b.n < b.bump() - 1);", "false"),
    ("Console.print(b.newKey() > b.key);", "false"), ("Console.print(b.newKey() <= b.key);", "true"),
    ("Console.print(b.key > b.newKey());", "false"), ("Console.print(b.newKey() >= b.key);", "true"),
    ("Console.print(b.n + (b.n > 0 ? b.bump() : 0));", "3"), ("Console.print(b.n > 0 && b.n + b.bump() == 3);", "true"),
    ("Spot s = Spot(); Console.print(s.x + s.move());", "3"),
    ("i64 x = 1; Function<i64()> next = () => { x += 1; return x; }; Console.print(x + next());", "3"),
    ("Shared.total = 1; Console.print(Shared.total + Shared.add());", "3"),
    ("try { Console.print(b.n + b.fail()); } catch (IError e) { Console.print(b.n); }", "2"),
    ("i64 i = 0; while (i < 3 && b.n + b.bump() < 8) { i += 1; } Console.print(b.n);", "4"),
    ("for (i64 i = 0; i + b.n < b.bump() + 2; i += b.n - b.bump() + 2) { Console.print(i); }", "0", "1", "2"),
]
ARGUMENTS = [
    ("Console.print(pair(b.n, b.bump()));", "12"), ("Console.print(pair(b.n, b.calm()));", "12"),
    ("Console.print(pair(b.n, pair(b.n, b.bump())));", "22"), ("Console.print(b.more(b.bump()));", "202"),
    ("Console.print(b.leaf.plus(b.bump()));", "12"), ("Console.print(b.key.plus(b.bump()));", "12"),
    ("Console.print(ends(b.leaf, b.bump(), b.leaf));", "122"), ("Console.print(ends(b.quiet(), b.n, b.leaf));", "211"),
    ("Console.print(pair(b = say(\"b\", 2), a = say(\"a\", 1)));", "b", "a", "12"),
    ("Console.print(three(c = b.n, a = b.bump(), b = b.n));", "221"),
    ("Shared.total = 1; Console.print(three(Shared.total));", "122"),
    ("Shared.total = 1; Console.print(three(Shared.total, c = Shared.add()));", "132"),
    ("Vector<i64> v = [b.n, b.bump(), b.n]; Console.print(v[0] * 100 + v[1] * 10 + v[2]);", "122"),
    ("Vector<Leaf> v = [b.leaf, b.newLeaf()]; Console.print(pair(v[0].n, v[1].n));", "12"),
    ("Map<i64, i64> m = {b.n: b.bump(), b.n: b.bump()}; Console.print(pair(m[1] || 0, m[2] || 0));", "23"),
    ("Console.print(f\"{b.n} {b.bump()} {b.n} {b.leaf.n}\");", "1 2 2 2"),
    ("Two t = Two(b.n, b.bump()); Console.print(pair(t.a, t.b));", "12"),
    ("var (one, two) = (b.n, b.bump()); Console.print(pair(one, two));", "12"),
    ("Both t = Both(b.leaf, b.newLeaf()); Console.print(pair(t.a.n, t.b.n));", "12"),
    ("Shape s = Shape.Leaves(b.leaf, b.newLeaf()); "
     "switch (s) { case Shape.Leaves(one, two): Console.print(pair(one.n, two.n)); default: }", "12"),
    ("Function<i64(i64, i64)> f = (i64 p, i64 q) => p * 10 + q; Console.print(f(b.n, b.bump()));", "12"),
]
STORES = [
    ("b.n += b.seven(); Console.print(b.n);", "8"), ("b.size += b.seven(); Console.print(b.n);", "8"),
    ("b.items[1] += b.seven(); Console.print(b.items[1]);", "27"),
    ("b.items[b.n] = b.seven(); Console.print(pair(b.items[1], b.items[2]));", "100"),
    ("b.items[b.n] += b.bump(); Console.print(pair(b.items[1], b.items[2]));", "250"),
    ("b.items[b.n] = b.n + b.bump() * b.n; Console.print(b.items[1]);", "5"),
]
# A method with @mut has the address of its struct, which the code that it calls can change by another name.
ADDRESSES = [
    ("Console.print(b.spot.sum(b));", "3"), ("Console.print(b.spot.calm(b));", "12"),
    ("Console.print(b.spot.whole(b));", "12"), ("Console.print(b.spot.own(b));", "12"),
    ("Console.print(b.spot.add(b)); Console.print(b.spot.x);", "3", "3"), ("Console.print(b.spot.copied(b));", "3"),
    ("b.spot.put(b); Console.print(pair(b.items[1], b.items[2]));", "50"), ("Console.print(b.pin.deep(b));", "12"),
    ("Console.print(b.pin.spot.calm(b));", "12"),
    ("Spot s = Spot(); Console.print(s.after(() => { s.x += 1; return s.x; }));", "12"),
]
# The variable that a method is called on is an operand too. `change` replaces what it has.
RECEIVERS = [
    ("Spot s = Spot(); Console.print(s.plus(s.move()));", "12"),
    ("Spot s = Spot(); Console.print(s.plus(s.plus(s.move())));", "22"),
    ("Console.print(b.spot.sends(b));", "35"),  # 12 and 23
    ("Many<i64> m = Many<i64>(1); Console.print(m.plus(m.set(5)));", "15"),
    ("Leaf c = Leaf(1); Function<i64()> change = () => { c = Leaf(5); return 2; }; Console.print(c.plus(change()));", "12"),
    ("Leaf c = Leaf(1); @noThrow Function<i64()> change = () => { c = b.leaf; return 2; }; b.leaf = Leaf(5); "
     "Console.print(c.plus(change()));", "12"),
    ("Function<i64(i64)> f = (i64 n) => n + 10; Function<i64()> change = () => { f = (i64 n) => n + 50; return 2; }; "
     "Console.print(f(change()));", "12"),
]
# In `o`, `step` replaces all that a place on the left of `=` is found with, `move` only the indexes, and `swap` only
# what they are used on. `old` is the list, the row or the leaf that was there before.
GRID = """
class Grid {
    public i64 at = 0;
    public string name = "a";
    public Leaf leaf = Leaf(1);
    public Vector<i64> list = [1, 2, 3];
    public Vector<i64> where = [0, 1, 2];
    public Vector<Vector<i64>> rows = [[1, 2, 3], [4, 5, 6]];
    public Vector<Leaf> leaves = [Leaf(1), Leaf(2)];
    public Map<string, i64> map = {"a": 1};
    public MemoryRange<i64> range = MemoryRange.allocate<i64>(3);
    public Grid? next = null;
    public static i64 total = 0;
    public i64 size { get => self.at; }
    public i64 move() { self.at = 1; self.name = "b"; self.where = [2, 2, 2]; Grid.total = 1; return 40; }
    public i64 swap() {
        self.list = [7, 8, 9]; self.rows = [[7, 8, 9], [7, 8, 9]]; self.leaf = Leaf(7); self.leaves = [Leaf(7), Leaf(8)];
        self.map = {"a": 7}; self.range = MemoryRange.allocate<i64>(3); self.next = null;
        return 40;
    }
    public i64 step() { self.move(); return self.swap(); }
    public void put(i64 index, i64 value) { self.list[index] = value; }
}
class Hold { public Grid grid = Grid(); public i64 step() { self.grid.step(); self.grid = Grid(); return 40; } }
i64 step(Grid o) { return o.step(); }
i64 move(Grid o) { return o.move(); }
i64 swap(Grid o) { return o.swap(); }
string show(Vector<i64> v) { return f"{v[0]} {v[1]} {v[2]}"; }
"""
PLACES = [(f"Vector<i64> old = o.{old}; {place} {store} Console.print(show(old));", printed) for old, place in (
    ("list", "o.list[o.at]"), ("list", "o.list[o.where[o.at]]"), ("list", "o.list[o.size]"), ("list", "o.list[Grid.total]"),
    ("rows[0]", "o.rows[o.at][o.where[o.at]]")) for store, printed in (
    ("= step(o);", "40 2 3"), ("= move(o);", "40 2 3"), ("= swap(o);", "40 2 3"), ("= o.step();", "40 2 3"))] + [
    ("Vector<i64> old = o.list; o.list[o.at] += step(o); Console.print(show(old));", "41 2 3"),
    ("Vector<i64> old = o.list; o.list[o.at] += move(o); Console.print(show(old));", "41 2 3"),
    ("Vector<i64> old = o.list; o.list[o.at]++; Console.print(show(old));", "2 2 3"),
    ("Vector<i64> old = o.list; o.list[o.step() - 40] = o.at + 9; Console.print(show(old));", "10 2 3"),
    ("Vector<i64> old = o.list; for (i64 i = 0; i < o.list.length; i += 1) { o.list[i] = step(o); } Console.print(show(old));",
     "40 2 3"),
    ("Leaf old = o.leaf; o.leaf.n = step(o); Console.print(old.n);", "40"),
    ("Leaf old = o.leaf; o.leaf.n += step(o); Console.print(old.n);", "41"),
    ("Leaf old = o.leaves[0]; o.leaves[o.at].n = step(o); Console.print(old.n);", "40"),
    ("Map<string, i64> old = o.map; o.map[o.name] = step(o); Console.print(pair(old[\"a\"] || 0, old[\"b\"] || 0));", "400"),
    ("MemoryRange<i64> old = o.range; o.range[o.at] = step(o); Console.print(pair(old[0], old[1]));", "400"),
    ("MemoryRange<i64> old = o.range; o.range[o.at] += step(o); Console.print(pair(old[0], old[1]));", "400"),
    ("Hold h = Hold(); Leaf old = h.grid.leaf; h.grid.leaf.n = h.step(); Console.print(old.n);", "40"),
    ("Hold h = Hold(); Leaf old = h.grid.leaf; h.grid.leaf.n += h.step(); Console.print(old.n);", "41"),
    ("Hold h = Hold(); Vector<i64> old = h.grid.list; h.grid.list[h.grid.at] = h.step(); Console.print(show(old));", "40 2 3"),
    ("Grid one = Grid(); o.next = one; Vector<i64> old = one.list; o.next?.put(o.at, step(o)); Console.print(show(old));", "40 2 3"),
    ("Vector<i64> v = [1, 2, 3]; i64 i = 0; Function<i64()> go = () => { i = 1; v = [7, 8, 9]; return 40; }; "
     "Vector<i64> old = v; v[i] = go(); Console.print(show(old));", "40 2 3"),
]
PLACES = [(f"Grid o = Grid(); Grid.total = 0; {line}", printed) for line, printed in PLACES]
# `cut` empties the list, and so does the destructor of what `Held` has, where `work` or `calm` lets go of it.
CUT = """
class Last {
    public Vector<Leaf> v;
    public Last(Vector<Leaf> v) { self.v = v; }
    public ~Last() { try { cut(self.v); } catch (IError e) { } }
}
class Held { public Last? last; public Held(Vector<Leaf> v) { self.last = Last(v); } }
i64 cut(Vector<Leaf> v) { v[2].n = 44; v[2] = Leaf(55); v.clear(); v.push(Leaf(7)); return 0; }
i64 work(Held h) { h.last = null; return 0; }
@noThrow i64 calm(Held h) { h.last = null; return 0; }
i64 first(i64 a, i64 b) { return a; }
Key key(i64 n) { return Key(n); }
"""


class Order(Programs):
    def shows(self, programs: list[tuple[str, ...]]):
        lines = [f"{{ Box b = Box(); {line} }}" for line, *_ in programs]
        return self.prints([each for _, *printed in programs for each in printed], *lines, before=BOX + GRID)

    def test_operands_run_in_the_order_that_they_are_written_in(self):
        self.shows(OPERANDS)

    def test_arguments_run_in_the_order_that_they_are_written_in(self):
        self.shows(ARGUMENTS)

    def test_a_store_finds_its_place_and_its_old_value_first(self):
        self.shows(STORES)

    def test_a_struct_that_a_method_has_the_address_of_is_read_first(self):
        self.shows(ADDRESSES)

    def test_what_a_method_is_called_on_is_read_before_its_arguments(self):
        self.shows(RECEIVERS)

    def test_what_is_found_first_ends_once(self):
        """The result of a call that is put before its statement was taken for one that had ended, whose place in the
        compiler's memory it had. So it was kept once more."""
        self.prints(["2010 1"], "Atomic<i64> live = Atomic<i64>(0);", "Shelf b = Shelf(live);", "i64 all = 0;",
                    "for (i64 i = 0; i < 30; i += 1) { all += once(b); }", 'Console.print(f"{all} {live.get()}");', before="""
        class Entry {
            public i64 n;
            Atomic<i64> live;
            public Entry(i64 n, Atomic<i64> live) { self.n = n; self.live = live; live.add(1); }
            ~Entry() { self.live.add(-1); }
            public bool operator <(Entry other) { return self.n < other.n; }
        }
        class Shelf {
            Atomic<i64> live;
            Entry entry;
            public Shelf(Atomic<i64> live) { self.live = live; self.entry = Entry(1, live); }
            public Entry key { get => Entry(self.entry.n, self.live); }
            @noThrow public Entry quiet() { return self.entry; }
            public i64 bump() { self.entry = Entry(self.entry.n + 1, self.live); return self.entry.n; }
        }
        i64 two(Entry a, i64 b) { return a.n + b; }
        i64 of(Entry a, Entry b) { return a.n + b.n; }
        i64 once(Shelf b) {
            i64 x = 0;
            x = (b.key > b.key ? i64(1) : i64(2)) + two(b.quiet(), b.bump()) + of(b.key, b.key);
            return x;
        }
        """)

    def test_a_store_to_an_element_keeps_the_list_once(self):
        workspace = self.prints(["12"], "Box b = Box();", "add(b, 0);", "Console.print(b.items[0]);", before=BOX + """
        void add(Box b, i64 at) { b.items[at] += 2; }
        """)
        self.assertEqual(self.code(workspace, "add").count("__retain__("), 1)

    def test_the_new_value_can_replace_what_its_place_was_found_with(self):
        self.shows(PLACES)

    def test_a_proven_element_is_read_before_the_code_that_can_remove_it(self):
        for value, printed in (("v[i].n + work(h)", 33), ("v[i].n + calm(h)", 33), ("first(v[i].n, work(h))", 33),
                               ("first(v[i].n, calm(h))", 33), ("v[i].n + cut(v)", 33), ("v[i].plus(cut(v))", 440),
                               ("first(a = v[i].n, b = cut(v))", 33), ("first(b = cut(v), a = v[i].n)", "refused"),
                               ("cut(v) + v[i].n", "refused"), ("key(cut(v)) > key(v[i].n) ? 1 : 2", "refused"),
                               ("key(v[i].n) > key(cut(v)) ? 1 : 2", 1)):
            with self.subTest(value):
                self.prints([str(printed), "1"], "Vector<Leaf> v = [Leaf(11), Leaf(22), Leaf(33)];", "Held h = Held(v);",
                            "try { Console.print(third(v, h)); } catch (IndexError e) { Console.print(\"refused\"); }",
                            "Console.print(v.length);", before=f"""
                {BOX}{CUT}
                i64 third(Vector<Leaf> v, Held h) {{ i64 i = 2; if (i < v.length) {{ return {value}; }} return -1; }}
                """)

    def test_every_c_compiler_gives_the_same_result(self):
        programs = [*OPERANDS, *ARGUMENTS, *STORES, *ADDRESSES, *RECEIVERS, *PLACES]
        workspace = self.shows(programs)
        files, program = sorted((workspace.package / "build" / here()).rglob("*.c")), workspace.package / "compiled"
        expected = [each for _, *printed in programs for each in printed]
        for compiler in ("cc", "gcc", "clang"):
            if not shutil.which(compiler) or subprocess.run([compiler, "--version"], capture_output=True).returncode:
                continue  # it isn't there, or it is the name that macOS has for one that isn't
            for level in ("-O0", "-O2"):
                with self.subTest(compiler=compiler, level=level):
                    subprocess.run([compiler, "-std=c11", "-w", "-D_DEFAULT_SOURCE", "-D_GNU_SOURCE", "-ffp-contract=off",
                                    level, *files, "-o", program, "-lm", "-pthread"], check=True, capture_output=True)
                    printed = subprocess.run([program], capture_output=True, text=True, timeout=10, check=True).stdout
                    self.assertEqual(expected, printed.splitlines())

    def test_a_named_argument_cant_use_what_an_earlier_one_closed(self):
        fence = """
        class Fence { @noThrow public i64 tag() { return 1; } @closes @noThrow public void close() { } }
        @noThrow i64 end(@closes Fence fence) { fence.close(); return 2; }
        """
        self.prints(["12"], "Fence fence = Fence();", "Console.print(pair(a = fence.tag(), b = end(fence)));", before=BOX + fence)
        self.assertIn("E0141", self.reports_code("E0141", "Fence fence = Fence();",
                                                 "Console.print(pair(b = end(fence), a = fence.tag()));", before=BOX + fence))

    def test_what_nothing_can_change_needs_no_variable(self):
        workspace = self.prints(["3", "12", "2", "12"], "Console.print(add(Box(), 1));", "Console.print(alone(Box(), 1));",
                                before=BOX + """
        i64 add(Box b, i64 x) { i64 y = x; Console.print(y + b.bump()); return pair(x, 1 + 1); }
        i64 alone(Box b, i64 x) { i64 y = x; Console.print(b.bump()); return pair(x, 1 + 1); }
        """)
        made, needed = (re.findall(r"^\t\w+ \*?\w+ = .*", self.code(workspace, name), re.MULTILINE) for name in ("add", "alone"))
        self.assertEqual((len(made), made), (3, needed))  # y and what the two calls give

    def code(self, workspace, name: str) -> str:
        """The C of a function of the program."""
        return re.search(rf"^\S.*__{name}\([^;]*\) {{\n(.*?)^}}\n", workspace.c("Gallery.Program"), re.M | re.S)[1]


class Shaders(unittest.TestCase):
    """The same in a shader, where a function can change a buffer that the code to its left or its right reads."""

    def outputs(self, line: str, target: str) -> Path:
        folder = tempfile.TemporaryDirectory(prefix="btrc-order-")
        self.addCleanup(folder.cleanup)
        package = Path(folder.name) / "Shaders"
        package.mkdir()
        (package / "btrc.toml").write_text(manifest("Shaders"))
        (package / "Kernels.btrc").write_text(f"""
        u32 bump(ReadWriteBuffer<u32> b, u32 i) {{ b[i] = b[i] + 1; return b[i]; }}
        u32 pair(u32 a, u32 b) {{ return a * 10 + b; }}
        struct Pos {{
            public u32 x = 1;
            public u32 plus(u32 n) {{ return self.x * 10 + n; }}
            @mut public u32 move() {{ self.x += 1; return self.x; }}
        }}
        @gpu(compute)
        public void kernel(ReadWriteBuffer<u32> dst, u32x4 g) {{ u32 i = Gpu.globalId().x; {line} }}
        """)
        result = build(package, package.parent / "store", target=target)
        self.assertEqual(result.diagnostics, [])
        return Path(result.outputs[0])

    def test_a_buffer_is_read_in_the_order_that_a_shader_is_written_in(self):
        bump = "Shaders_qKernels_qbump(btrc_q, dst, i)"
        for line, first, last in (
                ("dst[0] = dst[i] + bump(dst, i);", "dst[i]", f"dst[0u] = (uint)((uint)KEPT + (uint){bump})"),
                ("dst[0] = bump(dst, i) + dst[i];", bump, "dst[0u] = (uint)((uint)KEPT + (uint)dst[i])"),
                ("dst[0] = pair(dst[i], bump(dst, i));", "dst[i]", f"dst[0u] = Shaders_qKernels_qpair(btrc_q, KEPT, {bump})"),
                ("dst[dst[i]] = bump(dst, i);", "dst[i]", f"dst[KEPT] = {bump}")):
            with self.subTest(line):
                last = re.escape(last).replace("KEPT", r"\1")
                self.assertRegex(self.outputs(line, "metal").read_text(), rf"\tuint (\w+) = {re.escape(first)};\n\t{last};\n")
        for target in ("ptx", "spirv", "dxil"):
            with self.subTest(target):
                self.outputs("dst[0] = dst[i] + bump(dst, i) + dst[i]; dst[dst[i]] = bump(dst, i);", target)

    def test_an_index_is_read_before_the_call_that_changes_it_in_spirv(self):
        code = verify_spirv(self.outputs("dst[dst[i]] = bump(dst, i);", "spirv").read_bytes())["ops"]
        places = {operands[1] for operation, operands in code if operation == 65}  # OpAccessChain
        steps = [operation for operation, operands in code if operation == 57 or operation == 61 and operands[2] in places]
        self.assertEqual(steps[-2:], [61, 57])  # the kernel's: OpLoad from the buffer, OpFunctionCall

    def test_what_no_call_can_change_needs_no_variable_in_a_shader(self):
        text = self.outputs("dst[0] = bump(dst, i) + g.x;", "metal").read_text()
        self.assertIn("\tdst[0u] = (uint)((uint)Shaders_qKernels_qbump(btrc_q, dst, i) + (uint)g.x);\n", text)

KINDS = """
import Library.Core.MemoryRange;
import Library.Core.Concurrency.Mutex;
struct Spot {
	public i64 n = 0;
	public Vec2<f32> v = @vec2(0.0, 0.0);
	public i64[3] parts = [0; 3];
	public @mut void add(i64 by) { self.n += by; }
	public i64 twice() { return self.n * 2; }
}
struct State { public i64 count = 0; public bool on = false; }
class Box {
	public Spot spot = Spot();
	public Vec2<f32> v = @vec2(0.0, 0.0);
	public Spot? maybe = null;
	public Vector<Spot> list = [Spot(), Spot(), Spot()];
	public i64[4] own = [0; 4];
	public i64 n = 0;
	public static i64 at = 0;
	public static i64[3] kept = [0; 3];
}
class Holder {
	public Box box = Box();
	public i64 swap(i64 n) { self.box = Box(); self.box.spot.n = 100; self.box.own[n] = 100; self.box.n = 100; return n; }
	public i64 next(i64 by) { Box.at += by; return Box.at; }
	public f32 real(i64 by) { return f32(self.next(by)); }
}
i64 step() { Box.at += 1; return Box.at; }
void main() {
	Holder h = Holder(); Box b = h.box;
	b.spot.n = step(); b.spot.n += step(); b.spot.n *= step();
	Console.print(f"field {b.spot.n}");
	b.spot.v.x = f32(step()); b.v.y = f32(step()); b.v.y += f32(step()); h.box.v.x = f32(step());
	Console.print(f"lanes {i64(b.spot.v.x)} {i64(b.v.y)} {i64(b.v.x)}");
	Box.at = 0;
	Spot local = Spot(); local.v.y = f32(step()); local.v.x += f32(step()); local.parts[step() - 1] = step(); local.add(step());
	Console.print(f"local {i64(local.v.x)} {i64(local.v.y)} {local.parts[2]} {local.n}");
	Box.kept[step() - 6] = step();
	Console.print(f"static {Box.kept[0]} {Box.kept[1]}");
	Box old = h.box;
	h.box.spot.n = h.swap(2);
	Console.print(f"swap {old.spot.n} {h.box.spot.n}");
	old = h.box; h.box.spot.add(h.swap(3));
	Console.print(f"swap {old.spot.n} {h.box.spot.n}");
	old = h.box; h.box.own[h.swap(1)] = h.box.n;
	Console.print(f"swap {old.own[1]} {h.box.own[1]}");
	old = h.box; h.box.own[h.swap(1)] = 7;
	Console.print(f"swap {old.own[1]} {h.box.own[1]}");
	old = h.box; h.box.v.x = f32(h.swap(2)); h.box.spot.v.y = f32(h.swap(2));
	Console.print(f"swap {i64(old.v.x)} {i64(h.box.v.x)} {i64(h.box.spot.v.y)}");
	b = h.box; Box.at = 0;
	b.list[0].n = step(); b.list[step()].n = step(); b.list[0].add(step()); b.list[step() - 5].add(step()); b.list[1].v.x = f32(step()); b.list[2].parts[step() - 7] = step();
	Console.print(f"list {b.list[0].n} {b.list[1].n} {b.list[2].n} {i64(b.list[1].v.x)} {b.list[2].parts[1]} {b.list[2].parts[2]}");
	b.maybe = Spot();
	Spot shared = Spot(); i64[3] all = [0; 3]; Vec2<f32> lane = @vec2(0.0, 0.0);
	Function<void()> change = () => { shared.n += step(); shared.add(step()); all[step() - 11] = step(); lane.x = f32(step()); shared.v.y = f32(step()); };
	change();
	Console.print(f"shared {shared.n} {all[0]} {all[1]} {all[2]} {i64(lane.x)} {i64(shared.v.y)}");
	shared.add(step()); shared.parts[1] = step();
	Console.print(f"shared {shared.n} {shared.parts[1]}");
	Mutex<State> mutex = Mutex<State>(State());
	{ MutexGuard<State> guard = mutex.lock(); State now = guard.value; now.count = step(); now.on = true; guard.value = now; }
	Console.print(f"mutex {mutex.lock().value.count}");
	Box.at = 0;
	MemoryRange<i64> range = @memoryRange(b.own); range[step()] = step(); i64 at = step() - 1; range[at] += step();
	Console.print(f"range {b.own[1]} {b.own[2]}");
	Box.at = 1;
	Console.print(f"read {b.own[Box.at] * 100 + step()} {b.spot.twice() + h.swap(1)} {b.own[h.swap(1)] + h.box.own[1]}");
}
"""


class Places(Programs):
    """What a node writes to, gives the address of or reads a part of is used where it is, and never in a copy."""

    def test_a_write_arrives_in_the_place_that_the_program_names(self):
        """Every kind of place, next to code that changes a variable or replaces the object that the place is in."""
        self.prints(["field 9", "lanes 4 11 7", "local 2 1 4 5", "static 7 0", "swap 2 100", "swap 103 100", "swap 100 100",
                     "swap 7 100", "swap 2 0 0", "list 11 0 3 7 9 0", "shared 21 0 13 0 14 15", "shared 37 17", "mutex 18",
                     "range 2 104", "read 202 201 102"], *KINDS.partition("void main() {\n")[2].rpartition("}")[0].split("\n"),
                    before=KINDS.partition("void main() {\n")[0])

    def test_a_part_of_what_no_variable_has_is_read_from_a_copy(self):
        """`cross` keeps its operands in variables, which stay before what is computed from them."""
        self.prints(["3", "12", "5"], "Console.print(i64(cross(made(1), made(2)).y));", "Console.print((step() > 0 ? spot(step()) : spot(9)).n);",
                    "Console.print(step());", before="""import Library.Core.Math;
struct Spot { public i64 n = 0; }
class At { public static i64 n = 0; }
i64 step() { At.n += 1; return At.n; }
Spot spot(i64 n) { Spot made = Spot(); made.n = n * 3; return made; }
f32x3 made(i64 n) { step(); return f32x3(f32(n), 2.0, 3.0); }
""")

    def test_a_loop_sees_what_another_thread_writes_to_a_cell(self):
        """All fields of the object are private and never assigned, but its cell changes, so a loop can't read a copy."""
        workspace = self.program((
            "Raised raised = Raised();", "i64 rounds = 0;", "while (!raised.isUp() && rounds < 1000) {", "\trounds += 1;",
            "\tif (rounds == 3) { raised.raise(); }", "}", "Console.print(rounds);"), "import Library.Core.Raised;", "Gallery", {})
        core = workspace.package.parent / "CoreWithRaised"
        shutil.copytree(ROOT / "stdlib/Core", core, ignore=shutil.ignore_patterns("build"))
        (core / "Raised.btrc").write_text("""//! Raised: a flag that threads share.

import Library.Core.Concurrency.Atomic;
import Library.Core.Memory.Memory;

/// A flag that any thread can raise.
public class Raised {
	private AtomicCell<i32> up = @cell(i32(0));
	@inline @send public bool isUp() { return Memory.atomicLoad(self.up, i32(MemoryOrder.Acquire)) != 0; }
	@send public void raise() { Memory.atomicStore(self.up, 1, i32(MemoryOrder.Release)); }
}
""")
        declare(workspace.package, manifest("Gallery", folders={"Library.Core": core}))
        result = workspace.build()
        self.assertEqual([], result.diagnostics)
        self.assertEqual(["3"], workspace.output(result))


class Foreign(Interop):
    """What a C function gets, by value or by address, is what the operand was when it was evaluated."""

    HEADER = (
        "#include <stdint.h>\ntypedef struct { int32_t x; int32_t y; } spot_t;\n"
        "static inline int32_t both(const spot_t *spot, int32_t by) { return spot->x * 10 + spot->y + by; }\n"
        "static inline int32_t two(const spot_t *a, const spot_t *b) { return a->x * 100 + b->x; }\n"
        "static inline int32_t value(spot_t s, int32_t by) { return s.x * 10 + s.y + by; }\n"
        "static inline int32_t add(int32_t *to, int32_t by) { *to += by; return by; }\n")
    MANIFEST = (
        'symbols = ["both", "two", "value", "add"]\n[native.bindings.overrides.add]\nparameters = { to = "inout" }\n'
        '[[native.bindings.records]]\nname = "Spot"\nc-type = "spot_t"\nby-value = true\n'
        'fields = [{ name = "x", type = "i32", c-type = "int32_t" }, { name = "y", type = "i32", c-type = "int32_t" }]\n')

    def test_a_structure_passed_by_address(self):
        cases = {
            "both(h.spot, h.move())": "112", "both(h.table[0], h.move())": "112", "both(h.all[0], h.move())": "112",
            "value(h.spot, h.move())": "112", "two(h.spot, h.moved())": "105", "two(h.moved(), h.spot)": "507",
            "two(h.spot, h.spot)": "101", "two(h.next().spot, h.spot)": "107", "two(own, h.moved()) + own.x": "106",
            "added(h) + h.spot.x": "35"}
        self.prints([*cases.values()], self.MANIFEST, self.HEADER, """class Holder {
	public Spot spot = Spot(1, 2);
	public Spot[2] table = [Spot(1, 2), Spot(3, 4)];
	public Vector<Spot> all = [Spot(1, 2), Spot(3, 4)];
	i32 move() { self.spot = Spot(7, 0); self.table[0] = Spot(8, 0); self.all[0] = Spot(9, 0); return 100; }
	Spot moved() { self.move(); return Spot(5, 5); }
	Holder next() { self.move(); return Holder(); }
}
i32 added(Holder h) { var (by, to) = add(h.spot.x, 3); return by * 10 + to; }
void main() {
	Holder h = Holder();
	Spot own = h.spot;
""" + "".join(f"\th = Holder();\n\tConsole.print({each});\n" for each in cases) + "}\n")
