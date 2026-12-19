"""A content-addressed store with an action cache: the layout Bazel and LLVM's CAS use.

    blobs/ab/abcd...    bytes, named by their SHA-256
    actions/ef/efgh...  the hash of the blob an action produced, named by the hash of its inputs
    files.json          each file's size, mtime and inode with its hash, so an unchanged file is never
                        read again, and the costs the scheduler has measured on this machine
    live/<id>.json      the actions a package's last build used, which a sweep keeps

Entries are written under a temporary name and renamed into place, and one key always names the
same bytes, so builds running at the same time can share a store without a lock.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def key(*parts: object) -> str:
    """The hash of an action's inputs. Parts are plain data: strings, numbers, lists and dicts."""
    return digest(json.dumps(parts, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode())


def read_json(path: Path) -> dict | list | None:
    try:
        return json.loads(path.read_bytes())
    except (FileNotFoundError, ValueError):
        return None


class Store:
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        memo = read_json(root / "files.json") or {}
        self.files: dict[str, list] = memo.get("files", {})
        self.saved: int = memo.get("saved", 0)  # when files.json was written, in nanoseconds
        self.swept: int = memo.get("swept", 0)
        self.costs: dict[str, float] = memo.get("costs", {})
        self.reads = 0  # source files read from disk during this build
        self.lookups = 0  # actions looked up during this build
        self.used: set[str] = set()  # actions this build looked up or kept
        self.loaded: dict[str, bytes] = {}

    # Actions

    def find(self, action: str) -> bytes | None:
        self.lookups += 1
        self.used.add(action)
        try:
            blob = (self.root / "actions" / action[:2] / action).read_text()
            return (self.root / "blobs" / blob[:2] / blob).read_bytes()
        except FileNotFoundError:
            return None

    def keep(self, action: str, data: bytes) -> None:
        self.used.add(action)
        blob = digest(data)
        self.write(self.root / "blobs" / blob[:2] / blob, data, replace=False)
        self.write(self.root / "actions" / action[:2] / action, blob.encode(), replace=False)

    # Files

    def unchanged(self, path: Path) -> bool:
        """Whether a file is as the store last saw it, from one stat. As in git's index, a file
        stamped no earlier than the memo counts as changed, so an edit made in the same clock tick as
        the last build is never missed."""
        try:
            status = path.stat()
        except FileNotFoundError:
            return False
        entry = self.files.get(str(path))
        return (entry is not None and entry[:3] == [status.st_size, status.st_mtime_ns, status.st_ino]
                and status.st_mtime_ns < self.saved)

    def file_digest(self, path: Path) -> str:
        """A file's SHA-256, read from disk only when its stat changed."""
        if self.unchanged(path):
            return self.files[str(path)][3]
        data = path.read_bytes()
        self.reads += 1
        self.loaded[str(path)] = data
        self.record(path, digest(data))
        return self.files[str(path)][3]

    def record(self, path: Path, file_digest: str) -> None:
        """Notes a file's hash, so the next build knows it without reading the file."""
        status = path.stat()
        self.files[str(path)] = [status.st_size, status.st_mtime_ns, status.st_ino, file_digest]

    def read_text(self, path: Path) -> str:
        if str(path) not in self.loaded:
            self.loaded[str(path)] = path.read_bytes()
            self.reads += 1
        return self.loaded[str(path)].decode()

    # Saving

    def save(self) -> None:
        memo = {"saved": time.time_ns(), "swept": self.swept, "costs": self.costs, "files": self.files}
        self.write(self.root / "files.json", json.dumps(memo, sort_keys=True).encode(), replace=True)

    def save_live(self, package: str) -> None:
        """Notes the actions this build used, which sweeps keep while this stays the package's last build."""
        self.write(self.root / "live" / f"{key(package)}.json", json.dumps(sorted(self.used)).encode(), replace=True)

    def sweep(self, keep_seconds: float) -> int:
        """Deletes actions that no package's last build used and that are older than `keep_seconds`,
        then the blobs nothing points to. It runs at most once per `keep_seconds` and returns how many
        entries it deleted. Packages not built within that time stop protecting their actions."""
        now = time.time_ns()
        age = int(keep_seconds * 1e9)
        if now - self.swept < age:
            return 0
        self.swept, cutoff = now, now - age
        live = set(self.used)
        for path in (self.root / "live").glob("*.json"):
            if path.stat().st_mtime_ns >= cutoff:
                live.update(read_json(path) or [])
        deleted, pointed = 0, set()
        for path in (self.root / "actions").glob("*/*"):
            if path.name not in live and path.stat().st_mtime_ns < cutoff:
                path.unlink()
                deleted += 1
            else:
                pointed.add(path.read_text())
        for path in (self.root / "blobs").glob("*/*"):
            if path.name not in pointed and path.stat().st_mtime_ns < cutoff:
                path.unlink()
                deleted += 1
        self.save()
        return deleted

    def write(self, path: Path, data: bytes, replace: bool) -> None:
        if not replace and path.exists():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}")
        temporary.write_bytes(data)
        os.replace(temporary, path)
