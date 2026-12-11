"""Binary AST streams, byte-identical with the self-hosted compiler's codec.

A stream is a string table, node bytes and position bytes. The layout of each
constructor comes from the generated ``binary_schema`` table, the same schema
that generates btrcc's ``generated/ast/Codec.btrc``. See
docs/design/modular-compilation.md, "Interface file format".
"""

from __future__ import annotations

import struct
from collections.abc import Callable
from typing import Any

import src.compiler.python.syntax.ast.generated as generated_ast

from ...lexer.lexer import LiteralDecoder
from .binary_schema import CONSTRUCTORS, ELIDABLE_BODIES, ELIDED_TAG

_BY_NAME = {name: (tag, fields) for name, tag, fields in CONSTRUCTORS}
_BY_TAG = {tag: (getattr(generated_ast, name), fields) for name, tag, fields in CONSTRUCTORS}
_BOOLS = {name: tuple(field for field, kind in fields if kind == "bool") for name, _tag, fields in CONSTRUCTORS}


def _varint(out: bytearray, value: int) -> None:
    if value < 0:
        raise ValueError("binary AST: negative varint")
    while value >= 0x80:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)


def _zigzag(value: int) -> int:
    # The self-hosted encoder zigzags a 64-bit value; wider ones cannot occur.
    if not -(1 << 63) <= value < (1 << 63):
        raise ValueError("binary AST: integer outside 64 bits")
    return ((-value - 1) << 1) | 1 if value < 0 else value << 1


class AstBinaryWriter:
    """Write one binary AST stream."""

    def __init__(
        self,
        callable_body: Callable[[Any], str] | None = None,
        line_map: Callable[[int], int] | None = None,
    ) -> None:
        self.nodes = bytearray()
        self.positions = bytearray()
        self._strings: list[str] = []
        self._index: dict[str, int] = {}
        self._callable_body = callable_body
        self._line_map = line_map
        self._template_depth = 0

    def string_index(self, value: str) -> int:
        """The string table index of ``value``, adding it when new."""
        return self._intern(value)

    def _intern(self, value: str) -> int:
        index = self._index.get(value)
        if index is None:
            index = len(self._strings)
            self._strings.append(value)
            self._index[value] = index
        return index

    def encode(self, node: Any) -> None:
        nodes = self.nodes
        if node is None:
            nodes.append(0)
            return
        name = type(node).__name__
        tag, fields = _BY_NAME[name]
        _varint(nodes, tag)
        bools = _BOOLS[name]
        if bools:
            flags = 0
            for index, field in enumerate(bools):
                if getattr(node, field):
                    flags |= 1 << index
            _varint(nodes, flags)
        template = bool(getattr(node, "generic_params", None))
        if template:
            self._template_depth += 1
        for field, kind in fields:
            if kind in ("bool", "provenance"):
                continue
            value = getattr(node, field)
            if kind == "node":
                if (
                    value is not None
                    and (name, field) in ELIDABLE_BODIES
                    and self._callable_body is not None
                    and self._template_depth == 0
                ):
                    _varint(nodes, ELIDED_TAG)
                    _varint(nodes, self._intern(self._callable_body(node)))
                else:
                    self.encode(value)
            elif kind == "nodelist":
                _varint(nodes, len(value))
                for item in value:
                    self.encode(item)
            elif kind == "str":
                _varint(nodes, self._intern(value))
            elif kind == "optstr":
                _varint(nodes, 0 if value is None or value == "" else self._intern(value) + 1)
            elif kind == "strlist":
                _varint(nodes, len(value))
                for item in value:
                    _varint(nodes, self._intern(item))
            elif kind == "int":
                _varint(nodes, _zigzag(int(value)))
            elif kind == "derived-int":
                if not node.raw:
                    _varint(nodes, _zigzag(int(value)))
            elif kind == "float":
                nodes.extend(struct.pack("<d", float(value)))
            elif kind == "line":
                line = int(value)
                if self._line_map is not None and line > 0:
                    line = self._line_map(line)
                _varint(self.positions, _zigzag(line))
            elif kind == "column":
                _varint(self.positions, _zigzag(int(value)))
            else:
                raise ValueError(f"binary AST: unknown field kind {kind}")
        if template:
            self._template_depth -= 1

    def string_table(self) -> bytes:
        out = bytearray()
        _varint(out, len(self._strings))
        for value in self._strings:
            data = value.encode("utf-8", errors="surrogatepass")
            _varint(out, len(data))
            out.extend(data)
        return bytes(out)


class AstBinaryReader:
    """Read one binary AST stream written by either compiler."""

    def __init__(self, table: bytes, nodes: bytes, positions: bytes) -> None:
        self._nodes = memoryview(nodes)
        self._offset = 0
        self._positions = memoryview(positions)
        self._position_offset = 0
        view = memoryview(table)
        at = [0]
        count = self._read(view, at)
        strings = []
        for _ in range(count):
            length = self._read(view, at)
            start = at[0]
            if start + length > len(view):
                raise ValueError("binary AST: string table overruns its section")
            strings.append(bytes(view[start : start + length]).decode("utf-8", errors="surrogatepass"))
            at[0] = start + length
        self._strings = strings

    @staticmethod
    def _read(view: memoryview, at: list[int]) -> int:
        value = 0
        shift = 0
        cursor = at[0]
        while True:
            if cursor >= len(view) or shift > 63:
                raise ValueError("binary AST: truncated varint")
            byte = view[cursor]
            cursor += 1
            value |= (byte & 0x7F) << shift
            if not byte & 0x80:
                break
            shift += 7
        at[0] = cursor
        return value

    def _varint(self) -> int:
        at = [self._offset]
        value = self._read(self._nodes, at)
        self._offset = at[0]
        return value

    @staticmethod
    def _unzigzag(value: int) -> int:
        return -(value >> 1) - 1 if value & 1 else value >> 1

    def _position(self) -> int:
        at = [self._position_offset]
        value = self._read(self._positions, at)
        self._position_offset = at[0]
        return self._unzigzag(value)

    def at_end(self) -> bool:
        return self._offset == len(self._nodes)

    def decode(self) -> Any:
        tag = self._varint()
        if tag == 0:
            return None
        if tag == ELIDED_TAG:
            self._string()
            return generated_ast.Block(statements=[])
        entry = _BY_TAG.get(tag)
        if entry is None:
            raise ValueError("binary AST: unknown node kind")
        node_type, fields = entry
        values: dict[str, Any] = {}
        bools = _BOOLS[node_type.__name__]
        if bools:
            flags = self._varint()
            for index, field in enumerate(bools):
                values[field] = bool(flags & (1 << index))
        for field, kind in fields:
            if kind == "bool":
                continue
            if kind == "provenance":
                values[field] = None
            elif kind == "node":
                values[field] = self.decode()
            elif kind == "nodelist":
                values[field] = [self.decode() for _ in range(self._count())]
            elif kind == "str":
                values[field] = self._string()
            elif kind == "optstr":
                index = self._varint()
                values[field] = None if index == 0 else self._string_at(index - 1)
            elif kind == "strlist":
                values[field] = [self._string() for _ in range(self._count())]
            elif kind == "int":
                values[field] = self._unzigzag(self._varint())
            elif kind == "derived-int":
                raw = values["raw"]
                values[field] = LiteralDecoder.parse_integer_value(raw) if raw else self._unzigzag(self._varint())
            elif kind == "float":
                if self._offset + 8 > len(self._nodes):
                    raise ValueError("binary AST: truncated float")
                values[field] = struct.unpack_from("<d", self._nodes, self._offset)[0]
                self._offset += 8
            elif kind in ("line", "column"):
                values[field] = self._position()
            else:
                raise ValueError(f"binary AST: unknown field kind {kind}")
        return node_type(**values)

    def _count(self) -> int:
        value = self._varint()
        if value > len(self._nodes) - self._offset:
            raise ValueError("binary AST: count exceeds the stream")
        return value

    def _string(self) -> str:
        return self._string_at(self._varint())

    def _string_at(self, index: int) -> str:
        if index >= len(self._strings):
            raise ValueError("binary AST: string index out of range")
        return self._strings[index]
