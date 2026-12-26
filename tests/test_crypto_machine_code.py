"""Secrets decide no jump in the finished machine code of `Library.Crypto`, `SecretText` and of TLS's keys: qemu writes down each block of it that a program
runs, for one secret and another. test_crypto_branches counts the branches of the C source, and can't see one that a C compiler adds.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_crypto_machine_code

It needs Linux, since only there qemu runs single programs. On x86-64 it looks at gcc and clang, and on ARM at clang. For Windows it reads
what zig's clang makes of the few functions that everything rests on.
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
from test_build import ROOT
from test_crypto_branches import SECRET_OPERATIONS

from tests.devices import device

# Each level that a build of btrc uses, and the highest, with which a compiler does most. Without optimization none makes a jump of anything
# that isn't one in C, and those are what test_crypto_branches counts.
LEVELS = sorted({*re.findall(r'^@flags\("(-O\w)"', (ROOT / "spec/targets/c.btrd").read_text(), re.M), "-O3"} - {"-O0"})
FLAGS = ("-std=c11", "-D_GNU_SOURCE", "-w")
# The modules whose code is looked at
MODULES = ("Library.Core.Text.SecretText.", "Library.Crypto.", "Library.Net.TLSKeySchedule.")
CRYPTO, CONSTANT_TIME = "Library__Crypto__", "Library__Crypto__ConstantTime__ConstantTime__"
# In Windows' code, what each of these calls for a mask or for the end of a comparison.
CALLS = {("X25519", "X25519Ladder__swapIf"): "mask", ("BigInt", "MontgomeryContext__settle"): "mask",
         ("PrimeField", "PrimeField__settled"): "mask", ("PrimeField", "PrimeField__subtract"): "mask",
         ("AEAD", "AEAD__isGenuine"): "isZeroU64", ("SecretStream", "SecretStreamState__open"): "isZeroU64"}
CONDITIONAL = re.compile(r"^\s+(j(?!mp)\w+|b\.\w+|cbn?z|tbn?z)\s", re.M)


def run(command: list[object], **options) -> str:
    done = subprocess.run([str(part) for part in command], capture_output=True, text=True, check=False, **options)
    if done.returncode:
        raise AssertionError(f"{command[0]} failed: {done.stderr[-3000:]}")
    return done.stdout


def functions_in(assembly: str, name: str) -> list[str]:
    """The code of each function whose name has `name`, with the parts that it was made in."""
    return re.findall(rf"^_?{CRYPTO}\w*{name}(?:__\w+)?:(.*?)^\s*\.(?:cfi_endproc|seh_endproc)", assembly, re.M | re.S)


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
        # The C of a package is for one system and processor.
        here, there = cls.package("Here"), cls.package("There")
        made = build(here, cls.folder / "store", jobs=4)
        if made.diagnostics:
            raise AssertionError("\n".join(made.diagnostics))
        arm.built(there)
        for_arm, headers = arm.compiler()
        clang = real_headers.c_compiler("clang")
        if not clang:
            real_headers.not_tested(f"{cls.__name__}: there is no clang here")
        compilers = [("gcc", ["gcc", "-no-pie"], None, here, "qemu-x86_64"), ("ARM", [*for_arm, "-static"], headers, there, "qemu-aarch64")]
        compilers += [("clang", [clang, "-no-pie"], None, here, "qemu-x86_64")] if clang else []
        # Each program with the qemu that runs it and its functions by address
        cls.programs = {}
        for name, compiler, headers, package, qemu in compilers:
            for level, program in cls.made(name, compiler, headers, package).items():
                told = run(["nm", program])
                functions = sorted((int(at, 16), function) for at, function in re.findall(r"^([0-9a-f]+) [tTwW] (\S+)$", told, re.M))
                cls.programs[f"{name}{level}"] = (arm.qemu.with_name(qemu), program, functions)

    @classmethod
    def package(cls, name: str) -> Path:
        package = cls.folder / name
        package.mkdir()
        (package / "btrc.toml").write_text(manifest(name, "Library.Core", "Library.Crypto", "Library.Net"))
        (package / "Main.btrc").write_text(SECRET_OPERATIONS)
        return package

    @classmethod
    def variables(cls, headers: Path | None) -> dict[str, str]:
        caches = {name: str(cls.folder / "zig") for name in ("ZIG_GLOBAL_CACHE_DIR", "ZIG_LOCAL_CACHE_DIR")}
        return {**os.environ, **caches, **({"SDKROOT": str(headers)} if headers else {})}

    @classmethod
    def made(cls, name: str, compiler: list[str], headers: Path | None, package: Path) -> dict[str, Path]:
        """A program for each level. Only the files of these modules are compiled with each, and the others once with -O2."""
        env, jobs, objects = cls.variables(headers), [], {level: [] for level in LEVELS}
        for number, source in enumerate(sorted((package / "build").rglob("*.c"))):
            is_own = source.name.startswith(MODULES)
            for level in LEVELS if is_own else ["-O2"]:
                made = cls.folder / f"{name}{level}.{number}.o"
                jobs.append([*compiler, *FLAGS, level, "-c", source, "-o", made])
                for each in [level] if is_own else LEVELS:
                    objects[each].append(made)
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda command: run(command, env=env), jobs))
        programs = {level: cls.folder / f"{name}{level}" for level in LEVELS}
        for level, program in programs.items():
            run([*compiler, *objects[level], "-lm", "-o", program], env=env)
        return programs

    def blocks(self, name: str, operation: str, secrets: tuple[str, ...]) -> list[int]:
        """The address of each block of these modules that ran, in their order."""
        qemu, program, functions = self.programs[name]
        starts, log = [at for at, _ in functions], self.folder / "log"
        own = {at for at, function in functions if any(module.replace(".", "__") in function for module in MODULES)}
        code = f"{min(own):#x}..{starts[bisect.bisect_right(starts, max(own))]:#x}"
        run([qemu, "-d", "exec,nochain", "-D", log, "-dfilter", code, program, operation, *secrets], timeout=600)
        ran = [int(at, 16) for at in re.findall(r"^Trace \d+: \S+ \[[0-9a-f]+/([0-9a-f]+)/", log.read_text(), re.M)]
        ran = [at for at in ran if starts[bisect.bisect_right(starts, at) - 1] in own]
        self.assertGreater(len(ran), 100)
        return ran

    def where(self, name: str, address: int) -> str:
        functions = self.programs[name][2]
        at, function = functions[bisect.bisect_right(functions, (address, "\uffff")) - 1]
        return f"{function}+{address - at:#x}"

    def same_way(self, operation: str, *secrets: tuple[str, ...]) -> None:
        for name in self.programs:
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
        of_operations = {"aes-refused": of_tags, "chacha-refused": of_tags, "stream-refused": of_tags, "compare": (0, 7, 8, 31)}
        for operation, places in of_operations.items():
            key, text = pick.randbytes(32).hex(), pick.randbytes(100).hex()
            self.same_way(operation, *((key, text, f"{place:02x}") for place in places))
        # The last message of TLS's handshake, with another secret each time as well
        self.same_way("finished", *((pick.randbytes(32).hex(), f"{place:02x}") for place in (0, 7, 8, 31)))

    def test_sealing(self) -> None:
        pick = random.Random(14)
        for operation in ("aes", "chacha", "stream"):
            self.same_way(operation, *((pick.randbytes(32).hex(), pick.randbytes(3000).hex()) for _ in range(2)))

    def test_hashes_with_a_key_or_a_password(self) -> None:
        pick = random.Random(15)
        self.same_way("macs", *((pick.randbytes(3000).hex(), pick.randbytes(3000).hex()) for _ in range(2)))
        self.same_way("password", *((pick.randbytes(12).hex(),) for _ in range(3)))

    def test_mlkem(self) -> None:
        """Another message and another key for wrong texts, and a text that somebody changed. The matrix is public, and so is its seed."""
        seed = bytes(range(32)).hex()
        ways = (("01" * 32, "02" * 32, "00"), ("fe" * 32, bytes(range(96, 128)).hex(), "80"))
        self.same_way("mlkem-decaps", *((seed, *way) for way in ways))

    def test_private_keys(self) -> None:
        keys = ("00" * 31 + "03", "5" + random.Random(13).randbytes(32).hex()[1:])
        self.same_way("x25519", *((key, "09" + "00" * 31) for key in keys))
        for operation in ("ed25519-sign", "p256-sign"):
            self.same_way(operation, *((key,) for key in keys))

    def test_what_hides_a_value_does_so_on_windows(self) -> None:
        """The functions that make a mask call the one that hides it, and that one has no jump of its own."""
        windows, package, assembly = device("windows"), self.package("OnWindows"), self.folder / "windows.s"
        windows.built(package)
        (compiler, headers), modules = windows.compiler(), {"ConstantTime", *(module for module, _ in CALLS)}
        for level in LEVELS:
            made = {module: "" for module in modules}
            for source in (package / "build").rglob("Library.Crypto.*.c"):
                if (module := source.name.removeprefix("Library.Crypto.").removesuffix(".c")) in modules:
                    run([*compiler, *FLAGS, level, "-S", source, "-o", assembly], env=self.variables(headers))
                    made[module] += assembly.read_text()
            masks = functions_in(made["ConstantTime"], "ConstantTime__mask")
            self.assertEqual([CONDITIONAL.findall(code) for code in masks], [[]], level)
            for (module, function), called in CALLS.items():
                with self.subTest(function, level=level):
                    codes = functions_in(made[module], function)
                    self.assertRegex("\n".join(codes), rf"call\w*\s+{CONSTANT_TIME}{called}\b")


if __name__ == "__main__":
    unittest.main()
