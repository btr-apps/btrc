"""Secrets decide no branch in `Library.Crypto`: clang's counters say how often each branch of the generated C ran, for one secret and another.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_crypto_branches
"""

from __future__ import annotations

import base64
import os
import random
import re
import subprocess
import unittest
from pathlib import Path

import real_headers
from btrc.build import build
from rsa_oracle import rsa_key
from test_stdlib_crypto_scripting import _SharedStoreTestCase
from manifests import here, manifest

# Non-canonical keys of Wycheproof's x25519_test.json that give a usable secret (tcId 87, 90, 91 and 99): RFC 7748 reduces them and ignores the top bit.
X25519_NON_CANONICAL = [
    ("ef" + "ff" * 30 + "7f", "0016b62af5cabde8c40938ebf2108e05d27fa0533ed85d70015ad4ad39762d54",
     "b4d10e832714972f96bd3382e4d082a21a8333a16315b3ffb536061d2482360d"),
    ("ff" * 31 + "7f", "98c2b08cbac14e15953154e3b558d42bb1268a365b0ef2f22725129d8ac5cb7f",
     "9c034fcd8d3bf69964958c0105161fcb5d1ea5b8f8abb371491e42a7684c2322"),
    ("02" + "00" * 30 + "80", "c0697b6f05e0f3433b44ea352f20508eb0623098a7770853af5ca09727340c4e",
     "ed18b06da512cab63f22d2d51d77d99facd3c4502e4abf4e97b094c20a9ddf10"),
    ("ff" * 32, "c85f08e60c845f82099141a66dc4583d2b1040462c544d33d0453b20b1a6377e",
     "e9db74bc88d0d9bf046ddd13f943bccbe6dbb47d49323f8dfeedc4a694991a3c"),
]

# RFC 5903, section 8.1: the public point of the private key r.
ECDH_GR = "04d12dfb5289c8d4f81208b70270398c342296970a0bccb74c736fc7554494bf6356fbf3ca366cc23e8157854c13c58d6aac23f046ada30f8353e74f33039872ab"

# The base point of P-384 (SEC 2), as a peer's key.
P384_G = (
    "04aa87ca22be8b05378eb1c71ef320ad746e1d3b628ba79b9859f741e082542a385502f25dbf55296c3a545e3872760ab7"
    "3617de4a96262c6f5d9e98bf9292dc29f8f41dbd289a147ce9da3113b5f0b8c00a60b1ce1d7e819d7a431d7c90ea0e5f")

# One operation on a secret, named by the first argument; the secrets are the arguments after it.
SECRET_OPERATIONS = """import Library.Core.Memory.Runtime;
import Library.Core.Bytes.Hex;
import Library.Core.Text.SecretText;
import Library.Crypto.{AESGCM, BigInt, ChaCha20, ConstantTime, Digest, Ed25519, Errors, HKDF, HMAC, KeyPair, MLKEM, NISTCurve, Poly1305, RSA};
import Library.Crypto.{PBKDF2, SecretStream, SHA3, X25519, X509Key};
import Library.Net.TLSKeySchedule;

/// Around the blocks of the ciphers and hashes, and more than one batch of blocks.
Vector<i64> lengths() {
	return [0, 1, 15, 16, 17, 63, 64, 65, 129, 1000, 3000];
}

MemoryRange<u8> secret(i64 index) {
	return Hex.decode(Runtime.arg(index));
}

BigInt number(i64 index) {
	return BigInt.fromHex(Runtime.arg(index));
}

MemoryRange<u8> seal(bool aes, MemoryRange<u8> key, MemoryRange<u8> text) {
	MemoryRange<u8> nonce = MemoryRange.allocate<u8>(12);
	return aes ? AESGCM(key).seal(nonce, text, nonce) : ChaCha20Poly1305(key).seal(nonce, text, nonce);
}

MemoryRange<u8> push(MemoryRange<u8> key, MemoryRange<u8> text) {
	SecretStreamPush stream = SecretStreamPush.initWithHeader(key, MemoryRange.allocate<u8>(24));
	try {
		return stream.push(text, text.subrange(0, 0));
	} finally {
		stream.close();
	}
}

/// Opens what was sealed after changing one byte of its tag.
MemoryRange<u8> refuse(bool aes, MemoryRange<u8> key, MemoryRange<u8> text, i64 changed) {
	MemoryRange<u8> nonce = MemoryRange.allocate<u8>(12);
	MemoryRange<u8> sealed = seal(aes, key, text);
	i64 at = text.length + changed;
	sealed[at] ^= 1;
	try {
		return aes ? AESGCM(key).open(nonce, sealed, nonce) : ChaCha20Poly1305(key).open(nonce, sealed, nonce);
	} catch (AuthenticationError e) {
		return "refused".toBytes();
	}
}

/// The same with a frame of a stream, whose tag has the last 16 bytes.
MemoryRange<u8> refuseFrame(MemoryRange<u8> key, MemoryRange<u8> text, i64 changed) {
	MemoryRange<u8> frame = push(key, text);
	frame[frame.length - 16 + changed] ^= 1;
	SecretStreamPull stream = SecretStreamPull.init(key, MemoryRange.allocate<u8>(24));
	try {
		var (opened, _) = stream.pull(frame, text.subrange(0, 0));
		return opened;
	} catch (AuthenticationError e) {
		return "refused".toBytes();
	} finally {
		stream.close();
	}
}

/// Compares two secrets of 32 bytes and the tags of a text, after changing one byte of what it compares with.
void compare(MemoryRange<u8> key, MemoryRange<u8> text, i64 changed) {
	MemoryRange<u8> other = key.clone();
	other[changed] ^= 1;
	MemoryRange<u8> mac = HMAC.compute(HashAlgorithm.SHA256, key, text);
	mac[changed] ^= 1;
	MemoryRange<u8> tag = Poly1305.compute(key, text);
	tag[changed & 15] ^= 1;
	Console.print(f"{ConstantTime.equals(key, other)} {SecretText(key) == SecretText(other)} {HMAC.verify(HashAlgorithm.SHA256, key, text, mac)} {Poly1305.verify(key, text, tag)}");
}

/// Refuses the last message of TLS's handshake, in which one byte is wrong, as the handshake does. Both sides make it from a secret.
MemoryRange<u8> finished(MemoryRange<u8> trafficSecret, MemoryRange<u8> transcriptHash, i64 changed) {
	MemoryRange<u8> expected = TLSKeySchedule.computeFinishedVerifyData(HashAlgorithm.SHA256, trafficSecret, transcriptHash);
	MemoryRange<u8> received = expected.clone();
	received[changed] ^= 1;
	return (ConstantTime.equals(received, expected) ? "taken" : "refused").toBytes();
}

MemoryRange<u8> run(string operation) {
	MemoryRange<u8> message = "message".toBytes();
	MemoryRange<u8> digest = MemoryRange.allocate<u8>(48);
	digest.fill(0x5a);
	if (operation == "x25519-key") {
		return X25519.publicKey(secret(2));
	}
	if (operation == "x25519") {
		return X25519.scalarMult(secret(2), secret(3));
	}
	if (operation == "ed25519-key") {
		return Ed25519.publicKeyFromSeed(secret(2));
	}
	if (operation == "ed25519-sign") {
		return Ed25519.sign(secret(2), message);
	}
	if (operation == "p256-key") {
		return NISTCurve.p256().publicKey(secret(2));
	}
	if (operation == "p256-ecdh") {
		return NISTCurve.p256().sharedSecret(secret(2), secret(3));
	}
	if (operation == "p256-sign") {
		return NISTCurve.p256().signHash(secret(2), digest.subrange(0, 32));
	}
	if (operation == "p384-key") {
		return NISTCurve.p384().publicKey(secret(2));
	}
	if (operation == "p384-ecdh") {
		return NISTCurve.p384().sharedSecret(secret(2), secret(3));
	}
	if (operation == "p384-sign") {
		return NISTCurve.p384().signHash(secret(2), digest);
	}
	if (operation == "aes" || operation == "chacha" || operation == "stream") {
		for length in lengths() {
			Console.print(Hex.encode(operation == "stream" ? push(secret(2), secret(3).subrange(0, length)) : seal(operation == "aes", secret(2), secret(3).subrange(0, length))));
		}
		return message;
	}
	if (operation == "aes-refused" || operation == "chacha-refused") {
		return refuse(operation == "aes-refused", secret(2), secret(3), i64(secret(4)[0]));
	}
	if (operation == "stream-refused") {
		return refuseFrame(secret(2), secret(3), i64(secret(4)[0]));
	}
	if (operation == "compare") {
		compare(secret(2), secret(3), i64(secret(4)[0]));
		return message;
	}
	if (operation == "finished") {
		return finished(secret(2), digest.subrange(0, 32), i64(secret(3)[0]));
	}
	if (operation == "password") {
		return PBKDF2.deriveKey(HashAlgorithm.SHA256, secret(2), digest, 3, 40);
	}
	if (operation == "macs") {
		for algorithm in [HashAlgorithm.SHA256, HashAlgorithm.SHA384, HashAlgorithm.SHA512] {
			for length in lengths() {
				MemoryRange<u8> key = secret(2).subrange(0, length);
				Console.print(Hex.encode(hashWith(algorithm, key)));
				Console.print(Hex.encode(HMAC.compute(algorithm, key, secret(3))));
				Console.print(Hex.encode(HMAC.compute(algorithm, secret(2), secret(3).subrange(0, length))));
				Console.print(Hex.encode(HKDF.deriveKey(algorithm, key, digest, message, 100)));
			}
		}
		return message;
	}
	if (operation == "pem") {
		return X509PrivateKey.parsePEM(secret(2)).sign(X509SignatureAlgorithm.Ed25519, message);
	}
	if (operation == "rsa-d") {
		return RSA.signPKCS1v15(RSAPrivateKey(number(2), number(3), number(4)), message);
	}
	if (operation == "rsa-crt") {
		return RSA.signPKCS1v15(RSAPrivateKey.fromCRT(number(2), number(3), number(4), number(5), number(6), number(7), number(8), number(9)), message);
	}
	if (operation == "sha3") {
		for length in lengths() {
			MemoryRange<u8> part = secret(2).subrange(0, length);
			Console.print(Hex.encode(SHA3_256.hash(part)));
			Console.print(Hex.encode(SHA3_512.hash(part)));
			Console.print(Hex.encode(SHAKE128.xof(part, 73)));
			Console.print(Hex.encode(SHAKE256.xof(part, 137)));
		}
		return message;
	}
	if (operation == "mlkem-encaps") {
		KeyPair kp = MLKEM768.keyGenFromSeeds(secret(2), secret(3));
		var (ct, ss) = MLKEM768.encapsulateWithRandomness(kp.publicKey, secret(4));
		Console.print(Hex.encode(ct));
		kp.wipe();
		return ss;
	}
	if (operation == "mlkem-decaps") {
		KeyPair kp = MLKEM768.keyGenFromSeeds(secret(2), secret(3));
		var (ct, _) = MLKEM768.encapsulateWithRandomness(kp.publicKey, secret(4));
		ct[0] ^= secret(5)[0];
		MemoryRange<u8> dk = kp.secretKey;
		try {
			return MLKEM768.decapsulate(dk, ct);
		} finally {
			dk.wipe();
			kp.wipe();
		}
	}
	throw InvalidArgumentError(f"no operation {operation}");
}

void main() {
	Console.print(Hex.encode(run(Runtime.arg(1))));
}
"""


class TestNoBranchOnSecrets(_SharedStoreTestCase):
    """Runs one operation with two secrets and compares how often each branch of the generated C ran, as clang's counters say."""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        clang = real_headers.c_compiler("clang")
        version = clang and re.search(r"clang version ([0-9.]+)", subprocess.run([clang, "--version"], capture_output=True, text=True, check=True).stdout)
        # Another version's can't read what the program counted.
        given = os.environ.get("BTRC_LLVM_PROFDATA")
        tools = [given] if given else sorted(Path("/nix/store").glob(f"*-llvm-{version[1]}/bin/llvm-profdata")) if version else []
        if not clang or not tools:
            cls.tearDownClass()
            raise real_headers.missing(cls.__name__, "clang with the llvm-profdata of its version")
        cls._profdata, folder = str(tools[0]), Path(cls._tmp.name) / "SecretOperations"
        folder.mkdir()
        (folder / "btrc.toml").write_text(manifest("SecretOperations", "Library.Core", "Library.Crypto", "Library.Net"))
        (folder / "Main.btrc").write_text(SECRET_OPERATIONS)
        made = build(folder, cls._store, jobs=4)
        if made.diagnostics:
            raise AssertionError("\n".join(made.diagnostics))
        cls._counted = str(folder / "counted")
        compiled = subprocess.run([clang, "-std=c11", "-D_GNU_SOURCE", "-O1", "-w", "-fprofile-instr-generate", "-o", cls._counted,
                                   *map(str, (folder / "build" / here()).rglob("*.c")), "-lm"], capture_output=True, text=True, check=False)
        if compiled.returncode:
            raise AssertionError(compiled.stderr)

    def counts(self, operation: str, secrets: tuple[str, ...]) -> tuple[str, dict[str, str]]:
        """What the operation printed, and each function's counters."""
        raw, merged = Path(self._tmp.name) / "run.profraw", Path(self._tmp.name) / "run.profdata"
        done = subprocess.run([self._counted, operation, *secrets], env={**os.environ, "LLVM_PROFILE_FILE": str(raw)}, capture_output=True, text=True, check=True)
        subprocess.run([self._profdata, "merge", raw, "-o", merged], check=True)
        shown = subprocess.run([self._profdata, "show", "--all-functions", "--counts", merged], capture_output=True, text=True, check=True).stdout
        found = dict(re.findall(r"^  (\S+):\n    Hash: .*\n    Counters: .*\n    Function count: (.*(?:\n    Block counts: .*)?)", shown, re.M))
        self.assertGreater(len(found), 100)
        # A copy picks its direction from the two addresses, which differ from run to run.
        return done.stdout, {name: n for name, n in found.items() if "tryCopyRange" not in name}

    def same_branches(self, operation: str, first: tuple[str, ...], second: tuple[str, ...], same_result: bool = False) -> None:
        (out1, one), (out2, two) = self.counts(operation, first), self.counts(operation, second)
        self.assertEqual(out1 == out2, same_result)
        self.assertEqual({name: (n, two.get(name)) for name, n in one.items() if two.get(name) != n}, {}, operation)

    # The first secret of each curve has many leading zero bytes, which arithmetic that drops them gives away.
    def secrets(self, small: str) -> tuple[str, list[str]]:
        """`small`, and others of its length to compare it with."""
        pick = random.Random(small)
        return small, ["7d" * (len(small) // 2), *("5" + pick.randbytes(len(small) // 2).hex()[1:] for _ in range(3))]

    def test_x25519_and_ed25519(self) -> None:
        small, others = self.secrets("00" * 8 + "11" * 16 + "00" * 8)
        peer = X25519_NON_CANONICAL[0][0]
        for other in others:
            self.same_branches("x25519-key", (small,), (other,))
            self.same_branches("x25519", (small, peer), (other, peer))
            self.same_branches("ed25519-key", (small,), (other,))
            self.same_branches("ed25519-sign", (small,), (other,))

    def test_p256_and_p384(self) -> None:
        for name, length, peer in (("p256", 32, ECDH_GR), ("p384", 48, P384_G)):
            small, others = self.secrets("00" * (length - 1) + "03")
            for other in others:
                self.same_branches(f"{name}-key", (small,), (other,))
                self.same_branches(f"{name}-ecdh", (small, peer), (other, peer))
                self.same_branches(f"{name}-sign", (small,), (other,))

    def test_ciphers_and_macs(self) -> None:
        pick = random.Random(6)
        for operation, key_bytes in (("aes", 16), ("aes", 32), ("chacha", 32), ("stream", 32), ("macs", 3000)):
            one, two = [(pick.randbytes(key_bytes).hex(), pick.randbytes(3000).hex()) for _ in range(2)]
            self.same_branches(operation, one, two)
            self.same_branches(operation, one, ("00" * key_bytes, "00" * 3000))
            if operation in ("aes", "chacha"):
                for changed in ("01", "08", "0f"):
                    self.same_branches(f"{operation}-refused", (*one, "00"), (*two, changed), same_result=True)

    def test_a_password_and_the_end_of_a_handshake(self) -> None:
        pick = random.Random(8)
        for length in (12, 64, 100):  # above 64 bytes HMAC takes the password's hash
            self.same_branches("password", (pick.randbytes(length).hex(),), (pick.randbytes(length).hex(),))
        for changed in ("01", "1f"):
            self.same_branches("finished", (pick.randbytes(32).hex(), "00"), (pick.randbytes(32).hex(), changed), same_result=True)

    def test_comparisons(self) -> None:
        pick = random.Random(13)
        for changed in ("01", "0f", "10", "1f"):
            self.same_branches("compare", (*(key := (pick.randbytes(32).hex(), pick.randbytes(100).hex())), "00"), (*key, changed), same_result=True)

    def test_a_private_key_in_pem(self) -> None:
        def pem(seed: bytes) -> str:
            body = base64.b64encode(bytes.fromhex("302e020100300506032b657004220420") + seed).decode()
            return f"-----BEGIN PRIVATE KEY-----\n{body}\n-----END PRIVATE KEY-----\n".encode().hex()
        pick = random.Random(7)
        for seed in (bytes(range(200, 232)), *(pick.randbytes(32) for _ in range(3))):
            self.same_branches("pem", (pem(bytes(32)),), (pem(seed),))

    def test_rsa(self) -> None:
        for bits in (2048, 3072):
            p, q = rsa_key(bits)[2:4]
            size = p.bit_length() // 4
            order = (p - 1) * (q - 1) // 2
            d = pow(65537, -1, order)
            public = (f"{p * q:0{2 * size}x}", "010001")

            def key(p: int, q: int, public: tuple[str, ...] = public, d: int = d, size: int = size) -> tuple[str, ...]:
                return (*public, f"{d:0{2 * size}x}", *(f"{x:0{size}x}" for x in (p, q, d % (p - 1), d % (q - 1), pow(q, -1, p))))
            with self.subTest(bits=4 * size):
                self.same_branches("rsa-crt", key(p, q), key(q, p), same_result=True)
                self.same_branches("rsa-d", (*public, f"{d:0{2 * size}x}"), (*public, f"{d + order:0{2 * size}x}"), same_result=True)

    def test_sha3_and_mlkem768(self) -> None:
        pick = random.Random(9)
        one, two = pick.randbytes(3000).hex(), pick.randbytes(3000).hex()
        self.same_branches("sha3", (one,), (two,))
        self.same_branches("sha3", (one,), ("00" * 3000,))
        d, z = bytes(range(32)).hex(), bytes(range(32, 64)).hex()
        m1, m2 = "00" * 32, pick.randbytes(32).hex()
        self.same_branches("mlkem-encaps", (d, z, m1), (d, z, m2))
        self.same_branches("mlkem-decaps", (d, z, m1, "00"), (d, z, m1, "01"))
        self.same_branches("mlkem-decaps", (d, z, m2, "00"), (d, z, m2, "01"))


if __name__ == "__main__":
    unittest.main()
