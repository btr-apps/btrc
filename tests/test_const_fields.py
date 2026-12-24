"""`public const` fields: only the constructors of their own type set them, and what a program has tested
about one holds as long as the object does, also in another package.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_const_fields.py
"""

import unittest

from test_language import Case

TYPES = """class Track {
	public const string name;
	public const i64 plays = 3;
	public i64 heard = 0;

	public Track(string name, i64 plays = 3) {
		self.name = name;
		if (plays != 3) {
			self.plays = plays;
		}
	}
}

struct Size {
	public const i64 width;
	public const i64 height = 2;
}

struct Spot {
	public i64 x = 0;

	@mut
	public void move() {
		self.x += 1;
	}
}

class Holder {
	public const Spot spot = Spot();
	public const Vector<i64> list = [1, 2];
	public const i64[3] cells = [1, 2, 3];

	public Holder() {}
}

class Box<T> {
	public const T value;

	public Box(T value) {
		self.value = value;
	}
}

"""
# An index that isn't checked reads 40 more than its place, and one that is checked reads 0.
ROW = """public class Row {
	@range(min = 0) public const i64 length;
	public i64 reads = 0;

	public Row(i64 length) {
		self.length = length < 0 ? 0 : length;
	}

	i64 getUnchecked(i64 index) {
		return 40 + index;
	}

	@proven(index < length => getUnchecked)
	@inline
	public i64 operator [](i64 index) {
		if (index < 0 || index >= self.length) {
			throw IndexError(index, self.length);
		}
		return 0;
	}

	public void touch() {
		self.reads += 1;
	}
}
"""
ROW_LINES = ("Row row = Row(8);", "i64 sum = 0;", "for (i64 i = 0; i < row.length; i += 1) {",
             "\tsum += row[i];", "\trow.touch();", "}", "Console.print(sum);",
             "if (row.length > 2) {", "\trow.touch();", "\tConsole.print(row[2]);", "}", "Console.print(row[7]);")


class ConstFields(Case):
    def shows(self, expected: list[str], *lines: str, before: str = TYPES) -> None:
        self.prints(expected, *lines, before=before, corpus="Gallery")

    def refused(self, error: str, *lines: str, more: str = "") -> None:
        """The program has one error, and its text is this."""
        workspace = self.workspace("Gallery")
        workspace.main(*lines, before=TYPES + more)
        [found] = workspace.build().diagnostics
        self.assertTrue(found.endswith(error), found)

    def test_a_constructor_sets_them_and_other_code_reads_them(self):
        self.shows(["a 3 9", "4 5 2", "5 x"], 'Track first = Track("a");', 'Track second = Track("b", 9);',
                    'Console.print(f"{first.name} {first.plays} {second.plays}");',
                    "Size size = Size(4);", "size = Size(4, 5);",
                    'Console.print(f"{size.width} {size.height} {Size(width = 1).height}");',
                    'Console.print(f"{Box<i64>(5).value} {Box<string>("x").value}");')

    def test_the_object_in_one_can_change(self):
        self.shows(["3 7 2"], "Holder holder = Holder();", "holder.list.push(3);", "holder.list[0] = 7;",
                    'Console.print(f"{holder.list.length} {holder.list[0]} {holder.cells[1]}");')

    def test_a_constructor_can_set_one_again_and_reads_what_it_set(self):
        self.shows(["7"], "Console.print(Twice(7).seen);", before="""class Twice {
	public const i64 count;
	public i64 seen = 0;

	public Twice(i64 count) {
		self.count = 1;
		if (self.count == 1) {
			self.count = count;
		}
		self.seen = self.count == 1 ? 100 : self.count;
	}
}

""")

    def test_other_code_cannot_set_one_or_a_part_of_one(self):
        for name, type, lines in (
                ("plays", "Track", ('Track track = Track("a");', "track.plays = 4;")),
                ("plays", "Track", ('Track track = Track("a");', "track.plays += 4;")),
                ("plays", "Track", ('Track track = Track("a");', "track.plays++;")),
                ("width", "Size", ("Size size = Size(4);", "size.width = 5;")),
                ("spot", "Holder", ("Holder holder = Holder();", "holder.spot.x = 4;")),
                ("spot", "Holder", ("Holder holder = Holder();", "holder.spot.move();")),
                ("cells", "Holder", ("Holder holder = Holder();", "holder.cells[0] = 4;")),
                ("value", "Box", ("Box<i64> box = Box<i64>(5);", "box.value = 6;"))):
            with self.subTest(lines[-1]):
                self.refused(f"error E0108: '{name}' is const: only the constructors of '{type}' can set it", *lines)

    def test_a_method_a_closure_and_an_extending_class_are_other_code(self):
        for name, member in (
                ("method", "public Song() {}\n\n\tvoid set() {\n\t\tself.plays = 2;\n\t}"),
                ("closure", "public Song() {\n\t\tFunction<void()> later = () => {\n\t\t\tself.plays = 2;\n\t\t};\n"
                            "\t\tlater();\n\t}")):
            with self.subTest(name):
                self.refused("error E0108: 'plays' is const: only the constructors of 'Song' can set it",
                             more=f"class Song {{\n\tpublic const i64 plays = 1;\n\n\t{member}\n}}\n\n")
        self.refused("error E0108: 'plays' is const: only the constructors of 'Song' can set it", more=(
            "class Song {\n\tpublic const i64 plays = 1;\n\n\tpublic Song() {}\n}\n\n"
            "class Loud extends Song {\n\tpublic Loud() {\n\t\tsuper();\n\t\tself.plays = 2;\n\t}\n}\n\n"))

    def test_only_a_field_is_const_and_only_a_const_field_has_a_range(self):
        for error, member in (("'const' is for a field", "public const i64 count() {\n\t\treturn 1;\n\t}"),
                              ("'const' is for a field", "public const i64 count { get => 1; }"),
                              ("'@range' is for a function, property, parameter or const field",
                               "@range(min = 0) public i64 count = 1;")):
            with self.subTest(member):
                self.refused(f"error E0122: {error}", more=f"class Song {{\n\t{member}\n}}\n\n")

    def test_what_a_constructor_gives_one_with_a_range_is_proven(self):
        self.refused("error E0142: value isn't proven >= 0",
                     more="class Song {\n\t@range(min = 0) public const i64 count = -1;\n}\n\n")
        song = "class Song {{\n\t@range(min = 0) public const i64 count;\n\n\tpublic Song({}i64 count) {{\n" \
               "\t\tself.count = count;\n\t}}\n}}\n\n"
        self.refused("error E0142: value isn't proven >= 0", more=song.format(""))
        self.shows(["4"], "Console.print(Song(4).count);", before=song.format("@range(min = 0) "))

    def test_a_length_that_another_package_tested_holds_across_calls(self):
        self.shows(["348", "42", "0"], *ROW_LINES, before=ROW.replace("public class", "class") + "\n")
        workspace = self.workspace("Gallery")
        workspace.add("Shapes", '[package]\nname = "Shapes"\n\n'
                                '[dependencies]\n"Library.Core" = { path = "../Core" }\n', Row=ROW)
        workspace.main(*ROW_LINES, before="import Shapes.Row;\n\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["348", "42", "0"])

    def test_a_parameter_with_a_default_value_can_have_another(self):
        self.shows(["9 0"], 'Console.print(f"{other(9)} {other()}");',
                    before="i64 other(i64 count = 3) {\n\tif (count != 3) {\n\t\treturn count;\n\t}\n"
                           "\treturn 0;\n}\n\n")


if __name__ == "__main__":
    unittest.main()
