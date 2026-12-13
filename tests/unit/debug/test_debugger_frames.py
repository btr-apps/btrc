"""Standalone debugger registrations and frame presentation."""

import sys
from pathlib import Path
from types import SimpleNamespace

from src.tools.debug.backend.frames import GdbMethodFilter, LldbBacktrace

SOURCE = Path(__file__).resolve().parents[2] / "native/debug/TraceStep.btrc"


def test_lldb_backtrace_keeps_columns_and_does_not_select_a_thread():
    class Thread(list):
        def IsValid(self):
            return bool(self)

    source = SimpleNamespace(GetDirectory=lambda: str(SOURCE.parent), GetFilename=lambda: SOURCE.name)
    line = SimpleNamespace(GetFileSpec=lambda: source, GetLine=lambda: 4, GetColumn=lambda: 3)
    frame = SimpleNamespace(
        GetPC=lambda: 123, GetFunctionName=lambda: "Trace_Point_read_value", GetLineEntry=lambda: line
    )
    messages = []
    errors = []
    output = SimpleNamespace(AppendMessage=messages.append, SetError=errors.append)
    command = LldbBacktrace(None, {})
    command(None, "", SimpleNamespace(GetThread=lambda: Thread([frame])), output)
    assert messages == [f"#0 0x7b Trace_Point.read_value at {SOURCE}:4:3"]
    assert errors == []
    command(None, "", SimpleNamespace(GetThread=Thread), output)
    command(None, "extra", None, output)
    assert errors == ["select a stopped thread first", "usage: btrc-bt"]


def test_gdb_registration_is_program_scoped_and_keeps_existing_frame_data(monkeypatch):
    class Decorator:
        def __init__(self, frame):
            self.frame = frame

        def function(self):
            return self.frame[0]

        def filename(self):
            return self.frame[1]

        def line(self):
            return self.frame[2]

    space = SimpleNamespace(frame_filters={"existing": object()})
    monkeypatch.setitem(sys.modules, "gdb", SimpleNamespace(current_progspace=lambda: space))
    monkeypatch.setitem(sys.modules, "gdb.FrameDecorator", SimpleNamespace(FrameDecorator=Decorator))
    GdbMethodFilter.install()
    assert set(space.frame_filters) == {"existing", "btrc-methods"}
    frames = space.frame_filters["btrc-methods"].filter(
        iter([("Trace_Point_read_value", str(SOURCE), 4), ("native_callback", "x.c", 10), (None, None, None)])
    )
    assert [(f.function(), f.filename(), f.line()) for f in frames] == [
        ("Trace_Point.read_value", str(SOURCE), 4),
        ("native_callback", "x.c", 10),
        (None, None, None),
    ]
