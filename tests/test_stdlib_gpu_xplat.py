"""Cross-platform `Library.GPU` backend compilation, C11 syntax verification, and dispatch tests."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import build  # noqa: E402

LANGUAGE = ROOT / "spec"
STDLIB_GPU = ROOT / "stdlib" / "GPU"


def _make_gpu_app(tmp: Path, name: str, main_src: str) -> Path:
    pkg = (tmp / name).resolve()
    pkg.mkdir(parents=True, exist_ok=True)
    rel_core = os.path.relpath((ROOT / "stdlib" / "Core").resolve(), pkg)
    rel_sys = os.path.relpath((ROOT / "stdlib" / "System").resolve(), pkg)
    rel_gpu = os.path.relpath(STDLIB_GPU.resolve(), pkg)
    (pkg / "package.btrd").write_text(
        f"package {name};\n"
        f'@path("{rel_core}") dependency Library.Core;\n'
        f'@path("{rel_sys}") dependency Library.System;\n'
        f'@path("{rel_gpu}") dependency Library.GPU;\n'
    )
    (pkg / "Main.btrc").write_text(main_src)
    return pkg


WEBGPU_EXERCISE_SRC = """import Library.GPU.Backend;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.GPU.PipelineDesc;
import Library.GPU.PipelineState;
import Library.GPU.RenderPassDesc;
import Library.GPU.ShaderModule;
import Library.GPU.WebGpuBackend;
import Library.GPU.WebGpuSwapchain;

void main() {
\tGpuBackendKind nat = GpuDevice.nativeBackendKind();
\tbool hasWeb = GpuDevice.isBackendAvailable(GpuBackendKind.WebGPU);
\tbool hasSw = GpuDevice.isBackendAvailable(GpuBackendKind.Software);
\tGpuDevice dev = GpuDevice.createNative();
\tGpuBuffer? vbuf = null;
\tGpuBuffer? ibuf = null;
\tGpuBuffer? ubuf = null;
\tGpuTexture? colorTex = null;
\tGpuTexture? sampledMipTex = null;
\tGpuTexture? float32MipTex = null;
\tGpuTexture? depthTex = null;
\tGpuSampler? samp = null;
\tGpuRenderPipeline? rp = null;
\tGpuComputePipeline? cp = null;
\tIGpuSwapchain? sc = null;
\ttry {
\t\tvbuf = dev.createBuffer(256, BUFFER_USAGE_VERTEX | BUFFER_USAGE_COPY_DST, 256, "vb");
\t\tibuf = dev.createBuffer(64, BUFFER_USAGE_INDEX | BUFFER_USAGE_COPY_DST, 256, "ib");
\t\tubuf = dev.createBuffer(256, BUFFER_USAGE_UNIFORM | BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_DST, 256, "ub");
\t\tMemoryRange<u8> payload = MemoryRange.allocate<u8>(16);
\t\tpayload.fill(7);
\t\tvbuf.writeBytes(0, payload);
\t\tcolorTex = dev.createTexture(64, 64, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_COPY_SRC, 3, 1, "rt");
\t\tsampledMipTex = dev.createTexture(63, 47, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_COPY_DST, 3, 1, "npot-mip");
\t\tfloat32MipTex = dev.createTexture(32, 32, GpuFormat.R32Float, TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_COPY_DST, 3, 1, "r32f-mip");
\t\tdepthTex = dev.createTexture(64, 64, GpuFormat.D24PlusStencil8, TEXTURE_USAGE_RENDER_TARGET, 1, 1, "ds");
\t\tsamp = dev.createSampler(GpuFilterMode.Linear, GpuFilterMode.Linear, GpuFilterMode.Linear, GpuAddressMode.ClampToEdge, GpuAddressMode.ClampToEdge, GpuAddressMode.ClampToEdge, 4, null);
\t\tShaderModule vs = ShaderModule.fromWgsl("vs_main", GpuShaderStage.Vertex, "@vertex fn vs_main() -> @builtin(position) vec4<f32> { return vec4<f32>(0.0); }");
\t\tShaderModule fs = ShaderModule.fromWgsl("fs_main", GpuShaderStage.Pixel, "@fragment fn fs_main() -> @location(0) vec4<f32> { return vec4<f32>(1.0); }");
\t\tShaderModule cs = ShaderModule.fromWgsl("cs_main", GpuShaderStage.Compute, "@compute @workgroup_size(64) fn cs_main() {}", 64, 1, 1);
\t\tRenderPipelineDesc rpDesc = RenderPipelineDesc.create(
\t\t\t"web-pipe",
\t\t\tvs,
\t\t\tfs,
\t\t\t[VertexBufferLayoutDesc(0, 16, VertexStepMode.PerVertex, 1)],
\t\t\t[VertexAttributeDesc(0, 0, 0, VertexFormat.Float4)],
\t\t\t[ColorTargetState(GpuFormat.RGBA8Unorm, true, GpuBlendFactor.SrcAlpha, GpuBlendFactor.OneMinusSrcAlpha, GpuBlendOp.Add, GpuBlendFactor.One, GpuBlendFactor.OneMinusSrcAlpha, GpuBlendOp.Add, COLOR_WRITE_ALL)],
\t\t\tDepthStencilState(GpuFormat.D24PlusStencil8, GpuCompareOp.Less, true, StencilFaceState(), StencilFaceState(), STENCIL_MASK_ALL, STENCIL_MASK_ALL, 0.0, 0.0, 0.0),
\t\t\tGpuTopology.TriangleList,
\t\t\tGpuCullMode.Back,
\t\t\tFrontFaceWinding.CounterClockwise,
\t\t\t1,
\t\t\t0,
\t\t\t[ShaderSpecConstant.fromU32(0, 4, "COUNT")]
\t\t);
\t\trp = dev.createRenderPipelineFromDesc(rpDesc);
\t\tcp = dev.createComputePipelineFromShader(cs, "web-cs", [ShaderSpecConstant.fromBool(1, true, "ENABLED")]);
\t\tsc = dev.createSwapchain(SwapchainDesc(64, 64, 120, GpuFormat.BGRA8Unorm, 3, GpuPresentMode.Fifo, GpuColorSpace.Srgb), 0);
\t\tSwapchainFrame? frame = sc.acquireNextDrawable(0, 1000);
\t\tGpuCommandEncoder enc = dev.createCommandEncoder("frame0");
\t\tenc.beginRenderPassWithDesc(RenderPassDesc([ColorAttachmentDesc(colorTex.id)], DepthStencilAttachmentDesc(depthTex.id)));
\t\tenc.setRenderPipeline(rp.id);
\t\tenc.bindBuffer(0, ubuf.id, 0);
\t\tenc.bindTexture(0, colorTex.id);
\t\tenc.bindSampler(0, samp.id);
\t\tenc.setPushConstants(1, SHADER_STAGE_ALL_GRAPHICS, payload);
\t\tenc.setVertexBuffer(0, vbuf.id, 0);
\t\tenc.setIndexBuffer(ibuf.id, 0, true);
\t\tenc.setViewport(0.0, 0.0, 64.0, 64.0, 0.0, 1.0);
\t\tenc.setScissor(0, 0, 64, 64);
\t\tenc.setBlendColor(1.0, 1.0, 1.0, 1.0);
\t\tenc.setStencilReference(1, 1);
\t\tenc.setDepthBias(0.0, 0.0, 0.0);
\t\tenc.draw(3, 1, 0, 0);
\t\tenc.drawIndexed(3, 1, 0, 0, 0);
\t\tenc.endRenderPass();
\t\tenc.beginComputePass();
\t\tenc.setComputePipeline(cp.id);
\t\tenc.bindBuffer(0, ubuf.id, 0);
\t\tenc.dispatch(2, 1, 1);
\t\tenc.endComputePass();
\t\tenc.generateMipmaps(colorTex.id);
\t\tenc.generateMipmaps(sampledMipTex.id);
\t\tenc.textureBarrier(colorTex.id, GpuResourceState.RenderTarget, GpuResourceState.ShaderRead);
\t\tenc.bufferBarrier(ubuf.id, GpuResourceState.ShaderWrite, GpuResourceState.ShaderRead);
\t\tGpuCommandBuffer cmd = enc.finish();
\t\ti64 ticket = frame != null ? dev.queue.submitAndPresent(cmd, sc, frame, 2000) : dev.queue.submit(cmd);
\t\tdev.queue.waitFor(ticket);
\t} finally {
\t\tif (sc != null) { sc.close(); }
\t\tif (cp != null) { cp.close(); }
\t\tif (rp != null) { rp.close(); }
\t\tif (samp != null) { samp.close(); }
\t\tif (depthTex != null) { depthTex.close(); }
\t\tif (float32MipTex != null) { float32MipTex.close(); }
\t\tif (sampledMipTex != null) { sampledMipTex.close(); }
\t\tif (colorTex != null) { colorTex.close(); }
\t\tif (ubuf != null) { ubuf.close(); }
\t\tif (ibuf != null) { ibuf.close(); }
\t\tif (vbuf != null) { vbuf.close(); }
\t\tdev.close();
\t}
\tif (nat == GpuBackendKind.WebGPU && hasWeb && hasSw) {
\t\tConsole.print("webgpu-ok");
\t}
}
"""


class GpuXplatTests(unittest.TestCase):
    def test_webgpu_backend_full_c11_compile_and_link(self):
        """Full WebGPU backend + RawWebGpu WebIDL compiles cleanly and passes strict ISO C11 `-pedantic-errors`."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            pkg = _make_gpu_app(tmp, "WebGpuCheck", WEBGPU_EXERCISE_SRC)
            res = build.build(pkg, tmp / "store", jobs=4, language=LANGUAGE, target="web")
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertTrue(res.outputs, "expected emitted C11 outputs for target=web")
            cc = build.executable_on_path("cc") or build.executable_on_path("clang")
            self.assertIsNotNone(cc, "C compiler required for strict C11 verification")
            checked = 0
            for c_file in res.outputs:
                if any(tok in c_file for tok in ("RawWebGpu", "WebGpu", "NativeBackend", "Library.GPU.Device", "WebGpuCheck")):
                    proc = subprocess.run(
                        [cc, "-std=c11", "-pedantic-errors", "-fsyntax-only", c_file],
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    self.assertEqual(proc.returncode, 0, f"{c_file}:\n{proc.stderr}")
                    checked += 1
            self.assertGreaterEqual(checked, 6, f"expected >= 6 checked WebGPU C files, got {checked}")

    def test_cross_target_check_only_gpu_dispatch(self):
        """`Library.GPU` and `GpuDevice.createNative()` compile cleanly across host-available targets."""
        src = (
            "import Library.GPU.Device;\n"
            "import Library.GPU.PipelineState;\n"
            "void main() {\n"
            "\tGpuBackendKind k = GpuDevice.nativeBackendKind();\n"
            "\tbool sw = GpuDevice.isBackendAvailable(GpuBackendKind.Software);\n"
            "\tGpuDevice d = GpuDevice.createSoftware();\n"
            "\td.close();\n"
            "\tif (sw && k != GpuBackendKind.Software) { Console.print(\"hw\"); }\n"
            "}\n"
        )
        targets = ["windows", "web"]
        if sys.platform == "darwin" and os.environ.get("SDKROOT"):
            targets.extend(["macos", "ios", "ipados"])
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            pkg = _make_gpu_app(tmp, "GpuAllTargets", src)
            for tgt in targets:
                with self.subTest(target=tgt):
                    res = build.build(pkg, tmp / f"store_{tgt}", jobs=4, language=LANGUAGE, target=tgt, check_only=True)
                    self.assertEqual(res.diagnostics, [], f"{tgt}: {res.diagnostics}")

    @unittest.skipUnless(sys.platform == "darwin" and bool(os.environ.get("SDKROOT")), "macOS SDK required")
    def test_macos_live_native_dispatch_selects_metal(self):
        """On macOS, `GpuDevice.createNative()` selects live Apple Metal and `createForBackend(Software)` selects Software."""
        src = (
            "import Library.GPU.Device;\n"
            "import Library.GPU.PipelineDesc;\n"
            "import Library.GPU.PipelineState;\n"
            "import Library.GPU.RenderPassDesc;\n"
            "import Library.GPU.TilePyramid;\n"
            "void main() {\n"
            "\tGpuBackendKind nat = GpuDevice.nativeBackendKind();\n"
            "\tbool hasMetal = GpuDevice.isBackendAvailable(GpuBackendKind.Metal);\n"
            "\tbool hasWeb = GpuDevice.isBackendAvailable(GpuBackendKind.WebGPU);\n"
            "\tbool hasSw = GpuDevice.isBackendAvailable(GpuBackendKind.Software);\n"
            "\tGpuDevice hw = GpuDevice.createNative();\n"
            "\tGpuBackendKind hwKind = hw.backend.kind;\n"
            "\tbool hwIsSw = hw.adapterInfo.isSoftware;\n"
            "\thw.close();\n"
            "\tGpuDevice sw = GpuDevice.createForBackend(GpuBackendKind.Software);\n"
            "\tGpuBackendKind swKind = sw.backend.kind;\n"
            "\tsw.close();\n"
            "\tbool valEq = (GpuLimits() == GpuLimits())\n"
            "\t\t&& (TileKey(2, 3, 4, 1) == TileKey(2, 3, 4, 1))\n"
            "\t\t&& (TileKey(2, 3, 4, 1) != TileKey(2, 3, 5, 1))\n"
            "\t\t&& (ColorAttachmentDesc(1) == ColorAttachmentDesc(1))\n"
            "\t\t&& (VertexAttributeDesc(0, 0, 0, VertexFormat.Float4) == VertexAttributeDesc(0, 0, 0, VertexFormat.Float4))\n"
            "\t\t&& (StencilFaceState() == StencilFaceState());\n"
            "\tbool badClearRejected = false;\n"
            "\ttry {\n"
            "\t\tColorAttachmentDesc bad = ColorAttachmentDesc(1, GpuLoadOp.Clear, GpuStoreOp.Store, f32(Math.nan()));\n"
            "\t\tvalEq = valEq && bad.textureId == 1;\n"
            "\t} catch (InvalidArgumentError ignored) {\n"
            "\t\tbadClearRejected = true;\n"
            "\t}\n"
            "\tConsole.print(f\"{nat == GpuBackendKind.Metal},{hasMetal},{hasWeb},{hasSw},{hwKind == GpuBackendKind.Metal},{hwIsSw},{swKind == GpuBackendKind.Software},{valEq},{badClearRejected}\");\n"
            "}\n"
        )
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            pkg = _make_gpu_app(tmp, "GpuMacDispatch", src)
            res = build.build(pkg, tmp / "store", jobs=4, language=LANGUAGE)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertIsNotNone(res.executable)
            env = {**os.environ, "BTRC_GUI_BACKGROUND": "1"}
            proc = subprocess.run([str(res.executable)], capture_output=True, text=True, timeout=30, env=env)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout.strip(), "true,true,false,true,true,false,true,true,true")

    def test_gpu_stdlib_hygiene_and_line_caps(self):
        """Every hand-written file under `stdlib/GPU/` stays `<= 900` LOC with zero `snprintf`/`sscanf` or closed-enum `default:`."""
        for path in sorted(STDLIB_GPU.rglob("*")):
            if not path.is_file() or path.name.startswith("."):
                continue
            text = path.read_text()
            lines = text.splitlines()
            self.assertLessEqual(len(lines), 900, f"{path.name} has {len(lines)} lines (> 900)")
            for idx, ln in enumerate(lines, 1):
                self.assertLessEqual(len(ln), 1000, f"{path.name}:{idx} exceeds 1000 chars")
            if path.suffix == ".btrc":
                self.assertNotIn("snprintf", text, f"{path.name} must not use snprintf")
                self.assertNotIn("sscanf", text, f"{path.name} must not use sscanf")
                self.assertIsNone(re.search(r"^\s*default\s*:", text, re.MULTILINE), f"{path.name} has closed-enum default:")


if __name__ == "__main__":
    unittest.main()
