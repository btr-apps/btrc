"""Runs a btrc program on a system that this computer isn't: a phone's, a browser's, another processor's.

    from tests.devices import available, run_on
    done = run_on("iphone", "tests/system", files=["photo.png"])
    done.exit, done.output, done.files["result.txt"]

`run_on` builds the package for the device, runs it there in a folder of its own and brings back what it leaves in that
folder. A program with a window runs as an app, and so does that of a package whose btrc.toml has the table `[app]`. Any
other one is a plain program. An empty file whose name ends in `.png` asks for a picture of the device's screen: the
program makes it and waits until it isn't empty any more.

What an app asks a person for is in its btrc.toml, each with the reason that the system shows:

    [app.asks]
    microphone = "Records what you say"

Nobody is there to answer, so the runner says yes for them to what the package names, and to nothing else. A test says no
with `run_on("iphone", package, refuses=["microphone"])`. Either way the app gets its answer without a question.

A device that isn't here raises `Missing`, which says why. Nothing here skips a test. A phone starts when something first
needs it and stays on, because everyone shares it: only `stop` ends it. By hand:

    nix develop -c env PYTHONPATH=.:engine/python python3 -B -m tests.devices run android tests/system [arguments]
    nix develop -c env PYTHONPATH=.:engine/python python3 -B -m tests.devices stop android

`tests/devices/suite.py` runs whole test files of this repository on a device.
"""

from __future__ import annotations

import contextlib
import fcntl
import importlib
import itertools
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import BinaryIO, NamedTuple

ROOT = Path(__file__).resolve().parents[2]
# HOME/store has what was built for the devices. Any program of this user may build into it at any time and needs no lock: `made` below
# does, and so does `btrc.build.build` or `btrc.cli build --store`. Nobody deletes a file there but `Store.sweep` of btrc itself, which a
# runner on the Mac calls when its tests have added too much. What a build has used in the last half hour stays.
HOME = Path(os.environ.get("BTRC_DEVICES_HOME") or Path.home() / ".cache/btrc/devices")
DEVICES = {  # the module of each device
    "iphone": "iphone", "iphone27": "iphone", "ipad": "iphone", "safari": "safari", "android": "android", "android-10": "android", "chrome": "chrome",
    "chrome-swiftshader": "chrome", "chrome-one-thread": "chrome", "firefox": "firefox", "firefox-one-thread": "firefox", "linux-arm64": "linux", "linux-arm64-glibc": "linux", "windows": "windows"}
SIGNAL = re.compile(rb"(?m)^(Child process terminated with signal \d+: .*|Aborted|Segmentation fault|Killed|Terminated|Bus error|"
                    rb"Illegal instruction|Floating point exception)( \(core dumped\))? *\n\Z")
BUILD = """import json, os, sys
from btrc.build import build
made = build(sys.argv[1], sys.argv[2], os.cpu_count() or 1, target=sys.argv[3], processor=sys.argv[4], profile=sys.argv[5])
print(json.dumps([made.executable, list(map(str, made.diagnostics)) or [made.why]]))"""


class Run(NamedTuple):
    exit: int                # as a shell gives it: 128 and the number of the signal for a program that a signal ended
    output: str              # what it wrote to its output and its error output, in the order in which it came, except on Windows
    files: dict[str, bytes]  # what is in its folder at the end, but for the files that it was given and left alone


class Missing(RuntimeError):
    """The device isn't on this computer. The message says what is missing."""


class Unsettled(RuntimeError):
    """The device didn't get to run the program, so nothing is known of it. The message says why."""


class Streams(NamedTuple):
    """The input of a program, its output and its error output, as `subprocess` takes them."""
    input: int | BinaryIO
    output: int | BinaryIO
    errors: int | BinaryIO

    def write(self, data: bytes, errors: bool = False) -> None:
        """For a device that brings the output of a program at its end."""
        to = self.errors if errors and self.errors != subprocess.STDOUT else self.output
        os.write(to if isinstance(to, int) else to.fileno(), data) if data else None

    def are_one(self) -> bool:
        """Whether the errors go where the output goes, so that the order of both counts."""
        output, errors = (each if isinstance(each, int) else each.fileno() for each in (self.output, self.errors))
        return errors == subprocess.STDOUT or os.path.sameopenfile(output, errors)


class Device:
    """What each kind of device answers. Only `run` has no answer here."""

    target, processor = "", ""
    cc = "cc"  # what the script with its compiler is called, in the device's folder
    shares_files = False  # whether these are the files of this computer
    says_no_to: Iterable[str] = ()  # the words of `[app.asks]` that the device can refuse for a person
    lacks: dict[str, str] = {}  # what the system refuses to every program of ours, by the name of a TestNeed, and why

    def __init__(self, name: str):
        self.name, self.home = name, HOME / name
        self.asks: dict[str, str] = {}      # `[app.asks]` of the package that runs
        self.refuses: tuple[str, ...] = ()  # and the words in it that a person says no to

    def missing(self) -> str:
        """Why this computer hasn't got the device, or nothing."""
        return ""

    def compiler(self) -> tuple[list[str], Path | None]:
        """The start of a command that compiles C for the device, and the folder with its headers that SDKROOT names."""
        raise NotImplementedError

    def built(self, package: Path, profile: str = "") -> Path:
        """The program of a package, built for the device."""
        self.home.mkdir(parents=True, exist_ok=True)
        command, headers = self.compiler()
        return made(package, self.name, self.target, self.processor, profile, BTRC_CC=script(self.home / self.cc, command), SDKROOT=str(headers or ""),
                    ZIG_GLOBAL_CACHE_DIR=str(HOME / "zig"), ZIG_LOCAL_CACHE_DIR=str(HOME / "zig"))

    def running(self) -> bool:
        return True

    def start(self) -> None:
        """Starts it, and waits until it can run a program."""

    def threads(self, process: str) -> str:
        """Where the threads are of the program whose command line has `process`, for a device that can tell."""
        return ""

    def memory(self, number: int) -> bytes:
        """What a program has in the memory that it can write. `number` is that of the process here that runs it there."""
        raise NotImplementedError

    @contextlib.contextmanager
    def reached(self, there: str):
        """Gives a function. After its call, this computer reaches the TCP ports on which the program in the folder `there` listens, by the
        same numbers, until the end of `with`."""
        yield lambda: None

    def senders(self) -> str:
        """Who sent SIGTERM to a program last, for a device that can tell."""
        return ""

    def tidy(self) -> None:
        """Ends what was left there when a test ended the command that had started it."""

    def stop(self) -> None:
        """Shuts it down, for everyone who uses it."""

    def run(self, program: Path, arguments: list[str], timeout: float, room: Path, streams: Streams, variables: dict[str, str]) -> int:
        """Runs a program whose folder is `room`, with these variables in its environment, and returns its exit status."""
        raise NotImplementedError


def device(name: str) -> Device:
    if name not in DEVICES:
        raise ValueError(f"there's no device '{name}', only {', '.join(DEVICES)}")
    return importlib.import_module(f"{__name__}.{DEVICES[name]}").DEVICE(name)


def available(name: str) -> bool:
    return not device(name).missing()


def run_on(name: str, package: str | Path, arguments: Iterable = (), timeout: float = 60, files: Iterable = (), refuses: Iterable[str] = ()) -> Run:
    """Builds a package for a device and runs it there with these arguments. It begins with copies of `files` in its folder.
    The time limit is for the program, not for the build or the start of the device: then it's a `TimeoutError`. What the
    app asks for it gets, but for the words of `[app.asks]` in `refuses`."""
    here = device(name)
    here.asks, here.refuses = app_of(package := Path(package).resolve()).get("asks", {}), tuple(refuses)
    for word in here.refuses:
        if word not in here.asks or word not in here.says_no_to:
            raise ValueError(f"nobody can say no to '{word}' on {name}: [app.asks] has {', '.join(here.asks) or 'nothing'}, and the device "
                             f"can refuse {', '.join(here.says_no_to) or 'nothing'}")
    if why := here.missing():
        raise Missing(f"no {name} here: {why}")
    program = here.built(package)
    started(here)
    with tempfile.TemporaryDirectory(prefix="btrc-device-", ignore_cleanup_errors=True) as folder:
        room = Path(os.path.realpath(folder), "room")
        room.mkdir()
        for file in map(Path, files):
            (shutil.copytree if file.is_dir() else shutil.copy2)(file, room / file.name)
        given = contents(room)
        output = Path(folder, "output")
        with output.open("wb", buffering=0) as file:
            try:
                status = here.run(program, [str(each) for each in arguments], timeout, room,
                                  Streams(subprocess.DEVNULL, file, subprocess.STDOUT), {})
            except TimeoutError as error:
                raise TimeoutError(f"it ran longer than {timeout:g} s. {error}\n{text(output)}") from None
        return Run(status, text(output), {at: data for at, data in contents(room).items() if given.get(at) != data})


def app_of(package: Path) -> dict:
    """The table `[app]` in the btrc.toml of a package. A program without one is for the command line."""
    return tomllib.loads((package / "btrc.toml").read_text()).get("app", {}) if package.is_dir() else {}


def made(package: str | Path, name: str = "this computer", target: str = "", processor: str = "", profile: str = "", **variables: str) -> Path:
    """The program of a package, built for this computer or for a device."""
    given = {**os.environ, "PYTHONPATH": str(ROOT / "engine/python"), **variables}
    done = subprocess.run([sys.executable, "-B", "-c", BUILD, package, os.environ.get("BTRC_DEVICES_STORE") or HOME / "store", target, processor, profile],
                          env={name: value for name, value in given.items() if value or name != "SDKROOT"}, capture_output=True, text=True)
    executable, wrong = json.loads(done.stdout) if done.returncode == 0 else (None, [done.stderr])
    if executable is None or any(wrong):
        raise RuntimeError(f"{Path(package).name} doesn't build for {name}:\n" + "\n".join(wrong))
    return Path(executable)


def text(file: Path) -> str:
    return file.read_bytes().decode(errors="replace")


def contents(folder: Path) -> dict[str, bytes]:
    return {str(file.relative_to(folder)): file.read_bytes() for file in sorted(folder.rglob("*"))
            if file.is_file() and not file.is_symlink()}


def script(path: Path, command: list[str]) -> str:
    """A program that runs `command` with the words that it gets, which is what BTRC_CC can name."""
    text = f'#!/bin/sh\nexec {shlex.join(map(str, command))} "$@"\n'
    if not path.exists() or path.read_text() != text:
        new = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}")
        new.write_text(text)
        new.chmod(0o755)
        new.replace(path)
    return str(path)


PREPARED = itertools.count()


@contextlib.contextmanager
def preparing():
    """The device gets ready for a program meanwhile. In a test of `suite.py` that time isn't the program's."""
    if not (started := os.environ.get("BTRC_DEVICES_STARTED")):
        yield
        return
    busy = Path(f"{started}.busy-{os.getpid()}-{next(PREPARED)}")
    busy.touch()
    try:
        yield
    finally:
        busy.unlink(missing_ok=True)


@contextlib.contextmanager
def alone(path: Path):
    """Inside of `with`, no other process and no other thread has this lock."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as file:
        with preparing():
            fcntl.flock(file, fcntl.LOCK_EX)
        yield


def end_all_of(folder: str | Path) -> None:
    """Ends each process of this user that has a path in `folder` as a word of its command line. The runner itself has made that folder. A program
    on the simulator, or one that has left its group, isn't a child of anything that the runner knows."""
    folder = Path(folder)
    if not folder.is_absolute() or len(folder.parts) < 3 or folder.stat().st_uid != os.getuid() or Path.home().is_relative_to(folder):
        raise ValueError(f"{folder} isn't a folder of tests")
    inside = (f"{folder}/", f"{folder.resolve()}/")
    end_each(lambda words: any(word.startswith(inside) for word in words))


def end_each(fits: Callable[[list[str]], bool]) -> None:
    """Ends each process of this user whose command line fits, but this one."""
    told = subprocess.run(["ps", "-U", str(os.getuid()), "-ww", "-o", "pid=,args="], capture_output=True, text=True, check=True).stdout
    for pid, *words in map(str.split, told.splitlines()):
        if int(pid) != os.getpid() and fits(words):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(int(pid), signal.SIGKILL)


def taken(lock) -> bool:
    """Takes a lock if nobody has it. It's free again when the file is closed."""
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def started(here: Device) -> bool:
    """Starts the device if it isn't running, and returns whether it had to."""
    with alone(here.home / "starting"):
        if here.running():
            return False
        here.start()
        return True


@contextlib.contextmanager
def through(command: list, streams: Streams, variables: dict[str, str]):
    """Starts a command that runs a program on the device, and passes its output on. That a signal ended the program isn't
    part of the output, though the command says so in the last line: the exit status tells it."""
    merged = streams.errors == subprocess.STDOUT
    with subprocess.Popen(command, stdin=streams.input, stdout=subprocess.PIPE if merged else streams.output,
                          stderr=subprocess.STDOUT if merged else subprocess.PIPE, env=variables) as process:

        def pass_on() -> None:
            held = b""
            while piece := (process.stdout if merged else process.stderr).read1(1 << 16):
                held += piece
                last = SIGNAL.search(held)  # it's the program's own if more comes after it
                streams.write(held[:last.start()] if last else held, errors=True)
                held = last[0] if last else b""

        reader = threading.Thread(target=pass_on, daemon=True)
        reader.start()
        try:
            yield process
        finally:
            reader.join(10)


def wait(ended: Callable[[], bool], timeout: float, room: Path, picture: Callable[[Path], None]) -> None:
    """Waits until a program has ended, and makes the pictures that it asks for: `picture` writes one to a file."""
    end, seen = time.monotonic() + timeout, set()
    while not ended():
        if time.monotonic() > end:
            raise TimeoutError("It wrote:")
        empty = {each for each in room.rglob("*.png") if each.stat().st_size == 0}
        for wanted in empty & seen:  # one that is empty at two looks isn't one that the program just writes itself
            new = wanted.with_suffix(".new")
            picture(new)
            new.replace(wanted)
        seen = empty
        time.sleep(0.02)
