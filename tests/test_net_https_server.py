"""`HTTPServer` of `Library.Net` over TLS 1.3: which protocol a client gets, and a certificate that changes while the server runs.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_net_https_server
"""

from __future__ import annotations

import contextlib
import os
import socket
import ssl
import subprocess
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from test_net_http2_server import PREFACE, Peer, frame, get, post, settings
from test_net_http_server import Wire, request
from test_net_http_server import frame as message
from test_net_limits import KILL_AFTER, LimitsTestCase
from test_stdlib_tls import _find_openssl3, _generate_tls_pki, _run_ossl

PROGRAM = """import Library.Net.{HTTP, HTTPRoutes, HTTPServer, HTTPService, SocketAddr, TLSConfig, WebSocket};
import Library.System.{File, Terminal};

TLSServerConfig settings(string certificate, string key) {
	return TLSServerConfig.fromPEM(File.readText(certificate), File.readText(key));
}

void main(Vector<string> args) {
	HTTPRoutes routes = HTTPRoutes();
	routes.always("/health", HTTPResponse.withText(200, "fine"));
	routes.files("/files", args[1]);
	routes.post("/echo", (request) => {
		MemoryRange<u8> body = request.body.clone();
		return HTTPResponse(200, "", null, body);
	});
	routes.webSocket("/chat", (request, socket) => WebSocketListener((message) => {
		socket.send(message.text);
	}));
	HTTPServerLimits limits = HTTPServerLimits();
	limits.headerTimeoutMs = 1500;
	HTTPServer server = HTTPServer.start(SocketAddr.parse("127.0.0.1:0"), routes, limits = limits, tls = settings(args[2], args[3]));
	Console.print(f"{server.address}");
	while (Stdio.readStdin(1) == "n") {
		server.useTLS(settings(args[4], args[5]));
		Console.print("changed");
	}
	server.stop(2000);
	Console.print("stopped");
}
"""


class TestHTTPSServer(LimitsTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        openssl = _find_openssl3()
        if openssl is None:
            cls.skipTest(cls(), "needs OpenSSL 3 to make certificates")
        cls.pki = _generate_tls_pki(openssl, cls.tmp / "pki")
        cls.executable = cls.build("SecureProgram", PROGRAM)

    def setUp(self) -> None:
        self.folder = self.tmp / self._testMethodName
        self.folder.mkdir()
        (self.folder / "big").write_bytes(big := os.urandom(3000000))
        self.big = big
        self.start(*(self.pki[name] for name in ("leaf_ec_chain", "leaf_ec_key", "leaf_rsa", "leaf_rsa_key")))

    def start(self, *files: Path) -> None:
        self.server = subprocess.Popen([self.executable, str(self.folder), *map(str, files)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(self.end)
        assert self.server.stdout is not None
        self.port = int(self.server.stdout.readline().rsplit(":", 1)[1])

    def end(self) -> None:
        self.server.kill()
        self.server.communicate(timeout=KILL_AFTER)

    def change(self) -> None:
        assert self.server.stdin is not None and self.server.stdout is not None
        self.server.stdin.write("n")
        self.server.stdin.flush()
        self.assertEqual(self.server.stdout.readline(), "changed\n")

    def stop(self) -> None:
        out, _ = self.server.communicate("\n", timeout=KILL_AFTER)
        self.assertEqual((out, self.server.returncode), ("stopped\n", 0))

    @contextlib.contextmanager
    def wire(self, *protocols: str, root: str = "root_ec", name: str = "localhost") -> Iterator[Wire]:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(Path(self.pki[root]))
        if protocols:
            context.set_alpn_protocols(list(protocols))
        with socket.create_connection(("127.0.0.1", self.port), timeout=KILL_AFTER) as sock, \
                context.wrap_socket(sock, server_hostname=name, suppress_ragged_eofs=False) as secured:
            yield Wire(secured)

    def test_protocols(self) -> None:
        for offered, chosen in ((("h2", "http/1.1"), "h2"), (("http/1.1", "h2"), "h2"), (("http/1.1",), "http/1.1"), ((), None)):
            with self.subTest(offered), self.wire(*offered) as wire:
                self.assertEqual((wire.sock.selected_alpn_protocol(), wire.sock.version()), (chosen, "TLSv1.3"))
                if chosen == "h2":
                    peer = Peer(wire)
                    peer.send(PREFACE, settings(window=1 << 20), get(1, "/health"), get(3, "/files/big"), post(5, "/echo"))
                    for at in range(0, 500000, 10000):
                        peer.send(frame(0, 0, 5, self.big[at:at + 10000]))
                    peer.send(frame(0, 1, 5))
                    self.assertEqual((peer.answer(1).body, peer.answer(3).body == self.big, peer.answer(5).body == self.big[:500000]), (b"fine", True, True))
                else:
                    wire.sock.sendall(request("/health") + request("/files/big") + request("/echo", "POST", self.big[:500000]) + request("/health", Connection="close"))
                    self.assertEqual([wire.answer().body == body for body in (b"fine", self.big, self.big[:500000], b"fine")], [True] * 4)
                    # The end comes as TLS says it, and not only as the end of the connection below.
                    self.assertTrue(wire.ends())
        with self.assertRaises(ssl.SSLError), self.wire("spdy/3"):
            pass
        self.stop()

    def test_a_key_that_signs_with_one_hash_only(self) -> None:
        """The parameters of an RSASSA-PSS key can say which hash it signs with, and a client offers all of them."""
        openssl = str(_find_openssl3())
        for bits in ("256", "384", "512"):
            key, cert = self.folder / f"{bits}.key", self.folder / f"{bits}.pem"
            _run_ossl(openssl, self.folder, "genpkey", "-algorithm", "RSA-PSS", "-pkeyopt", "rsa_keygen_bits:2048", "-pkeyopt", f"rsa_pss_keygen_md:sha{bits}",
                      "-pkeyopt", f"rsa_pss_keygen_mgf1_md:sha{bits}", "-out", str(key))
            _run_ossl(openssl, self.folder, "req", "-x509", "-new", "-key", str(key), f"-sha{bits}", "-days", "2", "-subj", "/CN=localhost",
                      "-addext", "subjectAltName=DNS:localhost", "-out", str(cert))
            self.end()
            self.start(cert, key, cert, key)
            with self.subTest(bits):
                said = subprocess.run([openssl, "s_client", "-connect", f"127.0.0.1:{self.port}", "-servername", "localhost", "-CAfile", str(cert),
                                       "-verify_return_error"], input="", capture_output=True, text=True, timeout=KILL_AFTER)
                self.assertIn(f"Peer signing digest: SHA{bits}", said.stdout, said.stderr)
                self.assertIn("Verify return code: 0 (ok)", said.stdout)

    def test_names_of_the_certificate(self) -> None:
        for name, status in (("localhost", 200), ("a.btrc.test", 200), ("A.BTRC.test:443", 200), ("a.b.btrc.test", 421), ("btrc.test", 421), (".btrc.test", 421), ("evil.example", 421)):
            with self.subTest(name), self.wire(name="a.btrc.test") as wire:
                wire.sock.sendall(request("/health").replace(b"localhost", name.encode()))
                self.assertEqual(wire.answer().status, status)

    def test_web_socket(self) -> None:
        with self.wire("http/1.1") as wire:
            wire.sock.sendall(request("/chat", Upgrade="websocket", Connection="Upgrade", Sec_WebSocket_Version="13", Sec_WebSocket_Key="dGhlIHNhbXBsZSBub25jZQ==",
                                      Origin="https://localhost"))
            self.assertEqual(wire.answer().status, 101)
            for text in (b"hello", b"x" * 40000):
                wire.sock.sendall(message(1, text))
                self.assertEqual(wire.take(2 if len(text) < 126 else 4)[0], 0x81)
                self.assertEqual(wire.take(len(text)), text)

    def test_a_new_certificate(self) -> None:
        with self.wire() as old:
            old.sock.sendall(request("/health"))
            self.assertEqual(old.answer().body, b"fine")
            self.change()
            with self.assertRaises(ssl.SSLCertVerificationError), self.wire():
                pass
            with self.wire(root="root_rsa") as new:
                new.sock.sendall(request("/health"))
                self.assertEqual(new.answer().body, b"fine")
            old.sock.sendall(request("/health"))
            self.assertEqual(old.answer().body, b"fine")

    def test_many_at_once(self) -> None:
        def ask(number: int) -> bool:
            with self.wire("h2") as wire:
                peer = Peer(wire)
                peer.send(PREFACE, settings(), get(1, "/health"))
                return peer.answer(1).body == b"fine"
        for _ in range(2):
            with ThreadPoolExecutor(16) as pool:
                self.assertEqual(sum(pool.map(ask, range(100))), 100)
            self.wire = lambda *protocols, wire=self.wire: wire(*protocols, root="root_rsa")  # type: ignore[method-assign]
            self.change()

    def test_one_after_the_other(self) -> None:
        """The server ends each connection for its mistake while the client closes it, and the next one takes its place."""
        for _ in range(300):
            with self.wire("h2") as wire:
                peer = Peer(wire)
                peer.send(PREFACE, settings(), get(1, "/health"))
                self.assertEqual(peer.answer(1).body, b"fine")
                peer.send(frame(4, 0, 1))

    def test_clients_that_speak_no_tls(self) -> None:
        start = time.monotonic()
        with contextlib.ExitStack() as stack:
            silent, plain, half = (stack.enter_context(socket.create_connection(("127.0.0.1", self.port), timeout=KILL_AFTER)) for _ in range(3))
            plain.sendall(request("/health"))
            half.sendall(b"\x16\x03\x01\x02\x00\x01")
            self.assertEqual(plain.recv(100)[:1], b"\x15")
            for sock in (silent, half):
                with contextlib.suppress(ConnectionResetError):
                    self.assertEqual(sock.recv(100)[:1] or b"\x15", b"\x15")
            self.assertTrue(1.4 < time.monotonic() - start < 3)
        with self.wire() as wire:
            wire.sock.sendall(request("/health"))
            self.assertEqual(wire.answer().body, b"fine")
