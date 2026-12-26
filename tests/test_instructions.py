"""The processor's own instructions, `@instructions(aes)`: each does what its standard says.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_instructions
"""

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_bindings import make_package
from test_build import ROOT

sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402

PROGRAM = """import Library.Core.Bytes.{Bits, Bytes};
import Library.Core.Math.Random;

/// What each instruction does, as FIPS 197 and FIPS 180-4 say it.
class Definition {
	static u32 times(u32 a, u32 b) {
		u32 sum = 0;
		u32 left = a;
		for (u32 bit = 0; bit < 8; bit += 1) {
			if ((b >> bit & 1) != 0) { sum ^= left; }
			left = (left << 1) ^ ((left >> 7 & 1) * 0x11B);
		}
		return sum & 0xFF;
	}

	static u32 substitute(u32 value) {
		u32 inverse = 0;
		for (u32 each = 1; each < 256; each += 1) { if (Definition.times(value, each) == 1) { inverse = each; } }
		u32 all = inverse | (inverse << 8);
		return (inverse ^ (all >> 4) ^ (all >> 5) ^ (all >> 6) ^ (all >> 7) ^ 0x63) & 0xFF;
	}

	static u32 substituteBack(u32 value) {
		for (u32 each = 0; each < 256; each += 1) { if (Definition.substitute(each) == value) { return each; } }
		return 0;
	}

	static MemoryRange<u32> bytes(u32x4 value) {
		MemoryRange<u32> all = MemoryRange.allocate<u32>(16);
		MemoryRange<u32> words = [value.x, value.y, value.z, value.w].memoryRange();
		for (i64 i = 0; i < 16; i += 1) { all[i] = words[i / 4] >> u32(i % 4 * 8) & 0xFF; }
		return all;
	}

	static u32x4 words(MemoryRange<u32> all) {
		MemoryRange<u32> made = MemoryRange.allocate<u32>(4);
		for (i64 i = 0; i < 16; i += 1) { i64 lane = i / 4; made[lane] |= all[i] << u32(i % 4 * 8); }
		return u32x4(made[0], made[1], made[2], made[3]);
	}

	static MemoryRange<u32> mix(MemoryRange<u32> from, u32 a, u32 b, u32 c, u32 d) {
		MemoryRange<u32> to = MemoryRange.allocate<u32>(16);
		for (i64 i = 0; i < 16; i += 1) {
			i64 column = i / 4 * 4;
			to[i] = Definition.times(from[i], a) ^ Definition.times(from[column + (i + 1) % 4], b) ^ Definition.times(from[column + (i + 2) % 4], c) ^ Definition.times(from[column + (i + 3) % 4], d);
		}
		return to;
	}

	static u32x4 round(u32x4 state, u32x4 key, bool last) {
		MemoryRange<u32> from = Definition.bytes(state);
		MemoryRange<u32> to = MemoryRange.allocate<u32>(16);
		for (i64 i = 0; i < 16; i += 1) { to[i] = Definition.substitute(from[(i + i % 4 * 4) % 16]); }
		return Definition.words(last ? to : Definition.mix(to, 2, 3, 1, 1)) ^ key;
	}

	static u32x4 roundBack(u32x4 state, u32x4 key, bool last) {
		MemoryRange<u32> from = Definition.bytes(state);
		MemoryRange<u32> to = MemoryRange.allocate<u32>(16);
		for (i64 i = 0; i < 16; i += 1) { to[(i + i % 4 * 4) % 16] = Definition.substituteBack(from[i]); }
		return Definition.words(last ? to : Definition.mix(to, 14, 11, 13, 9)) ^ key;
	}

	static u32x4 product(u32 aLow, u32 aHigh, u32 bLow, u32 bHigh) {
		u64 a = u64(aLow) | (u64(aHigh) << 32);
		u64 b = u64(bLow) | (u64(bHigh) << 32);
		u64 low = 0;
		u64 high = 0;
		for (u64 i = 0; i < 64; i += 1) {
			if ((b >> i & 1) != 0) {
				low ^= a << i;
				high ^= i == 0 ? 0 : a >> (64 - i);
			}
		}
		return u32x4(u32(low & 0xFFFFFFFF), u32(low >> 32), u32(high & 0xFFFFFFFF), u32(high >> 32));
	}

	static MemoryRange<u32> hashRounds(u32x4 abcd, u32x4 efgh, u32x4 words) {
		MemoryRange<u32> v = [abcd.x, abcd.y, abcd.z, abcd.w, efgh.x, efgh.y, efgh.z, efgh.w].memoryRange();
		MemoryRange<u32> w = [words.x, words.y, words.z, words.w].memoryRange();
		for (i64 i = 0; i < 4; i += 1) {
			u32 first = v[7] + (Bits.rotr32(v[4], 6) ^ Bits.rotr32(v[4], 11) ^ Bits.rotr32(v[4], 25)) + ((v[4] & v[5]) ^ (~v[4] & v[6])) + w[i];
			u32 second = (Bits.rotr32(v[0], 2) ^ Bits.rotr32(v[0], 13) ^ Bits.rotr32(v[0], 22)) + ((v[0] & v[1]) ^ (v[0] & v[2]) ^ (v[1] & v[2]));
			for (i64 k = 7; k > 0; k -= 1) { v[k] = v[k - 1]; }
			v[4] += first;
			v[0] = first + second;
		}
		return v;
	}

	static u32x4 schedule(u32x4 a, u32x4 b, u32x4 c, u32x4 d) {
		Vector<u32> w = [a.x, a.y, a.z, a.w, b.x, b.y, b.z, b.w, c.x, c.y, c.z, c.w, d.x, d.y, d.z, d.w];
		for (i64 t = 16; t < 20; t += 1) {
			u32 first = Bits.rotr32(w[t - 15], 7) ^ Bits.rotr32(w[t - 15], 18) ^ (w[t - 15] >> 3);
			u32 second = Bits.rotr32(w[t - 2], 17) ^ Bits.rotr32(w[t - 2], 19) ^ (w[t - 2] >> 10);
			w.push(second + w[t - 7] + first + w[t - 16]);
		}
		return u32x4(w[16], w[17], w[18], w[19]);
	}
}

/// Counts what is wrong.
class Check {
	public i64 wrong = 0;
	public i64 count = 0;
	public Check() {}
	public void same(u32x4 made, u32x4 expected) {
		self.count += 1;
		if (!(made == expected)) { self.wrong += 1; }
	}
	public void say(string what) { Console.print(f"{what}: {self.count} compared, {self.wrong} wrong"); }
}

u32x4 any(Random random) { return u32x4(random.nextU32(), random.nextU32(), random.nextU32(), random.nextU32()); }

@instructions(aes) void rounds(Random random, Check check) {
	for (i64 i = 0; i < 20; i += 1) {
		u32x4 state = any(random);
		u32x4 key = any(random);
		check.same(@aesRound(state, key), Definition.round(state, key, false));
		check.same(@aesLastRound(state, key), Definition.round(state, key, true));
		check.same(@aesInverseRound(state, key), Definition.roundBack(state, key, false));
		check.same(@aesInverseLastRound(state, key), Definition.roundBack(state, key, true));
		check.same(@aesInverseMix(key), Definition.words(Definition.mix(Definition.bytes(key), 14, 11, 13, 9)));
	}
}

@instructions(carryless) void products(Random random, Check check) {
	for (i64 i = 0; i < 200; i += 1) {
		u32x4 a = any(random);
		u32x4 b = any(random);
		check.same(@carrylessMultiply(a, b), Definition.product(a.x, a.y, b.x, b.y));
		check.same(@carrylessMultiplyHigh(a, b), Definition.product(a.z, a.w, b.z, b.w));
	}
}

class Hashes {
	@instructions(sha256) public static void compare(Random random, Check check) {
		for (i64 i = 0; i < 200; i += 1) {
			u32x4 a = any(random);
			u32x4 b = any(random);
			u32x4 c = any(random);
			u32x4 d = any(random);
			MemoryRange<u32> after = Definition.hashRounds(a, b, c);
			check.same(@sha256RoundsABCD(a, b, c), u32x4(after[0], after[1], after[2], after[3]));
			check.same(@sha256RoundsEFGH(a, b, c), u32x4(after[4], after[5], after[6], after[7]));
			check.same(@sha256Schedule(a, b, c, d), Definition.schedule(a, b, c, d));
		}
	}
}

void main() {
	Random random = Random(7);
	Check aes = Check();
	if (@hasInstructions(aes)) { rounds(random, aes); }
	aes.say("AES");
	Check carryless = Check();
	if (@hasInstructions(carryless)) { products(random, carryless); }
	carryless.say("carry-less");
	Check sha = Check();
	if (@hasInstructions(sha256)) { Hashes.compare(random, sha); }
	sha.say("SHA-256");
}
"""


# Reads the bit for data-independent timing of this thread: 1 or 0, and -1 where the processor doesn't have it.
TIMING_HEADER = """#include <stdint.h>
#if defined(__aarch64__) && defined(__APPLE__)
#include <sys/sysctl.h>
static inline int has_bit(void) { int has = 0; size_t size = sizeof(has); return sysctlbyname("hw.optional.arm.FEAT_DIT", &has, &size, 0, 0) == 0 && has; }
#elif defined(__aarch64__) && defined(__linux__)
#include <sys/auxv.h>
static inline int has_bit(void) { return (int)(getauxval(AT_HWCAP) >> 24 & 1UL); }
#endif
static inline int timing_bit(void) {
#if defined(__aarch64__) && !defined(_WIN32)
	uint64_t bits = 0;
	if (!has_bit()) { return -1; }
	__asm__ __volatile__("mrs %0, S3_3_C4_C2_5" : "=r"(bits));
	return (int)(bits >> 24 & 1U);
#else
	return -1;
#endif
}
"""
TIMING = """import Library.Core.Concurrency.Task;
import Timing.Raw;

@dataIndependentTiming i32 during() { return timing_bit(); }

@dataIndependentTiming i32 inner() { return during() * 10 + timing_bit(); }

@dataIndependentTiming i32 early(i32 last) {
	for (i32 i = 0; i < 9; i += 1) {
		string text = f"{i}";
		if (i == last) { return timing_bit() * 10 + i32(text.length); }
	}
	return 0;
}

@dataIndependentTiming i32 failing(bool fails) {
	if (fails) { throw StateError("no"); }
	return timing_bit();
}

interface ISealer { i32 seal(); }

class Sealer implements ISealer {
	@dataIndependentTiming public i32 seal() { return timing_bit(); }

	@dataIndependentTiming public i32 like<T>(T other) { return timing_bit(); }

	@dataIndependentTiming public static i32 quick() { return timing_bit(); }
}

class LoudSealer extends Sealer {
	public override i32 seal() { return super.seal() * 10 + timing_bit(); }
}

struct Key {
	i32 number;

	@dataIndependentTiming public i32 seal() { return self.number + timing_bit(); }
}

/// As the curves of Library.Crypto are.
abstract class Curve {
	i32 whileMade;

	@dataIndependentTiming Curve() { self.whileMade = timing_bit(); }

	abstract i32 sign();
}

class CurveOf<N : Number> extends Curve {
	private u64[N] limbs = [1; N];

	@dataIndependentTiming override i32 sign() { return timing_bit() * 10 + i32(self.limbs[self.limbs.length - 1]); }
}

struct Point {
	i32 whileMade;

	@dataIndependentTiming Point(i32 more) { self.whileMade = timing_bit() + more; }

	@dataIndependentTiming Point moved(i32 more) { return Point(self.whileMade + timing_bit() + more); }
}

@dataIndependentTiming @realtime i32 live() { return timing_bit(); }

void say(string what, i32 bit) {
	Console.print(f"{what} {bit} {timing_bit()}");
}

void main() {
	say("before", timing_bit());
	say("during", during());
	say("nested", inner());
	say("early", early(3));
	try { say("failing", failing(true)); } catch (StateError e) { say("failed", 0); }
	ISealer sealer = LoudSealer();
	say("method", sealer.seal());
	say("structure", Key(4).seal());
	Curve curve = CurveOf<4>();
	say("constructor", curve.whileMade);
	say("generic override", curve.sign());
	say("generic method", Sealer().like("text"));
	say("static method", Sealer.quick());
	say("structure made", Point(1).moved(1).whileMade);
	say("realtime", live());
	Function<i32()> kept = during;
	say("function value", kept());
	Task<i32> other = spawn(during);
	say("thread", other.join());
}
"""
WITH_THE_BIT = """before 0 0
during 1 0
nested 11 0
early 11 0
failed 0 0
method 10 0
structure 5 0
constructor 1 0
generic override 11 0
generic method 1 0
static method 1 0
structure made 5 0
realtime 1 0
function value 1 0
thread 1 0
"""


class Instructions(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def built(self, source: str, name: str = "Program", **options):
        package = make_package(self.folder, name, {"Main.btrc": source})
        return build(package, self.folder / "store", **options)

    def test_each_instruction_does_what_its_standard_says(self):
        for options in ({}, {"profile": "release"}):
            result = self.built(PROGRAM, **options)
            self.assertEqual(result.diagnostics, [])
            done = subprocess.run([result.executable], capture_output=True, text=True, timeout=60)
            self.assertEqual((done.stderr, done.returncode), ("", 0))
            found = re.findall("(.+): ([0-9]+) compared, ([0-9]+) wrong", done.stdout)
            self.assertEqual([(name, wrong) for name, _, wrong in found],
                             [("AES", "0"), ("carry-less", "0"), ("SHA-256", "0")])
            for (name, count, _), expected in zip(found, ("100", "400", "600")):
                if count == "0":
                    print(f"\nskipped: this processor has no instructions for {name}")
                else:
                    self.assertEqual(count, expected)

    def test_a_function_that_says_so_has_them_as_part_of_its_code(self):
        source = """
@instructions(aes) u32x4 four(u32x4 state, u32x4 key) {
	u32x4 made = state;
	for (i64 i = 0; i < 4; i += 1) { made = @aesRound(made, key); }
	return made;
}

void main() { Console.print(@hasInstructions(aes) ? i64(four(u32x4(1), u32x4(2)).x & 0) : 0); }
"""
        result = self.built(source, "Four")
        self.assertEqual(result.diagnostics, [])
        written = "".join(path.read_text() for path in (self.folder / "Four" / "build").rglob("Four.Main.c"))
        self.assertIn('target("aes,sse4.1")', written)
        self.assertRegex(written, r"btrc__with_aes__ [A-Za-z0-9_]+ Four__Main__four\(")
        self.assertRegex(written, r"& 1U\) != 0U\)\)\) {\n\t\tbtrc__contract__")

    def test_the_timing_bit_is_set_for_a_function_and_put_back_however_it_ends(self):
        binding = ('[[native.bindings]]\nmodule = "Timing.Raw"\nconventions = "bit"\nconventions-file = "bit.btrd"\n'
                   'header = ["bit.h"]\nsymbols = ["timing_bit"]\n[native.bindings.overrides.timing_bit]\nrealtime = true\n')
        package = make_package(self.folder, "Timing", {
            "Main.btrc": TIMING, "bit.h": TIMING_HEADER, "btrc.toml": binding,
            "bit.btrd": "//! One function.\n\n@extends(c) @reader(c)\nconvention bit;\n"})
        for options in ({}, {"profile": "release"}):
            result = build(package, self.folder / "store", **options)
            self.assertEqual(result.diagnostics, [])
            done = subprocess.run([result.executable], capture_output=True, text=True, timeout=60)
            self.assertEqual((done.stderr, done.returncode), ("", 0))
            if done.stdout.startswith("before -1"):
                print("\nskipped: this processor has no bit for data-independent timing")
            else:
                self.assertEqual(done.stdout, WITH_THE_BIT)

    def test_the_words_stay_free_as_names(self):
        result = self.built("void main() { i64 aes = 1; i64 sha256 = 2; i64 carryless = 3; Console.print(aes + sha256 + carryless); }")
        self.assertEqual(result.diagnostics, [])


if __name__ == "__main__":
    unittest.main()
