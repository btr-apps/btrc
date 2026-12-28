"""What a page does for a program, in Chrome without a window."""

from __future__ import annotations

import functools
import http.server
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "engine" / "python"), str(ROOT / "tests")]

from btrc.build import build  # noqa: E402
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


READER = """import Library.Core.Bytes.ByteStream;
import Library.System.{App, File};

void show(string name, Function<string()> does) {
	try {
		Console.print(f"{name}: {does()}");
	} catch (PlatformError error) {
		Console.print(f"{name}: {error.kind}, {error.message()}");
	}
}

i64 sumOf(MemoryRange<u8> bytes) {
	i64 sum = 0;
	for each in bytes {
		sum = (sum * 31 + i64(each)) % 1000003;
	}
	return sum;
}

string streamed(string name) {
	MemoryRange<u8> buffer = MemoryRange.allocate<u8>(700001);
	i64 all = 0;
	i64 sum = 0;
	IByteStream stream = App.file(name).openRead();
	try {
		i64 count = stream.read(buffer);
		while (count > 0) {
			all += count;
			for (i64 i = 0; i < count; i += 1) {
				sum = (sum * 31 + i64(buffer[i])) % 1000003;
			}
			count = stream.read(buffer);
		}
	} finally {
		stream.close();
	}
	return f"{all} bytes, {sum}";
}

void main() {
	string textFile = "help/first 100%?.txt";
	string songFile = "song.bin";
	string missingFile = "help/none.txt";
	show("text", () => App.file(textFile).readText());
	show("whole", () => f"{sumOf(App.file(songFile).readBytes())}");
	show("streamed", () => streamed("song.bin"));
	show("empty", () => streamed("help/empty.txt"));
	show("path", () => App.file(songFile).path || "none");
	show("missing", () => App.file(missingFile).readText());
	show("folder", () => File.readText("/etc/none.txt"));
}
"""


WAITING = """import Library.Core.Concurrency.{MainQueue, MainReceivers, Mutex, Task};
import Library.Core.Time.Clock;

class Kept implements IKeptByProgram {}

void main() {
	MainThread.keep(Kept());
	Mutex<string> given = Mutex<string>("");
	CondVar changed = CondVar();
	VoidTask first = spawn(() => {
		Console.print("first begins");
		Clock.sleepMillis(60);
		Console.print("first goes on");
		given.lock().value = "text of the first";
		changed.wakeAll();
	});
	VoidTask second = spawn(() => {
		Console.print("second begins");
		MutexGuard<string> guard = given.lock();
		while (guard.value == "") {
			changed.wait(guard);
		}
		Console.print(f"second has the {guard.value}");
		VoidTask inner = spawn(() => {
			Clock.sleepMillis(20);
			throw StateError("the inner one can't");
		});
		guard.unlock();
		try {
			inner.join();
		} catch (IError error) {
			Console.print(error.message());
		}
		i64 all = 0;
		for (i64 at = 0; at < 200; at += 1) {
			Clock.sleepNanos(1);
			all += at;
		}
		Console.print(all);
	});
	try {
		Clock.sleepMillis(1);
		Console.print("main has slept");
	} catch (IError error) {
		Console.print(error.message());
	}
	try {
		first.join();
	} catch (IError error) {
		Console.print(error.message());
	}
	// It goes on after `main`, and the program doesn't name it at its end.
	second.detach();
	Console.print("main ends");
}
"""


LOADER = """import Library.Core.Concurrency.{MainQueue, MainReceivers};
import Library.Core.Memory.Runtime;
import Library.Core.Reactive.Background;
import Library.System.App;

Run load(string name) {
	Run run = App.file(name).load((bytes) => {
		i64 sum = 0;
		for each in bytes {
			sum = (sum * 31 + i64(each)) % 1000003;
		}
		Console.print(f"{name}: {bytes.length} bytes, {sum}");
		if (name == "help/odd.txt") {
			throw StateError("odd");
		}
	});
	run.whenDone((ended) => { Console.print(f"{name} ends: {ended.error == "" ? "well" : ended.error}"); });
	return run;
}

void main() {
	Vector<Run> all = [load("song.bin"), load("help/empty.txt"), load("help/none.txt"), load("help/odd.txt")];
	Run unwanted = App.file("song.bin").load((_bytes) => { Console.print("nobody wants this"); });
	unwanted.cancel();
	Console.print(f"unwanted: {unwanted.isCanceled}");
	if (Runtime.hasThreads()) {
		for run in all {
			while (!run.isDone) { MainThread.waitForValues(1000000000); }
		}
		return;
	}
	try {
		Console.print(App.file("song.bin").readText());
	} catch (IError error) {
		Console.print(error.message());
	}
}
"""


# A browser that can't suspend a program, as Safari was until 26.4.
CANNOT_SUSPEND = "delete WebAssembly.Suspending; delete WebAssembly.promising;"


def put_first(script: str, folder: Path) -> None:
    """Has the page in `folder` run `script` before its own."""
    page = folder / "index.html"
    page.write_text(page.read_text().replace("'use strict';", "'use strict'; " + script, 1))


class PageTest(unittest.TestCase):
    """Builds programs for the web and opens them in a browser. Those of a test for `chrome` have threads."""

    browser, device = web_chrome.Chrome, "chrome-one-thread"

    def setUp(self):
        if why := device(self.device).missing():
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
        return device(self.device).built(package)

    def open(self, program: Path, lines: int = 0, script: str = "") -> web_chrome.Browser:
        """Opens the page of `program`, where `script` runs first, and waits until it has written `lines` lines."""
        folder = program.parent / "page"
        web_chrome.write_page(program, folder)
        put_first(script, folder)
        server = web_chrome.Server(folder, isolated=self.device == "chrome")
        self.addCleanup(server.close)
        browser = self.browser(seconds=240)
        self.addCleanup(browser.close)
        browser.open(server.url)
        browser.wait_lines(lines)
        return browser


class WebPageTest(PageTest):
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

    def test_main_and_a_task_wait_in_a_page_with_one_thread(self):
        """The browser suspends them, and does the other things of the program meanwhile. Before 2025 no browser could."""
        program = self.program("Waiting", WAITING)
        new = self.open(program, lines=8)
        self.assertEqual((new.lines, new.errors), ([
            "first begins", "second begins", "main has slept", "first goes on", "second has the text of the first", "main ends", "the inner one can't",
            "19900"], []), new.told())
        old = self.open(program, lines=5, script=CANNOT_SUSPEND)
        self.assertEqual((old.lines, old.errors), ([
            "first begins", "second begins", *["Clock.sleep: this page has one thread, and it can't wait here: see Runtime.canWait"] * 2, "main ends"], []), old.told())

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
        for page in ("chrome", "chrome-one-thread"):
            with self.subTest(page=page):
                self.assertEqual(run_on(page, package, [address], timeout=240).output.splitlines(), [
                    "get: 200 OK, 42, asked yes", "post: 200 OK, 42, 300000 2100000", "bytes: 200 OK, 42, 256 255", "missing: 404 Not Found, 42, nothing",
                    "moved: 200 OK, 42, asked None", "closed: ErrorKind.Other", "late: ErrorKind.TimedOut", "drips: ErrorKind.TimedOut",
                    "interim: 200 OK, 42, 300000 2100000", "refused: 413 Content Too Large, 42, too large", "stays: ErrorKind.Unsupported",
                    "small: HTTP body of 256 bytes exceeds 100 bytes"])

    def test_memory_that_a_script_of_the_page_takes_is_in_no_block(self):
        package = self.folder / "Keeps"
        package.mkdir()
        (package / "btrc.toml").write_text(manifest("Keeps", "Library.Core"))
        (package / "Main.btrc").write_text(KEEPS)
        program = device("chrome").built(package)
        with (Page(program, [], self.folder, {}, memory=1 << 30) as page, web_chrome.Chrome(seconds=300) as chrome,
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

    def test_a_program_reads_the_files_that_its_app_brings(self):
        """The bundle is what a person puts on a server, so the program runs from there."""
        package, song = self.folder / "Reader", bytes(each * each % 251 for each in range(2500000))
        (package / "help").mkdir(parents=True)
        (package / "btrc.toml").write_text(manifest("Reader", "Library.Core", "Library.System") + '\n[app]\nfiles = ["song.bin", "help/"]\n')
        (package / "Main.btrc").write_text(READER)
        (package / "song.bin").write_bytes(song)
        (package / "help/first 100%?.txt").write_text("how to sing")
        (package / "help/empty.txt").write_text("")
        total = functools.reduce(lambda sum, each: (sum * 31 + each) % 1000003, song, 0)
        for name in ("chrome", "chrome-one-thread"):
            with self.subTest(page=name):
                chrome, room, output, bundle = device(name), self.folder / f"room-{name}", self.folder / f"output-{name}", self.folder / f"bundle-{name}"
                room.mkdir()
                program = chrome.bundled(package, bundle)
                self.assertEqual({each["name"]: each["bytes"] for each in json.loads((bundle / "bundle.json").read_text())["outputs"] if each["name"].startswith("Files/")},
                                 {"Files/song.bin": len(song), "Files/help/first 100%?.txt": 11, "Files/help/empty.txt": 0})
                with output.open("wb", buffering=0) as file:
                    chrome.run(program, [], 240, room, Streams(subprocess.DEVNULL, file, subprocess.STDOUT), {})
                self.assertEqual(output.read_text().splitlines()[:6], [
                    "text: how to sing", f"whole: {total}", f"streamed: {len(song)} bytes, {total}", "empty: 0 bytes, 0", "path: none",
                    "missing: ErrorKind.NotFound, App.file 'help/none.txt': the app brings no such file. It has help/empty.txt, help/first 100%?.txt, song.bin"])

    def test_a_page_loads_the_files_that_its_app_brings_and_goes_on_meanwhile(self):
        package, song = self.folder / "Loader", bytes(each * each % 251 for each in range(2500000))
        (package / "help").mkdir(parents=True)
        (package / "btrc.toml").write_text(manifest("Loader", "Library.Core", "Library.System") + '\n[app]\nfiles = ["song.bin", "help/"]\n')
        (package / "Main.btrc").write_text(LOADER)
        (package / "song.bin").write_bytes(song)
        (package / "help/empty.txt").write_text("")
        (package / "help/odd.txt").write_text("1")
        total = functools.reduce(lambda sum, each: (sum * 31 + each) % 1000003, song, 0)
        ends = ["unwanted: true", f"song.bin: {len(song)} bytes, {total}", "song.bin ends: well", "help/empty.txt: 0 bytes, 0", "help/empty.txt ends: well",
                "help/none.txt ends: App.file 'help/none.txt': the app brings no such file. It has help/empty.txt, help/odd.txt, song.bin",
                "help/odd.txt: 1 bytes, 49", "help/odd.txt ends: odd"]
        with self.subTest(threads=1):
            device("chrome-one-thread").bundled(package, bundle := self.folder / "bundle")
            put_first(CANNOT_SUSPEND, bundle)
            server = web_chrome.Server(bundle)
            self.addCleanup(server.close)
            browser = self.browser(seconds=240)
            self.addCleanup(browser.close)
            browser.open(server.url)
            cannot = "App.file 'song.bin': this page has one thread, and it can't wait for the network here: see Runtime.canWait. `AppFile.load` reads a file without that"
            browser.wait_lines(len(ends) + 1)
            browser.wait(0.5)
            self.assertEqual(sorted(browser.lines), sorted([*ends, cannot]), browser.told())
            # The browser itself notes what a server doesn't have.
            self.assertRegex(" ".join(browser.errors), r"^Failed to load resource: [^:]* 404 [^:]*http://127\.0\.0\.1:\d+/Files/help/none\.txt$")
        with self.subTest(threads="many"):
            chrome, room, output = device("chrome"), self.folder / "room", self.folder / "output"
            room.mkdir()
            program = chrome.bundled(package, self.folder / "bundle-threads")
            with output.open("wb", buffering=0) as file:
                chrome.run(program, [], 240, room, Streams(subprocess.DEVNULL, file, subprocess.STDOUT), {})
            self.assertEqual(sorted(output.read_text().splitlines()), sorted(ends))
        with self.subTest("a program of this computer, with its files beside it"):
            made = build(package, self.folder / "store", jobs=2)
            self.assertFalse(made.diagnostics)
            shutil.copy(made.executable, app := self.folder / "app")
            shutil.copytree(bundle / "Files", app.parent / "Files")
            done = subprocess.run([app], capture_output=True, text=True, timeout=60)
            self.assertEqual((sorted(done.stdout.splitlines()), done.stderr), (sorted(ends), ""))

    def test_a_page_has_no_files_and_one_that_cannot_wait_says_so(self):
        """A page of its own, as a person opens it. The one of a device gives its program a folder."""
        chrome = self.open(self.program("Alone", READER, "Library.System"), 7, CANNOT_SUSPEND)
        cannot = "this page has one thread, and it can't wait for the network here: see Runtime.canWait. `AppFile.load` reads a file without that"
        text, whole, streamed, empty, missing = (f"{what}: ErrorKind.Unsupported, App.file '{name}': {cannot}" for what, name in (
            ("text", "help/first 100%?.txt"), ("whole", "song.bin"), ("streamed", "song.bin"), ("empty", "help/empty.txt"), ("missing", "help/none.txt")))
        self.assertEqual(chrome.lines[:7], [
            text, whole, streamed, empty, "path: none", missing, "folder: ErrorKind.Unsupported, File.openRead '/etc/none.txt': a page has no files"])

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
