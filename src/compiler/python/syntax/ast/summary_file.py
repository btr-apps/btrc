"""The summary file of one import group, byte-identical with btrcc's SummaryFile.

See src/compiler/btrc/syntax/SummaryFile.btrc for the layout and
docs/design/modular-compilation.md, section 5.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from .binary import AstBinaryReader, AstBinaryWriter
from .interface_file import InterfaceFile

VERSION = 5
MAGIC = b"BTRS"


@dataclass(frozen=True)
class CallableSummary:
    """What a caller in another group may know of one callable without reading its body."""

    label: str
    # The canonical blocking category its body is inferred to reach, "" for none.
    blocking: str = ""
    # Its first realtime witness when a forbidden effect is reachable from it:
    # the effect's category ("" when realtime-safe), its operation, and the
    # labels of the calls that lead there.
    realtime_category: str = ""
    realtime_operation: str = ""
    realtime_path: tuple[str, ...] = ()
    # No call to it returns: every path through its body throws or calls such a callable.
    diverges: bool = False
    # Indices of the owned parameters its body consumes, ascending.
    consumed: tuple[int, ...] = ()
    # Indices of its raw-carrier parameters proven borrow-only, ascending.
    borrow_only: tuple[int, ...] = ()


class SummaryFile:
    """Write and read one group's summary file."""

    @staticmethod
    def write(callables: Iterable[CallableSummary]) -> bytes:
        ordered = sorted(callables, key=lambda summary: summary.label.encode("utf-8", errors="surrogatepass"))
        writer = AstBinaryWriter()
        body = bytearray()
        AstBinaryWriter.write_varint(body, len(ordered))
        for summary in ordered:
            AstBinaryWriter.write_varint(body, writer.string_index(summary.label))
            AstBinaryWriter.write_varint(body, writer.string_index(summary.blocking))
            AstBinaryWriter.write_varint(body, writer.string_index(summary.realtime_category))
            AstBinaryWriter.write_varint(body, writer.string_index(summary.realtime_operation))
            AstBinaryWriter.write_varint(body, len(summary.realtime_path))
            for label in summary.realtime_path:
                AstBinaryWriter.write_varint(body, writer.string_index(label))
            AstBinaryWriter.write_varint(body, 1 if summary.diverges else 0)
            for indices in (summary.consumed, summary.borrow_only):
                AstBinaryWriter.write_varint(body, len(indices))
                for index in indices:
                    AstBinaryWriter.write_varint(body, index)
        return InterfaceFile.container(MAGIC, VERSION, (writer.string_table(), bytes(body)))

    @staticmethod
    def read(data: bytes) -> tuple[CallableSummary, ...]:
        version, sections = InterfaceFile.sections(data, MAGIC)
        if version != VERSION or len(sections) != 2:
            raise ValueError(f"summary file: unsupported version {version}")
        table, body = sections
        reader = AstBinaryReader(table, body, b"", strict_text=True)
        result: list[CallableSummary] = []
        for _ in range(reader.count()):
            label = reader.string()
            if not label or (result and label <= result[-1].label):
                raise ValueError("summary file: unordered callable")
            blocking, category, operation = reader.string(), reader.string(), reader.string()
            path = tuple(reader.string() for _ in range(reader.count()))
            diverges = reader.varint()
            if diverges > 1:
                raise ValueError("summary file: invalid divergence flag")
            consumed = SummaryFile._indices(reader)
            borrow_only = SummaryFile._indices(reader)
            result.append(
                CallableSummary(label, blocking, category, operation, path, bool(diverges), consumed, borrow_only)
            )
        if not reader.at_end():
            raise ValueError("summary file: trailing callable bytes")
        return tuple(result)

    @staticmethod
    def _indices(reader: AstBinaryReader) -> tuple[int, ...]:
        result = []
        for _ in range(reader.count()):
            index = reader.varint()
            if index > 0x7FFFFFFF or (result and index <= result[-1]):
                raise ValueError("summary file: invalid parameter index")
            result.append(index)
        return tuple(result)
