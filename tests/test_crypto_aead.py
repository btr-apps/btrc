"""What only a copy of Library.Crypto shows of its ciphers: a text that is longer than they take, and their steps in a wrong order.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_crypto_aead
"""

from __future__ import annotations

import re
import shutil
import subprocess
import unittest
from pathlib import Path

from test_net_limits import KILL_AFTER, LimitsTestCase

CRYPTO = Path(__file__).resolve().parents[1] / "stdlib" / "Crypto"
# The copy of the package that the program uses allows texts of this length, since no test has memory for the real limits.
LONGEST = 100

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

PROGRAM = """import Library.Crypto.{AEAD, AESGCM, ChaCha20, ConstantTime, Steps};

/// Calls something with a text that is too long, and looks at the range that it writes to and at the next call.
void refused(string what, AEAD cipher, const MemoryRange<u8> nonce, Function<void()> call, const MemoryRange<u8> out) {
	try {
		call();
		Console.print(f"not refused: {what}");
	} catch (IError e) {
		if (!e.message().contains("longer than its counter allows")) {
			Console.print(f"{what}: {e.message()}");
		}
		for (i64 i = 0; i < out.length; i += 1) {
			if (out[i] != 0xEE) {
				Console.print(f"{what} has changed byte {i}");
			}
		}
	}
	MemoryRange<u8> text = MemoryRange.allocate<u8>(LONGEST);
	if (!ConstantTime.equals(cipher.open(nonce, cipher.seal(nonce, text, text), text), text)) {
		Console.print(f"wrong after {what}");
	}
}

void refusals(string name, AEAD cipher, i64 nonceBytes) {
	MemoryRange<u8> nonce = MemoryRange.allocate<u8>(nonceBytes);
	Console.print(f"{name}: {refusedSteps(cipher, nonce)}");
	MemoryRange<u8> longer = MemoryRange.allocate<u8>(LONGEST + 1);
	MemoryRange<u8> sealed = MemoryRange.allocate<u8>(LONGEST + 17);
	MemoryRange<u8> out = MemoryRange.allocate<u8>(LONGEST + 24);
	out.fill(0xEE);
	refused("sealInto", cipher, nonce, () => { cipher.sealInto(nonce, longer, longer, out); }, out);
	refused("sealInPlace", cipher, nonce, () => cipher.sealInPlace(nonce, out, longer), out);
	refused("openInto", cipher, nonce, () => { cipher.openInto(nonce, sealed, longer, out); }, out);
	refused("openInPlace", cipher, nonce, () => { cipher.openInPlace(nonce, out, longer); }, out);
}

void main() {
	MemoryRange<u8> key = MemoryRange.allocate<u8>(32);
	refusals("AES-GCM", AESGCM(key), 12);
	refusals("ChaCha20-Poly1305", ChaCha20Poly1305(key), 12);
	refusals("XChaCha20-Poly1305", XChaCha20Poly1305(key), 24);
}
""".replace("LONGEST", str(LONGEST))


class TestCiphersOfACopy(LimitsTestCase):
    def test_a_text_that_is_too_long_and_steps_in_a_wrong_order_are_refused(self) -> None:
        copy = self.tmp / "Crypto"
        shutil.copytree(CRYPTO, copy, ignore=shutil.ignore_patterns("build"))
        for name, limit in (("AESGCM", "AESGCM_MAX_PLAINTEXT_BYTES"), ("ChaCha20", "CHACHA_MAX_PLAINTEXT_BYTES")):
            module = copy / f"{name}.btrc"
            text, count = re.subn(rf"(const i64 {limit} = )\d+;", rf"\g<1>{LONGEST};", module.read_text())
            self.assertEqual(count, 1, limit)
            module.write_text(text)
        (copy / "Steps.btrc").write_text(STEPS)
        program = self.build("Copied", PROGRAM, {"Library.Crypto": copy}, uses="Core")
        done = subprocess.run([program], capture_output=True, text=True, timeout=KILL_AFTER, check=False)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual(done.stdout.splitlines(), ["AES-GCM: 3", "ChaCha20-Poly1305: 3", "XChaCha20-Poly1305: 3"])


if __name__ == "__main__":
    unittest.main()
