"""Linux on another processor: qemu translates a program for ARM and passes its calls on to this computer's Linux.

`linux-arm64` has musl, which zig links into the program. `linux-arm64-glibc` needs glibc for ARM, since such a program loads it
when it starts: from the Nix store, or from `root` in the device's folder, which has the files of glibc at the paths where
another computer has them. A program gets all of this computer's files.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from tests import real_headers, shared_tools

from . import Device, Streams, alone, through

STORE = Path("/nix/store")
# Linux itself starts qemu for each program for ARM, and so also for one that a program starts. A user namespace has its own
# list of such rules, which needs no rights and is gone when the program ends. The rule is in Linux since 6.7.
BEGIN = r"""
mount -t binfmt_misc none "$1" &&
printf '%s' ':arm:M::\x7fELF\x02\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x02\x00\xb7\x00:\xff\xff\xff\xff\xff\xff\xff\x00\xff\xff\xff\xff\xff\xff\xff\xff\xfe\xff\xff\xff:'"$2"':F' > "$1/register" &&
cd "$5" || exit 126
user=$3 group=$4
shift 5
exec unshare --user --map-user="$user" --map-group="$group" "$@"
"""


def newest(pattern: str) -> Path | None:
    return next(iter(sorted(STORE.glob(pattern), reverse=True)), None) if sys.platform == "linux" else None


class Processor(Device):
    target, processor, shares_files = "linux", "aarch64", True

    def __init__(self, name: str):
        super().__init__(name)
        self.is_glibc = name.endswith("glibc")
        self.qemu = newest("*-qemu-user-*/bin/qemu-aarch64")
        copied, stored = self.home / "root", newest("*-aarch64-unknown-linux-gnu-glibc-*/lib/ld-linux-aarch64.so.1")
        self.glibc = None if not self.is_glibc else copied if (copied / "lib/ld-linux-aarch64.so.1").exists() else stored and stored.parents[1]

    def missing(self) -> str:
        if sys.platform != "linux":
            return "qemu runs single programs only on Linux"
        if self.qemu is None or not real_headers.zig():
            return "the Nix store has no qemu-user, or no zig"
        return f"there is no glibc for ARM in the Nix store or {self.home / 'root'}" if self.is_glibc and self.glibc is None else ""

    def compiler(self) -> tuple[list[str], Path | None]:
        zig, headers = real_headers.zig()
        folder, abi = self.home / "headers", "gnu" if self.is_glibc else "musl"
        parts = real_headers.LINUX_PARTS["aarch64"]
        if self.is_glibc:
            parts = ("aarch64-linux-gnu", "generic-glibc", *parts[2:])
        with alone(self.home / "copying"):
            if not (folder / "include/stdio.h").exists():
                real_headers._together(parts, headers, folder)
        return [str(zig), "cc", "-target", f"aarch64-linux-{abi}", "-D_GNU_SOURCE", "-pthread"], folder

    def run(self, program: Path, arguments: list[str], timeout: float, room: Path, streams: Streams, variables: dict[str, str]) -> int:
        mount = self.home / "programs"
        mount.mkdir(parents=True, exist_ok=True)
        # Only the program gets the test's variables, since one of them can be a PATH that has none of these commands.
        command = ["unshare", "--user", "--map-root-user", "--mount", "/bin/sh", "-c", BEGIN, "sh", mount, self.qemu, str(os.getuid()),
                   str(os.getgid()), room, "env", *(f"{name}={value}" for name, value in variables.items()), program, *arguments]
        libraries = {"QEMU_LD_PREFIX": str(self.glibc)} if self.glibc else {}
        with through(command, streams, os.environ | libraries) as process:
            try:
                status = process.wait(timeout)
            except subprocess.TimeoutExpired:
                process.kill()
                raise TimeoutError("It wrote:") from None
        return status if status >= 0 else 128 - status

    def memory(self, number: int) -> bytes:
        family = [number]
        for each in family:
            family += [int(child) for file in Path(f"/proc/{each}/task").glob("*/children") for child in file.read_text().split()]
        [program] = [each for each in family if os.path.realpath(f"/proc/{each}/exe") == os.path.realpath(self.qemu)]
        return shared_tools.memory_on_linux(program)  # the program's memory is a part of qemu's


DEVICE = Processor
