"""Fixed arrays, `T[N]`: values of one type, one after the other, whose number is part of the type.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_fixed_arrays
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_bindings import make_package
from test_build import ROOT
from ptx_text import verify_ptx_files
from test_gpu import find_oracle, in_sandbox, verify_dxil_files, verify_metal_live, verify_spirv

sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import jobs, templates  # noqa: E402
from btrc.build import build  # noqa: E402
from btrc.formatter import format_source  # noqa: E402
from btrc.loader import load  # noqa: E402

STRUCTS = """public struct Light { public f32x3 at; public f32 power = 1.0; }
public struct Scene {
	public f32[4] weights = [1, 2, 3, 4];
	public Light[2] lights;
	public f32x3[3] points;
	public f32[2][3] rows;
	public u32 count = 0;
}
@align(64) public struct Cell { public f32[3] w; public u32 tag; }
"""
KERNEL = STRUCTS + """public const i32[6] ZIGZAG = [0, 1, 8, 16, 9, 2];

public const Light[2] LIGHTS = [Light(f32x3(1, 2, 3), 4), Light(f32x3(5, 6, 7), 8)];
public const f32[4] HALVES = [0.5; 4];
public struct Tables { public static const f32[2][2] TURN = [[0, 1], [1, 0]]; public static const f32 GAIN = 2.0; }

f32 total(f32[4] weights) { f32 made = 0; for each in weights { made += each; } return made; }
f32 power(Light light) { return light.power; }

@gpu(compute)
public void step(ReadBuffer<Scene> src, ReadWriteBuffer<Scene> state, WriteBuffer<Cell> out, Scene uniform, f32 dt) {
	u32 i = Gpu.globalId().x;
	Scene s = src[i];
	s.weights[1] = dt;
	s.weights[i & 3] += total(uniform.weights);
	s.lights[i & 1].power = f32(ZIGZAG[i & 3]);
	s.rows[1][2] = s.points[2].x;
	s.weights[2] += total(HALVES) + LIGHTS[i & 1].power + power(LIGHTS[1]) + Tables.TURN[i & 1][1] * Tables.GAIN;
	for each in ZIGZAG { s.count += u32(each); }
	f32[4] copy = HALVES;
	f32[2][3] grid = [[dt; 3]; 2];
	s.rows = grid;
	if (copy == HALVES) { copy[0] = 1; s.weights = copy; }
	if (s.weights == uniform.weights) { s.count += 1; }
	if (s.lights == uniform.lights && s.points == uniform.points && s.rows == uniform.rows) { s.count += 2; }
	state[i] = s;
	state[i].weights[2] = 4;
	i32[3] local = [1, 2, 3];
	local[i & 1] = 7;
	out[i] = Cell([s.weights[0], 2, f32(local[2])], s.count);
}
"""

STORED = ("E0118: this constant is stored in the program, so its value is written out: numbers and other constants, or "
          "structs and arrays of them")
UNPROVEN = ("E0136: this index isn't proven to be in range, and its check has effect 'throws', forbidden here (throws): "
            "compare it with the length")
LENGTH = "E0102: a length is a whole number, or a constant of a module that is one"


class Programs(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="btrc-fixed-arrays-")
        self.addCleanup(folder.cleanup)
        self.folder, self.made = Path(folder.name), 0

    def package(self, files: dict[str, str] | str) -> Path:
        self.made += 1
        return make_package(self.folder, f"Arrays{self.made}", {"Main.btrc": files} if isinstance(files, str) else files)

    def prints(self, files: dict[str, str] | str, expected: list[str]) -> str:
        """Builds and runs a program, checks what it prints, and returns the C of its modules."""
        package = self.package(files)
        result = build(package, self.folder / "store")
        self.assertEqual(result.diagnostics, [])
        scribbled = {**os.environ, "MALLOC_PERTURB_": "165", "MallocScribble": "1"}  # what is freed gets other bytes
        done = subprocess.run([result.executable], capture_output=True, text=True, timeout=30, env=scribbled)
        self.assertEqual((done.stdout.splitlines(), done.stderr, done.returncode), (expected, "", 0))
        return package.name

    def code(self, name: str) -> str:
        """The C of the main module of a package that `prints` built."""
        return "".join(path.read_text() for path in (self.folder / name / "build").rglob("*Main*.c"))

    def reports(self, source: str, expected: list[str]) -> None:
        result = build(self.package(source), self.folder / "store", check_only=True)
        self.assertEqual([each.replace("error ", "") for each in result.diagnostics], expected)


class Arrays(Programs):
    def test_a_constant_array_is_read_only_data_defined_once(self):
        source = """
public enum Suit { HEARTS, SPADES }
public struct Glyph { public i32 code; public f32 width; public Suit suit; }
public const i32[6] ZIGZAG = [0, 1, 8, 16, 9, 2];
public const Glyph[2] GLYPHS = [Glyph(32, 0.25, Suit.SPADES), Glyph(65, 0.5, Suit.HEARTS)];
public const Suit[2] SUITS = [Suit.SPADES, Suit.HEARTS];
public const bool[2] FLAGS = [true, false];
public const f32[2][3] TABLE = [[1, 2, 3], [4, 5, 6]];
public const i64 SCALE = 3;
public const i64[2] SCALED = [SCALE * 2, -SCALE];
public const i64[2] SAME = SCALED;
public const i64 LENGTH = ZIGZAG.length;
"""
        name = self.prints({"Tables.btrc": source, "Main.btrc": """
import Arrays1.Tables;

i32 at(i64 i) { return ZIGZAG[i]; }

@realtime i32 masked(i32 scan) { return ZIGZAG[scan & 3]; }

@realtime i32 byByte(u8 scan) { return ZIGZAG[scan & 5]; }

void main() {
	Console.print(f"{at(2)} {masked(-1)} {byByte(6)} {LENGTH} {ZIGZAG.length}");
	Console.print(f"{GLYPHS[1].code} {GLYPHS[0].width} {GLYPHS[0].suit == Suit.SPADES} {SUITS[1] == Suit.HEARTS}");
	Console.print(f"{FLAGS[0]} {TABLE[1][2]} {TABLE.length} {TABLE[0].length} {SAME[0]} {SAME[1]}");
	i32 total = 0;
	for each in ZIGZAG { total += each; }
	Console.print(f"{total}");
	try { Console.print(f"{at(6)}"); } catch (Error e) { Console.print(e.message()); }
	try { Console.print(f"{at(-1)}"); } catch (Error e) { Console.print(e.message()); }
}
"""}, ["8 16 9 6 6", "65 0.25 true true", "true 6 2 3 6 -3", "36", "index 6 out of range for length 6",
      "index -1 out of range for length 6"])
        written = [path.read_text(errors="replace") for path in (self.folder / "store" / "actions").rglob("*")
                   if path.is_file()]
        data = f"{name}__Tables__ZIGZAG = {name}__Tables__ZIGZAG__init;"
        self.assertTrue(any(f"{name}__Tables__ZIGZAG__init {{ {{ 0, 1, 8, 16, 9, 2 }} }}" in text for text in written))
        self.assertTrue(any(f'"definition":"const FixedArray__2__i32__0__6__0 {data}' in text for text in written))

    def test_an_array_is_a_value(self):
        self.prints("""
struct Digest { public u8[4] bytes; public i32 kind = 1; }

class Box { public Digest digest; public i32[3] numbers = [1, 2, 3]; public Box(Digest digest) { self.digest = digest; } }

void change(i32[3] values) { values[0] = 9; Console.print(f"{values[0]}"); }

i32[3] from(i32 a) { Console.print("from"); return [a, a + 1, a + 2]; }

i32 second(i32[2] values = [4, 5]) { return values[1]; }

const i64 TAPS = 4;

void main() {
	i32[3] n = [1, 2, 3];
	change(n);
	Console.print(f"{n[0]} {from(3)[1]} {from(1).length} {second()} {second([1, 2])}");
	Digest a = Digest([1, 2, 3, 4]);
	Digest b = a;
	Console.print(f"{a.bytes == b.bytes} {a == b}");
	b.bytes[2] = 9;
	Console.print(f"{a.bytes == b.bytes} {a == b} {a.bytes != b.bytes} {a.bytes[2]} {b.bytes[2]}");
	var box = Box(a);
	box.numbers[1] = 20;
	box.numbers[1] += 1;
	box.digest.bytes[0] = 5;
	Console.print(f"{box.numbers[1]} {box.digest.bytes[0]} {a.bytes[0]}");
	f32[2][3] m = [[1, 2, 3], [4, 5, 6]];
	m[1][2] = 60;
	i64 row = 1;
	for (i64 col = 0; col < m[0].length; col += 1) { m[row - 1][col + 0] += m[row][col]; }
	Console.print(f"{m[0][0]} {m[0][1]} {m[0][2]} {m[1] == [4, 5, 60]}");
	f32[TAPS] taps = [1, 2, 3, 4];
	var copy = taps;
	taps[3] = 0.5;
	Console.print(f"{taps[3]} {copy[3]}");
	i32[3]? maybe = [1, 2, 3];
	if (maybe != null) { Console.print(f"{maybe[1]}"); }
	maybe = null;
	Vector<i32[3]> many = [];
	many.push(n);
	many.push([4, 5, 6]);
	Console.print(f"{maybe == null} {many[1][2]} {many.length}");
	var add = (i32[3] v) => v[0] + v[2];
	Console.print(f"{add(n)}");
}
""", ["9", "from", "from", "1 4 3 5 2", "true true", "false false true 3 9", "21 5 1", "5 7 63 true", "0.5 4", "2",
      "true 6 2", "4"])

    def test_counted_elements_are_kept_and_released(self):
        self.prints("""
class Counter { public i64 live = 0; public Counter() {} }

class Node {
	public i32 id;
	Counter counter;
	public Node(i32 id, Counter counter) { self.id = id; self.counter = counter; counter.live += 1; }
	public ~Node() { self.counter.live -= 1; }
}

struct Pair { public Node[2] nodes; }

Node[2] make(Counter counter) { return [Node(1, counter), Node(2, counter)]; }

void main() {
	var counter = Counter();
	{
		Node[2] a = make(counter);
		Node[2] b = a;
		b[0] = Node(3, counter);
		Console.print(f"{a[0].id} {b[0].id} {b[1].id} {counter.live}");
		Pair p = Pair(b);
		p.nodes[1] = Node(4, counter);
		Pair q = p;
		q.nodes[0] = a[1];
		Console.print(f"{p.nodes[0].id} {p.nodes[1].id} {q.nodes[0].id} {counter.live}");
		string[2][2] grid = [["a", "b"], ["c", "d"]];
		grid[1][0] = "z";
		var copy = grid;
		copy[0] = ["x", "y"];
		Console.print(f"{grid[0][0]}{grid[1][0]}{copy[0][1]}");
		var closure = () => a[1].id;
		a[0].id = 77;
		Console.print(f"{closure()} {a[0].id}");
	}
	Console.print(f"{counter.live}");
}
""", ["1 3 2 3", "3 4 2 4", "azy", "2 77", "0"])

    def test_a_generic_function_and_class_take_any_length(self):
        self.prints("""
@realtime T sum<T : number, N : Number>(T[N] values) {
	T total = values[0];
	for (i64 i = 1; i < values.length; i += 1) { total += values[i]; }
	return total;
}

@realtime f32 all<N : Number>(f32[N] values) { f32 total = 0; for each in values { total += each; } return total; }

T[N] doubled<T : number, N : Number>(T[N] values) {
	T[N] made = values;
	for (i64 i = 0; i < values.length; i += 1) { made[i] += values[i]; }
	return made;
}

class Ring<T, N : Number> {
	public T[N] slots;
	i64 count = 0;
	public Ring(T[N] first) { self.slots = first; }
	public void push(T value) { self.slots[self.count % self.slots.length] = value; self.count += 1; }
}

void main() {
	i32[3] a = [1, 2, 3];
	f64[2] b = [1.5, 2.5];
	f32[2] c = [1, 2];
	Console.print(f"{sum(a)} {sum(b)} {all(c)} {doubled(a)[2]}");
	var ring = Ring(a);
	ring.push(9);
	Console.print(f"{ring.slots[0]} {ring.slots.length}");
}
""", ["6 4 3 6", "9 3"])

    def test_a_program_with_a_mistake_is_told_what_is_wrong(self):
        self.reports("""const i32[64] ZIGZAG = [0, 1, 8, 16, 9, 2];
const i32[2] PAIR = [1, 2];
const i32[2] SWAPPED = [PAIR[1], PAIR[0]];
const i32 FIRST = PAIR[0];
const i32[1] INDIRECT = [FIRST];
void a() { PAIR[1] = 5; }
void b() { i32 x = PAIR[2]; }
void c() { u8[2] small = [0, 0]; u8[4] big = small; }
void d() { i32[0] none = []; }
void e() { i32[2.5] half = [1, 2]; }
void f() { i32[COUNT] n = [1, 2]; }
void g() { i32[PAIR] n = [1, 2]; }
void h() { i32[2] n = [1, 2]; Console.print(f"{n.size}"); }
void i() { i32[2] n = 3; }
void j() { Vector<i32> v = [1, 2]; i32[2] n = v; }
void k() { i32[2] n = [1, 2]; Vector<i32> v = n; }
@realtime i32 l(i64 at) { return PAIR[at]; }
void m() { i32[i32] n = [1, 2]; }
struct S { i32[2] v; }
void n() { S x = S([1, 2, 3]); }
void o() { S x = S([1, 2]); x.v[-1] = 1; }
@realtime i32 p<N : Number>(i32[N] values) { return values[1]; }
void main() {}
void q() { i32[2] n = [1, 2]; Console.print(n.push(4)); }
const f16[2] HALVES = [1, 2.5];
const string[1] NAMES = ["a"];
""", ["Main.btrc:1:24: E0103: 6 elements given, 64 needed",
      f"Main.btrc:3:29: {STORED}",
      f"Main.btrc:5:26: {STORED}",
      "Main.btrc:6:12: E0108: 'PAIR' is a constant, so it can't be assigned",
      "Main.btrc:7:25: E0142: index 2 is out of range for length 2",
      "Main.btrc:8:46: E0103: expected u8[4], found u8[2]",
      "Main.btrc:9:15: E0102: a length is a whole number from 1, not 0",
      f"Main.btrc:10:15: {LENGTH}",
      f"Main.btrc:11:15: {LENGTH}, not 'COUNT'",
      f"Main.btrc:12:15: {LENGTH}, not 'PAIR'",
      "Main.btrc:13:50: E0101: 'i32[2]' has no member 'size'",
      "Main.btrc:14:23: E0103: expected i32[2], found a number",
      "Main.btrc:15:47: E0103: expected i32[2], found Vector<i32>",
      "Main.btrc:16:47: E0103: expected Vector<i32>, found i32[2]",
      f"Main.btrc:17:38: {UNPROVEN}",
      f"Main.btrc:18:15: {LENGTH}, not 'i32'",
      "Main.btrc:20:20: E0103: 3 elements given, 2 needed",
      "Main.btrc:21:33: E0142: index -1 is out of range for length 2",
      f"Main.btrc:22:59: {UNPROVEN}",
      "Main.btrc:24:47: E0101: 'i32[2]' has no member 'push'",
      "Main.btrc:25:23: E0118: this value is stored in the program, and 'f16[2]' can't be",
      "Main.btrc:26:25: E0118: this value is stored in the program, and 'string[1]' can't be"])

    def test_two_elements_in_one_expression_are_each_checked(self):
        """The first one is found in a statement of its own, since the check of the second can throw."""
        self.prints("""class Rows { u64[8] stream = [3; 8]; u64 pair(i64 at) { return self.stream[at] ^ self.stream[at + 1]; } }
void main() { Console.print(Rows().pair(2)); try { Rows().pair(7); } catch (IndexError e) { Console.print(e.index); } }
""", ["0", "8"])

    def test_a_write_arrives_in_the_array_that_the_program_names(self):
        """An index that is checked is found in a statement of its own. The array must not be, or a copy is written to."""
        self.prints("""class Ring {
	static i64[4] kept = [0; 4];
	static i64 count = 0;
	i64[4] own = [0; 4];
}
void main() {
	Ring.kept[Ring.count] = 5;
	Console.print(Ring.kept[0]);
	Ring.count = 2;
	Ring ring = Ring();
	ring.own[Ring.count] = 8;
	Console.print(ring.own[2]);
}
""", ["5", "8"])
        self.prints("""import Library.Core.MemoryRange;
struct Cell { public i64 n = 0; public i64[3] parts = [0; 3]; public @mut void add(i64 by) { self.n += by; } }
struct Bank { public i64[4] taps = [0; 4]; public Cell[3] cells = [Cell(); 3]; public i64[2][3] rows = [[0; 3]; 2];
	public @mut void set(i64 at, i64 value) { self.taps[at] = value; self.rows[at - 1][at] = value; self.cells[at].n = value; }
}
class Box { public Bank bank = Bank(); public i64[4] own = [0; 4]; public static i64[4] kept = [0; 4]; public static i64 at = 0; public Box() {} }
class Holder { public Box box = Box(); public Vector<Bank> banks = [Bank(), Bank()]; public Holder() {}
	public i64 next(i64 by) { Box.at += by; return Box.at; }
	public i64 replace() { self.box = Box(); self.box.own[3] = 33; return 3; }
}
i64 two() { return 2; }
void put(MemoryRange<i64> range, i64 value) { range[two()] = value; }
void main() {
	Holder h = Holder(); Box b = h.box; Box.at = 2;
	Box.kept[Box.at] = 5; Box.kept[Box.at] += 2; Box.kept[Box.at] *= 10;
	Console.print(f"static {Box.kept[2]} {Box.kept[two()]}");
	b.own[Box.at] = 8; b.own[Box.at] += 1; h.box.own[Box.at - 1] = 4;
	Console.print(f"object {b.own[1]} {b.own[2]}");
	b.bank.taps[Box.at] = 3; h.box.bank.taps[Box.at] += 4; h.box.bank.set(two(), 6);
	Console.print(f"struct {b.bank.taps[2]} {b.bank.rows[1][2]} {b.bank.cells[2].n}");
	b.bank.rows[Box.at - 1][Box.at] = 11; b.bank.rows[Box.at - 1][Box.at - 2] += 12;
	Console.print(f"rows {b.bank.rows[1][2]} {b.bank.rows[1][0]}");
	b.bank.cells[Box.at].n = 21; b.bank.cells[two()].add(two()); b.bank.cells[two()].parts[Box.at] = 9;
	Console.print(f"cells {b.bank.cells[2].n} {b.bank.cells[2].parts[2]}");
	h.banks[1].taps[Box.at] = 31; h.banks[Box.at - 1].taps[Box.at] += 1; h.banks[1].cells[two()].add(5); h.banks[1].rows[1][two()] = 7;
	Console.print(f"list {h.banks[1].taps[2]} {h.banks[1].cells[2].n} {h.banks[1].rows[1][2]}");
	Bank local = Bank(); local.taps[Box.at] = 41; local.taps[Box.at] += 1; local.rows[two() - 1][Box.at] = 2; local.cells[Box.at].n += 3;
	Console.print(f"local {local.taps[2]} {local.rows[1][2]} {local.cells[2].n}");
	put(@memoryRange(b.own), 51); MemoryRange<i64> range = @memoryRange(b.own); range[Box.at - 2] = 52;
	Console.print(f"range {b.own[2]} {b.own[0]}");
	i64[4] shared = [0; 4]; Function<void()> change = () => { shared[Box.at] = 61; shared[Box.at + 1] += 1; }; change();
	Console.print(f"closure {shared[2]} {shared[3]}");
	Box.at = 0; b.own = [1, 2, 3, 4];
	Console.print(f"order {b.own[h.next(1)] + b.own[h.next(1)] * 10} {Box.at}");
	Box.at = 0; b.own[h.next(1)] = h.next(1);
	Console.print(f"order {b.own[1]} {b.own[2]}");
	Box.at = 0; i64 at = h.next(1); b.own[at] += h.next(1); b.bank.cells[h.next(-2)].add(h.next(2));
	Console.print(f"order {b.own[1]} {b.bank.cells[0].n}");
	i64 old = h.box.own[h.replace()]; h.box.own[h.replace()] = 9;
	Console.print(f"replaced {old} {h.box.own[3]}");
	try { b.own[Box.at + 7] = 1; } catch (IndexError e) { Console.print(f"caught {e.index}"); }
}
""", ["static 70 70", "object 4 9", "struct 6 6 6", "rows 11 12", "cells 23 9", "list 32 5 7", "local 42 2 3",
      "range 51 52", "closure 61 1", "order 32 2", "order 2 3", "order 4 2", "replaced 4 33", "caught 9"])

    def test_what_a_place_is_found_with_runs_in_the_order_that_it_is_written_in(self):
        self.prints("""struct Cell { public i64 n = 0; public @mut void add(i64 by) { self.n += by; } }
class Ring {
	static i64[4] kept = [0; 4];
	static i64 count = 0;
	i64[4] own = [0; 4];
	i64[2][3] grid = [[0; 3]; 2];
	Cell[3] cells = [Cell(); 3];
	Ring? next = null;
	static i64 step() { Ring.count += 1; return Ring.count; }
}
class Box { Ring ring = Ring(); void swap() { self.ring = Ring(); } i64 other() { self.swap(); return 1; } }
void main() {
	Ring.kept[Ring.count] = 5;
	Console.print(Ring.kept[0]);
	Ring.count = 2;
	Ring ring = Ring();
	ring.own[Ring.count] = 8;
	Console.print(ring.own[2]);
	ring.own[Ring.count] += 2;
	Ring.count = 0;
	i64 at = Ring.step();
	ring.own[at] += Ring.step();
	Console.print(f"{ring.own[1]} {ring.own[2]} {Ring.count}");
	Ring.count = 0;
	ring.grid[Ring.step()][Ring.step() - 1] = Ring.step();
	Console.print(f"{ring.grid[1][1]} {Ring.count}");
	Ring.count = 0;
	ring.cells[Ring.step()].add(Ring.step());
	Console.print(f"{ring.cells[1].n} {ring.cells[0].n}");
	Ring.count = 0;
	Console.print(ring.own[Ring.step()] + ring.own[Ring.step()]);
	i64[3] here = [1, 2, 3];
	Ring.count = 0;
	here[Ring.step()] = here[Ring.step()];
	Console.print(f"{here[0]} {here[1]} {here[2]}");
	Box box = Box();
	Ring old = box.ring;
	box.ring.own[box.other()] = 9;
	Console.print(f"{old.own[1]} {box.ring.own[1]}");
}
""", ["5", "8", "2 10 2", "3 3", "2 0", "12", "1 3 3", "9 0"])

    def test_a_struct_with_arrays_has_the_same_layout_in_c_and_on_a_gpu(self):
        package = self.package(STRUCTS + """
void main() {
	Cell c = Cell([1, 2, 3], 4);
	Scene s = Scene([1, 2, 3, 4], [Light(f32x3(1, 2, 3)), Light(f32x3(1, 2, 3))],
		[f32x3(1, 2, 3), f32x3(1, 2, 3), f32x3(1, 2, 3)], [[1, 2, 3], [4, 5, 6]]);
	Console.print(f"{@sizeOf<Scene>()} {@alignOf<Scene>()} {@sizeOf<Cell>()} {@sizeOf<f32[2][3]>()} {c.tag} {s.count}");
}
""")
        result = build(package, self.folder / "store")
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(subprocess.check_output([result.executable], text=True, timeout=30), "160 16 64 24 4 0\n")
        source = next(package.rglob("*Main*.c")).read_text() + "\n#include <stddef.h>\n"
        for field, offset in (("weights", 0), ("lights", 16), ("points", 80), ("rows", 128), ("count", 152)):
            source += f'_Static_assert(offsetof({package.name}__Main__Scene, {field}) == {offset}, "{field}");\n'
        done = subprocess.run(["cc", "-std=c11", "-pedantic-errors", "-fsyntax-only", "-x", "c", "-"], input=source,
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        kernels = make_package(self.folder, "Kernels", {"Main.btrc": KERNEL}, use_core=False)
        made = {}
        for target in ("metal", "wgsl"):
            result = build(kernels, self.folder / "store", target=target)
            self.assertEqual(result.diagnostics, [], target)
            made[target] = result.outputs[0]
        for line in ("@align(16) @size(16) weights: array<f32, 4>,", "@align(16) @size(64) lights: array<",
                     "@align(16) @size(48) points: array<vec3<f32>, 3>,", "@size(24) rows: array<array<f32, 3>, 2>,"):
            self.assertIn(line, Path(made["wgsl"]).read_text())
        metal = Path(made["metal"]).read_text()  # a constant is stored once
        self.assertRegex(metal, r"\nconstant \w+ Kernels_qMain_qZIGZAG = \w+\{ \{ 0, 1, 8, 16, 9, 2 \} \};\n")
        self.assertRegex(metal, r"\nconstant \w+ Kernels_qMain_qTables_qTURN = ")
        verify_metal_live(made["metal"])
        if (naga := find_oracle("/nix/store/*naga*/bin/naga")) and not in_sandbox():
            done = subprocess.run([naga, made["wgsl"]], capture_output=True, text=True, timeout=30)
            self.assertEqual(done.returncode, 0, done.stderr)
        [made] = verify_ptx_files(build(kernels, self.folder / "store", target="ptx").outputs).values()
        self.assertRegex(made["text"], r"\n\.global \.align 4 \.b32 %\w+\[6\] = \{0, 1, 8, 16, 9, 2\};\n")  # and here
        [made] = verify_dxil_files(build(kernels, self.folder / "store", target="dxil").outputs).values()
        if made["ir"]:  # a constant is stored once here too
            self.assertIn(" constant [6 x i32] [i32 0, i32 1, i32 8, i32 16, i32 9, i32 2]", made["ir"])
        made = build(kernels, self.folder / "store", target="spirv")
        self.assertEqual(made.diagnostics, [])
        verify_spirv(Path(made.outputs[0]).read_bytes())
        if (tool := find_oracle("/nix/store/*spirv-tools*/bin/spirv-val")) and not in_sandbox():
            done = subprocess.run([tool, "--target-env", "vulkan1.2", made.outputs[0]], capture_output=True, text=True, timeout=30)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_a_package_with_no_prelude_has_arrays_where_one_is_expected(self):
        package = make_package(self.folder, "Bare", {"Main.btrc": """void main() {
	i32[2] n = [1, 2];
	i32 total = 0;
	for each in n { total += each + n[1]; }
	Console.print(total);
}
"""}, use_core=False)
        result = build(package, self.folder / "store")
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(subprocess.check_output([result.executable], text=True, timeout=30), "7\n")
        package = make_package(self.folder, "Unknown", {"Main.btrc": """void a() { var n = [i32(1), 2]; }
i32 b(i32[2] m, i64 at) { return m[at]; }
void main() {}
"""}, use_core=False)
        self.assertEqual(build(package, self.folder / "store").diagnostics, [
            "Main.btrc:1:20: error E0133: 'Vector' is needed here, and no prelude of this package declares it",
            "Main.btrc:2:36: error E0133: this index isn't proven to be in range: compare it with the length (for a check, "
            "'Error' is needed here, and no prelude of this package declares it)"])

    def test_one_value_for_each_element(self):
        self.prints("""class Counter { public i64 live = 0; public Counter() {} }

class Node {
	Counter counter;
	public Node(Counter counter) { self.counter = counter; counter.live += 1; }
	public ~Node() { self.counter.live -= 1; }
}

struct Filter { public f32[8] taps = [0.5; 8]; public i32[2][3] grid = [[7; 3]; 2]; }
const i32 SIZE = 4;

void nodes(Counter counter) {
	Node[3] all = [Node(counter); 3];
	Console.print(f"{counter.live}");
	all[1] = Node(counter);
	Console.print(f"{counter.live}");
}

void main() {
	f32[8] taps = [0.0; 8];
	taps[3] = 0.5;
	i32[SIZE] sizes = [SIZE; SIZE];
	Filter f = Filter();
	Console.print(f"{taps[2]} {taps[3]} {taps.length} {f.taps[7]} {f.grid[1][2]} {sizes[3]}");
	string[2] names = ["a" + "b"; 2];
	names[0] = "c";
	Console.print(f"{names[0]} {names[1]}");
	var counter = Counter();
	nodes(counter);
	Console.print(f"{counter.live}");
}
""", ["0 0.5 8 0.5 7 4", "c ab", "1", "2", "0"])
        self.reports("""void other() { i32[4] made = [0; 5]; }
void text() { i32[4] made = ["s"; 4]; }
void main() {}
""", ["Main.btrc:1:30: E0103: 5 elements given, 4 needed", "Main.btrc:2:29: E0103: expected i32[4], found string[4]"])

    def test_a_large_array_of_equal_elements_is_made_in_its_place(self):
        """In a build without optimization too, where each array on the stack takes its size there."""
        name = self.prints("""class Node { public static i64 live = 0; public Node() { Node.live += 1; } ~Node() { Node.live -= 1; } }
class Big {
	public f32[4194304] samples = [0.5; 4194304];
	public Node[3] nodes = [Node(); 3];
	public i32[2][3] rows = [[7; 3]; 2];
	public Big() {}
	public void clear() { self.samples = [self.samples[1] * 3; 4194304]; self.nodes = [Node(); 3]; }
}
i64 next(Big big) { big.rows[1][0] += 1; return big.rows[1][0] - 7; }

void use() {
	Big big = Big();
	Console.print(f"{big.samples[4194303]} {big.rows[1][2]} {Node.live}");
	big.clear();
	big.rows[next(big)] = [9; 3];
	Console.print(f"{big.samples[4194303]} {big.rows[1][0]} {big.rows[0][0]} {Node.live}");
}

void main() { use(); Console.print(Node.live); }
""", ["0.5 7 1", "1.5 9 7 1", "0"])
        self.assertIn("self->samples = *btrc__fill__into__FixedArray__2__f32__0__4194304__0(&self->samples, ", self.code(name))

    def test_an_array_that_replaces_objects_ends_them_after_it_is_made(self):
        self.prints("""class Node {
	public i32 id;
	public Node(i32 id) { self.id = id; Console.print(id); }
	~Node() { Console.print(-self.id); }
}
class Pair { public Node[2] nodes; public Pair(Node first) { self.nodes = [first; 2]; } }
void main() {
	Pair pair = Pair(Node(1));
	pair.nodes = [Node(2); 2];
	pair.nodes = [pair.nodes[0]; 2];
	Console.print(pair.nodes[1].id);
	Node[2] local = [Node(3); 2];
	local = [Node(4); 2];
	Console.print("end");
}
""", ["1", "2", "-1", "2", "3", "4", "-3", "end", "-4", "-2"])

    def test_a_constant_with_one_value_for_each_element(self):
        self.prints("""const i32 COUNT = 3;
struct P { public i32 x; public f32[2] y; }
const i32[8] ZERO = [0; 8];
const f32[COUNT] HALF = [0.5; COUNT];
const P[2] POINTS = [P(4, [0.25; 2]); 2];
const u8[2][3] ROWS = [[7; 3]; 2];
class Pool { public static const i32[4] FOURS = [4; 4]; public static i32[2] counts = [COUNT; 2]; }
void main() {
	Pool.counts[1] += 1;
	i32[2] local = [6; 2];
	Console.print(f"{ZERO[7]} {ZERO.length} {HALF[2]} {POINTS[1].x} {POINTS[1].y[1]} {ROWS[1][2]} {Pool.FOURS[3]} {Pool.counts[0]} {Pool.counts[1]} {local[1]}");
}
""", ["0 8 0.5 4 0.25 7 4 3 4 6"])
        self.reports("""i32 two() { return 2; }
const i32[2] CALLED = [two(); 2];
void main() {}
""", ["Main.btrc:2:24: E0118: the value of a module's constant is made of numbers, operators and other constants"])

    def test_a_loop_over_numbers_with_no_type_is_refused(self):
        self.reports("""void main() { for each in [3, 4] { } }
""", ["Main.btrc:1:27: E0104: can't infer which type this is"])

    def test_a_loop_up_to_a_length_needs_no_check(self):
        """A counter that is compared with a constant can't wrap, whatever its type is. One that is compared with
        a Vector's length can, if it is narrower."""
        self.prints("""const i32[8] REVERSED = [0, 4, 2, 6, 1, 5, 3, 7];
struct Frame { public f32[8] samples; }

@realtime Frame reordered(Frame frame) {
	Frame made = frame;
	for (i32 i = 0; i < REVERSED.length; i += 1) { made.samples[i] = frame.samples[REVERSED[i] & 7]; }
	return made;
}

@realtime f32 sum(f32[8] values) {
	f32 total = 0;
	for (u8 i = 0; i <= 7; i += 1) { total += values[i]; }
	for (i64 i = 0; i < values.length; i += 1) { total += values[i]; }
	return total;
}

void main() {
	Frame made = reordered(Frame([0, 1, 2, 3, 4, 5, 6, 7]));
	Console.print(f"{made.samples[1]} {made.samples[6]} {sum(made.samples)}");
}
""", ["4 3 56"])
        self.reports("""@realtime f32 past(f32[8] values) {
	f32 total = 0;
	for (i32 i = 0; i <= values.length; i += 1) { total += values[i]; }
	return total;
}

@realtime i32 all(Vector<i32> values) {
	i32 total = 0;
	for (i32 i = 0; i < values.length; i += 1) { total += values[i]; }
	return total;
}
void main() {}
""", [f"Main.btrc:3:63: {UNPROVEN}",
      "Main.btrc:9:62: E0136: 'all' forbids 'throws', reached 'throws' via all > Vector.operator []",
      "Main.btrc:9:62: E0136: 'all' forbids 'allocates', reached 'allocates' via all > Vector.operator []"])

    def test_a_loop_over_a_constant_copies_nothing(self):
        name = self.prints("""struct Span { public i32 first; public i32 last; public i32 value; }
const Span[3] SPANS = [Span(1, 5, 10), Span(7, 9, 20), Span(12, 30, 40)];
i32 lookup(i32 at) {
	for span in SPANS {
		if (at >= span.first && at <= span.last) { return span.value; }
	}
	return 0;
}
class Holder { public i32[3] items = [1, 2, 3]; }
i32[2] made() { Console.print("made"); return [8, 9]; }
void main() {
	Console.print(f"{lookup(3)} {lookup(6)} {lookup(29)}");
	i32[3] own = [1, 2, 3];
	i32 sum = 0;
	for each in own { own[2] = 10; sum += each; }
	for each in made() { sum += each; }
	for each in Holder().items { sum += each; }
	Holder h = Holder();
	for each in h.items { for each in own { sum += each; } sum += each; }
	Console.print(f"{sum}");
}
""", ["10 0 40", "made", "74"])
        code = self.code(name)
        self.assertIn(f"{name}__Main__Span span = {name}__Main__SPANS.items[index];", code)
        self.assertNotIn(f"= {name}__Main__SPANS;", code)

    def test_static_arrays_of_a_type(self):
        self.prints("""struct At { public i32 x; public i32 y = 0; }

struct Tables { public static const i32[3] ORDER = [2, 0, 1]; public static i32[2] counts = [1, 2]; public i32 x; }

class Holder {
	public static const At[2] PLACES = [At(1, 2), At(3, 4)];
	public static const i32[2][2] GRID = [[1, 2], [3, 4]];
	public static f32[2] scale = [1, 2];
}

void main() {
	Tables.counts[1] = 7;
	Holder.scale[0] = 0.5;
	i32 sum = 0;
	for each in Tables.ORDER { sum += each; }
	Console.print(f"{Tables.ORDER.length} {sum} {Tables.counts[1]} {Holder.scale[0]} {Holder.scale[1]}");
	Console.print(f"{Holder.PLACES[1].y} {Holder.GRID[1][0]} {Holder.PLACES == Holder.PLACES}");
}
""", ["3 3 7 0.5 2", "4 3 true"])
        why = "E0118: the value of a module's constant is made of numbers, operators and other constants"
        self.reports("""class Holder { public static const u8[4] KEYS = [1, 2, 3, 4]; }
class Halves { public static const f16[2] HALVES = [1, 2]; }
void main() { Holder.KEYS[0] = 1; }
""", [f"Main.btrc:2:52: {why}", "Main.btrc:3:21: E0108: 'KEYS' is a constant, so it can't be assigned"])

    def test_a_table_keeps_its_lines(self):
        table = "const i32[5] CODES = [\n\t1, 2, 3,\n\t4, 5\n];\n"
        grid = "void main() {\n\tf32[2][2] made = [\n\t\t[1, 0],\n\t\t[0, 1]\n\t];\n}\n"
        language = jobs.language({"language": str(ROOT / "spec"), "identity": ""})
        for source, expected in (
                (table, table), (grid, grid),
                ("struct Grid { public f32[1][2][3] at; public Vector<i32[4][5]>[2] rows; }\n",
                 "struct Grid {\n\tpublic f32[1][2][3] at;\n\tpublic Vector<i32[4][5]>[2] rows;\n}\n"),
                ("const i32[5] CODES = [\n1,2, 3,\n    4,5];\n", table),
                ("const i32[3] CODES = [1,\n\t2, 3];\n", "const i32[3] CODES = [1, 2, 3];\n")):
            self.assertEqual(format_source(source, language), expected)


class Lengths(Programs):
    """A length is worked out from numbers, constants and the steps between them."""

    def test_a_length_is_worked_out(self):
        files = {"Sizes.btrc": """public const i32 HALF = 16;
public const i64 FULL = HALF * 2;
""", "Main.btrc": """import Arrays1.Sizes;

const i32 BIG = (1 << 4) - 4 * (HALF - 15);
const f32[HALF * 2] WINDOW = [0.5; FULL];
class Filter { public static const i32 TAPS = HALF - 12; public f32[Filter.TAPS * 2] taps = [1; Filter.TAPS * 2]; }
struct Page { public u8[4 * 1024] bytes = [7; 4 * 1024]; }
class Ring<T, N : Number> {
	public T[N + 1] items;
	public Ring(T zero) { self.items = [zero; N + 1]; }
	public i64 room { get => self.items.length; }
}

f32[FULL] window() { return WINDOW; }

T[N * 2] twice<T : number, N : Number>(T[N] once) {
	T[N * 2] made = [once[0]; N * 2];
	for (i64 i = 0; i < once.length; i += 1) { made[i] = once[i]; made[i + once.length] = once[i]; }
	return made;
}

void main() {
	f32[HALF / 2 + 1] bins = [0; 9];
	i32[Filter.TAPS] taps = [1, 2, 3, 4];
	i32[8] both = twice(taps);
	var ring = Ring<i32, HALF>(3);
	Ring<Ring<i32, 2>, 0x3> rings = Ring<Ring<i32, 2>, 3>(Ring<i32, 2>(8));
	u8['a' - 'A'] letters = [1; 32];
	Console.print(f"{bins.length} {window().length} {Filter().taps.length} {Page().bytes.length} {BIG}");
	Console.print(f"{both[7]} {ring.room} {ring.items[HALF]} {rings.items[3].items[2]} {letters.length}");
}
"""}
        name = self.prints(files, ["9 32 8 4096 12", "4 17 3 8 32"])
        files["Sizes.btrc"] = files["Sizes.btrc"].replace("16", "20")  # what uses it is made again
        for file, text in files.items():
            (self.folder / name / file).write_text(text.replace("return WINDOW", "return WINDOW "))
        result = build(self.folder / name, self.folder / "store")
        self.assertEqual(result.diagnostics, ["Main.btrc:22:27: error E0103: 9 elements given, 11 needed"])

    def test_the_length_of_a_list(self):
        self.prints("""T sum<T : number, N : Number>(T[N] values) { T total = 0; for each in values { total += each; } return total; }
i64 rows<N : Number, M : Number>(i32[N][M] table) { return table.length * 10 + table[0].length; }
i64 same<N : Number>(i32[N] a, i32[N] b) { return a.length; }
class Ring<T, N : Number> { public T[N] items; public Ring(T[N] items) { self.items = items; } }

void main() {
	i32[3] three = [1, 2, 3];
	u8 small = sum([u8(1), 2]);
	Console.print(f"{sum([i32(1), 2, 3])} {sum([f64(1.5), 2.0])} {sum([i32(4); 5])} {small}");
	Console.print(f"{rows([[1, 2], [3, 4], [5, 6]])} {same([1, 2], [3, 4])} {same(three, [4, 5, 6])}");
	Console.print(f"{Ring([i32(1), 2, 3, 4]).items.length}");
}
""", ["6 3.5 20 3", "32 2 3", "4"])
        self.reports("""T sum<T : number, N : Number>(T[N] values) { return values[0]; }
i64 same<N : Number>(i32[N] a, i32[N] b) { return a.length; }
void main() { same([1, 2], [3]); }
void a() { sum([]); }
void b() { sum(["a"]); }
void c() { i32[2] x = [1, 2]; same(x, [3]); }
void d() { Vector<i32> v = [1]; sum(v); }
""", ["Main.btrc:3:28: E0103: 1 element given, 2 needed",
      "Main.btrc:4:12: E0104: can't infer which type this is",
      "Main.btrc:5:16: E0103: expected a number, found string",
      "Main.btrc:6:39: E0103: 1 element given, 2 needed",
      "Main.btrc:7:37: E0103: expected an array, found Vector<i32>"])

    def test_what_is_no_length(self):
        self.reports("""const u8 SMALL = 200;
const u8 WRAPS = SMALL + SMALL;
const f32 GAIN = 2.0;
const i32 LOOP = POOL;
const i32 POOL = LOOP;
i32 four() { return 4; }
class Ring<T, N : Number> { public T[N] items; public Ring(T zero) { self.items = [zero; N]; } }
void a() { i32 count = 3; f32[count] n = [0; 3]; }
void b() { const i32 count = 3; f32[count + 1] n = [0; 4]; }
void c() { f32[GAIN] n = [0; 2]; }
void d() { f32[LOOP] n = [0; 2]; }
void e() { f32[four()] n = [0; 4]; }
void f() { f32[4 / 0] n = [0; 4]; }
void g() { f32[3 - 3] n = [0; 4]; }
void h() { f32[-4] n = [0; 4]; }
void i() { f32[WRAPS] n = [0; 144]; }
void j() { f32[Nope.X] n = [0; 4]; }
void k() { i32 n = 4; f32[4] m = [0; n]; }
void l() { f32[8] n = [0; 4]; }
void m() { Ring<i32, 0> n = Ring<i32, 0>(1); }
void n() { Ring<i32, 2> n = Ring<i32, 3>(1); }
void o() { Ring<i32, i32> n = Ring<i32, 2>(1); }
void p() { Vector<4> n = []; }
T[N * 2 + 1] q<T, N : Number>(T[N] n) { return n; }
void main() {}
""", [f"Main.btrc:8:30: {LENGTH}, not 'count'",
      f"Main.btrc:9:36: {LENGTH}, not 'count'",
      f"Main.btrc:10:15: {LENGTH}, not 'GAIN'",
      f"Main.btrc:11:15: {LENGTH}, not 'LOOP'",
      f"Main.btrc:12:15: {LENGTH}",
      "Main.btrc:13:15: E0102: a length is a whole number from 1, not 4 / 0",
      "Main.btrc:14:15: E0102: a length is a whole number from 1, not 0",
      "Main.btrc:15:15: E0102: a length is a whole number from 1, not -4",
      f"Main.btrc:16:15: {LENGTH}, not 'WRAPS'",
      f"Main.btrc:17:15: {LENGTH}, not 'X'",
      f"Main.btrc:18:38: {LENGTH}, not 'n'",
      "Main.btrc:19:23: E0103: 4 elements given, 8 needed",
      "Main.btrc:20:12: E0102: a length is a whole number from 1, not 0",
      "Main.btrc:21:29: E0103: expected Ring<i32, 2>, found Ring<i32, 3>",
      f"Main.btrc:22:12: {LENGTH}, not 'i32'",
      "Main.btrc:23:12: E0102: 'Vector<4>' is no type: it takes a type, not 4",
      "Main.btrc:24:48: E0103: expected T[(N * 2) + 1], found T[N]"])

    def test_an_index_and_a_length_from_the_same_constants(self):
        name = self.prints("""const i32[8] TABLE = [1, 2, 3, 4, 5, 6, 7, 8];
const i32 HALF = 4;
const i32 MASK = HALF * 2 - 1;

@realtime i32 at(i32 scan) { return TABLE[MASK] + TABLE[scan & MASK] + TABLE[scan & (HALF * 2 - 1)]; }

void main() { Console.print(at(100)); }
""", ["18"])
        self.assertNotIn("checkedIndex", self.code(name))


class Checks(Programs):
    """An index that isn't proven to be in range is checked once, before what it is for."""

    def test_a_check_in_a_condition_says_nothing_about_what_follows_a_loop(self):
        self.prints("""import Library.Core.Error;

void after(i32[4] a) {
	i32 i = 0;
	while (a[i] != 9) { i = 50; break; }
	Console.print(i < 4 ? "less than 4" : f"{i}");
	a[i] = 77;
}

void step(i32[4] a) {
	i32 n = 0;
	for (i32 i = 0; a[i] != 9; a[i] = 9) { i = 5000; n += 1; if (n > 2) { break; } }
}

void cleared(Vector<i32> v) {
	i64 i = 3;
	while (v[i] != 9) { v.clear(); break; }
	Console.print(f"{v[i]}");
}

void main() {
	try { after([1, 2, 3, 4]); } catch (IndexError e) { Console.print(e.message()); }
	try { step([1, 2, 3, 4]); } catch (IndexError e) { Console.print(e.message()); }
	try { cleared([1, 2, 3, 4]); } catch (IndexError e) { Console.print(e.message()); }
}
""", ["50", "index 50 out of range for length 4", "index 5000 out of range for length 4",
      "index 3 out of range for length 0"])

    def test_a_changed_element_is_checked_once(self):
        name = self.prints("""class Ring {
	public i32[4] slots = [0, 1, 0, 0];
	public string[2] names = ["a", "b"];
	public i32 at = 1;
	public void hit() { self.slots[self.at] += 2; }
	public void name() { self.names[self.at] += "x"; }
}

void main() {
	var ring = Ring();
	ring.hit();
	ring.hit();
	ring.name();
	i32[2][3] rows = [[1, 2, 3], [4, 5, 6]];
	i32 at = 0;
	var next = () => { at += 1; };
	next();
	rows[at][at] += 10;
	Console.print(f"{ring.slots[1]} {ring.names[1]} {rows[1][1]}");
}
""", ["5 bx 15"])
        text = self.code(name)
        hit = text[text.index("Ring__hit__direct__(void *self__) {"):]
        self.assertEqual(hit[:hit.index("\n}")].count("self->at"), 1)

    def test_an_index_that_never_runs_is_no_error(self):
        self.prints("""import Library.Core.Error;

const i32 TAPS = 1;

T sum<T : number, N : Number>(T[N] values) {
	T total = values[0];
	for (i64 i = 1; i < values.length; i += 1) { total += values[i]; }
	return total;
}

i32 third<N : Number>(i32[N] a) { return a[2]; }

void main() {
	i32[1] one = [4];
	i32[2] two = [1, 2];
	i32[3] three = [1, 2, 3];
	i32[TAPS] taps = [7];
	for (i32 i = 1; i < TAPS; i += 1) { taps[i] = 1; }
	bool equal = two.length > 2 && two[2] == 3;
	Console.print(f"{sum(one)} {sum(two)} {taps[0]} {equal} {third(three)}");
	try { Console.print(f"{third(two)}"); } catch (IndexError e) { Console.print(e.message()); }
}
""", ["4 3 7 false 3", "index 2 out of range for length 2"])


class Sizes(Programs):
    """A large array is part of an object or a constant, never on a thread's stack."""

    def test_an_array_too_large_for_the_stack_or_for_any_place(self):
        advice = "16384 is the most on the stack: put it in an object's field, or use a MemoryRange"
        self.reports("""struct Page { public string[1000] names = [""; 1000]; public f32[60][40] rows = [[0.0; 40]; 60]; }
Page make() { return Page(); }
void show(Page page) {}
void main() {
	f32[4096] fine = [0.0; 4096];
	f32[4097] taps = [fine[0]; 4097];
	show(make());
}
""", [f"Main.btrc:2:6: E0103: 'make' takes 17600 bytes, and {advice}",
      f"Main.btrc:3:16: E0103: 'page' takes 17600 bytes, and {advice}",
      f"Main.btrc:6:12: E0103: 'taps' takes 16388 bytes, and {advice}"])
        self.reports("""class Big { public f32[536870912] taps = [0.0; 536870912]; public f64[268435455] fine = [0.0; 268435455]; }
class Rows { public u8[4294967296][4294967296] all = [[0; 4294967296]; 4294967296]; }
void main() {}
""", ["Main.btrc:1:35: E0103: 'taps' takes 2147483648 bytes, and 2147483647 is the most a type can have",
      "Main.btrc:2:48: E0103: 'all' takes 18446744073709551616 bytes, and 2147483647 is the most a type can have"])

    def test_how_much_an_enum_and_an_empty_struct_take(self):
        self.prints("""enum Color { red, green }
enum Tag : u8 { a, b }
enum Shape { one(i32[3000] points), other(i32[3000] points), none }
void main() {
	Color[4096] colors = [Color.green; 4096];
	Tag[16384] tags = [Tag.b; 16384];
	Shape shape = Shape.one([7; 3000]);
	Console.print(f"{i32(colors[4095])} {i32(tags[16383])}");
}
""", ["1 1"])
        advice = "16384 is the most on the stack: put it in an object's field, or use a MemoryRange"
        self.reports("""enum Color { red, green }
enum Shape { one(i32 point), other(i32[5000] points) }
struct Nothing { }
void enums() { Color[4097] colors = [Color.green; 4097]; }
void cases() { Shape shape = Shape.one(7); }
void main() { Nothing[16385] all = [Nothing(); 16385]; }
""", [f"Main.btrc:2:14: E0103: 'one' takes 20000 bytes, and {advice}",
      f"Main.btrc:4:28: E0103: 'colors' takes 16388 bytes, and {advice}",
      f"Main.btrc:5:22: E0103: 'shape' takes 20000 bytes, and {advice}",
      f"Main.btrc:6:30: E0103: 'all' takes 16385 bytes, and {advice}"])

    def test_a_large_array_in_an_object_a_constant_and_a_type(self):
        self.prints("""const u8[20000] TABLE = [7; 20000];
class Page { public static u8[40000] marks = [1; 40000]; public u8[40000] own = [2; 40000]; }
void main() {
	var page = Page();
	Page.marks[3] = 9;
	page.own[39999] += 1;
	Console.print(f"{TABLE[19999]} {Page.marks[3]} {page.own[39999]}");
}
""", ["7 9 3"])

    def test_a_thread_that_runs_out_of_stack_stops_there(self):
        language = load(ROOT / "spec")
        for system in ("c", "linux", "android", "macos", "ios"):
            self.assertIn("-fstack-clash-protection", templates.load(language, system).flags_for(""))


class Ranges(Programs):
    def test_a_range_over_an_array_copies_nothing(self):
        self.prints("""import Library.Core.MemoryRange;

class Track { public u8[4] name = [1, 2, 3, 4]; }
struct Digest { public u8[4] bytes; }

i64 sum(MemoryRange<u8> bytes) { i64 total = 0; for (i64 i = 0; i < bytes.length; i += 1) { total += i64(bytes[i]); } return total; }
void clear(MemoryRange<u8> bytes) { bytes.fill(9); }
MemoryRange<i32> made() { i32[3] here = [5, 6, 7]; return @memoryRange(here); }

void main() {
	u8[4] taps = [1, 2, 3, 4];
	Console.print(f"{sum(@memoryRange(taps))}");
	clear(@memoryRange(taps));
	Console.print(f"{taps[0]} {taps[3]}");
	MemoryRange<u8> view = @memoryRange(taps);
	taps[1] = 40;
	Console.print(f"{view[1]} {view.length}");
	MemoryRange<i32> kept = made();
	Console.print(f"{kept[0]} {kept[1]} {kept[2]}");
	Track t = Track();
	MemoryRange<u8> name = @memoryRange(t.name);
	name[0] = 77;
	Console.print(f"{t.name[0]}");
	t = Track();
	Console.print(f"{name[0]} {t.name[0]}");
	Digest d = Digest([3, 3, 3, 3]);
	clear(@memoryRange(d.bytes));
	Console.print(f"{d.bytes[2]}");
}
""", ["10", "9 9", "40 4", "5 6 7", "77", "77 1", "9"])

    def test_a_range_keeps_what_has_the_array(self):
        self.prints("""import Library.Core.MemoryRange;
import Library.Core.Vector;

class Live { public static i64 count = 0; public i64 id; public Live(i64 id) { self.id = id; Live.count += 1; } ~Live() { Live.count -= 1; } }
class Bag {
	public Live[2] items;
	public MemoryRange<Live>? own = null;
	public Bag() { self.items = [Live(1), Live(2)]; }
	public MemoryRange<Live> view() { return @memoryRange(self.items); }
}
i64 total(u8[4] block) {
	MemoryRange<u8> view = @memoryRange(block);
	view[0] = 100;
	i64 sum = 0;
	for each in view { sum += i64(each); }
	return sum + i64(block[0]);
}
T last<T : bitwise, N : Number>(T[N] values) { T[N] copy = values; MemoryRange<T> view = @memoryRange(copy); return view[view.length - 1]; }
void work() {
	Live[2] pair = [Live(3), Live(4)];
	MemoryRange<Live> view = @memoryRange(pair);
	view[0] = Live(9);
	Console.print(f"{pair[0].id} {pair[1].id} {Live.count}");
	MemoryRange<Live> kept = Bag().view();
	Console.print(f"{kept[0].id} {kept[1].id} {Live.count}");
	Bag bag = Bag();
	bag.own = @memoryRange(bag.items);
	MemoryRange<Live> first = @memoryRange(bag.items);
	bag = Bag();
	Console.print(f"{first[1].id} {bag.items[0].id}");
}
void main() {
	u8[4] block = [1, 2, 3, 4];
	Console.print(f"{total(block)} {block[0]}");
	i32[3] three = [7, 8, 9];
	Console.print(f"{last(three)}");
	work();
	Runtime.collectCycles();
	Console.print(f"{Live.count}");
	MemoryRange<u8>[2] parts = [@memoryRange(block), @memoryRange(block)];
	parts[1][2] = 33;
	Console.print(f"{block[2]} {parts[0].slice(1, 2)[1]}");
}
""", ["209 1", "9", "9 4 2", "1 2 4", "2 1", "0", "33 33"])

    def test_an_array_that_can_have_no_range(self):
        other = "a range is over an array in a variable, or in a field of one: put this in a variable first"
        self.reports("""import Library.Core.MemoryRange;
const u8[4] SIGN = [1, 2, 3, 4];
struct Digest { public u8[4] bytes; public MemoryRange<u8> view() { return @memoryRange(self.bytes); } }
class Track { public Digest digest = Digest([5, 6, 7, 8]); }
void use(MemoryRange<u8> bytes) {}
void constant() { use(@memoryRange(SIGN)); }
void nested() { Track t = Track(); use(@memoryRange(t.digest.bytes)); }
void row() { u8[2][4] rows = [[1, 2, 3, 4], [5, 6, 7, 8]]; use(@memoryRange(rows[1])); }
void array() { u8[4] a = [1, 2, 3, 4]; use(a); }
@realtime void quick() { u8[4] a = [1, 2, 3, 4]; use(@memoryRange(a)); }
void main() {}
""", ["Main.btrc:3:89: E0108: 'self' is a constant, so it can't be assigned",
      "Main.btrc:6:36: E0108: 'SIGN' is a constant, so it can't be assigned",
      f"Main.btrc:7:40: E0121: {other}",
      f"Main.btrc:8:64: E0121: {other}",
      "Main.btrc:9:44: E0103: expected MemoryRange<u8>, found u8[4]",
      "Main.btrc:10:26: E0136: '=' has effect 'allocates', forbidden here (allocates)"])


class Offsets(Programs):
    def test_offset_of_a_field(self):
        self.prints("""struct Cell { public u8 kind; public f32[3] w; public u32 tag; public Pair<u8, i64> pair; }
struct Pair<A, B> { public A left; public B right; }

i64 right<A, B>(A a, B b) { return @offsetOf<Pair<A, B>>(right); }

void main() {
	Console.print(f"{@offsetOf<Cell>(kind)} {@offsetOf<Cell>(w)} {@offsetOf<Cell>(tag)} {@offsetOf<Cell>(pair)}");
	Console.print(f"{@offsetOf<Pair<u8, i32>>(right)} {right(u8(1), i64(2))}");
}
""", ["0 4 16 24", "4 8"])
        self.reports("""struct Cell { public u8 kind; }
class Track { public i32 plays = 0; }
void name() { i64 made = @offsetOf<Cell>(tag); }
void object() { i64 made = @offsetOf<Track>(plays); }
void number() { i64 made = @offsetOf<i32>(plays); }
void any<T>(T value) { i64 made = @offsetOf<T>(plays); }
void main() {}
""", ["Main.btrc:3:42: E0101: 'Cell' has no member 'tag'",
      "Main.btrc:4:38: E0103: expected a struct, found Track",
      "Main.btrc:5:38: E0103: expected a struct, found i32",
      "Main.btrc:6:45: E0103: expected a struct, found T"])


if __name__ == "__main__":
    unittest.main()
