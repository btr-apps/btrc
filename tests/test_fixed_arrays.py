"""Fixed arrays, `T[N]`: values of one type, one after the other, whose number is part of the type.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_fixed_arrays
"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_bindings import make_package
from test_build import ROOT
from test_gpu import find_oracle, in_sandbox, verify_cuda_syntax, verify_metal_live

sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402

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

f32 total(f32[4] weights) { f32 made = 0; for each in weights { made += each; } return made; }

@gpu(compute)
public void step(ReadBuffer<Scene> src, ReadWriteBuffer<Scene> state, WriteBuffer<Cell> out, Scene uniform, f32 dt) {
	u32 i = Gpu.globalId().x;
	Scene s = src[i];
	s.weights[1] = dt;
	s.weights[i & 3] += total(uniform.weights);
	s.lights[i & 1].power = f32(ZIGZAG[i & 3]);
	s.rows[1][2] = s.points[2].x;
	if (s.weights == uniform.weights) { s.count += 1; }
	if (s.lights == uniform.lights && s.points == uniform.points && s.rows == uniform.rows) { s.count += 2; }
	state[i] = s;
	state[i].weights[2] = 4;
	i32[3] local = [1, 2, 3];
	local[i & 1] = 7;
	out[i] = Cell([s.weights[0], 2, f32(local[2])], s.count);
}
"""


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
        done = subprocess.run([result.executable], capture_output=True, text=True, timeout=30)
        self.assertEqual((done.stdout.splitlines(), done.stderr, done.returncode), (expected, "", 0))
        return package.name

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
""", ["Main.btrc:1:24: E0103: 6 elements given, 64 needed",
      "Main.btrc:3:29: E0118: this constant is stored in the program, and this part of its value is only known when "
      "the program runs",
      "Main.btrc:5:26: E0118: this constant is stored in the program, and this part of its value is only known when "
      "the program runs",
      "Main.btrc:6:12: E0108: 'PAIR' is a constant, so it can't be assigned",
      "Main.btrc:7:25: E0142: index 2 is out of range for length 2",
      "Main.btrc:8:46: E0103: expected u8[4], found u8[2]",
      "Main.btrc:9:15: E0102: a length is a whole number from 1, not 0",
      "Main.btrc:10:15: E0102: a length is a whole number from 1, not 2.5",
      "Main.btrc:11:16: E0102: unknown type 'COUNT'",
      "Main.btrc:12:16: E0102: 'PAIR' isn't a constant that is set to a whole number, so it can't be a length",
      "Main.btrc:13:50: E0101: 'i32[2]' has no member 'size'",
      "Main.btrc:14:23: E0103: expected i32[2], found a number",
      "Main.btrc:15:47: E0103: expected i32[2], found Vector<i32>",
      "Main.btrc:16:47: E0103: expected Vector<i32>, found i32[2]",
      "Main.btrc:17:38: E0136: '@raised' has effect 'throws', forbidden here (throws), in the body of "
      "'@checkedIndex'",
      "Main.btrc:18:15: E0102: 'i32[i32]' is no type: it takes a number, not i32",
      "Main.btrc:20:20: E0103: 3 elements given, 2 needed",
      "Main.btrc:21:33: E0142: index -1 is out of range for length 2",
      "Main.btrc:22:59: E0136: '@raised' has effect 'throws', forbidden here (throws), in the body of "
      "'@checkedIndex'"])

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
        for target in ("metal", "wgsl", "cuda"):
            result = build(kernels, self.folder / "store", target=target)
            self.assertEqual(result.diagnostics, [], target)
            made[target] = result.outputs[0]
        for line in ("@align(16) @size(16) weights: array<f32, 4>,", "@align(16) @size(64) lights: array<",
                     "@align(16) @size(48) points: array<vec3<f32>, 3>,", "@size(24) rows: array<array<f32, 3>, 2>,"):
            self.assertIn(line, Path(made["wgsl"]).read_text())
        verify_metal_live(made["metal"])
        verify_cuda_syntax(made["cuda"])
        if (naga := find_oracle("/nix/store/*naga*/bin/naga")) and not in_sandbox():
            done = subprocess.run([naga, made["wgsl"]], capture_output=True, text=True, timeout=30)
            self.assertEqual(done.returncode, 0, done.stderr)
        for target in ("spirv", "dxil"):
            told = build(kernels, self.folder / "store", target=target).diagnostics
            self.assertIn(f"Main.btrc:2:15: error E0143: target '{target}' doesn't support type 'f32[4]'", told)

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
            "Main.btrc:2:35: error E0133: 'Error' is needed here, and no prelude of this package declares it"])


BODY = """struct Body {
	public f32 x;
	public i32 hits = 0;
	public f32[2] at = [0, 0];
	@mut public void scale(f32 by) { self.x = self.x * by; }
	@mut public i32 hit() { self.hits += 1; return self.hits; }
	public f32 twice() { return self.x * 2; }
}
"""


class Elements(Programs):
    """A change to a part of an element: a field of it, or a call of its @mut method."""

    def test_a_struct_in_a_fixed_array_is_changed_in_place(self):
        self.prints(BODY + """
i32 next(Vector<i32> calls) { calls.push(1); return calls.length > 1 ? 9 : 1; }

void main() {
	Body[2] bodies = [Body(1), Body(2)];
	Vector<i32> calls = [];
	bodies[next(calls)].x = 5;
	bodies[1].scale(2);
	bodies[1].x += 1;
	bodies[0].at[1] = 7;
	Console.print(f"{bodies[0].x} {bodies[1].x} {bodies[1].hit()} {bodies[1].hit()} {bodies[0].at[1]} {calls.length}");
}
""", ["1 11 1 2 7 1"])

    # Today: "'=' needs an expression that can be assigned to" and "'.' needs an expression that can be assigned to".
    @unittest.expectedFailure
    def test_a_struct_in_a_vector_is_changed_in_place(self):
        self.prints(BODY + """
i32 next(Vector<i32> calls) { calls.push(1); return calls.length > 1 ? 9 : 1; }

Vector<Body> same(Vector<Body> bodies, Vector<i32> calls) { calls.push(1); return bodies; }

class World {
	public Vector<Body> bodies = [];
	public Vector<Body[2]> pairs = [];
	public Vector<Vector<Body>> rows = [];
}

void main() {
	Vector<Body> bodies = [Body(1), Body(2)];
	Vector<i32> calls = [];
	bodies[next(calls)].x = 5;
	bodies[1].scale(2);
	bodies[1].x += 1;
	bodies[0].at[1] = 7;
	Console.print(f"{bodies[0].x} {bodies[1].x} {bodies[1].hit()} {bodies[1].hit()} {bodies[0].at[1]} {calls.length}");
	same(bodies, calls)[0].x = 3;
	Console.print(f"{bodies[0].x} {bodies[0].twice()} {calls.length}");
	var world = World();
	world.bodies.push(Body(1));
	world.pairs.push([Body(1), Body(2)]);
	world.rows.push(bodies);
	world.bodies[0].scale(4);
	world.pairs[0][1].scale(4);
	world.rows[0][1].x = 6;
	Console.print(f"{world.bodies[0].x} {world.pairs[0][1].x} {bodies[1].x}");
	try { bodies[2].x = 1; } catch (Error e) { Console.print(e.message()); }
	try { bodies[-1].scale(2); } catch (Error e) { Console.print(e.message()); }
}
""", ["1 11 1 2 7 1", "3 6 2", "4 8 6", "index 2 out of range for length 2", "index -1 out of range for length 2"])


if __name__ == "__main__":
    unittest.main()
