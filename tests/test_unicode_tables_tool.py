"""`tools/unicode-tables`, which writes the Unicode tables of `Library.Core.Text`: from short files in the form that
Unicode's own have, written for this test.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_unicode_tables_tool
"""

import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402

FILES = {
    "UnicodeData.txt": """0009;<control>;Cc;0;S;;;;;N;TAB;;;;
0041;LATIN CAPITAL LETTER A;Lu;0;L;;;;;N;;;;0061;
0061;LATIN SMALL LETTER A;Ll;0;L;;;;;N;;;0041;;0041
00A0;NO-BREAK SPACE;Zs;0;CS;<noBreak> 0020;;;;N;NON-BREAKING SPACE;;;;
00AD;SOFT HYPHEN;Cf;0;BN;;;;;N;;;;;
00C1;LATIN CAPITAL LETTER A WITH ACUTE;Lu;0;L;0041 0301;;;;N;;;;00E1;
00DF;LATIN SMALL LETTER SHARP S;Ll;0;L;;;;;N;;;;;
00E1;LATIN SMALL LETTER A WITH ACUTE;Ll;0;L;0061 0301;;;;N;;;00C1;;00C1
0130;LATIN CAPITAL LETTER I WITH DOT ABOVE;Lu;0;L;0049 0307;;;;N;;;;0069;
0301;COMBINING ACUTE ACCENT;Mn;230;NSM;;;;;N;;;;;
0341;COMBINING ACUTE TONE MARK;Mn;230;NSM;0301;;;;N;;;;;
0915;DEVANAGARI LETTER KA;Lo;0;L;;;;;N;;;;;
0958;DEVANAGARI LETTER QA;Lo;0;L;0915 093C;;;;N;;;;;
093C;DEVANAGARI SIGN NUKTA;Mn;7;NSM;;;;;N;;;;;
094D;DEVANAGARI SIGN VIRAMA;Mn;9;NSM;;;;;N;;;;;
200C;ZERO WIDTH NON-JOINER;Cf;0;BN;;;;;N;;;;;
200D;ZERO WIDTH JOINER;Cf;0;BN;;;;;N;;;;;
4E00;<CJK Ideograph, First>;Lo;0;L;;;;;N;;;;;
4E1F;<CJK Ideograph, Last>;Lo;0;L;;;;;N;;;;;
1F600;GRINNING FACE;So;0;ON;;;;;N;;;;;
""",
    "DerivedNormalizationProps.txt": """# DerivedNormalizationProps-9.8.7.txt
0341          ; FC_NFKC; 0020 # Mn       A LINE OF ANOTHER PROPERTY
0341          ; Full_Composition_Exclusion # Mn       COMBINING ACUTE TONE MARK
0958          ; Full_Composition_Exclusion # Lo       DEVANAGARI LETTER QA
""",
    "auxiliary/GraphemeBreakProperty.txt": """# GraphemeBreakProperty-9.8.7.txt
# @missing: 0000..10FFFF; Other
0009          ; Control # Cc       <control-0009>
00AD          ; Control # Cf       SOFT HYPHEN
0301          ; Extend # Mn       COMBINING ACUTE ACCENT
0341          ; Extend # Mn       COMBINING ACUTE TONE MARK
093C          ; Extend # Mn       DEVANAGARI SIGN NUKTA
094D          ; Extend # Mn       DEVANAGARI SIGN VIRAMA
200C          ; Extend # Cf       ZERO WIDTH NON-JOINER
200D          ; ZWJ # Cf       ZERO WIDTH JOINER
""",
    "emoji/emoji-data.txt": """# emoji-data.txt
# Used with Emoji Version 9.8 and subsequent minor revisions (if any)
1F600         ; Emoji                # E1.0   [1] (\U0001F600)       grinning face
1F600         ; Extended_Pictographic# E1.0   [1] (\U0001F600)       grinning face
""",
    "DerivedCoreProperties.txt": """# DerivedCoreProperties-9.8.7.txt
0041          ; Uppercase # L&       LATIN CAPITAL LETTER A
0041          ; Cased # L&       LATIN CAPITAL LETTER A
0061          ; Cased # L&       LATIN SMALL LETTER A
00AD          ; Case_Ignorable # Cf       SOFT HYPHEN
# @missing: 0000..10FFFF; InCB; None
094D          ; InCB; Linker # Mn       DEVANAGARI SIGN VIRAMA
0915          ; InCB; Consonant # Lo       DEVANAGARI LETTER KA
0301          ; InCB; Extend # Mn       COMBINING ACUTE ACCENT
0341          ; InCB; Extend # Mn       COMBINING ACUTE TONE MARK
093C          ; InCB; Extend # Mn       DEVANAGARI SIGN NUKTA
200D          ; InCB; Extend # Cf       ZERO WIDTH JOINER
""",
    "EastAsianWidth.txt": """# EastAsianWidth-9.8.7.txt
# @missing: 0000..10FFFF; Neutral
# @missing: 4E00..4E3F; Wide
0041          ; Na # Lu         LATIN CAPITAL LETTER A
4E00..4E1F    ; W  # Lo    [32] CJK UNIFIED IDEOGRAPH-4E00..CJK UNIFIED IDEOGRAPH-4E1F
1F600         ; W  # So         GRINNING FACE
""",
    "SpecialCasing.txt": """# SpecialCasing-9.8.7.txt
# <code>; <lower>; <title>; <upper>; (<condition_list>;)? # <comment>
00DF; 00DF; 0053 0073; 0053 0053; # LATIN SMALL LETTER SHARP S
0130; 0069 0307; 0130; 0130; # LATIN CAPITAL LETTER I WITH DOT ABOVE
03A3; 03C2; 03A3; 03A3; Final_Sigma; # GREEK CAPITAL LETTER SIGMA
0049; 0131; 0049; 0049; tr Not_Before_Dot; # LATIN CAPITAL LETTER I
""",
}


def entries(text: str, name: str) -> list[str]:
    """The items of a table, without its line breaks."""
    found = re.search(rf"const [^\n]* {name} = \[(.*?)\n\];", text, re.S).group(1)
    return re.findall(r"\w+\([^)]*\)|\d+", found)


class Tool(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        copy = Path(cls.folder.name) / "unicode-tables"
        shutil.copytree(ROOT / "tools" / "unicode-tables", copy, ignore=shutil.ignore_patterns("build"))
        result = build(copy, Path(cls.folder.name) / "store", jobs=2)
        assert not result.diagnostics, result.diagnostics
        cls.executable = result.executable

    def write(self, **changes: str) -> tuple[subprocess.CompletedProcess, Path]:
        """Runs the tool on the files above, with other text for some. `UnicodeData` is the file UnicodeData.txt."""
        folder = Path(tempfile.mkdtemp(dir=self.folder.name))
        (folder / "tables").mkdir()
        for name, text in FILES.items():
            (folder / name).parent.mkdir(exist_ok=True)
            (folder / name).write_text(changes.get(Path(name).stem.replace("-", "_"), text))
        done = subprocess.run([self.executable, folder, folder / "tables"], capture_output=True, text=True, timeout=60)
        return done, folder / "tables"

    def test_what_the_tables_say_of_each_character(self):
        done, tables = self.write()
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        text = "".join(each.read_text() for each in sorted(tables.iterdir()))
        look_up = {}
        for prefix, values in (("KIND_", "KINDS"), ("CASE_", "CASES")):
            groups, blocks, numbers = ([int(n) for n in entries(text, prefix + part)] for part in ("GROUPS", "BLOCKS", "NUMBERS"))
            items = entries(text, values)
            look_up[values] = [items[numbers[blocks[groups[cp >> 9] * 32 + (cp >> 4 & 31)] * 16 + (cp & 15)]] for cp in range(0x20000)]
        for cp, wanted in {
            0x8: "Cn, Other, 0, 1, false, false, false, false", 0x9: "Cc, Control, 0, 0, false, false, false, false",
            0x41: "Lu, Other, 0, 1, true, false, false, false", 0xAD: "Cf, Control, 0, 1, false, true, false, false",
            0xC1: "Lu, Other, 0, 1, false, false, true, false", 0x301: "Mn, Extend, 230, 0, false, false, false, true",
            0x341: "Mn, Extend, 230, 0, false, false, true, false", 0x915: "Lo, Consonant, 0, 1, false, false, false, false",
            0x93C: "Mn, Extend, 7, 0, false, false, false, false", 0x94D: "Mn, Linker, 9, 0, false, false, false, false",
            0x200C: "Cf, ExtendApart, 0, 0, false, false, false, false", 0x200D: "Cf, ZWJ, 0, 0, false, false, false, false",
            0x4E05: "Lo, Other, 0, 2, false, false, false, false", 0x4E1F: "Lo, Other, 0, 2, false, false, false, false",
            0x4E20: "Cn, Other, 0, 2, false, false, false, false", 0x4E40: "Cn, Other, 0, 1, false, false, false, false",
            0x1F600: "So, ExtPicto, 0, 2, false, false, false, false", 0x1FFFF: "Cn, Other, 0, 1, false, false, false, false",
        }.items():
            category, grapheme_break, rest = wanted.split(", ", 2)
            self.assertEqual(look_up["KINDS"][cp],
                             f"CharacterKind(UnicodeCategory.{category}, GraphemeBreakProp.{grapheme_break}, {rest})", hex(cp))
        for cp, wanted in {0x40: "0, 0, false", 0x41: "32, 0, false", 0x61: "0, -32, false", 0xDF: "0, 0, true",
                           0xC1: "32, 0, false", 0xE1: "0, -32, false", 0x130: "-199, 0, true"}.items():
            self.assertEqual(look_up["CASES"][cp], f"CaseChange({wanted})", hex(cp))
        self.assertEqual(entries(text, "LONG_LOWER"), ["LongCase(0x0130, 0x0069, 0x0307, 0)"])
        self.assertEqual(entries(text, "LONG_UPPER"), ["LongCase(0x00DF, 0x0053, 0x0053, 0)"])
        self.assertEqual(entries(text, "PARTS"), ["Parts(0x00C1, 0x0041, 0x0301)", "Parts(0x00E1, 0x0061, 0x0301)",
                                                  "Parts(0x0130, 0x0049, 0x0307)", "Parts(0x0341, 0x0301, 0)", "Parts(0x0958, 0x0915, 0x093C)"])
        self.assertEqual(entries(text, "BY_PARTS"), ["0", "2", "1"])

    def test_the_same_files_give_the_same_bytes(self):
        (_, first), (_, second) = self.write(), self.write()
        names = ["UnicodeCases.btrc", "UnicodeKinds.btrc", "UnicodeParts.btrc"]
        self.assertEqual(sorted(each.name for each in first.iterdir()), names)
        for name in names:
            text = (first / name).read_bytes()
            self.assertEqual(text, (second / name).read_bytes())
            self.assertIn(b"from Unicode 9.8.7.", text)
            for file, content in FILES.items():
                self.assertIn(f"{hashlib.sha256(content.encode()).hexdigest()}  {file}\n".encode(), text)

    def test_what_the_tool_does_not_understand_is_an_error(self):
        data, special = FILES["UnicodeData.txt"], FILES["SpecialCasing.txt"]
        for changes, message in (
            ({"UnicodeData": data.replace("0009;", "G9;")}, "UnicodeData.txt:1: 'G9' isn't a code point"),
            ({"UnicodeData": data.replace("0009;", "110000;")}, "UnicodeData.txt:1: '110000' isn't a code point"),
            ({"UnicodeData": data.replace(";Cc;", ";Cx;")}, "UnicodeData.txt:1: no category and combining class: 'Cx' and '0'"),
            ({"UnicodeData": data.replace("0009;<control>;Cc;0;S;;;;;N;TAB;;;;", "0009;TAB;Cc;0")},
             "UnicodeData.txt:1: 13 fields are needed, and there are 4"),
            ({"UnicodeData": data.replace("Ideograph, Last", "Ideograph")},
             "UnicodeData.txt:19: the last of the range that starts at UnicodeData.txt:18 should be here"),
            ({"UnicodeData": ""}, "UnicodeData.txt says nothing of any code point"),
            ({"EastAsianWidth": FILES["EastAsianWidth.txt"].replace("9.8.7", "9.9.0")},
             "EastAsianWidth.txt is of Unicode 9.9.0, and the files before it are of 9.8.7"),
            ({"emoji_data": FILES["emoji/emoji-data.txt"].replace("9.8", "9.7")},
             "emoji/emoji-data.txt is of Unicode 9.7, and the files before it are of 9.8.7"),
            ({"GraphemeBreakProperty": FILES["auxiliary/GraphemeBreakProperty.txt"].replace("Control # Cc", "E_Base # Cc")},
             "auxiliary/GraphemeBreakProperty.txt:3: no grapheme break is called 'E_Base'"),
            ({"DerivedCoreProperties": FILES["DerivedCoreProperties.txt"].replace("0915 ", "094D ")},
             "DerivedCoreProperties.txt:8: U+094D is Consonant here, and Linker elsewhere"),
            ({"DerivedNormalizationProps": "0958 ; Full_Composition_Exclusion"},
             "DerivedNormalizationProps.txt: U+0341 is the same as U+0301, so it should be excluded"),
            ({"SpecialCasing": special.replace("Final_Sigma", "First_Sigma")},
             "SpecialCasing.txt:5: Unicode.toLower and Unicode.toUpper don't know the condition 'First_Sigma'"),
            ({"SpecialCasing": special.replace("00DF; 00DF;", "00DF; 0073;")},
             "SpecialCasing.txt:3: the case of U+00DF should be up to three characters, or the one in UnicodeData.txt"),
        ):
            with self.subTest(message):
                done, tables = self.write(**changes)
                self.assertEqual((done.returncode, done.stderr.strip()), (1, message))
                self.assertEqual(list(tables.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
