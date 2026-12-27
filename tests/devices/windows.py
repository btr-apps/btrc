r"""Windows 11 in a virtual machine that somebody else started: this only uses it. `BTRC_WINDOWS_LIVE` names a script that the
guest has, in the folder beside its key and the number of its port. Without the variable it's the guest in ~/.cache/btrc/work/win-live.

A program of ours stays on the guest's desktop, `agent`, and starts the others: it gets a program with its folder through one TCP port,
passes on what the program reads and writes, and sends back what it has changed in the folder. Each program comes once, with a first start
that ends before the program does anything, since Windows looks at a new one for up to a minute and a half. When the runner is ended, so is the program.
Another agent says what a program has in its memory and on which ports it listens. The program and this computer reach each other's TCP ports
through ssh, as the guest has no other network.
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
import threading
import time
import uuid
from pathlib import Path

from tests import real_headers

from . import ROOT, Device, Streams, Unsettled, alone, preparing, taken

LIVE = Path(os.environ.get("BTRC_WINDOWS_LIVE") or Path.home() / ".cache/btrc/work/win-live/bin/windows-live.sh")
GUEST = LIVE.parents[1]
BUSY = 300  # seconds that the guest may take for an answer
BESIDE = 3  # as many programs run there at the same time. A test can need two, a server and its client. The next agent only answers questions
OUTPUT, ERRORS, LAST = 0, 1, 2  # what a part of an agent's answer is


def words(*more: str) -> list:
    """The start of a command of ssh, before the command for PowerShell in the guest."""
    port = str(json.loads((GUEST / "guest.json").read_text())["port"])
    options = {"IdentitiesOnly": "yes", "IdentityAgent": "none", "BatchMode": "yes", "StrictHostKeyChecking": "accept-new", "ConnectTimeout": 20,
               "UserKnownHostsFile": GUEST / "hosts", "LogLevel": "ERROR"}
    return ["ssh", "-F", "/dev/null", "-i", GUEST / "ssh-key", *(f"-o{name}={value}" for name, value in options.items()), "-p", port, *more, "btrc@127.0.0.1"]


def ssh(command: str, *before: str, input: Path = Path(os.devnull)) -> str:
    """Runs a command of PowerShell in the guest, or with `before` what ssh itself does with these options."""
    # The ways to ports last as long as this connection, also while the only program that uses one waits or does nothing for a long time.
    shared = ("-oControlMaster=auto", f"-oControlPath={GUEST / 'ways'}", "-oControlPersist=14400", "-oServerAliveInterval=30")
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
        return all(map(self.answers, range(BESIDE + 1)))

    def state(self, number: int) -> Path:
        """Where an agent of this version is. Another version has its own, which ends when nobody has asked it for a while."""
        return self.home / f"agent-{number}-{source()[:12]}.json"

    def answers(self, number: int) -> bool:
        if not self.state(number).exists():
            return False
        known = json.loads(self.state(number).read_text())
        with socket.socket() as way:
            return way.connect_ex(("127.0.0.1", known["port"])) == 0 and Path(f"/proc/{known['ssh']}").exists()

    def start(self) -> None:
        program = self.built(ROOT / "tests/devices/agent")
        for number in range(BESIDE + 1):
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
            wait = (f"Get-Process agent | Where-Object {{ $_.Path -like '{at}*' }} | Wait-Process; Remove-Item -Recurse -Force {at} "
                    f"# in use: btrc's tests/devices reach agent {number} of {self.home} by this. It ends by itself when no test has asked for a while")
            way = subprocess.Popen([*words("-oControlMaster=no", "-oControlPath=none", "-oExitOnForwardFailure=yes", "-oServerAliveInterval=30",
                                           "-L", f"127.0.0.1:{port}:127.0.0.1:{theirs}"), wait],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            self.state(number).write_text(json.dumps({"port": port, "ssh": way.pid}))
            end = time.monotonic() + BUSY
            while not self.answers(number):
                if way.poll() is not None or time.monotonic() > end:
                    raise RuntimeError(f"no way leads to the agent in {at}")
                time.sleep(0.1)

    @contextlib.contextmanager
    def agent(self):
        """The port of an agent that can run a program, and that nobody else uses inside of `with`."""
        with contextlib.ExitStack() as opened:
            locks = [opened.enter_context(open(self.home / f"agent-{number}.lock", "w")) for number in range(BESIDE)]
            with preparing():
                while (number := next(filter(lambda each: taken(locks[each]), range(BESIDE)), None)) is None:
                    time.sleep(0.1)
            yield json.loads(self.state(number).read_text())["port"]

    @contextlib.contextmanager
    def reaching(self, ports: set[tuple[str, int]]):
        """Inside of `with`, these TCP ports of 127.0.0.1 in the guest lead to the same ones of this computer."""
        with contextlib.ExitStack() as opened:
            for kind, port in sorted(ports):
                if kind == "tcp":
                    opened.enter_context(self.way(port))
            yield

    @contextlib.contextmanager
    def way(self, port: int):
        """Of the programs that use the same port at the same time, as a server and its client do, the first opens the way and the last closes it."""
        way, changing = f"127.0.0.1:{port}:127.0.0.1:{port}", self.home / "ways" / f"{port}-changes"
        changing.parent.mkdir(parents=True, exist_ok=True)
        with changing.with_name(f"{port}-users").open("w") as users:
            with alone(changing):
                if taken(users):
                    ssh("exit 0")  # the connection that it becomes a part of
                    ssh("", "-O", "forward", "-R", way)
                fcntl.flock(users, fcntl.LOCK_SH)
            try:
                yield
            finally:
                with alone(changing), contextlib.suppress(RuntimeError):
                    if taken(users):
                        ssh("", "-O", "cancel", "-R", way)

    def run(self, program: Path, arguments: list[str], timeout: float, room: Path, streams: Streams, variables: dict[str, str],
            place: str = ".", there: str = "") -> int:
        """`place` is the folder in `room` where the program starts, and `there` the folder in the guest."""
        there = there or self.folder()
        brought = Path(program).parent / "Files"  # links to what the app brings
        found = [(f"work/{file.relative_to(room)}", file) for file in sorted(room.rglob("*"))]
        found += [(f"Files/{file.relative_to(brought)}", file) for file in sorted(brought.rglob("*", recurse_symlinks=True))]
        if wrong := next((name for name, _ in found if any(re.search(r'[<>:"|?*\\\0-\x1f]|[ .]$', part) for part in name.split("/"))), None):
            raise RuntimeError(f"Windows allows no file named {wrong!r}")
        files, data = [{"name": name, "size": -1} for name in ("work", *["Files"] * brought.exists())], []
        for name, file in found:
            if file.is_dir() or file.is_file():  # and not a link that leads nowhere
                files.append({"name": name, "size": -1 if file.is_dir() else file.stat().st_size})
                data += [] if file.is_dir() else [file.read_bytes()]
        with self.agent() as port, self.asked(port, {
            "folder": there, "program": f"{there}/{program.stem}.exe", "kept": self.kept(port, program.read_bytes()), "arguments": arguments,
            "variables": variables, "place": place, "millis": int(timeout * 1000), "files": files,
        }, timeout) as (way, back):
            way.sendall(b"".join(data))
            threading.Thread(target=feed, args=[streams.input, way], daemon=True).start()
            while (part := received(back))[0] != LAST:
                streams.write(posix(part[1], there, program.stem), errors=part[0] == ERRORS)
            said = json.loads(part[1])
            if "why" in said:
                raise RuntimeError(said["why"])
            if said["isLate"]:
                raise TimeoutError(f"it was ended after {timeout:g} s")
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

    @staticmethod
    @contextlib.contextmanager
    def asked(port: int, what: dict, timeout: float = 0):
        """A connection to an agent, for its answer to `what`."""
        with socket.create_connection(("127.0.0.1", port), 60) as way, way.makefile("rb") as back:
            way.settimeout(timeout + BUSY)
            way.sendall(struct.pack("<q", len(asked := json.dumps(what).encode())) + asked)
            yield way, back

    def kept(self, port: int, program: bytes) -> str:
        """Where the guest has this program, ready to start. It comes there once: Windows looks at each new file with a program for up to a
        minute and a half before it lets it start, and that isn't the time of the test."""
        at = f"C:/n/programs/{(digest := hashlib.sha256(program).hexdigest())}.exe"
        with alone(self.home / f"program-{digest[0]}"), preparing(), self.asked(port, {"keep": at, "size": len(program)}) as (way, back):
            while (part := received(back))[0] != LAST:
                way.sendall(program)
        if part[1] != b"here":
            raise RuntimeError(f"the guest didn't take a program: {part[1].decode()}")
        return at

    def ask(self, what: str, of: str) -> bytes:
        """`what` is about the program that runs in the folder whose name begins with `of`."""
        port = json.loads(self.state(BESIDE).read_text())["port"]
        with self.asked(port, {"what": what, "in": "C:/n", "of": of}) as (_, back):
            return received(back)[1]

    def memory(self, number: int) -> bytes:
        return self.ask("memory", f"btrc-{number}-")

    @contextlib.contextmanager
    def reached(self, there: str):
        ways = set()

        def look() -> None:
            try:
                listening = json.loads(self.ask("ports", there.rpartition("/")[2]) or "[]")
            except Unsettled:  # what the program prints still goes on
                return
            for at in map(str, listening):
                host, _, port = at.rpartition(":")
                way = f"[::1]:{port}:[::1]:{port}" if "[" in host else f"127.0.0.1:{port}:127.0.0.1:{port}"
                if way not in ways:
                    ways.add(way)
                    ssh("exit 0")  # the connection that it becomes a part of
                    ssh("", "-O", "forward", "-L", way)

        try:
            yield look
        finally:
            for way in ways:
                with contextlib.suppress(RuntimeError):
                    ssh("", "-O", "cancel", "-L", way)


def received(back) -> tuple[int, bytes]:
    """The next part of an agent's answer."""
    try:
        head = back.read(16)
    except ConnectionError:
        head = b""
    if len(head) < 16:
        raise Unsettled("the line to the agent in the guest ended while the program ran")
    kind, length = struct.unpack("<qq", head)
    return kind, back.read(length)


def feed(source: int | io.IOBase, way: socket.socket) -> None:
    """Sends a program its input as it comes, and at the end a part without bytes."""
    with contextlib.suppress(OSError):  # the program has ended
        while data := os.read(source if isinstance(source, int) else source.fileno(), 1 << 16) if source != subprocess.DEVNULL else b"":
            way.sendall(struct.pack("<q", len(data)) + data)
        way.sendall(struct.pack("<q", 0))


def source() -> str:
    """The version of the agent."""
    folder = ROOT / "tests/devices/agent"
    return hashlib.sha256(b"".join(file.read_bytes() for file in sorted(folder.glob("*.*")))).hexdigest()


def posix(said: bytes, there: str, program: str) -> bytes:
    """What a program wrote, with the paths of its folder as they are on other systems."""
    at = re.escape(there.encode()).replace(b"/", rb"[\\/]")
    said = re.sub(at + rb"[\\/]" + re.escape(f"{program}.exe".encode()), f"{there}/program".encode(), said)
    return re.sub(at + rb"[\\/]work([\\/\w.+-]*)", lambda path: f"{there}/room".encode() + path[1].replace(b"\\", b"/"), said)


DEVICE = Guest
