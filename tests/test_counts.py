"""How many retains and releases small programs run. A compiler wrapper counts in the two functions of the runtime that all
of them go through, in the C as it is compiled, so the runtime has nothing for it. Each case runs for 10 and for 20 rounds,
and a tenth of the difference is what one round takes."""

import os
import subprocess
import unittest
from unittest import mock

from test_language import Case

# Each function has an object in a variable while something else lets go of it, or gives one away that a field has.
HELD = """class Item {
	public i64 n;
	public bool alive = true;
	public Item(i64 n) { self.n = n; }
	~Item() { try { Console.print(f"ends {self.n}"); } catch (IError e) {} self.alive = false; self.n = -self.n; }
	public i64 get() { return self.n; }
}
struct Pair {
	public Item one;
	public Item two;
	public Pair(Item one, Item two) { self.one = one; self.two = two; }
	@mut public void swap(Item other) { self.one = other; }
	@mut public i64 inside(Item other) { Item was = self.one; self.one = other; return was.n; }
	@mut public i64 inside2(Item other) { Item was = self.one; self.swap(other); return was.n; }
}
class Box {
	public Item item;
	public const Item fixed;
	public Pair pair;
	public Item[2] both;
	public Box? next = null;
	public Function<void()>? hook = null;
	public Vector<Item> many = [];
	public Item prop { get; set; }
	public Box(i64 n) {
		self.item = Item(n); self.fixed = Item(n + 1); self.pair = Pair(Item(n + 2), Item(n + 3));
		self.both = [Item(n + 4), Item(n + 5)]; self.prop = Item(n + 6);
	}
	~Box() { Item f = self.fixed; try { Console.print(f"box ends {f.n}"); } catch (IError e) {} }
	public void replace(Item other) { self.item = other; }
	public i64 assigned(Item other) { Item was = self.item; self.item = other; return was.n; }
	public i64 called(Item other) { Item was = self.item; self.replace(other); return was.n; }
	public i64 hooked() { Item was = self.item; Function<void()>? hook = self.hook; if (hook != null) { hook(); } return was.n; }
	public i64 before(Item other) { self.item = other; Item now = self.item; i64 n = now.n; self.item = Item(99); return n; }
	public i64 paired(Item other) { Item was = self.pair.one; self.pair.swap(other); return was.n; }
	public i64 pairOf(Item other) { Pair was = self.pair; self.pair.swap(other); return was.one.n; }
	public i64 pairAll(Pair other) { Item was = self.pair.one; self.pair = other; return was.n; }
	public i64 element(Item other) { Item was = self.both[0]; self.both[0] = other; return was.n; }
	public i64 arrayOf(Item other) { Item[2] was = self.both; self.both[0] = other; return was[0].n; }
	public i64 property(Item other) { Item was = self.prop; self.prop = other; return was.n; }
	public i64 branch(Item other, bool now) { Item was = self.item; if (now) { self.item = other; } return was.n; }
	public i64 loop(Item other) {
		i64 sum = 0;
		for (i64 i = 0; i < 2; i += 1) { Item was = self.item; if (i == 0) { self.item = other; } sum += was.n; }
		return sum;
	}
	public Item given() { Item was = self.item; return was; }
	public Item givenFixed() { Item was = self.fixed; return was; }
	public i64 deep2(Box other) { Box? next = self.next; if (next == null) { return 0; } Item was = next.item; self.next = other; return was.n; }
	public Item thrown(Item other) { Item was = self.fixed; if (other.n > 0) { throw StateError("no"); } return was; }
}
class Base { public Item prop { get; private set; } public Base() { self.prop = Item(70); } }
class Over extends Base { public Over() { super(); } public override Item prop { get => Item(71); } }
i64 through(Base one) { Item was = one.prop; Item other = Item(72); return was.n + (was.alive ? 1000 : 0); }
i64 local() { Box box = Box(200); Item was = box.fixed; Item now = box.item; return was.n + now.n; }
Item leaves() { Box box = Box(300); Item was = box.fixed; return was; }
Item leavesItem() { Box box = Box(400); Item was = box.item; return was; }
i64 param(Box box) { Item was = box.item; box.item = Item(501); return was.n; }
i64 other(Box box, Box same) { Item was = box.item; same.item = Item(502); return was.n; }
i64 again(Box given) { Box box = given; Item was = box.fixed; box = Box(600); return was.n; }
i64 order(Item one, i64 n, Item two) { return one.n * 1000 + n + two.n; }
i64 change(Box box) { box.item = Item(801); return 5; }
i64 pagesAfter(Sheet sheet, Cover cover) { cover.turn(Sheet(704)); return sheet.pages; }
string turned(Cover cover) {
	Sheet front = cover.front;
	Sheet? back = cover.back;
	string title = cover.title;
	Vector<i64> sizes = cover.sizes;
	cover.turn(Sheet(701));
	return f"{front.pages} {back.pages || 0} {title} {sizes.length} {pagesAfter(cover.front, cover)} {cover.title}";
}
i64 pagesIn(Shelf shelf) { i64 sum = 0; for sheet in shelf { sum += sheet.pages; } return sum; }
"""
# A property of another module, which only its own class sets, and which no class replaces.
COVER = """//! A cover of a book.

public class Sheet {
	public i64 pages;
	public Sheet(i64 pages) { self.pages = pages; }
	~Sheet() { self.pages = -1; }
	public i64 counted() { return self.pages; }
}

public class Cover {
	public Sheet front { get; private set; }
	public Sheet? back { get; private set; }
	public string title { get; private set; }
	public Vector<i64> sizes { get; private set; }
	public MemoryRange<u8> bytes { get; private set; }
	public Cover(i64 pages) {
		self.front = Sheet(pages);
		self.back = Sheet(pages + 1);
		self.title = f"cover {pages}";
		self.sizes = [1, 2, 3];
		self.bytes = MemoryRange.allocate(8);
	}
	public void turn(Sheet other) { self.front = other; self.back = other; self.title = f"turned {other.pages}"; self.sizes = [4]; }
	public i64 added() { i64 sum = 0; for (i64 i = 0; i < self.bytes.length; i += 1) { sum += i64(self.bytes[i]); } return sum; }
	public i64 inside(Sheet other) { Sheet was = self.front; self.front = other; return was.pages; }
}

/// What a loop reads through the interface, with the length of this class.
public class Shelf implements IIterable<Sheet> {
	Sheet sheet = Sheet(31);
	public i64 length { get; private set; } = 2;
	public Sheet get(i64 index) { return self.sheet; }
}
"""
# What a constructor uses of `self` beside a const field. Only a property that is a field under another name leaves the
# object unseen until it is whole, so that a variable needs no reference of its own for what the const field has.
NAMED = """//! Classes with a const field and a property.

import Gallery.Cover;

public interface ISwaps { void swap(); }
public interface ITitled { string title { get; } }

/// A property without code, also one that an interface wants.
public class Named implements ITitled {
	public const Sheet kept;
	public string title { get; private set; }
	public Named(i64 n) { self.kept = Sheet(1); self.title = f"named {n}"; }
	public i64 across(ISwaps any) { Sheet was = self.kept; any.swap(); return was.pages; }
	public i64 titled(ISwaps any) { string was = self.title; any.swap(); return was.length; }
}
/// The same, but another function assigns the property too.
public class Renamed {
	public const Sheet kept;
	public string heading { get; private set; }
	public Renamed(i64 n) { self.kept = Sheet(1); self.heading = f"named {n}"; }
	public void rename() { self.heading = "other"; }
	public i64 across(ISwaps any) { Sheet was = self.kept; any.swap(); return was.pages; }
	public i64 titled(ISwaps any) { string was = self.heading; any.swap(); return was.length; }
}
/// A setter with code can show the object to anybody.
public class Coded {
	string text = "";
	public const Sheet kept;
	public string title { get => self.text; private set { self.text = value; } }
	public Coded(i64 n) { self.kept = Sheet(1); self.title = f"named {n}"; }
	public i64 across(ISwaps any) { Sheet was = self.kept; any.swap(); return was.pages; }
}
/// So can a getter that the constructor reads.
public class Computed {
	public const Sheet kept;
	public i64 pages = 0;
	public i64 twice { get => self.kept.pages * 2; }
	public Computed() { self.kept = Sheet(1); self.pages = self.twice; }
	public i64 across(ISwaps any) { Sheet was = self.kept; any.swap(); return was.pages; }
}
/// And so can the setter of a class that replaces the property.
public class Replaced {
	public const Sheet kept;
	public string label { get; set; }
	public Replaced(i64 n) { self.kept = Sheet(1); self.label = f"named {n}"; }
	public i64 across(ISwaps any) { Sheet was = self.kept; any.swap(); return was.pages; }
}
class Replacing extends Replaced {
	public Replacing() { super(1); }
	public override string label { get => "own"; set {} }
}
"""
HOLDS = """	Cover cover = Cover(700);
	Console.print(f"cover {turned(cover)} {cover.inside(Sheet(702))} {cover.front.pages} {pagesIn(Shelf())}");
	Box box = Box(10);
	Console.print(f"assigned {box.assigned(Item(20))}");
	Console.print(f"called {box.called(Item(21))}");
	box.hook = () => { box.item = Item(22); };
	Console.print(f"hooked {box.hooked()}");
	box.hook = null;
	Console.print(f"before {box.before(Item(23))}");
	Console.print(f"paired {box.paired(Item(24))}");
	Console.print(f"pairOf {box.pairOf(Item(25))}");
	Console.print(f"pairAll {box.pairAll(Pair(Item(26), Item(27)))}");
	Console.print(f"element {box.element(Item(28))}");
	Console.print(f"arrayOf {box.arrayOf(Item(29))}");
	Console.print(f"property {box.property(Item(30))}");
	Console.print(f"branch {box.branch(Item(31), true)}");
	Console.print(f"loop {box.loop(Item(32))}");
	Console.print(f"given {box.given().n} {box.givenFixed().n}");
	box.next = Box(40);
	Console.print(f"deep2 {box.deep2(Box(60))}");
	try { Item no = box.thrown(Item(33)); } catch (StateError e) { Console.print(e.message()); }
	Pair pair = Pair(Item(80), Item(81));
	Console.print(f"inside {pair.inside(Item(82))}");
	Console.print(f"inside2 {pair.inside2(Item(83))}");
	Console.print(f"through {through(Over())} {through(Base())}");
	Console.print(f"local {local()}");
	Console.print(f"leaves {leaves().n} {leavesItem().n}");
	Console.print(f"param {param(Box(500))}");
	Box same = Box(510);
	Console.print(f"other {other(same, same)}");
	Console.print(f"again {again(same)}");
	Console.print(f"order {order(box.item, change(box), box.fixed)}");
	Console.print("end");"""

COUNT = r"""extern int dprintf(int, const char *, ...);
__attribute__((weak)) long long counted__[3];
__attribute__((weak, destructor)) void countedPrint__(void) {
	if (!__atomic_exchange_n(&counted__[2], 1, __ATOMIC_RELAXED)) { dprintf(2, "%lld %lld\n", counted__[0], counted__[1]); }
}
"""
WRAPPER = r"""#!/bin/sh
case " $* " in *" -### "*) exit 1 ;; *" btrc__c_file__.c "*) ;; *) exec cc "$@" ;; esac
{ cat "$0.h"; sed -E -e 's/^(static inline void \*btrc__retain__\(void \*retained__\) \{)$/\1 if (retained__ != 0) { __atomic_fetch_add(\&counted__[0], 1, __ATOMIC_RELAXED); }/' \
	-e 's/^(static inline void btrc__release__\(void \*released\) \{)$/\1 if (released != 0) { __atomic_fetch_add(\&counted__[1], 1, __ATOMIC_RELAXED); }/' btrc__c_file__.c; } > counted.c
mv counted.c btrc__c_file__.c
exec cc "$@"
"""

PROGRAM = """
interface IShape { i64 area(); }

class Square implements IShape {
	public i64 side = 2;
	public i64 area() { return self.side * self.side; }
}

class Track {
	public i64 length = 3;
	public string name = "track";
	public Track? next = null;
	public i64 play() { return self.length; }
}

struct Pair { public Track first; public Track second; }

class Library implements ISwaps {
	public const Track best = Track();
	public Track current = Track();
	public Track other = Track();
	public Function<i64(i64)> twice = (i64 v) => v * 2;
	public Cover cover = Cover(5);
	public Sheet spare = Sheet(6);
	public i64 count = 0;
	public const Named named = Named(1);
	public const Renamed renamed = Renamed(1);
	public const Coded coded = Coded(1);
	public const Computed computed = Computed();
	public const Replaced replaced = Replaced(1);
	public Track playing() { return self.current; }
	public void swap() { Track before = self.current; self.current = self.other; self.other = before; }
}

i64 pagesOf(Sheet sheet) { return sheet.pages; }
i64 lengthOf(Track track) { return track.length; }
i64 through(Track track) { return lengthOf(track) + lengthOf(track); }
Track made() { return Track(); }
Track same(Track track) { return track; }

i32 main(Vector<string> args) {
	string name = args[1];
	i64 rounds = 10;
	if (args[2] == "20") { rounds = 20; }
	Library library = Library();
	Track track = Track();
	track.next = Track();
	Vector<Track> tracks = [Track(), Track(), Track(), Track()];
	Vector<IShape> shapes = Vector<IShape>();
	shapes.push(Square());
	Vector<Pair> pairs = [Pair(track, library.current)];
	string wanted = f"na{rounds / rounds}me";
	Vector<string> names = [f"na{rounds / rounds}me", "b"];
	Map<string, i64> byName = Map<string, i64>();
	byName[f"na{rounds / rounds}me"] = 1;
	i64 sum = 0;
	i64 which = 0;
NAMES
	for (i64 round = 0; round < rounds; round += 1) {
		switch (which) {
CASES
			default: throw StateError(name);
		}
	}
	Console.print(sum);
	return 0;
}
"""

# Each case: its code for one round, and the retains and releases that a round takes.
CASES: dict[str, tuple[str, tuple[int, int]]] = {
    "a field of a field": ("sum += library.current.length;", (0, 0)),
    "a method of a field's object": ("sum += library.current.play();", (0, 0)),
    "a method of a fixed field's object": ("sum += library.best.play();", (0, 0)),
    "a variable for a fixed field's object": ("Track best = library.best; library.swap(); sum += best.play();", (3, 3)),
    "a variable whose field stays": ("Track now = library.current; library.count += now.length; sum += now.length;", (0, 0)),
    "a variable for a field's object": ("Track now = library.current; sum += now.length + now.play();", (1, 1)),
    "an argument that is only read": ("sum += through(track);", (0, 0)),
    "a field's object as an argument": ("sum += lengthOf(library.current);", (0, 0)),
    "a new object in a variable": ("Track now = made(); sum += now.length;", (1, 2)),
    "a function that gives a field's object": ("sum += library.playing().length;", (1, 1)),
    "a function that gives its argument": ("sum += same(track).length;", (1, 1)),
    "an object that a field keeps": ("library.current = track;", (1, 1)),
    "two fields change places": ("library.swap();", (3, 3)),
    "a text of a list compared": ("if (names[0] == wanted) { sum += 1; }", (1, 1)),
    "a text looked up in a map": ("sum += byName[wanted] || 0;", (2, 2)),
    "each object of a list": ("for each in tracks { sum += each.length; }", (4, 4)),
    "an object of a list by its index": ("sum += tracks[1].length;", (1, 1)),
    "a chain of objects": ("Track? at = track; while (at != null) { sum += at.length; at = at.next; }", (2, 2)),
    "an interface's method": ("sum += shapes[0].area();", (1, 1)),
    "a structure with two objects": ("Pair pair = pairs[0]; sum += pair.first.length;", (2, 2)),
    "a function value in a field": ("sum += library.twice(round);", (1, 1)),
    "a property's object": ("sum += library.cover.front.pages + library.cover.front.counted();", (0, 0)),
    "a property's object as an argument": ("sum += pagesOf(library.cover.front);", (0, 0)),
    "a variable for a property's object": ("Sheet now = library.cover.front; sum += now.pages;", (0, 0)),
    "a property that can be null": ("Sheet? now = library.cover.back; if (now != null) { sum += now.pages; }", (0, 0)),
    "a property's text": ("sum += library.cover.title.length;", (0, 0)),
    "a property's list by its index": ("for (i64 i = 0; i < 3; i += 1) { sum += library.cover.sizes[i]; }", (0, 0)),
    "a loop over a property's bytes": ("sum += library.cover.added();", (0, 0)),
    "a loop over another object's bytes": (
        "for (i64 i = 0; i < library.cover.bytes.length; i += 1) { sum += i64(library.cover.bytes[i]); }", (0, 0)),
    # `swap` takes three of each. The other one is for the variable.
    "a const field beside a property": ("sum += library.named.across(library);", (3, 3)),
    "a property that only the constructor sets": ("sum += library.named.titled(library);", (3, 3)),
    "a const field beside a property that a function sets": ("sum += library.renamed.across(library);", (3, 3)),
    "a property that a function sets": ("sum += library.renamed.titled(library);", (4, 4)),
    "a const field beside a setter with code": ("sum += library.coded.across(library);", (4, 4)),
    "a const field beside a getter with code": ("sum += library.computed.across(library);", (4, 4)),
    "a const field beside a property that a class replaces": ("sum += library.replaced.across(library);", (4, 4)),
    "a property that changes while a variable has its object": (
        "sum += library.cover.inside(library.spare);", (2, 2)),
}


def program() -> str:
    names = "\n".join(f'\tif (name == "{name}") {{ which = {n}; }}' for n, name in enumerate(CASES, 1))
    cases = "\n".join(f"\t\t\tcase {n}: {code} break;" for n, (code, _) in enumerate(CASES.values(), 1))
    return PROGRAM.replace("NAMES", names).replace("CASES", cases)


class Counts(Case):
    def test_a_variable_has_its_object_for_as_long_as_it_can_be_read(self):
        workspace = self.workspace("Gallery")
        workspace.write("Cover.btrc", COVER)
        workspace.write("Program.btrc", f"import Gallery.Cover;\n\n{HELD}void main() {{\n{HOLDS}}}\n")
        result = workspace.build(jobs=4)
        self.assertEqual(result.diagnostics, [])
        self.assertEqual([line for line in workspace.output(result) if not line.startswith(("ends", "box ends"))], [
            "cover 700 701 cover 700 3 701 turned 704 704 702 62", "assigned 10", "called 20", "hooked 21", "before 23",
            "paired 12", "pairOf 24", "pairAll 25", "element 14", "arrayOf 28", "property 16", "branch 99", "loop 63",
            "given 32 11", "deep2 40", "no", "inside 80", "inside2 82", "through 1071 1070", "local 401", "leaves 301 400",
            "param 500", "other 510", "again 511", "order 32016", "end"])

    def test_what_a_round_counts(self):
        workspace = self.workspace("Gallery")
        checked = workspace.root / "counting-cc"
        checked.write_text(WRAPPER)
        checked.with_name("counting-cc.h").write_text(COUNT)
        checked.chmod(0o755)
        workspace.write("Cover.btrc", COVER)
        workspace.write("Named.btrc", NAMED)
        workspace.write("Program.btrc", "import Gallery.Cover;\nimport Gallery.Named;\n" + program())
        with mock.patch.dict(os.environ, BTRC_CC=str(checked)):
            workspace.store = workspace.root / "store"
            result = workspace.build(jobs=4)
        self.assertEqual(result.diagnostics, [])

        def ran(name: str, rounds: int) -> list[int]:
            done = subprocess.run([str(result.executable), name, str(rounds)], capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            return [int(each) for each in done.stderr.split()]

        found = {name: tuple((more - less) / 10 for less, more in zip(ran(name, 10), ran(name, 20))) for name in CASES}
        self.assertEqual(found, {name: wanted for name, (_, wanted) in CASES.items()})


if __name__ == "__main__":
    unittest.main()
