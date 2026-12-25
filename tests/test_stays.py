"""Objects that a call uses without a reference of its own, and lambdas in the caller's frame, where other code tries to end
them. A destructor makes its object's number negative, so a use after the end shows in the output."""

import re
import unittest

from test_language import Case

# Each method replaces the field that its own object is in, by another way.
CALLS = """interface ITell { i64 tell(Box box); }
class Item {
	public i64 n;
	public Vector<i64> room = [];
	public Item(i64 n) { self.n = n; self.room.push(n); }
	~Item() { self.n = -self.n; }
	public i64 plain(i64 more) { return self.n + more; }
	public i64 direct(Box box) { box.item = Item(self.n + 1); return self.n; }
	public i64 deep(Box box) { box.renew(); return self.n; }
	public i64 pair(Box box) { box.pair = Pair(Item(5), Item(6)); return self.n; }
	public i64 part(Box box) { box.pair.one = Item(7); return self.n; }
	public i64 change(Box box) { box.pair.swap(Item(8)); return self.n; }
	public i64 element(Box box) { box.both[0] = Item(9); return self.n; }
	public i64 hook(Box box) { Function<void()>? hook = box.hook; if (hook != null) { hook(); } return self.n; }
	public i64 through(ITell teller, Box box) { i64 made = teller.tell(box); return self.n + made; }
	public i64 many(Box box) { box.many.clear(); return self.n; }
	public i64 ending(Box box) { box.guard = null; return self.n; }
	public i64 lazily(Box box) { return self.n + Shared.count(box); }
	public i64 property(Box box) { box.prop = Item(77); return self.n; }
}
class Quiet { public Quiet() {} public i64 look(Box box) { return 1; } }
class Loud extends Quiet { public Loud() { super(); } public override i64 look(Box box) { box.item = Item(3); return 2; } }
class Tells implements ITell { public Tells() {} public i64 tell(Box box) { box.item = Item(4); return 0; } }
class Guard { @weak Box? box; public Guard(Box box) { self.box = box; } ~Guard() { try { self.box?.renew(); } catch (IError error) { } } }
class Shared { static i64 calls = 0; public static i64 count(Box box) { box.item = Item(44); return 0; } }
struct Pair {
	public Item one;
	public Item two;
	public Pair(Item one, Item two) { self.one = one; self.two = two; }
	@mut public void swap(Item other) { self.one = other; }
}
class Box {
	public Item item = Item(1);
	public Pair pair = Pair(Item(1), Item(2));
	public Item[2] both = [Item(1), Item(2)];
	public Vector<Item> many = [Item(1), Item(2)];
	public Function<void()>? hook = null;
	public Guard? guard = null;
	public Quiet quiet = Quiet();
	public Item prop { get; set; }
	public Box() { self.prop = Item(1); }
	public void renew() { self.item = Item(2); }
	i64 number(Quiet quiet) { i64 made = quiet.look(self); return made; }
	public i64 plain() { return self.item.plain(1) + self.pair.one.plain(1) + self.both[1].plain(1); }
	public i64 direct() { return self.item.direct(self); }
	public i64 deep() { return self.item.deep(self); }
	public i64 pairs() { return self.pair.one.pair(self) + self.pair.one.part(self) + self.pair.one.change(self); }
	public i64 element() { return self.both[0].element(self); }
	public i64 hooked() { return self.item.hook(self); }
	public i64 through(ITell teller) { return self.item.through(teller, self); }
	public i64 list() { return self.many[0].many(self); }
	public i64 ending() { return self.item.ending(self); }
	public i64 lazily() { return self.item.lazily(self); }
	public i64 property() { return self.prop.property(self); }
	public i64 argument() { return self.item.plain(self.number(self.quiet)); }
	public i64 given() { return read(self.item, self); }
	public i64 givenAfter() { return pick(self.item, self.number(self.quiet)); }
}
i64 read(Item item, Box box) { box.renew(); return item.n; }
i64 pick(Item item, i64 more) { return item.n * 10 + more; }
void main() {
	Box box = Box();
	Console.print(f"plain {box.plain()}");
	Console.print(f"direct {box.direct()} {box.item.n}");
	Console.print(f"deep {box.deep()} {box.item.n}");
	Console.print(f"pairs {box.pairs()}");
	Console.print(f"element {box.element()}");
	box.hook = () => { box.item = Item(10); };
	Console.print(f"hooked {box.hooked()} {box.item.n}");
	box.hook = null;
	Console.print(f"through {box.through(Tells())} {box.item.n}");
	Console.print(f"list {box.list()}");
	box.guard = Guard(box);
	Console.print(f"ending {box.ending()} {box.item.n}");
	Console.print(f"lazily {box.lazily()} {box.item.n}");
	Console.print(f"property {box.property()} {box.prop.n}");
	box.quiet = Loud();
	Console.print(f"argument {box.argument()} {box.item.n}");
	Console.print(f"given {box.given()} {box.item.n}");
	Console.print(f"after {box.givenAfter()} {box.item.n}");
}
"""

# The object is a field of a field, and the object between them goes.
PATHS = """class Leaf {
	public i64 n;
	public Leaf(i64 n) { self.n = n; }
	~Leaf() { self.n = -self.n; }
	public i64 owner(Root root) { root.mid = Mid(100); return self.n; }
	public i64 local(Root root) { root.clear(); return self.n; }
	public i64 defaulted(Root root, i64 more = 1) { return self.n + more; }
	public i64 weak(Root root) { root.mid = Mid(200); return self.n; }
	public i64 cell(Function<void()> f) { f(); return self.n; }
	public i64 reads(Root root) { return self.n + root.mid.leaf.n; }
	public i64 plainly(Root root) { root.wrap = Wrap(Leaf(400)); return self.n; }
	public i64 wrapped(Root root) { root.wrap = Wrap(Leaf(600)); return self.n; }
}
struct Wrap { public Leaf leaf; public Wrap(Leaf leaf) { self.leaf = leaf; }
	public i64 inside(Root root) { return self.leaf.plainly(root); }
	public i64 whole(Root root) { root.wrap = Wrap(Leaf(500)); return self.leaf.n; }
	@mut public i64 changing(Root root) { return self.leaf.wrapped(root); }
}
class Mid { public Leaf leaf; public Wrap wrap; public Mid(i64 n) { self.leaf = Leaf(n); self.wrap = Wrap(Leaf(n + 1)); } }
class Root {
	public Mid mid = Mid(10);
	public Wrap wrap = Wrap(Leaf(20));
	public Mid? other = null;
	public Root() {}
	public void clear() { self.other = null; self.mid = Mid(300); }
	public i64 owner() { return self.mid.leaf.owner(self); }
	public i64 local() { Mid mid = self.mid; return mid.leaf.local(self); }
	public i64 wrapped() { return self.mid.wrap.leaf.owner(self); }
	public i64 inside() { return self.wrap.inside(self); }
	public i64 whole() { return self.wrap.whole(self); }
	public i64 reads() { return self.mid.leaf.reads(self); }
	public i64 defaulted() { return self.mid.leaf.defaulted(self); }
	public i64 cell() { Mid mid = Mid(40); return mid.leaf.cell(() => { mid = Mid(50); }); }
	public i64 middle() { return self.mid.leaf.owner(self) + self.mid.leaf.owner(self); }
}
void main() {
	Root root = Root();
	Console.print(f"owner {root.owner()} {root.mid.leaf.n}");
	Console.print(f"local {root.local()} {root.mid.leaf.n}");
	Console.print(f"wrapped {root.wrapped()} {root.mid.leaf.n}");
	Console.print(f"inside {root.inside()} {root.wrap.leaf.n}");
	Console.print(f"whole {root.whole()} {root.wrap.leaf.n}");
	Console.print(f"reads {root.reads()}");
	Console.print(f"defaulted {root.defaulted()}");
	Console.print(f"cell {root.cell()}");
	Console.print(f"middle {root.middle()}");
}
"""

# A later operand replaces what an earlier one has read.
OPERANDS = """class Item { public i64 n; public Item(i64 n) { self.n = n; } ~Item() { self.n = -self.n; } public i64 plus(i64 more) { return self.n + more; } }
struct Two { public Item one; public i64 two; public Two(Item one, i64 two) { self.one = one; self.two = two; }
	@mut public i64 swap(Item other) { self.one = other; return 0; } }
i64 of(Two two, i64 more) { return two.one.n * 10 + two.two + more; }
i64 both(Two two, Item item, i64 more) { return two.one.n * 100 + item.n * 10 + more; }
class Table {
	public Vector<string> names = ["a" + "1", "b" + "2"];
	public MemoryRange<i64> cells = MemoryRange.allocate<i64>(4);
	public Vector<Item> items;
	public Two two = Two(Item(1), 2);
	public Item item = Item(5);
	public Function<void()>? hook = null;
	public Table() { self.items = [Item(3), Item(4)]; self.cells[0] = 7; self.cells[1] = 8; }
	i64 still(i64 at) { if (at < 0) { throw StateError("below"); } return at; }
	i64 grows(i64 at) { self.names = ["c" + "3", "d" + "4"]; self.cells = MemoryRange.allocate<i64>(4); self.cells[1] = 9; self.items = [Item(30), Item(40)]; return at; }
	i64 swaps(i64 at) { self.two.swap(Item(6)); self.item = Item(7); return at; }
	i64 calls(i64 at) { Function<void()>? hook = self.hook; if (hook != null) { hook(); } return at; }
	public string stillName(i64 at) { return self.names[self.still(at)]; }
	public i64 stillCell(i64 at) { return self.cells[self.still(at)]; }
	public i64 stillItem(i64 at) { return self.items[self.still(at)].n; }
	public string grownName(i64 at) { return self.names[self.grows(at)]; }
	public i64 grownCell(i64 at) { return self.cells[self.grows(at)]; }
	public i64 grownItem(i64 at) { return self.items[self.grows(at)].n; }
	public string calledName(i64 at) { return self.names[self.calls(at)]; }
	public i64 calledItem(i64 at) { return self.items[self.calls(at)].n; }
	public i64 stillTwo(i64 at) { return of(self.two, self.still(at)); }
	public i64 swappedTwo(i64 at) { return of(self.two, self.swaps(at)); }
	public i64 swappedBoth(i64 at) { return both(self.two, self.item, self.swaps(at)); }
	public i64 stillBoth(i64 at) { return both(self.two, self.item, self.still(at)); }
	public i64 local(i64 at) { Two two = Two(Item(8), 0); return of(two, two.swap(Item(9))) + two.one.n; }
	public i64 localTwo(i64 at) { Two two = Two(Item(8), 0); return two.one.plus(two.swap(Item(9))) + two.one.n; }
	public bool compared() { return self.names[0] == self.grownName(0); }
}
void main() {
	Table table = Table();
	Console.print(f"still {table.stillName(0)} {table.stillCell(1)} {table.stillItem(1)} {table.stillTwo(1)} {table.stillBoth(1)}");
	try { Console.print(f"{table.stillName(-1)}"); } catch (StateError error) { Console.print("below"); }
	try { Console.print(f"{table.stillItem(-1)}"); } catch (StateError error) { Console.print("below"); }
	Console.print(f"grown {table.grownName(1)} {table.names[1]}");
	Console.print(f"cell {table.grownCell(1)} {table.cells[1]}");
	table.items = [Item(3), Item(4)];
	Console.print(f"item {table.grownItem(1)} {table.items[1].n}");
	table.hook = () => { table.names = ["e" + "5", "f" + "6"]; table.items = [Item(50), Item(60)]; };
	Console.print(f"called {table.calledName(1)} {table.names[1]} {table.calledItem(1)}");
	table.items = [Item(3), Item(4)];
	Console.print(f"called {table.calledItem(1)} {table.items[1].n}");
	table.hook = null;
	Console.print(f"two {table.swappedTwo(1)} {table.stillTwo(1)}");
	Console.print(f"both {table.swappedBoth(1)} {table.stillBoth(1)}");
	Console.print(f"local {table.local(1)} {table.localTwo(1)}");
	Console.print(f"compared {table.compared()}");
}
"""

# Functions that only call a function value, and functions that keep or pass one.
LAMBDAS = """class Item {
	public i64 n;
	public Item(i64 n) { self.n = n; }
	~Item() { try { Console.print(f"ends {self.n}"); } catch (IError e) {} }
}
struct Pair { public Item one; public i64 two; public Pair(Item one, i64 two) { self.one = one; self.two = two; } }
i64 twice(Function<i64(i64)> f) { return f(1) + f(2); }
i64 kept(Function<i64(i64)> f, Holder holder) { holder.last = f; return f(3); }
i64 inside(Function<i64(i64)> f) { Function<i64()> g = () => f(4); return g(); }
i64 again(Function<i64(i64)> f) { Function<i64(i64)> g = f; return g(5); }
i64 passed(Function<i64(i64)> f) { return twice(f); }
i64 absent(Function<i64(i64)>? f) { return f == null ? 0 : f(2); }
i64 defaulted(i64 a, Function<i64(i64)> f = (x) => x) { return f(a); }
i64 failing(Function<i64(i64)> f) { i64 a = f(1); if (a > 0) { throw StateError("after the first"); } return f(2); }
T first<T>(Function<T(i64)> make) { return make(0); }
class Holder {
	public Function<i64(i64)>? last = null;
	public Holder() {}
	public static i64 run(Function<i64(i64)> f) { return f(6); }
	private i64 mine(Function<i64(i64)> f) { return f(7); }
	public i64 both(Item item) { return self.mine((x) => x + item.n) + Holder.run((x) => x * item.n); }
}
class Runner {
	public Runner() {}
	public i64 open(Function<i64(i64)> f) { return f(1); }
	public i64 alone(Function<i64(i64)> f) { return f(2); }
}
class Keeper extends Runner {
	public Function<i64(i64)>? last = null;
	public Keeper() { super(); }
	public override i64 open(Function<i64(i64)> f) { self.last = f; return f(3); }
}
i64 every(Item item, i64 from) {
	i64 sum = from;
	i64 made = twice((x) => { sum += x * item.n; return sum; });
	return made * 100 + sum;
}
void main() {
	Holder holder = Holder();
	Item item = Item(10);
	Pair pair = Pair(Item(20), 5);
	string text = "a" + f"{item.n}";
	Console.print(f"twice {twice((x) => x * item.n)}");
	Console.print(f"pair {twice((x) => x * pair.one.n + pair.two)}");
	Console.print(f"text {twice((x) => x + text.length)}");
	Console.print(f"kept {kept((x) => x * item.n, holder)}");
	Function<i64(i64)>? last = holder.last;
	if (last != null) { Console.print(f"last {last(9)}"); }
	Console.print(f"inside {inside((x) => x + item.n)}");
	Console.print(f"again {again((x) => x + item.n)}");
	Console.print(f"passed {passed((x) => x + item.n)}");
	Console.print(f"absent {absent((x) => x + item.n)} {defaulted(1, (x) => x + item.n)} {defaulted(5)}");
	Console.print(f"both {holder.both(item)}");
	Console.print(f"every {every(item, 1)}");
	try { Console.print(f"{failing((x) => x + item.n)}"); } catch (StateError error) { Console.print("caught"); }
	try { Console.print(f"{twice((x) => { if (x > 1) { throw StateError("in it"); } return x + item.n; })}"); } catch (StateError error) { Console.print("caught in it"); }
	Item made = first((x) => Item(x + 30 + item.n));
	Console.print(f"made {made.n} {first((x) => item).n}");
	i64 nested = twice((x) => twice((y) => x * y + item.n));
	Console.print(f"nested {nested}");
	bool some = item.n > 5 && twice((x) => x + item.n) > 3;
	Console.print(f"some {some} {item.n > 50 ? twice((x) => x + item.n) : twice((x) => x - item.n)}");
	Keeper keeper = Keeper();
	Runner runner = keeper;
	Console.print(f"open {runner.open((x) => x * item.n)} alone {runner.alone((x) => x * item.n)}");
	Function<i64(i64)>? later = keeper.last;
	if (later != null) { Console.print(f"later {later(8)}"); }
	Vector<i64> list = [3, 1, 2];
	Vector<i64> more = list.map((each) => each * item.n);
	Vector<i64> few = list.filter((each) => each * item.n > 15);
	list.sortBy((a, b) => (a - b) * item.n);
	Console.print(f"{more.length} {more[0]} {few.length} {list[0]}{list[1]}{list[2]}");
	for (i64 i = 0; i < 2; i += 1) { Console.print(f"loop {twice((x) => x + i * item.n)}"); }
	holder.last = null;
}
"""

LEFT = """class Item {
	public i64 n;
	public Item(i64 n) { self.n = n; }
	~Item() { self.n = -self.n; }
	public i64 dropping(Box box) { box.drop(); return self.n; }
	public i64 ending(Box box) { box.other = null; return self.n; }
	public i64 calling(@realtime Function<void()> f) { f(); return self.n; }
	public i64 nested(Box box) { box.outer = null; return self.n; }
}
class Late {
	Box box;
	Item spare;
	public Late(Box box, Item spare) { self.box = box; self.spare = spare; }
	~Late() { self.box.item = self.spare; }
}
class Outer { Late late; public Outer(Late late) { self.late = late; } }
class Other { i64 n = 0; public Other() {} ~Other() { self.n = 1; } }
class Box {
	public Item item = Item(1);
	public Late? late = null;
	public Other? other = null;
	public Outer? outer = null;
	public Box() {}
	@realtime public void drop() { self.late = null; }
	public i64 dropping() { return self.item.dropping(self); }
	public i64 ending() { return self.item.ending(self); }
	public i64 calling() { return self.item.calling(() => { self.late = null; }); }
	public i64 nested() { return self.item.nested(self); }
}
void main() {
	Box box = Box();
	box.late = Late(box, Item(2));
	Console.print(f"dropping {box.dropping()} {box.item.n}");
	box.late = Late(box, Item(3));
	Console.print(f"calling {box.calling()} {box.item.n}");
	box.other = Other();
	Console.print(f"ending {box.ending()} {box.item.n}");
	box.outer = Outer(Late(box, Item(4)));
	Console.print(f"nested {box.nested()} {box.item.n}");
}
"""


class Stays(Case):
    def runs(self, program: str, *lines: str) -> str:
        workspace = self.workspace("Gallery")
        workspace.write("Program.btrc", program)
        result = workspace.build(jobs=4)
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), [*lines])
        return workspace.c("Gallery.Program")

    def test_a_method_can_replace_the_field_that_its_object_is_in(self):
        self.runs(
            CALLS, "plain 7", "direct 1 2", "deep 2 2", "pairs 13", "element 1", "hooked 2 10", "through 10 4",
            "list 1", "ending 4 2", "lazily 2 44", "property 1 77", "argument 46 3", "given 3 2", "after 22 3")

    def test_an_object_can_lose_what_its_field_is_in(self):
        self.runs(
            PATHS, "owner 10 100", "local 100 300", "wrapped 301 100", "inside 20 400", "whole 400 500", "reads 200",
            "defaulted 101", "cell 40", "middle 200")

    def test_an_operand_can_replace_what_an_earlier_one_has_read(self):
        self.runs(
            OPERANDS, "still a1 8 4 13 151", "below", "below", "grown b2 d4", "cell 9 9", "item 4 40",
            "called d4 f6 60", "called 4 60", "two 13 63", "both 671 671", "local 89 17", "compared true")

    def test_a_lambda_lasts_as_long_as_something_can_call_it(self):
        """A public method that another class replaces, here `open`, can keep it."""
        code = self.runs(
            LAMBDAS, "twice 30", "pair 70", "text 9", "kept 30", "last 90", "inside 14", "again 15", "passed 23",
            "absent 12 11 5",
            "both 77", "every 4231", "caught", "caught in it", "made 40 10", "nested 49", "some true -17",
            "open 30 alone 20", "later 80", "3 30 2 123", "loop 3", "loop 23", "ends 40", "ends 20", "ends 10")
        self.assertEqual(re.findall(r"\((\d) && \w+?__Runner__(open|alone)\w*?__lent__", code),
                         [("0", "open"), ("1", "alone")])

    def test_what_realtime_code_lets_go_of_can_end_in_any_call(self):
        """Its destructor runs where another object ends, or where the realtime code returns to ordinary code."""
        self.runs(LEFT, "dropping 1 2", "calling 2 3", "ending 3 3", "nested 3 4")


if __name__ == "__main__":
    unittest.main()
