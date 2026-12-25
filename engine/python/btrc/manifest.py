"""What a package's `btrc.toml` says, compared with what `spec/manifest.toml` says a manifest can have. An error names
the line of what is wrong."""

import os
import re
import tomllib
from functools import lru_cache
from pathlib import Path

from . import conventions
from .build import stdlib_files
from .reader import LanguageError

MANIFEST, LOCK, OLD = "btrc.toml", "btrc.lock", "package.btrd"
FORM = ("a package has `[package]` with a `name` in its btrc.toml. If it needs them, that also has `prelude = true`, "
        "`native = true` and `stdlib`, a list of packages that come with btrc. Other packages are in `[dependencies]`, "
        "as `Name = { path = \"../Folder\" }` or `Name = { git = \"https://...\", version = \"a tag\" }`")
KIND = re.compile(r"\{([a-zA-Z-]+)\}")
SHOWN = {bool: "true or false", int: "a whole number", str: "a text", list: "a list", dict: "a table"}


def line_of(text: str, at: tuple) -> int:
    """The first line that says something about the deepest part of `at`, a path of keys and places in lists."""
    inside, last, best = (), {}, (0, 0)
    for number, line in enumerate(text.splitlines(), 1):
        if not (found := re.match(r"\s*(\[*)((?:[\s.]*(?:[\w-]+|\"[^\"]*\"))+)\s*[]=]", line)):
            continue
        path = () if found[1] else inside
        parts = re.findall(r"[\w-]+|(?<=\")[^\"]+(?=\")", found[2])
        for part in parts:
            path += (part,)
            if part is parts[-1] and found[1] == "[[":
                last[path] = last.get(path, -1) + 1
            path += (last[path],) if path in last and found[1] else ()
        inside = path if found[1] else inside
        same = next((n for n, (a, b) in enumerate(zip(path, at)) if a != b), min(len(path), len(at)))
        best = max(best, (same, -number))
    return -best[1]


def wrong(value, takes, kinds: dict, at: tuple = ()):
    """Each part of a manifest that isn't what its description says: where it is, and why."""
    named = ".".join(f"{each}" for each in at if isinstance(each, str))
    if takes == "{literal}" and type(value) in (int, float):
        return
    if type(value) is not type(takes) or type(value) is int and value < 0:
        yield at, f"'{named}' has to be {SHOWN[type(takes)]}"
    elif isinstance(value, list):
        for n, each in enumerate(value if takes else ()):
            yield from wrong(each, takes[0], kinds, (*at, n))
    elif isinstance(value, dict):
        if "os" in takes:
            more = {key: each for key, each in takes.items() if key[-1] != "!" and key != "os"}
            systems = value["os"] if type(value.get("os")) is list else kinds["targets"][0].split("|")
            takes = {**takes, "on": {f"{each}": more for each in systems}}
        for key, each in value.items():
            if fits := {key, f"{key}!", "*"} & takes.keys():
                yield from wrong(each, takes[min(fits, key="*".__eq__)], kinds, (*at, key))
            else:
                part = "tables" if isinstance(each, (list, dict)) and not at[1:] else "keys"
                yield (*at, key), (f"'{'.'.join(filter(None, (named, key)))}' isn't one of its {part}, which are "
                                   + shown("|".join(each.rstrip("!") for each in takes), kinds))
        for key in takes:
            if key[-1] == "!" and key[:-1] not in value:
                yield at, f"'{named}' has no '{key[:-1]}'"
    elif isinstance(value, str) and not pattern(takes, kinds).fullmatch(value):
        yield at, f"'{value}' in '{named}' isn't " + (
            kinds.get(takes[1:-1], ("", ""))[1] or f"one of {shown(takes, kinds)}")


def pattern(takes: str, kinds: dict) -> re.Pattern:
    return re.compile(KIND.sub(lambda found: f"(?:{kinds[found[1]][0]})", takes))


def shown(takes: str, kinds: dict) -> str:
    """The values that a pattern allows, as an error lists them."""
    return KIND.sub(lambda found: found[0] if kinds[found[1]][1] else kinds[found[1]][0], takes).strip("|").replace(
        "|", ", ")


@lru_cache(maxsize=4)
def described(text: str) -> dict:
    return tomllib.loads(text)


def errors(text: str, data: dict, language, folder: str | Path, lock: bool = False,
           fetched: bool = False) -> list[tuple[int, str]]:
    """The line and the reason of each part of a btrc.toml, or of a btrc.lock, that isn't as `folder` describes it.
    `fetched` is a package that came from a repository."""
    takes = {**described(Path(folder, "manifest.toml").read_text())}
    kinds, locked, instead = {**takes.pop("kinds")}, takes.pop("lock"), takes.pop("fetched")
    kinds |= instead if fetched else {}
    host = conventions.load_surface(language).templates["host"][1]
    kinds |= {name: (part.replace(",", "|"), "") for name, part in host.items()}
    return [(line_of(text, at), why) for at, why in wrong(data, locked if lock else takes, kinds)]


def manifest(run, root: str):
    """A package's `btrc.toml` as data, or what is wrong with it."""
    [there] = yield [("file", path := os.path.join(root, MANIFEST))]
    text = run.read(path) if there else ""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        return {"data": {}, "diagnostics": [[run.display(path), error.lineno, error.colno, "E0144", error.msg]]}
    found = [[run.display(path), line, 1, "E0144", why]
             for line, why in errors(text, data, run.language, run.inputs.language, fetched=run.fetched(root))]
    return {"data": {} if found else data, "diagnostics": found}


def declared(run, text: str, file: str) -> dict | None:
    """What a package says it is, as `package` returns it. None if that has mistakes, which `manifest` reports."""
    try:
        said = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return None
    own = {name: said[name] for name in ("package", "dependencies") if name in said}
    return None if errors(text, own, run.language, run.inputs.language) else package(text, file, run.stdlib)


def package(text: str, file: str, stdlib: dict[str, str]) -> dict:
    """The package's name, whether it is a prelude, whether it can declare what the target supplies, and each package
    that it uses, as its name, its folder or its repository and version, and the line that names it. `stdlib` has the
    folders of btrc's own."""
    said, uses = tomllib.loads(text), []
    if "name" not in said.get("package", ()):
        raise LanguageError(f"{file}: {FORM}")
    for n, name in enumerate(said["package"].get("stdlib", ())):
        where = f"{file}:{line_of(text, ('package', 'stdlib', n))}"
        if name not in stdlib:
            raise LanguageError(f"{where}: no package '{name}' comes with btrc")
        uses.append([name, stdlib[name], where])
    for name, wants in said.get("dependencies", {}).items():
        where = f"{file}:{line_of(text, ('dependencies', name))}"
        if wants.keys() not in ({"path"}, {"git", "version"}):
            raise LanguageError(f"{where}: '{name}' needs a `path`, or a `git` and a `version`")
        uses.append([name, wants.get("path") or [wants["git"], wants["version"]], where])
    return {"prelude": False, "native": False, **said["package"], "uses": uses,
            "where": f"{file}:{line_of(text, ('package', 'name'))}"}


def stdlib_packages() -> dict[str, str]:
    """The folder of each package that comes with btrc, by the package's name."""
    found = {}
    for file in filter(os.path.isfile, stdlib_files()):
        text = Path(file).read_text()
        for part in ("[package]" + text.partition("[package]")[2].partition("\n[")[0], text):  # one table is enough
            try:
                found[tomllib.loads(part)["package"]["name"]] = os.path.realpath(os.path.dirname(file))
                break
            except (tomllib.TOMLDecodeError, KeyError, TypeError):
                pass  # a package that uses it says that there's none of its name
    return found
