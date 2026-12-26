"""The page in which a browser runs a program for the web: Chrome and Safari both open it.

A program that uses the browser brings its page with it, from spec/targets/web.btrd, and any other one gets a small page.
Both begin with a script of ours that takes the place of what a test needs otherwise than a person: arguments, an output that
comes back, an exit status, and a wait. A small server gives the page to the browser and gets the result. btrc has no files on
the web, so a run there takes none and leaves none.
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

OURS = r"""<script>(() => {
const output = [], NOT_SUPPORTED = 58, start = WebAssembly.instantiate;
class Ended extends Error { constructor(status) { super("the program has ended"); this.status = status; } }
let texts, memory;
// Each piece of output has a head: the number of its file, and its length.
const write = (file, piece) => output.push(new Uint32Array([file, piece.length]), piece);
const view = () => new DataView(memory.buffer), bytes = () => new Uint8Array(memory.buffer);
const nanoseconds = (milliseconds) => BigInt(Math.round(milliseconds * 1000)) * 1000n;
const time = (clock) => nanoseconds(clock === 0 ? performance.timeOrigin + performance.now() : performance.now());

const system = {
	args_sizes_get: (count, size) => {
		view().setUint32(count, texts.length, true);
		view().setUint32(size, texts.reduce((all, each) => all + each.length, 0), true);
	},
	args_get: (list, at) => {
		for (const each of texts) {
			view().setUint32(list, at, true);
			bytes().set(each, at);
			list += 4;
			at += each.length;
		}
	},
	environ_sizes_get: (count, size) => {
		view().setUint32(count, 0, true);
		view().setUint32(size, 0, true);
	},
	environ_get: () => {},
	clock_res_get: (_, to) => view().setBigUint64(to, 5000n, true),
	clock_time_get: (clock, _, to) => view().setBigUint64(to, time(clock), true),
	random_get: (at, size) => {
		for (let end = at + size; at < end; at += 65536) crypto.getRandomValues(bytes().subarray(at, Math.min(end, at + 65536)));
	},
	proc_exit: (status) => { throw new Ended(status); },
	// Its only files are the input, which has ended, and the two outputs.
	fd_prestat_get: () => 8,
	fd_fdstat_get: (_, to) => {
		bytes().fill(0, to, to + 24);
		view().setUint8(to, 2);
		view().setBigUint64(to + 8, 0x1fffffffn, true);
	},
	fd_read: (_, list, count, done) => view().setUint32(done, 0, true),
	fd_write: (file, list, count, done) => {
		let all = 0;
		for (const end = list + count * 8; list < end; list += 8) {
			const start = view().getUint32(list, true), size = view().getUint32(list + 4, true);
			write(file, bytes().slice(start, start + size));
			all += size;
		}
		view().setUint32(done, all, true);
	},
	// The page has one thread, so a wait for a clock is a loop.
	poll_oneoff: (from, to, count, done) => {
		const user = view().getBigUint64(from, true), limit = view().getBigUint64(from + 24, true), clock = view().getUint32(from + 16, true);
		if (count !== 1 || view().getUint8(from + 8) !== 0) return NOT_SUPPORTED;
		const end = view().getUint16(from + 40, true) & 1 ? limit : time(clock) + limit;
		while (time(clock) < end);
		bytes().fill(0, to, to + 32);
		view().setBigUint64(to, user, true);
		view().setUint32(done, 1, true);
	},
};

// A name that nothing here has ends the program with an error, because a function without a result can't tell that it did nothing.
WebAssembly.instantiate = async (program, given) => {
	texts = ["btrc", ...await (await fetch("arguments.json")).json()].map((each) => new TextEncoder().encode(each + "\0"));
	const imports = {};
	for (const { module, name } of WebAssembly.Module.imports(program)) {
		const own = module === "wasi_snapshot_preview1", known = own ? system[name] : given[module]?.[name];
		(imports[module] ??= {})[name] = own ? (...words) => (known ? known(...words) ?? 0 : NOT_SUPPORTED)
			: known ?? (() => { throw new Error(`this page has no ${module}.${name}`); });
	}
	const { exports } = await start(program, imports);
	memory = exports.memory;
	return { exports: { ...exports, _start: () => {
		let exit = 0;
		try {
			exports._start();
		} catch (error) {
			exit = error instanceof Ended ? error.status : 134;
			if (!(error instanceof Ended)) write(2, new TextEncoder().encode(`${error}\n${error.stack ?? ""}\n`));
		}
		fetch(`done?${exit}`, { method: "POST", body: new Blob(output) });
	} } };
};
})();</script>"""
SMALL = """<!doctype html><html><head><meta charset="utf-8"><title>btrc</title></head><body><script type="module">
const { exports } = await WebAssembly.instantiate(await WebAssembly.compileStreaming(fetch("program.wasm")), {});
exports._start();
</script></body></html>"""


class Page:
    """Serves one program to a browser of this computer, and waits for its result."""

    def __init__(self, program: Path, arguments: list[str]):
        self.exit, self.output, self.ended = 0, b"", threading.Event()
        data = program.read_bytes()
        page = (web_chrome.page_of(data).decode() or SMALL).replace("<script", f"{OURS}<script", 1)
        parts = {"/": ("text/html; charset=utf-8", page.encode()), "/program.wasm": ("application/wasm", data),
                 "/arguments.json": ("application/json", json.dumps(arguments).encode())}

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
                own.end_headers()
                own.wfile.write(data)

            def log_message(own, *_given) -> None:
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
