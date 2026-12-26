"""Windows 11 in a virtual machine that somebody else started: this only uses it. `BTRC_WINDOWS_LIVE` names the script that a
guest has for that, in the folder that also has its `wine`. Without the variable it's the guest in ~/.cache/btrc/work/win-live.
A program gets no input and no variables there, and all of its output comes when it has ended, as two parts.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from tests import real_headers

from . import Device, Streams, through

LIVE = Path(os.environ.get("BTRC_WINDOWS_LIVE") or Path.home() / ".cache/btrc/work/win-live/bin/windows-live.sh")


class Guest(Device):
    target, processor = "windows", "x86_64"

    def missing(self) -> str:
        if sys.platform != "linux" or not LIVE.with_name("wine").exists():
            return f"no Windows guest runs here: there is no {LIVE.with_name('wine')}"
        return "" if real_headers.zig() else "a program for Windows needs zig"

    def compiler(self) -> tuple[list[str], Path | None]:
        zig, headers = real_headers.zig()
        return [str(zig), "cc", "-target", f"{self.processor}-windows-gnu"], headers / "any-windows-any"

    def run(self, program: Path, arguments: list[str], timeout: float, room: Path, streams: Streams, variables: dict[str, str]) -> int:
        own = room / f"{program.stem}.exe"  # the guest gets what stands beside the program, and gives that back
        shutil.copy2(program, own)
        try:
            with through([LIVE.with_name("wine"), own, *arguments], streams, os.environ | variables) as process:
                try:
                    return process.wait(timeout)
                except subprocess.TimeoutExpired:
                    process.kill()
                    raise TimeoutError("It wrote:") from None
        finally:
            own.unlink()


DEVICE = Guest
