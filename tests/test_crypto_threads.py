"""Threads that sign with the same private keys at the same time, and one of them loses the last reference to a key.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_crypto_threads
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from rsa_oracle import E, rsa_key
from shared_tools import thread_sanitizer
from test_crypto_rsa import number, private
from test_stdlib_crypto_scripting import _SharedStoreTestCase

THREADS, FEWER = 16, 4  # with the primes of the RSA key, and without them, which takes four times as long
KEY = rsa_key()

PROGRAM = f"""import Library.Core.Bytes.Hex;
import Library.Core.Concurrency.{{Atomic, JobQueue, Task}};
import Library.Core.Time.{{Clock, Duration}};
import Library.Crypto.{{ASN1, BigInt, Ed25519, KeyPair, NISTCurve, RSA, SystemRandom, X509Key}};

/// The public keys as text, which any number of threads can read.
struct PublicKeys {{
	const string p256;
	const string p384;
	const string ed25519;
}}

@send i64 oneIf(bool isRight) {{
	return isRight ? 1 : 0;
}}

/// How many signatures of a message are right.
@send i64 signAll(string text, PublicKeys known, X509PrivateKey rsa, X509PrivateKey p256, X509PrivateKey p384, X509PrivateKey ed25519) {{
	const MemoryRange<u8> message = text.toBytes();
	RSAPublicKey modulus = RSAPublicKey.fromHex("{KEY.n:x}", "{E:x}");
	i64 right = oneIf(RSA.verifyPSS(modulus, message, rsa.sign(X509SignatureAlgorithm.RsaPssSha256, message)));
	right += oneIf(RSA.verifyPKCS1v15(modulus, message, rsa.sign(X509SignatureAlgorithm.RsaPkcs1Sha256, message)));
	const MemoryRange<u8> short = ASN1.decodeECDSASignature(p256.sign(X509SignatureAlgorithm.EcdsaSha256, message), 32);
	right += oneIf(NISTCurve.p256().verify(Hex.decode(known.p256), message, short));
	const MemoryRange<u8> long = ASN1.decodeECDSASignature(p384.sign(X509SignatureAlgorithm.EcdsaSha384, message), 48);
	right += oneIf(NISTCurve.p384().verify(Hex.decode(known.p384), message, long));
	right += oneIf(Ed25519.verify(Hex.decode(known.ed25519), message, ed25519.sign(X509SignatureAlgorithm.Ed25519, message)));
	return right;
}}

/// Threads that wait for `mayStart`. Only they have the keys when this has returned, so the last one to end loses them.
Vector<Task<i64>> start(Atomic<bool> mayStart, bool withPrimes) {{
	RSAPrivateKey key = withPrimes ? RSAPrivateKey.fromCRT({', '.join(map(number, (KEY.n, E, *KEY[1:])))}) : {private(KEY)};
	KeyPair onP256 = NISTCurve.p256().generateKeyPair();
	KeyPair onP384 = NISTCurve.p384().generateKeyPair();
	KeyPair onEd25519 = Ed25519.generateKeyPair();
	PublicKeys known = PublicKeys(Hex.encode(onP256.publicKey), Hex.encode(onP384.publicKey), Hex.encode(onEd25519.publicKey));
	X509PrivateKey rsa = X509PrivateKey.fromRSA(key);
	X509PrivateKey p256 = X509PrivateKey.fromP256Scalar(onP256.secretKey);
	X509PrivateKey p384 = X509PrivateKey.fromP384Scalar(onP384.secretKey);
	X509PrivateKey ed25519 = X509PrivateKey.fromEd25519Seed(onEd25519.secretKey.subrange(0, 32));
	Vector<Task<i64>> all = [];
	for (i64 t = 0; t < (withPrimes ? {THREADS} : {FEWER}); t += 1) {{
		i64 who = t;
		all.push(spawn(() => {{
			while (!mayStart.get()) {{
				Clock.sleep(Duration.fromMillis(1));
			}}
			i64 right = 0;
			for (i64 i = 0; i < ROUNDS; i += 1) {{
				right += signAll(f"message {{i}} of thread {{who}}", known, rsa, p256, p384, ed25519);
			}}
			return right;
		}}));
	}}
	return all;
}}

/// The same on the threads of the pool: each job has the key as its value, and nothing else has it.
JobQueue<X509PrivateKey> queue(JobGroup group, Atomic<i64> right) {{
	KeyPair pair = Ed25519.generateKeyPair();
	string known = Hex.encode(pair.publicKey);
	JobQueue<X509PrivateKey> jobs = JobQueue<X509PrivateKey>(group, {THREADS}, (X509PrivateKey key, RunningJob _job) => {{
		const MemoryRange<u8> message = "a message".toBytes();
		right.add(oneIf(Ed25519.verify(Hex.decode(known), message, key.sign(X509SignatureAlgorithm.Ed25519, message))));
	}});
	X509PrivateKey key = X509PrivateKey.fromEd25519Seed(pair.secretKey.subrange(0, 32));
	for (i64 i = 0; i < {THREADS}; i += 1) {{
		jobs.add(key);
	}}
	return jobs;
}}

void main() {{
	for withPrimes in [true, false] {{
		Atomic<bool> mayStart = Atomic<bool>(false);
		Vector<Task<i64>> all = start(mayStart, withPrimes);
		mayStart.set(true);
		i64 right = 0;
		for one in all {{
			right += one.join();
		}}
		Console.print(right);
	}}
	JobGroup group = JobGroup();
	Atomic<i64> right = Atomic<i64>(0);
	JobQueue<X509PrivateKey> jobs = queue(group, right);
	while (group.doneCount < {THREADS}) {{
		Clock.sleep(Duration.fromMillis(1));
	}}
	jobs.close();
	Console.print(f"{{right.get()}} {{group.failedCount}}");
}}
"""

# What a connection has for its records moves between threads with it, and each time only one of them has it.
SECRETS = """import Library.Core.Concurrency.{Atomic, JobQueue};
import Library.Core.Time.{Clock, Duration};
import Library.Crypto.{AESGCM, BLAKE2b, BLAKE2s, ChaCha20, Channel, Digest, Ed25519Keys, HMAC, KeyPair, Legacy, NISTCurve, Poly1305, SHA3, SecretStream, SystemRandom, X25519};

/// One of everything that holds a secret and wipes it at its end.
class Secrets {
	private const AESGCMKey key = AESGCMKey(SystemRandom.bytes(32));
	private const AESGCMScratch aes = AESGCMScratch();
	private const ChaCha20Poly1305Scratch chacha = ChaCha20Poly1305Scratch();
	private const Poly1305 poly = Poly1305(SystemRandom.bytes(32));
	private const KeyPair pair = X25519.generateKeyPair();
	private const HMAC mac = HMAC(HashAlgorithm.SHA384, SystemRandom.bytes(32));
	private const Vector<IDigest> digests = [SHA1(), MD5(), BLAKE2b(), BLAKE2s(), SHA3_256(), createDigest(HashAlgorithm.SHA256), createDigest(HashAlgorithm.SHA512)];
	private const SHAKE256 shake = SHAKE256();
	private const Ed25519SigningKey signs = Ed25519SigningKey.generate();
	private const NISTCurve curve = NISTCurve.p256();
	private const SecretStreamPush push = SecretStreamPush.init(SystemRandom.bytes(32));
	private const SecretStreamPull pull = SecretStreamPull.init(SystemRandom.bytes(32), SystemRandom.bytes(24));
	private const ChannelHandshake handshake = ChannelHandshake.initiator(Ed25519SigningKey.generate(), TrustedKeys());

	Secrets() {}

	@send ~Secrets() {
		self.close();
	}

	@noThrow @send void close() {
		self.aes.wipe();
		self.chacha.wipe();
		self.poly.wipe();
		self.pair.wipe();
		self.push.close();
		self.pull.close();
	}

	@send i64 number() {
		return 1;
	}
}

JobQueue<Secrets> queue(JobGroup group, Atomic<i64> seen) {
	JobQueue<Secrets> jobs = JobQueue<Secrets>(group, 16, (Secrets secrets, RunningJob _job) => {
		seen.add(secrets.number());
	});
	for (i64 i = 0; i < 16; i += 1) {
		jobs.add(Secrets());
	}
	return jobs;
}

void main() {
	JobGroup group = JobGroup();
	Atomic<i64> seen = Atomic<i64>(0);
	JobQueue<Secrets> jobs = queue(group, seen);
	while (group.doneCount < 16) {
		Clock.sleep(Duration.fromMillis(1));
	}
	jobs.close();
	Console.print(seen.get());
}
"""
TWO_AT_ONCE = """import Library.Core.Concurrency.Task;
import Library.Crypto.Poly1305;

void main() {
	Poly1305 poly = Poly1305(MemoryRange.allocate<u8>(32));
	VoidTask wiping = spawn(() => { poly.wipe(); });
	poly.wipe();
	wiping.join();
}
"""


class TestSharedKeys(_SharedStoreTestCase):
    def signed(self, rounds: int) -> None:
        lines = self._run(["Library.Core", "Library.Crypto"], PROGRAM + f"\nconst i64 ROUNDS = {rounds};\n")
        self.assertEqual(lines, [f"{THREADS * rounds * 5}", f"{FEWER * rounds * 5}", f"{THREADS} 0"])

    def test_threads_sign_with_the_same_keys(self) -> None:
        self.signed(3)

    def test_the_thread_sanitizer_finds_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as raw, thread_sanitizer(self, Path(raw)):
            self.signed(1)

    def test_everything_with_a_secret_ends_on_any_thread(self) -> None:
        self.assertEqual(self._run(["Library.Core", "Library.Crypto"], SECRETS), ["16"])

    def test_two_threads_cant_wipe_the_same_sum_at_once(self) -> None:
        errors = self._build_diagnostics(["Library.Core", "Library.Crypto"], TWO_AT_ONCE)
        self.assertRegex("\n".join(errors), "E0136: .*another thread uses 'poly' until 'wiping' is joined")


if __name__ == "__main__":
    unittest.main()
