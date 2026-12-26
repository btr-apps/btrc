"""No error text of Library.Net has the user part or the query of a URL in it, or the value of a header: programs write such texts into logs.

nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest test_net_error_texts
"""

from __future__ import annotations

import contextlib
import socket
import subprocess
import threading
from typing import Iterator

from test_net_limits import KILL_AFTER, LimitsTestCase

SECRET = "qz7hunter"  # In place of each § below.

PROGRAM = """import Library.Core.Memory.Runtime;
import Library.Net.{HTTP, HTTPClient, HTTPFraming, URL, WebSocket};
import Library.System.Terminal;

/// The error of doing what `kind` says with `text`, in one line.
string errorOf(string kind, string text) {
	HTTPClientConfig config = HTTPClientConfig();
	config.requestTimeoutMs = 2000;
	try {
		switch (kind) {
			case "url": URL.parse(text);
			case "get": HTTPClient(config).get(text);
			case "connect": HTTPClient(config).send(HTTPMethod.Connect, text);
			case "socket": HTTPClient(config).webSocket(text, (sender) => WebSocketListener((message) => {}, (code, reason) => {}));
			case "request": HTTPCodec.decodeRequest(text.toBytes());
			case "response": HTTPCodec.decodeResponse(text.toBytes());
			case "name": HTTPHeaders().add(text, "value");
			case "value": HTTPHeaders().add("Authorization", text);
			default: return "no such kind";
		}
		return "no error";
	} catch (IError error) {
		return error.message();
	}
}

void main() {
	for (i64 i = 1; i + 1 < Runtime.args().length; i += 2) {
		Console.print(errorOf(Runtime.arg(i), Runtime.arg(i + 1)).replace("\\n", " "));
	}
}
"""

URLS = ("https://user:§/x@host/", "https://user:§?x@host/", "https://user:§#x@host/", "https://user:§@x@host/", "https://user:§\\x@host/", "https://a:§:b/", "https://§<b/", "https://§%zz/",
        "https://[§]/", "https://§[/", "https://[::1]:§/", "https://host:§/", "§@host:80", "§_:x@host", "https://host/ §", "https://host/?key=§\t")
CLIENT_URLS = ("ftp://user:§@host/?§", "§:x@host", "https:user:§@host/?§", "https:///§?§", "https://user:§@host:0/?§")
MESSAGES = ("GET /?key=§", "GET /?key=§ HTTP/1.1 x", "§ / HTTP/1.1", "GET / §", "GET / HTTP/§", "GET / HTTP/1.1\r\nAuthorization §", "GET / HTTP/1.1\r\n: §",
            "GET / HTTP/1.1\r\nAuthorization Basic §:x", "GET / HTTP/1.1\r\nAuthorization : §", "GET / HTTP/1.1\r\nHost: a\r\nContent-Length: §",
            "GET / HTTP/1.1\r\nHost: a\r\nTransfer-Encoding: §", "POST / HTTP/1.1\r\nHost: a\r\nTransfer-Encoding: chunked\r\n\r\n§")
ANSWERS = ("§", "§ 200 OK", "HTTP/1.1 §", "HTTP/1.1 200 OK\r\nSet-Cookie §", "HTTP/1.1 200 OK\r\nSet-Cookie §:x", "HTTP/1.1 200 OK\r\nContent-Length: §",
           "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n§")


class TestErrorTexts(LimitsTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.program = cls.build("Texts", PROGRAM)

    def errors(self, *asked: tuple[str, str]) -> list[str]:
        words = [word.replace("§", SECRET) if at else word for pair in asked for at, word in enumerate(pair)]
        ran = subprocess.run([self.program, *words], capture_output=True, text=True, timeout=KILL_AFTER * 3)
        self.assertEqual((ran.returncode, ran.stderr), (0, ""))
        said = ran.stdout.splitlines()
        self.assertEqual(len(said), len(asked))
        for pair, text in zip(asked, said, strict=True):
            with self.subTest(pair):
                self.assertNotIn(SECRET[:3], text)
                self.assertNotIn(text, ("", "no error", "no such kind"))
        return said

    def test_of_a_text_that_cant_be_read(self) -> None:
        self.errors(*(("url", url) for url in URLS), *(("get", url) for url in CLIENT_URLS), ("connect", "https://user:§@host/?§"), ("socket", "http://user:§@host/?§"),
                    *(("request", f"{each}\r\n\r\n") for each in MESSAGES), *(("response", f"{each}\r\n\r\n") for each in ANSWERS),
                    ("name", "Authorization §"), ("value", "§\r\nx"))

    def test_of_a_server_that_gives_no_answer(self) -> None:
        """An error that has always named the server still does, with the path."""
        with self.server(b"") as closes, self.server(None) as waits, self.server(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n") as refuses:
            urls = [("get", "http", closes), ("get", "https", closes), ("get", "http", waits), ("socket", "ws", closes), ("socket", "ws", refuses), ("socket", "ws", waits), ("connect", "http", closes)]
            said = self.errors(*((kind, f"{scheme}://user:§@localhost:{port}/path?key=§#§") for kind, scheme, port in urls))
        self.assertEqual(said[4], f"HTTPClient.webSocket 'http://localhost:{refuses}/path': the server answered with status 403")
        self.assertIn(f"HTTPClient.send 'http://localhost:{closes}/path': ", said[6])

    @contextlib.contextmanager
    def server(self, answer: bytes | None) -> Iterator[int]:
        """The port of a server that reads a request and gives this answer, or none and stays."""
        over = threading.Event()

        def serve() -> None:
            with contextlib.suppress(OSError):
                while not over.is_set():
                    conn, _ = listener.accept()
                    kept.append(conn)
                    if answer is not None:
                        conn.recv(65536)
                        conn.sendall(answer)
                        conn.close()

        kept: list[socket.socket] = []
        with socket.create_server(("localhost", 0)) as listener:
            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            try:
                yield listener.getsockname()[1]
            finally:
                over.set()
                for conn in kept:
                    conn.close()
