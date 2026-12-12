"""The interface file of one import group, byte-identical with btrcc's InterfaceFile.

See src/compiler/btrc/syntax/InterfaceFile.btrc for the layout and
docs/design/modular-compilation.md, section 4.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable
from typing import Any

from .binary import AstBinaryWriter, _varint
from .binary_schema import CONSTRUCTORS

VERSION = 1
_TAGS = {name: tag for name, tag, _fields in CONSTRUCTORS}
_NAMED = {name for name, _tag, fields in CONSTRUCTORS if ("name", "str") in fields}


class InterfaceFile:
    """Write one group's interface file."""

    @staticmethod
    def write(declarations: Iterable[Any], callable_body: Callable[[Any], str]) -> bytes:
        writer = AstBinaryWriter(callable_body=callable_body)
        entries: list[tuple[int, bytes, int, str, int, int, int]] = []
        ordinals: dict[tuple[int, str], int] = {}
        for declaration in declarations:
            node_offset = len(writer.nodes)
            position_offset = len(writer.positions)
            writer.encode(declaration)
            kind_name = type(declaration).__name__
            kind = _TAGS[kind_name]
            name = declaration.name if kind_name in _NAMED else ""
            ordinal = ordinals.get((kind, name), 0)
            ordinals[(kind, name)] = ordinal + 1
            encoded = name.encode("utf-8", errors="surrogatepass")
            entries.append(
                (kind, encoded, ordinal, name, node_offset, len(writer.nodes) - node_offset, position_offset)
            )
        entries.sort(key=lambda entry: entry[:3])
        names = bytearray()
        _varint(names, len(entries))
        for kind, _encoded, ordinal, name, node_offset, node_length, position_offset in entries:
            for value in (kind, writer.string_index(name), ordinal, node_offset, node_length, position_offset):
                _varint(names, value)
        sections = (writer.string_table(), bytes(names), bytes(writer.nodes), bytes(writer.positions))
        return InterfaceFile.container(b"BTRI", VERSION, sections)

    @staticmethod
    def container(magic: bytes, version: int, sections: Iterable[bytes]) -> bytes:
        """``magic``, the version, a section table and the sections, numbered from 1.

        The table holds per section its number, its offset from the end of the
        table, its length and its SHA-256 as 64 hex digits.
        """
        sections = tuple(sections)
        out = bytearray(magic)
        _varint(out, version)
        _varint(out, len(sections))
        offset = 0
        for index, section in enumerate(sections, start=1):
            _varint(out, index)
            _varint(out, offset)
            _varint(out, len(section))
            out.extend(hashlib.sha256(section).hexdigest().encode("ascii"))
            offset += len(section)
        for section in sections:
            out.extend(section)
        return bytes(out)

    @staticmethod
    def sections(data: bytes, magic: bytes) -> tuple[int, tuple[bytes, ...]]:
        """The version and sections of a container ``container`` wrote; ValueError when malformed."""
        if data[: len(magic)] != magic:
            raise ValueError("container: wrong magic")
        at = [len(magic)]

        def varint() -> int:
            value, shift = 0, 0
            while True:
                if at[0] >= len(data):
                    raise ValueError("container: truncated")
                byte = data[at[0]]
                at[0] += 1
                value |= (byte & 0x7F) << shift
                if byte < 0x80:
                    return value
                shift += 7

        version = varint()
        rows = []
        for expected in range(1, varint() + 1):
            index, offset, length = varint(), varint(), varint()
            digest = bytes(data[at[0] : at[0] + 64]).decode("ascii")
            at[0] += 64
            if index != expected:
                raise ValueError("container: sections out of order")
            rows.append((offset, length, digest))
        base = at[0]
        result = []
        for offset, length, digest in rows:
            section = bytes(data[base + offset : base + offset + length])
            if len(section) != length or hashlib.sha256(section).hexdigest() != digest:
                raise ValueError("container: section digest mismatch")
            result.append(section)
        return version, tuple(result)
