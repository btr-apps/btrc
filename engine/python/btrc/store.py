"""A content-addressed store with an action cache: the layout Bazel and LLVM's CAS use.

    actions/ef/efgh...  what an action produced, named by the hash of its inputs: "=", the SHA-256 of
                        the bytes and the bytes themselves when they're small, or "@" and the name of a blob
    blobs/ab/abcd...    larger outputs, named by their SHA-256, so equal ones are kept once
    lang/<id>           marshal-packed parsed .btrd tables, keyed by raw .btrd, reader.py and lexer.py digests
    costs.json          what the scheduler has measured on this machine, and when the store was last swept
    live/<id>.json      a package whose build graph says which actions it still uses

Entries are written under a temporary name and renamed into place, and one key always names the
same bytes, so builds running at the same time can share a store without a lock. An entry whose
bytes aren't those of its name, as after a full disk, is deleted and made again. A build writes
entries on a separate thread, so the thread that runs the build never waits on the disk, and it
reads its own entries back from memory.

The store caches results across packages, branches and clean checkouts. Within one package,
the build graph (queries.py) does better still: a result whose inputs haven't changed is never
looked up at all.
"""

import hashlib
import json
import marshal
import os
import queue
import re
import threading
import time
from pathlib import Path

INLINE = 64 * 1024  # outputs up to this size live in their action's file
NAME = re.compile(r"[0-9a-f]{64}")  # of a blob
WRITERS = 4  # background store writer threads, started on demand as the queue grows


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
        self.swept: int = saved.get("swept", time.time_ns())  # a new store has nothing to sweep yet
        self.lookups = 0  # actions looked up during this build
        self.used: set[str] = set()  # actions this build looked up or wrote
        self.recent: dict[str, bytes] = {}  # what this build wrote, read from here before it reaches the disk
        self.writes: queue.SimpleQueue = queue.SimpleQueue()
        self.writers: list[threading.Thread] = []
        self.write_error: Exception | None = None
        self.directories: set[str] = set()  # directories this process knows exist
        self.dir_lock = threading.Lock()

    def find(self, action: str) -> bytes | None:
        self.lookups += 1
        self.used.add(action)
        if action in self.recent:
            return self.recent[action]
        try:
            with open(path := os.path.join(self.root, "actions", action[:2], action), "rb") as file:
                entry = file.read()
            name, data = entry[1:65].decode("ascii", "replace"), entry[65:]
            if entry[:1] == b"@" and NAME.fullmatch(name):
                with open(path := os.path.join(self.root, "blobs", name[:2], name), "rb") as file:
                    data = file.read()
            if digest(data) == name:
                return data
            os.unlink(path)
        except FileNotFoundError:
            pass
        return None

    def put(self, action: str, data: bytes) -> None:
        self.used.add(action)
        if action in self.recent:
            return
        self.recent[action] = data
        self.writes.put((action, data))
        if not self.writers or (len(self.writers) < WRITERS and self.writes.qsize() > len(self.writers) * 8):
            worker = threading.Thread(target=self.write_entries, name=f"btrc store {len(self.writers) + 1}",
                                      daemon=True)
            self.writers.append(worker)
            worker.start()

    def write_entries(self) -> None:
        while (entry := self.writes.get()) is not None:
            action, data = entry
            try:
                blob = digest(data)
                if len(data) <= INLINE:
                    self.write(os.path.join(self.root, "actions", action[:2], action), b"=" + blob.encode() + data,
                               replace=False)
                    continue
                self.write(os.path.join(self.root, "blobs", blob[:2], blob), data, replace=False)
                self.write(os.path.join(self.root, "actions", action[:2], action), b"@" + blob.encode(), replace=False)
            except Exception as err:
                self.write_error = err

    def flush(self) -> None:
        """Waits until everything written so far is on disk."""
        if self.writers:
            for _ in self.writers:
                self.writes.put(None)
            for worker in self.writers:
                worker.join()
            self.writers.clear()
        if self.write_error is not None:
            err, self.write_error = self.write_error, None
            raise err

    def save(self) -> None:
        self.flush()
        saved = {"costs": self.costs, "swept": self.swept}
        self.write(self.root / "costs.json", json.dumps(saved, sort_keys=True).encode(), replace=True)

    def save_live(self, package: str, graph: str) -> None:
        """Records where a package's build graph is, so a sweep doesn't delete the actions it uses."""
        entry = json.dumps({"package": package, "graph": graph}).encode()
        self.write(self.root / "live" / f"{key(package)}.json", entry, replace=True)

    def sweep(self, keep_seconds: float, using: set[str]) -> int:
        """Deletes actions that no package's build graph uses and that are older than `keep_seconds`,
        then the blobs nothing points to. `using` is the actions of the package being built,
        which stay whatever their age. It runs at most once per `keep_seconds` and returns how
        many entries it deleted. Other packages not built within that time stop protecting theirs."""
        now = time.time_ns()
        age = int(keep_seconds * 1e9)
        if now - self.swept < age:
            return 0
        self.flush()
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
                with open(path, "rb") as file:
                    entry = file.read(65)
                if entry[:1] == b"@":
                    pointed.add(entry[1:].decode("ascii", "replace"))
        for path in (self.root / "blobs").glob("*/*"):
            if path.name not in pointed and path.stat().st_mtime_ns < cutoff:
                path.unlink()
                deleted += 1
        for path in (self.root / "lang").glob("*"):
            if not path.name.startswith(".") and path.stat().st_mtime_ns < cutoff:
                path.unlink()
                deleted += 1
        self.save()
        return deleted

    def write(self, path: Path | str, data: bytes, replace: bool) -> None:
        path = os.fspath(path)
        if not replace and os.path.exists(path):
            return
        directory, name = os.path.split(path)
        with self.dir_lock:
            known = directory in self.directories
        if not known:
            os.makedirs(directory, exist_ok=True)
            with self.dir_lock:
                self.directories.add(directory)
        temporary = os.path.join(directory, f".{name}.{os.getpid()}.{threading.get_ident()}")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(descriptor, view):]
        finally:
            os.close(descriptor)
        os.replace(temporary, path)
