"""`public const` fields: only the constructors of their own type set them, and what a program has tested
about one holds as long as the object does, also in another package.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_const_fields.py
"""

import re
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
# What a test for null tells about a field that can't change, whatever `touch` does.
LINKS = """public class Row {
	public const i64 x;
	public const Row? next;
	private Row? hidden;
	public Row? open = null;
	public Row(i64 x, Row? next) { self.x = x; self.next = next; self.hidden = next; }
	public i64 inside() {
		if (self.hidden != null) { i64 at = self.hidden.x; touch(self); return at + self.hidden.x; }
		return 0;
	}
}
public void touch(Row row) { row.open = null; }
public class Wide extends Row { public Wide(Row? next) { super(9, next); } }
"""
READS = """struct Mark {
	public const i64? at;
	public const Row? row;
	public Mark(i64? at, Row? row) { self.at = at; self.row = row; }
}
i64 deep(Row row) {
	if (row.next != null && row.next.next != null) { touch(row); return row.next.x + row.next.next.x; }
	return -1;
}
i64 early(Row row) { if (row.next == null) { return -2; } touch(row); return row.next.x; }
i64 wide(Wide row) { return row.next != null ? row.next.x : -3; }
i64 mark(Mark mark) {
	i64 sum = 0;
	if (mark.at != null) { i64 at = mark.at; sum += at; }
	if (mark.row != null) { touch(mark.row); sum += mark.row.x; }
	return sum;
}
i64 looped(Row first) {
	Row row = first;
	i64 sum = 0;
	while (row.next != null) { sum += row.next.x; row = row.next; }
	return sum;
}
i64 closed(Row row) {
	if (row.next != null) { Function<i64()> read = () => row.next.x; return read(); }
	return 0;
}
"""
LINK_LINES = (
    'Row last = Row(3, null);',
    'Row row = Row(1, Row(2, last));',
    'Console.print(f"{deep(row)} {deep(last)} {early(row)} {early(last)} {wide(Wide(row))} {wide(Wide(null))}");',
    'Console.print(f"{mark(Mark(4, row))} {mark(Mark(null, null))} {looped(row)} {closed(row)} {row.inside()}");',
)
NO_VALUE = "error E0119: this may have no value: put it in a variable, and check that with `!= null` first"
CHANGES = """class Row {
	public i64 x = 1;
	public const Row? next;
	public Row? open = null;
	private Row? hidden = null;
	public Row(Row? next) { self.next = next; }
	public Row? shown() { return self.hidden; }
	public void hide() { self.hidden = null; }
	public i64 inside() { if (self.hidden != null) { self.hide(); return 1; } return 0; }
}
struct Place { public const Row? row; public i64 n = 0; public Place(Row? row) { self.row = row; } }
Row make() { return Row(null); }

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

    def test_a_word_before_a_declaration_or_a_type_is_there_once(self):
        for member, message in (
                ("public const const i64 n = 3;", "expected a type, found 'const'"),
                ("public const const MemoryRange<i64>? all = null;", "expected a type, found 'const'"),
                ("public public i64 n = 3;", "expected a member, found 'public'"),
                ("@inline @inline public i64 count() { return 3; }", "expected a member, found '@inline'")):
            with self.subTest(member):
                workspace = self.workspace("Gallery")
                workspace.write("Program.btrc", f"class Track {{ {member} }}\n\nvoid main() {{}}\n")
                self.assertRegex(workspace.build().diagnostics[0], rf"Program\.btrc:1:\d+: error E0001: {message}\Z")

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
        for member in ("public const i64 count() {\n\t\treturn 1;\n\t}", "public const i64 count { get => 1; }"):
            with self.subTest(member):
                self.refused("error E0102: 'const i64' is no type: i64 has nothing that writes",
                             more=f"class Song {{\n\t{member}\n}}\n\n")
        self.refused("error E0122: '@range' is for a function, property, parameter or const field",
                     more="class Song {\n\t@range(min = 0) public i64 count = 1;\n}\n\n")

    def test_what_a_constructor_gives_one_with_a_range_is_proven(self):
        self.refused("error E0142: value isn't proven >= 0",
                     more="class Song {\n\t@range(min = 0) public const i64 count = -1;\n}\n\n")
        song = "class Song {{\n\t@range(min = 0) public const i64 count;\n\n\tpublic Song({}i64 count) {{\n" \
               "\t\tself.count = count;\n\t}}\n}}\n\n"
        self.refused("error E0142: value isn't proven >= 0", more=song.format(""))
        self.shows(["4"], "Console.print(Song(4).count);", before=song.format("@range(min = 0) "))

    def test_a_struct_keeps_the_range_of_a_const_field_whatever_makes_it(self):
        """What code reads without a check trusts it, so memory that holds other bytes can't be read as such a struct,
        and zeros can only if 0 is in the range."""
        made = "struct Part {{\n\t@range(min = {}) public const i64 at{};\n{}}}\n\n"
        own = "\n\tpublic Part(i64 at) {\n\t\tself.at = at;\n\t}\n"
        self.refused("error E0142: argument isn't proven >= 0", "i64 below = -1;", "Part part = Part(below);",
                     more=made.format(0, "", ""))
        self.refused("error E0142: value isn't proven >= 1", more=made.format(1, " = 0", ""))
        self.refused("error E0142: value isn't proven >= 0", more=made.format(0, "", own))
        self.refused("error E0103: expected a bitwise, found Part", "MemoryRange<u8> bytes = MemoryRange.allocate(64);",
                     "Console.print(bytes.reinterpret<Part>()[0].at);", more=made.format(0, "", ""))
        self.refused("error E0103: expected MemoryRange<Part>, found MemoryRange<T>",
                     "MemoryRange<Part> parts = MemoryRange.allocate(4);", more=made.format(1, " = 1", ""))
        self.shows(["0 3 5 true"], "MemoryRange<Part> parts = MemoryRange.allocate(4);", "parts[1] = Part(3);",
                   "Map<Part, i64> known = {Part(2): 5};",
                   'Console.print(f"{parts[0].at} {parts[1].at} {known[Part(2)]} {Part(1) == Part(1)}");',
                   before=made.format(0, "", ""))

    def test_a_length_that_another_package_tested_holds_across_calls(self):
        self.shows(["348", "42", "0"], *ROW_LINES, before=ROW.replace("public class", "class") + "\n")
        workspace = self.workspace("Gallery")
        workspace.add("Shapes", '[package]\nname = "Shapes"\n\n'
                                '[dependencies]\n"Library.Core" = { path = "../Core" }\n', Row=ROW)
        workspace.main(*ROW_LINES, before="import Shapes.Row;\n\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["348", "42", "0"])

    def test_a_test_for_null_holds_until_the_variable_is_assigned(self):
        shown = ["5 -1 2 -2 1 -3", "5 0 5 2 4"]
        self.shows(shown, *LINK_LINES, before=re.sub("(?m)^public ", "", LINKS) + READS)
        workspace = self.workspace("Gallery")
        workspace.add("Shapes", '[package]\nname = "Shapes"\n\n'
                                '[dependencies]\n"Library.Core" = { path = "../Core" }\n', Links=LINKS)
        workspace.main(*LINK_LINES, before="import Shapes.Links;\n\n" + READS)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), shown)

    def test_a_test_for_null_tells_nothing_about_another_value(self):
        for code in ("if (row.open != null) { Console.print(row.open.x); }",
                     "if (row.shown() != null) { Console.print(row.shown().x); }",
                     "if (row.next == null) { Console.print(row.next.x); }",
                     "if (row.next != null) { Console.print(row.next.next.x); }",
                     "if (row.next != null) { Console.print(other.next.x); }",
                     "if (row.next != null) { row = other; Console.print(row.next.x); }",
                     "if (row.next != null) { while (row.x < 3) { Console.print(row.next.x); row = other; } }",
                     "Function<void()> swap = () => { row = other; }; "
                     "if (row.next != null) { swap(); Console.print(row.next.x); }",
                     "if (make().next != null) { Console.print(make().next.x); }",
                     "if (place.row != null) { place = Place(null); Console.print(place.row.x); }"):
            with self.subTest(code):
                self.refused(NO_VALUE, "Row row = make();", "Row other = make();",
                             "Place place = Place(row);", code, more=CHANGES)
        for right, wrong in (("self.next = next;", "self.next = next; if (self.next != null) { self.next = null; "
                                                   "self.x = self.next.x; }"), ("return 1;", "return self.hidden.x;")):
            with self.subTest(wrong):
                self.refused(NO_VALUE, more=CHANGES.replace(right, wrong))

    def test_a_parameter_with_a_default_value_can_have_another(self):
        self.shows(["9 0"], 'Console.print(f"{other(9)} {other()}");',
                    before="i64 other(i64 count = 3) {\n\tif (count != 3) {\n\t\treturn count;\n\t}\n"
                           "\treturn 0;\n}\n\n")


if __name__ == "__main__":
    unittest.main()
