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
