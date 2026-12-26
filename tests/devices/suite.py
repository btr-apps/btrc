"""Runs test files of this repository on a device: what a test builds is built for the device, and what it starts runs there.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m tests.devices.suite android 8 tests.test_crypto_vectors ...

The number says how many test classes run at once. Without names, all of tests/test_*.py run, so that a new file is
never forgotten, but none whose tests are all in tests/packages now, and no class again that started nothing on the
device, until its file changes. A build for this computer becomes one for the device, and the test gets a script in
place of the program, with the same arguments, input, output and exit status. A test that builds for another system, or
that looks into the files of the build, checks nothing about the device: it's "here" if it passes and has started no
program on the device. One line says how each test ended. A test that has no result is "not run", with the reason, and
the round fails. From its start `round.tsv`, beside the output of the tests, has a line for every test there is, so that
one that was stopped also tells what it didn't get to.
`cannot.toml` names the tests that a device can't run, and why: one of them that passes is a failure.
A test whose program reached a time limit, or that the device didn't get to run, is "unsettled" and has to run again.
"""

from __future__ import annotations

import contextlib
import faulthandler
import functools
import hashlib
import importlib
import itertools
import json
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import traceback
import unittest
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

GIVEN = dict(os.environ)
if __name__ == "__main__" and not __package__:  # a program's script starts this file by its path
    sys.path[:0] = [str(Path(__file__).resolve().parents[2]), str(Path(__file__).resolve().parents[1])]
    os.environ.clear()  # what a test gives its program is for the device, and the file has what the runner itself needs here
    os.environ.update(json.loads(Path(sys.argv[3]).read_text()))

from tests.devices import HOME, ROOT, Missing, Streams, Unsettled, alone, device, end_all_of, preparing, script, started

PACKAGES = ["Core", "System", "Crypto", "Net", "Image", "Audio", "GPU", "Testing", "UI"]  # what the tests needn't build again
LIMIT = 3600  # seconds for a class of tests
STORE = Path(os.environ.get("BTRC_DEVICES_STORE") or HOME / "store")  # as `made` has it. In memory it's fast, and takes nothing of the disk
ROOM = 200 << 20  # what the tests may add to the store on a Mac
KEPT = 1800  # seconds for which what a build has written or used stays there all the same
FREE = 80e9  # bytes of the disk that stay free
SPARE = 8e9  # bytes of the memory that stay free
PATIENCE = 300  # seconds that a program may take at least: a test's own limit is for this computer when it does nothing else
UNSETTLED = 75  # the exit status of a program that the device didn't get to run
WAITING = 600  # seconds that a class of tests may do nothing while no program of it runs
SILENT = 1200  # and as many while its programs do nothing either
LOOK = 20  # seconds between two looks at that
WAITED = 76  # the exit status of a class that did so
LEFT_OUT = "cannot.toml leaves it out"
MOVED = "its copy in tests/packages runs on the device"
AS_BEFORE = "started nothing there the last time, and its file is as it was"
RUNNING: set[int] = set()  # the classes of tests that run now, each a group of processes


@functools.cache
def guard() -> int:
    """One end of a pipe whose other end closes when this process ends, also when it is killed."""
    return os.pipe()[0]


def child(command: list[str], more: dict[str, str] | None = None, **options) -> subprocess.Popen:
    """Starts a program that calls `end_with_runner`, with a session of its own."""
    return subprocess.Popen(command, stdin=subprocess.DEVNULL, start_new_session=True, pass_fds=[guard()],
                            env={**os.environ, "BTRC_DEVICES_GUARD": str(guard()), **(more or {})}, **options)


def end_with_runner() -> None:
    """Ends this process and all of its group when the runner that started it ends."""
    if held := os.environ.pop("BTRC_DEVICES_GUARD", ""):  # without one it was started by hand
        end = os.killpg
        threading.Thread(target=lambda: (os.read(int(held), 1), end(0, signal.SIGKILL)), daemon=True).start()


def programs() -> tuple[set[int], float]:
    """The programs that this process has started and those have, and the seconds of a processor that they have used."""
    with subprocess.Popen(["ps", "-axo", "pid=,ppid=,stat=,time="], stdout=subprocess.PIPE, text=True) as listing:
        rows = [line.split() for line in listing.stdout]
    of, used = {}, {}
    for own, parent, state, spent in rows:
        if int(own) != listing.pid and state[0] != "Z":
            of.setdefault(int(parent), []).append(int(own))
            used[int(own)] = sum(float(part) * scale for part, scale in zip(reversed(re.split("[-:]", spent)), (1, 60, 3600, 86400)))
    found, left = set(), [os.getpid()]
    while left:
        more = of.get(left.pop(), [])
        found.update(more)
        left += more
    return found, sum(used[each] for each in found)


def end_when_waiting() -> None:
    """Ends this process when a test waits for something that never comes: it has computed nothing for `WAITING` seconds while no program of it
    ran, or for `SILENT` seconds while its programs computed nothing either. One on a device may, but then it has a limit of its own."""
    since, before, (known, used) = time.monotonic(), time.process_time(), programs()
    while time.monotonic() - since < (SILENT if known else WAITING):
        time.sleep(LOOK)
        now, spent = programs()
        waits_for_a_place = any(Lines.started.parent.glob(f"{Lines.started.name}.busy-*"))
        if now - known or spent - used > 1 or time.process_time() - before > 0.2 or waits_for_a_place:
            since = time.monotonic()
        known, used, before = now, spent, time.process_time()
    print(f"\nNothing has been computed for {time.monotonic() - since:.0f} s. Every thread is here:", file=sys.stderr, flush=True)
    faulthandler.dump_traceback(sys.stderr)
    os._exit(WAITED)


@contextlib.contextmanager
def scratch():
    """Gives a function that has a folder for the temporary files of one class of tests, for `with`. All of them are gone when this process
    ends. A process that is killed can't remove its own, so the next one does it."""
    def remove(note: Path) -> None:
        """The file goes first, since another runner can have a folder of the same name as soon as this one is gone."""
        with contextlib.suppress(FileNotFoundError):
            made = Path(note.read_text())
            note.unlink()
            end_all_of(made)
            shutil.rmtree(made, ignore_errors=True)

    kept = HOME / "folders"  # has a folder for each such process, which is called by its number, with a file for each folder that it has now
    (own := kept / str(os.getpid())).mkdir(parents=True, exist_ok=True)
    for left in kept.iterdir():
        if subprocess.run(["ps", "-p", left.name], stdout=subprocess.DEVNULL).returncode:
            for note in left.iterdir():
                remove(note)
            with contextlib.suppress(OSError):  # another runner has just done it
                left.rmdir()
    numbers = itertools.count()

    @contextlib.contextmanager
    def folder():
        while True:  # the name is short, because Chrome puts a socket there, whose path has at most 107 bytes
            with contextlib.suppress(FileExistsError):
                (made := Path(tempfile.gettempdir(), f"{next(numbers):x}")).mkdir(mode=0o700)
                break
        (note := own / made.name).write_text(str(made))
        try:
            yield made
        finally:
            remove(note)

    def end() -> None:
        for tests in list(RUNNING):
            with contextlib.suppress(ProcessLookupError, PermissionError):  # macOS says the second when all of them have just ended
                os.killpg(tests, signal.SIGKILL)
        for note in own.iterdir():
            remove(note)
        own.rmdir()

    before = signal.signal(signal.SIGTERM, lambda *_: (end(), os._exit(128 + signal.SIGTERM)))
    try:
        yield folder
    finally:
        end()
        signal.signal(signal.SIGTERM, before)


def parent(number: int) -> int:
    return int(Path(f"/proc/{number}/stat").read_text().rpartition(")")[2].split()[1])


def spare_others(name: str) -> None:
    """Lets a test send signals only to itself and to what it started. A process number that it has from its program is one of the device,
    and here a process that has nothing to do with the test."""
    for function in ("kill", "killpg"):
        original = getattr(os, function)

        def send(number: int, what: int, original=original) -> None:
            above = number
            while above not in (0, 1, os.getpid()):
                try:
                    above = parent(above)
                except FileNotFoundError:  # it has ended, or the number stands for a group or for every process
                    break
            if above != os.getpid():
                raise RuntimeError(f"this test didn't start process {number}: is it a number from {name}?")
            original(number, what)

        setattr(os, function, send)


def listening() -> set[tuple[str, int]]:
    """The ports, of "tcp" or "udp", on which the test that started this process listens, or a program that it started."""
    test = os.getppid()
    while test > 1 and b"tests.devices.suite" not in Path(f"/proc/{test}/cmdline").read_bytes().split(b"\0"):
        test = parent(test)
    own, family = set(), [test]
    for each in family:
        with contextlib.suppress(OSError):  # one that has just ended
            own |= {os.readlink(file) for file in Path(f"/proc/{each}/fd").iterdir()}
            family += [int(child) for file in Path(f"/proc/{each}/task").glob("*/children") for child in file.read_text().split()]
    found = set()
    for kind, waits in (("tcp", "0A"), ("udp", "07")):
        for file in (Path(f"/proc/net/{kind}"), Path(f"/proc/net/{kind}6")):
            lines = [line.split() for line in file.read_text().splitlines()[1:]] if file.exists() else []
            found |= {(kind, int(line[1].rpartition(":")[2], 16)) for line in lines if line[3] == waits and f"socket:[{line[9]}]" in own}
    return found


def entries(folder: Path) -> dict[str, tuple]:
    """What is in a folder: the kind and mode, the time, and the content or where a link leads."""
    found = {}
    for file in sorted(folder.rglob("*")):
        state = file.lstat()
        what = os.readlink(file) if file.is_symlink() else ""
        if file.is_file() and not what:
            with contextlib.suppress(PermissionError):
                what = file.read_bytes()
        found[str(file.relative_to(folder))] = state.st_mode, None if file.is_dir() else int(state.st_mtime), what
    return found


def follow(before: dict[str, tuple], room: Path, folder: Path) -> None:
    """Does in `folder` what the program changed in `room`, its copy on the phone."""
    after = entries(room)
    for at in sorted(before.keys() - after.keys(), reverse=True):
        with contextlib.suppress(OSError):
            (Path.rmdir if stat.S_ISDIR(before[at][0]) else Path.unlink)(folder / at)
    for at, (mode, _, what) in after.items():
        if before.get(at) == after[at]:
            continue
        to = folder / at
        if stat.S_ISDIR(mode):
            to.mkdir(parents=True, exist_ok=True)
            to.chmod(stat.S_IMODE(mode))
        elif stat.S_ISREG(mode) or stat.S_ISLNK(mode):
            to.parent.mkdir(parents=True, exist_ok=True)
            if stat.S_ISLNK(mode) or to.is_symlink():
                to.unlink(missing_ok=True)
            shutil.copy2(room / at, to, follow_symlinks=False)


@contextlib.contextmanager
def translated(to: int, words: list[tuple[re.Pattern, bytes]], before: Callable[[], None] = lambda: None):
    """A descriptor for output that goes on to `to` with other words in it. `before` is called before each part of it."""
    source, sink = os.pipe()

    def pass_on() -> None:
        while data := os.read(source, 1 << 16):
            before()
            for pattern, new in words:
                data = pattern.sub(lambda _, new=new: new, data)
            while data:
                data = data[os.write(to, data):]

    thread = threading.Thread(target=pass_on)
    thread.start()
    try:
        yield sink
    finally:
        os.close(sink)
        thread.join()
        os.close(source)


def awaited(here) -> None:
    """Waits until the device is there. One that ends while the tests run is started again by the process that runs them all: a test can have
    a limit that the device would inherit, and can be ended before the device is ready."""
    end = time.monotonic() + 600
    while time.monotonic() < end:
        with alone(here.home / "starting"):
            if here.running():
                return
        time.sleep(2)
    raise Unsettled(f"{here.name} wasn't ready for a program in 10 minutes")


def kept(here) -> None:
    """Starts the device again each time it has ended, and tidies it."""
    while True:
        time.sleep(10)
        try:
            if started(here):
                print(f"# {here.name} had ended and was started again at {time.strftime('%H:%M:%S')}", file=sys.stderr, flush=True)
            here.tidy()
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            print(f"# {here.name} at {time.strftime('%H:%M:%S')}: {error}", file=sys.stderr, flush=True)


def report(here, words: list[str], what: Callable[[], str]) -> None:
    """Adds to `reports.txt`, beside the output of the tests, what the device says of a program, and where this process is."""
    with (HOME / "logs" / here.name / "reports.txt").open("a") as file:
        print(f"\n==== {time.strftime('%m-%d %H:%M:%S')}", *words, file=file, flush=True)
        faulthandler.dump_traceback(file)
        print(what(), file=file)


def is_there(here) -> bool:
    try:
        return here.running()
    except RuntimeError:  # it hasn't answered for a long time
        return False


def program(name: str, executable: str, arguments: list[str]) -> int:
    """What a test starts in place of its program. When the device goes away meanwhile, how the program ended says nothing."""
    here, gone = device(name), f"{name} went away while it ran this program"
    try:
        status = on_device(here, executable, arguments)
        if not status or is_there(here):
            return status
    except Unsettled as error:
        gone = str(error)
    except Exception:
        if is_there(here):
            raise
        traceback.print_exc()
    Path(f"{os.environ['BTRC_DEVICES_STARTED']}.unsettled").write_text(gone)
    return UNSETTLED


def on_device(here, executable: str, arguments: list[str]) -> int:
    # What the test has set. The device has nothing of this computer's environment, so what is for programs goes there in any case.
    variables = {key: value for key, value in GIVEN.items() if (os.environ.get(key) != value or key.startswith("BTRC_GUI_"))
                 and key not in ("PWD", "OLDPWD", "SHLVL", "_")}
    own = Path.cwd()
    with open(os.environ["BTRC_DEVICES_STARTED"], "a") as started:
        started.write(".")
    if here.shares_files:
        return here.run(Path(executable), arguments, 600, own, Streams(0, 1, 2), variables)
    # The phone gets the temporary folders of the test that its program knows of, one beside the other, and finds each by a
    # relative path. What the program changes there is changed here at its end.
    temporary = os.path.realpath(tempfile.gettempdir())
    place = os.path.relpath(own, temporary) if own.is_relative_to(temporary) else "here"
    path = re.compile(re.escape(temporary) + r"/[^\s:;,'\"]+")
    named = re.compile(re.escape(temporary).encode() + rb"/(?=([\w.+-]+))")
    inside = {at[1].decode() for at in named.finditer(Path(executable).read_bytes())}  # paths that are in the program's own text
    said = [at for word in (*arguments, *variables.values()) for at in path.findall(word)]
    known = {*inside, place.split("/")[0], *(os.path.relpath(at, temporary).split("/")[0] for at in said)}
    up = "../" * (place.count("/") + 1)  # the rest of a path stays as it is, since a test can mean its last `/.` or `/`
    there = lambda word: path.sub(lambda at: up + at[0][len(temporary) + 1:], word)  # noqa: E731
    with tempfile.TemporaryDirectory(prefix="btrc-device-", ignore_cleanup_errors=True) as folder:
        room = Path(os.path.realpath(folder), "room")
        (room / place).mkdir(parents=True)
        for each in known:
            if Path(temporary, each).is_dir():
                skip = (f"--exclude={name}" for name in ("build", "store", "stdlib", "spec", *PACKAGES))
                command = ["tar", "-c", "--sparse", "--hard-dereference", *skip, "-C", temporary, each]
                for left in reversed(range(10)):  # a file that becomes shorter while `tar` reads it can spoil the whole archive
                    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as pack:
                        if not subprocess.run(["tar", "-x", "-p", "-C", room], stdin=pack.stdout, check=not left).returncode:
                            break
        for file in room.rglob("*"):
            leads = os.readlink(file) if file.is_symlink() else ""
            # What this computer built with is too long for the `tar` of Android 10, and no file on a phone can have a TB.
            if leads.startswith("/nix/store/") or file.lstat().st_size > 1 << 40:
                file.unlink()
            elif leads.startswith(f"{temporary}/"):
                file.unlink()
                file.symlink_to(os.path.relpath(leads, temporary + "/" + str(file.parent.relative_to(room))))
        given, runs = entries(room), Path(executable)
        if inside and place.count("/") == 0:
            runs = room.parent / "changed"  # `..///` is as long as `/tmp/`, and leads from the first folder to the others
            runs.write_bytes(named.sub(b"..".ljust(len(temporary) + 1, b"/"), Path(executable).read_bytes()))
            runs.chmod(0o755)
        on_phone = here.folder()
        late = threading.Timer(PATIENCE - 60, report, [here, [executable, *arguments], lambda: here.threads(on_phone)])  # the test ends it soon
        late.daemon = True
        late.start()
        with preparing():
            awaited(here)
        names = b"|".join(re.escape(each).encode() for each in known if Path(temporary, each).is_dir()) or b"$."
        # What the program says of a path is what the test would read of its own program.
        words = [(re.compile(re.escape(on_phone).encode() + rb"/program\b"), f"{executable}.on-{here.name}".encode()),
                 (re.compile(re.escape(on_phone).encode() + rb"/room\b"), temporary.encode()),
                 (re.compile(rb"(?<![\w./])" + re.escape(up).encode() + rb"(?=(?:" + names + rb")\b)"), f"{temporary}/".encode())]
        try:
            # A test that reads the number of a port connects to it at once.
            with here.reaching(listening()), here.reached(on_phone) as look, translated(
                1, words, look if b"TCPListener" in runs.read_bytes() else lambda: None) as output, (
                    # One pipe for both keeps their order.
                    contextlib.nullcontext(subprocess.STDOUT) if Streams(0, 1, 2).are_one() else translated(2, words)) as errors:
                status = here.run(runs, [*map(there, arguments)], 600, room, Streams(0, output, errors),
                                  {key: there(value) for key, value in variables.items()}, place, on_phone)
            if status == 128 + signal.SIGTERM:
                report(here, [executable, *arguments], here.senders)
            return status
        finally:
            follow(given, room, Path(temporary))


def listed(name: str) -> list[dict]:
    """What `cannot.toml` says of this device."""
    return [each for each in tomllib.loads(Path(__file__).with_name("cannot.toml").read_text())["cannot"] if name in each["on"]]


def judged(name: str, how: str, test: str, why: str) -> list[str]:
    """How a test ended, seen by what `cannot.toml` says of it on this device."""
    of = test[len("setUpClass ("):-1] if test.startswith("setUpClass (") else test.rpartition(".")[0]
    whole = next((each["why"] for each in listed(name) if of in each["tests"]), "")  # its class is there
    reason = whole or next((each["why"] for each in listed(name) if test in each["tests"]), "")
    if reason and (how == "passed" or how == "here" and not whole):
        return ["FAILED", test, f"it passes, but cannot.toml says that {name} can't run it: {reason}"]
    return ["can't", test, reason] if reason and (how in ("FAILED", "unsettled") or why == LEFT_OUT) else [how, test, why]


def packages() -> dict[str, dict]:
    """The packages of tests, each with the Python tests that have moved there."""
    return {file.parent.name: tomllib.loads(file.read_text())["moved"] for file in sorted((ROOT / "tests/packages").glob("*/moved.toml"))}


def moved() -> list[str]:
    """The tests whose copies in packages run in place of this suite's, with `btrc-build test --on=<device> tests/packages/<package>`:
    those of the packages that BTRC_DEVICES_PACKAGES names."""
    every = packages()
    return [f"tests.{test}" for package in os.environ.get("BTRC_DEVICES_PACKAGES", "").split() for test in every[package]]


def leave_out(name: str, classes: list[str]) -> None:
    """Skips the tests that `cannot.toml` lists with `run = false`, since how they end there says nothing, and those of `moved`."""
    left = {test: LEFT_OUT for each in listed(name) if not each.get("run", True) for test in each["tests"]}
    left = dict.fromkeys(moved(), MOVED) | left
    for each in {test.rpartition(".")[0] for test in left} & set(classes):
        module, _, kind = each.rpartition(".")
        kind = getattr(importlib.import_module(module), kind)
        tests = unittest.defaultTestLoader.getTestCaseNames(kind)
        skipped = [test for test in tests if f"{each}.{test}" in left]
        for test in skipped:
            setattr(kind, test, unittest.skip(left[f"{each}.{test}"])(getattr(kind, test)))
        kind.__unittest_skip__ = skipped == tests  # then nothing is prepared for them either


def replace_build(name: str) -> None:
    from btrc import build
    here, original = device(name), build.build
    command, headers = here.compiler()
    here.home.mkdir(parents=True, exist_ok=True)
    more = {"BTRC_CC": script(here.home / here.cc, command)} | ({"SDKROOT": str(headers)} if headers else {})
    with tempfile.NamedTemporaryFile("w", prefix="btrc-environment-", delete=False) as file:
        json.dump(dict(os.environ) | {"BTRC_DEVICES_STARTED": f"{file.name}.started"}, file)
    Lines.started = Path(f"{file.name}.started")
    Lines.started.touch()

    def built(package, store, *words, **options):
        if len(words) > 3 or any(map(options.get, ("target", "check_only", "only_look"))):  # `only_look` asks for a part of btrc
            return original(package, store, *words, **options)
        # The arguments that a test gives its compiler go to the device's compiler.
        added = os.environ.get("BTRC_CC", "").partition(" ")[2]
        with mock.patch.dict(os.environ, more | ({"BTRC_CC": f"{more['BTRC_CC']} {added}"} if added else {})):
            result = original(package, store, *words, **options | {"target": here.target, "processor": here.processor})
        if result is not None and result.executable:
            result.executable = script(Path(f"{result.executable}.on-{name}"), [sys.executable, "-B", __file__, "program", name, file.name, result.executable])
        return result

    build.build = built
    import manifests  # before the tests take `here` from it, which names the folder of a build
    manifests.here = lambda: build.joined(here.target, here.processor)
    import shared_tools
    shared_tools.memory_of = lambda process: here.memory(process.pid)  # the process here only starts the program there


def be_patient(names: list[str]) -> None:
    """Gives the tests of these classes more time for a program than they say, since it also has to get to the device."""
    for name in ("wait", "communicate"):
        original = getattr(subprocess.Popen, name)

        def longer(self, *words, original=original, **options):
            if (options.get("timeout") or 0) >= 5:  # a shorter one looks whether the program still runs
                options["timeout"] = max(options["timeout"], PATIENCE)
            while True:
                try:
                    return original(self, *words, **options)
                except subprocess.TimeoutExpired:
                    if (options.get("timeout") or 0) < PATIENCE or not list(Lines.started.parent.glob(f"{Lines.started.name}.busy-*")):
                        raise
                    words = ()  # the program has its input already
                    options.pop("input", None)

        setattr(subprocess.Popen, name, longer)
    limit = socket.socket.settimeout
    # A test's own server waits for its program too, which may first have to wait for a place on the device.
    socket.socket.settimeout = lambda self, seconds: limit(self, max(seconds, PATIENCE) if seconds is not None and seconds >= 5 else seconds)
    for name in names:
        module = importlib.import_module(".".join(name.split(".")[:2]))
        if hasattr(module, "KILL_AFTER"):
            module.KILL_AFTER = PATIENCE


class Lines(unittest.TextTestResult):
    """Writes a line for each test: how it ended, its name and the last line of its error."""

    started = Path(os.devnull)  # has a byte for each program that was started on the device
    prepared = None  # whether that has happened before the first test of the class
    before = 0       # what the file had when the test began, and nothing for setUpClass

    def startTest(self, test) -> None:
        super().startTest(test)
        self.how, self.before = ("passed", ""), self.started.stat().st_size
        if self.prepared is None:
            self.prepared = self.before > 0

    def addSubTest(self, test, subtest, error) -> None:
        super().addSubTest(test, subtest, error)
        if error:
            self.how = "FAILED", f"{subtest.params}: {error[1]}"

    def addError(self, test, error) -> None:
        super().addError(test, error)
        said = getattr(error[1], "stderr", None)  # of a program that failed
        self.how = "FAILED", f"{error[0].__name__}: {said if isinstance(said, str) and said.strip() else error[1]}"
        if not hasattr(test, "_testMethodName"):  # setUpClass
            self.stopTest(test)

    def addFailure(self, test, error) -> None:
        super().addFailure(test, error)
        self.how = "FAILED", str(error[1])

    def addSkip(self, test, reason) -> None:
        super().addSkip(test, reason)
        self.how = "skipped", reason
        if not hasattr(test, "_testMethodName"):
            self.stopTest(test)

    def stopTest(self, test) -> None:
        super().stopTest(test)
        if not self.prepared and self.started.stat().st_size == self.before:
            how, why = self.how
            self.how = ("here", "") if how == "passed" else (how, f"before it started a program there: {why}" if how == "FAILED" else why)
        said = Path(f"{self.started}.unsettled")
        if said.exists() or self.how[0] == "FAILED" and "TimeoutExpired" in self.how[1]:
            self.how = "unsettled", said.read_text() if said.exists() else self.how[1]
        said.unlink(missing_ok=True)
        print("\nRESULT", json.dumps([self.how[0], test.id(), self.how[1][-3000:]]), flush=True)


def lacking() -> str:
    """What this computer has too little of for another class. Its other work needs some too."""
    if (free := shutil.disk_usage(HOME).free) < FREE:
        return f"the disk has only {free / 1e9:.1f} GB free"
    said = Path("/proc/meminfo")
    free = 1024 * int(said.read_text().partition("MemAvailable:")[2].split()[0]) if said.exists() else SPARE
    return "" if free >= SPARE else f"only {free / 1e9:.1f} GB of the memory are available"


def classes(names: list[str]) -> dict[str, set[str]]:
    """The classes of tests, each with its tests."""
    found = {}
    def collect(suite) -> None:
        for each in suite:
            if isinstance(each, unittest.TestSuite):
                collect(each)
            else:
                own = each.id() if isinstance(each, unittest.loader._FailedTest) else f"{type(each).__module__}.{type(each).__qualname__}"
                found.setdefault(own, set()).add(each.id())
    collect(unittest.defaultTestLoader.loadTestsFromNames(names))
    return found


def digest(name: str) -> str:
    """What the file of a class of tests is."""
    file = ROOT / "tests" / f"{name.split('.')[1]}.py"
    return hashlib.sha256(file.read_bytes()).hexdigest() if file.exists() else ""


def completed(tests: set[str], lines: list[list[str]]) -> list[list[str]]:
    """The results of a class, and a line for each of its tests that gave none."""
    # What happened to the class itself, such as its setUpClass, says why.
    how, test, why = next((line for line in lines if line[1] not in tests), ("", "", "its class ended before it"))
    if test:
        why = f"{test} {how}: {why}"
    return lines + [[how if how in ("skipped", "can't") else "not run", each, why] for each in sorted(tests - {line[1] for line in lines})]


def written(how: str, test: str, why: str) -> str:
    """The line of a test, with the last line of its reason."""
    return f"{how}\t{test}\t{next((line for line in reversed(why.splitlines()) if line.strip()), '')[:300]}\n"


def clear(store, ours: set[Path]) -> None:
    """Deletes what isn't one of the files `ours` from a store when that is too much. The store does it itself, as after a build: it knows
    which folders are one thing, so a tool is there with all its files or not at all, and others can build beside it."""
    added = 0
    for file in store.root.rglob("*"):
        with contextlib.suppress(FileNotFoundError):  # a build has just renamed it
            added += file.stat().st_size if file not in ours and file.is_file() else 0
    if added > ROOM:
        store.used = {part for file in ours for part in file.relative_to(store.root).parts}
        store.sweep(KEPT)


def main(words: list[str]) -> int:
    if words[0] in ("store", "tests"):
        end_with_runner()
    if words[0] == "program":
        status = program(words[1], words[3], words[4:])
        if status > 128:  # as if a signal had ended the program itself
            signal.signal(status - 128, signal.SIG_DFL) if status - 128 not in (signal.SIGKILL, signal.SIGSTOP) else None
            os.kill(os.getpid(), status - 128)
        return status
    if words[0] == "store":
        replace_build(words[1])
        import shared_store
        shared_store.fill(STORE, PACKAGES, os.cpu_count() or 1)
        return 0
    if words[0] == "tests":
        replace_build(words[1])
        be_patient(words[2:])
        leave_out(words[1], words[2:])
        for module in list(sys.modules.values()):  # what this computer has isn't what the device has
            if hasattr(module, "vulkan_drivers"):
                module.vulkan_drivers = lambda: [None]
        if Path("/proc").exists():  # a program on the simulator is a process of the Mac itself
            spare_others(words[1])
        started(device(words[1]))
        threading.Thread(target=end_when_waiting, daemon=True).start()
        unittest.TestCase.maxDiff = None  # the log is all that stays of a failure
        unittest.main(module=None, argv=["tests", *words[2:]], testRunner=unittest.TextTestRunner(resultclass=Lines, stream=sys.stderr))
    name, jobs, names = words[0], int(words[1]), words[2:]
    here = device(name)
    if why := here.missing():
        raise Missing(f"no {name} here: {why}")
    started(here)
    threading.Thread(target=kept, args=[here], daemon=True).start()
    logs = HOME / "logs" / name
    logs.mkdir(parents=True, exist_ok=True)
    kept_here = logs / "here.json"  # the classes that had nothing for this device, and what their file was
    had_nothing = json.loads(kept_here.read_text()) if kept_here.exists() else {}
    every = classes(names or [f"tests.{each.stem}" for each in sorted((ROOT / "tests").glob("test_*.py"))])
    table = {test: ["not run", test, "the round was stopped before it"] for tests in every.values() for test in tests}
    chosen = list(every)
    if not names:
        os.environ["BTRC_DEVICES_PACKAGES"] = " ".join(packages())
        left = {each for each, tests in every.items() if tests - set(moved())}
        chosen = [each for each in every if each in left and had_nothing.get(each) != digest(each)]
        print(f"# {len(chosen)} classes of {len(every)}. {len(every) - len(left)} have moved to tests/packages, and "
              f"{len(left) - len(chosen)} started nothing on {name} and are as they were", file=sys.stderr, flush=True)
        for each in every.keys() - set(chosen):
            table |= {test: ["here", test, AS_BEFORE] if each in left else ["skipped", test, MOVED] for test in every[each]}
    before = [line for line in table.values() if line[0] != "not run"]

    def note(lines: list[list[str]]) -> None:
        table.update({line[1]: line for line in lines})
        if not names:
            (new := logs / "round.tsv.new").write_text("".join(written(*line) for line in table.values()))
            new.replace(logs / "round.tsv")

    note(before)
    os.environ.pop("BTRC_SHARED_STORE", None)
    os.environ["BTRC_TOOL_STORE"] = str(HOME / "tools")
    again = [sys.executable, "-B", "-m", "tests.devices.suite"]
    if child([*again, "store", name], cwd=ROOT, stdout=sys.stderr).wait():
        return 1
    os.environ["BTRC_SHARED_STORE"] = str(STORE)

    from btrc.store import Store
    small = sys.platform == "darwin"  # the Mac's disk. On a PC the store has so many files that a look at each takes minutes
    whole = Store(STORE)
    ours = {file for file in whole.root.rglob("*") if file.is_file()} if small else set()

    gate, starting, running = threading.Lock(), threading.Lock(), set()

    def run(each: str) -> list[list[str]]:
        with gate:
            if small:
                clear(whole, ours)
            running.add(each)
        try:
            return result(each)
        finally:
            with gate:
                running.remove(each)

    def result(each: str) -> list[list[str]]:
        began = time.monotonic()
        with starting:
            while lack := lacking():
                print(f"# {each} waits: {lack}", file=sys.stderr, flush=True)
                time.sleep(20)
            time.sleep(3 if len(running) > 1 else 0)  # until the one before has some of its memory
        with folder() as own, (logs / f"{each}.txt").open("w") as log:
            tests = child([*again, "tests", name, each], {"TMPDIR": str(own)}, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
            RUNNING.add(tests.pid)
            status = None
            try:
                ended = f"signal {-status} ended it" if (status := tests.wait(LIMIT)) < -1 else ""
            except subprocess.TimeoutExpired:
                ended = f"it didn't end in {LIMIT} s"
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(tests.pid, signal.SIGKILL)
            RUNNING.discard(tests.pid)
            tests.wait()
        said = (logs / f"{each}.txt").read_text(errors="replace")
        lines = [json.loads(line[7:]) for line in said.splitlines() if line.startswith("RESULT ")]
        if status == WAITED:
            lines.append(["FAILED", each, f"a test waited for something that never came. {each}.txt says where"])
        elif ended or not lines:
            lines.append(["unsettled", each, ended] if ended else ["FAILED", each, f"no result: {said[-500:]}"])
        lines = completed(every[each], [judged(name, *line) for line in lines])
        with gate:
            had_nothing.pop(each, None)
            if all(how in ("here", "skipped") for how, _, _ in lines):
                had_nothing[each] = digest(each)
            kept_here.write_text(json.dumps(had_nothing, indent=1, sort_keys=True))
            note(lines)
        print("".join(written(*line) for line in lines), end="", flush=True)
        print(f"# {each}: {time.monotonic() - began:.0f} s", file=sys.stderr, flush=True)
        return lines

    with scratch() as folder, ThreadPoolExecutor(jobs) as pool:
        list(pool.map(run, chosen))
    print("".join(written(*line) for line in before), end="")
    counts = {how: sum(line[0] == how for line in table.values()) for how in ("passed", "here", "FAILED", "can't", "skipped", "unsettled", "not run")}
    print(f"{name}: " + ", ".join(f"{count} {how}" for how, count in counts.items()) + f". The whole output is in {logs}.")
    return 1 if counts["FAILED"] or counts["unsettled"] or counts["not run"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
