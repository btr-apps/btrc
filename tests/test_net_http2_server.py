"""What `HTTPServer` of `Library.Net` answers over HTTP/2, and how it ends connections that break the rules or only cost it something.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_net_http2_server
"""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import os
import struct
import time
from collections.abc import Iterator
from dataclasses import dataclass, field

from test_net_http_server import ServerTestCase, Wire

PREFACE = b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n"
DATA, HEADERS, PRIORITY, RESET, SETTINGS, PUSH, PING, GO_AWAY, WINDOW, MORE = range(10)
END, ACK, END_HEADERS, PADDED, HAS_PRIORITY = 1, 1, 4, 8, 32
NO_ERROR, PROTOCOL, FLOW, CLOSED, SIZE, REFUSED, CANCEL, COMPRESSION, CALM = 0, 1, 3, 5, 6, 7, 8, 9, 11
NAMES = ("", ":authority", ":method", ":method", ":path", ":path", ":scheme", ":scheme", ":status", ":status", ":status", ":status", ":status",
         ":status", ":status", "accept-charset", "accept-encoding", "accept-language", "accept-ranges", "accept", "access-control-allow-origin",
         "age", "allow", "authorization", "cache-control", "content-disposition", "content-encoding", "content-language", "content-length",
         "content-location", "content-range", "content-type", "cookie", "date", "etag", "expect", "expires", "from", "host", "if-match",
         "if-modified-since", "if-none-match", "if-range", "if-unmodified-since", "last-modified", "link", "location", "max-forwards",
         "proxy-authenticate", "proxy-authorization", "range", "referer", "refresh", "retry-after", "server", "set-cookie",
         "strict-transport-security", "transfer-encoding", "user-agent", "vary", "via", "www-authenticate")
KNOWN = {2: "GET", 3: "POST", 6: "http", 7: "https", 8: "200", 9: "204", 10: "206", 11: "304", 12: "400", 13: "404", 14: "500"}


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

    def body_of(self, *numbers: int, count: int) -> bytes:
        """Reads until so many bytes have come for these streams, and then what else the server sends without being asked."""
        while sum(len(self.streams.get(number, Stream()).body) for number in numbers) < count:
            self.read()
        self.settle()
        return b"".join(self.streams[number].body for number in numbers)

    def settle(self) -> None:
        """Waits until the server has read all that was sent, and has said what it has to say to that."""
        for _ in range(2):
            count = len(self.pongs)
            self.send(frame(PING, data=b"settled?"))
            while len(self.pongs) == count:
                self.read()

    def ends(self) -> int | None:
        """Reads to the end of the connection, and returns why the server ended it."""
        with contextlib.suppress(EOFError, ConnectionResetError, BrokenPipeError):
            while True:
                self.read()
        return self.gone


class TestHTTP2Server(ServerTestCase):
    @contextlib.contextmanager
    def peer(self, first: bytes = PREFACE + settings(), *, gives: bool = True) -> Iterator[Peer]:
        with self.wire() as wire:
            peer = Peer(wire, gives)
            wire.sock.sendall(first)
            yield peer

    def test_requests(self) -> None:
        body, big = os.urandom(50000), os.urandom(700000)
        with self.peer() as peer:
            peer.send(get(1, "/later/slow"), get(3, "/hello/J%C3%BCrgen"), get(5, "/nothing"), get(7, "/files/a.txt"), get(9, "/broken"), get(11, "/chat"),
                      frame(HEADERS, END | END_HEADERS, 13, asks("/files/a.txt", "HEAD")), post(15, "/echo"), post(17, "/digest"), post(19, "/echo"))
            for at in range(0, len(body), 7000):
                peer.send(frame(DATA, 0, 15, body[at:at + 7000]), frame(DATA, PADDED, 17, b"\x05" + body[at:at + 7000] + b"\0" * 5))
            peer.send(frame(DATA, END, 15), frame(DATA, END | PADDED, 17, b"\0"), frame(DATA, END, 19, b"small"))
            self.assertEqual(peer.answer(3).body.decode(), "Hello, Jürgen!")
            self.assertFalse(peer.streams.get(1, Stream()).ended)
            self.assertEqual([peer.status(stream) for stream in (1, 3, 5, 7, 9, 11, 13, 15, 17, 19)], [200, 200, 404, 200, 500, 426, 200, 200, 200, 200])
            self.assertEqual((peer.streams[1].body, peer.streams[7].body, peer.streams[13].body), (b"slow", b"hello file\n", b""))
            self.assertEqual((peer.streams[13].headers["content-length"], peer.streams[13].headers["etag"]), ("11", peer.streams[7].headers["etag"]))
            self.assertEqual((peer.streams[15].body, peer.streams[19].body), (body, b"small"))
            self.assertEqual(peer.streams[17].body.decode(), hashlib.sha256(body).hexdigest())
            peer.send(post(21, "/echo", ("content-length", str(len(big))), ("expect", "100-continue")))
            while not peer.streams.get(21, Stream()).heads:
                peer.read()
            for at in range(0, len(big), 16384):
                peer.send(frame(DATA, END if at + 16384 >= len(big) else 0, 21, big[at:at + 16384]))
            self.assertEqual((peer.answer(21).body == big, peer.streams[21].heads), (True, ["100", "200"]))
            self.assertIsNone(peer.gone)

    def test_events(self) -> None:
        with self.peer() as peer:
            peer.send(get(1, "/news"))
            while b"\n\n" not in peer.streams.get(1, Stream()).body:
                peer.read()
            peer.send(get(3, "/say/hello"))
            self.assertEqual(peer.status(3), 204)
            while b"data: hello\n\n" not in peer.streams[1].body:
                peer.read()
            self.assertEqual(peer.streams[1].body, b"event: start\nid: 7\ndata: two\ndata: lines\n\ndata: hello\n\n")
            self.assertEqual(peer.streams[1].headers["content-type"], "text/event-stream")
            peer.send(frame(RESET, 0, 1, struct.pack(">I", CANCEL)), get(5, "/health"))
            self.assertEqual(peer.answer(5).body, b"fine")

    def test_blocks_of_headers(self) -> None:
        # RFC 7541, C.4: three requests, whose texts are in the code for texts and which build on each other.
        blocks = ("828684418cf1e3c2e5f23a6ba0ab90f4ff", "828684be5886a8eb10649cbf", "828785bf408825a849e95ba97d7f8925a849e95bb8e8b4bf")
        with self.peer() as peer:
            for at, coded in enumerate(blocks):
                peer.send(frame(HEADERS, END | END_HEADERS, 2 * at + 1, bytes.fromhex(coded)))
            self.assertEqual([peer.answer(stream).body.decode() for stream in (1, 3, 5)],
                             ["www.example.com - - -", "www.example.com no-cache - -", "www.example.com - custom-value -"])
        # A table with room for one of two long values: the second pushes the first one out, and each stays right while it's there.
        known = bytes([0x82, 0x86, 0x84]) + b"\x01" + text("localhost")
        with self.peer() as peer:
            for at in range(40):
                stream, value = 4 * at + 1, f"{at}-" + "v" * (2500 + 13 * at)
                peer.send(frame(HEADERS, END | END_HEADERS, stream, known + block(("custom-key", value), first=0x40)),
                          frame(HEADERS, END | END_HEADERS, stream + 2, known + b"\xbe"))
                self.assertEqual([peer.answer(each).body.decode().split(" ")[2] for each in (stream, stream + 2)], [value] * 2)
            # Smaller, which leaves nothing, and larger again, with short values that all fit.
            peer.send(frame(HEADERS, END | END_HEADERS, 201, number(0x20, 5, 0) + number(0x20, 5, 4096) + known
                            + b"".join(block((f"x-{at}", "1"), first=0x40) for at in range(60)) + block(("custom-key", "last"), first=0x40)),
                      frame(HEADERS, END | END_HEADERS, 203, known + b"\xbe"))
            self.assertEqual([peer.answer(each).body.decode().split(" ")[2] for each in (201, 203)], ["last"] * 2)
        for name, wrong in (
                ("number 0", b"\x80"), ("not there", b"\xbe"), ("cut off", b"\x00\x05ab"), ("cut off number", b"\xff"), ("huge number", b"\xff" + b"\xff" * 9),
                ("end in a text", b"\x00\x84\xff\xff\xff\xff\x00"), ("nine bits too many", b"\x00\x82\x1f\xff\x00"), ("zeros at the end", b"\x00\x81\x18\x00"),
                ("table too large", number(0x20, 5, 4097)), ("size in the middle", b"\x82\x20")):
            with self.subTest(name), self.peer() as peer:
                peer.send(frame(HEADERS, END | END_HEADERS, 1, wrong))
                self.assertEqual(peer.ends(), COMPRESSION)

    def test_frames_that_make_no_sense(self) -> None:
        ping = frame(PING, data=b"12345678")
        for name, wrong, code in (
                ("data for no stream", frame(DATA, 0, 0, b"x"), PROTOCOL), ("data before the headers", frame(DATA, 0, 1, b"x"), PROTOCOL),
                ("padding", frame(HEADERS, END_HEADERS | END | PADDED, 1, b"\xff" + asks("/health")), PROTOCOL),
                ("headers for no stream", get(0, "/health"), PROTOCOL), ("even number", get(2, "/health"), PROTOCOL),
                ("number that goes back", get(5, "/health") + get(3, "/health"), PROTOCOL), ("too long", frame(DATA, 0, 1, b"x" * 16385), SIZE),
                ("headers cut off", frame(HEADERS, END_HEADERS | HAS_PRIORITY, 1, b"1234"), SIZE),
                ("ping between headers", frame(HEADERS, 0, 1, b"") + ping, PROTOCOL), ("other headers between", frame(HEADERS, 0, 1, b"") + frame(MORE, 4, 3), PROTOCOL),
                ("nothing to go on with", frame(MORE, END_HEADERS, 1), PROTOCOL), ("push", frame(PUSH, END_HEADERS, 1, b"\0\0\0\2"), PROTOCOL),
                ("short settings", frame(SETTINGS, data=b"12345"), SIZE), ("settings in the answer", frame(SETTINGS, ACK, 0, b"123456"), SIZE),
                ("settings for a stream", frame(SETTINGS, 0, 1), PROTOCOL), ("push setting", settings(push=2), PROTOCOL),
                ("window setting", settings(window=1 << 31), FLOW), ("small frames", settings(size=16383), PROTOCOL), ("large frames", settings(size=1 << 24), PROTOCOL),
                ("short ping", frame(PING, data=b"1234567"), SIZE), ("ping for a stream", frame(PING, 0, 1, b"12345678"), PROTOCOL),
                ("window by nothing", window(0, 0), PROTOCOL), ("window too large", window(0, (1 << 31) - 1), FLOW), ("short window", frame(WINDOW, 0, 0, b"123"), SIZE),
                ("window before the headers", window(1, 5), PROTOCOL), ("reset before the headers", frame(RESET, 0, 1, b"1234"), PROTOCOL),
                ("short reset", get(1, "/health") + frame(RESET, 0, 1, b"123"), SIZE), ("reset for no stream", frame(RESET, 0, 0, b"1234"), PROTOCOL),
                ("priority for no stream", frame(PRIORITY, 0, 0, b"12345"), PROTOCOL), ("short goodbye", frame(GO_AWAY, 0, 0, b"1234567"), SIZE)):
            with self.subTest(name), self.peer() as peer:
                peer.send(wrong)
                self.assertEqual(peer.ends(), code)
        for name, first in (("no settings", PREFACE + ping), ("answer first", PREFACE + frame(SETTINGS, ACK)), ("other start", PREFACE.replace(b"SM", b"MS") + settings())):
            with self.subTest(name), self.peer(first) as peer:
                self.assertEqual(peer.ends(), PROTOCOL)
        # Errors that are about one stream leave the others alone, and what nobody knows is passed over.
        with self.peer() as peer:
            peer.send(frame(PRIORITY, 0, 9, b"1234"), frame(PRIORITY, 0, 9, b"\0\0\0\x09\0"), get(11, "/never"), window(11, (1 << 31) - 1), get(13, "/never"), window(13, 0),
                      frame(99, 255, 17, b"?"), settings(other=5), frame(PRIORITY, 0, 15, b"\0\0\0\0\0"), get(15, "/health"), ping)
            self.assertEqual(peer.answer(15).body, b"fine")
            self.assertEqual([peer.answer(stream).reset for stream in (9, 11, 13)], [PROTOCOL, FLOW, PROTOCOL])
            peer.settle()
            self.assertEqual((peer.pongs, peer.gone), ([b"12345678", b"settled?", b"settled?"], None))
            # Headers for a request that is whole, before its answer and after it.
            peer.send(get(17, "/never"), get(17, "/health"))
            self.assertEqual(peer.answer(17).reset, CLOSED)
            peer.send(get(15, "/health"))
            self.assertEqual(peer.ends(), CLOSED)

    def test_requests_that_make_no_sense(self) -> None:
        method, scheme, path, host = (":method", "POST"), (":scheme", "http"), (":path", "/echo"), (":authority", "localhost")
        whole = (method, scheme, path, host)
        with self.peer() as peer:
            stream = 1
            for name, headers, body in (
                    ("no method", (scheme, path, host), b""), ("no scheme", (method, path, host), b""), ("no path", (method, scheme, host), b""),
                    ("empty path", (method, scheme, (":path", ""), host), b""), ("two paths", (*whole, path), b""), ("unknown", (*whole, (":version", "2")), b""),
                    ("status", (*whole, (":status", "200")), b""), ("late", (method, scheme, ("x", "1"), path, host), b""), ("capital", (*whole, ("X-Big", "1")), b""),
                    ("connection", (*whole, ("connection", "close")), b""), ("keep-alive", (*whole, ("keep-alive", "5")), b""),
                    ("chunked", (*whole, ("transfer-encoding", "chunked")), b""), ("upgrade", (*whole, ("upgrade", "websocket")), b""), ("te", (*whole, ("te", "gzip")), b""),
                    ("two hosts", (*whole, ("host", "example.org")), b""), ("line end", (*whole, ("x", "a\r\nb: c")), b""), ("zero", (*whole, ("x", "a\0")), b""),
                    ("blank", (*whole, ("x", " a")), b""), ("colon", (*whole, ("x:y", "a")), b""), ("too short", (*whole, ("content-length", "4")), b"abc"),
                    ("too long", (*whole, ("content-length", "2")), b"abc"), ("no body", (*whole, ("content-length", "2")), None)):
                with self.subTest(name):
                    peer.send(frame(HEADERS, END_HEADERS | (END if body is None else 0), stream, block(*headers)), *([] if body is None else [frame(DATA, END, stream, body)]))
                    self.assertEqual(peer.answer(stream).reset, PROTOCOL)
                stream += 2
            for name, headers, status in (
                    ("other host", (method, scheme, path, (":authority", "evil.example")), 421), ("no host", (method, scheme, path), 400), ("same host", (*whole, ("host", "LOCALHOST")), 200),
                    ("only a host", (method, scheme, path, ("host", "example.org")), 200), ("unknown method", ((":method", "BREW"), scheme, path, host), 501),
                    ("connect", ((":method", "CONNECT"), host), 501), ("server in the path", (method, scheme, (":path", "http://localhost/echo"), host), 400),
                    ("two lengths", (*whole, ("content-length", "0"), ("content-length", "0")), 400), ("no number", (*whole, ("content-length", "+0")), 400),
                    ("long", (*whole, *((f"x-{at}", "v" * 1000) for at in range(16))), 431), ("many", (*whole, *((f"x-{at}", "") for at in range(200))), 431),
                    ("trailers", (*whole, ("te", "trailers")), 200)):
                with self.subTest(name):
                    sent = block(*headers)
                    peer.send(frame(HEADERS, END, stream, sent[:16000]), frame(MORE, END_HEADERS, stream, sent[16000:]))
                    self.assertEqual(peer.status(stream), status)
                stream += 2
            trailers = frame(HEADERS, END_HEADERS | END, stream, block(("x-sum", "1")))
            peer.send(post(stream, "/echo"), frame(DATA, 0, stream, b"abc"), trailers)
            self.assertEqual(peer.answer(stream).body, b"abc")
            stream += 2
            peer.send(post(stream, "/echo"), frame(DATA, 0, stream, b"abc"), frame(HEADERS, END_HEADERS, stream, block(("x-sum", "1"))))
            self.assertEqual(peer.answer(stream).reset, PROTOCOL)
            stream += 2
            peer.send(get(stream, "/", ("cookie", "a=1"), ("cookie", "b=2")))
            self.assertEqual(peer.answer(stream).body, b"localhost - - a=1; b=2")
            stream += 2
            # An answer that comes before the end of the request: the rest isn't wanted, and headers behind it change nothing.
            peer.send(post(stream, "/echo", ("content-length", "99999999")), frame(DATA, 0, stream, b"abc"))
            self.assertEqual(peer.status(stream), 413)
            while peer.streams[stream].reset is None:
                peer.read()
            peer.send(frame(DATA, 0, stream, b"abc"), frame(HEADERS, END_HEADERS | END, stream, block(("x-sum", "1"))), get(stream + 2, "/health"))
            self.assertEqual((peer.streams[stream].reset, peer.answer(stream + 2).body, peer.gone), (NO_ERROR, b"fine", None))

    def test_windows(self) -> None:
        with self.peer(PREFACE + settings(window=5), gives=False) as peer:
            def body(count: int) -> bytes:
                return peer.body_of(1, count=count)
            peer.send(get(1, "/files/a.txt"))
            self.assertEqual(body(5), b"hello")
            peer.send(window(1, 2))
            self.assertEqual(body(7), b"hello f")
            # Seven are out, so three less than nothing are left, and then one.
            peer.send(settings(window=2))
            self.assertEqual(body(7), b"hello f")
            peer.send(window(1, 3))
            self.assertEqual(body(7), b"hello f")
            peer.send(settings(window=3))
            self.assertEqual(body(8), b"hello fi")
            peer.send(settings(window=100))
            self.assertEqual((peer.answer(1).body, peer.streams[1].reset), (b"hello file\n", None))
        big = os.urandom(200000)
        (self.folder / "big").write_bytes(big)
        with self.peer(PREFACE + settings(window=1 << 20), gives=False) as peer:
            peer.send(get(1, "/files/big"), get(3, "/files/big"))
            self.assertEqual(len(peer.body_of(1, 3, count=65535)), 65535)
            got = len(peer.streams[1].body), len(peer.streams[3].body)
            self.assertGreater(min(got), 16000)
            peer.send(window(0, 1 << 20))
            self.assertEqual([peer.answer(stream).body == big for stream in (1, 3)], [True, True])

    def test_a_fixed_answer_allocates_nothing(self) -> None:
        with self.peer() as peer:
            streams = itertools.count(1, 2)

            def answers(path: str, count: int) -> bytes:
                for _ in range(count):
                    stream = next(streams)
                    peer.send(get(stream, path))
                    body = peer.answer(stream).body
                return body
            answers("/health", 10)
            before = int(answers("/allocations", 1))
            answers("/health", 1000)
            # The handler that tells the number needs some itself.
            self.assertLess(int(answers("/allocations", 1)) - before, 100)

    def test_floods(self) -> None:
        def reset(stream: int, code: int = CANCEL) -> bytes:
            return frame(RESET, 0, stream, struct.pack(">I", code))
        ping, odd = frame(PING, data=b"12345678"), range(1, 6001, 2)
        for name, many in (
                ("requests taken back", b"".join(get(stream, "/never") + reset(stream) for stream in odd)),
                ("requests that are wrong", b"".join(frame(HEADERS, END_HEADERS | END, stream, block((":method", "GET"))) for stream in odd)),
                ("more than there is room for", b"".join(get(stream, "/never") for stream in odd)), ("pings", ping * 5000), ("settings", settings(window=70000) * 5000),
                ("priorities", frame(PRIORITY, 0, 1, b"\0\0\0\0\0") * 5000), ("unknown", frame(99) * 5000), ("empty data", post(1, "/echo") + frame(DATA, 0, 1) * 5000),
                ("small windows", get(1, "/never") + window(1, 1) * 5000), ("parts of headers", frame(HEADERS, 0, 1) + frame(MORE, 0, 1) * 5000),
                ("endless headers", frame(HEADERS, 0, 1) + frame(MORE, 0, 1, b"\0\1a\1b" * 3000) * 20)):
            with self.subTest(name), self.peer() as peer:
                with contextlib.suppress(ConnectionResetError, BrokenPipeError):
                    peer.send(many)
                self.assertEqual(peer.ends(), CALM)
        # One long value in the table, named over and over in a short block.
        bomb = asks("/health") + block(("x", "v" * 4000), first=0x40) + b"\xbe" * 10000
        with self.peer() as peer:
            peer.send(frame(HEADERS, END_HEADERS | END, 1, bomb), get(3, "/health"))
            self.assertEqual((peer.status(1), peer.answer(3).body), (431, b"fine"))
            peer.send(*(get(stream, "/never") for stream in range(5, 209, 2)))
            self.assertEqual([peer.answer(stream).reset for stream in (205, 207)], [REFUSED] * 2)
            self.assertFalse({stream for stream in range(5, 205) if stream in peer.streams})

    def test_time_limits(self) -> None:
        (self.folder / "big").write_bytes(bytes(100000))
        with self.peer(gives=False) as stuck, self.peer() as idle, self.peer(gives=False) as slow, self.peer() as waits, self.peer(PREFACE[:20]) as silent:
            start = time.monotonic()
            stuck.send(get(1, "/files/big"))
            idle.send(get(1, "/health"))
            slow.send(frame(HEADERS, 0, 1, asks("/health")))
            waits.send(get(1, "/never"))
            self.assertEqual(idle.answer(1).body, b"fine")
            self.assertEqual(slow.ends(), CALM)
            self.assertEqual(waits.status(1), 504)
            silent.ends()
            self.assertLess(time.monotonic() - start, 2.4)
            self.assertEqual(idle.ends(), NO_ERROR)
            self.assertGreater(time.monotonic() - start, 2.3)
            self.assertEqual((stuck.answer(1).reset, len(stuck.streams[1].body)), (CANCEL, 65535))
            self.assertGreater(time.monotonic() - start, 9)

    def test_stop(self) -> None:
        with self.peer() as busy, self.peer() as idle:
            idle.settle()
            busy.send(get(1, "/later/last"), get(3, "/news"))
            busy.settle()
            assert self.server.stdin is not None
            self.server.stdin.write("\n")
            self.server.stdin.flush()
            self.assertEqual((idle.ends(), idle.last), (NO_ERROR, 0))
            self.assertEqual((busy.answer(1).body, busy.answer(3).ended), (b"last", True))
            self.assertEqual((busy.ends(), busy.last), (NO_ERROR, 3))
        self.assertEqual(self.stop(), ["stopped, early"])
