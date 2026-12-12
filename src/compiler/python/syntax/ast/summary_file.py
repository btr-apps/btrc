"""The summary file of one import group, byte-identical with btrcc's SummaryFile.

See src/compiler/btrc/syntax/SummaryFile.btrc for the layout and
docs/design/modular-compilation.md, section 5.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from .binary import AstBinaryWriter, _varint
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
        _varint(body, len(ordered))
        for summary in ordered:
            _varint(body, writer.string_index(summary.label))
            _varint(body, writer.string_index(summary.blocking))
            _varint(body, writer.string_index(summary.realtime_category))
            _varint(body, writer.string_index(summary.realtime_operation))
            _varint(body, len(summary.realtime_path))
            for label in summary.realtime_path:
                _varint(body, writer.string_index(label))
            _varint(body, 1 if summary.diverges else 0)
            for indices in (summary.consumed, summary.borrow_only):
                _varint(body, len(indices))
                for index in indices:
                    _varint(body, index)
        return InterfaceFile.container(MAGIC, VERSION, (writer.string_table(), bytes(body)))

    @staticmethod
    def read(data: bytes) -> tuple[CallableSummary, ...]:
        version, sections = InterfaceFile.sections(data, MAGIC)
        if version != VERSION or len(sections) != 2:
            raise ValueError(f"summary file: unsupported version {version}")
        strings_section, body = sections
        at = [0]

        def varint(view: bytes) -> int:
            value, shift = 0, 0
            while True:
                byte = view[at[0]]
                at[0] += 1
                value |= (byte & 0x7F) << shift
                if byte < 0x80:
                    return value
                shift += 7

        strings = []
        for _ in range(varint(strings_section)):
            length = varint(strings_section)
            strings.append(strings_section[at[0] : at[0] + length].decode("utf-8", errors="surrogatepass"))
            at[0] += length
        at[0] = 0
        result = []
        for _ in range(varint(body)):
            label, blocking, category, operation = (strings[varint(body)] for _ in range(4))
            path = tuple(strings[varint(body)] for _ in range(varint(body)))
            diverges = varint(body) == 1
            consumed = tuple(varint(body) for _ in range(varint(body)))
            borrow_only = tuple(varint(body) for _ in range(varint(body)))
            result.append(CallableSummary(label, blocking, category, operation, path, diverges, consumed, borrow_only))
        return tuple(result)
