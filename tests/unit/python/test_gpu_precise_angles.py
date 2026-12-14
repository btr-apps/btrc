"""Compare precise GPU rotations to a binary64 reference rounded once to binary32."""

import math
import struct

import pytest

from tests.unit.python.gpu_library_fixtures import FRONTENDS, GpuLibraryProgram

SIGN = 0x80000000
INFINITY = 0x7F800000
NAN = 0x7FC00000


def _bits(value: float) -> int:
    return struct.unpack("<I", struct.pack("<f", value))[0]


def _expected(bits: int) -> tuple[int, int]:
    if bits >= INFINITY:
        return NAN, NAN
    x = struct.unpack("<f", struct.pack("<I", bits))[0]
    return _bits(math.sin(x)), _bits(math.cos(x))


def check_pairs(output: str) -> tuple[int, int]:
    backend, adapter, *records = output.splitlines()
    assert backend in {"Backend vulkan", "Backend cuda", "Backend metal", "Backend d3d12", "Backend webgpu"}
    assert adapter.startswith("Adapter ") and adapter.removeprefix("Adapter ").strip()
    assert len(records) == 16 + 255 * 8
    exponents = set()
    worst_sin = worst_cos = 0
    for record in records:
        tag, *fields = record.split()
        assert tag == "PAIR"
        bits, s, c, negative_s, negative_c = map(int, fields)
        assert 0 <= bits < SIGN
        exponents.add(bits >> 23)
        assert negative_c == c, record
        assert negative_s == (s ^ SIGN if bits < INFINITY else NAN), record
        ref_s, ref_c = _expected(bits)
        limit = 0 if bits <= 0x39800000 or bits >= INFINITY else 2
        assert abs(s - ref_s) <= limit, (record, ref_s)
        assert abs(c - ref_c) <= limit, (record, ref_c)
        worst_sin = max(worst_sin, abs(s - ref_s))
        worst_cos = max(worst_cos, abs(c - ref_c))
    assert exponents == set(range(256))
    return worst_sin, worst_cos


def test_precise_angles_c_parity(tmp_path, request):
    program = GpuLibraryProgram.create("PreciseAngles", tmp_path, fake=False)
    reference, _ = program.transpile("python", request)
    native, _ = program.transpile("btrc", request)
    assert native.read_bytes() == reference.read_bytes()


@pytest.mark.parametrize("frontend", FRONTENDS)
def test_precise_angles_gpu(frontend, tmp_path, request, monkeypatch):
    monkeypatch.setenv("BTRC_GPU_PIPELINE_CACHE_DIR", str(tmp_path / "pipeline-cache"))
    program = GpuLibraryProgram.create("PreciseAngles", tmp_path, fake=False)
    check_pairs(program.run(frontend, request))
