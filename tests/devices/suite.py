"""Runs test files of this repository on a device: what a test builds is built for the device, and what it starts runs there.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m tests.devices.suite android 8 tests.test_crypto_vectors ...

The number says how many test classes run at once. A build for this computer becomes one for the device, and the test gets
a script in place of the program, with the same arguments, input, output and exit status. A test that builds for another
system, or that looks into the files of the build, checks nothing about the device. One line says how each test ended.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

if __name__ == "__main__" and not __package__:  # a program's script starts this file by its path
    sys.path[:0] = [str(Path(__file__).resolve().parents[2]), str(Path(__file__).resolve().parents[1])]

from tests.devices import HOME, ROOT, Missing, Streams, contents, device, script, started

PACKAGES = ["Core", "System", "Crypto", "Net", "Image", "Audio", "GPU", "Testing"]  # what the tests needn't build again
LIMIT = 900  # seconds for a class of tests
ROOM = 200 << 20  # what one class after another may add to the store
BEFORE = "BTRC_DEVICES_BEFORE"  # names a file with the environment that the tests got


def program(name: str, executable: str, arguments: list[str]) -> int:
    """What a test starts in place of its program."""
    here, before = device(name), json.loads(Path(os.environ[BEFORE]).read_text())
    variables = {key: value for key, value in os.environ.items() if before.get(key) != value and key not in (BEFORE, "PWD", "OLDPWD", "SHLVL", "_")}
    own = Path.cwd()
    if here.shares_files or not here.has_files:
        return here.run(Path(executable), arguments, 600, own, Streams(0, 1, 2), variables)
    # The phone gets the temporary folders of the test that its program knows of, one beside the other, and finds each by a
    # relative path. What the program changes there is changed here at its end.
    temporary = os.path.realpath(tempfile.gettempdir())
    place = os.path.relpath(own, temporary) if own.is_relative_to(temporary) else "here"
    path = re.compile(re.escape(temporary) + r"/[^\s:;,'\"]+")
    known = {place.split("/")[0], *(os.path.relpath(at, temporary).split("/")[0] for word in (*arguments, *variables.values()) for at in path.findall(word))}
    there = lambda word: path.sub(lambda at: os.path.relpath(at[0], own if place != "here" else f"{temporary}/here"), word)  # noqa: E731
    with tempfile.TemporaryDirectory(prefix="btrc-device-", ignore_cleanup_errors=True) as folder:
        room = Path(os.path.realpath(folder), "room")
        (room / place).mkdir(parents=True)
        for each in known:
            if Path(temporary, each).is_dir():
                shutil.copytree(Path(temporary, each), room / each, symlinks=True, dirs_exist_ok=True,
                                ignore=shutil.ignore_patterns("build", "store", "stdlib", "spec", *PACKAGES))
        given, line = contents(room), " ".join(arguments)
        # A test that starts a server tells the program its port, in an address or as a word of its own.
        ports = {int(port) for port in re.findall(r"(?<![\w.])[1-9]\d{3,4}(?![\w.])", line) if 1024 <= int(port) < 65536
                 } if re.search(r"127\.0\.0\.1|localhost", line) else set()
        try:
            with here.reaching(ports):
                return here.run(Path(executable), [*map(there, arguments)], 600, room, Streams(0, 1, 2),
                                {key: there(value) for key, value in variables.items()}, place)
        finally:
            left = contents(room)
            for at in given.keys() - left.keys():
                Path(temporary, at).unlink(missing_ok=True)
            for at, data in left.items():
                if given.get(at) != data:
                    Path(temporary, at).parent.mkdir(parents=True, exist_ok=True)
                    Path(temporary, at).write_bytes(data)


def replace_build(name: str) -> None:
    from btrc import build
    here, original = device(name), build.build
    command, headers = here.compiler()
    here.home.mkdir(parents=True, exist_ok=True)
    more = {"BTRC_CC": script(here.home / "cc", command)} | ({"SDKROOT": str(headers)} if headers else {})
    with tempfile.NamedTemporaryFile("w", prefix="btrc-environment-", delete=False) as file:
        json.dump(dict(os.environ), file)
    os.environ[BEFORE] = file.name

    def built(package, store, *words, **options):
        if len(words) > 3 or any(map(options.get, ("target", "check_only", "only_look"))):  # `only_look` asks for a part of btrc
            return original(package, store, *words, **options)
        with mock.patch.dict(os.environ, more):
            result = original(package, store, *words, **options | {"target": here.target, "processor": here.processor})
        if result is not None and result.executable:
            result.executable = script(Path(f"{result.executable}.on-{name}"), [sys.executable, "-B", __file__, "program", name, result.executable])
        return result

    build.build = built


class Lines(unittest.TextTestResult):
    """Writes a line for each test: how it ended, its name and the last line of its error."""

    def startTest(self, test) -> None:
        super().startTest(test)
        self.how = "passed", ""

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
        print("\nRESULT", json.dumps([self.how[0], test.id(), self.how[1][-3000:]]), flush=True)


def classes(names: list[str]) -> list[str]:
    found = {}
    def collect(suite) -> None:
        for each in suite:
            if isinstance(each, unittest.TestSuite):
                collect(each)
            else:
                found[each.id() if isinstance(each, unittest.loader._FailedTest) else f"{type(each).__module__}.{type(each).__qualname__}"] = None
    collect(unittest.defaultTestLoader.loadTestsFromNames(names))
    return list(found)


def main(words: list[str]) -> int:
    if words[0] == "program":
        status = program(words[1], words[2], words[3:])
        if status > 128:  # as if a signal had ended the program itself
            signal.signal(status - 128, signal.SIG_DFL) if status - 128 not in (signal.SIGKILL, signal.SIGSTOP) else None
            os.kill(os.getpid(), status - 128)
        return status
    if words[0] == "store":
        replace_build(words[1])
        import shared_store
        shared_store.fill(HOME / "store", PACKAGES, os.cpu_count() or 1)
        return 0
    if words[0] == "tests":
        replace_build(words[1])
        unittest.main(module=None, argv=["tests", *words[2:]], testRunner=unittest.TextTestRunner(resultclass=Lines, stream=sys.stderr))
    name, jobs, names = words[0], int(words[1]), words[2:]
    here = device(name)
    if why := here.missing():
        raise Missing(f"no {name} here: {why}")
    started(here)
    logs = HOME / "logs" / name
    logs.mkdir(parents=True, exist_ok=True)
    os.environ.pop("BTRC_SHARED_STORE", None)
    os.environ["BTRC_TOOL_STORE"] = str(HOME / "tools")
    subprocess.run([sys.executable, "-B", "-m", "tests.devices.suite", "store", name], cwd=ROOT, stdout=sys.stderr, check=True)
    os.environ["BTRC_SHARED_STORE"] = str(HOME / "store")

    ours = {file for file in (HOME / "store").rglob("*") if file.is_file()}

    def tidy() -> None:
        """Removes what the tests added to the store when that is too much."""
        added = {file: file.stat().st_size for file in (HOME / "store").rglob("*") if file.is_file() and file not in ours}
        for file in added if sum(added.values()) > ROOM else ():
            file.unlink(missing_ok=True)

    def run(each: str) -> list[list[str]]:
        began = time.monotonic()
        with (logs / f"{each}.txt").open("w") as log:
            tests = subprocess.Popen([sys.executable, "-B", "-m", "tests.devices.suite", "tests", name, each], cwd=ROOT,
                                     stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            try:
                late = tests.wait(LIMIT) < -1
            except subprocess.TimeoutExpired:
                late = True
            with contextlib.suppress(ProcessLookupError):
                os.killpg(tests.pid, signal.SIGKILL)
            tests.wait()
        said = (logs / f"{each}.txt").read_text(errors="replace")
        lines = [json.loads(line[7:]) for line in said.splitlines() if line.startswith("RESULT ")]
        if late or not lines:
            lines.append(["FAILED", each, f"it didn't end in {LIMIT} s" if late else f"no result: {said[-500:]}"])
        for how, test, why in lines:
            first = next((line for line in reversed(why.splitlines()) if line.strip()), "")
            print(f"{how}\t{test}\t{first[:300]}", flush=True)
        if jobs == 1:  # nobody else uses the store meanwhile
            tidy()
        print(f"# {each}: {time.monotonic() - began:.0f} s", file=sys.stderr, flush=True)
        return lines

    with ThreadPoolExecutor(jobs) as pool:
        every = [line for lines in pool.map(run, classes(names)) for line in lines]
    counts = {how: sum(line[0] == how for line in every) for how in ("passed", "FAILED", "skipped")}
    print(f"{name}: " + ", ".join(f"{count} {how}" for how, count in counts.items()) + f". The whole output is in {logs}.")
    return 1 if counts["FAILED"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
