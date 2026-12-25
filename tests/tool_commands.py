"""Runs for the tests the commands of `btrc-build` that are programs of tools/."""

import atexit
import functools
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@functools.cache
def own_store() -> str:
    """A store for all tests of this process, so that the program is built once."""
    store = tempfile.mkdtemp(prefix="btrc-tools-")
    atexit.register(shutil.rmtree, store, ignore_errors=True)
    return store


def command(*words: object, language: str | Path = "") -> subprocess.CompletedProcess:
    options = ["--store", own_store(), "--jobs", "4", *(["--language", str(language)] if language else [])]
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
