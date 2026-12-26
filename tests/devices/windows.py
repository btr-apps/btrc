r"""Windows 11 in a virtual machine that somebody else started: this only uses it. `BTRC_WINDOWS_LIVE` names a script that the
guest has, in the folder beside its key and the number of its port. Without the variable it's the guest in ~/.cache/btrc/work/win-live.

A program of ours stays on the guest's desktop, `agent`, and starts the others: it gets a program with its folder through one TCP port and
sends back what the program has changed there. All of the input goes there before the start, and the output comes at the end, as two parts.
The program reaches this computer's TCP ports through ssh, as the guest has no other network.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import io
import json
import os
import re
import socket
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
from pathlib import Path

from tests import real_headers

from . import ROOT, Device, Streams

LIVE = Path(os.environ.get("BTRC_WINDOWS_LIVE") or Path.home() / ".cache/btrc/work/win-live/bin/windows-live.sh")
GUEST = LIVE.parents[1]
BUSY = 300  # seconds that the guest may take for an answer
BESIDE = 2  # as many programs run there at the same time, since others use the guest too


def words(*more: str) -> list:
    """The start of a command of ssh, before the command for PowerShell in the guest."""
    port = str(json.loads((GUEST / "guest.json").read_text())["port"])
    options = {"IdentitiesOnly": "yes", "IdentityAgent": "none", "BatchMode": "yes", "StrictHostKeyChecking": "accept-new", "ConnectTimeout": 20,
               "UserKnownHostsFile": GUEST / "hosts", "LogLevel": "ERROR"}
    return ["ssh", "-F", "/dev/null", "-i", GUEST / "ssh-key", *(f"-o{name}={value}" for name, value in options.items()), "-p", port, *more, "btrc@127.0.0.1"]


def ssh(command: str, *before: str, input: Path = Path(os.devnull)) -> str:
    """Runs a command of PowerShell in the guest, or with `before` what ssh itself does with these options."""
    shared = ("-oControlMaster=auto", f"-oControlPath={GUEST / 'way'}", "-oControlPersist=60")
    with input.open("rb") as source:
        done = subprocess.run([*words(*shared, *before), *[command][:len(command)]], stdin=source, capture_output=True, timeout=BUSY)
    if done.returncode:
        raise RuntimeError(f"the guest failed at {command or before}: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout.decode(errors="replace")


# Runs what tests/devices/agent is, on the desktop: {0} is its folder, and the file `port` in it gets the port. The session of ssh lasts
# as long as the agent, its port leads there, and it removes the folder at the end.
START = """New-Item -ItemType Directory -Force {0}\\work | Out-Null
cmd /d /c tar -xf - -C {0}
Set-Content {0}\\go 1
while (-not (Test-Path {0}\\port)) {{ Start-Sleep -Milliseconds 50 }}
Get-Content {0}\\port"""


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

    def running(self) -> bool:
        return all(map(self.answers, range(BESIDE)))

    def answers(self, number: int) -> bool:
        """Whether an agent of this version is there."""
        state = self.home / f"agent-{number}.json"
        if not state.exists() or (known := json.loads(state.read_text()))["source"] != source():
            return False
        with socket.socket() as way:
            return way.connect_ex(("127.0.0.1", known["port"])) == 0 and Path(f"/proc/{known['ssh']}").exists()

    def start(self) -> None:
        program = self.built(ROOT / "tests/devices/agent")
        for number in range(BESIDE):
            if self.answers(number):
                continue
            at = self.folder().replace("/", "\\")
            with tempfile.NamedTemporaryFile(prefix="btrc-agent-") as pack:
                with tarfile.open(pack.name, "w") as file:
                    file.add(os.path.realpath(program), "agent.exe")
                    data = f"@{at}\\agent.exe {at}\\port > {at}\\said 2>&1".encode()
                    (info := tarfile.TarInfo("line.cmd")).size = len(data)
                    file.addfile(info, io.BytesIO(data))
                theirs = int(ssh(START.format(at), input=Path(pack.name)))
            with socket.socket() as free:
                free.bind(("127.0.0.1", 0))
                port = free.getsockname()[1]
            wait = f"Get-Process agent | Where-Object {{ $_.Path -like '{at}*' }} | Wait-Process; Remove-Item -Recurse -Force {at}"
            way = subprocess.Popen([*words("-oControlMaster=no", "-oControlPath=none", "-oExitOnForwardFailure=yes", "-oServerAliveInterval=30",
                                           "-L", f"127.0.0.1:{port}:127.0.0.1:{theirs}"), wait],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            (self.home / f"agent-{number}.json").write_text(json.dumps({"source": source(), "port": port, "ssh": way.pid}))
            end = time.monotonic() + BUSY
            while not self.answers(number):
                if way.poll() is not None or time.monotonic() > end:
                    raise RuntimeError(f"no way leads to the agent in {at}")
                time.sleep(0.1)

    @contextlib.contextmanager
    def agent(self):
        """The port of an agent that nobody else uses inside of `with`."""
        with contextlib.ExitStack() as opened:
            locks = [opened.enter_context(open(self.home / f"agent-{number}.lock", "w")) for number in range(BESIDE)]
            while (number := next(filter(lambda each: taken(locks[each]), range(BESIDE)), None)) is None:
                time.sleep(0.1)
            yield json.loads((self.home / f"agent-{number}.json").read_text())["port"]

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
        given = os.fdopen(os.dup(streams.input), "rb").read() if isinstance(streams.input, int) and streams.input >= 0 else b""
        files, data = [{"name": "work", "size": -1}], []
        for file in sorted(room.rglob("*")):
            if file.is_dir() or file.is_file():  # and not a link that leads nowhere
                files.append({"name": f"work/{file.relative_to(room)}", "size": -1 if file.is_dir() else file.stat().st_size})
                data += [] if file.is_dir() else [file.read_bytes()]
        files.append({"name": f"{program.stem}.exe", "size": len(own := program.read_bytes())})
        asked = json.dumps({"folder": there, "program": f"{there}/{program.stem}.exe", "arguments": arguments, "variables": variables, "place": place,
                            "millis": int(timeout * 1000), "input": len(given), "files": files}).encode()
        with self.agent() as port, socket.create_connection(("127.0.0.1", port), 60) as way, way.makefile("rb") as back:
            way.settimeout(timeout + BUSY)
            way.sendall(b"".join([struct.pack("<q", len(asked)), asked, *data, own, given]))
            size = back.read(8)
            if len(size) < 8:
                raise RuntimeError("the agent in the guest gave no answer")
            said = json.loads(back.read(struct.unpack("<q", size)[0]))
            if "why" in said:
                raise (TimeoutError if said["isLate"] else RuntimeError)(said["why"])
            output, errors = back.read(said["output"]), back.read(said["errors"])
            streams.write(posix(output, there, program.stem))
            streams.write(posix(errors, there, program.stem), errors=True)
            left = {each["name"] for each in said["files"]}
            for file in sorted(room.rglob("*"), reverse=True):
                if str(file.relative_to(room)) not in left and (file.is_dir() or file.is_file()):
                    file.rmdir() if file.is_dir() and not file.is_symlink() else file.unlink()
            for each in said["files"]:
                file = room / each["name"]
                if each["size"] < 0:
                    file.mkdir(parents=True, exist_ok=True)
                elif not each["isSame"]:
                    file.write_bytes(back.read(each["size"]))
        return said["exit"] & 0xFF


def taken(lock) -> bool:
    """Takes a lock if nobody has it. It's free again when the file is closed."""
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def source() -> str:
    """The version of the agent."""
    folder = ROOT / "tests/devices/agent"
    return hashlib.sha256(b"".join((folder / name).read_bytes() for name in ("btrc.toml", "Main.btrc"))).hexdigest()


def posix(said: bytes, there: str, program: str) -> bytes:
    """What a program wrote, with the paths of its folder as they are on other systems."""
    at = re.escape(there.encode()).replace(b"/", rb"[\\/]")
    said = re.sub(at + rb"[\\/]" + re.escape(f"{program}.exe".encode()), f"{there}/program".encode(), said)
    return re.sub(at + rb"[\\/]work([\\/\w.+-]*)", lambda path: f"{there}/room".encode() + path[1].replace(b"\\", b"/"), said)


DEVICE = Guest
