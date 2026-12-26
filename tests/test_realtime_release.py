"""Read the destructor count twice, just after the drop and back in ordinary code.
A realtime call prints 01. A direct inline call from ordinary code prints 11."""
from __future__ import annotations

import unittest

from test_cycles import CycleCase

BEFORE = """
import Library.Core.Collections.Array;

class Counter {
	public i64 made = 0;
	public i64 gone = 0;
	public i64 alive { get => self.made - self.gone; }
	private i64 during = -1;

	// A compound assignment or a loop can call more than once. Record the first drop.
	@inline @realtime public void observe() {
		if (self.during < 0) { self.during = self.gone; }
	}
	public string timing { get => f"{self.during}{self.gone}"; }
}
class Made {
	public Counter of;
	public Made? other = null;
	public Made(Counter of) { self.of = of; of.made += 1; }
	~Made() { self.of.gone += 1; }
}
struct Slot {
	public Made held;
	@inline @realtime @mut public void put(Made made) { self.held = made; }
}
class Holder {
	public Made? held = null;
	public Counter count;
	public Holder(Counter of) { self.count = of; self.held = Made(of); }
	@inline @realtime public void clear() { self.held = null; self.count.observe(); }
}
@realtime void drop(Holder holder) { holder.held = null; holder.count.observe(); }
@inline @realtime void dropInline(Holder holder) { holder.held = null; holder.count.observe(); }
@realtime void dropInside(Holder holder) { dropInline(holder); }

void fillList(Vector<Made> list, i64 at, Counter of) {
	Made made = Made(of);
	if (at >= 0 && at < list.length) { list[at] = made; }
}
void fillArray(Array<Made> array, i64 at, Counter of) {
	Made made = Made(of);
	if (at >= 0 && at < array.length) { array[at] = made; }
}
i64 inList(Counter of) {
	Vector<Made> list = [Made(of)];
	for (i64 n = 0; n < 1000; n += 1) { fillList(list, 0, of); }
	return of.alive;
}
i64 inArray(Counter of) {
	Array<Made> array = Array<Made>(1, Made(of));
	for (i64 n = 0; n < 1000; n += 1) { fillArray(array, 0, of); }
	return of.alive;
}
i64 inMap(Counter of) {
	Map<i64, Made> map = Map<i64, Made>();
	for (i64 n = 0; n < 1000; n += 1) { Made made = Made(of); map[0] = made; }
	return of.alive;
}
i64 inStruct(Counter of) {
	Slot slot = Slot(Made(of));
	for (i64 n = 0; n < 1000; n += 1) { Made made = Made(of); slot.put(made); }
	return of.alive;
}
void fillAll() {
	Console.print(f"{inList(Counter())} {inArray(Counter())} {inMap(Counter())} {inStruct(Counter())}");
}
string timing(Counter of, Function<void(Holder)> drops) {
	Holder holder = Holder(of);
	drops(holder);
	return of.timing;
}
"""
# Each way to a method through an interface, an abstract class or a function value, in a class whose methods are inline,
# one whose methods aren't, and a struct. In the test, `known` is a variable whose class the compiler knows, so the call
# skips the object's table.
WAYS = """
interface Clears { @realtime void clear(); @realtime i64 cleared { get; } }
abstract class Clearer { @realtime public abstract void empty(); }
class Fast extends Clearer implements Clears {
	public Made? held = null;
	public Counter count;
	public Fast(Counter of) { self.count = of; self.held = Made(of); }
	@inline @realtime public void clear() { self.held = null; self.count.observe(); }
	@inline @realtime public i64 cleared { get { self.held = null; self.count.observe(); return 1; } }
	@inline @realtime public override void empty() { self.held = null; self.count.observe(); }
}
class Plain extends Clearer implements Clears {
	public Made? held = null;
	public Counter count;
	public Plain(Counter of) { self.count = of; self.held = Made(of); }
	@realtime public void clear() { self.held = null; self.count.observe(); }
	@realtime public i64 cleared { get { self.held = null; self.count.observe(); return 1; } }
	@realtime public override void empty() { self.held = null; self.count.observe(); }
}
struct Small implements Clears {
	public Holder of;
	@inline @realtime public void clear() { self.of.held = null; self.of.count.observe(); }
	@inline @realtime public i64 cleared { get { self.of.held = null; self.of.count.observe(); return 1; } }
}
class More extends Holder {
	public More(Counter of) { super(of); }
	public void clearIt() { super.clear(); }
	@inline @noThrow @alloc(none) @ui public void alike() { self.held = null; self.count.observe(); }
}
void render(@realtime Function<void()> clear) { clear(); }
void viaTable(Clears any) { any.clear(); }
i64 readTable(Clears any) { return any.cleared; }
void viaClass(Clearer any) { any.empty(); }
string through(Function<Clears(Counter)> make) {
	string ends = "";
	for (i64 way = 0; way < 3; way += 1) {
		Counter of = Counter();
		Clears any = make(of);
		if (way == 0) { viaTable(any); } else if (way == 1) { i64 one = readTable(any); } else { render(any.clear); }
		ends = f"{ends}{of.timing}";
	}
	return ends;
}
string inherited(Function<Clearer(Counter)> make) {
	Counter of = Counter();
	Clearer any = make(of);
	viaClass(any);
	Counter other = Counter();
	Clearer next = make(other);
	render(next.empty);
	return f"{of.timing}{other.timing}";
}
"""


class RealtimeRelease(CycleCase):
    def test_a_function_given_to_realtime_code_must_promise_every_restriction(self):
        # @noThrow @alloc(none) @ui still allows an unbounded loop.
        for use in ("render(more.alike);", "@realtime Function<void()>? may = more.alike;",
                    "var value = more.alike; render(value);"):
            with self.subTest(use):
                result = self.program(("More more = More(Counter());", use), BEFORE + WAYS, "Gallery", {}).build()
                self.assertEqual(1, len(result.diagnostics), result.diagnostics)
                self.assertIn("error E0103: expected @realtime Function<void()>", result.diagnostics[0])


if __name__ == "__main__":
    unittest.main()
