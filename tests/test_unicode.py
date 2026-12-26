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


if __name__ == "__main__":
    unittest.main()
