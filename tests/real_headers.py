"""The real headers and C compilers of systems that this machine isn't: MinGW-w64, musl, WASI and Darwin's C library from
zig, Android's from the NDK.

    with real_headers.system("windows", self) as windows:
        result = build.build(package, store, target="windows")
        windows.compile(result.outputs, folder)

A test for a system whose headers aren't on this machine is skipped, and the last lines of the output name it, after
unittest's own `OK`, so that a run without them never reads as if that system had been tested.
"""

from __future__ import annotations

import atexit
import contextlib
import functools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

NOT_TESTED: dict[str, None] = {}
STORE = Path("/nix/store")
# The folders of zig's headers that together are one system's.
LINUX_PARTS = {"x86_64": ("x86_64-linux-musl", "generic-musl", "x86-linux-any", "any-linux-any"),
               "aarch64": ("aarch64-linux-musl", "generic-musl", "aarch64-linux-any", "any-linux-any")}
APPLE = ("macos", "ios", "ipados")
WINDOWS_LIBRARIES = ("-lbcrypt", "-lpsapi", "-ladvapi32", "-municode")


def not_tested(what: str) -> None:
    """Names something that this run couldn't test on the last lines of its output."""
    if not NOT_TESTED:
        atexit.register(lambda: print("\nNOT TESTED here:", *NOT_TESTED, sep="\n  ", file=sys.stderr))
    NOT_TESTED[what] = None


@functools.cache
def zig() -> tuple[Path, Path] | None:
    """The `zig` program and the folder of its headers."""
    found = [shutil.which("zig"), *sorted(map(str, STORE.glob("*-zig-0.*/bin/zig")), reverse=True)]
    for program in filter(None, found):
        with contextlib.suppress(OSError, subprocess.SubprocessError, ValueError):
            told = subprocess.run([program, "env"], capture_output=True, text=True, timeout=30, check=True).stdout
            library = told.partition('.lib_dir = "')[2].partition('"')[0] or json.loads(told)["lib_dir"]
            headers = Path(library) / "libc" / "include"
            if (headers / "any-windows-any" / "windows.h").is_file():
                return Path(program), headers
    return None


@functools.cache
def ndk() -> Path | None:
    """The folder of the NDK's compiler and headers for this machine."""
    homes = [os.environ.get("ANDROID_NDK_ROOT"), os.environ.get("ANDROID_NDK_HOME")]
    homes += sorted(map(str, STORE.glob("*-android-sdk-ndk-*/libexec/android-sdk/ndk/*")), reverse=True)
    for home in filter(None, homes):
        for tools in Path(home).glob("toolchains/llvm/prebuilt/*"):
            if (tools / "sysroot/usr/include/jni.h").is_file() and (tools / "bin/clang").is_file():
                return tools
    return None


@functools.cache
def wine() -> str | None:
    """A program that runs Windows' programs for x86_64."""
    found = [shutil.which("wine"), *sorted(map(str, STORE.glob("*-wine-wow64-*/bin/wine")), reverse=True)]
    return next((program for program in found if program and sys.platform == "linux"), None)


class System:
    """One system: the folder that `SDKROOT` names while its bindings are read, and a compiler for each processor."""

    def __init__(self, test: unittest.TestCase, root: Path, compilers: dict[str, list[str]], libraries=()):
        self.test, self.root, self.compilers, self.libraries = test, root, compilers, libraries

    def _run(self, processor: str, *words) -> None:
        cache = os.environ.get("ZIG_GLOBAL_CACHE_DIR") or os.path.expanduser("~/.cache/btrc/zig-global")
        environment = {name: value for name, value in os.environ.items()
                       if name != "SDKROOT" and not name.startswith("NIX_")} | {"ZIG_GLOBAL_CACHE_DIR": cache}
        # `-w` hides warnings, such as the ones about unused functions. What `-pedantic-errors` finds stays an error.
        done = subprocess.run([*self.compilers[processor], "-std=c11", "-pedantic-errors", "-w", *map(str, words)],
                              capture_output=True, text=True, env=environment)
        self.test.assertEqual(done.returncode, 0, f"{processor}:\n{done.stderr[:6000]}")

    def compile(self, sources: list[str], folder: Path) -> None:
        """Compiles each file as strict C11 for each processor."""
        self.test.assertTrue(sources)
        for processor in self.compilers:
            objects = Path(tempfile.mkdtemp(prefix=f"{processor}-", dir=folder))
            for number, source in enumerate(sources):
                self._run(processor, "-c", source, "-o", objects / f"{number}.o")

    def link(self, sources: list[str], folder: Path, name: str) -> dict[str, Path]:
        """Compiles the files and makes a program of them for each processor."""
        self.test.assertTrue(sources)
        programs = {}
        for processor in self.compilers:
            programs[processor] = folder / f"{processor}-{name}"
            self._run(processor, *sources, "-o", programs[processor], *self.libraries)
        return programs


def _together(parts: tuple[str, ...], headers: Path, root: Path) -> None:
    """Makes one `include` folder with links to the headers of several. The first that has a header gives it."""
    for part in parts:
        for file in (headers / part).rglob("*"):
            link = root / "include" / file.relative_to(headers / part)
            if file.is_file() and not link.exists():
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(file)


def _find(target: str, test: unittest.TestCase, root: Path) -> System | None:
    if target == "android":
        # Android 9, API level 28, is the first with `aligned_alloc` and `posix_spawn`.
        tools = ndk()
        return tools and System(test, tools / "sysroot", {
            processor: [str(tools / "bin/clang"), f"--target={processor}-linux-android28", "-D_GNU_SOURCE"]
            for processor in ("aarch64", "x86_64")}, ("-llog", "-ldl"))
    found = zig()
    if found is None:
        return None
    program, headers = found
    if target == "windows":
        return System(test, headers / "any-windows-any", {
            processor: [str(program), "cc", "-target", f"{processor}-windows-gnu"] for processor in ("x86_64", "aarch64")},
            WINDOWS_LIBRARIES)
    if target == "linux":
        _together(LINUX_PARTS["x86_64"], headers, root)
        return System(test, root, {
            processor: [str(program), "cc", "-target", f"{processor}-linux-musl", "-D_GNU_SOURCE", "-pthread"]
            for processor in ("x86_64", "aarch64")})
    if target == "web":
        return System(test, root, {"wasm32": [str(program), "cc", "-target", "wasm32-wasi-musl"]})
    if target in APPLE:  # only to read: these are the C library's headers, without frameworks
        (root / "usr").mkdir()
        (root / "usr/include").symlink_to(headers / "any-darwin-any")
        return System(test, root, {})
    raise ValueError(f"no headers are known for {target}")


@contextlib.contextmanager
def system(target: str, test: unittest.TestCase):
    """The headers and compilers of `target`, which `SDKROOT` names meanwhile. Skips the test where they aren't."""
    with tempfile.TemporaryDirectory(prefix="btrc-headers-") as folder:
        found = _find(target, test, Path(folder))
        if found is None:
            what = "the Android NDK" if target == "android" else "zig, which has the headers"
            not_tested(f"{test.id()} for {target}: it needs {what}")
            raise unittest.SkipTest(f"{target}: {what} isn't here")
        old = os.environ.get("SDKROOT")
        os.environ["SDKROOT"] = str(found.root)
        try:
            yield found
        finally:
            if old is None:
                del os.environ["SDKROOT"]
            else:
                os.environ["SDKROOT"] = old


def for_target(target: str, test: unittest.TestCase):
    """What a loop over several targets needs for `target`: the headers of Windows, and of Apple's systems where this isn't a Mac."""
    needed = target == "windows" or target in APPLE and sys.platform != "darwin"
    return system(target, test) if needed else contextlib.nullcontext()
