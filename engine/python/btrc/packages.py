"""The packages that a package depends on: those in folders of this computer, those that come with btrc, and those from
repositories, which the package's `btrc.lock` names with the hash of their files.

What comes from the network is only data here. git brings objects into an empty repository of its own, without a
checkout, hooks or submodules. The files are read from these objects, checked, hashed in memory and compared with the
lock. Only then are they written, to a folder of the store with their hash as its name.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import tomllib

from .build import executable_on_path, folder_of, stamp_of
from .manifest import LOCK, MANIFEST, declared, errors, line_of
from .reader import LanguageError
from .run import BuildError
from .store import digest, key

PART = re.compile(r"(?!\.git$|(?:con|prn|aux|nul|com\d|lpt\d)(?:\.|$))[\w+@.()=~#%&'!, -]*[\w+@()=~#%&'!-]",
                  re.A | re.I)  # a name that every system can have for a file
FILES = (b"100644", b"100755")  # what git calls a file. The others are links and submodules.
VERSION = r"v?\d+(?:\.\d+)*"  # a tag that says how new it is
SETTINGS = ("GIT_SSH", "GIT_ASKPASS", "GIT_CONFIG", "GIT_SSL", "GIT_PROXY")


class Graph:
    """The folder of every package of a build. Whoever uses a package gets the same one."""

    def __init__(self, run, again: tuple = ()):  # `again` names those that the lock doesn't hold on to
        self.run, self.store = run, os.path.join(run.store.root, "packages")
        self.uses: dict[str, list[str]] = {}  # a package's folder -> the folders of the packages it uses
        self.chosen: dict[str, tuple] = {}  # a package's name -> what is wanted, by whom, and its folder
        self.lock, self.used = self.read_lock(), {}
        self.held = [each for each in self.lock.get("packages", ()) if each["name"] not in again]
        self.walk(run.package)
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
            self.chosen[name] = wanted, f"{user} wants {shown}", wanted
            if wanted is wants:
                self.chosen[name] = wanted, f"{user} wants {shown}", self.fetched(name, *wants)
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
            if self.content(self.place(entry)) != entry["sha256"]:
                raise BuildError("E0004", f"{self.place(entry)} doesn't have the files of {name} that {LOCK} says. "
                                          "Delete it, and the next build fetches them again")
        else:
            commit, files = fetch(name, url, version)
            made = {"name": name, "git": url, "version": version, "commit": commit,
                    "sha256": hashed({path: digest(data) for path, data in files.items()})}
            for part in entry:
                if entry[part] != made[part]:
                    raise BuildError("E0004", f"{name} isn't what it was: the {part} of {version} of {url} is "
                                              f"{made[part]}, and {LOCK} says {entry[part]}")
            entry = made
            keep(self.place(entry), files)
        self.used[name] = entry
        return self.place(entry)

    def content(self, place: str) -> str:
        paths = [os.path.join(base, file) for base, _, files in os.walk(place) for file in files]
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
        rows = ["# btrc-build writes the packages. Keep this file with the sources: a build takes what it says."]
        tables = [("[bindings]", self.lock["bindings"])] if "bindings" in self.lock else []
        for name, table in (*tables, *(("[[packages]]", self.used[name]) for name in sorted(self.used))):
            rows += ["", name, *(f"{each if each.isalnum() else json.dumps(each)} = {json.dumps(text)}"
                                 for each, text in table.items())]
        self.run.store.write(os.path.join(self.run.package, LOCK), ("\n".join(rows) + "\n").encode(), replace=True)


def inside(path: str, folder: str) -> bool:
    return f"{path}{os.sep}".startswith(f"{folder}{os.sep}")


def hashed(files: dict[str, str]) -> str:
    """The hash of a package: of the path of each file and the hash of its bytes."""
    return key("package", sorted(files.items()))


def git(name: str, folder: str, *words: str, given: bytes = b"") -> bytes:
    """What git says. It gets no setting of a repository around the package, but the user's own ways to log in. On macOS
    DEVELOPER_DIR says where `git` is, and the one for the C compiler can be a folder without it."""
    if (program := executable_on_path("git")) is None:
        raise BuildError("E0004", f"{name} comes from a repository, and there's no git on the PATH")
    environment = {name: value for name, value in os.environ.items()
                   if not name.startswith(("GIT_", "DEVELOPER_DIR")) or name.startswith(SETTINGS)}
    done = subprocess.run([program, "-C", folder, *words], input=given, capture_output=True, timeout=600, env={
        **environment, "GIT_ALLOW_PROTOCOL": "https:ssh:file", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"})
    if done.returncode:
        raise BuildError("E0004", f"{name} can't be fetched: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout


def fetch(name: str, url: str, version: str) -> tuple[str, dict[str, bytes]]:
    """The commit that a version stands for, and its files."""
    with tempfile.TemporaryDirectory(prefix="btrc-") as folder:
        git(name, folder, "init", "--quiet", "--bare", "--template=")
        wanted = version if re.fullmatch(r"[0-9a-f]{40}", version) else f"refs/tags/{version}"
        git(name, folder, "fetch", "--quiet", "--depth=1", "--no-tags", "--no-recurse-submodules", "--", url,
            f"{wanted}:refs/btrc")
        commit = git(name, folder, "rev-parse", "--verify", "refs/btrc^{commit}").decode().strip()
        found, seen = {}, {}
        for row in git(name, folder, "ls-tree", "-r", "-z", commit).split(b"\0")[:-1]:
            about, _, raw = row.partition(b"\t")
            (mode, _, blob), path, folders = about.split(), raw.decode(errors="replace"), ""
            wrong = "is a link or a submodule" if mode not in FILES else ""
            for part in path.split("/"):
                folders += f"/{part}"
                same = seen.setdefault(folders.lower(), (folders, folders == f"/{path}"))
                if not PART.fullmatch(part) or same != (folders, folders == f"/{path}"):
                    wrong = "has a name that isn't one, or isn't its own, on every system"
            if wrong:
                raise BuildError("E0004", f"{name} {version} can't be a package: {path!r} {wrong}")
            found[path] = blob
        left, files = git(name, folder, "cat-file", "--batch", given=b"\n".join([*found.values(), b""])), {}
    for path, blob in found.items():
        head, _, left = left.partition(b"\n")
        size = int(head.removeprefix(blob + b" blob "))
        files[path], left = left[:size], left[size + 1:]
    return commit, files


def keep(place: str, files: dict[str, bytes]) -> None:
    """Writes the files of a package. Its folder has its name only when it's complete."""
    os.makedirs(os.path.dirname(place), exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".", dir=os.path.dirname(place)) as folder:
        for path, data in files.items():
            file = os.path.join(folder, "made", *path.split("/"))
            os.makedirs(os.path.dirname(file), exist_ok=True)
            with open(file, "xb") as out:
                out.write(data)
        if not os.path.isdir(place):  # another build can have been faster
            os.rename(os.path.join(folder, "made"), place)


def newest(name: str, url: str) -> str:
    """The version of a repository with the highest numbers, among the tags like v1.2.3 and 1.2."""
    with tempfile.TemporaryDirectory(prefix="btrc-") as folder:
        said = git(name, folder, "ls-remote", "--tags", "--refs", "--", url).decode(errors="replace")
    if not (found := re.findall(rf"\trefs/tags/({VERSION})$", said, re.A | re.M)):
        raise BuildError("E0004", f"{url} has no tag like v1.2.3, so say which tag or commit to use")
    return max(found, key=lambda tag: [*map(int, re.findall(r"\d+", tag))])


def change(run, text: str, wants: dict[str, dict], again: tuple) -> list[str]:
    """Writes `text` as the package's btrc.toml, if it says what it said before and that these dependencies are wanted.
    It finds the packages first, so a version that isn't there changes nothing. `again` names those that can have
    another commit now. Returns what the lock says of each package that is new in it."""
    path = os.path.join(run.package, MANIFEST)
    before = tomllib.loads(run.read(path))
    if tomllib.loads(text) != {**before, "dependencies": {**before.get("dependencies", {}), **wants}}:
        raise BuildError("E0004", f"{MANIFEST} says this in a way that only you can change: {json.dumps(wants)}")
    for line, why in errors(text, tomllib.loads(text), run.language, run.inputs.language):
        raise BuildError("E0144", f"{MANIFEST}:{line}: {why}")
    run.loaded[path] = text.encode()
    graph = Graph(run, again)
    with open(path, "w") as file:
        file.write(text)
    return [f"{each['name']} {each['version']}, commit {each['commit']}" for each in graph.used.values()
            if each not in graph.lock.get("packages", ())]


def add(run, address: str, version: str = "") -> list[str]:
    """Adds a dependency: the package in a folder, or in a repository, there with the version or else the newest."""
    text, mine = run.read(os.path.join(run.package, MANIFEST)), os.path.isdir(address)
    if mine:
        wants = {"path": os.path.relpath(os.path.realpath(address), run.package).replace(os.sep, "/")}
        said = run.read(os.path.join(address, MANIFEST))
    else:
        if errors("", {"dependencies": {"new": {"git": address}}}, run.language, run.inputs.language):
            raise BuildError("E0004", f"'{address}' isn't a folder or the address of a git repository")
        wants = {"git": address, "version": version or newest(address, address)}
        said = fetch(address, address, wants["version"])[1].get(MANIFEST, b"").decode(errors="replace")
    if (new := declared(run, said, f"{address}/{MANIFEST}")) is None or mine and version:
        raise BuildError("E0004", "a folder has no versions" if new else f"{address} has a {MANIFEST} with mistakes")
    name, head = new["name"], re.search(r"^[ \t]*\[dependencies\][^\n]*\n?", text, re.M)
    row = (f"{json.dumps(name) if '.' in name else name} = {{ "
           f"{', '.join(f'{key} = {json.dumps(part)}' for key, part in wants.items())} }}\n")
    if name in tomllib.loads(text).get("dependencies", {}):
        raise BuildError("E0004", f"{MANIFEST} has '{name}' already, and `update` gives it another version")
    text = (f"{text[:head.end()].rstrip()}\n{row}{text[head.end():]}" if head
            else f"{text.rstrip()}\n\n[dependencies]\n{row}")
    made = change(run, text, {name: wants}, (name,))
    return [f"{name} in {wants['path']}", *made] if mine else made or [f"{name} {wants['version']}"]


def update(run, name: str = "", version: str = "") -> list[str]:
    """Gives a dependency from a repository another version: this one, or else the newest. Without a name it's the newest
    for each that has a version with numbers, and what wants another tag or a commit stays."""
    text, wants = run.read(os.path.join(run.package, MANIFEST)), {}
    said = {each: said for each, said in tomllib.loads(text).get("dependencies", {}).items() if "git" in said}
    if name and name not in said:
        raise BuildError("E0004", f"{MANIFEST} has no '{name}' from a repository")
    for each in [name] if name else [each for each in said if re.fullmatch(VERSION, said[each]["version"], re.A)]:
        wants[each] = {**said[each], "version": version or newest(each, said[each]["git"])}
        lines, at = text.split("\n"), line_of(text, ("dependencies", each, "version")) - 1
        old, new = re.escape(said[each]["version"]), f"version = {json.dumps(wants[each]['version'])}"
        lines[at] = re.sub(rf"\bversion\s*=\s*([\"']){old}\1", lambda _, new=new: new, lines[at], count=1)
        text = "\n".join(lines)
    return change(run, text, wants, (*wants,)) or ["nothing new"]
