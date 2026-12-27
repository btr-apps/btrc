"""What a program for Linux says about the system that it needs: a reader of it, and a writer of programs that have nothing but that."""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

NEEDED, TEXTS, RPATH, RUNPATH, VERSIONS, VERSION_COUNT = 1, 5, 15, 29, 0x6FFFFFFE, 0x6FFFFFFF
BASE = 0x400000


@dataclass
class Program:
    loader: str = ""
    needed: list[str] = field(default_factory=list)
    folders: list[str] = field(default_factory=list)
    versions: list[str] = field(default_factory=list)  # those of the C library

    @property
    def library_version(self) -> str:
        """The newest of them that is a number."""
        numbers = [each for each in self.versions if each.replace(".", "").isdigit()]
        return max(numbers, key=lambda each: [int(part) for part in each.split(".")], default="")


def write(program: Program, texts: tuple[str, ...] = (), run_path: int = RUNPATH) -> bytes:
    """A file for x86-64 that says what `program` does. `texts` are in it as its own. A name that is the end of a longer one has no place of its
    own, as linkers do it."""
    asked = [f"GLIBC_{version}" for version in program.versions]
    path, table = ":".join(program.folders), b"\0"
    for each in sorted({"libc.so.6", *program.needed, *asked, path}, key=len, reverse=True):
        if each.encode() + b"\0" not in table:
            table += each.encode() + b"\0"

    def named(name: str) -> int:
        return table.index(name.encode() + b"\0")
    start = 64 + 3 * 56
    versions = struct.pack("<HHIII", 1, len(asked), named("libc.so.6"), 16, 0) + b"".join(
        struct.pack("<IHHII", 0, 0, 2 + i, named(each), 16 * (i + 1 < len(asked))) for i, each in enumerate(asked))
    entries = b"".join(struct.pack("<qQ", *each) for each in [
        *((NEEDED, named(each)) for each in ["libc.so.6", *program.needed]), *([(run_path, named(path))] if path else []),
        (TEXTS, BASE + start), (VERSIONS, BASE + start + len(table)), (VERSION_COUNT, 1), (0, 0)])
    loader = program.loader.encode() + b"\0"
    body = table + versions + entries + loader + b"".join(each.encode() + b"\0" for each in texts)
    entries_start = start + len(table) + len(versions)
    parts = [(1, 0, start + len(body)), (2, entries_start, len(entries)),
             (3 if program.loader else 0, entries_start + len(entries), len(loader))]
    return (b"\x7fELF\2\1\1".ljust(16, b"\0") + struct.pack("<HHIQQQIHHHHHH", 3, 62, 1, 0, 64, 0, 0, 64, 56, len(parts), 0, 0, 0)
            + b"".join(struct.pack("<IIQQQQQQ", kind, 4, place, BASE + place, BASE + place, size, size, 8) for kind, place, size in parts)
            + body)


def read(data: bytes) -> Program:
    """What the headers of any program or library for 64 bits say."""
    assert data[:5] == b"\x7fELF\2", data[:5]
    found = Program()

    def text(at: int) -> str:
        return data[at:data.index(b"\0", at)].decode()
    start, = struct.unpack_from("<Q", data, 32)
    size, count = struct.unpack_from("<HH", data, 54)
    parts = [struct.unpack_from("<IIQQQQQQ", data, start + i * size) for i in range(count)]

    def place(address: int) -> int:
        return next(at + address - first for kind, _, at, first, _, length, *_ in parts if kind == 1 and first <= address < first + length)
    entries = []
    for kind, _, at, _, _, length, memory, _ in parts:
        if kind == 3:
            found.loader = data[at:at + length].decode().removesuffix("\0")
            assert length == memory and "\0" not in found.loader, (length, memory, found.loader)
        while kind == 2 and (entry := struct.unpack_from("<qQ", data, at))[0]:
            entries.append(entry)
            at += 16
    facts = dict(entries)
    if TEXTS not in facts:
        return found
    texts = place(facts[TEXTS])
    found.needed = [text(texts + value) for kind, value in entries if kind == NEEDED]
    found.folders = [each for kind, value in entries if kind in (RPATH, RUNPATH) for each in text(texts + value).split(":")]
    library = place(facts[VERSIONS]) if VERSIONS in facts else 0
    for _ in range(facts.get(VERSION_COUNT, 0)):
        _, versions, _, version, step = struct.unpack_from("<HHIII", data, library)
        version += library
        for _ in range(versions):
            *_, name, further = struct.unpack_from("<IHHII", data, version)
            if text(texts + name).startswith("GLIBC_"):
                found.versions.append(text(texts + name).removeprefix("GLIBC_"))
            version += further
        library += step
    return found
