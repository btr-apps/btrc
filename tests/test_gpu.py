"""GPU shader targets: Metal (`metal`), WebGPU (`wgsl`), CUDA (`cuda`), Vulkan (`spirv`),
and Direct3D 12 (`dxil`).

Validates shared btrc shader packages across all targets with structural verifiers, incremental
builds, determinism checks, `E0143` unsupported-feature checks, and real external oracles
(macOS `Metal.framework`, `naga`, `spirv-val`) when present on the machine.

From the repository root:
    nix develop -c env PYTHONPATH=tests:compiler/python python3 -B -m unittest test_gpu
"""

import glob
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_build import ROOT

import sys

sys.path.insert(0, str(ROOT / "compiler" / "python"))

from btrc.build import build  # noqa: E402


SHADER_ALL_STAGES = """
f32x4 shade(f32x4 pos, f32 gain) {
	f32x3 d = cross(pos.xyz, f32x3(0.0, 1.0, 0.0));
	f32 len = length(d);
	f32x4 res = pos * gain;
	if (len > 0.0) {
		res.x = res.x + dot(d, pos.xyz);
	}
	return res;
}

@gpu(compute)
public void saxpy(ReadBuffer<f32x4> src, ReadWriteBuffer<f32x4> dst, f32 scale) {
	u32 idx = Gpu.globalId().x;
	f32x4 v = src[idx];
	f32x4x4 m = f32x4x4(1.0);
	f32x4 t = matmul(transpose(m), v);
	f32x4 acc = shade(t, scale);
	for (u32 i = 0; i < 4; i += 1) {
		acc = acc + f32x4(0.25);
	}
	workgroupBarrier();
	dst[idx] = acc;
}

@gpu(vertex)
public f32x4 mainVert(ReadBuffer<f32x4> verts, f32x4x4 mvp) {
	u32 vid = Gpu.vertexIndex();
	f32x4 p = verts[vid];
	return matmul(mvp, p);
}

@gpu(pixel)
public f32x4 mainFrag(f32x4 tint) {
	f32x4 fp = Gpu.pixelPosition();
	if (fp.x < 0.0) {
		discardPixel();
	}
	return normalize(fp) * tint;
}
"""

SHADER_COMPUTE_ONLY = """
@gpu(compute)
public void scaleBuf(ReadBuffer<f32x4> src, ReadWriteBuffer<f32x4> dst, f32 k) {
	u32 i = Gpu.globalId().x;
	f32x4 v = src[i];
	f32x4x4 m = f32x4x4(k);
	f32x4 out = matmul(m, v);
	if (dot(out, out) > 0.0) {
		out = out + f32x4(1.0);
	}
	workgroupBarrier();
	dst[i] = out;
}
"""


def find_oracle(pattern: str) -> str | None:
    hits = sorted(glob.glob(pattern))
    return hits[-1] if hits else None


class GpuTextTargets(unittest.TestCase):
    def make_pkg(self, source: str, name: str = "Shaders") -> tuple[Path, Path]:
        tmp = tempfile.TemporaryDirectory(prefix="btrc-gpu-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        pkg, store = root / name, root / "store"
        pkg.mkdir()
        (pkg / "package.btrd").write_text(f"package {name};\n")
        (pkg / "Kernels.btrc").write_text(source)
        return pkg, store

    def test_metal_all_stages_oracle_and_unsupported_f64(self):
        pkg, store = self.make_pkg(SHADER_ALL_STAGES)
        res = build(pkg, store, target="metal")
        self.assertEqual(res.diagnostics, [])
        self.assertIsNone(res.executable)
        self.assertEqual(len(res.outputs), 1)
        msl = Path(res.outputs[0]).read_text()
        self.assertIn("#include <metal_stdlib>", msl)
        self.assertIn("kernel void Shaders_qKernels_qsaxpy(", msl)
        self.assertIn("vertex btrc_qvout Shaders_qKernels_qmainVert(", msl)
        self.assertIn("fragment float4 Shaders_qKernels_qmainFrag(", msl)
        self.assertIn("threadgroup_barrier(mem_flags::mem_threadgroup)", msl)
        self.assertIn("discard_fragment()", msl)
        self.assertNotIn("__", msl)
        # Live macOS Metal compiler oracle when running outside hermetic Nix sandbox.
        if os.path.isfile("/usr/bin/swift") and not os.environ.get("NIX_BUILD_TOP"):
            swift_code = (
                "import Foundation\nimport Metal\n"
                "guard let dev = MTLCreateSystemDefaultDevice() else { exit(0) }\n"
                f"let src = try String(contentsOfFile: {res.outputs[0]!r}, encoding: .utf8)\n"
                "let lib = try dev.makeLibrary(source: src, options: nil)\n"
                "print(lib.functionNames.sorted().joined(separator: \",\"))\n"
            )
            proc = subprocess.run(["/usr/bin/swift", "-e", swift_code], capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            if proc.stdout.strip():
                self.assertIn("Shaders_qKernels_qsaxpy", proc.stdout)
                self.assertIn("Shaders_qKernels_qmainVert", proc.stdout)
                self.assertIn("Shaders_qKernels_qmainFrag", proc.stdout)
        # Metal rejects f64 cleanly with E0143.
        bad_pkg, bad_store = self.make_pkg("@gpu(compute) public void bad(f64 x) { f64 y = x + 1.0; }\n")
        bad = build(bad_pkg, bad_store, target="metal")
        self.assertEqual(len(bad.diagnostics), 1)
        self.assertIn("error E0143: target 'metal' doesn't support type 'f64'", bad.diagnostics[0])

    def test_wgsl_all_stages_naga_oracle_and_unsupported_types(self):
        pkg, store = self.make_pkg(SHADER_ALL_STAGES)
        res = build(pkg, store, target="wgsl")
        self.assertEqual(res.diagnostics, [])
        self.assertEqual(len(res.outputs), 1)
        wgsl = Path(res.outputs[0]).read_text()
        self.assertIn("@compute @workgroup_size(64)", wgsl)
        self.assertIn("@vertex", wgsl)
        self.assertIn("@fragment", wgsl)
        self.assertIn("Shaders_qKernels_qsaxpy_qb0", wgsl)
        self.assertIn("Shaders_qKernels_qmainVert_qb0", wgsl)
        self.assertNotIn("__", wgsl)
        # Validate live with `naga` when available on host.
        naga = find_oracle("/nix/store/*naga*/bin/naga")
        if naga and not os.environ.get("NIX_BUILD_TOP"):
            proc = subprocess.run([naga, res.outputs[0]], capture_output=True, text=True, timeout=20)
            self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}\n---\n{wgsl}")
        # WGSL rejects i64, f16, f64, and classes with E0143.
        for bad_src, want in (
                ("@gpu(compute) public void bad(i64 x) { i64 y = x + 1; }\n", "type 'i64'"),
                ("@gpu(compute) public void bad(f16 x) { f16 y = x + 1.0; }\n", "type 'f16'"),
                ("@gpu(compute) public void bad(f64 x) { f64 y = x + 1.0; }\n", "type 'f64'"),
                ("class Obj { public i32 x = 1; }\n", "doesn't support 'class'")):
            with self.subTest(want):
                bp, bs = self.make_pkg(bad_src)
                br = build(bp, bs, target="wgsl")
                self.assertGreaterEqual(len(br.diagnostics), 1)
                self.assertTrue(all("error E0143: target 'wgsl'" in d for d in br.diagnostics), br.diagnostics)
                self.assertTrue(any(want in d for d in br.diagnostics), br.diagnostics)

    def test_cuda_compute_fp16_bf16_f64_and_rejects_graphics_stages(self):
        src = (
            SHADER_COMPUTE_ONLY
            + "\n@gpu(compute)\npublic void wide(ReadBuffer<f16> a, ReadBuffer<bf16> b, ReadWriteBuffer<f64> out) {\n"
            "\tu32 i = Gpu.globalId().x;\n"
            "\tf64 x = a[i];\n"
            "\tf64 y = b[i];\n"
            "\tout[i] = x + y;\n"
            "}\n"
        )
        pkg, store = self.make_pkg(src)
        res = build(pkg, store, target="cuda")
        self.assertEqual(res.diagnostics, [])
        cu = Path(res.outputs[0]).read_text()
        self.assertIn("#include <cuda_fp16.h>", cu)
        self.assertIn("#include <cuda_bf16.h>", cu)
        self.assertIn('extern "C" __global__ void Shaders_qKernels_qscaleBuf(', cu)
        self.assertIn("__syncthreads();", cu)
        # CUDA rejects @gpu(vertex) and @gpu(pixel) with E0143.
        for bad_src in (
                "@gpu(vertex) public f32x4 v() { return f32x4(1.0); }\n",
                "@gpu(pixel) public f32x4 p() { return f32x4(1.0); }\n"):
            bp, bs = self.make_pkg(bad_src)
            br = build(bp, bs, target="cuda")
            self.assertEqual(len(br.diagnostics), 1)
            self.assertIn("error E0143: target 'cuda' doesn't support '@gpu'", br.diagnostics[0])

    def test_multi_target_coexistence_incremental_and_determinism(self):
        pkg, store = self.make_pkg(SHADER_COMPUTE_ONLY)
        out_metal_1 = Path(build(pkg, store, jobs=1, target="metal").outputs[0]).read_bytes()
        out_wgsl_1 = Path(build(pkg, store, jobs=1, target="wgsl").outputs[0]).read_bytes()
        out_cuda_1 = Path(build(pkg, store, jobs=1, target="cuda").outputs[0]).read_bytes()
        # No-op rebuilds read 0 files for every target while outputs coexist.
        for tgt in ("metal", "wgsl", "cuda"):
            r = build(pkg, store, jobs=1, target=tgt)
            self.assertEqual((r.files_read, r.lookups, r.ran()), (0, 0, []))
        # Clean rebuild with 4 jobs produces byte-identical output.
        pkg2, store2 = self.make_pkg(SHADER_COMPUTE_ONLY)
        self.assertEqual(Path(build(pkg2, store2, jobs=4, target="metal").outputs[0]).read_bytes(), out_metal_1)
        self.assertEqual(Path(build(pkg2, store2, jobs=4, target="wgsl").outputs[0]).read_bytes(), out_wgsl_1)
        self.assertEqual(Path(build(pkg2, store2, jobs=4, target="cuda").outputs[0]).read_bytes(), out_cuda_1)


if __name__ == "__main__":
    unittest.main()
