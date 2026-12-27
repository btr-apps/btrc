"""How many retains and releases small programs run. A compiler wrapper counts in the two functions of the runtime that all
of them go through, in the C as it is compiled, so the runtime has nothing for it. Each case runs for 10 and for 20 rounds,
and a tenth of the difference is what one round takes."""

import os
import subprocess
import unittest
from unittest import mock

from test_language import Case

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
