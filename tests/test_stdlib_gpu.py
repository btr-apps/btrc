"""End-to-end tests for declarative `Library.GPU` (Step 17 Branch A).

Covers 5-backend `Formats` & 4-backend `PipelineState` (including `GpuResourceState` and
`GpuBackend` profiles), binary `ContainerHeaders`
codecs, `GpuCommandEncoder` pass state machine + NaN/Inf viewport guards, software reference
`GpuDevice` execution (overlapping copies, alignment-padding OOB isolation, closed-device
propagation, limit/index-buffer enforcement, NaN clear safety), `E0141` `@closes` compile checks,
`UploadRing` wrap-around/open-frame reset/monotonic fences, `ReadbackRing` tagged-union polling,
`TileStore` slot/request sync under cancellation/eviction, `FrameStream` foreign-slot
rejection + overflow-safe averaging, and cross-target GPU shader compilation across all 5 targets.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_stdlib_gpu.py tests/test_limits.py
"""

from __future__ import annotations

import os
import re
import shutil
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


def _build_gpu_prog(code: str, extra_deps: tuple[str, ...] = (), profile: str = ""):
    td = tempfile.TemporaryDirectory(prefix="btrc-gpu-std-")
    root = Path(td.name)
    pkg = root / "GpuTestApp"
    pkg.mkdir()
    deps = ("Library.Core", "Library.Geometry", "Library.System", "Library.GPU", *extra_deps)
    (pkg / "btrc.toml").write_text(manifest("GpuTestApp", *deps))
    (pkg / "Main.btrc").write_text(code)
    return td, build(pkg, root / "store", jobs=2, profile=profile)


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
    def test_formats_and_pipeline_state(self):
        lines = _run_gpu_prog("""import Library.Core.Bytes.ASCII;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.GPU.PipelineState;

void main() {
	bool fmtOk = bytesPerPixel(GpuFormat.R8Unorm) == 1
		&& bytesPerPixel(GpuFormat.RGBA8Unorm) == 4
		&& bytesPerPixel(GpuFormat.RGBA16Float) == 8
		&& bytesPerPixel(GpuFormat.RGBA32Float) == 16
		&& bytesPerPixel(GpuFormat.RGBA32Uint) == 16
		&& bytesPerPixel(GpuFormat.RGB10A2Unorm) == 4
		&& bytesPerPixel(GpuFormat.D32Float) == 4
		&& bytesPerPixel(GpuFormat.D24PlusStencil8) == 4
		&& channelCount(GpuFormat.RG16Float) == 2
		&& channelCount(GpuFormat.BGRA8UnormSrgb) == 4
		&& isSrgb(GpuFormat.RGBA8UnormSrgb) && isSrgb(GpuFormat.BGRA8UnormSrgb) && !isSrgb(GpuFormat.RGBA8Unorm)
		&& isDepth(GpuFormat.D32Float) && isDepth(GpuFormat.D24PlusStencil8) && !isDepth(GpuFormat.R32Float)
		&& isFloat(GpuFormat.R16Float) && isFloat(GpuFormat.D32Float) && !isFloat(GpuFormat.R32Uint)
		&& isInteger(GpuFormat.R32Uint) && isInteger(GpuFormat.RGBA32Uint) && !isInteger(GpuFormat.R8Unorm);

	bool pitchOk = (rowPitch(GpuFormat.RGBA8Unorm, 1) || -1) == 256
		&& (rowPitch(GpuFormat.RGBA8Unorm, 64) || -1) == 256
		&& (rowPitch(GpuFormat.RGBA8Unorm, 65) || -1) == 512
		&& (rowPitch(GpuFormat.R8Unorm, 10, 12) || -1) == 12
		&& (rowPitch(GpuFormat.RGBA8Unorm, 0) || -1) == 0
		&& rowPitch(GpuFormat.RGBA8Unorm, 16, 0) == null
		&& rowPitch(GpuFormat.RGBA8Unorm, 16, -8) == null
		&& rowPitch(GpuFormat.RGBA32Float, I64_MAX) == null;

	bool backendOk = metalPixelFormat(GpuFormat.BGRA8UnormSrgb) == 81
		&& vulkanFormat(GpuFormat.RGBA8Unorm) == 37
		&& vulkanFormat(GpuFormat.D24PlusStencil8) == 129
		&& dxgiFormat(GpuFormat.RGBA16Float) == 10
		&& dxgiFormat(GpuFormat.D32Float) == 40
		&& webgpuFormatName(GpuFormat.BGRA8UnormSrgb) == "bgra8unorm-srgb"
		&& webgpuFormatName(GpuFormat.D24PlusStencil8) == "depth24plus-stencil8";

	// All 11 PipelineState enums + declarative GpuBackendKind profiles.
	GpuBackend cudaBe = GpuBackend.forKind(GpuBackendKind.Cuda);
	GpuBackend metalBe = GpuBackend.forKind(GpuBackendKind.Metal);
	bool pipeOk = metalBlendFactor(GpuBlendFactor.OneMinusSrcAlpha) == 5
		&& vulkanBlendFactor(GpuBlendFactor.OneMinusSrcAlpha) == 7
		&& d3d12BlendFactor(GpuBlendFactor.OneMinusSrcAlpha) == 6
		&& d3d12BlendOp(GpuBlendOp.Add) == 1
		&& d3d12CompareOp(GpuCompareOp.LessEqual) == 4
		&& vulkanCullMode(GpuCullMode.Back) == 2
		&& d3d12Topology(GpuTopology.TriangleList) == 4
		&& vulkanLoadOp(GpuLoadOp.Clear) == 1
		&& vulkanStoreOp(GpuStoreOp.Store) == 0
		&& metalFilterMode(GpuFilterMode.Linear) == 1
		&& metalAddressMode(GpuAddressMode.MirrorRepeat) == 3
		&& vulkanShaderStage(GpuShaderStage.Compute) == 32
		&& metalResourceState(GpuResourceState.RenderTarget) == 3
		&& vulkanResourceState(GpuResourceState.CopySrc) == 6
		&& d3d12ResourceState(GpuResourceState.CopyDst) == 1024
		&& cudaBe.shaderTarget == "ptx" && cudaBe.supportsCompute && !cudaBe.supportsGraphics
		&& metalBe.shaderTarget == "metal" && metalBe.supportsGraphics && metalBe.supportsReadback;

	Console.print(fmtOk && pitchOk && backendOk);
	Console.print(pipeOk);
}
""")
        self.assertEqual(lines, ["true", "true"])

    def test_a_switch_that_forgets_a_format_or_a_state_names_it(self):
        for module, enum, values, forgotten in (
            ("PipelineState", "GpuCullMode", ("None", "Front"), "Back"),
            ("Formats", "GpuFormat", tuple(re.findall(r"(\w+) = \d+", re.search(
                r"enum GpuFormat : u8 \{(.*?)\}", (GPU_STDLIB / "Formats.btrc").read_text())[1]))[:-1], "R32Sint"),
        ):
            with self.subTest(enum=enum):
                cases = "".join(f"\t\tcase {enum}.{value}: return 1;\n" for value in values)
                td, res = _build_gpu_prog(f"import Library.GPU.{module};\n\ni32 number({enum} value) {{\n\tswitch (value) {{\n{cases}\t}}\n}}\n\n"
                                          f"void main() {{ Console.print(number({enum}.{forgotten})); }}\n")
                try:
                    self.assertTrue(any(forgotten in d for d in res.diagnostics), res.diagnostics)
                finally:
                    td.cleanup()

    def test_closes_resources_require_closing_e0141(self):
        cases = (
            ("GpuDevice", "import Library.GPU.Device;\nvoid main() { GpuDevice d = GpuDevice.createSoftware(); }\n"),
            ("GpuBuffer", "import Library.GPU.Device;\nvoid main() { GpuDevice d = GpuDevice.createSoftware(); try { GpuBuffer b = d.createBuffer(64, BUFFER_USAGE_STORAGE); } finally { d.close(); } }\n"),
            ("GpuTexture", "import Library.GPU.Device;\nimport Library.GPU.Formats;\nvoid main() { GpuDevice d = GpuDevice.createSoftware(); try { GpuTexture t = d.createTexture(4, 4, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED); } finally { d.close(); } }\n"),
            ("GpuRenderPipeline", "import Library.GPU.Device;\nimport Library.GPU.PipelineDesc;\nimport Library.GPU.PipelineState;\nimport Library.GPU.ShaderModule;\nvoid main() { GpuDevice d = GpuDevice.createSoftware(); try { GpuRenderPipeline p = d.createRenderPipeline(RenderPipelineDesc(ShaderModule.fromSoftware(\"v\", GpuShaderStage.Vertex), ShaderModule.fromSoftware(\"p\", GpuShaderStage.Pixel))); } finally { d.close(); } }\n"),
            ("GpuComputePipeline", "import Library.GPU.Device;\nvoid main() { GpuDevice d = GpuDevice.createSoftware(); try { GpuComputePipeline p = d.createComputePipeline(\"mipDownsample2x2\"); } finally { d.close(); } }\n"),
            ("TileStore", "import Library.Core.Concurrency.JobQueue;\nimport Library.GPU.Device;\nimport Library.GPU.Formats;\nimport Library.GPU.TileStore;\nvoid main() { GpuDevice d = GpuDevice.createSoftware(); try { TileStore s = TileStore(d, 8, 8, GpuFormat.R8Unorm, 4, 65536, JobGroup(1)); } finally { d.close(); } }\n"),
        )
        for label, src in cases:
            with self.subTest(closes=label):
                td, res = _build_gpu_prog(src)
                try:
                    self.assertTrue(any("E0141" in d for d in res.diagnostics), f"{label}: {res.diagnostics}")
                finally:
                    td.cleanup()

    def test_container_headers_binary_codecs_and_errors(self):
        lines = _run_gpu_prog("""import Library.Core.Bytes.Bytes;
import Library.GPU.ContainerHeaders;

void main() {
	SpirvHeader spv = SpirvHeader(0x07230203, 0x00010500, 0x00000000, 64, 0);
	MemoryRange<u8> spvRaw = spv.encode();
	SpirvHeader spvDec = SpirvHeader.decode(spvRaw);
	bool spvOk = Bytes.sizeOf<SpirvHeader>() == 20 && spvRaw.length == 20
		&& spvDec.magic == 0x07230203 && spvDec.version == 0x00010500 && spvDec.bound == 64;

	DxbcHeader dx = DxbcHeader(0x43425844, [0x11223344, 0x55667788, 0x99AABBCC, 0xDDEEFF00], 1, 512, 4);
	MemoryRange<u8> dxRaw = dx.encode();
	DxbcHeader dxDec = DxbcHeader.decode(dxRaw);
	bool dxOk = Bytes.sizeOf<DxbcHeader>() == 32 && dxRaw.length == 32
		&& dxRaw[0] == 0x44 && dxRaw[1] == 0x58 && dxRaw[2] == 0x42 && dxRaw[3] == 0x43
		&& dxDec.version == 1 && dxDec.totalSize == 512 && dxDec.partCount == 4 && dxDec.checksum[1] == 0x55667788;

	GpuShaderBundleHeader bun = GpuShaderBundleHeader(0x53475442, 1, 5, 0x0003, 4096, 0x123456789ABCDEF0);
	MemoryRange<u8> bunRaw = bun.encode();
	GpuShaderBundleHeader bunDec = GpuShaderBundleHeader.decode(bunRaw);
	bool bunOk = Bytes.sizeOf<GpuShaderBundleHeader>() == 24 && bunRaw.length == 24
		&& bunDec.version == 1 && bunDec.targetCount == 5 && bunDec.payloadBytes == 4096
		&& bunDec.checksum == 0x123456789ABCDEF0;

	bool badMagic = true;
	spvRaw[0] = 0;
	try { SpirvHeader.decode(spvRaw); badMagic = false; } catch (FormatError e) {}
	dxRaw[0] = 0x41;
	try { DxbcHeader.decode(dxRaw); badMagic = false; } catch (FormatError e) {}
	bunRaw[3] = 0;
	try { GpuShaderBundleHeader.decode(bunRaw); badMagic = false; } catch (FormatError e) {}

	bool badTrunc = true;
	try { SpirvHeader.decode(spvRaw.slice(0, 16)); badTrunc = false; } catch (FormatError e) {}
	try { DxbcHeader.decode(dxRaw.slice(0, 28)); badTrunc = false; } catch (FormatError e) {}
	try { GpuShaderBundleHeader.decode(bunRaw.slice(0, 20)); badTrunc = false; } catch (FormatError e) {}

	Console.print(spvOk && dxOk && bunOk);
	Console.print(badMagic && badTrunc);
}
""")
        self.assertEqual(lines, ["true", "true"])

    def test_command_encoder_state_machine_and_software_device(self):
        lines = _run_gpu_prog("""import Library.Core.Bytes.ASCII;
import Library.Core.Math;
import Library.GPU.Backend;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.Core.Collections.Handle;
import Library.GPU.PipelineDesc;
import Library.GPU.PipelineState;
import Library.GPU.Queue;
import Library.GPU.RenderPassDesc;
import Library.GPU.ShaderModule;
import Library.GPU.SoftwareBackend;
import Library.GPU.SoftwareCompute;
import Library.GPU.SoftwareRaster;
import Library.Geometry.Rect;

Handle<GpuTexture> closedTexture() {
	GpuDevice dev = GpuDevice.createSoftware();
	try { GpuTexture t = dev.createTexture(4, 4, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET); try { return t.id; } finally { t.close(); } } finally { dev.close(); }
}

void main() {
	Handle<GpuBuffer> b1 = Handle<GpuBuffer>();
	// 1. A command in the wrong place is refused, and says its name.
	bool placeOk = true;
	GpuCommandEncoder place = GpuCommandEncoder("place");
	try { place.setRenderPipeline(Handle<GpuRenderPipeline>()); placeOk = false; } catch (StateError e) { placeOk = placeOk && e.message().contains("setRenderPipeline"); }
	try { place.setComputePipeline(Handle<GpuComputePipeline>()); placeOk = false; } catch (StateError e) { placeOk = placeOk && e.message().contains("setComputePipeline"); }
	place.beginRenderPass(ColorAttachmentDesc(closedTexture()));
	try { place.setComputePipeline(Handle<GpuComputePipeline>()); placeOk = false; } catch (StateError e) {}
	place.endRenderPass();
	place.beginComputePass();
	try { place.setRenderPipeline(Handle<GpuRenderPipeline>()); placeOk = false; } catch (StateError e) {}

	// 2. Encoder pass state machine + NaN/Inf viewport rejection.
	GpuCommandEncoder bad = GpuCommandEncoder("neg");
	bool encErrs = true;
	try { bad.draw(3); encErrs = false; } catch (StateError e) {}
	try { bad.dispatch(1); encErrs = false; } catch (StateError e) {}
	try { bad.beginRenderPass(ColorAttachmentDesc(Handle<GpuTexture>())); encErrs = false; } catch (InvalidArgumentError e) {}
	bad.beginRenderPass(ColorAttachmentDesc(closedTexture()));
	try { bad.beginRenderPass(ColorAttachmentDesc(closedTexture())); encErrs = false; } catch (StateError e) {}
	try { bad.beginComputePass(); encErrs = false; } catch (StateError e) {}
	try { bad.dispatch(1); encErrs = false; } catch (StateError e) {}
	try { bad.copyBufferToBuffer(b1, 0, b1, 0, 4); encErrs = false; } catch (StateError e) {}
	try { bad.setViewport(Rect(0.0, 0.0, 0.0, 100.0)); encErrs = false; } catch (InvalidArgumentError e) {}
	f32 nanF = f32(Math.nan());
	f32 infF = f32(Math.inf());
	try { bad.setViewport(Rect(f64(nanF), 0.0, 10.0, 10.0)); encErrs = false; } catch (InvalidArgumentError e) {}
	try { bad.setViewport(Rect(0.0, 0.0, f64(nanF), 10.0)); encErrs = false; } catch (InvalidArgumentError e) {}
	try { bad.setViewport(Rect(0.0, 0.0, f64(infF), 10.0)); encErrs = false; } catch (InvalidArgumentError e) {}
	try { bad.setViewport(Rect(0.0, 0.0, 10.0, 10.0), nanF, 1.0); encErrs = false; } catch (InvalidArgumentError e) {}
	try { bad.setScissor(Rect(Math.nan(), 0.0, 10.0, 10.0)); encErrs = false; } catch (InvalidArgumentError e) {}
	try { bad.finish(); encErrs = false; } catch (StateError e) {}
	bad.endRenderPass();
	bad.beginComputePass();
	try { bad.draw(3); encErrs = false; } catch (StateError e) {}
	bad.endComputePass();
	GpuCommandBuffer sealed = bad.finish();
	try { bad.beginComputePass(); encErrs = false; } catch (StateError e) {}
	try { bad.finish(); encErrs = false; } catch (StateError e) {}

	// 3. GpuLimits validation + software reference device execution.
	bool limErrs = true;
	try { GpuLimits(0); limErrs = false; } catch (InvalidArgumentError e) {}
	try { GpuLimits(1024, 16, 1, 300); limErrs = false; } catch (InvalidArgumentError e) {}

	SoftwareGpuBackend cpu = SoftwareGpuBackend();
	cpu.registerVertexShader("outsideVert", (SoftwareVertexInput inp, SoftwareVertexOutput out) => { out.position = f32x4(2.0, 2.0, 0.0, 1.0); });
	cpu.registerPixelShader("whiteFrag", (SoftwareFragmentInput inp) => { inp.emit(f32x4(1.0, 1.0, 1.0, 1.0)); });
	cpu.registerComputeShader("mipDownsample2x2", (SoftwareComputeContext ctx) => {});
	GpuDevice dev = GpuDevice.create(cpu, GpuAdapterInfo("btrc Software Reference GPU", "btrc", GpuBackendKind.Software, true, true, GpuLimits()));
	bool execOk = false;
	bool guardsOk = true;
	GpuBuffer? leakedRef = null;
	try {
		try { dev.createBuffer(I64_MAX, BUFFER_USAGE_STORAGE, 256).close(); guardsOk = false; } catch (InvalidArgumentError e) {}
		// Buffer logical length 300, alignedByteLength 512: padding [300, 512) must NEVER be accessible!
		GpuBuffer padBuf = dev.createBuffer(300, BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST | BUFFER_USAGE_VERTEX | BUFFER_USAGE_STORAGE, 256, "pad");
		try {
			// readBytes validates bounds BEFORE allocating (requesting I64_MAX must throw IndexError, not OutOfMemory!).
			try { padBuf.readBytes(0, I64_MAX); guardsOk = false; } catch (IndexError e) {}
			try { padBuf.readBytes(250, 100); guardsOk = false; } catch (IndexError e) {}
			GpuBuffer dstBuf = dev.createBuffer(1024, BUFFER_USAGE_COPY_DST | BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_INDEX | BUFFER_USAGE_STORAGE, 256, "dst");
			try {
				// Copy into hidden alignment padding [300, 512) must fail with IndexError!
				GpuCommandEncoder padCopy = dev.createCommandEncoder("padOob");
				padCopy.copyBufferToBuffer(padBuf.id, 280, dstBuf.id, 0, 40);
				try { dev.queue.submit(padCopy.finish()); guardsOk = false; } catch (IndexError e) {}

				// A copy that overlaps itself is refused in both directions and writes nothing. One whose ranges only touch runs.
				MemoryRange<u8> seq = MemoryRange.allocate<u8>(16);
				for (i64 i = 0; i < 16; i += 1) { seq[i] = u8(i + 1); }
				padBuf.writeBytes(0, seq);
				for (i64 from = 0; from <= 4; from += 4) {
					GpuCommandEncoder ov = dev.createCommandEncoder("overlap");
					ov.copyBufferToBuffer(padBuf.id, from, padBuf.id, 4 - from, 12);
					try { dev.queue.submit(ov.finish()); guardsOk = false; } catch (InvalidArgumentError e) {}
				}
				bool ovOk = padBuf.readBytes(0, 16)[4] == 5 && padBuf.readBytes(0, 16)[0] == 1;
				GpuCommandEncoder beside = dev.createCommandEncoder("beside");
				beside.copyBufferToBuffer(padBuf.id, 0, padBuf.id, 8, 8);
				dev.queue.submit(beside.finish());
				MemoryRange<u8> ovOut = padBuf.readBytes(0, 16);
				ovOk = ovOk && ovOut[0] == 1 && ovOut[7] == 8 && ovOut[8] == 1 && ovOut[15] == 8;

				GpuTexture tex = dev.createTexture(4, 4, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_COPY_SRC, 3, 1, "rt");
				try {
					GpuTexture r8Tex = dev.createTexture(4, 4, GpuFormat.R8Unorm, TEXTURE_USAGE_RENDER_TARGET, 1, 1, "r8");
					try {
					GpuDevice dev2 = GpuDevice.createSoftware("other");
					bool idOk = false;
					try {
						GpuTexture otherTex = dev2.createTexture(4, 4, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, 1, 1, "rt");
						try {
							idOk = (dev === dev) && (dev !== dev2)
								&& (tex === tex) && (tex !== otherTex)
								&& dev.ownsTexture(tex) && !dev.ownsTexture(otherTex) && dev2.ownsTexture(otherTex);
						} finally {
							otherTex.close();
						}
					} finally {
						dev2.close();
					}
					RenderPipelineDesc rpDesc = RenderPipelineDesc();
					bool descDefaultsEmpty = rpDesc.vertexShader == null && rpDesc.pixelShader == null && rpDesc.label == "" && rpDesc.colorTargets.length == 1 && rpDesc.colorTargets[0].format == GpuFormat.RGBA8Unorm;
					Handle<GpuRenderPipeline> closedRpId = Handle<GpuRenderPipeline>();
					Handle<GpuComputePipeline> closedCpId = Handle<GpuComputePipeline>();
					GpuRenderPipeline rp = dev.createRenderPipeline(RenderPipelineDesc(ShaderModule.fromSoftware("outsideVert", GpuShaderStage.Vertex), ShaderModule.fromSoftware("whiteFrag", GpuShaderStage.Pixel), label = "ui"));
					try {
					closedRpId = rp.id;
					GpuComputePipeline cp = dev.createComputePipeline("mipDownsample2x2", 64, 1, 1, "mip");
					try {
					closedCpId = cp.id;

					// A clear color that isn't a number is refused, and one outside 0 to 1 is clamped.
					GpuCommandEncoder nanEnc = dev.createCommandEncoder("nanClear");
					try { nanEnc.beginRenderPass(ColorAttachmentDesc(tex.id, clearColor = f32x4(nanF, 0.0, 0.0, 1.0))); guardsOk = false; } catch (InvalidArgumentError e) {}
					nanEnc.beginRenderPass(ColorAttachmentDesc(tex.id, clearColor = f32x4(0.0, -0.5, 2.5, 1.0)));
					nanEnc.endRenderPass();
					nanEnc.beginRenderPass(ColorAttachmentDesc(r8Tex.id, clearColor = f32x4(0.5, 0.0, 0.0, 1.0)));
					nanEnc.endRenderPass();
					dev.queue.submit(nanEnc.finish());
					MemoryRange<u8> nanPx = tex.readMipBytes(0, 0);
					MemoryRange<u8> r8Px = r8Tex.readMipBytes(0, 0);
					bool clearOk = nanPx[0] == 0 && nanPx[1] == 0 && nanPx[2] == 255 && nanPx[3] == 255 && r8Px[0] == 128 && r8Px[3] == 128;

					// Full render + indexed draw + compute + mip upload + readback + typed barriers.
					GpuCommandEncoder enc = dev.createCommandEncoder("frame");
					enc.bufferBarrier(padBuf.id, GpuResourceState.Undefined, GpuResourceState.CopySrc);
					enc.textureBarrier(tex.id, GpuResourceState.Undefined, GpuResourceState.RenderTarget);
					enc.beginRenderPass(ColorAttachmentDesc(tex.id, clearColor = f32x4(1.0, 0.5, 0.0, 1.0)));
					enc.setRenderPipeline(rp.id);
					enc.setViewport(Rect(0.0, 0.0, 4.0, 4.0));
					enc.setScissor(Rect(0.0, 0.0, 4.0, 4.0));
					enc.setVertexBuffer(0, padBuf.id, 0);
					enc.setIndexBuffer(dstBuf.id);
					enc.draw(3);
					enc.drawIndexed(6);
					enc.endRenderPass();
					enc.textureBarrier(tex.id, GpuResourceState.RenderTarget, GpuResourceState.CopySrc);
					enc.copyTextureToBuffer(TextureRegion(tex.id, 0, 0, 4, 4), BufferRows(dstBuf.id, 0, 256));
					enc.textureBarrier(tex.id, GpuResourceState.CopySrc, GpuResourceState.CopyDst);
					enc.copyBufferToTexture(BufferRows(padBuf.id, 0, 16), TextureRegion(tex.id, 0, 0, 2, 2, 1));
					enc.beginComputePass();
					enc.setComputePipeline(cp.id);
					enc.bindBuffer(0, dstBuf.id);
					enc.bindTexture(0, tex.id);
					enc.bindBuffer(15, padBuf.id);
					enc.dispatch(2, 1, 1);
					enc.endComputePass();
					GpuCommandBuffer built = enc.finish();
					i64 fTick = dev.queue.submit(built);
					MemoryRange<u8> back = dstBuf.readBytes(0, 16);
					execOk = idOk && descDefaultsEmpty && ovOk && clearOk && dev.limits.maxBindGroups == 16 && fTick == 3 && dev.queue.completedFence == 3
						&& dev.queue.fence.isSignaled(3) && !dev.queue.fence.isSignaled(4)
						&& dev.queue.fence.waitFor(3)
						&& !rp.isClosed && !cp.isClosed
						&& built.counts.draws == 2 && built.counts.dispatches == 1 && built.counts.copies == 2 && built.counts.barriers == 4
						&& dev.executed.draws == 2 && dev.executed.dispatches == 1
						&& back[0] == 255 && back[1] == 128 && back[2] == 0 && back[3] == 255
						&& dev.textureState(tex.id) == GpuResourceState.CopyDst
						&& dev.bufferState(padBuf.id) == GpuResourceState.CopySrc
						&& dev.bufferState(Handle<GpuBuffer>()) == null;

					// Mismatched barrier, DrawIndexed without index buffer, bindGroup/vertexSlot limit OOB, huge rowPitch.
					GpuCommandEncoder badB = dev.createCommandEncoder("badB");
					badB.textureBarrier(tex.id, GpuResourceState.RenderTarget, GpuResourceState.ShaderRead);
					try { dev.queue.submit(badB.finish()); guardsOk = false; } catch (StateError e) {}

					GpuCommandEncoder noIdx = dev.createCommandEncoder("noIdx");
					noIdx.beginRenderPass(ColorAttachmentDesc(tex.id, GpuLoadOp.Load));
					noIdx.setRenderPipeline(rp.id);
					noIdx.drawIndexed(3);
					noIdx.endRenderPass();
					try { dev.queue.submit(noIdx.finish()); guardsOk = false; } catch (StateError e) {}

					GpuCommandEncoder badSlot = dev.createCommandEncoder("badSlot");
					badSlot.beginRenderPass(ColorAttachmentDesc(tex.id, GpuLoadOp.Load));
					badSlot.setVertexBuffer(dev.limits.maxVertexBuffers, padBuf.id, 0);
					badSlot.endRenderPass();
					try { dev.queue.submit(badSlot.finish()); guardsOk = false; } catch (IndexError e) {}

					GpuCommandEncoder badBg = dev.createCommandEncoder("badBg");
					badBg.beginComputePass();
					badBg.bindBuffer(dev.limits.maxBindGroups, dstBuf.id);
					badBg.endComputePass();
					try { dev.queue.submit(badBg.finish()); guardsOk = false; } catch (IndexError e) {}

					GpuCommandEncoder badPitch = dev.createCommandEncoder("badPitch");
					badPitch.copyBufferToTexture(BufferRows(padBuf.id, 0, I64_MAX), TextureRegion(tex.id, 0, 0, 2, 2));
					try { dev.queue.submit(badPitch.finish()); guardsOk = false; } catch (InvalidArgumentError e) {}
					} finally { cp.close(); }
					} finally { rp.close(); }
					// Closing pipelines unregisters them from backend state.
					GpuCommandEncoder closedPipeEnc = dev.createCommandEncoder("closedPipe");
					closedPipeEnc.beginRenderPass(ColorAttachmentDesc(tex.id, GpuLoadOp.Load));
					closedPipeEnc.setRenderPipeline(closedRpId);
					closedPipeEnc.endRenderPass();
					try { dev.queue.submit(closedPipeEnc.finish()); guardsOk = false; } catch (StateError e) {}
					GpuCommandEncoder closedCompEnc = dev.createCommandEncoder("closedComp");
					closedCompEnc.beginComputePass();
					closedCompEnc.setComputePipeline(closedCpId);
					closedCompEnc.endComputePass();
					try { dev.queue.submit(closedCompEnc.finish()); guardsOk = false; } catch (StateError e) {}
				} finally { r8Tex.close(); }
				} finally { tex.close(); }
			} finally { dstBuf.close(); }
		} finally { padBuf.close(); }
		leakedRef = dev.createBuffer(64, BUFFER_USAGE_STORAGE);
	} finally { dev.close(); }
	bool closedChildOk = false;
	if (leakedRef != null) {
		try { try { leakedRef.readBytes(0, 4); } catch (StateError e) { closedChildOk = leakedRef.isClosed; } } finally { leakedRef.close(); }
	}

	// Custom IGpuBackend polymorphism via GpuDevice.create + mismatch & post-close submit guards.
	SoftwareGpuBackend customImpl = SoftwareGpuBackend(GpuBackendKind.Metal);
	GpuAdapterInfo customInfo = GpuAdapterInfo("Custom Metal Backend", "Apple", GpuBackendKind.Metal, false, true, GpuLimits());
	bool mismatchRejected = false;
	try {
		GpuDevice badDev = GpuDevice.create(SoftwareGpuBackend(GpuBackendKind.Vulkan), customInfo);
		badDev.close();
	} catch (InvalidArgumentError e) {
		mismatchRejected = true;
	}
	GpuDevice customDev = GpuDevice.create(customImpl, customInfo);
	GpuQueue? closedQueue = null;
	GpuCommandBuffer? postCloseCmd = null;
	bool customBackendOk = false;
	try {
		closedQueue = customDev.queue;
		postCloseCmd = customDev.createCommandEncoder("postClose").finish();
		GpuBuffer cb = customDev.createBuffer(32, BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST);
		try {
			MemoryRange<u8> payload = MemoryRange.allocate<u8>(4);
			payload[0] = 0xDE;
			payload[1] = 0xAD;
			payload[2] = 0xBE;
			payload[3] = 0xEF;
			cb.writeBytes(0, payload);
			MemoryRange<u8> got = cb.readBytes(0, 4);
			customBackendOk = customDev.backend.kind == GpuBackendKind.Metal && customDev.adapterInfo.backend == GpuBackendKind.Metal
				&& !customImpl.isClosed && got[0] == 0xDE && got[3] == 0xEF;
		} finally { cb.close(); }
	} finally { customDev.close(); }
	bool closedSubmitRejected = false;
	if (closedQueue != null && postCloseCmd != null) {
		try { closedQueue.submit(postCloseCmd); } catch (StateError e) { closedSubmitRejected = true; }
	}
	customBackendOk = customBackendOk && customImpl.isClosed && mismatchRejected && closedSubmitRejected;

	Console.print(placeOk && encErrs && sealed.length == 4 && limErrs);
	Console.print(execOk && guardsOk && closedChildOk && customBackendOk);
}
""")
        self.assertEqual(lines, ["true", "true"])

    def test_a_tile_request_needs_a_function_that_makes_it(self):
        td, res = _build_gpu_prog("""import Library.Core.Concurrency.JobQueue;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.GPU.Tile;
import Library.GPU.TileStore;
void main() {
	GpuDevice dev = GpuDevice.createSoftware(); try {
	TileStore store = TileStore(dev, 8, 8, GpuFormat.R8Unorm, 4, 65536, JobGroup(1)); try {
		store.request(TileKey(0, 1, 2), TileLodState.LowRes, null);
	} finally { store.close(); } } finally { dev.close(); }
}
""")
        try:
            self.assertTrue(any("Main.btrc:9" in d and "null" in d for d in res.diagnostics), res.diagnostics)
        finally:
            td.cleanup()

    def test_upload_ring_and_readback_ring(self):
        lines = _run_gpu_prog("""import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.ReadbackRing;
import Library.GPU.SoftwareBackend;
import Library.GPU.UploadRing;

/// A device that has finished only what the test says.
class LateGpu extends SoftwareGpuBackend {
	public i64 done = 0;
	public LateGpu() { super(); }
	public override i64 pollCompletedFence() { return self.done; }

	GpuDevice open() {
		return GpuDevice.create(self, GpuAdapterInfo("late", "test", GpuBackendKind.Software, true, true, GpuLimits()));
	}
}

MemoryRange<u8> bytesOf(u8 first, i64 length) {
	MemoryRange<u8> out = MemoryRange.allocate<u8>(length);
	for (i64 i = 0; i < length; i += 1) { out[i] = u8(i64(first) + i); }
	return out;
}

bool uploads(LateGpu gpu, GpuDevice dev, GpuBuffer dst) {
	// Aligned slices, tickets that are checked, and a whole ring that fits again once the GPU has read the first frame.
	UploadRing ring = UploadRing(dev, 4096, 4096);
	GpuCommandEncoder enc = dev.createCommandEncoder();
	UploadSlice? o0 = ring.slice(100, 256);
	UploadSlice? o1 = ring.slice(300, 256);
	bool alignOk = false;
	if (o0 != null && o1 != null) {
		alignOk = o0.offset == 0 && o1.offset == 256;
		o1.write(0, bytesOf(0xAB, 1));
		o1.copyToBuffer(enc, dst, 1000);
	}
	i64 first = dev.queue.submit(enc.finish());
	ring.endFrame(first);
	alignOk = alignOk && dst.readBytes(1000, 1)[0] == 0xAB;
	// The ticket of an earlier submission must throw InvalidArgumentError.
	bool monoErr = false;
	GpuCommandEncoder second = dev.createCommandEncoder();
	ring.uploadToBuffer(second, dst, 0, bytesOf(1, 4));
	second.finish();
	try { ring.endFrame(first); } catch (InvalidArgumentError e) { monoErr = true; }
	ring.cancelFrame();
	bool tooEarly = ring.slice(4096, 256) != null;
	gpu.done = first;
	UploadSlice? all = ring.slice(4096, 256);
	return alignOk && monoErr && !tooEarly && all != null && all.offset == 0 && ring.usedBytes == 4096;
}

bool frames(LateGpu gpu, GpuDevice dev, GpuBuffer dst) {
	// 100 simulated frames with budget enforcement and repeated wrap-arounds.
	UploadRing ring = UploadRing(dev, 4096, 1536);
	i64 before = 0;
	i64 wraps = 0;
	for (i64 f = 0; f < 100; f += 1) {
		gpu.done = dev.queue.fence.submittedValue - 1;
		GpuCommandEncoder enc = dev.createCommandEncoder();
		UploadSlice? a = ring.slice(512, 256);
		UploadSlice? b = ring.slice(600, 256);
		UploadSlice? over = ring.slice(500, 256);
		if (a == null || b == null || over != null || (a.offset & 255) != 0 || (b.offset & 255) != 0) {
			return false;
		}
		wraps += a.offset < before || b.offset < a.offset ? 1 : 0;
		before = b.offset;
		u8 marker = u8((f + 17) & 255);
		a.write(0, bytesOf(marker, 1));
		b.write(599, bytesOf(marker, 1));
		a.copyToBuffer(enc, dst, 0);
		b.copyToBuffer(enc, dst, 512);
		ring.endFrame(dev.queue.submit(enc.finish()));
		if (dst.readBytes(0, 1)[0] != marker || dst.readBytes(1111, 1)[0] != marker) {
			return false;
		}
	}
	// Nothing leaks: with the GPU done, only the new slice is in use.
	gpu.done = dev.queue.fence.submittedValue;
	return ring.slice(256) != null && ring.usedBytes == 256 && wraps > 0;
}

bool readbacks(LateGpu gpu, GpuDevice dev) {
	// Optional tickets, the tagged union ReadbackPollResult, and pollNextReady.
	bool rbOk = false;
	GpuBuffer from = dev.createBuffer(64, BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_MAP_WRITE); try {
		from.writeBytes(0, bytesOf(10, 8));
		from.writeBytes(8, bytesOf(40, 8));
		ReadbackRing rb = ReadbackRing(dev, 3, 64);
		MemoryRange<u8> out = MemoryRange.allocate<u8>(64);
		Vector<i64> tickets = Vector<i64>();
		Vector<i64> fences = Vector<i64>();
		for (i64 i = 0; i < 3; i += 1) {
			GpuCommandEncoder enc = dev.createCommandEncoder();
			tickets.push(rb.requestCopy(enc, from, i == 1 ? 8 : 0, 8, 101 + i) || 0);
			fences.push(dev.queue.submit(enc.finish()));
			rb.endFrame(fences[i]);
		}
		bool fullReject = rb.requestCopy(dev.createCommandEncoder(), from, 0, 8, 104) == null;
		gpu.done = fences[0] - 1;
		bool pendMatch = false;
		switch (rb.pollReadback(tickets[0], out)) { case ReadbackPollResult.Pending: pendMatch = true; default: pendMatch = false; }
		gpu.done = fences[0];
		bool readyMatch = false;
		switch (rb.pollReadback(tickets[0], out)) { case ReadbackPollResult.Ready(n): readyMatch = n == 8 && out[0] == 10 && out[7] == 17; default: readyMatch = false; }
		bool unknownMatch = false;
		switch (rb.pollReadback(tickets[0], out)) { case ReadbackPollResult.Unknown: unknownMatch = true; default: unknownMatch = false; }
		bool cancelOk = rb.cancel(tickets[2]) && !rb.cancel(tickets[2]);
		bool notYet = rb.pollNextReady(out) == null;
		gpu.done = fences[1];
		(i64, i64, i64)? nxt = rb.pollNextReady(out);
		gpu.done = fences[2];
		bool nextOk = false;
		if (nxt != null) {
			var (ntk, ntag, nlen) = nxt;
			nextOk = ntk == tickets[1] && ntag == 102 && nlen == 8 && out[0] == 40 && rb.pollNextReady(out) == null;
		}
		rbOk = fullReject && pendMatch && readyMatch && unknownMatch && cancelOk && notYet && nextOk && rb.activeCount == 0;
	} finally { from.close(); }
	return rbOk;
}

bool buffers() {
	MemoryRange<u8> out = MemoryRange.allocate<u8>(64);
	bool bufRbOk = false;
	GpuDevice dev = GpuDevice.createSoftware();
	try {
		GpuBuffer gb = dev.createBuffer(64, BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_MAP_WRITE);
		try {
			gb.writeBytes(4, bytesOf(40, 8));
			gb.readInto(4, out, 16, 4);
			bool directIntoOk = out[16] == 40 && out[19] == 43;
			try { gb.readInto(4, out, 62, 4); directIntoOk = false; } catch (IndexError e) {}
			ReadbackRing rb = ReadbackRing(dev, 3, 64);
			GpuCommandEncoder enc = dev.createCommandEncoder();
			i64? bt = rb.requestCopy(enc, gb, 4, 8, 777);
			i64 fence = dev.queue.submit(enc.finish());
			rb.endFrame(fence);
			dev.queue.waitFor(fence);
			if (bt != null) {
				switch (rb.pollReadback(bt, out)) { case ReadbackPollResult.Ready(n): bufRbOk = directIntoOk && n == 8 && out[0] == 40 && out[7] == 47 && rb.activeCount == 0; default: bufRbOk = false; }
			}
		} finally { gb.close(); }
	} finally { dev.close(); }
	return bufRbOk;
}

void main() {
	LateGpu gpu = LateGpu();
	GpuDevice dev = gpu.open(); try {
	GpuBuffer dst = dev.createBuffer(4096, BUFFER_USAGE_COPY_DST | BUFFER_USAGE_COPY_SRC); try {
		Console.print(uploads(gpu, dev, dst));
		Console.print(frames(gpu, dev, dst));
		Console.print(readbacks(gpu, dev) && buffers());
	} finally { dst.close(); } } finally { dev.close(); }
}
""")
        self.assertEqual(lines, ["true", "true", "true"])

    def test_tile_pyramid_and_frame_stream(self):
        lines = _run_gpu_prog("""import Library.Core.Concurrency.JobQueue;
import Library.Core.Memory.Runtime;
import Library.Core.Bytes.ASCII;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.GPU.FrameStream;
import Library.GPU.Tile;
import Library.GPU.TileStore;
import Library.Core.Time.Clock;
import Library.Core.Concurrency.BlockingQueue;

/// Puts a tile into a store in a view of its own, and submits its upload. Returns whether there was room.
bool put(GpuDevice dev, TileStore store, TileKey key, TileLodState lod) {
	store.beginView();
	GpuCommandEncoder enc = dev.createCommandEncoder();
	bool isThere = store.put(enc, key, lod, MemoryRange.allocate<u8>(store.tileBytes(tileMipLevel(lod))));
	store.endFrame(dev.queue.submit(enc.finish()));
	return isThere;
}

void main() {
	// 1. TileKey bit-width validation, equality, hashing, and injective packedKey.
	TileKey k0 = TileKey(0, 1, 2, 0);
	TileKey k0Dup = TileKey(0, 1, 2, 0);
	TileKey k1 = TileKey(0, 2, 2, 0);
	TileKey k2 = TileKey(0, 3, 2, 0);
	bool keyBoundsOk = true;
	try { TileKey(32, 0, 0, 0); keyBoundsOk = false; } catch (InvalidArgumentError e) {}
	try { TileKey(0, 65536, 0, 0); keyBoundsOk = false; } catch (InvalidArgumentError e) {}
	try { TileKey(0, 0, 0, 256); keyBoundsOk = false; } catch (InvalidArgumentError e) {}
	bool keyOk = keyBoundsOk && k0 == k0Dup && k0 != k1 && k0.hashCode() == k0Dup.hashCode() && k0.packedKey != k1.packedKey;

	JobGroup jobs = JobGroup(1, 4);
	bool tileSyncOk = false;
	bool tileCancelSyncOk = false;
	bool slotPressOk = false;
	GpuDevice dev = GpuDevice.createSoftware(); try {
		// Rows are 256 bytes apart, so the tiles take 1024, 2048 and 4096 bytes. A frame has a byte too little for all three.
		TileStore store = TileStore(dev, 16, 16, GpuFormat.RGBA8Unorm, 2, 7167, jobs); try {
			GpuCommandEncoder enc = dev.createCommandEncoder();
			bool rLow = store.put(enc, k0, TileLodState.LowRes, MemoryRange.allocate<u8>(64));
			bool rMid = store.put(enc, k0, TileLodState.MidRes, MemoryRange.allocate<u8>(256));
			bool rOverBudget = store.put(enc, k0, TileLodState.FullRes, MemoryRange.allocate<u8>(1024));
			store.endFrame(dev.queue.submit(enc.finish()));
			bool rFull = put(dev, store, k0, TileLodState.FullRes);
			// A tile of the wrong size must fail cleanly without taking a slot.
			bool oversizedSafe = false;
			try {
				store.put(dev.createCommandEncoder(), k1, TileLodState.FullRes, MemoryRange.allocate<u8>(1028));
			} catch (InvalidArgumentError e) {
				oversizedSafe = store.lodOf(k1) == TileLodState.Empty && store.residentCount == 1;
			}
			// k1 and k2 fill the two slots for full tiles, and k0 has to go.
			bool addK1 = put(dev, store, k1, TileLodState.FullRes);
			bool addK2 = put(dev, store, k2, TileLodState.FullRes);
			tileSyncOk = rLow && rMid && !rOverBudget && rFull && oversizedSafe && addK1 && addK2
				&& store.lodOf(k0) == TileLodState.Empty && store[k1] != null && store[k2] != null
				&& store.evictedCount == 1 && store.residentCount == 2;

			// TileLodState.Empty must short-circuit without scheduling, and dropped requests never take a slot.
			BlockingQueue<i64> gate = BlockingQueue<i64>();
			JobQueue<i64> other = JobQueue<i64>(jobs, 1, (i64 what, RunningJob job) => {
				gate.pop();
			});
			other.add(0, JobPriority.Critical, 0, 1);
			TileKey staleA = TileKey(1, 5, 5, 0);
			TileKey staleB = TileKey(1, 5, 6, 0);
			TileKey freshTile = TileKey(1, 6, 6, 0);
			@send Function<void(TileKey, TileLodState, MemoryRange<u8>, i64)> tileMaker = (TileKey tk, TileLodState lod, MemoryRange<u8> into, i64 rowPitch) => {
				into.fill(u8((tk.x + tk.y + tileLodRank(lod)) & 255));
			};
			bool emptyLodSkipped = !store.request(k0, TileLodState.Empty, tileMaker, 100) && store.lodOf(k0) == TileLodState.Empty;
			store.request(staleA, TileLodState.LowRes, tileMaker, 100);
			store.request(staleB, TileLodState.LowRes, tileMaker, 110);
			store.beginView();
			store.request(freshTile, TileLodState.MidRes, tileMaker, 50);
			GpuCommandEncoder later = dev.createCommandEncoder();
			store.upload(later);
			gate.push(1);
			for (i64 spin = 0; spin < 2000 && store.lodOf(freshTile) != TileLodState.MidRes; spin += 1) {
				store.upload(later);
				Clock.sleepMillis(2);
			}
			store.endFrame(dev.queue.submit(later.finish()));
			TileEntry? fresh = store.tile(freshTile);
			tileCancelSyncOk = emptyLodSkipped && fresh != null
				&& store.texture.readMipBytes(fresh.mipLevel, fresh.layer)[0] == 14
				&& store.lodOf(staleA) == TileLodState.Empty
				&& store.lodOf(staleB) == TileLodState.Empty
				&& store.droppedCount >= 2
				&& store.residentCount == 3;
		} finally { store.close(); }

		// Under slot pressure there are never more tiles than slots.
		TileStore slotPress = TileStore(dev, 16, 16, GpuFormat.RGBA8Unorm, 2, 7167, jobs, 2); try {
			bool a = put(dev, slotPress, k0, TileLodState.LowRes);
			bool b = put(dev, slotPress, k1, TileLodState.LowRes);
			bool c = put(dev, slotPress, k2, TileLodState.LowRes);
			slotPressOk = a && b && c && slotPress.residentCount == 2 && slotPress.evictedCount == 1;
		} finally { slotPress.close(); }

		// Repeated evictions, each of the tile that wasn't used for the longest time.
		TileStore evStore = TileStore(dev, 16, 16, GpuFormat.RGBA8Unorm, 32, 7167, jobs, 2); try {
			for (i64 i = 0; i < 64; i += 1) {
				slotPressOk = slotPressOk && put(dev, evStore, TileKey(0, i32(i), 0, 0), TileLodState.LowRes)
					&& evStore.residentCount == Math.min(i + 1, 32)
					&& (i < 32 || evStore.lodOf(TileKey(0, i32(i - 32), 0, 0)) == TileLodState.Empty);
			}
			// A tile that gets finer in place takes nobody's slot, and gives its own back.
			TileKey lastKey = TileKey(0, 63, 0, 0);
			slotPressOk = slotPressOk && put(dev, evStore, lastKey, TileLodState.FullRes)
				&& evStore.lodOf(lastKey) == TileLodState.FullRes && evStore.evictedCount == 32 && evStore.residentCount == 32
				&& put(dev, evStore, TileKey(0, 64, 0, 0), TileLodState.LowRes) && evStore.evictedCount == 32 && evStore.residentCount == 33;
		} finally { evStore.close(); }
	} finally { dev.close(); }

	// 2. FrameStream: refresh bounds, foreign-slot rejection, overflow-safe averageFrameNs, triple-buffering.
	bool fsBoundsOk = FrameStream.frameBudgetNs(60) == 16666666
		&& FrameStream.frameBudgetNs(120) == 8333333
		&& FrameStream.frameBudgetNs(0) == 0;
	try { FrameStream(1000000001, 3); fsBoundsOk = false; } catch (InvalidArgumentError e) {}

	FrameStream fs = FrameStream(120, 3, 16);
	// Negative timestamps must be rejected BEFORE mutating slot/counter state in acquireNextFrame and present.
	bool negTsOk = true;
	try { fs.acquireNextFrame(0, -1); negTsOk = false; } catch (InvalidArgumentError e) {}
	if (fs.inFlightCount != 0 || fs.retireAndCountInFlight(0) != 0 || fs.droppedFrameCount != 0) { negTsOk = false; }
	FrameStream otherFs = FrameStream(120, 3, 16);
	FrameSlot? s1 = fs.acquireNextFrame(0, 1000000);
	if (s1 != null) {
		try { fs.present(s1, 1, -50); negTsOk = false; } catch (InvalidArgumentError e) {}
		if (s1.state != FrameSlotState.Recording || fs.presentedCount != 0) { negTsOk = false; }
	}
	FrameSlot? s2 = fs.acquireNextFrame(0, 2000000);
	FrameSlot? s3 = fs.acquireNextFrame(0, 3000000);
	FrameSlot? sDrop = fs.acquireNextFrame(0, 4000000);
	FrameSlot? foreignSlot = otherFs.acquireNextFrame(0, 1000000);
	bool foreignRejected = false;
	if (foreignSlot != null) {
		try { fs.present(foreignSlot, 1, 5000000); } catch (StateError e) { foreignRejected = true; }
	}
	bool fsOk = false;
	if (s1 != null && s2 != null && s3 != null && sDrop == null && fs.droppedFrameCount == 1) {
		fs.present(s1, 1, 5000000);   // 4ms
		bool p1Ok = fs.lastFrameDurationNs == 4000000 && !fs.lastFrameOverBudget;
		fs.present(s2, 2, 12000000);  // 10ms > 8.33ms
		bool p2Ok = fs.lastFrameDurationNs == 10000000 && fs.lastFrameOverBudget;
		fs.present(s3, 3, 6000000);   // 3ms
		bool p3Ok = fs.lastFrameDurationNs == 3000000 && !fs.lastFrameOverBudget;
		FrameTiming t1 = fs.timingAt(0);
		FrameTiming t2 = fs.timingAt(1);
		FrameTiming t3 = fs[2];
		FrameTiming? tLatest = fs.latestTiming();
		bool pureCountOk = fs.inFlightCount == 3 && fs.retireAndCountInFlight(1) == 2 && fs.inFlightCount == 2;
		FrameSlot? s4 = fs.acquireNextFrame(1, 13000000);
		fs.refreshRateHz = 60;
		fsOk = p1Ok && p2Ok && p3Ok && pureCountOk && !t1.overBudget && t2.overBudget && !t3.overBudget
			&& tLatest != null && tLatest.frameDurationNs == 3000000
			&& fs.historyLength == 3 && fs.presentedCount == 3 && fs.missedDeadlineCount == 1
			&& s4 != null && s4.slotIndex == 0 && fs.refreshRateHz == 60 && fs.targetBudgetNs == 16666666
			&& fs.averageFrameNs == 5666666 && fs.maxFrameNs == 10000000;
	}
	// Overflow-safe averageFrameNs across huge durations (~I64_MAX/2 each).
	FrameStream bigFs = FrameStream(60, 2, 8);
	i64 hugeDur = 4000000000000000000;
	FrameSlot? b1 = bigFs.acquireNextFrame(0, 0);
	FrameSlot? b2 = bigFs.acquireNextFrame(0, 0);
	bool bigAvgOk = false;
	if (b1 != null && b2 != null) {
		bigFs.present(b1, 1, hugeDur);
		bigFs.present(b2, 2, hugeDur + 2);
		FrameSlot? b3 = bigFs.acquireNextFrame(2, 0);
		if (b3 != null) {
			bigFs.present(b3, 3, hugeDur + 4);
			bigAvgOk = bigFs.averageFrameNs == hugeDur + 2;
		}
	}

	Console.print(keyOk && tileSyncOk && tileCancelSyncOk && slotPressOk);
	Console.print(fsBoundsOk && negTsOk && foreignRejected && fsOk && bigAvgOk);
}
""", profile="debug")
        self.assertEqual(lines, ["true", "true"])

    def test_gpu_kernels_compile_across_targets_and_headers_decode_real_binaries(self):
        with tempfile.TemporaryDirectory(prefix="btrc-gpu-kernels-") as raw:
            td = Path(raw)
            naga = find_oracle("/nix/store/*naga*/bin/naga")
            spv_val = find_oracle("/nix/store/*spirv-tools*/bin/spirv-val")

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
                        verify_metal_live(k_out, (
                            "Library_qGPU_qKernels_qfullscreenQuadVert",
                            "Library_qGPU_qKernels_qpremultiplyAlphaCompute",
                        ))
                        verify_metal_live(c_out, (
                            "Library_qGPU_qComputeKernels_qmipDownsample2x2",
                            "Library_qGPU_qComputeKernels_qacesToneMapCompute",
                            "Library_qGPU_qComputeKernels_qboxBlurHorizontal",
                        ))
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
                        self.assertEqual(set(verify_dxil_files(res.outputs)), {
                            "fullscreenQuadVert", "premultiplyAlphaCompute", "mipDownsample2x2",
                            "acesToneMapCompute", "boxBlurHorizontal"})

            cu_pkg = td / "CudaKernels"
            cu_pkg.mkdir()
            (cu_pkg / "btrc.toml").write_text(manifest("Library.GPU"))
            for name in ("KernelMath.btrc", "ComputeKernels.btrc"):
                shutil.copy2(GPU_STDLIB / name, cu_pkg / name)
            r_cu = build(cu_pkg, td / "store_cu", jobs=2, target="ptx")
            self.assertEqual(r_cu.diagnostics, [], r_cu.diagnostics)
            for each in verify_ptx_files(r_cu.outputs).values():
                self.assertNotIn("bar.sync", each["used"])

            user_pkg = td / "UserShader"
            user_pkg.mkdir()
            (user_pkg / "btrc.toml").write_text(manifest("UserShader", "Library.GPU"))
            (user_pkg / "Post.btrc").write_text(
                "import Library.GPU.KernelMath;\n"
                "@gpu(compute)\n"
                "public void tone(ReadBuffer<f32x4> src, ReadWriteBuffer<f32x4> dst, f32 exp) {\n"
                "\tu32 i = Gpu.globalId().x;\n"
                "\tdst[i] = acesToneMapRgba(src[i], exp);\n"
                "}\n"
            )
            for tgt in ("metal", "wgsl", "ptx", "spirv", "dxil"):
                with self.subTest(cross_pkg=tgt):
                    r_u = build(user_pkg, td / "store_user", jobs=2, target=tgt)
                    self.assertEqual(r_u.diagnostics, [], r_u.diagnostics)
                    self.assertGreater(Path(r_u.outputs[0]).stat().st_size, 0)

            self.assertIsNotNone(spv_path)
            self.assertIsNotNone(dxil_path)
            spv_hdr_hex = ", ".join(str(b) for b in spv_path.read_bytes()[:20])
            dxil_hdr_hex = ", ".join(str(b) for b in dxil_path.read_bytes()[:32])
            lines = _run_gpu_prog(f"""import Library.GPU.ContainerHeaders;
import Library.GPU.KernelMath;

void main() {{
	Vector<u8> sb = [{spv_hdr_hex}];
	MemoryRange<u8> sm = MemoryRange.allocate<u8>(20);
	for (i64 i = 0; i < 20; i += 1) {{ sm[i] = sb[i]; }}
	SpirvHeader sh = SpirvHeader.decode(sm);

	Vector<u8> db = [{dxil_hdr_hex}];
	MemoryRange<u8> dm = MemoryRange.allocate<u8>(32);
	for (i64 i = 0; i < 32; i += 1) {{ dm[i] = db[i]; }}
	DxbcHeader dh = DxbcHeader.decode(dm);

	f32 toneHi = acesFilmicChannel(4.0);
	f32x4 toneVec = acesToneMapRgba(f32x4(2.0, 1.0, 0.5, 1.5), 1.0);
	f32x4 avg = downsampleBox2x2(f32x4(1.0), f32x4(3.0), f32x4(5.0), f32x4(7.0));

	Console.print(sh.magic == 0x07230203 && sh.version == 0x00010500 && sh.bound > 0);
	Console.print(dh.magic == 0x43425844 && dh.version == 1 && dh.partCount == 5 && dh.totalSize > 32);
	Console.print(toneHi > 0.90 && toneHi <= 1.0 && toneVec.w == 1.0 && avg.x == 4.0);
}}
""")
            self.assertEqual(lines, ["true", "true", "true"])


if __name__ == "__main__":
    unittest.main()
