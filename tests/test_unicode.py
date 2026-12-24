"""What `Library.Core.Text.Unicode` says of code points, from the tables that tools/unicode-tables writes.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_unicode
"""

import unittest

from tests.test_core_text import Text

CATEGORIES = "Cn Lu Ll Lt Lm Lo Mn Mc Me Nd Nl No Pc Pd Ps Pe Pi Pf Po Sm Sc Sk So Zs Zl Zp Cc Cf Cs Co".split()

# Code points on both sides of an edge of the tables: the category, what its lower and its upper case add to it, its
# combining class and its width.
EDGES = """
    1F Cc 0 0 0 0, 20 Zs 0 0 0 1, 40 Po 0 0 0 1, 41 Lu 32 0 0 1, 5A Lu 32 0 0 1, 5B Ps 0 0 0 1, 60 Sk 0 0 0 1, 61 Ll
    0 -32 0 1, 7A Ll 0 -32 0 1, 7B Ps 0 0 0 1, 7E Sm 0 0 0 1, 7F Cc 0 0 0 0, 9F Cc 0 0 0 0, A0 Zs 0 0 0 1, BF Po 0 0
    0 1, C0 Lu 32 0 0 1, D6 Lu 32 0 0 1, D7 Sm 0 0 0 1, D8 Lu 32 0 0 1, DE Lu 32 0 0 1, DF Ll 0 0 0 1, E0 Ll 0 -32 0
    1, F7 Sm 0 0 0 1, FF Ll 0 121 0 1, 100 Lu 1 0 0 1, 101 Ll 0 -1 0 1, 12F Ll 0 -1 0 1, 130 Lu -199 0 0 1, 131 Ll 0
    -232 0 1, 138 Ll 0 0 0 1, 139 Lu 1 0 0 1, 148 Ll 0 -1 0 1, 149 Ll 0 0 0 1, 178 Lu -121 0 0 1, 17E Ll 0 -1 0 1,
    17F Ll 0 -300 0 1, 2FF Sk 0 0 0 1, 300 Mn 0 0 230 0, 314 Mn 0 0 230 0, 315 Mn 0 0 232 0, 31A Mn 0 0 232 0, 31B
    Mn 0 0 216 0, 345 Mn 0 84 240 0, 34F Mn 0 0 0 0, 36F Mn 0 0 230 0, 370 Lu 1 0 0 1, 390 Ll 0 0 0 1, 391 Lu 32 0 0
    1, 3A1 Lu 32 0 0 1, 3A2 Cn 0 0 0 1, 3C2 Ll 0 -31 0 1, 3CB Ll 0 -32 0 1, 3CC Ll 0 -64 0 1, 40F Lu 80 0 0 1, 410
    Lu 32 0 0 1, 42F Lu 32 0 0 1, 430 Ll 0 -32 0 1, 450 Ll 0 -80 0 1, 45F Ll 0 -80 0 1, 460 Lu 1 0 0 1, 10FF Ll 0
    3008 0 1, 1100 Lo 0 0 0 2, 115F Lo 0 0 0 2, 1160 Lo 0 0 0 0, 200B Cf 0 0 0 0, 200F Cf 0 0 0 0, 2010 Pd 0 0 0 1,
    2E7F Cn 0 0 0 1, 2E80 So 0 0 0 2, 303F So 0 0 0 1, 3040 Cn 0 0 0 1, A4CF Cn 0 0 0 1, A4D0 Lo 0 0 0 1, ABFF Cn 0
    0 0 1, AC00 Lo 0 0 0 2, D7A3 Lo 0 0 0 2, D7A4 Cn 0 0 0 1, FEFF Cf 0 0 0 0, FF00 Cn 0 0 0 1, FF21 Lu 32 0 0 2,
    FF3A Lu 32 0 0 2, FF5A Ll 0 -32 0 2, FF60 Pe 0 0 0 2, FF61 Po 0 0 0 1, 1F2FF Cn 0 0 0 1, 1F300 So 0 0 0 2, 1FAFF
    Cn 0 0 0 1, 1FB00 So 0 0 0 1, 1FFFF Cn 0 0 0 1, 20000 Lo 0 0 0 2, 2A6DF Lo 0 0 0 2, 2A6E0 Cn 0 0 0 2, 2FFFD Cn 0
    0 0 2, 2FFFE Cn 0 0 0 1, 3FFFD Cn 0 0 0 2, 3FFFE Cn 0 0 0 1, 3FFFF Cn 0 0 0 1, 40000 Cn 0 0 0 1, 10FFFF Cn 0 0 0
    1
"""


class CodePoints(Text):
    def test_the_edges_of_every_property(self):
        wanted = [each.split() for each in EDGES.replace("\n", " ").split(", ")]
        lines = self.run_program("Edges", """
import Library.Core.Text.Unicode;

void main() {
	Vector<i32> points = [""" + ", ".join(f"0x{each[0]}" for each in wanted) + """];
	for cp in points {
		Console.print(f"{i32(Unicode.category(cp))} {Unicode.toLowerChar(cp) - cp} {Unicode.toUpperChar(cp) - cp} {Unicode.combiningClass(cp)} {Unicode.charWidth(cp)}");
	}
	Vector<i32> outside = [-1, 0x110000, 0x7FFFFFFF];
	for cp in outside {
		Console.print(f"{i32(Unicode.category(cp))} {Unicode.toLowerChar(cp) == cp} {Unicode.combiningClass(cp)} {Unicode.charWidth(cp)}");
	}
}
""")
        self.assertEqual(lines[:-3], [" ".join([str(CATEGORIES.index(category)), *rest]) for _, category, *rest in wanted])
        self.assertEqual(lines[-3:], ["0 true 0 1"] * 3)

    def test_no_code_point_changes_by_accident(self):
        """A digest of these properties of all 1,114,112 code points. New data has another one."""
        self.assertEqual(self.run_program("Every", """
import Library.Core.Text.Unicode;

u64 add(u64 digest, i64 value) { return (digest ^ u64(value)) * 1099511628211; }

void main() {
	u64 digest = 14695981039346656037;
	for (i32 cp = 0; cp < 0x110000; cp += 1) {
		digest = add(digest, i64(Unicode.category(cp)));
		digest = add(digest, i64(Unicode.toLowerChar(cp) - cp));
		digest = add(digest, i64(Unicode.toUpperChar(cp) - cp));
		digest = add(add(digest, Unicode.combiningClass(cp)), Unicode.charWidth(cp));
	}
	Console.print(digest);
}
"""), ["11421164071472018937"])

    def test_every_composed_character_is_put_together_again(self):
        """Except for the ones that Unicode excludes, so that old text stays as it is."""
        self.assertEqual(self.run_program("Composed", """
import Library.Core.Text.{Unicode, UTF8};

void main() {
	i64 composed = 0;
	i64 same = 0;
	for (i32 cp = 1; cp < 0x20000; cp += 1) {
		if (cp >= 0xD800 && cp < 0xE000) { continue; }
		Vector<i32> one = [cp];
		string text = UTF8.fromCodePoints(one);
		string parts = Unicode.normalizeNFD(text);
		if (parts != text) {
			composed += 1;
			if (Unicode.normalizeNFC(parts) == text) { same += 1; }
		}
	}
	Vector<i32> none = [0x41, 0x327, 0x7A, 0x303, 0x17E, 0x30B];
	string text = UTF8.fromCodePoints(none);
	Console.print(f"{composed} {same} {Unicode.normalizeNFC(text) == text}");
}
"""), ["12711 12133 true"])

    def says(self, name: str, wanted: list[tuple[str, str]]) -> None:
        """Runs one print for each expression, and compares."""
        lines = "\n".join(f"\tConsole.print({code});" for code, _ in wanted)
        self.assertEqual(self.run_program(name, f"""
import Library.Core.Text.{{Unicode, UTF8}};

string points(string text) {{
	Vector<string> found = [];
	for each in UTF8.toCodePoints(text) {{ found.push(f"{{each}}"); }}
	return string.join(found, " ");
}}

string of(Vector<i32> codePoints) {{ return UTF8.fromCodePoints(codePoints); }}

string split(Vector<i32> codePoints) {{
	Vector<string> found = [];
	string text = of(codePoints);
	for each in Unicode.graphemes(text) {{ found.push(f"{{UTF8.codePointCount(each)}}"); }}
	return found.length == Unicode.graphemeCount(text) ? string.join(found, " ") : "graphemes and graphemeCount differ";
}}

void main() {{
{lines}
}}
"""), [each for _, each in wanted])

    def test_a_case_can_have_another_length(self):
        self.says("Cases", [
            ('Unicode.toUpper("straße, ﬃ, ŉ, ΐ")', "STRASSE, FFI, \u02bcN, Ι\u0308\u0301"),
            ('Unicode.toUpperChar(0xDF)', "223"),
            ('Unicode.toLower("İ")', "i\u0307"), ('Unicode.toLowerChar(0x130)', "105"),
            ('Unicode.toLower("STRASSE I")', "strasse i"), ('Unicode.toUpper("ı i")', "I I"),
            ('Unicode.toUpper("ǆ ა")', "Ǆ Ა"), ('Unicode.toLower("ǅ Ა 𐐀")', "ǆ ა 𐐨")])

    def test_a_sigma_at_the_end_of_a_word(self):
        """The end of the text is the end of a word, so a slice can have another sigma than the text it's from."""
        self.says("Sigma", [
            ('Unicode.toLower("ΟΔΥΣΣΕΥΣ ΟΣ")', "οδυσσευς ος"), ('Unicode.toLower("Σ ΑΣΑ")', "σ ασα"),
            ('Unicode.toLower("ΑΣ\'Α ΑΣ\'. ΑΣ1Α")', "ασ'α ας'. ας1α"),
            ('Unicode.toLower("ΑΣΑ".slice(0, 4))', "ας"), ('Unicode.toLower("ΑΣΑ".slice(2, 6))', "σα"),
            ('Unicode.toLower("ΑΣΑ".slice(0, 4)) + Unicode.toLower("ΑΣΑ".slice(4, 6))', "αςα"),
            ('points(Unicode.toLower("Α\u0301Σ\u0301"))', "945 769 962 769"), ('Unicode.toLower("ʰΣ")', "ʰς")])

    def test_characters_that_are_the_same_as_others(self):
        self.says("Same", [
            ('points(Unicode.normalizeNFD("ế Å 각 豈"))', "101 770 769 32 65 778 32 4352 4449 4520 32 35912"),
            ('points(Unicode.normalizeNFC("e\u0302\u0301 \u212B \u1100\u1161\u11A8 \uF900"))', "7871 32 197 32 44033 32 35912"),
            ('points(Unicode.normalizeNFC("\u0915\u093C \u0344"))', "2325 2364 32 776 769"),
            ('points(Unicode.normalizeNFC("a\u0327\u0301 a\u0301\u0327"))', "225 807 32 225 807"),
            ('points(Unicode.normalizeNFD(of([0x1D160])))', "119128 119141 119150"),
            ('points(Unicode.normalizeNFC(of([0x11099, 0x110BA])))', "69786")])

    def test_which_code_points_stay_together(self):
        """The number of code points in each grapheme cluster, one row for each rule of UAX #29."""
        self.says("Clusters", [(f"split([{', '.join(map(hex, points))}])", wanted) for points, wanted in (
            ([0xD, 0xA, 0xD, 0xD, 0x301, 0xA], "2 1 1 1 1"),  # GB3 to GB5
            ([0x1100, 0x1161, 0x11A8, 0x11A8, 0x1161, 0xAC00, 0x11A8, 0xAC01, 0x1161], "4 1 2 1 1"),  # GB6 to GB8
            ([0x61, 0x301, 0x200D, 0x200C, 0x1F3FB, 0x62], "5 1"),  # GB9
            ([0x915, 0x93E, 0x915, 0x903, 0x61], "2 2 1"),  # GB9a
            ([0x600, 0x61, 0x600, 0xA, 0x600], "2 1 1 1"),  # GB9b
            ([0x915, 0x94D, 0x937, 0x94D, 0x93C, 0x200D, 0x924, 0x924], "7 1"),  # GB9c
            ([0x915, 0x94D, 0x200C, 0x937, 0x61, 0x94D, 0x937], "3 1 2 1"),
            ([0x1F469, 0x1F3FB, 0x200D, 0x1F680, 0x200D, 0x200D, 0x1F680, 0x61, 0x200D, 0x1F680], "6 1 2 1"),  # GB11
            ([0x1F1FA, 0x1F1F8, 0x1F1FA, 0x1F1F8, 0x1F1FA, 0x61, 0x1F1FA, 0x1F1F8], "2 2 1 1 2"),  # GB12, GB13
        )])


if __name__ == "__main__":
    unittest.main()
