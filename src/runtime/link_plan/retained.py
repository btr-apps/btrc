"""Build outputs retain their debugger inputs independently of the object cache."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from functools import cache
from pathlib import Path
from typing import ClassVar

from src.compiler.python.artifacts.publication import ArtifactPublisher
from src.runtime.link_plan.plan_json import NativePlanError, PlanJson


@cache
def _clonefile():
    """APFS can give a debugger its own inode without copying the object bytes."""
    if sys.platform == "darwin":
        with contextlib.suppress(ImportError, AttributeError, OSError):
            import ctypes

            clone = ctypes.CDLL(None).clonefile
            clone.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32)
            clone.restype = ctypes.c_int
            return clone
    return None


def copy_object(source: Path, destination: Path) -> None:
    """Make a private copy in a fresh staging directory."""
    # A hard link would let eviction, timestamp changes or later damage to
    # one cache entry invalidate every attached debugger using the object.
    clone = _clonefile()
    if clone is None or clone(os.fsencode(source), os.fsencode(destination), 0) != 0:
        shutil.copyfile(source, destination)


def _stage_object(source: Path, destination: Path) -> None:
    copy_object(source, destination)
    # Darwin N_OSO needs a nonzero timestamp stable across identical builds.
    os.utime(destination, (1, 1))


class RetainedGenerations:
    """The retained debug-object and adapter-source generations an output needs.

    Each executable's debug map names one debug-object generation and its
    adapter sources one adapter generation, so neither can be rewritten in
    place. Every output instead names the generations it uses in its own
    record, written under the directory's retention lock when a generation is
    chosen -- before any compile or link reads it -- and keeps the two newest
    of each kind: the one its executable uses and the one the executable it
    replaced used, for a debugger still attached to that. Under the same lock,
    any generation no record names is removed. A record whose output has been
    gone for an hour releases its generations too.
    """

    KEEP = 2
    ORPHAN_SECONDS = 3600
    RECORD_PREFIX = ".btrc-generations-v1-"
    PREFIXES: ClassVar[dict[str, tuple[str, ...]]] = {
        "debug": (".btrc-debug-v1-", ".btrc-debug-private-"),
        "adapters": (".btrc-adapters-v1-", ".btrc-adapters-private-"),
    }

    def __init__(self, parent: Path, output: Path) -> None:
        self.parent = parent
        self.output = output.name
        self.record = parent / f"{self.RECORD_PREFIX}{hashlib.sha256(self.output.encode()).hexdigest()}.json"

    def lock(self) -> contextlib.AbstractContextManager[object]:
        return ArtifactPublisher().lock(self.parent, "native-generations")

    def claim(self, kind: str, generation: Path) -> None:
        """Record `generation` as this output's newest of `kind`, then remove
        what no output needs. The caller holds lock()."""
        record = self._load(self.record) or {"schema": 1, "output": self.output, "debug": [], "adapters": []}
        names = [generation.name, *(name for name in record[kind] if name != generation.name)]
        record[kind] = names[: self.KEEP]
        encoded = (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            with tempfile.NamedTemporaryFile(dir=self.parent, prefix=".btrc-generations-", delete=False) as stream:
                staged = Path(stream.name)
                stream.write(encoded)
            try:
                os.replace(staged, self.record)
            finally:
                staged.unlink(missing_ok=True)
        except OSError:
            # Without this output's record, nothing may be judged unused.
            return
        self._prune()

    def _load(self, path: Path) -> dict[str, object] | None:
        try:
            if not stat.S_ISREG(path.lstat().st_mode):
                return None
            record = json.loads(PlanJson.read_regular(path))
        except OSError, ValueError:
            return None
        if (
            not isinstance(record, dict)
            or record.get("schema") != 1
            or not isinstance(record.get("output"), str)
            or any(
                not isinstance(record.get(kind), list) or not all(isinstance(name, str) for name in record[kind])
                for kind in self.PREFIXES
            )
        ):
            return None
        return record

    def _prune(self) -> None:
        needed: set[str] = set()
        with os.scandir(self.parent) as entries:
            records = [
                Path(entry.path)
                for entry in entries
                if entry.name.startswith(self.RECORD_PREFIX) and entry.name.endswith(".json")
            ]
        for path in records:
            record = self._load(path)
            if record is None:
                continue
            with contextlib.suppress(OSError):
                if (
                    path != self.record
                    and not os.path.lexists(self.parent / str(record["output"]))
                    and time.time() - path.lstat().st_mtime > self.ORPHAN_SECONDS
                ):
                    path.unlink()
                    continue
            for kind in self.PREFIXES:
                needed.update(record[kind])
        prefixes = tuple(prefix for kind in self.PREFIXES.values() for prefix in kind)
        with os.scandir(self.parent) as entries:
            unused = [
                Path(entry.path)
                for entry in entries
                if entry.name.startswith(prefixes) and entry.is_dir(follow_symlinks=False) and entry.name not in needed
            ]
        for path in unused:
            shutil.rmtree(path, ignore_errors=True)

    def debug_objects(
        self,
        objects: Sequence[Path],
        temporary: Path,
        known: Mapping[str, str],
        jobs: int,
        identity: Callable[[Path], Mapping[str, object]],
    ) -> tuple[list[Path], str]:
        """Retain an independent generation with the order used by the linker."""
        def digest(path: Path) -> str:
            if (verified := known.get(str(path))) is not None:
                return verified
            with path.open("rb") as stream:
                return hashlib.file_digest(stream, "sha256").hexdigest()

        with contextlib.ExitStack() as stack:
            apply = map
            if jobs > 1 and len(objects) > 1:
                apply = stack.enter_context(ThreadPoolExecutor(max_workers=min(jobs, len(objects)))).map
            hashes = {p.name: sha for p, sha in zip(objects, apply(digest, objects), strict=True)}
            encoded = (json.dumps({"schema": 1, "objects": hashes}, sort_keys=True) + "\n").encode("utf-8")
            destination = self.parent / f".btrc-debug-v1-{hashlib.sha256(encoded).hexdigest()}"

            def matches(directory: Path) -> bool:
                def valid(name: str) -> bool:
                    path = directory / name
                    status = path.lstat()
                    return (
                        stat.S_ISREG(status.st_mode)
                        and status.st_mtime_ns == 1_000_000_000
                        and identity(path)["sha256"] == hashes[name]
                    )

                try:
                    if not stat.S_ISDIR(directory.lstat().st_mode):
                        return False
                    with os.scandir(directory) as entries:
                        if {entry.name for entry in entries} != {*hashes, "manifest.json"}:
                            return False
                    return PlanJson.read_regular(directory / "manifest.json") == encoded and all(apply(valid, hashes))
                except OSError, ValueError:
                    return False

            def claim(directory: Path, status: str) -> tuple[list[Path], str]:
                self.claim("debug", directory)
                return [directory / p.name for p in objects], status

            # Claim under the retention lock so pruning cannot race selection.
            with self.lock():
                if matches(destination):
                    return claim(destination, "retained")
            staged = temporary / "debug-objects"
            staged.mkdir()
            list(apply(_stage_object, objects, (staged / path.name for path in objects)))
            (staged / "manifest.json").write_bytes(encoded)
            with self.lock():
                status = "retained"
                if os.path.lexists(destination):
                    if matches(destination):
                        return claim(destination, status)
                    # Never repair a generation used by another executable.
                    destination = self.parent / f".btrc-debug-private-{temporary.name}"
                    status = "retained-private"
                staged.rename(destination)
                if not matches(destination):
                    raise NativePlanError("retained debug object generation changed during publication")
                return claim(destination, status)
