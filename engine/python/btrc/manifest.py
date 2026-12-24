"""What a package's `btrc.toml` says about the package, in `[package]` and `[dependencies]`."""

import os
import re
import tomllib
from pathlib import Path

from .build import stdlib_files
from .reader import LanguageError

MANIFEST, OLD = "btrc.toml", "package.btrd"
KINDS = {"name": str, "stdlib": list, "prelude": bool, "native": bool}
FORM = ("a package has `[package]` with a `name` in its btrc.toml. If it needs them, that also has `prelude = true`, "
        "`native = true` and `stdlib`, a list of packages that come with btrc. For a package in a folder there is "
        "`[dependencies]` with `Name = { path = \"../Folder\" }`")


def package(text: str, file: str, stdlib: dict[str, str]) -> dict:
    """The package's name, whether it is a prelude, whether it can declare what the target supplies, and each package
    that it uses, as its name, its folder and the line that names it. `stdlib` has the folders of btrc's own."""
    try:
        said = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise LanguageError(f"{file}: {error}") from None
    own, folders = said.get("package"), said.get("dependencies", {})
    if not (isinstance(own, dict) and "name" in own and all(type(own[key]) is KINDS.get(key) for key in own)
            and all(isinstance(each, str) for each in own.get("stdlib", ())) and isinstance(folders, dict)
            and all(isinstance(each, dict) and [*map(type, each.values())] == [str] and "path" in each
                    for each in folders.values())):
        raise LanguageError(f"{file}: {FORM}")

    def where(name: str) -> str:
        named = re.search(rf"^[^#\n]*(?<![\w.]){re.escape(name)}(?![\w.])", text, re.M)
        return f"{file}:{text.count('\n', 0, named.start()) + 1 if named else 1}"

    for name in own.get("stdlib", ()):
        if name not in stdlib:
            raise LanguageError(f"{where(name)}: no package '{name}' comes with btrc")
    uses = {**{name: stdlib[name] for name in own.get("stdlib", ())},
            **{name: each["path"] for name, each in folders.items()}}
    return {"prelude": False, "native": False, **own, "where": where(own["name"]),
            "uses": [[name, path, where(name)] for name, path in uses.items()]}


def stdlib_packages() -> dict[str, str]:
    """The folder of each package that comes with btrc, by the package's name."""
    found = {}
    for file in filter(os.path.isfile, stdlib_files()):
        try:
            found[tomllib.loads(Path(file).read_text())["package"]["name"]] = os.path.realpath(os.path.dirname(file))
        except (tomllib.TOMLDecodeError, KeyError):
            pass  # a package that uses it says that there's none of its name
    return found
