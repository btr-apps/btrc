"""How types lie in memory and in files: structs with a `@layout`, offsets of fields, and how large a value can be.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_layouts
"""

import unittest

from btrc import templates
from btrc.loader import load
from test_build import ROOT
from test_fixed_arrays import Programs


# Each of the five reads what it was given after `change` has run: an array, a struct, the object of a method, a
# variable that was set to the field, and a loop over the field.
CHANGED = """import Library.Core.MemoryRange;
struct Camera {
	public i32[16] at = [1; 16];
	public i32 after(Scene scene) { scene.change(); return self.at[1]; }
	@mut public void turn() { self.at[1] = 9; }
}
class Scene {
	public i32[16] marks = [1; 16];
	public Camera camera = Camera();
	void deeper() { self.marks[1] = 9; self.camera.turn(); }
	void run(Function<void()> way) { way(); }
	public void change() { WAY }
	i32 array(i32[16] marks) { self.change(); return marks[1]; }
	i32 whole(Camera camera) { self.change(); return camera.at[1]; }
	public i32 one() { return self.array(self.marks); }
	public i32 two() { return self.whole(self.camera); }
	public i32 three() { return self.camera.after(self); }
	public i32 four() { Camera was = self.camera; self.change(); return was.at[1]; }
	public i32 five() { i32 sum = 0; for each in self.marks { self.change(); sum += each; } return sum; }
	public i32 now() { return self.marks[1] + self.camera.at[1] * 10; }
}
MORE
void main() {
	Scene scene = Scene();
	Console.print(f"{Scene().one()} {Scene().two()} {Scene().three()} {Scene().four()} {Scene().five()}");
	scene.change();
	Console.print(f"{scene.now()}");
	LAST
}
"""


class Records(Programs):
    def test_a_field_without_a_layout_is_an_error(self):
        needs = "E0103: '@layout' is for numbers, arrays of them and structs that have it too, and"
        for source, error in (
            ("@layout(little) struct Track { u16 number = 0; string title = \"\"; }", f"1:24: {needs} 'title' is string"),
            ("@layout(big) struct Outer { Plain[2] plain = [Plain(); 2]; }\nstruct Plain { u8 a = 0; }",
             f"1:21: {needs} 'plain' is Plain[2]"),
            ("@layout(big) @layout(little) struct Outer { u16 number = 0; }",
             "1:14: E0122: '@layout' is already on this declaration"),
            ("@layout(big) class Outer { u16 number = 0; }", "1:1: E0122: '@layout' is for a value type declaration"),
        ):
            with self.subTest(source):
                self.reports(f"{source}\nvoid main() {{ }}\n", [f"Main.btrc:{error}"])

    def test_only_a_struct_with_a_layout_is_read_from_bytes(self):
        self.reports("""struct Plain { public u8 a = 0; }
void main() { Console.print("ab".toBytes().read<Plain>().a); }
""", ["Main.btrc:2:49: E0103: expected a record, found Plain"])
        self.reports("""void main() { Console.print("ab".toBytes().read<u16>()); }
""", ["Main.btrc:1:49: E0103: expected a record, found u16"])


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

    def test_a_thread_that_runs_out_of_stack_stops_there(self):
        language = load(ROOT / "spec")
        for system in ("c", "linux", "android", "macos", "ios"):
            self.assertIn("-fstack-clash-protection", templates.load(language, system).flags_for(""))


class Passing(Programs):
    """A struct or an array of more than 16 bytes goes to a function by its address, and is a copy all the same."""

    def test_every_kind_of_call(self):
        name = self.prints("""import Library.Core.Collections.Array;
struct Matrix {
	public f32[16] at = [0.0; 16];
	public f32 trace() { return self.at[0] + self.at[5] + self.at[10] + self.at[15]; }
	public Matrix times(Matrix other) {
		Matrix made = Matrix();
		for (i32 row = 0; row < 4; row += 1) {
			for (i32 column = 0; column < 4; column += 1) {
				f32 sum = 0.0;
				for (i32 i = 0; i < 4; i += 1) { sum += self.at[row * 4 + i] * other.at[i * 4 + column]; }
				made.at[row * 4 + column] = sum;
			}
		}
		return made;
	}
	@mut public void add(Matrix other) { for (i32 i = 0; i < 16; i += 1) { self.at[i] += other.at[i]; self.at[0] = 7.0; } }
	public Matrix operator +(Matrix other) { Matrix made = self; made.add(other); return made; }
	public bool operator ==(Matrix other) { return self.at[0] == other.at[0]; }
}
struct Person { public string name = ""; public i64 age = 0; public i64 height = 0; public string city = ""; }
enum Shape { Box(Matrix matrix), Named(Person person), Empty }
const Matrix ONE = Matrix([1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]);
const u32[64] TABLE = [3; 64];
interface IDraw { string draw(Person person, Matrix matrix); }
class Pen implements IDraw {
	Person last = Person();
	public Matrix kept = ONE;
	public string draw(Person person, Matrix matrix) { self.last = person; self.kept = matrix; return f"{person.name} {person.age} {matrix.trace()}"; }
	public string again() { return self.draw(self.last, self.kept); }
	public Pen() {}
}
class Loud extends Pen {
	public Loud() { super(); }
	public override string draw(Person person, Matrix matrix) { return super.draw(person, matrix) + "!"; }
}
f32 trace(Matrix m) { return m.trace(); }
f32 through(Matrix m) { return trace(m) + trace(m.times(m)); }
Matrix same(Matrix m) { return m; }
u32 color(u32[64] table, i32 i) { return table[i & 63]; }
u32 row(u32[8][8] all, i32 y) { u32 sum = 0; for each in all[y & 7] { sum += each; } return sum + first(all[y & 7]); }
u32 first(u32[8] row) { return row[0]; }
f32 changed(Matrix a, f32 b) { return a.at[0] + b; }
f32 bump(Matrix m) { return m.at[0]; }
string who(Person person, string more = "?", Matrix matrix = ONE) { return person.name + more + f"{matrix.trace()}"; }
Person older(Person person) { Person made = person; made.age += 1; made.name = made.name + "+"; return made; }
Function<f32()> later(Matrix m) { return () => m.trace(); }
T pass<T>(T value) { return value; }
f32 apply(Function<f32(Matrix)> f, Matrix m) { return f(m); }
string shape(Shape s) {
	switch (s) {
		case Shape.Box(matrix): return f"box {matrix.trace()}";
		case Shape.Named(person): return person.name;
		case Shape.Empty: return "none";
	}
}
@requires(m.at[0] > 0.0) f32 checked(Matrix m) { return m.at[0]; }
f32 throwing(Matrix m, i32 v) { if (v < 0) { throw FormatError("negative"); } return m.trace() + f32(v); }
void main() {
	Matrix m = ONE;
	Console.print(f"{trace(m)} {through(m)} {trace(ONE)} {trace(same(m))} {trace(m + m)} {m == ONE}");
	m.add(m);
	Console.print(f"{m.at[0]} {m.at[1]} {m.at[5]} {m.at[15]}");
	u32[64] table = TABLE; table[5] = 9;
	u32[8][8] rows = [[1, 2, 3, 4, 5, 6, 7, 8]; 8];
	Console.print(f"{color(table, 5)} {color(TABLE, 5)} {color([4; 64], 1)} {row(rows, 3)} {first(rows[2])}");
	Person ann = Person("Ann", 30, 170, "Bern");
	Pen pen = Loud(); IDraw draw = pen;
	Console.print(f"{pen.draw(ann, m)} {draw.draw(older(ann), ONE)} {pen.again()}");
	Console.print(f"{who(ann)} {who(ann, "!")} {who(older(older(ann)), matrix = m)}");
	Vector<Matrix> all = [m, ONE]; all[1] = m; all.push(ONE);
	Console.print(f"{all[1].trace()} {trace(all[2])} {trace(pen.kept)} {later(m)()} {trace(pass(m))} {apply(trace, m)} {apply((Matrix x) => x.trace() * 2.0, m)}");
	Console.print(f"{shape(Shape.Box(m))} {shape(Shape.Named(ann))} {shape(Shape.Empty)} {checked(m)}");
	Map<string, Person> people = {"a": ann}; people["b"] = older(ann);
	Person? found = people["b"]; if (found != null) { Console.print(f"{found.name} {people.length}"); }
	try { Console.print(f"{throwing(m, 1)}"); Console.print(f"{throwing(m, -1)}"); } catch (IError e) { Console.print("caught"); }
}
""", [
            "4 8 4 4 13 true", "7 0 2 2", "9 3 4 37 1", "Ann 30 13! Ann+ 31 4! Ann+ 31 4!", "Ann?4 Ann!4 Ann++?13",
            "13 4 4 13 13 13 26", "box 13 Ann none 7", "Ann+ 2", "14", "caught"])
        code = self.code(name)
        for part in ("__trace(&m);", f"__trace(&{name}__Main__ONE);", f"__color(&{name}__Main__TABLE, 5);"):
            with self.subTest(part=part):
                self.assertIn(part, code)


class Meanwhile(Programs):
    """A large field goes to a function by its address, which keeps what it was given whatever changes the field during
    the call: one test for each way to change it."""

    def reads(self, way: str, more: str = "", last: str = "", expected: tuple[str, ...] = (), now: str = "99") -> str:
        program = CHANGED.replace("WAY", way).replace("MORE", more).replace("LAST", last)
        return self.prints(program, ["1 1 1 1 16", now, *expected])

    def test_nothing_changes_the_field(self):
        code = self.code(self.reads("", now="11"))
        self.assertIn("1 ? &self->marks", code)
        self.assertIn("1 ? &self->camera", code)


if __name__ == "__main__":
    unittest.main()
