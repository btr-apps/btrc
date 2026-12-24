"""When an object ends that a @realtime function lets go of and that can be in a cycle: at once in an @inline function
that ordinary code calls directly, and later after any other call of realtime code."""
from __future__ import annotations

import unittest

from test_cycles import CycleCase

BEFORE = """
import Library.Core.Collections.Array;

class Counter { public i64 made = 0; public i64 gone = 0; public i64 alive { get => self.made - self.gone; } }
class Made {
	public Counter of;
	public Made? other = null;  // so it can be in a cycle, and the collector has to know it
	public Made(Counter of) { self.of = of; of.made += 1; }
	~Made() { self.of.gone += 1; }
}
struct Slot {
	public Made held;
	@inline @realtime @mut public void put(Made made) { self.held = made; }
}
class Holder {
	public Made? held = null;
	public Holder(Counter of) { Made made = Made(of); self.held = made; }
	@inline @realtime public void clear() { self.held = null; }
}
@realtime void drop(Holder holder) { holder.held = null; }
@inline @realtime void dropInline(Holder holder) { holder.held = null; }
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
i64 gone(Counter of, Function<void(Holder)> drops) {
	Holder holder = Holder(of);
	drops(holder);
	return of.gone;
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
	public Fast(Counter of) { Made made = Made(of); self.held = made; }
	@inline @realtime public void clear() { self.held = null; }
	@inline @realtime public i64 cleared { get { self.held = null; return 1; } }
	@inline @realtime public override void empty() { self.held = null; }
}
class Plain extends Clearer implements Clears {
	public Made? held = null;
	public Plain(Counter of) { Made made = Made(of); self.held = made; }
	@realtime public void clear() { self.held = null; }
	@realtime public i64 cleared { get { self.held = null; return 1; } }
	@realtime public override void empty() { self.held = null; }
}
struct Small implements Clears {
	public Holder of;
	@inline @realtime public void clear() { self.of.held = null; }
	@inline @realtime public i64 cleared { get { self.of.held = null; return 1; } }
}
class More extends Holder {
	public More(Counter of) { super(of); }
	public void clearIt() { super.clear(); }
	@inline @noThrow @alloc(none) @ui public void alike() { self.held = null; }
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
		ends = f"{ends}{of.gone}";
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
	return f"{of.gone}{other.gone}";
}
"""
OPERATORS = """
interface Voices {
	i64 length { get; }
	@realtime i64 operator [](i64 index);
	@realtime void operator []=(i64 index, i64 value);
	@realtime void put(i64 index, i64 value);
}
class Pool implements Voices {
	public Made? held = null;
	public Pool(Counter of) { Made made = Made(of); self.held = made; }
	@inline public i64 length { get => 4; }
	@inline @realtime public i64 operator [](i64 index) { self.held = null; return index; }
	@inline @realtime public void operator []=(i64 index, i64 value) { self.held = null; }
	@proven(index < length => putFast) @inline @realtime public void put(i64 index, i64 value) {}
	@inline @realtime public void putFast(i64 index, i64 value) { self.held = null; }
}
"""
BESIDE = ("Atomic<bool> stop = Atomic<bool>(false);", "Atomic<bool> began = Atomic<bool>(false);",
          "var other = spawn(() => { began.set(true); while (!stop.get()) { i64 count = Thread.cpuCount(); } });",
          "while (!began.get()) { i64 count = Thread.cpuCount(); }")
END = ("stop.set(true);", "other.join();")


class RealtimeRelease(CycleCase):
    def test_an_inline_function_ends_what_it_overwrites_at_once(self):
        self.prints(["1 1 1 1", "1 1 1 1"], "fillAll();", *BESIDE, "fillAll();", *END, before=BEFORE)

    def test_realtime_code_leaves_it_to_ordinary_code(self):
        self.prints(["called 0", "inside 0", "value 0", "inline value 0", "method value 0", "inline 1"],
                    "Holder one = Holder(Counter());", "Made? made = one.held;", "Counter of = Counter();",
                    "Holder a = Holder(of);", "drop(a);", 'Console.print(f"called {of.gone}");',
                    "of = Counter();", "Holder b = Holder(of);", "dropInside(b);",
                    'Console.print(f"inside {of.gone}");',
                    'Console.print(f"value {gone(Counter(), drop)}");',
                    'Console.print(f"inline value {gone(Counter(), dropInline)}");',
                    "of = Counter();", "Holder c = Holder(of);", "Function<void()> clear = c.clear;", "clear();",
                    'Console.print(f"method value {of.gone}");',
                    "of = Counter();", "Holder d = Holder(of);", "dropInline(d);",
                    'Console.print(f"inline {of.gone}");',
                    before=BEFORE)

    def test_a_call_through_a_table_or_a_value_ends_nothing(self):
        self.prints(["interface 000 000 000", "abstract class 00 00", "known 000", "direct 111"],
                    'Console.print(f"interface {through((of) => Fast(of))} {through((of) => Plain(of))} "'
                    ' + through((of) => Small(Holder(of))));',
                    'Console.print(f"abstract class {inherited((of) => Fast(of))} {inherited((of) => Plain(of))}");',
                    "Counter a = Counter();", "Clears known = Fast(a);", "known.clear();",
                    "Counter b = Counter();", "Clears read = Fast(b);", "i64 one = read.cleared;",
                    "Counter c = Counter();", "Clears small = Small(Holder(c));", "small.clear();",
                    'Console.print(f"known {a.gone}{b.gone}{c.gone}");',
                    "Counter d = Counter();", "Fast fast = Fast(d);", "fast.clear();",
                    "Counter e = Counter();", "More more = More(e);", "more.clearIt();",
                    "Counter g = Counter();", "More alike = More(g);", "Function<void()> clear = alike.alike;",
                    "clear();",
                    'Console.print(f"direct {d.gone}{e.gone}{g.gone}");', before=BEFORE + WAYS)

    def test_an_operator_or_a_proven_call_of_a_known_object_ends_nothing(self):
        self.prints(["known 0000", "direct 1111"],
                    "Counter a = Counter();", "Voices read = Pool(a);", "i64 one = read[1];",
                    "Counter b = Counter();", "Voices written = Pool(b);", "written[1] = 2;",
                    "Counter c = Counter();", "Voices both = Pool(c);", "both[1] += 2;",
                    "Counter d = Counter();", "Voices proven = Pool(d);",
                    "for (i64 n = 0; n < proven.length; n += 1) { proven.put(n, 1); }",
                    'Console.print(f"known {a.gone}{b.gone}{c.gone}{d.gone}");',
                    "Counter e = Counter();", "Pool pool = Pool(e);", "i64 two = pool[1];",
                    "Counter f = Counter();", "Pool next = Pool(f);", "next[1] = 2;",
                    "Counter g = Counter();", "Pool other = Pool(g);", "other[1] += 2;",
                    "Counter h = Counter();", "Pool last = Pool(h);",
                    "for (i64 n = 0; n < last.length; n += 1) { last.put(n, 1); }",
                    'Console.print(f"direct {e.gone}{f.gone}{g.gone}{h.gone}");', before=BEFORE + OPERATORS)

    def test_a_function_that_realtime_code_is_given_ends_nothing(self):
        self.prints(["given 000", "ordinary 1"],
                    "Counter a = Counter();", "More first = More(a);", "render(first.alike);",
                    "Counter b = Counter();", "More second = More(b);",
                    "@realtime Function<void()>? may = second.alike;", "if (may != null) { may(); }",
                    "Counter c = Counter();", "More third = More(c);", "var value = third.alike;", "render(value);",
                    'Console.print(f"given {a.gone}{b.gone}{c.gone}");',
                    "Counter d = Counter();", "More fourth = More(d);", "Function<void()>? any = fourth.alike;",
                    "if (any != null) { any(); }", 'Console.print(f"ordinary {d.gone}");', before=BEFORE + WAYS)


if __name__ == "__main__":
    unittest.main()
