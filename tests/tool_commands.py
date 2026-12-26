"""Runs for the tests the commands of `btrc-build` that are programs of tools/."""

import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Callable, Iterable
from pathlib import Path

import shared_tools  # noqa: F401
from patience import Patience

ROOT = Path(__file__).resolve().parents[1]
STORE = os.environ["BTRC_TOOL_STORE"]


def command(*words: object, language: str | Path = "") -> subprocess.CompletedProcess:
    options = ["--store", STORE, "--jobs", "4", *(["--language", str(language)] if language else [])]
    return subprocess.run([sys.executable, "-B", "-m", "btrc.cli", *map(str, words), *options], capture_output=True, text=True, timeout=900,
                          env={**os.environ, "PYTHONPATH": str(ROOT / "engine/python")}, check=False)


def write_docs(paths: Iterable[str | Path], out: str | Path) -> list[Path]:
    """Writes the pages for `paths` to the folder `out`, which is new, and returns the files."""
    done = command("docs", *paths, "--out", out)
    if done.returncode or done.stderr:
        raise AssertionError(done.stderr)
    return sorted(Path(out).iterdir())


def run_samples(paths: Iterable[str | Path], deps: Iterable[tuple[str, str | Path]] = (), language: str | Path = "") -> list[dict]:
    """What came of each sample in `paths`. `deps` are the packages that the samples can use."""
    named = [f"--dep={name}={folder}" for name, folder in deps]
    done = command("docs-test", *paths, "--json", *named, language=language)
    try:
        results = json.loads(done.stdout)
    except ValueError:
        raise AssertionError(done.stderr or done.stdout) from None
    if done.returncode != int(not all(each["ok"] for each in results)):
        raise AssertionError(f"exit code {done.returncode}: {done.stderr}")
    return results


class LiveRun:
    """`btrc-build live` on a package, until the program ends or the test does. What the command does is in a log, a line of JSON for
    each start, patch and error."""

    def __init__(self, test: unittest.TestCase, package: Path, language: str | Path, target: str = ""):
        folder = Path(tempfile.mkdtemp(prefix="btrc-live-"))
        self.log, self.output, self.errors = (folder / name for name in ("log", "output", "errors"))
        self.build = package / "build"
        words = [sys.executable, "-B", "-m", "btrc.cli", "live", str(package), "--store", STORE, "--language", str(language), "--jobs", "4",
                 *(["--target", target] if target else []), "--interval", "20", "--log", str(self.log)]
        with self.output.open("w") as output, self.errors.open("w") as errors:
            self.process = subprocess.Popen(words, stdout=output, stderr=errors, env={**os.environ, "PYTHONPATH": str(ROOT / "engine/python")},
                                            start_new_session=True)
        test.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        test.addCleanup(self.stop)

    def stop(self) -> None:
        """Ends the command and all that it has started."""
        with contextlib.suppress(ProcessLookupError, PermissionError):  # the second is macOS's for a group whose processes have all ended
            os.killpg(self.process.pid, signal.SIGKILL)
        self.process.wait()

    def said(self) -> list[dict]:
        lines = self.log.read_text().split("\n")[:-1] if self.log.exists() else []  # the last one can be half written
        return [json.loads(line) for line in lines]

    def events(self) -> list[dict]:
        """All but the notes on functions that haven't run yet: how many of those come depends on the time that the machine takes."""
        return [each for each in self.said() if each["event"] != "waits"]

    def names(self) -> list[str]:
        return [each["event"] for each in self.events()]

    def until(self, found: Callable[[], bool], seconds: int = 300) -> None:
        patience = Patience(STORE, self.build, seconds)
        while not found():
            if self.process.poll() is not None and not found():
                raise AssertionError(f"ended with {self.process.returncode}: {self.names()} {self.output.read_text()!r} {self.errors.read_text()}")
            if patience.is_over():
                raise AssertionError(f"nothing for {seconds} seconds: {self.names()} {self.output.read_text()!r} {self.errors.read_text()}")
            time.sleep(0.01)

    def until_events(self, *names: str) -> list[dict]:
        """Waits until it has done as many things, which have to be these."""
        self.until(lambda: len(self.events()) >= len(names))
        if (found := self.names()[:len(names)]) != [*names]:
            raise AssertionError(f"{found} instead of {names}: {self.errors.read_text()}")
        return self.events()

    def ended(self) -> tuple[int, str, str]:
        """The exit code of a program that ends by itself, what it printed, and the errors."""
        self.until(lambda: self.process.poll() is not None)
        return self.process.returncode, self.output.read_text(), self.errors.read_text()
