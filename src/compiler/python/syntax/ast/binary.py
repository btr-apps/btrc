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


class AstBinaryWriter:
    """Write one binary AST stream."""

    @staticmethod
    def write_varint(out: bytearray, value: int) -> None:
        if value < 0:
            raise ValueError("binary AST: negative varint")
        while value >= 0x80:
            out.append((value & 0x7F) | 0x80)
            value >>= 7
        out.append(value)

    @staticmethod
    def _zigzag(value: int) -> int:
        # The self-hosted encoder zigzags a 64-bit value; wider ones cannot occur.
        if not -(1 << 63) <= value < (1 << 63):
            raise ValueError("binary AST: integer outside 64 bits")
        return ((-value - 1) << 1) | 1 if value < 0 else value << 1

    def __init__(
        self,
        callable_body: Callable[[Any], str] | None = None,
        line_map: Callable[[int], int] | None = None,
        *,
        keep_modular_bodies: bool = False,
    ) -> None:
        self.nodes = bytearray()
        self.positions = bytearray()
        self._strings: list[str] = []
        self._index: dict[str, int] = {}
        self._callable_body = callable_body
        self._line_map = line_map
        self._keep_modular_bodies = keep_modular_bodies
        self._template_depth = 0

    def enter_template(self) -> None:
        self._template_depth += 1

    def leave_template(self) -> None:
        self._template_depth -= 1

    def _elides(self, node: Any, name: str) -> bool:
        if self._callable_body is None or self._template_depth > 0:
            return False
        if self._keep_modular_bodies:
            if getattr(node, "generic_value_params", None):
                return False
            if name == "MethodDecl" and getattr(node, "name", "") == "__del__":
                return False
            if getattr(node, "gpu", None) is not None or bool(getattr(node, "dsp_mode", "")):
                return False
        return True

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
        self.write_varint(nodes, tag)
        bools = _BOOLS[name]
        if bools:
            flags = 0
            for index, field in enumerate(bools):
                if getattr(node, field):
                    flags |= 1 << index
            self.write_varint(nodes, flags)
        template = bool(getattr(node, "generic_params", None))
        if template:
            self._template_depth += 1
        for field, kind in fields:
            if kind in ("bool", "provenance"):
                continue
            value = getattr(node, field)
            if kind == "node":
                if value is not None and (name, field) in ELIDABLE_BODIES and self._elides(node, name):
                    self.write_varint(nodes, ELIDED_TAG)
                    self.write_varint(nodes, self._intern(self._callable_body(node)))
                else:
                    self.encode(value)
            elif kind == "nodelist":
                self.write_varint(nodes, len(value))
                for item in value:
                    self.encode(item)
            elif kind == "str":
                self.write_varint(nodes, self._intern(value))
            elif kind == "optstr":
                self.write_varint(nodes, 0 if value is None or value == "" else self._intern(value) + 1)
            elif kind == "strlist":
                self.write_varint(nodes, len(value))
                for item in value:
                    self.write_varint(nodes, self._intern(item))
            elif kind == "int":
                self.write_varint(nodes, self._zigzag(int(value)))
            elif kind == "derived-int":
                if not node.raw:
                    self.write_varint(nodes, self._zigzag(int(value)))
            elif kind == "float":
                nodes.extend(struct.pack("<d", float(value)))
            elif kind == "line":
                line = int(value)
                if self._line_map is not None and line > 0:
                    line = self._line_map(line)
                self.write_varint(self.positions, self._zigzag(line))
            elif kind == "column":
                self.write_varint(self.positions, self._zigzag(int(value)))
            else:
                raise ValueError(f"binary AST: unknown field kind {kind}")
        if template:
            self._template_depth -= 1

    def string_table(self) -> bytes:
        out = bytearray()
        self.write_varint(out, len(self._strings))
        for value in self._strings:
            data = value.encode("utf-8", errors="surrogatepass")
            self.write_varint(out, len(data))
            out.extend(data)
        return bytes(out)


class AstBinaryReader:
    """Read one binary AST stream written by either compiler."""

    def __init__(
        self,
        table: bytes,
        nodes: bytes,
        positions: bytes,
        *,
        strict_text: bool = False,
        line_map: Callable[[int], int] | None = None,
        elided_markers: dict[int, str] | None = None,
    ) -> None:
        self._line_map = line_map
        self.elided_markers = elided_markers
        self.select(nodes, positions)
        view = memoryview(table)
        at = [0]
        count = self.read_varint(view, at)
        if count > len(view) - at[0]:
            raise ValueError("binary AST: string count exceeds the table")
        strings = []
        for _ in range(count):
            length = self.read_varint(view, at)
            start = at[0]
            if start + length > len(view):
                raise ValueError("binary AST: string table overruns its section")
            raw = bytes(view[start : start + length])
            value = raw.decode("utf-8", errors="strict" if strict_text else "surrogatepass")
            if strict_text and "\0" in value:
                raise ValueError("binary AST: invalid text")
            strings.append(value)
            at[0] = start + length
        if at[0] != len(view):
            raise ValueError("binary AST: trailing string table bytes")
        self._strings = strings

    def select(self, nodes: bytes | memoryview, positions: bytes | memoryview) -> None:
        """Select another entry that uses the same string table."""
        self._nodes = memoryview(nodes)
        self._offset = 0
        self._positions = memoryview(positions)
        self._position_offset = 0

    @staticmethod
    def read_varint(view: memoryview, at: list[int]) -> int:
        """Read exactly one canonical unsigned 64-bit LEB128 value."""
        value = 0
        shift = 0
        cursor = at[0]
        while True:
            if cursor >= len(view) or shift > 63:
                raise ValueError("binary AST: truncated varint")
            byte = view[cursor]
            cursor += 1
            if (shift == 63 and byte > 1) or (shift > 0 and byte == 0):
                raise ValueError("binary AST: invalid varint")
            value |= (byte & 0x7F) << shift
            if not byte & 0x80:
                break
            shift += 7
        at[0] = cursor
        return value

    def varint(self) -> int:
        at = [self._offset]
        value = self.read_varint(self._nodes, at)
        self._offset = at[0]
        return value

    @staticmethod
    def _unzigzag(value: int) -> int:
        return -(value >> 1) - 1 if value & 1 else value >> 1

    def _position(self) -> int:
        at = [self._position_offset]
        value = self.read_varint(self._positions, at)
        if value > 0xFFFFFFFF:
            raise ValueError("binary AST: position out of range")
        self._position_offset = at[0]
        return self._unzigzag(value)

    def at_end(self, *, positions: bool = False) -> bool:
        return self._offset == len(self._nodes) and (not positions or self._position_offset == len(self._positions))

    def decode(self) -> Any:
        tag = self.varint()
        if tag == 0:
            return None
        if tag == ELIDED_TAG:
            marker = self.string()
            block = generated_ast.Block(statements=[])
            if self.elided_markers is not None:
                self.elided_markers[id(block)] = marker
            return block
        entry = _BY_TAG.get(tag)
        if entry is None:
            raise ValueError("binary AST: unknown node kind")
        node_type, fields = entry
        values: dict[str, Any] = {}
        bools = _BOOLS[node_type.__name__]
        if bools:
            flags = self.varint()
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
                values[field] = [self.decode() for _ in range(self.count())]
            elif kind == "str":
                values[field] = self.string()
            elif kind == "optstr":
                index = self.varint()
                values[field] = None if index == 0 else self._string_at(index - 1)
            elif kind == "strlist":
                values[field] = [self.string() for _ in range(self.count())]
            elif kind == "int":
                values[field] = self._unzigzag(self.varint())
            elif kind == "derived-int":
                raw = values["raw"]
                values[field] = LiteralDecoder.parse_integer_value(raw) if raw else self._unzigzag(self.varint())
            elif kind == "float":
                if self._offset + 8 > len(self._nodes):
                    raise ValueError("binary AST: truncated float")
                values[field] = struct.unpack_from("<d", self._nodes, self._offset)[0]
                self._offset += 8
            elif kind in ("line", "column"):
                value = self._position()
                if kind == "line" and value > 0 and self._line_map is not None:
                    value = self._line_map(value)
                values[field] = value
            else:
                raise ValueError(f"binary AST: unknown field kind {kind}")
        return node_type(**values)

    def count(self) -> int:
        value = self.varint()
        if value > len(self._nodes) - self._offset:
            raise ValueError("binary AST: count exceeds the stream")
        return value

    def string(self) -> str:
        return self._string_at(self.varint())

    def _string_at(self, index: int) -> str:
        if index >= len(self._strings):
            raise ValueError("binary AST: string index out of range")
        return self._strings[index]
