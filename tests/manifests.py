"""The `btrc.toml` of the packages that tests write."""

import json
import re
from pathlib import Path

import shared_tools  # noqa: F401

CORE = Path(__file__).resolve().parents[1] / "stdlib" / "Core"


def here() -> str:
    """The target that a build without `--target` is for, which is the one for this computer."""
    from btrc.build import LANGUAGE
    from btrc.meta import select_btrd_files
    return select_btrd_files(Path(LANGUAGE))[0]


def core_imports(program: str) -> str:
    """The imports for what a short program uses from Core's folders Concurrency and Memory without one. They have no
    line of their own, so the errors that a test expects keep their lines."""
    found = {file: re.findall(r"^(?:@\w+(?:\(.*?\))? )*public (?:class|struct|enum) (\w+)", file.read_text(), re.M)
             for folder in ("Concurrency", "Memory") for file in sorted((CORE / folder).glob("*.btrc"))}
    return "".join(f"import Library.Core.{file.parent.name}.{file.stem}; " for file, names in found.items()
                   if not re.search(rf"^\s*import [^;]*\b{file.stem}\b", program, re.M)
                   and any(re.search(rf"(?<![.\w]){name}\b", program)
                           and not re.search(rf"\b(?:class|struct|enum) {name}\b", program) for name in names))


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


def nothing_newer(jar: Path) -> None:
    """Writes the file that an Android SDK has beside its jar, which says since which version there is each class. For the jar of
    a test it names none."""
    versions = jar.parent / "data" / "api-versions.xml"
    versions.parent.mkdir()
    versions.write_text('<api version="3">\n</api>\n')
