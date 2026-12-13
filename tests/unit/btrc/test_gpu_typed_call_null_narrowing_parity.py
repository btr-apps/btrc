"""Typed GPU calls honor flow-sensitive non-null narrowing and format '?' on mismatch.

Covers btr-apps/btrc#283 in both the Python reference compiler and self-hosted
``btrcc``:
- Nullable texture, buffer, erased-buffer, and sampler arguments narrowed by
  early-return guards, if-guards, field guards, or ternaries are accepted and
  emit byte-identical C.
- Unguarded nullable arguments fail in both compilers with identical message,
  line, and column, preserving ``?`` in the actual type spelling.
"""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.unit.btrc.diagnostic_harness import REFERENCE_DIAGNOSTIC, SELFHOST_DIAGNOSTIC, GpuDiagnostic

REPO = Path(__file__).resolve().parents[3]

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="requires the POSIX self-host driver")

PRELUDE = (
    "interface IGPUBuffer { void* driverBuffer(); int elementSize(); }\n"
    "class GPUBuffer<T> implements IGPUBuffer {\n"
    "\tpublic GPUBuffer() {}\n"
    "\tpublic void* driverBuffer() { return null; }\n"
    "\tpublic int elementSize() { return (int)sizeof(T); }\n"
    "}\n"
    "class RawBuf implements IGPUBuffer {\n"
    "\tpublic RawBuf() {}\n"
    "\tpublic void* driverBuffer() { return null; }\n"
    "\tpublic int elementSize() { return 4; }\n"
    "}\n"
    "class GPUTexture2D {\n"
    "\tpublic GPUTexture2D() {}\n"
    "\tpublic bool isOpen() { return true; }\n"
    "\tpublic void* driverTexture() { return null; }\n"
    "\tpublic void* driverSampler() { return null; }\n"
    "}\n"
    "class GPUSampler {\n"
    "\tpublic GPUSampler() {}\n"
    "\tpublic void* driverSampler() { return null; }\n"
    "}\n"
    "class GPUCommandBatch {\n"
    "\tpublic GPUCommandBatch() {}\n"
    "\tpublic void dispatch2D(GPUComputeShader shader, int w, int h, GPUArguments args) {}\n"
    "}\n"
    "@gpu(compute) void blend(PixelCoordinate p, float sp, ReadTexture2D beforeTex, ReadTexture2D afterTex, WriteTexture2D outTex) {\n"
    "\tFloat4 a = beforeTex.load(p.column, p.row);\n"
    "\tFloat4 b = afterTex.load(p.column, p.row);\n"
    "\toutTex.store(p.column, p.row, p.column < (int)sp ? a : b);\n"
    "}\n"
    "@gpu(compute) void fill(ElementIndex e, ReadWriteBuffer<float> buf) {\n"
    "\tbuf[e.index] = 1.0f;\n"
    "}\n"
    "@gpu(compute) void sampleWith(PixelCoordinate p, SampledTexture2D tex, Sampler smp, WriteTexture2D outTex) {\n"
    "\toutTex.store(p.column, p.row, tex.sampleLevel(Float2(0.5f, 0.5f), 0.0f));\n"
    "}\n"
)


@dataclass(frozen=True)
class NarrowingProbe:
    name: str
    source: str
    diagnostic: GpuDiagnostic | None = None


INVALID_PROBES: tuple[NarrowingProbe, ...] = (
    NarrowingProbe(
        "unguarded-nullable-texture",
        PRELUDE + "void run(GPUCommandBatch batch, GPUTexture2D? before, GPUTexture2D after, GPUTexture2D output) {\n"
        "\tbatch.dispatch2D(blend, 8, 8, 0.5f, before, after, output);\n"
        "}\n"
        "int main() { return 0; }\n",
        GpuDiagnostic("GPU argument 2 of 'blend' ('beforeTex') must be 'GPUTexture2D', got 'GPUTexture2D?'", 38, 38),
    ),
    NarrowingProbe(
        "unguarded-nullable-buffer",
        PRELUDE + "void run(GPUCommandBatch batch, GPUBuffer<float>? buf) {\n"
        "\tbatch.dispatch2D(fill, 8, 1, buf);\n"
        "}\n"
        "int main() { return 0; }\n",
        GpuDiagnostic("GPU argument 1 of 'fill' ('buf') must be 'GPUBuffer<float>', got 'GPUBuffer<float>?'", 38, 31),
    ),
    NarrowingProbe(
        "unguarded-nullable-erased-buffer",
        PRELUDE + "void run(GPUCommandBatch batch, RawBuf? buf) {\n"
        "\tbatch.dispatch2D(fill, 8, 1, buf);\n"
        "}\n"
        "int main() { return 0; }\n",
        GpuDiagnostic("GPU argument 1 of 'fill' ('buf') must be 'GPUBuffer<float>', got 'RawBuf?'", 38, 31),
    ),
    NarrowingProbe(
        "unguarded-nullable-sampler",
        PRELUDE + "void run(GPUCommandBatch batch, GPUTexture2D tex, GPUSampler? smp, GPUTexture2D output) {\n"
        "\tbatch.dispatch2D(sampleWith, 8, 8, tex, smp, output);\n"
        "}\n"
        "int main() { return 0; }\n",
        GpuDiagnostic("GPU argument 2 of 'sampleWith' ('smp') must be 'GPUSampler', got 'GPUSampler?'", 38, 42),
    ),
    NarrowingProbe(
        "unguarded-nullable-typedef",
        PRELUDE + "typedef GPUTexture2D? MaybeTex;\n"
        "void run(GPUCommandBatch batch, MaybeTex before, GPUTexture2D after, GPUTexture2D output) {\n"
        "\tbatch.dispatch2D(blend, 8, 8, 0.5f, before, after, output);\n"
        "}\n"
        "int main() { return 0; }\n",
        GpuDiagnostic("GPU argument 2 of 'blend' ('beforeTex') must be 'GPUTexture2D', got 'GPUTexture2D?'", 39, 38),
    ),
)

VALID_PROBES: tuple[NarrowingProbe, ...] = (
    NarrowingProbe(
        "early-return-and-branch-narrowing",
        PRELUDE + "typedef GPUTexture2D? MaybeTex;\n"
        "class Pipeline {\n"
        "\tpublic GPUTexture2D? _splitBeforeSlot = null;\n"
        "\tpublic GPUTexture2D? _splitAfterSlot = null;\n"
        "\tpublic Pipeline() {}\n"
        "\tpublic GPUTexture2D? composeCachedSplit(GPUCommandBatch batch, GPUTexture2D output, float sp, bool hdr) {\n"
        "\t\tvar before = self._splitBeforeSlot;\n"
        "\t\tvar after = self._splitAfterSlot;\n"
        "\t\tif (before == null || after == null || !before.isOpen() || !after.isOpen()) { return null; }\n"
        "\t\tif (hdr) { batch.dispatch2D(blend, 16, 16, sp, before, after, output); }\n"
        "\t\telse { batch.dispatch2D(blend, 16, 16, sp, before, after, output); }\n"
        "\t\treturn output;\n"
        "\t}\n"
        "\tpublic void fieldNarrowed(GPUCommandBatch batch, GPUTexture2D after, GPUTexture2D output) {\n"
        "\t\tif (self._splitBeforeSlot == null) { return; }\n"
        "\t\tbatch.dispatch2D(blend, 8, 8, 0.5f, self._splitBeforeSlot, after, output);\n"
        "\t}\n"
        "}\n"
        "void runBuffers(GPUCommandBatch batch, GPUBuffer<float>? buf, RawBuf? erased, GPUSampler? smp, MaybeTex tex, GPUTexture2D fallback) {\n"
        "\tif (buf != null) { batch.dispatch2D(fill, 8, 1, buf); }\n"
        "\tif (erased != null) { batch.dispatch2D(fill, 8, 1, erased); }\n"
        "\tif (smp != null && tex != null) { batch.dispatch2D(sampleWith, 8, 8, tex, smp, fallback); }\n"
        "\tif (smp != null) { batch.dispatch2D(sampleWith, 8, 8, tex != null ? tex : fallback, smp, fallback); }\n"
        "}\n"
        "int main() { return 0; }\n",
    ),
)


def _diagnostic(pattern, stderr: str) -> GpuDiagnostic:
    match = pattern.search(stderr)
    assert match is not None, stderr
    return GpuDiagnostic(match.group(1), int(match.group(2)), int(match.group(3)))


def _compile_both(btrcc: Path, tmp_path: Path, probe: NarrowingProbe):
    case_dir = tmp_path / probe.name
    case_dir.mkdir(parents=True, exist_ok=True)
    source = case_dir / "probe.btrc"
    source.write_text(probe.source)
    generated = case_dir / "reference.c"

    reference = subprocess.run(
        [
            sys.executable,
            "-m",
            "src.compiler.python.main",
            str(source),
            "--no-cache",
            "--no-stdlib",
            "--gpu-target",
            "wgsl",
            "-o",
            str(generated),
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        env={**os.environ, "BTRC_CACHE_DIR": str(case_dir / "reference-cache")},
        timeout=120,
    )
    selfhost = subprocess.run(
        [str(btrcc), "--no-stdlib", "--gpu-target", "wgsl", str(source)],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=120,
    )
    return reference, selfhost, generated


@pytest.mark.parametrize("probe", INVALID_PROBES, ids=lambda probe: probe.name)
def test_unguarded_nullable_gpu_argument_rejected_with_question_mark(
    immutable_btrcc: Path, tmp_path: Path, probe: NarrowingProbe
) -> None:
    reference, selfhost, _ = _compile_both(immutable_btrcc, tmp_path, probe)

    assert reference.returncode == 1, reference.stderr
    assert selfhost.returncode == 1, selfhost.stderr
    ref_diag = _diagnostic(REFERENCE_DIAGNOSTIC, reference.stderr)
    sh_diag = _diagnostic(SELFHOST_DIAGNOSTIC, selfhost.stderr)
    assert ref_diag == probe.diagnostic
    assert sh_diag == ref_diag


@pytest.mark.parametrize("probe", VALID_PROBES, ids=lambda probe: probe.name)
def test_narrowed_nullable_gpu_arguments_emit_byte_identical_c(
    immutable_btrcc: Path, tmp_path: Path, probe: NarrowingProbe
) -> None:
    reference, selfhost, generated = _compile_both(immutable_btrcc, tmp_path, probe)

    assert reference.returncode == 0, reference.stderr
    assert selfhost.returncode == 0, selfhost.stderr
    assert selfhost.stdout == generated.read_text()
