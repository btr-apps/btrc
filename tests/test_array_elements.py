"""Changes to a part of an element of a fixed array or a Vector, where the element is stored.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_array_elements
"""

import shutil
import subprocess
import unittest

from test_build import ROOT
from test_fixed_arrays import UNPROVEN, Programs

from btrc import jobs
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
GROWS = "a list can't grow or shrink while a MemoryRange of it is open, or while a method changes one of its values"
LOST = """class P { public i64 id; public Function<i64()>? run = null; public P(i64 id) { self.id = id; } }
struct Slot {
	public i64 n = 0;
	public P p = P(0);
	public Function<i64()>? run = null;
	public @mut void make(i64 id) { P made = P(id); self.p = made; self.n = id; }
}
class O { public Vector<Slot> list = [Slot(1), Slot(2)]; public O() {} }
class Lost {
	Lost? me = null;
	Function<void()> act;
	public Lost(Function<void()> act) { self.act = act; }
	public void lose() { self.me = self; }
	~Lost() { try { Function<void()> f = self.act; f(); } catch (IError e) { } }
}
void main() {
	Vector<P> keep = [];
	for (i64 i = 0; i < 300; i += 1) { keep.push(P(i)); }
	Vector<string> said = [];
	Lost(() => { keep.reserve(400); }).lose();
	Runtime.collectCycles();
	O o = O();
	i64 k = 3;
	Lost(() => { said.push("acts"); %s said.push("done"); }).lose();
	for (i64 i = 0; i < 300; i += 1) { P one = keep[i]; }
	try { %s } catch (Error e) { Console.print(e.message()); }
	Console.print(o.list.length > 0 ? f"{o.list[0].n} {o.list[0].p.id}" : "none");
	Console.print(string.join(said, " "));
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

    def test_what_the_change_needs_is_evaluated_before_the_element_is_read(self):
        self.prints(BODY + """
f32 grow(Vector<Body> bodies) { bodies[0].hits += 5; bodies.push(Body(2)); return 7; }

void main() {
	Vector<Body> bodies = [Body(1)];
	bodies[0].x = grow(bodies);
	Console.print(f"{bodies[0].x} {bodies[0].hits} {bodies.length}");
	bodies[0].scale(grow(bodies));
	Console.print(f"{bodies[0].x} {bodies[0].hits} {bodies.length}");
	bodies[0].x += grow(bodies);
	Console.print(f"{bodies[0].x} {bodies[0].hits} {bodies.length}");
	bodies[0].at[i32(grow(bodies)) - 6] = 1;
	Console.print(f"{bodies[0].at[1]} {bodies[0].hits} {bodies.length}");
}
""", ["7 5 2", "49 10 3", "56 15 4", "1 20 5"])

    def test_the_index_is_checked_once(self):
        """A write without a check doesn't throw, which is what @realtime needs, so the build is the proof that a
        proven index has none, and an index that isn't proven is refused at the read, not at the write."""
        self.prints(BODY + """
@realtime void step(Vector<Body> bodies, f32 by) {
	for (i64 i = 0; i < bodies.length; i += 1) { bodies[i].x += by; bodies[i].scale(by); bodies[i].at[1] = by; }
}

void main() {
	Vector<Body> bodies = [Body(1), Body(2)];
	step(bodies, 2);
	Console.print(f"{bodies[0].x} {bodies[1].x} {bodies[1].at[1]}");
}
""", ["6 8 2"])
        self.reports(BODY + """
@realtime void at(Vector<Body> bodies, i64 i) { bodies[i].x = 1; }
void main() {}
""", ["Main.btrc:10:55: E0136: 'at' forbids 'throws', reached 'throws' via at > Vector.place",
      "Main.btrc:10:55: E0136: 'at' forbids 'allocates', reached 'allocates' via at > Vector.place"])

    def test_the_object_of_a_changed_element_lasts_until_the_change_is_done(self):
        """Also where a method, or the value that is stored, replaces the object or makes a list longer."""
        self.prints("""class Note { public i64 id; public Note(i64 id) { self.id = id; } }
struct Slot {
	public i64 n = 0;
	public Note note = Note(0);
	public @mut void change(O o, i64 id) { o.list = []; self.note = Note(id); self.n = id; }
	public @mut void push(O o, i64 id) { o.list.push(Slot(id)); self.n = id; }
	public @mut void swap(O o, i64 id) { o.box = Box(); self.note = Note(id); self.n = id; }
}
class Box { public Slot[2] slots = [Slot(5), Slot(6)]; public i64[4] array = [0, 0, 0, 0]; public Vector<i64> values = [1, 2]; public Box() {} }
class O { public Vector<Slot> list = [Slot(1), Slot(2)]; public Box box = Box(); public O() {} }
i64 make(O o) { o.box = Box(); return 7; }
i64 more(O o) { for (i64 i = 0; i < 100; i += 1) { o.box.values.push(i); } return 8; }
void main() {
	O o = O();
	Vector<Slot> list = o.list;
	o.list[1].change(o, 11);
	Console.print(f"list {list[1].n} {list[1].note.id} {o.list.length}");
	o.list = [Slot(3)];
	try { o.list[0].push(o, 12); } catch (Error e) { Console.print(e.message()); }
	Console.print(f"push {o.list[0].n} {o.list.length}");
	Box box = o.box;
	o.box.slots[1].swap(o, 13);
	Console.print(f"box {box.slots[1].n} {o.box.slots[1].n}");
	box = o.box;
	o.box.array[2] = make(o);
	Console.print(f"array {box.array[2]} {o.box.array[2]}");
	o.box.values[0] = more(o);
	o.box.values[1] += more(o);
	Console.print(f"values {o.box.values[0]} {o.box.values[1]} {o.box.values.length}");
}
""", ["list 11 11 0", GROWS, "push 3 1", "box 13 6", "array 0 7", "values 8 10 202"])
        self.prints("""class Note { public i64 id; public Note(i64 id) { self.id = id; } }
struct Slot {
	public i64 n = 0;
	public Note note = Note(0);
	public @mut void change(O o, i64 id) { o.list = []; self.note = Note(id); self.n = id; }
	public @mut void swap(O o, i64 id) { o.box = Box(); self.note = Note(id); self.n = id; }
}
class Box { public Slot[2] slots = [Slot(5), Slot(6)]; public i64[4] array = [0, 0, 0, 0]; public Vector<i64> values = [1, 2]; public Box() {} }
class O { public Vector<Slot> list = [Slot(1), Slot(2)]; public Box box = Box(); public O() {} }
i64 make(O o) { o.box = Box(); return 7; }
i64 lists(O o) { o.box.values = [5, 6]; return 9; }
void main() {
	O o = O();
	o.list[1].change(o, 11);
	o.list = [Slot(3)];
	o.box.array[2] = make(o);
	Console.print(f"array {o.box.array[2]}");
	o.box.values[1] = lists(o);
	Console.print(f"values {o.box.values[1]}");
	o.box.slots[1].swap(o, 13);
	Console.print(f"box {o.box.slots[1].n}");
}
""", ["array 7", "values 9", "box 6"])

    def test_the_cycle_collector_can_run_while_an_element_changes(self):
        """It starts where an object is made, and ends one whose destructor clears or replaces the list."""
        for act, change, expected in (
                ("o.list.clear();", "o.list[0].run = () => k;", None),
                ("o.list = [];", "o.list[0].run = () => k;", None),
                ("o.list.clear();", "o.list[0].make(9);", ["9 9", "acts"]),
                ("o.list = [];", "o.list[0].make(9);", ["none", "acts done"]),
                ("o.list.clear();", "o.list[0].p = P(5);", ["index 0 out of range for length 0", "none", "acts done"])):
            with self.subTest(act=act, change=change):
                self.prints(LOST % (act, change), expected or ["1 0", ""])

    # Today a task is refused only a method or a setter of an object that another thread has, and no assignment.
    @unittest.expectedFailure
    def test_a_task_cannot_change_an_element_that_another_thread_has(self):
        for change in ("all[0] = Slot(2)", "all[0].id = 2", "all[0].add()", "box.slots[0] = Slot(2)", "box.slots[0].add()"):
            with self.subTest(change):
                source = """struct Slot { public i64 id; @mut public void add() { self.id += 1; } }
class Box { public Slot[1] slots = [Slot(1)]; }
void main() { Vector<Slot> all = [Slot(1)]; Box box = Box(); spawn(() => { CHANGE; }).join(); Console.print(all[0].id + box.slots[0].id); }
""".replace("CHANGE", change)
                told = build(self.package(source), self.folder / "store", check_only=True).diagnostics
                self.assertTrue(told and all("E0136" in each for each in told), told)

    def test_a_changed_element_leaves_what_is_known_about_other_lists(self):
        self.prints("""class Biquad {
	public f32[4] z = [0.0, 0.0, 0.0, 0.0];
	public f32[3] b = [0.5, 0.25, 0.25];
	@realtime public void run(Vector<f32> from, Vector<f32> to) {
		for (i64 i = 0; i < from.length && i < to.length; i += 1) {
			f32 x = from[i];
			f32 y = x * self.b[0] + self.z[0];
			self.z[0] = x * self.b[1] + self.z[1];
			self.z[1] = x * self.b[2];
			self.z[i & 3] += 0.0;
			to[i] = y;
		}
	}
}
void main() {
	Vector<f32> from = [1.0, 0.0, 0.0, 0.0];
	Vector<f32> to = [0.0, 0.0, 0.0, 0.0];
	Biquad().run(from, to);
	Console.print(f"{to[0]} {to[1]} {to[2]} {to[3]}");
}
""", ["0.5 0.25 0.25 0"])
        self.prints("""struct Body {
	public i64 n = 0;
	public @mut i32 change(Vector<Body> bodies, Vector<i32> xs) {
		if (self.n >= 0 && self.n < xs.length) { bodies[0].n = 100; return xs[self.n]; }
		return 0;
	}
}
void main() {
	Vector<Body> bodies = [Body()];
	try { Console.print(f"{bodies[0].change(bodies, [1, 2])}"); } catch (Error e) { Console.print(e.message()); }
}
""", ["index 100 out of range for length 2"])

    def test_a_shorter_vector_is_checked_again(self):
        self.prints("""void cut(Vector<i32> values) { values.pop(); }

void main() {
	Vector<i32> values = [1, 2];
	i32 last = values[1];
	cut(values);
	try { values[1] = last; } catch (Error e) { Console.print(e.message()); }
	Console.print(f"{values.length}");
}
""", ["index 1 out of range for length 1", "1"])

    def test_the_list_keeps_its_length_while_a_method_changes_an_element(self):
        """What moves or ends an element is an error then. What only stores others in the same places isn't."""
        self.prints("""struct Slot {
	public i64 n;
	public Vector<i64> own = [];
	public @mut i64 run(Function<void()> code) { code(); return self.n; }
}
void tell(string name, Function<void(Vector<Slot>)> code) {
	Vector<Slot> all = [Slot(3), Slot(2), Slot(1)];
	try { Console.print(f"{name} {all[0].run(() => { code(all); })}"); }
	catch (RangeOpenError error) { Console.print(f"{name} refused {all.length} {all[0].n}"); }
	all.push(Slot(4));
}
void main() {
	tell("push", (all) => { all.push(Slot(9)); });
	tell("pop", (all) => { all.pop(); });
	tell("insert", (all) => { all.insert(0, Slot(9)); });
	tell("removeAt", (all) => { all.removeAt(0); });
	tell("swapRemove", (all) => { all.swapRemove(0); });
	tell("clear", (all) => { all.clear(); });
	tell("reserve", (all) => { all.reserve(90); });
	tell("resize", (all) => { all.resize(1, Slot(9)); });
	tell("sortBy", (all) => { all.sortBy((a, b) => a.n - b.n); });
	tell("reverse", (all) => { all.reverse(); });
	tell("set", (all) => { all[0] = Slot(9); });
}
""", [*(f"{name} refused 3 3" for name in ("push", "pop", "insert", "removeAt", "swapRemove", "clear", "reserve",
                                          "resize", "sortBy")), "reverse 1", "set 9"])

    def test_counted_parts_of_an_element_are_released(self):
        self.prints("""class Counter { public i64 live = 0; public Counter() {} }

class Node {
	public Counter counter;
	public i32 id;
	public Node(i32 id, Counter counter) { self.id = id; self.counter = counter; counter.live += 1; }
	public ~Node() { self.counter.live -= 1; }
}

struct Slot { public Node node; public string name = "slot"; @mut public void set(Node node) { self.node = node; } }

void fill(Counter counter) {
	Vector<Slot> slots = [Slot(Node(1, counter)), Slot(Node(2, counter))];
	slots[0].node = Node(4, counter);
	slots[1].set(Node(5, counter));
	slots[1].name = "s" + slots[0].name;
	try { slots[2].set(Node(9, counter)); } catch (Error e) { Console.print(e.message()); }
	Console.print(f"{slots[0].node.id} {slots[1].node.id} {slots[1].name} {counter.live}");
}

void main() {
	var counter = Counter();
	fill(counter);
	Console.print(f"{counter.live}");
}
""", ["index 2 out of range for length 2", "4 5 sslot 2", "0"])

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
                with self.assertRaisesRegex(jobs.reader.LanguageError, f"^language/{file}.btrd:[0-9]+: '{feature}': "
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
    def test_the_upper_bits_of_a_number_are_an_index_in_range(self):
        self.prints("""const i32 WORDS = 64 >> 3;
const i32[8] T = [1, 2, 3, 4, 5, 6, 7, 8];
@realtime i32 top(u32 bits) { return T[bits >> 29]; }
@realtime i32 high(u8 bits) { return T[bits >> 5]; }
@realtime i32 half(i32 at) { return at >= 0 && at < 8 ? T[at >> 1] : 0; }
@realtime i32 any(u8 at, u8 by) { return T[(at & 7) >> by]; }
@realtime i32 signed(i32 at) { return T[(at >> 30) + 2]; }
void main() {
	i32[WORDS] words = [0; WORDS];
	Console.print(f"{top(0xFFFFFFFF)} {top(0x20000000)} {high(255)} {half(7)} {any(7, 1)} {any(7, 9)} {words.length}");
	Console.print(f"{signed(-1)} {signed(-2147483648)} {signed(2147483647)}");
}
""", ["8 2 8 4 4 4 8", "2 1 4"])

    def test_a_shift_that_keeps_too_many_bits_proves_nothing(self):
        self.reports("""const i32[8] T = [1, 2, 3, 4, 5, 6, 7, 8];
@realtime i32 a(u32 bits) { return T[bits >> 28]; }
@realtime i32 b(i32 bits) { return T[bits >> 29]; }
@realtime i32 c(u32 bits) { return T[bits >> 32]; }
@realtime i32 d(u32 bits, u32 by) { return T[bits >> by]; }
@realtime i32 e(i32 bits) { return T[bits >> -3]; }
void main() { }
""", [f"Main.btrc:{line}:{column}: {UNPROVEN}" for line, column in ((2, 37), (3, 37), (4, 37), (5, 45), (6, 37))])
