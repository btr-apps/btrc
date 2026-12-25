"""Live macOS Apple Metal `MetalGpuBackend` execution tests and cross-target `Library.GPU` checks.

Compiles a real btrc `@gpu(compute)` shader with `--target metal`, loads it onto the real
Apple Silicon / macOS Metal GPU through `Library.GPU.MetalBackend` (`MTLDevice`, `MTLCommandQueue`,
`MTLBuffer`, `MTLTexture`, `MTLLibrary`, `MTLComputePipelineState`, `MTLComputeCommandEncoder`,
`MTLBlitCommandEncoder`), dispatches live GPU compute kernels, reads back exact GPU-computed
`f32` outputs, and verifies `Library.GPU` stays 100% green on `target="windows"` and `target="web"`.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_stdlib_metal.py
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
from native_macos import live_metal  # noqa: E402
from manifests import manifest  # noqa: E402


class TestStdlibMetal(unittest.TestCase):
    def _run_prog(self, code: str) -> list[str]:
        with tempfile.TemporaryDirectory(prefix="btrc-metal-live-") as raw:
            td = Path(raw)
            pkg = td / "MetalApp"
            pkg.mkdir()
            (pkg / "btrc.toml").write_text(manifest("MetalApp", "Library.Core", "Library.System", "Library.GPU"))
            (pkg / "Main.btrc").write_text(code)
            res = build(pkg, td / "store", jobs=4)
            if res.diagnostics:
                raise AssertionError("\n".join(res.diagnostics))
            proc = subprocess.run(
                [res.executable],
                capture_output=True,
                text=True,
                timeout=30,
                env={**os.environ, "BTRC_GUI_BACKGROUND": "1"},
            )
            if proc.returncode != 0:
                raise AssertionError(f"exit={proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
            return proc.stdout.splitlines()

    def test_gpu_cross_target_windows_and_web_check_only(self):
        """Verifies `MetalBackend.btrc` and `RawMetal` are Apple-gated so Windows/Web stay green."""
        with tempfile.TemporaryDirectory(prefix="btrc-gpu-xtarget-") as raw:
            td = Path(raw)
            gpu_copy = td / "GpuCopy"
            shutil.copytree(ROOT / "stdlib" / "GPU", gpu_copy)
            app = td / "CrossGpuApp"
            app.mkdir()
            (app / "btrc.toml").write_text(manifest("CrossGpuApp", "Library.Core", "Library.GPU"))
            (app / "Main.btrc").write_text(
                "import Library.GPU.Device;\n"
                "import Library.GPU.Formats;\n"
                "import Library.GPU.PipelineState;\n\n"
                "void main() {\n"
                "\tGpuDevice dev = GpuDevice.createSoftware();\n"
                "\ttry {\n"
                "\t\tConsole.print(dev.adapterInfo.kind == GpuBackendKind.Software && bytesPerPixel(GpuFormat.RGBA8Unorm) == 4);\n"
                "\t} finally {\n"
                "\t\tdev.close();\n"
                "\t}\n"
                "}\n"
            )
            from test_stdlib_gpu_xplat import cross_target_sdkroot
            for tgt in ("windows", "web"):
                with self.subTest(target=tgt), cross_target_sdkroot(tgt, td):
                    r_gpu = build(gpu_copy, td / f"store_gpu_{tgt}", target=tgt, jobs=2, check_only=True)
                    self.assertEqual(r_gpu.diagnostics, [], r_gpu.diagnostics)
                    r_app = build(app, td / f"store_app_{tgt}", target=tgt, jobs=2, check_only=True)
                    self.assertEqual(r_app.diagnostics, [], r_app.diagnostics)

    @live_metal
    def test_live_macos_metal_backend_btrc_compute_shader_buffers_and_textures(self):
        """Compiles a real btrc `@gpu(compute)` kernel to MSL and executes it live on the macOS Metal GPU."""
        # 1. Compile a real btrc `@gpu(compute)` shader with `--target metal`!
        with tempfile.TemporaryDirectory(prefix="btrc-metal-shader-") as raw:
            td = Path(raw)
            sh_pkg = td / "LiveShader"
            sh_pkg.mkdir()
            (sh_pkg / "btrc.toml").write_text(manifest("LiveShader"))
            (sh_pkg / "MathKernel.btrc").write_text(
                "@gpu(compute)\n"
                "public void fmaKernel(ReadBuffer<f32> a, ReadBuffer<f32> b, ReadWriteBuffer<f32> out) {\n"
                "\tu32 i = Gpu.globalId().x;\n"
                "\tout[i] = a[i] * 3.0 + b[i] + 1.5;\n"
                "}\n"
            )
            r_msl = build(sh_pkg, td / "store_msl", target="metal", jobs=2)
            self.assertEqual(r_msl.diagnostics, [], r_msl.diagnostics)
            msl_src = Path(r_msl.outputs[0]).read_text()
            self.assertIn("LiveShader_qMathKernel_qfmaKernel", msl_src)
            msl_lit = json.dumps(msl_src)

            # 2. Also exercise a shader with inline constant uniform bytes via dispatchComputeThreads
            scale_msl = json.dumps(
                "#include <metal_stdlib>\n"
                "using namespace metal;\n"
                "kernel void scaleAdd(\n"
                "    device const float* src [[buffer(0)]],\n"
                "    device float* dst [[buffer(1)]],\n"
                "    constant float& factor [[buffer(2)]],\n"
                "    uint tid [[thread_position_in_grid]]) {\n"
                "    dst[tid] = src[tid] * factor + 10.0f;\n"
                "}\n"
            )
            tex_fill_msl = json.dumps(
                "#include <metal_stdlib>\n"
                "using namespace metal;\n"
                "kernel void fillTex(\n"
                "    texture2d<float, access::write> outTex [[texture(0)]],\n"
                "    uint2 gid [[thread_position_in_grid]]) {\n"
                "    outTex.write(float4(1.0f, 0.0f, 0.5f, 1.0f), gid);\n"
                "}\n"
            )

            lines = self._run_prog(f"""
import Library.Core.Bytes.Bytes;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.Core.Collections.Handle;
import Library.GPU.MetalBackend;
import Library.GPU.PipelineDesc;
import Library.GPU.PipelineState;
import Library.GPU.RenderPassDesc;
import Library.GPU.ShaderModule;

void main() {{
	MetalGpuBackend metal = MetalGpuBackend.open();
	GpuDevice dev = GpuDevice.create(metal);
	try {{
		// 0. Real hardware maxBufferLength exposed truthfully without artificial 256 MiB clamp
		Console.print(!metal.adapterInfo.name.isEmpty && metal.maxBufferLength > 0 && dev.limits.maxBufferBytes == metal.maxBufferLength && dev.adapterInfo.kind == GpuBackendKind.Metal && !dev.adapterInfo.isSoftware);

		// 0b. Truthful compute/render pipeline & draw errors (never silent null-PSO or no-op draw!)
		bool emptyEntryRejected = false;
		try {{
			GpuComputePipeline ep = dev.createComputePipeline(ShaderModule.fromLibrary("", GpuShaderStage.Compute, 16, 1, 1), "empty");
			ep.close();
		}} catch (InvalidArgumentError e) {{
			emptyEntryRejected = true;
		}}
		bool noLibRejected = false;
		try {{
			GpuComputePipeline nl = dev.createComputePipeline(ShaderModule.fromLibrary("LiveShader_qMathKernel_qfmaKernel", GpuShaderStage.Compute, 16, 1, 1), "nolib");
			nl.close();
		}} catch (StateError e) {{
			noLibRejected = true;
		}}
		bool renderPipeRejected = false;
		try {{
			GpuRenderPipeline rp = dev.createRenderPipeline(RenderPipelineDesc(ShaderModule.fromLibrary("missingVert", GpuShaderStage.Vertex), ShaderModule.fromLibrary("missingFrag", GpuShaderStage.Pixel), label = "rp"));
			rp.close();
		}} catch (StateError e) {{
			renderPipeRejected = true;
		}}
		Console.print(emptyEntryRejected && noLibRejected && renderPipeRejected);

		// 1. Load btrc-compiled Metal shader and verify unknown entryPoint throws StateError before creating valid pipeline
		metal.loadLibrary({msl_lit});
		bool missingFnRejected = false;
		try {{
			GpuComputePipeline mf = dev.createComputePipeline(ShaderModule.fromLibrary("no_such_kernel_entry", GpuShaderStage.Compute, 16, 1, 1), "missing");
			mf.close();
		}} catch (StateError e) {{
			missingFnRejected = true;
		}}
		GpuComputePipeline fmaPipe = dev.createComputePipeline(ShaderModule.fromLibrary("LiveShader_qMathKernel_qfmaKernel", GpuShaderStage.Compute, 16, 1, 1), "fma");
		try {{
			i64 count = 64;
			i64 byteLen = count * 4;
			GpuBuffer bufA = dev.createBuffer(byteLen, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_DST | BUFFER_USAGE_COPY_SRC, 256, "a");
			try {{
				GpuBuffer bufB = dev.createBuffer(byteLen, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_DST | BUFFER_USAGE_COPY_SRC, 256, "b");
				try {{
					GpuBuffer bufOut = dev.createBuffer(byteLen, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST | BUFFER_USAGE_MAP_READ, 256, "out");
					try {{
						GpuBuffer bufCopy = dev.createBuffer(byteLen, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST | BUFFER_USAGE_MAP_READ, 256, "copy");
						try {{
							MemoryRange<u8> aBytes = MemoryRange.allocate<u8>(byteLen);
				MemoryRange<u8> bBytes = MemoryRange.allocate<u8>(byteLen);
				for (i64 i = 0; i < count; i += 1) {{
					Bytes.writeF32LE(aBytes, i * 4, f32(i) * 0.5);
					Bytes.writeF32LE(bBytes, i * 4, f32(i) * 2.0);
				}}
				bufA.writeBytes(0, aBytes);
				// Exercise offset write on bufB (first half + second half)
				bufB.writeBytes(0, bBytes.slice(0, byteLen / 2));
				bufB.writeBytes(byteLen / 2, bBytes.slice(byteLen / 2, byteLen / 2));

				// Batched submit: 2 consecutive compute dispatches (chained bufA/bufB -> bufOut -> bufCopy -> bufOut)
				// + 2 buffer blits must execute in ONE single MTLCommandBuffer!
				i64 cmdBufsBefore = metal.executedCommandBuffers;
				GpuCommandEncoder enc = dev.createCommandEncoder("fma-batched-pass");
				enc.beginComputePass();
				enc.setComputePipeline(fmaPipe.id);
				enc.bindBuffer(0, bufA.id);
				enc.bindBuffer(1, bufB.id);
				enc.bindBuffer(2, bufOut.id);
				enc.dispatch(4, 1, 1);
				// Second consecutive dispatch in same compute encoder: bufOut*3 + bufB + 1.5 -> bufCopy
				enc.bindBuffer(0, bufOut.id);
				enc.bindBuffer(1, bufB.id);
				enc.bindBuffer(2, bufCopy.id);
				enc.dispatch(4, 1, 1);
				enc.endComputePass();
				// GPU blit CopyBufferToBuffer from bufOut -> bufA and bufCopy -> bufOut (2 blits in 1 blit encoder)
				enc.copyBufferToBuffer(bufOut.id, 0, bufA.id, 0, byteLen);
				enc.copyBufferToBuffer(bufCopy.id, 0, bufOut.id, 0, byteLen);
				i64 fenceVal = dev.queue.submit(enc.finish());
				bool singleCmdBuf = (metal.executedCommandBuffers - cmdBufsBefore) == 1;

				MemoryRange<u8> resPass1 = bufA.readBytes(0, byteLen);
				MemoryRange<u8> resPass2 = bufOut.readBytes(0, byteLen);
				// Also test offset readback on last 4 floats
				MemoryRange<u8> tail = bufCopy.readBytes((count - 4) * 4, 16);
				bool fmaExact = missingFnRejected && singleCmdBuf && fenceVal == 1 && dev.executed.dispatches == 2 && dev.executed.copies == 2;
				for (i64 i = 0; i < count; i += 1) {{
					f32 pass1Exp = (f32(i) * 0.5) * 3.0 + (f32(i) * 2.0) + 1.5;
					f32 pass2Exp = pass1Exp * 3.0 + (f32(i) * 2.0) + 1.5;
					f32 got1 = Bytes.readF32LE(resPass1, i * 4);
					f32 got2 = Bytes.readF32LE(resPass2, i * 4);
					if (Math.absFloat(f64(got1 - pass1Exp)) > 1e-4 || Math.absFloat(f64(got2 - pass2Exp)) > 1e-4) {{
						fmaExact = false;
					}}
				}}
				f32 tail0 = Bytes.readF32LE(tail, 0);
				f32 exp60p1 = (60.0 * 0.5) * 3.0 + (60.0 * 2.0) + 1.5;
				f32 exp60p2 = exp60p1 * 3.0 + (60.0 * 2.0) + 1.5;
				Console.print(fmaExact && Math.absFloat(f64(tail0 - exp60p2)) <= 1e-4);

				// Restore bufA for scaleAdd test
				bufA.writeBytes(0, aBytes);

				// Mid-batch abort safety: an open compute encoder followed by a failing command must call endEncoding
				// cleanly in finally without crashing Metal or bumping executed.dispatches / executedCommandBuffers!
				i64 dispBeforeAbort = dev.executed.dispatches;
				i64 cbBeforeAbort = metal.executedCommandBuffers;
				bool midBatchAbortOk = false;
				GpuBuffer gone = dev.createBuffer(16, BUFFER_USAGE_COPY_DST);
				Handle<GpuBuffer> goneId = gone.id;
				gone.close();
				GpuCommandEncoder abortEnc = dev.createCommandEncoder("mid-batch-abort");
				abortEnc.beginComputePass();
				abortEnc.setComputePipeline(fmaPipe.id);
				abortEnc.bindBuffer(0, bufA.id);
				abortEnc.bindBuffer(1, bufB.id);
				abortEnc.bindBuffer(2, bufOut.id);
				abortEnc.dispatch(1, 1, 1);
				abortEnc.endComputePass();
				abortEnc.copyBufferToBuffer(bufOut.id, 0, goneId, 0, 16);
				try {{
					dev.queue.submit(abortEnc.finish());
				}} catch (StateError e) {{
					midBatchAbortOk = dev.executed.dispatches == dispBeforeAbort && metal.executedCommandBuffers == cbBeforeAbort;
				}}

				// 2. Direct dispatchComputeThreads with inline constant uniform bytes (non-multiple-of-16 grid = 37 threads)
				Handle<GpuComputePipeline> scalePid = metal.compileComputePipeline({scale_msl}, "scaleAdd", 32, 1, 1);
				MemoryRange<u8> factorBytes = MemoryRange.allocate<u8>(4);
				Bytes.writeF32LE(factorBytes, 0, 4.0);
				metal.dispatchComputeThreads(scalePid, [bufA.id, bufOut.id], 37, 1, 1, 16, 1, 1, factorBytes, 2);
				MemoryRange<u8> scaled = bufOut.readBytes(0, 37 * 4);
				bool scaleExact = true;
				for (i64 i = 0; i < 37; i += 1) {{
					f32 exp = (f32(i) * 0.5) * 4.0 + 10.0;
					f32 got = Bytes.readF32LE(scaled, i * 4);
					if (Math.absFloat(f64(got - exp)) > 1e-5) {{
						scaleExact = false;
					}}
				}}
				Console.print(midBatchAbortOk && scaleExact && dev.executed.dispatches == 3);
						}} finally {{
							bufCopy.close();
						}}
					}} finally {{
						bufOut.close();
					}}
				}} finally {{
					bufB.close();
				}}
			}} finally {{
				bufA.close();
			}}
		}} finally {{
			fmaPipe.close();
		}}

		// 3. Real MTLTexture allocation + Clear + CopyBufferToTexture + CopyTextureToBuffer + readMipBytes
		GpuTexture tex = dev.createTexture(8, 4, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_COPY_SRC | TEXTURE_USAGE_RENDER_TARGET, 1, 1, "rt");
		try {{
			GpuBuffer stage = dev.createBuffer(tex.mipByteSize(0), BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST, 256, "stage");
			try {{
				GpuCommandEncoder enc2 = dev.createCommandEncoder("tex-pass");
				enc2.beginRenderPass(ColorAttachmentDesc(tex.id, clearColor = f32x4(0.0, 1.0, 0.0, 1.0)));
				enc2.endRenderPass();
				enc2.copyTextureToBuffer(TextureRegion(tex.id, 0, 0, 8, 4), BufferRows(stage.id, 0, tex.mipRowPitch(0)));
				dev.queue.submit(enc2.finish());
				MemoryRange<u8> mip0 = tex.readMipBytes(0, 0);
				MemoryRange<u8> rb = stage.readBytes(0, 16);
				// Truthful Draw / DrawIndexed rejection (never silently bumps executed.draws!)
				bool drawRejected = false;
				GpuCommandEncoder drawEnc = dev.createCommandEncoder("bad-draw");
				drawEnc.beginRenderPass(ColorAttachmentDesc(tex.id, GpuLoadOp.Load));
				drawEnc.draw(3);
				drawEnc.endRenderPass();
				try {{
					dev.queue.submit(drawEnc.finish());
				}} catch (StateError e) {{
					drawRejected = dev.executed.draws == 0;
				}}
				bool drawIdxRejected = false;
				GpuCommandEncoder drawIdxEnc = dev.createCommandEncoder("bad-draw-idx");
				drawIdxEnc.beginRenderPass(ColorAttachmentDesc(tex.id, GpuLoadOp.Load));
				drawIdxEnc.drawIndexed(3);
				drawIdxEnc.endRenderPass();
				try {{
					dev.queue.submit(drawIdxEnc.finish());
				}} catch (StateError e) {{
					drawIdxRejected = dev.executed.draws == 0;
				}}
				Console.print(drawRejected && drawIdxRejected && mip0[0] == 0 && mip0[1] == 255 && mip0[2] == 0 && mip0[3] == 255 && rb[0] == 0 && rb[1] == 255 && rb[2] == 0 && rb[3] == 255);
			}} finally {{
				stage.close();
			}}
		}} finally {{
			tex.close();
		}}

		// 4. Non-buffer-backed mipmapped MTLTexture (mipLevels = 2, arrayLayers = 1):
		//    GPU compute write + blitTextureToBuffer readback AND CopyBufferToTexture sub-rect blitBufferToTexture on mip 1!
		Handle<GpuComputePipeline> fillPid = metal.compileComputePipeline({tex_fill_msl}, "fillTex", 4, 4, 1);
		GpuTexture mipTex = dev.createTexture(8, 8, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_STORAGE | TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_COPY_SRC | TEXTURE_USAGE_RENDER_TARGET, 2, 1, "mip2");
		try {{
			metal.dispatchComputeResources(fillPid, [], [mipTex.id], 8, 8, 1, 4, 4, 1);
			MemoryRange<u8> mipBytes = mipTex.readMipBytes(0, 0);
			// Expect R=255, G=0, B=128 (0.5f -> 128), A=255 written directly by GPU shader into non-buffer-backed MTLTexture!
			bool mipSyncOk = mipBytes[0] == 255 && mipBytes[1] == 0 && (mipBytes[2] == 127 || mipBytes[2] == 128) && mipBytes[3] == 255;

			// Upload 2x2 sub-rect at (x=1, y=2) on last mip (mip 1 is 4x4) via CopyBufferToTexture -> exercises blitBufferToTexture with srcBytesPerImage=0!
			GpuBuffer subBuf = dev.createBuffer(16, BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST, 4, "sub-mip1");
			try {{
				MemoryRange<u8> patch = MemoryRange.allocate<u8>(16);
				for (i64 p = 0; p < 4; p += 1) {{
					patch[p * 4] = 10;
					patch[p * 4 + 1] = 20;
					patch[p * 4 + 2] = 30;
					patch[p * 4 + 3] = 255;
				}}
				subBuf.writeBytes(0, patch);
				GpuCommandEncoder encMip = dev.createCommandEncoder("mip1-subrect");
				encMip.beginRenderPass(ColorAttachmentDesc(mipTex.id, clearColor = f32x4(0.0, 0.0, 1.0, 1.0)));
				encMip.endRenderPass();
				encMip.copyBufferToTexture(BufferRows(subBuf.id, 0, 8), TextureRegion(mipTex.id, 1, 2, 2, 2, 1));
				dev.queue.submit(encMip.finish());
				MemoryRange<u8> mip0Clear = mipTex.readMipBytes(0, 0);
				MemoryRange<u8> mip1Bytes = mipTex.readMipBytes(1, 0);
				i64 m1Pitch = mipTex.mipRowPitch(1);
				i64 pixOff = 2 * m1Pitch + 1 * 4;
				bool subRectOk = mip0Clear[0] == 0 && mip0Clear[1] == 0 && mip0Clear[2] == 255 && mip0Clear[3] == 255
					&& mip1Bytes[pixOff] == 10 && mip1Bytes[pixOff + 1] == 20 && mip1Bytes[pixOff + 2] == 30 && mip1Bytes[pixOff + 3] == 255;
				Console.print(mipSyncOk && subRectOk);
			}} finally {{
				subBuf.close();
			}}
		}} finally {{
			mipTex.close();
		}}

		// 5. Unaligned 3-byte offset buffer write/read, with a copy of the 4 bytes around them
		GpuBuffer uBufA = dev.createBuffer(19, BUFFER_USAGE_COPY_DST | BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_MAP_READ, 4, "unaligned-a");
		try {{
			GpuBuffer uBufB = dev.createBuffer(19, BUFFER_USAGE_COPY_DST | BUFFER_USAGE_MAP_READ, 4, "unaligned-b");
			try {{
				MemoryRange<u8> three = MemoryRange.allocate<u8>(3);
				three[0] = 0x11;
				three[1] = 0x22;
				three[2] = 0x33;
				uBufA.writeBytes(5, three);
				GpuCommandEncoder encU = dev.createCommandEncoder("unaligned-copy");
				bool oddCopyRejected = false;
				try {{ encU.copyBufferToBuffer(uBufA.id, 5, uBufB.id, 7, 3); }} catch (InvalidArgumentError e) {{ oddCopyRejected = true; }}
				encU.copyBufferToBuffer(uBufA.id, 4, uBufB.id, 8, 4);
				dev.queue.submit(encU.finish());
				MemoryRange<u8> gotU = uBufB.readBytes(9, 3);
				// Unaligned CopyBufferToTexture into a buffer-backed R8Unorm texture (CPU fallback path):
				// must still increment dev.executed.copies and write exact sub-rect pixel bytes!
				GpuTexture r8Tex = dev.createTexture(4, 4, GpuFormat.R8Unorm, TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_COPY_SRC, 1, 1, "r8-unaligned");
				bool unalignedTexCopyOk = false;
				try {{
					i64 copiesBefore = dev.executed.copies;
					GpuCommandEncoder encUnalignTex = dev.createCommandEncoder("unaligned-buf-to-tex");
					encUnalignTex.copyBufferToTexture(BufferRows(uBufA.id, 5, 3), TextureRegion(r8Tex.id, 1, 2, 3, 1));
					dev.queue.submit(encUnalignTex.finish());
					MemoryRange<u8> r8Bytes = r8Tex.readMipBytes(0, 0);
					i64 r8Pitch = r8Tex.mipRowPitch(0);
					i64 rowOff = 2 * r8Pitch;
					unalignedTexCopyOk = (dev.executed.copies - copiesBefore) == 1
						&& r8Bytes[rowOff + 1] == 0x11 && r8Bytes[rowOff + 2] == 0x22 && r8Bytes[rowOff + 3] == 0x33;
				}} finally {{
					r8Tex.close();
				}}
				Console.print(oddCopyRejected && gotU[0] == 0x11 && gotU[1] == 0x22 && gotU[2] == 0x33 && unalignedTexCopyOk);
			}} finally {{
				uBufB.close();
			}}
		}} finally {{
			uBufA.close();
		}}

		// 6. Invalid MSL + hardware limit validation guards (tg < 0, uniformSlot < 0, uniformBytes > 4096)
		bool badMslRejected = false;
		try {{
			metal.loadLibrary("this is not valid metal shading language !!!");
		}} catch (InvalidArgumentError e) {{
			badMslRejected = true;
		}}
		bool badTgRejected = false;
		try {{
			metal.dispatchComputeThreads(fillPid, [], 4, 1, 1, -1, 1, 1);
		}} catch (InvalidArgumentError e) {{
			badTgRejected = true;
		}}
		bool badSlotRejected = false;
		try {{
			metal.dispatchComputeThreads(fillPid, [], 4, 1, 1, 1, 1, 1, MemoryRange.allocate<u8>(4), -1);
		}} catch (InvalidArgumentError e) {{
			badSlotRejected = true;
		}}
		bool bigUniformRejected = false;
		try {{
			metal.dispatchComputeThreads(fillPid, [], 4, 1, 1, 1, 1, 1, MemoryRange.allocate<u8>(4097), 0);
		}} catch (InvalidArgumentError e) {{
			bigUniformRejected = true;
		}}
		Console.print(badMslRejected && badTgRejected && badSlotRejected && bigUniformRejected);
	}} finally {{
		dev.close();
	}}
}}
""")
            self.assertEqual(lines, ["true", "true", "true", "true", "true", "true", "true", "true"])

    @live_metal
    def test_live_metal_simultaneous_buffer0_and_texture0_bind_slots(self):
        """Verifies Metal compute binds [[buffer(0)]], [[texture(0)]], and [[texture(1)]] simultaneously."""
        tint_msl = json.dumps(
            "#include <metal_stdlib>\n"
            "using namespace metal;\n"
            "kernel void tintCopy(\n"
            "    texture2d<float, access::read> src [[texture(0)]],\n"
            "    texture2d<float, access::write> dst [[texture(1)]],\n"
            "    constant float4& params [[buffer(0)]],\n"
            "    uint2 gid [[thread_position_in_grid]]) {\n"
            "    if (gid.x >= dst.get_width() || gid.y >= dst.get_height()) { return; }\n"
            "    float4 c = src.read(gid);\n"
            "    dst.write(clamp(c * params, 0.0f, 1.0f), gid);\n"
            "}\n"
        )
        lines = self._run_prog(f"""
import Library.Core.Bytes.Bytes;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.Core.Collections.Handle;
import Library.GPU.MetalBackend;
import Library.GPU.PipelineState;
import Library.GPU.RenderPassDesc;
import Library.GPU.ShaderModule;

void main() {{
	MetalGpuBackend metal = MetalGpuBackend.open();
	GpuDevice dev = GpuDevice.create(metal);
	try {{
		// A device has 16 slots, or fewer if the program asks for fewer.
		GpuDevice fewer = GpuDevice.create(MetalGpuBackend.open(), GpuLimits(maxBindGroups = 4));
		bool limitsOk = dev.limits.maxBindGroups == 16 && fewer.limits.maxBindGroups == 4;
		fewer.close();

		metal.loadLibrary({tint_msl});
		GpuComputePipeline pipe = dev.createComputePipeline(ShaderModule.fromLibrary("tintCopy", GpuShaderStage.Compute, 4, 4, 1), "tint");
		try {{
			GpuTexture srcTex = dev.createTexture(8, 8, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_RENDER_TARGET, 1, 1, "src");
			try {{
				GpuTexture dstTex = dev.createTexture(8, 8, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_STORAGE | TEXTURE_USAGE_COPY_SRC | TEXTURE_USAGE_RENDER_TARGET, 1, 1, "dst");
				try {{
					GpuBuffer paramsBuf = dev.createBuffer(16, BUFFER_USAGE_UNIFORM | BUFFER_USAGE_COPY_DST, 16, "params");
					try {{
						// Scale RGBA (0.8, 0.4, 1.0, 1.0) by (0.5, 1.0, 0.25, 1.0) => (0.4, 0.4, 0.25, 1.0) => ~(102, 102, 64, 255)
						MemoryRange<u8> pBytes = MemoryRange.allocate<u8>(16);
						Bytes.writeF32LE(pBytes, 0, 0.5);
						Bytes.writeF32LE(pBytes, 4, 1.0);
						Bytes.writeF32LE(pBytes, 8, 0.25);
						Bytes.writeF32LE(pBytes, 12, 1.0);
						paramsBuf.writeBytes(0, pBytes);

						// 1. GpuCommandEncoder compute pass binding BOTH [[texture(0)]] AND [[buffer(0)]] (plus [[texture(1)]])!
						GpuCommandEncoder enc = dev.createCommandEncoder("coexist-slots");
						enc.beginRenderPass(ColorAttachmentDesc(srcTex.id, clearColor = f32x4(0.8, 0.4, 1.0, 1.0)));
						enc.endRenderPass();
						enc.beginComputePass();
						enc.setComputePipeline(pipe.id);
						enc.bindTexture(0, srcTex.id);
						enc.bindTexture(1, dstTex.id);
						enc.bindBuffer(0, paramsBuf.id);
						enc.dispatch(2, 2, 1);
						enc.endComputePass();
						dev.queue.submit(enc.finish());

						MemoryRange<u8> out0 = dstTex.readMipBytes(0, 0);
						i64 pitch = dstTex.mipRowPitch(0);
						i64 lastOff = 7 * pitch + 7 * 4;
						bool encOk = out0[0] >= 101 && out0[0] <= 103
							&& out0[1] >= 101 && out0[1] <= 103
							&& out0[2] >= 63 && out0[2] <= 65
							&& out0[3] == 255
							&& out0[lastOff] >= 101 && out0[lastOff] <= 103
							&& out0[lastOff + 2] >= 63 && out0[lastOff + 2] <= 65;

						// 2. Direct dispatchComputeResources binding bufferIds=[paramsBuf.id] and textureIds=[srcTex.id, dstTex.id]
						Bytes.writeF32LE(pBytes, 0, 0.25);
						Bytes.writeF32LE(pBytes, 4, 0.5);
						Bytes.writeF32LE(pBytes, 8, 0.75);
						Bytes.writeF32LE(pBytes, 12, 1.0);
						paramsBuf.writeBytes(0, pBytes);
						metal.dispatchComputeResources(pipe.id, [paramsBuf.id], [srcTex.id, dstTex.id], 8, 8, 1, 4, 4, 1);
						MemoryRange<u8> out1 = dstTex.readMipBytes(0, 0);
						// (0.8*0.25=0.2 -> 51, 0.4*0.5=0.2 -> 51, 1.0*0.75=0.75 -> 191, 1.0 -> 255)
						bool directOk = out1[0] >= 50 && out1[0] <= 52
							&& out1[1] >= 50 && out1[1] <= 52
							&& out1[2] >= 190 && out1[2] <= 192
							&& out1[3] == 255;

						// 3. Passing a closed buffer's ID to dispatchComputeResources must throw StateError,
						//    and invalid dimensions must report dispatchComputeResources in InvalidArgumentError
						GpuBuffer gone = dev.createBuffer(16, BUFFER_USAGE_UNIFORM);
						Handle<GpuBuffer> goneId = gone.id;
						gone.close();
						bool closedRejected = false;
						try {{
							metal.dispatchComputeResources(pipe.id, [goneId], [srcTex.id, dstTex.id], 8, 8, 1);
						}} catch (StateError e) {{
							closedRejected = true;
						}}
						bool opNameOk = false;
						try {{
							metal.dispatchComputeResources(pipe.id, [], [], 0, 1, 1);
						}} catch (InvalidArgumentError e) {{
							opNameOk = e.message().contains("dispatchComputeResources");
						}}

						Console.print(limitsOk && encOk && directOk && closedRejected && opNameOk);
					}} finally {{
						paramsBuf.close();
					}}
				}} finally {{
					dstTex.close();
				}}
			}} finally {{
				srcTex.close();
			}}
		}} finally {{
			pipe.close();
		}}
	}} finally {{
		dev.close();
	}}
}}
""")
        self.assertEqual(lines, ["true"])

    @live_metal
    def test_consecutive_compute_passes_do_not_leak_metal_bindings(self):
        """Regression: EndComputePass/BeginComputePass end the active MTLComputeCommandEncoder
        so Pass 1's Metal buffer/texture bindings cannot leak into Pass 2 while staying in 1 MTLCommandBuffer."""
        msl = json.dumps(
            "#include <metal_stdlib>\n"
            "using namespace metal;\n"
            "kernel void passOne(\n"
            "    device const uint *in0 [[buffer(0)]],\n"
            "    device uint *out1 [[buffer(1)]],\n"
            "    texture2d<float, access::read> tex0 [[texture(0)]],\n"
            "    texture2d<float, access::write> tex1 [[texture(1)]],\n"
            "    uint gid [[thread_position_in_grid]]) {\n"
            "    out1[gid] = in0[gid] + 10u + tex0.get_width();\n"
            "    if (gid < 4u) { tex1.write(float4(1.0f, 0.5f, 0.25f, 1.0f), uint2(gid, 0u)); }\n"
            "}\n"
            "kernel void passTwoProbe(\n"
            "    device uint *out0 [[buffer(0)]],\n"
            "    texture2d<float, access::read> tex0 [[texture(0)]],\n"
            "    texture2d<float, access::read> optTex1 [[texture(1)]],\n"
            "    uint gid [[thread_position_in_grid]]) {\n"
            "    bool t0Ok = !is_null_texture(tex0) && tex0.get_width() == 8u;\n"
            "    bool t1Ok = !is_null_texture(optTex1) && optTex1.get_width() == 8u;\n"
            "    out0[gid] = (t0Ok && t1Ok) ? 777u : 100u;\n"
            "}\n"
        )
        lines = self._run_prog(f"""import Library.Core.Bytes.Bytes;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.Core.Collections.Handle;
import Library.GPU.MetalBackend;
import Library.GPU.PipelineState;
import Library.GPU.RenderPassDesc;
import Library.GPU.ShaderModule;

void main() {{
	MetalGpuBackend metal = MetalGpuBackend.open();
	GpuDevice dev = GpuDevice.create(metal);
	try {{
		metal.loadLibrary({msl});
		GpuComputePipeline p1 = dev.createComputePipeline(ShaderModule.fromLibrary("passOne", GpuShaderStage.Compute, 4, 1, 1), "p1");
		try {{
			GpuComputePipeline p2 = dev.createComputePipeline(ShaderModule.fromLibrary("passTwoProbe", GpuShaderStage.Compute, 4, 1, 1), "p2");
			try {{
				GpuBuffer inBuf = dev.createBuffer(16, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_DST, 4, "in0");
				try {{
					GpuBuffer out1 = dev.createBuffer(16, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_SRC, 4, "out1");
					try {{
						GpuBuffer probeOut = dev.createBuffer(16, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_SRC, 4, "probe");
						try {{
							GpuTexture tex0 = dev.createTexture(8, 8, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_RENDER_TARGET, 1, 1, "tex0");
							try {{
								GpuTexture tex1 = dev.createTexture(8, 8, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_STORAGE | TEXTURE_USAGE_SAMPLED, 1, 1, "tex1");
								try {{
									MemoryRange<u8> init = MemoryRange.allocate<u8>(16);
									for (i64 i = 0; i < 4; i += 1) {{
										Bytes.writeU32LE(init, i * 4, u32(i + 1));
									}}
									inBuf.writeBytes(0, init);

									i64 cmdBufsBefore = metal.executedCommandBuffers;
									i64 dispatchesBefore = metal.executed.dispatches;
									GpuCommandEncoder enc = dev.createCommandEncoder("two-compute-passes");
									bool staleRefused = false;
									for (i32 round = 0; round < 2; round += 1) {{
									enc.reset("two-compute-passes");
									// Pass 1 binds buffer(0)=inBuf, buffer(1)=out1, texture(0)=tex0, texture(1)=tex1
									enc.beginComputePass();
									enc.setComputePipeline(p1.id);
									enc.bindBuffer(0, inBuf.id);
									enc.bindBuffer(1, out1.id);
									enc.bindTexture(0, tex0.id);
									enc.bindTexture(1, tex1.id);
									enc.dispatch(1, 1, 1);
									enc.endComputePass();
									// Pass 2 binds buffer(0)=probeOut and texture(0)=tex0. In the first round nothing is at texture(1),
									// and the stale tex1 of pass 1 must not stand in for it.
									enc.beginComputePass();
									enc.setComputePipeline(p2.id);
									enc.bindBuffer(0, probeOut.id);
									enc.bindTexture(0, tex0.id);
									if (round == 1) {{ enc.bindTexture(1, tex0.id); }}
									enc.dispatch(1, 1, 1);
									enc.endComputePass();
									try {{ dev.queue.submit(enc.finish()); }} catch (StateError e) {{ staleRefused = round == 0; }}
									}}

									MemoryRange<u8> r1 = out1.readBytes(0, 16);
									MemoryRange<u8> r2 = probeOut.readBytes(0, 16);
									bool pass1Ok = Bytes.readU32LE(r1, 0) == 19 && Bytes.readU32LE(r1, 12) == 22;
									bool pass2Isolated = staleRefused && Bytes.readU32LE(r2, 0) == 777 && Bytes.readU32LE(r2, 12) == 777;
									bool singleCmdBuf = metal.executedCommandBuffers == cmdBufsBefore + 1
										&& metal.executed.dispatches == dispatchesBefore + 2;
									Console.print(pass1Ok && pass2Isolated && singleCmdBuf);
								}} finally {{
									tex1.close();
								}}
							}} finally {{
								tex0.close();
							}}
						}} finally {{
							probeOut.close();
						}}
					}} finally {{
						out1.close();
					}}
				}} finally {{
					inBuf.close();
				}}
			}} finally {{
				p2.close();
			}}
		}} finally {{
			p1.close();
		}}
	}} finally {{
		dev.close();
	}}
}}
""")
        self.assertEqual(lines, ["true"])


if __name__ == "__main__":
    unittest.main()
