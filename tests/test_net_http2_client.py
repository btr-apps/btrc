"""`HTTPClient` of `Library.Net` with servers that speak HTTP/2: what it sends, what it makes of answers, and when it asks again.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_net_http2_client
"""

from __future__ import annotations

import hashlib
import os
import ssl
import struct
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from test_net_client_connections import serving
from test_net_http2_server import (ACK, CANCEL, DATA, END, END_HEADERS, GO_AWAY, HEADERS, MORE, PADDED, PING, PREFACE, PUSH, REFUSED, RESET, SETTINGS, Peer, Stream,
                                   block, frame, window)
from test_net_http_server import Wire
from test_net_limits import KILL_AFTER, LimitsTestCase

PROGRAM = """import Library.Core.Concurrency.{Atomic, Task};
import Library.Crypto.{SHA256, X509Certificate};
import Library.Net.{HTTP, HTTPClient, HTTPFraming, HTTPRoutes, HTTPServer, HTTPService, SocketAddr, TLSConfig};
import Library.System.{File, Terminal};

string shown(HTTPResponse got) {
	string body = got.body.length > 200 ? f"{got.body.length} {SHA256.hashHex(got.body)}" : got.bodyText();
	return f"{got.version} {got.statusCode} {body}";
}

/// What comes back for a request, or what went wrong.
@send string asked(HTTPClient client, string url) {
	try {
		return shown(client.get(url));
	} catch (IError e) {
		return e.message();
	}
}

/// Does what its input says, one line after the other, with one client that trusts the root in the file `args[1]`.
void main(Vector<string> args) {
	HTTPClientConfig config = HTTPClientConfig();
	config.requestTimeoutMs = 20000;
	config.readTimeoutMs = 1500;
	config.maxBodyBytes = 4000000;
	config.maxHeaderBytes = 20000;
	config.pinnedRootsDER = [X509Certificate.parsePEMBundle(File.readText(args[1]))[0].rawDER];
	HTTPClient client = HTTPClient(config);
	HTTPServer? server = null;
	while (true) {
		string line = "";
		while (!line.endsWith("\\n")) {
			line += Stdio.readStdin(1);
		}
		Vector<string> words = line.trim().split(" ");
		string address = words.length > 1 ? words[1] : "";
		i64 count = words.length > 2 ? words[2].parseI64() || 0 : 0;
		try {
			switch (words[0]) {
				case "get":
					Console.print(asked(client, address));
				case "head":
					Console.print(shown(client.head(address)));
				case "post":
					HTTPHeaders headers = HTTPHeaders();
					headers.add("Connection", "keep-alive");
					headers.add("TE", "trailers");
					headers.add("Authorization", "Basic abc");
					headers.add("X-Two", "1");
					headers.add("X-Two", "2");
					MemoryRange<u8> body = MemoryRange.allocate<u8>(count);
					body.fill('a');
					Console.print(shown(client.post(address, body, headers)));
				case "together":
					// One thread for each address, which all begin at once.
					Vector<Task<string>> tasks = [];
					for url in words.sliceFrom(1) {
						tasks.push(spawn(() => asked(client, url)));
					}
					Vector<string> answers = [];
					for task in tasks {
						answers.push(task.join());
					}
					Console.print(string.join(answers, " | "));
				case "pool":
					// More requests than the pool has threads, all of them from there.
					Atomic<i64> good = Atomic<i64>(0);
					Vector<i64> numbers = [];
					for (i64 i = 0; i < count; i += 1) {
						numbers.push(i);
					}
					parallel for number in numbers {
						if (asked(client, f"{address}?{number}").endsWith(f"?{number}")) {
							good.add(1);
						}
					}
					Console.print(f"{good.get()} good");
				case "serve":
					HTTPRoutes routes = HTTPRoutes();
					routes.always("/health", HTTPResponse.withText(200, "fine"));
					routes.post("/echo", (request) => {
						MemoryRange<u8> body = request.body.clone();
						return HTTPResponse(200, "", null, body);
					});
					server = HTTPServer.start(SocketAddr.parse("127.0.0.1:0"), routes, limits = HTTPServerLimits(maxBodyBytes = 4000000), tls = TLSServerConfig.fromPEMFiles(args[1], args[2]));
					Console.print(server.address.port);
				case "leave":
					server?.stop(1000);
					server = null;
					Console.print("left");
				case "stop":
					client.stop();
					Console.print("stopped");
				default:
					return;
			}
		} catch (IError e) {
			Console.print(e.message());
		}
	}
}
"""


@dataclass
class Host(Peer):
    """The server's side of a connection."""
    done: set[int] = field(default_factory=set)

    def begin(self, *settings: tuple[int, int]) -> None:
        assert self.wire.take(len(PREFACE)) == PREFACE
        self.send(frame(SETTINGS, data=b"".join(struct.pack(">HI", name, value) for name, value in settings)))

    def next(self) -> tuple[int, Stream]:
        """The next request that is there in full."""
        while True:
            for number, stream in self.streams.items():
                if stream.ended and number not in self.done:
                    self.done.add(number)
                    return number, stream
            self.read()

    def reply(self, number: int, body: bytes = b"", *more: tuple[str, str], status: int = 200) -> None:
        self.send(head(number, *more, status=status), frame(DATA, END, number, body))


def head(number: int, *more: tuple[str, str], status: int | str = 200, ends: bool = False) -> bytes:
    return frame(HEADERS, END_HEADERS | (END if ends else 0), number, block((":status", str(status)), *more))


class TestHTTP2Client(LimitsTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.executable = cls.build("HTTP2ClientProgram", PROGRAM)

    def setUp(self) -> None:
        cert, key = self.certificate()
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(cert, key)
        self.context.set_alpn_protocols(["h2"])
        self.client = subprocess.Popen([self.executable, str(cert), str(key)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(self.end)

    def end(self) -> None:
        self.client.kill()
        self.client.communicate(timeout=KILL_AFTER)

    def tell(self, *words: object) -> str:
        assert self.client.stdin is not None and self.client.stdout is not None
        self.client.stdin.write(" ".join(map(str, words)) + "\n")
        self.client.stdin.flush()
        return self.client.stdout.readline().rstrip("\n")

    def serving(self, serve: Callable[[Host, int], None], *settings: tuple[int, int]):
        def one(wire: Wire, number: int) -> None:
            host = Host(wire)
            host.begin(*settings)
            serve(host, number)
        return serving(one, self.context)

    def test_requests(self) -> None:
        big = os.urandom(3000000)
        seen: list[tuple[int, int, Stream]] = []

        def serve(host: Host, connection: int) -> None:
            while True:
                number, asked = host.next()
                seen.append((connection, number, asked))
                match asked.headers[":path"]:
                    case "/big":
                        # In frames with bytes that only make them longer, and more headers behind the body.
                        host.send(head(number, status=103), head(number, ("content-length", str(len(big)))))
                        for at in range(0, len(big), 16000):
                            host.send(frame(DATA, PADDED, number, b"\x09" + big[at:at + 16000] + b"\0" * 9))
                        host.send(frame(HEADERS, END | END_HEADERS, number, block(("x-sum", "1"))))
                    case "/nothing":
                        host.send(head(number, status=204, ends=True))
                    case "/head":
                        host.send(head(number, ("content-length", "70"), ends=True))
                    case "/parts":
                        # The headers in three frames, with other names that go into the table and come from there.
                        whole = block((":status", "200")) + block(("x-long", "y" * 200), first=0x40) + b"\xbe"
                        host.send(frame(HEADERS, 0, number, whole[:3]), frame(MORE, 0, number, whole[3:90]), frame(MORE, END_HEADERS, number, whole[90:]),
                                  frame(DATA, END, number, b"parts"))
                    case _:
                        host.reply(number, str(len(asked.body)).encode())

        with self.serving(serve) as port:
            url = f"https://localhost:{port}"
            self.assertEqual(self.tell("get", f"{url}/a?b=c"), "HTTP/2 200 0")
            self.assertEqual(self.tell("post", f"{url}/upload", 700000), "HTTP/2 200 700000")
            self.assertEqual(self.tell("post", f"{url}/upload", 0), "HTTP/2 200 0")
            self.assertEqual(self.tell("get", f"{url}/big"), f"HTTP/2 200 {len(big)} {hashlib.sha256(big).hexdigest()}")
            self.assertEqual([self.tell("get", f"{url}/nothing"), self.tell("head", f"{url}/head"), self.tell("get", f"{url}/parts")],
                             ["HTTP/2 204 ", "HTTP/2 200 ", "HTTP/2 200 parts"])
        self.assertEqual([(connection, number) for connection, number, _ in seen], [(0, number) for number in range(1, 15, 2)])
        common = {":scheme": "https", ":authority": f"localhost:{port}", "user-agent": "btrc", "accept": "*/*", "accept-encoding": "gzip, deflate, br"}
        self.assertEqual(seen[0][2].headers, {":method": "GET", ":path": "/a?b=c", **common})
        self.assertEqual(seen[1][2].headers, {":method": "POST", ":path": "/upload", "te": "trailers", "authorization": "Basic abc", "x-two": "2",
                                              "content-length": "700000", **common})
        self.assertEqual((seen[1][2].body, seen[2][2].headers["content-length"], seen[5][2].headers[":method"]), (b"a" * 700000, "0", "HEAD"))

    def test_many_at_once(self) -> None:
        """Threads that all want the same server get one connection, and as many streams as it allows."""
        connections: list[int] = []
        most = [0]

        def serve(host: Host, connection: int) -> None:
            connections.append(connection)
            while True:
                numbers = [host.next()[0]]
                host.send(frame(PING, data=b"are more"))
                count = len(host.pongs)
                while len(host.pongs) == count:
                    host.read()
                numbers += [number for number, stream in host.streams.items() if stream.ended and number not in host.done]
                host.done.update(numbers)
                most[0] = max(most[0], len(numbers))
                for number in reversed(numbers):
                    host.reply(number, host.streams[number].headers[":path"].encode())

        with self.serving(serve, (3, 5)) as port:
            url = f"https://localhost:{port}"
            for _ in range(2):
                # Only the second time does the client know from the start how many it may send at once.
                most[0] = 0
                answers = self.tell("together", *(f"{url}/{i}" for i in range(20))).split(" | ")
                self.assertEqual(answers, [f"HTTP/2 200 /{i}" for i in range(20)])
            # All threads of the pool wait for answers, and nobody else is there to read them.
            self.assertEqual(self.tell("pool", f"{url}/x", 300), "300 good")
        self.assertEqual(connections, [0])
        self.assertGreater(most[0], 1)
        self.assertLessEqual(most[0], 5)

    def test_small_windows(self) -> None:
        def serve(host: Host, connection: int) -> None:
            # A client may send before it knows how much the server wants, so this one hears of that first.
            host.reply(host.next()[0], b"ready")
            host.gives = False
            while (stream := host.streams.get(3, Stream())).body != b"a" * 10:
                host.read()
            # The client has used up the window, and one that grows by less than nothing takes some back.
            host.send(frame(SETTINGS, data=struct.pack(">HI", 4, 4)), window(3, 7), window(0, 1000))
            while len(stream.body) < 11:
                host.read()
            host.send(window(3, 1000))
            while not stream.ended:
                host.read()
            host.reply(3, f"{len(stream.body)}".encode())
            host.next()

        with self.serving(serve, (4, 10)) as port:
            url = f"https://localhost:{port}/"
            self.assertEqual([self.tell("get", url), self.tell("post", url, 1000)], ["HTTP/2 200 ready", "HTTP/2 200 1000"])

    def test_an_answer_before_the_request_is_out(self) -> None:
        resets: list[int | None] = []

        def serve(host: Host, connection: int) -> None:
            host.gives = False
            while not host.streams.get(1, Stream()).body:
                host.read()
            host.reply(1, b"too large", status=413)
            host.gives = True
            number, _ = host.next()
            resets.append(host.streams[1].reset)
            host.reply(number, b"next")

        with self.serving(serve) as port:
            url = f"https://localhost:{port}"
            self.assertEqual([self.tell("post", f"{url}/", 3000000), self.tell("get", f"{url}/")], ["HTTP/2 413 too large", "HTTP/2 200 next"])
        self.assertEqual(resets, [CANCEL])

    def test_requests_that_go_out_again(self) -> None:
        seen: list[tuple[int, int, str]] = []

        def serve(host: Host, connection: int) -> None:
            while True:
                number, asked = host.next()
                path = asked.headers[":path"]
                seen.append((connection, number, path))
                times = sum(path == each for _, _, each in seen)
                if path == "/refused" and times < 3:
                    host.send(frame(RESET, 0, number, struct.pack(">I", REFUSED)))
                elif path == "/busy":
                    host.send(frame(RESET, 0, number, struct.pack(">I", REFUSED)))
                elif path == "/going" and times < 2:
                    # The server ends, and hasn't looked at this one.
                    host.send(frame(GO_AWAY, data=struct.pack(">II", number - 2, 0)))
                elif path == "/lost" and times < 2:
                    return
                elif path == "/given-up":
                    host.send(head(number), frame(RESET, 0, number, struct.pack(">I", 2)))
                else:
                    host.reply(number, path.encode())

        with self.serving(serve) as port:
            url = f"https://localhost:{port}"
            lost = f"HTTPClient '{url}"
            self.assertEqual(self.tell("post", f"{url}/refused", 10), "HTTP/2 200 /refused")
            self.assertEqual(self.tell("get", f"https://user:password@localhost:{port}/busy"), f"{lost}/busy': the server has ended 5 connections without an answer")
            self.assertEqual(self.tell("post", f"{url}/going", 10), "HTTP/2 200 /going")
            self.assertEqual(self.tell("get", f"{url}/lost"), "HTTP/2 200 /lost")
            seen.clear()
            # Nobody knows whether the server has done something about it.
            self.assertEqual(self.tell("post", f"{url}/lost", 10), f"{lost}/lost': the connection has ended before the answer")
            self.assertEqual(self.tell("get", f"{url}/given-up"), f"{lost}/given-up': the server has given up the answer (HTTP/2 code 2)")
        self.assertEqual([(connection, path) for connection, _, path in seen], [(2, "/lost"), (3, "/given-up")])

    def test_answers_that_break_the_rules(self) -> None:
        ok = block((":status", "200"))
        cases: dict[str, tuple[Callable[[int], bytes], str]] = {
            "/capital": (lambda n: head(n, ("X-Name", "1")), "a header has capital letters in its name"),
            "/connection": (lambda n: head(n, ("connection", "close")), "a header is about the connection"),
            "/no-status": (lambda n: frame(HEADERS, END | END_HEADERS, n, block(("x-name", "1"))), "an answer ends before it begins"),
            "/late-status": (lambda n: frame(HEADERS, END_HEADERS, n, block(("x-name", "1"), (":status", "200"))), "a header with a colon doesn't belong where it is"),
            "/two": (lambda n: head(n, (":status", "200")), "a header with a colon doesn't belong where it is"),
            "/short-status": (lambda n: head(n, status="20"), "the status of an answer isn't a number from 100 to 999"),
            "/switch": (lambda n: head(n, status=101), "the HTTP server switched protocols without being asked"),
            "/interim": (lambda n: head(n, status=100) * 20 + head(n, ends=True), "exceeded maximum HTTP 1xx interim responses"),
            "/long-headers": (lambda n: frame(HEADERS, 0, n, ok + block(("x-long", "y" * 15000))) + frame(MORE, END_HEADERS, n, block(("x-longer", "y" * 6000))), "HTTP header exceeds 20000 bytes"),
            "/lengths": (lambda n: head(n, ("content-length", "1"), ("content-length", "2")), "an answer has more than one Content-Length"),
            "/no-number": (lambda n: head(n, ("content-length", "+1")), "the Content-Length isn't a number"),
            "/huge": (lambda n: head(n, ("content-length", "4000001")), "HTTP body of 4000001 bytes exceeds 4000000 bytes"),
            "/longer": (lambda n: head(n, ("content-length", "3")) + frame(DATA, END, n, b"four"), "the body is longer than its Content-Length"),
            "/shorter": (lambda n: head(n, ("content-length", "5")) + frame(DATA, END, n, b"four"), "the body is shorter than its Content-Length"),
            "/endless": (lambda n: head(n) + frame(DATA, 0, n, bytes(16000)) * 251, "HTTP body exceeds 4000000 bytes"),
            "/data-first": (lambda n: frame(DATA, END, n, b"x"), "data came where no body belongs"),
            "/trailers": (lambda n: head(n) + frame(HEADERS, END_HEADERS, n, block(("x-name", "1"))), "the headers behind the body aren't the end of the answer"),
            # These end the connection.
            "/push": (lambda n: frame(PUSH, END_HEADERS, n, struct.pack(">I", 2) + ok), "the HTTP/2 server broke a rule: nobody may push anything here"),
            "/own": (lambda n: frame(HEADERS, END_HEADERS, 2, ok), "the HTTP/2 server broke a rule: a frame is for a stream that hasn't begun"),
            "/later": (lambda n: frame(DATA, 0, n + 2, b"x"), "the HTTP/2 server broke a rule: a frame is for a stream that hasn't begun"),
            "/code": (lambda n: frame(HEADERS, END_HEADERS, n, b"\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff"), "the HTTP/2 server broke a rule: "),
        }
        connections: list[int] = []

        def serve(host: Host, connection: int) -> None:
            connections.append(connection)
            while True:
                number, asked = host.next()
                case = cases.get(asked.headers[":path"])
                if case is None:
                    host.reply(number, b"fine")
                else:
                    host.send(case[0](number))

        with self.serving(serve) as port:
            for path, (_, problem) in cases.items():
                with self.subTest(path):
                    self.assertTrue((said := self.tell("get", f"https://localhost:{port}{path}")).startswith(problem), said)
                    self.assertEqual(self.tell("get", f"https://localhost:{port}/"), "HTTP/2 200 fine")
        # Only the last four needed a new one.
        self.assertEqual(connections, [0, 1, 2, 3, 4])

    def test_a_server_that_says_nothing(self) -> None:
        resets: list[int | None] = []
        connections: list[int] = []

        def serve(host: Host, connection: int) -> None:
            connections.append(connection)
            while True:
                number, asked = host.next()
                if asked.headers[":path"] == "/quiet":
                    while host.streams[number].reset is None:
                        host.read()
                    resets.append(host.streams[number].reset)
                else:
                    host.reply(number, b"fine")

        with self.serving(serve) as port:
            url = f"https://localhost:{port}"
            self.assertEqual(self.tell("get", f"{url}/"), "HTTP/2 200 fine")
            start = time.monotonic()
            self.assertEqual(self.tell("get", f"{url}/quiet"), f"HTTPClient '{url}/quiet': timed out")
            self.assertGreater(time.monotonic() - start, 1.4)
            # That connection may be dead, so the next request goes over another one.
            self.assertEqual(self.tell("get", f"{url}/"), "HTTP/2 200 fine")
            deadline = time.monotonic() + 10
            while not resets and time.monotonic() < deadline:
                time.sleep(0.01)
        self.assertEqual((resets, connections), ([CANCEL], [0, 1]))

    def test_stop(self) -> None:
        gone: list[int | None] = []
        over = threading.Event()

        def serve(host: Host, connection: int) -> None:
            number, _ = host.next()
            host.reply(number, b"fine")
            gone.append(host.ends())
            over.set()

        with self.serving(serve) as port:
            url = f"https://localhost:{port}"
            self.assertEqual([self.tell("get", url), self.tell("stop"), self.tell("get", url)], ["HTTP/2 200 fine", "stopped", "the client has stopped"])
            self.assertTrue(over.wait(10))
        self.assertEqual(gone, [0])

    def test_with_our_server(self) -> None:
        port = int(self.tell("serve"))
        url = f"https://localhost:{port}"
        digest = hashlib.sha256(b"a" * 3000000).hexdigest()
        self.assertEqual(self.tell("post", f"{url}/echo", 3000000), f"HTTP/2 200 3000000 {digest}")
        self.assertEqual(self.tell("together", *[f"{url}/health"] * 50), " | ".join(["HTTP/2 200 fine"] * 50))
        self.assertEqual(self.tell("leave"), "left")
        self.assertIn("connection refused", self.tell("get", f"{url}/health"))
        self.assertEqual(self.tell("get", f"https://localhost:{self.tell('serve')}/health"), "HTTP/2 200 fine")
