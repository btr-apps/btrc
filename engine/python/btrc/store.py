"""A content-addressed store with an action cache: the layout Bazel and LLVM's CAS use.

    actions/ef/efgh...  what an action produced, named by the hash of its inputs: "=", the SHA-256 of the
                        bytes and the bytes themselves when they're small, or "@" and the name of a blob
    blobs/ab/abcd...    larger outputs, named by their SHA-256, so equal ones are kept once
    lang/<id>           marshal-packed parsed .btrd tables, keyed by raw .btrd, reader.py and lexer.py digests
    costs               what the scheduler has measured on this machine, and when the store was last swept
    live/<id>           a package whose build graph says which actions it still uses

BTRC_SHARED_STORE can name a second store, which a build looks into for what its own doesn't have and never writes.
So a build whose own store is empty makes only what is new, as each test does with one store that has Core's results.

Entries are written under a temporary name and renamed into place, and one key always names the
same bytes, so builds running at the same time can share a store without a lock. Bytes that
don't have the hash that the entry says, as after a full disk, count as not there and are made and
written again. A build writes entries on a separate thread, so the thread that runs the build never
waits on the disk, and it reads its own entries back from memory.

The store caches results across packages, branches and clean checkouts. Within one package,
the build graph (queries.py) does better still: a result whose inputs haven't changed is never
looked up at all.
"""

import hashlib
import json
import os
import queue
import tempfile
import threading
import time
from contextlib import suppress
from pathlib import Path

from .build import kept, packed, stamp_of

INLINE = 64 * 1024  # outputs up to this size live in their action's file
WRITERS = 4  # background store writer threads, started on demand as the queue grows
WRITING = 3600 * 10**9  # a temporary file that is this old belongs to a build that was stopped


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def key(*parts: object) -> str:
    """The hash of an action's inputs. Parts are plain data: strings, numbers, lists and dicts."""
    return digest(json.dumps(parts, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode())


def places(store: str | Path, *name: str) -> list[str]:
    """Where a file of a store can be: in the store itself, and in the shared one if there is one."""
    return [os.path.join(each, *name) for each in (store, os.environ.get("BTRC_SHARED_STORE")) if each]


def saved(store: str | Path, *name: str) -> object:
    """The value that `packed` wrote into a file of a store or of the shared one, or None."""
    return next((value for path in places(store, *name) if (value := kept(path)[0]) is not None), None)


def changed(path: str, known: list | None) -> bool:
    """Whether a file has something else in it than when the build hashed it. `known` is its stamp then and its hash,
    or None if it wasn't there. Only a file with another stamp is read."""
    if known is None or (now := stamp_of(path)) is None:
        return known is not None or os.path.exists(path)
    if now == known[:3]:
        return False
    try:
        with open(path, "rb") as file:
            return digest(file.read()) != known[3]
    except OSError:
        return True


def keep(place: str, files: dict[str, bytes]) -> None:
    """Writes a folder of files. It has its name only when it's complete."""
    os.makedirs(os.path.dirname(place), exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".", dir=os.path.dirname(place)) as folder:
        for path, data in files.items():
            file = os.path.join(folder, "made", *path.split("/"))
            os.makedirs(os.path.dirname(file), exist_ok=True)
            with open(file, "xb") as out:
                out.write(data)
        if not os.path.isdir(place):  # another build can have been faster
            os.rename(os.path.join(folder, "made"), place)


class Store:
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        saved = kept(root / "costs")[0] or {}
        self.costs: dict[str, float] = saved.get("costs", {})
        self.swept: int = saved.get("swept", time.time_ns())  # a new store has nothing to sweep yet
        self.lookups = 0  # actions looked up during this build
        self.used: set[str] = set()  # actions this build looked up or wrote
        self.recent: dict[str, bytes] = {}  # what this build wrote, read from here before it reaches the disk
        self.damaged: set[str] = set()  # actions whose bytes on the disk aren't what they were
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
        for root in places(self.root):
            try:
                with open(os.path.join(root, "actions", action[:2], action), "rb") as file:
                    entry = file.read()
            except FileNotFoundError:
                continue
            name, data = entry[1:65].decode("ascii", "replace"), entry[65:]
            if entry[:1] == b"@":
                try:
                    with open(os.path.join(root, "blobs", name[:2], name), "rb") as file:
                        data = file.read()
                except (OSError, ValueError):  # ValueError: no file has such a name
                    pass
            if digest(data) == name:
                return data
            self.damaged.add(action)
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
                blob, again = digest(data), action in self.damaged
                entry = b"=" + blob.encode() + data
                if len(data) > INLINE:
                    entry = b"@" + blob.encode()
                    self.write(os.path.join(self.root, "blobs", blob[:2], blob), data, replace=again)
                self.write(os.path.join(self.root, "actions", action[:2], action), entry, replace=again)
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
        self.write(self.root / "costs", packed({"costs": self.costs, "swept": self.swept}), replace=True)

    def save_live(self, package: str, graph: str) -> None:
        """Records where a package's build graph is, so a sweep doesn't delete the actions it uses."""
        self.write(self.root / "live" / key(package), packed({"package": package, "graph": graph}), replace=True)

    def sweep(self, keep_seconds: float, using: set[str]) -> int:
        """Deletes the packages, tools and actions that no package's build graph uses and that are older than
        `keep_seconds`, then the blobs nothing points to. `using` is the actions and packages of this build,
        which stay whatever their age. It runs at most once per `keep_seconds` and returns how many entries
        it deleted. Other packages not built within that time stop protecting theirs. Builds beside it can go on
        writing: it passes over what they rename or delete, and over their temporary files."""
        now = time.time_ns()
        age = int(keep_seconds * 1e9)
        if now - self.swept < age:
            return 0
        self.flush()
        self.swept, cutoff = now, now - age
        live = self.used | using
        for path in (self.root / "live").glob("*"):
            entry, _ = kept(path)
            if entry is None or (stamp_of(path) or (0, 0))[1] < cutoff:
                continue
            graph, _ = kept(entry["graph"], True)[1] or ({}, [])
            live.update(action for node in graph.values() for action in node[3])
            live.update(node[1] for node in graph if node[0] == "package")
        deleted = 0
        for path in (path for kind in ("packages/*", "tools/*", "actions/*/*", "blobs/*/*", "lang/*", "compilers/*")
                     for path in self.root.glob(kind)):
            with suppress(OSError):  # another build has just renamed or deleted it
                limit = cutoff - WRITING if path.name.startswith(".") else cutoff
                if live.isdisjoint((path.name, str(path))) and path.stat().st_mtime_ns < limit:
                    # A folder loses its name first, so that no build finds a part of it. What is in it goes before it.
                    gone = path.rename(path.with_name(f".{path.name}")) if path.is_dir() else path
                    for each in (*sorted(gone.rglob("*"), reverse=True), gone):
                        each.rmdir() if each.is_dir(follow_symlinks=False) else each.unlink()
                    deleted += 1
                elif path.parts[-3] == "actions":
                    with open(path, "rb") as file:
                        entry = file.read(65)
                    if entry[:1] == b"@":
                        live.add(entry[1:].decode("ascii", "replace"))  # its blob, and blobs come after actions
        self.save()
        return deleted

    def write(self, path: Path | str, data: bytes, replace: bool) -> list | None:
        """Writes a file under a temporary name and renames it. Returns the stamp of the file it wrote, which can
        already be another build's when this returns."""
        path = os.fspath(path)
        if not replace:
            with suppress(OSError):
                return os.utime(path)  # it's there already, and now a sweep beside this build doesn't delete it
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
            stamp = stamp_of(descriptor)
        finally:
            os.close(descriptor)
        os.replace(temporary, path)
        return stamp
