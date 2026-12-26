"""Views of bytes as other types, and all of tests/packages/Bytes, with C compilers and options that make different code of them.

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
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402
from real_headers import c_compiler, zig  # noqa: E402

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

    def test_the_btrc_tests_have_no_undefined_behaviour(self):
        """tests/packages/Bytes with C compilers whose programs stop there, such as at an address that isn't aligned where C wants one that is.
        The one with -O3 handles many elements at once, and may take it that there is none."""
        for options in ("-fsanitize=undefined -fno-sanitize-recover=undefined", "-O3"):
            with self.subTest(options=options), tempfile.TemporaryDirectory() as folder:
                package = Path(folder) / "Bytes"
                shutil.copytree(ROOT / "tests/packages/Bytes", package, ignore=shutil.ignore_patterns("build"))
                script = Path(folder) / "compiler"
                script.write_text(f'#!/bin/sh\nexec cc "$@" {options}\n')
                script.chmod(0o755)
                environment = os.environ | {"BTRC_CC": str(script), "PYTHONPATH": str(ROOT / "engine/python")}
                done = subprocess.run([sys.executable, "-B", "-S", "-m", "btrc.cli", "test", str(package), "--store", f"{folder}/store"],
                                      cwd=ROOT, capture_output=True, text=True, env=environment)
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
