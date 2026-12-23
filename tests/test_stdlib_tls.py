"""Comprehensive RFC 8446 TLS 1.3, ASN.1, X.509, HTTPS, and live OpenSSL 3 interop tests.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python python3 -B -m unittest tests/test_stdlib_tls.py
"""

from __future__ import annotations

import glob
import hashlib
import hmac
import os
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402


WIN32_STUB_HEADERS = {
    "usr/include/windows.h": (
        "#include <stddef.h>\n#include <stdint.h>\n"
        "typedef uint32_t DWORD; typedef uint32_t ULONG; typedef uint32_t UINT; typedef uint16_t WORD;\n"
        "typedef uint8_t BYTE; typedef uint8_t UCHAR; typedef int32_t LONG; typedef int32_t BOOL;\n"
        "typedef int64_t LONGLONG; typedef uint64_t UINT_PTR; typedef uint16_t WCHAR;\n"
        "typedef const WCHAR *LPCWSTR; typedef WCHAR *LPWSTR; typedef void *HANDLE; typedef void *LPVOID;\n"
        "typedef const void *LPCVOID; typedef DWORD *LPDWORD; typedef UCHAR *PUCHAR;\n"
        "#define WINAPI\n"
    ),
    "usr/include/bcrypt.h": (
        "typedef void *BCRYPT_ALG_HANDLE;\n"
        "typedef int32_t NTSTATUS;\n"
        "#define BCRYPT_USE_SYSTEM_PREFERRED_RNG 2U\n"
        "NTSTATUS BCryptGenRandom(BCRYPT_ALG_HANDLE hAlgorithm, PUCHAR pbBuffer, ULONG cbBuffer, ULONG dwFlags);\n"
    ),
    "usr/include/stdlib.h": "#include <stddef.h>\nvoid *malloc(size_t n); void free(void *p); void abort(void);\n",
    "usr/include/string.h": "#include <stddef.h>\nvoid *memcpy(void *d, const void *s, size_t n); void *memmove(void *d, const void *s, size_t n); void *memset(void *d, int c, size_t n); int memcmp(const void *a, const void *b, size_t n); size_t strlen(const char *s);\n",
    "usr/include/stdio.h": "#include <stddef.h>\ntypedef struct _FILE FILE; int fprintf(FILE *f, const char *fmt, ...);\n",
    "usr/include/math.h": "double fabs(double x); double floor(double x); double ceil(double x); double sqrt(double x);\n",
    "usr/include/inttypes.h": "#include <stdint.h>\n#define PRId64 \"lld\"\n#define PRIu64 \"llu\"\n",
    "usr/include/errno.h": "extern int errno;\n",
}


def _find_openssl3() -> str | None:
    """Finds an OpenSSL 3 binary (preferring Nix store OpenSSL 3.x, falling back to PATH)."""
    candidates = sorted(glob.glob("/nix/store/*-openssl-3.*-bin/bin/openssl"), reverse=True)
    path_bin = shutil.which("openssl")
    if path_bin:
        candidates.append(path_bin)
    for cand in candidates:
        try:
            out = subprocess.run([cand, "version"], capture_output=True, text=True, timeout=5, check=True).stdout
            if "OpenSSL 3." in out:
                return cand
        except (OSError, subprocess.SubprocessError):
            continue
    return None


def _run_openssl(openssl_bin: str, args: list[str], cwd: Path) -> None:
    proc = subprocess.run([openssl_bin, *args], cwd=cwd, capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        raise RuntimeError(f"openssl {' '.join(args)} failed:\n{proc.stderr}")


def _generate_pki(openssl_bin: str, out_dir: Path) -> dict[str, Path]:
    """Generates real OpenSSL 3 PKI chains (ECDSA P-256 3-tier chain, Ed25519, RSA-2048, and negative certs)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}

    def write_ext(name: str, body: str) -> Path:
        p = out_dir / f"{name}.ext"
        p.write_text(body)
        return p

    def run_ossl(*args: str) -> None:
        _run_openssl(openssl_bin, list(args), out_dir)

    def sign_csr(csr: Path, ca: Path, ca_key: Path, ext: Path, out: Path, digest: str | None = "-sha256") -> None:
        cmd = ["x509", "-req", "-in", str(csr), "-CA", str(ca), "-CAkey", str(ca_key), "-CAcreateserial"]
        if digest:
            cmd.append(digest)
        cmd.extend(["-days", "365", "-extfile", str(ext), "-out", str(out)])
        run_ossl(*cmd)

    # 1. ECDSA P-256 Root CA (pathlen:1) -> Intermediate CA (pathlen:0) -> Server Leaf
    root_key, root_crt = out_dir / "root_ec.key", out_dir / "root_ec.pem"
    run_ossl("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(root_key))
    run_ossl("req", "-x509", "-new", "-key", str(root_key), "-sha256", "-days", "365", "-subj", "/CN=BTRC Test Root CA",
             "-addext", "basicConstraints=critical,CA:TRUE,pathlen:1", "-addext", "keyUsage=critical,keyCertSign,cRLSign", "-out", str(root_crt))

    int_key, int_csr, int_crt = out_dir / "int_ec.key", out_dir / "int_ec.csr", out_dir / "int_ec.pem"
    int_ext = write_ext("int_ec", "basicConstraints=critical,CA:TRUE,pathlen:0\nkeyUsage=critical,keyCertSign,cRLSign\n")
    run_ossl("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(int_key))
    run_ossl("req", "-new", "-key", str(int_key), "-subj", "/CN=BTRC Test Intermediate CA", "-out", str(int_csr))
    sign_csr(int_csr, root_crt, root_key, int_ext, int_crt)

    leaf_ec_key, leaf_ec_csr, leaf_ec_crt, leaf_ec_chain = out_dir / "leaf_ec.key", out_dir / "leaf_ec.csr", out_dir / "leaf_ec.pem", out_dir / "leaf_ec_chain.pem"
    leaf_ext = write_ext("leaf", "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:localhost,DNS:*.btrc.test,IP:127.0.0.1,IP:::1\n")
    run_ossl("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(leaf_ec_key))
    run_ossl("req", "-new", "-key", str(leaf_ec_key), "-subj", "/CN=localhost", "-out", str(leaf_ec_csr))
    sign_csr(leaf_ec_csr, int_crt, int_key, leaf_ext, leaf_ec_crt)
    leaf_ec_chain.write_text(leaf_ec_crt.read_text() + int_crt.read_text())

    # 2. Negative: Intermediate2 signed by Intermediate1 (violates pathlen:0), clientAuth-only EKU, non-CA issuer, untrusted root
    sub_int_key, sub_int_csr, sub_int_crt = out_dir / "sub_int.key", out_dir / "sub_int.csr", out_dir / "sub_int.pem"
    run_ossl("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(sub_int_key))
    run_ossl("req", "-new", "-key", str(sub_int_key), "-subj", "/CN=Deep Int CA", "-out", str(sub_int_csr))
    sign_csr(sub_int_csr, int_crt, int_key, int_ext, sub_int_crt)
    deep_leaf_crt, deep_chain = out_dir / "deep_leaf.pem", out_dir / "deep_chain.pem"
    sign_csr(leaf_ec_csr, sub_int_crt, sub_int_key, leaf_ext, deep_leaf_crt)
    deep_chain.write_text(deep_leaf_crt.read_text() + sub_int_crt.read_text() + int_crt.read_text())

    eku_bad_ext = write_ext("eku_client_only", "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=clientAuth\nsubjectAltName=DNS:localhost\n")
    eku_bad_crt = out_dir / "eku_bad.pem"
    sign_csr(leaf_ec_csr, root_crt, root_key, eku_bad_ext, eku_bad_crt)
    fake_child_crt = out_dir / "fake_child.pem"
    sign_csr(leaf_ec_csr, leaf_ec_crt, leaf_ec_key, leaf_ext, fake_child_crt)

    other_root_key, other_root_crt = out_dir / "other_root.key", out_dir / "other_root.pem"
    run_ossl("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(other_root_key))
    run_ossl("req", "-x509", "-new", "-key", str(other_root_key), "-sha256", "-days", "365", "-subj", "/CN=Untrusted Root",
             "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign", "-out", str(other_root_crt))

    # 3. Ed25519 Root CA -> Ed25519 Server Leaf
    ed_root_key, ed_root_crt = out_dir / "root_ed.key", out_dir / "root_ed.pem"
    run_ossl("genpkey", "-algorithm", "ED25519", "-out", str(ed_root_key))
    run_ossl("req", "-x509", "-new", "-key", str(ed_root_key), "-days", "365", "-subj", "/CN=Ed25519 Root CA",
             "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign", "-out", str(ed_root_crt))
    ed_leaf_key, ed_leaf_csr, ed_leaf_crt = out_dir / "leaf_ed.key", out_dir / "leaf_ed.csr", out_dir / "leaf_ed.pem"
    run_ossl("genpkey", "-algorithm", "ED25519", "-out", str(ed_leaf_key))
    run_ossl("req", "-new", "-key", str(ed_leaf_key), "-subj", "/CN=localhost", "-out", str(ed_leaf_csr))
    sign_csr(ed_leaf_csr, ed_root_crt, ed_root_key, leaf_ext, ed_leaf_crt, digest=None)

    # 4. RSA-2048 Root CA -> RSA-2048 Server Leaf (signed with SHA-384)
    rsa_root_key, rsa_root_crt = out_dir / "root_rsa.key", out_dir / "root_rsa.pem"
    run_ossl("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(rsa_root_key))
    run_ossl("req", "-x509", "-new", "-key", str(rsa_root_key), "-sha384", "-days", "365", "-subj", "/CN=RSA Root CA",
             "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign", "-out", str(rsa_root_crt))
    rsa_leaf_key, rsa_leaf_csr, rsa_leaf_crt = out_dir / "leaf_rsa.key", out_dir / "leaf_rsa.csr", out_dir / "leaf_rsa.pem"
    run_ossl("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(rsa_leaf_key))
    run_ossl("req", "-new", "-key", str(rsa_leaf_key), "-subj", "/CN=localhost", "-out", str(rsa_leaf_csr))
    sign_csr(rsa_leaf_csr, rsa_root_crt, rsa_root_key, leaf_ext, rsa_leaf_crt, digest="-sha384")

    paths.update({
        "root_ec": root_crt, "int_ec": int_crt, "leaf_ec": leaf_ec_crt,
        "leaf_ec_key": leaf_ec_key, "leaf_ec_chain": leaf_ec_chain,
        "deep_chain": deep_chain, "eku_bad": eku_bad_crt, "fake_child": fake_child_crt,
        "other_root": other_root_crt,
        "root_ed": ed_root_crt, "leaf_ed": ed_leaf_crt, "leaf_ed_key": ed_leaf_key,
        "root_rsa": rsa_root_crt, "leaf_rsa": rsa_leaf_crt, "leaf_rsa_key": rsa_leaf_key,
    })
    return paths


def _hkdf_expand_label_py(hash_cls, secret: bytes, label: bytes, context: bytes, length: int) -> bytes:
    full_label = b"tls13 " + label
    info = struct.pack(">H", length) + bytes([len(full_label)]) + full_label + bytes([len(context)]) + context
    hlen = hash_cls().digest_size
    out = bytearray()
    prev = b""
    step = 1
    while len(out) < length:
        prev = hmac.new(secret, prev + info + bytes([step]), hash_cls).digest()
        out.extend(prev)
        step += 1
    return bytes(out[:length])


class TestStdlibTls13(unittest.TestCase):
    _tmp: tempfile.TemporaryDirectory[str]
    _store: Path
    _pki: dict[str, Path]
    _openssl_bin: str | None
    _counter: int = 0

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._store = Path(cls._tmp.name) / "store"
        cls._counter = 0
        cls._openssl_bin = _find_openssl3()
        if cls._openssl_bin is None:
            raise unittest.SkipTest("OpenSSL 3 binary not found for PKI generation")
        cls._pki = _generate_pki(cls._openssl_bin, Path(cls._tmp.name) / "pki")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _compile(self, deps: list[str], code: str) -> str:
        type(self)._counter += 1
        pkg = Path(self._tmp.name) / f"TlsTest_{type(self)._counter}"
        pkg.mkdir(parents=True, exist_ok=True)
        dep_lines = "".join(f"dependency {d};\n" for d in deps)
        (pkg / "package.btrd").write_text(f"package {pkg.name};\n{dep_lines}")
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, self._store, jobs=4)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        assert res.executable is not None
        return res.executable

    def _run(self, deps: list[str], code: str, args: list[str] = ()) -> list[str]:
        exe = self._compile(deps, code)
        proc = subprocess.run([exe, *args], check=True, capture_output=True, text=True, timeout=60)
        return proc.stdout.splitlines()

    def _wait_for_port_file(self, proc: subprocess.Popen[str], port_file: Path, label: str, timeout: float = 10.0) -> str:
        deadline = time.monotonic() + timeout
        while not port_file.exists() and time.monotonic() < deadline:
            if proc.poll() is not None:
                so, se = proc.communicate(timeout=5)
                self.fail(f"{label} exited early: out={so!r} err={se!r}")
            time.sleep(0.02)
        self.assertTrue(port_file.exists(), f"{label} did not publish listening port within {timeout:.0f}s")
        return port_file.read_text().strip()

    def _build_diagnostics(self, deps: list[str], code: str) -> list[str]:
        type(self)._counter += 1
        pkg = Path(self._tmp.name) / f"TlsDiag_{type(self)._counter}"
        pkg.mkdir(parents=True, exist_ok=True)
        dep_lines = "".join(f"dependency {d};\n" for d in deps)
        (pkg / "package.btrd").write_text(f"package {pkg.name};\n{dep_lines}")
        (pkg / "Main.btrc").write_text(code)
        return build(pkg, self._store, jobs=4).diagnostics

    def test_sha384_nist_vectors_hmac_hkdf_and_key_schedule(self):
        v896 = b"abcdefghbcdefghicdefghijdefghijkefghijklfghijklmghijklmnhijklmnoijklmnopjklmnopqklmnopqrlmnopqrsmnopqrstnopqrstu"
        lines = self._run(["Library.Core", "Library.Crypto", "Library.Net"], """
import Library.Core.Bytes.Hex;
import Library.Crypto.{ConstantTime, Errors, HKDF, HMAC, SHA512};
import Library.Net.{TlsKeySchedule, TlsWireTable};

void main() {
	// 1. FIPS 180-4 / NIST SHA-384 vectors (empty, abc, 112-byte 2-block, 1,000,000 x 'a')
	Console.print(SHA384.hashStringHex(""));
	Console.print(SHA384.hashStringHex("abc"));
	Console.print(SHA384.hashStringHex("abcdefghbcdefghicdefghijdefghijkefghijklfghijklmghijklmnhijklmnoijklmnopjklmnopqklmnopqrlmnopqrsmnopqrstnopqrstu"));
	SHA384 h384 = SHA384();
	MemoryRange<u8> chunk = MemoryRange.allocate<u8>(1000);
	chunk.fill(97);
	for (i64 i = 0; i < 1000; i += 1) {
		h384.update(chunk);
	}
	Console.print(Hex.encode(h384.finish()));

	// 2. RFC 4231 HMAC-SHA384 + RFC 5869 HKDF-SHA384
	MemoryRange<u8> k1 = Hex.decode("0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b");
	Console.print(Hex.encode(HMAC.compute(HashAlgorithm.SHA384, k1, "Hi There".toBytes())));
	MemoryRange<u8> ikm = Hex.decode("0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b");
	MemoryRange<u8> salt = Hex.decode("000102030405060708090a0b0c");
	MemoryRange<u8> info = Hex.decode("f0f1f2f3f4f5f6f7f8f9");
	Console.print(Hex.encode(HKDF.deriveKey(HashAlgorithm.SHA384, ikm, salt, info, 48)));

	// 3. RFC 8446 §7.1 HKDF-Expand-Label + TlsKeySchedule (SHA-256 and SHA-384) + TlsRecordCipher rekey & close
	MemoryRange<u8> sec384 = Hex.decode("0102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f202122232425262728292a2b2c2d2e2f30");
	MemoryRange<u8> ctx = Hex.decode("aabbccdd");
	Console.print(Hex.encode(TlsKeySchedule.hkdfExpandLabel(HashAlgorithm.SHA384, sec384, "key", ctx, 32)));
	Console.print(Hex.encode(TlsKeySchedule.hkdfExpandLabel(HashAlgorithm.SHA384, sec384, "iv", MemoryRange.allocate<u8>(0), 12)));

	TlsKeySchedule ks = TlsKeySchedule(TlsCipherSuite.Aes256GcmSha384);
	try {
		MemoryRange<u8> dh = Hex.decode("11223344556677889900aabbccddeeff11223344556677889900aabbccddeeff");
		MemoryRange<u8> tr1 = SHA384.hashString("ch+sh");
		var (cHs, sHs) = ks.deriveHandshakeSecrets(dh, tr1);
		TlsRecordCipher enc = TlsRecordCipher(TlsCipherSuite.Aes256GcmSha384, cHs);
		try {
			TlsRecordCipher dec = TlsRecordCipher(TlsCipherSuite.Aes256GcmSha384, cHs);
			try {
				MemoryRange<u8> recBuf = MemoryRange.allocate<u8>(TLS_RECORD_HEADER_BYTES + TLS_MAX_CIPHERTEXT_BYTES);
				i64 wireLen = enc.sealRecordInto(TlsContentType.ApplicationData, "secret-payload-384".toBytes(), recBuf);
				var (innerType, pt) = dec.openRecord(recBuf.slice(0, 5), recBuf.slice(5, wireLen - 5));
				enc.rekey();
				dec.rekey();
				i64 wireLen2 = enc.sealRecordInto(TlsContentType.ApplicationData, "after-key-update".toBytes(), recBuf);
				var (innerType2, pt2) = dec.openRecord(recBuf.slice(0, 5), recBuf.slice(5, wireLen2 - 5));
				Console.print(innerType == u8(TlsContentType.ApplicationData) && string.fromBytes(pt) == "secret-payload-384" && innerType2 == u8(TlsContentType.ApplicationData) && string.fromBytes(pt2) == "after-key-update" && enc.sequenceNumber == 1 && dec.sequenceNumber == 1);
			} finally {
				dec.close();
			}
		} finally {
			enc.close();
		}
		ConstantTime.wipeRange(cHs);
		ConstantTime.wipeRange(sHs);
	} finally {
		ks.close();
	}
}
""")
        k1 = bytes.fromhex("0b" * 20)
        ikm = bytes.fromhex("0b" * 22)
        salt = bytes.fromhex("000102030405060708090a0b0c")
        info = bytes.fromhex("f0f1f2f3f4f5f6f7f8f9")
        prk384 = hmac.new(salt, ikm, hashlib.sha384).digest()
        okm384 = hmac.new(prk384, info + b"\x01", hashlib.sha384).digest()[:48]
        sec384 = bytes(range(1, 49))
        expected = [
            hashlib.sha384(b"").hexdigest(),
            hashlib.sha384(b"abc").hexdigest(),
            hashlib.sha384(v896).hexdigest(),
            hashlib.sha384(b"a" * 1_000_000).hexdigest(),
            hmac.new(k1, b"Hi There", hashlib.sha384).hexdigest(),
            okm384.hex(),
            _hkdf_expand_label_py(hashlib.sha384, sec384, b"key", bytes.fromhex("aabbccdd"), 32).hex(),
            _hkdf_expand_label_py(hashlib.sha384, sec384, b"iv", b"", 12).hex(),
            "true",
        ]
        self.assertEqual(lines, expected)

    def test_asn1_and_x509_positive_and_negative_verification(self):
        p = self._pki
        lines = self._run(
            ["Library.Core", "Library.Crypto", "Library.System", "Library.Net"],
            """
import Library.Core.Bytes.Hex;
import Library.Crypto.{Asn1, ConstantTime, X509};
import Library.Net.TrustStore;
import Library.System.{Clock, File};

bool derFails(string hexStr) {
	try {
		Asn1.parseExact(Hex.decode(hexStr));
		return false;
	} catch (FormatError e) {
		return true;
	}
}

void main() {
	// 1. Strict DER rejections: indefinite len, non-canonical long len, leading-zero len, trailing byte, non-canonical INT
	bool derStrictOk = derFails("30800000") && derFails("0481050102030405") && derFails("04820080") && derFails("020105ff");
	bool badIntOk = false;
	try {
		Asn1.parseExact(Hex.decode("02020001")).asUnsignedIntegerBytes();
	} catch (FormatError e) {
		badIntOk = true;
	}
	MemoryRange<u8> rawSig = Hex.decode("000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f808182838485868788898a8b8c8d8e8f909192939495969798999a9b9c9d9e9f");
	MemoryRange<u8> derSig = Asn1.encodeEcdsaP256Signature(rawSig);
	bool ecdsaDerRoundTrip = ConstantTime.equals(Asn1.decodeEcdsaP256Signature(derSig), rawSig);
	Console.print(derStrictOk && badIntOk && ecdsaDerRoundTrip);

	// 2. Load real OpenSSL 3 ECDSA P-256 3-tier chain, Ed25519 chain, RSA-2048 SHA-384 chain
	X509Certificate rootEc = X509Certificate.parsePem(File.readText(Runtime.arg(1)));
	Vector<X509Certificate> chainEc = X509Certificate.parsePemBundle(File.readText(Runtime.arg(2)));
	X509Certificate rootEd = X509Certificate.parsePem(File.readText(Runtime.arg(3)));
	X509Certificate leafEd = X509Certificate.parsePem(File.readText(Runtime.arg(4)));
	X509Certificate rootRsa = X509Certificate.parsePem(File.readText(Runtime.arg(5)));
	X509Certificate leafRsa = X509Certificate.parsePem(File.readText(Runtime.arg(6)));
	X509Certificate otherRoot = X509Certificate.parsePem(File.readText(Runtime.arg(7)));
	Vector<X509Certificate> deepChain = X509Certificate.parsePemBundle(File.readText(Runtime.arg(8)));
	X509Certificate ekuBad = X509Certificate.parsePem(File.readText(Runtime.arg(9)));
	X509Certificate fakeChild = X509Certificate.parsePem(File.readText(Runtime.arg(10)));

	i64 now = Clock.unixSeconds();
	bool posEc = X509Chain.verify(chainEc, [rootEc], "localhost", now).isValid
		&& X509Chain.verify(chainEc, [rootEc], "api.btrc.test", now).isValid
		&& X509Chain.verify(chainEc, [rootEc], "127.0.0.1", now).isValid
		&& X509Chain.verify(chainEc, [rootEc], "::1", now).isValid;
	bool posEd = X509Chain.verify([leafEd], [rootEd], "localhost", now).isValid;
	bool posRsa = X509Chain.verify([leafRsa], [rootRsa], "localhost", now).isValid;
	Console.print(posEc && posEd && posRsa);

	// 3. Negative X.509 checks: expired, notYetValid, wrong SAN, multi-label/apex wildcard, untrusted root, tampered sig, NotCa, pathLen, EKU
	X509VerifyResult expRes = X509Chain.verify(chainEc, [rootEc], "localhost", chainEc[0].notAfterUnix + 60);
	X509VerifyResult earlyRes = X509Chain.verify(chainEc, [rootEc], "localhost", chainEc[0].notBeforeUnix - 60);
	X509VerifyResult wrongHost = X509Chain.verify(chainEc, [rootEc], "evil.example.com", now);
	X509VerifyResult multiLabelWc = X509Chain.verify(chainEc, [rootEc], "a.b.btrc.test", now);
	X509VerifyResult apexWc = X509Chain.verify(chainEc, [rootEc], "btrc.test", now);
	X509VerifyResult wrongIp = X509Chain.verify(chainEc, [rootEc], "127.0.0.2", now);
	X509VerifyResult untrusted = X509Chain.verify(chainEc, [otherRoot], "localhost", now);
	X509VerifyResult pathLen = X509Chain.verify(deepChain, [rootEc], "localhost", now);
	X509VerifyResult ekuFail = X509Chain.verify([ekuBad], [rootEc], "localhost", now);
	X509VerifyResult notCaFail = X509Chain.verify([fakeChild, chainEc[0], chainEc[1]], [rootEc], "localhost", now);
	Console.print(expRes.status == X509VerifyStatus.Expired && earlyRes.status == X509VerifyStatus.NotYetValid && wrongHost.status == X509VerifyStatus.HostnameMismatch && multiLabelWc.status == X509VerifyStatus.HostnameMismatch && apexWc.status == X509VerifyStatus.HostnameMismatch && wrongIp.status == X509VerifyStatus.HostnameMismatch);
	Console.print(untrusted.status == X509VerifyStatus.UntrustedRoot && pathLen.status == X509VerifyStatus.PathLengthExceeded && ekuFail.status == X509VerifyStatus.ExtendedKeyUsageViolation && notCaFail.status == X509VerifyStatus.NotCa);

	// 4. Tampered DER signature byte -> must fail with BadSignature!
	MemoryRange<u8> tamperedDer = MemoryRange.allocate<u8>(leafEd.rawDer.length);
	tamperedDer.copyFrom(leafEd.rawDer);
	i64 lastIdx = tamperedDer.length - 1;
	tamperedDer[lastIdx] ^= 0x01;
	X509Certificate tamperedCert = X509Certificate.parseDer(tamperedDer);
	X509VerifyResult tamperRes = X509Chain.verify([tamperedCert], [rootEd], "localhost", now);
	Console.print(tamperRes.status == X509VerifyStatus.BadSignature);

	// 5. System trust store loads OS root PEM bundle cleanly on POSIX
	TrustStore sysStore = TrustStore.system();
	Console.print(sysStore.length >= 20);
}
""",
            args=[
                str(p["root_ec"]), str(p["leaf_ec_chain"]),
                str(p["root_ed"]), str(p["leaf_ed"]),
                str(p["root_rsa"]), str(p["leaf_rsa"]),
                str(p["other_root"]), str(p["deep_chain"]),
                str(p["eku_bad"]), str(p["fake_child"]),
            ],
        )
        self.assertEqual(lines, ["true"] * 6)

    def test_pure_btrc_tls13_loopback_all_suites_groups_hrr_alpn_keyupdate_large_and_https(self):
        p = self._pki
        exe = self._compile(
            ["Library.Core", "Library.Crypto", "Library.System", "Library.Net"],
            """
import Library.Crypto.{ConstantTime, X509};
import Library.Net.{Http, IpAddr, Socket, Tls, TlsKeySchedule, TlsWireTable, TrustStore};
import Library.System.File;

u16 parsePortArg(string s) {
	i64 n = 0;
	for (i64 i = 0; i < s.length; i += 1) {
		n = n * 10 + i64(s.byteAt(i) - '0');
	}
	return u16(n);
}

MemoryRange<u8> makeBigPayload() {
	MemoryRange<u8> buf = MemoryRange.allocate<u8>(49152);
	for (i64 i = 0; i < buf.length; i += 1) {
		buf[i] = u8((i * 73 + 19) & 0xFF);
	}
	return buf;
}

void main() {
	string role = Runtime.arg(1);
	string scenario = Runtime.arg(2);
	if (role == "server") {
		string certPem = File.readText(Runtime.arg(3));
		string keyPem = File.readText(Runtime.arg(4));
		string portFile = Runtime.arg(5);
		TlsServerConfig cfg = TlsServerConfig.fromPem(certPem, keyPem);
		if (scenario == "s1") {
			cfg.cipherSuites = [TlsCipherSuite.Aes128GcmSha256];
			cfg.supportedGroups = [TlsNamedGroup.X25519];
			cfg.alpnProtocols = ["http/1.1", "h2"];
		} else if (scenario == "s2") {
			cfg.cipherSuites = [TlsCipherSuite.Aes256GcmSha384];
			cfg.supportedGroups = [TlsNamedGroup.Secp256r1];
		} else if (scenario == "s3") {
			cfg.cipherSuites = [TlsCipherSuite.ChaCha20Poly1305Sha256];
			cfg.supportedGroups = [TlsNamedGroup.X25519];
			cfg.forceHelloRetryRequest = true;
		} else if (scenario == "https") {
			cfg.alpnProtocols = ["http/1.1"];
		}
		TlsServer srv = TlsServer.bind(SocketAddr.v4(IPv4Addr.localhost(), 0), cfg);
		try {
			File.atomicWriteText(portFile, f"{srv.localAddr().port}");
			if (scenario == "neg") {
				for (i64 k = 0; k < 3; k += 1) {
					try {
						TlsStream s = srv.accept();
						try {
							MemoryRange<u8> drain = MemoryRange.allocate<u8>(16);
							s.read(drain);
						} finally {
							s.close();
						}
					} catch (IError ignored) {}
				}
				Console.print("SRV_OK");
				return;
			}
			TlsStream s = srv.accept();
			try {
				if (scenario == "s1") {
					MemoryRange<u8> m1 = s.readExact(14);
					s.writeAll("pong-before-ku".toBytes());
					MemoryRange<u8> gotBig = s.readExact(49152);
					s.writeAll(gotBig);
					bool ok = string.fromBytes(m1) == "ping-before-ku" && s.peerServerName == "localhost" && s.alpnProtocol == "http/1.1" && s.keyUpdates >= 2;
					Console.print(ok ? "SRV_OK" : "SRV_FAIL");
				} else if (scenario == "s2") {
					MemoryRange<u8> got = s.readExact(21);
					s.writeText("ok:" + string.fromBytes(got));
					bool ok = s.usedHelloRetryRequest && s.namedGroup == TlsNamedGroup.Secp256r1 && s.cipherSuite == TlsCipherSuite.Aes256GcmSha384;
					Console.print(ok ? "SRV_OK" : "SRV_FAIL");
				} else if (scenario == "s3") {
					MemoryRange<u8> got = s.readExact(13);
					s.writeText("rsa:" + string.fromBytes(got));
					bool ok = s.cipherSuite == TlsCipherSuite.ChaCha20Poly1305Sha256 && s.usedHelloRetryRequest;
					Console.print(ok ? "SRV_OK" : "SRV_FAIL");
				} else if (scenario == "https") {
					MemoryRange<u8> rawReq = MemoryRange.allocate<u8>(4096);
					i64 rn = s.read(rawReq);
					HttpRequest req = HttpCodec.decodeRequest(rawReq.slice(0, rn));
					HttpHeaders rh = HttpHeaders();
					rh.set("X-Proto", "tls13");
					HttpResponse resp = HttpResponse.withText(200, f"echo:{req.target}:{req.bodyText()}", rh);
					s.writeAll(HttpCodec.encodeResponse(resp, false));
					Console.print("SRV_OK");
				}
			} finally {
				s.close();
			}
		} finally {
			srv.close();
		}
		return;
	}

	// Client role
	u16 port = parsePortArg(Runtime.arg(3));
	string rootPem = File.readText(Runtime.arg(4));
	SocketAddr addr = SocketAddr.v4(IPv4Addr.localhost(), port);
	if (scenario == "s1") {
		MemoryRange<u8> bigPayload = makeBigPayload();
		TlsConfig cCfg = TlsConfig.withPinnedRootPem("localhost", rootPem);
		cCfg.cipherSuites = [TlsCipherSuite.Aes128GcmSha256];
		cCfg.supportedGroups = [TlsNamedGroup.X25519];
		cCfg.alpnProtocols = ["h2", "http/1.1"];
		TlsStream cli = TlsStream.connect(addr, cCfg);
		try {
			cli.writeAll("ping-before-ku".toBytes());
			MemoryRange<u8> r1 = cli.readExact(14);
			cli.requestKeyUpdate(true);
			cli.writeAll(bigPayload);
			MemoryRange<u8> echoBig = cli.readExact(bigPayload.length);
			bool ok = cli.cipherSuite == TlsCipherSuite.Aes128GcmSha256
				&& cli.namedGroup == TlsNamedGroup.X25519
				&& cli.alpnProtocol == "http/1.1"
				&& !cli.usedHelloRetryRequest
				&& cli.keyUpdates >= 2
				&& string.fromBytes(r1) == "pong-before-ku"
				&& ConstantTime.equals(echoBig, bigPayload);
			Console.print(ok ? "CLI_OK" : "CLI_FAIL");
		} finally {
			cli.close();
		}
	} else if (scenario == "s2") {
		TlsConfig cCfg = TlsConfig.withPinnedRootPem("api.btrc.test", rootPem);
		cCfg.cipherSuites = [TlsCipherSuite.Aes256GcmSha384];
		cCfg.supportedGroups = [TlsNamedGroup.X25519, TlsNamedGroup.Secp256r1];
		TlsStream cli = TlsStream.connect(addr, cCfg);
		try {
			cli.writeText("hello-sha384-p256-hrr");
			MemoryRange<u8> reply = cli.readAll();
			bool ok = cli.cipherSuite == TlsCipherSuite.Aes256GcmSha384
				&& cli.namedGroup == TlsNamedGroup.Secp256r1
				&& cli.usedHelloRetryRequest
				&& string.fromBytes(reply) == "ok:hello-sha384-p256-hrr";
			Console.print(ok ? "CLI_OK" : "CLI_FAIL");
		} finally {
			cli.close();
		}
	} else if (scenario == "s3") {
		TlsConfig cCfg = TlsConfig.withPinnedRootPem("127.0.0.1", rootPem);
		cCfg.cipherSuites = [TlsCipherSuite.ChaCha20Poly1305Sha256];
		TlsStream cli = TlsStream.connect(addr, cCfg);
		try {
			cli.writeText("chacha-rsa-ok");
			MemoryRange<u8> reply = cli.readAll();
			bool ok = cli.cipherSuite == TlsCipherSuite.ChaCha20Poly1305Sha256
				&& cli.usedHelloRetryRequest
				&& string.fromBytes(reply) == "rsa:chacha-rsa-ok";
			Console.print(ok ? "CLI_OK" : "CLI_FAIL");
		} finally {
			cli.close();
		}
	} else if (scenario == "https") {
		X509Certificate rootCert = X509Certificate.parsePem(rootPem);
		HttpClient client = HttpClient(HttpClientConfig.withPinnedRootsDer([rootCert.rawDer]));
		HttpResponse resp = client.postText(f"https://127.0.0.1:{port}/v1/echo?tls=13", "https-body-payload");
		bool ok = resp.statusCode == 200 && resp.headers["x-proto"] == "tls13" && resp.bodyText() == "echo:/v1/echo?tls=13:https-body-payload";
		Console.print(ok ? "CLI_OK" : "CLI_FAIL");
	} else if (scenario == "neg") {
		string otherRootPem = File.readText(Runtime.arg(5));
		bool wrongSanHit = false;
		try {
			TlsStream bad1 = TlsStream.connect(addr, TlsConfig.withPinnedRootPem("wrong.host.test", rootPem));
			bad1.close();
		} catch (TlsCertificateError e) {
			wrongSanHit = e.verifyStatus == X509VerifyStatus.HostnameMismatch;
		}
		bool untrustedHit = false;
		try {
			TlsStream bad2 = TlsStream.connect(addr, TlsConfig.withPinnedRootPem("localhost", otherRootPem));
			bad2.close();
		} catch (TlsCertificateError e) {
			untrustedHit = e.verifyStatus == X509VerifyStatus.UntrustedRoot;
		}
		bool expiredHit = false;
		try {
			TlsConfig expCfg = TlsConfig.withPinnedRootPem("localhost", rootPem);
			expCfg.verificationTimeUnix = 4102444800;
			TlsStream bad3 = TlsStream.connect(addr, expCfg);
			bad3.close();
		} catch (TlsCertificateError e) {
			expiredHit = e.verifyStatus == X509VerifyStatus.Expired;
		}
		Console.print((wrongSanHit && untrustedHit && expiredHit) ? "CLI_OK" : "CLI_FAIL");
	}
}
""",
        )

        scenarios = [
            ("s1", p["leaf_ec_chain"], p["leaf_ec_key"], p["root_ec"], []),
            ("s2", p["leaf_ed"], p["leaf_ed_key"], p["root_ed"], []),
            ("s3", p["leaf_rsa"], p["leaf_rsa_key"], p["root_rsa"], []),
            ("https", p["leaf_ec_chain"], p["leaf_ec_key"], p["root_ec"], []),
            ("neg", p["leaf_ec_chain"], p["leaf_ec_key"], p["root_ec"], [str(p["other_root"])]),
        ]
        for sc, cert_p, key_p, root_p, extra_cli in scenarios:
            with self.subTest(loopback=sc):
                port_file = Path(self._tmp.name) / f"loopback_{sc}.port"
                if port_file.exists():
                    port_file.unlink()
                srv_proc = subprocess.Popen(
                    [exe, "server", sc, str(cert_p), str(key_p), str(port_file)],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )
                try:
                    port_str = self._wait_for_port_file(srv_proc, port_file, f"server({sc})")
                    cli_proc = subprocess.run(
                        [exe, "client", sc, port_str, str(root_p), *extra_cli],
                        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
                    )
                    srv_out, srv_err = srv_proc.communicate(timeout=15)
                    self.assertEqual(cli_proc.returncode, 0, f"client({sc}) failed: out={cli_proc.stdout!r} err={cli_proc.stderr!r} srv_err={srv_err!r}")
                    self.assertEqual(srv_proc.returncode, 0, f"server({sc}) failed: out={srv_out!r} err={srv_err!r}")
                    self.assertEqual(cli_proc.stdout.strip(), "CLI_OK", cli_proc.stdout)
                    self.assertEqual(srv_out.strip(), "SRV_OK", srv_out)
                finally:
                    if srv_proc.poll() is None:
                        srv_proc.terminate()
                    srv_proc.communicate(timeout=5)

    def test_live_openssl3_s_server_and_ssl_interop_both_directions(self):
        """Live external oracle against real OpenSSL 3.x (`openssl s_server -tls1_3` + OpenSSL 3.6.5 ssl)."""
        assert self._openssl_bin is not None
        p = self._pki
        btrc_client_exe = self._compile(
            ["Library.Core", "Library.Crypto", "Library.System", "Library.Net"],
            """
import Library.Crypto.{ConstantTime, X509};
import Library.Net.{Http, IpAddr, Socket, Tls, TlsKeySchedule, TlsWireTable};
import Library.System.File;

void main() {
	string mode = Runtime.arg(1);
	i64 portNum = 0;
	string portStr = Runtime.arg(2);
	for (i64 i = 0; i < portStr.length; i += 1) {
		portNum = portNum * 10 + i64(portStr.byteAt(i) - '0');
	}
	u16 port = u16(portNum);
	string rootPem = File.readText(Runtime.arg(3));

	if (mode == "https") {
		X509Certificate rootCert = X509Certificate.parsePem(rootPem);
		HttpClient client = HttpClient(HttpClientConfig.withPinnedRootsDer([rootCert.rawDer]));
		HttpResponse resp = client.get(f"https://localhost:{port}/openssl-oracle");
		Console.print(f"HTTP:{resp.statusCode}:{resp.bodyText()}");
		return;
	}
	if (mode == "s_server") {
		TlsConfig cfg = TlsConfig.withPinnedRootPem("localhost", rootPem);
		cfg.alpnProtocols = ["http/1.1"];
		TlsStream cli = TlsStream.connect(SocketAddr.v4(IPv4Addr.localhost(), port), cfg);
		try {
			cli.writeText("GET / HTTP/1.0\\r\\nHost: localhost\\r\\n\\r\\n");
			MemoryRange<u8> resp = cli.readAll();
			string text = string.fromBytes(resp);
			bool hasCipher = text.contains("TLSv1.3") || text.contains("s_server") || text.contains("HTTP/1.0 200 ok");
			Console.print(f"S_SERVER:{tlsCipherSuiteName(cli.cipherSuite)}:{tlsNamedGroupName(cli.namedGroup)}:{hasCipher}");
		} finally {
			cli.close();
		}
		return;
	}

	string suiteName = Runtime.arg(4);
	string groupName = Runtime.arg(5);
	TlsConfig cfg = TlsConfig.withPinnedRootPem("localhost", rootPem);
	if (suiteName == "TLS_AES_128_GCM_SHA256") {
		cfg.cipherSuites = [TlsCipherSuite.Aes128GcmSha256];
	} else if (suiteName == "TLS_AES_256_GCM_SHA384") {
		cfg.cipherSuites = [TlsCipherSuite.Aes256GcmSha384];
	} else if (suiteName == "TLS_CHACHA20_POLY1305_SHA256") {
		cfg.cipherSuites = [TlsCipherSuite.ChaCha20Poly1305Sha256];
	}
	if (groupName == "secp256r1") {
		cfg.supportedGroups = [TlsNamedGroup.Secp256r1];
	} else {
		cfg.supportedGroups = [TlsNamedGroup.X25519];
	}
	cfg.alpnProtocols = ["btrc-tls13", "http/1.1"];
	TlsStream cli = TlsStream.connect(SocketAddr.v4(IPv4Addr.localhost(), port), cfg);
	try {
		cli.writeText("ping-openssl3");
		MemoryRange<u8> r1 = cli.readExact(13);
		cli.requestKeyUpdate(true);
		cli.writeText("post-ku-ok!");
		MemoryRange<u8> r2 = cli.readExact(11);
		Console.print(f"OK:{tlsCipherSuiteName(cli.cipherSuite)}:{tlsNamedGroupName(cli.namedGroup)}:{cli.alpnProtocol}:{string.fromBytes(r1)}:{string.fromBytes(r2)}:{cli.keyUpdates >= 2}");
	} finally {
		cli.close();
	}
}
""",
        )

        # Part A: Real OpenSSL 3.6.5 TLS 1.3 server (Python ssl) across ALL 3 suites, X25519 + P-256, ECDSA + Ed25519 + RSA, ALPN, KeyUpdate!
        matrix = [
            ("TLS_AES_128_GCM_SHA256", "x25519", p["root_ec"], p["leaf_ec_chain"], p["leaf_ec_key"]),
            ("TLS_AES_256_GCM_SHA384", "secp256r1", p["root_ed"], p["leaf_ed"], p["leaf_ed_key"]),
            ("TLS_CHACHA20_POLY1305_SHA256", "x25519", p["root_rsa"], p["leaf_rsa"], p["leaf_rsa_key"]),
        ]
        for suite_name, group_name, root_pem, cert_pem, key_pem in matrix:
            with self.subTest(oracle="openssl3_ssl", suite=suite_name, group=group_name):
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                ctx.minimum_version = ssl.TLSVersion.TLSv1_3
                ctx.maximum_version = ssl.TLSVersion.TLSv1_3
                ctx.load_cert_chain(certfile=str(cert_pem), keyfile=str(key_pem))
                ctx.set_alpn_protocols(["btrc-tls13", "http/1.1"])
                if hasattr(ctx, "set_ecdh_curve"):
                    try:
                        ctx.set_ecdh_curve("prime256v1" if group_name == "secp256r1" else "X25519")
                    except ValueError:
                        pass

                srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                srv_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                srv_sock.settimeout(15)
                srv_sock.bind(("127.0.0.1", 0))
                srv_sock.listen(1)
                port = srv_sock.getsockname()[1]
                srv_err: list[BaseException] = []

                def serve_one():
                    try:
                        raw_conn, _ = srv_sock.accept()
                        raw_conn.settimeout(15)
                        with raw_conn:
                            with ctx.wrap_socket(raw_conn, server_side=True) as tls_conn:
                                d1 = tls_conn.recv(64)
                                assert d1 == b"ping-openssl3", d1
                                tls_conn.sendall(b"pong-openssl3")
                                d2 = tls_conn.recv(64)
                                assert d2 == b"post-ku-ok!", d2
                                tls_conn.sendall(b"ku-echo-ok!")
                                tls_conn.unwrap()
                    except BaseException as exc:  # noqa: BLE001
                        srv_err.append(exc)
                    finally:
                        srv_sock.close()

                t = threading.Thread(target=serve_one, daemon=True)
                t.start()
                proc = subprocess.run(
                    [btrc_client_exe, "suite", str(port), str(root_pem), suite_name, group_name],
                    capture_output=True, text=True, timeout=30,
                )
                t.join(timeout=10)
                if proc.returncode != 0 or srv_err:
                    self.fail(f"OpenSSL3 interop failed ({suite_name}/{group_name}): rc={proc.returncode} stdout={proc.stdout!r} stderr={proc.stderr!r} srv_err={srv_err!r}")
                self.assertEqual(
                    proc.stdout.strip(),
                    f"OK:{suite_name}:{group_name}:btrc-tls13:pong-openssl3:ku-echo-ok!:true",
                )

        # Part B: Real `HttpClient.get("https://localhost:<port>/openssl-oracle")` against OpenSSL 3.6.5 HTTPS server
        ctx_https = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx_https.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx_https.maximum_version = ssl.TLSVersion.TLSv1_3
        ctx_https.load_cert_chain(certfile=str(p["leaf_ec_chain"]), keyfile=str(p["leaf_ec_key"]))
        ctx_https.set_alpn_protocols(["http/1.1"])
        h_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        h_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        h_sock.settimeout(15)
        h_sock.bind(("127.0.0.1", 0))
        h_sock.listen(1)
        h_port = h_sock.getsockname()[1]

        def serve_https():
            try:
                raw_conn, _ = h_sock.accept()
                raw_conn.settimeout(15)
                with raw_conn:
                    with ctx_https.wrap_socket(raw_conn, server_side=True) as tls_conn:
                        req_data = tls_conn.recv(4096)
                        if b"GET /openssl-oracle HTTP/1.1" in req_data:
                            body = b"hello-from-openssl3-https"
                            tls_conn.sendall(
                                b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n"
                                + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode()
                                + body
                            )
                        tls_conn.unwrap()
            finally:
                h_sock.close()

        ht = threading.Thread(target=serve_https, daemon=True)
        ht.start()
        h_proc = subprocess.run(
            [btrc_client_exe, "https", str(h_port), str(p["root_ec"])],
            capture_output=True, text=True, timeout=30, check=True,
        )
        ht.join(timeout=10)
        self.assertEqual(h_proc.stdout.strip(), "HTTP:200:hello-from-openssl3-https")

        # Part C: Real live `openssl s_server -tls1_3 -www` CLI subprocess oracle!
        probe_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        probe_sock.bind(("127.0.0.1", 0))
        s_port = probe_sock.getsockname()[1]
        probe_sock.close()
        s_srv = subprocess.Popen(
            [
                self._openssl_bin, "s_server",
                "-accept", f"127.0.0.1:{s_port}",
                "-cert", str(p["leaf_ec"]),
                "-cert_chain", str(p["int_ec"]),
                "-key", str(p["leaf_ec_key"]),
                "-tls1_3", "-www", "-naccept", "1",
            ],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            time.sleep(0.3)
            s_proc = subprocess.run(
                [btrc_client_exe, "s_server", str(s_port), str(p["root_ec"])],
                capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(s_proc.returncode, 0, f"openssl s_server interop failed: stderr={s_proc.stderr!r}")
            self.assertTrue(
                s_proc.stdout.strip().startswith("S_SERVER:TLS_") and s_proc.stdout.strip().endswith(":true"),
                s_proc.stdout,
            )
        finally:
            if s_srv.poll() is None:
                s_srv.terminate()
            s_srv.communicate(timeout=5)

        # Part D: Real OpenSSL 3.6.5 client (Python ssl) -> pure-btrc `TlsServer`!
        port_file = Path(self._tmp.name) / "btrc_srv_port.txt"
        if port_file.exists():
            port_file.unlink()
        btrc_srv_exe = self._compile(
            ["Library.Core", "Library.Crypto", "Library.System", "Library.Net"],
            """
import Library.Net.{IpAddr, Socket, Tls, TlsWireTable};
import Library.System.File;

void main() {
	TlsServerConfig cfg = TlsServerConfig.fromPem(File.readText(Runtime.arg(1)), File.readText(Runtime.arg(2)));
	cfg.alpnProtocols = ["btrc-tls13"];
	TlsServer srv = TlsServer.bind(SocketAddr.v4(IPv4Addr.localhost(), 0), cfg);
	try {
		File.atomicWriteText(Runtime.arg(3), f"{srv.localAddr().port}");
		TlsStream s = srv.accept();
		try {
			MemoryRange<u8> got = s.readExact(19);
			s.writeText("btrc-server:" + string.fromBytes(got));
			Console.print(f"SRV_OK:{tlsCipherSuiteName(s.cipherSuite)}:{s.alpnProtocol}:{s.peerServerName}");
		} finally {
			s.close();
		}
	} finally {
		srv.close();
	}
}
""",
        )
        srv_proc = subprocess.Popen(
            [btrc_srv_exe, str(p["leaf_ec_chain"]), str(p["leaf_ec_key"]), str(port_file)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            btrc_port = int(self._wait_for_port_file(srv_proc, port_file, "btrc TlsServer"))
            cli_ctx = ssl.create_default_context(cafile=str(p["root_ec"]))
            cli_ctx.minimum_version = ssl.TLSVersion.TLSv1_3
            cli_ctx.maximum_version = ssl.TLSVersion.TLSv1_3
            cli_ctx.set_alpn_protocols(["btrc-tls13"])
            with socket.create_connection(("127.0.0.1", btrc_port), timeout=10) as raw_cli:
                raw_cli.settimeout(10)
                with cli_ctx.wrap_socket(raw_cli, server_hostname="localhost") as tls_cli:
                    self.assertEqual(tls_cli.version(), "TLSv1.3")
                    self.assertEqual(tls_cli.selected_alpn_protocol(), "btrc-tls13")
                    tls_cli.sendall(b"from-openssl-client")
                    reply = tls_cli.recv(128)
                    self.assertEqual(reply, b"btrc-server:from-openssl-client")
            out, err = srv_proc.communicate(timeout=10)
            self.assertEqual(srv_proc.returncode, 0, err)
            self.assertIn("SRV_OK:TLS_", out)
            self.assertIn(":btrc-tls13:localhost", out)
        finally:
            if srv_proc.poll() is None:
                srv_proc.terminate()
            srv_proc.communicate(timeout=5)

    def test_closes_obligations_and_cross_target_check_only(self):
        # 1. Verify @closes enforcement on TlsStream, TlsServer, TlsRecordCipher, TlsKeySchedule
        for code in [
            "import Library.Net.{TlsKeySchedule, TlsWireTable};\nvoid main() { TlsKeySchedule ks = TlsKeySchedule(TlsCipherSuite.Aes128GcmSha256); Console.print(ks.cipherSuite == TlsCipherSuite.Aes128GcmSha256); }\n",
            "import Library.Net.{TlsKeySchedule, TlsWireTable};\nvoid main() { TlsRecordCipher c = TlsRecordCipher(TlsCipherSuite.Aes128GcmSha256, MemoryRange.allocate<u8>(32)); Console.print(c.isClosed); }\n",
            "import Library.Net.{IpAddr, Socket, Tls};\nvoid main() { TlsStream s = TlsStream.connect(SocketAddr.v4(IPv4Addr.localhost(), 443), TlsConfig(\"localhost\")); Console.print(s.isClosed); }\n",
        ]:
            diags = self._build_diagnostics(["Library.Core", "Library.Crypto", "Library.System", "Library.Net"], code)
            self.assertTrue(any("E0141" in d for d in diags), diags)

        # 2. Cross-target check_only=True on Crypto and Net (macos, ios, ipados, web, plus windows with stub SDKROOT)
        with tempfile.TemporaryDirectory() as raw:
            td = Path(raw)
            crypto_copy = td / "CryptoCopy"
            net_copy = td / "NetCopy"
            shutil.copytree(ROOT / "stdlib" / "Crypto", crypto_copy)
            shutil.copytree(ROOT / "stdlib" / "Net", net_copy)
            for tgt in ("macos", "ios", "ipados", "web"):
                for label, pkg_dir in (("Crypto", crypto_copy), ("Net", net_copy)):
                    res = build(pkg_dir, td / f"s_{label}_{tgt}", target=tgt, jobs=4, check_only=True)
                    self.assertEqual(res.diagnostics, [], f"{label} target={tgt}: {res.diagnostics}")

            # Windows cross-target check_only=True using stub Windows SDKROOT (matching tests/test_interop.py)
            win_sdk = td / "win_sdk"
            for rel, content in WIN32_STUB_HEADERS.items():
                hp = win_sdk / rel
                hp.parent.mkdir(parents=True, exist_ok=True)
                hp.write_text(content)
            prev_sdk = os.environ.get("SDKROOT")
            os.environ["SDKROOT"] = str(win_sdk)
            try:
                for label, pkg_dir in (("Crypto", crypto_copy), ("Net", net_copy)):
                    res = build(pkg_dir, td / f"s_{label}_windows", target="windows", jobs=4, check_only=True)
                    self.assertEqual(res.diagnostics, [], f"{label} target=windows: {res.diagnostics}")
            finally:
                if prev_sdk is None:
                    os.environ.pop("SDKROOT", None)
                else:
                    os.environ["SDKROOT"] = prev_sdk

            for pkg_name in ("Crypto", "Net"):
                self.assertFalse((ROOT / "stdlib" / pkg_name / "build").exists(), f"stdlib/{pkg_name}/build left behind")


if __name__ == "__main__":
    unittest.main()
