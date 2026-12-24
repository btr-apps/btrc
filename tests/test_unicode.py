"""What `Library.Core.Text.Unicode` says of code points, from the tables in UnicodeTables.btrc.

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
    17F Ll 0 0 0 1, 2FF Cn 0 0 0 1, 300 Mn 0 0 230 0, 314 Mn 0 0 230 0, 315 Mn 0 0 232 0, 31A Mn 0 0 232 0, 31B Mn 0
    0 216 0, 345 Mn 0 0 240 0, 34F Mn 0 0 0 0, 36F Mn 0 0 230 0, 370 Cn 0 0 0 1, 390 Cn 0 0 0 1, 391 Lu 32 0 0 1,
    3A1 Lu 32 0 0 1, 3A2 Cn 0 0 0 1, 3C2 Ll 0 -31 0 1, 3CB Cn 0 -32 0 1, 3CC Cn 0 0 0 1, 40F Lu 80 0 0 1, 410 Lu 32
    0 0 1, 42F Lu 32 0 0 1, 430 Ll 0 -32 0 1, 450 Ll 0 -80 0 1, 45F Ll 0 -80 0 1, 460 Cn 0 0 0 1, 10FF Cn 0 0 0 1,
    1100 Lo 0 0 0 2, 115F Lo 0 0 0 2, 1160 Lo 0 0 0 0, 200B Cf 0 0 0 0, 200F Cf 0 0 0 0, 2010 Pd 0 0 0 1, 2E7F Cn 0
    0 0 1, 2E80 Cn 0 0 0 2, 303F Cn 0 0 0 1, 3040 Cn 0 0 0 1, A4CF Cn 0 0 0 2, A4D0 Cn 0 0 0 1, ABFF Cn 0 0 0 1,
    AC00 Lo 0 0 0 2, D7A3 Lo 0 0 0 2, D7A4 Cn 0 0 0 1, FEFF Cf 0 0 0 0, FF00 Cn 0 0 0 2, FF21 Lu 32 0 0 2, FF3A Lu
    32 0 0 2, FF5A Ll 0 -32 0 2, FF60 Cn 0 0 0 2, FF61 Cn 0 0 0 1, 1F2FF Cn 0 0 0 1, 1F300 So 0 0 0 2, 1FAFF So 0 0
    0 2, 1FB00 Cn 0 0 0 1, 1FFFF Cn 0 0 0 1, 20000 Lo 0 0 0 2, 2A6DF Lo 0 0 0 2, 2A6E0 Cn 0 0 0 2, 2FFFD Cn 0 0 0 2,
    2FFFE Cn 0 0 0 1, 3FFFD Cn 0 0 0 2, 3FFFE Cn 0 0 0 1, 3FFFF Cn 0 0 0 1, 40000 Cn 0 0 0 1, 10FFFF Cn 0 0 0 1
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
"""), ["3326538332340933531"])

    def test_every_composed_character_is_put_together_again(self):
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
	Vector<i32> none = [0x41, 0x327, 0x7A, 0x302, 0x17E, 0x30B];
	string text = UTF8.fromCodePoints(none);
	Console.print(f"{composed} {same} {Unicode.normalizeNFC(text) == text}");
}
"""), ["11333 11333 true"])

    def test_which_code_points_stay_with_the_one_before(self):
        """How many characters there are where a code point follows a letter, itself, an emoji with a joiner, and the parts
        L, V and T of a Hangul syllable."""
        wanted = {
            "222222": [0x0, 0x9, 0xB, 0x1F, 0x7F, 0x9F, 0x200B, 0x2028, 0x2029],
            "111111": [0x300, 0x36F, 0x483, 0x489, 0x591, 0x5C7, 0x64B, 0x65F, 0x200C, 0x200D, 0xFE00, 0xFE0F, 0xFE20, 0xFE2F, 0x1F3FB, 0x1F3FF],
            "212222": [0x1F1E6, 0x1F1FF], "221222": [0x231A, 0x231B, 0x2600, 0x27BF, 0x1F300, 0x1F3FA, 0x1F400, 0x1FAFF],
            "212122": [0x1100, 0x115F, 0xA960, 0xA97C], "212112": [0x1160, 0x11A7, 0xD7B0, 0xD7C6],
            "212211": [0x11A8, 0x11FF, 0xD7CB, 0xD7FB], "222122": [0xAC00, 0xAC01, 0xD7A3],
            "222222 ": [0x20, 0x7E, 0xA0, 0x2FF, 0x370, 0x10FF, 0x2027, 0x202A, 0x2319, 0x231C, 0x25FF, 0x27C0, 0xD7A4, 0x1F2FF, 0x1FB00]}
        points = [cp for each in wanted.values() for cp in each]
        self.assertEqual(self.run_program("Breaks", """
import Library.Core.Text.{Unicode, UTF8};

i64 count(Vector<i32> points) { return Unicode.graphemeCount(UTF8.fromCodePoints(points)); }

void main() {
	Vector<i32> points = [""" + ", ".join(map(hex, points)) + """];
	for cp in points {
		Console.print(f"{count([97, cp])}{count([cp, cp])}{count([0x1F600, 0x200D, cp])}{count([0x1100, cp])}{count([0x1161, cp])}{count([0x11A8, cp])}");
	}
}
"""), [each.strip() for each, some in wanted.items() for _ in some])


if __name__ == "__main__":
    unittest.main()
