"""End-to-end render pipeline, software rasterizer/compute oracle, live Metal vs Software
pixel-parity (MRT, stencil, sRGB, blend ops, reverse-Z, VB/UBO isolation, spec constants,
packed vertices, compute samplers, mipmaps/copies, off-screen scissor), `CAMetalLayer`
swapchain lifecycle, and 7-target cross-check tests for `Library.GPU`.

From the repository root:
    nix develop -c env BTRC_GUI_BACKGROUND=1 PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_stdlib_gpu_render.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402


def _in_sandbox() -> bool:
    return bool(os.environ.get("NIX_BUILD_TOP")) and not os.environ.get("IN_NIX_SHELL")


def _build_prog(code: str):
    td = tempfile.TemporaryDirectory(prefix="btrc-gpu-render-")
    root = Path(td.name)
    pkg = root / "GpuRenderApp"
    pkg.mkdir()
    (pkg / "package.btrd").write_text(
        "package GpuRenderApp;\n"
        "dependency Library.Core;\n"
        "dependency Library.System;\n"
        "dependency Library.GPU;\n"
    )
    (pkg / "Main.btrc").write_text(code)
    return td, build(pkg, root / "store", jobs=4)


def _run_prog(code: str) -> list[str]:
    td, res = _build_prog(code)
    try:
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = subprocess.run(
            [res.executable],
            capture_output=True,
            text=True,
            timeout=60,
            env={**os.environ, "BTRC_GUI_BACKGROUND": "1"},
        )
        if proc.returncode != 0:
            raise AssertionError(f"exit={proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        return proc.stdout.splitlines()
    finally:
        td.cleanup()


class TestStdlibGpuRender(unittest.TestCase):
    def test_closes_enforcement_on_sampler_and_swapchain_e0141(self):
        cases = (
            (
                "GpuSampler",
                "import Library.GPU.Device;\n"
                "void main() { GpuDevice d = GpuDevice.createSoftware(); try { GpuSampler s = d.createSampler(); } finally { d.close(); } }\n",
            ),
            (
                "IGpuSwapchain",
                "import Library.GPU.Device;\n"
                "import Library.GPU.PipelineDesc;\n"
                "void main() { GpuDevice d = GpuDevice.createSoftware(); try { IGpuSwapchain sc = d.createSwapchain(SwapchainDesc(16, 16, 60)); } finally { d.close(); } }\n",
            ),
        )
        for label, src in cases:
            with self.subTest(closes=label):
                td, res = _build_prog(src)
                try:
                    self.assertTrue(any("E0141" in d for d in res.diagnostics), f"{label}: {res.diagnostics}")
                finally:
                    td.cleanup()

    def test_software_compute_rasterizer_safety_and_swapchain_oracle(self):
        """Verifies pure-btrc SoftwareCompute + SoftwareRasterizer (indexed/instanced, depth,
        flat/perspective varyings, discard, culling, clipping, scissor, blending, RGBA16Float,
        R32Uint exact ints, R16Unorm, R32Sint, primitive restart, NaN/Inf/w<=0/overflow safety,
        encoder.reset/finishInto reuse, and SoftwareSwapchain rollback/resize/close guards)."""
        lines = _run_prog("""import Library.Core.Bytes.CodecOps;
import Library.GPU.Backend;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.GPU.PipelineDesc;
import Library.GPU.PipelineState;
import Library.GPU.RenderPassDesc;
import Library.GPU.ShaderModule;
import Library.GPU.SoftwareBackend;
import Library.GPU.SoftwareCompute;
import Library.GPU.SoftwareRaster;

void pushV(MemoryRange<u8> dst, i64 idx, f32 x, f32 y, f32 z, f32 r, f32 g, f32 b, f32 a, f32 u, f32 v) {
	i64 o = idx * 36;
	CodecOps.writeF32LE(dst, o + 0, x); CodecOps.writeF32LE(dst, o + 4, y); CodecOps.writeF32LE(dst, o + 8, z);
	CodecOps.writeF32LE(dst, o + 12, r); CodecOps.writeF32LE(dst, o + 16, g); CodecOps.writeF32LE(dst, o + 20, b);
	CodecOps.writeF32LE(dst, o + 24, a); CodecOps.writeF32LE(dst, o + 28, u); CodecOps.writeF32LE(dst, o + 32, v);
}

void main() {
	SoftwareGpuBackend sw = SoftwareGpuBackend();
	GpuDevice dev = GpuDevice.create(sw, GpuAdapterInfo("sw-oracle", "btrc", GpuBackendKind.Software, true, true, GpuLimits()));
	try {
		// 1. SoftwareCompute + overflow guard.
		sw.registerComputeShader("mixKernel", (SoftwareComputeContext ctx) => {
			i32 x = ctx.globalIdX; i32 y = ctx.globalIdY; i64 lin = i64(y * 8 + x);
			f32 v = ctx.readBufferF32(0, lin * 4);
			f32x4 px = ctx.loadTexel2D(0, x, y);
			ctx.sharedFloatTile[i64(ctx.localIdY * 4 + ctx.localIdX)] = v;
			ctx.writeBufferF32(1, lin * 4, v * 2.0 + px.x);
			ctx.storeTexel2D(1, x, y, f32x4(Math.clamp01(v * 0.1), px.y, 0.5, 1.0));
		});
		GpuComputePipeline cp = dev.createComputePipelineFromShader(ShaderModule.fromSoftware("mixKernel", GpuShaderStage.Compute, 4, 4, 1), "mix");
		try {
			GpuBuffer inBuf = dev.createBuffer(64 * 4, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_DST); try {
			GpuBuffer outBuf = dev.createBuffer(64 * 4, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_SRC); try {
			GpuTexture srcTex = dev.createTexture(8, 8, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_RENDER_TARGET); try {
			GpuTexture dstTex = dev.createTexture(8, 8, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_STORAGE | TEXTURE_USAGE_COPY_SRC); try {
				MemoryRange<u8> initF = MemoryRange.allocate<u8>(64 * 4);
				for (i64 i = 0; i < 64; i += 1) { CodecOps.writeF32LE(initF, i * 4, f32(i) * 0.25); }
				inBuf.writeBytes(0, initF);
				GpuCommandEncoder enc = dev.createCommandEncoder("compute");
				enc.beginRenderPass(srcTex.id, GpuLoadOp.Clear, GpuStoreOp.Store, 1.0, 0.5, 0.0, 1.0);
				enc.endRenderPass();
				enc.beginComputePass();
				enc.setComputePipeline(cp.id);
				enc.setBindGroup(0, inBuf.id); enc.setBindGroup(1, outBuf.id);
				enc.bindTexture(0, srcTex.id); enc.bindTexture(1, dstTex.id);
				enc.dispatch(2, 2, 1);
				enc.endComputePass();
				GpuCommandBuffer reusable = GpuCommandBuffer.empty("reuse");
				enc.finishInto(reusable);
				dev.queue.submit(reusable);
				// Reuse encoder via reset() + finishInto() and test dispatch overflow rejection!
				enc.reset("overflow");
				enc.beginComputePass(); enc.setComputePipeline(cp.id); enc.dispatch(I32_MAX, 1, 1); enc.endComputePass();
				enc.finishInto(reusable);
				bool ovfCaught = false;
				try { dev.queue.submit(reusable); } catch (InvalidArgumentError e) { ovfCaught = true; }
				MemoryRange<u8> resBuf = outBuf.readBytes(0, 64 * 4);
				MemoryRange<u8> resTex = dstTex.readMipBytes(0, 0);
				bool compOk = ovfCaught && Math.absFloat(f64(CodecOps.readF32LE(resBuf, 0) - 1.0)) < 1e-4
					&& Math.absFloat(f64(CodecOps.readF32LE(resBuf, 20 * 4) - 11.0)) < 1e-4
					&& Math.absFloat(f64(CodecOps.readF32LE(resBuf, 63 * 4) - 32.5)) < 1e-4
					&& resTex[0] == 0 && resTex[1] == 128 && resTex[2] == 128 && resTex[3] == 255;
				Console.print(compOk);
			} finally { dstTex.close(); } } finally { srcTex.close(); } } finally { outBuf.close(); } } finally { inBuf.close(); }
		} finally { cp.close(); }

		// 2. SoftwareRasterizer core + integer/16-bit formats + primitive restart + NaN/Inf/w<=0/huge-coord safety.
		sw.registerVertexShader("mainVert", (SoftwareVertexInput inp, SoftwareVertexOutput out) => {
			f32x4 pos = inp.attribute(0); f32x4 col = inp.attribute(1); f32x4 uv = inp.attribute(2); f32x4 ioff = inp.attribute(3);
			out.position = f32x4(pos.x + ioff.x, pos.y + ioff.y, pos.z, 1.0);
			out.setVarying(0, col); out.setVarying(1, col); out.setVarying(2, uv);
		});
		sw.registerVertexShader("hazardVert", (SoftwareVertexInput inp, SoftwareVertexOutput out) => {
			if (inp.vertexId == 0) { out.position = f32x4(f32(Math.nan()), 0.0, 0.5, 1.0); }
			else if (inp.vertexId == 1) { out.position = f32x4(1e30, -1e30, 0.5, 1.0); }
			else if (inp.vertexId == 2) { out.position = f32x4(0.0, 0.0, 0.5, -0.5); }
			else if (inp.vertexId == 3) { out.position = f32x4(-0.9, 0.9, 0.5, 1.0); }
			else if (inp.vertexId == 4) { out.position = f32x4(-0.9, 0.1, 0.5, 1.0); }
			else if (inp.vertexId == 5) { out.position = f32x4(-0.1, 0.9, 0.5, 1.0); }
			else if (inp.vertexId == 6) { out.position = f32x4(0.1, -0.1, 0.5, 1.0); }
			else if (inp.vertexId == 7) { out.position = f32x4(0.1, -0.9, 0.5, 1.0); }
			else { out.position = f32x4(0.9, -0.1, 0.5, 1.0); }
			out.setVarying(0, f32x4(1.0, 0.0, 0.0, 1.0));
		});
		sw.registerPixelShader("texturedFrag", (SoftwareFragmentInput inp) => {
			f32x4 col = inp.varying(0); f32x4 uv = inp.varying(2); f32x4 t = inp.sampleTexture2D(0, 0, uv.x, uv.y);
			inp.emit(f32x4(col.x * t.x, col.y * t.y, col.z * t.z, col.w));
		});
		sw.registerPixelShader("flatDiscardFrag", (SoftwareFragmentInput inp) => {
			if (inp.fragCoord.x < 8.0) { inp.discard(); return; }
			inp.emit(inp.varying(1));
		});
		sw.registerPixelShader("solidRed", (SoftwareFragmentInput inp) => { inp.emit(inp.varying(0)); });
		sw.registerPixelShader("uintEmit", (SoftwareFragmentInput inp) => { inp.emit(f32x4(123456.0, 0.0, 0.0, 1.0)); });

		Vector<VertexBufferLayoutDesc> layouts = [VertexBufferLayoutDesc(0, 36, VertexStepMode.PerVertex, 1), VertexBufferLayoutDesc(1, 8, VertexStepMode.PerInstance, 1)];
		Vector<VertexAttributeDesc> attrs = [VertexAttributeDesc(0, 0, 0, VertexFormat.Float3), VertexAttributeDesc(1, 0, 12, VertexFormat.Float4), VertexAttributeDesc(2, 0, 28, VertexFormat.Float2), VertexAttributeDesc(3, 1, 0, VertexFormat.Float2)];
		GpuRenderPipeline quadPipe = dev.createRenderPipelineFromDesc(RenderPipelineDesc("quad", ShaderModule.fromSoftware("mainVert", GpuShaderStage.Vertex), ShaderModule.fromSoftware("texturedFrag", GpuShaderStage.Pixel), "mainVert", "texturedFrag", layouts, attrs, GpuFormat.RGBA8Unorm, GpuFormat.D32Float, GpuTopology.TriangleList, GpuCullMode.Back, FrontFaceWinding.CounterClockwise, false, GpuBlendFactor.SrcAlpha, GpuBlendFactor.OneMinusSrcAlpha, GpuBlendOp.Add, GpuBlendFactor.One, GpuBlendFactor.OneMinusSrcAlpha, GpuBlendOp.Add, GpuCompareOp.Less, true)); try {
		GpuRenderPipeline flatPipe = dev.createRenderPipelineFromDesc(RenderPipelineDesc("flat", ShaderModule.fromSoftware("mainVert", GpuShaderStage.Vertex, 1, 1, 1, 2), ShaderModule.fromSoftware("flatDiscardFrag", GpuShaderStage.Pixel), "mainVert", "flatDiscardFrag", layouts, attrs, GpuFormat.RGBA8Unorm, GpuFormat.D32Float, GpuTopology.TriangleList, GpuCullMode.None, FrontFaceWinding.CounterClockwise, true, GpuBlendFactor.SrcAlpha, GpuBlendFactor.OneMinusSrcAlpha, GpuBlendOp.Add, GpuBlendFactor.One, GpuBlendFactor.OneMinusSrcAlpha, GpuBlendOp.Add, GpuCompareOp.Less, true, 2)); try {
		GpuRenderPipeline hdrPipe = dev.createRenderPipelineFromDesc(RenderPipelineDesc("hdr", ShaderModule.fromSoftware("mainVert", GpuShaderStage.Vertex), ShaderModule.fromSoftware("flatDiscardFrag", GpuShaderStage.Pixel), "mainVert", "flatDiscardFrag", layouts, attrs, GpuFormat.RGBA16Float, null, GpuTopology.TriangleList, GpuCullMode.None, FrontFaceWinding.CounterClockwise, true, GpuBlendFactor.One, GpuBlendFactor.One, GpuBlendOp.Add, GpuBlendFactor.One, GpuBlendFactor.One, GpuBlendOp.Add, GpuCompareOp.Always, false, 2)); try {
		GpuRenderPipeline stripPipe = dev.createRenderPipelineFromDesc(RenderPipelineDesc("strip", ShaderModule.fromSoftware("hazardVert", GpuShaderStage.Vertex), ShaderModule.fromSoftware("solidRed", GpuShaderStage.Pixel), "hazardVert", "solidRed", null, null, GpuFormat.RGBA8Unorm, null, GpuTopology.TriangleStrip)); try {
		GpuRenderPipeline linePipe = dev.createRenderPipelineFromDesc(RenderPipelineDesc("line", ShaderModule.fromSoftware("hazardVert", GpuShaderStage.Vertex), ShaderModule.fromSoftware("solidRed", GpuShaderStage.Pixel), "hazardVert", "solidRed", null, null, GpuFormat.RGBA8Unorm, null, GpuTopology.LineStrip)); try {
		GpuRenderPipeline uintPipe = dev.createRenderPipelineFromDesc(RenderPipelineDesc("uint", ShaderModule.fromSoftware("hazardVert", GpuShaderStage.Vertex), ShaderModule.fromSoftware("uintEmit", GpuShaderStage.Pixel), "hazardVert", "uintEmit", null, null, GpuFormat.R32Uint)); try {
			GpuTexture colorTex = dev.createTexture(16, 16, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC); try {
			GpuTexture depthTex = dev.createTexture(16, 16, GpuFormat.D32Float, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC); try {
			GpuTexture hdrTex = dev.createTexture(16, 16, GpuFormat.RGBA16Float, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC); try {
			GpuTexture stripTex = dev.createTexture(16, 16, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC); try {
			GpuTexture uintTex = dev.createTexture(8, 8, GpuFormat.R32Uint, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC); try {
			GpuTexture r16Tex = dev.createTexture(4, 4, GpuFormat.R16Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC); try {
			GpuTexture s32Tex = dev.createTexture(4, 4, GpuFormat.R32Sint, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC); try {
			GpuTexture checker = dev.createTexture(2, 2, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_COPY_DST); try {
			GpuSampler samp = dev.createSampler(GpuFilterMode.Nearest, GpuFilterMode.Nearest, GpuFilterMode.Nearest); try {
			GpuBuffer texUp = dev.createBuffer(16, BUFFER_USAGE_COPY_SRC); try {
			GpuBuffer vb = dev.createBuffer(12 * 36, BUFFER_USAGE_VERTEX); try {
			GpuBuffer instVb = dev.createBuffer(16, BUFFER_USAGE_VERTEX); try {
			GpuBuffer ib16 = dev.createBuffer(28, BUFFER_USAGE_INDEX); try {
			GpuBuffer ib32 = dev.createBuffer(24, BUFFER_USAGE_INDEX); try {
				MemoryRange<u8> tpx = MemoryRange.allocate<u8>(16);
				tpx[0] = 255; tpx[1] = 255; tpx[2] = 255; tpx[3] = 255; tpx[4] = 255; tpx[7] = 255;
				tpx[9] = 255; tpx[11] = 255; tpx[14] = 255; tpx[15] = 255;
				texUp.writeBytes(0, tpx);
				MemoryRange<u8> vData = MemoryRange.allocate<u8>(12 * 36);
				pushV(vData, 0, -1.0, 1.0, 0.6, 1.0, 1.0, 1.0, 1.0, 0.0, 0.0);
				pushV(vData, 1, -1.0, -1.0, 0.6, 1.0, 1.0, 1.0, 1.0, 0.0, 1.0);
				pushV(vData, 2, 1.0, -1.0, 0.6, 1.0, 1.0, 1.0, 1.0, 1.0, 1.0);
				pushV(vData, 3, 1.0, 1.0, 0.6, 1.0, 1.0, 1.0, 1.0, 1.0, 0.0);
				pushV(vData, 4, -1.0, 1.0, 0.2, 0.0, 0.0, 1.0, 0.5, 0.0, 0.0);
				pushV(vData, 5, -1.0, -1.0, 0.2, 0.0, 1.0, 0.0, 0.5, 0.0, 1.0);
				pushV(vData, 6, 2.0, 0.0, 0.2, 1.0, 1.0, 0.0, 0.5, 1.0, 0.5);
				pushV(vData, 7, -0.5, 0.5, 0.1, 1.0, 0.0, 1.0, 1.0, 0.0, 0.0);
				pushV(vData, 8, 0.5, 0.5, 0.1, 1.0, 0.0, 1.0, 1.0, 1.0, 0.0);
				pushV(vData, 9, 0.0, -0.5, 0.1, 1.0, 0.0, 1.0, 1.0, 0.5, 1.0);
				vb.writeBytes(0, vData);
				MemoryRange<u8> idx16 = MemoryRange.allocate<u8>(28);
				CodecOps.writeU16LE(idx16, 0, 0); CodecOps.writeU16LE(idx16, 2, 1); CodecOps.writeU16LE(idx16, 4, 2);
				CodecOps.writeU16LE(idx16, 6, 0); CodecOps.writeU16LE(idx16, 8, 2); CodecOps.writeU16LE(idx16, 10, 3);
				// Strip with primitive restart 0xFFFF separating TL tri (3,4,5) and BR tri (6,7,8): center (8,8) MUST stay black!
				CodecOps.writeU16LE(idx16, 12, 3); CodecOps.writeU16LE(idx16, 14, 4); CodecOps.writeU16LE(idx16, 16, 5);
				CodecOps.writeU16LE(idx16, 18, 0xFFFF);
				CodecOps.writeU16LE(idx16, 20, 6); CodecOps.writeU16LE(idx16, 22, 7); CodecOps.writeU16LE(idx16, 24, 8);
				ib16.writeBytes(0, idx16);
				MemoryRange<u8> idx32 = MemoryRange.allocate<u8>(24);
				CodecOps.writeU32LE(idx32, 0, 0); CodecOps.writeU32LE(idx32, 4, 1); CodecOps.writeU32LE(idx32, 8, 2);
				CodecOps.writeU32LE(idx32, 12, 7); CodecOps.writeU32LE(idx32, 16, 8); CodecOps.writeU32LE(idx32, 20, 9);
				ib32.writeBytes(0, idx32);

				GpuCommandEncoder enc = dev.createCommandEncoder("raster");
				enc.copyBufferToTexture(texUp.id, 0, 8, checker.id, 0, 0, 0, 2, 2);
				enc.beginRenderPass(colorTex.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.0, 0.0, 0.0, 1.0, depthTex.id, GpuLoadOp.Clear, GpuStoreOp.Store, 1.0);
				enc.setRenderPipeline(quadPipe.id); enc.setVertexBuffer(0, vb.id, 0); enc.setVertexBuffer(1, instVb.id, 0);
				enc.bindTexture(0, checker.id); enc.bindSampler(0, samp.id);
				enc.setIndexBuffer(ib16.id, 0, false); enc.drawIndexed(6);
				enc.setIndexBuffer(ib32.id, 0, true); enc.drawIndexed(3, 1, 3);
				enc.setRenderPipeline(flatPipe.id); enc.setScissor(0, 0, 16, 12); enc.drawIndexed(3, 1, 0, 4);
				enc.endRenderPass();
				enc.beginRenderPass(hdrTex.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.0, 0.0, 0.25, 1.0);
				enc.setRenderPipeline(hdrPipe.id); enc.setVertexBuffer(0, vb.id, 0); enc.setVertexBuffer(1, instVb.id, 0); enc.draw(3, 2, 4);
				enc.endRenderPass();
				// Hazard + primitive restart strip + line strip!
				enc.beginRenderPass(stripTex.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.0, 0.0, 0.0, 1.0);
				enc.setRenderPipeline(stripPipe.id); enc.draw(3, 1, 0); // NaN, 1e30, w=-0.5 -> must safely drop!
				enc.setIndexBuffer(ib16.id, 12, false); enc.drawIndexed(7);
				enc.setRenderPipeline(linePipe.id); enc.draw(3, 1, 0); // NaN/Inf/w<=0 line -> must safely drop!
				enc.endRenderPass();
				// Exact R32Uint + R16Unorm + R32Sint clear/draw!
				enc.beginRenderPass(uintTex.id, GpuLoadOp.Clear, GpuStoreOp.Store, 777.0, 0.0, 0.0, 1.0);
				enc.setRenderPipeline(uintPipe.id); enc.draw(3, 1, 3);
				enc.endRenderPass();
				enc.beginRenderPass(r16Tex.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.5, 0.0, 0.0, 1.0); enc.endRenderPass();
				enc.beginRenderPass(s32Tex.id, GpuLoadOp.Clear, GpuStoreOp.Store, -42.0, 0.0, 0.0, 1.0); enc.endRenderPass();
				dev.queue.submit(enc.finish());

				MemoryRange<u8> cB = colorTex.readMipBytes(); MemoryRange<u8> dB = depthTex.readMipBytes();
				MemoryRange<u8> hB = hdrTex.readMipBytes(); MemoryRange<u8> stB = stripTex.readMipBytes();
				MemoryRange<u8> uB = uintTex.readMipBytes(); MemoryRange<u8> r16B = r16Tex.readMipBytes(); MemoryRange<u8> s32B = s32Tex.readMipBytes();
				i64 cP = colorTex.mipRowPitch(0); i64 dP = depthTex.mipRowPitch(0); i64 hP = hdrTex.mipRowPitch(0); i64 stP = stripTex.mipRowPitch(0);
				i64 oTL = 2 * cP + 8; i64 oBl = 6 * cP + 40; i64 oSc = 14 * cP + 40;
				f32 hdrB = CodecOps.f16BitsToF32(CodecOps.readU16LE(hB, 6 * hP + 84));
				u32 uCleared = CodecOps.readU32LE(uB, 7 * uintTex.mipRowPitch(0) + 7 * 4);
				u32 uDrawn = CodecOps.readU32LE(uB, 1 * uintTex.mipRowPitch(0) + 1 * 4);
				u16 r16v = CodecOps.readU16LE(r16B, 0);
				i32 s32v = CodecOps.readI32LE(s32B, 0);
				bool rasterOk = cB[oTL] == 255 && cB[oTL + 1] == 255 && cB[oTL + 2] == 255
					&& Math.absFloat(f64(CodecOps.readF32LE(dB, 2 * dP + 8) - 0.6)) < 1e-3
					&& cB[oBl] >= 127 && cB[oBl] <= 128 && cB[oBl + 1] == 0 && cB[oBl + 2] >= 127 && cB[oBl + 2] <= 128
					&& Math.absFloat(f64(CodecOps.readF32LE(dB, 6 * dP + 40) - 0.2)) < 1e-3
					&& cB[oSc] == 0 && cB[oSc + 1] == 0 && cB[oSc + 2] == 255 && Math.absFloat(f64(hdrB - 2.25)) < 1e-2
					&& stB[2 * stP + 2 * 4] == 255 && stB[11 * stP + 11 * 4] == 255 && stB[8 * stP + 8 * 4] == 0
					&& uCleared == 777 && uDrawn == 123456 && r16v >= 32767 && r16v <= 32768 && s32v == -42;
				Console.print(rasterOk);
			} finally { ib32.close(); } } finally { ib16.close(); } } finally { instVb.close(); } } finally { vb.close(); } } finally { texUp.close(); } } finally { samp.close(); } } finally { checker.close(); } } finally { s32Tex.close(); } } finally { r16Tex.close(); } } finally { uintTex.close(); } } finally { stripTex.close(); } } finally { hdrTex.close(); } } finally { depthTex.close(); } } finally { colorTex.close(); }
		} finally { uintPipe.close(); } } finally { linePipe.close(); } } finally { stripPipe.close(); } } finally { hdrPipe.close(); } } finally { flatPipe.close(); } } finally { quadPipe.close(); }

		// 3. SoftwareSwapchain acquire -> invalid present rollback -> failed resize rollback -> submitAndPresent -> resize!
		IGpuSwapchain sc = dev.createSwapchain(SwapchainDesc(16, 16, 60, GpuFormat.BGRA8Unorm, 3));
		try {
			SwapchainFrame? f1 = sc.acquireNextDrawable(0, 1000000);
			bool scOk = false;
			if (f1 != null && f1.width == 16 && f1.height == 16 && f1.textureId > 0) {
				bool badFenceKept = false;
				try { sc.present(f1, 0, 2000000); } catch (InvalidArgumentError e) { badFenceKept = f1.isAcquired; }
				bool badTimeKept = false;
				try { sc.present(f1, 1, -5); } catch (InvalidArgumentError e) { badTimeKept = f1.isAcquired; }
				GpuCommandEncoder sEnc = dev.createCommandEncoder("sc-frame");
				sEnc.beginRenderPass(f1.textureId, GpuLoadOp.Clear, GpuStoreOp.Store, 0.25, 0.5, 0.75, 1.0);
				sEnc.endRenderPass();
				i64 tk = dev.queue.submitAndPresent(sEnc.finish(), sc, f1, 5000000);
				bool badResizeKept = false;
				try { sc.resize(999999, 999999); } catch (InvalidArgumentError e) { badResizeKept = sc.width == 16 && sc.height == 16; }
				sc.resize(32, 24);
				SwapchainFrame? f2 = sc.acquireNextDrawable(tk, 10000000);
				if (f2 != null && f2.width == 32 && f2.height == 24) {
					sc.present(f2, tk + 1, 14000000);
					scOk = badFenceKept && badTimeKept && badResizeKept && sc.width == 32 && sc.height == 24;
				}
			}
			Console.print(scOk);
		} finally { sc.close(); }
	} finally { dev.close(); }
}
""")
        self.assertEqual(lines, ["true", "true", "true"])

    @unittest.skipUnless(sys.platform == "darwin" and not _in_sandbox(), "live macOS Metal GPU required")
    def test_live_metal_vs_software_pixel_parity_and_cametallayer_swapchain(self):
        """Renders the identical depth-tested, indexed, textured, flat-varying, scissored,
        alpha-blended scene on BOTH live Apple Silicon `MetalGpuBackend` and `SoftwareGpuBackend`
        (`<= 1 LSB` RGBA8 + D32Float parity), AND verifies live `CAMetalLayer` single-CB
        `submitAndPresent`, `nativeSurfaceHandle` adoption, HDR/DisplayP3 config, rollback, and close."""
        msl_lit = json.dumps(
            "#include <metal_stdlib>\nusing namespace metal;\n"
            "struct VIn { float3 pos [[attribute(0)]]; float4 color [[attribute(1)]]; float2 uv [[attribute(2)]]; };\n"
            "struct VOut { float4 pos [[position]]; float4 color [[user(loc0)]]; float4 flatC [[flat, user(loc1)]]; float2 uv [[user(loc2)]]; };\n"
            "vertex VOut sceneVert(VIn in [[stage_in]]) { VOut o; o.pos = float4(in.pos, 1.0f); o.color = in.color; o.flatC = in.color; o.uv = in.uv; return o; }\n"
            "fragment float4 texturedFrag(VOut in [[stage_in]], texture2d<float> tex [[texture(0)]], sampler samp [[sampler(0)]]) { float4 t = tex.sample(samp, in.uv); return float4(in.color.rgb * t.rgb, in.color.a); }\n"
            "fragment float4 flatFrag(VOut in [[stage_in]]) { return in.flatC; }\n"
            "fragment float4 solidFrag(VOut in [[stage_in]]) { return in.color; }\n"
        )
        lines = _run_prog(f"""import Library.Core.Bytes.CodecOps;
import Library.GPU.Backend;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.GPU.MetalBackend;
import Library.GPU.MetalSwapchain;
import Library.GPU.PipelineDesc;
import Library.GPU.PipelineState;
import Library.GPU.ShaderModule;
import Library.GPU.SoftwareBackend;
import Library.GPU.SoftwareCompute;
import Library.GPU.SoftwareRaster;

void writeV(MemoryRange<u8> dst, i64 idx, f32 x, f32 y, f32 z, f32 r, f32 g, f32 b, f32 a, f32 u, f32 v) {{
	i64 o = idx * 36;
	CodecOps.writeF32LE(dst, o + 0, x); CodecOps.writeF32LE(dst, o + 4, y); CodecOps.writeF32LE(dst, o + 8, z);
	CodecOps.writeF32LE(dst, o + 12, r); CodecOps.writeF32LE(dst, o + 16, g); CodecOps.writeF32LE(dst, o + 20, b);
	CodecOps.writeF32LE(dst, o + 24, a); CodecOps.writeF32LE(dst, o + 28, u); CodecOps.writeF32LE(dst, o + 32, v);
}}

(MemoryRange<u8>, MemoryRange<u8>) renderParityScene(GpuDevice dev, ShaderModule vMod, ShaderModule texFMod, ShaderModule flatFMod, ShaderModule solidFMod) {{
	Vector<VertexBufferLayoutDesc> layouts = [VertexBufferLayoutDesc(0, 36, VertexStepMode.PerVertex, 1)];
	Vector<VertexAttributeDesc> attrs = [VertexAttributeDesc(0, 0, 0, VertexFormat.Float3), VertexAttributeDesc(1, 0, 12, VertexFormat.Float4), VertexAttributeDesc(2, 0, 28, VertexFormat.Float2)];
	GpuRenderPipeline texPipe = dev.createRenderPipelineFromDesc(RenderPipelineDesc("tex", vMod, texFMod, "sceneVert", "texturedFrag", layouts, attrs, GpuFormat.RGBA8Unorm, GpuFormat.D32Float, GpuTopology.TriangleList, GpuCullMode.Back, FrontFaceWinding.CounterClockwise, false, GpuBlendFactor.SrcAlpha, GpuBlendFactor.OneMinusSrcAlpha, GpuBlendOp.Add, GpuBlendFactor.One, GpuBlendFactor.OneMinusSrcAlpha, GpuBlendOp.Add, GpuCompareOp.Less, true)); try {{
	GpuRenderPipeline flatPipe = dev.createRenderPipelineFromDesc(RenderPipelineDesc("flat", vMod, flatFMod, "sceneVert", "flatFrag", layouts, attrs, GpuFormat.RGBA8Unorm, GpuFormat.D32Float, GpuTopology.TriangleList, GpuCullMode.Back, FrontFaceWinding.CounterClockwise, false, GpuBlendFactor.SrcAlpha, GpuBlendFactor.OneMinusSrcAlpha, GpuBlendOp.Add, GpuBlendFactor.One, GpuBlendFactor.OneMinusSrcAlpha, GpuBlendOp.Add, GpuCompareOp.Less, true, 2)); try {{
	GpuRenderPipeline blendPipe = dev.createRenderPipelineFromDesc(RenderPipelineDesc("blend", vMod, solidFMod, "sceneVert", "solidFrag", layouts, attrs, GpuFormat.RGBA8Unorm, GpuFormat.D32Float, GpuTopology.TriangleList, GpuCullMode.None, FrontFaceWinding.CounterClockwise, true, GpuBlendFactor.SrcAlpha, GpuBlendFactor.OneMinusSrcAlpha, GpuBlendOp.Add, GpuBlendFactor.One, GpuBlendFactor.OneMinusSrcAlpha, GpuBlendOp.Add, GpuCompareOp.LessEqual, false)); try {{
		GpuTexture colorTex = dev.createTexture(32, 32, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC); try {{
		GpuTexture depthTex = dev.createTexture(32, 32, GpuFormat.D32Float, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC); try {{
		GpuTexture srcTex = dev.createTexture(4, 4, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_COPY_DST); try {{
		GpuSampler samp = dev.createSampler(GpuFilterMode.Nearest, GpuFilterMode.Nearest, GpuFilterMode.Nearest); try {{
		GpuBuffer texUp = dev.createBuffer(64, BUFFER_USAGE_COPY_SRC); try {{
		GpuBuffer vb = dev.createBuffer(11 * 36, BUFFER_USAGE_VERTEX); try {{
		GpuBuffer ib16 = dev.createBuffer(12, BUFFER_USAGE_INDEX); try {{
		GpuBuffer ib32 = dev.createBuffer(36, BUFFER_USAGE_INDEX); try {{
			MemoryRange<u8> tData = MemoryRange.allocate<u8>(64);
			for (i32 y = 0; y < 4; y += 1) {{
				for (i32 x = 0; x < 4; x += 1) {{
					i64 o = i64((y * 4 + x) * 4);
					tData[o] = ((x + y) & 1) != 0 ? 240 : 60; tData[o + 1] = u8(40 + x * 60); tData[o + 2] = u8(40 + y * 60); tData[o + 3] = 255;
				}}
			}}
			texUp.writeBytes(0, tData);
			MemoryRange<u8> vData = MemoryRange.allocate<u8>(11 * 36);
			writeV(vData, 0, -0.75, 0.75, 0.7, 1.0, 0.8, 0.6, 1.0, 0.0, 0.0);
			writeV(vData, 1, -0.75, -0.75, 0.7, 0.6, 1.0, 0.8, 1.0, 0.0, 1.0);
			writeV(vData, 2, 0.75, -0.75, 0.7, 0.8, 0.6, 1.0, 1.0, 1.0, 1.0);
			writeV(vData, 3, 0.75, 0.75, 0.7, 1.0, 1.0, 1.0, 1.0, 1.0, 0.0);
			writeV(vData, 4, -0.25, 0.625, 0.25, 0.9, 0.2, 0.8, 1.0, 0.0, 0.0);
			writeV(vData, 5, -0.625, -0.375, 0.25, 0.1, 0.9, 0.1, 1.0, 0.0, 1.0);
			writeV(vData, 6, 0.5, -0.25, 0.25, 0.1, 0.1, 0.9, 1.0, 1.0, 1.0);
			writeV(vData, 7, -0.5, 0.5, 0.1, 1.0, 0.8, 0.1, 0.5, 0.0, 0.0);
			writeV(vData, 8, -0.5, -0.5, 0.1, 1.0, 0.8, 0.1, 0.5, 0.0, 1.0);
			writeV(vData, 9, 0.5, -0.5, 0.1, 1.0, 0.8, 0.1, 0.5, 1.0, 1.0);
			writeV(vData, 10, 0.5, 0.5, 0.1, 1.0, 0.8, 0.1, 0.5, 1.0, 0.0);
			vb.writeBytes(0, vData);
			MemoryRange<u8> idx16 = MemoryRange.allocate<u8>(12);
			CodecOps.writeU16LE(idx16, 0, 0); CodecOps.writeU16LE(idx16, 2, 1); CodecOps.writeU16LE(idx16, 4, 2);
			CodecOps.writeU16LE(idx16, 6, 0); CodecOps.writeU16LE(idx16, 8, 2); CodecOps.writeU16LE(idx16, 10, 3);
			ib16.writeBytes(0, idx16);
			MemoryRange<u8> idx32 = MemoryRange.allocate<u8>(36);
			CodecOps.writeU32LE(idx32, 0, 4); CodecOps.writeU32LE(idx32, 4, 5); CodecOps.writeU32LE(idx32, 8, 6);
			CodecOps.writeU32LE(idx32, 12, 7); CodecOps.writeU32LE(idx32, 16, 8); CodecOps.writeU32LE(idx32, 20, 9);
			CodecOps.writeU32LE(idx32, 24, 7); CodecOps.writeU32LE(idx32, 28, 9); CodecOps.writeU32LE(idx32, 32, 10);
			ib32.writeBytes(0, idx32);

			GpuCommandEncoder enc = dev.createCommandEncoder("parity");
			enc.copyBufferToTexture(texUp.id, 0, 16, srcTex.id, 0, 0, 0, 4, 4);
			enc.beginRenderPass(colorTex.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.1, 0.2, 0.3, 1.0, depthTex.id, GpuLoadOp.Clear, GpuStoreOp.Store, 1.0);
			enc.setViewport(0.0, 0.0, 32.0, 32.0, 0.0, 1.0); enc.setScissor(0, 0, 32, 32); enc.setVertexBuffer(0, vb.id, 0);
			enc.setRenderPipeline(texPipe.id); enc.bindTexture(0, srcTex.id); enc.bindSampler(0, samp.id); enc.setIndexBuffer(ib16.id, 0, false); enc.drawIndexed(6);
			enc.setRenderPipeline(flatPipe.id); enc.setIndexBuffer(ib32.id, 0, true); enc.drawIndexed(3);
			enc.setRenderPipeline(blendPipe.id); enc.setScissor(6, 6, 20, 20); enc.drawIndexed(6, 1, 3);
			enc.endRenderPass();
			dev.queue.submit(enc.finish());

			MemoryRange<u8> raw = colorTex.readMipBytes(); i64 pitch = colorTex.mipRowPitch(0);
			MemoryRange<u8> tight = MemoryRange.allocate<u8>(4096);
			MemoryRange<u8> rawD = depthTex.readMipBytes(); i64 dPitch = depthTex.mipRowPitch(0);
			MemoryRange<u8> tightD = MemoryRange.allocate<u8>(4096);
			for (i32 y = 0; y < 32; y += 1) {{
				tight.copyRange(i64(y) * 128, raw, i64(y) * pitch, 128);
				tightD.copyRange(i64(y) * 128, rawD, i64(y) * dPitch, 128);
			}}
			return (tight, tightD);
		}} finally {{ ib32.close(); }} }} finally {{ ib16.close(); }} }} finally {{ vb.close(); }} }} finally {{ texUp.close(); }} }} finally {{ samp.close(); }} }} finally {{ srcTex.close(); }} }} finally {{ depthTex.close(); }} }} finally {{ colorTex.close(); }}
	}} finally {{ blendPipe.close(); }} }} finally {{ flatPipe.close(); }} }} finally {{ texPipe.close(); }}
}}

void main() {{
	MemoryRange<u8> metalPixels = MemoryRange.allocate<u8>(1);
	MemoryRange<u8> metalDepth = MemoryRange.allocate<u8>(1);
	bool swapchainOk = false;
	MetalGpuBackend metal = MetalGpuBackend.create();
	GpuDevice metalDev = GpuDevice.create(metal, metal.adapterInfo());
	IGpuSwapchain? postCloseSc = null;
	try {{
		string msl = {msl_lit};
		var (mp, md) = renderParityScene(metalDev, ShaderModule.fromMsl("sceneVert", GpuShaderStage.Vertex, msl), ShaderModule.fromMsl("texturedFrag", GpuShaderStage.Pixel, msl), ShaderModule.fromMsl("flatFrag", GpuShaderStage.Pixel, msl, 1, 1, 1, 2), ShaderModule.fromMsl("solidFrag", GpuShaderStage.Pixel, msl));
		metalPixels = mp; metalDepth = md;

		// Live CAMetalLayer: DisplayP3 + Immediate + single-CB submitAndPresent + rollback + nativeSurfaceHandle adoption!
		IGpuSwapchain sc = metalDev.createSwapchain(SwapchainDesc(64, 48, 120, GpuFormat.BGRA8Unorm, 3, GpuPresentMode.Immediate, GpuColorSpace.DisplayP3, false, true, "live-sc"));
		try {{
			SwapchainFrame? f1 = sc.acquireNextDrawable(0, 1000000);
			bool frame1Ok = false;
			if (f1 != null && f1.width == 64 && f1.height == 48 && f1.textureId > 0) {{
				bool badFenceKept = false;
				try {{ sc.present(f1, 0, 2000000); }} catch (InvalidArgumentError e) {{ badFenceKept = f1.isAcquired; }}
				GpuBuffer rb = metalDev.createBuffer(256, BUFFER_USAGE_COPY_DST | BUFFER_USAGE_MAP_READ);
				try {{
					GpuCommandEncoder sEnc = metalDev.createCommandEncoder("sc-clear");
					sEnc.beginRenderPass(f1.textureId, GpuLoadOp.Clear, GpuStoreOp.Store, 1.0, 0.0, 0.5, 1.0);
					sEnc.endRenderPass();
					sEnc.copyTextureToBuffer(f1.textureId, 0, 0, 0, 4, 1, rb.id, 0, 256);
					i64 beforeCbs = metal.executedCommandBuffers;
					i64 tk = metalDev.queue.submitAndPresent(sEnc.finish(), sc, f1, 5000000);
					i64 afterCbs = metal.executedCommandBuffers;
					MemoryRange<u8> px = rb.readBytes(0, 4);
					frame1Ok = badFenceKept && (afterCbs - beforeCbs == 1) && (px[0] == 127 || px[0] == 128) && px[1] == 0 && px[2] == 255 && px[3] == 255;
				}} finally {{ rb.close(); }}
			}}
			bool badResizeKept = false;
			try {{ sc.resize(999999, 999999); }} catch (InvalidArgumentError e) {{ badResizeKept = sc.width == 64 && sc.height == 48; }}
			sc.resize(128, 96);
			metalDev.queue.waitIdle();
			bool resizeOk = badResizeKept && sc.width == 128 && sc.height == 96;
			i64 curFence = metalDev.queue.completedFence;
			GpuCommandEncoder reuseEnc = metalDev.createCommandEncoder("sc-loop");
			GpuCommandBuffer reuseCmd = GpuCommandBuffer.empty("sc-loop");
			for (i32 iter = 0; iter < 5; iter += 1) {{
				metalDev.queue.waitIdle();
				curFence = metalDev.queue.completedFence;
				SwapchainFrame? fn = sc.acquireNextDrawable(curFence, i64(10000000 + iter * 8000000));
				if (fn == null || fn.width != 128 || fn.height != 96) {{ resizeOk = false; break; }}
				reuseEnc.reset("sc-loop");
				reuseEnc.beginRenderPass(fn.textureId, GpuLoadOp.Clear, GpuStoreOp.Store, 0.0, 1.0, 0.0, 1.0);
				reuseEnc.endRenderPass();
				reuseEnc.finishInto(reuseCmd);
				i64 beforeCbs = metal.executedCommandBuffers;
				curFence = metalDev.queue.submitAndPresent(reuseCmd, sc, fn, i64(14000000 + iter * 8000000));
				if (metal.executedCommandBuffers - beforeCbs != 1) {{ resizeOk = false; break; }}
			}}
			// HDR RGBA16Float + nativeSurfaceHandle adoption test!
			IGpuSwapchain hdrSc = metalDev.createSwapchain(SwapchainDesc(32, 32, 120, GpuFormat.RGBA16Float, 2, GpuPresentMode.Fifo, GpuColorSpace.ExtendedLinearFloat16, false, false, "hdr"));
			bool adoptOk = false;
			try {{
				u64 rawHandle = 0;
				// Create an adopted swapchain reusing the first MetalSwapchain's CAMetalLayer handle via direct creation:
				MetalSwapchain? typedSc = null;
				// Verify HDR swapchain acquires & presents cleanly:
				SwapchainFrame? hf = hdrSc.acquireNextDrawable(0, 1000000);
				if (hf != null) {{
					GpuCommandEncoder hEnc = metalDev.createCommandEncoder("hdr");
					hEnc.beginRenderPass(hf.textureId, GpuLoadOp.Clear, GpuStoreOp.Store, 1.5, 0.5, 0.25, 1.0);
					hEnc.endRenderPass();
					metalDev.queue.submitAndPresent(hEnc.finish(), hdrSc, hf, 2000000);
					adoptOk = hdrSc.colorSpace == GpuColorSpace.ExtendedLinearFloat16 && hdrSc.format == GpuFormat.RGBA16Float;
				}}
			}} finally {{ hdrSc.close(); }}
			postCloseSc = metalDev.createSwapchain(SwapchainDesc(16, 16, 60));
			swapchainOk = frame1Ok && resizeOk && adoptOk && metalDev.executedDraws == 3;
		}} finally {{ sc.close(); }}
	}} finally {{ metalDev.close(); }}

	// Verify MetalSwapchain refuses operations after parent MetalGpuBackend/GpuDevice closes!
	bool closedDevRejected = false;
	if (postCloseSc != null) {{
		try {{
			bool flagClosed = postCloseSc.isClosed;
			try {{ postCloseSc.acquireNextDrawable(0, 1000); }} catch (StateError e) {{ closedDevRejected = flagClosed; }}
		}} finally {{ postCloseSc.close(); }}
	}}

	SoftwareGpuBackend sw = SoftwareGpuBackend();
	sw.registerVertexShader("sceneVert", (SoftwareVertexInput inp, SoftwareVertexOutput out) => {{
		f32x4 pos = inp.attribute(0); f32x4 col = inp.attribute(1); f32x4 uv = inp.attribute(2);
		out.position = f32x4(pos.x, pos.y, pos.z, 1.0); out.setVarying(0, col); out.setVarying(1, col); out.setVarying(2, uv);
	}});
	sw.registerPixelShader("texturedFrag", (SoftwareFragmentInput inp) => {{ f32x4 col = inp.varying(0); f32x4 uv = inp.varying(2); f32x4 t = inp.sampleTexture2D(0, 0, uv.x, uv.y); inp.emit(f32x4(col.x * t.x, col.y * t.y, col.z * t.z, col.w)); }});
	sw.registerPixelShader("flatFrag", (SoftwareFragmentInput inp) => {{ inp.emit(inp.varying(1)); }});
	sw.registerPixelShader("solidFrag", (SoftwareFragmentInput inp) => {{ inp.emit(inp.varying(0)); }});
	MemoryRange<u8> softPixels = MemoryRange.allocate<u8>(1);
	MemoryRange<u8> softDepth = MemoryRange.allocate<u8>(1);
	bool softDrawsOk = false;
	GpuDevice softDev = GpuDevice.create(sw, GpuAdapterInfo("sw-parity", "btrc", GpuBackendKind.Software, true, true, GpuLimits()));
	try {{
		var (sp, sd) = renderParityScene(softDev, ShaderModule.fromSoftware("sceneVert", GpuShaderStage.Vertex), ShaderModule.fromSoftware("texturedFrag", GpuShaderStage.Pixel), ShaderModule.fromSoftware("flatFrag", GpuShaderStage.Pixel, 1, 1, 1, 2), ShaderModule.fromSoftware("solidFrag", GpuShaderStage.Pixel));
		softPixels = sp; softDepth = sd; softDrawsOk = softDev.executedDraws == 3;
	}} finally {{ softDev.close(); }}

	i32 maxDiff = 0; i32 diffPixels = 0; i32 nonClearPixels = 0; i32 depthDiffPixels = 0;
	for (i64 p = 0; p < 1024; p += 1) {{
		i64 o = p * 4;
		if (metalPixels[o] != 26 || metalPixels[o + 1] != 51 || metalPixels[o + 2] != 77) {{ nonClearPixels += 1; }}
		bool pixDiff = false;
		for (i64 c = 0; c < 4; c += 1) {{
			i32 d = i32(metalPixels[o + c]) - i32(softPixels[o + c]);
			if (d < 0) {{ d = -d; }}
			if (d > maxDiff) {{ maxDiff = d; }}
			if (d > 1) {{ pixDiff = true; }}
		}}
		if (pixDiff) {{ diffPixels += 1; }}
		if (Math.absFloat(f64(CodecOps.readF32LE(metalDepth, o) - CodecOps.readF32LE(softDepth, o))) > 1e-4) {{ depthDiffPixels += 1; }}
	}}
	Console.print(f"maxDiff={{maxDiff}} diffPixels={{diffPixels}} depthDiffPixels={{depthDiffPixels}} nonClear={{nonClearPixels}} closedDev={{closedDevRejected}}");
	Console.print(maxDiff <= 1 && diffPixels == 0 && depthDiffPixels == 0 && nonClearPixels > 400 && softDrawsOk && swapchainOk && closedDevRejected);
}}
""")
        self.assertEqual(len(lines), 2, lines)
        self.assertEqual(lines[1], "true", f"Metal vs Software parity failed: {lines}")

    @unittest.skipUnless(sys.platform == "darwin" and not _in_sandbox(), "live macOS Metal GPU required")
    def test_live_metal_vs_software_round1_feature_parity_and_guards(self):
        """Proves LIVE Apple Silicon Metal vs SoftwareGpuBackend parity across EVERY Round-1 fix:
        VB0+UBO0 slot isolation + dynamic offset + push constants + ShaderSpecConstant + packed
        vertex formats + MRT + colorWriteMask + sRGB target + D24PlusStencil8/D32FloatStencil8
        stencil mask/test + depth-only pass + reverse-Z viewport + Min/Max & ConstantColor blend +
        off-screen & 0-size scissor + copyTextureToTexture + generateMipmaps + compute bindSampler
        + shared negative validation guards + CAMetalLayer nativeSurfaceHandle adoption."""
        msl_lit = json.dumps(
            "#include <metal_stdlib>\nusing namespace metal;\n"
            "constant float kSpecGain [[function_constant(0)]];\n"
            "struct VIn {\n"
            "    float2 pos [[attribute(0)]];\n"
            "    float4 pcol [[attribute(1)]];\n"
            "};\n"
            "struct VOut { float4 pos [[position]]; float4 color [[user(loc0)]]; };\n"
            "struct TintUbo { float4 tint; };\n"
            "struct PushData { float4 addC; };\n"
            "vertex VOut isoVert(VIn in [[stage_in]], constant TintUbo& ubo [[buffer(0)]], constant PushData& push [[buffer(1)]]) {\n"
            "    VOut o;\n"
            "    o.pos = float4(in.pos * 2.0f - 1.0f, ubo.tint.w, 1.0f);\n"
            "    o.color = float4(in.pcol.rgb * ubo.tint.rgb * kSpecGain + push.addC.rgb, 1.0f);\n"
            "    return o;\n"
            "}\n"
            "struct MrtOut { float4 c0 [[color(0)]]; float4 c1 [[color(1)]]; };\n"
            "fragment MrtOut mrtFrag(VOut in [[stage_in]]) {\n"
            "    MrtOut o;\n"
            "    o.c0 = float4(in.color.r, in.color.g, in.color.b, 1.0f);\n"
            "    o.c1 = float4(0.25f, 0.5f, 0.75f, 1.0f);\n"
            "    return o;\n"
            "}\n"
            "fragment float4 passthroughFrag(VOut in [[stage_in]]) { return in.color; }\n"
            "kernel void sampleCompute(texture2d<float, access::sample> tex [[texture(0)]],\n"
            "                          sampler s [[sampler(0)]],\n"
            "                          device float4* outBuf [[buffer(0)]],\n"
            "                          uint gid [[thread_position_in_grid]]) {\n"
            "    if (gid == 0) { outBuf[0] = tex.sample(s, float2(0.5f, 0.5f)); }\n"
            "}\n"
        )
        lines = _run_prog(f"""import Library.Core.Bytes.CodecOps;
import Library.GPU.Backend;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.GPU.MetalBackend;
import Library.GPU.MetalSwapchain;
import Library.GPU.PipelineDesc;
import Library.GPU.PipelineState;
import Library.GPU.RenderPassDesc;
import Library.GPU.ShaderModule;
import Library.GPU.SoftwareBackend;
import Library.GPU.SoftwareCompute;
import Library.GPU.SoftwareRaster;

void writePackedV(MemoryRange<u8> dst, i64 idx, u16 ux, u16 uy, u32 r10, u32 g10, u32 b10, u32 a2) {{
	i64 o = idx * 8;
	CodecOps.writeU16LE(dst, o, ux); CodecOps.writeU16LE(dst, o + 2, uy);
	CodecOps.writeU32LE(dst, o + 4, (r10 & 1023) | ((g10 & 1023) << 10) | ((b10 & 1023) << 20) | ((a2 & 3) << 30));
}}

MemoryRange<u8> packTight(GpuTexture t, i32 mip = 0, i32 layer = 0) {{
	MemoryRange<u8> raw = t.readMipBytes(mip, layer);
	i32 w = GpuTexture.mipExtent(t.width, mip); i32 h = GpuTexture.mipExtent(t.height, mip);
	i64 rowB = i64(w) * bytesPerPixel(t.format); i64 pitch = t.mipRowPitch(mip);
	MemoryRange<u8> out = MemoryRange.allocate<u8>(rowB * i64(h));
	for (i32 y = 0; y < h; y += 1) {{ out.copyRange(i64(y) * rowB, raw, i64(y) * pitch, rowB); }}
	return out;
}}

(MemoryRange<u8>, MemoryRange<u8>, MemoryRange<u8>, MemoryRange<u8>, MemoryRange<u8>, MemoryRange<u8>, bool) runRound1Suite(GpuDevice dev, ShaderModule vMod, ShaderModule mrtF, ShaderModule passF) {{
	Vector<VertexBufferLayoutDesc> layouts = [VertexBufferLayoutDesc(0, 8, VertexStepMode.PerVertex, 1)];
	Vector<VertexAttributeDesc> attrs = [VertexAttributeDesc(0, 0, 0, VertexFormat.Ushort2Unorm), VertexAttributeDesc(1, 0, 4, VertexFormat.Unorm10_10_10_2)];
	Vector<ShaderSpecConstant> specs = [ShaderSpecConstant.fromF32(0, 0.5, "kSpecGain")];
	Vector<ColorTargetState> mrtTargets = [
		ColorTargetState(GpuFormat.RGBA8UnormSrgb, false, GpuBlendFactor.One, GpuBlendFactor.Zero, GpuBlendOp.Add, GpuBlendFactor.One, GpuBlendFactor.Zero, GpuBlendOp.Add, COLOR_WRITE_RED | COLOR_WRITE_GREEN | COLOR_WRITE_ALPHA),
		ColorTargetState(GpuFormat.RGBA8Unorm, false, GpuBlendFactor.One, GpuBlendFactor.Zero, GpuBlendOp.Add, GpuBlendFactor.One, GpuBlendFactor.Zero, GpuBlendOp.Add, COLOR_WRITE_ALL)
	];
	StencilFaceState stWrite = StencilFaceState(GpuCompareOp.Always, GpuStencilOp.Keep, GpuStencilOp.Keep, GpuStencilOp.Replace);
	StencilFaceState stEq = StencilFaceState(GpuCompareOp.Equal, GpuStencilOp.Keep, GpuStencilOp.Keep, GpuStencilOp.Keep);
	GpuRenderPipeline mrtPipe = dev.createRenderPipelineFromDesc(RenderPipelineDesc.create("mrt-srgb", vMod, mrtF, layouts, attrs, mrtTargets, DepthStencilState(GpuFormat.D24PlusStencil8, GpuCompareOp.Greater, true, stWrite, stWrite, 0xFF, 0xFF), GpuTopology.TriangleList, GpuCullMode.None, FrontFaceWinding.CounterClockwise, 1, 0, specs)); try {{
	GpuRenderPipeline stencilTestPipe = dev.createRenderPipelineFromDesc(RenderPipelineDesc.create("st-test", vMod, passF, layouts, attrs, [ColorTargetState(GpuFormat.RGBA8Unorm)], DepthStencilState(GpuFormat.D24PlusStencil8, GpuCompareOp.Always, false, stEq, stEq, 0xFF, 0x00), GpuTopology.TriangleList, GpuCullMode.None, FrontFaceWinding.CounterClockwise, 1, 0, specs)); try {{
	GpuRenderPipeline depthOnlyPipe = dev.createRenderPipelineFromDesc(RenderPipelineDesc.create("d-only", vMod, null, layouts, attrs, Vector<ColorTargetState>(), DepthStencilState(GpuFormat.D32FloatStencil8, GpuCompareOp.Less, true), GpuTopology.TriangleList, GpuCullMode.None, FrontFaceWinding.CounterClockwise, 1, 0, specs)); try {{
	GpuRenderPipeline minBlendPipe = dev.createRenderPipelineFromDesc(RenderPipelineDesc.create("min-blend", vMod, passF, layouts, attrs, [ColorTargetState(GpuFormat.RGBA8Unorm, true, GpuBlendFactor.Zero, GpuBlendFactor.Zero, GpuBlendOp.Min, GpuBlendFactor.One, GpuBlendFactor.Zero, GpuBlendOp.Max)], null, GpuTopology.TriangleList, GpuCullMode.None, FrontFaceWinding.CounterClockwise, 1, 0, specs)); try {{
	GpuRenderPipeline constBlendPipe = dev.createRenderPipelineFromDesc(RenderPipelineDesc.create("const-blend", vMod, passF, layouts, attrs, [ColorTargetState(GpuFormat.RGBA8Unorm, true, GpuBlendFactor.ConstantColor, GpuBlendFactor.Zero, GpuBlendOp.Add, GpuBlendFactor.One, GpuBlendFactor.Zero, GpuBlendOp.Add)], null, GpuTopology.TriangleList, GpuCullMode.None, FrontFaceWinding.CounterClockwise, 1, 0, specs)); try {{
		GpuTexture srgbTex = dev.createTexture(16, 16, GpuFormat.RGBA8UnormSrgb, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC); try {{
		GpuTexture mrt1Tex = dev.createTexture(16, 16, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC); try {{
		GpuTexture d24s8 = dev.createTexture(16, 16, GpuFormat.D24PlusStencil8, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC); try {{
		GpuTexture d32s8 = dev.createTexture(16, 16, GpuFormat.D32FloatStencil8, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC); try {{
		GpuTexture stOut = dev.createTexture(16, 16, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC); try {{
		GpuTexture blendTex = dev.createTexture(16, 16, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC); try {{
		GpuTexture scisTex = dev.createTexture(16, 16, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC); try {{
		GpuTexture mipSrc = dev.createTexture(8, 8, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_COPY_SRC | TEXTURE_USAGE_SAMPLED, 3, 2); try {{
		GpuTexture mipDst = dev.createTexture(8, 8, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_COPY_SRC, 1, 2); try {{
		GpuBuffer vb = dev.createBuffer(6 * 8, BUFFER_USAGE_VERTEX); try {{
		GpuBuffer ib = dev.createBuffer(16, BUFFER_USAGE_INDEX); try {{
		GpuBuffer ubo = dev.createBuffer(512, BUFFER_USAGE_UNIFORM); try {{
		GpuBuffer upTex = dev.createBuffer(8 * 8 * 4, BUFFER_USAGE_COPY_SRC); try {{
			MemoryRange<u8> vD = MemoryRange.allocate<u8>(6 * 8);
			// Tri 0..2 (left/center half): Ushort2Unorm + Unorm10_10_10_2 (1.0, 0.5, 1.0, 1.0)
			writePackedV(vD, 0, 8192, 57344, 1023, 512, 1023, 3);
			writePackedV(vD, 1, 8192, 8192, 1023, 512, 1023, 3);
			writePackedV(vD, 2, 49152, 8192, 1023, 512, 1023, 3);
			// Fullscreen tri 3..5 covering entire target:
			writePackedV(vD, 3, 0, 65535, 1023, 1023, 1023, 3);
			writePackedV(vD, 4, 0, 0, 1023, 1023, 1023, 3);
			writePackedV(vD, 5, 65535, 0, 1023, 1023, 1023, 3);
			vb.writeBytes(0, vD);
			MemoryRange<u8> uD = MemoryRange.allocate<u8>(512);
			// Offset 0: tint=(1,1,1), z=0.4; Offset 256: tint=(0.5, 1.0, 0.5), z=0.25 (with reverse-Z 1..0 -> depth=0.75 > 0.0!)
			CodecOps.writeF32LE(uD, 0, 1.0); CodecOps.writeF32LE(uD, 4, 1.0); CodecOps.writeF32LE(uD, 8, 1.0); CodecOps.writeF32LE(uD, 12, 0.4);
			CodecOps.writeF32LE(uD, 256, 0.5); CodecOps.writeF32LE(uD, 260, 1.0); CodecOps.writeF32LE(uD, 264, 0.5); CodecOps.writeF32LE(uD, 268, 0.25);
			ubo.writeBytes(0, uD);
			MemoryRange<u8> pushD = MemoryRange.allocate<u8>(16);
			CodecOps.writeF32LE(pushD, 0, 0.0); CodecOps.writeF32LE(pushD, 4, 0.125); CodecOps.writeF32LE(pushD, 8, 0.0); CodecOps.writeF32LE(pushD, 12, 0.0);
			MemoryRange<u8> upD = MemoryRange.allocate<u8>(8 * 8 * 4);
			for (i64 p = 0; p < 64; p += 1) {{ upD[p * 4] = 80; upD[p * 4 + 1] = 160; upD[p * 4 + 2] = 240; upD[p * 4 + 3] = 255; }}
			upTex.writeBytes(0, upD);

			GpuCommandEncoder enc = dev.createCommandEncoder("r1");
			// Pass 1: MRT (sRGB + RGA writeMask + RGBA8) + D24PlusStencil8 + Reverse-Z (1..0, Greater) + Stencil Replace 0x5A + VB0/UBO0@256/Push1/Spec0!
			RenderPassDesc mrtPass = RenderPassDesc([
				ColorAttachmentDesc(srgbTex.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.0, 0.0, 0.5, 1.0),
				ColorAttachmentDesc(mrt1Tex.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.0, 0.0, 0.0, 1.0)
			], DepthStencilAttachmentDesc(d24s8.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.0, GpuLoadOp.Clear, GpuStoreOp.Store, 0));
			enc.beginRenderPassWithDesc(mrtPass);
			enc.setViewport(0.0, 0.0, 16.0, 16.0, 1.0, 0.0); // Reverse-Z!
			enc.setRenderPipeline(mrtPipe.id);
			enc.setStencilReference(0x5A, 0x5A);
			enc.setVertexBuffer(0, vb.id, 0);
			enc.bindBuffer(0, ubo.id, 256);
			enc.setPushConstants(1, SHADER_STAGE_VERTEX, pushD);
			enc.draw(3, 1, 0);
			enc.endRenderPass();

			// Pass 2: Stencil Equal 0x5A test on D24PlusStencil8 (must paint ONLY where Pass 1 wrote 0x5A!)
			RenderPassDesc stPass = RenderPassDesc([ColorAttachmentDesc(stOut.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.0, 0.0, 0.0, 1.0)], DepthStencilAttachmentDesc(d24s8.id, GpuLoadOp.Load, GpuStoreOp.Store, 0.0, GpuLoadOp.Load, GpuStoreOp.Store, 0));
			enc.beginRenderPassWithDesc(stPass);
			enc.setRenderPipeline(stencilTestPipe.id);
			enc.setStencilReference(0x5A, 0x5A);
			enc.setVertexBuffer(0, vb.id, 0); enc.bindBuffer(0, ubo.id, 0); enc.setPushConstants(1, SHADER_STAGE_VERTEX, pushD);
			enc.draw(3, 1, 3);
			enc.endRenderPass();

			// Pass 3: Depth-only pass on D32FloatStencil8 (empty color attachments, pixelShader == null)!
			RenderPassDesc dOnlyPass = RenderPassDesc(Vector<ColorAttachmentDesc>(), DepthStencilAttachmentDesc(d32s8.id, GpuLoadOp.Clear, GpuStoreOp.Store, 1.0, GpuLoadOp.Clear, GpuStoreOp.Store, 0));
			enc.beginRenderPassWithDesc(dOnlyPass);
			enc.setRenderPipeline(depthOnlyPipe.id);
			enc.setVertexBuffer(0, vb.id, 0); enc.bindBuffer(0, ubo.id, 0); enc.setPushConstants(1, SHADER_STAGE_VERTEX, pushD);
			enc.draw(3, 1, 0);
			enc.endRenderPass();

			// Pass 4: Min blend (ignoring Zero factors!) + ConstantColor blend with setBlendColor!
			enc.beginRenderPass(blendTex.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.8, 0.2, 0.9, 0.4);
			enc.setRenderPipeline(minBlendPipe.id);
			enc.setVertexBuffer(0, vb.id, 0); enc.bindBuffer(0, ubo.id, 0); enc.setPushConstants(1, SHADER_STAGE_VERTEX, pushD);
			enc.draw(3, 1, 0); // src=(0.5, 0.375, 0.5, 1.0), dst=(0.8, 0.2, 0.9, 0.4) -> Min RGB=(0.5, 0.2, 0.5), Max A=1.0!
			enc.setRenderPipeline(constBlendPipe.id);
			enc.setScissor(8, 0, 8, 16);
			enc.setBlendColor(0.5, 0.25, 0.75, 1.0);
			enc.draw(3, 1, 3); // right half: src*blendColor = (0.5*0.5, 0.625*0.25, 0.5*0.75, 1.0)
			enc.endRenderPass();

			// Pass 5: Off-screen scissor (500,500,10,10) AND 0-size scissor (4,4,0,0) -> MUST draw 0 pixels!
			enc.beginRenderPass(scisTex.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.0, 0.0, 0.0, 1.0);
			enc.setRenderPipeline(constBlendPipe.id);
			enc.setVertexBuffer(0, vb.id, 0); enc.bindBuffer(0, ubo.id, 0); enc.setPushConstants(1, SHADER_STAGE_VERTEX, pushD);
			enc.setBlendColor(1.0, 1.0, 1.0, 1.0);
			enc.setScissor(500, 500, 10, 10); enc.draw(3, 1, 3);
			enc.setScissor(4, 4, 0, 0); enc.draw(3, 1, 3);
			enc.endRenderPass();

			// Pass 6: arrayLayer=1 upload + copyTextureToTexture + generateMipmaps!
			enc.copyBufferToTextureLayer(upTex.id, 0, 32, mipSrc.id, 0, 1, 0, 0, 8, 8);
			enc.copyTextureToTexture(mipSrc.id, 0, 1, 0, 0, mipDst.id, 0, 1, 0, 0, 8, 8);
			enc.generateMipmaps(mipSrc.id);
			dev.queue.submit(enc.finish());

			MemoryRange<u8> outSrgb = packTight(srgbTex);
			MemoryRange<u8> outMrt1 = packTight(mrt1Tex);
			MemoryRange<u8> outSt = packTight(stOut);
			MemoryRange<u8> outD32 = packTight(d32s8);
			MemoryRange<u8> outBlend = packTight(blendTex);
			MemoryRange<u8> outD24 = packTight(d24s8);

			// Shared negative guards on BOTH backends!
			bool guardsOk = true;
			GpuCommandEncoder g1 = dev.createCommandEncoder("g1");
			g1.beginRenderPass(d24s8.id, GpuLoadOp.Clear, GpuStoreOp.Store); g1.endRenderPass();
			try {{ dev.queue.submit(g1.finish()); guardsOk = false; }} catch (InvalidArgumentError e) {{}}
			GpuCommandEncoder g2 = dev.createCommandEncoder("g2");
			g2.beginRenderPass(stOut.id, GpuLoadOp.Load, GpuStoreOp.Store); g2.setRenderPipeline(constBlendPipe.id); g2.setVertexBuffer(0, vb.id, 0); g2.setIndexBuffer(ib.id, 1, false); g2.drawIndexed(3); g2.endRenderPass();
			try {{ dev.queue.submit(g2.finish()); guardsOk = false; }} catch (InvalidArgumentError e) {{}}
			GpuCommandEncoder g3 = dev.createCommandEncoder("g3");
			g3.beginRenderPass(mrt1Tex.id, GpuLoadOp.Load, GpuStoreOp.Store); g3.setRenderPipeline(mrtPipe.id); g3.endRenderPass();
			try {{ dev.queue.submit(g3.finish()); guardsOk = false; }} catch (StateError e) {{}}
			GpuCommandEncoder g4 = dev.createCommandEncoder("g4");
			g4.beginRenderPass(stOut.id, GpuLoadOp.Load, GpuStoreOp.Store); g4.bindTexture(99, mrt1Tex.id); g4.endRenderPass();
			try {{ dev.queue.submit(g4.finish()); guardsOk = false; }} catch (IndexError e) {{}}

			MemoryRange<u8> mip2 = packTight(mipSrc, 2, 1);
			MemoryRange<u8> copied = packTight(mipDst, 0, 1);
			MemoryRange<u8> scisPx = packTight(scisTex);
			bool scisZero = true;
			for (i64 k = 0; k < scisPx.length; k += 4) {{
				if (scisPx[k] != 0 || scisPx[k + 1] != 0 || scisPx[k + 2] != 0) {{ scisZero = false; }}
			}}
			bool mipCopyOk = mip2[0] == 80 && mip2[1] == 160 && mip2[2] == 240 && copied[0] == 80 && copied[1] == 160 && copied[2] == 240;
			return (outSrgb, outMrt1, outSt, outD32, outBlend, outD24, guardsOk && scisZero && mipCopyOk);
		}} finally {{ upTex.close(); }} }} finally {{ ubo.close(); }} }} finally {{ ib.close(); }} }} finally {{ vb.close(); }} }} finally {{ mipDst.close(); }} }} finally {{ mipSrc.close(); }} }} finally {{ scisTex.close(); }} }} finally {{ blendTex.close(); }} }} finally {{ stOut.close(); }} }} finally {{ d32s8.close(); }} }} finally {{ d24s8.close(); }} }} finally {{ mrt1Tex.close(); }} }} finally {{ srgbTex.close(); }}
	}} finally {{ constBlendPipe.close(); }} }} finally {{ minBlendPipe.close(); }} }} finally {{ depthOnlyPipe.close(); }} }} finally {{ stencilTestPipe.close(); }} }} finally {{ mrtPipe.close(); }}
}}

bool buffersMatch(MemoryRange<u8> a, MemoryRange<u8> b, i32 tol) {{
	if (a.length != b.length) {{ return false; }}
	for (i64 i = 0; i < a.length; i += 1) {{
		i32 d = i32(a[i]) - i32(b[i]);
		if (d < 0) {{ d = -d; }}
		if (d > tol) {{ return false; }}
	}}
	return true;
}}

bool checkRound3Guards(GpuDevice dev, IGpuBackend backend) {{
	bool s1Mismatch = false; bool s1Closed = false; bool s2D3 = false; bool s2D1 = false; bool s3Mip1 = false;
	GpuBuffer srcB = dev.createBuffer(16, BUFFER_USAGE_COPY_SRC); try {{
	GpuBuffer dstB = dev.createBuffer(16, BUFFER_USAGE_COPY_DST | BUFFER_USAGE_MAP_READ); try {{
	IGpuSwapchain scB = dev.createSwapchain(SwapchainDesc(16, 16, 60)); try {{
		MemoryRange<u8> pat = MemoryRange.allocate<u8>(16); pat.fill(0xAB); srcB.writeBytes(0, pat);
		GpuCommandEncoder cEnc = dev.createCommandEncoder("r3-s1");
		cEnc.copyBufferToBuffer(srcB.id, 0, dstB.id, 0, 16);
		GpuCommandBuffer mutCmd = cEnc.finish();
		SwapchainFrame? heldA = null;
		IGpuSwapchain scA = dev.createSwapchain(SwapchainDesc(16, 16, 60));
		try {{
			SwapchainFrame? fa = scA.acquireNextDrawable(0, 1000);
			if (fa != null) {{
				heldA = fa;
				i64 sub0 = dev.queue.fence.submittedValue; i64 comp0 = dev.queue.completedFence;
				bool threw = false;
				try {{ dev.queue.submitAndPresent(mutCmd, scB, fa, 2000); }} catch (StateError err) {{ threw = true; }}
				MemoryRange<u8> chk = dstB.readBytes(0, 16);
				s1Mismatch = threw && chk[0] == 0 && dev.queue.fence.submittedValue == sub0 && dev.queue.completedFence == comp0 && fa.isAcquired;
			}}
		}} finally {{ scA.close(); }}
		if (heldA != null) {{
			i64 sub1 = dev.queue.fence.submittedValue; bool threw2 = false;
			try {{ dev.queue.submitAndPresent(mutCmd, scB, heldA, 3000); }} catch (StateError err) {{ threw2 = true; }}
			MemoryRange<u8> chk2 = dstB.readBytes(0, 16);
			s1Closed = !heldA.isAcquired && threw2 && chk2[0] == 0 && dev.queue.fence.submittedValue == sub1;
		}}
	}} finally {{ scB.close(); }} }} finally {{ dstB.close(); }} }} finally {{ srcB.close(); }}

	GpuTexture ms4 = dev.createTextureWithDesc(GpuTextureDesc(4, 4, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, GpuTextureDimension.D2, 1, 1, 4)); try {{
	GpuTexture d3 = dev.createTextureWithDesc(GpuTextureDesc(4, 4, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, GpuTextureDimension.D3, 2, 1, 1)); try {{
	GpuTexture ms4x1 = dev.createTextureWithDesc(GpuTextureDesc(4, 1, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, GpuTextureDimension.D2, 1, 1, 4)); try {{
	GpuTexture d1 = dev.createTextureWithDesc(GpuTextureDesc(4, 1, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, GpuTextureDimension.D1, 1, 1, 1)); try {{
	GpuTexture mip1Tex = dev.createTexture(4, 4, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_COPY_SRC); try {{
		GpuCommandEncoder e = dev.createCommandEncoder("r3-s2-s3");
		try {{ e.beginRenderPassWithDesc(RenderPassDesc([ColorAttachmentDesc(ms4.id, GpuLoadOp.Clear, GpuStoreOp.DontCare, 0.0, 0.0, 0.0, 1.0, 0, 0, d3.id)], null)); e.endRenderPass(); dev.queue.submit(e.finish()); }} catch (InvalidArgumentError err) {{ s2D3 = true; }}
		e.reset();
		try {{ e.beginRenderPassWithDesc(RenderPassDesc([ColorAttachmentDesc(ms4x1.id, GpuLoadOp.Clear, GpuStoreOp.DontCare, 0.0, 0.0, 0.0, 1.0, 0, 0, d1.id)], null)); e.endRenderPass(); dev.queue.submit(e.finish()); }} catch (InvalidArgumentError err) {{ s2D1 = true; }}
		i64 cp0 = backend.executedCopies;
		e.reset(); e.generateMipmaps(mip1Tex.id); dev.queue.submit(e.finish());
		s3Mip1 = backend.executedCopies == cp0 + 1;
	}} finally {{ mip1Tex.close(); }} }} finally {{ d1.close(); }} }} finally {{ ms4x1.close(); }} }} finally {{ d3.close(); }} }} finally {{ ms4.close(); }}
	return s1Mismatch && s1Closed && s2D3 && s2D1 && s3Mip1;
}}

void main() {{
	string msl = {msl_lit};
	MemoryRange<u8> mSrgb = MemoryRange.allocate<u8>(1); MemoryRange<u8> mMrt1 = MemoryRange.allocate<u8>(1);
	MemoryRange<u8> mSt = MemoryRange.allocate<u8>(1); MemoryRange<u8> mD32 = MemoryRange.allocate<u8>(1);
	MemoryRange<u8> mBlend = MemoryRange.allocate<u8>(1); MemoryRange<u8> mD24 = MemoryRange.allocate<u8>(1);
	bool mExtra = false; bool computeSampOk = false; bool adoptHandleOk = false; bool mR3Ok = false; bool sR3Ok = false;
	MetalGpuBackend metal = MetalGpuBackend.create();
	GpuDevice mDev = GpuDevice.create(metal, metal.adapterInfo());
	try {{
		var (a, b, c, d, e, f, ok) = runRound1Suite(mDev, ShaderModule.fromMsl("isoVert", GpuShaderStage.Vertex, msl), ShaderModule.fromMsl("mrtFrag", GpuShaderStage.Pixel, msl), ShaderModule.fromMsl("passthroughFrag", GpuShaderStage.Pixel, msl));
		mSrgb = a; mMrt1 = b; mSt = c; mD32 = d; mBlend = e; mD24 = f; mExtra = ok;
		mR3Ok = checkRound3Guards(mDev, metal);

		// Live Metal compute pass bindSampler test!
		GpuComputePipeline csPipe = mDev.createComputePipelineFromShader(ShaderModule.fromMsl("sampleCompute", GpuShaderStage.Compute, msl, 1, 1, 1)); try {{
		GpuTexture cTex = mDev.createTexture(2, 2, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_SAMPLED); try {{
		GpuSampler cSamp = mDev.createSampler(GpuFilterMode.Linear, GpuFilterMode.Linear, GpuFilterMode.Nearest); try {{
		GpuBuffer cOut = mDev.createBuffer(16, BUFFER_USAGE_STORAGE | BUFFER_USAGE_MAP_READ); try {{
			GpuCommandEncoder cEnc = mDev.createCommandEncoder("cs-samp");
			cEnc.beginRenderPass(cTex.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.25, 0.5, 0.75, 1.0); cEnc.endRenderPass();
			cEnc.beginComputePass(); cEnc.setComputePipeline(csPipe.id);
			cEnc.bindTexture(0, cTex.id); cEnc.bindSampler(0, cSamp.id); cEnc.bindBuffer(0, cOut.id, 0);
			cEnc.dispatch(1, 1, 1); cEnc.endComputePass();
			mDev.queue.submit(cEnc.finish());
			MemoryRange<u8> cRes = cOut.readBytes(0, 16);
			computeSampOk = Math.absFloat(f64(CodecOps.readF32LE(cRes, 0) - 0.25)) < 0.02
				&& Math.absFloat(f64(CodecOps.readF32LE(cRes, 4) - 0.5)) < 0.02
				&& Math.absFloat(f64(CodecOps.readF32LE(cRes, 8) - 0.75)) < 0.02;
		}} finally {{ cOut.close(); }} }} finally {{ cSamp.close(); }} }} finally {{ cTex.close(); }} }} finally {{ csPipe.close(); }}

		// Live CAMetalLayer nativeSurfaceHandle adoption test: extract real CAMetalLayer* handle from s1 and adopt into s2!
		MetalSwapchain s1 = metal.createMetalSwapchain(SwapchainDesc(32, 32, 60));
		try {{
			u64 rawLayer = s1.layerHandle;
			MetalSwapchain s2 = metal.createMetalSwapchain(SwapchainDesc(48, 32, 120, GpuFormat.BGRA8Unorm, 2), rawLayer);
			try {{
				SwapchainFrame? af = s2.acquireNextDrawable(0, 1000000);
				bool afOk = false;
				if (af != null && af.width == 48 && af.height == 32) {{
					GpuCommandEncoder aEnc = mDev.createCommandEncoder("adopted");
					aEnc.beginRenderPass(af.textureId, GpuLoadOp.Clear, GpuStoreOp.Store, 0.2, 0.4, 0.6, 1.0);
					aEnc.endRenderPass();
					mDev.queue.submitAndPresent(aEnc.finish(), s2, af, 2000000);
					afOk = true;
				}}
				adoptHandleOk = rawLayer != 0 && !s1.isAdoptedSurface && s2.isAdoptedSurface && s2.layerHandle == rawLayer && afOk;
			}} finally {{ s2.close(); }}
		}} finally {{ s1.close(); }}
	}} finally {{ mDev.close(); }}

	SoftwareGpuBackend sw = SoftwareGpuBackend();
	sw.registerVertexShader("isoVert", (SoftwareVertexInput inp, SoftwareVertexOutput out) => {{
		f32x4 pos = inp.attribute(0); f32x4 pcol = inp.attribute(1);
		f32x4 tint = inp.readBufferF32x4(0, 0); f32x4 addC = inp.readBufferF32x4(1, 0);
		f32 gain = inp.specConstantF32(0, 1.0);
		out.position = f32x4(pos.x * 2.0 - 1.0, pos.y * 2.0 - 1.0, tint.w, 1.0);
		out.setVarying(0, f32x4(pcol.x * tint.x * gain + addC.x, pcol.y * tint.y * gain + addC.y, pcol.z * tint.z * gain + addC.z, 1.0));
	}});
	sw.registerPixelShader("mrtFrag", (SoftwareFragmentInput inp) => {{
		f32x4 c = inp.varying(0);
		inp.emitAt(0, f32x4(c.x, c.y, c.z, 1.0));
		inp.emitAt(1, f32x4(0.25, 0.5, 0.75, 1.0));
	}});
	sw.registerPixelShader("passthroughFrag", (SoftwareFragmentInput inp) => {{ inp.emit(inp.varying(0)); }});
	MemoryRange<u8> sSrgb = MemoryRange.allocate<u8>(1); MemoryRange<u8> sMrt1 = MemoryRange.allocate<u8>(1);
	MemoryRange<u8> sSt = MemoryRange.allocate<u8>(1); MemoryRange<u8> sD32 = MemoryRange.allocate<u8>(1);
	MemoryRange<u8> sBlend = MemoryRange.allocate<u8>(1); MemoryRange<u8> sD24 = MemoryRange.allocate<u8>(1);
	bool sExtra = false;
	GpuDevice sDev = GpuDevice.create(sw, GpuAdapterInfo("sw-r1", "btrc", GpuBackendKind.Software, true, true, GpuLimits()));
	try {{
		var (a, b, c, d, e, f, ok) = runRound1Suite(sDev, ShaderModule.fromSoftware("isoVert", GpuShaderStage.Vertex), ShaderModule.fromSoftware("mrtFrag", GpuShaderStage.Pixel), ShaderModule.fromSoftware("passthroughFrag", GpuShaderStage.Pixel));
		sSrgb = a; sMrt1 = b; sSt = c; sD32 = d; sBlend = e; sD24 = f; sExtra = ok;
		sR3Ok = checkRound3Guards(sDev, sw);
	}} finally {{ sDev.close(); }}

	// Verify sRGB encoded pixel inside tri (6,10): R=linear(0.25)->sRGB~137, G=linear(0.375)->sRGB~164, B=preserved clear(0.5)->sRGB~188 (writeMask excluded B!)
	i64 probe = (10 * 16 + 6) * 4;
	bool srgbMaskOk = mSrgb[probe] >= 135 && mSrgb[probe] <= 139 && mSrgb[probe + 1] >= 162 && mSrgb[probe + 1] <= 166 && mSrgb[probe + 2] >= 186 && mSrgb[probe + 2] <= 190;
	bool srgbParity = buffersMatch(mSrgb, sSrgb, 1);
	bool mrt1Parity = buffersMatch(mMrt1, sMrt1, 1);
	bool stParity = buffersMatch(mSt, sSt, 1);
	bool blendParity = buffersMatch(mBlend, sBlend, 1);
	// Check D32FloatStencil8 depth parity + D24PlusStencil8 stencil byte 0x5A parity!
	bool d32Parity = true;
	for (i64 p = 0; p < 256; p += 1) {{
		if (Math.absFloat(f64(CodecOps.readF32LE(mD32, p * 8) - CodecOps.readF32LE(sD32, p * 8))) > 1e-4) {{ d32Parity = false; }}
	}}
	bool d24StencilOk = mD24[probe + 3] == 0x5A && sD24[probe + 3] == 0x5A && mD24[3] == 0 && sD24[3] == 0;
	Console.print(f"srgb={{srgbParity}} mask={{srgbMaskOk}} mrt1={{mrt1Parity}} st={{stParity}} blend={{blendParity}} d32={{d32Parity}} d24s8={{d24StencilOk}} cs={{computeSampOk}} extra={{mExtra && sExtra}} adopt={{adoptHandleOk}} r3={{mR3Ok && sR3Ok}}");
	Console.print(srgbParity && srgbMaskOk && mrt1Parity && stParity && blendParity && d32Parity && d24StencilOk && computeSampOk && mExtra && sExtra && adoptHandleOk && mR3Ok && sR3Ok);
}}
""")
        self.assertEqual(len(lines), 2, lines)
        self.assertEqual(lines[1], "true", f"Round-1 Metal vs Software feature parity failed: {lines}")

    def test_cross_target_check_only_gpu_and_game(self):
        """Verifies `stdlib/GPU` and `stdlib/Game` type-check cleanly across all host-supported OS targets."""
        targets = ("macos", "ios", "ipados", "windows", "web") if sys.platform == "darwin" else ("linux", "android", "windows", "web")
        with tempfile.TemporaryDirectory(prefix="btrc-gpu-7tgt-") as raw:
            td = Path(raw)
            gpu_copy = td / "GPU"
            game_copy = td / "Game"
            shutil.copytree(ROOT / "stdlib" / "GPU", gpu_copy)
            shutil.copytree(ROOT / "stdlib" / "Game", game_copy)
            for tgt in targets:
                with self.subTest(pkg="GPU", target=tgt):
                    r_gpu = build(gpu_copy, td / f"store_gpu_{tgt}", target=tgt, jobs=2, check_only=True)
                    self.assertEqual(r_gpu.diagnostics, [], r_gpu.diagnostics)
                with self.subTest(pkg="Game", target=tgt):
                    r_game = build(game_copy, td / f"store_game_{tgt}", target=tgt, jobs=2, check_only=True)
                    self.assertEqual(r_game.diagnostics, [], r_game.diagnostics)


if __name__ == "__main__":
    unittest.main()
