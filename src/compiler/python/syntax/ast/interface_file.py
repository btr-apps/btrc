"""The interface file of one import group, byte-identical with btrcc's InterfaceFile.

See src/compiler/btrc/syntax/InterfaceFile.btrc for the layout and
docs/design/modular-compilation.md, section 4.
"""

from __future__ import annotations

import hashlib
from bisect import bisect_left
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from . import generated as generated_ast
from .binary import AstBinaryReader, AstBinaryWriter
from .binary_schema import CONSTRUCTORS, ELIDED_TAG

# Version 3 records export decorators on VarDeclStmt.
VERSION = 3
_TAGS = {name: tag for name, tag, _fields in CONSTRUCTORS}
_NAMED = {name for name, _tag, fields in CONSTRUCTORS if ("name", "str") in fields}


class InterfaceFile:
    """Write one group's interface file."""

    @staticmethod
    def write(
        declarations: Iterable[Any],
        callable_body: Callable[[Any], str] | None,
        *,
        line_map: Callable[[int], int] | None = None,
        modular_bodies: bool = False,
    ) -> bytes:
        writer = AstBinaryWriter(callable_body=callable_body, line_map=line_map, keep_modular_bodies=modular_bodies)
        entries: list[tuple[int, bytes, int, str, int, int, int]] = []
        ordinals: dict[tuple[int, str], int] = {}
        for declaration in declarations:
            node_offset = len(writer.nodes)
            position_offset = len(writer.positions)
            keep_whole = (
                modular_bodies
                and isinstance(declaration, generated_ast.ClassDecl)
                and (declaration.is_aspect or bool(declaration.generic_value_params))
            )
            if keep_whole:
                writer.enter_template()
            writer.encode(declaration)
            if keep_whole:
                writer.leave_template()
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
        AstBinaryWriter.write_varint(names, len(entries))
        for kind, _encoded, ordinal, name, node_offset, node_length, position_offset in entries:
            for value in (kind, writer.string_index(name), ordinal, node_offset, node_length, position_offset):
                AstBinaryWriter.write_varint(names, value)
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
        AstBinaryWriter.write_varint(out, version)
        AstBinaryWriter.write_varint(out, len(sections))
        offset = 0
        for index, section in enumerate(sections, start=1):
            AstBinaryWriter.write_varint(out, index)
            AstBinaryWriter.write_varint(out, offset)
            AstBinaryWriter.write_varint(out, len(section))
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
        view = memoryview(data)
        at = [len(magic)]

        def varint() -> int:
            return AstBinaryReader.read_varint(view, at)

        version = varint()
        rows = []
        count = varint()
        if count > (len(data) - at[0]) // 67:
            raise ValueError("container: truncated section table")
        total = 0
        for expected in range(1, count + 1):
            index, offset, length = varint(), varint(), varint()
            digest = data[at[0] : at[0] + 64]
            at[0] += 64
            if index != expected or offset != total:
                raise ValueError("container: sections out of order")
            total += length
            rows.append((offset, length, digest))
        base = at[0]
        if total != len(data) - base:
            raise ValueError("container: wrong payload length")
        result = []
        for offset, length, digest in rows:
            section = bytes(data[base + offset : base + offset + length])
            if hashlib.sha256(section).hexdigest().encode("ascii") != digest:
                raise ValueError("container: section digest mismatch")
            result.append(section)
        return version, tuple(result)


@dataclass(slots=True)
class _InterfaceEntry:
    key: tuple[int, str, int]
    offset: int
    length: int
    position: int
    position_end: int = 0


class InterfaceIndex:
    """Decode only the declarations a consumer requests from one verified group."""

    def __init__(self, data: bytes, *, line_map: Callable[[int], int] | None = None):
        version, sections = InterfaceFile.sections(data, b"BTRI")
        if version != VERSION or len(sections) != 4:
            raise ValueError("interface file: unsupported layout")
        table, names, nodes, positions = sections
        self._nodes = memoryview(nodes)
        self._positions = memoryview(positions)
        reader = AstBinaryReader(table, names, b"", strict_text=True, line_map=line_map)
        self._reader = reader
        entries: list[_InterfaceEntry] = []
        for _ in range(reader.count()):
            kind = reader.varint()
            name = reader.string()
            ordinal = reader.varint()
            key = (kind, name, ordinal)
            if not 0 < kind < ELIDED_TAG or (entries and key <= entries[-1].key):
                raise ValueError("interface file: unordered entry")
            expected = entries[-1].key[2] + 1 if entries and key[:2] == entries[-1].key[:2] else 0
            if ordinal != expected:
                raise ValueError("interface file: invalid ordinal")
            entries.append(_InterfaceEntry(key, reader.varint(), reader.varint(), reader.varint()))
        if not reader.at_end():
            raise ValueError("interface file: trailing index bytes")
        # Names are sorted by key. Node and position streams follow source order.
        offset, position = len(nodes), len(positions)
        self._source_order = sorted(entries, key=lambda item: item.offset)
        for entry in reversed(self._source_order):
            if not entry.length or entry.offset + entry.length != offset or entry.position > position:
                raise ValueError("interface file: invalid entry bounds")
            entry.position_end = position
            offset, position = entry.offset, entry.position
        if offset or position:
            raise ValueError("interface file: unindexed bytes")
        self._entries = entries

    def lookup(self, kind: int, name: str, ordinal: int = 0) -> Any:
        """Return a fresh declaration, or None when the key is absent."""
        key = (kind, name, ordinal)
        index = bisect_left(self._entries, key, key=lambda item: item.key)
        if index == len(self._entries) or self._entries[index].key != key:
            return None
        return self._decode_entry(self._entries[index])

    def _decode_entry(self, entry: _InterfaceEntry) -> Any:
        kind, name, _ordinal = entry.key
        self._reader.select(
            self._nodes[entry.offset : entry.offset + entry.length],
            self._positions[entry.position : entry.position_end],
        )
        node = self._reader.decode()
        actual = type(node).__name__
        if (
            not self._reader.at_end(positions=True)
            or _TAGS.get(actual) != kind
            or (node.name if actual in _NAMED else "") != name
        ):
            raise ValueError("interface file: declaration disagrees with index")
        return node

    def decode_all(self, elided_markers: dict[int, str] | None = None) -> list[Any]:
        """Decode every declaration in source order, recording elided blocks and their consumed parameters."""
        previous = self._reader.elided_markers
        self._reader.elided_markers = elided_markers
        result: list[Any] = []
        try:
            for entry in self._source_order:
                node = self._decode_entry(entry)
                if elided_markers is not None:
                    self._hydrate_elided_transfers(node, elided_markers)
                result.append(node)
        finally:
            self._reader.elided_markers = previous
        return result

    @classmethod
    def _hydrate_elided_transfers(cls, declaration: Any, elided_markers: dict[int, str]) -> None:
        if isinstance(declaration, generated_ast.FunctionDecl):
            cls._hydrate_callable(declaration, elided_markers)
        elif isinstance(declaration, generated_ast.ClassDecl):
            for member in declaration.members:
                if isinstance(member, generated_ast.MethodDecl):
                    cls._hydrate_callable(member, elided_markers)

    @staticmethod
    def _hydrate_callable(callable_: Any, elided_markers: dict[int, str]) -> None:
        body = callable_.body
        if body is None or id(body) not in elided_markers:
            return
        marker = elided_markers[id(body)]
        pos = marker.find("consumed=")
        if pos < 0:
            return
        tail = marker[pos + 9 :]
        if not tail:
            return
        params = callable_.params
        for part in tail.split(","):
            trimmed = part.strip()
            if not trimmed:
                continue
            index = int(trimmed)
            if 0 <= index < len(params):
                body.statements.append(
                    generated_ast.ReleaseStmt(expr=generated_ast.Identifier(name=params[index].name))
                )
