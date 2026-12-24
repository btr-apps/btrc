"""The limits that `Library.Net` promises: one deadline for a whole write, over TCP and over TLS.

The peers are plain Python sockets on the loopback interface. From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_net_limits
"""

from __future__ import annotations

import contextlib
import socket
import ssl
import subprocess
import tempfile
import threading
import unittest
from collections.abc import Callable, Iterator
from pathlib import Path

from btrc.build import build
from test_stdlib_tls import _find_openssl3, _run_ossl

# The program's limit is 0.5 s. A run that takes longer than this many seconds has no deadline at all.
KILL_AFTER = 20

CLIENT = """import Library.Net.{IpAddr, Socket, Tcp, Tls, TlsRecord, Transport};
import Library.System.{Clock, Error, Process};

/// Writes 16 MiB, more than any socket buffer holds, and says how it ended and whether it kept to one limit; then writes once more.
void writeTooMuch(ITransport stream) {
	i64 start = Clock.monotonicNanos();
	string end = "written";
	try {
		stream.writeAll(MemoryRange.allocate<u8>(16777216));
	} catch (SystemError e) {
		end = e.kind == SystemErrorKind.TimedOut ? "timed out" : e.message();
	}
	i64 tookMs = (Clock.monotonicNanos() - start) / 1000000;
	Console.print(f"{end} {tookMs >= 450 && tookMs < 5000 ? "in time" : f"after {tookMs} ms"}");
}

void main() {
	SocketAddr peer = SocketAddr.v4(IPv4Addr.localhost(), PORT);
	BODY
}
"""
TCP = """TcpStream tcp = TcpStream.connect(peer, 5000);
	try {
		tcp.setWriteTimeout(500);
		writeTooMuch(tcp);
	} finally {
		tcp.close();
	}"""
TLS = """TlsConfig config = TlsConfig("localhost");
	config.verifyCertificates = false;
	config.writeTimeoutMs = 500;
	TlsStream tls = TlsStream.connect(peer, config);
	try {
		writeTooMuch(tls);
		try {
			tls.writeText("more");
			Console.print("wrote after the failure");
		} catch (StateError e) {
			Console.print("refused");
		}
	} finally {
		tls.close();
	}"""


@contextlib.contextmanager
def peer(serve: Callable[[socket.socket, threading.Event], None]) -> Iterator[int]:
    """Listens on a loopback port, serves one connection on its own thread, and yields the port."""
    done = threading.Event()
    with socket.create_server(("127.0.0.1", 0)) as listener:
        def run() -> None:
            with contextlib.suppress(OSError), listener.accept()[0] as conn:
                serve(conn, done)
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        try:
            yield listener.getsockname()[1]
        finally:
            done.set()
            thread.join(1)


def never_reads(conn: socket.socket, done: threading.Event) -> None:
    done.wait(KILL_AFTER)


def reads_slowly(conn: socket.socket, done: threading.Event) -> None:
    """Takes 32 KiB every tenth of a second, so that every single send makes progress and 16 MiB would take most of a minute."""
    while not done.wait(0.1) and conn.recv(32768):
        pass


class TestWriteDeadline(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._tmp.cleanup)
        cls.tmp = Path(cls._tmp.name)

    def client(self, name: str, body: str, port: int) -> list[str]:
        package = self.tmp / name
        package.mkdir()
        (package / "package.btrd").write_text(
            f"package {name};\ndependency Library.Core;\ndependency Library.Crypto;\ndependency Library.System;\ndependency Library.Net;\n")
        (package / "Main.btrc").write_text(CLIENT.replace("PORT", str(port)).replace("BODY", body))
        result = build(package, self.tmp / "store", jobs=4)
        self.assertEqual(result.diagnostics, [])
        done = subprocess.run([result.executable], capture_output=True, text=True, timeout=KILL_AFTER, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.splitlines()

    def tls(self, serve: Callable[[socket.socket, threading.Event], None]) -> Callable[[socket.socket, threading.Event], None]:
        """`serve` behind a TLS 1.3 handshake."""
        openssl = _find_openssl3()
        if openssl is None:
            self.skipTest("needs OpenSSL 3 to make a certificate")
        cert, key = self.tmp / "cert.pem", self.tmp / "key.pem"
        _run_ossl(openssl, self.tmp, "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "2",
                  "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost", "-keyout", str(key), "-out", str(cert))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.load_cert_chain(cert, key)

        def run(conn: socket.socket, done: threading.Event) -> None:
            with context.wrap_socket(conn, server_side=True) as secured:
                serve(secured, done)
        return run

    # Today: one poll says there is room, then the blocking send waits for the peer for ever.
    @unittest.expectedFailure
    def test_tcp_write_to_a_peer_that_never_reads(self) -> None:
        with peer(never_reads) as port:
            self.assertEqual(self.client("TcpNeverReads", TCP, port), ["timed out in time"])

    # Today: the same, and every partial send would start a new limit.
    @unittest.expectedFailure
    def test_tcp_write_to_a_slow_peer_has_one_deadline(self) -> None:
        with peer(reads_slowly) as port:
            self.assertEqual(self.client("TcpSlowPeer", TCP, port), ["timed out in time"])

    # Today: the same as over TCP.
    @unittest.expectedFailure
    def test_tls_write_to_a_peer_that_never_reads(self) -> None:
        with peer(self.tls(never_reads)) as port:
            self.assertEqual(self.client("TlsNeverReads", TLS, port), ["timed out in time", "refused"])

    # Today: the same, and every record would start a new limit.
    @unittest.expectedFailure
    def test_tls_write_to_a_slow_peer_has_one_deadline(self) -> None:
        with peer(self.tls(reads_slowly)) as port:
            self.assertEqual(self.client("TlsSlowPeer", TLS, port), ["timed out in time", "refused"])


if __name__ == "__main__":
    unittest.main()
