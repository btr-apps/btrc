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


# Where an array can be, with what comes before it, and how one of its elements is written.
PLACES = {
    "own": "", "given": "", "board.own": "", "Board.all": "Board.all[1] = 0;", "board.old": "", "board.large": "",
    "board.cell.at": "", "board.grid.rows[i - 1]": "", "board.grid.cells[i].at": "", "board.list[i - 1].at": "",
    "grid.cells[i].at": "Grid grid = Grid();", "grid.rows[i - 1]": "Grid grid = Grid();",
    "all[i - 1].at": "MemoryRange<Cell> all = board.list.memoryRange();",
    "guard.value.at": "MutexGuard<Cell> guard = board.locked.lock();",
    "maybe.own": "Board? maybe = board; if (maybe == null) { return; }"}
WAYS = ("AT[i] = 7;", "AT[i] += 7;", "AT[i] -= -7;", "AT[i] |= 7;", "AT[i] = AT[i] + 7;", "AT[index(i)] = i32(index(7));",
        "Function<void()> way = () => { AT[i] = 7; }; way();")
RANGES = ("@memoryRange(AT)[i] = 7;", "write(@memoryRange(AT), i);", "@memoryRange(AT).subrange(1, 3)[i - 1] = 7;")
BOARD = """import Library.Core.MemoryRange;
import Library.Core.Concurrency.Mutex;
struct Cell { public i32[4] at = [0; 4]; public f32 other = 0.5; }
struct Grid { public Cell[3] cells = [Cell(); 3]; public i32[2][4] rows = [[0; 4]; 2]; }
class Old { public i32[4] old = [0; 4]; }
class Board extends Old {
	public static i32[4] all = [0; 4];
	public i32[4] own = [0; 4];
	public i32[4096] large = [0; 4096];
	public Cell cell = Cell();
	public Grid grid = Grid();
	public Vector<Cell> list = [Cell(), Cell()];
	public Mutex<Cell> locked = Mutex<Cell>(Cell());
}
void write(MemoryRange<i32> range, i64 i) { range[i] = 7; }
i64 index(i64 i) { return i; }
void outside(string way, Function<void()> call) {
	try { call(); Console.print(f"{way}: no error"); } catch (IndexError error) {}
}
"""


class Records(Programs):
    def test_a_record_is_read_and_written_with_nothing_between_its_fields(self):
        self.prints("""import Library.Core.Bytes.Bytes;
import Library.Core.Bytes.ByteReader;
import Library.Core.Bytes.ByteWriter;
import Library.Core.MemoryRange;
@layout(little) public struct ZipEnd { public u32 signature = 0x06054B50; public u16 disk = 0; public u8 kind = 0; public u32 offset = 0; }
@layout(big) struct Udp { public u16 source = 0; public u16 target = 0; public i64 wide = 0; public f32 half = 0.5; public u8[3] tail = [0; 3]; public u16[2] words = [0; 2]; public ZipEnd inner = ZipEnd(); }
void show(MemoryRange<u8> bytes) {
	string text = "";
	for each in bytes { text += f"{each} "; }
	Console.print(text);
}
void main() {
	ZipEnd end = ZipEnd(disk = 258, kind = 7, offset = 0x01020304);
	ByteWriter writer = ByteWriter();
	writer.writeU8(255);
	writer.write(end);
	MemoryRange<u8> bytes = writer.toMemoryRange();
	show(bytes);
	Console.print(f"{Bytes.sizeOf<ZipEnd>()} {bytes.length}");
	ZipEnd again = bytes.read<ZipEnd>(1);
	Console.print(f"{again == end} {again.offset == 0x01020304}");
	Udp packet = Udp(source = 1, target = 2, wide = -2, tail = [1, 2, 3], words = [4, 5], inner = end);
	MemoryRange<u8> room = MemoryRange.allocate<u8>(Bytes.sizeOf<Udp>() + 3);
	room.write(3, packet);
	show(room);
	Console.print(f"{Bytes.sizeOf<Udp>()}");
	ByteReader reader = ByteReader(room.sliceFrom(3));
	Udp back = reader.read<Udp>();
	Console.print(f"{back == packet} {back.wide} {back.half} {back.words[1]} {back.inner.disk} {reader.isEOF}");
	try { room.write(4, packet); } catch (FormatError e) { Console.print(e.message()); }
	try { Console.print(bytes.read<ZipEnd>(2).disk); } catch (FormatError e) { Console.print(e.message()); }
	try { Console.print(bytes.read<ZipEnd>(-1).disk); } catch (FormatError e) { Console.print(e.message()); }
}
""", ["255 80 75 5 6 2 1 7 4 3 2 1 ", "11 12", "true true",
      "0 0 0 0 1 0 2 255 255 255 255 255 255 255 254 63 0 0 0 1 2 3 0 4 0 5 80 75 5 6 2 1 7 4 3 2 1 ", "34",
      "true -2 0.5 5 258 true", *["a record reaches past the end of the bytes"] * 3])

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

    def test_the_words_of_a_layout_are_free_names(self):
        self.prints("""@align(16) @layout(big) struct Outer { u16 little = 0; public static i64 count = 3; }
void main() {
	i64 big = 5;
	i64 layout = 6;
	Console.print(f"{big} {layout} {Outer.count} {@alignOf<Outer>()} {"ab".toBytes().read<Outer>().little}");
}""", ["5 6 3 16 24930"])

    def test_realtime_code_reads_and_writes_a_record(self):
        self.prints("""import Library.Core.MemoryRange;

@layout(little) struct Header { public u8 id = 0; public u16 length = 0; }

@realtime i32 roundTrip(MemoryRange<u8> bytes, i64 at) {
	if (!bytes.tryWrite(at, Header(7, 300))) { return -1; }
	Header? found = bytes.tryRead<Header>(at);
	return found == null ? -2 : i32(found.id) + i32(found.length);
}

void main() {
	MemoryRange<u8> bytes = MemoryRange.allocate<u8>(8);
	Console.print(f"{roundTrip(bytes, 5)} {roundTrip(bytes, 6)} {roundTrip(bytes, -1)}");
	Console.print(f"{bytes[5]} {bytes[6]} {bytes[7]} {bytes.tryRead<Header>(6) == null}");
}
""", ["307 -1 -1", "7 44 1 true"])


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

    def test_only_a_call_of_a_derived_operator_passes_the_large_struct(self):
        page = """struct Page {
	public i32[4096] words = [7; 4096];
	public i32 number = 1;
}
class Book { public Page page = Page(); }
"""
        self.prints(page + "void main() { Console.print(Book().page.words[0]); }", ["7"])
        self.reports(page + """bool same(Book a, Book b) { return a.page == b.page; }
void main() {}
""", ["Main.btrc:6:43: E0103: this takes 16388 bytes, and 16384 is the most on the stack: "
      "put it in an object's field, or use a MemoryRange"])

    def test_a_thread_that_runs_out_of_stack_stops_there(self):
        language = load(ROOT / "spec")
        for system in ("c", "linux", "android", "macos", "ios"):
            self.assertIn("-fstack-clash-protection", templates.load(language, system).flags_for(""))


class Addresses(Programs):
    def test_a_field_with_the_address_of_a_value_that_nothing_else_names(self):
        # C has to know the name of each such type before the field, and `Node` leads to itself without having itself.
        self.prints({"Rows.btrc": """public class Pixels { public MemoryRange<u32x4> cells; public Pixels(MemoryRange<u32x4> cells) { self.cells = cells; } }
public struct Node { public i64 n = 0; public MemoryRange<Node?>? children = null; }
public class Pairs { public i64 n = 0; public MemoryRange<(i32, Node)>? pairs = null; }
public struct Rows { public MemoryRange<f32[4]> rows; public MemoryRange<f64x2> twos; public MemoryRange<i64?> some; }
""", "Main.btrc": """import Arrays1.Rows;
class Run { public Pixels? pixels = null; public Node? node = null; public Pairs? pairs = null; public Rows? rows = null; }
void main() {
	Run run = Run();
	Console.print(run.pixels == null && run.rows == null && run.pairs == null);
	Vector<Node?> all = [Node(1, null), null];
	MemoryRange<Node?>? children = Node(7, all.memoryRange()).children;
	if (children != null) { Console.print(children.length); }
}
"""}, ["true", "2"])


class Elements(Programs):
    def test_every_way_to_write_an_element_at_an_index_that_is_not_proven(self):
        functions, calls = [], []
        for place, before in PLACES.items():
            whole = "[" not in place and place not in ("Board.all", "guard.value.at", "board.cell.at", "maybe.own")
            for way in WAYS + RANGES * whole:
                name, way = f"way{len(functions)}", way.replace("AT", place)
                functions.append(f"void {name}(Board board, i32[4] given, i64 i) {{ i32[4] own = [0; 4]; {before} {way} "
                                 f"if ({place}[i] != 7 || {place}[i + 1] != 0) {{ Console.print(\"{way}: another\"); }} }}\n")
                calls.append(f"\t{name}(Board(), [0; 4], index(1));\n"
                             f"\toutside(\"{way}\", () => {name}(Board(), [0; 4], index(5000)));\n")
        self.prints(f"{BOARD}{''.join(functions)}void main() {{\n{''.join(calls)}\tConsole.print(\"all\");\n}}\n", ["all"])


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

    def test_a_variable_that_the_call_changes_is_copied(self):
        self.prints("""import Library.Core.Collections.Array;
struct Matrix {
	public f32[16] at = [0.0; 16];
	@mut public f32 bump() { self.at[0] += 1.0; return self.at[0]; }
	public f32 first() { return self.at[0]; }
	public f32 after(Function<void()> change) { change(); return self.at[0]; }
}
class Box {
	public Matrix kept = Matrix();
	public Matrix[2] two = [Matrix(), Matrix()];
	public Vector<Matrix> all = [Matrix()];
	public f32 show(Matrix m) { self.kept.at[0] = 9.0; self.two[1].at[0] = 9.0; self.all.clear(); self.all.push(self.kept); return m.at[0]; }
	public f32 run() { return self.show(self.kept) + self.show(self.two[1]); }
	public f32 element() { self.all = [Matrix()]; f32 was = self.show(self.all[0]); return was; }
	public Box() {}
}
f32 pair(Matrix m, f32 b) { return m.at[0] * 10.0 + b; }
f32 other(f32 b, Matrix m) { return m.at[0] * 10.0 + b; }
f32 call(Matrix m, Function<void()> change) { change(); return m.at[0]; }
Matrix up(Matrix m) { Matrix made = m; made.at[0] = m.at[0] + 1.0; made.at[1] = m.at[0]; return made; }
void main() {
	Box box = Box();
	Console.print(f"{box.run()} {box.element()}");
	Matrix m = Matrix();
	Console.print(f"{pair(m, m.bump())} {other(m.bump(), m)}");
	Matrix c = Matrix();
	Function<void()> change = () => { c.at[0] = 5.0; };
	Console.print(f"{call(c, change)} {c.at[0]}");
	c.at[0] = 0.0;
	Console.print(f"{c.after(change)} {c.at[0]}");
	m = up(m); m = up(up(m));
	Console.print(f"{m.at[0]} {m.at[1]}");
	Vector<Matrix> all = [m, m];
	f32 sum = 0.0;
	for each in all { sum += up(each).first(); }
	Matrix[2] two = [m, c]; two[0] = up(two[0]); two[1] = up(two[0]);
	Console.print(f"{sum} {two[0].first()} {two[1].at[1]} {(m.at[0] > 100.0 ? m : c).first()}");
}
""", ["9 0", "1 22", "0 5", "0 5", "5 4", "12 6 6 5"])

    def test_a_field_that_the_call_changes_is_copied(self):
        self.prints("""struct Matrix {
	public f32[16] at = [0.0; 16];
	public f32 first() { return self.at[0]; }
	public f32 after(Shelf shelf) { shelf.empty(); return self.at[0]; }
}
struct Track { public string name = ""; public i64 plays = 0; public Matrix gain = Matrix(); }
struct Scene { public i64 id = 0; public Matrix fixed = Matrix(); public Matrix moved = Matrix(); }
interface IChange { void change(Shelf shelf); }
class Mover implements IChange { public Mover() {} public void change(Shelf shelf) { shelf.scene.moved.at[0] = 7.0; } }
class Box { public Matrix kept = Matrix(); public Box(f32 first) { self.kept.at[0] = first; } }
class Shelf {
	public Box box = Box(1.0);
	public Scene scene = Scene();
	public Track track = Track("Intro");
	public Matrix still = Matrix();
	public Shelf() { self.still.at[0] = 3.0; self.scene.fixed.at[0] = 4.0; }
	public void empty() { self.box = Box(2.0); }
	f32 replaced(Matrix m) { self.empty(); return m.at[0]; }
	f32 swapped(Matrix m, IChange change) { change.change(self); return m.at[0]; }
	string renamed(Track track) { self.track = Track("Outro" + f"{self.track.plays}", 5); return track.name; }
	string named(Track track) { return track.name; }
	public f32 run(IChange change) { return self.replaced(self.box.kept) + self.box.kept.after(self) * 10.0 + self.swapped(self.scene.moved, change) * 100.0; }
	public f32 stay(IChange change) { return self.replaced(self.still) + self.swapped(self.scene.fixed, change) * 10.0 + self.still.first() * 100.0; }
	public string names() { return self.renamed(self.track) + self.named(self.track) + self.renamed(self.track) + self.named(self.track); }
}
void main() {
	Shelf shelf = Shelf();
	Console.print(f"{shelf.run(Mover())} {shelf.stay(Mover())} {shelf.names()}");
}
""", ["21 343 IntroOutro0Outro0Outro5"])

    def test_a_variable_that_never_changes_is_another_name(self):
        """It has no copy of the field, unless something changes the field while the variable is used."""
        self.prints("""import Library.Core.MemoryRange;
struct Matrix { public f32[16] at = [0.0; 16]; public f32 first() { return self.at[0]; } }
class Scene {
	public Matrix camera = Matrix();
	public i32[64] marks = [1; 64];
	public i32[8][8] rows = [[2; 8]; 8];
	public i64 seen = 0;
	public Scene() { self.camera.at[0] = 3.0; self.marks[63] = 5; }
	void note(i32 mark) { self.seen += i64(mark); }
	void spoil() { self.marks[1] += 100; self.camera.at[0] += 50.0; }
	public i64 quiet() { for each in self.marks { self.note(each); } return self.seen; }
	public i64 noisy() { i64 sum = 0; for each in self.marks { self.spoil(); sum += i64(each); } return sum; }
	void swap() { self.marks = [9; 64]; }
	void write() { MemoryRange<i32> range = @memoryRange(self.marks); range[1] = 8; }
	i64 second(i32[64] marks, i32 way) {
		if (way == 0) { self.swap(); }
		if (way == 1) { self.write(); }
		if (way == 2) { self.spoil(); }
		return i64(marks[1] + self.marks[1]);
	}
	public i64 swapped() { i64 sum = 0; for each in self.marks { self.swap(); sum += i64(each); } return sum; }
	public string ways() { return f"{self.second(self.marks, 0)} {self.second(self.marks, 1)} {self.second(self.marks, 2)} {self.second(self.marks, 3)}"; }
	public i64 row(i32 y) { i64 sum = 0; for each in self.rows[y & 7] { self.note(each); sum += i64(each); } return sum; }
	public f32 kept() { Matrix was = self.camera; self.note(1); return was.first(); }
	public f32 before() { Matrix was = self.camera; self.spoil(); return was.first() + self.camera.first(); }
	public f32 changed() { Matrix was = self.camera; was.at[0] += 1.0; return was.first() + self.camera.first(); }
	public f32 head() { f32 sum = 0.0; for (Matrix was = self.camera; sum < 5.0; sum += was.first()) { self.spoil(); } return sum; }
	public Function<f32()> later() { Matrix was = self.camera; return () => was.first(); }
}
f32 local(Matrix m) { Matrix was = m; Matrix other = was; other.at[0] = 9.0; return was.first() + other.first(); }
void main() {
	Scene scene = Scene();
	Console.print(f"{scene.quiet()} {scene.row(3)} {scene.kept()} {scene.changed()} {local(scene.camera)}");
	Function<f32()> later = scene.later();
	Console.print(f"{scene.head()} {scene.noisy()} {scene.before()} {later()} {scene.swapped()} {scene.ways()}");
}
""", ["68 16 3 7 12", "6 268 6656 3 6768 18 17 116 216"])

    def test_members_that_generated_code_calls(self):
        self.prints("""import Library.Core.Collections.Array;
interface INamed { string named(i32 times); }
struct Person implements INamed, IHashable {
	public string name = ""; public i64 age = 0; public i64 height = 0; public string city = "";
	public bool operator ==(Person other) { return self.age == other.age; }
	public u64 hashCode() { return u64(self.age); }
	public string named(i32 times) { return self.name + f"{times}"; }
	public i64 operator [](i64 index) { return self.age * index; }
	public i64 double { get { return self.age * 2; } }
	public static Person of(string name) { return Person(name, 1, 2, ""); }
}
i64 ages(Vector<Person> all) { i64 sum = 0; for each in all { sum += each.age; } return sum; }
string say(INamed named) { return named.named(3); }
void main() {
	Person ann = Person("Ann", 30, 170, "Bern");
	Person bob = Person("Bob", 40, 180, "Bonn");
	Vector<Person> all = [ann, bob, Person.of("Cid")];
	Console.print(f"{all.contains(bob)} {all.indexOf(bob)} {ann == bob} {ann == ann} {ages(all)}");
	Map<Person, i64> map = {ann: 1, bob: 2}; Person? key = ann; i64? two = map[bob];
	Console.print(f"{map.has(ann)} {ann} {bob[3]} {ann.double} {say(ann)}");
	if (key != null && two != null) { Console.print(f"{key.named(2)} {all.contains(key)} {two}"); }
	INamed boxed = bob; Function<string(i32)> bound = ann.named; ann.name = "Eve";
	Console.print(f"{boxed.named(4)} {bound(5)} {ann.named(6)}");
	Set<Person> set = Set(); set.add(ann); set.add(bob); set.add(ann);
	all.sortBy((Person a, Person b) => b.age - a.age);
	Vector<string> names = all.map((Person each) => each.named(1));
	Console.print(f"{set.length} {all[0].name} {names[0]} {names[2]}");
}
""", [
            "true 1 false true 71", 'true Person(name = "Ann", age = 30, height = 170, city = "Bern") 120 60 Ann3', "Ann2 true 2", "Bob4 Ann5 Eve6", "2 Bob Bob1 Cid1"])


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

    def test_the_field_is_replaced_whole(self):
        self.reads("self.marks = [9; 16]; self.camera = Camera([9; 16]);")

    def test_one_element_is_changed(self):
        self.reads("self.marks[1] = 9; self.camera.at[1] = 9;")

    def test_a_method_that_the_called_one_calls_changes_it(self):
        self.reads("self.deeper();")

    def test_another_variable_has_the_same_object(self):
        self.reads("Scene same = self; same.marks[1] = 9; same.camera.at[1] = 9;", """
i32 both(i32[16] marks, Camera camera, Scene other) {
	other.marks[1] = 9; other.camera.at[1] = 9; return marks[1] + camera.at[1] * 10;
}""", "Scene first = Scene(); Scene same = first; Console.print(f\"{both(first.marks, first.camera, same)} {first.now()}\");",
                   ("11 99",))

    def test_a_lambda_changes_it(self):
        self.reads("self.run(() => { self.marks[1] = 9; self.camera.at[1] = 9; });", """
i32 both(i32[16] marks, Camera camera, Function<void()> way) { way(); return marks[1] + camera.at[1] * 10; }""", """
	Scene first = Scene(); Function<void()> way = () => { first.marks[1] = 9; first.camera.turn(); };
	Console.print(f"{both(first.marks, first.camera, way)} {first.now()}");""", ("11 99",))

    def test_a_range_over_it_changes_it(self):
        """The range is made before the call, so nothing in the call names the field."""
        self.reads("self.marks[1] = 9; self.camera.turn();", """
i32 through(i32[16] marks, MemoryRange<i32> open) { open[1] = 9; return marks[1]; }
i32 sum(Scene scene, MemoryRange<i32> open) { i32 all = 0; for each in scene.marks { open[1] = 9; all += each; } return all; }""", """
	Scene first = Scene(); MemoryRange<i32> open = @memoryRange(first.marks);
	Console.print(f"{through(first.marks, open)} {first.marks[1]}");
	Scene other = Scene();
	Console.print(f"{sum(other, @memoryRange(other.marks))} {other.marks[1]}");""", ("1 9", "16 9"))


if __name__ == "__main__":
    unittest.main()
