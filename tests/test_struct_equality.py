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

    def test_a_struct_with_a_field_that_has_no_equality_has_none(self):
        for line, expected in (
                ("Console.print(holder == holder);", "62:23: error E0106: no '==' takes (Holder, Holder)"),
                ("Map<Holder, i64> map = {};",
                 "62:2: error E0102: 'Map<Holder, i64>' is no type: it takes an IEquatable, not Holder"),
                ("Console.print(pair == pair);", "62:21: error E0106: no '==' takes (Pair<i64, Thing>, Pair<i64, Thing>)")):
            with self.subTest(line):
                self.reports(f"Program.btrc:{expected}", "Holder holder = Holder(1, Thing());",
                             "Pair<i64, Thing> pair = Pair<i64, Thing>(1, Thing());", line, before=TYPES, corpus="Gallery")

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
