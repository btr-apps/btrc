"""RSA: the sizes it takes, that a message is hidden before a secret meets it, and that no wrong signature leaves.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_crypto_rsa
"""

from __future__ import annotations

import random
import shutil
import unittest
from pathlib import Path

from btrc.build import build
from manifests import manifest
from rsa_oracle import E, RSAKey, pkcs1_signature, prime, rsa_key
from test_build import run_program
from test_stdlib_crypto_scripting import ROOT, _SharedStoreTestCase

# A module of its own in a copy of the package, since what it looks at is no one else's business.
PROBE = """import Library.Core.Bytes.Hex;
import Library.Crypto.{BigInt, Limbs, RSA};

public class SigningProbe {
	/// What two signatures of the same message raise to `d - 1`, the signature by each way, and what comes of a raised number with one wrong bit.
	public static Vector<string> look(BigInt message, BigInt n, BigInt e, BigInt d, BigInt p, BigInt q, BigInt dP, BigInt dQ, BigInt qInv) {
		RSAPrimes? primes = RSAPrimes.of(n, p, q, dP, dQ, qInv);
		RSASigning one = RSASigning(message, n, e);
		RSASigning two = RSASigning(message, n, e);
		if (primes == null) {
			throw StateError("the primes don't fit");
		}
		MemoryRange<u64> exponent = (d - BigInt.one()).toLimbs(n.wideCount);
		Vector<string> out = [SigningProbe.shown(BigInt.fromLimbs(one.hidden)), SigningProbe.shown(BigInt.fromLimbs(two.hidden))];
		out.push(SigningProbe.shown(one.finish(one.raise(exponent))));
		out.push(SigningProbe.shown(two.finish(primes.raise(two.hidden))));
		MemoryRange<u64> wrong = primes.raise(one.hidden);
		wrong[3] ^= 1 << 17;
		out.push(SigningProbe.shown(one.finish(wrong)));
		out.push(SigningProbe.shown(one.finish(two.raise(exponent))));
		return out;
	}

	private static string shown(BigInt? signature) {
		return signature == null ? "refused" : Hex.encode(signature.toBigEndian(256));
	}
}
"""


def number(value: int) -> str:
    return f'BigInt.fromHex("{value:x}")'


def private(key: RSAKey, **changed: int) -> str:
    said = {"n": key.n, "e": E, "d": key.d} | changed
    return f"RSAPrivateKey({', '.join(map(number, said.values()))})"


class TestRSA(_SharedStoreTestCase):
    def test_the_smallest_modulus_has_2048_bits(self) -> None:
        pick = random.Random(3)
        p, q = prime(pick, 1024), prime(pick, 1023)
        short, right = RSAKey(p * q, pow(E, -1, (p - 1) * (q - 1)), p, q, 0, 0, 0), rsa_key()
        self.assertEqual((short.n.bit_length(), right.n.bit_length()), (2047, 2048))
        makes = [private(short), f"RSAPublicKey({number(short.n)}, {number(E)})", f'RSAPublicKey.fromHex("{rsa_key(1024).n:x}", "10001")',
                 private(right, d=right.d - 1), private(right, d=right.n + 2), private(right, e=65536)]
        tries = "".join(f"\ttry {{\n\t\tConsole.print(({each}).modulusBytes);\n\t}} catch (InvalidKeyError error) {{\n\t\tConsole.print(error.message());\n\t}}\n"
                        for each in (*makes, private(right), f"RSAPublicKey({number(right.n)}, {number(E)})"))
        size = "RSA modulus must be an odd integer between 2048 and 16384 bits"
        exponent = "RSA private exponent must be an odd integer with 1 <= d < n"
        self.assertEqual(self._run(["Library.Core", "Library.Crypto"], f"import Library.Crypto.{{BigInt, Errors, RSA}};\n\nvoid main() {{\n{tries}}}\n"),
                         [size, size, size, exponent, exponent, "RSA public exponent must be an odd integer with 3 <= e < n", "256", "256"])

    def test_no_signature_leaves_that_the_public_key_refuses(self) -> None:
        key, other = rsa_key(), rsa_key(2048, 9)
        lines = self._run(["Library.Core", "Library.Crypto"], f"""import Library.Core.Bytes.Hex;
import Library.Crypto.{{BigInt, Errors, RSA}};

string signed(RSAPrivateKey key) {{
	try {{
		return Hex.encode(RSA.signPKCS1v15(key, "message".toBytes()));
	}} catch (InvalidKeyError error) {{
		return error.message();
	}}
}}

void main() {{
	Console.print(signed({private(key)}));
	Console.print(signed({private(key, d=key.d ^ 2)}));
	Console.print(signed(RSAPrivateKey.fromCRT({', '.join(map(number, (key.n, E, other.d % key.n | 1, *key[2:])))})));
	Console.print(signed(RSAPrivateKey.fromCRT({', '.join(map(number, (key.n, E, other.d % key.n | 1, key.p, key.q, key.dP ^ 2, key.dQ, key.qInv)))})));
}}
""")
        signature, refused = pkcs1_signature(key, b"message"), "RSA private exponent doesn't belong to the public key"
        self.assertEqual(lines, [signature, refused, signature, refused])

    def test_a_secret_meets_only_random_numbers(self) -> None:
        key, folder = rsa_key(), Path(self._tmp.name) / "blinded"
        crypto = shutil.copytree(ROOT / "stdlib/Crypto", folder / "Crypto", ignore=shutil.ignore_patterns("build"))
        (crypto / "SigningProbe.btrc").write_text(PROBE)
        package = folder / "Blinded"
        package.mkdir()
        (package / "btrc.toml").write_text(manifest(package.name, "Library.Core", folders={"Library.Crypto": crypto}))
        message = int.from_bytes(b"\1" + b"message" * 36, "big")
        (package / "Main.btrc").write_text(f"""import Library.Crypto.{{BigInt, SigningProbe}};

void main() {{
	for line in SigningProbe.look({', '.join(map(number, (message, key.n, E, *key[1:])))}) {{
		Console.print(line);
	}}
}}
""")
        made = build(package, self._store, jobs=4)
        self.assertEqual(made.diagnostics, [])
        one, two, *signatures = run_program(made.executable, 60, check=True).stdout.splitlines()
        signature = f"{pow(message, key.d, key.n):x}"
        self.assertEqual([each.lstrip("0") for each in signatures], [signature, signature, "refused", "refused"])
        # Each is the message times some r^e, and no two have the same r.
        hidden = [int(each, 16) for each in (one, two)]
        self.assertEqual(len({message, *hidden}), 3)
        for each in hidden:
            self.assertLess(each, key.n)
            self.assertGreater(each.bit_length(), 1900)


if __name__ == "__main__":
    unittest.main()
