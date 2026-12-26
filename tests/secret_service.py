"""secret_service.py <way>: plays the store of a Linux desktop, the Secret Service of freedesktop.org, on the bus of
DBUS_SESSION_BUS_ADDRESS, for tests/test_system_secrets.py. It needs nothing but Python's own library, and `way` says what it does:

    open      asks nothing
    locked    asks the person, who unlocks it, before it gives or takes a secret, each time
    refused   asks the person, who refuses
    leaves    ends while it asks the person
    empty     has no collection yet, and asks the person before it makes one
    replaced  has another path for its entry whenever somebody wants the secret, the first three times
    damaged   gives each secret with a wrong bit
    weak=<n>  answers with the public key n, which gives the secret key away

It prints each method that is called. If a message has the text SECRET, it prints that too.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import socket
import struct
import sys
import time

NAME, PATH = "org.freedesktop.secrets", "/org/freedesktop/secrets"
COLLECTION, PROMPT = f"{PATH}/collection/test", f"{PATH}/prompt/p1"
SECRET = b"not for the bus"
PRIME = int("FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E088A67CC74020BBEA63B139B22514A08798E3404DDEF9519B3CD3A431B302B0A6DF25F14374FE1356D6"
            "D51C245E485B576625E7EC6F44C42E9A637ED6B0BFF5CB6F406B7EDEE386BFB5A899FA5AE9F24117C4B1FE649286651ECE65381FFFFFFFFFFFFFFFF", 16)
SIZES = {"y": 1, "b": 4, "n": 2, "q": 2, "i": 4, "u": 4, "x": 8, "t": 8, "d": 8}
CODES = {"y": "B", "b": "I", "n": "h", "q": "H", "i": "i", "u": "I", "x": "q", "t": "Q", "d": "d"}


def types(text: str) -> list[str]:
    """The types in a row of them, each as its letters."""
    found, at = [], 0
    while at < len(text):
        end = at
        while text[end] == "a":
            end += 1
        depth = text[end] in "({"
        end += 1
        while depth:
            depth += (text[end] in "({") - (text[end] in ")}")
            end += 1
        found.append(text[at:end])
        at = end
    return found


def aligned(kind: str) -> int:
    return 8 if kind[0] in "({" else 1 if kind[0] in "gv" else SIZES.get(kind[0], 4)


def write(out: bytearray, kind: str, value) -> None:
    out += bytes(-len(out) % aligned(kind))
    if kind in CODES:
        out += struct.pack("<" + CODES[kind], value)
    elif kind in "so":
        out += struct.pack("<I", len(value.encode())) + value.encode() + b"\0"
    elif kind == "g":
        out += bytes([len(value)]) + value.encode() + b"\0"
    elif kind == "v":
        write(out, "g", value[0])
        write(out, *value)
    elif kind[0] == "a":
        out += bytes(4)
        at = len(out)
        out += bytes(-len(out) % aligned(kind[1:]))
        start = len(out)
        for each in value.items() if isinstance(value, dict) else value:
            write(out, kind[1:], each)
        struct.pack_into("<I", out, at - 4, len(out) - start)
    else:
        for each, part in zip(types(kind[1:-1]), value, strict=True):
            write(out, each, part)


def read(data: bytes, at: int, kind: str) -> tuple[object, int]:
    """The value of this type at `at`, and where it ends."""
    at += -at % aligned(kind)
    if kind in CODES:
        return struct.unpack_from("<" + CODES[kind], data, at)[0], at + SIZES[kind]
    if kind in "sog":
        length, at = (data[at], at + 1) if kind == "g" else (struct.unpack_from("<I", data, at)[0], at + 4)
        return data[at:at + length].decode(), at + length + 1
    if kind == "v":
        inner, at = read(data, at, "g")
        return read(data, at, inner)
    if kind[0] == "a":
        length = struct.unpack_from("<I", data, at)[0]
        at += 4 + -(at + 4) % aligned(kind[1:])
        end, found = at + length, []
        if kind == "ay":
            return data[at:end], end
        while at < end:
            each, at = read(data, at, kind[1:])
            found.append(each)
        return (dict(found) if kind[1] == "{" else found), end
    found = []
    for each in types(kind[1:-1]):
        value, at = read(data, at, each)
        found.append(value)
    return found, at


def product(a: int, b: int) -> int:
    made = 0
    for i in range(8):
        made ^= a * (b >> i & 1)
        a = a << 1 ^ (a >> 7) * 0x11B
    return made


TURNED = [next((b for b in range(256) if product(a, b) == 1), 0) for a in range(256)]
TIMES = {n: [product(a, n) for a in range(256)] for n in (2, 3, 9, 11, 13, 14)}
BOX = [b ^ (b << 1 | b >> 7) & 255 ^ (b << 2 | b >> 6) & 255 ^ (b << 3 | b >> 5) & 255 ^ (b << 4 | b >> 4) & 255 ^ 0x63 for b in TURNED]
BACK = [BOX.index(b) for b in range(256)]


class AES:
    """AES-128 as FIPS 197 writes it, with CBC and the padding of PKCS #7."""

    def __init__(self, key: bytes):
        words, constant = [list(key[i:i + 4]) for i in range(0, 16, 4)], 1
        for i in range(4, 44):
            word = words[-1]
            if i % 4 == 0:
                word = [BOX[b] for b in word[1:] + word[:1]]
                word[0] ^= constant
                constant = product(constant, 2)
            words.append([a ^ b for a, b in zip(word, words[-4])])
        self.keys = [sum(words[i:i + 4], []) for i in range(0, 44, 4)]

    def block(self, data: bytes) -> bytes:
        state = [a ^ b for a, b in zip(data, self.keys[0])]
        for turn, key in enumerate(self.keys[1:], 1):
            state = [BOX[state[(i + 4 * (i % 4)) % 16]] for i in range(16)]
            if turn < 10:
                state = [TIMES[2][state[i]] ^ TIMES[3][state[c + (i + 1) % 4]] ^ state[c + (i + 2) % 4] ^ state[c + (i + 3) % 4] for i in range(16) for c in [i - i % 4]]
            state = [a ^ b for a, b in zip(state, key)]
        return bytes(state)

    def back(self, data: bytes) -> bytes:
        state = [a ^ b for a, b in zip(data, self.keys[10])]
        for turn in range(9, -1, -1):
            state = [BACK[state[(i - 4 * (i % 4)) % 16]] for i in range(16)]
            state = [a ^ b for a, b in zip(state, self.keys[turn])]
            if turn:
                state = [TIMES[14][state[i]] ^ TIMES[11][state[c + (i + 1) % 4]] ^ TIMES[13][state[c + (i + 2) % 4]] ^ TIMES[9][state[c + (i + 3) % 4]]
                         for i in range(16) for c in [i - i % 4]]
        return bytes(state)

    def seal(self, start: bytes, text: bytes) -> bytes:
        text += bytes([16 - len(text) % 16]) * (16 - len(text) % 16)
        made = [start]
        for i in range(0, len(text), 16):
            made.append(self.block(bytes(a ^ b for a, b in zip(text[i:i + 16], made[-1]))))
        return b"".join(made[1:])

    def open(self, start: bytes, sealed: bytes) -> bytes:
        parts = [start, *(sealed[i:i + 16] for i in range(0, len(sealed), 16))]
        text = b"".join(bytes(a ^ b for a, b in zip(self.back(part), last)) for last, part in zip(parts, parts[1:]))
        return text[:-text[-1]]


class Refused(Exception):
    pass


class Store:
    def __init__(self, way: str):
        self.way, self.locked, self.has, self.number, self.moves = way, way in ("locked", "refused", "leaves"), way != "empty", 1, 3 if way == "replaced" else 0
        self.items: dict[str, tuple[dict, bytes]] = {}
        self.ciphers: dict[str, AES] = {}  # one for each session
        self.serial, self.asks, self.after = 0, ("ao", []), None
        self.bus = socket.socket(socket.AF_UNIX)
        self.bus.connect(re.search(r"path=([^,;]+)", os.environ["DBUS_SESSION_BUS_ADDRESS"])[1])
        self.bus.sendall(b"\0AUTH EXTERNAL " + str(os.getuid()).encode().hex().encode() + b"\r\nBEGIN\r\n")
        self.input = self.bus.makefile("rb")
        assert self.input.readline().startswith(b"OK")
        for method, sign, values in (("Hello", "", ()), ("RequestName", "su", (NAME, 4))):
            self.send(1, sign, values, {1: ("o", "/org/freedesktop/DBus"), 2: ("s", "org.freedesktop.DBus"), 3: ("s", method), 6: ("s", "org.freedesktop.DBus")})

    def send(self, kind: int, sign: str, values: tuple, fields: dict[int, tuple]) -> None:
        self.serial += 1
        body, head = bytearray(), bytearray()
        write(body, f"({sign})", values) if sign else None
        head += struct.pack("<BBBBII", ord("l"), kind, 0, 1, len(body), self.serial)
        write(head, "a(yv)", [*fields.items(), *([(8, ("g", sign))] if sign else [])])
        head += bytes(-len(head) % 8)
        self.look(bytes(body))
        self.bus.sendall(head + body)

    def look(self, body: bytes) -> None:
        if SECRET in body:
            print("a message has the secret", flush=True)

    def run(self) -> None:
        print("ready", flush=True)
        while len(head := self.input.read(16)) == 16:
            kind, (length, serial, fields) = head[1], struct.unpack_from("<III", head, 4)
            rest = self.input.read(fields + -fields % 8 + length)
            named = {code: value for code, value in read(head[:12] + head[12:] + rest, 12, "a(yv)")[0]}
            body = rest[fields + -fields % 8:]
            self.look(body)
            if kind == 1:
                method = named[3]
                print(method, flush=True)
                sign, values = named.get(8, ""), []
                if sign:
                    values = read(body, 0, f"({sign})")[0]
                try:
                    answers, given = self.answer(named[1], method, values)
                    self.send(2, answers, given, {5: ("u", serial), 6: ("s", named[7])})
                except Refused as error:
                    self.send(3, "s", ("it isn't there",), {4: ("s", str(error)), 5: ("u", serial), 6: ("s", named[7])})
                if method == "Prompt":
                    self.ask()

    def ask(self) -> None:
        """The person thinks for a moment, and answers."""
        time.sleep(1.5)
        if self.way == "leaves":
            sys.exit()
        if self.way != "refused":
            self.locked, self.has = False, True
        self.send(4, "bv", (self.way == "refused", self.asks), {1: ("o", PROMPT), 2: ("s", "org.freedesktop.Secret.Prompt"), 3: ("s", "Completed")})

    def lock(self) -> None:
        self.locked = self.way == "locked"

    def opened(self, sent: list) -> bytes:
        session, start, sealed, _ = sent
        return self.ciphers[session].open(start, sealed)

    def prompt(self, kind: str, value) -> str:
        self.asks = (kind, value)
        return PROMPT

    def answer(self, path: str, method: str, values: list) -> tuple[str, tuple]:
        match method:
            case "OpenSession":
                assert values[0] == "dh-ietf1024-sha256-aes128-cbc-pkcs7", values
                own = int.from_bytes(os.urandom(64))
                shared = pow(int.from_bytes(values[1]), own, PRIME).to_bytes(128)
                key = hmac.digest(hmac.digest(bytes(32), shared, hashlib.sha256), b"\1", hashlib.sha256)[:16]
                self.ciphers[session := f"{PATH}/session/s{len(self.ciphers)}"] = AES(key)
                public = int(self.way.partition("=")[2]) % PRIME if self.way.startswith("weak=") else pow(2, own, PRIME)
                return "vo", (("ay", public.to_bytes(128)), session)
            case "SearchItems":
                found = [path for path, (names, _) in self.items.items() if values[0].items() <= names.items()]
                return "aoao", ([], found) if self.locked else (found, [])
            case "Unlock":
                return "aoo", ([], self.prompt("ao", values[0])) if self.locked else (values[0], "/")
            case "Prompt":
                return "", ()
            case "ReadAlias":
                return "o", (COLLECTION if self.has else "/",)
            case "CreateCollection":
                return "oo", ("/", self.prompt("o", COLLECTION))
            case "CreateItem":
                names = values[0]["org.freedesktop.Secret.Item.Attributes"]
                assert values[2] and path == COLLECTION and not self.locked, (values[2], path)
                same = [path for path, (others, _) in self.items.items() if others == names]
                self.number += 1
                self.items[made := same[0] if same else f"{COLLECTION}/{self.number}"] = names, self.opened(values[1])
                self.lock()
                return "oo", (made, "/")
        if path not in self.items or self.locked:
            raise Refused(f"org.freedesktop.Secret.Error.{'IsLocked' if self.locked else 'NoSuchObject'}")
        names, secret = self.items[path]
        match method:
            case "GetSecret":
                if self.moves:
                    self.moves -= 1
                    self.number += 1
                    self.items = {f"{COLLECTION}/{self.number}": self.items.pop(path)}
                    raise Refused("org.freedesktop.Secret.Error.NoSuchObject")
                start = os.urandom(16)
                sealed = bytearray(start + self.ciphers[values[0]].seal(start, secret))
                if self.way == "damaged":
                    sealed[-17] ^= 128  # this turns the same bit of the last byte, which says how long the text is
                self.lock()
                return "(oayays)", ((values[0], sealed[:16], sealed[16:], "text/plain"),)
            case "SetSecret":
                self.items[path] = names, self.opened(values[0])
                return "", ()
            case "Delete":
                del self.items[path]
                return "o", ("/",)
        raise Refused("org.freedesktop.DBus.Error.UnknownMethod")


if __name__ == "__main__":
    Store(sys.argv[1]).run()
