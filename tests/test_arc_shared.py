"""Objects that other threads can reach, and what realtime code lets go of last: that waits for ordinary code of the thread
that the object belongs to, which is the one of `main` if others could reach it."""

import unittest

from test_language import Case

# A Part sets its bit when it ends. `Box.work` runs on another thread: it lets go of all of them in realtime code.
PARTS = """
import Library.Core.Collections.{Array, Deque};

class Ended {
	public i64 parts = 0;
}
class Part {
	Ended ended;
	i64 bit;
	public Part(Ended ended, i64 number) { self.ended = ended; self.bit = 1 << number; }
	~Part() { self.ended.parts |= self.bit; }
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
	public Atomic<bool> go = Atomic<bool>(false);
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
	@send public void work() {
		while (!self.go.get()) {}
		self.clear();
	}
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
	}
}
Function<void()> touches(Part part) { return () => part.touch(); }
void fill(Box box, Ended ended) {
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
}
"""

# `f` drops the last reference to a Part, which had one owner after `make` and two after `share`.
DROP = """
class Count { public i64 gone = 0; }
class Part { Count count; public Part(Count count) { self.count = count; } ~Part() { self.count.gone += 1; } }
class Holder { public Part? held = null; @weak public Part? weak = null; }
void make(Holder a, Count count) { a.held = Part(count); }
void share(Holder a, Count count) { Part part = Part(count); a.held = part; }
@realtime void f(Holder a) { a.held = null; }
"""


class RealtimeCode(Case):
    def test_it_frees_nothing(self):
        self.prints(["0", "1"], "Count count = Count();", "Holder a = Holder();", "make(a, count);", "f(a);",
                    "Console.print(count.gone);", "Count next = Count();", "Console.print(count.gone);",
                    before=DROP, corpus="Gallery")

    def test_what_it_drops_is_freed_beside_another_thread(self):
        self.prints(["0"], "Count count = Count();", "Holder a = Holder();", "Atomic<bool> stop = Atomic<bool>(false);",
                    "var other = spawn(() => { while (!stop.get()) { i64 cores = Thread.cpuCount(); } });",
                    "for (i64 n = 0; n < 1000; n += 1) { share(a, count); f(a); }", "Count next = Count();",
                    "i64 left = 1000 - count.gone;", "stop.set(true);", "other.join();", "Console.print(left);",
                    before=DROP, corpus="Gallery")

    def test_a_weak_reference_to_what_it_drops(self):
        # The object waits, so a weak reference still finds it. What is made of that keeps the object.
        self.prints(["true 0", "true 0", "false 1", "2"],
                    "Count count = Count();", "Holder a = Holder();", "make(a, count);", "a.weak = a.held;", "f(a);",
                    "{", "\tPart? again = a.weak;", '\tConsole.print(f"{again != null} {count.gone}");',
                    "\tCount next = Count();", '\tConsole.print(f"{a.weak != null} {count.gone}");', "}",
                    '{ bool alive = a.weak != null; Console.print(f"{alive} {count.gone}"); }',
                    "make(a, count);", "a.weak = a.held;", "f(a);", "Count last = Count();", "Console.print(count.gone);",
                    before=DROP, corpus="Gallery")


class SharedObjects(Case):
    def test_what_a_thread_lets_go_of_in_realtime_code_ends_on_the_thread_of_main(self):
        # The parts are stored before the thread starts, and after it started. In both cases none has ended when the
        # thread has, and all of them have after `main` made its next object.
        for before, after in (("fill(box, ended);", ""), ("", "fill(box, ended);")):
            with self.subTest(before=before):
                self.prints(["0", "131071"], "Ended ended = Ended();", "Box box = Box();", before,
                            "VoidTask other = spawn(() => box.work());", after, "box.go.set(true);", "other.join();",
                            "Console.print(ended.parts);", "Ended next = Ended();", "Console.print(ended.parts);",
                            before=PARTS, corpus="Gallery")


if __name__ == "__main__":
    unittest.main()
