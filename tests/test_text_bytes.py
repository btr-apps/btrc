"""Text of bytes that aren't UTF-8: what a program reads, writes and shows of them."""

import os
import subprocess
import sys
import unittest
from pathlib import Path

from test_core_text import Text
from manifests import manifest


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


if __name__ == "__main__":
    unittest.main()
