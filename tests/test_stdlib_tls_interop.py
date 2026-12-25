"""Live OpenSSL 3.6.5 bidirectional TLS 1.3 interop, P-384/mTLS, HTTPS redirects/gzip, and s_server tests.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python python3 -B -m unittest tests/test_stdlib_tls_interop.py
"""

from __future__ import annotations

import gzip
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))
sys.path.insert(0, str(ROOT / "tests"))

from btrc.build import build  # noqa: E402
from test_stdlib_tls import _find_openssl3, _generate_tls_pki  # noqa: E402
from manifests import manifest  # noqa: E402


class TestStdlibTls13Interop(unittest.TestCase):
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
        pkg = Path(self._tmp.name) / f"TlsInterop_{type(self)._counter}"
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
        self.assertTrue(port_file.exists(), f"{label} did not publish port within {timeout:.0f}s")
        return port_file.read_text().strip()

    def test_live_openssl3_interop_p384_mtls_https_redirects_gzip_and_s_server(self):
        assert self._openssl_bin is not None
        p = self._pki
        btrc_cli_exe = self._compile(
            ["Library.Core", "Library.Crypto", "Library.System", "Library.Net"],
            r"""
import Library.Core.Memory.Runtime;
import Library.Crypto.{X509Certificate, X509Identity};
import Library.Net.{HTTP, HTTPClient, HTTPFraming, IPAddr, SocketAddr, TLS, TLSConfig, TLSWireTable};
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
	u16 port = parsePort(Runtime.arg(2));
	string rootPem = File.readText(Runtime.arg(3));
	if (mode == "https_redirect") {
		X509Certificate rc = X509Certificate.parsePEM(rootPem);
		HTTPClientConfig hCfg = HTTPClientConfig.withPinnedRootsDER([rc.rawDER]);
		hCfg.identity = X509Identity.fromPEM(File.readText(Runtime.arg(4)), File.readText(Runtime.arg(5)));
		HTTPClient client = HTTPClient(hCfg);
		HTTPHeaders hdrs = HTTPHeaders();
		hdrs.set("Authorization", "Bearer top-secret");
		hdrs.set("Cookie", "sid=secret123");
		HTTPResponse resp = client.get(f"https://localhost:{port}/start", hdrs);
		Console.print(f"HTTPS:{resp.statusCode}:{resp.bodyText()}");
		return;
	}
	if (mode == "https_303_head") {
		X509Certificate rc = X509Certificate.parsePEM(rootPem);
		HTTPClient client = HTTPClient(HTTPClientConfig.withPinnedRootsDER([rc.rawDER]));
		HTTPResponse resp = client.head(f"https://localhost:{port}/head303");
		string xm = resp.headers.get("X-Method") || "";
		Console.print(f"HEAD303:{resp.statusCode}:{resp.body.length}:{xm}");
		return;
	}
	if (mode == "s_server") {
		TLSConfig cfg = TLSConfig.withPinnedRootPEM("localhost", rootPem);
		cfg.alpnProtocols = ["http/1.1"];
		TLSStream cli = TLSStream.connect(SocketAddr.v4(IPv4Addr.localhost(), port), cfg);
		try {
			cli.writeText("GET / HTTP/1.0\r\nHost: localhost\r\n\r\n");
			string text = string.fromBytes(cli.readAll());
			bool ok = text.contains("TLSv1.3") || text.contains("s_server") || text.contains("HTTP/1.0 200 ok");
			Console.print(f"S_SERVER:{tlsCipherSuiteName(cli.cipherSuite)}:{tlsNamedGroupName(cli.namedGroup)}:{ok}");
		} finally {
			cli.close();
		}
		return;
	}
	string suiteName = Runtime.arg(4);
	string groupName = Runtime.arg(5);
	TLSConfig cfg = TLSConfig.withPinnedRootPEM("localhost", rootPem);
	if (suiteName == "TLS_AES_128_GCM_SHA256") {
		cfg.cipherSuites = [TLSCipherSuite.Aes128GcmSha256];
	} else if (suiteName == "TLS_AES_256_GCM_SHA384") {
		cfg.cipherSuites = [TLSCipherSuite.Aes256GcmSha384];
	} else {
		cfg.cipherSuites = [TLSCipherSuite.ChaCha20Poly1305Sha256];
	}
	if (groupName == "secp384r1") {
		cfg.supportedGroups = [TLSNamedGroup.Secp384r1];
	} else if (groupName == "secp256r1") {
		cfg.supportedGroups = [TLSNamedGroup.Secp256r1];
	} else {
		cfg.supportedGroups = [TLSNamedGroup.X25519];
	}
	cfg.alpnProtocols = ["btrc-tls13", "http/1.1"];
	TLSStream cli = TLSStream.connect(SocketAddr.v4(IPv4Addr.localhost(), port), cfg);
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

        # Part A: OpenSSL 3.6.5 server across ALL 3 cipher suites, x25519 + secp256r1 + secp384r1, ECDSA P-256 + ECDSA P-384 + Ed25519 + RSA-2048!
        matrix = [
            ("TLS_AES_128_GCM_SHA256", "x25519", p["root_ec"], p["leaf_ec_chain"], p["leaf_ec_key"]),
            ("TLS_AES_256_GCM_SHA384", "secp384r1", p["root_p384"], p["leaf_p384"], p["leaf_p384_key"]),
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
                        with raw_conn, ctx.wrap_socket(raw_conn, server_side=True) as tls_conn:
                            assert tls_conn.recv(64) == b"ping-openssl3"
                            tls_conn.sendall(b"pong-openssl3")
                            assert tls_conn.recv(64) == b"post-ku-ok!"
                            tls_conn.sendall(b"ku-echo-ok!")
                            tls_conn.unwrap()
                    except BaseException as exc:  # noqa: BLE001
                        srv_err.append(exc)
                    finally:
                        srv_sock.close()

                t = threading.Thread(target=serve_one, daemon=True)
                t.start()
                proc = subprocess.run([btrc_cli_exe, "suite", str(port), str(root_pem), suite_name, group_name], capture_output=True, text=True, timeout=30)
                t.join(timeout=10)
                if proc.returncode != 0 or srv_err:
                    self.fail(f"OpenSSL3 interop failed ({suite_name}/{group_name}): rc={proc.returncode} err={proc.stderr!r} srv_err={srv_err!r}")
                self.assertEqual(proc.stdout.strip(), f"OK:{suite_name}:{group_name}:btrc-tls13:pong-openssl3:ku-echo-ok!:true")

        # Part B: Live OpenSSL 3.6.5 HTTPS cross-origin redirect (strips Authorization, Cookie, AND mTLS client cert!) + chunked + gzip + 303 preserves HEAD!
        ctx_h1 = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx_h1.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx_h1.maximum_version = ssl.TLSVersion.TLSv1_3
        ctx_h1.load_cert_chain(certfile=str(p["leaf_ec_chain"]), keyfile=str(p["leaf_ec_key"]))
        ctx_h1.load_verify_locations(cafile=str(p["root_ec"]))
        ctx_h1.verify_mode = ssl.CERT_OPTIONAL
        ctx_h1.set_alpn_protocols(["http/1.1"])
        s1, s2 = socket.socket(), socket.socket()
        for sk in (s1, s2):
            sk.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sk.settimeout(15)
            sk.bind(("127.0.0.1", 0))
            sk.listen(2)
        p1, p2 = s1.getsockname()[1], s2.getsockname()[1]

        def serve_hop1():
            try:
                for _ in range(2):
                    rc, _ = s1.accept()
                    rc.settimeout(15)
                    with rc, ctx_h1.wrap_socket(rc, server_side=True) as tc:
                        req = tc.recv(4096)
                        if req.startswith(b"HEAD "):
                            tc.sendall(f"HTTP/1.1 303 See Other\r\nLocation: https://localhost:{p2}/head-final\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
                        else:
                            assert b"Authorization: Bearer top-secret" in req
                            assert tc.getpeercert() is not None, "hop1 expected mTLS client cert"
                            tc.sendall(f"HTTP/1.1 302 Found\r\nLocation: https://localhost:{p2}/final\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
                        tc.unwrap()
            finally:
                s1.close()

        def serve_hop2():
            try:
                for _ in range(2):
                    rc, _ = s2.accept()
                    rc.settimeout(15)
                    with rc, ctx_h1.wrap_socket(rc, server_side=True) as tc:
                        req = tc.recv(4096)
                        if req.startswith(b"HEAD "):
                            tc.sendall(b"HTTP/1.1 200 OK\r\nX-Method: HEAD\r\nContent-Length: 999\r\nConnection: close\r\n\r\n")
                        else:
                            stripped = b"Authorization:" not in req and b"Cookie:" not in req and tc.getpeercert() is None
                            gz_body = gzip.compress(b"redirect-stripped-gzip-ok" if stripped else b"LEAKED")
                            tc.sendall(
                                b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
                                + f"{len(gz_body):x}\r\n".encode() + gz_body + b"\r\n0\r\n\r\n"
                            )
                        tc.unwrap()
            finally:
                s2.close()

        t1, t2 = threading.Thread(target=serve_hop1, daemon=True), threading.Thread(target=serve_hop2, daemon=True)
        t1.start()
        t2.start()
        hp = subprocess.run([btrc_cli_exe, "https_redirect", str(p1), str(p["root_ec"]), str(p["cli_ec"]), str(p["cli_ec_key"])], capture_output=True, text=True, timeout=30, check=True)
        hp_head = subprocess.run([btrc_cli_exe, "https_303_head", str(p1), str(p["root_ec"])], capture_output=True, text=True, timeout=30, check=True)
        t1.join(timeout=10)
        t2.join(timeout=10)
        self.assertEqual(hp.stdout.strip(), "HTTPS:200:redirect-stripped-gzip-ok")
        self.assertEqual(hp_head.stdout.strip(), "HEAD303:200:0:HEAD")

        # Part C: Real live `openssl s_server -tls1_3 -www` CLI subprocess oracle!
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        s_port = probe.getsockname()[1]
        probe.close()
        s_srv = subprocess.Popen(
            [self._openssl_bin, "s_server", "-accept", f"127.0.0.1:{s_port}", "-cert", str(p["leaf_ec"]), "-cert_chain", str(p["int_ec"]), "-key", str(p["leaf_ec_key"]), "-tls1_3", "-www", "-naccept", "1"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            time.sleep(0.3)
            sp = subprocess.run([btrc_cli_exe, "s_server", str(s_port), str(p["root_ec"])], capture_output=True, text=True, timeout=15)
            self.assertEqual(sp.returncode, 0, sp.stderr)
            self.assertTrue(sp.stdout.strip().startswith("S_SERVER:TLS_") and sp.stdout.strip().endswith(":true"), sp.stdout)
        finally:
            if s_srv.poll() is None:
                s_srv.terminate()
            s_srv.communicate(timeout=5)

        # Part D: Real OpenSSL 3.6.5 client -> pure-btrc `TLSServer` (P-384 cert + P-384 key exchange + mTLS)!
        port_file = Path(self._tmp.name) / "ossl_cli_srv.port"
        if port_file.exists():
            port_file.unlink()
        btrc_srv_exe = self._compile(
            ["Library.Core", "Library.Crypto", "Library.System", "Library.Net"],
            """
import Library.Core.Memory.Runtime;
import Library.Crypto.X509Certificate;
import Library.Net.{IPAddr, SocketAddr, TLS, TLSConfig, TLSServer, TLSWireTable, TrustStore};
import Library.System.File;

void main() {
	TLSServerConfig cfg = TLSServerConfig.fromPEM(File.readText(Runtime.arg(1)), File.readText(Runtime.arg(2)));
	cfg.supportedGroups = [TLSNamedGroup.Secp384r1];
	cfg.alpnProtocols = ["btrc-tls13"];
	cfg.clientTrustStore = TrustStore.fromPEM(File.readText(Runtime.arg(3)));
	cfg.requireClientCert = true;
	TLSServer srv = TLSServer.bind(SocketAddr.v4(IPv4Addr.localhost(), 0), cfg);
	try {
		File.atomicWriteText(Runtime.arg(4), f"{srv.localAddr().port}");
		TLSStream s = srv.acceptAndHandshake();
		try {
			MemoryRange<u8> got = s.readExact(19);
			s.writeText("btrc-p384-mtls:" + string.fromBytes(got));
			X509Certificate? cc = s.peerCertificate;
			string cn = cc != null ? cc.subjectCommonName : "none";
			Console.print(f"SRV_OK:{tlsCipherSuiteName(s.cipherSuite)}:{tlsNamedGroupName(s.namedGroup)}:{s.alpnProtocol}:{cn}");
		} finally {
			s.close();
		}
	} finally {
		srv.close();
	}
}
""",
        )
        serving = [btrc_srv_exe, str(p["leaf_p384"]), str(p["leaf_p384_key"]), str(p["root_ec"]), str(port_file)]
        srv_proc = subprocess.Popen(serving, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            btrc_port = int(self._wait_port(srv_proc, port_file, "btrc P384 mTLS server"))
            cli_ctx = ssl.create_default_context(cafile=str(p["root_p384"]))
            cli_ctx.minimum_version = ssl.TLSVersion.TLSv1_3
            cli_ctx.maximum_version = ssl.TLSVersion.TLSv1_3
            cli_ctx.load_cert_chain(certfile=str(p["cli_ec"]), keyfile=str(p["cli_ec_key"]))
            cli_ctx.set_alpn_protocols(["btrc-tls13"])
            with socket.create_connection(("127.0.0.1", btrc_port), timeout=10) as raw_cli:
                raw_cli.settimeout(10)
                with cli_ctx.wrap_socket(raw_cli, server_hostname="localhost") as tls_cli:
                    self.assertEqual(tls_cli.version(), "TLSv1.3")
                    self.assertEqual(tls_cli.selected_alpn_protocol(), "btrc-tls13")
                    tls_cli.sendall(b"from-openssl-client")
                    self.assertEqual(tls_cli.recv(128), b"btrc-p384-mtls:from-openssl-client")
            out, err = srv_proc.communicate(timeout=10)
            self.assertEqual(srv_proc.returncode, 0, err)
            self.assertIn(":secp384r1:btrc-tls13:btrc-client", out)
        finally:
            if srv_proc.poll() is None:
                srv_proc.terminate()
            srv_proc.communicate(timeout=5)

        # The same without a client certificate. The client is done with its handshake before the server can refuse, so the alert comes under
        # the application keys: OpenSSL can read it only if both sides have changed keys at the same place.
        port_file.unlink()
        srv_proc = subprocess.Popen(serving, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            btrc_port = int(self._wait_port(srv_proc, port_file, "btrc P384 mTLS server"))
            nobody = ssl.create_default_context(cafile=str(p["root_p384"]))
            nobody.minimum_version = ssl.TLSVersion.TLSv1_3
            nobody.set_alpn_protocols(["btrc-tls13"])
            with socket.create_connection(("127.0.0.1", btrc_port), timeout=10) as raw_cli, nobody.wrap_socket(raw_cli, server_hostname="localhost") as tls_cli:
                with self.assertRaises(ssl.SSLError) as refused:
                    tls_cli.recv(128)
            self.assertEqual(refused.exception.reason, "TLSV13_ALERT_CERTIFICATE_REQUIRED")
        finally:
            if srv_proc.poll() is None:
                srv_proc.terminate()
            srv_proc.communicate(timeout=5)


if __name__ == "__main__":
    unittest.main()
