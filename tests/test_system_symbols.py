"""What `BinarySymbols` makes of a damaged file whose symbols share their bytes.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_system_symbols
"""

from __future__ import annotations

import struct
import tempfile
import unittest
from pathlib import Path

from tests.test_stdlib_system_net import _run_prog

COUNT = 1000
TEXT = b"\0" + b"a" * 20_000 + b"\0"
PROGRAM = """import Library.Core.Error;
import Library.System.{File, Symbols};

i32 main(Vector<string> args) {
	for path in args.slice(1, args.length) {
		try {
			Vector<SymbolEntry> symbols = BinarySymbols.parse(File.readBytes(path));
			i64 names = 0;
			for symbol in symbols {
				names += symbol.name.length;
			}
			Console.print(f"{symbols.length} symbols, {names} bytes of names");
		} catch (FormatError e) {
			Console.print(e.message());
		}
	}
	return 0;
}
"""


def elf(names: list[int], text: bytes, tables: int = 1) -> bytes:
    """An ELF file with one symbol table that `tables` sections name. Each symbol has the offset of its name."""
    symbols = b"".join(struct.pack("<IBBHQQ", name, 1 << 4, 0, 1, 0, 0) for name in names)
    at = 64 + 64 * (tables + 1)
    header = b"\x7fELF\x02\x01\x01".ljust(16, b"\0") + struct.pack("<HHIQQQIHHHHHH", 2, 62, 1, 0, 0, 64, 0, 64, 0, 0, 64, tables + 1, 0)
    return (header + struct.pack("<IIQQQQIIQQ", 0, 3, 0, 0, at + len(symbols), len(text), 0, 0, 1, 0)
            + struct.pack("<IIQQQQIIQQ", 0, 2, 0, 0, at, len(symbols), 0, 0, 8, 24) * tables + symbols + text)


def mach_o(names: list[int], text: bytes, tables: int = 1) -> bytes:
    symbols = b"".join(struct.pack("<IBBHQ", name, 0x0F, 1, 0, 0) for name in names)
    at = 32 + 24 * tables
    return (struct.pack("<8I", 0xFEEDFACF, 0x0100000C, 0, 2, tables, 24 * tables, 0, 0)
            + struct.pack("<6I", 2, 24, at, len(names), at + len(symbols), len(text)) * tables + symbols + text)


def pe(coff: tuple[int, int] = (0, 0), exports: int = 0) -> bytes:
    """The start of a PE file, 1,024 bytes, with one section that is the file itself."""
    image = bytearray(0x400)
    image[:2], image[0x80:0x84] = b"MZ", b"PE\0\0"
    struct.pack_into("<I", image, 0x3C, 0x80)
    struct.pack_into("<HHIIIHH", image, 0x84, 0x8664, 1, 0, *coff, 240, 0)
    struct.pack_into("<H", image, 0x98, 0x20B)
    struct.pack_into("<II", image, 0x98 + 112, exports, 40)
    return bytes(image)


def coff_symbols(names: list[int], text: bytes) -> bytes:
    symbols = b"".join(struct.pack("<IIIhHBB", 0, 4 + name, 0, 1, 0, 2, 0) for name in names)
    return pe((0x400, len(names))) + symbols + struct.pack("<I", 4 + len(text)) + text


def pe_exports(names: list[int], text: bytes) -> bytes:
    image, at = bytearray(pe(exports=0x400)), 0x400 + 40
    strings = at + 6 * len(names)
    size = strings + len(text)
    struct.pack_into("<4I", image, 0x98 + 240 + 8, size, 0, size, 0)
    return (bytes(image) + struct.pack("<20x5I", 0, len(names), 0, at, at + 4 * len(names))
            + b"".join(struct.pack("<I", strings + name) for name in names) + bytes(2 * len(names)) + text)


class TestSymbolsOfDamagedFiles(unittest.TestCase):
    def read(self, *files: bytes) -> list[str]:
        with tempfile.TemporaryDirectory(prefix="btrc-symbols-") as folder:
            paths = [Path(folder) / str(number) for number in range(len(files))]
            for path, data in zip(paths, files, strict=True):
                path.write_bytes(data)
            return _run_prog(PROGRAM, args=list(map(str, paths)))

    def test_symbols_may_share_a_name(self):
        # The second name is the end of the first, as linkers write them.
        for make in (elf, mach_o, coff_symbols, pe_exports):
            with self.subTest(make.__name__):
                self.assertEqual(self.read(make([1, 5, 1], b"\0get_value\0")), ["3 symbols, 23 bytes of names"])

    def test_symbols_never_take_much_more_memory_than_the_file(self):
        names = [1] * COUNT
        files = [elf(names, TEXT), mach_o(names, TEXT), coff_symbols(names, TEXT), pe_exports(names, TEXT),
                 elf(names, b"\0a\0", tables=COUNT), mach_o(names, b"\0a\0", tables=COUNT)]
        self.assertLess(max(map(len, files)), 100_000)
        self.assertEqual(self.read(*files), ["the symbols of this file overlap"] * len(files))


if __name__ == "__main__":
    unittest.main()
