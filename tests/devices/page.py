"""The page in which a browser runs a program for the web: Chrome and Safari both open it.

Every program for the web brings its page with it, from spec/targets/web.btrd. A script of ours before that gives the program its
arguments, and takes what it writes and its exit status. A small server gives the page to the browser and gets the result. It sends
the headers with which a browser isolates a page, because a program with threads runs in no other one.

A page has no files. So that a test can give its program a picture or read what it wrote, the page asks the server for each call of
WASI on a file, and waits for the answer. The server does that call here, inside the folder of temporary files only.
"""

from __future__ import annotations

import errno
import http.server
import json
import os
import re
import stat
import struct
import tempfile
import threading
import urllib.parse
from collections.abc import Callable
from pathlib import Path

from tests import web_chrome

from . import Streams

# Each piece of output has a head: the number of its file, and its length. In CALLS stand the places of the texts among the
# arguments of a call, each an address and a length, and the place of the address for its answer.
OURS = """<script data-btrc>globalThis.btrc = (() => { const output = [];
const CALLS = { path_open: [[2], 8], path_filestat_get: [[2], 4], path_unlink_file: [[1]], path_rename: [[1, 4]], fd_close: [[]],
	fd_sync: [[]], fd_filestat_get: [[], 1], fd_filestat_set_size: [[]], fd_seek: [[], 3], fd_prestat_get: [[], 1],
	fd_prestat_dir_name: [[], 1], fd_fdstat_get: [[], 1], fd_fdstat_set_flags: [[]] };
const ask = (name, given, body) => { const request = new XMLHttpRequest(); request.open("POST", `${self.origin}/${name}?${given.join()}`, false);
	request.overrideMimeType("text/plain; charset=x-user-defined"); request.send(body);
	const said = Uint8Array.from(request.responseText, (each) => each.charCodeAt(0)); return [said[0], said.subarray(1)]; };
const system = (own, memory) => {
	const made = {}, number = (at) => new DataView(memory().buffer).getUint32(at, true), joined = (parts) => new Uint8Array(parts.flatMap((each) => [...each]));
	const count = (at, value) => new DataView(memory().buffer).setUint32(at, value, true), isStream = (name, file) => own[name] && file < 3;
	const pieces = (list, all) => Array.from({ length: all }, (_, at) => [number(list + at * 8), number(list + at * 8 + 4)]);
	for (const [name, [texts, to]] of Object.entries(CALLS)) made[name] = (...given) => { if (isStream(name, given[0])) return own[name](...given);
		const [error, data] = ask(name, given, joined(texts.map((at) => memory().slice(given[at], given[at] + given[at + 1])))); if (to) memory().set(data, given[to]); return error; };
	for (const name of ["fd_read", "fd_pread"]) made[name] = (file, list, all, ...rest) => { if (isStream(name, file)) return own[name](file, list, all, ...rest);
		const places = pieces(list, all), [error, data] = ask(name, [file, places.reduce((sum, each) => sum + each[1], 0), ...rest]); let at = 0;
		for (const [to, length] of places) { memory().set(data.subarray(at, at + length), to); at += length; } count(rest.at(-1), data.length); return error; };
	for (const name of ["fd_write", "fd_pwrite"]) made[name] = (file, list, all, ...rest) => { if (isStream(name, file)) return own[name](file, list, all, ...rest);
		const body = new Blob(pieces(list, all).map(([from, length]) => memory().slice(from, from + length))), [error] = ask(name, [file, ...rest], body); count(rest.at(-1), error ? 0 : body.size); return error; };
	const variables = VARIABLES.map((each) => new TextEncoder().encode(each + String.fromCharCode(0)));
	made.environ_sizes_get = (all, size) => { count(all, variables.length); count(size, variables.reduce((sum, each) => sum + each.length, 0)); return 0; };
	made.environ_get = (places, at) => { variables.forEach((each, number) => { count(places + number * 4, at); memory().set(each, at); at += each.length; }); return 0; };
	return made; };
return { system, arguments: ARGUMENTS,
	write: (file, piece) => output.push(new Uint32Array([file, piece.length]), piece),
	ended: (status) => fetch(`done?${status}`, { method: "POST", body: new Blob(output) }),
}; })();</script>"""
ERRORS = {errno.EACCES: 2, errno.EBADF: 8, errno.EEXIST: 20, errno.EINVAL: 28, errno.EIO: 29, errno.EISDIR: 31, errno.ELOOP: 32,
          errno.ENAMETOOLONG: 37, errno.ENOENT: 44, errno.ENOSPC: 51, errno.ENOTDIR: 54, errno.ENOTEMPTY: 55, errno.EPERM: 63}  # in WASI
FOLDER = 3  # the number of the folder that the program gets at its start, which is `/`
CREATES, ONLY_FOLDER, EXCLUSIVE, EMPTIES = 1, 2, 4, 8
READS, WRITES = 1 << 1, 1 << 6


class Files:
    """WASI's calls on files, done here. Each returns the bytes of its answer."""

    def __init__(self, room: Path):
        self.room = room
        self.open: dict[int, int] = {}
        self.next, self.inside, self.lock = FOLDER + 1, Path(tempfile.gettempdir()).resolve(), threading.Lock()

    def call(self, name: str, given: list[int], body: bytes) -> bytes:
        try:
            made = getattr(self, name, None)
            return b"\x34" if made is None else b"\0" + (made(*given, body) or b"")
        except OSError as error:
            return bytes([ERRORS.get(error.errno, 29)])

    def file(self, number: int) -> int:
        if number not in self.open:
            raise OSError(errno.EBADF, "no such file")
        return self.open[number]

    def path(self, name: bytes) -> Path:
        """WASI's C library leaves out the `/` at the start, so a path can also be from the program's folder."""
        for path in (Path("/", os.fsdecode(name)), self.room / os.fsdecode(name)):
            if any(Path(os.path.realpath(each)).is_relative_to(self.inside) for each in (path, path.parent)):
                return path
        raise PermissionError(errno.EACCES, "only temporary files")

    def fd_prestat_get(self, number: int, _to, _body) -> bytes:
        if number != FOLDER:
            raise OSError(errno.EBADF, "no such folder")
        return struct.pack("<II", 0, 1)

    def fd_prestat_dir_name(self, _number, _to, _length, _body) -> bytes:
        return b"/"

    def fd_fdstat_get(self, number: int, _to, _body) -> bytes:
        kind = 3 if number == FOLDER else self.kind(os.fstat(self.file(number)))
        return struct.pack("<BxHxxxxQQ", kind, 0, (1 << 30) - 1, (1 << 30) - 1)

    def fd_fdstat_set_flags(self, number: int, _flags, _body) -> None:
        self.file(number)

    def path_open(self, _folder, follow: int, _at, _length, how: int, rights: int, _more, flags: int, _to, name: bytes) -> bytes:
        can = rights & (READS | WRITES)
        mode = os.O_RDWR if can == READS | WRITES else os.O_WRONLY if can == WRITES else os.O_RDONLY
        for bit, word in ((CREATES, os.O_CREAT), (ONLY_FOLDER, os.O_DIRECTORY), (EXCLUSIVE, os.O_EXCL), (EMPTIES, os.O_TRUNC)):
            mode |= word if how & bit else 0
        file = os.open(self.path(name), mode | (os.O_APPEND if flags & 1 else 0) | (0 if follow & 1 else os.O_NOFOLLOW), 0o666)
        with self.lock:
            number, self.next = self.next, self.next + 1
            self.open[number] = file
        return struct.pack("<I", number)

    def fd_close(self, number: int, _body) -> None:
        os.close(self.file(number))
        del self.open[number]

    def fd_sync(self, number: int, _body) -> None:
        os.fsync(self.file(number))

    def fd_read(self, number: int, length: int, _count, _body) -> bytes:
        return os.read(self.file(number), length)

    def fd_pread(self, number: int, length: int, offset: int, _count, _body) -> bytes:
        return os.pread(self.file(number), length, offset)

    def fd_write(self, number: int, _count, body: bytes) -> None:
        with open(self.file(number), "wb", closefd=False) as to:
            to.write(body)

    def fd_pwrite(self, number: int, offset: int, _count, body: bytes) -> None:
        while body:
            wrote = os.pwrite(self.file(number), body, offset)
            body, offset = body[wrote:], offset + wrote

    def fd_seek(self, number: int, offset: int, whence: int, _to, _body) -> bytes:
        return struct.pack("<q", os.lseek(self.file(number), offset, whence))

    def fd_filestat_set_size(self, number: int, size: int, _body) -> None:
        os.ftruncate(self.file(number), size)

    def fd_filestat_get(self, number: int, _to, _body) -> bytes:
        return self.about(os.stat("/") if number == FOLDER else os.fstat(self.file(number)))

    def path_filestat_get(self, _folder, follow: int, _at, _length, _to, name: bytes) -> bytes:
        return self.about(os.stat(self.path(name), follow_symlinks=bool(follow & 1)))

    def path_unlink_file(self, _folder, _at, _length, name: bytes) -> None:
        self.path(name).unlink()

    def path_rename(self, _folder, _at, length: int, _to, _to_at, _to_length, names: bytes) -> None:
        self.path(names[:length]).rename(self.path(names[length:]))

    def about(self, found: os.stat_result) -> bytes:
        return struct.pack("<QQBxxxxxxxQQQQQ", found.st_dev, found.st_ino, self.kind(found), found.st_nlink, found.st_size,
                           found.st_atime_ns, found.st_mtime_ns, found.st_ctime_ns)

    def kind(self, found: os.stat_result) -> int:
        kinds = {stat.S_IFDIR: 3, stat.S_IFREG: 4, stat.S_IFLNK: 7, stat.S_IFCHR: 2}
        return kinds.get(stat.S_IFMT(found.st_mode), 0)

    def close(self) -> None:
        for each in self.open.values():
            os.close(each)
        self.open.clear()


class Page:
    """Serves one program to a browser of this computer, and waits for its result."""

    def __init__(self, program: Path, arguments: list[str], room: Path, variables: dict[str, str], memory: int = 0):
        self.exit, self.output, self.ended, self.files = 0, b"", threading.Event(), Files(room)
        data = program.read_bytes()
        given = {"ARGUMENTS": arguments, "VARIABLES": [f"{name}={value}" for name, value in variables.items()]}
        ours = re.sub("|".join(given), lambda at: json.dumps(given[at[0]]).replace("</", "<\\/"), OURS)
        page = web_chrome.page_of(data).decode().replace("<script", f"{ours}<script", 1)
        if memory:  # what `memory-megabytes` in a manifest gives it
            page = page.replace("<title>", f"<meta name='btrc-memory' content='{memory}'><title>", 1)
        parts = {"/": ("text/html; charset=utf-8", page.encode()), "/program.wasm": ("application/wasm", data)}

        # What the app brings lies beside its program, and `btrc-build bundle` lists it.
        brought = {f"/{Path(at, name).relative_to(program.parent).as_posix()}": Path(at, name)
                   for at, _, names in os.walk(program.parent / "Files", followlinks=True) for name in names}
        listed = program.parent / "bundle.json"
        parts["/bundle.json"] = ("application/json", listed.read_bytes() if listed.exists() else json.dumps(
            {"outputs": [{"name": name[1:], "bytes": file.stat().st_size} for name, file in brought.items()]}).encode())

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"  # one connection for all calls

            def do_GET(own) -> None:
                file = brought.get(urllib.parse.unquote(own.path))
                kind, data = ("application/octet-stream", file.read_bytes()) if file else parts.get(own.path, ("text/plain", b""))
                first, _, last = own.headers.get("Range", "").removeprefix("bytes=").partition("-")
                own.answer(206 if first else 200 if file or own.path in parts else 404, kind, data[int(first):int(last) + 1] if first else data)

            def do_POST(own) -> None:
                body = own.rfile.read(int(own.headers.get("Content-Length") or 0))
                name, _, given = own.path[1:].partition("?")
                if name != "done":
                    own.answer(200, "text/plain", self.files.call(name, [int(each) for each in given.split(",")], body))
                    return
                self.output, self.exit = body, int(given)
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
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def __enter__(self) -> Page:
        return self

    def __exit__(self, *_error) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.files.close()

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
