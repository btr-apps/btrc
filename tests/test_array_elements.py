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
GROWS = "a list can't grow or shrink while a MemoryRange of it is open, or while a method changes one of its values"
LOST = """class P { public i64 id; public Function<i64()>? run = null; public P(i64 id) { self.id = id; } }
struct Slot {
	public i64 n = 0;
	public P p = P(0);
	public Function<i64()>? run = null;
	public @mut void make(Held held, i64 id) { P made = after(held, P(id)); self.p = made; self.n = id; }
}
class O { public Vector<Slot> list = [Slot(1), Slot(2)]; public O() {} }
class Last {
	Function<void()> act;
	public Last(Function<void()> act) { self.act = act; }
	~Last() { try { Function<void()> f = self.act; f(); } catch (IError e) { } }
}
class Held { public Last? last = null; }
/// Gives `value` back, and ends the object that acts before that.
T after<T>(Held held, T value) {
	held.last = null;
	return value;
}
void main() {
	Vector<string> said = [];
	O o = O();
	i64 k = 3;
	Held held = Held();
	held.last = Last(() => { said.push("acts"); %s said.push("done"); });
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

    def test_what_was_checked_for_null_is_still_checked(self):
        self.prints(BODY + """
class World {
	Vector<Body>? bodies = [Body(1), Body(2)];
	public const Vector<Body> all = [Body(1), Body(2)];
	public void first(i32? at, f32? by) {
		if (at != null && by != null) {
			self.all[at].x = by;
			self.all[at].scale(by);
			self.all[at].at[at] += by;
		}
		if (at == null) { return; }
		self.all[at].hits += 1;
		const Vector<Body>? bodies = self.bodies;
		if (bodies != null) { bodies[at].hits = at + 6; Console.print(bodies[at].hits); }
	}
}

void main() {
	var world = World();
	world.first(1, 3);
	world.first(null, 5);
	world.first(1, null);
	Console.print(f"{world.all[1].x} {world.all[1].at[1]} {world.all[1].hits} {world.all[0].x}");
}
""", ["7", "7", "9 3 2 1"])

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

    def test_an_index_is_read_before_the_value(self):
        """From left to right: the call changes the index, and one of them the whole array, after the place is known."""
        self.prints("""struct Cell { public i32 n; public i32[3] row; }
class Owner {
	public i32 at = 0;
	public i32[3] a = [1, 2, 3];
	public Cell[2] cells = [Cell(5, [10, 20, 30]); 2];
	public i32[3][2] rows = [[1, 2], [3, 4], [5, 6]];
	public Owner() {}
}
i32 step(Owner o) { o.at += 1; return 9; }
i32 fill(Owner o) { o.a = [7, 7, 7]; o.at = 2; return 9; }
void show(string what, i32[3] a, i32 at) { Console.print(f"{what} {a[0]} {a[1]} {a[2]} at {at}"); }
void main() {
	Owner o = Owner();
	i32[3] a = [1, 2, 3];
	a[o.at] = step(o); show("local", a, o.at);
	o.a[o.at] = step(o); show("field", o.a, o.at);
	o.at = 0;
	o.cells[o.at].row[o.at + 1] = step(o); show("in a struct", o.cells[0].row, o.at); show("the other", o.cells[1].row, o.at);
	o.at = 0;
	o.cells[o.at].n = step(o); Console.print(f"part {o.cells[0].n} {o.cells[1].n}");
	o.at = 0;
	o.rows[o.at][o.at] = step(o); Console.print(f"rows {o.rows[0][0]} {o.rows[1][1]}");
	o.at = 0;
	o.a[o.at] += step(o); show("add", o.a, o.at);
	o.at = 0;
	o.a[o.at] = fill(o); show("whole", o.a, o.at);
}
""", ["local 9 2 3 at 1", "field 1 9 3 at 2", "in a struct 10 9 30 at 1", "the other 10 20 30 at 1", "part 9 5",
             "rows 9 4", "add 10 9 3 at 1", "whole 9 7 7 at 2"])

    def test_the_index_is_checked_once(self):
        """A write without a check doesn't throw, which is what @realtime needs, so the build is the proof that a
        proven index has none, and an index that isn't proven is refused at the read, not at the write. A call of
        another function would end the proof. A @mut method that can't allocate and calls nothing doesn't."""
        self.prints(BODY.replace("@mut public void", "@realtime @mut public void") + """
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
""", ["Main.btrc:10:55: E0136: 'at' forbids 'throws', reached 'throws' via at > Vector.place > throwOutside",
      "Main.btrc:10:55: E0136: 'at' forbids 'allocates', reached 'allocates' via at > Vector.place > throwOutside"])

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
""", ["list 11 11 0", GROWS, "push 3 1", "box 13 6", "array 7 0", "values 8 10 202"])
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
""", ["array 0", "values 6", "box 6"])

    def test_a_destructor_can_run_while_an_element_changes(self):
        """It clears or replaces the list where the new value or the method ends its object. Where a function value is made,
        nothing else runs."""
        for act, change, expected in (
                ("o.list.clear();", "o.list[0].run = () => k;", None),
                ("o.list = [];", "o.list[0].run = () => k;", None),
                ("o.list.clear();", "o.list[0].make(held, 9);", ["9 9", "acts"]),
                ("o.list = [];", "o.list[0].make(held, 9);", ["none", "acts done"]),
                ("o.list.clear();", "o.list[0].p = after(held, P(5));", ["index 0 out of range for length 0", "none", "acts done"])):
            with self.subTest(act=act, change=change):
                self.prints(LOST % (act, change), expected or ["1 0", ""])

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
	tell("exchange", (all) => { all.exchangeWith([Slot(9)]); });
	tell("exchange with", (all) => { Vector<Slot> other = [Slot(9)]; other.exchangeWith(all); });
	tell("reverse", (all) => { all.reverse(); });
	tell("set", (all) => { all[0] = Slot(9); });
}
""", [*(f"{name} refused 3 3" for name in ("push", "pop", "insert", "removeAt", "swapRemove", "clear", "reserve",
                                          "resize", "sortBy", "exchange", "exchange with")), "reverse 1", "set 9"])

    def test_two_lists_exchange_their_values(self):
        self.prints("""void main() {
	Vector<string> one = ["a", "b", "c"];
	Vector<string> two = Vector<string>(100);
	two.push("d");
	one.exchangeWith(two);
	two.push("e");
	one.push("f");
	Console.print(f"{one[0]}{one[1]} {one.length}, {two[0]}{two[1]}{two[2]}{two[3]} {two.length}");
	one.exchangeWith(one);
	Console.print(f"{one[0]}{one[1]} {one.length}");
	MemoryRange<string> held = one.memoryRange();
	try { two.exchangeWith(one); } catch (RangeOpenError error) { Console.print(f"refused {two.length} {held[0]}"); }
}
""", ["df 2, abce 4", "df 2", "refused 4 d"])

    def test_a_method_changes_the_list_that_its_struct_is_in(self):
        """Its `self` is an element then, so a store into the list ends what was known about its fields."""
        self.prints("""struct Voice {
	public i64 n;
	public i32 other;
	@mut public i32 run(Vector<Voice> all, i32[4] a) {
		if (self.n >= 0 && self.n < 4) {
			all[0].n = 100;
			return a[self.n];
		}
		return 0;
	}
	@mut public i32 whole(Vector<Voice> all, i32[4] a) {
		if (self.n >= 0 && self.n < 4) {
			all[0] = Voice(100, 1);
			return a[self.n];
		}
		return 0;
	}
}
struct Pair { public Voice voice; }
class Owner {
	public Voice[2] voices = [Voice(2, 3); 2];
	public Pair[2] pairs = [Pair(Voice(2, 3)); 2];
	public Owner() {}
}
struct Slot {
	public i64 n;
	@mut public i32 run(Slots all, i32[4] a) {
		if (self.n >= 0 && self.n < 4) {
			all.slots[0].n = 100;
			return a[self.n];
		}
		return 0;
	}
	@mut public i32 pair(Slots all, i32[4] a) {
		if (self.n >= 0 && self.n < 4) {
			all.pairs[0].slot = Slot(100);
			return a[self.n];
		}
		return 0;
	}
}
struct SlotPair { public Slot slot; }
class Slots { public Slot[2] slots = [Slot(1); 2]; public SlotPair[2] pairs = [SlotPair(Slot(1)); 2]; public Slots() {} }
void tell(string what, IndexError error) { Console.print(f"{what} {error.index}"); }
void main() {
	Vector<Voice> all = [Voice(1, 2), Voice(2, 3)];
	try { Console.print(all[0].run(all, [1, 2, 3, 4])); } catch (IndexError error) { tell("run", error); }
	all[0].n = 1;
	try { Console.print(all[0].whole(all, [1, 2, 3, 4])); } catch (IndexError error) { tell("whole", error); }
	Slots slots = Slots();
	try { Console.print(slots.slots[0].run(slots, [1, 2, 3, 4])); } catch (IndexError error) { tell("slot", error); }
	slots.slots[0].n = 1;
	try { Console.print(slots.pairs[0].slot.pair(slots, [1, 2, 3, 4])); } catch (IndexError error) { tell("pair", error); }
}
""", ["run 100", "whole 100", "slot 100", "pair 100"])

    def test_a_method_that_calls_nothing_changes_its_own_structure(self):
        """And each element of a list or an array that can be that structure. All else that is known goes on."""
        self.prints("""struct Voice {
	public i64 n = 0;
	public i32[4] taps = [1, 2, 3, 4];
	@realtime @mut public void bump() { self.n += 100; self.taps[3] = 50; }
	@mut public i32 same(Vector<Voice> all, i32[4] a) {
		if (self.n >= 0 && self.n < 4) { all[0].bump(); return a[self.n]; }
		return 0;
	}
	@mut public i32 loop(Vector<Voice> all) { i32 sum = 0; for each in self.taps { all[0].bump(); sum += each; } return sum; }
}
struct Cell { public i32 n = 1; @realtime @mut public void bump() { self.n += 100; } }
class Bank {
	public Voice voice = Voice(); public Cell[3] cells = [Cell(); 3]; public i64 at = 1;
	public Bank() {}
	public i32 own(i32[4] a) {
		if (self.voice.n >= 0 && self.voice.n < 4) { self.voice.bump(); return a[self.voice.n]; }
		return 0;
	}
	public i32 loop() { i32 sum = 0; for each in self.cells { self.cells[2].bump(); sum += each.n; } return sum; }
	public i32 taps() { i32 sum = 0; for each in self.voice.taps { self.voice.bump(); sum += each; } return sum; }
	@realtime public i32 kept(i32[4] a) {
		if (self.at >= 0 && self.at < 4) { self.voice.bump(); self.cells[1].bump(); return a[self.at]; }
		return 0;
	}
}
void tell(string what, IndexError error) { Console.print(f"{what} {error.index}"); }
void main() {
	Vector<Voice> all = [Voice(1)];
	try { Console.print(all[0].same(all, [1, 2, 3, 4])); } catch (IndexError error) { tell("same", error); }
	all[0] = Voice(1);
	Console.print(all[0].loop(all));
	Bank bank = Bank();
	try { Console.print(bank.own([1, 2, 3, 4])); } catch (IndexError error) { tell("own", error); }
	Console.print(f"{bank.loop()} {bank.loop()}");
	bank.voice = Voice(1);
	Console.print(f"{bank.taps()} {bank.kept([5, 6, 7, 8])}");
}
""", ["same 101", "10", "own 100", "3 303", "10 6"])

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

    def test_an_operand_that_changes_the_index_of_another(self):
        """The sum reads the old index before next runs. A second read after next sees the new one."""
        self.prints("""class O { public i32 i = 0; public i32[4] a = [1, 2, 3, 4]; public i32[2][4] rows = [[1, 2, 3, 4], [5, 6, 7, 8]]; public O() {} }
i32[4] later(O o) { o.i = 90000000; return [1, 2, 3, 4]; }
i32 row(O o) { o.i = 90000000; return 1; }
i32 next(O o) { o.i = 90000000; return 0; }
void tell(string what, Function<i32()> code) { try { Console.print(f"{what} {code()}"); } catch (IndexError e) { Console.print(f"{what} caught {e.index}"); } }
void main() {
	tell("array", () => { O o = O(); if (o.i >= 0 && o.i < 4) { return later(o)[o.i]; } return -1; });
	tell("row", () => { O o = O(); if (o.i >= 0 && o.i < 4) { return o.rows[row(o)][o.i]; } return -1; });
	tell("sum", () => { O o = O(); if (o.i >= 0 && o.i < 4) { return o.a[o.i + next(o)]; } return -1; });
	tell("both", () => { O o = O(); if (o.i >= 0 && o.i < 4) { return o.a[o.i] + next(o) + o.a[o.i]; } return -1; });
	tell("before", () => { O o = O(); if (o.i >= 0 && o.i < 4) { return o.a[o.i] + next(o); } return -1; });
	tell("write", () => { O o = O(); if (o.i >= 0 && o.i < 4) { o.a[o.i] = next(o); return o.a[0]; } return -1; });
	tell("part", () => { O o = O(); if (o.i >= 0 && o.i < 4) { o.rows[1][o.i] = next(o); return o.rows[1][0]; } return -1; });
}
""", ["array caught 90000000", "row caught 90000000", "sum 1", "both caught 90000000", "before 1", "write 0", "part 0"])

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

    def test_a_loop_that_copies_a_large_array_is_an_error(self):
        self.prints("""const u8[40000] ALL = [7; 40000];
class Big {
	public u8[40000] all = [1; 40000];
	public Big() {}
	public i64 sum() { i64 sum = 0; for each in self.all { sum += each; } return sum; }
}
i64 one(u8 n) { return i64(n); }
void main() {
	i64 sum = 0;
	for each in ALL { sum += one(each); }
	Console.print(f"{sum} {Big().sum()}");
}
""", ["280000 40000"])
        self.reports("""class Big {
	public u8[40000] all = [0; 40000];
	public u8[2][20000] rows = [[0; 20000]; 2];
	public Big() {}
	public void set() { self.all[0] = 1; }
	public i64 calls() { i64 sum = 0; for each in self.all { sum += each; self.set(); } return sum; }
	public i64 row(i32 at) { i64 sum = 0; for each in self.rows[at] { sum += each; } return sum; }
}
void main() {}
""", [f"Main.btrc:{at}: E0103: this takes {size} bytes, and 16384 is the most on the stack: it is copied here. "
      "Use an index, or a MemoryRange" for at, size in (("6:52", 40000), ("7:61", 20000))])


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
