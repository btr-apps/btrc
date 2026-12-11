"""Each platform's SHA-256 provider keeps the managed digest contract.

macOS uses CommonCrypto; Linux and Windows use the CPU's SHA-256 instructions
with the portable code as fallback. A target's C runs on the test host only
when the host reads headers for that target.
"""

from __future__ import annotations

import hashlib
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.python.artifacts.archive import TargetCatalog
from tests.harness.toolchains import configured_c_compiler

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="module", params=["reference", "selfhost"])
def digest_frontend(request):
    if request.param == "reference":
        return [sys.executable, "-m", "src.compiler.python.main"]
    return [str(request.getfixturevalue("immutable_btrcc"))]


@pytest.fixture(scope="module", params=["native", "linux-x64", "windows-x64"])
def digest_driver(request, digest_frontend, tmp_path_factory):
    native = request.param == "native"
    if native and (sys.platform != "darwin" or not os.environ.get("BTRC_NATIVE_HEADER_READER")):
        pytest.skip("native SHA requires macOS and the configured SDK reader")
    # Linux and Windows read the SHA-256 instruction header for their target.
    reader_target = {"linux-x64": "x86_64-unknown-linux-gnu", "windows-x64": "x86_64-w64-windows-gnu"}
    if not native and (
        not os.environ.get("BTRC_NATIVE_HEADER_READER")
        or not os.environ.get("BTRC_NATIVE_TARGET", "").startswith(reader_target[request.param])
    ):
        pytest.skip(f"{request.param} needs a header reader configured for {reader_target[request.param]}")
    target = TargetCatalog().host_target() if native else request.param
    folder = tmp_path_factory.mktemp("native-digest")
    generated = folder / "driver.c"
    executable = folder / "driver"
    environment = dict(os.environ)
    result = subprocess.run(
        [
            *digest_frontend,
            "--strict-imports",
            "--no-cache",
            "--target",
            target,
            str(ROOT / "tests/unit/btrc/fixtures/NativeDigestDriver.btrc"),
            "-o",
            str(generated),
        ],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr
    assert ("CC_SHA256(" in generated.read_text()) == native
    # Every other target hashes through the CPU's instructions when it has them.
    assert ("btrcSHA256InstructionsDigest(" in generated.read_text()) != native
    result = subprocess.run(
        [
            *configured_c_compiler(),
            "-std=c11",
            "-O2",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-pedantic-errors",
            str(generated),
            "-o",
            str(executable),
            "-lm",
            "-lpthread",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr
    return executable


@pytest.mark.parametrize("length", [0, 1, 55, 56, 63, 64, 65, 119, 120, 127, 128, 129, 65535, 65536, 65537, 1048576])
def test_digest_owns_result_and_matches_binary_vectors(digest_driver, tmp_path, length):
    payload = bytes((index * 37 + 11) & 255 for index in range(length))
    source = tmp_path / "input.bin"
    source.write_bytes(payload)
    result = subprocess.run([str(digest_driver), str(source)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert result.stdout == hashlib.sha256(payload).hexdigest() + "\n"
    assert source.read_bytes() == payload


@pytest.mark.parametrize("seed", range(6))
def test_digest_matches_portable_sha256_on_random_inputs(digest_driver, tmp_path, seed):
    # The driver also checks the provider against the portable SHA256.
    generator = random.Random(seed)
    payload = generator.randbytes(generator.choice([generator.randrange(0, 300), generator.randrange(0, 1 << 20)]))
    source = tmp_path / "input.bin"
    source.write_bytes(payload)
    result = subprocess.run([str(digest_driver), str(source)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert result.stdout == hashlib.sha256(payload).hexdigest() + "\n"
