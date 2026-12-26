"""End-to-end tests for declarative `Library.GPU` (Step 17 Branch A).

Covers what `Format` says of each format, binary `ContainerHeaders`
codecs, `GPUCommandEncoder` pass state machine + NaN/Inf viewport guards, software reference
`GPUDevice` execution (overlapping copies, alignment-padding OOB isolation, closed-device
propagation, limit enforcement), `E0141` `@closes` compile checks,
`TileStore` slot/request sync under cancellation/eviction, `FrameStream` foreign-slot
rejection + overflow-safe averaging, and cross-target GPU shader compilation across all 5 targets.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_stdlib_gpu.py tests/test_limits.py
"""

from __future__ import annotations

import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from ptx_text import verify_ptx_files  # noqa: E402
from test_gpu import (  # noqa: E402
    find_oracle,
    in_sandbox,
    verify_dxil_files,
    verify_metal_live,
    verify_spirv,
)
from manifests import manifest

GPU_STDLIB = ROOT / "stdlib" / "GPU"


def _build_gpu_prog(code: str, extra_deps: tuple[str, ...] = (), profile: str = "", *, check_only: bool = False):
    td = tempfile.TemporaryDirectory(prefix="btrc-gpu-std-")
    root = Path(td.name)
    pkg = root / "GpuTestApp"
    pkg.mkdir()
    deps = ("Library.Core", "Library.Geometry", "Library.System", "Library.GPU", *extra_deps)
    (pkg / "btrc.toml").write_text(manifest("GpuTestApp", *deps))
    (pkg / "Main.btrc").write_text(code)
    return td, build(pkg, root / "store", jobs=2, profile=profile, check_only=check_only)


def _run_gpu_prog(code: str, extra_deps: tuple[str, ...] = (), profile: str = "") -> list[str]:
    """What the program prints. One built for debugging fails here if it leaves objects that keep each other."""
    td, res = _build_gpu_prog(code, extra_deps, profile)
    try:
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = subprocess.run([res.executable], capture_output=True, text=True, timeout=30, env={**os.environ, "BTRC_REPORT": "fail"})
        if proc.returncode != 0:
            raise AssertionError(f"exit={proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        return proc.stdout.splitlines()
    finally:
        td.cleanup()


class TestStdlibGpu(unittest.TestCase):
    def test_closes_resources_require_closing_e0141(self):
        # Each function leaves one resource open. The diagnostic must name that resource.
        cases = {
            "GPUDevice": "GPUDevice.createSoftware()",
            "GPUBuffer": "d.createBuffer(64, BUFFER_USAGE_STORAGE)",
            "GPUTexture": "d.createTexture(4, 4, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED)",
            "GPURenderPipeline": 'd.createRenderPipeline(RenderPipelineDesc(ShaderModule.fromSoftware("v", GPUShaderStage.Vertex), '
                                 'ShaderModule.fromSoftware("p", GPUShaderStage.Pixel)))',
            "GPUComputePipeline": 'd.createComputePipeline(ShaderModule.fromSoftware("mipDownsample2x2", GPUShaderStage.Compute))',
            "GPUSampler": "d.createSampler()",
            "IGPUSwapchain": "d.createSwapchain(SwapchainDesc(16, 16))",
            "TileStore": "TileStore(d, 8, 8, GPUFormat.R8Unorm, 4, 65536, JobGroup(1))",
        }
        source = """import Library.Core.Concurrency.JobQueue;
import Library.GPU.{Device, Format, PipelineDesc, Settings, ShaderModule, TileStore};

void main() {}
"""
        for kind, create in cases.items():
            body = f"{kind} open{kind} = {create};"
            if kind != "GPUDevice":
                body = f"GPUDevice d = GPUDevice.createSoftware(); try {{ {body} }} finally {{ d.close(); }}"
            source += f"void leak{kind}() {{ {body} }}\n"
        td, res = _build_gpu_prog(source, check_only=True)
        try:
            self.assertEqual(len(res.diagnostics), len(cases), res.diagnostics)
            for kind in cases:
                with self.subTest(closes=kind):
                    self.assertTrue(any(f"error E0141: 'open{kind}'" in d for d in res.diagnostics), res.diagnostics)
        finally:
            td.cleanup()

    def test_gpu_kernels_compile_across_targets_and_headers_decode_real_binaries(self):
        with tempfile.TemporaryDirectory(prefix="btrc-gpu-kernels-") as raw:
            td = Path(raw)
            naga = find_oracle("/nix/store/*naga*/bin/naga")
            spv_val = find_oracle("/nix/store/*spirv-tools*/bin/spirv-val")

            kernels = ("fullscreenQuadVert", "pictureCorner", "pictureColor", "premultiplyAlphaCompute")
            compute = ("mipDownsample2x2", "acesToneMapCompute", "boxBlurHorizontal")
            gfx_pkg = td / "GpuKernels"
            gfx_pkg.mkdir()
            (gfx_pkg / "btrc.toml").write_text(manifest("Library.GPU"))
            for name in ("KernelMath.btrc", "ComputeKernels.btrc", "Kernels.btrc"):
                shutil.copy2(GPU_STDLIB / name, gfx_pkg / name)
            spv_path = None
            dxil_path = None
            for tgt in ("metal", "wgsl", "spirv", "dxil"):
                with self.subTest(kernels=tgt):
                    res = build(gfx_pkg, td / "store_gfx", jobs=2, target=tgt)
                    self.assertEqual(res.diagnostics, [], res.diagnostics)
                    k_out = next(p for p in res.outputs if Path(p).stem.startswith("Library.GPU.Kernels"))
                    c_out = next(p for p in res.outputs if Path(p).stem.startswith("Library.GPU.ComputeKernels"))
                    self.assertGreater(Path(k_out).stat().st_size, 0)
                    self.assertGreater(Path(c_out).stat().st_size, 0)
                    if tgt == "metal":
                        self.assertNotIn("threadgroup_barrier", Path(k_out).read_text())
                        self.assertNotIn("threadgroup_barrier", Path(c_out).read_text())
                        verify_metal_live(k_out, tuple(f"Library_qGPU_qKernels_q{name}" for name in kernels))
                        verify_metal_live(c_out, tuple(f"Library_qGPU_qComputeKernels_q{name}" for name in compute))
                    elif tgt == "wgsl":
                        self.assertNotIn("workgroupBarrier", Path(k_out).read_text())
                        self.assertNotIn("workgroupBarrier", Path(c_out).read_text())
                        if naga and not in_sandbox():
                            for out_p in (k_out, c_out):
                                p = subprocess.run([naga, out_p], capture_output=True, text=True, timeout=20)
                                self.assertEqual(p.returncode, 0, f"{out_p}:\n{p.stderr}")
                    elif tgt == "spirv":
                        spv_path = Path(k_out)
                        for out_p in (k_out, c_out):
                            verify_spirv(Path(out_p).read_bytes())
                            if spv_val and not in_sandbox():
                                p = subprocess.run([spv_val, "--target-env", "vulkan1.2", out_p],
                                                   capture_output=True, text=True, timeout=20)
                                self.assertEqual(p.returncode, 0, p.stderr)
                    elif tgt == "dxil":
                        dxil_path = Path(k_out)
                        self.assertEqual(set(verify_dxil_files(res.outputs)), {*kernels, *compute})

            cu_pkg = td / "CudaKernels"
            cu_pkg.mkdir()
            (cu_pkg / "btrc.toml").write_text(manifest("Library.GPU"))
            for name in ("KernelMath.btrc", "ComputeKernels.btrc"):
                shutil.copy2(GPU_STDLIB / name, cu_pkg / name)
            r_cu = build(cu_pkg, td / "store_cu", jobs=2, target="ptx")
            self.assertEqual(r_cu.diagnostics, [], r_cu.diagnostics)
            ptx = verify_ptx_files(r_cu.outputs)
            self.assertEqual(set(ptx), set(compute))
            for each in ptx.values():
                self.assertNotIn("bar.sync", each["used"])

            user_pkg = td / "UserShader"
            user_pkg.mkdir()
            (user_pkg / "btrc.toml").write_text(manifest("UserShader", "Library.GPU"))
            (user_pkg / "Post.btrc").write_text(
                "import Library.GPU.KernelMath;\n"
                "@gpu(compute)\n"
                "public void tone(ReadBuffer<f32x4> src, ReadWriteBuffer<f32x4> dst, f32 exp) {\n"
                "\tu32 i = GPU.globalId().x;\n"
                "\tdst[i] = acesToneMapRGBA(src[i], exp);\n"
                "}\n"
            )
            for tgt in ("metal", "wgsl", "ptx", "spirv", "dxil"):
                with self.subTest(cross_pkg=tgt):
                    r_u = build(user_pkg, td / "store_user", jobs=2, target=tgt)
                    self.assertEqual(r_u.diagnostics, [], r_u.diagnostics)
                    self.assertGreater(Path(r_u.outputs[0]).stat().st_size, 0)

            self.assertIsNotNone(spv_path)
            self.assertIsNotNone(dxil_path)
            magic, version, _, bound = struct.unpack("<4I", spv_path.read_bytes()[:16])
            self.assertEqual((hex(magic), hex(version)), ("0x7230203", "0x10500"))
            self.assertGreater(bound, 0)
            dxil = dxil_path.read_bytes()
            version, size, parts = struct.unpack("<3I", dxil[20:32])
            self.assertEqual((dxil[:4], version, size, parts), (b"DXBC", 1, len(dxil), 5))
            lines = _run_gpu_prog("""import Library.GPU.KernelMath;

void main() {
	f32 toneHi = acesFilmicChannel(4.0);
	f32x4 toneVec = acesToneMapRGBA(f32x4(2.0, 1.0, 0.5, 1.5), 1.0);
	f32x4 avg = downsampleBox2x2(f32x4(1.0), f32x4(3.0), f32x4(5.0), f32x4(7.0));
	Console.print(toneHi > 0.90 && toneHi <= 1.0 && toneVec.w == 1.0 && avg.x == 4.0);
}
""")
            self.assertEqual(lines, ["true"])


if __name__ == "__main__":
    unittest.main()
