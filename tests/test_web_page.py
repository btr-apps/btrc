"""What a page does for a program, in Chrome without a window."""

from __future__ import annotations

import http.server
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "engine" / "python"), str(ROOT / "tests")]

from tests import real_headers, web_chrome  # noqa: E402
from tests.devices import Streams, device, run_on  # noqa: E402
from tests.devices.page import Page  # noqa: E402
from manifests import manifest  # noqa: E402


def section(number: int, *items: bytes) -> bytes:
    """A section of a small WebAssembly file."""
    inside = bytes([len(items)]) + b"".join(items)
    return bytes([number, len(inside)]) + inside


def name(text: str) -> bytes:
    return bytes([len(text)]) + text.encode()


class Answers(http.server.BaseHTTPRequestHandler):
    """A server that lets the pages of other servers read its answers."""

    protocol_version = "HTTP/1.1"

    def answer(self, status: int, body: bytes, **more: str) -> None:
        self.send_response(status)
        for name, value in {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "*", "Access-Control-Expose-Headers": "*",
                            "X-Answer": "42", "Content-Length": str(len(body)), **more}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:
        self.answer(200, b"")

    def do_GET(self) -> None:
        if self.path == "/late":
            time.sleep(2)
        if self.path == "/drips":
            self.send_response(200)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.close_connection = True
            for _ in range(60):
                self.wfile.write(b".")
                time.sleep(0.1)
        elif self.path == "/moved":
            self.answer(302, b"", Location="/asked")
        elif self.path == "/missing":
            self.answer(404, b"nothing")
        else:
            self.answer(200, bytes(range(256)) if self.path == "/bytes" else f"asked {self.headers.get('X-Asked')}".encode())

    def do_POST(self) -> None:
        size = int(self.headers["Content-Length"])
        if self.path == "/refused":
            # An answer before the body is read, and then nobody reads it.
            self.answer(413, b"too large", Connection="close")
            self.close_connection = True
            return
        if self.path == "/interim":
            self.send_response_only(103)
            self.send_header("Link", "</a>; rel=preload")
            self.end_headers()
        body = self.rfile.read(size)
        self.answer(200, f"{len(body)} {sum(body)}".encode())

    def log_message(self, *_words) -> None:
        pass


REQUESTS = """import Library.Net.{HTTP, HTTPClient, HTTPFraming};

void show(string name, Function<HTTPResponse()> send) {
	try {
		HTTPResponse got = send();
		Console.print(f"{name}: {got.statusCode} {got.reasonPhrase}, {got.headers.get("X-Answer") || "none"}, {name == "bytes" ? f"{got.body.length} {got.body[255]}" : got.bodyText()}");
	} catch (PlatformError error) {
		Console.print(f"{name}: {error.kind}");
	} catch (IError error) {
		Console.print(f"{name}: {error.message()}");
	}
}

void main(Vector<string> args) {
	string server = args[1];
	HTTPClient client = HTTPClient();
	show("get", () => {
		HTTPHeaders headers = HTTPHeaders();
		headers.set("X-Asked", "yes");
		return client.get(f"{server}/", headers);
	});
	MemoryRange<u8> body = MemoryRange.allocate<u8>(300000);
	body.fill(7);
	show("post", () => client.send(HTTPMethod.Post, f"{server}/", body.clone()));
	show("bytes", () => client.get(f"{server}/bytes"));
	show("missing", () => client.get(f"{server}/missing"));
	show("moved", () => client.get(f"{server}/moved"));
	show("closed", () => client.get("http://127.0.0.1:1/"));
	HTTPClientConfig late = HTTPClientConfig();
	late.requestTimeoutMs = 300;
	show("late", () => HTTPClient(late).get(f"{server}/late"));
	show("drips", () => HTTPClient(late).get(f"{server}/drips"));
	show("interim", () => client.send(HTTPMethod.Post, f"{server}/interim", body.clone()));
	show("refused", () => client.send(HTTPMethod.Post, f"{server}/refused", MemoryRange.allocate<u8>(50000000)));
	HTTPClientConfig stays = HTTPClientConfig();
	stays.followRedirects = false;
	show("stays", () => HTTPClient(stays).get(f"{server}/"));
	HTTPClientConfig small = HTTPClientConfig();
	small.maxBodyBytes = 100;
	show("small", () => HTTPClient(small).get(f"{server}/bytes"));
}
"""

# Eight threads that each keep 100 blocks of 300,000 bytes, and look at them at the end.
KEEPS = """import Library.Core.Concurrency.Task;
import Library.Core.Time.Clock;

i64 wrongBlocks(i64 task) {
	Vector<MemoryRange<u8>> blocks = [];
	for (i64 index = 0; index < 100; index += 1) {
		MemoryRange<u8> block = MemoryRange.allocate<u8>(300000);
		block.fill(u8(task * 20 + index % 20 + 1));
		blocks.push(block);
		Clock.sleepMillis(1);
	}
	i64 wrong = 0;
	for (i64 index = 0; index < 100; index += 1) {
		u8 wanted = u8(task * 20 + index % 20 + 1);
		bool isRight = true;
		for value in blocks[index] { isRight = isRight && value == wanted; }
		if (!isRight) { wrong += 1; }
	}
	return wrong;
}

void main() {
	Vector<Task<i64>> running = [];
	for (i64 task = 0; task < 8; task += 1) {
		i64 own = task;
		running.push(spawn(() => wrongBlocks(own)));
	}
	i64 wrong = 0;
	for each in running { wrong += each.join(); }
	Console.print(f"{wrong} wrong");
}
"""

# A script of the page that takes memory for itself, one page at a time, for as long as the program runs, and writes in it.
TAKES = """const Made = WebAssembly.Memory, own = [];
let made;
WebAssembly.Memory = function (asked) {
	made = new Made(asked);
	setInterval(() => {
		if (own.length < 1000) {
			const at = made.grow(1) * 65536;
			new Uint8Array(made.buffer, at, 65536).fill(170);
			own.push(at);
		}
	}, 1);
	return made;
};
const taken = () => [own.length, own.filter((at) => new Uint8Array(made.buffer, at, 65536).some((byte) => byte !== 170)).length,
	own.filter((at, index) => index > 0 && at > own[index - 1] + 65536).length];
"""


class ChromeTest(unittest.TestCase):
    """Builds programs for the web and opens them in Chrome."""

    def setUp(self):
        if why := device("chrome-one-thread").missing():
            real_headers.not_tested(f"{self.id()}: {why}")
            self.skipTest(why)
        holder = tempfile.TemporaryDirectory(prefix="btrc-web-")
        self.addCleanup(holder.cleanup)
        self.folder = Path(holder.name)

    def program(self, title: str, source: str, *libraries: str) -> Path:
        package = self.folder / title
        package.mkdir()
        (package / "btrc.toml").write_text(manifest(title, "Library.Core", *libraries))
        (package / "Main.btrc").write_text(source)
        return device("chrome-one-thread").built(package)

    def open(self, program: Path, lines: int = 0) -> web_chrome.Chrome:
        folder = program.parent / "page"
        web_chrome.write_page(program, folder)
        server = web_chrome.Server(folder)
        self.addCleanup(server.close)
        chrome = web_chrome.Chrome(seconds=240)
        self.addCleanup(chrome.close)
        chrome.open(server.url)
        chrome.wait_lines(lines)
        return chrome


class WebPageTest(ChromeTest):
    def test_random_bytes_come_from_the_browser_and_an_error_there_reaches_the_program(self):
        program = self.program("Random", """import Library.Crypto.{KeyPair, NISTCurve, SystemRandom};

void main() {
	MemoryRange<u8> first = SystemRandom.bytes(32);
	MemoryRange<u8> second = SystemRandom.bytes(32);
	MemoryRange<u8> none = MemoryRange.allocate<u8>(32);
	Console.print(first != second && first != none && second != none);
	MemoryRange<u8> many = SystemRandom.bytes(100000);
	// Each part of 65,536 bytes is another call of the browser, so the end is looked at by itself.
	Console.print(many.sliceFrom(99968) != none && many.subrange(65536, 32) != none && many.subrange(65504, 32) != none);
	Map<string, i64> seeded = { "a": 1 };
	Console.print(seeded["a"] || 0);
	KeyPair key = NISTCurve.p256().generateKeyPair();
	Console.print(key.publicKey.length);
}
""", "Library.Crypto")
        chrome = self.open(program, lines=4)
        self.assertEqual((chrome.lines, chrome.errors), (["true", "true", "1", "65"], []), chrome.told())

        # The same program in a page whose browser refuses.
        page = program.parent / "page/index.html"
        page.write_text(page.read_text().replace(
            "'use strict';", "'use strict'; Crypto.prototype.getRandomValues = () => { throw new Error('refused'); };", 1))
        chrome.lines.clear()
        chrome.open(chrome.ask("location.href"))
        chrome.wait_lines(1)
        self.assertEqual(chrome.lines, [])
        self.assertIn("refused", " ".join(chrome.errors))

    def test_a_thread_waits_for_the_answer_to_an_http_request(self):
        package = self.folder / "Requests"
        package.mkdir()
        (package / "btrc.toml").write_text(manifest("Requests", "Library.Core", "Library.Net"))
        (package / "Main.btrc").write_text(REQUESTS)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answers)
        server.handle_error = lambda *_: None  # a page that has waited long enough closes its connection
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        address = f"http://127.0.0.1:{server.server_address[1]}"
        self.assertEqual(run_on("chrome", package, [address], timeout=240).output.splitlines(), [
            "get: 200 OK, 42, asked yes", "post: 200 OK, 42, 300000 2100000", "bytes: 200 OK, 42, 256 255", "missing: 404 Not Found, 42, nothing",
            "moved: 200 OK, 42, asked None", "closed: ErrorKind.Other", "late: ErrorKind.TimedOut", "drips: ErrorKind.TimedOut",
            "interim: 200 OK, 42, 300000 2100000", "refused: 413 Content Too Large, 42, too large", "stays: ErrorKind.Unsupported",
            "small: HTTP body exceeds the limit of 100 bytes"])
        self.assertEqual(set(run_on("chrome-one-thread", package, [address], timeout=240).output.splitlines()),
                         {f"{name}: ErrorKind.Unsupported" for name in ("get", "post", "bytes", "missing", "moved", "closed", "late", "drips", "interim", "refused", "stays", "small")})

    def test_memory_that_a_script_of_the_page_takes_is_in_no_block(self):
        package = self.folder / "Keeps"
        package.mkdir()
        (package / "btrc.toml").write_text(manifest("Keeps", "Library.Core"))
        (package / "Main.btrc").write_text(KEEPS)
        program = device("chrome").built(package)
        with (Page(program, [], self.folder, memory=1 << 30) as page, web_chrome.Chrome(seconds=300) as chrome,
              tempfile.TemporaryFile() as output):
            chrome.send("Page.addScriptToEvaluateOnNewDocument", source=TAKES)
            chrome.open(page.url)
            status = page.result(240, Streams(0, output, output), chrome.told)
            output.seek(0)
            self.assertEqual((status, output.read()), (0, b"0 wrong\n"), chrome.told())
            taken, changed, apart = chrome.ask("taken()")
            self.assertGreater(taken, 10)
            self.assertEqual(changed, 0)
            self.assertGreater(apart, 5)  # the program got memory between two of the script's

    def test_a_program_ends_before_main_with_the_name_of_a_function_that_nobody_has(self):
        page = web_chrome.page_of(self.program("Page", 'void main() { Console.print("ran"); }\n').read_bytes())
        nothing = b"\x60\x00\x00"  # a function type without parameters and results
        module = b"\0asm\1\0\0\0" + section(1, nothing) + section(2, name("nobody") + name("missingFunction") + b"\0\0") \
            + section(3, b"\0") + section(5, b"\0\1") \
            + section(7, name("memory") + b"\2\0", name("_start") + b"\0\1") + section(10, b"\4\0\x10\0\x0b")
        folder = self.folder / "Lonely"
        folder.mkdir()
        (folder / "program.wasm").write_bytes(module)
        (folder / "index.html").write_bytes(page)
        server = web_chrome.Server(folder)
        self.addCleanup(server.close)
        with web_chrome.Chrome(seconds=240) as chrome:
            chrome.open(server.url)
            chrome.wait_lines(1)
            told = " ".join(chrome.errors)
            self.assertIn("missingFunction", told)
            self.assertIn("nobody", told)


if __name__ == "__main__":
    unittest.main()
