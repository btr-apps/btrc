"""Text of bytes that aren't UTF-8: what a program reads, writes and shows of them."""

import os
import random
import struct
import subprocess
import sys
import unittest
from pathlib import Path

from test_core_text import Text
from manifests import manifest
from shared_tools import for_one_line


class BrokenText(Text):
    # Text with half a character: what is left of it is one broken part, however many bytes that has.
    HALVES = """
Vector<string> halves() {
	string three = "中";
	string four = "😀";
	return ["a" + three.slice(0, 2) + "b", "a" + four.slice(0, 3), four.slice(2, 4), three.slice(0, 1) + three.slice(0, 2) + "é"];
}
"""

    def test_a_broken_part_is_one_character_everywhere(self):
        lines = self.run_program("BrokenParts", self.HALVES + """
import Library.Core.Bytes.Hex;
import Library.Core.Data.JSON;
import Library.Core.Text.{Unicode, UTF8};

void main() {
	for text in halves() {
		string repaired = UTF8.decodeLossy(text.toBytes());
		bool texts = Unicode.toLower(text) == repaired && Unicode.toUpper(text) == Unicode.toUpper(repaired) && Unicode.normalizeNFC(text) == repaired;
		bool json = JSON.stringify(JSONValue.Text(text)) == JSON.stringify(JSONValue.Text(repaired));
		Console.print(f"{text.split("").length} {UTF8.codePointCount(text)} {Unicode.displayWidth(text)} {Unicode.graphemes(text).length} {texts} {json}");
	}
}
""")
        self.assertEqual(lines, [f"{count} {count} {count} {count} true true" for count in (3, 2, 2, 3)])

    def test_what_is_written_can_be_read_again(self):
        lines = self.run_program("BrokenWritten", self.HALVES + """
import Library.Core.Data.{JSON, TOML};
import Library.Core.Text.UTF8;

void main() {
	for text in halves() {
		string repaired = UTF8.decodeLossy(text.toBytes());
		Map<string, TOMLValue> toml = {text: TOMLValue.Text(text)};
		Map<string, JSONValue> json = {text: JSONValue.Text(text)};
		string? fromTOML = TOML.asString(TOML.parse(TOML.stringify(toml))[repaired] || TOMLValue.Bool(false));
		Console.print(f"{fromTOML == repaired} {JSON.read(JSON.stringify(JSONValue.Object(json)))[repaired].text == repaired}");
	}
}
""")
        self.assertEqual(lines, ["true true"] * 4)


class TextFromBytes(Text):
    def test_only_utf_8_becomes_a_string(self):
        self.run_program("StrictText", """
import Library.Core.Bytes.Hex;

void look(string hex) {
	try {
		string text = string.fromBytes(Hex.decode(hex));
		Console.print(Hex.encode(text.toBytes()));
	} catch (FormatError error) {
		Console.print(error.message());
	}
}

i32 main(Vector<string> args) {
	for (i64 at = 1; at < args.length; at += 1) {
		look(args[at]);
	}
	for (i64 byte = 126; byte < 130; byte += 1) {
		try {
			Console.print(string.fromByte(u8(byte)));
		} catch (FormatError error) {
			Console.print(error.message());
		}
	}
	Console.print(string.fromBytes(Hex.decode("61ff"), 1));
	return 0;
}
""")
        source = random.Random(5)
        pieces = [b"a", b"plain text, more than thirty-two bytes of it", "é".encode(), "中".encode(), "😀".encode(), b"\0"]
        broken = [b"\xff", b"\x80", b"\xc3", b"\xe4\xb8", b"\xf0\x9f\x98", b"\xc0\xaf", b"\xed\xa0\x80", b"\xf4\x90\x80\x80", b"\xe0\x80\x80"]
        cases = [b"".join(source.choice(pieces if source.random() < 0.95 else broken) for _ in range(source.randint(1, 12))) for _ in range(800)]
        wants = []
        for case in cases:
            try:
                wants.append(case.decode().encode().hex())
            except UnicodeDecodeError as error:
                wants.append(f"the bytes are no UTF-8 from byte {error.start} on")
        self.assertGreater(sum("no UTF-8" in want for want in wants), 100)
        for part in for_one_line([case.hex() for case in cases]):
            found, wanted, wants = self.run_again(part), wants[:len(part)], wants[len(part):]
            self.assertEqual(found, [*wanted, "~", "\x7f", *["the bytes are no UTF-8 from byte 0 on"] * 2, "a"])

    def test_a_photo_with_a_latin_1_caption_opens(self):
        # One entry: the image description, 5 bytes of text at byte 26.
        caption = b"caf\xe9\0"
        photo = b"II*\0" + (8).to_bytes(4, "little") + b"\1\0" + struct.pack("<HHII", 0x010E, 2, len(caption), 26) + bytes(4) + caption
        lines = self.run_program("Caption", f"""
import Library.Core.Bytes.Hex;
import Library.Image.{{Exif, ExifTables}};

void main() {{
	Console.print(ExifReader.parse(Hex.decode("{photo.hex()}")).getString(ExifTag.ImageDescription) || "none");
}}
""", {"btrc.toml": manifest("Caption", "Library.Core", "Library.Image")})
        self.assertEqual(lines, ["caf\ufffd"])


class SystemText(Text):
    def test_a_name_keeps_the_bytes_that_the_system_gave(self):
        self.run_program("SystemNames", """
import Library.Core.Bytes.Hex;
import Library.System.{Directory, Env, File};

i32 main(Vector<string> args) {
	if (args.length < 2) {
		return 0;
	}
	Console.print(Hex.encode((Env.get("NAME_OF_BYTES") || "").toBytes()));
	for entry in Directory.list(args[1]) {
		string content = entry.isSymlink ? File.readLink(entry.path) : File.readText(entry.path);
		Console.print(f"{Hex.encode(entry.name.toBytes())} {Hex.encode(content.toBytes())}");
		File.remove(entry.path);
	}
	return 0;
}
""", {"btrc.toml": manifest("SystemNames", "Library.Core", "Library.System")})
        broken = b"a\xffb"
        folder = bytes(self.package) + b"/names"
        os.mkdir(folder)
        os.symlink(broken, folder + b"/link")
        names = {b"link": broken, "é".encode(): b"1"}
        if sys.platform != "darwin":  # Its file systems take UTF-8 only.
            names[broken] = b"2"
        for name, content in names.items():
            if name != b"link":
                Path(os.fsdecode(folder + b"/" + name)).write_bytes(content)
        done = subprocess.run([self.executable, os.fsdecode(folder)], check=True, capture_output=True, text=True, env=os.environ | {"NAME_OF_BYTES": os.fsdecode(broken)})
        self.assertEqual(done.stdout.splitlines(), [broken.hex(), *(f"{name.hex()} {names[name].hex()}" for name in sorted(names))])
        self.assertEqual(os.listdir(folder), [])

    def test_a_symbol_keeps_its_bytes(self):
        # A PE file with nothing but two symbols: one name in the record, one in the table of long names.
        names = [b"f\xe9", b"a_long_name_\xff"]
        header = 64 + 4 + 20
        records = names[0].ljust(8, b"\0") + struct.pack("<IhHBB", 16, 1, 0, 2, 0) + struct.pack("<IIIhHBB", 0, 4, 32, 1, 0, 2, 0)
        image = b"MZ" + bytes(58) + struct.pack("<I", 64) + b"PE\0\0" + struct.pack("<HHIIIHH", 0x8664, 0, 0, header, 2, 0, 0)
        image += records + struct.pack("<I", 4 + len(names[1]) + 1) + names[1] + b"\0"
        lines = self.run_program("SymbolNames", f"""
import Library.Core.Bytes.Hex;
import Library.System.Symbols;

void main() {{
	for symbol in BinarySymbols.parse(Hex.decode("{image.hex()}")) {{
		Console.print(f"{{symbol.address}} {{Hex.encode(symbol.name.toBytes())}}");
	}}
}}
""", {"btrc.toml": manifest("SymbolNames", "Library.Core", "Library.System")})
        self.assertEqual(lines, [f"16 {names[0].hex()}", f"32 {names[1].hex()}"])

    def test_a_script_error_shows_the_whole_character(self):
        lines = self.run_program("ScriptCharacter", """
import Library.Scripting.Engine;

void main() {
	try {
		ScriptEngine().eval("1 + é");
	} catch (IError error) {
		Console.print(error.message());
	}
}
""", {"btrc.toml": manifest("ScriptCharacter", "Library.Core", "Library.Scripting")})
        self.assertEqual(len(lines), 1)
        self.assertIn("unexpected character 'é'", lines[0])


if __name__ == "__main__":
    unittest.main()
