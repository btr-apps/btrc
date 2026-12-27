"""What a program must not pay for: a copy, a count, a check or a step that its result doesn't show.

A running program can't tell a copy that was left out from one that was made, so these tests read the C of one program. What
the same code gives is tested in tests/packages/Memory, tests/packages/Layouts and tests/packages/Core.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_costs_in_c
"""

import re
import unittest

from test_language import Case

TABLES = """
public const i32[6] ZIGZAG = [0, 1, 8, 16, 9, 2];
public struct Named { public string name = ""; public i32 code = 0; }
public const Named[2] NAMES = [Named("a", 1), Named("b", 2)];
"""

CODE = """import Library.Core.Error;
import Library.Core.MemoryRange;
import Gallery.Tables;

// Lists and their indexes

@noThrow i64 aliasLength(Vector<i64> list) { var a = list; var b = a; return b.length; }
@realtime i64 sumOf(Vector<i64> list) { i64 total = 0; for each in list { total += each; } return total; }
@realtime i64 sumIndexed(Vector<i64> list) { i64 total = 0; for (i64 i = 0; i < list.length; i += 1) { total += list[i]; } return total; }
@realtime void doubleInPlace(Vector<i64> list) { for (i64 i = 0; i < list.length; i += 1) { list[i] = list[i] * 2; } }
i64 at(Vector<i64> list, i64 index) { return list[index]; }
void put(Vector<i64> list, i64 index) { list[index] = 9; }
i32 guarded(MemoryRange<i32> range, Vector<i32> list) {
	if (list.length < range.length) { throw InvalidArgumentError(f"{list.length} values for {range.length}"); }
	i32 sum = 0;
	for (i64 i = 0; i < range.length; i += 1) { sum += list[i]; }
	return sum;
}
class Listed { public Vector<i32> items; public Listed(Vector<i32> items) { self.items = items; } }
i32 until(Listed listed) {
	i32 sum = 0;
	for (i64 i = 0; i < listed.items.length; i += 1) {
		i32 next = listed.items[i];
		if (next < 0) { listed.items.clear(); return sum; }
		sum += next;
	}
	return sum;
}
i64 sumOfRange(MemoryRange<i64> numbers) {
	i64 sum = 0;
	for (i64 i = 0; i < numbers.length; i += 1) { sum += numbers[i]; }
	return sum;
}

// Divisors

@realtime i64 positive(i64 a, i64 d) { if (d > 0) { return a / d; } return 0; }
@realtime i64 notZero(i64 a, i64 d) { if (d == 0) { return 0; } return a / d; }
@realtime i64 safe(i64 a, i64 d) { if (d != 0 && d != -1) { return a / d; } return 0; }
@realtime u64 unsigned(u64 a, u64 d) { if (d != 0) { return a / d; } return 0; }
@realtime i64 ranged(i64 a, @range(min = 1) i64 d) { if (d == 0) { throw Error("dead"); } return a / d; }

// Objects

class Chained { public Chained? next = null; public Chained() {} }
class SubChained extends Chained { public SubChained() { super(); } }
enum Kept { Hold(Chained one), Empty }
class WeakBox {
	@weak public Chained? kept = null;
	public WeakBox() {}
	@inline @realtime public i64 weakRead() { return self.kept != null ? 1 : 0; }
}
class Reads {
	public Reads() {}
	@inline @realtime public bool hasNext(Kept kept) {
		switch (kept) { case Kept.Hold(one): return one.next != null; case Kept.Empty: return false; }
	}
	@inline @realtime public i64 castCheck(Chained one) { return (one as SubChained?) != null ? 1 : 0; }
	@inline @realtime @requires((one as SubChained?) != null) public i64 checkedBefore(Chained one) { return 1; }
	@inline @realtime public i64 twice(i64 n) { return n * 2; }
}
class Point { public i64 x; public i64 y; public Point(i64 x, i64 y) { self.x = x; self.y = y; } }
class Ring { public Ring? next = null; public Ring() {} }
class Ended { public static i64 count = 0; public Ended() {} public ~Ended() { Ended.count += 1; } }
class Slot { public Part? part = null; }
class Part { public i64 id; Slot slot; public Part(i64 id, Slot slot) { self.id = id; self.slot = slot; } ~Part() { Ended.count += 1; } }
Part make(i64 id, Slot slot) { Part made = Part(id, slot); made.id = id; return made; }
Part again(i64 id, Slot slot) { return make(id, slot); }
void replace(Slot slot) { slot.part = make(2, slot); }

// Fields that nothing changes

class Counter { public i64 n = 0; public void add() { self.n += 1; } }
class Cells implements IIterable<i32> {
	private MemoryRange<i32> held;
	private i64 extent;
	public Cells(i64 extent) {
		self.held = MemoryRange.allocate<i32>(extent);
		self.extent = extent;
		for (i64 i = 0; i < extent; i += 1) { self.held[i] = i32(i); }
	}
	@inline @realtime public i64 length { get => self.extent; }
	i32 getUnchecked(i64 index) { return index >= 0 && index < self.held.length ? self.held[index] : 0; }
	void setUnchecked(i64 index, i32 value) { self.held.tryFillRange(value, index, 1); }
	@proven(index < length => getUnchecked) @inline public i32 get(i64 index) { return self[index]; }
	@proven(index < length => getUnchecked) @inline public i32 operator [](i64 index) {
		if (index < 0 || index >= self.extent) { throw IndexError(index, self.extent); }
		return self.getUnchecked(index);
	}
	@proven(index < length => setUnchecked) @inline public void operator []=(i64 index, i32 value) {
		if (index < 0 || index >= self.extent) { throw IndexError(index, self.extent); }
		self.setUnchecked(index, value);
	}
}
class Table {
	private Cells cells = Cells(16);
	private Cells sums = Cells(4);
	public i64 reads = 0;
	public Table() {}
	public i32 total(Counter counter) {
		if (self.cells.length < 16 || self.sums.length < 4) { return -1; }
		counter.add();
		for (i64 y = 0; y < 4; y += 1) {
			i32 sum = 0;
			for (i64 x = 0; x < 4; x += 1) { sum += self.cells[y * 4 + x]; counter.add(); self.reads += 1; }
			self.sums[y] = sum;
		}
		counter.add();
		return self.sums[3];
	}
}
i32 items(Cells cells) { i32 sum = 0; for each in cells { sum += each; } return sum; }

// Large values

struct Row { public string[2] names = ["a" + "", "b" + ""]; public i32[4] all = [1, 2, 3, 4]; }
class Rows {
	public Vector<Row> list = [Row(), Row()];
	public Vector<i32[4]> plain = [[1, 2, 3, 4], [5, 6, 7, 8]];
	public i64 next = 0;
	public Rows() {}
	i64 step() { self.next += 1; self.list = []; self.plain = [[9; 4], [8; 4]]; return self.next; }
}
i32 totalOf(Rows rows) {
	i32 sum = 0;
	for (i64 i = 0; i < rows.plain.length; i += 1) { for (i64 j = 0; j < 4; j += 1) { sum += rows.plain[i][j]; } }
	return sum;
}
string nameOf(Rows rows, i64 i, i64 j) { return rows.list[i].names[j]; }
i32 before(Rows rows, i64 i) { return rows.plain[i][2] * 100 + i32(rows.step()); }
i32 row(Rows rows, i64 i) { return rows.plain[i][rows.step()]; }

struct Bank {
	public i32[3] taps = [1, 2, 3];
	public i32 total() { i32 sum = 0; for each in self.taps { sum += each; } return sum; }
	@mut public i32 same() { i32 sum = 0; for each in self.taps { sum += each; self.taps[2] = 10; } return sum; }
}
class Taps {
	public i32[3] taps = [1, 2, 3];
	public i32[2][3] rows = [[1, 2, 3], [4, 5, 6]];
	public f32[4096] samples = [0.5; 4096];
	public i32 at = 1;
	public Taps() {}
	public i32 total() { i32 sum = 0; for each in self.taps { sum += each; } return sum; }
	public i32 calls() { i32 sum = 0; for each in self.taps { sum += each; self.set(); } return sum; }
	public void set() { self.taps[2] = 100; }
	public i32 early(i32 wanted) { for each in self.taps { if (each == wanted) { return each * 100; } } return -1; }
	public i32 through() { MemoryRange<i32> range = @memoryRange(self.taps); i32 sum = 0; for each in self.taps { sum += each; range[2] = 70; } return sum; }
	public i32 nested() { i32 sum = 0; for row in self.rows { for each in row { sum += each; } } return sum; }
	public void quiet() { self.samples = [0.25; 4096]; }
	public void hit() { self.taps[self.at] += 2; }
}
struct Span { public i32 first; public i32 last; public i32 value; }
const Span[3] SPANS = [Span(1, 5, 10), Span(7, 9, 20), Span(12, 30, 40)];
i32 lookup(i32 at) { for span in SPANS { if (at >= span.first && at <= span.last) { return span.value; } } return 0; }

struct Matrix { public f32[16] at = [1.0; 16]; public f32 corner() { return self.at[0] + self.at[15]; } }
const Matrix ONES = Matrix([1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0]);
const u32[64] COLORS = [3; 64];
f32 cornerOf(Matrix matrix) { return matrix.corner(); }
u32 colorOf(u32[64] table, i32 i) { return table[i & 63]; }
class Scene {
	public i32[16] marks = [1; 16];
	public Matrix camera = Matrix();
	public Scene() {}
	i32 mark(i32[16] marks) { return marks[1]; }
	f32 seen(Matrix camera) { return camera.at[1]; }
	public i32 one() { return self.mark(self.marks); }
	public f32 two() { return self.seen(self.camera); }
}
i32 codeOf(string name) { for each in NAMES { if (each.name == name) { return each.code; } } return ZIGZAG[2]; }

i32x4 addWhole(i32x4 a, i32x4 b) { return a + b; }
f32x4 addFloats(f32x4 a, f32x4 b) { return a + b; }

void main() {
	Vector<i64> list = [5, 7];
	Console.print(f"{aliasLength(list)} {sumOf(list)} {sumIndexed(list)} {at(list, 1)}");
	doubleInPlace(list); put(list, 1);
	Console.print(f"{list[0]} {list[1]}");
	MemoryRange<i64> numbers = MemoryRange.allocate<i64>(4); numbers.fill(2);
	Console.print(f"{guarded(MemoryRange.allocate<i32>(3), [1, 2, 3])} {until(Listed([1, 2, -1, 4]))} {sumOfRange(numbers)}");
	Console.print(f"{positive(25, 5)} {notZero(10, -1)} {safe(12, 3)} {unsigned(21, 3)} {ranged(100, 5)}");
	Chained chained = SubChained(); Reads reads = Reads();
	Console.print(f"{WeakBox().weakRead()} {reads.hasNext(Kept.Hold(chained))} {reads.castCheck(chained)} {reads.checkedBefore(chained)} {reads.twice(4)}");
	Point point = Point(1, 2); Ring ring = Ring(); Ended();
	Console.print(f"{point.x + point.y} {ring.next == null} {Ended.count}");
	Slot slot = Slot(); slot.part = again(1, slot); replace(slot); slot.part = null;
	Console.print(Ended.count);
	Vector<Chained> chains = []; chains.push(chained); chains.push(chained);
	Vector<u8> bytes = [1, 2, 3]; bytes.clear();
	Console.print(f"{Table().total(Counter())} {items(Cells(8))} {chains.length} {bytes.length}");
	Rows rows = Rows();
	Console.print(f"{totalOf(rows)} {nameOf(rows, 1, 0)} {before(rows, 1)} {row(rows, 1)}");
	Taps taps = Taps(); Bank bank = Bank(); taps.hit();
	Console.print(f"{bank.total()} {bank.same()} {taps.total()} {taps.early(4)} {taps.through()} {taps.calls()} {taps.nested()} {taps.samples[4095]}");
	Scene scene = Scene(); Matrix own = ONES;
	Console.print(f"{lookup(8)} {cornerOf(own)} {cornerOf(ONES)} {colorOf(COLORS, 5)} {scene.one()} {scene.two()} {codeOf("b")}");
	taps.quiet();
	Console.print(f"{taps.samples[4095]} {addWhole(i32x4(1, 2, 3, 4), i32x4(1, 1, 1, 1)).w} {addFloats(f32x4(1, 2, 3, 4), f32x4(1, 1, 1, 1)).x}");
}
"""

PRINTED = ["2 12 12 7", "10 9", "6 3 8", "5 -10 4 7 20", "0 false 1 1 8", "3 true 1", "3", "54 28 2 0", "36 a 701 8",
           "6 6 8 400 8 75 21 0.5", "20 2 2 3 1 1 2", "0.25 5 2"]


class Costs(Case):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        one = cls("test_what_the_program_prints")
        workspace = one.workspace("Gallery")
        cls.addClassCleanup(one.doCleanups)
        workspace.write("Tables.btrc", TABLES)
        workspace.write("Program.btrc", CODE)
        result = workspace.build()
        one.assertEqual(result.diagnostics, [])
        cls.printed = workspace.output(result)
        cls.c = workspace.c("Gallery.Program")
        cls.tables = workspace.c("Gallery.Tables")
        cls.vectors = workspace.c("Library.Core.Vector", instances=True)
        cls.memory = workspace.c("Library.Core.Memory.Memory", instances=True)

    def body(self, name: str) -> str:
        """The C of a function, `Class__method` for a method. That of a class is called through others, which have its name too."""
        found = [re.search(rf"(?ms)^[^\n;]*\b(?:Gallery__Program|Library__Core__Vector)__{name}{end}\([^\n;]*\) \{{$.*?^\}}", self.c) for end in ("__try__", "__direct__", "")]
        self.assertTrue(any(found), f"no C for {name}")
        return next(each[0] for each in found if each)

    def test_what_the_program_prints(self):
        self.assertEqual(self.printed, PRINTED)

    # Counts of references

    def test_what_a_function_only_looks_at_is_not_counted(self):
        for name in ("aliasLength", "sumOf", "sumIndexed", "doubleInPlace", "sumOfRange"):
            with self.subTest(name):
                self.assertNotRegex(self.body(name), "retain|release")

    def test_what_a_function_returns_moves_to_where_it_is_stored(self):
        for name in ("make", "again"):
            with self.subTest(name):
                self.assertNotIn("retain", self.body(name))
        self.assertNotIn("release", self.body("replace"))

    def test_a_push_counts_no_reference_to_the_storage_of_its_list(self):
        one = "1__Gallery__Program__Chained__0"
        body = self.vectors[self.vectors.index(f"Vector__push__{one}__direct__(void *self__, Gallery__Program__Chained * value__1) {{"):]
        self.assertNotIn(f"Storage__{one}__re", body[:body.index("\n}\n")])

    def test_a_loop_reads_a_fixed_field_once(self):
        total = self.body("Table__total")
        self.assertNotRegex(total[total.index("for ("):total.rindex("Counter__add")], r"retain|store__|failed__\d")

    def test_a_loop_over_an_object_reads_its_items_through_the_interface(self):
        self.assertIn("(&fixed__", self.body("items"))

    # Checks

    def test_a_proven_index_reads_the_memory_without_a_check(self):
        for name in ("sumOf", "sumIndexed", "doubleInPlace", "sumOfRange"):
            with self.subTest(name):
                self.assertIn("getUnchecked", self.body(name))
                self.assertNotIn("failed__", self.body(name))
        self.assertIn("setUnchecked", self.body("doubleInPlace"))
        # Making the error and clearing the list can throw, so only the reads count. The one operator of Vector here is [],
        # whose name in C begins with 0x.
        for name in ("guarded", "until"):
            with self.subTest(name):
                self.assertEqual(re.findall(r"Vector__(getUnchecked|get|0x[0-9a-fx]+)__", self.body(name)), ["getUnchecked"])

    def test_a_checked_read_or_write_leaves_its_throw_out_of_the_function_that_uses_it(self):
        """The error's code in each caller made it so large that a C compiler stopped inlining the reads."""
        for name, operator in (("at", "[]"), ("put", "[]=")):
            with self.subTest(name):
                self.assertNotIn("IndexError", self.body(name))
                of_the_list = self.body("Vector__0x" + "x".join(f"{ord(each):x}" for each in f"operator {operator}") + "__1__i64__0")
                self.assertIn("throwOutside", of_the_list)
                self.assertNotIn("IndexError", of_the_list)

    def test_a_proven_divisor_is_divided_by_without_a_check(self):
        for name, division in (("positive", "divideSignedUnchecked"), ("notZero", "divideSignedNonZero"),
                               ("safe", "divideSignedUnchecked"), ("unsigned", "divideUnsignedUnchecked"),
                               ("ranged", "divideSignedUnchecked")):
            with self.subTest(name):
                self.assertIn(division, self.body(name))
                self.assertNotIn("btrc__failed__", self.body(name))

    # Steps

    def test_only_what_can_release_something_marks_itself_as_realtime(self):
        for name, marks in (("WeakBox__weakRead", True), ("Reads__hasNext", True), ("Reads__castCheck", True),
                            ("Reads__checkedBefore", True), ("Reads__twice", False)):
            with self.subTest(name):
                self.assertEqual("btrc__rt_enter__" in self.body(name), marks)

    def test_only_a_class_whose_objects_can_form_a_ring_is_searched_for_one(self):
        for name, visit in (("Point", ".function = NULL"),
                            ("Ring", ".function = (void (*)(void))Gallery__Program__Ring__visit__")):
            with self.subTest(name):
                self.assertIn(f"btrc__once__(Gallery__Program__{name}__class__)[] = {{\n"
                              f"\t{{ .function = (void (*)(void))Gallery__Program__{name}__finalize__ }},\n"
                              f"\t{{ .function = (void (*)(void))Gallery__Program__{name}__drop__ }},\n"
                              f"\t{{ .data = Gallery__Program__{name}__inherits__ }},\n\t{{ {visit} }},", self.c)

    def test_a_destructor_that_calls_nothing_pays_nothing_for_errors(self):
        self.assertIn("Gallery__Program__Ended__", self.c)
        self.assertNotIn("Ended__destroy____body__", self.c)

    def test_plain_values_end_without_a_step_for_each(self):
        # Memory.destroy is generic. For bytes its first check returns before the loop.
        self.assertRegex(self.memory, r"destroy__1__u8__0\(uint8_t \* (\w+), int64_t \w+\) \{\s+"
                                      r"if \(!\w+__holdsReferences__1__u8__0\(\1\)\) \{\s+return;\s+\}")
        self.assertRegex(self.memory, r"holdsReferences__1__u8__0\(uint8_t \* (\w+)\) \{\s+"
                                      r"return !btrc__copy__\(\1, \1, \(size_t\)0 \* sizeof\(uint8_t\)\);")
        self.assertRegex(self.memory, r"bool btrc__copy__\([^)]+\) \{\s+if \(bytes__ > 0U\) \{\s+"
                                      r"memmove\([^)]+\);\s+\}\s+return true;\s+\}")

    def test_an_operator_on_lanes_is_one_operator_of_c(self):
        for lane in ("int32_t", "float"):
            with self.subTest(lane):
                self.assertRegex(self.c, rf"typedef {lane} \w+ __attribute__\(\(vector_size\(4 \* sizeof\({lane}\)\)\)\);")
        self.assertRegex(self.c, re.compile(r" btrc__add4__\w+\([^)]*\) \{\n\treturn .*a__\.lane \+ .*b__\.lane\) \};\n\}"))

    # Copies

    def test_one_value_of_a_large_element_is_read_in_place(self):
        """Unless other code can run between the two."""
        for name, copies in ("totalOf", False), ("nameOf", False), ("before", False), ("row", True):
            with self.subTest(name):
                self.assertEqual(copies, "__Vector__place" not in self.body(name))

    def test_a_loop_copies_an_array_only_if_something_can_change_it(self):
        for name, copies in (("Bank__total", 0), ("Bank__same", 1), ("Taps__total", 0), ("Taps__calls", 1), ("Taps__early", 0),
                             ("Taps__through", 1), ("Taps__nested", 0)):
            with self.subTest(name):
                self.assertEqual(self.body(name).count(" source = "), copies)
        self.assertIn("Gallery__Program__Span span = Gallery__Program__SPANS.items[index];", self.body("lookup"))

    def test_a_large_value_goes_to_a_function_by_its_address(self):
        main = self.c[re.search(r"__cornerOf\(&own\w*\)", self.c).start():]
        self.assertIn("__cornerOf(&Gallery__Program__ONES)", main)
        self.assertIn("__colorOf(&Gallery__Program__COLORS, 5)", main)
        # The called one can't change the field, which the C compiler finds out for itself.
        self.assertIn("1 ? &self->marks", self.body("Scene__one"))
        self.assertIn("1 ? &self->camera", self.body("Scene__two"))

    def test_a_large_array_of_equal_elements_is_made_in_its_place(self):
        for place in ("made", "self"):  # the constructor's and that of `quiet`
            with self.subTest(place):
                self.assertIn(f"{place}->samples = *btrc__fill__into__FixedArray__2__f32__0__4096__0(&{place}->samples, ", self.c)

    def test_a_changed_element_is_looked_up_once(self):
        self.assertEqual(self.body("Taps__hit").count("self->at"), 1)

    def test_a_constant_array_is_read_only_data_defined_once(self):
        self.assertIn("Gallery__Tables__ZIGZAG__init { { 0, 1, 8, 16, 9, 2 } }", self.c + self.tables)
        for name in ("ZIGZAG", "NAMES"):
            with self.subTest(name):
                self.assertRegex(self.tables, rf"(?m)^(const \w+|\w+ const) Gallery__Tables__{name} = ")
                self.assertNotIn(f"Gallery__Tables__{name} = ", self.c)


if __name__ == "__main__":
    unittest.main()
