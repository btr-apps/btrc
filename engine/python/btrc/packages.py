"""The packages that a package depends on: those in folders of this computer, those that come with btrc, and those from
repositories, which the package's `btrc.lock` names with the hash of their files.

What comes from the network is only data here. tools/packages gets the files with git and checks their names. They are
hashed in memory and compared with the lock, and only then written, to a folder of the store named after their hash.
"""

import json
import os
import tomllib

from . import tools
from .build import executable_on_path, folder_of, stamp_of
from .manifest import LOCK, MANIFEST, declared, errors
from .reader import LanguageError
from .run import BuildError
from .store import digest, keep, key


class Graph:
    """The folder of every package of a build. Whoever uses a package gets the same one."""

    def __init__(self, run, again: dict[str, str] = {}):  # `again`: those that the lock doesn't hold on to, and
        # what a message calls them
        self.run, self.store = run, os.path.join(run.store.root, "packages")
        self.uses: dict[str, list[str]] = {}  # a package's folder -> the folders of the packages it uses
        self.chosen: dict[str, tuple] = {}  # a package's name -> what is wanted, by whom, and its folder
        self.lock, self.used = self.read_lock(), {}
        self.held = [each for each in self.lock.get("packages", ()) if each["name"] not in again]
        self.walk(run.package)
        for name, shown in again.items():
            if declared(run, run.read(os.path.join(self.chosen[name][2], MANIFEST)), "") is None:
                raise BuildError("E0004", f"{shown} has a {MANIFEST} with mistakes")
        if [self.used[name] for name in sorted(self.used)] != self.lock.get("packages", []):
            self.write_lock()
        run.reads = 0  # a build says how many sources it read, and these are none

    def walk(self, root: str) -> None:
        """Finds the packages that a package uses, and those that they use in turn. One that can't be read uses none
        here: its own rule reports it."""
        try:
            said = declared(self.run, self.run.read(os.path.join(root, MANIFEST)), "")
        except (OSError, LanguageError):
            said = None
        self.uses[root] = []
        if said and not self.chosen:
            self.chosen[said["name"]] = root, "this is one", root
        for name, wants, _ in said["uses"] if said else ():
            self.uses[root].append(place := self.folder(said["name"], root, name, wants))
            if place not in self.uses:
                self.walk(place)

    def folder(self, user: str, root: str, name: str, wants: str | list) -> str:
        fetched, url = next(((self.place(each), each["git"]) for each in self.used.values()
                             if inside(root, self.place(each))), (None, ""))
        if isinstance(wants, str):
            path = os.path.join(root, wants)
            self.run.folders[path] = folder_of(path)  # as written: a link can lead somewhere else later
            shown, wanted = wants, os.path.realpath(path)
            outside = fetched and not inside(wanted, fetched) and wanted not in self.uses[self.run.package] and (
                wanted not in self.run.stdlib.values())
        else:
            shown, wanted = " of ".join(reversed(wants)), wants
            outside = fetched and wants[0].startswith("file:") and not url.startswith("file:")
        if outside:
            raise BuildError("E0004", f"{user} comes from a repository and wants {name} from this computer: {shown}")
        if name not in self.chosen:
            place = self.fetched(name, *wants) if wanted is wants else wanted
            self.chosen[name] = wanted, f"{user} wants {shown}", place
        before, why, place = self.chosen[name]
        if wanted not in (before, place):
            raise BuildError("E0004", f"a program has one {name}: {why}, and {user} wants {shown}")
        return place

    def place(self, entry: dict) -> str:
        return os.path.join(self.store, entry["sha256"])

    def fetched(self, name: str, url: str, version: str) -> str:
        """The folder of a package from a repository, with the files that the lock says, or fetched now."""
        entry = next((each for each in self.held
                      if (each["name"], each["git"], each["version"]) == (name, url, version)), {})
        if entry and os.path.isdir(self.place(entry)):
            os.utime(self.place(entry))  # so that a sweep beside this build keeps it
        else:
            commit, *said = asked(self.run, "fetch", name, url, version)
            files = dict(zip(map(bytes.decode, said[::2]), said[1::2]))
            made = {"name": name, "git": url, "version": version, "commit": commit.decode(),
                    "sha256": hashed({path: digest(data) for path, data in files.items()})}
            for part in entry:
                if entry[part] != made[part]:
                    raise BuildError("E0004", f"{name} isn't what it was: the {part} of {version} of {url} is "
                                              f"{made[part]}, and {LOCK} says {entry[part]}")
            entry = made
            keep(self.place(entry), files)
        if self.content(self.place(entry)) != entry["sha256"]:
            raise BuildError("E0004", f"{self.place(entry)} doesn't have the files of {name} that {LOCK} says. "
                                      "Delete it, and the next build fetches them again")
        self.used[name] = entry
        return self.place(entry)

    def content(self, place: str) -> str:
        seen = [*os.walk(place, followlinks=False)]
        if any(os.path.islink(os.path.join(b, n)) for b, ds, fs in seen for n in (*ds, *fs)):
            return ""
        paths = [os.path.join(b, file) for b, _, files in seen for file in files]
        self.run.stamp(paths)
        self.run.watched.update((path, stamp_of(path)) for path in paths)
        return hashed({os.path.relpath(path, place).replace(os.sep, "/"): self.run.digests.get(path)
                       for path in paths})

    def read_lock(self) -> dict:
        path = os.path.join(self.run.package, LOCK)
        text = self.run.read(path) if os.path.isfile(path) else ""
        try:
            said = tomllib.loads(text)
        except tomllib.TOMLDecodeError as error:
            raise BuildError("E0145", f"{LOCK}:{error.lineno}: {error.msg}") from None
        for line, why in errors(text, said, self.run.language, self.run.inputs.language, lock=True):
            raise BuildError("E0145", f"{LOCK}:{line}: {why}")
        return said

    def write_lock(self) -> None:
        rows = ["# btrc-build writes this file. Keep it with the sources: a build takes what it says."]
        for name in sorted(self.used):
            rows += ["", "[[packages]]", *(f"{each} = {json.dumps(text)}" for each, text in self.used[name].items())]
        self.run.store.write(os.path.join(self.run.package, LOCK), ("\n".join(rows) + "\n").encode(), replace=True)


def inside(path: str, folder: str) -> bool:
    return f"{path}{os.sep}".startswith(f"{folder}{os.sep}")


def hashed(files: dict[str, str]) -> str:
    """The hash of a package: of the path of each file and the hash of its bytes."""
    return key("package", sorted(files.items()))


def asked(run, *words: str) -> list[bytes]:
    """What tools/packages answers, which runs git. What comes from the network is only data there and here."""
    try:
        return tools.ask(run.store.root, "packages",
                         *(each.encode() for each in (words[0], executable_on_path("git") or "", *words[1:])))
    except tools.Refused as error:
        raise BuildError("E0004", str(error)) from None


def change(run, command: str, words: list[str]) -> list[str]:
    """Runs `add` with the place of a package and maybe a version, or `update` with a name or none, and maybe a version.
    It finds all packages before it writes btrc.toml, so a version that isn't there changes nothing. Returns what the
    lock says of each package that is new in it."""
    path, known, old = os.path.join(run.package, MANIFEST), (run.language, run.inputs.language), command == "update"
    mine = not old and os.path.isdir(words[0])
    if not old and not mine and errors("", {"dependencies": {"new": {"git": words[0]}}}, *known):
        raise BuildError("E0004", f"'{words[0]}' isn't a folder or the address of a git repository")
    text, note, *names = (each.decode() for each in asked(run, command, run.package, run.read(path), *words))
    for line, why in errors(text, tomllib.loads(text), *known):
        raise BuildError("E0144", f"{MANIFEST}:{line}: {why}")
    run.loaded[path] = text.encode()
    graph = Graph(run, {name: name if old else words[0] for name in names})
    run.store.write(path, text.encode(), replace=True)
    made = [f"{each['name']} {each['version']}, commit {each['commit']}" for each in graph.used.values()
            if each not in graph.lock.get("packages", ())]
    return [note] * mine + made or [note]
