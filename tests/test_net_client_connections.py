"""The connections of `HTTPClient` of `Library.Net`: those that it keeps for the next request, and its web sockets.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_net_client_connections
"""

from __future__ import annotations

import base64
import bisect
import contextlib
import gzip
import hashlib
import os
import re
import socket
import ssl
import struct
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from test_net_http_server import Wire, frame
from test_net_limits import KILL_AFTER, LimitsTestCase

PROGRAM = """import Library.Core.Concurrency.{Atomic, BlockingQueue, Task};
import Library.Crypto.X509Certificate;
import Library.Net.{HTTP, HTTPClient, HTTPFraming, HTTPRoutes, HTTPServer, SocketAddr, WebSocket};
import Library.System.{File, Terminal};

i64 fromThreads(HTTPClient client, string address) {
	Atomic<i64> good = Atomic<i64>(0);
	Vector<VoidTask> tasks = [];
	for (i64 i = 0; i < 8; i += 1) {
		tasks.push(spawn(() => {
			for (i64 j = 0; j < 50; j += 1) {
				if (client.get(address).bodyText() == "fine") {
					good.add(1);
				}
			}
		}));
	}
	for task in tasks {
		task.join();
	}
	return good.get();
}

WebSocketSender openSocket(HTTPClient client, string address, string? protocol, BlockingQueue<string> heard) {
	HTTPHeaders headers = HTTPHeaders();
	headers.add("X-Name", "btrc");
	headers.add("Sec-WebSocket-Extensions", "permessage-deflate");
	if (protocol != null) {
		headers.add("Sec-WebSocket-Protocol", protocol);
	}
	return client.webSocket(address, (socket) => {
		socket.send("first");
		return WebSocketListener((message) => {
			heard.push(message.bytes.length > 1000 ? f"{message.bytes.length} bytes" : f"{message.isText} {message.text}");
		}, (code, reason) => {
			heard.push(f"closed {code} {reason}");
		});
	}, headers);
}

/// Does what its input says, one line after the other, with one client: `args[1]` is the root that this trusts, or `-`.
void main(Vector<string> args) {
	HTTPClientConfig config = HTTPClientConfig();
	config.requestTimeoutMs = 3000;
	config.maxMessageBytes = 100000;
	config.maxOpenConnections = 4;
	if (args[1] != "-") {
		config.pinnedRootsDER = [X509Certificate.parsePEMBundle(File.readText(args[1]))[0].rawDER];
	}
	HTTPClient client = HTTPClient(config);
	BlockingQueue<string> heard = BlockingQueue<string>();
	Vector<WebSocketSender> sockets = [];
	HTTPServer? server = null;
	while (true) {
		string line = "";
		while (!line.endsWith("\\n")) {
			line += Stdio.readStdin(1);
		}
		Vector<string> words = line.trim().split(" ");
		string address = words.length > 1 ? words[1] : "";
		try {
			switch (words[0]) {
				case "get":
					HTTPResponse got = client.get(address);
					Console.print(f"{got.statusCode} {got.bodyText()}");
				case "post":
					HTTPResponse got = client.postText(address, words[2]);
					Console.print(f"{got.statusCode} {got.bodyText()}");
				case "threads":
					Console.print(f"{fromThreads(client, address)} good");
				case "open":
					sockets.push(openSocket(client, address, words.length > 2 ? words[2] : null, heard));
					Console.print("open");
				case "throw":
					client.webSocket(address, (socket) => {
						throw StateError("no listener");
					});
				case "send":
					Console.print(sockets[sockets.length - 1].send(words[1]));
				case "long":
					Console.print(sockets[sockets.length - 1].sendBytes(MemoryRange.allocate<u8>(words[1].parseI64() || 0)));
				case "close":
					sockets[sockets.length - 1].close(4000, "enough");
					Console.print(sockets[sockets.length - 1].send("late"));
				case "next":
					Console.print(heard.popWithin(60000000000) || "nothing");
				case "serve":
					HTTPRoutes routes = HTTPRoutes();
					routes.always("/health", HTTPResponse.withText(200, "fine"));
					routes.webSocket("/chat", (request, socket) => WebSocketListener((message) => {
						if (message.isText) {
							socket.send(message.text);
						} else {
							socket.sendBytes(message.bytes);
						}
					}));
					server = HTTPServer.start(SocketAddr.parse("127.0.0.1:0"), routes);
					Console.print(server.address.port);
				case "stop":
					client.stop();
					Console.print("stopped");
				default:
					return;
			}
		} catch (PlatformError e) {
			Console.print(f"{e.kind == ErrorKind.ConnectionRefused ? "refused" : PlatformError.kindLabel(e.kind)}: {e.message().split(": ")[1]}");
		} catch (IError e) {
			Console.print(e.message());
		}
	}
}
"""

# The functions whose names begin with `wrong` use something that they have given to the client, or give what another object has.
GIVEN = """import Library.Net.{HTTP, HTTPClient};

void wrongChangesBody(HTTPClient client, string url) {
	MemoryRange<u8> body = MemoryRange.allocate<u8>(8);
	client.post(url, body);
	body[0] = 1;
}

void wrongReadsBody(HTTPClient client, string url) {
	MemoryRange<u8> body = MemoryRange.allocate<u8>(8);
	client.post(url, body);
	Console.print(f"{body.length} {body[0]}");
}

void wrongKeepsPartOfBody(HTTPClient client, string url) {
	MemoryRange<u8> body = MemoryRange.allocate<u8>(8);
	MemoryRange<u8> part = body.sliceTo(4);
	client.post(url, body);
	part[0] = 1;
}

void wrongChangesHeaders(HTTPClient client, string url) {
	HTTPHeaders headers = HTTPHeaders();
	client.get(url, headers);
	headers.set("X-Later", "1");
}

void wrongSendsHeadersTwice(HTTPClient client, string url) {
	HTTPHeaders headers = HTTPHeaders();
	client.get(url, headers);
	client.get(url, headers);
}

class Keeper {
	public HTTPHeaders headers = HTTPHeaders();
}

void wrongSendsWhatAnotherHas(HTTPClient client, string url, Keeper keeper) {
	client.get(url, keeper.headers);
}

void fineSendsCopies(HTTPClient client, string url, Keeper keeper) {
	MemoryRange<u8> body = MemoryRange.allocate<u8>(8);
	client.post(url, body.clone(), keeper.headers.clone());
	client.post(url, body.clone(), keeper.headers.clone());
	body[0] = 1;
	keeper.headers.set("X-Later", "1");
}

void main() {}
"""

Serve = Callable[[Wire, int], None]


@contextlib.contextmanager
def serving(serve: Serve, tls: ssl.SSLContext | None = None) -> Iterator[int]:
    """Runs `serve` for each connection, with the number that the connection has, and gives the port."""
    with socket.create_server(("127.0.0.1", 0)) as listener:
        def one(sock: socket.socket, number: int) -> None:
            with contextlib.suppress(EOFError, OSError), sock:
                if tls is None:
                    serve(Wire(sock), number)
                else:
                    with tls.wrap_socket(sock, server_side=True) as secured:
                        serve(Wire(secured), number)

        def run() -> None:
            with contextlib.suppress(OSError):
                for number in range(1000):
                    threading.Thread(target=one, args=(listener.accept()[0], number), daemon=True).start()
        threading.Thread(target=run, daemon=True).start()
        yield listener.getsockname()[1]
        listener.shutdown(socket.SHUT_RDWR)


def request(wire: Wire) -> tuple[str, dict[str, str], bytes]:
    lines = wire.until(b"\r\n\r\n").decode().split("\r\n")
    headers = {name.lower(): value for name, value in (line.split(": ", 1) for line in lines[1:])}
    return lines[0], headers, wire.take(int(headers.get("content-length", "0")))


def answer(body: str, *headers: str, status: str = "200 OK") -> bytes:
    return "\r\n".join([f"HTTP/1.1 {status}", f"Content-Length: {len(body)}", *headers, "", body]).encode()


def accept(headers: dict[str, str], *more: str) -> bytes:
    digest = hashlib.sha1(headers["sec-websocket-key"].encode() + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11", usedforsecurity=False).digest()
    lines = ["HTTP/1.1 101 Switching Protocols", "Upgrade: WebSocket", "Connection: keep-alive, upgrade",
             f"Sec-WebSocket-Accept: {base64.b64encode(digest).decode()}", *more]
    return "\r\n".join([*lines, "", ""]).encode()


def message(wire: Wire) -> tuple[int, bytes, bytes]:
    """The next frame of a client: its first byte, its mask, and what was masked."""
    first, second = wire.take(2)
    if not second & 0x80:
        raise AssertionError("a client's frame without a mask")
    length = second & 0x7F
    if length >= 126:
        length = int.from_bytes(wire.take(2 if length == 126 else 8), "big")
    mask = wire.take(4)
    data = wire.take(length)
    return first, mask, bytes(a ^ b for a, b in zip(data, mask * (length // 4 + 1)))


class TestClientConnections(LimitsTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.executable = cls.build("ConnectionsProgram", PROGRAM)

    def start(self, root: Path | str = "-") -> None:
        self.client = subprocess.Popen([self.executable, str(root)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(self.end)

    def setUp(self) -> None:
        self.start()

    def end(self) -> None:
        self.client.kill()
        self.client.communicate(timeout=KILL_AFTER)

    def tell(self, *words: object) -> str:
        assert self.client.stdin is not None and self.client.stdout is not None
        self.client.stdin.write(" ".join(map(str, words)) + "\n")
        self.client.stdin.flush()
        return self.client.stdout.readline().rstrip("\n")

    def test_the_compiler_refuses_what_would_change_a_request_that_is_sent(self) -> None:
        with self.assertRaises(AssertionError) as refused:
            self.build("GivenProgram", GIVEN)
        found, functions = refused.exception.args[0], re.split(r"\n(?=void )", GIVEN)
        starts = [GIVEN[:GIVEN.index(each)].count("\n") + 1 for each in functions]
        names = [re.match(r"void (\w+)", functions[bisect.bisect(starts, int(each.split(":")[1])) - 1])[1] for each in found]
        self.assertEqual(names, re.findall(r"void (wrong\w+)", GIVEN), found)
        self.assertTrue(all(" E0148:" in each for each in found), found)

    def test_a_connection_carries_one_request_after_the_other(self) -> None:
        def serve(wire: Wire, number: int) -> None:
            while True:
                line, headers, body = request(wire)
                seen.append((number, line, headers.get("connection"), body))
                if "/chunked" in line:
                    wire.sock.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n0\r\n\r\n")
                elif "/last" in line:
                    wire.sock.sendall(answer("last", "Connection: close"))
                elif "/more" in line:
                    wire.sock.sendall(answer("more") + b"HTTP/1.1 200 OK\r\n")
                elif "/moved" in line:
                    wire.sock.sendall(answer("", "Location: /packed", status="302 Found"))
                elif "/packed" in line:
                    packed = gzip.compress(b"unpacked")
                    wire.sock.sendall(b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: %d\r\n\r\n" % len(packed) + packed)
                elif "/end" in line:
                    wire.sock.sendall(b"HTTP/1.1 200 OK\r\n\r\nto the end")
                    return
                else:
                    wire.sock.sendall(answer("fine"))
        seen: list[tuple[int, str, str | None, bytes]] = []
        with serving(serve) as port:
            url = f"http://127.0.0.1:{port}"
            paths = ["/a", "/chunked", "/b", "/last", "/c", "/more", "/d", "/end", "/e"]
            self.assertEqual([self.tell("get", url + path) for path in paths],
                             ["200 fine", "200 abc", "200 fine", "200 last", "200 fine", "200 more", "200 fine", "200 to the end", "200 fine"])
            # Nobody knows whether the server still has the connection, so only what can be sent twice goes over one that has waited.
            self.assertEqual(self.tell("post", url + "/f", "body"), "200 fine")
            self.assertEqual([self.tell("get", url + path) for path in ("/g", "/moved")], ["200 fine", "200 unpacked"])
        self.assertEqual([(number, line.split()[1]) for number, line, *_ in seen],
                         [(0, "/a"), (0, "/chunked"), (0, "/b"), (0, "/last"), (1, "/c"), (1, "/more"), (2, "/d"), (2, "/end"), (3, "/e"), (4, "/f"), (4, "/g"), (4, "/moved"), (4, "/packed")])
        self.assertEqual({connection for _, _, connection, _ in seen}, {None})
        self.assertEqual(seen[9][3], b"body")

    def test_a_connection_that_the_server_ends(self) -> None:
        def serve(wire: Wire, number: int) -> None:
            for _ in range(2):
                line, _, _ = request(wire)
                seen.append((number, line.split()[1]))
                if number == 1 and "/lost" in line:
                    return  # after the request, and without a word
                if "/never" in line:
                    return
                wire.sock.sendall(answer("fine"))
        seen: list[tuple[int, str]] = []
        with serving(serve) as port:
            url = f"http://127.0.0.1:{port}"
            self.assertEqual([self.tell("get", url + path) for path in ("/a", "/b")], ["200 fine"] * 2)
            time.sleep(0.2)
            self.assertEqual(self.tell("get", url + "/c"), "200 fine")
            self.assertEqual(self.tell("get", url + "/lost"), "200 fine")
            # Over a new connection the request goes out once.
            self.assertNotIn("200", self.tell("post", url + "/never", "x"))
        self.assertEqual(seen, [(0, "/a"), (0, "/b"), (1, "/c"), (1, "/lost"), (2, "/lost"), (3, "/never")])

    def test_threads_share_a_client(self) -> None:
        port = self.tell("serve")
        self.assertEqual(self.tell("threads", f"http://127.0.0.1:{port}/health"), "400 good")

    def test_web_socket_with_our_server(self) -> None:
        port = self.tell("serve")
        self.assertEqual(self.tell("open", f"ws://127.0.0.1:{port}/chat"), "open")
        self.assertEqual(self.tell("next"), "true first")
        self.assertEqual([self.tell("send", "hello"), self.tell("next")], ["true", "true hello"])
        for size in (1001, 70000, 100000):
            self.assertEqual([self.tell("long", size), self.tell("next")], ["true", f"{size} bytes"])
        self.assertEqual(self.tell("close"), "false")
        self.assertEqual(self.tell("next"), "closed 4000 ")
        self.assertIn("426", self.tell("get", f"http://127.0.0.1:{port}/chat"))
        self.assertEqual(self.tell("open", f"ws://127.0.0.1:{port}/none"), "refused: the server answered with status 404")

    def test_web_socket_with_another_server(self) -> None:
        def serve(wire: Wire, number: int) -> None:
            line, headers, _ = request(wire)
            heads.append((line, headers))
            # The first message comes in one piece with the answer.
            wire.sock.sendall(accept(headers, "Sec-WebSocket-Protocol: b") + frame(1, b"at once", masked=False))
            frames.append(message(wire))
            wire.sock.sendall(frame(1, b"a\xc3", last=False, masked=False) + frame(9, b"ping", masked=False) + frame(0, b"\xbcb", masked=False))
            frames.append(message(wire))
            frames.append(message(wire))
            wire.sock.sendall(frame(8, struct.pack(">H", 1000) + b"bye", masked=False))
            frames.append(message(wire))
            ended.append(wire.ends())
        heads: list[tuple[str, dict[str, str]]] = []
        frames: list[tuple[int, bytes, bytes]] = []
        ended: list[bool] = []
        with serving(serve) as port:
            self.assertEqual(self.tell("open", f"WS://127.0.0.1:{port}/a?b", "a,b"), "open")
            self.assertEqual([self.tell("next"), self.tell("next")], ["true at once", "true aüb"])
            self.assertEqual(self.tell("send", "x" * 300), "true")
            self.assertEqual(self.tell("next"), "closed 1000 bye")
            deadline = time.monotonic() + 5
            while not ended and time.monotonic() < deadline:
                time.sleep(0.01)
        line, headers = heads[0]
        self.assertEqual(line, "GET /a?b HTTP/1.1")
        self.assertEqual((headers["host"], headers["upgrade"], headers["connection"], headers["sec-websocket-version"], headers["x-name"]),
                         (f"127.0.0.1:{port}", "websocket", "Upgrade", "13", "btrc"))
        self.assertEqual(len(base64.b64decode(headers["sec-websocket-key"])), 16)
        self.assertNotIn("sec-websocket-extensions", headers)
        self.assertEqual([(first, data) for first, _, data in frames], [(0x81, b"first"), (0x8A, b"ping"), (0x81, b"x" * 300), (0x88, struct.pack(">H", 1000))])
        self.assertEqual(len({mask for _, mask, _ in frames}), 4)
        self.assertEqual(ended, [True])

    def test_answers_that_open_no_web_socket(self) -> None:
        def serve(wire: Wire, number: int) -> None:
            line, headers, _ = request(wire)
            wire.sock.sendall(answers[line.split()[1]](headers))
            wire.ends()
        answers: dict[str, Callable[[dict[str, str]], bytes]] = {
            "/403": lambda headers: answer("no", status="403 Forbidden"),
            "/302": lambda headers: answer("", "Location: /good", status="302 Found"),
            "/key": lambda headers: accept({"sec-websocket-key": "dGhlIHNhbXBsZSBub25jZQ=="}),
            "/other": lambda headers: accept(headers).replace(b"WebSocket\r\n", b"h2c\r\n"),
            "/extension": lambda headers: accept(headers, "Sec-WebSocket-Extensions: permessage-deflate"),
            "/protocol": lambda headers: accept(headers, "Sec-WebSocket-Protocol: c"),
            "/good": accept,
        }
        said = {"/403": "refused: the server answered with status 403", "/302": "refused: the server answered with status 302",
                "/key": "refused: the server's answer doesn't match the key of the request",
                "/other": "refused: the server switched to something that isn't a web socket",
                "/extension": "refused: the server uses an extension that nobody asked for",
                "/protocol": "refused: the server chose a protocol that nobody asked for"}
        with serving(serve) as port:
            for path, why in said.items():
                self.assertEqual(self.tell("open", f"ws://127.0.0.1:{port}{path}", "a,b"), why)
            self.assertEqual(self.tell("throw", f"ws://127.0.0.1:{port}/good"), "no listener")
            # A place that was given back can be taken again, and there are four.
            self.assertEqual([self.tell("open", f"ws://127.0.0.1:{port}/good") for _ in range(4)], ["open"] * 4)
            self.assertIn("too many open connections", self.tell("open", f"ws://127.0.0.1:{port}/good"))
        self.assertIn("the URL of a web socket begins with 'ws://' or 'wss://'", self.tell("open", "http://127.0.0.1/"))

    def test_servers_that_break_the_rules(self) -> None:
        def serve(wire: Wire, number: int) -> None:
            _, headers, _ = request(wire)
            wire.sock.sendall(accept(headers))
            message(wire)
            sent, _ = cases[number]
            wire.sock.sendall(sent)
            codes.append(int.from_bytes(message(wire)[2][:2], "big") if sent else 0)
        cases = [(frame(1, b"x"), 1002), (frame(1, b"\xff", masked=False), 1007), (frame(2, b"x" * 100001, masked=False), 1009), (b"", 1006)]
        codes: list[int] = []
        with serving(serve) as port:
            for _, code in cases:
                self.assertEqual(self.tell("open", f"ws://127.0.0.1:{port}/"), "open")
                self.assertTrue((heard := self.tell("next")).startswith(f"closed {code} "), heard)
        self.assertEqual(codes, [1002, 1007, 1009, 0])

    def test_stop(self) -> None:
        def serve(wire: Wire, number: int) -> None:
            _, headers, _ = request(wire)
            wire.sock.sendall(accept(headers))
            frames.extend([message(wire), message(wire)])
            wire.sock.sendall(frame(8, struct.pack(">H", 1001), masked=False))
            wire.ends()
        frames: list[tuple[int, bytes, bytes]] = []
        with serving(serve) as port:
            self.assertEqual(self.tell("open", f"ws://127.0.0.1:{port}/"), "open")
            start = time.monotonic()
            self.assertEqual(self.tell("stop"), "stopped")
            self.assertLess(time.monotonic() - start, 0.9)
            self.assertEqual(self.tell("next"), "closed 1001 ")
            self.assertEqual(self.tell("open", f"ws://127.0.0.1:{port}/"), "the client has stopped")
        self.assertEqual([(first, data) for first, _, data in frames], [(0x81, b"first"), (0x88, struct.pack(">H", 1001))])

    def test_over_tls(self) -> None:
        def serve(wire: Wire, number: int) -> None:
            while True:
                line, headers, _ = request(wire)
                seen.append((number, line.split()[1]))
                if "/chat" in line:
                    wire.sock.sendall(accept(headers) + frame(1, b"at once", masked=False))
                    wire.sock.sendall(frame(2, message(wire)[2] * 10000, masked=False))
                    wire.ends()
                    return
                wire.sock.sendall(answer("fine"))
        cert, key = self.certificate()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        context.set_alpn_protocols(["http/1.1"])
        seen: list[tuple[int, str]] = []
        self.end()
        self.start(cert)
        with serving(serve, context) as port:
            self.assertEqual([self.tell("get", f"https://localhost:{port}{path}") for path in ("/a", "/b")], ["200 fine"] * 2)
            self.assertEqual(self.tell("open", f"wss://localhost:{port}/chat"), "open")
            self.assertEqual([self.tell("next"), self.tell("next")], ["true at once", "50000 bytes"])
        self.assertEqual(seen, [(0, "/a"), (0, "/b"), (1, "/chat")])
