"""Objects that one part of a program has alone (`@exclusive`): what `Mutex`, `BlockingQueue` and `Task.take` give and take."""

import re
import unittest

from test_soundness import Programs

PAGE = """
class Page {
	public string text = "";
	public Page() {}
	public void fill() { self.text = "full"; }
}
"""
# What prints when it ends, and what takes it over, keeps it, refuses it with an error or lets go of it.
ENDING = """
import Library.Core.Concurrency.{AtomicSlot, Slot, Task};
class Item {
	public const string name;
	public i64 size = 3;
	public Item(string name) { self.name = name; }
	public ~Item() { Console.print("ended"); }
}
struct Two { public Item item; public Two(Item item) { self.item = item; } }
class Sealed {
	private i64 size = 4;
	public Sealed() {}
	public ~Sealed() { Console.print("ended"); }
	@send public i64 length() { return self.size; }
}
class Keeper {
	private Item? kept = null;
	public Keeper() {}
	public i64 keep(@exclusive Item item) { self.kept = item; return 1; }
	public i64 keepIf(@exclusive Item item, bool fine) {
		if (!fine) { throw InvalidArgumentError("not kept"); }
		self.kept = item;
		return 1;
	}
	@noThrow public i64 size(@exclusive Item item) { return item.size; }
	@ensures(item.size == 3) public void check(@exclusive Item item) { self.kept = item; }
}
class Made {
	private Item kept;
	public Made(@exclusive Item item, bool fails) {
		self.kept = item;
		if (fails) { throw InvalidArgumentError("not made"); }
	}
}
i64 sum(i64 a, i64 b) { return a + b; }
i64 fail() { throw InvalidArgumentError("failed"); }
void end(@exclusive Sealed sealed) { Console.print(sealed.length()); }
void leave(AtomicSlot<Sealed> back, Slot<Sealed> left, @exclusive Sealed plan) {
	if (back.isEmpty) {
		back.tryPut(plan);
		back.tryTake();
		Console.print("taken");
	} else {
		left.put(plan);
		left.take();
		Console.print("left");
	}
}
void drop(AtomicSlot<Item> slot) {
	VoidTask task = spawn(() => {
		Console.print("other takes it");
		slot.tryTake();
		Console.print("other goes on");
	});
	task.join();
}
"""
# In each of these classes the methods whose names begin with `wrong` don't build, and the others do.
HANDED = "import Library.Core.Concurrency.{Atomic, AtomicSlot, Slot, Task};" + PAGE + """
class Count {
	private Atomic<i64> n = Atomic<i64>(0);
	@send void add() { self.n.add(1); }
}
class Label {
	const Count count;
	Label(Count count) { self.count = count; }
}
class Part extends Label {
	i64 uses = 0;
	Part(Count count) { super(count); }
}
class Shelf {
	Count count = Count();
	Slot<Label> labels = Slot<Label>();
	void fineLabelThatNothingChanges() {
		Label label = Label(self.count);
		self.labels.put(label);
		self.labels.put(label);
	}
	Slot<Part> parts = Slot<Part>();
	void wrongPart() {
		Part part = Part(self.count);
		self.parts.put(part);
		self.parts.put(part);
	}
	void finePartsWithOneCount() {
		Count count = self.count;
		Part first = Part(count);
		Part second = Part(count);
		self.parts.put(first);
		self.parts.put(second);
		count.add();
	}
	Page last = Page();
	Slot<Page> slot = Slot<Page>();
	void wrongAfterwards() {
		Page page = Page();
		self.slot.put(page);
		page.fill();
	}
	void wrongAlias() {
		Page page = Page();
		Page other = page;
		self.slot.put(page);
		other.fill();
	}
	void wrongField() { self.slot.put(self.last); }
	void wrongStored() {
		Page page = Page();
		self.last = page;
		self.slot.put(page);
	}
	void wrongGiven(Page page) { self.slot.put(page); }
	void wrongLooped() {
		Page page = Page();
		for (i64 i = 0; i < 3; i += 1) { self.slot.put(page); }
	}
	void wrongBranch(bool now) {
		Page page = Page();
		if (now) { self.slot.put(page); }
		page.fill();
	}
	void wrongListed() {
		Page page = Page();
		Vector<Page> pages = [page];
		self.slot.put(page);
		Console.print(pages.length);
	}
	void wrongThreaded() {
		Page page = Page();
		VoidTask task = spawn(() => { Console.print(page.text); });
		self.slot.put(page);
		task.join();
	}
	void wrongCaptured() {
		Page page = Page();
		Function<void()> show = () => { page.fill(); };
		self.slot.put(page);
		show();
	}
	void wrongCaught() {
		Page page = Page();
		try {
			self.slot.put(page);
			throw StateError("too late");
		} catch (IError error) { page.fill(); }
	}
	i64 length(Page page, bool more) { return page.text.length; }
	i64 lengthOf(Function<i64()> length, bool more) { return length(); }
	void wrongBeside() {
		AtomicSlot<Page> other = AtomicSlot<Page>();
		Page page = Page();
		self.length(page, other.tryPut(page));
	}
	void wrongInside() {
		AtomicSlot<Page> other = AtomicSlot<Page>();
		Page page = Page();
		self.lengthOf(() => page.text.length, other.tryPut(page));
	}
	void wrongInCode() {
		Function<void(AtomicSlot<Page>)> code = (AtomicSlot<Page> slot) => {
			Page page = Page();
			slot.tryPut(page);
			page.fill();
		};
		code(AtomicSlot<Page>());
	}
	@exclusive Page wrongKept() { return self.last; }
	@exclusive Page wrongBoth() {
		Page page = Page();
		self.last = page;
		return page;
	}
	void fineTwice() {
		Page page = Page();
		page.fill();
		self.slot.put(page);
		page = Page();
		page.fill();
		self.slot.put(page);
	}
	void fineLoop() {
		for (i64 i = 0; i < 3; i += 1) {
			Page page = Page();
			page.fill();
			self.slot.put(page);
		}
	}
	void fineReturn(bool now) {
		Page page = Page();
		if (now) {
			self.slot.put(page);
			return;
		}
		page.fill();
	}
	void fineParameter(@exclusive Page page) { self.slot.put(page); }
	void fineAfterJoin() {
		Page page = Page();
		VoidTask task = spawn(() => { Console.print(page.text); });
		task.join();
		self.slot.put(page);
	}
	@exclusive Page fineMade(bool now) {
		if (now) { return Page(); }
		Page page = Page();
		page.fill();
		return page;
	}
}
"""
GUARDED = """
import Library.Core.Concurrency.{Mutex, Task};
import Library.Core.Concurrency.BlockingQueue;
class Names {
	private Mutex<Vector<string>> all = Mutex<Vector<string>>([]);
	Vector<string> last = [];
	public Names() {}
	@send public void add(string name) { self.all.lock().value.push(name); }
	@send public i64 count() { return self.all.lock().value.length; }
	@send public string text() {
		MutexGuard<Vector<string>> guard = self.all.lock();
		string all = "";
		for name in guard.value { all += name; }
		return all;
	}
	@send public void named(string name) {
		MutexGuard<Vector<string>> guard = self.all.lock();
		Vector<string> list = guard.value;
		list.push(name);
		if (list.length > 100) { list.clear(); }
	}
	void wrongTemporary() {
		Vector<string> kept = self.all.lock().value;
		kept.push("x");
	}
	void wrongLoop() { for name in self.all.lock().value { Console.print(name); } }
	void wrongStored() {
		MutexGuard<Vector<string>> guard = self.all.lock();
		self.last = guard.value;
	}
	Vector<string> wrongReturn() {
		MutexGuard<Vector<string>> guard = self.all.lock();
		return guard.value;
	}
	void wrongOuter() {
		Vector<string> kept = [];
		{
			MutexGuard<Vector<string>> guard = self.all.lock();
			kept = guard.value;
		}
		kept.push("x");
	}
	void wrongAfterUnlock() {
		MutexGuard<Vector<string>> guard = self.all.lock();
		Vector<string> list = guard.value;
		guard.unlock();
		list.push("x");
	}
	void wrongAfterWait(CondVar changed) {
		MutexGuard<Vector<string>> guard = self.all.lock();
		Vector<string> list = guard.value;
		changed.wait(guard);
		list.push("x");
	}
	void wrongThread() {
		MutexGuard<Vector<string>> guard = self.all.lock();
		Vector<string> list = guard.value;
		VoidTask task = spawn(() => { Console.print(list.length); });
		task.join();
	}
	void wrongBreak() {
		Vector<string> kept = [];
		while (true) {
			MutexGuard<Vector<string>> guard = self.all.lock();
			kept = guard.value;
			break;
		}
		kept.push("x");
	}
	void wrongHand(BlockingQueue<Vector<string>> queue) {
		MutexGuard<Vector<string>> guard = self.all.lock();
		queue.push(guard.value);
	}
	void wrongAlias() {
		MutexGuard<Vector<string>> guard = self.all.lock();
		MutexGuard<Vector<string>> other = guard;
		Vector<string> list = guard.value;
		other.unlock();
		list.push("x");
	}
	void fineAfterWait(CondVar changed) {
		MutexGuard<Vector<string>> guard = self.all.lock();
		while (guard.value.length == 0) { changed.wait(guard, 1000); }
		Vector<string> list = guard.value;
		list.push("x");
	}
	void fineTry() {
		MutexGuard<Vector<string>>? guard = self.all.tryLock();
		if (guard != null) {
			Vector<string> list = guard.value;
			list.push("x");
		}
	}
	void fineSet() {
		MutexGuard<Vector<string>> guard = self.all.lock();
		guard.value = ["new"];
		guard.value.push("x");
	}
}
"""
TASKS = "import Library.Core.Concurrency.Task; import Library.Core.Concurrency.BlockingQueue;" + PAGE + """
class Shelf {
	Task<Page>? task = null;
	BlockingQueue<Page> pages = BlockingQueue<Page>();
	public Shelf() {}
	public void start() { self.task = spawn(() => { Page page = Page(); page.fill(); return page; }); }
	public void finish() {
		Task<Page>? task = self.task;
		if (task != null) { self.pages.push(task.take()); }
		Page? page = self.pages.pop();
		if (page != null) { page.text += "!"; Console.print(page.text); }
	}
	void wrongShown() {
		Page page = Page();
		self.task = spawn(() => page);
	}
	void wrongAfter() {
		Page page = Page();
		Task<Page> task = spawn(() => page);
		self.pages.push(task.take());
		page.fill();
	}
	void wrongJoin() {
		Task<Page> task = spawn(() => Page());
		self.pages.push(task.join());
		task.join().fill();
	}
	void fineShown() {
		Page page = Page();
		Task<Page> task = spawn(() => page);
		task.take().fill();
		page.fill();
	}
}
"""
COPIES = "import Library.Core.Concurrency.{BlockingQueue, Task};" + PAGE + """
class Holder {
	public MemoryRange<u8> bytes = MemoryRange.allocate<u8>(1);
	public Holder() {}
	public void keep(MemoryRange<u8> given) { self.bytes = given; }
}
struct Pair {
	public MemoryRange<u8> left = MemoryRange.allocate<u8>(1);
	@mut public void put(MemoryRange<u8> given) { self.left = given; }
}
@exclusive MemoryRange<u8> copyOf(MemoryRange<u8> bytes) {
	MemoryRange<u8> made = MemoryRange.allocate<u8>(bytes.length);
	made.copyFrom(bytes);
	return made;
}
class Reader {
	public BlockingQueue<MemoryRange<u8>> parts = BlockingQueue<MemoryRange<u8>>(16);
	BlockingQueue<Vector<Page>> pages = BlockingQueue<Vector<Page>>(16);
	public Reader() {}
	public void fineRead() {
		MemoryRange<u8> buffer = MemoryRange.allocate<u8>(8);
		for (i64 round = 1; round <= 3; round += 1) {
			buffer.fill(2);
			MemoryRange<u8> part = MemoryRange.allocate<u8>(round);
			part.copyFrom(buffer.subrange(0, round));
			self.parts.push(part);
			self.parts.push(copyOf(buffer));
		}
		self.parts.close();
	}
	void wrongPart() {
		MemoryRange<u8> buffer = MemoryRange.allocate<u8>(8);
		MemoryRange<u8> part = buffer.subrange(0, 2);
		part.copyFrom(buffer);
		self.parts.push(part);
		buffer.fill(1);
	}
	void wrongObjects(Vector<Page> all) {
		Vector<Page> made = [Page()];
		made.extend(all);
		self.pages.push(made);
	}
	void wrongHolder() {
		Holder holder = Holder();
		MemoryRange<u8> buffer = MemoryRange.allocate<u8>(8);
		holder.keep(buffer);
		self.parts.push(buffer);
		holder.bytes.fill(1);
	}
	void wrongStruct() {
		Pair pair = Pair();
		MemoryRange<u8> buffer = MemoryRange.allocate<u8>(8);
		pair.put(buffer);
		self.parts.push(buffer);
		pair.left.fill(1);
	}
}
"""
READERS = """
import Library.Core.Concurrency.{AtomicSlot, BlockingQueue};
class Item { public i64 n = 0; }
class Shelf<T> {
	const AtomicSlot<T> next = AtomicSlot<T>();
	@exclusive Reader<T> reader() { return Reader<T>(self.next); }
	@exclusive Viewer<T> viewer() { return Viewer<T>(self.next); }
}
class Reader<T> {
	private const AtomicSlot<T> next;
	Reader(AtomicSlot<T> next) { self.next = next; }
	@exclusive T? take() { return self.next.tryTake(); }
}
class Viewer<T> {
	private const AtomicSlot<T> next;
	private T? last = null;
	Viewer(AtomicSlot<T> next) { self.next = next; }
	@exclusive T? take() { return self.next.tryTake(); }
	T? peek() { return self.last; }
}
class Desk {
	Shelf<Item> items = Shelf<Item>();
	BlockingQueue<Reader<Item>> readers = BlockingQueue<Reader<Item>>(2);
	BlockingQueue<Viewer<Item>> viewers = BlockingQueue<Viewer<Item>>(2);
	void fineReader() { self.readers.push(self.items.reader()); }
	void wrongViewer() { self.viewers.push(self.items.viewer()); }
}
"""
HELD = """
import Library.Core.Concurrency.Mutex;
struct Kept { public Vector<i64>? all = null; }
class Holder {
	Mutex<Kept> kept = Mutex<Kept>(Kept());
	Mutex<Vector<i64>?> maybe = Mutex<Vector<i64>?>(null);
	Vector<i64>? last = null;
	public Holder() {}
	void wrongStruct() { self.last = self.kept.lock().value.all; }
	void wrongOptional() { self.last = self.maybe.lock().value; }
	void wrongAfterSet() {
		Vector<i64> mine = [1];
		MutexGuard<Vector<i64>?> guard = self.maybe.lock();
		guard.value = mine;
		mine.push(2);
	}
	void wrongInClosure() {
		Function<Vector<i64>?()> get = () => self.maybe.lock().value;
		self.last = get();
	}
	void fineCall() { show(self.maybe.lock().value); }
}
void show(Vector<i64>? all) { if (all != null) { Console.print(all.length); } }
"""


def without_wrong(source: str) -> str:
    """The source without the methods that don't build."""
    return re.sub(r"\n\t(?:@\w+ )?[\w<>]+ wrong\w+\(.*?\) \{(?:[^\n]*\}|.*?\n\t\})(?=\n)", "", source, flags=re.S)


class Exclusive(Programs):
    def refuses_wrong(self, source: str) -> None:
        """Each `wrong` method has one error, E0148, and no other method has any."""
        workspace = self.program(('Console.print("ok");',), source, "Gallery", {})
        found = workspace.build().diagnostics
        lines = (workspace.package / "Program.btrc").read_text().splitlines()
        methods = []
        for each in found:
            self.assertIn("error E0148", each)
            above = lines[:int(each.split(":")[1])]
            methods.append(next(match[1] for line in reversed(above) if (match := re.match(r"\t.*?(\w+)\([^()]*\) \{", line))))
        self.assertEqual(sorted(re.findall(r" (wrong\w+)\(", source)), sorted(methods), found)

    def test_an_object_is_gone_after_it_was_handed_over(self):
        self.refuses_wrong(HANDED)
        self.prints(["full", "true"], """
            Slot<string> texts = Slot<string>();
            string name = "full";
            texts.put(name);
            Console.print(name);
            texts.take();
            Console.print(texts.take() == null);
            Shelf().fineTwice();""", before=without_wrong(HANDED))

    def test_an_object_ends_with_the_thread_that_took_it(self):
        # Main waits for the other thread, so what is printed between that one's lines is printed by it.
        taken = ["other takes it", "ended", "other goes on"]
        self.prints([*taken, "main goes on", *taken, "failed", "main goes on"], """
            AtomicSlot<Item> slot = AtomicSlot<Item>();
            Item item = Item("first");
            slot.tryPut(item);
            drop(slot);
            Console.print("main goes on");
            try {
                Item second = Item("second");
                slot.tryPut(second);
                drop(slot);
                fail();
            } catch (IError error) { Console.print(error.message()); }
            Console.print("main goes on");""", before=ENDING)

    def test_an_object_that_a_function_did_not_keep_ends_there(self):
        self.prints(["ended", "not kept", "ended", "not made", "ended", "failed", "ended", "6", "failed", "end", "ended"], """
            Keeper keeper = Keeper();
            Item a = Item("a");
            try { keeper.keepIf(a, false); } catch (IError error) { Console.print(error.message()); }
            Item b = Item("b");
            try { Made made = Made(b, true); } catch (IError error) { Console.print(error.message()); }
            Item c = Item("c");
            try { Console.print(sum(keeper.size(c), fail())); } catch (IError error) { Console.print(error.message()); }
            Item d = Item("d");
            Console.print(sum(d.size, keeper.size(d)));
            Item e = Item("e");
            try { keeper.keepIf(e, fail() > 0); } catch (IError error) { Console.print(error.message()); }
            Console.print("end");""", before=ENDING)

    def test_every_kind_of_value_is_handed_over(self):
        self.prints(["ended", "struct", "ended", "sealed", "4", "ended", "ended", "optional", "ended", "branch", "end",
                     "ended"], """
            Slot<Two> twos = Slot<Two>();
            Two two = Two(Item("a"));
            twos.put(two);
            two = Two(Item("b"));
            twos.put(two);
            Console.print("struct");
            twos.take();
            Slot<Sealed> all = Slot<Sealed>();
            Sealed one = Sealed();
            all.put(one);
            Sealed used = Sealed();
            Console.print("sealed");
            Slot<Sealed> others = Slot<Sealed>();
            others.put(used);
            others.take();
            Console.print(used.length());
            all.take();
            Slot<Item> slot = Slot<Item>();
            Item? maybe = Item("c");
            if (maybe != null) { slot.put(maybe); }
            slot.take();
            Console.print("optional");
            Item last = Item("d");
            if (slot.take() == null) { slot.put(last); } else { slot.put(last); }
            slot.take();
            Console.print("branch");
            Console.print("end");""", before=ENDING)

    def test_a_variable_gets_what_was_made_of_its_own_object(self):
        self.prints(["ended", "b", "ended", "round 0", "ended", "round 1", "ended", "branch", "ended", "ended", "c", "failed", "8",
                     "ended", "refused", "end", "ended", "ended"], """
            Item item = Item("a");
            item = renamed(item, "b");
            Console.print(item.name);
            for (i64 at = 0; at < 2; at += 1) {
                item = renamed(item, f"round {at}");
                Console.print(item.name);
            }
            item = item.size == 3 ? renamed(item, "branch") : item;
            Console.print(item.name);
            item = renamed(renamed(item, "never"), "c");
            Console.print(item.name);
            try { item = renamed(item, f"{fail()}"); } catch (IError error) { Console.print(error.message()); }
            Sealed sealed = Sealed();
            i64 both = sealed.length();
            sealed = same(sealed);
            both += sealed.length();
            Console.print(both);
            Item other = Item("other");
            try { other = refused(other); } catch (IError error) { Console.print(error.message()); }
            Console.print("end");""", before=ENDING + """
@exclusive Item renamed(@exclusive Item old, string name) { return Item(name); }
@exclusive Item refused(@exclusive Item old) { throw InvalidArgumentError("refused"); }
@exclusive Sealed same(@exclusive Sealed sealed) { return sealed; }
""")

    def test_an_object_ends_on_every_way_through_a_function(self):
        self.prints(["ended", "taken", "ended", "left", "4", "ended", "round", "4", "ended", "round", "4", "ended", "caught",
                     "4", "ended", "closure", "4", "used", "4", "end", "ended", "ended"], """
            AtomicSlot<Sealed> back = AtomicSlot<Sealed>();
            Slot<Sealed> left = Slot<Sealed>();
            leave(back, left, Sealed());
            back.tryPut(Sealed());
            leave(back, left, Sealed());
            for (i64 at = 0; at < 2; at += 1) {
                Sealed one = Sealed();
                end(one);
                Console.print("round");
            }
            Sealed thrown = Sealed();
            try { end(thrown); throw InvalidArgumentError("late"); } catch (IError error) { Console.print("caught"); }
            Function<void(bool)> code = (bool yes) => {
                Sealed own = Sealed();
                if (yes) { end(own); Console.print("closure"); } else { end(own); }
            };
            code(true);
            Sealed used = Sealed();
            if (!back.isEmpty) { end(used); Console.print("used"); }
            Console.print(used.length());
            Console.print("end");""", before=ENDING)

    def test_a_field_and_what_a_postcondition_reads_stay(self):
        self.prints(["4", "true", "checked", "ended", "ended", "end", "ended"], """
            Keeper keeper = Keeper();
            keeper.check(Item("a"));
            Slot<Sealed> slot = Slot<Sealed>();
            Vector<Sealed> all = [Sealed()];
            slot.put(all[0]);
            slot.take();
            Console.print(all[0].length());
            Console.print(slot.take() == null);
            Console.print("checked");
            keeper.keep(Item("b"));
            all.clear();
            Console.print("end");""", before=ENDING)

    def test_the_object_of_a_guard_ends_with_it(self):
        self.refuses_wrong(GUARDED)
        self.refuses_wrong(HELD)
        self.prints(["150", "150"], """
            Names names = Names();
            BlockingQueue<Vector<string>> lists = BlockingQueue<Vector<string>>(2);
            VoidTask adding = spawn(() => {
                for (i64 i = 0; i < 100; i += 1) { names.add("a"); }
                Vector<string>? list = lists.pop();
                while (list != null) {
                    list.push("b");
                    names.add(list[1]);
                    list = lists.pop();
                }
            });
            for (i64 i = 0; i < 50; i += 1) { lists.push([f"{i}"]); }
            lists.close();
            adding.join();
            Console.print(names.count());
            Console.print(names.text().length);""", before=without_wrong(GUARDED))

    def test_a_guard_that_was_handed_over_ends_there_unless_it_is_used_again(self):
        self.prints(["true", "3", "4"], """
            Mutex<Vector<i64>> mutex = Mutex<Vector<i64>>([]);
            MutexGuard<Vector<i64>> guard = mutex.lock();
            finish(guard);
            Console.print(mutex.tryLock() != null);
            MutexGuard<Vector<i64>> again = mutex.lock();
            finish(again);
            again.value.push(2);
            Console.print(again.value.length);
            again.value.push(3);
            Console.print(again.value.length);""", before="""
import Library.Core.Concurrency.Mutex;
void finish(@exclusive MutexGuard<Vector<i64>> guard) { guard.value.push(1); }
""")

    def test_a_copy_of_numbers_leads_nowhere(self):
        """What a call is given can lead to each other afterwards, unless none of it has a place for an object."""
        self.refuses_wrong(COPIES)
        self.prints(["60"], """
            Reader reader = Reader();
            Task<i64> adding = spawn(() => {
                i64 sum = 0;
                MemoryRange<u8>? part = reader.parts.pop();
                while (part != null) {
                    for (i64 i = 0; i < part.length; i += 1) { sum += part[i]; }
                    part = reader.parts.pop();
                }
                return sum;
            });
            reader.fineRead();
            Console.print(adding.join());""", before=without_wrong(COPIES))

    def test_a_reader_that_hands_everything_over_can_be_handed_over(self):
        self.refuses_wrong(READERS)

    def test_a_task_hands_its_value_over_once(self):
        self.refuses_wrong(TASKS)
        self.prints(["full!", "the task's value was taken already"], """
            Shelf shelf = Shelf();
            shelf.start();
            shelf.finish();
            try { shelf.finish(); } catch (IError error) { Console.print(error.message()); }""", before=without_wrong(TASKS))

    def test_a_function_value_or_another_class_can_not_drop_the_promise(self):
        box = PAGE + "class Box { Page? page = null; public Box() {} public void put(@exclusive Page page) { self.page = page; } }"
        self.assertIn("a function value can't promise", self.reports_code(
            "E0148", "Box box = Box();", "Function<void(Page)> put = box.put;", before=box))
        taker = "interface ITaker { void take(Page page); }\nclass Taker implements ITaker { public Taker() {} "
        self.assertIn("'ITaker' doesn't", self.reports_code(
            "E0148", "Taker();", before=PAGE + taker + "public void take(@exclusive Page page) {} }"))
        keeper = "class Base { public Base() {} public void take(@exclusive Page page) {} }\nclass Taker extends Base { "
        self.assertIn("must keep '@exclusive' on a parameter", self.reports_code(
            "E0148", "Taker();", before=PAGE + keeper + "public Taker() {} public override void take(Page page) {} }"))
        maker = "interface IMaker { @exclusive Page make(); }\nclass Maker implements IMaker { public Maker() {} "
        self.assertIn("must keep '@exclusive'", self.reports_code(
            "E0148", "Maker();", before=PAGE + maker + "public Page make() { return Page(); } }"))


if __name__ == "__main__":
    unittest.main()
