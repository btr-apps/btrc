"""Makes a store with what every test builds again otherwise: the results of the standard library, for the systems that
most tests build for.

    nix develop -c env PYTHONPATH=tests:engine/python python3 -B tests/shared_store.py <store> [package[:profile[:target]] ...]

A build whose BTRC_SHARED_STORE names it looks into it for what its own store doesn't have, and never writes it. So a
test that begins with an empty store makes only what is its own. A test of the store itself runs without one: see
`own_store` in shared_tools.py. For a few tests `Gallery` is enough, a small program with the third of Core that nearly
every program uses.
"""

import os
import shutil
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from manifests import CORE

from btrc.build import build

# A package has the instances of Core's generic types for its own types, too, which are most of what tests check.
ALL = ["Core", "Core:debug", "GPU", "UI", "Net", "Game", "Scripting", "Audio", "Crypto", "System", "Testing", "Hardware",
       "Commands", "Geometry", "Core::windows", "Core::web", "Core::android", "GPU::windows"]
BESIDE = 5  # how many packages are built at once


def made(store: Path, each: str, jobs: int) -> str:
    """Builds a package of stdlib/ or tests/corpus/ in a copy, because a build writes beside the files."""
    name, profile, target = (*each.split(":"), "", "")[:3]
    with tempfile.TemporaryDirectory(prefix="btrc-shared-") as folder:
        for one in (CORE.parents[1] / "tests" / "corpus", CORE.parent):  # a package finds those that it uses beside it
            shutil.copytree(one, folder, dirs_exist_ok=True, ignore=shutil.ignore_patterns("build"))
        result = build(Path(folder, name), store, jobs=jobs, profile=profile, target=target)
    return "\n  ".join((f"{each}: {len(result.ran())} jobs in {result.seconds:.1f} s", *result.diagnostics[:2]))


def fill(store: Path, packages: list[str], jobs: int) -> None:
    """Builds the first package alone, since the others use what it makes, and then several at once."""
    print(made(store, packages[0], jobs), flush=True)
    with ProcessPoolExecutor(BESIDE) as pool:
        for said in [pool.submit(made, store, each, max(2, jobs // 3)) for each in packages[1:]]:
            print(said.result(), flush=True)


if __name__ == "__main__":
    os.environ.pop("BTRC_SHARED_STORE", None)
    fill(Path(sys.argv[1]), sys.argv[2:] or ALL, os.cpu_count() or 1)
