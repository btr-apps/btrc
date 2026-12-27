"""`HTTPServer` of `Library.Net` that asks its clients for certificates: one key and one set of roots for every connection.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_net_client_certificates
"""

from __future__ import annotations

import socket
import ssl
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from http_peer import Wire, request
from shared_tools import thread_sanitizer
from test_net_limits import KILL_AFTER, LimitsTestCase
from test_stdlib_tls import _find_openssl3, _generate_tls_pki

PROGRAM = """import Library.Net.{HTTP, HTTPClientCertificate, HTTPRoutes, HTTPServer, SocketAddr, TLSConfig, TrustStore};
import Library.System.Terminal;

void main(Vector<string> args) {
	HTTPRoutes routes = HTTPRoutes();
	routes.always("/health", HTTPResponse.withText(200, "fine"));
	routes.get("/who", (request) => {
		HTTPClientCertificate? shown = request.certificate;
		if (shown == null) {
			return HTTPResponse.withText(200, "nobody");
		}
		string names = f"{shown.dnsNames().length} {string.join(shown.mailAddresses(), ",")} {string.join(shown.uris(), ",")}";
		return HTTPResponse.withText(200, f"{shown.commonName} {names} {shown.fingerprint}");
	});
	TLSServerConfig config = TLSServerConfig.fromPEMFiles(args[1], args[2]);
	config.clientTrustStore = TrustStore.fromPEMFile(args[3]);
	config.requireClientCert = args.length < 5;
	HTTPServer server = HTTPServer.start(SocketAddr.parse("127.0.0.1:0"), routes, tls = config);
	Console.print(f"{server.address}");
	Stdio.readStdin(1);
	server.stop(2000);
	Console.print("stopped");
}
"""


class TestClientCertificates(LimitsTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        openssl = _find_openssl3()
        if openssl is None:
            cls.skipTest(cls(), "needs OpenSSL 3 to make certificates")
        cls.pki = _generate_tls_pki(openssl, cls.tmp / "pki")

    def start(self, program: Path, *options: str) -> None:
        files = [*(self.pki[name] for name in ("leaf_ec_chain", "leaf_ec_key", "root_ec")), *options]
        self.server = subprocess.Popen([program, *map(str, files)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.end)
        assert self.server.stdout is not None
        self.port = int(self.server.stdout.readline().rsplit(":", 1)[1])

    def end(self) -> None:
        self.server.kill()
        self.server.communicate(timeout=KILL_AFTER)

    def context(self, name: str) -> ssl.SSLContext:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(Path(self.pki["root_ec"]))
        if name:
            context.load_cert_chain(self.pki[name], self.pki[f"{name}_key"])
        return context

    def ask(self, name: str = "cli_ec") -> bytes:
        context = self.context(name)
        with socket.create_connection(("127.0.0.1", self.port), timeout=KILL_AFTER) as sock, \
                context.wrap_socket(sock, server_hostname="localhost") as secured:
            wire = Wire(secured)
            wire.sock.sendall(request("/health"))
            return wire.answer().body

    def many(self, count: int) -> None:
        with ThreadPoolExecutor(16) as pool:
            self.assertEqual(set(pool.map(lambda _: self.ask(), range(count))), {b"fine"})
        for name in ("", "leaf_rsa"):  # no certificate, and one of another root
            with self.subTest(name), self.assertRaises((ssl.SSLError, ConnectionError)):
                self.ask(name)
        out, errors = self.server.communicate("\n", timeout=KILL_AFTER)
        self.assertEqual((out, errors, self.server.returncode), ("stopped\n", "", 0))

    def test_the_thread_sanitizer_finds_nothing(self) -> None:
        with thread_sanitizer(self, self.tmp):
            program = self.build("AskingThreads", PROGRAM)
        self.start(program)
        with ThreadPoolExecutor(16) as pool:  # the number of a socket whose handshake failed goes to one of the next clients
            asked = [pool.submit(self.ask, name) for name in ("", "cli_ec") * 100]
        self.assertEqual({done.result() for done in asked[1::2]}, {b"fine"})
        for done in asked[::2]:
            self.assertIsInstance(done.exception(), (ssl.SSLError, ConnectionError))
        self.many(100)


if __name__ == "__main__":
    import unittest

    unittest.main()
