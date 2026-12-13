"""Explicit, session-local commands for interactive LLDB and GDB users."""

from __future__ import annotations

from .lldb import LldbSession
from .symbols import MethodSymbol, TraceFrame


class LldbBacktrace:
    """Print the selected thread's frames with btrc method names."""

    def __init__(self, debugger, internal_dict):
        pass

    def __call__(self, debugger, command, exe_ctx, result):
        if command.strip():
            result.SetError("usage: btrc-bt")
            return
        thread = exe_ctx.GetThread()
        if not thread.IsValid():
            result.SetError("select a stopped thread first")
            return
        for index, frame in enumerate(thread):
            line = frame.GetLineEntry()
            location = TraceFrame(
                frame.GetPC(),
                frame.GetFunctionName() or frame.GetDisplayFunctionName() or "??",
                LldbSession._filespec_path(line.GetFileSpec()),
                line.GetLine(),
                line.GetColumn(),
            )
            result.AppendMessage(f"#{index} {location}")


class GdbMethodFilter:
    """Decorate frames in the current program space, preserving the filter chain."""

    name = "btrc-methods"
    priority = 50
    enabled = True

    @classmethod
    def install(cls):
        import gdb

        gdb.current_progspace().frame_filters[cls.name] = cls()

    def filter(self, frames):
        from gdb.FrameDecorator import FrameDecorator

        class SourceFrame(FrameDecorator):
            def function(self):
                name = super().function()
                if not isinstance(name, str):
                    return name
                return MethodSymbol.display(name, self.filename() or "", self.line() or 0)

        return map(SourceFrame, frames)
