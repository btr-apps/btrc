"""AES, GHASH and SHA-256 give the same bytes with the processor's instructions as without.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_crypto_paths
"""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from manifests import manifest
from test_build import ROOT

sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402

# This module goes into a copy of the package, since programs can't choose the way and the package doesn't show it.
PATHS = """//! Paths: the same keys and texts through the processor's instructions and through the code for a processor that has none.

import Library.Core.Bytes.{Bits, Bytes, Hex};
import Library.Core.Math.Random;
import Library.Crypto.AESBlocks;
import Library.Crypto.AESGCM;
import Library.Crypto.GHASH;
import Library.Crypto.SHA256;

MemoryRange<u8> anyBytes(Random random, i64 length) {
	MemoryRange<u8> made = MemoryRange.allocate<u8>(length);
	for (i64 i = 0; i < length; i += 1) { made[i] = u8(random.nextU32() & 0xFF); }
	return made;
}

/// A cipher whose blocks and hash take the way that is asked for.
AESGCM cipherBy(MemoryRange<u8> key, bool usesAES, bool usesCarryless) {
	AESGCM cipher = AESGCM(key);
	AESGCMKey made = cipher.key;
	AESBlocks blocks = AESBlocks();
	made.round.expand(key, blocks, usesAES);
	var (first, second) = blocks.block(made.round, 0);
	made.hash.split(Bits.bswap64(first), Bits.bswap64(second), usesCarryless);
	return cipher;
}

/// How many texts one way seals differently from the other, or can't open.
public i64 differentGCM(i64 most) {
	Random random = Random(5);
	i64 wrong = 0;
	for (i64 length = 0; length <= most; length += 1) {
		MemoryRange<u8> key = anyBytes(random, length % 2 == 0 ? 16 : 32);
		MemoryRange<u8> nonce = anyBytes(random, length % 5 == 0 ? 1 + length % 40 : 12);
		MemoryRange<u8> text = anyBytes(random, length);
		MemoryRange<u8> more = anyBytes(random, i64(random.nextU32() % 150));
		AESGCM plain = cipherBy(key, false, false);
		MemoryRange<u8> expected = plain.seal(nonce, text, more);
		for (i64 way = 1; way < 4; way += 1) {
			AESGCM fast = cipherBy(key, (way & 1) != 0, (way & 2) != 0);
			MemoryRange<u8> made = fast.seal(nonce, text, more);
			if (!(made == expected) || !(fast.open(nonce, expected, more) == text) || !(plain.open(nonce, made, more) == text)) { wrong += 1; }
		}
	}
	return wrong;
}

/// How many counters near the end of the 32 bits give another stream one way than the other.
public i64 differentCounters() {
	Random random = Random(6);
	AESBlocks blocks = AESBlocks();
	MemoryRange<u8> key = anyBytes(random, 32);
	AESRoundKeys fast = AESRoundKeys(key, blocks);
	AESRoundKeys plain = AESRoundKeys(key, blocks);
	fast.expand(key, blocks, true);
	plain.expand(key, blocks, false);
	i64 wrong = 0;
	for (u32 back = 0; back < 300; back += 1) {
		MemoryRange<u8> one = MemoryRange.allocate<u8>(1000);
		MemoryRange<u8> other = MemoryRange.allocate<u8>(1000);
		blocks.start(0x0102030405060708, 0x090A0B0C);
		blocks.xor(fast, one, 0xFFFFFFFF - back);
		blocks.start(0x0102030405060708, 0x090A0B0C);
		blocks.xor(plain, other, 0xFFFFFFFF - back);
		if (!(one == other)) { wrong += 1; }
	}
	return wrong;
}

/// The same for SHA-256, whole and in pieces.
public i64 differentSHA256(i64 most) {
	Random random = Random(7);
	i64 wrong = 0;
	for (i64 length = 0; length <= most; length += 1) {
		MemoryRange<u8> text = anyBytes(random, length);
		SHA256 plain = SHA256();
		plain.usesInstructions = false;
		plain.update(text);
		SHA256 whole = SHA256();
		whole.update(text);
		SHA256 pieces = SHA256();
		i64 at = 0;
		while (at < length) {
			i64 step = Math.min(length - at, i64(random.nextU32() % 150));
			pieces.update(text.subrange(at, step));
			at += step;
		}
		MemoryRange<u8> expected = plain.finish();
		if (!(whole.finish() == expected) || !(pieces.finish() == expected)) { wrong += 1; }
	}
	return wrong;
}

public void answers() {
	// Test case 16 of the specification of GCM, whose text isn't a whole number of blocks.
	MemoryRange<u8> key = Hex.decode("feffe9928665731c6d6a8f9467308308feffe9928665731c6d6a8f9467308308");
	MemoryRange<u8> nonce = Hex.decode("cafebabefacedbaddecaf888");
	MemoryRange<u8> text = Hex.decode("d9313225f88406e5a55909c5aff5269a86a7a9531534f7da2e4c303d8a318a721c3c0c95956809532fcf0e2449a6b525b16aedf5aa0de657ba637b39");
	MemoryRange<u8> more = Hex.decode("feedfacedeadbeeffeedfacedeadbeefabaddad2");
	string expected = "522dc1f099567d07f47f37a32a84427d643a8cdcbfe5c0c97598a2bd2555d1aa8cb08e48590dbb3da7b08b1056828838c5f61e6393ba7a0abcc9f66276fc6ece0f4e1768cddf8853bb2d551b";
	Console.print(Hex.encode(cipherBy(key, false, false).seal(nonce, text, more)) == expected);
	Console.print(!@hasInstructions(aes) || Hex.encode(AESGCM(key).seal(nonce, text, more)) == expected);
	Console.print(SHA256.hashStringHex("abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
}
"""
PROGRAM = """import Library.Crypto.Paths;

void main() {
	answers();
	if (@hasInstructions(aes) && @hasInstructions(carryless)) {
		Console.print(f"AES-GCM {differentGCM(300)}");
		Console.print(f"counters {differentCounters()}");
	}
	if (@hasInstructions(sha256)) { Console.print(f"SHA-256 {differentSHA256(300)}"); }
}
"""


class TestBothWaysGiveTheSameBytes(unittest.TestCase):
    def test_keys_texts_and_lengths_through_both(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        crypto, package = Path(folder.name) / "Crypto", Path(folder.name) / "Both"
        shutil.copytree(ROOT / "stdlib" / "Crypto", crypto, ignore=shutil.ignore_patterns("build"))
        (crypto / "Paths.btrc").write_text(PATHS)
        package.mkdir()
        (package / "Main.btrc").write_text(PROGRAM)
        (package / "btrc.toml").write_text(manifest("Both", "Library.Core", folders={"Library.Crypto": crypto}))
        result = build(package, Path(folder.name) / "store", profile="release")
        self.assertEqual(result.diagnostics, [])
        done = subprocess.run([result.executable], capture_output=True, text=True, timeout=120)
        self.assertEqual((done.stderr, done.returncode), ("", 0))
        self.assertEqual(done.stdout.splitlines()[:3], ["true"] * 3)
        compared = {name: count for name, count in (line.rsplit(" ", 1) for line in done.stdout.splitlines()[3:])}
        self.assertLessEqual({*compared.values()}, {"0"})
        for name in {"AES-GCM", "counters", "SHA-256"} - {*compared}:
            print(f"\nskipped: this processor has no instructions for {name}")


if __name__ == "__main__":
    unittest.main()
