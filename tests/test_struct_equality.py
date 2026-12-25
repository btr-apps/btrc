"""`==` of structs that don't define one, and of optionals: every field takes part, and a key of a map is found by the
same fields.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_struct_equality.py
"""

import unittest

from test_language import Case

TYPES = """struct Name {
	public string first;
	public string? middle;
	public i64 year;
}

struct Pair<A, B> {
	public A left;
	public B right;
}

struct Entry {
	public Name name;
	public i64? count;
	public Pair<string, Name?> other;
}

class Thing {
	public i64 x = 1;
}

struct Holder {
	public i64 count;
	public Thing thing;
}

struct Titled {
	public string title;
	public i64 plays;

	public bool operator ==(Titled other) {
		return self.title == other.title;
	}
}

class Loud {
	public i64 level;

	public Loud(i64 level) {
		self.level = level;
	}

	public bool operator ==(Loud other) {
		if (other.level < 0) {
			throw StateError("below");
		}
		return self.level == other.level;
	}
}

struct Noise {
	public Loud loud;
}

bool same<T : IEquatable>(T a, T b) {
	return a == b;
}

"""

SPOT = """public struct Spot {
	private const string name;
	private const i64? row;
	private const i32[2] size = [1, 2];

	public Spot(string name, i64? row) {
		self.name = name;
		self.row = row;
	}
}
"""

SPOT_LINES = ('Spot one = Spot("a", 1);', 'Console.print(f"{one == Spot("a", 1)} {one == Spot("a", null)}");',
              "Map<Spot, i64> map = {};", "map[one] = 4;",
              'Console.print(f"{map[Spot("a", 1)] == 4} {map[Spot("b", 1)] == 4}");')


KEYS = """class Track {
	public string name;
	public Track(string name) { self.name = name; }
	public bool operator ==(Track other) { return self.name == other.name; }
}
class Song extends Track { public Song(string name) { super(name); } }
class Hashed implements IHashable {
	public i64 row = 1;
	public u64 hashCode() { return 1; }
}
struct Place {
	public string text;
	public i64 line;
	public Place(string text, i64 line) { self.text = text; self.line = line; }
	public bool operator ==(Place other) { return self.text == other.text; }
}
struct Cue { public i64 at; public Place? place; public Cue(i64 at) { self.at = at; self.place = null; } }
struct Listed { public Vector<i64> all; public Listed(Vector<i64> all) { self.all = all; } }
"""


class StructEquality(Case):
    def shows(self, expected, *lines, before=TYPES):
        return self.prints(expected, *lines, before=before, corpus="Gallery")

    def test_each_field_takes_part(self):
        self.shows(["true false false false", "true false", "true false"],
                   'Name ada = Name("Ada", null, 1815);',
                   'Console.print(f"{ada == Name("Ada", null, 1815)} {ada == Name("Ida", null, 1815)} '
                   '{ada == Name("Ada", "K", 1815)} {ada == Name("Ada", null, 1816)}");',
                   'Entry entry = Entry(ada, 3, Pair<string, Name?>("x", ada));',
                   'Entry equal = Entry(Name("Ada", null, 1815), 3, Pair<string, Name?>("x", ada));',
                   'Console.print(f"{entry == equal} {entry != equal}");',
                   'equal.other.right = null;', 'Console.print(f"{equal == equal} {same<Entry>(entry, equal)}");')

    def test_two_optionals_are_equal_without_values_or_with_equal_ones(self):
        self.shows(["true false true true", "false true true", "false"], "i64? one = 1;", "i64? again = 1;",
                   "i64? none = null;", 'Console.print(f"{one == again} {one == none} {none == none} {1 == one}");',
                   'string? text = "a";', "string? missing = null;",
                   'Console.print(f"{text == missing} {missing == missing} {text == "a"}");',
                   "Console.print(same<Name?>(Name(\"Ada\", null, 1815), null));")

    def test_a_key_is_found_by_its_fields(self):
        self.shows(["true false 1", "1"], "Map<Name, i64> map = {};", 'map[Name("Ada", null, 1815)] = 7;',
                   'map[Name("Ada", null, 1815)] = 8;',
                   'Console.print(f"{map[Name("Ada", null, 1815)] == 8} {map[Name("Ada", "K", 1815)] == 8} '
                   '{map.length}");',
                   "Set<Pair<string, i64?>> set = Set<Pair<string, i64?>>();", 'set.add(Pair<string, i64?>("a", null));',
                   'set.add(Pair<string, i64?>("a", null));', "Console.print(set.length);")

    def test_the_equality_that_a_struct_defines_is_the_one_used(self):
        self.shows(["true false"], 'Titled a = Titled("a", 1);',
                   'Console.print(f"{a == Titled("a", 2)} {a == Titled("b", 1)}");')

    def test_an_error_in_a_fields_equality_ends_the_comparison(self):
        self.shows(["true", "below"], "Noise noise = Noise(Loud(1));", "Console.print(noise == noise);", "try {",
                   "\tConsole.print(noise == Noise(Loud(-1)));", "} catch (Error error) {",
                   "\tConsole.print(error.message());", "}")

    def test_a_fixed_array_is_equal_when_each_element_is(self):
        types = ("struct Song { public string name; public i64 plays; }\n"
                 "struct Shelf { public Song[2] songs; public u8[4] tag; }\n"
                 "@realtime bool sameTag(u8[4] a, u8[4] b) { return a == b; }\n"
                 "@realtime bool sameShelf(Shelf a, Shelf b) { return a == b; }\n")
        self.shows(["true false true", "true false false", "7", "true false"], 'string end = "b";',
                   'Song[2] one = [Song("a", 1), Song(f"a{end}", 2)];',
                   'Song[2] two = [Song("a", 1), Song(f"a{end}", 2)];',
                   'Song[2] three = [Song("a", 1), Song("ac", 2)];',
                   'Console.print(f"{one == two} {one == three} {one != three}");',
                   "Shelf a = Shelf(one, [1, 2, 3, 4]);", "Shelf b = Shelf(two, [1, 2, 3, 4]);",
                   "Shelf c = Shelf(two, [1, 2, 3, 5]);",
                   'Console.print(f"{sameShelf(a, b)} {sameShelf(a, c)} {sameTag(a.tag, c.tag)}");',
                   "Map<Shelf, i64> places = {a: 7};", "i64? found = places[b];",
                   "if (found != null) { Console.print(found); }",
                   "i32[3][2] grid = [[1, 2], [3, 4], [5, 6]];", "i32[3][2] other = grid;", "other[2][1] = 9;",
                   'Console.print(f"{grid == grid} {grid == other}");', before=types)

    def test_a_struct_with_a_field_that_has_no_equality_has_none(self):
        for line, expected in (
                ("Console.print(holder == holder);", "62:23: error E0106: no '==' takes (Holder, Holder)"),
                ("Map<Holder, i64> map = {};",
                 "62:2: error E0102: 'Map<Holder, i64>' is no type: it takes an IKey, not Holder: 'Thing' has no '=='"),
                ("Console.print(pair == pair);", "62:21: error E0106: no '==' takes (Pair<i64, Thing>, Pair<i64, Thing>)")):
            with self.subTest(line):
                self.reports(f"Program.btrc:{expected}", "Holder holder = Holder(1, Thing());",
                             "Pair<i64, Thing> pair = Pair<i64, Thing>(1, Thing());", line, before=TYPES, corpus="Gallery")

    def test_a_struct_can_have_ranges_whose_elements_have_no_equality(self):
        types = ("import Library.Core.MemoryRange;\nstruct Rows { public MemoryRange<(i32, i64)>? rows = null; "
                 "public MemoryRange<i32>? line = null; }\nstruct Line { public MemoryRange<i32> line; }\n")
        self.prints(["false", "true"], "MemoryRange<i32> a = MemoryRange.allocate<i32>(1);", "Rows rows = Rows();",
                    "MemoryRange<i32> b = MemoryRange.allocate<i32>(1);", "b[0] = 2;",
                    "Console.print(Line(a) == Line(b));", "a[0] = 2;", "Console.print(Line(a) == Line(b));", before=types,
                    corpus="Gallery")
        self.reports("Program.btrc:6:21: error E0106: no '==' takes (Rows, Rows)", "Rows rows = Rows();",
                     "Console.print(rows == rows);", before=types, corpus="Gallery")

    def test_a_key_says_which_type_in_it_lacks_what(self):
        own, none = "has an '==' of its own, but no 'IHashable.hashCode'", "has no '=='"
        for type, why in (("Place", f"'Place' {own}"), ("Song", f"'Song' {own}"), ("Cue", f"'Place' {own}"),
                          ("Place?", f"'Place' {own}"), ("MemoryRange<Track>", f"'Track' {own}"),
                          ("Hashed", f"'Hashed' {none}"), ("Listed", f"'Vector<i64>' {none}")):
            with self.subTest(type):
                self.reports(f"Program.btrc:20:2: error E0102: 'Set<{type}>' is no type: it takes an IKey, "
                             f"not {type}: {why}",
                             f"Set<{type}> all = Set<{type}>();", before=KEYS, corpus="Gallery")
        for key, value in (("Place", "{}"), ("Track", "Map<Track, i64>()")):
            with self.subTest(key):
                self.reports(f"Program.btrc:20:2: error E0102: 'Map<{key}, i64>' is no type: it takes an IKey, "
                             f"not {key}: '{key}' {own}",
                             f"Map<{key}, i64> all = {value};", before=KEYS, corpus="Gallery")
        self.reports("Program.btrc:19:27: error E0102: 'Set<T>' is no type: it takes an IKey, not T",
                     "Console.print(true);", before=KEYS + "void fill<T : IEquatable>(Set<T> all) { }\n",
                     corpus="Gallery")

    def test_a_key_is_found_by_the_hash_that_its_type_or_its_fields_define(self):
        self.shows(["7 8 -1", "false true", "4 5"], "Map<Track, i64> tracks = {};", 'tracks[Track("a", 1)] = 7;',
                   "Map<Cue, i64> cues = {};", 'cues[Cue(Track("a", 1), 3)] = 8;',
                   'Console.print(f"{tracks[Track("a", 2)] || -1} {cues[Cue(Track("a", 5), 3)] || -1} '
                   '{cues[Cue(Track("a", 5), null)] || -1}");',
                   "Bag<string> bag = Bag<string>();", 'Console.print(f"{bag.add("x")} {bag.add("x")}");',
                   "Map<f32x3, i64> spots = {f32x3(1.0, 2.0, 3.0): 4};", "Map<i64?, i64> maybe = {};",
                   "maybe[null] = 5;", 'Console.print(f"{spots[f32x3(1.0, 2.0, 3.0)] || -1} {maybe[null] || -1}");',
                   before="""class Track implements IHashable {
	public string name;
	public i64 row;
	public Track(string name, i64 row) { self.name = name; self.row = row; }
	public bool operator ==(Track other) { return self.name == other.name; }
	public u64 hashCode() { return self.name.hashCode(); }
}
struct Cue { public Track track; public i64? at; public Cue(Track track, i64? at) { self.track = track; self.at = at; } }
class Bag<T : IKey> {
	Set<T> items = Set<T>();
	public bool add(T item) { return !self.items.add(item) && item == item; }
}
""")

    def test_a_struct_has_a_table_whose_keys_get_their_hash_from_another_type(self):
        # Which constructor a struct gets depends on whether a field is an object, and a Map is a type only for a key.
        self.shows(["0 2 0 1", "0 1", "3 2", "0 false 1"], 'Map<string, i64> given = {"a": 1, "b": 2};',
                   'Map<Name, i64> names = {Name("a"): 1};',
                   'Console.print(f"{Values().all.length} {Values(given).all.length} {Named().all.length} '
                   '{Named(names).all.length}");',
                   'Console.print(f"{Outer().values.all.length} '
                   '{Outer(Values(given), Named(names)).named.all[Name("a")] || -1}");',
                   'Console.print(f"{Kept<string, i64>("c", 3, given).all.length} '
                   '{Kept<Name, i64>(Name("b"), 2, names).all.length}");',
                   'Holder holder = Holder();',
                   'Console.print(f"{holder.outer.values.all.length} {holder.kept.all[Name("k")] == null} '
                   '{holder.kept.all.length}");',
                   before="""struct Name {
	public const string text;
	public const string? more = null;
	public Name(string text) { self.text = text; }
}
struct Values {
	public const Map<string, i64> all;
	public Values(Map<string, i64>? all = null) { self.all = all || Map<string, i64>(); }
}
struct Named {
	public const Map<Name, i64> all;
	public Named(Map<Name, i64>? all = null) { self.all = all || Map<Name, i64>(); }
}
struct Outer {
	public const Values values;
	public const Named named;
	public Outer(Values? values = null, Named? named = null) {
		self.values = values || Values();
		self.named = named || Named();
	}
}
struct Kept<K : IKey, V> {
	public const Map<K, V> all;
	public Kept(K key, V value, Map<K, V>? all = null) { self.all = all || Map<K, V>(); self.all[key] = value; }
}
class Holder {
	public Outer outer;
	public Kept<Name, Values> kept;
	public Holder(Outer? outer = null) {
		self.outer = outer || Outer();
		self.kept = Kept<Name, Values>(Name("k"), Values());
	}
}

""")

    def test_private_fields_take_part_in_another_package_too(self):
        self.shows(["true false", "true false"], *SPOT_LINES, before=SPOT.replace("public struct", "struct") + "\n")
        workspace = self.workspace("Gallery")
        workspace.add("Shapes", '[package]\nname = "Shapes"\n\n'
                                '[dependencies]\n"Library.Core" = { path = "../Core" }\n', Spot=SPOT)
        workspace.main(*SPOT_LINES, before="import Shapes.Spot;\n\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["true false", "true false"])


if __name__ == "__main__":
    unittest.main()
