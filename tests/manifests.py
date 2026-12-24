"""The `btrc.toml` of the packages that tests write."""

import json
import re
from pathlib import Path


def here() -> str:
    """The target that a build without `--target` is for, which is the one for this computer."""
    from btrc.build import LANGUAGE
    from btrc.meta import select_btrd_files
    return select_btrd_files(Path(LANGUAGE))[0]


def manifest(name: str, *stdlib: str, folders: dict | None = None, **facts: bool) -> str:
    """What says that a package is `name`. It uses these packages that come with btrc, and those in `folders`, a folder
    for each name. `facts` are `prelude=True` and `native=True`."""
    lines = ["[package]", f"name = {json.dumps(name)}", *(f"{fact} = true" for fact in facts if facts[fact]),
             f"stdlib = {json.dumps(stdlib)}", "", "[dependencies]",
             *(f"{json.dumps(other)} = {{ path = {json.dumps(str(path))} }}" for other, path in (folders or {}).items())]
    return "\n".join(lines) + "\n"


def declare(package: Path, text: str) -> None:
    """Writes what `manifest` returns into the package's `btrc.toml`, and keeps the other tables that are there."""
    file = package / "btrc.toml"
    said = file.read_text() if file.exists() else ""
    file.write_text(re.sub(r"^\[(package|dependencies)\]\n.*?(?=^\[|\Z)", "", said, flags=re.M | re.S) + "\n" + text)


def tables(package: Path, text: str) -> None:
    """Writes `text` into the package's `btrc.toml`. If it has only other tables, what the file says about the package
    itself stays, after them, so the lines of `text` have the numbers that they have there."""
    file = package / "btrc.toml"
    said = file.read_text().partition("[package]\n") if file.exists() and "[package]\n" not in text else ("", "", "")
    file.write_text("".join([text, "" if text.endswith("\n") or not text else "\n", *said[1:]]))
