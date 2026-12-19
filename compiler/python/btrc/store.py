"""A content-addressed store with an action cache: the layout Bazel and LLVM's CAS use.

    blobs/ab/abcd...    bytes, named by their SHA-256
    actions/ef/efgh...  the hash of the blob an action produced, named by the hash of its inputs
    costs.json          what the scheduler has measured on this machine, and when the store was last swept
    live/<id>.json      a package whose build graph says which actions it still uses

Entries are written under a temporary name and renamed into place, and one key always names the
same bytes, so builds running at the same time can share a store without a lock.

The store remembers results across packages, branches and clean checkouts. Within one package,
the build graph (queries.py) does better still: a result whose inputs haven't changed is never
looked up at all.
"""

from __future__ import annotations

import hashlib
import json
import marshal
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
        saved = read_json(root / "costs.json") or {}
        self.costs: dict[str, float] = saved.get("costs", {})
        self.swept: int = saved.get("swept", 0)
        self.lookups = 0  # actions looked up during this build
        self.used: set[str] = set()  # actions this build looked up or kept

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

    def save(self) -> None:
        saved = {"costs": self.costs, "swept": self.swept}
        self.write(self.root / "costs.json", json.dumps(saved, sort_keys=True).encode(), replace=True)

    def save_live(self, package: str, graph: str) -> None:
        """Notes where a package's build graph is, so a sweep keeps the actions it uses."""
        entry = json.dumps({"package": package, "graph": graph}).encode()
        self.write(self.root / "live" / f"{key(package)}.json", entry, replace=True)

    def sweep(self, keep_seconds: float, using: set[str]) -> int:
        """Deletes actions that no package's build graph uses and that are older than `keep_seconds`,
        then the blobs nothing points to. `using` holds the actions of the package being built,
        which are kept whatever their age. It runs at most once per `keep_seconds` and returns how
        many entries it deleted. Other packages not built within that time stop protecting theirs."""
        now = time.time_ns()
        age = int(keep_seconds * 1e9)
        if now - self.swept < age:
            return 0
        self.swept, cutoff = now, now - age
        live = self.used | using
        for path in (self.root / "live").glob("*.json"):
            entry = read_json(path)
            if entry is None or path.stat().st_mtime_ns < cutoff:
                continue
            try:
                with open(entry["graph"], "rb") as file:
                    graph, _ = marshal.loads(file.read())
                live.update(action for node in graph.values() for action in node[3])
            except (OSError, EOFError, ValueError, TypeError):
                continue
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
