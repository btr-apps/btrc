"""Numerical parity of the ML kernels on every backend (docs/design/gpu-native.md 9.5).

Each `tests/corpus/ml/Parity*.btrc` program computes GEMM (plain, transposed,
batched, vendor and tiled), attention (causal and not), RMSNorm, LayerNorm,
softmax and cross-entropy on the GPU and compares each result with the
double-precision reference in the same program: relative 1e-5 for float,
2e-3 for Float16 and 1e-2 for BFloat16 storage, absolute floor 1e-6. One
case per program and backend; a backend without a device here skips with
its reason from 9.7.
"""

from __future__ import annotations

import subprocess

import pytest

from tests.unit.python.ml_program_fixtures import (
    BACKENDS,
    build_program,
    expect_passed,
    host_configuration,
    run_program,
)

PROGRAMS = ("ParityGemm", "ParityAttention", "ParityRows")


@pytest.mark.parametrize(
    "platform,targets", [("win32", "dxbc,spirv,ptx"), ("linux", "spirv,ptx"), ("darwin", "msl,spirv")]
)
def test_host_embeds_payloads_for_its_backend_cases(platform, targets):
    embedded, backends = host_configuration(platform)
    assert embedded == targets
    assert ("d3d12" in backends) == (platform == "win32")


def test_partial_run_cannot_skip():
    ran = subprocess.CompletedProcess(["ParityRows"], 77, "PASS: first row\nSKIP: requires a GPU device\n", "")
    with pytest.raises(AssertionError, match="first row"):
        expect_passed(ran, "vulkan")


@pytest.fixture(scope="module")
def binaries() -> dict[str, object]:
    """Each program is built once, by the first case that needs it."""

    return {}


@pytest.mark.parametrize("backend", sorted(BACKENDS))
@pytest.mark.parametrize("program", PROGRAMS)
def test_parity_against_the_double_reference(binaries, tmp_path_factory, program, backend):
    if program not in binaries:
        binaries[program] = build_program(program, tmp_path_factory.mktemp(program))
    expect_passed(run_program(binaries[program], backend), backend)
