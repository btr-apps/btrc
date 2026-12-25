"""Known bugs. Each test is the smallest program that shows one, and says what should happen.

Every test is marked expectedFailure, so the tests pass while the bug is there and fail the day it
is fixed. The fix moves the test to test_language.py, test_build.py or a file next to them, without
the mark. The comment on each mark is what happens today.
"""

import struct
import subprocess
import sys
import unittest

from manifests import manifest
from test_build import ROOT, Workspace
from test_core_text import Text
from test_language import Case

# A function that calls itself with a bigger type each time: every instance of it needs another.
GROW = ("class Crate<T> {\n\tpublic T value;\n\n\tpublic Crate(T value) {\n\t\tself.value = value;\n\t}\n}\n\n"
        "i64 grow<U>(U a, i64 left) {\n\tif (left == 0) {\n\t\treturn 0;\n\t}\n"
        "\treturn 1 + grow<Crate<U>>(Crate<U>(a), left - 1);\n}\n\n")

class KnownBugs(Case):
    @unittest.expectedFailure  # the build never ends: it makes one instance after another
    def test_a_function_that_needs_itself_for_a_bigger_type_each_time_is_reported(self):
        workspace = Workspace(self)
        workspace.main("Console.print(grow<i64>(1, 3));", before=GROW)
        # In a process of its own, so that the test ends when the build doesn't.
        process = subprocess.run([sys.executable, "-B", "-m", "btrc", "build", str(workspace.package), "--store",
                                  str(workspace.store), "--jobs", "1"], cwd=ROOT / "engine" / "python",
                                 capture_output=True, text=True, timeout=20)
        self.assertEqual(process.returncode, 1)
        self.assertIn("error E0132: ", process.stderr)

    @unittest.expectedFailure  # E0103: expected IIterable<i32>, found Vector<T>
    def test_a_list_in_a_call_takes_the_type_of_its_items_from_an_interface(self):
        self.prints(["3"], "Console.print(sum([1, 2]));", before="""i32 sum(IIterable<i32> items) {
    i32 all = 0;
    for each in items { all += each; }
    return all;
}
""", corpus="Gallery")


class Symbols(Text):
    @unittest.expectedFailure  # U+FFFD takes the place of the original bytes in both names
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


if __name__ == "__main__":
    unittest.main()
