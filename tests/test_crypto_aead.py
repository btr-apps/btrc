"""The calls of an AEAD cipher that write into a range of the caller: what they read may lie in it, and a refused call leaves it alone.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_crypto_aead
"""

from __future__ import annotations

import re
import shutil
import subprocess
import unittest
from pathlib import Path

from test_crypto_answers import chacha_blocks, chacha_poly, gcm
from test_net_limits import KILL_AFTER, LimitsTestCase

CRYPTO = Path(__file__).resolve().parents[1] / "stdlib" / "Crypto"
# The copy of the package that the program uses allows texts of this length, since no test has memory for the real limits.
LONGEST = 100
KEY, AAD = bytes(range(32)), bytes(range(99, 119))
TEXT = bytes(i * 7 & 0xff for i in range(LONGEST))

# This module goes into the copy, since only the package can call the steps of a cipher.
STEPS = """//! Steps: the steps of a cipher in a wrong order.

import Library.Crypto.AEAD;

/// How many of three calls of `finishTag` are refused that no `startTag` precedes: the first of an object, the second after one
/// `startTag`, and one after a call that ended between the two.
public i64 refusedSteps(AEAD cipher, const MemoryRange<u8> nonce) {
	i64 refused = 0;
	for (i64 way = 0; way < 3; way += 1) {
		cipher.start(nonce);
		if (way == 1) {
			cipher.startTag(nonce);
			cipher.finishTag(nonce, nonce.length);
		}
		if (way == 2) {
			cipher.startTag(nonce);
			cipher.forget();
			cipher.start(nonce);
		}
		try {
			cipher.finishTag(nonce, nonce.length);
		} catch (StateError e) {
			refused += 1;
		} finally {
			cipher.forget();
		}
	}
	return refused;
}
"""

PROGRAM = """import Library.Core.Memory.Runtime;
import Library.Core.Bytes.Hex;
import Library.Crypto.{AEAD, AESGCM, ChaCha20, ConstantTime, Steps};

AEAD cipherWith(string name, MemoryRange<u8> key) {
	switch (name) {
		case "AES-GCM": return AESGCM(key);
		case "ChaCha20-Poly1305": return ChaCha20Poly1305(key);
		default: return XChaCha20Poly1305(key);
	}
}

/// A range of `length` bytes that has `part` at `at` and 0xEE everywhere else.
MemoryRange<u8> around(i64 length, i64 at, const MemoryRange<u8> part) {
	MemoryRange<u8> made = MemoryRange.allocate<u8>(length);
	made.fill(0xEE);
	made.copyRange(at, part, 0, part.length);
	return made;
}

/// The calls of one cipher object on one text.
class Calls {
	private AEAD cipher;
	private MemoryRange<u8> nonce;
	private MemoryRange<u8> text;
	private MemoryRange<u8> aad;
	private MemoryRange<u8> sealed;

	Calls(AEAD cipher, MemoryRange<u8> nonce, MemoryRange<u8> text, MemoryRange<u8> aad) {
		self.cipher = cipher;
		self.nonce = nonce;
		self.text = text;
		self.aad = aad;
		self.sealed = cipher.seal(nonce, text, aad);
		Console.print(Hex.encode(self.sealed));
	}

	private void check(string what, const MemoryRange<u8> got, const MemoryRange<u8> wanted) {
		if (!ConstantTime.equals(got, wanted)) {
			Console.print(f"wrong: {what}");
		}
	}

	/// Puts each argument at every place of the range that gets the result.
	void overlaps() {
		i64 room = self.sealed.length + 32;
		for (i64 at = 0; at + self.nonce.length <= room; at += 1) {
			MemoryRange<u8> out = around(room, at, self.nonce);
			self.cipher.sealInto(out.subrange(at, self.nonce.length), self.text, self.aad, out);
			self.check(f"sealInto, nonce at {at}", out.sliceTo(self.sealed.length), self.sealed);
			out = around(room, at, self.nonce);
			self.cipher.openInto(out.subrange(at, self.nonce.length), self.sealed, self.aad, out);
			self.check(f"openInto, nonce at {at}", out.sliceTo(self.text.length), self.text);
		}
		for (i64 at = 0; at + self.aad.length <= room; at += 1) {
			MemoryRange<u8> out = around(room, at, self.aad);
			self.cipher.sealInto(self.nonce, self.text, out.subrange(at, self.aad.length), out);
			self.check(f"sealInto, additional data at {at}", out.sliceTo(self.sealed.length), self.sealed);
			out = around(room, at, self.aad);
			self.cipher.openInto(self.nonce, self.sealed, out.subrange(at, self.aad.length), out);
			self.check(f"openInto, additional data at {at}", out.sliceTo(self.text.length), self.text);
		}
		for (i64 at = 0; at + self.sealed.length <= room; at += 1) {
			MemoryRange<u8> out = around(room, at, self.text);
			self.cipher.sealInto(self.nonce, out.subrange(at, self.text.length), self.aad, out);
			self.check(f"sealInto, text at {at}", out.sliceTo(self.sealed.length), self.sealed);
			out = around(room, at, self.sealed);
			self.cipher.openInto(self.nonce, out.subrange(at, self.sealed.length), self.aad, out);
			self.check(f"openInto, sealed text at {at}", out.sliceTo(self.text.length), self.text);
		}
		// In place, a part of the text can be the nonce or the additional data.
		for (i64 at = 0; at + self.nonce.length <= self.text.length; at += 1) {
			MemoryRange<u8> buffer = around(self.sealed.length, 0, self.text);
			MemoryRange<u8> part = self.text.subrange(at, self.nonce.length);
			self.cipher.sealInPlace(buffer.subrange(at, self.nonce.length), buffer, buffer.subrange(at, self.nonce.length));
			self.check(f"sealInPlace, nonce and additional data at {at}", buffer, self.cipher.seal(part, self.text, part));
		}
	}

	/// Calls something that has to throw, looks at the range it writes to, and uses the object again.
	private void refused(string what, Function<void()> call, const MemoryRange<u8> out, const MemoryRange<u8> wanted) {
		try {
			call();
			Console.print(f"not refused: {what}");
		} catch (IError e) {
			self.check(f"{what}, what it leaves", out, wanted);
		}
		self.check(f"the call after {what}", self.cipher.seal(self.nonce, self.text, self.aad), self.sealed);
		self.check(f"opening after {what}", self.cipher.open(self.nonce, self.sealed, self.aad), self.text);
	}

	/// Calls with `nonce`, which has no length that the cipher takes.
	void wrongNonce(MemoryRange<u8> nonce) {
		i64 room = self.sealed.length + 8;
		MemoryRange<u8> out = around(room, 0, self.nonce);
		MemoryRange<u8> before = out.clone();
		self.refused(f"sealInto with a nonce of {nonce.length}", () => self.cipher.sealInto(nonce, self.text, self.aad, out), out, before);
		self.refused(f"openInto with a nonce of {nonce.length}", () => self.cipher.openInto(nonce, self.sealed, self.aad, out), out, before);
		MemoryRange<u8> sealed = self.sealed.clone();
		self.refused(f"sealInPlace with a nonce of {nonce.length}", () => self.cipher.sealInPlace(nonce, sealed, self.aad), sealed, self.sealed);
		self.refused(f"openInPlace with a nonce of {nonce.length}", () => self.cipher.openInPlace(nonce, sealed, self.aad), sealed, self.sealed);
	}

	/// Calls with texts and ranges of a wrong length, and with a sealed text that somebody changed.
	void wrongTexts() {
		MemoryRange<u8> empty = MemoryRange.allocate<u8>(0);
		MemoryRange<u8> out = around(self.sealed.length + 8, 0, empty);
		MemoryRange<u8> before = out.clone();
		MemoryRange<u8> longer = around(self.text.length + 1, 0, self.text);
		self.refused("sealInto, a text over the limit", () => self.cipher.sealInto(self.nonce, longer, self.aad, out), out, before);
		self.refused("sealInPlace, a text over the limit", () => self.cipher.sealInPlace(self.nonce, out, self.aad), out, before);
		self.refused("openInto, a text over the limit", () => self.cipher.openInto(self.nonce, before, self.aad, out), out, before);
		self.refused("openInPlace, a text over the limit", () => self.cipher.openInPlace(self.nonce, out, self.aad), out, before);
		self.refused("sealInto without room", () => self.cipher.sealInto(self.nonce, self.text, self.aad, out.sliceTo(self.sealed.length - 1)), out, before);
		self.refused("openInto without room", () => self.cipher.openInto(self.nonce, self.sealed, self.aad, out.sliceTo(self.text.length - 1)), out, before);
		self.refused("openInto, shorter than a tag", () => self.cipher.openInto(self.nonce, self.sealed.sliceTo(15), self.aad, out), out, before);
		self.refused("sealInPlace, shorter than a tag", () => self.cipher.sealInPlace(self.nonce, out.sliceTo(15), self.aad), out, before);
		self.refused("openInPlace, shorter than a tag", () => self.cipher.openInPlace(self.nonce, out.sliceTo(15), self.aad), out, before);
		MemoryRange<u8> changed = self.sealed.clone();
		changed[changed.length - 1] ^= 1;
		MemoryRange<u8> kept = changed.clone();
		self.refused("openInPlace with a wrong tag", () => self.cipher.openInPlace(self.nonce, changed, self.aad), changed, kept);
		// Zeros where the text would be, and nothing behind it.
		before.sliceTo(self.text.length).fill(0);
		self.refused("openInto with a wrong tag", () => self.cipher.openInto(self.nonce, changed, self.aad, out), out, before);
	}
}

void main() {
	MemoryRange<u8> key = Hex.decode(Runtime.arg(2));
	Console.print(refusedSteps(cipherWith(Runtime.arg(1), key), Hex.decode(Runtime.arg(3))));
	Calls calls = Calls(cipherWith(Runtime.arg(1), key), Hex.decode(Runtime.arg(3)), Hex.decode(Runtime.arg(4)), Hex.decode(Runtime.arg(5)));
	calls.overlaps();
	calls.wrongTexts();
	for (i64 i = 6; i < Runtime.args().length; i += 1) {
		calls.wrongNonce(MemoryRange.allocate<u8>(Runtime.arg(i).parseI64() || 0));
	}
	Console.print("done");
}
"""


def xchacha_poly(key: bytes, nonce: bytes, plain: bytes, aad: bytes) -> bytes:
    """draft-irtf-cfrg-xchacha-03: the first 16 bytes of the nonce make another key, which is a block of ChaCha20 without its last addition."""
    block, start = chacha_blocks(key, int.from_bytes(nonce[:4], "little"), nonce[4:16], 1), b"expand 32-byte k" + nonce[:16]
    ends = block[:16] + block[48:]
    words = ((int.from_bytes(ends[i:i + 4], "little") - int.from_bytes(start[i:i + 4], "little")) % 2**32 for i in range(0, 32, 4))
    return chacha_poly(b"".join(word.to_bytes(4, "little") for word in words), bytes(4) + nonce[16:], plain, aad)


class TestCallersRanges(LimitsTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        copy = cls.tmp / "Crypto"
        shutil.copytree(CRYPTO, copy, ignore=shutil.ignore_patterns("build"))
        for name, limit in (("AESGCM", "AESGCM_MAX_PLAINTEXT_BYTES"), ("ChaCha20", "CHACHA_MAX_PLAINTEXT_BYTES")):
            module = copy / f"{name}.btrc"
            text, count = re.subn(rf"(const i64 {limit} = )\d+;", rf"\g<1>{LONGEST};", module.read_text())
            assert count == 1, limit
            module.write_text(text)
        (copy / "Steps.btrc").write_text(STEPS)
        cls.program = cls.build("Ranges", PROGRAM, {"Library.Crypto": copy}, uses="Core")

    def calls(self, name: str, key: bytes, nonce: bytes, model, *wrong: int) -> None:
        arguments = [name, key.hex(), nonce.hex(), TEXT.hex(), AAD.hex(), *map(str, wrong)]
        done = subprocess.run([self.program, *arguments], capture_output=True, text=True, timeout=KILL_AFTER, check=False)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual(done.stdout.splitlines(), ["3", model(key, nonce, TEXT, AAD).hex(), "done"])

    def test_aes_gcm(self) -> None:
        for key, nonce in ((KEY[:16], KEY[:12]), (KEY, KEY[:12]), (KEY, KEY[:16]), (KEY, KEY[:7])):
            with self.subTest(key=len(key), nonce=len(nonce)):
                self.calls("AES-GCM", key, nonce, gcm, 0)

    def test_chacha20_poly1305(self) -> None:
        self.calls("ChaCha20-Poly1305", KEY, KEY[:12], chacha_poly, 0, 11, 13, 24)

    def test_xchacha20_poly1305(self) -> None:
        self.calls("XChaCha20-Poly1305", KEY, KEY[:24], xchacha_poly, 0, 12, 23, 25)


if __name__ == "__main__":
    unittest.main()
