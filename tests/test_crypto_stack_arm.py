"""What functions with `@dataIndependentTiming` leave behind on ARM: test_crypto_stack with programs for ARM, which qemu runs. Linux can only
show qemu's own registers and stack, so qemu says itself what the program has, over the protocol that it speaks with the debugger GDB.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_crypto_stack_arm
"""

from __future__ import annotations

import itertools
import os
import platform
import re
import socket
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import real_headers
import test_crypto_stack
from test_crypto_stack import PROGRAM, SECONDS, WORD, fixed_addresses, words
from test_net_limits import KILL_AFTER

from tests.devices import device, script

FUTEX, WAITS = 98, (0, 9)  # the system call on which a program sleeps, on ARM, and the two of its operations that wait
SP, VECTORS = 31, range(34, 66)  # in qemu's list of registers: x0 to x30, sp, pc, cpsr, v0 to v31
AT_ONCE, STACK = 1 << 16, 1 << 19  # how many bytes of memory to ask for with one question, and how many the program's stack has


class Debugger:
    """Asks qemu about the program that it runs, which stands still until this says that it goes on."""

    def __init__(self, folder: Path, name: str) -> None:
        self.socket, end = socket.socket(socket.AF_UNIX), time.monotonic() + KILL_AFTER
        self.socket.settimeout(KILL_AFTER)
        place = os.open(folder, os.O_RDONLY)  # a socket's name can only have about a hundred letters
        try:
            while self.socket.connect_ex(f"/proc/self/fd/{place}/{name}") and time.monotonic() < end:
                time.sleep(0.01)
        finally:
            os.close(place)

    def ask(self, question: str) -> bytes:
        self.socket.sendall(b"$%s#%02x" % (question.encode(), sum(question.encode()) & 255))
        answer = b""
        while answer[-3:-2] != b"#":
            if not (more := self.socket.recv(4 * AT_ONCE)):
                raise AssertionError(f"qemu ended after {question}")
            answer += more
        self.socket.sendall(b"+")
        return re.sub(rb"\}(.)", lambda found: bytes([found[1][0] ^ 0x20]), answer[answer.index(b"$") + 1:-3], flags=re.S)

    def memory(self, start: int, stop: int) -> bytes:
        return b"".join(bytes.fromhex(self.ask(f"m{at:x},{min(AT_ONCE, stop - at):x}").decode()) for at in range(start, stop, AT_ONCE))

    def maps(self) -> list[list[str]]:
        """The lines of the program's /proc/self/maps, in words."""
        opened = self.ask(f"vFile:open:{b'/proc/self/maps'.hex()},0,0").decode().removeprefix("F")
        read = b""
        while more := self.ask(f"vFile:pread:{opened},{AT_ONCE // 16:x},{len(read):x}").partition(b";")[2]:
            read += more
        self.ask(f"vFile:close:{opened}")
        return [line.split() for line in read.decode().splitlines()]


@unittest.skipUnless(sys.platform == "linux" and platform.machine() == "x86_64", "qemu runs programs only on Linux")
class TestNothingIsLeftBehindOnARM(test_crypto_stack.NothingIsLeftBehind):
    idle, names = {}, itertools.count()

    def test_clang(self) -> None:
        self.no_secret_stays("zig", "-O2")

    def test_clang_that_optimizes_more(self) -> None:
        self.no_secret_stays("zig", "-O3")

    def test_clang_without_optimization(self) -> None:
        self.no_secret_stays("zig", "-O0")

    def test_no_secret_stays_in_memory_that_was_given_back(self) -> None:
        self.no_secret_stays_in_memory()

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.arm = device("linux-arm64")
        if why := cls.arm.missing():
            real_headers.not_tested(f"{cls.__name__}: {why}")
            raise unittest.SkipTest(why)

    def command(self, program: Path, *options: str) -> list[Path | str]:
        return [self.arm.qemu, "-cpu", "max,sve=off,sme=off", "-seed", "1", "-s", str(STACK), *options, program]

    def program(self, name: str, options: str) -> Path:
        command, headers = self.arm.compiler()
        name = re.sub(r"\W", "", f"Left{name}{options}")
        caches = {cache: str(self.tmp / "zig") for cache in ("ZIG_GLOBAL_CACHE_DIR", "ZIG_LOCAL_CACHE_DIR")}
        compiler = Path(script(self.tmp / f"{name}.sh", command))
        compiler.write_text(f"{compiler.read_text().rstrip()} {options}\n")
        with mock.patch.dict(os.environ, {"BTRC_CC": str(compiler), "SDKROOT": str(headers), **caches}):
            return self.build(name, PROGRAM, profile="release", target="linux", processor="aarch64")

    def left(self, program: Path, operation: str, secret: bytes) -> tuple[int, list[bytes], list[bytes], dict[int, bytes]]:
        """The same as for a program that runs by itself. It stops where it begins to sleep, before Linux has been asked for that."""
        name = f"debugger{next(self.names)}"
        child = subprocess.Popen([*self.command(program, "-g", name), operation.ljust(24), str(len(secret)), "wait"], preexec_fn=fixed_addresses, cwd=self.tmp,
                                 env={}, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        debugger = Debugger(self.tmp, name)
        try:
            self.assertEqual(debugger.ask(f"QCatchSyscalls:1;{FUTEX:x}"), b"OK")
            child.stdin.write(secret.hex().encode())
            child.stdin.flush()
            sleeps = False
            while not sleeps:
                self.assertIn(b"syscall_entry", debugger.ask("c"), operation)
                held = bytes.fromhex(debugger.ask("g").decode())
                general = [int.from_bytes(held[at:at + WORD], "little") for at in range(0, (SP + 1) * WORD, WORD)]
                # It can wait for something else before, but not for so long.
                sleeps = general[1] & 127 in WAITS and general[3] and int.from_bytes(debugger.memory(general[3], general[3] + WORD), "little") > SECONDS - 5
            # The last of the general registers has the flags, in half a word.
            held = b"".join([held.ljust(VECTORS[0] * WORD, b"\0"), *(bytes.fromhex(debugger.ask(f"p{number:x}").decode()) for number in VECTORS)])
            memory = {}
            for place, rights, *rest in debugger.maps():
                if rights.startswith("rw"):
                    start, stop = (int(address, 16) for address in place.split("-"))
                    memory[start] = debugger.memory(start, stop)
                    if rest[-1] == "[stack]":
                        end, stack = stop, memory.pop(start)
            return general[SP] - end, words(stack, b""), words(held, b""), memory
        finally:
            debugger.socket.close()
            child.kill()
            child.wait()
            child.stdin.close()
            child.stderr.close()


if __name__ == "__main__":
    unittest.main()
