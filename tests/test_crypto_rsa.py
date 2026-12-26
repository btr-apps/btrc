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
		i64 width = n.wideCount;
		RSASigning one = RSASigning(message.toLimbs(width), n.toLimbs(width), e.toLimbs(width));
		RSASigning two = RSASigning(message.toLimbs(width), n.toLimbs(width), e.toLimbs(width));
		if (primes == null) {
			throw StateError("the primes don't fit");
		}
		i64 half = p.wideCount;
		MemoryRange<u64> forP = (dP - BigInt.one()).toLimbs(half);
		MemoryRange<u64> forQ = (dQ - BigInt.one()).toLimbs(half);
		MemoryRange<u64> exponent = (d - BigInt.one()).toLimbs(width);
		Vector<string> out = [SigningProbe.shown(BigInt.fromLimbs(one.hidden)), SigningProbe.shown(BigInt.fromLimbs(two.hidden))];
		out.push(SigningProbe.shown(one.finish(one.raise(exponent))));
		out.push(SigningProbe.shown(two.finish(RSAPrimes.raised(two.hidden, p.toLimbs(half), q.toLimbs(half), forP, forQ, qInv.toLimbs(half)))));
		MemoryRange<u64> wrong = RSAPrimes.raised(one.hidden, p.toLimbs(half), q.toLimbs(half), forP, forQ, qInv.toLimbs(half));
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

    def with_crypto(self, name: str, changed: dict[str, str], program: str) -> list[str]:
        """What a program prints that uses a copy of the package in which some modules are others."""
        folder = Path(self._tmp.name) / name
        crypto = shutil.copytree(ROOT / "stdlib/Crypto", folder / "Crypto", ignore=shutil.ignore_patterns("build"))
        for module, text in changed.items():
            (crypto / module).write_text(text)
        package = folder / name
        package.mkdir()
        (package / "btrc.toml").write_text(manifest(name, "Library.Core", folders={"Library.Crypto": crypto}))
        (package / "Main.btrc").write_text(program)
        made = build(package, self._store, jobs=4)
        self.assertEqual(made.diagnostics, [])
        return run_program(made.executable, 60, check=True).stdout.splitlines()

    def test_nothing_is_signed_without_random_numbers(self) -> None:
        key, source = rsa_key(), (ROOT / "stdlib/Crypto/SystemRandom.btrc").read_text()
        [asked] = [line for line in source.splitlines() if "fillPlatformRandom(out)" in line]
        broken = source.replace(asked, '\t\tthrow RandomSourceError("no random numbers");').replace("import Library.Crypto.RandomBackend;", "import Library.Crypto.Errors;")
        lines = self.with_crypto("NoRandom", {"SystemRandom.btrc": broken}, f"""import Library.Crypto.{{BigInt, Digest, Errors, RSA, X509Key}};

string tried(Function<MemoryRange<u8>()> sign) {{
	try {{
		return f"signed {{sign().length}} bytes";
	}} catch (RandomSourceError error) {{
		return error.message();
	}}
}}

void main() {{
	RSAPrivateKey plain = {private(key)};
	MemoryRange<u8> message = "message".toBytes();
	for each in [plain, RSAPrivateKey.fromCRT({', '.join(map(number, (key.n, E, *key[1:])))})] {{
		Console.print(tried(() => RSA.signPKCS1v15(each, message)));
		Console.print(tried(() => RSA.signPKCS1v15WithHash(each, HashAlgorithm.SHA512, message)));
		Console.print(tried(() => RSA.signPSS(each, message)));
		Console.print(tried(() => RSA.signPSSWithSalt(each, message, MemoryRange.allocate<u8>(32))));
		X509PrivateKey certified = X509PrivateKey.fromRSA(each);
		Console.print(tried(() => certified.sign(X509SignatureAlgorithm.RsaPkcs1Sha256, message)));
		Console.print(tried(() => certified.sign(X509SignatureAlgorithm.RsaPssSha256, message)));
	}}
}}
""")
        self.assertEqual(lines, ["no random numbers"] * 12)

    def test_a_secret_meets_only_random_numbers(self) -> None:
        key, message = rsa_key(), int.from_bytes(b"\1" + b"message" * 36, "big")
        one, two, *signatures = self.with_crypto("Blinded", {"SigningProbe.btrc": PROBE}, f"""import Library.Crypto.{{BigInt, SigningProbe}};

void main() {{
	for line in SigningProbe.look({', '.join(map(number, (message, key.n, E, *key[1:])))}) {{
		Console.print(line);
	}}
}}
""")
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
