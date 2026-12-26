"""A page that runs a program for the web in a browser: Chrome and Safari both open it.

It's for programs without a window. The page gives them what btrc uses of WASI: arguments, an output, clocks and random
numbers. btrc has no files on the web, so a run there takes none and leaves none. The browser gets the page from a small
server here and sends the result back to it. The page that btrc gives to an app is another one, in spec/targets/web.btrd.
"""

from __future__ import annotations

import http.server
import json
import struct
import threading
from collections.abc import Callable
from pathlib import Path

from . import Streams

PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><title>btrc</title></head><body><script type="module">
const output = [], NOT_SUPPORTED = 58;
class Ended extends Error { constructor(status) { super("the program has ended"); this.status = status; } }
const texts = ["btrc", ...await (await fetch("arguments.json")).json()].map((each) => new TextEncoder().encode(each + "\0"));
// Each piece of output has a head: the number of its file, and its length.
const write = (file, piece) => output.push(new Uint32Array([file, piece.length]), piece);
let memory;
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

// What a program without a window uses of the browser.
const web = { "WebCrypto.getRandomValues": (at, size) => system.random_get(at, size) };

let exit = 0;
try {
	const program = await WebAssembly.compileStreaming(fetch("program.wasm")), imports = {};
	for (const { module, name } of WebAssembly.Module.imports(program))
		(imports[module] ??= {})[name] = (...words) => {
			if (module === "wasi_snapshot_preview1") return system[name] ? system[name](...words) ?? 0 : NOT_SUPPORTED;
			if (web[`${module}.${name}`]) return web[`${module}.${name}`](...words);
			throw new Error(`this page has no ${module}.${name}`);
		};
	const { exports } = await WebAssembly.instantiate(program, imports);
	memory = exports.memory;
	exports._start();
} catch (error) {
	exit = error instanceof Ended ? error.status : 134;
	if (!(error instanceof Ended)) write(2, new TextEncoder().encode(`${error}\n${error.stack ?? ""}\n`));
}
await fetch(`done?${exit}`, { method: "POST", body: new Blob(output) });
</script></body></html>"""


class Page:
    """Serves one program to a browser of this computer, and waits for its result."""

    def __init__(self, program: Path, arguments: list[str]):
        self.exit, self.output, self.ended = 0, b"", threading.Event()
        parts = {"/": ("text/html; charset=utf-8", PAGE.encode()), "/program.wasm": ("application/wasm", program.read_bytes()),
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
