"""ML-KEM-768 and TLS 1.3 with X25519MLKEM768, with OpenSSL as the other side.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest -v tests/test_crypto_pqc.py
"""

from __future__ import annotations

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
from first_line import first_line  # noqa: E402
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
    _built: str | None = None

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

    def test_mlkem768_with_openssl(self) -> None:
        exe = self._compile(
            ["Library.Core", "Library.Crypto", "Library.System"],
            r"""
import Library.Core.Memory.Runtime;
import Library.Crypto.{KeyPair, MLKEM};
import Library.System.File;

void main() {
	string mode = Runtime.arg(1);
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

    def _peers(self) -> str:
        """A client and servers that offer X25519MLKEM768."""
        if type(self)._built is None:
            type(self)._built = self._compile(
                ["Library.Core", "Library.Crypto", "Library.System", "Library.Net"],
                r"""
import Library.Core.Memory.Runtime;
import Library.Net.{IPAddr, SocketAddr, TLS, TLSConfig, TLSServer, TLSWireTable};
import Library.System.{File, Terminal};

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
		TLSServerConfig cfg = TLSServerConfig.fromPEMFiles(Runtime.arg(2), Runtime.arg(3));
		if (mode == "server_pq_only") {
			cfg.supportedGroups = [TLSNamedGroup.X25519MLKEM768];
		}
		TLSServer srv = TLSServer.bind(SocketAddr.v4(IPv4Addr.localhost(), 0), cfg);
		try {
			Stdio.writeStdout(f"{srv.localAddr().port}\n");
			TLSStream? s = srv.acceptAndHandshake();
			if (s == null) {
				throw StateError("no client");
			}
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
        return type(self)._built

    def _need_openssl(self) -> None:
        if self._openssl is None or self._pki is None:
            self.skipTest("OpenSSL 3 binary not found")

    def test_tls13_hybrid_x25519mlkem768_openssl_server(self) -> None:
        self._need_openssl()
        exe, p = self._peers(), self._pki
        # btrc client (X25519MLKEM768) <-> OpenSSL 3.6.5 s_server (-tls1_3 -groups X25519MLKEM768).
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

    def test_tls13_hybrid_x25519mlkem768_openssl_client(self) -> None:
        self._need_openssl()
        exe, p = self._peers(), self._pki
        # OpenSSL 3.6.5 s_client (-tls1_3 -groups X25519MLKEM768) <-> btrc server (default TLSServerConfig, 1-RTT!).
        btrc_srv = subprocess.Popen(
            [exe, "server_default", str(p["leaf_ec_chain"]), str(p["leaf_ec_key"])],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            srv_port = first_line(btrc_srv)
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

    def test_tls13_hybrid_x25519mlkem768_after_a_second_hello(self) -> None:
        self._need_openssl()
        exe, p = self._peers(), self._pki
        # btrc client (default TLSConfig: X25519 first) <-> btrc server (X25519MLKEM768 only) -> HRR upgrade!
        btrc_srv2 = subprocess.Popen(
            [exe, "server_pq_only", str(p["leaf_ec_chain"]), str(p["leaf_ec_key"])],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            srv_port2 = first_line(btrc_srv2)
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
