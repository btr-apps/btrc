"""A content-addressed store with an action cache: the layout Bazel and LLVM's CAS use.

    blobs/ab/abcd...    bytes, named by their SHA-256
    actions/ef/efgh...  the hash of the blob an action produced, named by the hash of its inputs
    files.json          size, mtime and inode of each file read, so an unchanged file is never read again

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


class Store:
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.files: dict[str, list] = {}
        self.saved = 0  # when files.json was written, in nanoseconds
        try:
            memo = json.loads((root / "files.json").read_text())
            self.files, self.saved = memo["files"], memo["saved"]
        except (FileNotFoundError, ValueError, KeyError):
            pass
        self.reads = 0  # files read from disk during this build
        self.loaded: dict[str, bytes] = {}

    def find(self, action: str) -> bytes | None:
        try:
            blob = (self.root / "actions" / action[:2] / action).read_text()
            return (self.root / "blobs" / blob[:2] / blob).read_bytes()
        except FileNotFoundError:
            return None

    def keep(self, action: str, data: bytes) -> str:
        blob = digest(data)
        self.write(self.root / "blobs" / blob[:2] / blob, data, replace=False)
        self.write(self.root / "actions" / action[:2] / action, blob.encode(), replace=False)
        return blob

    def file_digest(self, path: Path) -> str:
        """A file's SHA-256, read from disk only when its size, mtime or inode changed. As in git's
        index, a file stamped no earlier than the memo is read again, so an edit made in the same
        clock tick as the last build is never missed."""
        status = path.stat()
        stamp = [status.st_size, status.st_mtime_ns, status.st_ino]
        entry = self.files.get(str(path))
        if entry is not None and entry[:3] == stamp and status.st_mtime_ns < self.saved:
            return entry[3]
        data = path.read_bytes()
        self.reads += 1
        self.loaded[str(path)] = data
        self.files[str(path)] = stamp + [digest(data)]
        return self.files[str(path)][3]

    def record(self, path: Path, file_digest: str) -> None:
        """Notes a file this build wrote, so the next build knows its hash without reading it."""
        status = path.stat()
        self.files[str(path)] = [status.st_size, status.st_mtime_ns, status.st_ino, file_digest]

    def read_text(self, path: Path) -> str:
        if str(path) not in self.loaded:
            self.loaded[str(path)] = path.read_bytes()
            self.reads += 1
        return self.loaded[str(path)].decode()

    def save(self) -> None:
        memo = {"saved": time.time_ns(), "files": self.files}
        self.write(self.root / "files.json", json.dumps(memo, sort_keys=True).encode(), replace=True)

    def write(self, path: Path, data: bytes, replace: bool) -> None:
        if not replace and path.exists():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}")
        temporary.write_bytes(data)
        os.replace(temporary, path)
