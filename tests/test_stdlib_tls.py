"""Comprehensive RFC 8446 TLS 1.3, adversarial MemoryTransport, HTTP/1.1 framing, IPv6/timeout, and live OpenSSL 3 interop tests.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python python3 -B -m unittest tests/test_stdlib_tls.py
"""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402

# A `clang` triple for each platform whose C this Mac compiles but does not run. Android names API 28, the first with `aligned_alloc`,
# `getrandom` and `posix_spawn`.
CROSS_TRIPLES = {"windows": "x86_64-pc-windows-gnu", "glibc": "x86_64-linux-gnu", "musl": "x86_64-linux-musl", "android": "aarch64-linux-android28"}


def native_sysroot(platform: str, out: Path) -> Path | None:
    """Makes `out` an SDKROOT of the platform's real C headers from the Nix store: MinGW-w64, x86-64 glibc or musl, or Android NDK r29.

    Returns None when the store does not have them.
    """
    store = Path("/nix/store")
    zig = sorted(store.glob("*-zig-*/lib/zig/libc/include"))[-1:]
    if platform == "windows":
        roots = [inc / "any-windows-any" for inc in zig]
    elif platform == "musl":
        roots = [inc / part for inc in zig for part in ("x86_64-linux-musl", "generic-musl", "x86-linux-any", "any-linux-any")]
    elif platform == "glibc":
        roots = [inc for inc in sorted(store.glob("*-glibc-2.*-dev/include"))
                 if "__x86_64__" in (inc / "bits" / "wordsize.h").read_text()][-1:]
    else:
        ndk = sorted(store.glob("*-ndk-29.*/libexec/android-sdk/ndk/*/toolchains/llvm/prebuilt/*/sysroot/usr/include"))[-1:]
        roots = [inc / part for inc in ndk for part in ("aarch64-linux-android", ".")]
    if not roots:
        return None
    for root in roots:
        for folder, _, names in os.walk(root, followlinks=True):
            made = out / "usr" / "include" / Path(folder).relative_to(root)
            made.mkdir(parents=True, exist_ok=True)
            for name in names:
                if not (made / name).exists():
                    (made / name).symlink_to(Path(folder) / name)
    return out


def _find_openssl3() -> str | None:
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


def _run_ossl(ossl: str, d: Path, *args: str) -> None:
    proc = subprocess.run([ossl, *args], cwd=d, capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        raise RuntimeError(f"openssl {' '.join(args)} failed:\n{proc.stderr}")


def _generate_tls_pki(ossl: str, d: Path) -> dict[str, Path]:
    d.mkdir(parents=True, exist_ok=True)

    def wext(name: str, body: str) -> Path:
        p = d / f"{name}.ext"
        p.write_text(body)
        return p

    def sign(csr: Path, ca: Path, ca_k: Path, ext: Path, out: Path, dig: str | None = "-sha256") -> None:
        cmd = ["x509", "-req", "-in", str(csr), "-CA", str(ca), "-CAkey", str(ca_k), "-CAcreateserial"]
        if dig:
            cmd.append(dig)
        cmd.extend(["-days", "365", "-extfile", str(ext), "-out", str(out)])
        _run_ossl(ossl, d, *cmd)

    leaf_ext = wext("leaf", "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:localhost,DNS:*.btrc.test,IP:127.0.0.1,IP:::1\n")
    int_ext = wext("int", "basicConstraints=critical,CA:TRUE,pathlen:0\nkeyUsage=critical,keyCertSign,cRLSign\n")
    cli_ext = wext("cli", "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=clientAuth\n")

    # 1. ECDSA P-256 3-tier chain + mTLS client cert
    root_ec_k, root_ec = d / "root_ec.key", d / "root_ec.pem"
    _run_ossl(ossl, d, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(root_ec_k))
    _run_ossl(ossl, d, "req", "-x509", "-new", "-key", str(root_ec_k), "-sha256", "-days", "365", "-subj", "/CN=Root EC",
              "-addext", "basicConstraints=critical,CA:TRUE,pathlen:1", "-addext", "keyUsage=critical,keyCertSign", "-out", str(root_ec))
    int_ec_k, int_ec_csr, int_ec = d / "int_ec.key", d / "int_ec.csr", d / "int_ec.pem"
    _run_ossl(ossl, d, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(int_ec_k))
    _run_ossl(ossl, d, "req", "-new", "-key", str(int_ec_k), "-subj", "/CN=Int EC", "-out", str(int_ec_csr))
    sign(int_ec_csr, root_ec, root_ec_k, int_ext, int_ec)
    leaf_ec_k, leaf_ec_csr, leaf_ec, leaf_ec_chain = d / "leaf_ec.key", d / "leaf_ec.csr", d / "leaf_ec.pem", d / "leaf_ec_chain.pem"
    _run_ossl(ossl, d, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(leaf_ec_k))
    _run_ossl(ossl, d, "req", "-new", "-key", str(leaf_ec_k), "-subj", "/CN=localhost", "-out", str(leaf_ec_csr))
    sign(leaf_ec_csr, int_ec, int_ec_k, leaf_ext, leaf_ec)
    leaf_ec_chain.write_text(leaf_ec.read_text() + int_ec.read_text())

    cli_ec_k, cli_ec_csr, cli_ec = d / "cli_ec.key", d / "cli_ec.csr", d / "cli_ec.pem"
    _run_ossl(ossl, d, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(cli_ec_k))
    _run_ossl(ossl, d, "req", "-new", "-key", str(cli_ec_k), "-subj", "/CN=btrc-client", "-out", str(cli_ec_csr))
    sign(cli_ec_csr, root_ec, root_ec_k, cli_ext, cli_ec)

    # 2. ECDSA P-384 Root -> P-384 Leaf (real internet P-384 chain!)
    root_p384_k, root_p384 = d / "root_p384.key", d / "root_p384.pem"
    _run_ossl(ossl, d, "ecparam", "-name", "secp384r1", "-genkey", "-noout", "-out", str(root_p384_k))
    _run_ossl(ossl, d, "req", "-x509", "-new", "-key", str(root_p384_k), "-sha384", "-days", "365", "-subj", "/CN=Root P384",
              "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign", "-out", str(root_p384))
    leaf_p384_k, leaf_p384_csr, leaf_p384 = d / "leaf_p384.key", d / "leaf_p384.csr", d / "leaf_p384.pem"
    _run_ossl(ossl, d, "ecparam", "-name", "secp384r1", "-genkey", "-noout", "-out", str(leaf_p384_k))
    _run_ossl(ossl, d, "req", "-new", "-key", str(leaf_p384_k), "-subj", "/CN=localhost", "-out", str(leaf_p384_csr))
    sign(leaf_p384_csr, root_p384, root_p384_k, leaf_ext, leaf_p384, dig="-sha384")

    # 3. Ed25519 Root -> Ed25519 Leaf
    root_ed_k, root_ed = d / "root_ed.key", d / "root_ed.pem"
    _run_ossl(ossl, d, "genpkey", "-algorithm", "ED25519", "-out", str(root_ed_k))
    _run_ossl(ossl, d, "req", "-x509", "-new", "-key", str(root_ed_k), "-days", "365", "-subj", "/CN=Root Ed25519",
              "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign", "-out", str(root_ed))
    leaf_ed_k, leaf_ed_csr, leaf_ed = d / "leaf_ed.key", d / "leaf_ed.csr", d / "leaf_ed.pem"
    _run_ossl(ossl, d, "genpkey", "-algorithm", "ED25519", "-out", str(leaf_ed_k))
    _run_ossl(ossl, d, "req", "-new", "-key", str(leaf_ed_k), "-subj", "/CN=localhost", "-out", str(leaf_ed_csr))
    sign(leaf_ed_csr, root_ed, root_ed_k, leaf_ext, leaf_ed, dig=None)

    # 4. RSA-2048 Root -> RSA-2048 Leaf (SHA-384)
    root_rsa_k, root_rsa = d / "root_rsa.key", d / "root_rsa.pem"
    _run_ossl(ossl, d, "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(root_rsa_k))
    _run_ossl(ossl, d, "req", "-x509", "-new", "-key", str(root_rsa_k), "-sha384", "-days", "365", "-subj", "/CN=Root RSA",
              "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign", "-out", str(root_rsa))
    leaf_rsa_k, leaf_rsa_csr, leaf_rsa = d / "leaf_rsa.key", d / "leaf_rsa.csr", d / "leaf_rsa.pem"
    _run_ossl(ossl, d, "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(leaf_rsa_k))
    _run_ossl(ossl, d, "req", "-new", "-key", str(leaf_rsa_k), "-subj", "/CN=localhost", "-out", str(leaf_rsa_csr))
    sign(leaf_rsa_csr, root_rsa, root_rsa_k, leaf_ext, leaf_rsa, dig="-sha384")

    return {
        "root_ec": root_ec, "int_ec": int_ec, "leaf_ec": leaf_ec, "leaf_ec_key": leaf_ec_k, "leaf_ec_chain": leaf_ec_chain,
        "cli_ec": cli_ec, "cli_ec_key": cli_ec_k,
        "root_p384": root_p384, "leaf_p384": leaf_p384, "leaf_p384_key": leaf_p384_k,
        "root_ed": root_ed, "leaf_ed": leaf_ed, "leaf_ed_key": leaf_ed_k,
        "root_rsa": root_rsa, "leaf_rsa": leaf_rsa, "leaf_rsa_key": leaf_rsa_k,
    }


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
            raise unittest.SkipTest("OpenSSL 3 binary not found")
        cls._pki = _generate_tls_pki(cls._openssl_bin, Path(cls._tmp.name) / "pki")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _compile(self, deps: list[str], code: str) -> str:
        type(self)._counter += 1
        pkg = Path(self._tmp.name) / f"TlsTest_{type(self)._counter}"
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "btrc.toml").write_text(manifest(pkg.name, *deps))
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

    def _build_diagnostics(self, deps: list[str], code: str) -> list[str]:
        type(self)._counter += 1
        pkg = Path(self._tmp.name) / f"TlsDiag_{type(self)._counter}"
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "btrc.toml").write_text(manifest(pkg.name, *deps))
        (pkg / "Main.btrc").write_text(code)
        return build(pkg, self._store, jobs=4).diagnostics

    def _wait_port(self, proc: subprocess.Popen[str], port_file: Path, label: str, timeout: float = 10.0) -> str:
        deadline = time.monotonic() + timeout
        while not port_file.exists() and time.monotonic() < deadline:
            if proc.poll() is not None:
                so, se = proc.communicate(timeout=5)
                self.fail(f"{label} exited early: out={so!r} err={se!r}")
            time.sleep(0.02)
        self.assertTrue(port_file.exists(), f"{label} did not publish port within {timeout:.0f}s")
        return port_file.read_text().strip()

    def test_adversarial_memory_transport_tls_and_http_framing(self):
        lines = self._run(
            ["Library.Core", "Library.Crypto", "Library.System", "Library.Net"],
            r"""
import Library.Core.Bytes.{Bytes, ByteWriter, Hex};
import Library.Core.Compression.{Brotli, Gzip, Zlib};
import Library.Crypto.ConstantTime;
import Library.Net.{DNS, HTTP, HTTPClient, HTTPFraming, IPAddr, SocketAddr, TCP, TLS, TLSConfig, TLSKeySchedule, TLSServer, TLSWireTable, Transport, TrustStore};
import Library.Core.Time.Clock;

MemoryRange<u8> wrapRecord(u8 rtype, u16 ver, MemoryRange<u8> body) {
	MemoryRange<u8> out = MemoryRange.allocate<u8>(5 + body.length);
	out[0] = rtype;
	Bytes.writeU16BE(out, 1, ver);
	Bytes.writeU16BE(out, 3, u16(body.length));
	if (body.length > 0) {
		out.copyRange(5, body, 0, body.length);
	}
	return out;
}

MemoryRange<u8> frameHs(u8 mtype, MemoryRange<u8> body) {
	MemoryRange<u8> out = MemoryRange.allocate<u8>(4 + body.length);
	out[0] = mtype;
	out[1] = u8((body.length >> 16) & 0xFF);
	out[2] = u8((body.length >> 8) & 0xFF);
	out[3] = u8(body.length & 0xFF);
	if (body.length > 0) {
		out.copyRange(4, body, 0, body.length);
	}
	return out;
}

MemoryRange<u8> makeShRecord(MemoryRange<u8> rand32, MemoryRange<u8> sid, MemoryRange<u8> exts) {
	ByteWriter b = ByteWriter(128);
	b.writeU16BE(0x0303);
	b.writeBytes(rand32);
	b.writeU8(u8(sid.length));
	b.writeBytes(sid);
	b.writeU16BE(0x1301);
	b.writeU8(0);
	b.writeU16BE(u16(exts.length));
	b.writeBytes(exts);
	return wrapRecord(22, 0x0303, frameHs(2, b.toMemoryRange()));
}

void main() {
	// 1. Downgrade canary in ServerHello.random -> IllegalParameter + fatal alert transmitted on wire!
	bool dgOk = false;
	bool dgAlertSent = false;
	MemoryTransport peer1 = MemoryTransport.create();
	try {
		MemoryRange<u8> dgRand = MemoryRange.allocate<u8>(32);
		dgRand.copyRange(24, Hex.decode("444F574E47524401"), 0, 8);
		ByteWriter shExts = ByteWriter(16);
		shExts.writeU16BE(43);
		shExts.writeU16BE(2);
		shExts.writeU16BE(0x0304);
		peer1.writeAll(makeShRecord(dgRand, MemoryRange.allocate<u8>(0), shExts.toMemoryRange()));
		try {
			TLSStream s = TLSStream.clientOverTransport(peer1.makePeer(), TLSConfig("localhost"));
			s.close();
		} catch (TLSError e) {
			dgOk = e.alert == TLSAlertDescription.IllegalParameter;
		}
		MemoryRange<u8> wireBuf = MemoryRange.allocate<u8>(4096);
		i64 wireN = peer1.read(wireBuf);
		string wireHex = Hex.encode(wireBuf.subrange(0, wireN));
		dgAlertSent = wireHex.contains("1503030002022f");
	} finally {
		peer1.close();
	}

	// 2. A ChangeCipherSpec before the ServerHello is dropped (RFC 8446 section 5): the client goes on to the ServerHello and refuses that.
	bool preCcsOk = false;
	MemoryTransport peer2 = MemoryTransport.create();
	try {
		peer2.writeAll(wrapRecord(20, 0x0303, Hex.decode("01")));
		MemoryRange<u8> downgraded = MemoryRange.allocate<u8>(32);
		downgraded.copyRange(24, Hex.decode("444F574E47524401"), 0, 8);
		peer2.writeAll(makeShRecord(downgraded, MemoryRange.allocate<u8>(0), Hex.decode("002b00020304")));
		try {
			TLSStream s = TLSStream.clientOverTransport(peer2.makePeer(), TLSConfig("localhost"));
			s.close();
		} catch (TLSError e) {
			preCcsOk = e.alert == TLSAlertDescription.IllegalParameter;
		}
	} finally {
		peer2.close();
	}

	// 3. Invalid AlertLevel (3) rejected with IllegalParameter!
	bool badAlertLvlOk = false;
	MemoryTransport peer3 = MemoryTransport.create();
	try {
		peer3.writeAll(wrapRecord(21, 0x0303, Hex.decode("0328")));
		try {
			TLSStream s = TLSStream.clientOverTransport(peer3.makePeer(), TLSConfig("localhost"));
			s.close();
		} catch (TLSError e) {
			badAlertLvlOk = e.alert == TLSAlertDescription.IllegalParameter;
		}
	} finally {
		peer3.close();
	}

	// 4. Unsolicited extension in ServerHello -> UnsupportedExtension!
	bool unsolExtOk = false;
	MemoryTransport peer4 = MemoryTransport.create();
	try {
		MemoryRange<u8> okRand = MemoryRange.allocate<u8>(32);
		okRand[0] = 7;
		ByteWriter badExts = ByteWriter(32);
		badExts.writeU16BE(43);
		badExts.writeU16BE(2);
		badExts.writeU16BE(0x0304);
		badExts.writeU16BE(0x1234);
		badExts.writeU16BE(0);
		peer4.writeAll(makeShRecord(okRand, MemoryRange.allocate<u8>(0), badExts.toMemoryRange()));
		try {
			TLSStream s = TLSStream.clientOverTransport(peer4.makePeer(), TLSConfig("localhost"));
			s.close();
		} catch (TLSError e) {
			unsolExtOk = e.alert == TLSAlertDescription.UnsupportedExtension;
		}
	} finally {
		peer4.close();
	}

	// 5. No-op HelloRetryRequest (same group, no cookie) rejected with IllegalParameter!
	bool noopHrrOk = false;
	MemoryTransport peer5 = MemoryTransport.create();
	try {
		MemoryRange<u8> hrrRand = Hex.decode("CF21AD74E59A6111BE1D8C021E65B891C2A211167ABB8C5E079E09E2C8A8339C");
		ByteWriter hrrExts = ByteWriter(24);
		hrrExts.writeU16BE(43);
		hrrExts.writeU16BE(2);
		hrrExts.writeU16BE(0x0304);
		hrrExts.writeU16BE(51);
		hrrExts.writeU16BE(2);
		hrrExts.writeU16BE(0x001D);
		peer5.writeAll(makeShRecord(hrrRand, MemoryRange.allocate<u8>(0), hrrExts.toMemoryRange()));
		try {
			TLSStream s = TLSStream.clientOverTransport(peer5.makePeer(), TLSConfig("localhost"));
			s.close();
		} catch (TLSError e) {
			noopHrrOk = e.alert == TLSAlertDescription.IllegalParameter;
		}
	} finally {
		peer5.close();
	}
	// 6. Warning user_canceled alert flood (> 4) rejected with UnexpectedMessage!
	bool ucFloodOk = false;
	MemoryTransport peer6 = MemoryTransport.create();
	try {
		for (i64 k = 0; k < 6; k += 1) {
			peer6.writeAll(wrapRecord(21, 0x0303, Hex.decode("015a")));
		}
		try {
			TLSStream s = TLSStream.clientOverTransport(peer6.makePeer(), TLSConfig("localhost"));
			s.close();
		} catch (TLSError e) {
			ucFloodOk = e.alert == TLSAlertDescription.UnexpectedMessage;
		}
	} finally {
		peer6.close();
	}

	// 7. RFC 8446 §5.4 padded record (16384B payload + 1B type + 239B zero pad = 16624B inner, 16640B ciphertext)!
	MemoryRange<u8> padSecret = MemoryRange.allocate<u8>(32);
	padSecret[0] = 0x42;
	bool paddedRecOk = false;
	TLSRecordCipher txC = TLSRecordCipher(TLSCipherSuite.ChaCha20Poly1305Sha256, padSecret);
	try {
		TLSRecordCipher rxC = TLSRecordCipher(TLSCipherSuite.ChaCha20Poly1305Sha256, padSecret);
		try {
			MemoryRange<u8> pt16k = MemoryRange.allocate<u8>(TLS_MAX_PLAINTEXT_BYTES);
			for (i64 i = 0; i < pt16k.length; i += 1) {
				pt16k[i] = u8((i * 17 + 3) & 0xFF);
			}
			MemoryRange<u8> wire = MemoryRange.allocate<u8>(TLS_RECORD_HEADER_BYTES + TLS_MAX_CIPHERTEXT_BYTES);
			wire.copyRange(TLS_RECORD_HEADER_BYTES, pt16k, 0, pt16k.length);
			MemoryRange<u8> padded = txC.seal(TLSContentType.ApplicationData, wire, pt16k.length, 239);
			var (inType, decOut) = rxC.open(padded);
			paddedRecOk = padded.length == TLS_RECORD_HEADER_BYTES + TLS_MAX_CIPHERTEXT_BYTES && inType == u8(TLSContentType.ApplicationData) && decOut.length == TLS_MAX_PLAINTEXT_BYTES && ConstantTime.equals(decOut, pt16k);
		} finally {
			rxC.close();
		}
	} finally {
		txC.close();
	}

	// 8. Default Accept-Encoding is "gzip, deflate, br", caller-supplied Accept-Encoding disables auto-decompress, multi-header depth > 4 rejected!
	//    Plus macOS OS DNS (NSHost) & non-blocking connect error check!
	Console.print(dgOk && dgAlertSent && preCcsOk && badAlertLvlOk && unsolExtOk && noopHrrOk && ucFloodOk && paddedRecOk);

	// 5. Incremental HTTP/1.1 framing over MemoryTransport with 5-byte chunks:
	//    100 Continue + 103 Early Hints -> 200 OK chunked + trailer (no EOF!), HEAD, 204, 304, overflow CL, gzip/deflate/br + bomb cap!
	MemoryTransport ht1 = MemoryTransport.create();
	try {
		ht1.setMaxReadChunk(5);
		ht1.injectIncoming("HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 103 Early Hints\r\nLink: </a.css>\r\n\r\nHTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nhello\r\n6;ext=1\r\n-world\r\n0\r\nX-Trailer: ok\r\n\r\n".toBytes());
		HTTPHeaders badCaller = HTTPHeaders();
		badCaller.set("Host", "spoofed.evil");
		badCaller.set("Content-Length", "999");
		HTTPResponse r1 = HTTPClient.sendOverTransport(ht1, HTTPMethod.Post, "http://api.btrc.test/echo", null, badCaller);
		string sent1 = string.fromBytes(ht1.drainOutgoing());
		bool h1Ok = r1.statusCode == 200 && r1.bodyText() == "hello-world"
			&& sent1.contains("Host: api.btrc.test\r\n") && !sent1.contains("spoofed.evil")
			&& sent1.contains("Content-Length: 0\r\n") && sent1.contains("User-Agent: btrc\r\n")
			&& sent1.contains("Accept-Encoding: gzip, deflate, br\r\n");
		Console.print(h1Ok);
	} finally {
		ht1.close();
	}

	MemoryTransport ht2 = MemoryTransport.create();
	try {
		ht2.injectIncoming("HTTP/1.1 200 OK\r\nContent-Length: 99999\r\n\r\n".toBytes());
		HTTPResponse rHead = HTTPClient.sendOverTransport(ht2, HTTPMethod.Head, "http://api.btrc.test/h");
		ht2.injectIncoming("HTTP/1.1 204 No Content\r\n\r\n".toBytes());
		HTTPResponse r204 = HTTPClient.sendOverTransport(ht2, HTTPMethod.Get, "http://api.btrc.test/n");
		ht2.injectIncoming("HTTP/1.1 304 Not Modified\r\nETag: \"v1\"\r\n\r\n".toBytes());
		HTTPResponse r304 = HTTPClient.sendOverTransport(ht2, HTTPMethod.Get, "http://api.btrc.test/m");
		Console.print(rHead.statusCode == 200 && rHead.body.length == 0 && r204.statusCode == 204 && r304.statusCode == 304);
	} finally {
		ht2.close();
	}

	MemoryTransport ht3 = MemoryTransport.create();
	try {
		ht3.injectIncoming("HTTP/1.1 200 OK\r\nContent-Length: 9999999999999999999999\r\n\r\n".toBytes());
		bool overflowCaught = false;
		try {
			HTTPClient.sendOverTransport(ht3, HTTPMethod.Get, "http://api.btrc.test/ov");
		} catch (FormatError e) {
			overflowCaught = true;
		}
		// Gzip + Zlib(deflate) + Brotli transparent decompression & zip-bomb cap!
		MemoryRange<u8> gz = Gzip.compress("compressed-gzip-ok".toBytes());
		ByteWriter rGz = ByteWriter(128);
		rGz.writeString(f"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: {gz.length}\r\n\r\n");
		rGz.writeBytes(gz);
		MemoryTransport ht4 = MemoryTransport.create();
		try {
			ht4.injectIncoming(rGz.toMemoryRange());
			HTTPResponse respGz = HTTPClient.sendOverTransport(ht4, HTTPMethod.Get, "http://api.btrc.test/gz");
			MemoryRange<u8> zl = Zlib.compress("compressed-deflate-ok".toBytes());
			ByteWriter rZl = ByteWriter(128);
			rZl.writeString(f"HTTP/1.1 200 OK\r\nContent-Encoding: deflate\r\nContent-Length: {zl.length}\r\n\r\n");
			rZl.writeBytes(zl);
			ht4.injectIncoming(rZl.toMemoryRange());
			HTTPResponse respZl = HTTPClient.sendOverTransport(ht4, HTTPMethod.Get, "http://api.btrc.test/zl");
			MemoryRange<u8> br = Brotli.compress("compressed-br-ok".toBytes());
			ByteWriter rBr = ByteWriter(128);
			rBr.writeString(f"HTTP/1.1 200 OK\r\nContent-Encoding: br\r\nContent-Length: {br.length}\r\n\r\n");
			rBr.writeBytes(br);
			ht4.injectIncoming(rBr.toMemoryRange());
			HTTPResponse respBr = HTTPClient.sendOverTransport(ht4, HTTPMethod.Get, "http://api.btrc.test/br");
			// Zip-bomb cap check: 10-byte limit rejects 40-byte gzip payload!
			HTTPClientConfig tinyCfg = HTTPClientConfig();
			tinyCfg.maxBodyBytes = 10;
			MemoryRange<u8> bomb = Gzip.compress("0123456789012345678901234567890123456789".toBytes());
			ByteWriter rBomb = ByteWriter(128);
			rBomb.writeString(f"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: {bomb.length}\r\n\r\n");
			rBomb.writeBytes(bomb);
			bool bombCaught = false;
			ht4.injectIncoming(rBomb.toMemoryRange());
			try {
				HTTPClient.sendOverTransport(ht4, HTTPMethod.Get, "http://api.btrc.test/bomb", config = tinyCfg);
			} catch (IError e) {
				bombCaught = true;
			}
			// Caller-supplied Accept-Encoding: gzip must NOT auto-decompress!
			ht4.injectIncoming(rGz.toMemoryRange());
			HTTPHeaders rawAe = HTTPHeaders();
			rawAe.set("Accept-Encoding", "gzip");
			HTTPResponse rawGzResp = HTTPClient.sendOverTransport(ht4, HTTPMethod.Get, "http://api.btrc.test/rawgz", null, rawAe);
			bool noAutoDecompOk = rawGzResp.headers.has("Content-Encoding") && ConstantTime.equals(rawGzResp.body, gz);
			// Stacked Content-Encoding > 4 layers rejected!
			ByteWriter rStack = ByteWriter(160);
			rStack.writeString("HTTP/1.1 200 OK\r\nContent-Encoding: gzip, gzip\r\nContent-Encoding: gzip, gzip, gzip\r\nContent-Length: 2\r\n\r\nhi");
			ht4.injectIncoming(rStack.toMemoryRange());
			bool stackCapCaught = false;
			try {
				HTTPClient.sendOverTransport(ht4, HTTPMethod.Get, "http://api.btrc.test/stack");
			} catch (FormatError e) {
				stackCapCaught = true;
			}
			// OS DNS (macOS NSHost) single-shot resolveAddrs resolves localhost quickly (< 500ms, zero 2s UDP AAAA stall)!
			i64 dnsT0 = Clock.monotonicMillis();
			Vector<IPAddr> resolved = DNS.resolveAddrs("localhost");
			i64 dnsElapsedMs = Clock.monotonicMillis() - dnsT0;
			bool dnsOk = resolved.length >= 1 && dnsElapsedMs < 500;
			// Non-blocking TCPStream.connect to closed port fails cleanly without hanging!
			TCPListener tmpL = TCPListener.bind(SocketAddr.v4(IPv4Addr.localhost(), 0));
			u16 closedPort = 0;
			try {
				closedPort = tmpL.localAddr().port;
			} finally {
				tmpL.close();
			}
			bool refusedOk = false;
			try {
				TCPStream dead = TCPStream.connect(SocketAddr.v4(IPv4Addr.localhost(), closedPort), 1000);
				dead.close();
			} catch (IError e) {
				refusedOk = true;
			}
			Console.print(overflowCaught && bombCaught && noAutoDecompOk && stackCapCaught && dnsOk && refusedOk && respGz.bodyText() == "compressed-gzip-ok" && respZl.bodyText() == "compressed-deflate-ok" && respBr.bodyText() == "compressed-br-ok");
		} finally {
			ht4.close();
		}
	} finally {
		ht3.close();
	}
}
""",
        )
        self.assertEqual(lines, ["true"] * 4)

    def test_hello_retry_request_key_share_rules(self):
        """Checks RFC 8446 §4.1.4 and §4.2.8 on both sides: which HelloRetryRequests a client follows, and when a server names a group."""
        lines = self._run(
            ["Library.Core", "Library.Crypto", "Library.System", "Library.Net"],
            r"""
import Library.Core.Memory.Runtime;
import Library.Core.Bytes.{Bytes, ByteWriter, Hex};
import Library.Net.{TLS, TLSConfig, TLSKeySchedule, TLSServer, TLSWireTable, Transport};
import Library.System.File;

/// A server that answers the first ClientHello with one HelloRetryRequest carrying `extensions`, then ends the stream.
class RetryingServer implements ITransport {
	private Vector<u8> received;
	private MemoryRange<u8> extensions;
	private MemoryRange<u8>? reply = null;
	private bool closed = false;

	RetryingServer(Vector<u8> received, string extensionsHex) {
		self.received = received;
		self.extensions = Hex.decode(extensionsHex);
	}

	~RetryingServer() {}

	public i64 read(MemoryRange<u8> buffer) {
		if (self.reply == null) {
			// Record header 5, handshake header 4, version 2, random 32, then the session id the server must echo.
			MemoryRange<u8> sid = self.received.memoryRange().subrange(43, 33);
			ByteWriter body = ByteWriter(128);
			body.writeBytes(Hex.decode("0303CF21AD74E59A6111BE1D8C021E65B891C2A211167ABB8C5E079E09E2C8A8339C"));
			body.writeBytes(sid);
			body.writeBytes(Hex.decode("130100"));
			body.writeU16BE(u16(self.extensions.length));
			body.writeBytes(self.extensions);
			ByteWriter record = ByteWriter(160);
			record.writeBytes(Hex.decode("160303"));
			record.writeU16BE(u16(body.length + 4));
			record.writeBytes(Hex.decode("0200"));
			record.writeU16BE(u16(body.length));
			record.writeBytes(body.toMemoryRange());
			self.reply = record.toMemoryRange();
		}
		MemoryRange<u8>? left = self.reply;
		if (left == null || left.length == 0) {
			return 0;
		}
		i64 n = Math.min(left.length, buffer.length);
		buffer.copyRange(0, left, 0, n);
		self.reply = left.subrange(n, left.length - n);
		return n;
	}

	public i64 write(const MemoryRange<u8> data) {
		self.received.extend(data);
		return data.length;
	}

	public void writeAll(const MemoryRange<u8> data) {
		self.write(data);
	}

	public i64? readDeadline() {
		return null;
	}

	public i64 readBefore(MemoryRange<u8> buffer, i64? deadlineNs) {
		return self.read(buffer);
	}

	public i64? writeDeadline() {
		return null;
	}

	public void writeAllBefore(const MemoryRange<u8> data, i64? deadlineNs) {
		self.write(data);
	}

	public i64? readNow(MemoryRange<u8> buffer) { return self.readBefore(buffer, null); }
	public (i64, bool) writeNow(const MemoryRange<u8> data) { return self.writeUntilReadable(data, null); }
	public (i64, bool) writeUntilReadable(const MemoryRange<u8> data, i64? deadlineNs) {
		self.writeAllBefore(data, deadlineNs);
		return (data.length, true);
	}

	@realtime public bool isClosed { get => self.closed; }

	@closes @noThrow public void close() {
		self.closed = true;
	}
}

/// The handshake messages among the plaintext TLS records in `wire`.
Vector<MemoryRange<u8>> hellos(MemoryRange<u8> wire) {
	Vector<MemoryRange<u8>> out = Vector<MemoryRange<u8>>();
	i64 pos = 0;
	while (pos + 5 <= wire.length) {
		i64 len = i64(Bytes.readU16BE(wire, pos + 3));
		if (wire[pos] == 22) {
			out.push(wire.subrange(pos + 5, len));
		}
		pos += 5 + len;
	}
	return out;
}

/// The hex of extension `id` in a ClientHello or ServerHello, or `none`.
string extension(MemoryRange<u8> hello, u16 id) {
	i64 pos = 38;
	pos += 1 + i64(hello[pos]);
	if (hello[0] == 1) {
		pos += 2 + i64(Bytes.readU16BE(hello, pos));
		pos += 1 + i64(hello[pos]);
	} else {
		pos += 3;
	}
	pos += 2;
	while (pos + 4 <= hello.length) {
		i64 len = i64(Bytes.readU16BE(hello, pos + 2));
		if (Bytes.readU16BE(hello, pos) == id) {
			return Hex.encode(hello.subrange(pos + 4, len));
		}
		pos += 4 + len;
	}
	return "none";
}

void retry(string name, string extensionsHex) {
	Vector<u8> received = Vector<u8>();
	bool illegal = false;
	try {
		TLSStream s = TLSStream.clientOverTransport(RetryingServer(received, extensionsHex), TLSConfig("localhost"));
		s.close();
	} catch (TLSError e) {
		illegal = e.alert == TLSAlertDescription.IllegalParameter;
	}
	Vector<MemoryRange<u8>> sent = hellos(received.memoryRange());
	if (sent.length < 2) {
		Console.print(f"{name}: rejected={illegal}");
		return;
	}
	bool sameShare = extension(sent[0], 51) == extension(sent[1], 51);
	Console.print(f"{name}: cookie={extension(sent[1], 44)} sameShare={sameShare} group={extension(sent[1], 51).slice(4, 8)}");
}

void serve(string name, TLSServerConfig cfg) {
	Vector<u8> received = Vector<u8>();
	try {
		TLSStream s = TLSStream.clientOverTransport(RetryingServer(received, "002b00020304"), TLSConfig("localhost"));
		s.close();
	} catch (TLSError ignored) {}
	MemoryRange<u8> firstHello = received.memoryRange().subrange(0, 5 + i64(Bytes.readU16BE(received.memoryRange(), 3)));
	MemoryTransport peer = MemoryTransport.create();
	try {
		peer.writeAll(firstHello);
		try {
			TLSStream s = TLSServer.handshakeOverTransport(peer.makePeer(), cfg);
			s.close();
		} catch (TLSError ignored) {}
		MemoryRange<u8> wire = MemoryRange.allocate<u8>(4096);
		MemoryRange<u8> request = hellos(wire.subrange(0, peer.read(wire)))[0];
		Console.print(f"{name}: keyShare={extension(request, 51)} cookie={extension(request, 44) != "none"}");
	} finally {
		peer.close();
	}
}

void main() {
	string cookie = "002c000b0009c00c1ec00c1ec00c1e";
	retry("sent group", "002b0002030400330002001d");
	retry("sent group and cookie", f"002b0002030400330002001d{cookie}");
	retry("nothing to change", "002b00020304");
	retry("cookie", f"002b00020304{cookie}");
	retry("other group", "002b00020304003300020017");

	TLSServerConfig other = TLSServerConfig.fromPEM(File.readText(Runtime.arg(1)), File.readText(Runtime.arg(2)));
	other.supportedGroups = [TLSNamedGroup.Secp384r1];
	serve("server lacks the share", other);
}
""",
            args=[str(self._pki["leaf_ec_chain"]), str(self._pki["leaf_ec_key"])],
        )
        self.assertEqual(lines, [
            "sent group: rejected=true",
            "sent group and cookie: rejected=true",
            "nothing to change: rejected=true",
            "cookie: cookie=0009c00c1ec00c1ec00c1e sameShare=true group=001d",
            "other group: cookie=none sameShare=false group=0017",
            "server lacks the share: keyShare=0018 cookie=true",
        ])

    def test_pure_btrc_tls13_loopback_p384_mtls_exporter_ipv6_timeout_and_hrr(self):
        p = self._pki
        exe = self._compile(
            ["Library.Core", "Library.Crypto", "Library.System", "Library.Net"],
            """
import Library.Core.Memory.Runtime;
import Library.Core.Bytes.Hex;
import Library.Crypto.{ConstantTime, X509Certificate, X509Identity};
import Library.Net.{HTTP, HTTPClient, HTTPFraming, IPAddr, SocketAddr, TCP, TLS, TLSConfig, TLSKeySchedule, TLSServer, TLSWireTable, TrustStore};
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
	string sc = Runtime.arg(2);
	if (role == "server") {
		TLSServerConfig cfg = TLSServerConfig.fromPEM(File.readText(Runtime.arg(3)), File.readText(Runtime.arg(4)));
		string portFile = Runtime.arg(5);
		SocketAddr bindAddr = SocketAddr.v4(IPv4Addr.localhost(), 0);
		if (sc == "s1_mtls") {
			cfg.cipherSuites = [TLSCipherSuite.Aes128GcmSha256];
			cfg.supportedGroups = [TLSNamedGroup.X25519];
			cfg.alpnProtocols = ["http/1.1", "h2"];
			cfg.clientTrustStore = TrustStore.fromPEM(File.readText(Runtime.arg(6)));
			cfg.requireClientCert = true;
		} else if (sc == "s2_p384_v6") {
			cfg.cipherSuites = [TLSCipherSuite.Aes256GcmSha384];
			cfg.supportedGroups = [TLSNamedGroup.Secp384r1];
			bindAddr = SocketAddr.v6(IPv6Addr.localhost(), 0);
		} else if (sc == "s3_chacha_hrr") {
			cfg.cipherSuites = [TLSCipherSuite.ChaCha20Poly1305Sha256];
			cfg.supportedGroups = [TLSNamedGroup.Secp256r1];
		} else if (sc == "alpn_fail") {
			cfg.alpnProtocols = ["only-h2"];
		} else if (sc == "timeout") {
			TCPListener rawL = TCPListener.bind(SocketAddr.v4(IPv4Addr.localhost(), 0));
			try {
				File.atomicWriteText(portFile, f"{rawL.localAddr().port}");
				TCPStream peer = rawL.accept();
				try {
					MemoryRange<u8> drain = MemoryRange.allocate<u8>(16);
					peer.read(drain);
				} finally {
					peer.close();
				}
			} finally {
				rawL.close();
			}
			Console.print("SRV_OK");
			return;
		}
		TLSServer srv = TLSServer.bind(bindAddr, cfg);
		try {
			File.atomicWriteText(portFile, f"{srv.localAddr().port}");
			if (sc == "alpn_fail") {
				bool gotNoAlpn = false;
				try {
					TLSStream s = srv.acceptAndHandshake();
					s.close();
				} catch (TLSError e) {
					gotNoAlpn = e.alert == TLSAlertDescription.NoApplicationProtocol;
				}
				Console.print(gotNoAlpn ? "SRV_OK" : "SRV_FAIL");
				return;
			}
			TLSStream s = srv.acceptAndHandshake();
			try {
				if (sc == "s1_mtls") {
					MemoryRange<u8> m1 = s.readExact(14);
					MemoryRange<u8> exp = s.exportKeyingMaterial("EXPORTER-btrc", "loopback".toBytes(), 32);
					s.writeAll(exp);
					MemoryRange<u8> gotBig = s.readExact(49152);
					s.writeAll(gotBig);
					X509Certificate? cc = s.peerCertificate;
					bool ok = string.fromBytes(m1) == "ping-before-ku" && cc != null && cc.subjectCommonName == "btrc-client" && s.alpnProtocol == "http/1.1" && s.keyUpdates >= 2;
					Console.print(ok ? "SRV_OK" : "SRV_FAIL");
				} else if (sc == "s2_p384_v6") {
					MemoryRange<u8> got = s.readExact(13);
					s.writeText("p384v6:" + string.fromBytes(got));
					bool ok = s.namedGroup == TLSNamedGroup.Secp384r1 && s.cipherSuite == TLSCipherSuite.Aes256GcmSha384 && s.usedHelloRetryRequest;
					Console.print(ok ? "SRV_OK" : "SRV_FAIL");
				} else if (sc == "s3_chacha_hrr") {
					MemoryRange<u8> got = s.readExact(13);
					s.writeText("rsa:" + string.fromBytes(got));
					bool ok = s.cipherSuite == TLSCipherSuite.ChaCha20Poly1305Sha256 && s.namedGroup == TLSNamedGroup.Secp256r1 && s.usedHelloRetryRequest;
					Console.print(ok ? "SRV_OK" : "SRV_FAIL");
				}
			} finally {
				s.close();
			}
		} finally {
			srv.close();
		}
		return;
	}

	u16 port = parsePortArg(Runtime.arg(3));
	string rootPem = File.readText(Runtime.arg(4));
	if (sc == "timeout") {
		TCPStream t = TCPStream.connect(SocketAddr.v4(IPv4Addr.localhost(), port), 10000);
		try {
			t.setReadTimeout(120);
			bool timedOut = false;
			try {
				t.read(MemoryRange.allocate<u8>(16));
			} catch (PlatformError e) {
				timedOut = e.kind == ErrorKind.TimedOut;
			}
			Console.print(timedOut ? "CLI_OK" : "CLI_FAIL");
		} finally {
			t.close();
		}
		return;
	}
	if (sc == "s1_mtls") {
		MemoryRange<u8> big = makeBigPayload();
		TLSConfig cCfg = TLSConfig.withPinnedRootPEM("localhost", rootPem);
		cCfg.identity = X509Identity.fromPEM(File.readText(Runtime.arg(5)), File.readText(Runtime.arg(6)));
		cCfg.cipherSuites = [TLSCipherSuite.Aes128GcmSha256];
		cCfg.supportedGroups = [TLSNamedGroup.X25519];
		cCfg.alpnProtocols = ["h2", "http/1.1"];
		TLSStream cli = TLSStream.connect(SocketAddr.v4(IPv4Addr.localhost(), port), cCfg);
		try {
			cli.writeText("ping-before-ku");
			MemoryRange<u8> srvExp = cli.readExact(32);
			MemoryRange<u8> cliExp = cli.exportKeyingMaterial("EXPORTER-btrc", "loopback".toBytes(), 32);
			cli.requestKeyUpdate(true);
			cli.writeAll(big);
			MemoryRange<u8> echoBig = cli.readExact(big.length);
			bool ok = ConstantTime.equals(srvExp, cliExp) && ConstantTime.equals(echoBig, big) && cli.alpnProtocol == "http/1.1" && cli.keyUpdates >= 2;
			Console.print(ok ? "CLI_OK" : "CLI_FAIL");
		} finally {
			cli.close();
		}
	} else if (sc == "s2_p384_v6") {
		// Connect over IPv6 [::1] via connectHost (must NOT mutate shared TLSConfig.serverName!)
		TLSConfig cCfg = TLSConfig.withPinnedRootPEM("", rootPem);
		cCfg.cipherSuites = [TLSCipherSuite.Aes256GcmSha384];
		cCfg.supportedGroups = [TLSNamedGroup.X25519, TLSNamedGroup.Secp384r1];
		TLSStream cli = TLSStream.connectHost("::1", port, cCfg);
		try {
			cli.writeText("hello-p384-v6");
			MemoryRange<u8> reply = cli.readAll();
			bool ok = cCfg.serverName.isEmpty && cli.namedGroup == TLSNamedGroup.Secp384r1 && cli.usedHelloRetryRequest && string.fromBytes(reply) == "p384v6:hello-p384-v6";
			Console.print(ok ? "CLI_OK" : "CLI_FAIL");
		} finally {
			cli.close();
		}
	} else if (sc == "s3_chacha_hrr") {
		TLSConfig cCfg = TLSConfig.withPinnedRootPEM("127.0.0.1", rootPem);
		cCfg.cipherSuites = [TLSCipherSuite.ChaCha20Poly1305Sha256];
		cCfg.supportedGroups = [TLSNamedGroup.X25519, TLSNamedGroup.Secp256r1];
		TLSStream cli = TLSStream.connect(SocketAddr.v4(IPv4Addr.localhost(), port), cCfg);
		try {
			cli.writeText("chacha-rsa-ok");
			MemoryRange<u8> reply = cli.readAll();
			bool ok = cli.cipherSuite == TLSCipherSuite.ChaCha20Poly1305Sha256 && cli.usedHelloRetryRequest && string.fromBytes(reply) == "rsa:chacha-rsa-ok";
			Console.print(ok ? "CLI_OK" : "CLI_FAIL");
		} finally {
			cli.close();
		}
	} else if (sc == "alpn_fail") {
		TLSConfig cCfg = TLSConfig.withPinnedRootPEM("localhost", rootPem);
		cCfg.alpnProtocols = ["http/1.1"];
		bool gotAlert = false;
		try {
			TLSStream cli = TLSStream.connect(SocketAddr.v4(IPv4Addr.localhost(), port), cCfg);
			cli.close();
		} catch (TLSAlertError e) {
			gotAlert = e.wireAlertCode == u8(TLSAlertDescription.NoApplicationProtocol);
		}
		Console.print(gotAlert ? "CLI_OK" : "CLI_FAIL");
	}
}
""",
        )

        scenarios = [
            ("s1_mtls", p["leaf_ec_chain"], p["leaf_ec_key"], p["root_ec"], [str(p["root_ec"])], [str(p["cli_ec"]), str(p["cli_ec_key"])]),
            ("s2_p384_v6", p["leaf_p384"], p["leaf_p384_key"], p["root_p384"], [], []),
            ("s3_chacha_hrr", p["leaf_rsa"], p["leaf_rsa_key"], p["root_rsa"], [], []),
            ("alpn_fail", p["leaf_ec_chain"], p["leaf_ec_key"], p["root_ec"], [], []),
            ("timeout", p["leaf_ec_chain"], p["leaf_ec_key"], p["root_ec"], [], []),
        ]
        for sc, cert_p, key_p, root_p, extra_srv, extra_cli in scenarios:
            with self.subTest(loopback=sc):
                port_file = Path(self._tmp.name) / f"lb_{sc}.port"
                if port_file.exists():
                    port_file.unlink()
                srv_proc = subprocess.Popen(
                    [exe, "server", sc, str(cert_p), str(key_p), str(port_file), *extra_srv],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )
                try:
                    port_str = self._wait_port(srv_proc, port_file, f"server({sc})")
                    cli_proc = subprocess.run(
                        [exe, "client", sc, port_str, str(root_p), *extra_cli],
                        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=25,
                    )
                    srv_out, srv_err = srv_proc.communicate(timeout=15)
                    self.assertEqual(cli_proc.returncode, 0, f"client({sc}) err={cli_proc.stderr!r} srv_err={srv_err!r}")
                    self.assertEqual(srv_proc.returncode, 0, f"server({sc}) err={srv_err!r}")
                    self.assertEqual(cli_proc.stdout.strip(), "CLI_OK", cli_proc.stdout)
                    self.assertEqual(srv_out.strip(), "SRV_OK", srv_out)
                finally:
                    if srv_proc.poll() is None:
                        srv_proc.terminate()
                    srv_proc.communicate(timeout=5)

    def test_closes_obligations_and_cross_target_check_only(self):
        for code in [
            "import Library.Net.{TLSKeySchedule, TLSWireTable};\nvoid main() { TLSKeySchedule ks = TLSKeySchedule(TLSCipherSuite.Aes128GcmSha256); Console.print(ks.cipherSuite == TLSCipherSuite.Aes128GcmSha256); }\n",
            "import Library.Net.{TLSKeySchedule, TLSWireTable};\nvoid main() { TLSRecordCipher c = TLSRecordCipher(TLSCipherSuite.Aes128GcmSha256, MemoryRange.allocate<u8>(32)); Console.print(c.isClosed); }\n",
            "import Library.Net.{IPAddr, SocketAddr, TLS, TLSConfig};\nvoid main() { TLSStream s = TLSStream.connect(SocketAddr.v4(IPv4Addr.localhost(), 443), TLSConfig(\"localhost\")); Console.print(s.isClosed); }\n",
        ]:
            diags = self._build_diagnostics(["Library.Core", "Library.Crypto", "Library.System", "Library.Net"], code)
            self.assertTrue(any("E0141" in d for d in diags), diags)

        with tempfile.TemporaryDirectory() as raw:
            td = Path(raw)
            crypto_copy, net_copy = td / "CryptoCopy", td / "NetCopy"
            shutil.copytree(ROOT / "stdlib" / "Crypto", crypto_copy, ignore=shutil.ignore_patterns("build"))
            shutil.copytree(ROOT / "stdlib" / "Net", net_copy, ignore=shutil.ignore_patterns("build"))
            apple = ("macos", "ios", "ipados") if sys.platform == "darwin" and os.environ.get("SDKROOT") else ()
            for tgt in (*apple, "web"):
                for label, pkg_dir in (("Crypto", crypto_copy), ("Net", net_copy)):
                    res = build(pkg_dir, td / f"s_{label}_{tgt}", target=tgt, jobs=4, check_only=True)
                    self.assertEqual(res.diagnostics, [], f"{label} target={tgt}: {res.diagnostics}")
            win_sdk = native_sysroot("windows", td / "win_sdk")
            if win_sdk is None:
                self.skipTest("no MinGW-w64 headers in the Nix store")
            with mock.patch.dict(os.environ, {"SDKROOT": str(win_sdk)}):
                for label, pkg_dir in (("Crypto", crypto_copy), ("Net", net_copy)):
                    res = build(pkg_dir, td / f"s_{label}_windows", target="windows", jobs=4, check_only=True)
                    self.assertEqual(res.diagnostics, [], f"{label} target=windows: {res.diagnostics}")
            for pkg_name in ("Crypto", "Net"):
                self.assertFalse((ROOT / "stdlib" / pkg_name / "build").exists(), f"stdlib/{pkg_name}/build left behind")


if __name__ == "__main__":
    unittest.main()
