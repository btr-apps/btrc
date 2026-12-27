"""Makes a store with what every test builds again otherwise: the results of the standard library, for the systems that
most tests build for.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B tests/shared_store.py <store> [package[:profile[:target[:check]]] ...]

A build whose BTRC_SHARED_STORE names it looks into it for what its own store doesn't have, and never writes it. So a
test that begins with an empty store makes only what is its own. A test of the store itself runs without one: see
`own_store` in shared_tools.py. For a few tests `Gallery` is enough, a small program with the third of Core that nearly
every program uses.
"""

import multiprocessing
import os
import shutil
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from pathlib import Path

import native_sdks
import real_headers
from manifests import CORE

from btrc.build import build

# A package has the instances of Core's generic types for its own types, too, which are most of what tests check.
ALL = ["Core", "Core:debug", "GPU", "UI", "Net", "Game", "Scripting", "Audio", "Crypto", "System", "Testing", "Hardware",
       "Commands", "Geometry", "Core::windows", "Core::web", "Core::android", "GPU::windows",
       # Many tests check a program or a package for another system, and most of that is the same parts of the library.
       *(f"{name}::{target}:check" for target in ("windows", "web", "android", *(("linux",) if sys.platform == "darwin" else ()))
         for name in ("Game", "UI", "GPU", "Net", "Crypto", "System", "Audio") if (name, target) != ("UI", "android")),  # it needs Android's classes
       *(f"Core::{target}:check" for target in (("linux",) if sys.platform == "darwin" else ("macos", "ios")))]
BESIDE = 5  # how many packages are built at once
KEEP = 3  # days, since a store that stays from one run of the suite to the next gets all of Core anew after each change of the engine


def checked(store: Path, package: str, target: str, jobs: int) -> tuple[str, list[str]]:
    """Checks a package of stdlib/ for a system, whose headers SDKROOT names. Returns what it did, and its errors."""
    pkg_root = os.path.realpath(CORE.parent / package)
    pkg_name = tomllib.loads((Path(pkg_root) / "btrc.toml").read_text())["package"]["name"]
    from btrc.build import LANGUAGE, Inputs
    from btrc.program import Program
    from btrc.queries import Start

    class Package(Program):
        def reachable(self):
            [table] = yield [("table",)]
            found, wanted = [], [path for path, root in table["owner"].items() if root == pkg_root]
            while wanted:
                found += wanted
                yield Start(("diagnostics", path) for path in self.shown(table, wanted))
                answers = yield [*(("scope", path) for path in wanted), *(("forms", path) for path in wanted)]
                needed = [table["language"].get(name) for names in answers[len(wanted):] for name in names]
                wanted = [other for other in dict.fromkeys(
                    [*(other for scope in answers[:len(wanted)] for other in scope["visible"]), *needed])
                    if other and other not in found]
            return found

    with tempfile.TemporaryDirectory(prefix="btrc-shared-") as folder:  # a build writes beside the files
        root = os.path.realpath(folder)
        Path(root, "btrc.toml").write_text(f'[package]\nname = "Check"\nstdlib = ["{pkg_name}"]\n')
        inputs = Inputs(root, str(LANGUAGE), target, "", True)
        result = Package(root, os.path.realpath(store), jobs, inputs, KEEP * 86400, None).run(time.perf_counter())
    return f"{len(result.ran())} jobs in {result.seconds:.1f} s", result.diagnostics


def made(store: Path, each: str, jobs: int) -> tuple[str, list[str]]:
    """Builds a package or checks it. Returns what it did, and its errors."""
    name, profile, target, only = (*each.split(":"), "", "", "")[:4]
    before = dict(os.environ)
    try:
        if only:
            with real_headers.for_target(target, unittest.TestCase()):
                said, errors = checked(store, name, target, jobs)
            return f"{each}: {said}", errors
        with tempfile.TemporaryDirectory(prefix="btrc-shared-") as folder:
            for one in (CORE.parents[1] / "tests" / "corpus", CORE.parent):  # a package finds those that it uses beside it
                shutil.copytree(one, folder, dirs_exist_ok=True, ignore=shutil.ignore_patterns("build"))
            if target == "windows":  # GPU's bindings read its headers
                sdk = native_sdks.windows(unittest.TestCase())
                os.environ.update(SDKROOT=str(sdk.root), BTRC_CC=native_sdks._script(Path(folder, "cc"), sdk.compiler))
            result = build(Path(folder, name), store, jobs=jobs, keep_days=KEEP, profile=profile, target=target)
    except unittest.SkipTest as missing:
        return f"{each}: {missing}", [str(missing)]
    finally:
        os.environ.clear()
        os.environ.update(before)
    return f"{each}: {len(result.ran())} jobs in {result.seconds:.1f} s", result.diagnostics


def leave_with_parent() -> None:
    """Ends this worker when the process that started it ends, also when that was killed. Nothing else tells it: each
    worker holds both ends of the pipe on which it waits for work."""
    parent = multiprocessing.parent_process()
    threading.Thread(target=lambda: (parent.join(), os._exit(1)), daemon=True).start()


def before(each: str, packages: list[str]) -> set[str]:
    """Those of `packages` that make what this one needs too: it uses them, for the same system, and then the whole package comes before
    the check of the same. Side by side, both would make it."""
    name, profile, target, only = (*each.split(":"), "", "", "")[:4]
    file = CORE.parent / name / "btrc.toml"
    uses = {used.rpartition(".")[2] for used in tomllib.loads(file.read_text())["package"].get("stdlib", ())} if file.exists() else {"Core"}
    whole = ":".join((name, profile, target)).rstrip(":")
    return {*packages} & {f"{used}:{profile}:{target}{part}".rstrip(":") for used in uses for part in ("", ":check")} | {*packages[:1]} | (
        {*packages} & {whole} if only else set()) - {each}


def fill(store: Path, packages: list[str], jobs: int) -> None:
    """Builds the first package alone, since the others use what it makes, and then several at once, each after those that it uses. The
    last line says what the store hasn't got."""
    started, wrong, left, running, done = time.perf_counter(), [], dict.fromkeys(packages), {}, set()
    with ProcessPoolExecutor(BESIDE, initializer=leave_with_parent) as pool:
        while left or running:
            for each in [each for each in left if before(each, packages) - {each} <= done and len(running) < BESIDE]:
                del left[each]
                running[pool.submit(made, store, each, jobs if each == packages[0] else max(2, jobs // 3))] = each
            for future in wait(running, return_when=FIRST_COMPLETED).done:
                each, (said, errors) = running.pop(future), future.result()
                done.add(each)
                print(said, *errors[:2], sep="\n  ", flush=True)
                wrong += [each] * bool(errors)
    print(f"{len(packages)} packages in {time.perf_counter() - started:.0f} s" + (
        f", NOT COMPLETE: {', '.join(wrong)}" if wrong else ""))


if __name__ == "__main__":
    os.environ.pop("BTRC_SHARED_STORE", None)
    fill(Path(sys.argv[1]), sys.argv[2:] or ALL, os.cpu_count() or 1)
