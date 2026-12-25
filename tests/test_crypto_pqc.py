"""FIPS 202 SHA-3/SHAKE, FIPS 203 ML-KEM-768, and TLS 1.3 hybrid X25519MLKEM768 interop tests.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest -v tests/test_crypto_pqc.py
"""

from __future__ import annotations

import hashlib
import hmac as py_hmac
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))
sys.path.insert(0, str(ROOT / "tests"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402
from test_stdlib_tls import _find_openssl3, _generate_tls_pki  # noqa: E402

MLKEM768_SPKI_PREFIX = bytes.fromhex("308204b2300b0609608648016503040402038204a100")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class TestPostQuantumCrypto(unittest.TestCase):
    _tmp: tempfile.TemporaryDirectory[str]
    _store: Path
    _openssl: str | None
    _pki: dict[str, Path] | None
    _counter: int = 0

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory(prefix="btrc-pqc-")
        cls._store = Path(cls._tmp.name) / "store"
        cls._counter = 0
        cls._openssl = _find_openssl3()
        cls._pki = _generate_tls_pki(cls._openssl, Path(cls._tmp.name) / "pki") if cls._openssl else None

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def _compile(self, deps: list[str], code: str) -> str:
        type(self)._counter += 1
        pkg = Path(self._tmp.name) / f"Pqc_{type(self)._counter}"
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "btrc.toml").write_text(manifest(pkg.name, *deps))
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, self._store, jobs=4)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        assert res.executable is not None
        return res.executable

    def _wait_port(self, proc: subprocess.Popen[str], port_file: Path, label: str, timeout: float = 10.0) -> str:
        deadline = time.monotonic() + timeout
        while not port_file.exists() and time.monotonic() < deadline:
            if proc.poll() is not None:
                so, se = proc.communicate(timeout=5)
                self.fail(f"{label} exited early: out={so!r} err={se!r}")
            time.sleep(0.02)
        self.assertTrue(port_file.exists(), f"{label} did not publish port")
        return port_file.read_text().strip()

    def test_sha3_shake_and_mlkem768_fips_and_openssl_interop(self) -> None:
        exe = self._compile(
            ["Library.Core", "Library.Crypto", "Library.System"],
            r"""
import Library.Core.Bytes.Hex;
import Library.Core.Memory.Runtime;
import Library.Crypto.{ConstantTime, Digest, Errors, HKDF, HMAC, KeyPair, MLKEM, SHA3};
import Library.System.File;

void main() {
	string mode = Runtime.arg(1);
	if (mode == "sha3") {
		MemoryRange<u8> empty = MemoryRange.allocate<u8>(0);
		MemoryRange<u8> abc = "abc".toBytes();
		MemoryRange<u8> big = MemoryRange.allocate<u8>(1000);
		for (i64 i = 0; i < 1000; i += 1) {
			big[i] = u8((i * 37 + 11) & 0xFF);
		}
		Console.print("s256_empty=" + SHA3_256.hashHex(empty));
		Console.print("s256_abc=" + SHA3_256.hashHex(abc));
		Console.print("s256_big=" + SHA3_256.hashHex(big));
		Console.print("s512_empty=" + SHA3_512.hashHex(empty));
		Console.print("s512_abc=" + SHA3_512.hashHex(abc));
		Console.print("s512_big=" + SHA3_512.hashHex(big));
		Console.print("x128_abc=" + Hex.encode(SHAKE128.xof(abc, 200)));
		Console.print("x256_big=" + Hex.encode(SHAKE256.xof(big, 200)));
		// Streaming absorb + streaming multi-call squeeze + reset reuse.
		SHAKE256 sx = SHAKE256();
		sx.update(big.subrange(0, 17));
		sx.update(big.subrange(17, 136));
		sx.update(big.subrange(153, 847));
		MemoryRange<u8> p1 = sx.squeeze(37);
		MemoryRange<u8> p2 = sx.squeeze(163);
		MemoryRange<u8> joined = MemoryRange.allocate<u8>(200);
		joined.copyRange(0, p1, 0, 37);
		joined.copyRange(37, p2, 0, 163);
		Console.print("x256_stream=" + Hex.encode(joined));
		sx.reset();
		sx.update(abc);
		Console.print("x256_reset=" + Hex.encode(sx.squeeze(32)));
		Console.print("hmac_s3=" + Hex.encode(HMAC.compute(HashAlgorithm.SHA3_256, "key".toBytes(), abc)));
		Console.print("hkdf_s3=" + Hex.encode(HKDF.deriveKey(HashAlgorithm.SHA3_512, big.subrange(0, 32), abc, "info".toBytes(), 42)));
		return;
	}
	if (mode == "mlkem_kat") {
		MemoryRange<u8> d = MemoryRange.allocate<u8>(32);
		MemoryRange<u8> z = MemoryRange.allocate<u8>(32);
		MemoryRange<u8> m = MemoryRange.allocate<u8>(32);
		for (i64 i = 0; i < 32; i += 1) {
			d[i] = u8(i);
			z[i] = u8(i + 32);
			m[i] = u8(i + 64);
		}
		KeyPair kp = MLKEM768.keyGenFromSeeds(d, z);
		MemoryRange<u8> dk = kp.secretKey;
		var (ct, ss) = MLKEM768.encapsulateWithRandomness(kp.publicKey, m);
		MemoryRange<u8> ss2 = MLKEM768.decapsulate(dk, ct);
		Console.print("ek_h=" + SHA3_256.hashHex(kp.publicKey));
		Console.print("dk_h=" + SHA3_256.hashHex(dk));
		Console.print("ct_h=" + SHA3_256.hashHex(ct));
		Console.print("ss=" + Hex.encode(ss));
		Console.print("match=" + (ConstantTime.equals(ss, ss2) ? "1" : "0"));
		// Implicit rejection on tampered ciphertext must match J(z || ct_bad).
		MemoryRange<u8> ctBad = ct.clone();
		ctBad[0] ^= 0x01;
		MemoryRange<u8> ssRej = MLKEM768.decapsulate(dk, ctBad);
		SHAKE256 j = SHAKE256();
		j.update(z);
		j.update(ctBad);
		MemoryRange<u8> jExp = j.squeeze(32);
		Console.print("rej_ok=" + (ConstantTime.equals(ssRej, jExp) && !ConstantTime.equals(ssRej, ss) ? "1" : "0"));
		// All-zero seeds KAT.
		MemoryRange<u8> zeros = MemoryRange.allocate<u8>(32);
		KeyPair kp0 = MLKEM768.keyGenFromSeeds(zeros, zeros);
		var (ct0, ss0) = MLKEM768.encapsulateWithRandomness(kp0.publicKey, zeros);
		MemoryRange<u8> dk0 = kp0.secretKey;
		MemoryRange<u8> ss0Dec = MLKEM768.decapsulate(dk0, ct0);
		Console.print("z_ek_h=" + SHA3_256.hashHex(kp0.publicKey));
		Console.print("z_ct_h=" + SHA3_256.hashHex(ct0));
		Console.print("z_ss=" + Hex.encode(ss0));
		Console.print("z_match=" + (ConstantTime.equals(ss0, ss0Dec) ? "1" : "0"));
		// Non-canonical ek (coeff = 3329 = 0x0D01) must be rejected.
		MemoryRange<u8> badEk = kp.publicKey.clone();
		badEk[0] = 0x01;
		badEk[1] = (badEk[1] & 0xF0) | 0x0D;
		bool rejectedEk = !MLKEM768.isValidEncapsulationKey(badEk);
		try {
			MLKEM768.encapsulate(badEk);
			rejectedEk = false;
		} catch (InvalidKeyError ignored) {}
		Console.print("bad_ek_rej=" + (rejectedEk ? "1" : "0"));
		// Corrupted H(ek) inside dk must be rejected.
		MemoryRange<u8> badDk = dk.clone();
		badDk[2336] ^= 0x80;
		bool rejectedDk = false;
		try {
			MLKEM768.decapsulate(badDk, ct);
		} catch (InvalidKeyError ignored) {
			rejectedDk = true;
		}
		Console.print("bad_dk_rej=" + (rejectedDk ? "1" : "0"));
		// Randomized roundtrip.
		KeyPair randKp = MLKEM768.generateKeyPair();
		var (rCt, rSs1) = MLKEM768.encapsulate(randKp.publicKey);
		MemoryRange<u8> rDk = randKp.secretKey;
		MemoryRange<u8> rSs2 = MLKEM768.decapsulate(rDk, rCt);
		Console.print("rand_ok=" + (ConstantTime.equals(rSs1, rSs2) ? "1" : "0"));
		dk.wipe();
		dk0.wipe();
		badDk.wipe();
		rDk.wipe();
		kp.wipe();
		kp0.wipe();
		randKp.wipe();
		return;
	}
	if (mode == "encap_file") {
		MemoryRange<u8> ek = File.readBytes(Runtime.arg(2));
		var (ct, ss) = MLKEM768.encapsulate(ek);
		File.writeBytes(Runtime.arg(3), ct);
		File.writeBytes(Runtime.arg(4), ss);
		ss.wipe();
		return;
	}
	if (mode == "gen_file") {
		KeyPair kp = MLKEM768.generateKeyPair();
		MemoryRange<u8> dk = kp.secretKey;
		File.writeBytes(Runtime.arg(2), kp.publicKey);
		File.writeBytes(Runtime.arg(3), dk);
		dk.wipe();
		kp.wipe();
		return;
	}
	if (mode == "decap_file") {
		MemoryRange<u8> dk = File.readBytes(Runtime.arg(2));
		MemoryRange<u8> ct = File.readBytes(Runtime.arg(3));
		MemoryRange<u8> ss = MLKEM768.decapsulate(dk, ct);
		File.writeBytes(Runtime.arg(4), ss);
		dk.wipe();
		ss.wipe();
	}
}
""",
        )

        # 1. Verify SHA-3 / SHAKE / HMAC-SHA3 / HKDF-SHA3 against Python hashlib/hmac.
        out_sha3 = subprocess.run([exe, "sha3"], capture_output=True, text=True, check=True, timeout=30).stdout
        got = dict(line.split("=", 1) for line in out_sha3.strip().splitlines())
        big = bytes(((i * 37 + 11) & 0xFF) for i in range(1000))
        self.assertEqual(got["s256_empty"], hashlib.sha3_256(b"").hexdigest())
        self.assertEqual(got["s256_abc"], hashlib.sha3_256(b"abc").hexdigest())
        self.assertEqual(got["s256_big"], hashlib.sha3_256(big).hexdigest())
        self.assertEqual(got["s512_empty"], hashlib.sha3_512(b"").hexdigest())
        self.assertEqual(got["s512_abc"], hashlib.sha3_512(b"abc").hexdigest())
        self.assertEqual(got["s512_big"], hashlib.sha3_512(big).hexdigest())
        self.assertEqual(got["x128_abc"], hashlib.shake_128(b"abc").hexdigest(200))
        self.assertEqual(got["x256_big"], hashlib.shake_256(big).hexdigest(200))
        self.assertEqual(got["x256_stream"], hashlib.shake_256(big).hexdigest(200))
        self.assertEqual(got["x256_reset"], hashlib.shake_256(b"abc").hexdigest(32))
        self.assertEqual(got["hmac_s3"], py_hmac.new(b"key", b"abc", hashlib.sha3_256).hexdigest())
        prk = py_hmac.new(b"abc", big[:32], hashlib.sha3_512).digest()
        hkdf_exp = py_hmac.new(prk, b"info\x01", hashlib.sha3_512).digest()[:42].hex()
        self.assertEqual(got["hkdf_s3"], hkdf_exp)

        # 2. Verify ML-KEM-768 deterministic FIPS 203 KATs + negative checks.
        out_kat = subprocess.run([exe, "mlkem_kat"], capture_output=True, text=True, check=True, timeout=30).stdout
        kat = dict(line.split("=", 1) for line in out_kat.strip().splitlines())
        self.assertEqual(kat["ek_h"], "a24e16d8f8f9383a95b77050f4d9fd2f5733eec1d63ef3c23ebf9918173669a7")
        self.assertEqual(kat["dk_h"], "1149f17c3c4ac6ab1e3e2d9d8bd0171355ac0fa31bb8855c48ceade874c0864b")
        self.assertEqual(kat["ct_h"], "b4cfbd24cef67afd3764276c6980e0f88f8e9ca57f59b7f12fe1a9c1e72f4710")
        self.assertEqual(kat["ss"], "9cddd089ffe70e3996e76f7c8d06746df34d07e8657bc0fcf2bb0e1c3084aea1")
        self.assertEqual(kat["match"], "1")
        self.assertEqual(kat["rej_ok"], "1")
        self.assertEqual(kat["z_ek_h"], "07f81a8b0e266a3ee92d3a63cdae5cff921905544c9dd797a849e1d054180eca")
        self.assertEqual(kat["z_ct_h"], "458a9896b26a4cba613b45288e09d89f688d69f181d4f11e3c486057fb3066ac")
        self.assertEqual(kat["z_ss"], "b4d29cd55bab43e16554b74b9098cdfce583996c968bcd2cfd1ad9455e351fbf")
        self.assertEqual(kat["z_match"], "1")
        self.assertEqual(kat["bad_ek_rej"], "1")
        self.assertEqual(kat["bad_dk_rej"], "1")
        self.assertEqual(kat["rand_ok"], "1")

        # 3. Bidirectional live OpenSSL 3.6.5 ML-KEM-768 interop.
        if self._openssl is None:
            return
        d = Path(self._tmp.name) / "ossl_kem"
        d.mkdir(exist_ok=True)
        # Direction A: OpenSSL generates ML-KEM-768 key -> btrc encapsulates -> OpenSSL decapsulates.
        ossl_priv = d / "ossl.priv.pem"
        ossl_pub_der = d / "ossl.pub.der"
        subprocess.run([self._openssl, "genpkey", "-algorithm", "ML-KEM-768", "-out", str(ossl_priv)], check=True, capture_output=True)
        subprocess.run([self._openssl, "pkey", "-in", str(ossl_priv), "-pubout", "-outform", "DER", "-out", str(ossl_pub_der)], check=True, capture_output=True)
        ek_raw = ossl_pub_der.read_bytes()[-1184:]
        ek_path, ct_path, ss_btrc_path, ss_ossl_path = d / "ek.bin", d / "ct.bin", d / "ss_btrc.bin", d / "ss_ossl.bin"
        ek_path.write_bytes(ek_raw)
        subprocess.run([exe, "encap_file", str(ek_path), str(ct_path), str(ss_btrc_path)], check=True, capture_output=True)
        subprocess.run([self._openssl, "pkeyutl", "-decap", "-inkey", str(ossl_priv), "-in", str(ct_path), "-secret", str(ss_ossl_path)], check=True, capture_output=True)
        self.assertEqual(ss_btrc_path.read_bytes(), ss_ossl_path.read_bytes())

        # Direction B: btrc generates ML-KEM-768 key -> OpenSSL encapsulates -> btrc decapsulates.
        ek2, dk2, spki2, ct2, ss2_ossl, ss2_btrc = d / "ek2.bin", d / "dk2.bin", d / "spki2.der", d / "ct2.bin", d / "ss2_ossl.bin", d / "ss2_btrc.bin"
        subprocess.run([exe, "gen_file", str(ek2), str(dk2)], check=True, capture_output=True)
        spki2.write_bytes(MLKEM768_SPKI_PREFIX + ek2.read_bytes())
        subprocess.run([self._openssl, "pkeyutl", "-encap", "-pubin", "-keyform", "DER", "-inkey", str(spki2), "-out", str(ct2), "-secret", str(ss2_ossl)], check=True, capture_output=True)
        subprocess.run([exe, "decap_file", str(dk2), str(ct2), str(ss2_btrc)], check=True, capture_output=True)
        self.assertEqual(ss2_btrc.read_bytes(), ss2_ossl.read_bytes())

    def test_tls13_hybrid_x25519mlkem768_openssl_and_hrr(self) -> None:
        if self._openssl is None or self._pki is None:
            self.skipTest("OpenSSL 3 binary not found")
        p = self._pki
        exe = self._compile(
            ["Library.Core", "Library.Crypto", "Library.System", "Library.Net"],
            r"""
import Library.Core.Memory.Runtime;
import Library.Net.{IPAddr, SocketAddr, TLS, TLSConfig, TLSServer, TLSWireTable};
import Library.System.File;

u16 parsePort(string s) {
	i64 n = 0;
	for (i64 i = 0; i < s.length; i += 1) {
		n = n * 10 + i64(s.byteAt(i) - '0');
	}
	return u16(n);
}

void main() {
	string mode = Runtime.arg(1);
	if (mode == "client_ossl") {
		u16 port = parsePort(Runtime.arg(2));
		TLSConfig cfg = TLSConfig.withPinnedRootPEM("localhost", File.readText(Runtime.arg(3)));
		cfg.supportedGroups = [TLSNamedGroup.X25519MLKEM768];
		TLSStream cli = TLSStream.connect(SocketAddr.v4(IPv4Addr.localhost(), port), cfg);
		try {
			cli.writeText("GET / HTTP/1.0\r\nHost: localhost\r\n\r\n");
			string text = string.fromBytes(cli.readAll());
			bool ok = text.contains("TLSv1.3") || text.contains("HTTP/1.0 200 ok");
			Console.print(f"OSSL_SRV:{tlsNamedGroupName(cli.namedGroup)}:{cli.usedHelloRetryRequest}:{ok}");
		} finally {
			cli.close();
		}
		return;
	}
	if (mode == "server_default" || mode == "server_pq_only") {
		TLSServerConfig cfg = TLSServerConfig.fromPEM(File.readText(Runtime.arg(2)), File.readText(Runtime.arg(3)));
		if (mode == "server_pq_only") {
			cfg.supportedGroups = [TLSNamedGroup.X25519MLKEM768];
		}
		TLSServer srv = TLSServer.bind(SocketAddr.v4(IPv4Addr.localhost(), 0), cfg);
		try {
			File.atomicWriteText(Runtime.arg(4), f"{srv.localAddr().port}");
			TLSStream s = srv.acceptAndHandshake();
			try {
				MemoryRange<u8> got = s.readExact(7);
				s.writeText("pq:" + string.fromBytes(got));
				Console.print(f"SRV:{tlsNamedGroupName(s.namedGroup)}:{s.usedHelloRetryRequest}:{string.fromBytes(got)}");
			} finally {
				s.close();
			}
		} finally {
			srv.close();
		}
		return;
	}
	if (mode == "client_default") {
		u16 port = parsePort(Runtime.arg(2));
		TLSConfig cfg = TLSConfig.withPinnedRootPEM("localhost", File.readText(Runtime.arg(3)));
		TLSStream cli = TLSStream.connect(SocketAddr.v4(IPv4Addr.localhost(), port), cfg);
		try {
			cli.writeText("hrr-pqc");
			string reply = string.fromBytes(cli.readAll());
			Console.print(f"CLI:{tlsNamedGroupName(cli.namedGroup)}:{cli.usedHelloRetryRequest}:{reply}");
		} finally {
			cli.close();
		}
	}
}
""",
        )

        # 1. btrc client (X25519MLKEM768) <-> OpenSSL 3.6.5 s_server (-tls1_3 -groups X25519MLKEM768).
        port = _free_port()
        ossl_srv = subprocess.Popen(
            [self._openssl, "s_server", "-accept", f"127.0.0.1:{port}", "-cert", str(p["leaf_p384"]),
             "-key", str(p["leaf_p384_key"]), "-tls1_3", "-groups", "X25519MLKEM768", "-www"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                if ossl_srv.poll() is not None:
                    so, se = ossl_srv.communicate(timeout=5)
                    self.fail(f"openssl s_server exited early: {so}\n{se}")
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                        break
                except OSError:
                    time.sleep(0.05)
            cli = subprocess.run([exe, "client_ossl", str(port), str(p["root_p384"])], capture_output=True, text=True, timeout=20)
            self.assertEqual(cli.returncode, 0, cli.stdout + cli.stderr)
            self.assertEqual(cli.stdout.strip(), "OSSL_SRV:X25519MLKEM768:false:true")
        finally:
            ossl_srv.terminate()
            ossl_srv.communicate(timeout=5)

        # 2. OpenSSL 3.6.5 s_client (-tls1_3 -groups X25519MLKEM768) <-> btrc server (default TLSServerConfig, 1-RTT!).
        port_file = Path(self._tmp.name) / "pq_srv1.port"
        btrc_srv = subprocess.Popen(
            [exe, "server_default", str(p["leaf_ec_chain"]), str(p["leaf_ec_key"]), str(port_file)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            srv_port = self._wait_port(btrc_srv, port_file, "btrc_srv_default")
            ossl_cli = subprocess.run(
                [self._openssl, "s_client", "-connect", f"127.0.0.1:{srv_port}", "-servername", "localhost",
                 "-CAfile", str(p["root_ec"]), "-verify_return_error", "-tls1_3", "-groups", "X25519MLKEM768", "-quiet"],
                input="helloPQ", capture_output=True, text=True, timeout=20,
            )
            srv_out, srv_err = btrc_srv.communicate(timeout=15)
            self.assertEqual(ossl_cli.returncode, 0, ossl_cli.stdout + ossl_cli.stderr + srv_err)
            self.assertEqual(btrc_srv.returncode, 0, srv_out + srv_err)
            self.assertIn("pq:helloPQ", ossl_cli.stdout)
            self.assertEqual(srv_out.strip(), "SRV:X25519MLKEM768:false:helloPQ")
        finally:
            if btrc_srv.poll() is None:
                btrc_srv.terminate()
                btrc_srv.communicate(timeout=5)

        # 3. btrc client (default TLSConfig: X25519 first) <-> btrc server (X25519MLKEM768 only) -> HRR upgrade!
        port_file2 = Path(self._tmp.name) / "pq_srv2.port"
        btrc_srv2 = subprocess.Popen(
            [exe, "server_pq_only", str(p["leaf_ec_chain"]), str(p["leaf_ec_key"]), str(port_file2)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            srv_port2 = self._wait_port(btrc_srv2, port_file2, "btrc_srv_pq_only")
            btrc_cli2 = subprocess.run(
                [exe, "client_default", srv_port2, str(p["root_ec"])],
                capture_output=True, text=True, timeout=20,
            )
            srv2_out, srv2_err = btrc_srv2.communicate(timeout=15)
            self.assertEqual(btrc_cli2.returncode, 0, btrc_cli2.stdout + btrc_cli2.stderr + srv2_err)
            self.assertEqual(btrc_srv2.returncode, 0, srv2_out + srv2_err)
            self.assertEqual(btrc_cli2.stdout.strip(), "CLI:X25519MLKEM768:true:pq:hrr-pqc")
            self.assertEqual(srv2_out.strip(), "SRV:X25519MLKEM768:true:hrr-pqc")
        finally:
            if btrc_srv2.poll() is None:
                btrc_srv2.terminate()
                btrc_srv2.communicate(timeout=5)


if __name__ == "__main__":
    unittest.main()
