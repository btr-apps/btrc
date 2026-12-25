"""Objects that other threads can reach, and what realtime code lets go of last. That waits until the realtime code is over
or, if other threads could reach the object, until `main`'s thread ends an object that has a destructor, or a call from C."""

import unittest

from test_language import Case

# Only the thread that took the guard can set a bit in it. A part that ends on any other thread
# records its bit separately, even if it ends before the worker returns from realtime code.
PARTS = """
import Library.Core.Collections.{Array, Deque};

class Ended {
	public MutexGuard<i64> onMain = Mutex<i64>(0).lock();
	public Atomic<i64> elsewhere = Atomic<i64>(0);
}
class Part {
	Ended ended;
	i64 bit;
	public Part(Ended ended, i64 number) { self.ended = ended; self.bit = 1 << number; }
	~Part() {
		try {
			self.ended.onMain.value |= self.bit;
		} catch (IError wrongThread) {
			self.ended.elsewhere.add(self.bit);
		}
	}
	public void touch() {}
}
struct Pair {
	public i64 number;
	public Part? part = null;
	public Pair(i64 number) { self.number = number; }
	@mut public void fill(Part part) { self.part = part; }
	@mut public i64 give(Part part) { self.part = part; return self.number; }
}
struct Around {
	public Pair pair = Pair(1);
	@mut public void fill(Part part) { self.pair.fill(part); }
}
enum Kind { None, One(Part part) }
class Inner {
	public Part? part = null;
}
class Box {
	public Ended ended = Ended();
	public Part? field = null;
	public Inner? inner = null;
	public Pair pair = Pair(1);
	public Pair? maybe = null;
	public Around? around = null;
	public (i64, Part)? both = null;
	public Kind kind = Kind.None;
	public Function<void()>? run = null;
	public Vector<Part>? list = null;
	public Vector<Part?>? slots = null;
	public Map<string, Part>? map = null;
	public Array<Inner>? array = null;
	public Deque<Part>? deque = null;
	public Vector<Pair>? pairs = null;
	public Pair[1] fixed = [Pair(1)];
	@send @realtime void clear() {
		self.field = null;
		self.inner = null;
		self.pair.part = null;
		self.maybe = null;
		self.around = null;
		self.both = null;
		self.kind = Kind.None;
		self.run = null;
		self.list = null;
		self.slots = null;
		self.map = null;
		self.array = null;
		self.deque = null;
		self.pairs = null;
		self.fixed[0].part = null;
	}
}
Function<void()> touches(Part part) { return () => part.touch(); }
void fill(Box box) {
	Ended ended = box.ended;
	box.field = Part(ended, 0);
	Inner inner = Inner();
	box.inner = inner;
	inner.part = Part(ended, 1);
	box.pair.fill(Part(ended, 2));
	Pair pair = Pair(1);
	pair.give(Part(ended, 3));
	box.maybe = pair;
	Around around = Around();
	around.fill(Part(ended, 4));
	box.around = around;
	box.both = (1, Part(ended, 5));
	box.kind = Kind.One(Part(ended, 6));
	box.run = touches(Part(ended, 7));
	Vector<Part> list = Vector<Part>();
	list.push(Part(ended, 8));
	box.list = list;
	list.push(Part(ended, 9));
	list.insert(0, Part(ended, 10));
	Vector<Part?> slots = Vector<Part?>();
	slots.push(null);
	box.slots = slots;
	slots[0] = Part(ended, 11);
	Map<string, Part> map = Map<string, Part>();
	box.map = map;
	map["a"] = Part(ended, 12);
	Array<Inner> array = Array<Inner>(1, Inner());
	box.array = array;
	Inner other = Inner();
	other.part = Part(ended, 13);
	array[0] = other;
	Deque<Part> deque = Deque<Part>();
	box.deque = deque;
	deque.pushBack(Part(ended, 14));
	deque.pushFront(Part(ended, 15));
	Vector<Pair> pairs = Vector<Pair>();
	pairs.push(Pair(1));
	box.pairs = pairs;
	Pair last = Pair(2);
	last.fill(Part(ended, 16));
	pairs[0] = last;
	box.fixed[0].part = Part(ended, 17);
}
"""

# `f` drops the last reference to a Part, which had one owner after `make` and two after `share`.
DROP = """
class Count { public i64 gone = 0; public i64 inside = 0; public bool found = false; }
class Part { Count count; public Part(Count count) { self.count = count; } ~Part() { self.count.gone += 1; } }
class Holder { public Part? held = null; @weak public Part? weak = null; }
void make(Holder a, Count count) { a.held = Part(count); }
void share(Holder a, Count count) { Part part = Part(count); a.held = part; }
@realtime void f(Holder a) { a.held = null; }
@realtime void look(Holder a, Count count) { f(a); count.inside = count.gone; count.found = a.weak != null; }
"""


class RealtimeCode(Case):
    def test_it_ends_nothing(self):
        self.prints(["0", "1"], "Count count = Count();", "Holder a = Holder();", "make(a, count);", "look(a, count);",
                    "Console.print(count.inside);", "Console.print(count.gone);", before=DROP, corpus="Gallery")

    def test_what_it_drops_ends_beside_another_thread(self):
        self.prints(["0"], "Count count = Count();", "Holder a = Holder();", "Atomic<bool> stop = Atomic<bool>(false);",
                    "var other = spawn(() => { while (!stop.get()) { i64 cores = Thread.cpuCount(); } });",
                    "for (i64 n = 0; n < 1000; n += 1) { share(a, count); f(a); }",
                    "i64 left = 1000 - count.gone;", "stop.set(true);", "other.join();", "Console.print(left);",
                    before=DROP, corpus="Gallery")

    def test_a_weak_reference_to_what_it_drops(self):
        # The object waits to end, and a weak reference no longer finds it.
        self.prints(["true", "false 0 1"], "Count count = Count();", "Holder a = Holder();", "make(a, count);",
                    "a.weak = a.held;", "Console.print(a.weak != null);", "look(a, count);",
                    'Console.print(f"{count.found} {count.inside} {count.gone}");', before=DROP, corpus="Gallery")


class SharedObjects(Case):
    def test_a_valid_index_allocates_nothing_when_storing_a_reference(self):
        self.prints(["0", "true"], "Slots slots = Slots();", "Item item = Item();",
                    "i64 before = Runtime.allocationCount();", "slots.set(1, item);",
                    "Console.print(Runtime.allocationCount() - before);", "Console.print(slots.all[1].item != null);",
                    before="""import Library.Core.Memory.Runtime;
class Item {}
struct Slot { public Item? item = null; }
class Slots {
    public Slot[2] all = [Slot(); 2];
    public void set(i64 index, Item item) { self.all[index].item = item; }
}
""", corpus="Gallery")

    def test_what_a_thread_lets_go_of_in_realtime_code_ends_on_the_thread_of_main(self):
        # Fill either before the worker can reach the box or after it has started. The guard keeps
        # it from clearing a half-filled box. Neither thread takes a lock in realtime code.
        # Main's own Part must bring all 18 deferred destructors with it when it ends.
        for before, after in (("fill(writing.value);", ""), ("", "fill(writing.value);")):
            with self.subTest(before=before):
                self.prints(["0", str((1 << 18) - 1), "0"], "Mutex<Box> box = Mutex<Box>(Box());",
                            "MutexGuard<Box> writing = box.lock();", before,
                            "Atomic<bool> started = Atomic<bool>(false);", "VoidTask other = spawn(() => {",
                            "    started.set(true);", "    box.lock().value.clear();", "});",
                            "while (!started.get()) {}", after, "writing.unlock();", "other.join();",
                            "MutexGuard<Box> reading = box.lock();", "Ended ended = reading.value.ended;",
                            "i64 early = ended.onMain.value;", "{ Part own = Part(Ended(), 0); }",
                            "i64 finished = ended.onMain.value;", "Console.print(early);", "Console.print(finished);",
                            "Console.print(ended.elsewhere.get());",
                            before=PARTS, corpus="Gallery")

    def test_an_object_that_its_parent_shared_before_its_fields_had_values(self):
        # An object that isn't marked as shared would end on the other thread, at once, and count its references wrongly.
        self.prints(["0", "5"], "Mutex<Box> box = Mutex<Box>(Box());", "Atomic<bool> filled = Atomic<bool>(false);",
                    "VoidTask other = spawn(() => {", "    while (!filled.get()) {}",
                    "    Base? base = box.lock().value.base;", "    if (base != null) { base.clear(); }", "});",
                    "{ MutexGuard<Box> writing = box.lock(); Kid(writing.value); }", "filled.set(true);", "other.join();",
                    "Console.print(Ends.all.get());", "{ Part own = Part(); }", "Console.print(Ends.all.get());",
                    before="""class Ends { public static Atomic<i64> all = Atomic<i64>(0); }
class Part { public Part() {} ~Part() { Ends.all.add(1); } }
class Box { public Base? base = null; }
class Base { public Base(Box box) { box.base = self; } @send @realtime public void clear() {} }
class Kid extends Base {
    public Part? one = Part();
    public Part?[2] two = [Part(), Part()];
    public Vector<Part>? three = [Part()];
    public Kid(Box box) { super(box); }
    @send @realtime public override void clear() { self.one = null; self.two = [null, null]; self.three = null; }
}
""", corpus="Gallery")


if __name__ == "__main__":
    unittest.main()
