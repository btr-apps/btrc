"""End-to-end tests for declarative `Library.GPU` (Step 17 Branch A).

Covers 5-backend `Formats` & 4-backend `PipelineState` (including `GpuResourceState` and
`GpuBackend` profiles) + `E0146` checks, `from-targets` metadata, binary `ContainerHeaders`
codecs, `GpuCommandEncoder` pass state machine + NaN/Inf viewport guards, software reference
`GpuDevice` execution (overlapping copies, alignment-padding OOB isolation, closed-device
propagation, limit/index-buffer enforcement, NaN clear safety), `E0141` `@closes` compile checks,
`UploadRing` wrap-around/open-frame reset/monotonic fences, `ReadbackRing` tagged-union polling,
`TilePyramidCache` slot/cache sync under cancellation/eviction, `FrameStream` foreign-slot
rejection + overflow-safe averaging, and cross-target GPU shader compilation across all 5 targets.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_stdlib_gpu.py tests/test_limits.py
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from test_gpu import (  # noqa: E402
    find_oracle,
    in_sandbox,
    verify_cuda_syntax,
    verify_dxil,
    verify_dxil_live,
    verify_metal_live,
    verify_spirv,
)

GPU_STDLIB = ROOT / "stdlib" / "GPU"


def _build_gpu_prog(code: str, extra_deps: tuple[str, ...] = ()):
    td = tempfile.TemporaryDirectory(prefix="btrc-gpu-std-")
    root = Path(td.name)
    pkg = root / "GpuTestApp"
    pkg.mkdir()
    deps = ("Library.Core", "Library.System", "Library.GPU", *extra_deps)
    dep_lines = "\n".join(f"dependency {d};" for d in deps)
    (pkg / "package.btrd").write_text(f"package GpuTestApp;\n{dep_lines}\n")
    (pkg / "Main.btrc").write_text(code)
    return td, build(pkg, root / "store", jobs=2)


def _run_gpu_prog(code: str, extra_deps: tuple[str, ...] = ()) -> list[str]:
    td, res = _build_gpu_prog(code, extra_deps)
    try:
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = subprocess.run([res.executable], capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            raise AssertionError(f"exit={proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        return proc.stdout.splitlines()
    finally:
        td.cleanup()


class TestStdlibGpu(unittest.TestCase):
    def test_formats_pipeline_state_and_from_targets_complete(self):
        lines = _run_gpu_prog("""import Library.Core.Bytes.Ascii;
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
		&& webgpuBlendFactor(GpuBlendFactor.OneMinusSrcAlpha) == "one-minus-src-alpha"
		&& d3d12BlendOp(GpuBlendOp.Add) == 1 && webgpuBlendOp(GpuBlendOp.ReverseSubtract) == "reverse-subtract"
		&& d3d12CompareOp(GpuCompareOp.LessEqual) == 4 && webgpuCompareOp(GpuCompareOp.GreaterEqual) == "greater-equal"
		&& vulkanCullMode(GpuCullMode.Back) == 2 && webgpuCullMode(GpuCullMode.Front) == "front"
		&& d3d12Topology(GpuTopology.TriangleList) == 4 && webgpuTopology(GpuTopology.TriangleStrip) == "triangle-strip"
		&& vulkanLoadOp(GpuLoadOp.Clear) == 1 && webgpuLoadOp(GpuLoadOp.Load) == "load"
		&& vulkanStoreOp(GpuStoreOp.Store) == 0 && webgpuStoreOp(GpuStoreOp.DontCare) == "discard"
		&& metalFilterMode(GpuFilterMode.Linear) == 1 && webgpuFilterMode(GpuFilterMode.Nearest) == "nearest"
		&& metalAddressMode(GpuAddressMode.MirrorRepeat) == 3 && webgpuAddressMode(GpuAddressMode.ClampToEdge) == "clamp-to-edge"
		&& vulkanShaderStage(GpuShaderStage.Compute) == 32 && webgpuShaderStage(GpuShaderStage.Pixel) == "fragment"
		&& metalResourceState(GpuResourceState.RenderTarget) == 3
		&& vulkanResourceState(GpuResourceState.CopySrc) == 6
		&& d3d12ResourceState(GpuResourceState.CopyDst) == 1024
		&& webgpuResourceState(GpuResourceState.ShaderRead) == "shader-read"
		&& cudaBe.shaderTarget == "cuda" && cudaBe.supportsCompute && !cudaBe.supportsGraphics
		&& metalBe.shaderTarget == "metal" && metalBe.supportsGraphics && metalBe.supportsReadback;

	Vector<GpuTargetInfo> targets = gpuShaderTargets();
	GpuTargetInfo? m = findGpuTarget("metal");
	GpuTargetInfo? w = findGpuTarget("wgsl");
	GpuTargetInfo? cu = findGpuTarget("cuda");
	GpuTargetInfo? spv = findGpuTarget("spirv");
	GpuTargetInfo? dx = findGpuTarget("dxil");
	bool tgtOk = targets.length == 5
		&& m != null && m.extension == "metal" && m.format == "text" && !m.isBinary
		&& w != null && w.extension == "wgsl" && !w.isBinary
		&& cu != null && cu.extension == "cu" && !cu.isBinary
		&& spv != null && spv.extension == "spv" && spv.format == "words" && spv.isBinary
		&& dx != null && dx.extension == "dxil" && dx.format == "bitstream" && dx.isBinary
		&& findGpuTarget("nonexistent") == null;

	Console.print(fmtOk && pitchOk && backendOk);
	Console.print(pipeOk && tgtOk);
}
""")
        self.assertEqual(lines, ["true", "true"])

    def test_missing_backend_row_triggers_e0146(self):
        with tempfile.TemporaryDirectory(prefix="btrc-gpu-e0146-") as raw:
            td = Path(raw)
            for name, mod, bad_row in (
                ("BadGpuFmt", "Formats", ("tables/formats.btrd", "tables/formats_emit.btrd", "", '@row("cuda_format"', "row D24PlusStencil8;", "cuda_format")),
                ("BadGpuPipe", "PipelineState", ("tables/pipeline_state.btrd", "tables/pipeline_state_emit.btrd", 'from-targets = ["metal", "wgsl", "cuda", "spirv", "dxil"]\n', '@row("d3d12_state", parent = "GpuResourceState"', "row Present;", "d3d12_state")),
            ):
                sch, tpl, ft, pat1, pat2, exp = bad_row
                pkg = td / name
                shutil.copytree(GPU_STDLIB, pkg)
                (pkg / "package.btrd").write_text(f"package {name};\ndependency Library.Core;\ndependency Library.System;\n")
                (pkg / "btrc.toml").write_text(f'[[generate]]\nmodule = "{name}.{mod}"\nschema = ["{sch}"]\ntemplate = "{tpl}"\n{ft}')
                txt = (pkg / sch).read_text()
                (pkg / sch).write_text("\n".join(ln for ln in txt.splitlines() if not (pat1 in ln and pat2 in ln)) + "\n")
                for stray in pkg.glob("*.btrc"):
                    stray.unlink()
                (pkg / "Main.btrc").write_text(f"import {name}.{mod};\nvoid main() {{}}\n")
                res = build(pkg, td / f"store_{name}")
                self.assertTrue(any("E0146" in d and exp in d for d in res.diagnostics), res.diagnostics)

    def test_closes_resources_require_closing_e0141(self):
        cases = (
            ("GpuDevice", "import Library.GPU.Device;\nvoid main() { GpuDevice d = GpuDevice.createSoftware(); }\n"),
            ("GpuBuffer", "import Library.GPU.Device;\nvoid main() { GpuDevice d = GpuDevice.createSoftware(); try { GpuBuffer b = d.createBuffer(64, BUFFER_USAGE_STORAGE); } finally { d.close(); } }\n"),
            ("GpuTexture", "import Library.GPU.Device;\nimport Library.GPU.Formats;\nvoid main() { GpuDevice d = GpuDevice.createSoftware(); try { GpuTexture t = d.createTexture(4, 4, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED); } finally { d.close(); } }\n"),
            ("GpuRenderPipeline", "import Library.GPU.Device;\nimport Library.GPU.Formats;\nvoid main() { GpuDevice d = GpuDevice.createSoftware(); try { GpuRenderPipeline p = d.createRenderPipeline(GpuPipelineDesc(\"rp\", GpuFormat.RGBA8Unorm)); } finally { d.close(); } }\n"),
            ("GpuComputePipeline", "import Library.GPU.Device;\nvoid main() { GpuDevice d = GpuDevice.createSoftware(); try { GpuComputePipeline p = d.createComputePipeline(\"mipDownsample2x2\"); } finally { d.close(); } }\n"),
            ("TilePyramidCache", "import Library.GPU.TilePyramid;\nimport Library.System.WorkScheduler;\nvoid main() { WorkScheduler s = WorkScheduler(1, 2); try { TilePyramidCache c = TilePyramidCache(4, 1024, 512, s, 0); } finally { s.close(); } }\n"),
        )
        for label, src in cases:
            with self.subTest(closes=label):
                td, res = _build_gpu_prog(src)
                try:
                    self.assertTrue(any("E0141" in d for d in res.diagnostics), f"{label}: {res.diagnostics}")
                finally:
                    td.cleanup()

    def test_container_headers_binary_codecs_and_errors(self):
        lines = _run_gpu_prog("""import Library.GPU.ContainerHeaders;

void main() {
	SpirvHeader spv = SpirvHeader(0x07230203, 0x00010500, 0x00000000, 64, 0);
	MemoryRange<u8> spvRaw = spv.encode();
	SpirvHeader spvDec = SpirvHeader.decode(spvRaw);
	bool spvOk = SpirvHeader.byteSize() == 20 && spvRaw.length == 20
		&& spvDec.magic == 0x07230203 && spvDec.version == 0x00010500 && spvDec.bound == 64;

	DxbcHeader dx = DxbcHeader(0x44584243, 0x11223344, 0x55667788, 0x99AABBCC, 0xDDEEFF00, 1, 512, 4);
	MemoryRange<u8> dxRaw = dx.encode();
	DxbcHeader dxDec = DxbcHeader.decode(dxRaw);
	bool dxOk = DxbcHeader.byteSize() == 32 && dxRaw.length == 32
		&& dxRaw[0] == 0x44 && dxRaw[1] == 0x58 && dxRaw[2] == 0x42 && dxRaw[3] == 0x43
		&& dxDec.version == 1 && dxDec.totalSize == 512 && dxDec.partCount == 4 && dxDec.checksum1 == 0x55667788;

	GpuShaderBundleHeader bun = GpuShaderBundleHeader(0x42544753, 1, 5, 0x0003, 4096, 0x123456789ABCDEF0);
	MemoryRange<u8> bunRaw = bun.encode();
	GpuShaderBundleHeader bunDec = GpuShaderBundleHeader.decode(bunRaw);
	bool bunOk = GpuShaderBundleHeader.byteSize() == 24 && bunRaw.length == 24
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
        lines = _run_gpu_prog("""import Library.Core.Bytes.Ascii;
import Library.Core.Math;
import Library.GPU.Backend;
import Library.GPU.Commands;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.GPU.Handles;
import Library.GPU.PipelineDesc;
import Library.GPU.PipelineState;
import Library.GPU.Queue;
import Library.GPU.SoftwareBackend;
import Library.GPU.SoftwareCompute;
import Library.GPU.SoftwareRaster;

GpuTextureId closedTexture() {
	GpuDevice dev = GpuDevice.createSoftware();
	try { GpuTexture t = dev.createTexture(4, 4, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET); try { return t.id; } finally { t.close(); } } finally { dev.close(); }
}

void main() {
	GpuBufferId b1 = GpuBufferId();
	// 1. Metadata queries on split SetRenderPipeline / SetComputePipeline + typed barriers.
	bool metaOk = requiresRenderPass(GpuCommand.SetRenderPipeline(GpuRenderPipelineId()))
		&& !requiresComputePass(GpuCommand.SetRenderPipeline(GpuRenderPipelineId()))
		&& requiresComputePass(GpuCommand.SetComputePipeline(GpuComputePipelineId()))
		&& !requiresRenderPass(GpuCommand.SetComputePipeline(GpuComputePipelineId()))
		&& requiresRenderPass(GpuCommand.Draw(3, 1, 0, 0))
		&& requiresComputePass(GpuCommand.Dispatch(1, 1, 1))
		&& allowedOutsidePass(GpuCommand.CopyBufferToBuffer(b1, 0, b1, 0, 16))
		&& commandName(GpuCommand.EndRenderPass) == "END_RENDER_PASS"
		&& commandOpcode(GpuCommand.BufferBarrier(b1, GpuResourceState.Undefined, GpuResourceState.CopySrc)) == 19;

	// 2. Encoder pass state machine + NaN/Inf viewport rejection.
	GpuCommandEncoder bad = GpuCommandEncoder("neg");
	bool encErrs = true;
	try { bad.draw(3); encErrs = false; } catch (StateError e) {}
	try { bad.dispatch(1); encErrs = false; } catch (StateError e) {}
	try { bad.beginRenderPass(GpuTextureId()); encErrs = false; } catch (InvalidArgumentError e) {}
	bad.beginRenderPass(closedTexture());
	try { bad.beginRenderPass(closedTexture()); encErrs = false; } catch (StateError e) {}
	try { bad.beginComputePass(); encErrs = false; } catch (StateError e) {}
	try { bad.dispatch(1); encErrs = false; } catch (StateError e) {}
	try { bad.copyBufferToBuffer(b1, 0, b1, 0, 4); encErrs = false; } catch (StateError e) {}
	try { bad.setViewport(0.0, 0.0, 0.0, 100.0); encErrs = false; } catch (InvalidArgumentError e) {}
	f32 nanF = f32(Math.nan());
	f32 infF = f32(Math.inf());
	try { bad.setViewport(nanF, 0.0, 10.0, 10.0); encErrs = false; } catch (InvalidArgumentError e) {}
	try { bad.setViewport(0.0, 0.0, nanF, 10.0); encErrs = false; } catch (InvalidArgumentError e) {}
	try { bad.setViewport(0.0, 0.0, infF, 10.0); encErrs = false; } catch (InvalidArgumentError e) {}
	try { bad.setViewport(0.0, 0.0, 10.0, 10.0, nanF, 1.0); encErrs = false; } catch (InvalidArgumentError e) {}
	try { bad.setScissor(-1, 0, 10, 10); encErrs = false; } catch (InvalidArgumentError e) {}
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
					GpuPipelineDesc rpDesc = GpuPipelineDesc("ui", GpuFormat.RGBA8Unorm);
					bool descDefaultsEmpty = rpDesc.vertexEntry == "" && rpDesc.pixelEntry == "";
					GpuRenderPipelineId closedRpId = GpuRenderPipelineId();
					GpuComputePipelineId closedCpId = GpuComputePipelineId();
					GpuRenderPipeline rp = dev.createRenderPipelineFromDesc(RenderPipelineDesc("ui", null, null, "outsideVert", "whiteFrag", null, null, GpuFormat.RGBA8Unorm));
					try {
					closedRpId = rp.id;
					GpuComputePipeline cp = dev.createComputePipeline("mipDownsample2x2", 64, 1, 1, "mip");
					try {
					closedCpId = cp.id;

					// A clear color that isn't a number is refused, and one outside 0 to 1 is clamped.
					GpuCommandEncoder nanEnc = dev.createCommandEncoder("nanClear");
					try { nanEnc.beginRenderPass(tex.id, GpuLoadOp.Clear, GpuStoreOp.Store, nanF); guardsOk = false; } catch (InvalidArgumentError e) {}
					nanEnc.beginRenderPass(tex.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.0, -0.5, 2.5, 1.0);
					nanEnc.endRenderPass();
					nanEnc.beginRenderPass(r8Tex.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.5, 0.0, 0.0, 1.0);
					nanEnc.endRenderPass();
					dev.queue.submit(nanEnc.finish());
					MemoryRange<u8> nanPx = tex.readMipBytes(0, 0);
					MemoryRange<u8> r8Px = r8Tex.readMipBytes(0, 0);
					bool clearOk = nanPx[0] == 0 && nanPx[1] == 0 && nanPx[2] == 255 && nanPx[3] == 255 && r8Px[0] == 128 && r8Px[3] == 128;

					// Full render + indexed draw + compute + mip upload + readback + typed barriers.
					GpuCommandEncoder enc = dev.createCommandEncoder("frame");
					enc.bufferBarrier(padBuf.id, GpuResourceState.Undefined, GpuResourceState.CopySrc);
					enc.textureBarrier(tex.id, GpuResourceState.Undefined, GpuResourceState.RenderTarget);
					enc.beginRenderPass(tex.id, GpuLoadOp.Clear, GpuStoreOp.Store, 1.0, 0.5, 0.0, 1.0);
					enc.setRenderPipeline(rp.id);
					enc.setViewport(0.0, 0.0, 4.0, 4.0);
					enc.setScissor(0, 0, 4, 4);
					enc.setVertexBuffer(0, padBuf.id, 0);
					enc.setIndexBuffer(dstBuf.id, 0, true);
					enc.draw(3);
					enc.drawIndexed(6);
					enc.endRenderPass();
					enc.textureBarrier(tex.id, GpuResourceState.RenderTarget, GpuResourceState.CopySrc);
					enc.copyTextureToBuffer(tex.id, 0, 0, 0, 4, 4, dstBuf.id, 0, 256);
					enc.textureBarrier(tex.id, GpuResourceState.CopySrc, GpuResourceState.CopyDst);
					enc.copyBufferToTexture(padBuf.id, 0, 16, tex.id, 1, 0, 0, 2, 2);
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
						&& built.drawCount == 2 && built.dispatchCount == 1 && built.copyCount == 2 && built.barrierCount == 4
						&& dev.executedDraws == 2 && dev.executedDispatches == 1
						&& back[0] == 255 && back[1] == 128 && back[2] == 0 && back[3] == 255
						&& dev.textureState(tex.id) == GpuResourceState.CopyDst
						&& dev.bufferState(padBuf.id) == GpuResourceState.CopySrc
						&& dev.bufferState(GpuBufferId()) == null;

					// Mismatched barrier, DrawIndexed without index buffer, bindGroup/vertexSlot limit OOB, huge rowPitch.
					GpuCommandEncoder badB = dev.createCommandEncoder("badB");
					badB.textureBarrier(tex.id, GpuResourceState.RenderTarget, GpuResourceState.ShaderRead);
					try { dev.queue.submit(badB.finish()); guardsOk = false; } catch (StateError e) {}

					GpuCommandEncoder noIdx = dev.createCommandEncoder("noIdx");
					noIdx.beginRenderPass(tex.id, GpuLoadOp.Load, GpuStoreOp.Store);
					noIdx.setRenderPipeline(rp.id);
					noIdx.drawIndexed(3);
					noIdx.endRenderPass();
					try { dev.queue.submit(noIdx.finish()); guardsOk = false; } catch (StateError e) {}

					GpuCommandEncoder badSlot = dev.createCommandEncoder("badSlot");
					badSlot.beginRenderPass(tex.id, GpuLoadOp.Load, GpuStoreOp.Store);
					badSlot.setVertexBuffer(dev.limits.maxVertexBuffers, padBuf.id, 0);
					badSlot.endRenderPass();
					try { dev.queue.submit(badSlot.finish()); guardsOk = false; } catch (IndexError e) {}

					GpuCommandEncoder badBg = dev.createCommandEncoder("badBg");
					badBg.beginComputePass();
					badBg.bindBuffer(dev.limits.maxBindGroups, dstBuf.id);
					badBg.endComputePass();
					try { dev.queue.submit(badBg.finish()); guardsOk = false; } catch (IndexError e) {}

					GpuCommandEncoder badPitch = dev.createCommandEncoder("badPitch");
					badPitch.copyBufferToTexture(padBuf.id, 0, I64_MAX, tex.id, 0, 0, 0, 2, 2);
					try { dev.queue.submit(badPitch.finish()); guardsOk = false; } catch (InvalidArgumentError e) {}
					} finally { cp.close(); }
					} finally { rp.close(); }
					// Closing pipelines unregisters them from backend state.
					GpuCommandEncoder closedPipeEnc = dev.createCommandEncoder("closedPipe");
					closedPipeEnc.beginRenderPass(tex.id, GpuLoadOp.Load, GpuStoreOp.Store);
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

	Console.print(metaOk && encErrs && sealed.length == 4 && limErrs);
	Console.print(execOk && guardsOk && closedChildOk && customBackendOk);
}
""")
        self.assertEqual(lines, ["true", "true"])

    def test_upload_ring_and_readback_ring(self):
        lines = _run_gpu_prog("""import Library.GPU.Device;
import Library.GPU.ReadbackRing;
import Library.GPU.UploadRing;

void main() {
	// 1. UploadRing: optional tryAllocate, monotonic fences, open-frame empty-ring head reset, 100-frame cycle.
	UploadRing ring = UploadRing(4096, 4096, 3, 32);
	ring.beginFrame();
	i64? o0 = ring.tryAllocate(100, 256);
	i64? o1 = ring.tryAllocate(300, 256);
	bool alignOk = o0 != null && o0 == 0 && o1 != null && o1 == 256;
	if (o1 != null) {
		ring[o1] = 0xAB;
		alignOk = alignOk && ring[o1] == 0xAB;
	}
	ring.endFrame(5);
	// Non-monotonic fence must throw InvalidArgumentError.
	bool monoErr = false;
	ring.beginFrame();
	try { ring.endFrame(4); } catch (InvalidArgumentError e) { monoErr = true; }
	// Retire previous frame WHILE new empty frame is open -> writeHead MUST reset to 0 so full 4096 alloc fits!
	i64 freed = ring.retireFrame(5);
	i64? fullAlloc = ring.tryAllocate(4096, 256);
	bool openResetOk = freed > 0 && ring.usedBytes == 4096 && fullAlloc != null && fullAlloc == 0;
	ring.endFrame(6);
	ring.retireFrame(6);

	// 100 simulated frames with budget enforcement and repeated wrap-arounds.
	UploadRing ring2 = UploadRing(4096, 1536, 3, 32);
	bool loopOk = true;
	i64 nextFence = 1;
	for (i64 f = 0; f < 100; f += 1) {
		if (f >= 2) {
			ring2.retireFrame(nextFence - 2);
		}
		ring2.beginFrame();
		i64? a = ring2.tryAllocate(512, 256);
		i64? b = ring2.tryAllocate(600, 256);
		i64? over = ring2.tryAllocate(500, 256);
		if (a == null || b == null || over != null || (a & 255) != 0 || (b & 255) != 0) {
			loopOk = false;
			break;
		}
		u8 marker = u8((f + 17) & 255);
		ring2[a] = marker;
		ring2[b + 599] = marker;
		if (ring2[a] != marker || ring2[b + 599] != marker) {
			loopOk = false;
			break;
		}
		ring2.endFrame(nextFence);
		nextFence += 1;
	}
	ring2.retireFrame(nextFence);
	bool zeroLeak = ring2.usedBytes == 0 && ring2.inFlightFrames == 0 && ring2.wrapAroundCount > 0 && ring2.lastFramePayloadBytes == 1112;

	// 2. ReadbackRing: optional tickets, tagged-union ReadbackPollResult, direct pollNextReady, GpuBuffer integration.
	ReadbackRing rb = ReadbackRing(3, 64);
	MemoryRange<u8> p1 = MemoryRange.allocate<u8>(8);
	MemoryRange<u8> p2 = MemoryRange.allocate<u8>(8);
	MemoryRange<u8> out = MemoryRange.allocate<u8>(64);
	for (i64 i = 0; i < 8; i += 1) {
		p1[i] = u8(10 + i);
		p2[i] = u8(40 + i);
	}
	i64? t1Opt = rb.requestReadback(p1, 10, 101);
	i64? t2Opt = rb.requestReadback(p2, 12, 102);
	i64? t3Opt = rb.requestReadback(p1, 15, 103);
	i64? fullReject = rb.requestReadback(p1, 16, 104);
	bool rbOk = false;
	if (t1Opt != null && t2Opt != null && t3Opt != null && fullReject == null) {
		i64 t1 = t1Opt;
		i64 t2 = t2Opt;
		i64 t3 = t3Opt;
		bool pendMatch = false;
		switch (rb.pollReadback(t1, 9, out)) { case ReadbackPollResult.Pending: pendMatch = true; default: pendMatch = false; }
		bool readyMatch = false;
		switch (rb.pollReadback(t1, 10, out)) { case ReadbackPollResult.Ready(n): readyMatch = n == 8 && out[0] == 10 && out[7] == 17; default: readyMatch = false; }
		bool unknownMatch = false;
		switch (rb.pollReadback(t1, 10, out)) { case ReadbackPollResult.Unknown: unknownMatch = true; default: unknownMatch = false; }
		bool cancelOk = rb.cancel(t3) && !rb.cancel(t3);
		(i64, i64, i64)? nxt = rb.pollNextReady(12, out);
		bool nextOk = false;
		if (nxt != null) {
			var (ntk, ntag, nlen) = nxt;
			nextOk = ntk == t2 && ntag == 102 && nlen == 8 && out[0] == 40 && rb.pollNextReady(20, out) == null;
		}
		rbOk = pendMatch && readyMatch && unknownMatch && cancelOk && nextOk && rb.activeCount == 0;
	}

	GpuDevice dev = GpuDevice.createSoftware();
	bool bufRbOk = false;
	try {
		GpuBuffer gb = dev.createBuffer(64, BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_MAP_WRITE);
		try {
			gb.writeBytes(4, p2);
			gb.readInto(4, out, 16, 4);
			bool directIntoOk = out[16] == 40 && out[19] == 43;
			try { gb.readInto(4, out, 62, 4); directIntoOk = false; } catch (IndexError e) {}
			i64? bt = rb.requestFromBuffer(gb, 4, 8, 20, 777);
			if (bt != null) {
				switch (rb.pollReadback(bt, 20, out)) { case ReadbackPollResult.Ready(n): bufRbOk = directIntoOk && n == 8 && out[0] == 40 && out[7] == 47 && rb.activeCount == 0; default: bufRbOk = false; }
			}
		} finally { gb.close(); }
	} finally { dev.close(); }

	Console.print(alignOk && monoErr && openResetOk);
	Console.print(loopOk && zeroLeak);
	Console.print(rbOk && bufRbOk);
}
""")
        self.assertEqual(lines, ["true", "true", "true"])

    def test_tile_pyramid_and_frame_stream(self):
        lines = _run_gpu_prog("""import Library.Core.Bytes.Ascii;
import Library.GPU.FrameStream;
import Library.GPU.TilePyramid;
import Library.System.Clock;
import Library.System.Sync;
import Library.System.WorkScheduler;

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

	WorkScheduler sched = WorkScheduler(1, 4);
	bool tileSyncOk = false;
	bool tileCancelSyncOk = false;
	bool slotPressOk = false;
	try {
		TilePyramidCache cache = TilePyramidCache(4, 1024, 512, sched, 0);
		try {
			cache.beginFrame();
			bool rLow = cache.refineTileSync(k0, TileLodState.LowRes, MemoryRange.allocate<u8>(128));
			bool rMid = cache.refineTileSync(k0, TileLodState.MidRes, MemoryRange.allocate<u8>(256));
			bool rOverBudget = cache.refineTileSync(k0, TileLodState.FullRes, MemoryRange.allocate<u8>(512));
			cache.beginFrame();
			bool rFull = cache.refineTileSync(k0, TileLodState.FullRes, MemoryRange.allocate<u8>(512));
			// Oversized tile (> maxMemoryBytes) must fail cleanly without leaking a SlotPool slot!
			TilePyramidCache tinyMem = TilePyramidCache(4, 256, 512, sched, 3);
			bool oversizedSafe = false;
			try {
				tinyMem.beginFrame();
				bool okSmall = tinyMem.refineTileSync(k0, TileLodState.LowRes, MemoryRange.allocate<u8>(128));
				bool failBig = tinyMem.refineTileSync(k1, TileLodState.FullRes, MemoryRange.allocate<u8>(512));
				oversizedSafe = !tinyMem.isClosed && okSmall && !failBig && tinyMem.activeSlotCount == tinyMem.residentCount && tinyMem.residentCount == 1;
			} finally {
				tinyMem.close();
			}
			// Weighted eviction sync: k1 (512) + k2 (512) evicts k0; slot count always == residentCount!
			cache.beginFrame();
			bool addK1 = cache.refineTileSync(k1, TileLodState.FullRes, MemoryRange.allocate<u8>(512));
			cache.beginFrame();
			bool addK2 = cache.refineTileSync(k2, TileLodState.FullRes, MemoryRange.allocate<u8>(512));
			tileSyncOk = rLow && rMid && !rOverBudget && rFull && oversizedSafe && addK1 && addK2
				&& cache.lodOf(k0) == TileLodState.Empty && cache[k1] != null && cache[k2] != null
				&& cache.residentBytes == 1024 && cache.weightedEvictions >= 1
				&& cache.activeSlotCount == cache.residentCount;

			// Null producer must throw InvalidArgumentError; TileLodState.Empty must short-circuit without scheduling.
			bool nullProducerRejected = false;
			try { cache.requestTileAsync(k0, TileLodState.LowRes, null, 100); } catch (InvalidArgumentError e) { nullProducerRejected = true; }

			// WorkScheduler cancellation must NEVER leak or desync SlotPool slots!
			BlockingQueue<i64> gate = BlockingQueue<i64>();
			sched.submit(WorkPriority.Critical, () => {
				gate.pop();
			}, 1);
			TileKey staleA = TileKey(1, 5, 5, 0);
			TileKey staleB = TileKey(1, 5, 6, 0);
			TileKey freshTile = TileKey(1, 6, 6, 0);
			@send Function<MemoryRange<u8>(TileKey, TileLodState)> tileMaker = (TileKey tk, TileLodState lod) => {
				i64 sz = lod == TileLodState.FullRes ? 512 : (lod == TileLodState.MidRes ? 256 : 64);
				MemoryRange<u8> buf = MemoryRange.allocate<u8>(sz);
				buf.fill(u8((tk.x + tk.y + tileLodRank(lod)) & 255));
				return buf;
			};
			bool emptyLodSkipped = !cache.requestTileAsync(k0, TileLodState.Empty, tileMaker, 100) && cache.lodOf(k0) == TileLodState.Empty;
			cache.requestTileAsync(staleA, TileLodState.LowRes, tileMaker, 100);
			cache.requestTileAsync(staleB, TileLodState.LowRes, tileMaker, 110);
			i64 genNext = cache.beginViewport(freshTile.packedKey, freshTile.packedKey + 1);
			cache.requestTileAsync(freshTile, TileLodState.MidRes, tileMaker, 50);
			gate.push(1);
			for (i64 spin = 0; spin < 200; spin += 1) {
				cache.pumpUploads();
				if (cache.lodOf(freshTile) == TileLodState.MidRes) {
					break;
				}
				Clock.sleepMillis(2);
			}
			tileCancelSyncOk = nullProducerRejected && emptyLodSkipped && genNext > 1
				&& cache.lodOf(freshTile) == TileLodState.MidRes
				&& cache.lodOf(staleA) == TileLodState.Empty
				&& cache.lodOf(staleB) == TileLodState.Empty
				&& cache.totalDroppedStale >= 2
				&& cache.activeSlotCount == cache.residentCount;
		} finally {
			cache.close();
		}

		// SlotPool fixed slot-pressure eviction stays 100% synced with WeightedCache.
		TilePyramidCache slotPress = TilePyramidCache(2, 65536, 4096, sched, 2);
		try {
			slotPress.beginFrame();
			bool a = slotPress.refineTileSync(k0, TileLodState.LowRes, MemoryRange.allocate<u8>(64));
			bool b = slotPress.refineTileSync(k1, TileLodState.LowRes, MemoryRange.allocate<u8>(64));
			bool c = slotPress.refineTileSync(k2, TileLodState.LowRes, MemoryRange.allocate<u8>(64));
			slotPressOk = a && b && c && slotPress.residentCount == 2 && slotPress.activeSlotCount == 2;
		} finally {
			slotPress.close();
		}

		// Audit #4 P1 #5: O(1) WeightedCache eviction callback sync across repeated evictions + zero ARC cycles.
		bool o1EvictOk = true;
		{
			TilePyramidCache evCache = TilePyramidCache(32, 512, 32768, sched, 2);
			try {
				evCache.beginFrame();
				for (i64 i = 0; i < 64; i += 1) {
					TileKey tk = TileKey(0, i32(i), 0, 0);
					if (!evCache.refineTileSync(tk, TileLodState.LowRes, MemoryRange.allocate<u8>(128))) {
						o1EvictOk = false;
						break;
					}
					if (evCache.activeSlotCount != evCache.residentCount || evCache.residentBytes > 512) {
						o1EvictOk = false;
						break;
					}
				}
				// In-place upgrade of resident tile evicts older peers without releasing its own slot.
				TileKey lastKey = TileKey(0, 63, 0, 0);
				if (!evCache.refineTileSync(lastKey, TileLodState.FullRes, MemoryRange.allocate<u8>(384))) {
					o1EvictOk = false;
				}
				o1EvictOk = o1EvictOk && evCache.lodOf(lastKey) == TileLodState.FullRes
					&& evCache.weightedEvictions >= 62
					&& evCache.activeSlotCount == evCache.residentCount
					&& evCache.residentCount == 2
					&& evCache.residentBytes == 512;
			} finally {
				evCache.close();
			}
		}
		slotPressOk = slotPressOk && o1EvictOk && Runtime.collectCycles() == 0;
	} finally {
		sched.close();
	}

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
""")
        self.assertEqual(lines, ["true", "true"])

    def test_gpu_kernels_compile_across_targets_and_headers_decode_real_binaries(self):
        with tempfile.TemporaryDirectory(prefix="btrc-gpu-kernels-") as raw:
            td = Path(raw)
            naga = find_oracle("/nix/store/*naga*/bin/naga")
            spv_val = find_oracle("/nix/store/*spirv-tools*/bin/spirv-val")

            gfx_pkg = td / "GpuKernels"
            gfx_pkg.mkdir()
            (gfx_pkg / "package.btrd").write_text("package Library.GPU;\n")
            for name in ("KernelMath.btrc", "ComputeKernels.btrc", "Kernels.btrc"):
                shutil.copy2(GPU_STDLIB / name, gfx_pkg / name)
            spv_path = None
            dxil_path = None
            for tgt in ("metal", "wgsl", "spirv", "dxil"):
                with self.subTest(kernels=tgt):
                    res = build(gfx_pkg, td / "store_gfx", jobs=2, target=tgt)
                    self.assertEqual(res.diagnostics, [], res.diagnostics)
                    k_out = next(p for p in res.outputs if Path(p).stem == "Library.GPU.Kernels")
                    c_out = next(p for p in res.outputs if Path(p).stem == "Library.GPU.ComputeKernels")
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
                        for out_p in (k_out, c_out):
                            raw_b = Path(out_p).read_bytes()
                            info = verify_dxil(raw_b)
                            verify_dxil_live(raw_b, info["bc"])

            cu_pkg = td / "CudaKernels"
            cu_pkg.mkdir()
            (cu_pkg / "package.btrd").write_text("package Library.GPU;\n")
            for name in ("KernelMath.btrc", "ComputeKernels.btrc"):
                shutil.copy2(GPU_STDLIB / name, cu_pkg / name)
            r_cu = build(cu_pkg, td / "store_cu", jobs=2, target="cuda")
            self.assertEqual(r_cu.diagnostics, [], r_cu.diagnostics)
            cu_out = next(p for p in r_cu.outputs if Path(p).stem == "Library.GPU.ComputeKernels")
            self.assertNotIn("__syncthreads", Path(cu_out).read_text())
            verify_cuda_syntax(cu_out)

            user_pkg = td / "UserShader"
            user_pkg.mkdir()
            (user_pkg / "package.btrd").write_text("package UserShader;\ndependency Library.GPU;\n")
            (user_pkg / "Post.btrc").write_text(
                "import Library.GPU.KernelMath;\n"
                "@gpu(compute)\n"
                "public void tone(ReadBuffer<f32x4> src, ReadWriteBuffer<f32x4> dst, f32 exp) {\n"
                "\tu32 i = Gpu.globalId().x;\n"
                "\tdst[i] = acesToneMapRgba(src[i], exp);\n"
                "}\n"
            )
            for tgt in ("metal", "wgsl", "cuda", "spirv", "dxil"):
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
	Console.print(dh.magic == 0x44584243 && dh.version == 1 && dh.partCount == 4 && dh.totalSize > 32);
	Console.print(toneHi > 0.90 && toneHi <= 1.0 && toneVec.w == 1.0 && avg.x == 4.0);
}}
""")
            self.assertEqual(lines, ["true", "true", "true"])


if __name__ == "__main__":
    unittest.main()
