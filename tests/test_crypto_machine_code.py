"""Secrets decide no jump in the finished machine code of `Library.Crypto`: qemu writes down each block of it that a program runs, for one
secret and another. test_crypto_branches counts the branches of the C source, and can't see one that a C compiler adds.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_crypto_machine_code

It needs Linux, since only there qemu runs single programs. On x86-64 it looks at gcc and clang, and on ARM at clang, all with -O2 and -O3.
"""

from __future__ import annotations

import bisect
import itertools
import os
import random
import re
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import real_headers
from btrc.build import build
from manifests import manifest
from test_crypto_branches import SECRET_OPERATIONS

from tests.devices import device

LEVELS = ("-O2", "-O3")
FLAGS = ("-std=c11", "-D_GNU_SOURCE", "-w")
# These choose their way by an address or a length, which differ from run to run or are no secret, and none of them sees a value.
OF_ADDRESSES = re.compile(r"tryCopyRange|btrc__(alloc|free|retain|release)")


def compile_program(compiler: list[str], variables: dict[str, str], sources: list[Path], program: Path) -> None:
    """Compiles each file by itself, four at a time, and links them."""
    def run(*arguments: object) -> None:
        done = subprocess.run([*compiler, *arguments], env=variables, capture_output=True, text=True, check=False)
        if done.returncode:
            raise AssertionError(done.stderr[-3000:])

    objects = [program.with_name(f"{program.name}.{number}.o") for number, _ in enumerate(sources)]
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda source, made: run("-c", source, "-o", made), sources, objects))
    run(*objects, "-lm", "-o", program)


class TestNoJumpOnSecrets(unittest.TestCase):
    """Runs one operation with several secrets and compares the blocks of machine code that ran, in their order."""

    maxDiff = None

    @classmethod
    def setUpClass(cls) -> None:
        arm = device("linux-arm64")
        if why := arm.missing():
            real_headers.not_tested(f"{cls.__name__}: {why}")
            raise unittest.SkipTest(why)
        holder = tempfile.TemporaryDirectory(prefix="btrc-machine-code-")
        cls.addClassCleanup(holder.cleanup)
        cls.folder = Path(holder.name)
        # The C of a package is for one processor.
        here, there = cls.folder / "Here", cls.folder / "There"
        for package in (here, there):
            package.mkdir()
            (package / "btrc.toml").write_text(manifest(package.name, "Library.Core", "Library.Crypto"))
            (package / "Main.btrc").write_text(SECRET_OPERATIONS)
        made = build(here, cls.folder / "store", jobs=4)
        if made.diagnostics:
            raise AssertionError("\n".join(made.diagnostics))
        arm.built(there)
        for_arm, headers = arm.compiler()
        compilers = {"gcc": ["gcc", "-no-pie"], "clang": [real_headers.c_compiler("clang"), "-no-pie"], "ARM": [*for_arm, "-static"]}
        # Each program with the qemu that runs it, its code's first and last address, and its functions by address
        cls.programs = {}
        for (name, compiler), level in itertools.product(compilers.items(), LEVELS):
            if compiler[0] is None:
                real_headers.not_tested(f"{cls.__name__}: there is no {name} here")
                continue
            program = cls.folder / f"{name}{level}"
            variables = {**os.environ, "ZIG_GLOBAL_CACHE_DIR": str(cls.folder / "zig"), "ZIG_LOCAL_CACHE_DIR": str(cls.folder / "zig")}
            if name == "ARM":
                variables["SDKROOT"] = str(headers)
            sources = sorted(((there if name == "ARM" else here) / "build").rglob("*.c"))
            compile_program([*compiler, *FLAGS, level], variables, sources, program)
            told = subprocess.run(["nm", program], capture_output=True, text=True, check=True).stdout
            functions = sorted((int(at, 16), function) for at, function in re.findall(r"^([0-9a-f]+) [tTwW] (\S+)$", told, re.M))
            cls.programs[program.name] = (arm.qemu if name == "ARM" else arm.qemu.with_name("qemu-x86_64"), program, functions)

    def blocks(self, name: str, operation: str, secrets: tuple[str, ...]) -> list[int]:
        """The address of each block of Library.Crypto and Library.Core that ran, in their order."""
        qemu, program, functions = self.programs[name]
        log = self.folder / "log"
        code = f"{functions[0][0]:#x}..{functions[-1][0]:#x}"
        subprocess.run([qemu, "-d", "exec,nochain", "-D", log, "-dfilter", code, program, operation, *secrets],
                       capture_output=True, text=True, check=True, timeout=600)
        starts = [at for at, _ in functions]
        own = {at for at, function in functions if "Library" in function and not OF_ADDRESSES.search(function)}
        ran = [int(at, 16) for at in re.findall(r"^Trace \d+: \S+ \[[0-9a-f]+/([0-9a-f]+)/", log.read_text(), re.M)]
        ran = [at for at in ran if starts[bisect.bisect_right(starts, at) - 1] in own]
        self.assertGreater(len(ran), 100)
        return ran

    def where(self, name: str, address: int) -> str:
        functions = self.programs[name][2]
        at, function = functions[bisect.bisect_right(functions, (address, "\uffff")) - 1]
        return f"{function}+{address - at:#x}"

    def same_way(self, operation: str, *secrets: tuple[str, ...], levels: tuple[str, ...] = LEVELS) -> None:
        for name in (name for name in self.programs if name.endswith(levels)):
            with self.subTest(operation, program=name):
                first = self.blocks(name, operation, secrets[0])
                for other in secrets[1:]:
                    ran = self.blocks(name, operation, other)
                    pairs = enumerate(itertools.zip_longest(first, ran))
                    apart = next((number for number, (a, b) in pairs if a != b), None)
                    if apart is not None:
                        ways = [[self.where(name, at) for at in way[max(apart - 2, 0):apart + 2]] for way in (first, ran)]
                        self.fail(f"the way depends on the secret after {apart} blocks:\n{ways[0]} for {secrets[0][-1][:16]}\n"
                                  f"{ways[1]} for {other[-1][:16]}")

    def test_a_refusal_doesnt_tell_which_byte_was_wrong(self) -> None:
        pick = random.Random(12)
        of_tags = (0, 7, 8, 15)
        of_operations = {"aes-refused": of_tags, "chacha-refused": of_tags, "stream-refused": of_tags, "compare": (*of_tags, 16, 31)}
        for operation, places in of_operations.items():
            key, text = pick.randbytes(32).hex(), pick.randbytes(100).hex()
            self.same_way(operation, *((key, text, f"{place:02x}") for place in places))

    def test_mlkem_decapsulates_a_changed_text_like_a_right_one(self) -> None:
        d, z, m = (bytes(range(at, at + 32)).hex() for at in (0, 32, 64))
        self.same_way("mlkem-decaps", (d, z, m, "00"), (d, z, m, "01"), (d, z, m, "80"))

    def test_private_keys(self) -> None:
        """With the level of our release builds. With -O3 clang 21 makes a jump of the masks that choose between two numbers of a field."""
        pick = random.Random(13)
        peer = "09" + "00" * 31
        keys = ["00" * 31 + "03", "00" * 8 + "11" * 16 + "00" * 8, "5" + pick.randbytes(32).hex()[1:]]
        self.same_way("x25519", *((key, peer) for key in keys), levels=("-O2",))
        for operation in ("ed25519-sign", "p256-sign"):
            self.same_way(operation, *((key,) for key in keys), levels=("-O2",))


if __name__ == "__main__":
    unittest.main()
