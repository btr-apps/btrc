"""Makes a store with what every test builds again otherwise: the results of the packages that come with btrc.

    nix develop -c env PYTHONPATH=tests:engine/python python3 -B tests/shared_store.py <store> [package ...]

A build whose BTRC_SHARED_STORE names it looks into it for what its own store doesn't have, and never writes it. So a
test that begins with an empty store makes only what is its own. Without packages it's Core. A test of the store itself
runs without one: see `own_store` in test_build.py.
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path

from manifests import CORE, manifest

from btrc.build import build


def fill(store: Path, packages: list[str], jobs: int) -> None:
    """Builds each package in a copy, because a build writes beside the files."""
    with tempfile.TemporaryDirectory(prefix="btrc-shared-") as folder:
        for name in packages:
            package = Path(folder, name)
            shutil.copytree(CORE.parent / name, package, ignore=shutil.ignore_patterns("build"))
            result = build(package, store, jobs=jobs)
            print(name, len(result.ran()), "jobs", f"{result.seconds:.1f} s", *result.diagnostics[:3], sep=", ")


if __name__ == "__main__":
    os.environ.pop("BTRC_SHARED_STORE", None)
    fill(Path(sys.argv[1]), sys.argv[2:] or ["Core"], os.cpu_count() or 1)
