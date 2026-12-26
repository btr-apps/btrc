"""What `Library.Net` accepts, sends and follows as an HTTP/1.1 client, and what its message codec refuses.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_net_http
"""

from __future__ import annotations

import contextlib
import socket
import ssl
import subprocess
import threading
import time
import unittest
from collections.abc import Iterator

from test_net_limits import KILL_AFTER, LimitsTestCase
from test_stdlib_tls import _find_openssl3, _generate_tls_pki

PROGRAM = """import Library.Core.Memory.Runtime;
import Library.Core.Bytes.Hex;
import Library.Net.{HTTP, HTTPClient, HTTPFraming, Transport};
import Library.Crypto.X509Certificate;
import Library.Core.Time.Clock;
import Library.System.File;

string request(string hex) {
	HTTPRequest got = HTTPCodec.decodeRequest(Hex.decode(hex));
	return f"{httpMethodName(got.method)} {got.target} {got.headers.get("X") || "-"} {got.bodyText()}";
}

string response(string hex, HTTPMethod asked) {
	HTTPResponse got = HTTPCodec.decodeResponse(Hex.decode(hex), asked);
	return f"{got.statusCode} {got.reasonPhrase} {got.headers.get("X") || "-"} {got.bodyText()}";
}

string encoded(string step) {
	Vector<string> words = step.split(" ");
	HTTPHeaders headers = HTTPHeaders();
	MemoryRange<u8> body = "".toBytes();
	for (i64 i = 2; i < words.length; i += 1) {
		Vector<string> pair = words[i].split("=");
		if (pair.length == 2) {
			headers.add(pair[0], pair[1]);
		} else if (words[i] == "body") {
			body = "body".toBytes();
		}
	}
	bool chunked = words.contains("in-chunks");
	i64? status = words[1].parseI64();
	MemoryRange<u8> wire = status == null ? HTTPCodec.encodeRequest(HTTPRequest(parseHTTPMethod(words[1]), "/", headers, body), chunked) : HTTPCodec.encodeResponse(HTTPResponse(i32(status), "", headers, body), chunked, words.contains("to-head") ? HTTPMethod.Head : HTTPMethod.Get);
	return string.fromBytes(wire).replace("\\r\\n", "|");
}

string attempt(string step) {
	try {
		if (step.startsWith("request ")) {
			return request(step.sliceFrom(8));
		}
		if (step.startsWith("to-")) {
			Vector<string> words = step.split(" ");
			return response(words[1], parseHTTPMethod(words[0].slice(3, words[0].length)));
		}
		return step.startsWith("response ") ? response(step.sliceFrom(9), HTTPMethod.Get) : encoded(step);
	} catch (FormatError e) {
		return "refused";
	}
}

/// Sends one request as `options` say and prints the answer.
void send(string url, string options) {
	HTTPClientConfig config = HTTPClientConfig();
	HTTPHeaders headers = HTTPHeaders();
	for name in ["Authorization", "Cookie", "Referer", "Content-Type", "Content-Language", "X-Kept"] {
		headers.set(name, "1");
	}
	config.requestTimeoutMs = 700;
	if (options.contains("patient")) {
		config.requestTimeoutMs = null;
	}
	config.followInsecureRedirects = options.contains("insecure");
	config.resendBodyToOtherOrigin = options.contains("resend");
	config.maxRedirects = 3;
	if (Runtime.args().length > 4) {
		config.pinnedRootsDER = [X509Certificate.parsePEMBundle(File.readText(Runtime.arg(4)))[0].rawDER];
	}
	i64 start = Clock.monotonicMillis();
	try {
		HTTPResponse got = options.contains("post") ? HTTPClient(config).post(url, "body".toBytes(), headers) : HTTPClient(config).get(url, headers);
		Console.print(f"{got.statusCode} {got.bodyText()}");
	} catch (PlatformError e) {
		Console.print(f"{PlatformError.kindLabel(e.kind)}");
	} catch (IError e) {
		Console.print(e.message());
	}
	Console.print(Clock.monotonicMillis() - start < 2000 ? "in time" : "late");
}

/// What a request gets from a server that has already sent `answer`, and what is still there for the caller afterwards.
string over(HTTPMethod method, string answer, bool upgrades = false) {
	MemoryTransport transport = MemoryTransport.create();
	try {
		transport.injectIncoming(answer.toBytes());
		HTTPHeaders headers = HTTPHeaders();
		if (upgrades) {
			headers.set("Upgrade", "echo");
		}
		HTTPResponse got = HTTPClient.sendOverTransport(transport, method, "http://[::1]:8080/x?y", null, headers);
		MemoryRange<u8> rest = MemoryRange.allocate<u8>(16);
		i64 left = transport.read(rest);
		string line = string.fromBytes(transport.drainOutgoing()).split("\\r\\n")[0];
		return f"{line}; {got.statusCode} {got.bodyText()}; {string.fromBytes(rest.subrange(0, left))}";
	} catch (FormatError e) {
		return e.message();
	} finally {
		transport.close();
	}
}

/// Whether all of `size` bytes that came right after `answer` are still there for the caller.
bool leaves(HTTPMethod method, string answer, i64 size) {
	MemoryTransport transport = MemoryTransport.create();
	try {
		MemoryRange<u8> after = MemoryRange.allocate<u8>(size);
		for (i64 i = 0; i < size; i += 1) {
			after[i] = u8((i * 7 + i / 251) & 0xFF);
		}
		transport.injectIncoming(answer.toBytes());
		transport.injectIncoming(after);
		HTTPHeaders headers = HTTPHeaders();
		headers.set("Upgrade", "echo");
		HTTPClient.sendOverTransport(transport, method, "http://a/", null, headers);
		// One more, to see that there is nothing else.
		MemoryRange<u8> rest = MemoryRange.allocate<u8>(size + 1);
		i64 count = 0;
		while (true) {
			i64 got = transport.read(rest.sliceFrom(count));
			if (got <= 0) {
				return count == size && rest.subrange(0, count) == after;
			}
			count += got;
		}
		return false;
	} finally {
		transport.close();
	}
}

void handOver() {
	Vector<i64> sizes = [0, 1, 4096, 16384, 100000];
	for size in sizes {
		Console.print(leaves(HTTPMethod.Connect, "HTTP/1.1 200 OK\\r\\n\\r\\n", size));
		Console.print(leaves(HTTPMethod.Get, "HTTP/1.1 103 Early Hints\\r\\n\\r\\nHTTP/1.1 101 Switching Protocols\\r\\n\\r\\n", size));
	}
	string interim = "HTTP/1.1 103 Early Hints\\r\\n\\r\\n";
	Console.print(over(HTTPMethod.Connect, "HTTP/1.1 200 OK\\r\\nContent-Length: 5\\r\\n\\r\\nhello"));
	Console.print(over(HTTPMethod.Connect, "HTTP/1.1 403 No\\r\\nContent-Length: 2\\r\\n\\r\\nno"));
	Console.print(over(HTTPMethod.Get, "HTTP/1.1 101 Switching Protocols\\r\\n\\r\\nhello", true));
	Console.print(over(HTTPMethod.Get, "HTTP/1.1 101 Switching Protocols\\r\\n\\r\\nhello"));
	Console.print(over(HTTPMethod.Get, f"{interim.repeat(16)}HTTP/1.1 200 OK\\r\\nContent-Length: 2\\r\\n\\r\\nok"));
	Console.print(over(HTTPMethod.Get, f"{interim.repeat(17)}HTTP/1.1 200 OK\\r\\nContent-Length: 2\\r\\n\\r\\nok"));
	try {
		HTTPClient().send(HTTPMethod.Connect, "http://127.0.0.1:1/");
	} catch (PlatformError e) {
		Console.print(PlatformError.kindLabel(e.kind));
	}
}

/// Takes what it gets at once, like a TLS stream with room in its last record, but sends the end only when asked again. The server says first
/// that it goes on, and the rest only once it has everything.
class SlowEnd implements ITransport {
	private Vector<string> says = ["HTTP/1.1 100 Continue\\r\\n\\r\\n", "HTTP/1.1 200 OK\\r\\nContent-Length: 2\\r\\n\\r\\nok"];
	private i64 said = 0;
	private bool isOut = true;
	private bool closed = false;
	i64 got = 0;

	public i64 read(MemoryRange<u8> buffer) {
		return self.readBefore(buffer, null);
	}

	public i64? readDeadline() {
		return null;
	}

	public i64 readBefore(MemoryRange<u8> buffer, i64? deadlineNs) {
		if (self.said == 1 && !self.isOut) {
			throw FormatError("the server waits for the end of the request");
		}
		MemoryRange<u8> data = self.says[self.said].toBytes();
		buffer.copyRange(0, data, 0, data.length);
		self.said += 1;
		return data.length;
	}

	public i64 write(const MemoryRange<u8> data) {
		self.writeAll(data);
		return data.length;
	}

	public void writeAll(const MemoryRange<u8> data) {
		self.got += data.length;
		self.isOut = true;
	}

	public i64? writeDeadline() {
		return null;
	}

	public void writeAllBefore(const MemoryRange<u8> data, i64? deadlineNs) {
		self.writeAll(data);
	}

	public i64? readNow(MemoryRange<u8> buffer) { return self.readBefore(buffer, null); }
	public (i64, bool) writeNow(const MemoryRange<u8> data) { return self.writeUntilReadable(data, null); }
	public (i64, bool) writeUntilReadable(const MemoryRange<u8> data, i64? deadlineNs) {
		self.got += data.length;
		self.isOut = data.length == 0;
		return (data.length, self.isOut);
	}

	@realtime public bool isClosed { get => self.closed; }

	@closes @noThrow public void close() {
		self.closed = true;
	}
}

void slowEnd(i64 size) {
	SlowEnd transport = SlowEnd();
	try {
		HTTPResponse got = HTTPClient.sendOverTransport(transport, HTTPMethod.Post, "http://a/", MemoryRange.allocate<u8>(size));
		Console.print(f"{got.statusCode} {got.bodyText()} {transport.got >= size}");
	} catch (IError e) {
		Console.print(e.message());
	} finally {
		transport.close();
	}
}

string attempted(Function<string()> work) {
	try {
		return work();
	} catch (HTTPError e) {
		return f"status {e.statusCode}";
	} catch (FormatError e) {
		return "refused";
	}
}

/// The collection of headers by itself, and what a request says of its target.
void headers() {
	HTTPHeaders headers = HTTPHeaders();
	for (i64 round = 0; round < 2; round += 1) {
		headers.add("Connection", "keep-alive ,\\tUpGrade");
		headers.add("X-Tag", "one");
		headers.add("connection", "close");
		headers.add("x-tag", "two, three");
		Console.print(f"{headers.length} {headers.count("CONNECTION")} {string.join(headers.getAll("X-TAG"), "|")} {headers.lists("connection", "upgrade")} {headers.lists("Connection", "close")} {headers.lists("Connection", "clos")} {headers.lists("X-Tag", "")} {headers.lists("none", "a")}");
		headers.set("X-Tag", "four");
		headers.remove("absent");
		Vector<string> all = [];
		for each in headers.entries() {
			var (name, value) = each;
			all.push(f"{name}={value}");
		}
		Console.print(string.join(all, "|"));
		headers.remove("connection");
		Console.print(f"{headers.length} {headers["x-tag"] || "-"} {headers["connection"] || "-"}");
		headers.clear();
		Console.print(f"{headers.isEmpty} {headers["x-tag"] || "-"}");
	}
	for i in ["", "a b", "a:", "\\u{e9}", "a\\r\\nb"] {
		Console.print(attempted(() => { headers.set(i, "1"); return "taken"; }));
	}
	for i in ["a\\r\\nb: c", "a\\nb", "a\\u{0}", "a\\u{7f}", "a\\tb"] {
		Console.print(attempted(() => { headers.set("X", i); return "taken"; }));
	}
	Console.print(f"{headers.length} {headers["X"] || "-"}");
	i64 made = Runtime.allocationCount();
	i64 found = 0;
	for (i64 i = 0; i < 100; i += 1) {
		found += headers.has("X") && !headers.lists("X", "b") && headers.count("X") == 1 ? 1 : 0;
	}
	made = Runtime.allocationCount() - made;
	Console.print(f"{found} {made}");
	HTTPRequest request = HTTPRequest(HTTPMethod.Get, "/a%20b?x=1&y=%c3%a9+2&x=3&z");
	Console.print(f"{request.path} {request.query("x") || "-"} {request.query("y") || "-"} [{request.query("z") || "-"}] {request.query("w") || "-"}");
	request.target = "/c?x=%zz";
	Console.print(f"{request.path} {attempted(() => request.query("x") || "-")}");
	Console.print(HTTPRequest(HTTPMethod.Get, "*").query("x") || "-");
}

void main() {
	if (Runtime.arg(1) == "headers") {
		headers();
		return;
	}
	if (Runtime.arg(1) == "slow end") {
		slowEnd(20000);
		return;
	}
	if (Runtime.arg(1) == "hand over") {
		handOver();
		return;
	}
	if (Runtime.arg(1) == "send") {
		send(Runtime.arg(2), Runtime.arg(3));
		return;
	}
	for (i64 i = 1; i < Runtime.args().length; i += 1) {
		Console.print(attempt(Runtime.arg(i)));
	}
}
"""

REQUESTS = {
    b"GET / HTTP/1.1\r\nHost: a\r\nX: 1\r\n\r\n": "GET / 1 ",
    b"GET / HTTP/1.0\r\n\r\n": "GET / - ",
    b"GET / HTTP/1.1\r\n\r\n": "refused",
    b"GET / HTTP/1.1\r\nHost: a\r\nHost: a\r\n\r\n": "refused",
    b"GET / HTTP/1.0\r\nHost: a\r\nHost: b\r\n\r\n": "refused",
    b"POST / HTTP/1.1\r\nHost: a\r\nContent-Length: 2\r\n\r\nab": "POST / - ab",
    b"POST / HTTP/1.1\r\nHost: a\r\nContent-Length: 2\r\n\r\nabGET /": "refused",
    b"GET / HTTP/1.1\r\nHost: a\r\n\r\nGET /": "refused",
    b"POST / HTTP/1.1\r\nHost: a\r\nTransfer-Encoding: chunked\r\n\r\n2\r\nab\r\n0\r\n\r\n": "POST / - ab",
    b"POST / HTTP/1.1\r\nHost: a\r\nTransfer-Encoding: chunked\r\n\r\n2\r\nab\r\n0\r\n\r\nX": "refused",
    b"POST / HTTP/1.1\r\nHost: a\r\nTransfer-Encoding: chunked\r\n\r\n2\r\nabX\n0\r\n\r\n": "refused",
    b"POST / HTTP/1.0\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n": "refused",
    # RFC 9112, 5.2: a server refuses a line that goes on in the next one, or joins them.
    b"GET / HTTP/1.1\r\nHost: a\r\nX: 1\r\n 2\r\n\r\n": "refused",
    # A name with a byte beyond ASCII is no name, and a value may have one.
    b"GET / HTTP/1.1\r\nHost: a\r\nX\xe9: 1\r\n\r\n": "refused",
    b"GET / HTTP/1.1\r\nHost: a\r\nX: caf\xe9\r\n\r\n": "GET / caf\ufffd ",
    b"GET / HTTP/1.1\r\nHost: a\r\nX: 1\nY: 2\r\n\r\n": "refused",
}
RESPONSES = {
    b"HTTP/1.1 200 OK\r\nX: 1\r\n  2\r\n\t3 \r\nY: 4\r\n\r\n": "200 OK 1 2 3 ",
    b"HTTP/1.1 200 OK\r\n X: 1\r\n\r\n": "refused",
    b"HTTP/1.1 200\r\n\r\nto the end": "200 OK - to the end",
    b"HTTP/1.1 200 OK\r\nContent-Length: 1\r\n\r\nab": "refused",
    b"HTTP/1.1 200 OK\r\nContent-Length: 1\r\nContent-Length: 2\r\n\r\nab": "refused",
    b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nContent-Length: 2\r\n\r\nab": "refused",
    b"HTTP/1.1 200 OK\r\nContent-Length: 2, 2\r\n\r\nab": "refused",
    b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n": "refused",
    b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\na\xff": "200 OK - a\ufffd",
    b"HTTP/1.1 99 OK\r\n\r\n": "refused",
    b"HTTP/1.1 2000 OK\r\n\r\n": "refused",
}
# What was asked decides how an answer goes on (RFC 9112, 6.3).
ANSWERS = {
    ("HEAD", b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\n"): "200 OK - ",
    ("HEAD", b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"): "200 OK - ",
    ("HEAD", b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nhello"): "refused",
    ("GET", b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\n"): "refused",
    ("GET", b"HTTP/1.1 304 Not Modified\r\nContent-Length: 5\r\n\r\n"): "304 Not Modified - ",
    ("GET", b"HTTP/1.1 304 Not Modified\r\nContent-Length: 5\r\n\r\nhello"): "refused",
    ("GET", b"HTTP/1.1 204 No Content\r\n\r\n"): "204 No Content - ",
    ("GET", b"HTTP/1.1 204 No Content\r\n\r\nhello"): "refused",
    ("GET", b"HTTP/1.1 100 Continue\r\n\r\n"): "100 Continue - ",
    ("CONNECT", b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\n"): "200 OK - ",
    ("CONNECT", b"HTTP/1.1 403 No\r\nContent-Length: 5\r\n\r\nhello"): "403 No - hello",
}
ENCODED = {
    "encode 204": "HTTP/1.1 204 No Content||",
    "encode 204 body": "refused",
    "encode 204 Content-Length=0": "refused",
    "encode 304 Content-Length=9": "HTTP/1.1 304 Not Modified|Content-Length: 9||",
    "encode 304": "HTTP/1.1 304 Not Modified||",
    "encode 304 body": "refused",
    "encode 200": "HTTP/1.1 200 OK|Content-Length: 0||",
    "encode 200 body": "HTTP/1.1 200 OK|Content-Length: 4||body",
    "encode 200 body to-head": "HTTP/1.1 200 OK|Content-Length: 4||",
    "encode 200 Content-Length=9 to-head": "HTTP/1.1 200 OK|Content-Length: 9||",
    "encode 200 Content-Length=9 body": "refused",
    "encode 200 Content-Length=4 body": "HTTP/1.1 200 OK|Content-Length: 4||body",
    "encode 200 Content-Length=4 Content-Length=4 body": "refused",
    "encode POST Transfer-Encoding=chunked body": "refused",
    "encode POST Transfer-Encoding=gzip in-chunks body": "refused",
    "encode POST Transfer-Encoding=chunked in-chunks body": "POST / HTTP/1.1|Transfer-Encoding: chunked||4|body|0||",
    "encode POST Content-Length=4 in-chunks body": "POST / HTTP/1.1|Transfer-Encoding: chunked||4|body|0||",
    "encode TRACE body": "refused",
    "encode TRACE": "TRACE / HTTP/1.1||",
}


# A browser asks a server first whether a page of another one may send a request and read the answer. Nobody else needs these lines.
ALLOWS = "Access-Control-Allow-Origin: *|Access-Control-Allow-Headers: *, Authorization|"


class Server:
    """Answers `/name` from `answers` and remembers what came."""

    def __init__(self, tls: ssl.SSLContext | None = None) -> None:
        self.tls = tls
        self.answers: dict[str, str] = {}
        self.got: list[tuple[str, dict[str, str], bytes]] = []
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        threading.Thread(target=self.run, daemon=True).start()

    def run(self) -> None:
        with contextlib.suppress(OSError):
            while True:
                connection, _ = self.listener.accept()
                with contextlib.suppress(OSError), connection:
                    if self.tls is None:
                        self.answer(connection)
                        connection.shutdown(socket.SHUT_WR)
                        continue
                    with self.tls.wrap_socket(connection, server_side=True) as secured:
                        self.answer(secured)
                        secured.unwrap()

    def answer(self, connection: socket.socket) -> None:
        stream = connection.makefile("rb")
        line = stream.readline().decode()
        headers = {}
        while (header := stream.readline().decode().strip()):
            name, value = header.split(": ", 1)
            headers[name.lower()] = value
        body = stream.read(int(headers.get("content-length", 0)))
        if line.startswith("OPTIONS"):
            connection.sendall(f"HTTP/1.1 204 No Content|{ALLOWS}|".replace("|", "\r\n").encode())
            return
        self.got.append((line.strip(), headers, body))
        answer = self.answers[line.split()[1]]
        if answer == "drips":
            connection.sendall(f"HTTP/1.1 200 OK|{ALLOWS}|".replace("|", "\r\n").encode())
            for _ in range(60):
                connection.sendall(b".")
                time.sleep(0.1)
            return
        connection.sendall(answer.replace("|", "\r\n").encode())


class TestHttp(LimitsTestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.program = cls.build("HttpCases", PROGRAM)

    def lines(self, *arguments: str) -> list[str]:
        done = subprocess.run([self.program, *arguments], capture_output=True, text=True, timeout=KILL_AFTER, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.removesuffix("\n").split("\n")

    def test_messages_that_are_read(self) -> None:
        for kind, cases in (("request", REQUESTS), ("response", RESPONSES)):
            got = self.lines(*(f"{kind} {raw.hex()}" for raw in cases))
            self.assertEqual(dict(zip(cases, got, strict=True)), cases)

    def test_headers_and_the_target_of_a_request(self) -> None:
        once = ["4 2 one|two, three true true false false false",
                "Connection=keep-alive ,\tUpGrade|connection=close|X-Tag=four", "1 four -", "true -"]
        self.assertEqual(self.lines("headers"), [
            *once, *once, *["refused"] * 5, *["refused"] * 4, "taken", "1 a\tb", "100 0",
            "/a%20b 1 \xe9 2 [] -", "/c status 400", "-"])

    def test_answers_without_a_body(self) -> None:
        got = self.lines(*(f"to-{method} {raw.hex()}" for method, raw in ANSWERS))
        self.assertEqual(dict(zip(ANSWERS, got, strict=True)), ANSWERS)

    def test_the_end_of_a_request_is_sent_before_the_answer_is_awaited(self) -> None:
        self.assertEqual(self.lines("slow end"), ["200 ok true"])

    def test_messages_that_are_written(self) -> None:
        self.assertEqual(dict(zip(ENCODED, self.lines(*ENCODED), strict=True)), ENCODED)

    def test_a_connection_that_becomes_something_else_loses_nothing(self) -> None:
        self.assertEqual(self.lines("hand over"), ["true"] * 10 + [
            "CONNECT [::1]:8080 HTTP/1.1; 200 ; hello", "CONNECT [::1]:8080 HTTP/1.1; 403 no; ", "GET /x?y HTTP/1.1; 101 ; hello",
            "the HTTP server switched protocols without being asked", "GET /x?y HTTP/1.1; 200 ok; ",
            "exceeded maximum HTTP 1xx interim responses", "unsupported"])

    @contextlib.contextmanager
    def servers(self, *tls: ssl.SSLContext | None) -> Iterator[list[Server]]:
        servers = [Server(each) for each in tls]
        try:
            yield servers
        finally:
            for each in servers:
                each.listener.close()

    def test_redirects_to_the_same_server(self) -> None:
        with self.servers(None) as (server,):
            server.answers = {
                "/303": "HTTP/1.1 303 See Other|Location: /end||", "/302": "HTTP/1.1 302 Found|Location: end||",
                "/307": "HTTP/1.1 307 Temporary Redirect|Location: /end||", "/end": "HTTP/1.1 200 OK||done",
                "/loop": "HTTP/1.1 301 Moved Permanently|Location: /loop||",
            }
            url = f"http://127.0.0.1:{server.port}"
            for path, method, body in (("/303", "GET", b""), ("/302", "GET", b""), ("/307", "POST", b"body")):
                server.got.clear()
                self.assertEqual(self.lines("send", url + path, "post patient"), ["200 done", "in time"])
                line, headers, sent = server.got[-1]
                self.assertEqual((line, sent), (f"{method} /end HTTP/1.1", body))
                self.assertEqual({"content-type", "content-language"} <= set(headers), method == "POST")
                self.assertTrue({"authorization", "cookie", "referer", "x-kept"} <= set(headers))
            server.got.clear()
            self.assertEqual(self.lines("send", url + "/loop", "get patient")[0], "exceeded maximum HTTP redirect limit (3)")
            self.assertEqual(len(server.got), 4)

    def test_redirects_to_another_server(self) -> None:
        with self.servers(None, None) as (first, second):
            first.answers = {f"/{code}": f"HTTP/1.1 {code} Moved|Location: http://127.0.0.1:{second.port}/end||" for code in (302, 307, 308)}
            second.answers = {"/end": "HTTP/1.1 200 OK||done"}
            url = f"http://127.0.0.1:{first.port}"
            for path in ("/307", "/308"):
                self.assertEqual(self.lines("send", url + path, "post patient"), ["permission denied", "in time"])
            self.assertEqual(second.got, [])
            for path, options, body in (("/302", "post", b""), ("/307", "get", b""), ("/307", "post resend", b"body")):
                self.assertEqual(self.lines("send", url + path, f"{options} patient"), ["200 done", "in time"])
                _, headers, sent = second.got[-1]
                self.assertEqual(sent, body)
                self.assertIn("x-kept", headers)
                self.assertFalse({"authorization", "cookie", "referer"} & set(headers))

    def test_a_redirect_out_of_https_is_refused(self) -> None:
        openssl = _find_openssl3()
        if openssl is None:
            self.skipTest("needs OpenSSL 3 to make a certificate")
        pki = _generate_tls_pki(openssl, self.tmp / "pki")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(pki["leaf_ec_chain"], pki["leaf_ec_key"])
        with self.servers(context, None) as (secure, plain):
            secure.answers = {"/": f"HTTP/1.1 302 Found|Location: http://127.0.0.1:{plain.port}/end||"}
            plain.answers = {"/end": "HTTP/1.1 200 OK||done"}
            url, root = f"https://localhost:{secure.port}/", str(pki["root_ec"])
            self.assertEqual(self.lines("send", url, "get patient", root), ["permission denied", "in time"])
            self.assertEqual(plain.got, [])
            self.assertEqual(self.lines("send", url, "get patient insecure", root), ["200 done", "in time"])

    def test_one_limit_holds_for_the_whole_request(self) -> None:
        with self.servers(None) as (server,):
            server.answers = {"/": "drips"}
            self.assertEqual(self.lines("send", f"http://127.0.0.1:{server.port}/", "get"), ["timed out", "in time"])


if __name__ == "__main__":
    unittest.main()
