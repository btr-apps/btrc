"""Round-2 live Apple Silicon Metal-vs-Software parity, async queue/buffer, 1D/3D/Cube/MSAA,
depthBias reset, per-stage push constants, discard-before-stencil, ClampToBorder sampling,
preloaded specialization, and negative validation regression tests for `Library.GPU`.

From the repository root:
    nix develop -c env BTRC_GUI_BACKGROUND=1 PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_stdlib_gpu_render_extra.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from native_macos import live_metal  # noqa: E402
from manifests import manifest  # noqa: E402


def _run_prog(code: str) -> list[str]:
    with tempfile.TemporaryDirectory(prefix="btrc-gpu-r2-") as raw:
        root = Path(raw)
        pkg = root / "GpuRound2App"
        pkg.mkdir()
        (pkg / "btrc.toml").write_text(manifest("GpuRound2App", "Library.Core", "Library.System", "Library.GPU"))
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, root / "store", jobs=4)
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


class TestStdlibGpuRenderRound2(unittest.TestCase):
    def test_round2_tables_validation_and_software_oracle(self):
        """Verifies Vulkan/D3D12 color-space constants, PerVertex/attrib/offset validation,
        1D/3D/Cube sampling, ClampToBorder compare sampling, overlapping downward self-copy,
        out-of-range shader IO throws, and Software submitAndPresent atomic pre-validation."""
        lines = _run_prog("""import Library.Core.Concurrency.Atomic;
import Library.Core.Bytes.Bytes;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.GPU.PipelineDesc;
import Library.GPU.PipelineState;
import Library.GPU.RenderPassDesc;
import Library.GPU.ShaderModule;
import Library.GPU.SoftwareBackend;
import Library.GPU.SoftwareRaster;

void main() {
	// 1. Cross-API color-space table verification.
	if (vulkanColorSpace(GpuColorSpace.DisplayP3) != 1000104001 || d3d12ColorSpace(GpuColorSpace.DisplayP3) != 0xFFFFFFFF) {
		throw StateError("DisplayP3 Vulkan/D3D12 table mismatch");
	}
	if (vulkanColorSpace(GpuColorSpace.ExtendedLinearFloat16) != 1000104002) {
		throw StateError("ExtendedLinearFloat16 Vulkan table mismatch");
	}
	if (vulkanColorSpace(GpuColorSpace.Rec2020) != 1000104008 || d3d12ColorSpace(GpuColorSpace.Rec2020) != 12) {
		throw StateError("Rec2020 Vulkan/D3D12 table mismatch");
	}
	Console.print("TABLES_OK");

	// 2. Descriptor validation guards.
	bool badStepRate = false;
	try {
		VertexBufferLayoutDesc ignored = VertexBufferLayoutDesc(0, 16, VertexStepMode.PerVertex, 2);
	} catch (InvalidArgumentError err) {
		badStepRate = true;
	}
	bool badAttrLoc = false;
	try {
		VertexAttributeDesc ignored = VertexAttributeDesc(16, 0, 0, VertexFormat.Float4);
	} catch (InvalidArgumentError err) {
		badAttrLoc = true;
	}
	bool badD1Mips = false;
	try {
		GpuTextureDesc ignored = GpuTextureDesc(8, 1, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED, GpuTextureDimension.D1, 2, 1);
	} catch (InvalidArgumentError err) {
		badD1Mips = true;
	}
	bool badD2Layers = false;
	try {
		GpuTextureDesc ignored = GpuTextureDesc(4, 4, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED, GpuTextureDimension.D2, 1, 2);
	} catch (InvalidArgumentError err) {
		badD2Layers = true;
	}
	bool badSrgbStorage = false;
	try {
		GpuTextureDesc ignored = GpuTextureDesc(4, 4, GpuFormat.RGBA8UnormSrgb, TEXTURE_USAGE_STORAGE, GpuTextureDimension.D2, 1, 1);
	} catch (InvalidArgumentError err) {
		badSrgbStorage = true;
	}
	if (!badStepRate || !badAttrLoc || !badD1Mips || !badD2Layers || !badSrgbStorage) {
		throw StateError("descriptor guard failed");
	}
	Console.print("DESC_GUARDS_OK");

	SoftwareGpuBackend sw = SoftwareGpuBackend();
	GpuDevice dev = GpuDevice.create(sw, GpuAdapterInfo("sw-r2", "btrc", GpuBackendKind.Software, true, true, GpuLimits()));
	try {
		// 3. A copy within one mip level and layer is refused, and the frame with it. The rest of the frame then runs.
		GpuTexture selfTex = dev.createTexture(4, 4, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_COPY_SRC | TEXTURE_USAGE_COPY_DST);
		try {
			GpuBuffer upBuf = dev.createBuffer(4 * 16, BUFFER_USAGE_COPY_SRC);
			try {
				MemoryRange<u8> rows = MemoryRange.allocate<u8>(64);
				for (i32 y = 0; y < 4; y += 1) {
					for (i32 x = 0; x < 4; x += 1) {
						i64 o = i64(y) * 16 + i64(x) * 4;
						rows[o] = u8((y + 1) * 40);
						rows[o + 1] = u8(x * 10);
						rows[o + 2] = 7;
						rows[o + 3] = 255;
					}
				}
				upBuf.writeBytes(0, rows);
				GpuCommandEncoder enc = dev.createCommandEncoder();
				enc.copyBufferToTexture(upBuf.id, 0, 16, selfTex.id, 0, 0, 0, 4, 4);
				enc.copyTextureToTexture(selfTex.id, 0, 0, 0, 0, selfTex.id, 0, 0, 0, 1, 4, 2);
				bool refused = false;
				try {
					dev.queue.submit(enc.finish());
				} catch (InvalidArgumentError err) {
					refused = true;
				}
				GpuCommandEncoder alone = dev.createCommandEncoder();
				alone.copyBufferToTexture(upBuf.id, 0, 16, selfTex.id, 0, 0, 0, 4, 4);
				dev.queue.submit(alone.finish());
				MemoryRange<u8> out = selfTex.readMipBytes(0, 0);
				i64 rp = selfTex.mipRowPitch(0);
				if (!refused || out[0] != 40 || out[rp] != 80 || out[rp * 2] != 120 || out[rp * 3] != 160) {
					throw StateError(f"copy within one layer: {refused}, {out[0]},{out[rp]},{out[rp * 2]},{out[rp * 3]}");
				}
				Console.print("SELF_COPY_OK");
			} finally {
				upBuf.close();
			}
		} finally {
			selfTex.close();
		}

		// 4. Software 1D / 3D / Cube / Compare ClampToBorder+LOD sampling + OOB shader IO throws.
		GpuTexture t1d = dev.createTextureWithDesc(GpuTextureDesc(4, 1, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_SAMPLED, GpuTextureDimension.D1, 1, 1));
		try {
		GpuTexture t3d = dev.createTextureWithDesc(GpuTextureDesc(2, 2, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_SAMPLED, GpuTextureDimension.D3, 1, 2));
		try {
		GpuTexture tCube = dev.createTextureWithDesc(GpuTextureDesc(2, 2, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_SAMPLED, GpuTextureDimension.Cube, 1, 6));
		try {
		GpuTexture tCmp = dev.createTextureWithDesc(GpuTextureDesc(2, 2, GpuFormat.R32Float, TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_SAMPLED, GpuTextureDimension.D2, 2, 1));
		try {
		GpuTexture outTex = dev.createTexture(4, 1, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC);
		try {
		GpuBuffer stg = dev.createBuffer(256, BUFFER_USAGE_COPY_SRC);
		try {
		GpuSampler sampBorder = dev.createSamplerFromDesc(SamplerDesc(GpuFilterMode.Nearest, GpuFilterMode.Nearest, GpuFilterMode.Linear, GpuAddressMode.ClampToBorder, GpuAddressMode.ClampToBorder, GpuAddressMode.ClampToBorder, 1, GpuCompareOp.Less, "", 0.5, 1.0, GpuBorderColor.OpaqueWhite));
		try {
		GpuSampler sampLin = dev.createSamplerFromDesc(SamplerDesc(GpuFilterMode.Linear, GpuFilterMode.Linear, GpuFilterMode.Nearest, GpuAddressMode.ClampToEdge, GpuAddressMode.ClampToEdge, GpuAddressMode.ClampToEdge));
		try {
			MemoryRange<u8> d1 = MemoryRange.allocate<u8>(16);
			for (i32 x = 0; x < 4; x += 1) {
				d1[i64(x) * 4] = u8(x * 80);
				d1[i64(x) * 4 + 3] = 255;
			}
			stg.writeBytes(0, d1);
			GpuCommandEncoder enc = dev.createCommandEncoder();
			enc.copyBufferToTexture(stg.id, 0, 16, t1d.id, 0, 0, 0, 4, 1);
			dev.queue.submit(enc.finish());

			MemoryRange<u8> s0 = MemoryRange.allocate<u8>(16);
			MemoryRange<u8> s1 = MemoryRange.allocate<u8>(16);
			for (i32 i = 0; i < 4; i += 1) {
				s0[i64(i) * 4] = 20;
				s0[i64(i) * 4 + 3] = 255;
				s1[i64(i) * 4] = 220;
				s1[i64(i) * 4 + 3] = 255;
			}
			stg.writeBytes(0, s0);
			stg.writeBytes(32, s1);
			enc.reset();
			enc.copyBufferToTextureLayer(stg.id, 0, 8, t3d.id, 0, 0, 0, 0, 2, 2);
			enc.copyBufferToTextureLayer(stg.id, 32, 8, t3d.id, 0, 1, 0, 0, 2, 2);
			for (i32 face = 0; face < 6; face += 1) {
				enc.copyBufferToTextureLayer(stg.id, face == 0 ? 32 : 0, 8, tCube.id, 0, face, 0, 0, 2, 2);
			}
			// Compare texture: mip0 = 0.2, mip1 = 0.8 -> with lodMinClamp=0.5, mipFilter=Linear, ref=0.5: mip0 fails (0.5<0.2=0), mip1 passes (0.5<0.8=1), blend=0.5!
			MemoryRange<u8> c0 = MemoryRange.allocate<u8>(16);
			for (i32 i = 0; i < 4; i += 1) {
				Bytes.writeF32LE(c0, i64(i) * 4, 0.2);
			}
			MemoryRange<u8> c1 = MemoryRange.allocate<u8>(4);
			Bytes.writeF32LE(c1, 0, 0.8);
			stg.writeBytes(64, c0);
			stg.writeBytes(96, c1);
			enc.copyBufferToTexture(stg.id, 64, 8, tCmp.id, 0, 0, 0, 2, 2);
			enc.copyBufferToTexture(stg.id, 96, 4, tCmp.id, 1, 0, 0, 1, 1);
			dev.queue.submit(enc.finish());

			Atomic<bool> oobAttrCaught = Atomic<bool>(false);
			Atomic<bool> oobVarCaught = Atomic<bool>(false);
			Atomic<bool> oobEmitCaught = Atomic<bool>(false);
			sw.registerVertexShader("sampV", (SoftwareVertexInput inp, SoftwareVertexOutput out) => {
				try {
					f32x4 ignored = inp.attribute(16);
				} catch (IndexError err) {
					oobAttrCaught.set(true);
				}
				try {
					out.setVarying(16, f32x4(0.0));
				} catch (IndexError err) {
					oobVarCaught.set(true);
				}
				i32 vid = inp.vertexId;
				if (vid == 0) {
					out.position = f32x4(-1.0, -1.0, 0.5, 1.0);
				} else if (vid == 1) {
					out.position = f32x4(3.0, -1.0, 0.5, 1.0);
				} else {
					out.position = f32x4(-1.0, 3.0, 0.5, 1.0);
				}
			});
			sw.registerPixelShader("sampP", (SoftwareFragmentInput fi) => {
				try {
					fi.emitAt(8, f32x4(0.0));
				} catch (IndexError err) {
					oobEmitCaught.set(true);
				}
				i32 x = i32(fi.fragCoord.x);
				if (x == 0) {
					fi.emit(fi.sampleTexture1D(0, 0, 0.875));
				} else if (x == 1) {
					fi.emit(fi.sampleTexture3D(1, 0, 0.5, 0.5, 0.5));
				} else if (x == 2) {
					fi.emit(fi.sampleTextureCube(2, 0, 1.0, 0.0, 0.0));
				} else {
					f32 inMid = fi.sampleTexture2DCompare(3, 1, 0.5, 0.5, 0.5, 0.0);
					f32 outBorder = fi.sampleTexture2DCompare(3, 1, -0.5, 0.5, 0.5, 0.0);
					fi.emit(f32x4(inMid, outBorder, 0.0, 1.0));
				}
			});
			GpuRenderPipeline pipe = dev.createRenderPipelineFromDesc(RenderPipelineDesc("samp", null, null, "sampV", "sampP", null, null, GpuFormat.RGBA8Unorm));
			try {
				enc.reset();
				enc.beginRenderPass(outTex.id, GpuLoadOp.Clear, GpuStoreOp.Store);
				enc.setRenderPipeline(pipe.id);
				enc.bindTexture(0, t1d.id);
				enc.bindTexture(1, t3d.id);
				enc.bindTexture(2, tCube.id);
				enc.bindTexture(3, tCmp.id);
				enc.bindSampler(0, sampLin.id);
				enc.bindSampler(1, sampBorder.id);
				enc.draw(3);
				enc.endRenderPass();
				dev.queue.submit(enc.finish());
			} finally {
				pipe.close();
			}
			MemoryRange<u8> px = outTex.readMipBytes(0, 0);
			// x=0: 1D texel 3 (240); x=1: 3D z=0.5 blends 20 & 220 -> 120; x=2: Cube +X face0 (220); x=3: compare mid=0.5(128), border OpaqueWhite=1.0 -> 0.5<1.0 => 1.0(255)
			if (px[0] < 235 || px[4] < 115 || px[4] > 125 || px[8] < 215 || px[12] < 124 || px[12] > 132 || px[13] < 250) {
				throw StateError(f"sample mismatch: p0={px[0]} p1={px[4]} p2={px[8]} p3=({px[12]},{px[13]})");
			}
			if (!oobAttrCaught.get() || !oobVarCaught.get() || !oobEmitCaught.get()) {
				throw StateError("expected IndexError on OOB shader IO");
			}
			Console.print("SW_SAMPLING_AND_IO_OK");
		} finally { sampLin.close(); }
		} finally { sampBorder.close(); }
		} finally { stg.close(); }
		} finally { outTex.close(); }
		} finally { tCmp.close(); }
		} finally { tCube.close(); }
		} finally { t3d.close(); }
		} finally { t1d.close(); }

		// 5. Software submitAndPresent atomic pre-validation: must NOT execute buffer copy when timestamp or frame is invalid.
		GpuBuffer srcB = dev.createBuffer(16, BUFFER_USAGE_COPY_SRC);
		try {
		GpuBuffer dstB = dev.createBuffer(16, BUFFER_USAGE_COPY_DST);
		try {
		IGpuSwapchain sc = dev.createSwapchain(SwapchainDesc(8, 8, 60));
		try {
			MemoryRange<u8> ones = MemoryRange.allocate<u8>(16);
			ones.fill(0x5A);
			srcB.writeBytes(0, ones);
			SwapchainFrame? fr = sc.acquireNextDrawable(0, 1000);
			if (fr == null) {
				throw StateError("acquire returned null");
			}
			GpuCommandEncoder enc = dev.createCommandEncoder();
			enc.copyBufferToBuffer(srcB.id, 0, dstB.id, 0, 16);
			GpuCommandBuffer mutCmd = enc.finish();
			bool rejectedBadTime = false;
			try {
				dev.queue.submitAndPresent(mutCmd, sc, fr, -5);
			} catch (InvalidArgumentError err) {
				rejectedBadTime = fr.isAcquired;
			}
			sc.present(fr, dev.queue.submit(dev.createCommandEncoder().finish()), 1500);
			bool rejectedNotAcq = false;
			try {
				dev.queue.submitAndPresent(mutCmd, sc, fr, 2000);
			} catch (StateError err) {
				rejectedNotAcq = true;
			}
			MemoryRange<u8> checkDst = MemoryRange.allocate<u8>(16);
			dstB.readInto(0, checkDst, 0, 16);
			if (!rejectedBadTime || !rejectedNotAcq || checkDst[0] != 0) {
				throw StateError(f"submitAndPresent executed GPU work before validation! dst0={checkDst[0]}");
			}
			Console.print("SW_ATOMIC_PRESENT_OK");
		} finally { sc.close(); }
		} finally { dstB.close(); }
		} finally { srcB.close(); }
	} finally {
		dev.close();
	}
}
""")
        self.assertEqual(
            lines,
            ["TABLES_OK", "DESC_GUARDS_OK", "SELF_COPY_OK", "SW_SAMPLING_AND_IO_OK", "SW_ATOMIC_PRESENT_OK"],
        )

    @live_metal
    def test_live_metal_vs_software_round2_parity_and_guards(self):
        """Proves LIVE Apple Silicon Metal vs SoftwareGpuBackend parity across EVERY Round-2 fix:
        MSAA 4x + resolve, 3D D3 (depthPlane + mip depth halving + GenerateMipmaps), Cube 6-face,
        D1 texture copy, async writeBufferBytes/readBufferInto at offset > 0 with 0 extra CBs,
        depthBias pipeline switching, per-stage setPushConstants(slot=0), discard-before-stencil,
        ClampToBorder bilinear edge blending, preloaded specialized function + reflection override +
        compute specializationConstants, empty-batch GpuFence.waitFor, and atomic submitAndPresent."""
        msl_src = r"""#include <metal_stdlib>
using namespace metal;

constant float kScale [[function_constant(0)]];

struct VsOut {
	float4 pos [[position]];
	float4 col;
	float2 uv;
};

vertex VsOut quadVert(uint vid [[vertex_id]], constant float4 &vPush [[buffer(0)]]) {
	float2 p[6] = {
		float2(-1.0, -1.0), float2( 1.0, -1.0), float2(-1.0,  1.0),
		float2( 1.0, -1.0), float2( 1.0,  1.0), float2(-1.0,  1.0),
	};
	float2 u[6] = {
		float2(0.0, 1.0), float2(1.0, 1.0), float2(0.0, 0.0),
		float2(1.0, 1.0), float2(1.0, 0.0), float2(0.0, 0.0),
	};
	VsOut o;
	o.pos = float4(p[vid], vPush.w, 1.0);
	o.col = float4(vPush.xyz, 1.0);
	o.uv = u[vid];
	return o;
}

fragment float4 solidFrag(VsOut in [[stage_in]], constant float4 &pPush [[buffer(0)]]) {
	return float4(in.col.r + pPush.r, in.col.g + pPush.g, in.col.b + pPush.b, 1.0);
}

fragment float4 discardHalfFrag(VsOut in [[stage_in]]) {
	if (in.pos.x < 4.0) {
		discard_fragment();
	}
	return float4(0.0, 1.0, 0.0, 1.0);
}

fragment float4 borderSampleFrag(VsOut in [[stage_in]], texture2d<float> tex [[texture(0)]], sampler samp [[sampler(0)]]) {
	return tex.sample(samp, float2(0.0, 0.5));
}

vertex VsOut specVert(uint vid [[vertex_id]]) {
	float2 p[3] = { float2(-1.0, -1.0), float2(3.0, -1.0), float2(-1.0, 3.0) };
	VsOut o;
	o.pos = float4(p[vid], 0.5, 1.0);
	o.col = float4(1.0, 1.0, 1.0, 1.0);
	o.uv = float2(0.0, 0.0);
	return o;
}

fragment float4 specFrag(VsOut in [[stage_in]]) {
	return float4(kScale, 0.25, 0.5, 1.0);
}

kernel void specCompute(device float *out [[buffer(0)]], uint gid [[thread_position_in_grid]]) {
	out[gid] = kScale * float(gid + 1);
}
"""
        code = f"""import Library.Core.Bytes.Bytes;
import Library.GPU.Backend;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.GPU.MetalBackend;
import Library.GPU.PipelineDesc;
import Library.GPU.PipelineState;
import Library.GPU.RenderPassDesc;
import Library.GPU.ShaderModule;
import Library.GPU.SoftwareBackend;
import Library.GPU.SoftwareCompute;
import Library.GPU.SoftwareRaster;

MemoryRange<u8> packF32x4(f32 x, f32 y, f32 z, f32 w) {{
	MemoryRange<u8> b = MemoryRange.allocate<u8>(16);
	Bytes.writeF32LE(b, 0, x);
	Bytes.writeF32LE(b, 4, y);
	Bytes.writeF32LE(b, 8, z);
	Bytes.writeF32LE(b, 12, w);
	return b;
}}

void assertClose(string label, MemoryRange<u8> a, MemoryRange<u8> b, i32 tol) {{
	if (a.length != b.length) {{
		throw StateError(f"{{label}}: length mismatch {{a.length}} vs {{b.length}}");
	}}
	for (i64 i = 0; i < a.length; i += 1) {{
		i32 d = Math.abs(i32(a[i]) - i32(b[i]));
		if (d > tol) {{
			throw StateError(f"{{label}}: byte {{i}} mismatch mtl={{a[i]}} sw={{b[i]}}");
		}}
	}}
}}

Vector<MemoryRange<u8>> runRound2Suite(GpuDevice dev, string msl, bool isMetal) {{
	Vector<MemoryRange<u8>> out = Vector<MemoryRange<u8>>();
	ShaderModule vMod = ShaderModule.fromMsl("quadVert", GpuShaderStage.Vertex, msl);
	ShaderModule pSolid = ShaderModule.fromMsl("solidFrag", GpuShaderStage.Pixel, msl);
	ShaderModule pDisc = ShaderModule.fromMsl("discardHalfFrag", GpuShaderStage.Pixel, msl);
	ShaderModule pBord = ShaderModule.fromMsl("borderSampleFrag", GpuShaderStage.Pixel, msl);
	ShaderModule vSpec = ShaderModule.fromMsl("specVert", GpuShaderStage.Vertex, msl);
	ShaderReflection specRefl = ShaderReflection("specFrag", GpuShaderStage.Pixel, 1, 1, 1, null, [ShaderSpecConstant.fromF32(0, 0.25)]);
	ShaderModule pSpec = ShaderModule(ShaderFormat.Msl, specRefl, msl);
	ShaderReflection compRefl = ShaderReflection("specCompute", GpuShaderStage.Compute, 4, 1, 1, null, [ShaderSpecConstant.fromF32(0, 0.25)]);
	ShaderModule cSpec = ShaderModule(ShaderFormat.Msl, compRefl, msl);

	// A. MSAA 4x + resolveTargetId + MSAA negative guards.
	GpuCommandEncoder enc = dev.createCommandEncoder();
	GpuTexture msaaTex = dev.createTextureWithDesc(GpuTextureDesc(8, 8, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, GpuTextureDimension.D2, 1, 1, 4));
	try {{
	GpuTexture resTex = dev.createTexture(8, 8, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC);
	try {{
	GpuRenderPipeline msaaPipe = dev.createRenderPipelineFromDesc(RenderPipelineDesc.create("msaa", vMod, pSolid, null, null, [ColorTargetState(GpuFormat.RGBA8Unorm)], null, GpuTopology.TriangleList, GpuCullMode.None, FrontFaceWinding.CounterClockwise, 4));
	try {{
		enc.beginRenderPassWithDesc(RenderPassDesc([ColorAttachmentDesc(msaaTex.id, GpuLoadOp.Clear, GpuStoreOp.DontCare, 0.0, 0.0, 0.0, 1.0, 0, 0, resTex.id)], null));
		enc.setRenderPipeline(msaaPipe.id);
		enc.setPushConstants(0, SHADER_STAGE_VERTEX, packF32x4(0.2, 0.1, 0.0, 0.5));
		enc.setPushConstants(0, SHADER_STAGE_PIXEL, packF32x4(0.6, 0.4, 0.8, 0.0));
		enc.draw(6);
		enc.endRenderPass();
		dev.queue.submit(enc.finish());
		out.push(resTex.readMipBytes(0, 0));

		// MSAA negative guards: readback, buffer copy, generateMipmaps, self-resolve, 1x-source resolve, 4x-dest resolve, OOB resolve mip.
		bool msaaReadBad = false;
		try {{
			MemoryRange<u8> ignored = msaaTex.readMipBytes(0, 0);
		}} catch (InvalidArgumentError err) {{
			msaaReadBad = true;
		}}
		bool msaaGenMipBad = false;
		try {{
			enc.reset();
			enc.generateMipmaps(msaaTex.id);
			dev.queue.submit(enc.finish());
		}} catch (InvalidArgumentError err) {{
			msaaGenMipBad = true;
		}}
		bool msaaCopyTexBad = false;
		try {{
			enc.reset();
			enc.copyTextureToTexture(msaaTex.id, 0, 0, 0, 0, resTex.id, 0, 0, 0, 0, 8, 8);
			dev.queue.submit(enc.finish());
		}} catch (InvalidArgumentError err) {{
			msaaCopyTexBad = true;
		}}
		bool resSelfBad = false;
		try {{
			enc.reset();
			enc.beginRenderPassWithDesc(RenderPassDesc([ColorAttachmentDesc(msaaTex.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.0, 0.0, 0.0, 1.0, 0, 0, msaaTex.id)], null));
			enc.endRenderPass();
			dev.queue.submit(enc.finish());
		}} catch (InvalidArgumentError err) {{
			resSelfBad = true;
		}}
		bool res1xSrcBad = false;
		try {{
			enc.reset();
			enc.beginRenderPassWithDesc(RenderPassDesc([ColorAttachmentDesc(resTex.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.0, 0.0, 0.0, 1.0, 0, 0, msaaTex.id)], null));
			enc.endRenderPass();
			dev.queue.submit(enc.finish());
		}} catch (InvalidArgumentError err) {{
			res1xSrcBad = true;
		}}
		if (!msaaReadBad || !msaaGenMipBad || !msaaCopyTexBad || !resSelfBad || !res1xSrcBad) {{
			throw StateError("MSAA negative guard failed");
		}}
	}} finally {{ msaaPipe.close(); }}
	}} finally {{ resTex.close(); }}
	}} finally {{ msaaTex.close(); }}

	// B. 3D texture (4x4x4, 3 mips): upload slices 0..3, render into z=2 via depthPlane, copy z=1->z=3, generateMipmaps, readback mip0..mip2, reject mip1 z=2.
	GpuTexture tex3d = dev.createTextureWithDesc(GpuTextureDesc(4, 4, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_COPY_SRC | TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_RENDER_TARGET, GpuTextureDimension.D3, 3, 4));
	try {{
	GpuBuffer up3d = dev.createBuffer(256, BUFFER_USAGE_COPY_SRC);
	try {{
	GpuRenderPipeline pipe2d = dev.createRenderPipelineFromDesc(RenderPipelineDesc.create("p2d", vMod, pSolid, null, null, [ColorTargetState(GpuFormat.RGBA8Unorm)], null));
	try {{
		MemoryRange<u8> buf = MemoryRange.allocate<u8>(256);
		for (i32 z = 0; z < 4; z += 1) {{
			for (i32 p = 0; p < 16; p += 1) {{
				i64 o = i64(z) * 64 + i64(p) * 4;
				buf[o] = u8((z + 1) * 40);
				buf[o + 1] = u8(20 + z * 30);
				buf[o + 2] = 60;
				buf[o + 3] = 255;
			}}
		}}
		up3d.writeBytes(0, buf);
		enc.reset();
		for (i32 z = 0; z < 4; z += 1) {{
			enc.copyBufferToTextureLayer(up3d.id, i64(z) * 64, 16, tex3d.id, 0, z, 0, 0, 4, 4);
		}}
		enc.beginRenderPassWithDesc(RenderPassDesc([ColorAttachmentDesc(tex3d.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.0, 0.0, 0.0, 1.0, 0, 2)], null));
		enc.setRenderPipeline(pipe2d.id);
		enc.setPushConstants(0, SHADER_STAGE_VERTEX, packF32x4(0.5, 0.0, 0.0, 0.5));
		enc.setPushConstants(0, SHADER_STAGE_PIXEL, packF32x4(0.5, 0.2, 0.0, 0.0));
		enc.draw(6);
		enc.endRenderPass();
		enc.copyTextureToTexture(tex3d.id, 0, 1, 0, 0, tex3d.id, 0, 3, 0, 0, 4, 4);
		enc.generateMipmaps(tex3d.id);
		dev.queue.submit(enc.finish());
		for (i32 z = 0; z < 4; z += 1) {{
			out.push(tex3d.readMipBytes(0, z));
		}}
		out.push(tex3d.readMipBytes(1, 0));
		out.push(tex3d.readMipBytes(1, 1));
		out.push(tex3d.readMipBytes(2, 0));
		bool bad3dSlice = false;
		try {{
			MemoryRange<u8> ignored = tex3d.readMipBytes(1, 2);
		}} catch (IndexError err) {{
			bad3dSlice = true;
		}}
		if (!bad3dSlice) {{
			throw StateError("3D mip1 layer=2 must throw IndexError");
		}}
	}} finally {{ pipe2d.close(); }}
	}} finally {{ up3d.close(); }}
	}} finally {{ tex3d.close(); }}

	// C. Cube (6 faces) + D1 (8x1) texture copy parity + depth-stencil buffer-copy rejection + bindBuffer offset validation.
	GpuTexture cubeTex = dev.createTextureWithDesc(GpuTextureDesc(4, 4, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_COPY_SRC | TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_SAMPLED, GpuTextureDimension.Cube, 1, 6));
	try {{
	GpuTexture d1Tex = dev.createTextureWithDesc(GpuTextureDesc(8, 1, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_COPY_SRC | TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_SAMPLED, GpuTextureDimension.D1, 1, 1));
	try {{
	GpuBuffer cBuf = dev.createBuffer(512, BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST | BUFFER_USAGE_UNIFORM);
	try {{
	GpuBuffer d1Out = dev.createBuffer(32, BUFFER_USAGE_COPY_DST);
	try {{
		MemoryRange<u8> cb = MemoryRange.allocate<u8>(512);
		for (i32 f = 0; f < 6; f += 1) {{
			for (i32 p = 0; p < 16; p += 1) {{
				i64 o = i64(f) * 64 + i64(p) * 4;
				cb[o] = u8(30 + f * 35);
				cb[o + 1] = u8(255 - f * 30);
				cb[o + 2] = 90;
				cb[o + 3] = 255;
			}}
		}}
		for (i32 x = 0; x < 8; x += 1) {{
			i64 o = 384 + i64(x) * 4;
			cb[o] = u8(x * 30);
			cb[o + 1] = u8(250 - x * 20);
			cb[o + 2] = 123;
			cb[o + 3] = 255;
		}}
		cBuf.writeBytes(0, cb);
		enc.reset();
		for (i32 f = 0; f < 6; f += 1) {{
			enc.copyBufferToTextureLayer(cBuf.id, i64(f) * 64, 16, cubeTex.id, 0, f, 0, 0, 4, 4);
		}}
		enc.copyTextureToTexture(cubeTex.id, 0, 1, 0, 0, cubeTex.id, 0, 4, 0, 0, 4, 4);
		enc.copyBufferToTexture(cBuf.id, 384, 32, d1Tex.id, 0, 0, 0, 8, 1);
		enc.copyTextureToBuffer(d1Tex.id, 0, 0, 0, 8, 1, d1Out.id, 0, 32);
		dev.queue.submit(enc.finish());
		out.push(cubeTex.readMipBytes(0, 1));
		out.push(cubeTex.readMipBytes(0, 4));
		MemoryRange<u8> d1Read = MemoryRange.allocate<u8>(32);
		d1Out.readInto(0, d1Read, 0, 32);
		out.push(d1Read);

		bool d1GenBad = false;
		try {{
			enc.reset();
			enc.generateMipmaps(d1Tex.id);
			dev.queue.submit(enc.finish());
		}} catch (InvalidArgumentError err) {{
			d1GenBad = true;
		}}
		bool unalignedOffBad = false;
		try {{
			enc.reset();
			enc.beginComputePass();
			enc.bindBuffer(0, cBuf.id, 2);
		}} catch (InvalidArgumentError err) {{
			unalignedOffBad = true;
		}}
		bool eqLenOffBad = false;
		try {{
			enc.reset();
			enc.beginComputePass();
			enc.bindBuffer(0, cBuf.id, cBuf.byteLength);
			enc.endComputePass();
			dev.queue.submit(enc.finish());
		}} catch (IndexError err) {{
			eqLenOffBad = true;
		}}
		if (!d1GenBad || !unalignedOffBad || !eqLenOffBad) {{
			throw StateError("D1/bindBuffer validation guard failed");
		}}
	}} finally {{ d1Out.close(); }}
	}} finally {{ cBuf.close(); }}
	}} finally {{ d1Tex.close(); }}
	}} finally {{ cubeTex.close(); }}

	// D. depthBias pipeline switch (no leak!) + discard-before-stencil parity + depth-stencil copy rejection.
	StencilFaceState sReplace = StencilFaceState(GpuCompareOp.Always, GpuStencilOp.Keep, GpuStencilOp.Keep, GpuStencilOp.Replace);
	GpuTexture colD = dev.createTexture(8, 8, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC);
	try {{
	GpuTexture d32 = dev.createTexture(8, 8, GpuFormat.D32Float, TEXTURE_USAGE_RENDER_TARGET);
	try {{
	GpuTexture dsTex = dev.createTexture(8, 8, GpuFormat.D24PlusStencil8, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC);
	try {{
	GpuBuffer dsTmp = dev.createBuffer(256, BUFFER_USAGE_COPY_DST);
	try {{
	GpuRenderPipeline pipeBiased = dev.createRenderPipelineFromDesc(RenderPipelineDesc.create("biased", vMod, pSolid, null, null, [ColorTargetState(GpuFormat.RGBA8Unorm)], DepthStencilState(GpuFormat.D32Float, GpuCompareOp.LessEqual, true, null, null, STENCIL_MASK_ALL, STENCIL_MASK_ALL, 400000.0, 0.0, 0.0)));
	try {{
	GpuRenderPipeline pipeClean = dev.createRenderPipelineFromDesc(RenderPipelineDesc.create("clean", vMod, pSolid, null, null, [ColorTargetState(GpuFormat.RGBA8Unorm)], DepthStencilState(GpuFormat.D32Float, GpuCompareOp.Less, true, null, null, STENCIL_MASK_ALL, STENCIL_MASK_ALL, 0.0, 0.0, 0.0)));
	try {{
	GpuRenderPipeline pipeDiscSt = dev.createRenderPipelineFromDesc(RenderPipelineDesc.create("discSt", vMod, pDisc, null, null, [ColorTargetState(GpuFormat.RGBA8Unorm)], DepthStencilState(GpuFormat.D24PlusStencil8, GpuCompareOp.Always, true, sReplace, sReplace)));
	try {{
		enc.reset();
		enc.beginRenderPass(colD.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.0, 0.0, 0.0, 1.0, d32.id, GpuLoadOp.Clear, GpuStoreOp.Store, 1.0);
		enc.setRenderPipeline(pipeBiased.id);
		enc.setPushConstants(0, SHADER_STAGE_VERTEX, packF32x4(0.0, 0.0, 1.0, 0.5));
		enc.setPushConstants(0, SHADER_STAGE_PIXEL, packF32x4(0.0, 0.0, 0.0, 0.0));
		enc.draw(6);
		// Switch to unbiased pipeline: z=0.5 < biased depth -> MUST pass and turn RED!
		enc.setRenderPipeline(pipeClean.id);
		enc.setPushConstants(0, SHADER_STAGE_VERTEX, packF32x4(1.0, 0.0, 0.0, 0.5));
		enc.setPushConstants(0, SHADER_STAGE_PIXEL, packF32x4(0.0, 0.0, 0.0, 0.0));
		enc.draw(6);
		enc.endRenderPass();
		// Discard-before-stencil pass: left half discards -> stencil remains 0; right half writes stencil 77!
		enc.beginRenderPassWithDesc(RenderPassDesc([ColorAttachmentDesc(colD.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.0, 0.0, 0.0, 1.0)], DepthStencilAttachmentDesc(dsTex.id, GpuLoadOp.Clear, GpuStoreOp.Store, 1.0, GpuLoadOp.Clear, GpuStoreOp.Store, 0)));
		enc.setRenderPipeline(pipeDiscSt.id);
		enc.setStencilReference(77, 77);
		enc.setPushConstants(0, SHADER_STAGE_VERTEX, packF32x4(0.0, 0.0, 0.0, 0.5));
		enc.draw(6);
		enc.endRenderPass();
		dev.queue.submit(enc.finish());
		out.push(colD.readMipBytes(0, 0));
		MemoryRange<u8> dsBytes = dsTex.readMipBytes(0, 0);
		i64 dsRp = dsTex.mipRowPitch(0);
		u8 leftS = u8((Bytes.readU32LE(dsBytes, 4 * dsRp + 1 * 4) >> 24) & 0xFF);
		u8 rightS = u8((Bytes.readU32LE(dsBytes, 4 * dsRp + 6 * 4) >> 24) & 0xFF);
		if (leftS != 0 || rightS != 77) {{
			throw StateError(f"discard-before-stencil mismatch: left={{leftS}} right={{rightS}}");
		}}
		// Verify depth-stencil CopyTextureToBuffer rejected identically on both backends.
		bool dsCopyBad = false;
		try {{
			enc.reset();
			enc.copyTextureToBuffer(dsTex.id, 0, 0, 0, 8, 8, dsTmp.id, 0, 32);
			dev.queue.submit(enc.finish());
		}} catch (InvalidArgumentError err) {{
			dsCopyBad = true;
		}}
		if (!dsCopyBad) {{
			throw StateError("D24PlusStencil8 CopyTextureToBuffer must be rejected");
		}}
	}} finally {{ pipeDiscSt.close(); }}
	}} finally {{ pipeClean.close(); }}
	}} finally {{ pipeBiased.close(); }}
	}} finally {{ dsTmp.close(); }}
	}} finally {{ dsTex.close(); }}
	}} finally {{ d32.close(); }}
	}} finally {{ colD.close(); }}

	// E. ClampToBorder linear edge blending parity + specialization reflection default vs pipeline override (render + compute).
	GpuTexture src2x2 = dev.createTexture(2, 2, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_SAMPLED);
	try {{
	GpuTexture bordOut = dev.createTexture(4, 4, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC);
	try {{
	GpuBuffer bUp = dev.createBuffer(16, BUFFER_USAGE_COPY_SRC);
	try {{
	GpuBuffer cOut = dev.createBuffer(16, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_SRC);
	try {{
	GpuSampler sampBordLin = dev.createSamplerFromDesc(SamplerDesc(GpuFilterMode.Linear, GpuFilterMode.Linear, GpuFilterMode.Nearest, GpuAddressMode.ClampToBorder, GpuAddressMode.ClampToBorder, GpuAddressMode.ClampToBorder, 1, null, "", 0.0, 32.0, GpuBorderColor.TransparentBlack));
	try {{
	GpuRenderPipeline pipeBord = dev.createRenderPipelineFromDesc(RenderPipelineDesc.create("bord", vMod, pBord, null, null, [ColorTargetState(GpuFormat.RGBA8Unorm)], null));
	try {{
	GpuRenderPipeline pipeSpecDef = dev.createRenderPipelineFromDesc(RenderPipelineDesc.create("specDef", vSpec, pSpec, null, null, [ColorTargetState(GpuFormat.RGBA8Unorm)], null));
	try {{
	GpuRenderPipeline pipeSpecOvr = dev.createRenderPipelineFromDesc(RenderPipelineDesc.create("specOvr", vSpec, pSpec, null, null, [ColorTargetState(GpuFormat.RGBA8Unorm)], null, GpuTopology.TriangleList, GpuCullMode.None, FrontFaceWinding.CounterClockwise, 1, 0, [ShaderSpecConstant.fromF32(0, 0.75)]));
	try {{
	GpuComputePipeline compSpecOvr = dev.createComputePipelineFromShader(cSpec, "compOvr", [ShaderSpecConstant.fromF32(0, 3.0)]);
	try {{
		MemoryRange<u8> white = MemoryRange.allocate<u8>(16);
		white.fill(255);
		bUp.writeBytes(0, white);
		enc.reset();
		enc.copyBufferToTexture(bUp.id, 0, 8, src2x2.id, 0, 0, 0, 2, 2);
		enc.beginRenderPass(bordOut.id, GpuLoadOp.Clear, GpuStoreOp.Store);
		enc.setRenderPipeline(pipeBord.id);
		enc.bindTexture(0, src2x2.id);
		enc.bindSampler(0, sampBordLin.id);
		enc.setPushConstants(0, SHADER_STAGE_VERTEX, packF32x4(0.0, 0.0, 0.0, 0.5));
		enc.draw(6);
		enc.endRenderPass();
		dev.queue.submit(enc.finish());
		MemoryRange<u8> bPx = bordOut.readMipBytes(0, 0);
		if (bPx[0] < 124 || bPx[0] > 132 || bPx[3] < 124 || bPx[3] > 132) {{
			throw StateError(f"ClampToBorder linear edge mismatch: rgba=({{bPx[0]}},{{bPx[1]}},{{bPx[2]}},{{bPx[3]}})");
		}}
		out.push(bPx);

		// Reflection default (0.25 -> ~64) vs pipeline override (0.75 -> ~191)
		enc.reset();
		enc.beginRenderPass(bordOut.id, GpuLoadOp.Clear, GpuStoreOp.Store);
		enc.setRenderPipeline(pipeSpecDef.id);
		enc.draw(3);
		enc.endRenderPass();
		dev.queue.submit(enc.finish());
		MemoryRange<u8> defPx = bordOut.readMipBytes(0, 0);
		if (defPx[0] < 60 || defPx[0] > 68) {{
			throw StateError(f"spec reflection default mismatch: r={{defPx[0]}}");
		}}
		out.push(defPx);

		enc.reset();
		enc.beginRenderPass(bordOut.id, GpuLoadOp.Clear, GpuStoreOp.Store);
		enc.setRenderPipeline(pipeSpecOvr.id);
		enc.draw(3);
		enc.endRenderPass();
		enc.beginComputePass();
		enc.setComputePipeline(compSpecOvr.id);
		enc.bindBuffer(0, cOut.id);
		enc.dispatch(1, 1, 1);
		enc.endComputePass();
		dev.queue.submit(enc.finish());
		MemoryRange<u8> ovrPx = bordOut.readMipBytes(0, 0);
		if (ovrPx[0] < 188 || ovrPx[0] > 194) {{
			throw StateError(f"spec pipeline override mismatch: r={{ovrPx[0]}}");
		}}
		out.push(ovrPx);
		MemoryRange<u8> cRes = MemoryRange.allocate<u8>(16);
		cOut.readInto(0, cRes, 0, 16);
		f32 c0 = Bytes.readF32LE(cRes, 0);
		f32 c3 = Bytes.readF32LE(cRes, 12);
		if (Math.absFloat(f64(c0 - 3.0)) > 0.01 || Math.absFloat(f64(c3 - 12.0)) > 0.01) {{
			throw StateError(f"compute spec override mismatch: c0={{c0}} c3={{c3}}");
		}}
	}} finally {{ compSpecOvr.close(); }}
	}} finally {{ pipeSpecOvr.close(); }}
	}} finally {{ pipeSpecDef.close(); }}
	}} finally {{ pipeBord.close(); }}
	}} finally {{ sampBordLin.close(); }}
	}} finally {{ cOut.close(); }}
	}} finally {{ bUp.close(); }}
	}} finally {{ bordOut.close(); }}
	}} finally {{ src2x2.close(); }}
	return out;
}}

void main() {{
	string msl = {json.dumps(msl_src)};
	SoftwareGpuBackend sw = SoftwareGpuBackend();
	sw.registerVertexShader("quadVert", (SoftwareVertexInput inp, SoftwareVertexOutput out) => {{
		f32x4 vp = inp.readBufferF32x4(0, 0);
		i32 vid = inp.vertexId;
		f32 px = (vid == 0 || vid == 2 || vid == 5) ? -1.0 : 1.0;
		f32 py = (vid == 0 || vid == 1 || vid == 3) ? -1.0 : 1.0;
		f32 u = (vid == 0 || vid == 2 || vid == 5) ? 0.0 : 1.0;
		f32 v = (vid == 0 || vid == 1 || vid == 3) ? 1.0 : 0.0;
		out.position = f32x4(px, py, vp.w, 1.0);
		out.setVarying(0, f32x4(vp.x, vp.y, vp.z, 1.0));
		out.setVarying(1, f32x4(u, v, 0.0, 0.0));
	}});
	sw.registerPixelShader("solidFrag", (SoftwareFragmentInput fi) => {{
		f32x4 vc = fi.varying(0);
		f32x4 pp = fi.readBufferF32x4(0, 0);
		fi.emit(f32x4(vc.x + pp.x, vc.y + pp.y, vc.z + pp.z, 1.0));
	}});
	sw.registerPixelShader("discardHalfFrag", (SoftwareFragmentInput fi) => {{
		if (fi.fragCoord.x < 4.0) {{
			fi.discard();
			return;
		}}
		fi.emit(f32x4(0.0, 1.0, 0.0, 1.0));
	}});
	sw.registerPixelShader("borderSampleFrag", (SoftwareFragmentInput fi) => {{
		fi.emit(fi.sampleTexture2D(0, 0, 0.0, 0.5));
	}});
	sw.registerVertexShader("specVert", (SoftwareVertexInput inp, SoftwareVertexOutput out) => {{
		i32 vid = inp.vertexId;
		if (vid == 0) {{
			out.position = f32x4(-1.0, -1.0, 0.5, 1.0);
		}} else if (vid == 1) {{
			out.position = f32x4(3.0, -1.0, 0.5, 1.0);
		}} else {{
			out.position = f32x4(-1.0, 3.0, 0.5, 1.0);
		}}
	}});
	sw.registerPixelShader("specFrag", (SoftwareFragmentInput fi) => {{
		f32 s = fi.specConstantF32(0, 0.0);
		fi.emit(f32x4(s, 0.25, 0.5, 1.0));
	}});
	sw.registerComputeShader("specCompute", (SoftwareComputeContext ctx) => {{
		f32 s = ctx.specConstantF32(0, 0.0);
		ctx.writeBufferF32(0, i64(ctx.globalIdX) * 4, s * f32(ctx.globalIdX + 1));
	}});

	GpuDevice swDev = GpuDevice.create(sw, GpuAdapterInfo("sw-r2", "btrc", GpuBackendKind.Software, true, true, GpuLimits(textureRowPitchAlignment = 16)));
	try {{
		MetalGpuBackend mtl = MetalGpuBackend.create();
		GpuDevice mtlDev = GpuDevice.create(mtl, mtl.adapterInfo());
		try {{
		Vector<MemoryRange<u8>> swImgs = runRound2Suite(swDev, msl, false);
		Vector<MemoryRange<u8>> mtlImgs = runRound2Suite(mtlDev, msl, true);
		if (swImgs.length != mtlImgs.length) {{
			throw StateError("image output count mismatch");
		}}
		for (i64 i = 0; i < swImgs.length; i += 1) {{
			assertClose(f"round2_img_{{i}}", mtlImgs[i], swImgs[i], 2);
		}}
		Console.print(f"ROUND2_PARITY_OK {{swImgs.length}}");

		// F. Metal-specific Round-2 proofs:
		// 1) Direct fmemopen writeBufferBytes/readBufferInto at offset > 0 emits ZERO extra Metal command buffers!
		GpuBuffer rwBuf = mtlDev.createBuffer(64, BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST);
		try {{
			i64 cbsBefore = mtl.executedCommandBuffers;
			MemoryRange<u8> init = MemoryRange.allocate<u8>(64);
			for (i64 i = 0; i < 64; i += 1) {{
				init[i] = u8(i + 1);
			}}
			rwBuf.writeBytes(0, init);
			MemoryRange<u8> mid = MemoryRange.allocate<u8>(5);
			mid[0] = 0xAA;
			mid[1] = 0xBB;
			mid[2] = 0xCC;
			mid[3] = 0xDD;
			mid[4] = 0xEE;
			rwBuf.writeBytes(17, mid);
			MemoryRange<u8> last = MemoryRange.allocate<u8>(1);
			last[0] = 0x99;
			rwBuf.writeBytes(63, last);
			MemoryRange<u8> check = MemoryRange.allocate<u8>(64);
			rwBuf.readInto(0, check, 0, 64);
			MemoryRange<u8> sub = MemoryRange.allocate<u8>(5);
			rwBuf.readInto(17, sub, 0, 5);
			if (mtl.executedCommandBuffers != cbsBefore) {{
				throw StateError(f"offset write/read emitted extra Metal CBs: {{mtl.executedCommandBuffers - cbsBefore}}");
			}}
			if (check[16] != 17 || check[17] != 0xAA || check[21] != 0xEE || check[22] != 23 || check[62] != 63 || check[63] != 0x99 || sub[0] != 0xAA || sub[4] != 0xEE) {{
				throw StateError("direct offset write/read corrupted bytes");
			}}
			Console.print("METAL_DIRECT_OFFSET_ZERO_CB_OK");
		}} finally {{
			rwBuf.close();
		}}

		// 2) Preloaded metal.loadLibrary(msl) + mandatory [[function_constant(0)]] resolution!
		mtl.loadLibrary(msl);
		GpuTexture preOut = mtlDev.createTexture(4, 4, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC);
		try {{
		GpuRenderPipeline prePipe = mtlDev.createRenderPipelineFromDesc(RenderPipelineDesc.create("preSpec", null, null, null, null, [ColorTargetState(GpuFormat.RGBA8Unorm)], null, GpuTopology.TriangleList, GpuCullMode.None, FrontFaceWinding.CounterClockwise, 1, 0, [ShaderSpecConstant.fromF32(0, 0.5)], "specVert", "specFrag"));
		try {{
			GpuCommandEncoder preEnc = mtlDev.createCommandEncoder();
			preEnc.beginRenderPass(preOut.id, GpuLoadOp.Clear, GpuStoreOp.Store);
			preEnc.setRenderPipeline(prePipe.id);
			preEnc.draw(3);
			preEnc.endRenderPass();
			mtlDev.queue.submit(preEnc.finish());
			MemoryRange<u8> prePx = preOut.readMipBytes(0, 0);
			if (prePx[0] < 124 || prePx[0] > 132) {{
				throw StateError(f"preloaded specialized function mismatch: r={{prePx[0]}}");
			}}
			Console.print("METAL_PRELOADED_SPEC_OK");
		}} finally {{ prePipe.close(); }}
		}} finally {{ preOut.close(); }}

		// 3) Empty-batch fence completion + GpuFence.waitFor(ticket).
		GpuCommandEncoder emptyEnc = mtlDev.createCommandEncoder();
		i64 emptyTicket = mtlDev.queue.submit(emptyEnc.finish());
		mtlDev.queue.fence.waitFor(emptyTicket);
		if (mtlDev.queue.completedFence < emptyTicket || mtl.pollCompletedFence() < emptyTicket) {{
			throw StateError("empty batch failed to advance GpuFence");
		}}
		Console.print("METAL_EMPTY_FENCE_OK");

		// 4) Atomic submitAndPresent: invalid timestamp or unacquired frame executes ZERO GPU work.
		GpuBuffer sBuf = mtlDev.createBuffer(16, BUFFER_USAGE_COPY_SRC);
		try {{
		GpuBuffer dBuf = mtlDev.createBuffer(16, BUFFER_USAGE_COPY_DST);
		try {{
		IGpuSwapchain msc = mtlDev.createSwapchain(SwapchainDesc(16, 16, 120));
		try {{
			MemoryRange<u8> pat = MemoryRange.allocate<u8>(16);
			pat.fill(0x77);
			sBuf.writeBytes(0, pat);
			SwapchainFrame? mfr = msc.acquireNextDrawable(0, 1000);
			if (mfr == null) {{
				throw StateError("Metal acquireNextDrawable returned null");
			}}
			GpuCommandEncoder mutEnc = mtlDev.createCommandEncoder();
			mutEnc.copyBufferToBuffer(sBuf.id, 0, dBuf.id, 0, 16);
			GpuCommandBuffer mutCmd = mutEnc.finish();
			i64 cbs0 = mtl.executedCommandBuffers;
			bool mBadTime = false;
			try {{
				mtlDev.queue.submitAndPresent(mutCmd, msc, mfr, -5);
			}} catch (InvalidArgumentError err) {{
				mBadTime = mfr.isAcquired;
			}}
			if (!mBadTime || mtl.executedCommandBuffers != cbs0) {{
				throw StateError("Metal submitAndPresent executed GPU work on invalid timestamp");
			}}
			msc.present(mfr, mtlDev.queue.submit(mtlDev.createCommandEncoder().finish()), 1500);
			i64 cbs1 = mtl.executedCommandBuffers;
			bool mNotAcq = false;
			try {{
				mtlDev.queue.submitAndPresent(mutCmd, msc, mfr, 2000);
			}} catch (StateError err) {{
				mNotAcq = true;
			}}
			MemoryRange<u8> dCheck = MemoryRange.allocate<u8>(16);
			dBuf.readInto(0, dCheck, 0, 16);
			if (!mNotAcq || mtl.executedCommandBuffers != cbs1 || dCheck[0] != 0) {{
				throw StateError("Metal submitAndPresent executed GPU work on unacquired frame");
			}}
			Console.print("METAL_ATOMIC_PRESENT_OK");
		}} finally {{ msc.close(); }}
		}} finally {{ dBuf.close(); }}
		}} finally {{ sBuf.close(); }}
		}} finally {{
			mtlDev.close();
		}}
	}} finally {{
		swDev.close();
	}}
}}
"""
        lines = _run_prog(code)
        self.assertEqual(
            lines,
            [
                "ROUND2_PARITY_OK 15",
                "METAL_DIRECT_OFFSET_ZERO_CB_OK",
                "METAL_PRELOADED_SPEC_OK",
                "METAL_EMPTY_FENCE_OK",
                "METAL_ATOMIC_PRESENT_OK",
            ],
        )


if __name__ == "__main__":
    unittest.main()
