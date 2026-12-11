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
        out = bytearray(b"BTRI")
        _varint(out, VERSION)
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
