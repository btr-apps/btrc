"""Makes a store with what every test builds again otherwise: the results of Core, and of System, which many tests use.

    nix develop -c env PYTHONPATH=tests:engine/python python3 -B tests/shared_store.py <store> [package[:profile] ...]

A build whose BTRC_SHARED_STORE names it looks into it for what its own store doesn't have, and never writes it. So a
test that begins with an empty store makes only what is its own. A test of the store itself runs without one: see
`own_store` in shared_tools.py. For a few tests `Gallery` is enough, a small program with the third of Core that nearly
every program uses.
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path

from manifests import CORE

from btrc.build import build


def fill(store: Path, packages: list[str], jobs: int) -> None:
    """Builds packages of stdlib/ and tests/corpus/ in copies, because a build writes beside the files."""
    with tempfile.TemporaryDirectory(prefix="btrc-shared-") as folder:
        shutil.copytree(CORE.parents[1] / "tests" / "corpus", folder, dirs_exist_ok=True, ignore=shutil.ignore_patterns("build"))
        for each in packages:
            name, _, profile = each.partition(":")
            package = Path(folder, name)
            for part in ("Core", name):
                if not Path(folder, part).exists():
                    shutil.copytree(CORE.parent / part, Path(folder, part), ignore=shutil.ignore_patterns("build"))
            result = build(package, store, jobs=jobs, profile=profile)
            print(f"{each}: {len(result.ran())} jobs in {result.seconds:.1f} s", *result.diagnostics[:2], sep="\n  ",
                  flush=True)


if __name__ == "__main__":
    os.environ.pop("BTRC_SHARED_STORE", None)
    fill(Path(sys.argv[1]), sys.argv[2:] or ["Core", "Core:debug", "System"], os.cpu_count() or 1)
