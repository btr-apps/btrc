"""The page in which a browser runs a program for the web: Chrome and Safari both open it.

Every program for the web brings its page with it, from spec/targets/web.btrd. A script of ours before that gives the program its
arguments, and takes what it writes and its exit status. A small server gives the page to the browser and gets the result. It sends
the headers with which a browser isolates a page, because a program with threads runs in no other one.
"""

from __future__ import annotations

import http.server
import json
import struct
import threading
from collections.abc import Callable
from pathlib import Path

from tests import web_chrome

from . import Streams

# Each piece of output has a head: the number of its file, and its length.
OURS = """<script>globalThis.btrc = (() => { const output = []; return {
	arguments: ARGUMENTS,
	write: (file, piece) => output.push(new Uint32Array([file, piece.length]), piece),
	ended: (status) => fetch(`done?${status}`, { method: "POST", body: new Blob(output) }),
}; })();</script>"""


class Page:
    """Serves one program to a browser of this computer, and waits for its result."""

    def __init__(self, program: Path, arguments: list[str]):
        self.exit, self.output, self.ended = 0, b"", threading.Event()
        data = program.read_bytes()
        ours = OURS.replace("ARGUMENTS", json.dumps(arguments).replace("</", "<\\/"))
        page = web_chrome.page_of(data).decode().replace("<script", f"{ours}<script", 1)
        parts = {"/": ("text/html; charset=utf-8", page.encode()), "/program.wasm": ("application/wasm", data)}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(own) -> None:
                kind, data = parts.get(own.path, ("text/plain", b""))
                own.answer(200 if own.path in parts else 404, kind, data)

            def do_POST(own) -> None:
                self.output = own.rfile.read(int(own.headers["Content-Length"]))
                self.exit = int(own.path.partition("?")[2])
                own.answer(200, "text/plain", b"")
                self.ended.set()

            def answer(own, code: int, kind: str, data: bytes) -> None:
                own.send_response(code)
                own.send_header("Content-Type", kind)
                own.send_header("Content-Length", str(len(data)))
                own.send_header("Cache-Control", "no-store")
                own.send_header("Cross-Origin-Opener-Policy", "same-origin")
                own.send_header("Cross-Origin-Embedder-Policy", "require-corp")
                own.end_headers()
                own.wfile.write(data)

            def log_message(self, *_given) -> None:
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def __enter__(self) -> Page:
        return self

    def __exit__(self, *_error) -> None:
        self.server.shutdown()
        self.server.server_close()

    def result(self, timeout: float, streams: Streams, wrong: Callable[[], str]) -> int:
        """The exit status. `wrong` tells what the browser says if there's none in time."""
        if not self.ended.wait(timeout):
            raise TimeoutError(wrong())
        at = 0
        while at < len(self.output):
            file, length = struct.unpack_from("<II", self.output, at)
            streams.write(self.output[at + 8:at + 8 + length], errors=file == 2)
            at += 8 + length
        return self.exit
