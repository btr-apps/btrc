"""The real headers of each system that btrc builds for, and a C compiler that reads them.

A cross-build is only as true as the headers it reads, so no test writes its own. They come from packages in the
Nix store: MinGW-w64, glibc and musl from zig, bionic and its compiler from the Android NDK, ALSA and PipeWire from
their own packages, and Apple's from Xcode. A test whose headers are missing says so on the last lines of the
output, after unittest's own `OK`, so a suite that ran without them never reads as if that system had been tested.
"""

from __future__ import annotations

import atexit
import glob
import os
import re
import shlex
import shutil
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple, NoReturn

ZIG = "/nix/store/*-zig-0*/bin/zig"
MUSL = f"/nix/store/*-linux-musl-gcc-wrapper-*/bin/{os.uname().machine}-unknown-linux-musl-gcc"
GCC = "/nix/store/*-unknown-linux-gnu-gcc-wrapper-*/bin/*-unknown-linux-gnu-gcc"
NDK = "/nix/store/*-android-sdk-ndk-*/libexec/android-sdk/ndk/*/toolchains/llvm/prebuilt/*"
CLASSES = "/nix/store/*-android-sdk-platforms-*/libexec/android-sdk/platforms/android-36/android.jar"
ALSA = "/nix/store/*-alsa-lib-*-dev/include"
PIPEWIRE = "/nix/store/*-pipewire-*-dev/include"
ANDROID_API = 29
NOT_RUN: list[str] = []


class Sdk(NamedTuple):
    """What a build needs for one system."""

    root: Path           # what SDKROOT names
    compiler: list[str]  # the start of a command that compiles C against the same headers


def _found(pattern: str) -> Path | None:
    hits = sorted(glob.glob(pattern))
    return Path(hits[-1]) if hits else None


def _script(path: Path, command: list[str], after: str = "") -> str:
    """A program at `path` that runs `command` with the arguments it is given, then `after`: what BTRC_CC can name."""
    path.write_text(f'#!/bin/sh\nexec {shlex.join(command)} "$@" {after}\n')
    path.chmod(0o755)
    return str(path)


def _missing(test: unittest.TestCase, what: str) -> NoReturn:
    if not NOT_RUN:
        atexit.register(lambda: print(f"\nNOT TESTED: {len(NOT_RUN)} cross-build(s) did not run here:", *NOT_RUN,
                                      sep="\n  ", file=sys.stderr))
    NOT_RUN.append(f"{test.id()}: this machine has no {what}")
    raise unittest.SkipTest(f"needs {what}")


def _zig(test: unittest.TestCase) -> Path:
    return _found(ZIG) or _missing(test, f"zig in its Nix store ({ZIG})")


def windows(test: unittest.TestCase) -> Sdk:
    """MinGW-w64's headers, with nothing defined, as btrc-build has it."""
    zig = _zig(test)
    return Sdk(zig.parent.parent / "lib/zig/libc/include/any-windows-any",
               [str(zig), "cc", "-target", "x86_64-windows-gnu"])


def android(test: unittest.TestCase) -> Sdk:
    """The NDK's headers and its own compiler."""
    ndk = _found(NDK) or _missing(test, f"Android NDK in its Nix store ({NDK})")
    return Sdk(ndk / "sysroot", [str(ndk / "bin/clang"), f"--target=aarch64-linux-android{ANDROID_API}", "-D_GNU_SOURCE"])


def android_app(test: unittest.TestCase, folder: Path) -> Sdk:
    """One folder with the headers of `android` and the classes of Android 16, for a binding that names some of these."""
    ndk, classes = android(test), _found(CLASSES) or _missing(test, f"classes of Android 16 in their Nix store ({CLASSES})")
    platform = folder / "platforms" / classes.parent.name
    (platform / "data").mkdir(parents=True)
    for name in (classes.name, "data/api-versions.xml"):  # a link would lead out of the folder, and a binding reads nothing outside of it
        shutil.copyfile(classes.parent / name, platform / name)
    # Keep `usr/include` inside `SDKROOT` so `bind_headers.sdk_folders` accepts it when no native Android compiler is set.
    include = folder / "usr/include"
    for at, _, names in os.walk(ndk.root / "usr/include", followlinks=True):
        here = include / os.path.relpath(at, ndk.root / "usr/include")
        here.mkdir(parents=True, exist_ok=True)
        for name in names:
            (here / name).symlink_to(Path(at) / name)
    if (ndk.root / "usr/lib").exists():
        (folder / "usr/lib").symlink_to(ndk.root / "usr/lib")
    return Sdk(folder, ndk.compiler)


def linux(test: unittest.TestCase, libc: str, folder: Path) -> Sdk:
    """One folder of links to the headers of `libc` ("glibc" or "musl"), the kernel, ALSA and PipeWire, made in `folder`."""
    zig = _zig(test)
    alsa = _found(ALSA) or _missing(test, f"ALSA headers in its Nix store ({ALSA})")
    pipewire = _found(PIPEWIRE) or _missing(test, f"PipeWire headers in its Nix store ({PIPEWIRE})")
    system = zig.parent.parent / "lib/zig/libc/include"
    abi = "gnu" if libc == "glibc" else libc
    sound = [alsa, pipewire / "pipewire-0.3", pipewire / "spa-0.2"]
    # The first folder that has a header wins, as on a compiler's command line.
    machine = [d for d in (system / f"x86_64-linux-{abi}", system / f"x86-linux-{abi}") if d.is_dir()]
    include = folder / "usr/include"
    for source in [*machine, system / f"generic-{libc}", system / "x86-linux-any", system / "any-linux-any", *sound]:
        for at, _, names in os.walk(source, followlinks=True):
            here = include / os.path.relpath(at, source)
            here.mkdir(parents=True, exist_ok=True)
            for name in names:
                if not (here / name).is_symlink():
                    (here / name).symlink_to(Path(at) / name)
    return Sdk(folder, [str(zig), "cc", "-target", f"x86_64-linux-{abi}", "-D_DEFAULT_SOURCE", "-D_GNU_SOURCE",
                        *(part for path in sound for part in ("-idirafter", str(path)))])


def musl(test: unittest.TestCase, folder: Path) -> dict[str, str]:
    """What a build's environment needs to make programs with musl that run on this machine."""
    machine = os.uname().machine
    if not sys.platform.startswith("linux"):
        _missing(test, "Linux, which programs with musl run on")
    return {"BTRC_CC": _script(folder / "cc-musl", [str(_zig(test)), "cc", "-target", f"{machine}-linux-musl", "-D_GNU_SOURCE"])}


def original_musl(test: unittest.TestCase, folder: Path, *flags: str) -> dict[str, str]:
    """The same with GCC and the musl of its authors, which zig changes. Without `-static` in `flags`, a program loads it."""
    compiler = _found(MUSL) or _missing(test, f"GCC for musl in its Nix store ({MUSL})")
    return {"BTRC_CC": _script(folder / f"cc-original-musl{''.join(flags)}", [str(compiler)], shlex.join(flags))}


def gcc(test: unittest.TestCase) -> str:
    """GCC for Linux with glibc, on whatever system. It refuses C that every clang takes, also zig's and Apple's."""
    own = shutil.which("gcc") if sys.platform.startswith("linux") else None
    return own or str(_found(GCC) or _missing(test, f"GCC for Linux in its Nix store ({GCC})"))


def apple(test: unittest.TestCase, platform: str) -> Sdk:
    """The SDK of `platform`, "macosx" or "iphoneos", that this Mac's Xcode has."""
    if sys.platform != "darwin" or not shutil.which("xcrun", path="/usr/bin"):
        _missing(test, "Xcode")
    clean = {k: v for k, v in os.environ.items() if k not in ("SDKROOT", "DEVELOPER_DIR")}
    asked = subprocess.run(["/usr/bin/xcrun", "--sdk", platform, "--show-sdk-path"], capture_output=True, text=True, env=clean)
    if asked.returncode:
        _missing(test, f"{platform} SDK")
    root = asked.stdout.strip()
    return Sdk(Path(root), ["/usr/bin/env", "-u", "SDKROOT", "-u", "DEVELOPER_DIR", "/usr/bin/clang", "-isysroot", root])


def emits_only(test: unittest.TestCase, folder: Path, sdk: Sdk | None = None) -> dict[str, str]:
    """What a build's environment needs so that it writes C and stops: a C compiler for a system that isn't the target.

    For the system of this computer a build asks the compiler where the headers are, not SDKROOT. Then it gets the one of
    `sdk`, which writes an empty file in place of each program, because the libraries of `sdk` aren't here.
    """
    if sdk is None:
        return {"BTRC_CC": _script(folder / "cc-elsewhere", [str(_zig(test)), "cc", "-target", "wasm32-freestanding"])}
    path = folder / "cc-headers"
    path.write_text(f"""#!/bin/sh
for each in "$@"; do
    case "$each" in -c | -E | -S | -v | -print* | -dump* | --version) exec {shlex.join(sdk.compiler)} "$@" ;; esac
done
while [ $# -gt 1 ]; do
    [ "$1" = -o ] && : > "$2"
    shift
done
""")
    path.chmod(0o755)
    return {"BTRC_CC": str(path)}


def host_audio(test: unittest.TestCase, folder: Path) -> dict[str, str]:
    """What a build's environment needs to make a program with `AudioDeviceHost` that runs on this machine.

    Apple's SDK has everything. On Linux the program links the ALSA and PipeWire libraries whose headers it reads.
    """
    if sys.platform == "darwin":
        return {}
    linux_sdk = linux(test, "glibc", folder / "sdk")
    libraries = []
    for package, pattern in ((ALSA, "alsa.pc"), (PIPEWIRE, "libpipewire-0.3.pc")):
        described = (_found(package).parent / "lib/pkgconfig" / pattern).read_text()
        prefix = re.search(r"^prefix=(.*)$", described, re.M)[1]
        if not Path(prefix, "lib").is_dir():
            _missing(test, f"library in {prefix}")
        libraries += [f"-L{prefix}/lib", f"-Wl,-rpath,{prefix}/lib"]
    headers = linux_sdk.compiler[linux_sdk.compiler.index("-idirafter"):]
    return {"SDKROOT": str(linux_sdk.root),
            "BTRC_CC": _script(folder / "cc-audio", [os.environ.get("BTRC_CC", "cc"), "-Wno-unused-command-line-argument", *headers], shlex.join(libraries))}


def refused(sdk: Sdk, sources: list[Path], include: Path, folder: Path) -> list[str]:
    """What the C compiler says about each of `sources` that isn't strict C11 against the headers of `sdk`."""
    environment = {**os.environ, "ZIG_GLOBAL_CACHE_DIR": str(folder / "zig-global"), "ZIG_LOCAL_CACHE_DIR": str(folder / "zig-local")}

    def compiled(numbered: tuple[int, Path]) -> str:
        number, source = numbered
        done = subprocess.run([*sdk.compiler, "-std=c11", "-pedantic-errors", "-I", str(include), "-c", str(source),
                               "-o", str(folder / f"{number}.o")], capture_output=True, text=True, timeout=120, env=environment)
        return f"{source.name}:\n{done.stderr}" if done.returncode else ""

    with ThreadPoolExecutor(4) as pool:
        return [said for said in pool.map(compiled, enumerate(sources)) if said]


def wrong_numbers(sdk: Sdk, headers: list[str], numbers: list[tuple[str, int]], folder: Path) -> str:
    """What the C compiler says about the names in `numbers` that have another value in `headers`, or none."""
    source = folder / "numbers.c"
    source.write_text("".join(f"#include <{header}>\n" for header in headers) + "".join(
        f'_Static_assert((long long)({name}) == {value}LL, "{name} is not {value}");\n' for name, value in numbers))
    return "\n".join(refused(sdk, [source], folder, folder))
