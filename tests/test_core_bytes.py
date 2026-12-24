"""Words in ranges of bytes, and copies of ranges, against the same work one byte or one value at a time.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_core_bytes
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from btrc.build import build  # noqa: E402

KINDS = (("U16", "u16", 2), ("I16", "i16", 2), ("U32", "u32", 4), ("I32", "i32", 4), ("U64", "u64", 8),
         ("I64", "i64", 8))


class Ranges(unittest.TestCase):
    def built(self, folder: str, code: str, compiler: str = ""):
        """Builds a program, with another C compiler command when one is given."""
        package = Path(folder) / "Bytes"
        package.mkdir()
        (package / "package.btrd").write_text("package Bytes;\ndependency Library.Core;\n")
        (package / "Main.btrc").write_text(code)
        environment = {}
        if compiler:
            script = Path(folder) / "compiler"
            script.write_text(f'#!/bin/sh\nexec cc {compiler} "$@"\n')
            script.chmod(0o755)
            environment["BTRC_CC"] = str(script)
        with mock.patch.dict(os.environ, environment):
            return build(package, Path(folder) / "store", jobs=2)

    def prints(self, expected: list[str], code: str) -> None:
        """Compares what a program prints. It stops at an address that isn't aligned where C wants one that is."""
        with tempfile.TemporaryDirectory() as folder:
            result = self.built(folder, code, "-fsanitize=undefined -fno-sanitize-recover=undefined")
            self.assertEqual(result.diagnostics, [])
            done = subprocess.run([result.executable], capture_output=True, text=True, timeout=60)
        self.assertEqual((done.stdout.splitlines(), done.stderr, done.returncode), (expected, "", 0))

    def test_a_big_endian_processor_is_refused(self):
        # A word is read as the bytes that are there, so on such a processor each one would be the wrong way round.
        big = "-U__BYTE_ORDER__ -D__BYTE_ORDER__=__ORDER_BIG_ENDIAN__ -Wno-builtin-macro-redefined"
        code = """
import Library.Core.Bytes.CodecOps;
void main() { Console.print(CodecOps.readU32LE(MemoryRange.allocate<u8>(4), 0)); }
"""
        with tempfile.TemporaryDirectory() as folder:
            self.assertIn("btrc needs a little-endian processor", "\n".join(self.built(folder, code, big).diagnostics))

    def test_words_at_any_address(self):
        # Each word is read and written at every offset of a range that itself starts at an odd address, and compared with
        # its bytes. Around both ends nothing is read or written.
        checks = []
        for name, kind, size in KINDS:
            for order in ("LE", "BE"):
                shift = "index * 8" if order == "LE" else f"({size} - 1 - index) * 8"
                checks.append(f"""
void check{name}{order}(MemoryRange<u8> bytes) {{
	for (i64 offset = -9; offset <= bytes.length + 9; offset += 1) {{
		bool isInside = offset >= 0 && offset + {size} <= bytes.length;
		fill(bytes);
		{kind}? tried = CodecOps.tryRead{name}{order}(bytes, offset);
		count((tried != null) == isInside && refuses(() => {{ CodecOps.read{name}{order}(bytes, offset); }}) != isInside);
		count(refuses(() => {{ CodecOps.write{name}{order}(bytes, offset, 0); }}) != isInside);
		fill(bytes);
		if (!isInside) {{
			count(!CodecOps.tryWrite{name}{order}(bytes, offset, 1));
			count(isFilled(bytes, bytes.length, 0));
			continue;
		}}
		u64 expected = 0;
		for (i64 index = 0; index < {size}; index += 1) {{ expected |= u64(bytes[offset + index]) << u64({shift}); }}
		count(tried == {kind}(expected) && CodecOps.read{name}{order}(bytes, offset) == {kind}(expected));
		{kind} other = {kind}(expected * 0x9E3779B97F4A7C15 + 77);
		CodecOps.write{name}{order}(bytes, offset, other);
		for (i64 index = 0; index < {size}; index += 1) {{
			count(bytes[offset + index] == u8(u64(other) >> u64({shift}) & 0xFF));
		}}
		count(isFilled(bytes, offset, {size}));
		fill(bytes);
		count(CodecOps.tryWrite{name}{order}(bytes, offset, other) && CodecOps.read{name}{order}(bytes, offset) == other);
		count(isFilled(bytes, offset, {size}));
	}}
}}""")
        calls = "".join(f"\tcheck{name}{order}(bytes);\n" for name, _, _ in KINDS for order in ("LE", "BE"))
        self.prints(["wrong 0 of 4256", "refused true true"], "import Library.Core.Bytes.CodecOps;\n" + """
class Checks {
	public static i64 all = 0;
	public static i64 wrong = 0;
}
void count(bool isRight) {
	Checks.all += 1;
	Checks.wrong += isRight ? 0 : 1;
}
u8 byteAt(i64 index) { return u8((index * 151 + 131) & 0xFF); }
void fill(MemoryRange<u8> bytes) {
	for (i64 index = 0; index < bytes.length; index += 1) { bytes[index] = byteAt(index); }
}
/// Whether all bytes but `size` from `offset` on are as `fill` left them.
bool isFilled(MemoryRange<u8> bytes, i64 offset, i64 size) {
	for (i64 index = 0; index < bytes.length; index += 1) {
		if ((index < offset || index >= offset + size) && bytes[index] != byteAt(index)) { return false; }
	}
	return true;
}
bool refuses(Function<void()> call) {
	try {
		call();
		return false;
	} catch (FormatError error) {
		return true;
	}
}
""" + "".join(checks) + """
void main() {
	MemoryRange<u8> bytes = MemoryRange.allocate<u8>(40).subrange(3, 29);
""" + calls + """	Console.print(f"wrong {Checks.wrong} of {Checks.all}");
	i64 last = 9223372036854775807;
	Console.print(f"refused {refuses(() => { CodecOps.readU64LE(bytes, last); })} {CodecOps.tryReadU64BE(bytes, last - 3) == null}");
}
""")

    def test_words_of_three_bytes(self):
        self.prints(["wrong 0"], """import Library.Core.Bytes.CodecOps;
void main() {
	MemoryRange<u8> bytes = MemoryRange.allocate<u8>(16).subrange(1, 13);
	i64 wrong = 0;
	for (i64 offset = -2; offset <= 14; offset += 1) {
		for (i64 index = 0; index < 13; index += 1) { bytes[index] = u8(index * 37 + 200 & 0xFF); }
		bool isInside = offset >= 0 && offset <= 10;
		try {
			u32 low = CodecOps.readU24LE(bytes, offset);
			u32 high = CodecOps.readU24BE(bytes, offset);
			u32 a = u32(bytes[offset]);
			u32 b = u32(bytes[offset + 1]);
			u32 c = u32(bytes[offset + 2]);
			if (!isInside || low != (a | b << 8 | c << 16) || high != (a << 16 | b << 8 | c)) { wrong += 1; }
			if (CodecOps.tryReadU24BE(bytes, offset) != high) { wrong += 1; }
			CodecOps.writeU24LE(bytes, offset, high | 0xFF000000);
			if (CodecOps.readU24LE(bytes, offset) != high || CodecOps.readU24BE(bytes, offset) != low) { wrong += 1; }
			CodecOps.writeU24BE(bytes, offset, high);
			if (CodecOps.readU24BE(bytes, offset) != high) { wrong += 1; }
			if (offset + 3 < 13 && bytes[offset + 3] != u8((offset + 3) * 37 + 200 & 0xFF)) { wrong += 1; }
		} catch (FormatError error) {
			if (isInside || CodecOps.tryReadU24BE(bytes, offset) != null) { wrong += 1; }
		}
	}
	Console.print(f"wrong {wrong}");
}
""")

    def test_copies_within_a_range_and_between_two(self):
        # All lengths and offsets of a short range, so that the regions overlap in every way, for values without
        # references, for structs, and for text, where each copy has to keep and let go of the right values.
        self.prints(["wrong 0 of 8788", "false false false true"], """
struct Wide {
	public i64 first;
	public u8 second;
	public Wide(i64 first) {
		self.first = first;
		self.second = u8(first);
	}
	public bool operator ==(Wide other) { return self.first == other.first && self.second == other.second; }
}
class Checks {
	public static i64 all = 0;
	public static i64 wrong = 0;
}
void check<T : IEquatable>(Function<T(i64)> valueAt) {
	i64 size = 12;
	for (i64 to = 0; to <= size; to += 1) {
		for (i64 from = 0; from <= size; from += 1) {
			for (i64 count = 0; count <= size; count += 1) {
				Vector<T> values = Vector<T>();
				Vector<T> others = Vector<T>();
				for (i64 index = 0; index < size; index += 1) {
					values.push(valueAt(index));
					others.push(valueAt(index + 100));
				}
				MemoryRange<T> range = values.memoryRange();
				bool isInside = to + count <= size && from + count <= size;
				bool isRight = range.tryCopyRange(to, range, from, count) == isInside;
				for (i64 index = 0; index < size; index += 1) {
					bool isCopied = isInside && index >= to && index < to + count;
					isRight = isRight && values[index] == valueAt(isCopied ? index - to + from : index);
				}
				isRight = isRight && others.memoryRange().tryCopyRange(to, range, 0, count) == (to + count <= size);
				Checks.all += 1;
				Checks.wrong += isRight ? 0 : 1;
			}
		}
	}
}
void main() {
	check<u8>((index) => u8(index));
	check<Wide>((index) => Wide(index));
	check<string>((index) => f"text {index}");
	check<f64>((index) => f64(index) / 3.0);
	i64 last = 9223372036854775807;
	MemoryRange<u8> range = MemoryRange.allocate<u8>(8);
	Console.print(f"wrong {Checks.wrong} of {Checks.all}");
	Console.print(f"{range.tryCopyRange(-1, range, 0, 1)} {range.tryCopyRange(1, range, 0, last)} {range.tryCopyRange(0, range, last, 1)} {range.tryCopyRange(8, range, 8, 0)}");
}
""")
