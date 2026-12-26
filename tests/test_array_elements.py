"""Changes to a part of an element of a fixed array or a Vector, where the element is stored.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_array_elements
"""

import re
import shutil
import subprocess
import unittest

from test_build import ROOT
from test_changes import BINDINGS, HEADER, Changes
from test_fixed_arrays import UNPROVEN, Programs

from btrc import jobs, reader
from btrc.build import build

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

    def test_one_value_of_a_large_element_is_read_in_place(self):
        """The element isn't copied, unless other code can run between the two. What was read lasts, whatever happens to the
        list after that."""
        name = self.prints("""struct Row { public string[2] names = ["a" + "", "b" + ""]; public i32[4] all = [1, 2, 3, 4]; }
class Rows {
	public Vector<Row> list = [Row(), Row()];
	public Vector<i32[4]> plain = [[1, 2, 3, 4], [5, 6, 7, 8]];
	public i64 next = 0;
	public Rows() {}
	public Vector<Row> fresh { get { return [Row(), Row()]; } }
	i64 step() { self.next += 1; self.list = []; self.plain = [[9; 4], [8; 4]]; return self.next; }
	void fill() { self.list = [Row(), Row()]; self.plain = [[1, 2, 3, 4], [5, 6, 7, 8]]; }
}
i32 total(Rows r) {
	i32 sum = 0;
	for (i64 i = 0; i < r.plain.length; i += 1) { for (i64 j = 0; j < 4; j += 1) { sum += r.plain[i][j]; } }
	return sum;
}
string nameOf(Rows r, i64 i, i64 j) { return r.list[i].names[j]; }
string lent(string name, Rows r) { r.list = []; return name; }
i32 row(Rows r, i64 i) { return r.plain[i][r.step()]; }
i32 before(Rows r, i64 i) { return r.plain[i][2] * 100 + i32(r.step()); }
i32 after(Rows r, i64 i) { return i32(r.step()) * 100 + r.plain[i][2]; }
void main() {
	Rows r = Rows();
	Console.print(total(r));
	Console.print(f"{nameOf(r, 1, 0)} {lent(r.list[1].names[1], r)} {lent(r.fresh[0].names[0], r)} {Rows().list[0].names[1]}");
	Console.print(row(r, 1)); r.fill();
	Console.print(before(r, 1)); r.fill();
	Console.print(after(r, 1)); r.fill();
	string kept = r.list[0].names[1]; r.list = []; Console.print(kept);
	Vector<i64> places = [0, 5];
	for at in places { try { Console.print(r.plain[at][r.next + 9]); } catch (IError e) { Console.print(e.message()); } }
}
""", ["36", "a b a b", "6", "702", "308", "b", "index 12 out of range for length 4", "index 5 out of range for length 2"])
        code = self.code(name)
        for function, copies in ("total", False), ("nameOf", False), ("before", False), ("row", True):
            [body] = re.findall(rf"(?ms)^[^\n;]*{name}__Main__{function}\([^\n;]*\) \{{$.*?^\}}", code)
            self.assertEqual(copies, "__Vector__place" not in body, body)

    def test_a_language_file_that_names_no_shorthand(self):
        for file, old, new, feature in (("operators", "part = elementPlace", "part = nope", "indexSet"),
                                        ("operators", "around = elementCall", "around = callCounted", "indexSet"),
                                        ("structs", "otherwise = checkedIndex", "otherwise = raised", "arrayElement")):
            name = new.split()[-1]
            with self.subTest(name):
                spec = self.folder / name
                shutil.copytree(ROOT / "spec", spec)
                changed = spec / "language" / f"{file}.btrd"
                changed.write_text(changed.read_text().replace(old, new))
                with self.assertRaisesRegex(reader.LanguageError, f"^language/{file}.btrd:[0-9]+: '{feature}': "
                                                                       f"'{name}' is no @reducible feature$"):
                    jobs.language({"language": str(spec), "identity": ""})

    def test_what_is_no_change_of_an_element(self):
        self.reports(BODY + """
class Named { public string name = ""; public Named() {} public void rename(string to) { self.name = to; } }
void reads(Map<string, Body> bodies) { f32 x = bodies["a"].twice(); }
void misses(Map<string, Body> bodies) { bodies["a"].nope(); }
void types(Vector<Body> bodies) { bodies[0].x = "s"; }
void calls(Vector<Body> bodies) { bodies.get(0).x = 1; }
void missing(Map<string, Named> all) { all["a"].rename("b"); }
void main() {}
""", ["Main.btrc:11:59: E0121: this may have no value: call the method with `?.`",
      "Main.btrc:12:53: E0101: 'Body' has no member 'nope'",
      "Main.btrc:13:47: E0106: no '=' takes (f32, string)",
      "Main.btrc:14:35: E0108: '=' needs an expression that can be assigned to",
      "Main.btrc:15:48: E0121: this may have no value: call the method with `?.`"])


class Loops(Programs):
    """A loop over an array reads it where it is stored, unless something can change it before the loop ends."""

    def test_a_loop_has_the_elements_that_the_array_had_when_it_began(self):
        name = self.prints("""import Library.Core.MemoryRange;
struct Span { public i32 first; public i32 value; }
const Span[3] SPANS = [Span(1, 10), Span(7, 20), Span(12, 40)];
struct Bank { public i32[3] taps = [1, 2, 3]; public i32 n = 0;
	public i32 total() { i32 sum = 0; for each in self.taps { sum += each; } return sum; }
	@mut public i32 same() { i32 sum = 0; for each in self.taps { sum += each; self.taps[2] = 10; } return sum; }
	@mut public i32 other(H h) { i32 sum = 0; for each in self.taps { sum += each; h.bank = Bank(); h.bank.taps[2] = 50; } return sum; }
	@mut public i32 list(Vector<Bank> all) { i32 sum = 0; for each in self.taps { sum += each; all[0].taps[2] = 50; } return sum; }
	@mut public i32 whole(Vector<Bank> all) { i32 sum = 0; Bank made = Bank([7, 7, 7], 1); for each in self.taps { sum += each; all[0] = made; } return sum; }
}
class H {
	public Bank bank = Bank(); public i32[3] taps = [1, 2, 3]; public i32[2][3] rows = [[1, 2, 3], [4, 5, 6]];
	public H() {}
	public i32 total() { i32 sum = 0; for each in self.taps { sum += each; } return sum; }
	public i32 calls() { i32 sum = 0; for each in self.taps { sum += each; self.set(); } return sum; }
	public void set() { self.taps[2] = 100; }
	public i32 stored() { i32 sum = 0; for each in self.taps { sum += each; self.taps[2] = 100; } return sum; }
	public i32 row(i32 at) { i32 sum = 0; for each in self.rows[at] { sum += each; self.rows[at][2] = 100; } return sum; }
	public i32 nested() { i32 sum = 0; for row in self.rows { for each in row { sum += each; } self.rows[1][0] = 50; } return sum; }
	public i32 nestedOnly() { i32 sum = 0; for row in self.rows { for each in row { sum += each; } } return sum; }
	public i32 early(i32 wanted) { for each in self.taps { if (each == wanted) { return each * 100; } } return -1; }
	public i32 through() { MemoryRange<i32> range = @memoryRange(self.taps); i32 sum = 0; for each in self.taps { sum += each; range[2] = 70; } return sum; }
}
void fill(MemoryRange<i32> range) { range[2] = 9; }
i32 one(i32 n) { return n; }
void main() {
	i32 sum = 0;
	for span in SPANS { sum += one(span.value); }
	Console.print(f"spans {sum}");
	Bank bank = Bank();
	H h = H();
	Console.print(f"bank {bank.total()} {bank.same()} {bank.total()}");
	Console.print(f"other {h.bank.other(h)} {h.bank.total()}");
	Vector<Bank> all = [Bank()];
	Console.print(f"list {all[0].list(all)} {all[0].total()} {all[0].whole(all)} {all[0].total()}");
	Console.print(f"object {h.total()} {h.stored()} {h.total()}");
	h.taps[2] = 3;
	Console.print(f"calls {h.calls()} {h.total()}");
	h.taps[2] = 3;
	Console.print(f"range {h.through()} {h.total()} {h.early(2)} {h.early(5)}");
	Console.print(f"rows {h.nestedOnly()} {h.nested()} {h.row(0)} {h.row(1)}");
	i32[3] own = [1, 2, 3];
	sum = 0;
	for each in own { sum += one(each); own[2] = 60; }
	Console.print(f"own {sum}");
	own[2] = 3; sum = 0;
	for each in own { sum += one(each); }
	for each in own { sum += each; own = [0, 0, 0]; }
	Console.print(f"own {sum}");
	own = [1, 2, 3]; sum = 0;
	MemoryRange<i32> range = @memoryRange(own);
	for each in own { sum += each; range[2] = 70; }
	Console.print(f"range {sum}");
	own[2] = 3; sum = 0;
	for each in own { sum += each; fill(range); }
	Console.print(f"range {sum}");
	own[2] = 3; sum = 0;
	Function<void()> change = () => { own[2] = 90; };
	for each in own { sum += each; change(); }
	Console.print(f"closure {sum}");
	own[2] = 3; sum = 0;
	const i32[3] kept = own;
	Function<i32()> read = () => kept[2];
	own[2] = 4;
	const i32[3] after = own;
	i32 last = after[2];
	Console.print(f"kept {read()} {last} {after == own} {kept == own}");
	H old = h; sum = 0;
	old.taps = [1, 2, 3];
	for each in h.taps { sum += each; h = H(); h.taps[2] = 1000; }
	Console.print(f"object {sum}");
	for each in h.taps { h = old; h.taps[1] = 5; sum += each; }
	Console.print(f"object {sum}");
}
""", ["spans 70", "bank 6 6 13", "other 6 53", "list 6 53 53 21", "object 6 6 103", "calls 6 103",
      "range 6 73 200 -1", "rows 21 21 6 61", "own 6", "own 12", "range 6", "range 6", "closure 6",
      "kept 3 4 true false", "object 6", "object 1009"])
        code = self.code(name)
        for function, copies in (("Bank__total", 0), ("Bank__same", 1), ("H__total", 0), ("H__calls", 1), ("H__early", 0),
                                 ("H__through", 1), ("H__nestedOnly", 0)):
            with self.subTest(function):
                bodies = re.findall(rf"__Main__{function}(?:__direct__)?\([^;{{]*\) \{{\n(.*?)\n\}}", code, re.S)
                self.assertEqual("".join(bodies).count(" source = "), copies, bodies)


class Kept(Changes):
    def test_native_code_runs_a_closure_that_it_kept(self):
        """The closure replaces the list whose element changes, and the array that a loop reads."""
        self.assertEqual(self.whole("""import Inside.Raw;
struct Slot { public i32 n; public @mut void add(i32 by) { self.n += by; run_kept(0); self.n += by; } }
class Holder {
	public Vector<Slot> list = [Slot(1), Slot(2)];
	public Vector<Slot> less = [Slot(50)];
	public i32[3] taps = [1, 2, 3];
	public Holder() {}
	public void again() { self.list = [Slot(1), Slot(2)]; self.less = [Slot(50)]; self.taps = [1, 2, 3]; }
}
void tell(string what, IndexError error) { Console.print(f"{what} {error.index}"); }
void main() {
	Holder h = Holder();
	MathCb cb = MathCb((i32 x) => { h.list = h.less; h.taps = [100, 100, 100]; return 7; });
	try {
		keep(cb, 1);
		h.list[1].add(3);
		Console.print(f"add {h.list[0].n} {h.list.length}");
		h.again();
		Vector<Slot> before = h.list;
		h.list[1].n = run_kept(0);
		Console.print(f"value {before[1].n} {h.list.length}");
		h.again();
		try { for (i64 i = 0; i < h.list.length; i += 1) { h.list[i].add(1); } } catch (IndexError error) { tell("loop", error); }
		Console.print(f"loop {h.list[0].n}");
		h.again();
		try { if (h.list.length > 1) { h.list[1].add(1); h.list[1].n = 5; } } catch (IndexError error) { tell("next", error); }
		h.again();
		i32 sum = 0;
		for each in h.taps { sum += each; run_kept(0); }
		Console.print(f"taps {sum} {h.taps[0]}");
	} finally { cb.close(); }
}
""", **{"cb_probe.h": HEADER, "btrc.toml": BINDINGS.replace("CbApp", "Inside")}),
                         ["add 50 1", "value 7 1", "loop 50", "next 1", "taps 6 100"])


if __name__ == "__main__":
    unittest.main()


class Constants(Programs):
    def test_a_new_value_checks_the_functions_that_prove_something_with_it(self):
        """Also when the results for an earlier value are still saved: an index, a division, a branch, a range."""
        package = self.package({"Limits.btrc": "public const i64 STEP = 2;\n", "Main.btrc": """
import Arrays1.Limits;

const i64 LAST = STEP * 2 - 1;
i32 at(i32[4] values) { return values[LAST]; }
@realtime i64 share(i64 all) { return all / STEP; }
string size() { if (LAST > 2) { return "large"; } return "small"; }
i64 least(@range(min = 1) i64 count) { return count; }
i64 given() { return least(LAST); }
i64 shown() { return STEP; }

void main() { Console.print(f"{at([6, 7, 8, 9])} {share(12)} {size()} {given()} {shown()}"); }
"""})
        checked = ["at", "given", "share", "size"]
        for step, expected, functions in (
                (2, "9 6 large 3 2", None), (1, "7 12 small 1 1", checked), (2, "9 6 large 3 2", []),
                (3, "index 5 is out of range for length 4", checked), (1, "7 12 small 1 1", []),
                (0, "argument isn't proven >= 1", checked)):
            (package / "Limits.btrc").write_text(f"public const i64 STEP = {step};\n")
            result = build(package, self.folder / "store")
            with self.subTest(step):
                if functions is not None:
                    self.assertEqual(sorted(each.rpartition(".")[2] for each in result.ran()
                                            if each.startswith("check Arrays1.Main.")), functions)
                shown = result.diagnostics if step in (0, 3) else subprocess.run(
                    [result.executable], capture_output=True, text=True, timeout=30).stdout.splitlines()
                self.assertTrue(any(expected in each for each in shown), shown)


class Shifts(Programs):
    def test_a_shift_that_keeps_too_many_bits_proves_nothing(self):
        self.reports("""const i32[8] T = [1, 2, 3, 4, 5, 6, 7, 8];
@realtime i32 a(u32 bits) { return T[bits >> 28]; }
@realtime i32 b(i32 bits) { return T[bits >> 29]; }
@realtime i32 c(u32 bits) { return T[bits >> 32]; }
@realtime i32 d(u32 bits, u32 by) { return T[bits >> by]; }
@realtime i32 e(i32 bits) { return T[bits >> -3]; }
void main() { }
""", [f"Main.btrc:{line}:{column}: {UNPROVEN}" for line, column in ((2, 37), (3, 37), (4, 37), (5, 45), (6, 37))])
