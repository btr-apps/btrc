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

    def test_the_parameters_of_a_pss_key_are_there_once_and_in_their_order(self) -> None:
        def der(tag: int, *parts: bytes) -> bytes:
            content = b"".join(parts)
            return bytes([tag, *([len(content)] if len(content) < 128 else [0x81, len(content)])]) + content

        def digest(last: int) -> bytes:  # SHA-256, SHA-384 and SHA-512 are 2.16.840.1.101.3.4.2.1 to .3
            return der(0x30, der(6, bytes([0x60, 0x86, 0x48, 1, 0x65, 3, 4, 2, last])))

        def mask(last: int) -> bytes:
            return der(0xA1, der(0x30, der(6, bytes.fromhex("2a864886f70d010108")), digest(last)))

        def pss(*fields: bytes) -> str:
            return der(0x30, der(6, bytes.fromhex("2a864886f70d01010a")), der(0x30, *fields)).hex()

        first, second, salt, trailer = der(0xA0, digest(1)), mask(1), der(0xA2, der(2, b"\x20")), der(0xA3, der(2, b"\1"))
        right = [pss(first, second, salt), pss(first, second, salt, trailer), pss(der(0xA0, digest(2)), mask(2), der(0xA2, der(2, b"\x30"))),
                 pss(der(0xA0, digest(3)), mask(3), der(0xA2, der(2, b"\x40")))]
        wrong = [pss(second, first, salt), pss(first, first, second, salt), pss(first, second, salt, salt), pss(first, second, trailer, salt),
                 pss(first, second, salt, trailer, trailer), pss(first, second, salt, der(0xA4, der(2, b"\1"))), pss(first, second, salt, der(0x82, b"\x20")),
                 pss(first, second, der(0xA2, der(2, b"\x20"), der(2, b"\x20"))), pss(first, second, der(0xA2)), pss(first, mask(2), salt),
                 pss(first, second, salt, der(0xA3, der(2, b"\2"))), pss(first, salt), pss(second, salt)]
        lines = self._run(["Library.Core", "Library.Crypto"], f"""import Library.Core.Bytes.Hex;
import Library.Crypto.{{ASN1, Errors, X509Key}};

void main() {{
	for text in "{' '.join(right + wrong)}".split(" ") {{
		try {{
			var (algorithm, salt) = parseX509SignatureAlgorithm(ASN1.parseExact(Hex.decode(text)));
			Console.print(f"{{algorithm}} {{salt}}");
		}} catch (FormatError error) {{
			Console.print("refused");
		}}
	}}
}}
""")
        named = [f"X509SignatureAlgorithm.RsaPssSha{size}" for size in ("256 32", "256 32", "384 48", "512 64")]
        self.assertEqual(lines, named + ["refused"] * len(wrong))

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
        key = rsa_key()
        broken = '''import Library.Crypto.Errors;

void fillPlatformRandom(MemoryRange<u8> out) {
	throw RandomSourceError("no random numbers");
}
'''
        lines = self.with_crypto("NoRandom", dict.fromkeys(("RandomApple.btrc", "RandomLinux.btrc", "RandomWindows.btrc"), broken), f"""import Library.Crypto.{{BigInt, Digest, Errors, RSA, X509Key}};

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
		Console.print(tried(() => RSA.signPKCS1v15(each, message, HashAlgorithm.SHA512)));
		Console.print(tried(() => RSA.signPSS(each, message)));
		Console.print(tried(() => RSA.signPSS(each, message, salt = MemoryRange.allocate<u8>(32))));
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
