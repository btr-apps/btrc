"""Each package of the library, checked for each system whose headers this computer has: all of its modules, also those that no program uses.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_library_systems

tests/shared_store.py checks most of these before the other tests run, so a test finds nearly all of its answers there. Only a Mac has the
headers of Apple's frameworks, and what uses classes of Android needs the SDK's jar.
"""

import os
import re
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

import native_sdks
import real_headers
import shared_store
from manifests import CORE

APPLE = ("macos", "ios", "ipados")
# Linux has the headers of its own C library, and `musl` is a Linux with the ones that programs for every Linux are built against.
SYSTEMS = (*(APPLE if sys.platform == "darwin" else ("musl",)), "linux", "windows", "android", "web")


def packages() -> dict[str, dict]:
    """The manifest of each package of the library, by its folder below stdlib/. A `request` belongs to the engine."""
    return {str(file.parent.relative_to(CORE.parent)): tomllib.loads(file.read_text()) for file in sorted(CORE.parent.rglob("btrc.toml"))
            if not {"build", "request"} & {*file.relative_to(CORE.parent).parts}}


def systems(folder: str, package: dict) -> list[str]:
    """Those for which a package has something: all of them, but for one that only binds what some systems have. Two C libraries of Linux
    differ only for a package that reads their headers."""
    parts = package.get("native", {}).get("bindings", []) + package.get("platform", {}).get("modules", [])
    listed = {file for each in parts for file in each.get("modules", [each.get("file")])}
    own = [file for file in (CORE.parent / folder).glob("*.btrc") if file.name not in listed]
    binds = any("linux" in part.get("os", SYSTEMS) for part in package.get("native", {}).get("bindings", []))
    return [each for each in SYSTEMS if (binds if each == "musl" else own or any(each in part.get("os", SYSTEMS) for part in parts))]


def needs_classes(folder: str, all_: dict[str, dict]) -> bool:
    """Whether a package or one that it uses binds classes of Android."""
    names, seen, left = {package["package"]["name"]: each for each, package in all_.items()}, set(), [folder]
    while left:
        each = left.pop()
        seen.add(each)
        if any(kind in part for part in all_[each].get("native", {}).get("bindings", []) for kind in ("jar", "sdk-jar")):
            return True
        left += [names[used] for used in all_[each]["package"].get("stdlib", []) if names.get(used, each) not in seen]
    return False


class LibraryOnEverySystem(unittest.TestCase):
    maxDiff = None

    def right(self, folder: str, target: str, classes: bool) -> None:
        with tempfile.TemporaryDirectory(prefix="btrc-library-") as raw:
            if target == "android" and classes:
                (Path(raw) / "sdk").mkdir()
                headers = mock.patch.dict(os.environ, {"SDKROOT": str(native_sdks.android_app(self, Path(raw) / "sdk").root)})
            else:
                headers = real_headers.system("linux", self) if target == "musl" else real_headers.for_target(target, self)
            with headers:
                _, errors = shared_store.checked(Path(raw) / "store", folder, "linux" if target == "musl" else target, 2)
            self.assertEqual(errors, [])


def add(folder: str, target: str, classes: bool) -> None:
    def test(self) -> None:
        self.right(folder, target, classes)
    name = f"test_{re.sub(r'(?<=[a-z0-9])(?=[A-Z])|/', '_', folder).lower()}_on_{target}"
    test.__name__ = name
    setattr(LibraryOnEverySystem, name, test)


ALL = packages()
for each, manifest in ALL.items():
    for system in systems(each, manifest):
        add(each, system, needs_classes(each, ALL))


if __name__ == "__main__":
    unittest.main()
