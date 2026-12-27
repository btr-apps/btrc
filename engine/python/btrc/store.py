"""A content-addressed store with an action cache: the layout Bazel and LLVM's CAS use.

    actions/ef/efgh...  what an action produced, named by the hash of its inputs: "=", the SHA-256 of the
                        bytes and the bytes themselves when they're small, or "@" and the name of a blob
    blobs/ab/abcd...    larger outputs, named by their SHA-256, so equal ones are kept once
    lang/<id>           marshal-packed parsed .btrd tables, keyed by raw .btrd, reader.py and lexer.py digests
    compilers/<id>      the hash of each file that a C compiler runs or reads, with the file's stamp at that time
    states/<id>         an empty file: this store wrote the state of a package that has this hash, see build.py
    packages/, tools/   the packages that came from a repository, and the programs of tools/
    swept               when the store was last swept
    live/<id>           a package whose build graph says which actions it still uses

BTRC_SHARED_STORE can name a second store, which a build looks into for what its own doesn't have and never writes.
So a build whose own store is empty makes only what is new, as each test does with one store that has Core's results.
An installed btrc has such a store beside it, in built/store. It has what installed.py makes: `graphs/<id>`, the graph
of a check of the standard library, and the parse of each of its files.

Entries are written under a temporary name and renamed into place, and one key always names the
same bytes, so builds running at the same time can share a store without a lock. Bytes that
don't have the hash that the entry says, as after a full disk, count as not there and are made and
written again. What runs a job writes its entry, so the thread that runs the build seldom waits on the
disk, and it reads its own entries back from memory.

The store caches results across packages, branches and clean checkouts. Within one package,
the build graph (queries.py) does better still: a result whose inputs haven't changed is never
looked up at all.
"""

import hashlib
import json
import os
import tempfile
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

from .build import ROOT, Damaged, checked, kept, opened, packed, stamp_of, state_key

INLINE = 64 * 1024  # outputs up to this size live in their action's file
LIBRARY = "library-"  # begins the name of a graph of the standard library
INSTALLED = [store for store in [os.path.join(ROOT, "built", "store")] if os.path.isdir(store)]
WRITING = 3600 * 10**9  # a temporary file that is this old belongs to a build that was stopped


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def key(*parts: object) -> str:
    """The hash of an action's inputs. Parts are plain data: strings, numbers, lists and dicts."""
    return digest(json.dumps(parts, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode())


def places(store: str | Path, *name: str) -> list[str]:
    """Where a file of a store can be: in the store itself, in the shared one, and in the one of an installed btrc."""
    return [os.path.join(each, *name) for each in (store, os.environ.get("BTRC_SHARED_STORE"), *INSTALLED) if each]


def writable_dir(path: str) -> bool:
    """Whether `path` or its nearest existing ancestor is a writable directory."""
    probe = os.path.abspath(path)
    while not os.path.exists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            return False
        probe = parent
    return os.path.isdir(probe) and os.access(probe, os.W_OK | os.X_OK)


def default_store() -> str:
    """The default cache directory: XDG_CACHE_HOME/btrc/store or ~/.cache/btrc/store when writable, or a temp
    directory when HOME isn't writable (such as /homeless-shelter in a Nix sandbox)."""
    xdg, home = os.environ.get("XDG_CACHE_HOME"), os.path.expanduser("~")
    candidates = [*([] if not xdg else [os.path.join(xdg, "btrc", "store")]),
                  *([] if not home or home == "~" else [os.path.join(home, ".cache", "btrc", "store")])]
    tmp = os.environ.get("TMPDIR")
    fallback = tmp if tmp and writable_dir(tmp) else tempfile.gettempdir()
    return next((each for each in candidates if writable_dir(each)), os.path.join(fallback, "btrc-store"))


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


def settled(path: str, old: list | None) -> list | None:
    """The stamp of a file, once it has a text. Many editors empty a file before they write the new one, so what was
    emptied less than a second ago isn't taken for what somebody wants. `old` is its stamp in the last build."""
    while (stamp := stamp_of(path)) and not stamp[0] and old and old[0] and abs(time.time_ns() - stamp[1]) < 10 ** 9:
        time.sleep(0.002)
    return stamp


def read_settled(path: str, stamp: list, old: list | None, load: Callable[[str], str]) -> list:
    """The stamp of a file with the hash that `load` gives. If somebody writes it meanwhile, it's read again."""
    read = load(path)
    while (now := settled(path, old)) not in (stamp, None):
        stamp, read = now, load(path)
    return [*stamp, read]


def bring(files: dict[str, str], beside: str) -> None:
    """Makes the folder `Files` beside a program have a link for each name in `files` to the file or folder that it
    stands for, and no other link. The program finds there what the app brings, and a change in one needs no build.
    A computer with Windows refuses links unless its Developer Mode is on, and then the build fails with its error."""
    for at, _, _ in os.walk(folder := os.path.join(beside, "Files"), topdown=False):
        for each in [entry.path for entry in os.scandir(at) if entry.is_symlink()]:
            os.unlink(each)
        if not os.listdir(at):
            os.rmdir(at)
    for name, source in files.items():
        if not any(name.startswith(f"{each}/") for each in files):
            os.makedirs(os.path.dirname(place := os.path.join(folder, name)), exist_ok=True)
            os.symlink(source, place)


def write(path: str | os.PathLike, data: bytes, replace: bool = True) -> list | None:
    """Writes a file under a temporary name and renames it. Returns the stamp of the file it wrote, which can
    already be another build's when this returns."""
    path = os.fspath(path)
    if not replace:
        with suppress(OSError):
            return os.utime(path)  # it's there already, and now a sweep beside this build doesn't delete it
    directory, name = os.path.split(path)
    os.makedirs(directory, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{name}.", dir=directory)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(descriptor, view):]
        stamp = stamp_of(descriptor)
    finally:
        os.close(descriptor)
    os.replace(temporary, path)
    return stamp


def lent(piece: tuple) -> bool:
    """Whether a piece of a graph is in the file of the library's graph, see installed.py. No build writes there."""
    return isinstance(piece[0], tuple) and os.path.basename(piece[0][0]).startswith(f"graph-a-{LIBRARY}")


def place_of(pieces: dict[str, tuple]) -> str:
    """The file that a graph's own pieces are in, or nothing if none of them has a place yet."""
    return next((each[0][0] for each in pieces.values() if isinstance(each[0], tuple) and not lent(each)), "")


def other_place(state: str, pieces: dict[str, tuple]) -> str:
    """The file beside `state` that the pieces go to when they are all written again. Until then nobody needs it."""
    folder, name = os.path.split(state)
    first, second = (os.path.join(folder, f"graph-{each}-{name}") for each in "ab")
    return second if place_of(pieces) == first else first


def placed(state: str, pieces: dict[str, tuple]) -> dict[str, tuple]:
    """The pieces of a graph, each with its place in a file beside `state` instead of its bytes. Those without a place
    are written behind the others, so a build writes only what it has changed, and one that ends in the middle changes
    nothing for the next. If more than half of the file would be of no use, all pieces go to the other one."""
    new = {name: checked(piece) for name, piece in pieces.items() if isinstance(piece[0], bytes)}
    path = place_of(pieces)
    own = {name: piece for name, piece in pieces.items() if not lent(piece)}
    end, used = (stamp_of(path) or (0,))[0], sum(data[2] for data, _ in own.values() if isinstance(data, tuple))
    if not path or os.path.islink(path) or end > 2 * used + sum(map(len, new.values())):
        path, end, new = other_place(state, pieces), 0, {name: checked(piece) for name, piece in own.items()}
        write(path, b"".join(new.values()))
    else:
        with open(path, "ab") as file:
            file.writelines(new.values())
    places = {**pieces}
    for name, data in new.items():
        places[name], end = ((path, end, len(data)), pieces[name][1]), end + len(data)
    return places


def keep(place: str, files: dict[str, bytes]) -> None:
    """Writes a folder of files. It has its name only when it's complete."""
    os.makedirs(os.path.dirname(place), exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".", dir=os.path.dirname(place)) as folder:
        for path, data in files.items():
            if any(part in ("", ".", "..") for part in path.split("/")):
                raise ValueError(f"unsafe package path: {path}")
            file = os.path.join(folder, "made", *path.split("/"))
            os.makedirs(os.path.dirname(file), exist_ok=True)
            with open(file, "xb") as out:
                out.write(data)
        if not os.path.lexists(place):
            try:
                os.rename(os.path.join(folder, "made"), place)
            except OSError:
                if not os.path.isdir(place):  # else another build was faster
                    raise


class Store:
    def __init__(self, root: Path):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.lookups, self.used, self.recent, self.damaged = 0, set(), {}, set()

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
            if entry[:1] == b"@" and len(name) == 64 and all(c in "0123456789abcdef" for c in name):
                try:
                    with open(os.path.join(root, "blobs", name[:2], name), "rb") as file:
                        data = file.read()
                except (OSError, ValueError):  # ValueError: no file has such a name
                    pass
            if digest(data) == name:
                return data
            self.damaged.add(action)
        return None

    def keep(self, action: str, data: bytes) -> None:
        """An entry that is written stays here too, for the rest of this build."""
        self.used.add(action)
        self.recent[action] = data

    def write_entry(self, action: str, data: bytes, again: bool = False) -> None:
        blob = digest(data)
        if len(data) > INLINE:
            write(os.path.join(self.root, "blobs", blob[:2], blob), data, again)
        wire = (b"@" if len(data) > INLINE else b"=") + blob.encode() + (b"" if len(data) > INLINE else data)
        write(os.path.join(self.root, "actions", action[:2], action), wire, again)

    def save(self, state: str, data: bytes, pieces: dict[str, tuple]) -> None:
        """Writes the state of a package, and says that this store wrote it. Then nothing needs the file any more that
        the pieces of its graph were in before."""
        write(state, data)
        write(state_key(self.root, data), b"")
        with suppress(OSError):
            os.unlink(other_place(state, pieces))

    def sweep(self, keep_seconds: float, own: str = "") -> int:
        """Deletes the packages, tools and actions that no package's build graph uses and that are older than
        `keep_seconds`, then the blobs nothing points to. What this build used, whose entry in `live` is
        `own`, stays whatever its age. It runs at most once per `keep_seconds` and returns how many entries
        it deleted. Other packages not built within that time stop protecting theirs. Builds beside it can go on
        writing: it passes over what they rename or delete, and over their temporary files."""
        now = time.time_ns()
        age, swept = int(keep_seconds * 1e9), kept(self.root / "swept")[0]
        if swept is None or now - swept >= age:
            write(self.root / "swept", packed(now))
        if now - (swept or now) < age:
            return 0
        cutoff = now - age
        live = set(self.used)
        for path in (self.root / "live").glob("*"):
            entry, _ = kept(path)
            if entry is not None and (path.name == own or (stamp_of(path) or (0, 0))[1] >= cutoff):
                with suppress(Damaged):
                    live.update(a for part in (kept(entry["graph"], True, self.root)[1] or [{}])[-1].values()
                                if not lent(part) for n, v in opened(part).items() for a in (
                                    *v[3], *([n[1]] if n[0] == "package" else ())))
        deleted = 0
        for path in (path for kind in ("packages/*", "tools/*", "actions/*/*", "blobs/*/*", "lang/*", "compilers/*",
                                       "states/*") for path in self.root.glob(kind)):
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
        return deleted
