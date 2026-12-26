"""Words in ranges of bytes, and copies of ranges, against the same work one byte or one value at a time.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_core_bytes
"""

import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402
from real_headers import c_compiler, zig  # noqa: E402

KINDS = (("U16", "u16", 2), ("I16", "i16", 2), ("U32", "u32", 4), ("I32", "i32", 4), ("U64", "u64", 8),
         ("I64", "i64", 8))

# Writes through views of the same bytes as other types, at each address, in every way that a program can write a part of an element.
VIEWS = """
import Library.Core.Bytes.Bytes;
struct Inner { u16 low; u16 high; }
struct Sample {
	u32 count;
	Inner inner;
	f64 level;
	u32[2] words;

	@mut public void bump(u32 by) {
		self.count += by;
		self.words[0] = self.count ^ by;
	}
}
/// Writes numbers of two types to the same places in turn, and adds up the bits that are there then.
i64 inTurn(MemoryRange<i32x2> whole, MemoryRange<f32x2> broken) {
	i64 sum = 0;
	for (i64 i = 0; i < whole.length; i += 1) {
		whole[i].x = 5;
		broken[i].x = f32(1.5);
		whole[i].x += 1;
		sum += whole[i].x;
	}
	return sum;
}
void main() {
	Function<i64(MemoryRange<i32x2>, MemoryRange<f32x2>)> turns = inTurn;
	for (i64 start = 0; start < 17; start += 1) {
		MemoryRange<u8> bytes = MemoryRange.allocate<u8>(140).sliceFrom(start);
		MemoryRange<Sample> samples = bytes.viewAs<Sample>();
		samples[1].count = 7;
		samples[1].inner.high = 9;
		samples[1].level = 0.5;
		samples[1].level *= 3;
		samples[1].bump(2);
		samples[1].words[1] = 11;
		samples[2] = samples[1];
		samples[2].bump(1);
		MemoryRange<u32x4> blocks = bytes.sliceFrom(72).viewAs<u32x4>();
		blocks[0] = u32x4(1, 2, 3, 4);
		blocks[1] = blocks[0] + u32x4(samples[1].count);
		blocks[1].y = 40;
		blocks[1].z ^= 1;
		bytes.sliceFrom(104).viewAs<u16>()[1] = 513;
		string line = "";
		for (i64 at = 24; at < 108; at += 4) { line += f"{Bytes.readU32LE(bytes, at)} "; }
		MemoryRange<u8> shared = bytes.sliceFrom(32);
		Console.print(f"{line}{turns(shared.sliceTo(24).viewAs<i32x2>(), shared.sliceTo(24).viewAs<f32x2>())}");
	}
}
"""
LOOPS = """
struct Sample {
	f64 level;
	u16 count;

	@mut public void bump(u16 by) { self.count += by; }
}
void halves(MemoryRange<f32> range) {
	for (i64 i = 0; i < range.length; i += 1) { range[i] = f32(i); }
	for (i64 i = 0; i < range.length; i += 1) { range[i] = range[i] * 2 + 1; }
}
void doubles(MemoryRange<f64> range, MemoryRange<f64> from) {
	for (i64 i = 0; i < range.length; i += 1) { from[i] = f64(i); }
	for (i64 i = 0; i < range.length; i += 1) { range[i] = from[i] * 2 + 1; }
}
void samples(MemoryRange<Sample> range) {
	for (i64 i = 0; i < range.length; i += 1) {
		range[i].level = f64(i);
		range[i].count = u16(i);
	}
	for (i64 i = 0; i < range.length; i += 1) {
		range[i].level *= 2;
		range[i].bump(3);
	}
}
void lanes(MemoryRange<f32x4> range, MemoryRange<i32x4> marks) {
	for (i64 i = 0; i < range.length; i += 1) {
		range[i] = f32x4(f32(i));
		marks[i] = i32x4(i32(i));
	}
	for (i64 i = 0; i < range.length; i += 1) {
		range[i] = range[i] * f32x4(2.0) + f32x4(1.0);
		range[i].y += 1;
		marks[i].z -= 1;
	}
}
void main() {
	i64 count = 1000;
	i64 wrong = 0;
	i64 all = 0;
	for (i64 start = 0; start < 17; start += 1) {
		MemoryRange<u8> bytes = MemoryRange.allocate<u8>(count * 32 + 32);
		MemoryRange<u8> first = bytes.subrange(start, count * 16);
		MemoryRange<u8> second = bytes.subrange(start + count * 16 + 3, count * 16);
		MemoryRange<f32> small = first.sliceTo(count * 4).viewAs<f32>();
		halves(small);
		for (i64 i = 0; i < count; i += 1) { wrong += small[i] == f32(i) * 2 + 1 ? 0 : 1; all += 1; }
		MemoryRange<f64> large = second.sliceTo(count * 8).viewAs<f64>();
		doubles(large, first.sliceTo(count * 8).viewAs<f64>());
		for (i64 i = 0; i < count; i += 1) { wrong += large[i] == f64(i) * 2 + 1 ? 0 : 1; all += 1; }
		MemoryRange<Sample> both = first.viewAs<Sample>();
		samples(both);
		for (i64 i = 0; i < count; i += 1) { wrong += both[i].level == f64(i) * 2 && both[i].count == u16(i + 3) ? 0 : 1; all += 1; }
		MemoryRange<f32x4> blocks = first.viewAs<f32x4>();
		MemoryRange<i32x4> marks = second.viewAs<i32x4>();
		lanes(blocks, marks);
		for (i64 i = 0; i < count; i += 1) { wrong += blocks[i].x == f32(i) * 2 + 1 && blocks[i].y == f32(i) * 2 + 2 ? 0 : 1; all += 1; }
		for (i64 i = 0; i < count; i += 1) { wrong += marks[i].w == i32(i) && marks[i].z == i32(i) - 1 ? 0 : 1; all += 1; }
	}
	Console.print(f"wrong {wrong} of {all}");
}
"""

# Two views of the same memory, and writes through both in every order that a C compiler might change: with values of another type it may
# take them for different places. Each case gives how many values aren't those of the last write. The program has them for structs and for
# vectors, since clang knows no types of a struct's parts, which are in a union, and gcc does.
ORDERS = """
i64 inOneRowOf(MemoryRange<u8> one, MemoryRange<u8> other, i64 turn) {
	MemoryRange<Whole> a = one.viewAs<Whole>();
	MemoryRange<Real> b = other.viewAs<Real>();
	if (a.length < 2 || a.length != b.length) { return -1; }
	for (i64 i = 0; i < a.length; i += 1) { a[i].x = 1; b[i].x = 2.0; }
	i64 wrong = 0;
	for (i64 i = 0; i < a.length; i += 1) { wrong += a[i].x == bits(2.0) ? 0 : 1; }
	return wrong;
}
i64 afterTheLoopOf(MemoryRange<u8> one, MemoryRange<u8> other, i64 turn) {
	MemoryRange<Whole> a = one.viewAs<Whole>();
	MemoryRange<Real> b = other.viewAs<Real>();
	if (a.length < 2 || a.length != b.length) { return -1; }
	for (i64 i = 0; i < 1000; i += 1) { a[0].x = u32(i); }
	b[0].x = 2.0;
	return a[0].x == bits(2.0) ? 0 : 1;
}
i64 onePlaceInTheLoopOf(MemoryRange<u8> one, MemoryRange<u8> other, i64 turn) {
	MemoryRange<Whole> a = one.viewAs<Whole>();
	MemoryRange<Real> b = other.viewAs<Real>();
	if (a.length < 2 || a.length != b.length) { return -1; }
	for (i64 i = 0; i < 1000; i += 1) { a[0].x = u32(i); b[0].x = f32(i); }
	return a[0].x == bits(999.0) ? 0 : 1;
}
i64 oneIfOddOf(MemoryRange<u8> one, MemoryRange<u8> other, i64 turn) {
	MemoryRange<Whole> a = one.viewAs<Whole>();
	MemoryRange<Real> b = other.viewAs<Real>();
	if (a.length < 2 || a.length != b.length) { return -1; }
	for (i64 i = 0; i < a.length; i += 1) {
		b[i].x = 2.0;
		if (((i ^ turn) & 1) != 0) { a[i].x = 7; }
	}
	i64 wrong = 0;
	for (i64 i = 0; i < a.length; i += 1) { wrong += a[i].x == (((i ^ turn) & 1) != 0 ? u32(7) : bits(2.0)) ? 0 : 1; }
	return wrong;
}
i64 oneOfTwoOf(MemoryRange<u8> one, MemoryRange<u8> other, i64 turn) {
	MemoryRange<Whole> a = one.viewAs<Whole>();
	MemoryRange<Real> b = other.viewAs<Real>();
	if (a.length < 2 || a.length != b.length) { return -1; }
	a[0].x = 3;
	if ((turn & 1) != 0) { b[0].x = 2.0; } else { b[0].x = 4.0; }
	a[0].y = 1;
	return a[0].x == bits((turn & 1) != 0 ? 2.0 : 4.0) ? 0 : 1;
}
i64 someInTheLoopOf(MemoryRange<u8> one, MemoryRange<u8> other, i64 turn) {
	MemoryRange<Whole> a = one.viewAs<Whole>();
	MemoryRange<Real> b = other.viewAs<Real>();
	if (a.length < 2 || a.length != b.length) { return -1; }
	for (i64 i = 0; i < 1000; i += 1) {
		if (turn != 0) { a[0].x = u32(i); }
		b[0].x = f32(i);
		if (i == turn) { a[0].x = 9; }
	}
	return a[0].x == bits(999.0) ? 0 : 1;
}
i64 wholeBetweenPartsOf(MemoryRange<u8> one, MemoryRange<u8> other, i64 turn) {
	MemoryRange<Whole> a = one.viewAs<Whole>();
	MemoryRange<Real> b = other.viewAs<Real>();
	if (a.length < 2 || a.length != b.length) { return -1; }
	for (i64 i = 0; i < a.length; i += 1) { a[i].y = 5; b[i] = Real(1.0, 2.0); a[i].x = 6; }
	i64 wrong = 0;
	for (i64 i = 0; i < b.length; i += 1) { Real read = b[i]; wrong += bits(read.x) == 6 && read.y == 2.0 ? 0 : 1; }
	return wrong;
}
i64 wholeAfterPartOf(MemoryRange<u8> one, MemoryRange<u8> other, i64 turn) {
	MemoryRange<Whole> a = one.viewAs<Whole>();
	MemoryRange<Real> b = other.viewAs<Real>();
	if (a.length < 2 || a.length != b.length) { return -1; }
	i64 wrong = 0;
	for (i64 i = 0; i < a.length; i += 1) {
		a[i] = Whole(1, 2);
		b[i].y = 3.0;
		Whole read = a[i];
		wrong += read.x == 1 && read.y == bits(3.0) ? 0 : 1;
	}
	return wrong;
}
i64 twoLoopsOf(MemoryRange<u8> one, MemoryRange<u8> other, i64 turn) {
	MemoryRange<Whole> a = one.viewAs<Whole>();
	MemoryRange<Real> b = other.viewAs<Real>();
	if (a.length < 2 || a.length != b.length) { return -1; }
	for (i64 i = 0; i < a.length; i += 1) { a[i].x = 1; }
	for (i64 i = 0; i < b.length; i += 1) { b[i].x = 2.0; }
	i64 wrong = 0;
	for (i64 i = 0; i < a.length; i += 1) { wrong += a[i].x == bits(2.0) ? 0 : 1; }
	return wrong;
}
i64 threeSizesOf(MemoryRange<u8> one, MemoryRange<u8> other, i64 turn) {
	MemoryRange<Whole> a = one.viewAs<Whole>();
	MemoryRange<Real> b = other.viewAs<Real>();
	if (a.length < 2 || a.length != b.length) { return -1; }
	MemoryRange<Wide> wide = other.viewAs<Wide>();
	MemoryRange<Parts> parts = other.viewAs<Parts>();
	for (i64 i = 0; i < a.length && i < wide.length && i < parts.length; i += 1) { wide[i].x = 1.0; parts[i].z = 9; a[i].x = 4; }
	i64 wrong = 0;
	for (i64 i = 0; i < a.length && i < parts.length; i += 1) { wrong += parts[i].z == 9 && a[i].x == 4 ? 0 : 1; }
	return wrong;
}
i64 neighbourOf(MemoryRange<u8> one, MemoryRange<u8> other, i64 turn) {
	MemoryRange<Whole> a = one.viewAs<Whole>();
	MemoryRange<Real> b = other.viewAs<Real>();
	if (a.length < 2 || a.length != b.length) { return -1; }
	for (i64 i = 0; i + 1 < a.length; i += 1) { a[i].x = 1; b[i + 1].x = 2.0; }
	i64 wrong = 0;
	for (i64 i = 0; i + 1 < a.length; i += 1) { wrong += a[i].x == 1 ? 0 : 1; }
	return wrong;
}
i64 neighbourFirstOf(MemoryRange<u8> one, MemoryRange<u8> other, i64 turn) {
	MemoryRange<Whole> a = one.viewAs<Whole>();
	MemoryRange<Real> b = other.viewAs<Real>();
	if (a.length < 2 || a.length != b.length) { return -1; }
	for (i64 i = 0; i + 1 < a.length; i += 1) { b[i + 1].x = 2.0; a[i].x = u32(i); }
	i64 wrong = 0;
	for (i64 i = 0; i + 1 < a.length; i += 1) { wrong += a[i].x == u32(i) ? 0 : 1; }
	return wrong;
}
i64 readThenWrittenOf(MemoryRange<u8> one, MemoryRange<u8> other, i64 turn) {
	MemoryRange<Whole> a = one.viewAs<Whole>();
	MemoryRange<Real> b = other.viewAs<Real>();
	if (a.length < 2 || a.length != b.length) { return -1; }
	a[0].x = 1;
	u32 sum = 0;
	for (i64 i = 0; i < 1000; i += 1) { sum += a[0].x; b[0].x = 2.0; a[0].x = 1; }
	return a[0].x == 1 && sum == 1000 ? 0 : 1;
}
i64 copiedThenWrittenOf(MemoryRange<u8> one, MemoryRange<u8> other, i64 turn) {
	MemoryRange<Whole> a = one.viewAs<Whole>();
	MemoryRange<Real> b = other.viewAs<Real>();
	if (a.length < 2 || a.length != b.length) { return -1; }
	for (i64 i = 0; i < a.length; i += 1) { a[i].y = 8; }
	for (i64 i = 0; i < a.length; i += 1) { a[i].x = a[i].y; b[i].y = 2.0; }
	i64 wrong = 0;
	for (i64 i = 0; i < a.length; i += 1) { wrong += a[i].x == 8 ? 0 : 1; }
	return wrong;
}
i64 sameAgainOf(MemoryRange<u8> one, MemoryRange<u8> other, i64 turn) {
	MemoryRange<Whole> a = one.viewAs<Whole>();
	MemoryRange<Real> b = other.viewAs<Real>();
	if (a.length < 2 || a.length != b.length) { return -1; }
	a[0].x = 1;
	b[0].x = 2.0;
	a[0].x = 1;
	if ((turn & 1) != 0) { a[1].x = 1; }
	return bits(b[0].x) == 1 ? 0 : 1;
}
i64 sameInTheLoopOf(MemoryRange<u8> one, MemoryRange<u8> other, i64 turn) {
	MemoryRange<Whole> a = one.viewAs<Whole>();
	MemoryRange<Real> b = other.viewAs<Real>();
	if (a.length < 2 || a.length != b.length) { return -1; }
	a[0].x = 11;
	for (i64 i = 0; i < 1000; i += 1) { b[0].x = f32(i); a[0].x = 11; }
	return bits(b[0].x) == 11 ? 0 : 1;
}
"""
ORDERS_MAIN = """
struct Whole { u32 x; u32 y; }
struct Real { f32 x; f32 y; }
struct Wide { f64 x; }
struct Parts { u16 x; u16 y; u16 z; u16 w; }

u32 bits(f32 value) { return Math.f32ToBits(value); }

void main() {
	Vector<Function<i64(MemoryRange<u8>, MemoryRange<u8>, i64)>> cases = [CASES];
	i64 ran = 0;
	for (i64 start = 0; start < 9; start += 1) {
		MemoryRange<u8> bytes = MemoryRange.allocate<u8>(8 * 1003 + 16).subrange(start, 8 * 1003);
		for (i64 at = 0; at < cases.length; at += 1) {
			i64 wrong = cases[at](bytes, bytes, start);
			if (wrong != 0) { Console.print(f"case {at} at {start}: {wrong} wrong"); }
			ran += 1;
		}
	}
	Console.print(f"ran {ran}");
}
"""


def orders() -> str:
    """The program with every case for structs and for vectors."""
    kinds = {"Whole": "u32x2", "Real": "f32x2", "Parts": "u16x4"}
    vectors = re.sub(r"\b(Whole|Real|Parts)\b", lambda found: kinds[found[0]], ORDERS)
    names = [f"{case}Of{kind}" for kind in ("Structs", "Vectors") for case in re.findall(r"i64 (\w+)Of\(", ORDERS)]
    return ORDERS.replace("Of(", "OfStructs(") + vectors.replace("Of(", "OfVectors(") + ORDERS_MAIN.replace("CASES", ", ".join(names))


class Ranges(unittest.TestCase):
    def built(self, folder: str, code: str, compiler: str = "", command: str = "cc"):
        """Builds a program, with more options for the C compiler or with another one when they are given."""
        package = Path(folder) / "Bytes"
        package.mkdir()
        (package / "btrc.toml").write_text(manifest("Bytes", "Library.Core"))
        (package / "Main.btrc").write_text(code)
        environment = {}
        if compiler:
            script = Path(folder) / "compiler"
            script.write_text(f'#!/bin/sh\nexec {command} "$@" {compiler}\n')
            script.chmod(0o755)
            environment["BTRC_CC"] = str(script)
        with mock.patch.dict(os.environ, environment):
            return build(package, Path(folder) / "store", jobs=2)

    def prints(self, expected: list[str], code: str, more: str = "") -> None:
        """Compares what a program prints. It stops at an address that isn't aligned where C wants one that is."""
        with tempfile.TemporaryDirectory() as folder:
            result = self.built(folder, code, f"-fsanitize=undefined -fno-sanitize-recover=undefined {more}")
            self.assertEqual(result.diagnostics, [])
            done = subprocess.run([result.executable], capture_output=True, text=True, timeout=60)
        self.assertEqual((done.stdout.splitlines(), done.stderr, done.returncode), (expected, "", 0))

    def test_a_big_endian_processor_is_refused(self):
        # A word is read as the bytes that are there, so on such a processor each one would be the wrong way round.
        big = "-U__BYTE_ORDER__ -D__BYTE_ORDER__=__ORDER_BIG_ENDIAN__ -Wno-builtin-macro-redefined"
        code = """
import Library.Core.Bytes.Bytes;
void main() { Console.print(Bytes.readU32LE(MemoryRange.allocate<u8>(4), 0)); }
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
		{kind}? tried = Bytes.tryRead{name}{order}(bytes, offset);
		count((tried != null) == isInside && refuses(() => {{ Bytes.read{name}{order}(bytes, offset); }}) != isInside);
		count(refuses(() => {{ Bytes.write{name}{order}(bytes, offset, 0); }}) != isInside);
		fill(bytes);
		if (!isInside) {{
			count(!Bytes.tryWrite{name}{order}(bytes, offset, 1));
			count(isFilled(bytes, bytes.length, 0));
			continue;
		}}
		u64 expected = 0;
		for (i64 index = 0; index < {size}; index += 1) {{ expected |= u64(bytes[offset + index]) << u64({shift}); }}
		count(tried == {kind}(expected) && Bytes.read{name}{order}(bytes, offset) == {kind}(expected));
		{kind} other = {kind}(expected * 0x9E3779B97F4A7C15 + 77);
		Bytes.write{name}{order}(bytes, offset, other);
		for (i64 index = 0; index < {size}; index += 1) {{
			count(bytes[offset + index] == u8(u64(other) >> u64({shift}) & 0xFF));
		}}
		count(isFilled(bytes, offset, {size}));
		fill(bytes);
		count(Bytes.tryWrite{name}{order}(bytes, offset, other) && Bytes.read{name}{order}(bytes, offset) == other);
		count(isFilled(bytes, offset, {size}));
	}}
}}""")
        calls = "".join(f"\tcheck{name}{order}(bytes);\n" for name, _, _ in KINDS for order in ("LE", "BE"))
        self.prints(["wrong 0 of 4256", "refused true true"], "import Library.Core.Bytes.Bytes;\n" + """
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
	Console.print(f"refused {refuses(() => { Bytes.readU64LE(bytes, last); })} {Bytes.tryReadU64BE(bytes, last - 3) == null}");
}
""")

    def test_the_btrc_tests_have_no_undefined_behaviour(self):
        """tests/packages/Bytes with a C compiler whose programs stop there, such as at an address that isn't aligned where C wants one that is."""
        with tempfile.TemporaryDirectory() as folder:
            package = Path(folder) / "Bytes"
            shutil.copytree(ROOT / "tests/packages/Bytes", package, ignore=shutil.ignore_patterns("build"))
            script = Path(folder) / "compiler"
            script.write_text('#!/bin/sh\nexec cc "$@" -fsanitize=undefined -fno-sanitize-recover=undefined\n')
            script.chmod(0o755)
            done = subprocess.run([sys.executable, "-B", "-S", "-m", "btrc.cli", "test", str(package), "--store", f"{folder}/store"], cwd=ROOT,
                                  capture_output=True, text=True, env=os.environ | {"BTRC_CC": str(script), "PYTHONPATH": str(ROOT / "engine/python")})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_a_view_of_other_memory_can_be_written_at_any_address(self):
        half = [9, 9 << 16, 0, struct.unpack("2I", struct.pack("d", 1.5))[1]]
        line = [*half, 9 ^ 2, 11, 10, *half[1:], 10 ^ 1, 11, 1, 2, 3, 4, 10, 40, 12 ^ 1, 13, 513 << 16]
        bits = struct.unpack("I", struct.pack("f", 1.5))[0] + 1
        expected = [" ".join(map(str, [*line, 3 * bits]))] * 17
        self.prints(expected, VIEWS)
        for options in ("-O3", "-O1 -fsanitize=type"):  # The second finds a value that is read as one of another type.
            with tempfile.TemporaryDirectory() as folder:
                tried = subprocess.run(["cc", *options.split(), "-x", "c", "-", "-o", f"{folder}/empty"], check=False,
                                       input=b"int main(void) { return 0; }", capture_output=True)
                if tried.returncode:
                    print("\nskipped: this C compiler doesn't have -fsanitize=type")
                    continue
                result = self.built(folder, VIEWS, options)
                self.assertEqual(result.diagnostics, [])
                done = subprocess.run([result.executable], capture_output=True, text=True, timeout=60)
                self.assertEqual((done.stdout.splitlines(), done.returncode), (expected, 0), options)
                self.assertNotIn("Bytes__Main__", done.stderr, options)

    def test_long_loops_over_a_view_at_any_address(self):
        # Long enough for a C compiler to handle many elements at once, which it does with instructions that want aligned memory if it may.
        self.prints(["wrong 0 of 85000"], LOOPS, "-O3")
        with tempfile.TemporaryDirectory() as folder:
            result = self.built(folder, LOOPS, "-O3")
            self.assertEqual(result.diagnostics, [])
            done = subprocess.run([result.executable], capture_output=True, text=True, timeout=60)
            self.assertEqual((done.stdout, done.returncode), ("wrong 0 of 85000\n", 0))

    def test_writes_of_two_types_keep_their_order(self):
        kinds = [("cc", options) for options in ("-O1", "-O2", "-O3", "-O3 -march=native", "-O3 -fsanitize=undefined -fno-sanitize-recover=undefined")]
        cache = tempfile.TemporaryDirectory()
        self.addCleanup(cache.cleanup)
        # The programs for Windows, Android and the web are made by zig's clang. Nix has its clang add an option that the binder can't read.
        if sys.platform == "linux":
            others = [f"env ZIG_GLOBAL_CACHE_DIR={cache.name} {found[0]} cc" for found in [zig()] if found]
            others += [f"env NIX_HARDENING_ENABLE= {found}" for found in [c_compiler("clang")] if found]
            kinds += [(each, options) for each in others for options in ("-O2", "-O3")]
        for command, options in kinds:
            with self.subTest(command=command, options=options), tempfile.TemporaryDirectory() as folder:
                result = self.built(folder, orders(), options, command)
                self.assertEqual(result.diagnostics, [])
                done = subprocess.run([result.executable], capture_output=True, text=True, timeout=60)
                self.assertEqual((done.stdout, done.stderr, done.returncode), ("ran 288\n", "", 0))

    def test_words_of_three_bytes(self):
        self.prints(["wrong 0"], """import Library.Core.Bytes.Bytes;
void main() {
	MemoryRange<u8> bytes = MemoryRange.allocate<u8>(16).subrange(1, 13);
	i64 wrong = 0;
	for (i64 offset = -2; offset <= 14; offset += 1) {
		for (i64 index = 0; index < 13; index += 1) { bytes[index] = u8(index * 37 + 200 & 0xFF); }
		bool isInside = offset >= 0 && offset <= 10;
		try {
			u32 low = Bytes.readU24LE(bytes, offset);
			u32 high = Bytes.readU24BE(bytes, offset);
			u32 a = u32(bytes[offset]);
			u32 b = u32(bytes[offset + 1]);
			u32 c = u32(bytes[offset + 2]);
			if (!isInside || low != (a | b << 8 | c << 16) || high != (a << 16 | b << 8 | c)) { wrong += 1; }
			if (Bytes.tryReadU24BE(bytes, offset) != high) { wrong += 1; }
			Bytes.writeU24LE(bytes, offset, high | 0xFF000000);
			if (Bytes.readU24LE(bytes, offset) != high || Bytes.readU24BE(bytes, offset) != low) { wrong += 1; }
			Bytes.writeU24BE(bytes, offset, high);
			if (Bytes.readU24BE(bytes, offset) != high) { wrong += 1; }
			if (offset + 3 < 13 && bytes[offset + 3] != u8((offset + 3) * 37 + 200 & 0xFF)) { wrong += 1; }
		} catch (FormatError error) {
			if (isInside || Bytes.tryReadU24BE(bytes, offset) != null) { wrong += 1; }
		}
	}
	Console.print(f"wrong {wrong}");
}
""")

    def test_fixed_arrays_at_any_address(self):
        # Each place in and around a range that itself starts at every address: the elements are those of one read or write after the other,
        # nothing beside them changes, and where one of them has no place, none is written.
        code = """
/// Tries every place for `N` elements, and returns how many were wrong.
i64 wrongPlaces<T : bitwise, N : Number>(MemoryRange<T> range, T[N] values, Function<T(i64)> valueAt) {
	i64 wrong = 0;
	for (i64 at = -3; at <= range.length + 3; at += 1) {
		for (i64 i = 0; i < range.length; i += 1) { range[i] = valueAt(i); }
		bool isInside = at >= 0 && at + values.length <= range.length;
		try {
			T[N] before = range.getArray<N>(at);
			for (i64 i = 0; i < before.length; i += 1) { wrong += before[i] == valueAt(at + i) ? 0 : 1; }
			wrong += isInside ? 0 : 1;
		} catch (IndexError error) {
			wrong += isInside ? 1 : 0;
		}
		try {
			range.setArray(at, values);
			wrong += isInside ? 0 : 1;
		} catch (IndexError error) {
			wrong += isInside ? 1 : 0;
		}
		for (i64 i = 0; i < range.length; i += 1) {
			bool isWritten = isInside && i >= at && i < at + values.length;
			wrong += range[i] == (isWritten ? values[i - at] : valueAt(i)) ? 0 : 1;
		}
	}
	return wrong;
}
void main() {
	u8[16] bytes = [0; 16];
	i16[5] words = [-1, 2, -3, 4, -5];
	f32[4] numbers = [0.5, -1.5, 2.5, -3.5];
	for (i64 i = 0; i < 16; i += 1) { bytes[i] = u8(200 + i); }
	i64 wrong = 0;
	for (i64 start = 0; start < 9; start += 1) {
		MemoryRange<u8> memory = MemoryRange.allocate<u8>(100).sliceFrom(start);
		wrong += wrongPlaces<u8, 16>(memory.sliceTo(40), bytes, (i64 i) => u8(i));
		wrong += wrongPlaces<u8, 16>(memory.sliceTo(9), bytes, (i64 i) => u8(i));
		wrong += wrongPlaces<i16, 5>(memory.sliceTo(40).viewAs<i16>(), words, (i64 i) => i16(300 + i));
		wrong += wrongPlaces<f32, 4>(memory.sliceTo(40).viewAs<f32>(), numbers, (i64 i) => f32(i));
	}
	MemoryRange<u8> none = MemoryRange.allocate<u8>(0);
	for far in [I64_MAX, I64_MIN, I64_MAX - 15] {
		try { none.setArray(far, bytes); wrong += 1; } catch (IndexError error) {}
		try { none.getArray<16>(far); wrong += 1; } catch (IndexError error) {}
	}
	Console.print(f"wrong {wrong}");
}
"""
        self.prints(["wrong 0"], code)
        self.prints(["wrong 0"], code, "-O3")

    def test_copies_within_a_range_and_between_two(self):
        # All lengths and offsets of a short range, so that the regions overlap in every way, for values without
        # references, for structs, and for text, where each copy has to keep and let go of the right values.
        self.prints(["wrong 0 of 8788", "false false false true"], """
import Library.Core.Collections.Array;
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
				Array<T> row = Array.fromIterable<T>(values);
				MemoryRange<T> range = values.memoryRange();
				bool isInside = to + count <= size && from + count <= size;
				bool isRight = range.tryCopyRange(to, range, from, count) == isInside;
				if (isInside) {
					Array<T> part = row.slice(from, from + count);
					row.copyRange(to, row, from, count);
					for (i64 index = 0; index < count; index += 1) {
						isRight = isRight && part[index] == valueAt(from + index);
					}
				}
				for (i64 index = 0; index < size; index += 1) {
					bool isCopied = isInside && index >= to && index < to + count;
					T expected = valueAt(isCopied ? index - to + from : index);
					isRight = isRight && values[index] == expected && row[index] == expected;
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

    def test_copies_values_that_hold_an_object(self):
        # A copy keeps what it copies and lets go of what was there, whichever way the value holds the object. So the
        # three old objects end with the copy, and the three new ones only when both lists are gone.
        self.prints([f"{kind}: 3 ended, 0 wrong, then 6" for kind in ("class", "optional", "struct", "enum", "tuple")], """
import Library.Core.Collections.Array;
class Held {
	public static i64 ended = 0;
	public i64 id;
	public Held(i64 id) { self.id = id; }
	~Held() {
		Held.ended += 1;
		self.id = -1;
	}
}
struct Named {
	public i64 number;
	public Held held;
	public Named(i64 number, Held held) {
		self.number = number;
		self.held = held;
	}
}
enum Shape { None, With(Held held), Size(i64 size) }
i64 idOf(Shape shape) {
	switch (shape) {
		case Shape.With(held): return held.id;
		default: return -2;
	}
}
string copied<T>(Function<T(i64)> made, Function<i64(T)> idOf) {
	Vector<T> values = Vector<T>();
	Vector<T> others = Vector<T>();
	for (i64 index = 0; index < 3; index += 1) {
		values.push(made(index));
		others.push(made(index + 100));
	}
	Array<T> row = Array.fromIterable<T>(others);
	others.memoryRange().tryCopyRange(0, values.memoryRange(), 0, 3);
	row.copyRange(0, Array.fromIterable<T>(values), 0, 3);
	Array<T> part = row.slice(0, 3);
	i64 wrong = 0;
	for (i64 index = 0; index < 3; index += 1) {
		wrong += idOf(values[index]) == index && idOf(others[index]) == index ? 0 : 1;
		wrong += idOf(row[index]) == index && idOf(part[index]) == index ? 0 : 1;
	}
	return f"{Held.ended} ended, {wrong} wrong";
}
void check<T>(string kind, Function<T(i64)> made, Function<i64(T)> idOf) {
	Held.ended = 0;
	string first = copied<T>(made, idOf);
	Console.print(f"{kind}: {first}, then {Held.ended}");
}
void main() {
	check<Held>("class", (id) => Held(id), (held) => held.id);
	check<Held?>("optional", (id) => Held(id), (held) => held == null ? -2 : held.id);
	check<Named>("struct", (id) => Named(id, Held(id)), (named) => named.held.id);
	check<Shape>("enum", (id) => Shape.With(Held(id)), (shape) => idOf(shape));
	check<(i64, Held)>("tuple", (id) => (id, Held(id)), (pair) => {
		var (_, held) = pair;
		return held.id;
	});
}
""")

    def test_a_checksum_of_many_bytes_is_the_one_of_its_single_bytes(self):
        self.prints(["2800 compared, 0 wrong", "true true", "1 7 4 true", "a number reaches past the end of the bytes"], """
import Library.Core.Bytes.{Bytes, CRC32};
import Library.Core.Math.Random;

void main() {
	Random random = Random(11);
	MemoryRange<u8> data = MemoryRange.allocate<u8>(5000);
	for (i64 i = 0; i < data.length; i += 1) { data[i] = u8(random.nextU32() & 0xFF); }
	i64 wrong = 0;
	i64 count = 0;
	for (i64 length = 0; length < 700; length += 1) {
		i64 start = i64(random.nextU32() % 4000);
		MemoryRange<u8> part = data.subrange(start, length);
		for (i64 kind = 0; kind < 2; kind += 1) {
			CRC32 whole = CRC32(kind == 1);
			CRC32 one = CRC32(kind == 1);
			CRC32 pieces = CRC32(kind == 1);
			whole.update(part);
			for each in part { one.updateByte(each); }
			i64 at = 0;
			while (at < length) {
				i64 step = Math.min(length - at, i64(random.nextU32() % 200));
				pieces.update(part.subrange(at, step));
				at += step;
			}
			count += 2;
			if (whole.finish() != one.finish()) { wrong += 1; }
			if (pieces.finish() != one.finish()) { wrong += 1; }
		}
	}
	Console.print(f"{count} compared, {wrong} wrong");
	MemoryRange<u8> digits = "123456789".toBytes();
	Console.print(f"{CRC32.compute(digits) == 0xCBF43926} {CRC32.compute(digits, castagnoli = true) == 0xE3069283}");
	Bytes.writeU32x4LE(data, 3, u32x4(1, 2, 3, 0x04050607));
	u32x4 read = Bytes.readU32x4LE(data, 3);
	Console.print(f"{data[3]} {data[15]} {data[18]} {read.w == 0x04050607}");
	try { Bytes.readU32x4LE(data, 4985); } catch (IError error) { Console.print(error.message()); }
}
""")

    def test_a_checksum_of_text_allocates_nothing(self):
        self.prints(["0"], """
import Library.Core.Bytes.CRC32;
import Library.Core.Memory.Runtime;
void main() {
	string text = "some text of more than sixteen bytes";
	CRC32 sum = CRC32();
	i64 before = Runtime.allocationCount();
	for (i64 index = 0; index < 100; index += 1) { sum.updateString(text); }
	i64 count = Runtime.allocationCount() - before;
	Console.print(sum.finish() == 0 ? -1 : count);
}
""")

    def test_checksums(self):
        # Every length from every start in a word, and then enough bytes that every entry of every table is used.
        def castagnoli(data: bytes) -> int:
            state = 0xFFFFFFFF
            for byte in data:
                state ^= byte
                for _ in range(8):
                    state = state >> 1 ^ (0x82F63B78 if state & 1 else 0)
            return state ^ 0xFFFFFFFF

        state, data = 7, bytearray()
        for _ in range(300000):
            state = (state * 1103515245 + 12345) & 0x7FFFFFFF
            data.append(state >> 16 & 0xFF)
        data, short = bytes(data), 0
        for start in range(17):
            for length in range(70):
                piece = data[start:start + length]
                short = (short * 31 + zlib.crc32(piece) + 7 * castagnoli(piece)) & 0xFFFFFFFFFFFFFFFF
        text = "naïve " * 11
        self.prints([str(short), "true", str(zlib.crc32(data)), str(castagnoli(data)),
                     str(zlib.crc32(text.encode())), str(castagnoli(text.encode()))], f"""
import Library.Core.Bytes.CRC32;
/// The checksum of a piece that begins with `cut` bytes, then has five that are added one by one, and then a thousand.
u32 inPieces(MemoryRange<u8> data, i64 cut, bool isCastagnoli) {{
	CRC32 sum = CRC32(isCastagnoli);
	sum.update(data.subrange(0, cut));
	for (i64 index = cut; index < cut + 5; index += 1) {{ sum.updateByte(data[index]); }}
	sum.update(data.subrange(cut + 5, 1000));
	return sum.finish();
}}
void main() {{
	MemoryRange<u8> data = MemoryRange.allocate<u8>(300000);
	u32 state = 7;
	for (i64 index = 0; index < data.length; index += 1) {{
		state = (state * 1103515245 + 12345) & 0x7FFFFFFF;
		data[index] = u8((state >> 16) & 0xFF);
	}}
	u64 short = 0;
	for (i64 start = 0; start < 17; start += 1) {{
		for (i64 length = 0; length < 70; length += 1) {{
			MemoryRange<u8> piece = data.subrange(start, length);
			short = short * 31 + u64(CRC32.compute(piece)) + 7 * u64(CRC32.compute(piece, castagnoli = true));
		}}
	}}
	Console.print(short);
	bool isRight = true;
	for (i64 cut = 0; cut < 40; cut += 1) {{
		MemoryRange<u8> whole = data.subrange(0, cut + 1005);
		isRight = isRight && inPieces(data, cut, false) == CRC32.compute(whole) && inPieces(data, cut, true) == CRC32.compute(whole, castagnoli = true);
	}}
	Console.print(isRight);
	Console.print(CRC32.compute(data));
	Console.print(CRC32.compute(data, castagnoli = true));
	string text = "{text}";
	Console.print(CRC32.compute(text.toBytes()));
	Console.print(CRC32.compute(text.toBytes(), castagnoli = true));
}}
""")
