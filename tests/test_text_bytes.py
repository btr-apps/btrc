"""Text of bytes that aren't UTF-8: what a program reads, writes and shows of them."""

import os
import random
import subprocess
import sys
import unittest
from pathlib import Path

from test_core_text import Text
from manifests import manifest
from shared_tools import for_one_line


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
