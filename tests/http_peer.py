"""One side of a connection over HTTP/1.1 or HTTP/2 that a test plays: it sends any bytes, and reads with code of its own what comes."""

from __future__ import annotations

import contextlib
import socket
import struct
from dataclasses import dataclass, field

PREFACE = b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n"
DATA, HEADERS, _, RESET, SETTINGS, _, PING, GO_AWAY, WINDOW = range(9)
END, ACK, END_HEADERS = 1, 1, 4
NAMES = ("", ":authority", ":method", ":method", ":path", ":path", ":scheme", ":scheme", ":status", ":status", ":status", ":status", ":status",
         ":status", ":status", "accept-charset", "accept-encoding", "accept-language", "accept-ranges", "accept", "access-control-allow-origin",
         "age", "allow", "authorization", "cache-control", "content-disposition", "content-encoding", "content-language", "content-length",
         "content-location", "content-range", "content-type", "cookie", "date", "etag", "expect", "expires", "from", "host", "if-match",
         "if-modified-since", "if-none-match", "if-range", "if-unmodified-since", "last-modified", "link", "location", "max-forwards",
         "proxy-authenticate", "proxy-authorization", "range", "referer", "refresh", "retry-after", "server", "set-cookie",
         "strict-transport-security", "transfer-encoding", "user-agent", "vary", "via", "www-authenticate")
KNOWN = {2: "GET", 3: "POST", 6: "http", 7: "https", 8: "200", 9: "204", 10: "206", 11: "304", 12: "400", 13: "404", 14: "500"}


@dataclass
class Answer:
    status: int
    headers: dict[str, str]
    body: bytes


@dataclass
class Wire:
    """One connection, and what has come over it and wasn't used."""
    sock: socket.socket
    rest: bytes = field(default=b"")

    def more(self) -> bool:
        data = self.sock.recv(65536)
        self.rest += data
        return bool(data)

    def until(self, mark: bytes) -> bytes:
        while mark not in self.rest:
            if not self.more():
                raise EOFError(self.rest)
        found, self.rest = self.rest.split(mark, 1)
        return found

    def take(self, count: int) -> bytes:
        while len(self.rest) < count:
            if not self.more():
                raise EOFError(self.rest)
        found, self.rest = self.rest[:count], self.rest[count:]
        return found

    def answer(self, *, to_head: bool = False) -> Answer:
        lines = self.until(b"\r\n\r\n").decode("latin-1").split("\r\n")
        headers = {name.lower(): value for name, value in (line.split(": ", 1) for line in lines[1:])}
        status = int(lines[0].split(" ")[1])
        length = 0 if to_head or status in {204, 304} else int(headers.get("content-length", "0"))
        return Answer(status, headers, self.take(length))

    def ends(self) -> bool:
        """Whether nothing more comes, and the end does."""
        while self.more():
            pass
        return not self.rest


def request(target: str, method: str = "GET", body: bytes | None = None, **headers: str) -> bytes:
    lines = [f"{method} {target} HTTP/1.1", "Host: localhost"]
    lines += [f"{name.replace('_', '-')}: {value}" for name, value in headers.items()]
    lines += [f"Content-Length: {len(body)}"] if body is not None else []
    return "\r\n".join([*lines, "", ""]).encode() + (body or b"")


def frame(kind: int, flags: int = 0, stream: int = 0, data: bytes = b"") -> bytes:
    return struct.pack(">I", len(data) << 8 | kind) + bytes([flags]) + struct.pack(">I", stream) + data


def number(first: int, bits: int, value: int) -> bytes:
    most = (1 << bits) - 1
    if value < most:
        return bytes([first | value])
    out, value = bytes([first | most]), value - most
    while value >= 128:
        out, value = out + bytes([value & 127 | 128]), value >> 7
    return out + bytes([value])


def text(value: str | bytes) -> bytes:
    data = value.encode() if isinstance(value, str) else value
    return number(0, 7, len(data)) + data


def block(*headers: tuple[str, str], first: int = 0) -> bytes:
    """The headers, each with its name and its value. With 0x40 as `first` they go into the table."""
    return b"".join(bytes([first]) + text(name) + text(value) for name, value in headers)


def asks(path: str, method: str = "GET", *more: tuple[str, str]) -> bytes:
    return block((":method", method), (":scheme", "http"), (":path", path), (":authority", "localhost"), *more)


def get(stream: int, path: str, *more: tuple[str, str]) -> bytes:
    return frame(HEADERS, END | END_HEADERS, stream, asks(path, "GET", *more))


def post(stream: int, path: str, *more: tuple[str, str]) -> bytes:
    return frame(HEADERS, END_HEADERS, stream, asks(path, "POST", *more))


def settings(**values: int) -> bytes:
    return frame(SETTINGS, data=b"".join(struct.pack(">HI", {"table": 1, "push": 2, "window": 4, "size": 5, "other": 99}[name], value) for name, value in values.items()))


def window(stream: int, count: int) -> bytes:
    return frame(WINDOW, 0, stream, struct.pack(">I", count))


def read_headers(data: bytes) -> dict[str, str]:
    """Reads what this library writes, which uses no table of its own and no code for texts."""
    out: dict[str, str] = {}
    at = 0

    def take_number(bits: int) -> int:
        nonlocal at
        most = (1 << bits) - 1
        value, at, shift = data[at] & most, at + 1, 0
        while value >= most:
            value, at, shift = value + ((data[at] & 127) << shift), at + 1, shift + 7
            if data[at - 1] < 128:
                break
        return value

    def take_text() -> str:
        nonlocal at
        assert data[at] < 128
        length = take_number(7)
        at += length
        return data[at - length:at].decode()

    while at < len(data):
        if data[at] & 0x80:
            index = take_number(7)
            out[NAMES[index]] = KNOWN[index]
        elif data[at] & 0x20:
            assert take_number(5) == 0
        else:
            index = take_number(4)
            name = NAMES[index] if index else take_text()
            out[name] = take_text()
    return out


@dataclass
class Stream:
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    heads: list[str] = field(default_factory=list)
    ended: bool = False
    reset: int | None = None


@dataclass
class Peer:
    """Sends any bytes, and sorts what comes from the other side."""
    wire: Wire
    gives: bool = True
    streams: dict[int, Stream] = field(default_factory=dict)
    gone: int | None = None
    last: int | None = None
    pongs: list[bytes] = field(default_factory=list)
    settings: list[bytes] = field(default_factory=list)

    def send(self, *frames: bytes) -> None:
        self.wire.sock.sendall(b"".join(frames))

    def read(self) -> int:
        """Takes the next frame and returns its kind."""
        head = self.wire.take(9)
        length, kind, flags = int.from_bytes(head[:3], "big"), head[3], head[4]
        number = int.from_bytes(head[5:], "big")
        data = self.wire.take(length)
        stream = self.streams.setdefault(number, Stream()) if number else Stream()
        if kind == HEADERS:
            assert flags & END_HEADERS
            stream.headers = read_headers(data)
            stream.heads.append(stream.headers.get(":status", ""))
        elif kind == DATA:
            stream.body += data
            if self.gives and data:
                self.send(window(0, len(data)), *([] if flags & END else [window(number, len(data))]))
        elif kind == RESET:
            stream.reset = int.from_bytes(data, "big")
        elif kind == GO_AWAY:
            self.last, self.gone = struct.unpack(">II", data)
        elif kind == PING:
            self.pongs.append(data)
        elif kind == SETTINGS:
            self.settings.append(data)
            if self.gives and not flags & ACK:
                self.send(frame(SETTINGS, ACK))
        if kind in {DATA, HEADERS} and flags & END:
            stream.ended = True
        return kind

    def answer(self, number: int) -> Stream:
        while not ((stream := self.streams.get(number, Stream())).ended or stream.reset is not None):
            self.read()
        return stream

    def status(self, number: int) -> int:
        return int(self.answer(number).headers[":status"])

    def ends(self) -> int | None:
        """Reads to the end of the connection, and returns why the server ended it."""
        with contextlib.suppress(EOFError, ConnectionResetError, BrokenPipeError):
            while True:
                self.read()
        return self.gone
