"""The real headers and C compilers of systems that this machine isn't: MinGW-w64, musl, WASI and Darwin's C library from
zig, Android's from the NDK.

    for cpu in real_headers.PROCESSORS:
        with real_headers.system("windows", self, cpu) as windows:
            result = build.build(package, store, target="windows", processor=cpu)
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
WASI_PARTS = ("wasm-wasi-musl", "generic-musl")
PROCESSORS = ("x86_64", "aarch64")
APPLE = ("macos", "ios", "ipados")
# Whether programs for Windows run on Windows itself: here, or in the guest that a `wine` first on PATH stands for.
REAL_WINDOWS = sys.platform == "win32" or bool(os.environ.get("BTRC_WINDOWS_LIVE"))
WINDOWS_LIBRARIES = ("-lbcrypt", "-lpsapi", "-ladvapi32", "-municode")


def not_tested(what: str) -> None:
    """Names something that this run couldn't test on the last lines of its output."""
    if not NOT_TESTED:
        atexit.register(lambda: print("\nNOT TESTED here:", *NOT_TESTED, sep="\n  ", file=sys.stderr))
    NOT_TESTED[what] = None


def missing(test: str, tool: str) -> Exception:
    """What a test raises that lacks a tool: a failure on a machine that is meant to have them all, which BTRC_EXPECT_GPUS says, and
    otherwise a skip that the last lines of the output name."""
    if os.environ.get("BTRC_EXPECT_GPUS"):
        return AssertionError(f"{test} needs {tool}, which this machine should have")
    not_tested(f"{test}: there is no {tool} here")
    return unittest.SkipTest(f"needs {tool}")


def c_compiler(name: str) -> str | None:
    """`gcc`, or LLVM's `clang`, which the dev shell for Linux has in BTRC_CLANG because its `cc` is gcc."""
    return (os.environ.get("BTRC_CLANG") if name == "clang" else None) or shutil.which(name)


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


def wine_home(folder: Path) -> dict[str, str]:
    """The environment for a Wine that has its home in `folder`."""
    home = folder / "wine"
    home.mkdir()
    return {"PATH": os.environ.get("PATH", ""), "LANG": "C.UTF-8", "HOME": str(home), "XDG_RUNTIME_DIR": str(home),
            "WINEPREFIX": str(home / "prefix"), "WINEDEBUG": "-all",
            "WINEDLLOVERRIDES": "winemenubuilder.exe=d;mscoree=d;mshtml=d"}


def end_wine(runner: str, environment: dict[str, str]) -> None:
    """Ends all processes of the Wine with that environment."""
    subprocess.run([Path(runner).with_name("wineserver"), "-k"], env=environment, timeout=60, check=False)


def run_windows(test: unittest.TestCase, program: Path, folder: Path, seconds: int) -> subprocess.CompletedProcess | None:
    """Runs a program for Windows on x86_64 in Wine, with a home of its own in `folder`, or in the guest that stands for Wine."""
    not_tested(f"{test.id()}: {'' if REAL_WINDOWS else 'real Windows, and '}Windows on Arm")
    runner = wine()
    if runner is None:
        not_tested(f"{test.id()}: built, but there is no Wine to run it")
        return None
    environment = wine_home(folder)
    home = Path(environment["HOME"])
    # A run that is ended leaves the processes behind that Wine started for it.
    test.addCleanup(end_wine, runner, environment)
    # Into files: one of those processes can go on for good, and would hold the end of a pipe.
    code = None
    with (home / "output").open("wb") as output, (home / "errors").open("wb") as errors, contextlib.suppress(subprocess.TimeoutExpired):
        code = subprocess.run([runner, program], cwd=folder, env=environment, stdout=output, stderr=errors, timeout=seconds).returncode
    said = [(home / name).read_text(encoding="utf-8", errors="replace") for name in ("output", "errors")]
    if code is None:
        test.fail("\n".join((f"{program.name} doesn't end within {seconds} s. It has said:", *said)))
    return subprocess.CompletedProcess([runner, program], code, *said)


@functools.cache
def wasi_runner() -> str | None:
    """A runtime for the WASI programs made by the web target."""
    for name in ("wasmtime", "wasmer"):
        if program := shutil.which(name):
            return program
        for path in sorted(STORE.glob(f"*-{name}-*/bin/{name}"), reverse=True):
            if path.is_file() and os.access(path, os.X_OK):
                return str(path)
    return None


def run_wasi(program: Path, *, timeout: int = 30) -> subprocess.CompletedProcess[str]:
    """Runs a linked program for the web: in a runtime of its own if there is one, and otherwise in Chrome."""
    if runner := wasi_runner():
        return subprocess.run([runner, "run", program], capture_output=True, text=True, timeout=timeout)
    from tests.devices import Streams, device
    if why := device("chrome").missing():
        not_tested(f"{program.name}: running the web program needs wasmtime, wasmer or Chrome")
        raise unittest.SkipTest(f"running the web program needs wasmtime or wasmer, and {why}")
    with tempfile.TemporaryDirectory(prefix="btrc-web-") as raw, tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        status = device("chrome").run(program, [], timeout, Path(raw), Streams(subprocess.DEVNULL, output, errors), {})
        texts = [(file.seek(0), file.read().decode())[1] for file in (output, errors)]
    return subprocess.CompletedProcess([str(program)], status, *texts)


class System:
    """The headers and compiler for one system and processor."""

    def __init__(self, test: unittest.TestCase, root: Path, processor: str, compiler: list[str], libraries=()):
        self.test, self.root, self.processor = test, root, processor
        self.compiler, self.libraries = compiler, libraries

    def _run(self, *words) -> None:
        cache = os.environ.get("ZIG_GLOBAL_CACHE_DIR") or os.path.expanduser("~/.cache/btrc/zig-global")
        environment = {name: value for name, value in os.environ.items()
                       if name != "SDKROOT" and not name.startswith("NIX_")} | {"ZIG_GLOBAL_CACHE_DIR": cache}
        # `-w` hides warnings, such as the ones about unused functions. What `-pedantic-errors` finds stays an error.
        done = subprocess.run([*self.compiler, "-std=c11", "-pedantic-errors", "-w", *map(str, words)],
                              capture_output=True, text=True, env=environment)
        self.test.assertEqual(done.returncode, 0, f"{self.processor}:\n{done.stderr[:6000]}")

    def compile(self, sources: list[str], folder: Path) -> None:
        """Compiles each file as strict C11."""
        self.test.assertTrue(sources)
        objects = Path(tempfile.mkdtemp(prefix=f"{self.processor}-", dir=folder))
        for number, source in enumerate(sources):
            self._run("-c", source, "-o", objects / f"{number}.o")

    def link(self, sources: list[str], folder: Path, name: str) -> Path:
        """Compiles the files and links the program."""
        self.test.assertTrue(sources)
        program = folder / f"{self.processor}-{name}"
        self._run(*sources, "-o", program, *self.libraries)
        return program


def _together(parts: tuple[str, ...], headers: Path, root: Path) -> None:
    """Makes one `include` folder with links to the headers of several. The first that has a header gives it."""
    for part in parts:
        for file in (headers / part).rglob("*"):
            link = root / "include" / file.relative_to(headers / part)
            if file.is_file() and not link.exists():
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(file)


def _find(target: str, test: unittest.TestCase, root: Path, processor: str) -> System | None:
    if target == "android":
        # Android 9, API level 28, is the first with `aligned_alloc` and `posix_spawn`.
        tools = ndk()
        return tools and System(test, tools / "sysroot", processor,
                                [str(tools / "bin/clang"), f"--target={processor}-linux-android28", "-D_GNU_SOURCE"],
                                ("-llog", "-ldl"))
    found = zig()
    if found is None:
        return None
    program, headers = found
    if target == "windows":
        return System(test, headers / "any-windows-any", processor,
                      [str(program), "cc", "-target", f"{processor}-windows-gnu"], WINDOWS_LIBRARIES)
    if target == "linux":
        _together(LINUX_PARTS[processor], headers, root)
        return System(test, root, processor,
                      [str(program), "cc", "-target", f"{processor}-linux-musl", "-D_GNU_SOURCE", "-pthread"])
    if target == "web":
        _together(WASI_PARTS, headers, root)
        return System(test, root, "wasm32", [str(program), "cc", "-target", "wasm32-wasi-musl"])
    if target in APPLE:  # only to read: these are the C library's headers, without frameworks
        (root / "usr").mkdir()
        (root / "usr/include").symlink_to(headers / "any-darwin-any")
        return System(test, root, processor, [])
    raise ValueError(f"no headers are known for {target}")


@contextlib.contextmanager
def system(target: str, test: unittest.TestCase, processor: str = "x86_64"):
    """The headers and compilers of `target`, which `SDKROOT` names meanwhile. Skips the test where they aren't."""
    with tempfile.TemporaryDirectory(prefix="btrc-headers-") as folder:
        found = _find(target, test, Path(folder), processor)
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
    """What a loop over several targets needs for `target`: the headers of Windows, of WASI, and of Apple's systems where this isn't a Mac."""
    needed = target in ("windows", "web") or target in APPLE and sys.platform != "darwin"
    return system(target, test) if needed else contextlib.nullcontext()
