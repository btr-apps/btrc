"""Runs a btrc program on a system that this computer isn't: a phone's, a browser's, another processor's.

    from tests.devices import available, run_on
    done = run_on("iphone", "tests/system", files=["photo.png"])
    done.exit, done.output, done.files["result.txt"]

`run_on` builds the package for the device, runs it there in a folder of its own and brings back what it leaves in that
folder. A program with a window runs as an app, and any other one as a plain program. An empty file whose name ends in
`.png` asks for a picture of the device's screen: the program makes it and waits until it isn't empty any more.

A device that isn't here raises `Missing`, which says why. Nothing here skips a test. The device starts when something
first needs it, several processes share it, and it's shut down when the last of them ends, but for the iPhone, which stays
on. To keep one running while you write, or to run a program by hand:

    nix develop -c env PYTHONPATH=.:engine/python python3 -B -m tests.devices hold android
    nix develop -c env PYTHONPATH=.:engine/python python3 -B -m tests.devices run android tests/system [arguments]
"""

from __future__ import annotations

import atexit
import contextlib
import fcntl
import importlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[2]
HOME = Path(os.environ.get("BTRC_DEVICES_HOME") or Path.home() / ".cache/btrc/devices")
DEVICES = {"iphone": "iphone"}  # the module of each device
BUILD = """import json, os, sys
from btrc.build import build
made = build(sys.argv[1], sys.argv[2], os.cpu_count() or 1, target=sys.argv[3], processor=sys.argv[4])
print(json.dumps([made.executable, list(map(str, made.diagnostics)) or [made.why]]))"""
HELD: dict[str, object] = {}  # an open file for each device that this process uses, which holds its lock
STARTING = threading.Lock()


class Run(NamedTuple):
    exit: int                # as a shell gives it: 128 and the number of the signal for a program that a signal ended
    output: str              # what it wrote to its output and its error output, in the order in which it came
    files: dict[str, bytes]  # what is in its folder at the end, but for the files that it was given and left alone


class Missing(RuntimeError):
    """The device isn't on this computer. The message says what is missing."""


class Device:
    """What each kind of device answers. Only `run` has no answer here."""

    target, processor = "", ""

    def __init__(self, name: str):
        self.name, self.home = name, HOME / name

    def missing(self) -> str:
        """Why this computer hasn't got the device, or nothing."""
        return ""

    def compiler(self) -> tuple[list[str], Path | None]:
        """The start of a command that compiles C for the device, and the folder with its headers that SDKROOT names."""
        raise NotImplementedError

    def running(self) -> bool:
        return True

    def start(self) -> None:
        """Starts it, and waits until it can run a program."""

    def stop(self) -> None:
        """Shuts it down, where that's wanted."""

    def run(self, program: Path, arguments: list[str], timeout: float, room: Path) -> tuple[int, str]:
        """Runs a program whose folder is `room`: its exit status and its output."""
        raise NotImplementedError


def device(name: str) -> Device:
    if name not in DEVICES:
        raise ValueError(f"there's no device '{name}', only {', '.join(DEVICES)}")
    return importlib.import_module(f"{__name__}.{DEVICES[name]}").DEVICE(name)


def available(name: str) -> bool:
    return not device(name).missing()


def run_on(name: str, package: str | Path, arguments: Iterable = (), timeout: float = 60, files: Iterable = ()) -> Run:
    """Builds a package for a device and runs it there with these arguments. It begins with copies of `files` in its folder.
    The time limit is for the program, not for the build or the start of the device: then it's a `TimeoutError`."""
    here = device(name)
    if why := here.missing():
        raise Missing(f"no {name} here: {why}")
    program = built(here, Path(package).resolve())
    hold(here)
    with tempfile.TemporaryDirectory(prefix="btrc-device-", ignore_cleanup_errors=True) as folder:
        room = Path(os.path.realpath(folder), "room")
        room.mkdir()
        for file in map(Path, files):
            (shutil.copytree if file.is_dir() else shutil.copy2)(file, room / file.name)
        given = contents(room)
        status, output = here.run(program, [str(each) for each in arguments], timeout, room)
        return Run(status, output, {at: data for at, data in contents(room).items() if given.get(at) != data})


def contents(folder: Path) -> dict[str, bytes]:
    return {str(file.relative_to(folder)): file.read_bytes() for file in sorted(folder.rglob("*"))
            if file.is_file() and not file.is_symlink()}


def built(here: Device, package: Path) -> Path:
    """The program of a package, built for the device."""
    here.home.mkdir(parents=True, exist_ok=True)
    command, headers = here.compiler()
    variables = {**os.environ, "PYTHONPATH": str(ROOT / "engine/python"), "BTRC_CC": script(here.home / "cc", command),
                 "ZIG_GLOBAL_CACHE_DIR": str(HOME / "zig"), "ZIG_LOCAL_CACHE_DIR": str(HOME / "zig")}
    variables.pop("SDKROOT", None)
    if headers:
        variables["SDKROOT"] = str(headers)
    done = subprocess.run([sys.executable, "-B", "-c", BUILD, package, os.environ.get("BTRC_DEVICES_STORE") or HOME / "store",
                           here.target, here.processor], env=variables, capture_output=True, text=True)
    executable, wrong = json.loads(done.stdout) if done.returncode == 0 else (None, [done.stderr])
    if executable is None or any(wrong):
        raise RuntimeError(f"{package.name} doesn't build for {here.name}:\n" + "\n".join(wrong))
    return Path(executable)


def script(path: Path, command: list[str]) -> str:
    """A program that runs `command` with the words that it gets, which is what BTRC_CC can name."""
    text = f'#!/bin/sh\nexec {shlex.join(map(str, command))} "$@"\n'
    if not path.exists() or path.read_text() != text:
        new = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}")
        new.write_text(text)
        new.chmod(0o755)
        new.replace(path)
    return str(path)


@contextlib.contextmanager
def alone(path: Path):
    """Inside of `with`, no other process and no other thread has this lock."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        yield


def hold(here: Device) -> None:
    """Starts the device if it isn't running, and keeps it for this process."""
    with STARTING:
        if here.name in HELD:
            return
        with alone(here.home / "starting"):
            users = (here.home / "users").open("w")
            fcntl.flock(users, fcntl.LOCK_SH)
            if not here.running():
                here.start()
        HELD[here.name] = users
        atexit.register(release, here)


def release(here: Device) -> None:
    """Shuts the device down if no other process uses it."""
    with alone(here.home / "starting"), HELD.pop(here.name) as users, contextlib.suppress(BlockingIOError):
        fcntl.flock(users, fcntl.LOCK_EX | fcntl.LOCK_NB)
        here.stop()


def wait(ended: Callable[[], bool], timeout: float, room: Path, picture: Callable[[Path], None], said: Callable[[], str]) -> None:
    """Waits until a program has ended, and makes the pictures that it asks for: `picture` writes one to a file."""
    end = time.monotonic() + timeout
    while not ended():
        if time.monotonic() > end:
            raise TimeoutError(f"it ran longer than {timeout:g} s. It wrote:\n{said()}")
        for wanted in room.rglob("*.png"):
            if wanted.stat().st_size == 0:
                new = wanted.with_suffix(".new")
                picture(new)
                new.replace(wanted)
        time.sleep(0.02)
