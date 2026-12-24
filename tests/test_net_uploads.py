"""Large uploads with `HttpClient` to servers that answer before they have read everything, or never read it.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_net_uploads
"""

from __future__ import annotations

import contextlib
import hashlib
import socket
import ssl
import subprocess
import threading
import time
import unittest
from collections.abc import Callable, Iterator

from test_net_limits import KILL_AFTER, LimitsTestCase

# More than the buffers of both ends together hold.
SIZE = 50_000_000

PROGRAM = """import Library.Crypto.X509;
import Library.Net.{Http, HttpClient, HttpFraming};
import Library.System.{Clock, Error, File, Process};

/// A body in which every place has another byte than its neighbours, so that nothing can be lost, doubled or out of order unnoticed.
MemoryRange<u8> body(i64 size) {
	MemoryRange<u8> all = MemoryRange.allocate<u8>(size);
	for (i64 i = 0; i < size; i += 1) {
		all[i] = u8((i * 7 + i / 251) & 0xFF);
	}
	return all;
}

/// post <url> <size> <limit in ms> [<root>]
void main() {
	HttpClientConfig config = HttpClientConfig();
	config.requestTimeoutMs = i32(Runtime.arg(3).parseI64() || 0);
	if (Runtime.args().length > 4) {
		config.pinnedRootsDer = [X509Certificate.parsePemBundle(File.readText(Runtime.arg(4)))[0].rawDer];
	}
	MemoryRange<u8> data = body(Runtime.arg(2).parseI64() || 0);
	i64 start = Clock.monotonicMillis();
	try {
		HttpResponse got = HttpClient(config).post(Runtime.arg(1), data);
		string said = got.body.length < 100 ? got.bodyText() : got.body == data ? "the same" : f"{got.body.length} other bytes";
		Console.print(f"{got.statusCode} {said}");
	} catch (SystemError e) {
		Console.print(SystemError.kindLabel(e.kind));
	} catch (IError e) {
		Console.print(e.message());
	}
	Console.print(Clock.monotonicMillis() - start);
}
"""

NO = b"HTTP/1.1 413 Content Too Large\r\nContent-Length: 3\r\n\r\nbig"


class Peer:
    """One connection of the client: what its request says, and what the server does about it."""

    def __init__(self, conn: socket.socket, done: threading.Event) -> None:
        self.conn, self.done = conn, done
        head = b""
        while b"\r\n\r\n" not in head:
            head += conn.recv(65536)
        head, self.first = head.split(b"\r\n\r\n", 1)
        self.length = next(int(line.split(b":")[1]) for line in head.split(b"\r\n") if line.lower().startswith(b"content-length"))

    def body(self) -> Iterator[bytes]:
        have = len(self.first)
        yield self.first
        while have < self.length and (part := self.conn.recv(65536)):
            have += len(part)
            yield part


def refuses_and_closes(peer: Peer) -> str:
    peer.conn.sendall(NO)
    return ""


def refuses_and_stops_reading(peer: Peer) -> str:
    peer.conn.sendall(NO)
    peer.done.wait(KILL_AFTER)
    return ""


def refuses_and_goes_on_reading(peer: Peer) -> str:
    peer.conn.sendall(NO)
    return "all" if sum(map(len, peer.body())) == peer.length else "part"


def says_nothing_and_stops_reading(peer: Peer) -> str:
    peer.done.wait(KILL_AFTER)
    return ""


def says_nothing_and_closes(peer: Peer) -> str:
    return ""


def asks_to_go_on(peer: Peer) -> str:
    """Sends interim answers in pieces while the body arrives."""
    said = b"HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 103 Early Hints\r\nLink: </a>\r\n\r\n"
    digest = hashlib.sha256()
    for i, part in enumerate(peer.body()):
        digest.update(part)
        if i % 10 == 0:
            peer.conn.sendall(said[:7])
            said = said[7:]
    peer.conn.sendall(said + b"HTTP/1.1 200 OK\r\nContent-Length: 64\r\n\r\n" + digest.hexdigest().encode())
    return "all"


def echoes(peer: Peer) -> str:
    """Answers at once, and with what it is still being sent."""
    peer.conn.sendall(f"HTTP/1.1 200 OK\r\nContent-Length: {peer.length}\r\n\r\n".encode())
    for part in peer.body():
        peer.conn.sendall(part)
    return "all"


def goes_on_for_ever(peer: Peer) -> str:
    list(peer.body())
    peer.conn.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n")
    while not peer.done.is_set():
        peer.conn.sendall(b"4000\r\n" + b"." * 0x4000 + b"\r\n")
    return ""


class TestUploads(LimitsTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.program = cls.build("Uploads", PROGRAM)

    def post(self, serve: Callable[[Peer], str], tls: bool, size: int = SIZE, limit: int = 12_000) -> tuple[str, int, str]:
        """What the client prints, how many milliseconds it took, and how much of the body the server saw."""
        done, saw = threading.Event(), []

        def run(conn: socket.socket, done: threading.Event) -> None:
            saw.append(serve(Peer(conn, done)))

        # This makes the certificate too.
        answer = self.tls(run) if tls else run

        def accept() -> None:
            with contextlib.suppress(OSError), listener.accept()[0] as conn:
                answer(conn, done)

        with socket.create_server(("127.0.0.1", 0)) as listener:
            listener.settimeout(KILL_AFTER)
            # Set by hand, or else the system lets them grow until they hold a whole body.
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 65536)
            root = [str(self.tmp / "cert.pem")] if tls else []
            server = threading.Thread(target=accept)
            server.start()
            try:
                url = f"{'https' if tls else 'http'}://localhost:{listener.getsockname()[1]}/"
                ran = subprocess.run([self.program, url, str(size), str(limit), *root], capture_output=True, text=True, timeout=KILL_AFTER, check=False)
            finally:
                done.set()
                server.join()
        self.assertEqual((ran.returncode, ran.stderr), (0, ""))
        said, took = ran.stdout.splitlines()
        return said, int(took), "".join(saw)

    # Today "broken pipe" if the server closes, "timed out" if it stops reading, and all 50 MB are sent if it goes on.
    @unittest.expectedFailure
    def test_a_refusal_ends_the_upload(self) -> None:
        for tls in (False, True):
            for serve in (refuses_and_closes, refuses_and_stops_reading, refuses_and_goes_on_reading):
                with self.subTest(serve.__name__, tls=tls):
                    said, took, saw = self.post(serve, tls)
                    self.assertEqual(said, "413 big")
                    self.assertLess(took, 3000)
                    self.assertNotEqual(saw, "all", "the client sent everything although the server had refused it")

    def test_a_server_that_gives_no_answer(self) -> None:
        for tls in (False, True):
            with self.subTest(tls=tls):
                said, took, _ = self.post(says_nothing_and_stops_reading, tls, limit=1500)
                self.assertEqual(said, "timed out")
                self.assertIn(took, range(1500, 4000))
                said, took, _ = self.post(says_nothing_and_closes, tls)
                self.assertNotRegex(said, "^[0-9]")
                self.assertLess(took, 5000)

    def test_interim_answers_do_not_end_the_upload(self) -> None:
        for tls in (False, True):
            with self.subTest(tls=tls):
                size = 5_000_000
                wanted = hashlib.sha256(bytes((i * 7 + i // 251) & 0xFF for i in range(size))).hexdigest()
                said, _, saw = self.post(asks_to_go_on, tls, size)
                self.assertEqual((said, saw), (f"200 {wanted}", "all"))

    # Today "timed out": the server waits for the client to read, and the client for the server.
    @unittest.expectedFailure
    def test_an_answer_of_what_is_still_being_sent(self) -> None:
        for tls in (False, True):
            with self.subTest(tls=tls):
                self.assertEqual(self.post(echoes, tls, 15_000_000)[0::2], ("200 the same", "all"))

    # Today only a read that has to wait looks at the clock: without TLS the answer reaches the limit of a body's length first.
    @unittest.expectedFailure
    def test_an_answer_that_never_ends(self) -> None:
        for tls in (False, True):
            with self.subTest(tls=tls):
                said, took, _ = self.post(goes_on_for_ever, tls, 10, limit=300)
                self.assertEqual(said, "timed out")
                self.assertLess(took, 1200)


if __name__ == "__main__":
    unittest.main()
