"""Comprehensive authoritative vector and sandbox tests for `Library.Crypto` and `Library.Scripting`.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python python3 -B -m unittest tests/test_limits.py tests/test_stdlib_crypto_scripting.py
"""

from __future__ import annotations

import hashlib
import hmac
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402
from test_build import run_program  # noqa: E402


class _SharedStoreTestCase(unittest.TestCase):
    _tmp: tempfile.TemporaryDirectory[str]
    _store: Path
    _counter: int = 0

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._store = Path(cls._tmp.name) / "store"
        cls._counter = 0

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _run(self, deps: list[str], code: str) -> list[str]:
        type(self)._counter += 1
        pkg = Path(self._tmp.name) / f"{self.__class__.__name__}_{type(self)._counter}"
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "btrc.toml").write_text(manifest(pkg.name, *deps))
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, self._store, jobs=4)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = run_program(res.executable, 60, check=True)
        return proc.stdout.splitlines()

    def _build_diagnostics(self, deps: list[str], code: str) -> list[str]:
        type(self)._counter += 1
        pkg = Path(self._tmp.name) / f"{self.__class__.__name__}_err_{type(self)._counter}"
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "btrc.toml").write_text(manifest(pkg.name, *deps))
        (pkg / "Main.btrc").write_text(code)
        return build(pkg, self._store, jobs=4).diagnostics


class TestStdlibCrypto(_SharedStoreTestCase):
    _RSA_N = (
        "afe2f4ca1a33bd5223d49ec172fad61ad630b417979a4c3bd741b5f87f4cf668"
        "6fecb45477f56e85e6da069e330bf5ceed87d25a39ab80ea49b196da20d8c88a"
        "b1dd2e2534581814b91491b96f7e30348a4fb680714c1446fc7445541b0d8f9a"
        "fb6fb92d54c23e40882f5aa0453797056b5ff468d7513ff635208e71f57e66a3"
    )
    _RSA_E = "10001"
    _RSA_D = (
        "287119f202765518b6ee63967d769996501ba0bd2ff9a57fb8edfe066656eeed"
        "7296cd9c027d276d9878173f76e35020c5530e95fa5ea9e4b50f256d8051f842"
        "32271b1bbfd4052022add8e7c1f11459bf146f32aaee166ed4361b5da6da7403"
        "c3d7a31c99ef20f0bb51dec7516e50dedd8514936b4363cf7a3a31e1153ad5b1"
    )

    def test_security_audit_zero_aes_or_ghash_lookup_tables(self):
        """Enforces that no AES S-box, AES T-table, or GHASH lookup array exists in `stdlib/Crypto/`."""
        crypto_root = ROOT / "stdlib" / "Crypto"
        # First 4 classic AES S-box entries (0x63, 0x7c, 0x77, 0x7b) must never appear as a table.
        sbox_sig = re.compile(r"0x63\s*,\s*0x7[cC]\s*,\s*0x77\s*,\s*0x7[bB]")
        for path in sorted(crypto_root.rglob("*")):
            if not path.is_file() or "build" in path.relative_to(crypto_root).parts:
                continue
            text = path.read_text()
            self.assertNotRegex(text, sbox_sig, f"AES S-box table forbidden in {path}")
            if path.suffix == ".btrd":
                low = text.lower()
                self.assertNotIn("sbox", low, f"S-box reference forbidden in .btrd: {path}")
                self.assertNotIn("ghash", low, f"GHASH table forbidden in .btrd: {path}")
                self.assertNotIn("t_table", low, f"AES T-table forbidden in .btrd: {path}")

    def test_digests_fips180_4_rfc7693_legacy_and_reset(self):
        lines = self._run(["Library.Core", "Library.Crypto"], """
import Library.Core.Bytes.Hex;
import Library.Crypto.{BLAKE2b, BLAKE2s, Digest, ECDH, Errors, Legacy, SHA256, SHA512};

void main() {
	Console.print(SHA256.hashStringHex(""));
	Console.print(SHA256.hashStringHex("abc"));
	Console.print(SHA256.hashStringHex("abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq"));
	Console.print(SHA256.hashStringHex("abcdefghbcdefghicdefghijdefghijkefghijklfghijklmghijklmnhijklmnoijklmnopjklmnopqklmnopqrlmnopqrsmnopqrstnopqrstu"));
	// FIPS 180-4 1,000,000 x 'a' via reusable streaming SHA256 + zero-alloc reset()
	SHA256 h = SHA256();
	MemoryRange<u8> chunk = MemoryRange.allocate<u8>(1000);
	chunk.fill(97);
	for (i64 i = 0; i < 1000; i += 1) {
		h.update(chunk);
	}
	Console.print(Hex.encode(h.finish()));
	// Verify reset() + updateString() + finishInto() + IDigest properties
	h.updateString("abc");
	MemoryRange<u8> s256Out = MemoryRange.allocate<u8>(h.digestSize);
	h.finishInto(s256Out);
	Console.print(Hex.encode(s256Out));

	Console.print(SHA384.hashStringHex(""));
	Console.print(SHA384.hashStringHex("abc"));
	Console.print(SHA512.hashStringHex(""));
	Console.print(SHA512.hashStringHex("abc"));
	Console.print(SHA512.hashStringHex("abcdefghbcdefghicdefghijdefghijkefghijklfghijklmghijklmnhijklmnoijklmnopjklmnopqklmnopqrlmnopqrsmnopqrstnopqrstu"));

	// RFC 7693 BLAKE2b unkeyed + keyed + hashKeyedHex + zero-alloc finishInto reuse (BLAKE2b & BLAKE2s)
	Console.print(BLAKE2b.hashStringHex("", 64));
	Console.print(BLAKE2b.hashStringHex("abc", 64));
	Console.print(BLAKE2b.hashStringHex("abc", 32));
	Console.print(BLAKE2b.hashKeyedHex("secret-key".toBytes(), "abc".toBytes(), 32));
	BLAKE2b b2b = BLAKE2b(32, "secret-key".toBytes());
	MemoryRange<u8> b2bOut = MemoryRange.allocate<u8>(32);
	b2b.updateString("abc"); b2b.finishInto(b2bOut);
	b2b.updateString("abc"); b2b.finishInto(b2bOut);
	BLAKE2s b2s = BLAKE2s(32, "secret-key".toBytes());
	MemoryRange<u8> b2sOut = MemoryRange.allocate<u8>(32);
	b2s.updateString("abc"); b2s.finishInto(b2sOut);
	b2s.updateString("abc"); b2s.finishInto(b2sOut);
	Console.print(f"{Hex.encode(b2bOut)}|{Hex.encode(b2sOut)}");

	// Quarantined Legacy SHA1 & MD5
	Console.print(SHA1.hashStringHex(""));
	Console.print(SHA1.hashStringHex("abc"));
	Console.print(MD5.hashStringHex(""));
	Console.print(MD5.hashStringHex("abc"));

	// Typed algorithm metadata + Digest.createDigest / Digest.hashWith + IDigest properties
	IDigest d512 = createDigest(HashAlgorithm.SHA512);
	d512.updateString("abc");
	MemoryRange<u8> d512Out = MemoryRange.allocate<u8>(d512.digestSize);
	d512.finishInto(d512Out);
	bool digestOk = d512.digestSize == 64 && d512.blockSize == 128 && Hex.encode(d512Out) == Hex.encode(hashWith(HashAlgorithm.SHA512, "abc".toBytes()));
	Console.print(hashDigestSize(HashAlgorithm.SHA256));
	Console.print(hashBlockSize(HashAlgorithm.SHA512));
	Console.print(digestOk ? namedCurveOID(NamedCurve.Ed25519) : "bad");
}
""")
        v448 = b"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq"
        v896 = b"abcdefghbcdefghicdefghijdefghijkefghijklfghijklmghijklmnhijklmnoijklmnopjklmnopqklmnopqrlmnopqrsmnopqrstnopqrstu"
        expected = [
            hashlib.sha256(b"").hexdigest(),
            hashlib.sha256(b"abc").hexdigest(),
            hashlib.sha256(v448).hexdigest(),
            hashlib.sha256(v896).hexdigest(),
            hashlib.sha256(b"a" * 1_000_000).hexdigest(),
            hashlib.sha256(b"abc").hexdigest(),
            hashlib.sha384(b"").hexdigest(),
            hashlib.sha384(b"abc").hexdigest(),
            hashlib.sha512(b"").hexdigest(),
            hashlib.sha512(b"abc").hexdigest(),
            hashlib.sha512(v896).hexdigest(),
            hashlib.blake2b(b"").hexdigest(),
            hashlib.blake2b(b"abc").hexdigest(),
            hashlib.blake2b(b"abc", digest_size=32).hexdigest(),
            hashlib.blake2b(b"abc", key=b"secret-key", digest_size=32).hexdigest(),
            f"{hashlib.blake2b(b'abc', key=b'secret-key', digest_size=32).hexdigest()}|{hashlib.blake2s(b'abc', key=b'secret-key', digest_size=32).hexdigest()}",
            hashlib.sha1(b"").hexdigest(),
            hashlib.sha1(b"abc").hexdigest(),
            hashlib.md5(b"").hexdigest(),
            hashlib.md5(b"abc").hexdigest(),
            "32",
            "128",
            "1.3.101.112",
        ]
        self.assertEqual(lines, expected)

    def test_hmac_hkdf_pbkdf2_hex_base64_and_constant_time(self):
        lines = self._run(["Library.Core", "Library.Crypto"], """
import Library.Core.Bytes.{Base64, Hex};
import Library.Crypto.{ConstantTime, Digest, ECDH, Errors, HKDF, HMAC, PBKDF2};

void main() {
	// RFC 4231 HMAC-SHA256 Test Case 1 (20x 0x0b, "Hi There")
	MemoryRange<u8> k1 = Hex.decode("0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b");
	HMAC hCtx = HMAC(HashAlgorithm.SHA256, k1);
	MemoryRange<u8> t1 = HMAC.compute(HashAlgorithm.SHA256, k1, "Hi There".toBytes());
	Console.print(hCtx.tagSize == 32 ? Hex.encode(t1) : "bad");
	Console.print(HMAC.verify(HashAlgorithm.SHA256, k1, "Hi There".toBytes(), t1));
	t1[0] = t1[0] ^ 1;
	Console.print(HMAC.verify(HashAlgorithm.SHA256, k1, "Hi There".toBytes(), t1));

	// RFC 4231 Test Case 2 ("Jefe", "what do ya want for nothing?")
	Console.print(Hex.encode(HMAC.compute(HashAlgorithm.SHA256, "Jefe".toBytes(), "what do ya want for nothing?".toBytes())));

	// RFC 5869 HKDF-SHA256 Test Case 1 (unified (algo, ikm, salt) parameter order)
	MemoryRange<u8> ikm = Hex.decode("0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b");
	MemoryRange<u8> salt = Hex.decode("000102030405060708090a0b0c");
	MemoryRange<u8> info = Hex.decode("f0f1f2f3f4f5f6f7f8f9");
	MemoryRange<u8> prk = HKDF.extract(HashAlgorithm.SHA256, ikm, salt);
	MemoryRange<u8> okm = HKDF.expand(HashAlgorithm.SHA256, prk, info, 42);
	MemoryRange<u8> okmOneShot = HKDF.deriveKey(HashAlgorithm.SHA256, ikm, salt, info, 42);
	Console.print(Hex.encode(prk));
	Console.print(ConstantTime.equals(okm, okmOneShot) ? Hex.encode(okm) : "bad");

	// RFC 6070 / PBKDF2-HMAC-SHA256
	Console.print(Hex.encode(PBKDF2.deriveKey(HashAlgorithm.SHA256, "password".toBytes(), "salt".toBytes(), 1, 32)));
	Console.print(Hex.encode(PBKDF2.deriveKey(HashAlgorithm.SHA256, "password".toBytes(), "salt".toBytes(), 2, 32)));
	Console.print(Hex.encode(PBKDF2.deriveKey(HashAlgorithm.SHA256, "password".toBytes(), "salt".toBytes(), 4096, 32)));

	// RFC 4648 Base64 standard & URL-safe + non-canonical rejection
	Console.print(Base64.encode("foobar".toBytes()));
	Console.print(string.fromBytes(Base64.decode("Zm9vYmFy"), 6));
	MemoryRange<u8> urlBytes = Hex.decode("fbfffe");
	string uEnc = Base64.encode(urlBytes, urlSafe = true, pad = false);
	Console.print(uEnc);
	Console.print(Hex.encode(Base64.decode(uEnc, urlSafe = true, requirePadding = false)));
	bool badB64 = false;
	try {
		Base64.decode("Zg==");
		Base64.decode("Zh=="); // non-canonical low bits in 'h' (index 33, low 4 bits = 1 != 0)
	} catch (FormatError e) {
		badB64 = true;
	}
	Console.print(badB64);

	// ConstantTime helpers, and a range that is wiped
	Console.print(ConstantTime.selectU8(true, 0xaa, 0x55) == 0xaa);
	Console.print(ConstantTime.selectU64(false, 11, 22) == 22);
	var (sa, sb) = ConstantTime.cswapU64(1, 100, 200);
	Console.print(sa == 200 && sb == 100);
	MemoryRange<u8> secret = Hex.decode("deadbeefcafebabe");
	secret.wipe();
	MemoryRange<u8> z8 = MemoryRange.allocate<u8>(8);
	Console.print(ConstantTime.equals(secret, z8));
}
""")
        expected = [
            "b0344c61d8db38535ca8afceaf0bf12b881dc200c9833da726e9376c2e32cff7", "true", "false",
            "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843",
            "077709362c2e32df0ddc3f0dc47bba6390b6c73bb50f9c3122ec844ad7c2b3e5",
            "3cb25f25faacd57a90434f64d0362f2a2d2d0a90cf1a5a4c5db02d56ecc4c5bf34007208d5b887185865",
            hashlib.pbkdf2_hmac("sha256", b"password", b"salt", 1, 32).hex(),
            hashlib.pbkdf2_hmac("sha256", b"password", b"salt", 2, 32).hex(),
            hashlib.pbkdf2_hmac("sha256", b"password", b"salt", 4096, 32).hex(),
            "Zm9vYmFy", "foobar", "-__-", "fbfffe", "true", "true", "true", "true", "true",
        ]
        self.assertEqual(lines, expected)

    def test_aead_chacha20_poly1305_aesgcm_and_secretstream(self):
        lines = self._run(["Library.Core", "Library.Crypto"], """
import Library.Core.Bytes.Hex;
import Library.Crypto.{AESGCM, ChaCha20, ConstantTime, Digest, ECDH, Errors, Poly1305, SecretStream};

void main() {
	// 1. RFC 8439 §2.5.2 Poly1305 vector
	MemoryRange<u8> pKey = Hex.decode("85d6be7857556d337f4452fe42d506a80103808afb0db2fd4abff6af4149f51b");
	MemoryRange<u8> pMsg = "Cryptographic Forum Research Group".toBytes();
	MemoryRange<u8> pTag = Poly1305.compute(pKey, pMsg);
	Console.print(Poly1305.verify(pKey, pMsg, pTag) ? Hex.encode(pTag) : "bad");

	// 2. RFC 8439 §2.8.2 ChaCha20-Poly1305 sunscreen AEAD vector + tamper rejection
	MemoryRange<u8> cKey = Hex.decode("808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9f");
	MemoryRange<u8> cNonce = Hex.decode("070000004041424344454647");
	MemoryRange<u8> cAad = Hex.decode("50515253c0c1c2c3c4c5c6c7");
	MemoryRange<u8> cPt = "Ladies and Gentlemen of the class of '99: If I could offer you only one tip for the future, sunscreen would be it.".toBytes();
	MemoryRange<u8> cSealed = ChaCha20Poly1305.seal(cKey, cNonce, cPt, cAad);
	Console.print(Hex.encode(cSealed.subrange(0, 16)));
	Console.print(Hex.encode(cSealed.subrange(cSealed.length - 16, 16)));
	Console.print(ConstantTime.equals(ChaCha20Poly1305.open(cKey, cNonce, cSealed, cAad), cPt));
	// Tamper with ciphertext -> must fail auth with zero plaintext leak!
	cSealed[0] = cSealed[0] ^ 0x80;
	bool chachaTamper = false;
	MemoryRange<u8> leakCheck = MemoryRange.allocate<u8>(cPt.length);
	leakCheck.fill(0xaa);
	try {
		ChaCha20Poly1305.openInto(cKey, cNonce, cSealed, cAad, leakCheck);
	} catch (AuthenticationError e) {
		chachaTamper = true;
	}
	MemoryRange<u8> zeroPt = MemoryRange.allocate<u8>(cPt.length);
	Console.print(chachaTamper && ConstantTime.equals(leakCheck, zeroPt));

	// 3. XChaCha20-Poly1305 round-trip & tamper rejection
	MemoryRange<u8> xNonce = Hex.decode("404142434445464748494a4b4c4d4e4f5051525354555657");
	MemoryRange<u8> xSealed = XChaCha20Poly1305.seal(cKey, xNonce, "extended nonce".toBytes(), cAad);
	MemoryRange<u8> xOpen = XChaCha20Poly1305.open(cKey, xNonce, xSealed, cAad);
	Console.print(string.fromBytes(xOpen, xOpen.length));
	bool xTamper = false;
	try {
		XChaCha20Poly1305.open(cKey, xNonce, xSealed, "wrong aad".toBytes());
	} catch (AuthenticationError e) {
		xTamper = true;
	}
	Console.print(xTamper);

	// 4. NIST SP 800-38D AES-128-GCM Test Case 2 & Test Case 4 (with AAD)
	MemoryRange<u8> z16 = MemoryRange.allocate<u8>(16);
	MemoryRange<u8> z12 = MemoryRange.allocate<u8>(12);
	MemoryRange<u8> empty = MemoryRange.allocate<u8>(0);
	Console.print(Hex.encode(AESGCM.seal(z16, z12, z16, empty)));

	MemoryRange<u8> k128 = Hex.decode("feffe9928665731c6d6a8f9467308308");
	MemoryRange<u8> iv128 = Hex.decode("cafebabefacedbaddecaf888");
	MemoryRange<u8> pt128 = Hex.decode("d9313225f88406e5a55909c5aff5269a86a7a9531534f7da2e4c303d8a318a721c3c0c95956809532fcf0e2449a6b525b16aedf5aa0de657ba637b39");
	MemoryRange<u8> aad128 = Hex.decode("feedfacedeadbeeffeedfacedeadbeefabaddad2");
	MemoryRange<u8> gcm4 = AESGCM.seal(k128, iv128, pt128, aad128);
	Console.print(Hex.encode(gcm4.subrange(0, 16)));
	Console.print(Hex.encode(gcm4.subrange(gcm4.length - 16, 16)));
	Console.print(ConstantTime.equals(AESGCM.open(k128, iv128, gcm4, aad128), pt128));

	// 5. NIST SP 800-38D AES-256-GCM Test Case 16 (with AAD) + tampered tag & AAD rejection
	MemoryRange<u8> k256 = Hex.decode("feffe9928665731c6d6a8f9467308308feffe9928665731c6d6a8f9467308308");
	MemoryRange<u8> gcm16 = AESGCM.seal(k256, iv128, pt128, aad128);
	Console.print(Hex.encode(gcm16.subrange(0, 16)));
	Console.print(Hex.encode(gcm16.subrange(gcm16.length - 16, 16)));
	Console.print(ConstantTime.equals(AESGCM.open(k256, iv128, gcm16, aad128), pt128));
	bool gcmAadFail = false;
	try {
		AESGCM.open(k256, iv128, gcm16, empty);
	} catch (AuthenticationError e) {
		gcmAadFail = true;
	}
	gcm16[gcm16.length - 1] = gcm16[gcm16.length - 1] ^ 1;
	bool gcmTagFail = false;
	try {
		AESGCM.open(k256, iv128, gcm16, aad128);
	} catch (AuthenticationError e) {
		gcmTagFail = true;
	}
	Console.print(gcmAadFail && gcmTagFail);

	// 6. SecretStream multi-message + rekey + final + tamper rejection + @closes lifecycle
	SecretStreamPush pushS = SecretStreamPush.init(cKey);
	try {
		MemoryRange<u8> hdr = pushS.header();
		SecretStreamPull pullS = SecretStreamPull.init(cKey, hdr);
		try {
			MemoryRange<u8> m1 = pushS.push("chunk-1".toBytes(), empty, SecretStreamTag.Message);
			MemoryRange<u8> m2 = pushS.push("chunk-2".toBytes(), "aad2".toBytes(), SecretStreamTag.Rekey);
			MemoryRange<u8> m3 = pushS.push("chunk-3".toBytes(), empty, SecretStreamTag.Final);
			var (d1, t1) = pullS.pull(m1, empty);
			var (d2, t2) = pullS.pull(m2, "aad2".toBytes());
			// Tampering m3 must fail before finalizing state
			m3[0] = m3[0] ^ 1;
			bool ssTamper = false;
			try {
				pullS.pull(m3, empty);
			} catch (AuthenticationError e) {
				ssTamper = true;
			}
			m3[0] = m3[0] ^ 1;
			var (d3, t3) = pullS.pull(m3, empty);
			bool openOk = !pushS.isClosed && !pullS.isClosed;
			Console.print(f"{string.fromBytes(d1, d1.length)}|{string.fromBytes(d2, d2.length)}|{string.fromBytes(d3, d3.length)}");
			Console.print(openOk && t1 == SecretStreamTag.Message && t2 == SecretStreamTag.Rekey && t3 == SecretStreamTag.Final && ssTamper);
		} finally {
			pullS.close();
		}
	} finally {
		pushS.close();
	}
}
""")
        expected = [
            "a8061dc1305136c6c22b8baf0c0127a9", "d31a8d34648e60db7b86afbc53ef7ec2", "1ae10b594f09e26a7e902ecbd0600691",
            "true", "true", "extended nonce", "true",
            "0388dace60b6a392f328c2b971b2fe78ab6e47d42cec13bdf53a67b21257bddf",
            "42831ec2217774244b7221b784d0d49c", "5bc94fbc3221a5db94fae95ae7121a47", "true",
            "522dc1f099567d07f47f37a32a84427d", "76fc6ece0f4e1768cddf8853bb2d551b", "true", "true",
            "chunk-1|chunk-2|chunk-3", "true",
        ]
        self.assertEqual(lines, expected)

    def test_x25519_ed25519_p256_rsa_random_keys_and_channel(self):
        rsa_n, rsa_e, rsa_d = self._RSA_N, self._RSA_E, self._RSA_D
        rsa_sig_exp = (
            "3f615af631baebdec04acbe38e4d16eb8a85791c4d7a22512d6acaa5b30c394d"
            "4c8e8c55a5498f1ae3815c89c921872e70a107bd7a093559854ab58692e7bf55"
            "56b8e05ae8abae00b848f819fd0382df6b6064f706705e575229f35cfff3447a"
            "6ed68eccf14ed8d1dfc0893fbdd6ad15714c48bcb2a840a9d367c8d210e5c296"
        )
        lines = self._run(["Library.Core", "Library.Crypto"], f"""
import Library.Core.Bytes.Hex;
import Library.Crypto.{Channel, ConstantTime, ECDH, Ed25519, Ed25519Keys, Errors, KeyPair, NISTCurve, RSA, SecretStream, SystemRandom, X25519, {BigInt}};

class CloseBox {{
	SecretStreamPush? p = null;
	SecretStreamPull? q = null;
	SecureChannel? c = null;
	void closeAll() {{
		SecretStreamPush? lp = self.p; if (lp != null) {{ lp.close(); }}
		SecretStreamPull? lq = self.q; if (lq != null) {{ lq.close(); }}
		SecureChannel? lc = self.c; if (lc != null) {{ lc.close(); }}
	}}
}}

void main() {{
	// 1. RFC 7748 X25519 §5.2 & §6.1 + all-zero low-order rejection + KeyPair defensive copy & wipe
	MemoryRange<u8> v1Scalar = Hex.decode("a546e36bf0527c9d3b16154b82465edd62144c0ac1fc5a18506a2244ba449ac4");
	MemoryRange<u8> v1Point = Hex.decode("e6db6867583030db3594c1a424b15f7c726624ec26b3353b10a903a6d0ab1c4c");
	Console.print(Hex.encode(X25519.scalarMult(v1Scalar, v1Point)));

	MemoryRange<u8> alicePriv = Hex.decode("77076d0a7318a57d3c16c17251b26645df4c2f87ebc0992ab177fba51db92c2a");
	MemoryRange<u8> bobPriv = Hex.decode("5dab087e624a8a4b79e17f8b83800ee66f3bb1292618b6fd1c2f8b27ff88e0eb");
	MemoryRange<u8> alicePub = X25519.publicKey(alicePriv);
	MemoryRange<u8> bobPub = X25519.publicKey(bobPriv);
	MemoryRange<u8> sharedAB = X25519.scalarMult(alicePriv, bobPub);
	MemoryRange<u8> sharedBA = X25519.scalarMult(bobPriv, alicePub);
	KeyPair xA = X25519.generateKeyPair();
	KeyPair xB = X25519.generateKeyPair();
	MemoryRange<u8> mutPub = xA.publicKey;
	MemoryRange<u8> mutSec = xA.secretKey;
	mutPub[0] = mutPub[0] ^ 0xff;
	mutSec[0] = mutSec[0] ^ 0xff;
	bool kpIsoOk = !ConstantTime.equals(mutPub, xA.publicKey) && !ConstantTime.equals(mutSec, xA.secretKey) && ConstantTime.equals(X25519.scalarMult(xA.secretKey, xB.publicKey), X25519.scalarMult(xB.secretKey, xA.publicKey));
	xA.wipe();
	bool wipedThrows = false;
	try {{ MemoryRange<u8> dead = xA.secretKey; Console.print(dead.length); }} catch (StateError e) {{ wipedThrows = true; }}
	CloseBox box = CloseBox();
	MemoryRange<u8> dhdr = MemoryRange.allocate<u8>(24);
	box.p = SecretStreamPush.initWithHeader(sharedAB, dhdr);
	box.q = SecretStreamPull.init(sharedAB, dhdr);
	ChannelHandshake boxA = ChannelPairing(Ed25519SigningKey.generate()).initiator();
	ChannelHandshake boxB = ChannelPairing(Ed25519SigningKey.generate()).responder();
	boxA.receive(boxB.receive(boxA.receive(boxB.receive(boxA.start()))));
	box.c = boxA.finish();
	box.c?.confirmPairing();
	box.closeAll();
	box.closeAll();
	SecretStreamPush? bp = box.p;
	SecretStreamPull? bq = box.q;
	SecureChannel? bc = box.c;
	bool dblCloseOk = bp != null && bq != null && bc != null && bp.isClosed && bq.isClosed && bc.isClosed;
	if (bp != null) {{ try {{ bp.header(); dblCloseOk = false; }} catch (StateError e) {{}} }}
	if (bq != null) {{ try {{ bq.pull(MemoryRange.allocate<u8>(20), MemoryRange.allocate<u8>(0)); dblCloseOk = false; }} catch (StateError e) {{}} }}
	if (bc != null) {{ try {{ bc.send(MemoryRange.allocate<u8>(1)); dblCloseOk = false; }} catch (StateError e) {{}} }}
	Console.print(Hex.encode(sharedAB));
	Console.print(ConstantTime.equals(sharedAB, sharedBA) && kpIsoOk && xA.isWiped && wipedThrows && dblCloseOk);
	bool lowOrderRejected = false;
	try {{
		X25519.scalarMult(alicePriv, MemoryRange.allocate<u8>(32));
	}} catch (InvalidKeyError e) {{
		lowOrderRejected = true;
	}}
	Console.print(lowOrderRejected);

	// 2. RFC 8032 Ed25519 TEST 1..3 via KeyPair + non-canonical S >= L rejection
	MemoryRange<u8> empty = MemoryRange.allocate<u8>(0);
	MemoryRange<u8> s1 = Hex.decode("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60");
	KeyPair kp1 = Ed25519.keyPairFromSeed(s1);
	MemoryRange<u8> sig1 = Ed25519.sign(kp1.secretKey, empty);
	Console.print(Hex.encode(sig1));
	Console.print(Ed25519.verify(kp1.publicKey, empty, sig1));

	MemoryRange<u8> s2 = Hex.decode("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb");
	KeyPair kp2 = Ed25519.keyPairFromSeed(s2);
	MemoryRange<u8> sig2 = Ed25519.sign(kp2.secretKey, Hex.decode("72"));
	Console.print(Hex.encode(sig2));
	Console.print(Ed25519.verify(kp2.publicKey, Hex.decode("72"), sig2));

	MemoryRange<u8> s3 = Hex.decode("c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7");
	KeyPair kp3 = Ed25519.keyPairFromSeed(s3);
	MemoryRange<u8> sig3 = Ed25519.sign(kp3.secretKey, Hex.decode("af82"));
	Console.print(Hex.encode(sig3));
	Console.print(Ed25519.verify(kp3.publicKey, Hex.decode("af82"), sig3));

	// Malleability test: S' = S + L (strictly >= L) MUST be rejected!
	BigInt orderL = BigInt.fromHex("1000000000000000000000000000000014def9dea2f79cd65812631a5cf5d3ed");
	BigInt sBad = BigInt.fromLittleEndian(sig1.subrange(32, 32)).add(orderL);
	MemoryRange<u8> malleated = MemoryRange.allocate<u8>(64);
	malleated.copyFrom(sig1);
	MemoryRange<u8> sBadBytes = sBad.toLittleEndian(32);
	for (i64 i = 0; i < 32; i += 1) {{
		malleated[32 + i] = sBadBytes[i];
	}}
	Console.print(Ed25519.verify(kp1.publicKey, empty, malleated));
	// Non-canonical point y = p (2^255 - 19) MUST be rejected!
	MemoryRange<u8> nonCanonPub = Hex.decode("edffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f");
	Console.print(Ed25519.verify(nonCanonPub, empty, sig1));

	// 3. P-256 ECDH & deterministic RFC 6979 ECDSA via KeyPair + tamper rejection
	KeyPair pa = NISTCurve.p256().generateKeyPair();
	KeyPair pb = NISTCurve.p256().generateKeyPair();
	MemoryRange<u8> pSec1 = ECDH.sharedSecret(NamedCurve.P256, pa.secretKey, pb.publicKey);
	MemoryRange<u8> pSec2 = ECDH.sharedSecret(NamedCurve.P256, pb.secretKey, pa.publicKey);
	Console.print(ConstantTime.equals(pSec1, pSec2));
	MemoryRange<u8> ecSigA = NISTCurve.p256().sign(pa.secretKey, "deterministic".toBytes());
	MemoryRange<u8> ecSigB = NISTCurve.p256().sign(pa.secretKey, "deterministic".toBytes());
	Console.print(ConstantTime.equals(ecSigA, ecSigB));
	Console.print(NISTCurve.p256().verify(pa.publicKey, "deterministic".toBytes(), ecSigA));
	Console.print(NISTCurve.p256().verify(pa.publicKey, "modified".toBytes(), ecSigA));

	// 4. RSA PKCS#1 v1.5 & RSASSA-PSS (SHA-256 / MGF1-SHA256)
	RSAPrivateKey rsaPriv = RSAPrivateKey.fromHex("{rsa_n}", "{rsa_e}", "{rsa_d}");
	RSAPublicKey rsaPub = rsaPriv.publicKey();
	MemoryRange<u8> pkcsSig = RSA.signPKCS1v15(rsaPriv, "hello rsa".toBytes());
	Console.print(Hex.encode(pkcsSig));
	Console.print(RSA.verifyPKCS1v15(rsaPub, "hello rsa".toBytes(), pkcsSig));
	Console.print(RSA.verifyPKCS1v15(rsaPub, "wrong msg".toBytes(), pkcsSig));
	MemoryRange<u8> pssSig = RSA.signPSS(rsaPriv, "hello pss".toBytes());
	Console.print(RSA.verifyPSS(rsaPub, "hello pss".toBytes(), pssSig));
	Console.print(RSA.verifyPSS(rsaPub, "bad pss".toBytes(), pssSig));

	// 5. SystemRandom entropy uniqueness + Ed25519 Keys + SecureChannel (@closes)
	MemoryRange<u8> r1 = SystemRandom.bytes(32);
	MemoryRange<u8> r2 = SystemRandom.bytes(32);
	bool rngU64Ok = SystemRandom.nextU64() != SystemRandom.nextU64();
	Console.print(!ConstantTime.equals(r1, r2) && rngU64Ok);

	BigInt biA = BigInt.fromU64(100);
	BigInt biB = BigInt.fromU64(37);
	bool biOpsOk = biB < biA && (biA + biB) == BigInt.fromU64(137) && (biA - biB) == BigInt.fromU64(63) && (biA * biB) == BigInt.fromU64(3700) && (biA % biB) == BigInt.fromU64(26);

	Ed25519SigningKey sk = Ed25519SigningKey.generate();
	TrustedKeys ring = TrustedKeys();
	ring.add("prod", sk.publicKey());
	Ed25519PublicKey? lookedUp = ring["prod"];
	bool ringOk = ring.length == 1 && lookedUp != null && lookedUp == sk.publicKey() && ring.has(sk.publicKey());
	MemoryRange<u8> ks = sk.sign("artifact".toBytes());
	Console.print(biOpsOk && ringOk ? (ring.verifyAny("artifact".toBytes(), ks) || "none") : "fail");

	ChannelHandshake hsA = ChannelHandshake.initiator(sk, ring);
	ChannelHandshake hsB = ChannelHandshake.responder(sk, ring);
	hsA.receive(hsB.receive(hsA.receive(hsB.receive(hsA.start()))));
	SecureChannel chA = hsA.finish();
	try {{
		SecureChannel chB = hsB.finish();
		try {{
			Vector<MemoryRange<u8>> frames = [chA.send("hello".toBytes()), chA.sendRekey(), chA.send("after-rekey".toBytes()), chA.sendClose()];
			Vector<string> parts = Vector<string>();
			for fr in frames {{
				switch (chB.receive(fr)) {{
					case ChannelReceive.Message(p): parts.push(string.fromBytes(p, p.length));
					case ChannelReceive.Rekeyed: parts.push("R");
					case ChannelReceive.Closed: parts.push("C");
				}}
			}}
			Console.print(string.join(parts, "|"));
		}} finally {{
			chB.close();
		}}
	}} finally {{
		chA.close();
	}}
}}
""")
        expected = [
            "c3da55379de9c6908e94ea4df28d084f32eccf03491c71f754b4075577a28552",
            "4a5d9d5ba4ce2de1728e3bf480350f25e07e21c947d19e3376f09b3c1e161742", "true", "true",
            "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b", "true",
            "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00", "true",
            "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a", "true",
            "false", "false", "true", "true", "true", "false",
            rsa_sig_exp, "true", "false", "true", "false", "true", "prod", "hello|R|after-rekey|C",
        ]
        self.assertEqual(lines, expected)

    def test_closes_and_encapsulation_enforcement(self):
        for deps, code, err in [
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.{Channel, Ed25519Keys};\nvoid main() { SecureChannel c = ChannelPairing(Ed25519SigningKey.generate()).initiator().finish(); Console.print(c.isClosed); }\n", "E0141"),
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.SecretStream;\nvoid main() { SecretStreamPush s = SecretStreamPush.init(MemoryRange.allocate<u8>(32)); Console.print(s.isClosed); }\n", "E0141"),
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.SecretStream;\nvoid main() { SecretStreamPull s = SecretStreamPull.init(MemoryRange.allocate<u8>(32), MemoryRange.allocate<u8>(24)); Console.print(s.isClosed); }\n", "E0141"),
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.Field25519;\nvoid main() { Field25519 f = Field25519.zero(); }\n", ""),
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.ShortWeierstrass;\nvoid main() { CurvePoint<4>(); }\n", "E0115"),
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.X25519;\nvoid main() { X25519.scalarMultRaw(MemoryRange.allocate<u8>(32), MemoryRange.allocate<u8>(32)); }\n", ""),
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.{AESBlocks, AESGCM};\nvoid main() { AESGCMKey k = AESGCMKey(MemoryRange.allocate<u8>(16)); AESBlocks().block(k.round, 0); }\n", "E0115"),
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.{Digest, ECDH, Errors, RSA};\nvoid main() { RSA.mgf1(HashAlgorithm.SHA256, MemoryRange.allocate<u8>(4), 4); }\n", "E0115"),
            (["Library.Core", "Library.Scripting"], "import Library.Scripting.Lexer;\nvoid main() { ScriptLexer l = ScriptLexer(\"1\"); }\n", ""),
            (["Library.Core", "Library.Scripting"], "import Library.Scripting.Engine;\nvoid main() { ScriptEngine e = ScriptEngine(); Console.print(e.machine.isOpen); }\n", ""),
            (["Library.Core", "Library.Scripting"], "import Library.Scripting.Value;\nvoid main() { ScriptValue v = ScriptValue.ofInt(1); v.data = ScriptData.Null; }\n", ""),
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.{BigInt, RSA};\nvoid main() { RSAPublicKey k = RSAPublicKey.fromHex(\"ff\", \"3\"); k.modulusBytes = 1; }\n", ""),
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.BigInt;\nvoid main() { MontgomeryContext m = MontgomeryContext(BigInt.fromU64(5)); m.n = 9; }\n", ""),
        ]:
            diags = self._build_diagnostics(deps, code)
            self.assertTrue(bool(diags) and (not err or any(err in d for d in diags)), diags)

    def test_authoritative_vectors_and_adversarial_rejections(self):
        rsa_n, rsa_e, rsa_d = self._RSA_N, self._RSA_E, self._RSA_D
        lines = self._run(["Library.Core", "Library.Crypto"], f"""
import Library.Core.Bytes.Hex;
import Library.Crypto.{{BigInt, ChaCha20, ConstantTime, Ed25519, Errors, NISTCurve, RSA, SHA256, SecretStream}};

void main() {{
	// 1. Authoritative draft-irtf-cfrg-xchacha §A.3.1 vector
	MemoryRange<u8> xKey = Hex.decode("808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9f");
	MemoryRange<u8> xNonce = Hex.decode("404142434445464748494a4b4c4d4e4f5051525354555657");
	MemoryRange<u8> xAad = Hex.decode("50515253c0c1c2c3c4c5c6c7");
	MemoryRange<u8> xPt = "Ladies and Gentlemen of the class of '99: If I could offer you only one tip for the future, sunscreen would be it.".toBytes();
	MemoryRange<u8> xSealed = XChaCha20Poly1305.seal(xKey, xNonce, xPt, xAad);
	Console.print(Hex.encode(xSealed.subrange(0, xPt.length)));
	Console.print(Hex.encode(xSealed.subrange(xPt.length, 16)));

	// 2. Authoritative RFC 6979 §A.2.5 P-256 SHA-256 "sample" vector + negative ECDSA verify
	MemoryRange<u8> rfcPriv = Hex.decode("c9afa9d845ba75166b5c215767b1d6934e50c3db36e89b127b8a622b120f6721");
	MemoryRange<u8> rfcPub = NISTCurve.p256().publicKey(rfcPriv);
	MemoryRange<u8> rfcSig = NISTCurve.p256().sign(rfcPriv, "sample".toBytes());
	Console.print(Hex.encode(rfcPub));
	Console.print(Hex.encode(rfcSig));
	Console.print(NISTCurve.p256().verify(rfcPub, "sample".toBytes(), rfcSig));
	MemoryRange<u8> z32 = MemoryRange.allocate<u8>(32);
	MemoryRange<u8> nBytes = BigInt.fromHex("ffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551").toBigEndian(32);
	MemoryRange<u8> badSig = MemoryRange.allocate<u8>(64);
	// r == 0, s == 0, r >= n, s >= n, off-curve pubkey
	badSig.copyFrom(rfcSig);
	for (i64 i = 0; i < 32; i += 1) {{ badSig[i] = z32[i]; }}
	bool r0Fail = !NISTCurve.p256().verify(rfcPub, "sample".toBytes(), badSig);
	badSig.copyFrom(rfcSig);
	for (i64 i = 0; i < 32; i += 1) {{ badSig[32 + i] = z32[i]; }}
	bool s0Fail = !NISTCurve.p256().verify(rfcPub, "sample".toBytes(), badSig);
	badSig.copyFrom(rfcSig);
	for (i64 i = 0; i < 32; i += 1) {{ badSig[i] = nBytes[i]; }}
	bool rGeNFail = !NISTCurve.p256().verify(rfcPub, "sample".toBytes(), badSig);
	badSig.copyFrom(rfcSig);
	for (i64 i = 0; i < 32; i += 1) {{ badSig[32 + i] = nBytes[i]; }}
	bool sGeNFail = !NISTCurve.p256().verify(rfcPub, "sample".toBytes(), badSig);
	MemoryRange<u8> offCurve = MemoryRange.allocate<u8>(65);
	offCurve.copyFrom(rfcPub);
	offCurve[64] = offCurve[64] ^ 1;
	bool offFail = !NISTCurve.p256().verify(offCurve, "sample".toBytes(), rfcSig);
	Console.print(r0Fail && s0Fail && rGeNFail && sGeNFail && offFail);

	// 3. RSA PKCS#1 v1.5 Bleichenbacher & PSS negative tests (forged via BigInt directly)
	RSAPrivateKey priv = RSAPrivateKey.fromHex("{rsa_n}", "{rsa_e}", "{rsa_d}");
	RSAPublicKey pub = priv.publicKey();
	BigInt dBig = BigInt.fromHex("{rsa_d}");
	MemoryRange<u8> msg = "hello rsa".toBytes();
	MemoryRange<u8> dig = SHA256.hash(msg);
	MemoryRange<u8> pfx = Hex.decode("3031300d060960864801650304020105000420");
	// 3a. Bad DigestInfo byte
	MemoryRange<u8> em1 = MemoryRange.allocate<u8>(128);
	em1[1] = 0x01;
	for (i64 i = 2; i < 76; i += 1) {{ em1[i] = 0xff; }}
	for (i64 i = 0; i < 19; i += 1) {{ em1[77 + i] = pfx[i]; }}
	for (i64 i = 0; i < 32; i += 1) {{ em1[96 + i] = dig[i]; }}
	em1[77] = em1[77] ^ 1;
	bool bBadDi = !RSA.verifyPKCS1v15(pub, msg, BigInt.fromBigEndian(em1).modPow(dBig, pub.n).toBigEndian(128));
	// 3b. Fewer than 8 0xFF padding bytes
	MemoryRange<u8> em2 = MemoryRange.allocate<u8>(128);
	em2[1] = 0x01;
	for (i64 i = 2; i < 9; i += 1) {{ em2[i] = 0xff; }}
	for (i64 i = 0; i < 19; i += 1) {{ em2[77 + i] = pfx[i]; }}
	for (i64 i = 0; i < 32; i += 1) {{ em2[96 + i] = dig[i]; }}
	bool bShortPs = !RSA.verifyPKCS1v15(pub, msg, BigInt.fromBigEndian(em2).modPow(dBig, pub.n).toBigEndian(128));
	// 3c. Trailing extra byte after DigestInfo
	MemoryRange<u8> em3 = MemoryRange.allocate<u8>(128);
	em3[1] = 0x01;
	for (i64 i = 2; i < 75; i += 1) {{ em3[i] = 0xff; }}
	for (i64 i = 0; i < 19; i += 1) {{ em3[76 + i] = pfx[i]; }}
	for (i64 i = 0; i < 32; i += 1) {{ em3[95 + i] = dig[i]; }}
	em3[127] = 0x42;
	bool bTrail = !RSA.verifyPKCS1v15(pub, msg, BigInt.fromBigEndian(em3).modPow(dBig, pub.n).toBigEndian(128));
	// 3d. Signature integer s >= n
	bool bSGeN = !RSA.verifyPKCS1v15(pub, msg, pub.n.toBigEndian(128));
	// 3e. PSS negative tests: bad 0xBC trailer, non-zero top masked bit, wrong saltLen
	MemoryRange<u8> pssGood = RSA.signPSS(priv, msg);
	MemoryRange<u8> pssEm = BigInt.fromBigEndian(pssGood).modPow(pub.e, pub.n).toBigEndian(128);
	MemoryRange<u8> pssBadBc = MemoryRange.allocate<u8>(128);
	pssBadBc.copyFrom(pssEm);
	pssBadBc[127] = 0xbd;
	bool pBadBc = !RSA.verifyPSS(pub, msg, BigInt.fromBigEndian(pssBadBc).modPow(dBig, pub.n).toBigEndian(128));
	MemoryRange<u8> pssTopBit = MemoryRange.allocate<u8>(128);
	pssTopBit.copyFrom(pssEm);
	pssTopBit[0] = 0x80;
	bool pTopBit = !RSA.verifyPSS(pub, msg, BigInt.fromBigEndian(pssTopBit).modPow(dBig, pub.n).toBigEndian(128));
	bool pWrongSalt = !RSA.verifyPSS(pub, msg, pssGood, 16);
	Console.print(bBadDi && bShortPs && bTrail && bSGeN && pBadBc && pTopBit && pWrongSalt);

	// 4. Ed25519 non-canonical -0 (x == 0, sign == 1) rejection
	MemoryRange<u8> empty = MemoryRange.allocate<u8>(0);
	MemoryRange<u8> negZeroPub = Hex.decode("0100000000000000000000000000000000000000000000000000000000000080");
	Console.print(!Ed25519.verify(negZeroPub, empty, MemoryRange.allocate<u8>(64)));

	// 5. BigInt/MontgomeryContext/RSAPrivateKey validation + modPowConstantTime + SecretStream post-Final rekey
	bool badMont = true;
	try {{ MontgomeryContext(BigInt.zero()); badMont = false; }} catch (InvalidArgumentError e) {{}}
	try {{ MontgomeryContext(BigInt.one()); badMont = false; }} catch (InvalidArgumentError e) {{}}
	try {{ MontgomeryContext(BigInt.fromU64(42)); badMont = false; }} catch (InvalidArgumentError e) {{}}
	bool badDiv = false;
	try {{ BigInt.fromU64(10).divMod(BigInt.zero()); }} catch (ArithmeticError e) {{ badDiv = true; }}
	bool badRsaE = false;
	try {{ RSAPrivateKey(pub.n, BigInt.fromU64(2), BigInt.fromU64(3)); }} catch (InvalidKeyError e) {{ badRsaE = true; }}
	BigInt m256 = BigInt.fromHex("ffffffff00000001000000000000000000000000ffffffffffffffffffffffff");
	BigInt bVal = BigInt.fromU64(1234567);
	bool ctEq = bVal.modPowConstantTime(BigInt.zero(), m256, 256).compare(BigInt.one()) == 0
		&& bVal.modPowConstantTime(BigInt.one(), m256, 256).compare(bVal) == 0
		&& bVal.modPowConstantTime(BigInt.fromU64(65537), m256, 256).compare(bVal.modPow(BigInt.fromU64(65537), m256)) == 0;
	SecretStreamPush ssPush = SecretStreamPush.init(xKey);
	bool badRekey = false;
	try {{
		ssPush.push("bye".toBytes(), empty, SecretStreamTag.Final);
		try {{ ssPush.rekey(); }} catch (StateError e) {{ badRekey = true; }}
	}} finally {{
		ssPush.close();
	}}
	Console.print(badMont && badDiv && badRsaE && ctEq && badRekey);
}}
""")
        expected = [
            "bd6d179d3e83d43b9576579493c0e939572a1700252bfaccbed2902c21396cbb731c7f1b0b4aa6440bf3a82f4eda7e39ae64c6708c54c216cb96b72e1213b4522f8c9ba40db5d945b11b69b982c1bb9e3f3fac2bc369488f76b2383565d3fff921f9664c97637da9768812f615c68b13b52e",
            "c0875924c1c7987947deafd8780acf49",
            "0460fed4ba255a9d31c961eb74c6356d68c049b8923b61fa6ce669622e60f29fb67903fe1008b8bc99a41ae9e95628bc64f2f1b20c2d7e9f5177a3c294d4462299",
            "efd48b2aacb6a8fd1140dd9cd45e81d69d2c877b56aaf991c34d0ea84eaf3716f7cb1c942d657c41d436c7a1b6e29f65f3e900dbb9aff4064dc4ab2f843acda8",
            "true",
            "true",
            "true",
            "true",
            "true",
        ]
        self.assertEqual(lines, expected)


if __name__ == "__main__":
    unittest.main()
