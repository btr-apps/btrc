r"""Windows 11 in a virtual machine that somebody else started: this only uses it. `BTRC_WINDOWS_LIVE` names a script that the
guest has, in the folder beside its key and the number of its port. Without the variable it's the guest in ~/.cache/btrc/work/win-live.

Each program is a folder in C:\n there, with `run.ps1`, which starts it, and its own folder `work`. One session of ssh sends it, runs it
and brings it back, since a session takes a second or more. What has windows is started by a program that waits on the guest's desktop for
the file `go`. All of the input goes there before the start, and the output comes at the end, as two parts. The program reaches this
computer's TCP ports through ssh, as the guest has no other network.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import uuid
from pathlib import Path

from tests import real_headers

from . import Device, Streams

LIVE = Path(os.environ.get("BTRC_WINDOWS_LIVE") or Path.home() / ".cache/btrc/work/win-live/bin/windows-live.sh")
GUEST = LIVE.parents[1]
BUSY = 300  # seconds that the guest may take for an answer


def ssh(command: str = "", *before: str, input: Path | None = None, output: Path | None = None, wait: float = BUSY) -> str:
    """Runs a command of PowerShell in the guest, or with `before` what ssh itself does with these options."""
    port = str(json.loads((GUEST / "guest.json").read_text())["port"])
    options = {"IdentitiesOnly": "yes", "IdentityAgent": "none", "BatchMode": "yes", "StrictHostKeyChecking": "accept-new", "ConnectTimeout": 20,
               "UserKnownHostsFile": GUEST / "hosts", "LogLevel": "ERROR", "ControlMaster": "auto", "ControlPath": GUEST / "way", "ControlPersist": 60}
    words = ["ssh", "-F", "/dev/null", "-i", GUEST / "ssh-key", *(f"-o{name}={value}" for name, value in options.items()), "-p", port, *before]
    with open(input or os.devnull, "rb") as source, open(output or os.devnull, "wb") as sink:
        done = subprocess.run([*words, "btrc@127.0.0.1", *[command][:len(command)]], stdin=source, stdout=sink if output else subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=wait)
    if done.returncode:
        raise RuntimeError(f"the guest failed at {command or before}: {done.stderr.decode(errors='replace').strip()}")
    return "" if output else done.stdout.decode(errors="replace")


# Starts the program with the words in `line`, because cmd takes no line of more than 8191 characters and none with a line break. The
# variables come from a file for the same reason. A handle that is asked for keeps the exit status.
RUN = r"""$ErrorActionPreference = 'Stop'
(Get-Content -Raw -Encoding UTF8 {0}\variables | ConvertFrom-Json).PSObject.Properties | ForEach-Object {{ Set-Item "env:$($_.Name)" $_.Value }}
$given = @{{ FilePath = '{0}\{1}.exe'; WorkingDirectory = '{0}\work\{2}'; RedirectStandardInput = '{0}\in' }}
$line = Get-Content -Raw -Encoding UTF8 {0}\line
if ($line) {{ $given.ArgumentList = $line }}
$program = Start-Process @given -RedirectStandardOutput {0}\out -RedirectStandardError {0}\err -NoNewWindow -PassThru
$null = $program.Handle
$program.WaitForExit()
Set-Content {0}\exit.new $program.ExitCode
Move-Item {0}\exit.new {0}\exit
"""


class Guest(Device):
    target, processor = "windows", "x86_64"

    def missing(self) -> str:
        if sys.platform != "linux" or not (GUEST / "guest.json").exists():
            return f"no Windows guest runs here: there is no {GUEST / 'guest.json'}"
        return "" if real_headers.zig() else "a program for Windows needs zig"

    def compiler(self) -> tuple[list[str], Path | None]:
        zig, headers = real_headers.zig()
        return [str(zig), "cc", "-target", f"{self.processor}-windows-gnu"], headers / "any-windows-any"

    @staticmethod
    def folder() -> str:
        return f"C:/n/btrc-{os.getpid()}-{uuid.uuid4().hex[:12]}"

    @contextlib.contextmanager
    def reaching(self, ports: set[tuple[str, int]]):
        """Inside of `with`, these TCP ports of 127.0.0.1 in the guest lead to the same ones of this computer."""
        ways = [f"127.0.0.1:{port}:127.0.0.1:{port}" for kind, port in sorted(ports) if kind == "tcp"]
        if ways:
            ssh("exit 0")  # the connection that they become a part of
        for way in ways:
            ssh("", "-O", "forward", "-R", way)
        try:
            yield
        finally:
            for way in ways:
                with contextlib.suppress(RuntimeError):
                    ssh("", "-O", "cancel", "-R", way)

    def run(self, program: Path, arguments: list[str], timeout: float, room: Path, streams: Streams, variables: dict[str, str],
            place: str = ".", there: str = "") -> int:
        """`place` is the folder in `room` where the program starts, and `there` the folder in the guest."""
        there = there or self.folder()
        at = there.replace("/", "\\")
        given = os.fdopen(os.dup(streams.input), "rb").read() if isinstance(streams.input, int) and streams.input >= 0 else b""
        with tempfile.TemporaryDirectory(prefix="btrc-guest-") as folder:
            pack, back = Path(folder, "pack"), Path(folder, "back")
            with tarfile.open(pack, "w") as file:
                file.add(room, "work")
                file.add(os.path.realpath(program), f"{program.stem}.exe")
                for name, data in (("line", subprocess.list2cmdline(arguments).encode()), ("in", given), ("variables", json.dumps(variables).encode()),
                                   ("run.ps1", RUN.format(at, program.stem, place.replace("/", "\\")).encode()),
                                   ("line.cmd", f"@powershell -NoProfile -ExecutionPolicy Bypass -File {at}\\run.ps1".encode())):
                    (info := tarfile.TarInfo(name)).size = len(data)
                    file.addfile(info, io.BytesIO(data))
            # A program with windows needs the desktop, which only what waits there can give it. The others start sooner without it.
            has_windows = b"user32.dll" in program.read_bytes().lower()
            starts = f"Invoke-Expression (Get-Content -Raw {at}\\run.ps1)"
            if has_windows:
                starts = f"Set-Content {at}\\go 1; while (-not (Test-Path {at}\\exit)) {{ Start-Sleep -Milliseconds 50 }}"
            clears = f"Remove-Item -Recurse -Force {at} -ErrorAction SilentlyContinue; exit 0"
            try:
                ssh(f"New-Item -ItemType Directory -Force {at} | Out-Null; cmd /d /c tar -xf - -C {at}; {starts}; "
                    f"cmd /d /c tar -cf - -C {at} --exclude=*.exe work out err exit; {clears}", input=pack, output=back, wait=timeout)
            except subprocess.TimeoutExpired:
                ssh(f"Get-Process | Where-Object {{ $_.Path -like '{at}\\*' }} | Stop-Process -Force; Start-Sleep 1; "
                    f"Get-Content {at}\\out, {at}\\err; {clears}", output=back)
                streams.write(posix(back.read_bytes(), at, program.stem, there))
                raise TimeoutError("It wrote:") from None
            came = Path(folder, "came")
            with tarfile.open(back) as file:
                file.extractall(came, filter="data")
            for name, errors in (("out", False), ("err", True)):
                if (came / name).exists():
                    streams.write(posix((came / name).read_bytes(), at, program.stem, there), errors)
            if not (came / "exit").exists():
                raise RuntimeError(f"Windows didn't start {program.name}")
            for file in room.rglob("*"):  # Windows has no modes to give back
                if (same := came / "work" / file.relative_to(room)).exists() and not file.is_symlink():
                    same.chmod(file.stat().st_mode)
            room.rename(room.with_name("sent"))
            (came / "work").rename(room)
            return int((came / "exit").read_text().strip() or 0) & 0xFF


def posix(said: bytes, at: str, program: str, there: str) -> bytes:
    """What a program wrote, with the paths of its folder as they are on other systems."""
    said = said.replace(f"{at}\\{program}.exe".encode(), f"{there}/program".encode())
    return re.sub(re.escape(f"{at}\\work".encode()) + rb"([\\\w.+-]*)", lambda path: f"{there}/room".encode() + path[1].replace(b"\\", b"/"), said)


DEVICE = Guest
