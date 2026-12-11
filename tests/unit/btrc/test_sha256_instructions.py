"""The SHA-256 instruction path gives the portable digest on this host.

`Crypto/Hash/Hardware/SHA256Instructions.h` hashes with the x86_64 SHA
extensions or the ARMv8 SHA2 instructions when the CPU has them. The probe
compares it with a plain C SHA-256 over every short length and alignment and
over random long inputs; the NIST vectors are checked here.
"""

from __future__ import annotations

import hashlib
import platform
import subprocess
import sys
from pathlib import Path

import pytest

from tests.harness.toolchains import configured_c_compiler

ROOT = Path(__file__).resolve().parents[3]

# FIPS 180-2 appendix B and the NIST example values.
NIST_VECTORS = [
    (b"", "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"),
    (b"abc", "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"),
    (
        b"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq",
        "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1",
    ),
    (
        b"abcdefghbcdefghicdefghijdefghijkefghijklfghijklmghijklmnhijklmnoijklmnopjklmnopqklmnopqrlmnopqrsmnopqrstnopqrstu",
        "cf5b16a778af8380036ce59e7b0492370b249b11e8f07a51afac45037afee9d1",
    ),
    (b"a" * 1_000_000, "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0"),
]


def _host_has_instructions() -> bool:
    machine = platform.machine().lower()
    if sys.platform == "darwin":
        return machine == "arm64"
    if sys.platform.startswith("linux") and machine in {"x86_64", "amd64", "aarch64", "arm64"}:
        flags = Path("/proc/cpuinfo").read_text()
        return " sha_ni" in flags if machine in {"x86_64", "amd64"} else " sha2" in flags
    return False


@pytest.fixture(scope="module")
def probe(tmp_path_factory) -> Path:
    executable = tmp_path_factory.mktemp("sha256-instructions") / "probe"
    result = subprocess.run(
        [
            *configured_c_compiler(),
            "-std=c11",
            "-O2",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-pedantic-errors",
            str(ROOT / "tests/unit/btrc/fixtures/SHA256InstructionsProbe.c"),
            "-o",
            str(executable),
        ],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr
    return executable


def test_detection_matches_the_host_cpu(probe):
    result = subprocess.run([str(probe), "available"], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert result.stdout == ("1\n" if _host_has_instructions() else "0\n")


def test_instructions_match_plain_c_at_every_length_and_alignment(probe):
    result = subprocess.run([str(probe), "compare"], capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(("message", "expected"), NIST_VECTORS, ids=["empty", "abc", "448-bit", "896-bit", "million-a"])
def test_nist_vectors(probe, tmp_path, message, expected):
    assert hashlib.sha256(message).hexdigest() == expected
    source = tmp_path / "message.bin"
    source.write_bytes(message)
    result = subprocess.run([str(probe), "file", str(source)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout == (expected if _host_has_instructions() else "unavailable") + "\n"
