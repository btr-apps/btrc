"""desktop_portal.py <seconds>: plays the desktop portal on the session bus of DBUS_SESSION_BUS_ADDRESS, for tests/test_qt.py. It owns
org.freedesktop.portal.Desktop, answers Settings.Read, ReadOne and ReadAll, and then changes what a person wishes, once a second.
It prints what it was asked, and needs nothing but Python's own library.
"""

from __future__ import annotations

import os
import re
import select
import socket
import struct
import sys
import time

SETTINGS = "org.freedesktop.portal.Settings"
PATH = "/org/freedesktop/portal/desktop"
SPACE = "org.freedesktop.appearance"
now = {"color-scheme": 0, "contrast": 0, "reduced-motion": 0}
changes = [("contrast", 1), ("reduced-motion", 1), ("contrast", 0), ("reduced-motion", 0), ("color-scheme", 1), ("contrast", 1)]


class Out:
    def __init__(self):
        self.b = bytearray()

    def align(self, n):
        self.b += b"\0" * (-len(self.b) % n)

    def u32(self, v):
        self.align(4)
        self.b += struct.pack("<I", v)

    def string(self, s):
        self.u32(len(s.encode()))
        self.b += s.encode() + b"\0"

    def signature(self, s):
        self.b += bytes([len(s)]) + s.encode() + b"\0"

    def value(self, v, depth=0):  # a variant with a u, or with a variant around it
        self.signature("v" * depth + "u" if depth == 0 else "v")
        self.value(v, depth - 1) if depth else self.u32(v)


def array(out, align, fill):
    out.u32(0)
    at = len(out.b) - 4
    out.align(align)
    start = len(out.b)
    fill()
    struct.pack_into("<I", out.b, at, len(out.b) - start)


serial = 0


def message(kind, body, sign, **fields):
    global serial
    serial += 1
    out = Out()
    out.b += bytes([ord("l"), kind, 0, 1]) + struct.pack("<II", len(body.b), serial)
    codes = {"path": (1, "o"), "interface": (2, "s"), "member": (3, "s"), "error": (4, "s"), "reply": (5, "u"), "to": (6, "s")}

    def fill():
        for name, value in fields.items():
            code, text = codes[name]
            out.align(8)
            out.b += bytes([code])
            out.signature(text)
            out.u32(value) if text == "u" else out.string(value)
        if sign:
            out.align(8)
            out.b += bytes([8])
            out.signature("g")
            out.signature(sign)
    array(out, 8, fill)
    out.align(8)
    return bytes(out.b + body.b)


def read_header(data):
    """The fields of a message by their code, as far as this needs them."""
    end = "<" if data[0] == ord("l") else ">"
    [length] = struct.unpack_from(end + "I", data, 12)
    at, stop, fields = 16, 16 + length, {}
    while at < stop:
        at += -at % 8
        code, n = data[at], data[at + 1]
        sign = data[at + 2:at + 2 + n].decode()
        at += 3 + n
        if sign == "g":
            n = data[at]
            fields[code] = data[at + 1:at + 1 + n].decode()
            at += n + 2
        else:
            at += -at % 4
            [n] = struct.unpack_from(end + "I", data, at)
            at += 4
            fields[code] = n
            if sign in "so":
                fields[code] = data[at:at + n].decode()
                at += n + 1
    return end, fields


def strings(end, body, sign):
    """The strings of a body of `s` and `as`."""
    at, found = 0, []
    def one():
        nonlocal at
        at += -at % 4
        [n] = struct.unpack_from(end + "I", body, at)
        at += 5 + n
        return body[at - 1 - n:at - 1].decode()
    for each in re.findall("as|s", sign):
        if each == "s":
            found.append(one())
        else:
            [n] = struct.unpack_from(end + "I", body, at)
            at += 4
            stop, inner = at + n, []
            while at < stop:
                inner.append(one())
            found.append(inner)
    return found


def main() -> None:
    address = os.environ["DBUS_SESSION_BUS_ADDRESS"]
    path = re.search(r"unix:(path|abstract)=([^,;]+)", address)
    bus = socket.socket(socket.AF_UNIX)
    bus.connect(("\0" if path[1] == "abstract" else "") + path[2])
    bus.sendall(b"\0AUTH EXTERNAL " + str(os.getuid()).encode().hex().encode() + b"\r\n")
    assert bus.recv(4096).startswith(b"OK"), "the bus doesn't take us"
    bus.sendall(b"BEGIN\r\n")
    driver = dict(path="/org/freedesktop/DBus", interface="org.freedesktop.DBus", to="org.freedesktop.DBus")
    bus.sendall(message(1, Out(), "", member="Hello", **driver))
    name = Out()
    name.string("org.freedesktop.portal.Desktop")
    name.u32(4)
    bus.sendall(message(1, name, "su", member="RequestName", **driver))
    begin, asked_at, held, left = time.monotonic(), None, b"", list(changes)
    print("portal: there", flush=True)
    while time.monotonic() < begin + float(sys.argv[1]):
        if left and asked_at is not None and time.monotonic() >= asked_at + 3.0 + (len(changes) - len(left)):
            key, value = left.pop(0)
            now[key] = value
            out = Out()
            out.string(SPACE)
            out.string(key)
            out.value(value)
            bus.sendall(message(4, out, "ssv", path=PATH, interface=SETTINGS, member="SettingChanged"))
            print(f"portal: {key} is {value} now", flush=True)
        if not select.select([bus], [], [], 0.05)[0]:
            continue
        new = bus.recv(65536)
        if not new:
            break
        held += new
        while len(held) >= 16:
            end = "<" if held[0] == ord("l") else ">"
            length, number, fields = struct.unpack_from(end + "III", held, 4)
            start = 16 + fields + (-fields % 8)
            if len(held) < start + length:
                break
            data, held = held[:start + length], held[start + length:]
            end, head = read_header(data)
            if data[1] != 1:
                continue
            member, sender, out = head.get(3), head.get(7), Out()
            asked = strings(end, data[start:], head.get(8, "")) if head.get(2) == SETTINGS else []
            if head.get(2) == SETTINGS and asked_at is None:
                asked_at = time.monotonic()  # an app is there, so the changes begin
            print(f"portal: asked for {head.get(2)}.{member} {asked}", flush=True)
            if member == "ReadAll" and head.get(2) == SETTINGS:
                def keys():
                    for key, value in now.items():
                        out.align(8)
                        out.string(key)
                        out.value(value)

                def spaces():
                    out.align(8)
                    out.string(SPACE)
                    array(out, 8, keys)
                array(out, 8, spaces)
                answer = message(2, out, "a{sa{sv}}", reply=number, to=sender)
            elif member in ("Read", "ReadOne") and asked[:1] == [SPACE] and asked[1] in now:
                out.value(now[asked[1]], 1 if member == "Read" else 0)  # Read has a variant in a variant
                answer = message(2, out, "v", reply=number, to=sender)
            else:
                out.string("not in this portal")
                answer = message(3, out, "s", error="org.freedesktop.DBus.Error.UnknownMethod", reply=number, to=sender)
            bus.sendall(answer)


if __name__ == "__main__":
    main()
