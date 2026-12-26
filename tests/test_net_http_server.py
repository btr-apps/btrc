"""What `HTTPServer` of `Library.Net` answers over HTTP/1.1, what it refuses, and how it ends.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_net_http_server
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import os
import re
import select
import socket
import struct
import subprocess
import sys
import threading
import time
import unittest
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from test_net_limits import KILL_AFTER, LimitsTestCase
from tests import real_headers

PROGRAM = """import Library.Core.Bytes.Hex;
import Library.Core.Concurrency.Task;
import Library.Core.Memory.Runtime;
import Library.Core.Time.{Clock, Duration};
import Library.Crypto.SHA256;
import Library.Net.{Broadcast, HTTP, HTTPAnswer, HTTPRoutes, HTTPServer, HTTPService, HTTPUpload, SocketAddr, WebSocket};
import Library.System.Terminal;

void main(Vector<string> args) {
	string folder = args[1];
	Broadcast readers = Broadcast();
	Broadcast room = Broadcast();
	HTTPRoutes routes = HTTPRoutes();
	routes.always("/health", HTTPResponse.withText(200, "fine"));
	routes.get("/allocations", (request) => HTTPResponse.withText(200, f"{Runtime.allocationCount()}"));
	routes.get("/hello/{name}", (request) => HTTPResponse.withText(200, f"Hello, {request.part("name")}!"));
	@send Function<HTTPResponse(HTTPRequest)> seen = (request) => {
		HTTPHeaders headers = request.headers;
		return HTTPResponse.withText(200, f"{headers["Host"] || "-"} {headers["Cache-Control"] || "-"} {headers["Custom-Key"] || "-"} {headers["Cookie"] || "-"}");
	};
	routes.get("/", seen);
	routes.get("/index.html", seen);
	routes.get("/rest/{path...}", (request) => HTTPResponse.withText(200, request.part("path")));
	routes.get("/query", (request) => HTTPResponse.withText(200, request.query("q") || "none"));
	routes.files("/files", folder);
	routes.files("/listed", folder, listsFolders = true);
	routes.upload(HTTPMethod.Put, "/files/{name}", (request) => HTTPUpload.toFile(folder, request.part("name"), () => HTTPResponse(201)), maxBytes = 3000000);
	routes.upload(HTTPMethod.Post, "/digest", (request) => {
		SHA256 digest = SHA256();
		return HTTPUpload((bytes) => {
			digest.update(bytes);
		}, () => HTTPResponse.withText(200, Hex.encode(digest.finish())));
	});
	routes.post("/echo", (request) => {
		MemoryRange<u8> body = request.body.clone();
		return HTTPResponse(200, "", null, body);
	});
	routes.later(HTTPMethod.Get, "/later/{text}", (request, answer) => {
		string text = request.part("text");
		spawn(() => {
			Clock.sleep(Duration.fromMillis(300));
			answer.send(HTTPResponse.withText(200, text));
		});
	});
	routes.later(HTTPMethod.Get, "/forgotten", (request, answer) => {});
	routes.later(HTTPMethod.Get, "/never", (request, answer) => {
		spawn(() => {
			while (answer.isOpen) {
				Clock.sleep(Duration.fromMillis(50));
			}
			Console.print("nobody waits any more");
		});
	});
	routes.get("/broken", (request) => {
		throw StateError("a secret");
	});
	routes.get("/teapot", (request) => {
		throw HTTPError(418, "short and stout");
	});
	routes.events("/news", (request, events) => {
		readers.add(events);
		events.sendEvent("two\\nlines", "start", "7");
	});
	routes.get("/say/{text}", (request) => {
		readers.send(request.part("text"));
		return HTTPResponse(204);
	});
	routes.webSocket("/chat", (request, socket) => {
		room.add(socket);
		return WebSocketListener((message) => {
			if (message.isText) {
				room.send(message.text);
			} else {
				socket.sendBytes(message.bytes);
			}
		}, (code, reason) => {
			// What `Console` prints into a pipe waits there for more.
			Stdio.writeStdout(f"left {code} {reason}\\n");
		});
	});
	HTTPRoutes inner = routes.group("/inner");
	inner.before((request) => {
		string? name = request.headers["X-User"];
		return name == null ? HTTPCheck.Answer(HTTPResponse.withText(401, "who?")) : HTTPCheck.User(name);
	});
	inner.get("/name", (request) => HTTPResponse.withText(200, request.user || ""));
	HTTPServerLimits limits = HTTPServerLimits();
	limits.maxConnectionsPerAddress = 40;
	limits.headerTimeoutMs = 1500;
	limits.idleTimeoutMs = 2500;
	limits.answerTimeoutMs = 1500;
	HTTPServer server = HTTPServer.start(SocketAddr.parse("127.0.0.1:0"), routes, ["example.org", "www.example.com"], limits, (request, error) => {
		Console.print(f"error at {request.path}: {error.message()}");
	});
	Console.print(f"{server.address}");
	Stdio.readStdin(1);
	i64 start = Clock.monotonicNanos();
	server.stop(2000);
	Console.print(f"stopped, {Clock.monotonicNanos() - start < 1500000000 ? "early" : "late"}");
}
"""


@dataclass
class Answer:
    status: int
    headers: dict[str, str]
    body: bytes
    raw: bytes = b""


@dataclass
class Wire:
    """One connection, and what has come over it and wasn't used."""
    sock: socket.socket
    rest: bytes = field(default=b"")

    def more(self) -> bool:
        data = self.sock.recv(65536)
        self.rest += data
        return bool(data)

    def until(self, mark: bytes) -> bytes:
        while mark not in self.rest:
            if not self.more():
                raise EOFError(self.rest)
        found, self.rest = self.rest.split(mark, 1)
        return found

    def take(self, count: int) -> bytes:
        while len(self.rest) < count:
            if not self.more():
                raise EOFError(self.rest)
        found, self.rest = self.rest[:count], self.rest[count:]
        return found

    def answer(self, *, to_head: bool = False) -> Answer:
        lines = self.until(b"\r\n\r\n").decode("latin-1").split("\r\n")
        headers = {name.lower(): value for name, value in (line.split(": ", 1) for line in lines[1:])}
        status = int(lines[0].split(" ")[1])
        length = 0 if to_head or status in {204, 304} else int(headers.get("content-length", "0"))
        return Answer(status, headers, self.take(length))

    def ends(self) -> bool:
        """Whether nothing more comes, and the end does."""
        while self.more():
            pass
        return not self.rest


def request(target: str, method: str = "GET", body: bytes | None = None, **headers: str) -> bytes:
    lines = [f"{method} {target} HTTP/1.1", "Host: localhost"]
    lines += [f"{name.replace('_', '-')}: {value}" for name, value in headers.items()]
    lines += [f"Content-Length: {len(body)}"] if body is not None else []
    return "\r\n".join([*lines, "", ""]).encode() + (body or b"")


def chunked(body: bytes, size: int) -> bytes:
    parts = [body[at:at + size] for at in range(0, len(body), size)]
    return b"".join(b"%x;x=y\r\n%s\r\n" % (len(part), part) for part in parts) + b"0\r\nX-Sum: 1\r\n\r\n"


def frame(kind: int, data: bytes, *, last: bool = True, masked: bool = True) -> bytes:
    length = bytes([len(data)]) if len(data) < 126 else b"\x7e" + struct.pack(">H", len(data)) if len(data) < 65536 else b"\x7f" + struct.pack(">Q", len(data))
    head = bytes([(0x80 if last else 0) | kind, length[0] | (0x80 if masked else 0)]) + length[1:]
    if not masked:
        return head + data
    mask = os.urandom(4)
    return head + mask + bytes(byte ^ mask[at % 4] for at, byte in enumerate(data))


class ServerTestCase(LimitsTestCase):
    """Has the program above run for each test, with a folder of its own."""
    sees_links = True
    LARGE = {"test_files": 5000000, "test_windows": 200000, "test_time_limits": 100000}  # how many bytes the file `large` has in these tests

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.executable = cls.build("ServerProgram", PROGRAM)

    def setUp(self) -> None:
        self.folder = self.tmp / self._testMethodName
        self.folder.mkdir()
        (self.folder / "a.txt").write_bytes(b"hello file\n")
        (self.folder / ".hidden").write_bytes(b"secret")
        (self.folder / "sub").mkdir()
        (self.folder / "sub" / "b.html").write_bytes(b"<p>b</p>")
        (self.folder / "out").symlink_to("/etc/passwd")
        # A program on another device gets its folder at its start.
        if self._testMethodName in self.LARGE:
            (self.folder / "large").write_bytes(large := os.urandom(self.LARGE[self._testMethodName]))
            self.large = large
        self.server = subprocess.Popen([self.executable, str(self.folder)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(self.end)
        assert self.server.stdout is not None
        self.port = int(self.server.stdout.readline().rsplit(":", 1)[1])

    def end(self) -> None:
        self.server.kill()
        self.server.communicate(timeout=KILL_AFTER)

    def stop(self) -> list[str]:
        out, _ = self.server.communicate("\n", timeout=KILL_AFTER)
        self.assertEqual(self.server.returncode, 0)
        return out.splitlines()

    @contextlib.contextmanager
    def wire(self) -> Iterator[Wire]:
        with socket.create_connection(("127.0.0.1", self.port), timeout=KILL_AFTER) as sock:
            yield Wire(sock)


class TestHTTPServer(ServerTestCase):
    def ask(self, *wires: bytes) -> list[Answer]:
        with self.wire() as wire:
            wire.sock.sendall(b"".join(wires))
            return [wire.answer(to_head=each.startswith(b"HEAD ")) for each in wires]

    def one(self, wire: bytes) -> Answer:
        return self.ask(wire)[0]

    def test_routes(self) -> None:
        long = "x" * 5000
        for target, status, body in (
                ("/health", 200, "fine"), ("/hello/J%C3%BCrgen%20x", 200, "Hello, Jürgen x!"), ("/hello/a?b", 200, "Hello, a!"),
                ("/hello/", 404, None), ("/hello/a/b", 404, None), ("/rest/a/b%20c", 200, "a/b c"), ("/rest/a/b%2Fc", 404, None), ("/query?q=a+b%26c", 200, "a b&c"),
                ("/query", 200, "none"), ("/nothing", 404, None), ("/broken", 500, "Internal Server Error"), ("/teapot", 418, "short and stout"),
                (f"/hello/{long}", 200, f"Hello, {long}!"), ("/forgotten", 500, None), ("/later/x", 200, "x"),
                ("http://localhost/health", 200, "fine"), ("/inner/name", 401, "who?")):
            with self.subTest(target[:40]):
                got = self.one(request(target))
                self.assertEqual(got.status, status)
                if body is not None:
                    self.assertEqual(got.body.decode(), body)
        self.assertEqual(self.one(request("/inner/name", X_User="ann")).body, b"ann")
        self.assertEqual(self.stop(), ["error at /broken: a secret", "error at /forgotten: the app let go of an HTTPAnswer without an answer",
                                       "stopped, early"])

    def test_methods(self) -> None:
        got = self.one(request("/health", "DELETE", b""))
        self.assertEqual((got.status, got.headers["allow"]), (405, "GET, HEAD, OPTIONS"))
        self.assertEqual(self.one(request("/files/x", "OPTIONS")).headers["allow"], "GET, HEAD, PUT, OPTIONS")
        head, get = self.ask(request("/health", "HEAD"), request("/health"))
        self.assertEqual((head.headers["content-length"], head.body, get.body), ("4", b"", b"fine"))

    def test_requests_that_make_no_sense(self) -> None:
        for wire, status in (
                (b"GET /health HTTP/1.1\r\n\r\n", 400), (b"GET /health HTTP/1.1\r\nHost: localhost\r\nHost: localhost\r\n\r\n", 400),
                (b"GET /health HTTP/1.1\r\nHost: evil.example\r\n\r\n", 421), (b"GET /health HTTP/1.1\r\nHost: example.org:80\r\n\r\n", 200),
                (b"GET /health HTTP/1.1\r\nHost: EXAMPLE.org.\r\n\r\n", 200), (b"GET /health HTTP/1.1\r\nHost: [::1]:5\r\n\r\n", 200),
                (b"GET /health HTTP/1.0\r\n\r\n", 200), (b"GET /health HTTP/2.0\r\nHost: localhost\r\n\r\n", 505),
                (b"GET /health\r\n\r\n", 400), (b"\x16\x03\x01\x02\x00\x01\x00\x01\xfc\x03\x03\r\n\r\n", 400),
                (b"GET  /health HTTP/1.1\r\nHost: localhost\r\n\r\n", 400), (b"GET /health#x HTTP/1.1\r\nHost: localhost\r\n\r\n", 400),
                (b"GET health HTTP/1.1\r\nHost: localhost\r\n\r\n", 400), (b"BREW /health HTTP/1.1\r\nHost: localhost\r\n\r\n", 501),
                (b"CONNECT a:1 HTTP/1.1\r\nHost: localhost\r\n\r\n", 501), (request("/health", X=("x" * 20000)), 431),
                (request("/health", **{f"X{i}": "1" for i in range(200)}), 431),
                (b"GET /health HTTP/1.1\r\nHost: localhost\r\nX : 1\r\n\r\n", 400), (b"GET /health HTTP/1.1\r\nHost: localhost\r\nX: 1\r\n 2\r\n\r\n", 400),
                (b"GET /health HTTP/1.1\r\nHost: localhost\r\nX: 1\n2\r\n\r\n", 400), (b"GET /health HTTP/1.1\r\nHost: localhost\r\nX: a\0b\r\n\r\n", 400),
                (request("/echo", "POST", Transfer_Encoding="chunked", Content_Length="5"), 400),
                (request("/echo", "POST", b"abc", Content_Length="3"), 400), (request("/echo", "POST", Content_Length="-1"), 400),
                (request("/echo", "POST", Content_Length="+3"), 400), (request("/echo", "POST", Transfer_Encoding="gzip"), 501),
                (request("/echo", "POST", Transfer_Encoding="chunked") + b"3 \r\nabc\r\n0\r\n\r\n", 400),
                (request("/echo", "POST", Transfer_Encoding="chunked") + b"3\r\nabcd\r\n0\r\n\r\n", 400),
                (request("/echo", "POST", Transfer_Encoding="chunked") + b"ffffffffffffffff\r\n", 400),
                (request("/echo", "POST", Content_Length="99999999"), 413), (request("/health", Expect="cake"), 200)):
            with self.subTest(wire[:90]), self.wire() as wire_:
                wire_.sock.sendall(wire)
                self.assertEqual(wire_.answer().status, status)
                if status in {400, 431, 501, 505}:
                    self.assertTrue(wire_.ends())

    def test_bodies(self) -> None:
        for size in (0, 1, 1500, 33000, 700000):
            body = os.urandom(size)
            with self.subTest(size):
                self.assertEqual([got.body == body for got in self.ask(
                    request("/echo", "POST", body), request("/echo", "POST", Transfer_Encoding="chunked") + chunked(body, 777),
                    request("/echo", "POST", Transfer_Encoding="chunked") + chunked(body, 100000), request("/echo", "POST", body))], [True] * 4)
                digest = hashlib.sha256(body).hexdigest().encode()
                self.assertEqual([got.body for got in self.ask(
                    request("/digest", "POST", body), request("/digest", "POST", Transfer_Encoding="chunked") + chunked(body, 5000))], [digest] * 2)
        with self.wire() as wire:
            wire.sock.sendall(request("/echo", "POST", Content_Length="3", Expect="100-continue"))
            self.assertEqual(wire.until(b"\r\n\r\n"), b"HTTP/1.1 100 Continue")
            wire.sock.sendall(b"abc")
            self.assertEqual(wire.answer().body, b"abc")

    def test_requests_in_a_row(self) -> None:
        targets = ["/later/one", "/health", "/later/two", *["/hello/x"] * 500, "/health"]
        got = [answer.body for answer in self.ask(*map(request, targets))]
        self.assertEqual(got, [b"one", b"fine", b"two", *[b"Hello, x!"] * 500, b"fine"])
        with self.wire() as wire:
            for byte in request("/hello/slow"):
                wire.sock.sendall(bytes([byte]))
            self.assertEqual(wire.answer().body, b"Hello, slow!")
            wire.sock.sendall(request("/health", Connection="close") + request("/health"))
            self.assertEqual(wire.answer().headers["connection"], "close")
            self.assertTrue(wire.ends())
        with self.wire() as wire:
            wire.sock.sendall(b"GET /health HTTP/1.0\r\nConnection: keep-alive\r\n\r\nGET /health HTTP/1.0\r\n\r\n")
            self.assertEqual([wire.answer().headers["connection"] for _ in range(2)], ["keep-alive", "close"])
            self.assertTrue(wire.ends())

    def test_a_fixed_answer_allocates_nothing(self) -> None:
        with self.wire() as wire:
            def answers(target: str, count: int) -> bytes:
                for _ in range(count):
                    wire.sock.sendall(request(target))
                    body = wire.answer().body
                return body
            answers("/health", 10)
            before = int(answers("/allocations", 1))
            answers("/health", 1000)
            # The handler that tells the number needs some itself.
            self.assertLess(int(answers("/allocations", 1)) - before, 100)

    @unittest.skipUnless(sys.platform == "linux", "reads /proc")
    def test_an_announced_length_takes_no_memory(self) -> None:
        """Clients say that a megabyte comes, and send one byte of it."""
        def memory() -> int:
            return int(re.search(r"VmData:\s+(\d+)", Path(f"/proc/{self.server.pid}/status").read_text())[1])
        upgrade = request("/chat", Upgrade="websocket", Connection="Upgrade", Sec_WebSocket_Version="13", Sec_WebSocket_Key=base64.b64encode(b"k" * 16).decode())
        announced = {"web socket": (upgrade, b"\x82\xff" + struct.pack(">Q", 1 << 20) + b"mask" + b"x"),
                     "body": (request("/health"), b"POST /echo HTTP/1.1\r\nHost: localhost\r\nContent-Length: 1048576\r\n\r\nx"),
                     "chunk": (request("/health"), b"POST /echo HTTP/1.1\r\nHost: localhost\r\nTransfer-Encoding: chunked\r\n\r\n100000\r\nx")}
        for name, (first, second) in announced.items():
            with self.subTest(name), contextlib.ExitStack() as opened:
                wires = [opened.enter_context(self.wire()) for _ in range(15)]
                for wire in wires:
                    wire.sock.sendall(first)
                    wire.answer()
                before = memory()
                for wire in wires:
                    wire.sock.sendall(second)
                self.assertEqual(self.one(request("/health")).body, b"fine")
                time.sleep(0.5)
                self.assertLess(memory() - before, 15 * 256, "KB for 15 clients that announce 1024 KB each")

    def test_files(self) -> None:
        got = self.one(request("/files/a.txt"))
        self.assertEqual((got.status, got.body, got.headers["content-type"]), (200, b"hello file\n", "text/plain; charset=utf-8"))
        self.assertEqual(self.one(request("/files/a.txt", If_None_Match=got.headers["etag"])).status, 304)
        self.assertEqual(self.one(request("/files/sub/b.html")).headers["content-type"], "text/html; charset=utf-8")
        for header, status, body in (("bytes=0-4", 206, b"hello"), ("bytes=6-", 206, b"file\n"), ("bytes=-5", 206, b"file\n"), ("bytes=0-99", 206, b"hello file\n"),
                                     ("bytes=11-", 416, b""), ("bytes=4-2", 200, b"hello file\n"), ("lines=1-2", 200, b"hello file\n")):
            with self.subTest(header):
                part = self.one(request("/files/a.txt", Range=header))
                self.assertEqual((part.status, part.body), (status, body))
        self.assertEqual(self.one(request("/files/a.txt", "HEAD")).status, 200)
        for target in ("/files/.hidden", "/files/out", "/files/../a.txt", "/files/%2e%2e/a.txt", "/files/sub%2f..%2fa.txt", "/files//a.txt", "/files/", "/files/sub/",
                       "/files/a.txt/", "/files/a.txt%00", "/listed/.hidden", "/listed/%2e%2e/"):
            with self.subTest(target):
                if target == "/files/out" and not self.sees_links:
                    real_headers.not_tested(f"{self.id()}: a link out of a folder; tests/net has one of its own")
                    continue
                self.assertIn(self.one(request(target)).status, {404, 400})
        self.assertNotIn(b"hidden", self.one(request("/listed/")).body)
        self.assertEqual([got.body == self.large for got in self.ask(*[request("/files/large")] * 3)], [True] * 3)

    def test_uploads(self) -> None:
        large = os.urandom(2500000)
        self.assertEqual(self.one(request("/files/new", "PUT", large)).status, 201)
        self.assertEqual(self.one(request("/files/new")).body == large, True)
        for name, status in (("%2e%2e%2fx", 404), ("%2e%2e", 404), (".hidden", 400), ("out", 201)):
            with self.subTest(name):
                self.assertEqual(self.one(request(f"/files/{name}", "PUT", b"x")).status, status)
        # The client sends far more than it may, and has to see the answer all the same.
        with self.wire() as wire:
            wire.sock.sendall(request("/files/huge", "PUT", Transfer_Encoding="chunked"))
            sender = threading.Thread(target=self.send_all, args=(wire.sock, chunked(b"x" * 9000000, 60000)))
            sender.start()
            self.assertEqual(wire.answer().status, 413)
            sender.join()
        with self.wire() as wire:
            wire.sock.sendall(request("/files/half", "PUT", Content_Length="1000") + b"x" * 500)
        self.stop()
        self.assertEqual(sorted(path.name for path in self.folder.iterdir()), [".hidden", "a.txt", "new", "out", "sub"])
        self.assertFalse((self.folder / "out").is_symlink())
        self.assertEqual((self.folder / ".hidden").read_bytes(), b"secret")

    @staticmethod
    def send_all(sock: socket.socket, data: bytes) -> None:
        with contextlib.suppress(OSError):
            sock.sendall(data)

    def test_events(self) -> None:
        with self.wire() as one, self.wire() as two:
            for wire in (one, two):
                wire.sock.sendall(request("/news"))
                self.assertIn("text/event-stream", wire.until(b"\r\n\r\n").decode())
                self.assertEqual(self.chunk(wire), b"event: start\nid: 7\ndata: two\ndata: lines\n\n")
            self.one(request("/say/hi"))
            self.assertEqual([self.chunk(one), self.chunk(two)], [b"data: hi\n\n"] * 2)
            two.sock.close()
            self.one(request("/say/you"))
            self.assertEqual(self.chunk(one), b"data: you\n\n")
            self.assertEqual(self.stop(), ["stopped, early"])
            self.assertEqual(self.chunk(one), b"")
            self.assertTrue(one.ends())

    @staticmethod
    def chunk(wire: Wire) -> bytes:
        data = wire.take(int(wire.until(b"\r\n"), 16))
        assert wire.take(2) == b"\r\n"
        return data

    @contextlib.contextmanager
    def chat(self, **headers: str) -> Iterator[Wire]:
        with self.wire() as wire:
            key = base64.b64encode(os.urandom(16)).decode()
            wire.sock.sendall(request("/chat", Upgrade="websocket", Connection="keep-alive, Upgrade", Sec_WebSocket_Key=key, Sec_WebSocket_Version="13", **headers))
            got = wire.answer()
            self.assertEqual(got.status, 101)
            digest = hashlib.sha1(key.encode() + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11", usedforsecurity=False).digest()
            self.assertEqual(got.headers["sec-websocket-accept"], base64.b64encode(digest).decode())
            yield wire

    @staticmethod
    def message(wire: Wire) -> tuple[int, bytes]:
        first, length = wire.take(2)
        if length >= 126:
            length = int.from_bytes(wire.take(2 if length == 126 else 8), "big")
        return first, wire.take(length)

    def test_web_sockets(self) -> None:
        with self.chat() as one, self.chat(Origin="http://localhost") as two:
            for text in ("hi", "x" * 200, "ü" * 40000):
                one.sock.sendall(frame(1, text.encode()))
                self.assertEqual([self.message(one), self.message(two)], [(0x81, text.encode())] * 2)
            one.sock.sendall(frame(1, b"a\xc3", last=False) + frame(9, b"ping") + frame(0, b"\xbcb", last=False) + frame(0, b""))
            self.assertEqual([self.message(one), self.message(one)], [(0x8A, b"ping"), (0x81, "aüb".encode())])
            self.assertEqual(self.message(two), (0x81, "aüb".encode()))
            two.sock.sendall(frame(2, bytes(range(256))))
            self.assertEqual(self.message(two), (0x82, bytes(range(256))))
            one.sock.sendall(frame(8, struct.pack(">H", 1000) + b"bye"))
            self.assertEqual(self.message(one), (0x88, struct.pack(">H", 1000)))
            self.assertTrue(one.ends())
            for sent, code in ((frame(1, b"x", masked=False), 1002), (frame(1, b"\xff"), 1007), (frame(3, b""), 1002), (frame(9, b"x" * 126), 1002),
                               (frame(0, b"x"), 1002), (frame(1, b"x" * 1100000), 1009), (frame(8, b"\x03"), 1002), (frame(8, struct.pack(">H", 1005)), 1002)):
                with self.subTest(sent[:8]), self.chat() as bad:
                    sender = threading.Thread(target=self.send_all, args=(bad.sock, sent))
                    sender.start()
                    kind, data = self.message(bad)
                    sender.join()
                    self.assertEqual((kind, int.from_bytes(data[:2], "big")), (0x88, code))
            stopper = threading.Thread(target=self.stop)
            stopper.start()
            self.assertEqual(self.message(two), (0x88, struct.pack(">H", 1001)))
            two.sock.sendall(frame(8, struct.pack(">H", 1001)))
            self.assertTrue(two.ends())
            stopper.join()

    def test_a_web_socket_whose_client_is_gone(self) -> None:
        assert self.server.stdout is not None
        for leaves in (lambda sock: sock.close(), lambda sock: sock.shutdown(socket.SHUT_WR),
                       lambda sock: sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))):
            with self.chat() as wire:
                wire.sock.sendall(frame(1, b"half")[:3])
                leaves(wire.sock)
            self.assertEqual(self.server.stdout.readline(), "left 1006 the connection is lost\n")

    def test_web_sockets_that_are_refused(self) -> None:
        good = {"Upgrade": "websocket", "Connection": "Upgrade", "Sec_WebSocket_Key": base64.b64encode(b"x" * 16).decode(), "Sec_WebSocket_Version": "13"}
        for change, status in (({"Origin": "https://evil.example"}, 403), ({"Origin": "null"}, 403), ({"Sec_WebSocket_Version": "8"}, 426),
                               ({"Sec_WebSocket_Key": "x"}, 400), ({"Upgrade": "h2c"}, 426), ({"Origin": "http://localhost"}, 101)):
            with self.subTest(change):
                self.assertEqual(self.one(request("/chat", **(good | change))).status, status)
        self.assertEqual(self.one(request("/chat")).status, 426)

    def test_time_limits(self) -> None:
        with self.wire() as idle, self.wire() as slow, self.wire() as waits, self.wire() as gone:
            idle.sock.sendall(request("/health"))
            slow.sock.sendall(b"GET /health HTTP/1.1\r\nHost: loc")
            waits.sock.sendall(request("/never"))
            gone.sock.sendall(request("/never"))
            start = time.monotonic()
            self.assertEqual(idle.answer().status, 200)
            self.assertEqual(slow.answer().status, 408)
            self.assertTrue(slow.ends())
            self.assertEqual(waits.answer().status, 504)
            self.assertLess(time.monotonic() - start, 2.4)
            self.assertTrue(idle.ends())
            self.assertGreater(time.monotonic() - start, 2.3)
        self.assertEqual(self.stop()[:2], ["nobody waits any more"] * 2)

    def test_connections_of_one_address(self) -> None:
        with contextlib.ExitStack() as stack:
            wires = [stack.enter_context(self.wire()) for _ in range(40)]
            for wire in wires:
                wire.sock.sendall(request("/health"))
                self.assertEqual(wire.answer().status, 200)
            extra = stack.enter_context(self.wire())
            with contextlib.suppress(ConnectionResetError):
                self.assertTrue(extra.ends())
            wires[0].sock.close()
            for _ in range(50):
                again = stack.enter_context(self.wire())
                with contextlib.suppress(OSError, EOFError):
                    again.sock.sendall(request("/health"))
                    self.assertEqual(again.answer().status, 200)
                    return
                time.sleep(0.05)
            self.fail("the place of a connection that has ended isn't free")

    def test_stop(self) -> None:
        with self.wire() as idle, self.wire() as busy, self.wire() as asks:
            idle.sock.sendall(request("/health"))
            self.assertEqual(idle.answer().status, 200)
            busy.sock.sendall(request("/later/last"))
            asks.sock.sendall(b"GET /health")
            time.sleep(0.1)
            assert self.server.stdin is not None
            self.server.stdin.write("\n")
            self.server.stdin.flush()
            self.assertTrue(idle.ends())
            got = busy.answer()
            self.assertEqual((got.body, got.headers["connection"]), (b"last", "close"))
            self.assertTrue(busy.ends())
            # What leads to a program on another device can take the connection, and closes it when nobody listens there.
            with self.assertRaises((ConnectionError, EOFError)), self.wire() as late:
                late.sock.sendall(request("/health"))
                late.answer()
            asks.sock.sendall(b" HTTP/1.1\r\nHost: localhost\r\n\r\n")
            self.assertEqual(asks.answer().headers["connection"], "close")
        self.assertEqual(self.stop(), ["stopped, early"])
