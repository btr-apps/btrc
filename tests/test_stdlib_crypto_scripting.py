"""Comprehensive authoritative vector and sandbox tests for `Library.Crypto` and `Library.Scripting`.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python python3 -B -m unittest tests/test_limits.py tests/test_stdlib_crypto_scripting.py
"""

from __future__ import annotations

import hashlib
import hmac
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402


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
        dep_lines = "".join(f"dependency {d};\n" for d in deps)
        (pkg / "package.btrd").write_text(f"package {pkg.name};\n{dep_lines}")
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, self._store, jobs=4)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = subprocess.run([res.executable], check=True, capture_output=True, text=True, timeout=60)
        return proc.stdout.splitlines()

    def _build_diagnostics(self, deps: list[str], code: str) -> list[str]:
        type(self)._counter += 1
        pkg = Path(self._tmp.name) / f"{self.__class__.__name__}_err_{type(self)._counter}"
        pkg.mkdir(parents=True, exist_ok=True)
        dep_lines = "".join(f"dependency {d};\n" for d in deps)
        (pkg / "package.btrd").write_text(f"package {pkg.name};\n{dep_lines}")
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
import Library.Crypto.{BLAKE2b, BLAKE2s, Digest, Errors, Legacy, SHA256, SHA512};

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
	Console.print(digestOk ? namedCurveOid(NamedCurve.Ed25519) : "bad");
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
import Library.Crypto.{ConstantTime, Errors, HKDF, HMAC, PBKDF2};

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
	string uEnc = Base64.encodeUrl(urlBytes);
	Console.print(uEnc);
	Console.print(Hex.encode(Base64.decodeUrl(uEnc)));
	bool badB64 = false;
	try {
		Base64.decode("Zg==");
		Base64.decode("Zh=="); // non-canonical low bits in 'h' (index 33, low 4 bits = 1 != 0)
	} catch (FormatError e) {
		badB64 = true;
	}
	Console.print(badB64);

	// ConstantTime helpers & wipe
	Console.print(ConstantTime.selectU8(true, 0xaa, 0x55) == 0xaa);
	Console.print(ConstantTime.selectU64(false, 11, 22) == 22);
	var (sa, sb) = ConstantTime.cswapU64(1, 100, 200);
	Console.print(sa == 200 && sb == 100);
	MemoryRange<u8> secret = Hex.decode("deadbeefcafebabe");
	ConstantTime.wipe(secret);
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
import Library.Crypto.{AESGCM, ChaCha20, ConstantTime, Errors, Poly1305, SecretStream};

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
	Console.print(Hex.encode(cSealed.slice(0, 16)));
	Console.print(Hex.encode(cSealed.slice(cSealed.length - 16, 16)));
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
	Console.print(Hex.encode(gcm4.slice(0, 16)));
	Console.print(Hex.encode(gcm4.slice(gcm4.length - 16, 16)));
	Console.print(ConstantTime.equals(AESGCM.open(k128, iv128, gcm4, aad128), pt128));

	// 5. NIST SP 800-38D AES-256-GCM Test Case 16 (with AAD) + tampered tag & AAD rejection
	MemoryRange<u8> k256 = Hex.decode("feffe9928665731c6d6a8f9467308308feffe9928665731c6d6a8f9467308308");
	MemoryRange<u8> gcm16 = AESGCM.seal(k256, iv128, pt128, aad128);
	Console.print(Hex.encode(gcm16.slice(0, 16)));
	Console.print(Hex.encode(gcm16.slice(gcm16.length - 16, 16)));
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
import Library.Crypto.{{BigInt, Channel, ConstantTime, ECDH, ECDSA, Ed25519, Errors, KeyPair, Keys, RSA, SecretStream, SystemRandom, X25519}};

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
	box.c = SecureChannel.createInitiator(sharedAB);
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
	BigInt sBad = BigInt.fromLittleEndian(sig1.slice(32, 32)).add(orderL);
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
	KeyPair pa = ECDH.generateKeyPairP256();
	KeyPair pb = ECDH.generateKeyPairP256();
	MemoryRange<u8> pSec1 = ECDH.sharedSecret(NamedCurve.P256, pa.secretKey, pb.publicKey);
	MemoryRange<u8> pSec2 = ECDH.sharedSecret(NamedCurve.P256, pb.secretKey, pa.publicKey);
	Console.print(ConstantTime.equals(pSec1, pSec2));
	MemoryRange<u8> ecSigA = ECDSA.signP256(pa.secretKey, "deterministic".toBytes());
	MemoryRange<u8> ecSigB = ECDSA.signP256(pa.secretKey, "deterministic".toBytes());
	Console.print(ConstantTime.equals(ecSigA, ecSigB));
	Console.print(ECDSA.verifyP256(pa.publicKey, "deterministic".toBytes(), ecSigA));
	Console.print(ECDSA.verifyP256(pa.publicKey, "modified".toBytes(), ecSigA));

	// 4. RSA PKCS#1 v1.5 & RSASSA-PSS (SHA-256 / MGF1-SHA256)
	RSAPrivateKey rsaPriv = RSAPrivateKey.fromHex("{rsa_n}", "{rsa_e}", "{rsa_d}");
	RSAPublicKey rsaPub = rsaPriv.publicKey();
	MemoryRange<u8> pkcsSig = RSA.signPkcs1v15(rsaPriv, "hello rsa".toBytes());
	Console.print(Hex.encode(pkcsSig));
	Console.print(RSA.verifyPkcs1v15(rsaPub, "hello rsa".toBytes(), pkcsSig));
	Console.print(RSA.verifyPkcs1v15(rsaPub, "wrong msg".toBytes(), pkcsSig));
	MemoryRange<u8> pssSig = RSA.signPss(rsaPriv, "hello pss".toBytes());
	Console.print(RSA.verifyPss(rsaPub, "hello pss".toBytes(), pssSig));
	Console.print(RSA.verifyPss(rsaPub, "bad pss".toBytes(), pssSig));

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

	SecureChannel chA = SecureChannel.createInitiator(sharedAB);
	try {{
		SecureChannel chB = SecureChannel.createResponder(sharedAB);
		try {{
			chA.acceptPeerHeader(chB.outboundHeader());
			chB.acceptPeerHeader(chA.outboundHeader());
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
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.Channel;\nvoid main() { SecureChannel c = SecureChannel.createInitiator(MemoryRange.allocate<u8>(32)); Console.print(c.isClosed); }\n", "E0141"),
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.SecretStream;\nvoid main() { SecretStreamPush s = SecretStreamPush.init(MemoryRange.allocate<u8>(32)); Console.print(s.isClosed); }\n", "E0141"),
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.SecretStream;\nvoid main() { SecretStreamPull s = SecretStreamPull.init(MemoryRange.allocate<u8>(32), MemoryRange.allocate<u8>(24)); Console.print(s.isClosed); }\n", "E0141"),
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.Field25519;\nvoid main() { Field25519 f = Field25519.zero(); }\n", ""),
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.ECDH;\nvoid main() { P256Point p = P256Point.infinity(); }\n", ""),
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.X25519;\nvoid main() { X25519.scalarMultRaw(MemoryRange.allocate<u8>(32), MemoryRange.allocate<u8>(32)); }\n", ""),
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.AESGCM;\nvoid main() { AESGCMKey k = AESGCMKey(MemoryRange.allocate<u8>(16)); k.encryptBlock(MemoryRange.allocate<u8>(16), MemoryRange.allocate<u8>(16)); }\n", ""),
            (["Library.Core", "Library.Crypto"], "import Library.Crypto.RSA;\nvoid main() { RSA.mgf1Sha256(MemoryRange.allocate<u8>(4), 4); }\n", ""),
            (["Library.Core", "Library.Scripting"], "import Library.Scripting.Lexer;\nvoid main() { ScriptLexer l = ScriptLexer(\"1\"); }\n", ""),
            (["Library.Core", "Library.Scripting"], "import Library.Scripting.{Permissions, VM};\nvoid main() { ScriptVM v = ScriptVM(ScriptPermissions()); Console.print(v.globals.length); }\n", ""),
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
import Library.Crypto.{{BigInt, ChaCha20, ConstantTime, ECDH, ECDSA, Ed25519, Errors, RSA, SHA256, SecretStream}};

void main() {{
	// 1. Authoritative draft-irtf-cfrg-xchacha §A.3.1 vector
	MemoryRange<u8> xKey = Hex.decode("808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9f");
	MemoryRange<u8> xNonce = Hex.decode("404142434445464748494a4b4c4d4e4f5051525354555657");
	MemoryRange<u8> xAad = Hex.decode("50515253c0c1c2c3c4c5c6c7");
	MemoryRange<u8> xPt = "Ladies and Gentlemen of the class of '99: If I could offer you only one tip for the future, sunscreen would be it.".toBytes();
	MemoryRange<u8> xSealed = XChaCha20Poly1305.seal(xKey, xNonce, xPt, xAad);
	Console.print(Hex.encode(xSealed.slice(0, xPt.length)));
	Console.print(Hex.encode(xSealed.slice(xPt.length, 16)));

	// 2. Authoritative RFC 6979 §A.2.5 P-256 SHA-256 "sample" vector + negative ECDSA verify
	MemoryRange<u8> rfcPriv = Hex.decode("c9afa9d845ba75166b5c215767b1d6934e50c3db36e89b127b8a622b120f6721");
	MemoryRange<u8> rfcPub = ECDH.publicKeyP256(rfcPriv);
	MemoryRange<u8> rfcSig = ECDSA.signP256(rfcPriv, "sample".toBytes());
	Console.print(Hex.encode(rfcPub));
	Console.print(Hex.encode(rfcSig));
	Console.print(ECDSA.verifyP256(rfcPub, "sample".toBytes(), rfcSig));
	MemoryRange<u8> z32 = MemoryRange.allocate<u8>(32);
	MemoryRange<u8> nBytes = BigInt.fromHex("ffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551").toBigEndian(32);
	MemoryRange<u8> badSig = MemoryRange.allocate<u8>(64);
	// r == 0, s == 0, r >= n, s >= n, off-curve pubkey
	badSig.copyFrom(rfcSig);
	for (i64 i = 0; i < 32; i += 1) {{ badSig[i] = z32[i]; }}
	bool r0Fail = !ECDSA.verifyP256(rfcPub, "sample".toBytes(), badSig);
	badSig.copyFrom(rfcSig);
	for (i64 i = 0; i < 32; i += 1) {{ badSig[32 + i] = z32[i]; }}
	bool s0Fail = !ECDSA.verifyP256(rfcPub, "sample".toBytes(), badSig);
	badSig.copyFrom(rfcSig);
	for (i64 i = 0; i < 32; i += 1) {{ badSig[i] = nBytes[i]; }}
	bool rGeNFail = !ECDSA.verifyP256(rfcPub, "sample".toBytes(), badSig);
	badSig.copyFrom(rfcSig);
	for (i64 i = 0; i < 32; i += 1) {{ badSig[32 + i] = nBytes[i]; }}
	bool sGeNFail = !ECDSA.verifyP256(rfcPub, "sample".toBytes(), badSig);
	MemoryRange<u8> offCurve = MemoryRange.allocate<u8>(65);
	offCurve.copyFrom(rfcPub);
	offCurve[64] = offCurve[64] ^ 1;
	bool offFail = !ECDSA.verifyP256(offCurve, "sample".toBytes(), rfcSig);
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
	bool bBadDi = !RSA.verifyPkcs1v15(pub, msg, BigInt.fromBigEndian(em1).modPow(dBig, pub.n).toBigEndian(128));
	// 3b. Fewer than 8 0xFF padding bytes
	MemoryRange<u8> em2 = MemoryRange.allocate<u8>(128);
	em2[1] = 0x01;
	for (i64 i = 2; i < 9; i += 1) {{ em2[i] = 0xff; }}
	for (i64 i = 0; i < 19; i += 1) {{ em2[77 + i] = pfx[i]; }}
	for (i64 i = 0; i < 32; i += 1) {{ em2[96 + i] = dig[i]; }}
	bool bShortPs = !RSA.verifyPkcs1v15(pub, msg, BigInt.fromBigEndian(em2).modPow(dBig, pub.n).toBigEndian(128));
	// 3c. Trailing extra byte after DigestInfo
	MemoryRange<u8> em3 = MemoryRange.allocate<u8>(128);
	em3[1] = 0x01;
	for (i64 i = 2; i < 75; i += 1) {{ em3[i] = 0xff; }}
	for (i64 i = 0; i < 19; i += 1) {{ em3[76 + i] = pfx[i]; }}
	for (i64 i = 0; i < 32; i += 1) {{ em3[95 + i] = dig[i]; }}
	em3[127] = 0x42;
	bool bTrail = !RSA.verifyPkcs1v15(pub, msg, BigInt.fromBigEndian(em3).modPow(dBig, pub.n).toBigEndian(128));
	// 3d. Signature integer s >= n
	bool bSGeN = !RSA.verifyPkcs1v15(pub, msg, pub.n.toBigEndian(128));
	// 3e. PSS negative tests: bad 0xBC trailer, non-zero top masked bit, wrong saltLen
	MemoryRange<u8> pssGood = RSA.signPss(priv, msg);
	MemoryRange<u8> pssEm = BigInt.fromBigEndian(pssGood).modPow(pub.e, pub.n).toBigEndian(128);
	MemoryRange<u8> pssBadBc = MemoryRange.allocate<u8>(128);
	pssBadBc.copyFrom(pssEm);
	pssBadBc[127] = 0xbd;
	bool pBadBc = !RSA.verifyPss(pub, msg, BigInt.fromBigEndian(pssBadBc).modPow(dBig, pub.n).toBigEndian(128));
	MemoryRange<u8> pssTopBit = MemoryRange.allocate<u8>(128);
	pssTopBit.copyFrom(pssEm);
	pssTopBit[0] = 0x80;
	bool pTopBit = !RSA.verifyPss(pub, msg, BigInt.fromBigEndian(pssTopBit).modPow(dBig, pub.n).toBigEndian(128));
	bool pWrongSalt = !RSA.verifyPss(pub, msg, pssGood, 16);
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


class TestStdlibScripting(_SharedStoreTestCase):
    def test_language_semantics_closures_collections_try_catch_and_host_callbacks(self):
        lines = self._run(["Library.Core", "Library.Scripting"], r"""
import Library.Scripting.{Bytecode, Engine, Error, Value};

void main() {
	ScriptEngine eng = ScriptEngine();

	// 1. Pratt precedence, unary, ternary, and short-circuit && / ||
	Console.print(eng.eval("2 + 3 * 4 - 10 / 2 + 7 % 4").toString());
	Console.print(eng.eval("!(3 > 5) ? (2 == 2 ? 10 : 20) : 30").toString());
	Console.print(eng.eval("let hits = 0; fn bump(v) { hits += 1; return v; } let a = false && bump(true); let b = true || bump(false); hits").toString());

	// 2. Recursion (Fibonacci) + lexical closures with mutable capture + arrow lambdas
	Console.print(eng.eval("fn fib(n) { if (n <= 1) { return n; } return fib(n - 1) + fib(n - 2); } fib(12)").toString());
	Console.print(eng.eval("fn counter(init) { let v = init; return (step) => { v += step; return v; }; } let c = counter(10); let r1 = c(3); let r2 = c(5); r1 * 100 + r2").toString());
	Console.print(eng.eval("let sq = x => x * x; sq(9)").toString());

	// 3. Lists, maps, indexing, member access, loops (for-in, C-for, break/continue), builtins
	Console.print(eng.eval("let xs = [10, 20, 30]; xs[1] += 5; push(xs, 40); let total = 0; for (let x in xs) { if (x == 10) { continue; } total += x; } total").toString());
	Console.print(eng.eval("let m = { name: \"btrc\", score: 10 }; m.score += 32; m.name + \":\" + str(m.score) + \":\" + str(contains(m, \"score\"))").toString());
	Console.print(eng.eval("let s = 0; for (let i = 0; i < 10; i += 1) { if (i == 5) { break; } s += i; } join(split(\"a,b,c\", \",\"), \"-\") + \":\" + str(s) + \":\" + str(len(range(1, 5)))").toString());

	// 4. try / catch / throw across function frames & runtime errors (div by zero)
	Console.print(eng.eval("fn boom() { throw \"bad-input\"; } let out = \"\"; try { boom(); } catch (e) { out = \"caught:\" + e; } out").toString());
	Console.print(eng.eval("let out = \"\"; try { let z = 10 / 0; } catch (e) { out = e; } out").toString());

	// 5. First-class host callbacks, globals, call(), print output capture, and disassembly
	eng.setGlobal("taxRate", ScriptValue.ofInt(10));
	eng.registerHostFunction("addTax", (Vector<ScriptValue> args) => ScriptValue.ofInt(args[0].asInt() + args[1].asInt()));
	eng.eval("fn invoice(base) { let total = addTax(base, taxRate); print(\"total\", total); return total; }");
	Vector<ScriptValue> callArgs = Vector<ScriptValue>(1);
	callArgs.push(ScriptValue.ofInt(90));
	Console.print(eng.call("invoice", callArgs).toString());
	Vector<string> printed = eng.output();
	Console.print(printed.length == 1 ? printed[0] : "wrong");

	CompiledScript cs = eng.compile("1 + 2");
	ScriptValue sumVal = eng.run(cs);
	bool propsOk = sumVal.isInt && sumVal.isTruthy && !sumVal.isNull && eng.instructionsUsed > 0;
	string extraBuiltins = eng.eval("let arr = [3, 1, 2]; let last = pop(arr); str(abs(-7)) + \":\" + str(min(4, 2)) + \":\" + str(max(4, 2)) + \":\" + str(last) + \":\" + str(contains(arr, 1)) + \":\" + str(len(keys({a:1,b:2}))) + \":\" + str(len(values({a:1,b:2}))) + \":\" + str(len(range(3)))").toString();
	Console.print(cs.disassemble().contains("ADD") && propsOk && extraBuiltins == "7:2:4:2:true:2:2:3");
}
""")
        expected = [
            "12", "10", "0", "144", "1318", "81", "95", "btrc:42:true",
            "a-b-c:10:4", "caught:bad-input", "division by zero", "100", "total 100", "true",
        ]
        self.assertEqual(lines, expected)

    def test_strict_sandbox_uncatchable_budgets_depth_memory_and_permissions(self):
        lines = self._run(["Library.Core", "Library.Scripting"], r"""
import Library.Scripting.{Engine, Error, Permissions, VM, Value};

void main() {
	// 1. Infinite loop hits ScriptBudgetError and CANNOT be caught by script try/catch!
	ScriptEngine eng1 = ScriptEngine(ScriptPermissions.strict(300, 16, 100));
	bool loopCaughtAsBudget = false;
	try {
		eng1.eval("try { while (true) {} } catch (e) { 12345 }");
	} catch (ScriptBudgetError e) {
		loopCaughtAsBudget = true;
	}
	Console.print(loopCaughtAsBudget);

	// 2. Deep recursion hits call-depth ScriptBudgetError and CANNOT be caught by script try/catch!
	ScriptEngine eng2 = ScriptEngine(ScriptPermissions.strict(50000, 10, 500));
	bool depthCaughtAsBudget = false;
	try {
		eng2.eval("fn dive(n) { return dive(n + 1); } try { dive(0); } catch (e) { 0 }");
	} catch (ScriptBudgetError e) {
		depthCaughtAsBudget = true;
	}
	Console.print(depthCaughtAsBudget);

	// 3. Memory allocation bomb hits memory ScriptBudgetError (uncatchable)!
	ScriptPermissions memPerms = ScriptPermissions.strict(50000, 16, 20);
	memPerms.allowBuiltin("range");
	ScriptEngine eng3 = ScriptEngine(memPerms);
	bool memCaughtAsBudget = false;
	try {
		eng3.eval("try { range(100); } catch (e) { 0 }");
	} catch (ScriptBudgetError e) {
		memCaughtAsBudget = true;
	}
	Console.print(memCaughtAsBudget);

	// 4. Disallowed builtin throws uncatchable ScriptSandboxError!
	ScriptEngine eng4 = ScriptEngine(ScriptPermissions.strict(5000, 16, 100));
	bool disallowedHit = false;
	try {
		eng4.eval("try { len([1, 2, 3]); } catch (e) { 0 }");
	} catch (ScriptSandboxError e) {
		disallowedHit = true;
	}
	Console.print(disallowedHit);

	// 5. Read-only sandbox forbids index mutation and push() with uncatchable ScriptSandboxError!
	ScriptEngine eng5 = ScriptEngine(ScriptPermissions.readOnly());
	bool roIndexHit = false;
	try {
		eng5.eval("let a = [1, 2]; try { a[0] = 9; } catch (e) { 0 }");
	} catch (ScriptSandboxError e) {
		roIndexHit = true;
	}
	bool roPushHit = false;
	try {
		eng5.eval("let b = [1, 2]; try { push(b, 3); } catch (e) { 0 }");
	} catch (ScriptSandboxError e) {
		roPushHit = true;
	}
	Console.print(roIndexHit && roPushHit);

	// 6. Compile error carries line info + ScriptPermissions mutation isolation & negative quota rejection
	bool compileErr = false;
	try { eng5.compile("let x = 1 +\n \"unterminated"); } catch (ScriptCompileError e) { compileErr = e.line == 2; }
	ScriptPermissions isoP = ScriptPermissions.strict(5000, 16, 100);
	ScriptEngine engIso = ScriptEngine(isoP);
	isoP.allowAllBuiltins = true;
	isoP.allowBuiltin("len");
	ScriptPermissions snapP = engIso.permissions;
	snapP.allowAllBuiltins = true;
	snapP.allowBuiltin("len");
	bool permIsoOk = false;
	try { engIso.eval("len([1, 2])"); } catch (ScriptSandboxError e) { permIsoOk = true; }
	bool negQuotaOk = false;
	try { ScriptPermissions.strict(-1, 16, 100); } catch (InvalidArgumentError e) { negQuotaOk = true; }
	ScriptPermissions negP = ScriptPermissions();
	negP.maxCallDepth = -5;
	bool negVmOk = false;
	try { ScriptVM(negP); } catch (InvalidArgumentError e) { negVmOk = true; }
	Console.print(compileErr && permIsoOk && negQuotaOk && negVmOk);
}
""")
        self.assertEqual(lines, ["true"] * 6)

    def test_adversarial_sandbox_recursion_cycles_bytecode_and_numerics(self):
        lines = self._run(["Library.Core", "Library.Scripting"], r"""
import Library.Scripting.{Bytecode, Engine, Error, OpcodeTable, Permissions, VM, Value};

void main() {
	// 1. String concat bomb MUST throw uncatchable ScriptBudgetError before allocating MBs!
	ScriptEngine eBomb = ScriptEngine(ScriptPermissions.strict(50000, 16, 200));
	bool concatHit = false;
	try {
		eBomb.eval("let s = \"xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx\"; try { for (let i = 0; i < 18; i += 1) { s = s + s; } } catch (e) { 0 }");
	} catch (ScriptBudgetError e) {
		concatHit = true;
	}
	// 2. join() and str() amplification bombs MUST throw uncatchable ScriptBudgetError!
	ScriptPermissions ampP = ScriptPermissions.strict(50000, 16, 90);
	ampP.allowBuiltin("push");
	ampP.allowBuiltin("join");
	ampP.allowBuiltin("str");
	bool joinHit = false;
	try {
		ScriptEngine(ampP).eval("let s = \"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\"; let xs = []; for (let i = 0; i < 50; i += 1) { push(xs, s); } try { join(xs, s); } catch (e) { 0 }");
	} catch (ScriptBudgetError e) {
		joinHit = true;
	}
	bool strHit = false;
	try {
		ScriptEngine(ampP).eval("let s = \"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\"; let xs = []; for (let i = 0; i < 50; i += 1) { push(xs, s); } try { str(xs); } catch (e) { 0 }");
	} catch (ScriptBudgetError e) {
		strHit = true;
	}
	bool throwBombHit = false;
	try {
		ScriptEngine(ampP).eval("let s = \"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\"; let xs = []; for (let i = 0; i < 50; i += 1) { push(xs, s); } try { throw xs; } catch (e) { 0 }");
	} catch (ScriptBudgetError e) {
		throwBombHit = true;
	}
	Console.print(concatHit && joinHit && strHit && throwBombHit);

	// 3. Deep compiler nesting (parens, blocks, else-if chain) throws ScriptCompileError cleanly (NO SIGSEGV!)
	ScriptEngine eng = ScriptEngine();
	StringBuilder deepExpr = StringBuilder();
	for (i64 i = 0; i < 2000; i += 1) { deepExpr.append("("); }
	deepExpr.append("1");
	for (i64 i = 0; i < 2000; i += 1) { deepExpr.append(")"); }
	bool deepExprErr = false;
	try { eng.compile(deepExpr.toString()); } catch (ScriptCompileError e) { deepExprErr = true; }
	StringBuilder deepBlk = StringBuilder();
	for (i64 i = 0; i < 120; i += 1) { deepBlk.append("{ "); }
	deepBlk.append("1;");
	for (i64 i = 0; i < 120; i += 1) { deepBlk.append(" }"); }
	bool deepBlkErr = false;
	try { eng.compile(deepBlk.toString()); } catch (ScriptCompileError e) { deepBlkErr = true; }
	StringBuilder deepIf = StringBuilder();
	deepIf.append("if (false) { 1; }");
	for (i64 i = 0; i < 110; i += 1) { deepIf.append(" else if (false) { 1; }"); }
	bool deepIfErr = false;
	try { eng.compile(deepIf.toString()); } catch (ScriptCompileError e) { deepIfErr = true; }
	Console.print(deepExprErr && deepBlkErr && deepIfErr);

	// 4. Cyclic list/map str() and == NEVER SIGSEGV!
	string cycList = eng.eval("let a = [1]; a[0] = a; str(a)").toString();
	string cycMap = eng.eval("let m = { k: 1 }; m.self = m; str(m)").toString();
	string cycEq = eng.eval("let a = [1]; a[0] = a; let b = [1]; b[0] = b; let hit = false; try { let r = a == b; } catch (e) { hit = true; } hit").toString();
	Console.print(cycList.contains("...") && cycMap.contains("...") && cycEq == "true");

	// 5. Malformed bytecode (empty, Jump -1, Const 99, MakeList 10, MakeMap/Call i64.max, entry upval, fwd closure, fall-off TryHandler, PopTry)
	ScriptVM vm = ScriptVM(ScriptPermissions());
	bool badEmpty = false;
	try { vm.run(CompiledScript(Vector<CompiledFunction>())); } catch (ScriptRuntimeError e) { badEmpty = true; }
	bool badJump = false;
	try { CompiledFunction f = CompiledFunction("b"); f.chunk.emit(ScriptOpcode.Jump, -1, 0, 1); Vector<CompiledFunction> fs = Vector<CompiledFunction>(); fs.push(f); vm.run(CompiledScript(fs)); } catch (ScriptRuntimeError e) { badJump = true; }
	bool badConst = false;
	try { CompiledFunction f = CompiledFunction("b"); f.chunk.emit(ScriptOpcode.Const, 99, 0, 1); Vector<CompiledFunction> fs = Vector<CompiledFunction>(); fs.push(f); vm.run(CompiledScript(fs)); } catch (ScriptRuntimeError e) { badConst = true; }
	bool badList = false;
	try { CompiledFunction f = CompiledFunction("b"); f.chunk.emit(ScriptOpcode.MakeList, 10, 0, 1); Vector<CompiledFunction> fs = Vector<CompiledFunction>(); fs.push(f); vm.run(CompiledScript(fs)); } catch (ScriptRuntimeError e) { badList = true; }
	bool badMapMax = false;
	try { CompiledFunction f = CompiledFunction("b"); f.chunk.emit(ScriptOpcode.MakeMap, 9223372036854775807, 0, 1); Vector<CompiledFunction> fs = Vector<CompiledFunction>(); fs.push(f); vm.run(CompiledScript(fs)); } catch (ScriptRuntimeError e) { badMapMax = true; }
	bool badCallMax = false;
	try { CompiledFunction f = CompiledFunction("b"); f.chunk.emit(ScriptOpcode.LoadNull, 0, 0, 1); f.chunk.emit(ScriptOpcode.Call, 9223372036854775807, 0, 1); Vector<CompiledFunction> fs = Vector<CompiledFunction>(); fs.push(f); vm.run(CompiledScript(fs)); } catch (ScriptRuntimeError e) { badCallMax = true; }
	bool badEntryCap = false;
	try { CompiledFunction f = CompiledFunction("b"); f.captures.push((0, true)); Vector<CompiledFunction> fs = Vector<CompiledFunction>(); fs.push(f); vm.run(CompiledScript(fs)); } catch (ScriptRuntimeError e) { badEntryCap = true; }
	bool badFwdCap = false;
	try { CompiledFunction f0 = CompiledFunction("e"); f0.chunk.emit(ScriptOpcode.MakeClosure, 1, 0, 1); CompiledFunction f1 = CompiledFunction("c"); f1.captures.push((0, true)); Vector<CompiledFunction> fs = Vector<CompiledFunction>(); fs.push(f0); fs.push(f1); vm.run(CompiledScript(fs)); } catch (ScriptRuntimeError e) { badFwdCap = true; }
	// Fall-off-the-end callee with dangling PushTry must unwind tryHandlers cleanly so caller Throw does not jump into dead callee!
	bool fallOffOk = false;
	try {
		CompiledFunction f0 = CompiledFunction("e");
		f0.chunk.emit(ScriptOpcode.MakeClosure, 1, 0, 1);
		f0.chunk.emit(ScriptOpcode.Call, 0, 0, 1);
		f0.chunk.emit(ScriptOpcode.Throw, 0, 0, 1);
		CompiledFunction f1 = CompiledFunction("c");
		f1.localCount = 1;
		f1.chunk.emit(ScriptOpcode.PushTry, 1, 0, 1);
		Vector<CompiledFunction> fs = Vector<CompiledFunction>();
		fs.push(f0);
		fs.push(f1);
		vm.run(CompiledScript(fs));
	} catch (ScriptRuntimeError e) { fallOffOk = true; }
	bool badPopTry = false;
	try { CompiledFunction f = CompiledFunction("b"); f.chunk.emit(ScriptOpcode.PopTry, 0, 0, 1); Vector<CompiledFunction> fs = Vector<CompiledFunction>(); fs.push(f); vm.run(CompiledScript(fs)); } catch (ScriptRuntimeError e) { badPopTry = true; }
	Console.print(badEmpty && badJump && badConst && badList && badMapMax && badCallMax && badEntryCap && badFwdCap && fallOffOk && badPopTry);

	// 6. Variant-exact constant interning: Int(1) != Float(1.0)
	Console.print(eng.eval("let a = 1; let b = 1.0; type(a) + \":\" + type(b) + \":\" + str(b / 2)").toString());

	// 7. for-in uses OpLen (works under strict no-builtins AND shadowed let len = 999)
	ScriptEngine eStrict = ScriptEngine(ScriptPermissions.strict(5000, 16, 100));
	Console.print(eStrict.eval("let len = 999; let s = 0; for (let x in [10, 20, 30]) { s += x; } s + len").toString());

	// 8. int(Inf/NaN/out-of-range), range() overflow safety, exact i64 compare, i64.min / -1
	string intInf = eng.eval("let r = \"ok\"; try { int(1e300 * 1e300); } catch (e) { r = \"err\"; } r").toString();
	string intBig = eng.eval("let r = \"ok\"; try { int(1e30); } catch (e) { r = \"err\"; } r").toString();
	string rngPos = eng.eval("str(range(9223372036854775800, 9223372036854775807, 10))").toString();
	string rngNeg = eng.eval("str(range(-9223372036854775800, -9223372036854775807, -10))").toString();
	string i64Cmp = eng.eval("9007199254740992 < 9007199254740993 && 9007199254740993 > 9007199254740992").toString();
	string minDiv = eng.eval("let m = -9223372036854775807 - 1; let r = \"ok\"; try { let z = m / -1; } catch (e) { r = e; } r").toString();
	Console.print(f"{intInf}|{intBig}|{rngPos}|{rngNeg}|{i64Cmp}|{minDiv}");

	// 9. Read-only sandbox blocks SetGlobal & DefineGlobal overwrite + hex overflow + post-verify bytecode mutation isolation
	ScriptEngine eRo = ScriptEngine(ScriptPermissions.readOnly());
	eRo.setGlobal("cfg", ScriptValue.ofInt(1));
	bool roGlobalHit = false;
	try { eRo.eval("try { cfg = 2; } catch (e) { 0 }"); } catch (ScriptSandboxError e) { roGlobalHit = true; }
	bool roRedefHit = false;
	try { eRo.eval("let cfg = 2;"); } catch (ScriptSandboxError e) { roRedefHit = true; }
	bool hexOvfHit = false;
	try { eng.compile("0x8000000000000000"); } catch (ScriptCompileError e) { hexOvfHit = true; }
	CompiledScript isoCs = eng.compile("fn get42() { mutate(); return 42; } get42()");
	ScriptVM isoVm = ScriptVM(ScriptPermissions.standard());
	isoVm.registerHostFunction("mutate", (Vector<ScriptValue> args) => {
		isoCs.functions[1].chunk.code[0].a = 999999;
		isoCs.functions[1].chunk.constants.clear();
		isoCs.functions[1].localCount = 50000;
		return ScriptValue.ofNull();
	});
	bool bcIsoOk = isoVm.run(isoCs).asInt() == 42 && isoVm.callFunction("get42", Vector<ScriptValue>()).asInt() == 42;
	Console.print(roGlobalHit && roRedefHit && hexOvfHit && bcIsoOk);
}
""")
        expected = [
            "true", "true", "true", "true", "int:float:0.5", "1059",
            "err|err|[9223372036854775800]|[-9223372036854775800]|true|integer division overflow", "true",
        ]
        self.assertEqual(lines, expected)


if __name__ == "__main__":
    unittest.main()
