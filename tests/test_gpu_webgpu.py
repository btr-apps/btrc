"""End-to-end WebGPU runtime and software fallback tests in live headless Chrome."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "engine" / "python"), str(ROOT / "tests")]

from manifests import manifest  # noqa: E402
from tests import web_chrome  # noqa: E402
from tests.devices import Streams, device, run_on  # noqa: E402
from tests.devices.page import Page  # noqa: E402

KERNELS_SRC = """
@specialize(0) const u32 SCALE = 1;

public struct Tint {
	public f32x4 gain;
	public f32 bias;
	public u32 count;

	public Tint(f32x4 gain, f32 bias, u32 count) {
		self.gain = gain;
		self.bias = bias;
		self.count = count;
	}
}

@gpu(compute)
public void scaleAdd(ReadBuffer<f32x4> input, WriteBuffer<f32x4> output, Tint tint, f32 extra) {
	u32 i = GPU.globalId().x;
	if (i < tint.count) {
		f32x4 v = input[i];
		f32 s = f32(SCALE);
		output[i] = f32x4(v.x * tint.gain.x * s + tint.bias, v.y * tint.gain.y * s + extra, v.z * tint.gain.z, v.w);
	}
}

public struct QuadOut {
	@position public f32x4 position;
	public f32x2 uv;
}

@gpu(vertex)
public QuadOut fullTri(f32 depthZ) {
	u32 vid = GPU.vertexIndex();
	f32 x = vid == 1 ? 3.0 : -1.0;
	f32 y = vid == 2 ? -3.0 : 1.0;
	f32 u = vid == 1 ? 2.0 : 0.0;
	f32 v = vid == 2 ? 2.0 : 0.0;
	return QuadOut(f32x4(x, y, depthZ, 1.0), f32x2(u, v));
}

@gpu(pixel)
public f32x4 sampleTint(QuadOut at, Texture2D<f32> pic, Sampler samp, f32x4 mult) {
	return sample(pic, samp, at.uv) * mult;
}
"""

MAIN_SRC = """import WebGPUApp.Kernels;
import Library.Core.MemoryRange;
import Library.Geometry.Rect;
import Library.GPU.Backend;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Format;
import Library.GPU.NativeDevice;
import Library.GPU.PipelineDesc;
import Library.GPU.RenderPassDesc;
import Library.GPU.Settings;
import Library.GPU.ShaderCalls;
import Library.GPU.ShaderModule;
import Library.GPU.WebGPUBackend;

string runWorkload(GPUDevice dev) {
	ShaderCalls calls = ShaderCalls(dev);
	ShaderCalls specCalls = ShaderCalls(dev, [ShaderSpecConstant.fromU32(0, 3)]);
	GPUBuffer src = dev.createBuffer(64, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_DST | BUFFER_USAGE_COPY_SRC); try {
	GPUBuffer dst = dev.createBuffer(64, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_DST | BUFFER_USAGE_COPY_SRC); try {
	GPUBuffer copyDst = dev.createBuffer(64, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_DST | BUFFER_USAGE_COPY_SRC); try {
	GPUTexture tex = dev.createTexture(4, 4, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_COPY_SRC | TEXTURE_USAGE_RENDER_TARGET, mipLevels = 3); try {
	GPUTexture target = dev.createTexture(4, 4, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC); try {
	GPUTexture depth = dev.createTexture(4, 4, GPUFormat.D32Float, TEXTURE_USAGE_RENDER_TARGET); try {
	GPUSampler samp = dev.createSampler(SamplerDesc(GPUFilterMode.Nearest, GPUFilterMode.Nearest, GPUFilterMode.Nearest)); try {
	IGPUSwapchain chain = dev.createSwapchain(SwapchainDesc(4, 4, GPUFormat.RGBA8Unorm)); try {
		// 1. Compute with storage buffers + struct/scalar push constants + @specialize override.
		MemoryRange<f32> inVals = MemoryRange.allocate<f32>(16);
		for (i64 i = 0; i < 4; i += 1) {
			inVals[i * 4 + 0] = f32(i + 1);
			inVals[i * 4 + 1] = f32((i + 1) * 2);
			inVals[i * 4 + 2] = 0.5;
			inVals[i * 4 + 3] = 1.0;
		}
		src.writeBytes(0, inVals.reinterpret<u8>());
		Tint tint = Tint(f32x4(2.0, 0.5, 4.0, 1.0), 10.0, 4);
		GPUCommandEncoder enc = dev.createCommandEncoder("compute");
		enc.beginComputePass();
		calls.dispatch(enc, GPU.call(scaleAdd, src.argument(), dst.argument(), tint, 1.5), 4);
		enc.endComputePass();
		enc.copyBufferToBuffer(dst.id, 0, copyDst.id, 0, 64);
		i64 t1 = dev.queue.submit(enc.finish());
		dev.queue.waitFor(t1);
		MemoryRange<u8> outRaw = copyDst.readBytes(0, 64);
		MemoryRange<f32> outF = outRaw.reinterpret<f32>();

		// Run again with @specialize SCALE = 3.
		enc.reset();
		enc.beginComputePass();
		specCalls.dispatch(enc, GPU.call(scaleAdd, src.argument(), dst.argument(), tint, 1.5), 4);
		enc.endComputePass();
		dev.queue.waitFor(dev.queue.submit(enc.finish()));
		MemoryRange<f32> specF = dst.readBytes(0, 64).reinterpret<f32>();

		// Unaligned buffer write + readback.
		MemoryRange<u8> patch = MemoryRange.allocate<u8>(5);
		for (i64 i = 0; i < 5; i += 1) { patch[i] = u8(41 + i); }
		copyDst.writeBytes(1, patch);
		MemoryRange<u8> unaligned = copyDst.readBytes(1, 5);

		// 2. Upload 4x4 texture (top half red, bottom half blue) + generateMipmaps.
		i64 pitch = tex.mipRowPitch(0);
		MemoryRange<u8> pixels = MemoryRange.allocate<u8>(pitch * 4);
		for (i32 y = 0; y < 4; y += 1) {
			for (i32 x = 0; x < 4; x += 1) {
				i64 off = i64(y) * pitch + i64(x) * 4;
				pixels[off + 0] = y < 2 ? 200 : 40;
				pixels[off + 1] = 100;
				pixels[off + 2] = y < 2 ? 40 : 200;
				pixels[off + 3] = 255;
			}
		}
		GPUBuffer upload = dev.createBuffer(pixels.length, BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST);
		try {
			upload.writeBytes(0, pixels);
			enc.reset();
			enc.copyBufferToTexture(BufferRows(upload.id, 0, pitch), TextureRegion(tex.id, 0, 0, 4, 4));
			enc.generateMipmaps(tex.id);
			dev.queue.waitFor(dev.queue.submit(enc.finish()));
		} finally { upload.close(); }
		MemoryRange<u8> mip2 = tex.readMipBytes(2, 0);

		// 3. Render pass with multi-entry vertex + pixel shaders, depth test, blending, push constants, and texture sampling.
		enc.reset();
		enc.beginRenderPass(ColorAttachmentDesc(target.id, GPULoadOp.Clear, GPUStoreOp.Store, f64x4(0.0, 0.0, 0.0, 1.0)), DepthStencilAttachmentDesc(depth.id, GPULoadOp.Clear, GPUStoreOp.Store, 1.0));
		enc.setViewport(Rect(0.0, 0.0, 4.0, 4.0));
		enc.setScissor(Rect(0.0, 0.0, 4.0, 4.0));
		// First draw at z=0.5 with half red/blue tint.
		calls.draw(enc, GPU.call(fullTri, 0.5), GPU.call(sampleTint, tex.argument(), samp.argument(), f32x4(1.0, 1.0, 1.0, 1.0)), 3);
		// Second draw at z=0.8 (behind z=0.5 -> rejected by depth test!).
		calls.draw(enc, GPU.call(fullTri, 0.8), GPU.call(sampleTint, tex.argument(), samp.argument(), f32x4(0.0, 0.0, 0.0, 1.0)), 3);
		// Third draw at z=0.2 (in front) with 50% alpha green blend.
		calls.draw(enc, GPU.call(fullTri, 0.2), GPU.call(sampleTint, tex.argument(), samp.argument(), f32x4(0.0, 1.0, 0.0, 0.5)), 3, isBlended = true);
		enc.endRenderPass();
		dev.queue.waitFor(dev.queue.submit(enc.finish()));
		MemoryRange<u8> rendered = target.readMipBytes(0, 0);
		i64 rPitch = target.mipRowPitch(0);
		i64 px0 = 0;
		i64 px3 = rPitch * 3;

		// 4. Offscreen swapchain acquire + render + copyTextureToBuffer + submitAndPresent + readback.
		SwapchainFrame? frame = chain.acquireNextDrawable(dev.queue.poll());
		if (frame == null) {
			throw StateError("failed to acquire swapchain frame");
		}
		MemoryRange<u8> swPx = MemoryRange.allocate<u8>(4);
		GPUBuffer swBuf = dev.createBuffer(1024, BUFFER_USAGE_COPY_DST | BUFFER_USAGE_COPY_SRC);
		try {
			enc.reset();
			enc.beginRenderPass(ColorAttachmentDesc(frame.textureId, GPULoadOp.Clear, GPUStoreOp.Store, f64x4(0.2, 0.4, 0.8, 1.0)));
			enc.endRenderPass();
			enc.copyTextureToBuffer(TextureRegion(frame.textureId, 0, 0, 4, 4), BufferRows(swBuf.id, 0, 256));
			i64 pt = dev.queue.submitAndPresent(enc.finish(), chain, frame);
			dev.queue.waitFor(pt);
			swPx = swBuf.readBytes(0, 4);
		} finally { swBuf.close(); }

		return f"c0={i32(outF[0])},{i32(outF[1] * 2.0)},{i32(outF[2])}|c3={i32(outF[12])},{i32(outF[13] * 2.0)}|sp0={i32(specF[0])}|ua={unaligned[0]},{unaligned[4]}|mip={mip2[0]},{mip2[1]},{mip2[2]}|top={rendered[px0]},{rendered[px0 + 1]},{rendered[px0 + 2]}|bot={rendered[px3]},{rendered[px3 + 1]},{rendered[px3 + 2]}|sw={swPx[0]},{swPx[1]},{swPx[2]}";
	} finally { chain.close(); }
	} finally { samp.close(); }
	} finally { depth.close(); }
	} finally { target.close(); }
	} finally { tex.close(); }
	} finally { copyDst.close(); }
	} finally { dst.close(); }
	} finally { src.close(); specCalls.clear(); calls.clear(); }
}

void main() {
	Console.print(f"nativeKind={nativeBackendKind() == GPUBackendKind.WebGPU}");
	Console.print(f"webgpuAvail={isBackendAvailable(GPUBackendKind.WebGPU)}");
	bool openThrew = false;
	try {
		WebGPUBackend b = WebGPUBackend.open();
		b.closeBackend();
	} catch (StateError err) {
		openThrew = true;
	}
	Console.print(f"openThrew={openThrew}");

	GPUDevice nativeDev = openNativeDevice();
	try {
		Console.print(f"adapterKind={nativeDev.adapterInfo.kind == GPUBackendKind.WebGPU ? "webgpu" : "software"}");
		Console.print(f"isSoftware={nativeDev.adapterInfo.isSoftware}");
		Console.print(f"native={runWorkload(nativeDev)}");
		if (nativeDev.adapterInfo.kind == GPUBackendKind.WebGPU) {
			bool badShaderThrew = false;
			try {
				ShaderModule bad = ShaderModule.fromWGSL("bad_main", GPUShaderStage.Compute, "this is not valid wgsl !!!");
				GPUComputePipeline p = nativeDev.createComputePipeline(bad, "bad");
				p.close();
			} catch (StateError err) {
				badShaderThrew = err.message().contains("WebGPU");
			}
			Console.print(f"validation={badShaderThrew}");
		}
	} finally {
		nativeDev.close();
	}

	GPUDevice swDev = GPUDevice.createSoftware();
	try {
		Console.print(f"software={runWorkload(swDev)}");
	} finally {
		swDev.close();
	}
}
"""


def make_webgpu_package(folder: Path) -> Path:
    pkg = folder / "WebGPUApp"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "btrc.toml").write_text(manifest("WebGPUApp", "Library.Core", "Library.Geometry", "Library.GPU"))
    (pkg / "Kernels.btrc").write_text(KERNELS_SRC)
    (pkg / "Main.btrc").write_text(MAIN_SRC)
    return pkg


def parse_kv(text: str) -> dict[str, str]:
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


def assert_close_workload(test: unittest.TestCase, actual: str, expected: str) -> None:
    """Compares workload summary strings, allowing +/- 1 LSB on GPU blending/mipmap rounding."""
    got = dict(part.split("=", 1) for part in actual.split("|"))
    want = dict(part.split("=", 1) for part in expected.split("|"))
    test.assertEqual(set(got.keys()), set(want.keys()))
    for key in want:
        g_nums = [int(x) for x in got[key].split(",")]
        w_nums = [int(x) for x in want[key].split(",")]
        test.assertEqual(len(g_nums), len(w_nums), f"key {key}: {got[key]} vs {want[key]}")
        tol = 1 if key in ("mip", "top", "bot", "sw") else 0
        for a, b in zip(g_nums, w_nums):
            test.assertLessEqual(abs(a - b), tol, f"key {key}: {got[key]} vs {want[key]}")


class WebGPURuntimeTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory(prefix="btrc-webgpu-")
        self.addCleanup(self._dir.cleanup)
        self.folder = Path(self._dir.name)
        if why := device("chrome").missing():
            self.skipTest(f"Chrome unavailable: {why}")

    def test_real_webgpu_compute_render_and_parity_in_chrome(self):
        pkg = make_webgpu_package(self.folder)
        for page_name in ("chrome-one-thread", "chrome"):
            with self.subTest(page=page_name):
                ran = run_on(page_name, pkg, timeout=240)
                kv = parse_kv(ran.output)
                self.assertEqual(kv["nativeKind"], "true", ran.output)
                self.assertEqual(kv["webgpuAvail"], "true", ran.output)
                self.assertEqual(kv["openThrew"], "false", ran.output)
                self.assertEqual(kv["adapterKind"], "webgpu", ran.output)
                self.assertEqual(kv["isSoftware"], "false", ran.output)
                self.assertEqual(kv["validation"], "true", ran.output)
                assert_close_workload(self, kv["native"], kv["software"])
                # Spot-check exact compute and unaligned readback values.
                self.assertIn("c0=12,5,2", kv["native"])
                self.assertIn("c3=18,11", kv["native"])
                self.assertIn("sp0=16", kv["native"])
                self.assertIn("ua=41,45", kv["native"])

    def test_software_fallback_when_webgpu_unavailable(self):
        from unittest import mock
        from tests.devices import page as page_mod
        pkg = make_webgpu_package(self.folder)
        cases = (
            ("no_navigator_gpu", 'for (const P of [globalThis.Navigator?.prototype, globalThis.WorkerNavigator?.prototype]) { if (P) Object.defineProperty(P, "gpu", { get: () => undefined, configurable: true }); }'),
            ("null_adapter", 'if (globalThis.GPU) { GPU.prototype.requestAdapter = () => Promise.resolve(null); }'),
        )
        for page_name in ("chrome-one-thread", "chrome"):
            program = device(page_name).built(pkg)
            for label, script in cases:
                with self.subTest(page=page_name, case=label):
                    injected = f"<script data-btrc>{script}</script>" + page_mod.OURS
                    with (mock.patch.object(page_mod, "OURS", injected), Page(program, [], self.folder, {}) as page,
                          web_chrome.Chrome(seconds=180) as chrome, tempfile.TemporaryFile() as output):
                        chrome.open(page.url)
                        status = page.result(180, Streams(0, output, output), chrome.told)
                        output.seek(0)
                        text = output.read().decode()
                        self.assertEqual(status, 0, f"{text}\n{chrome.told()}")
                        kv = parse_kv(text)
                        self.assertEqual(kv["nativeKind"], "true", text)
                        self.assertEqual(kv["webgpuAvail"], "false", text)
                        self.assertEqual(kv["openThrew"], "true", text)
                        self.assertEqual(kv["adapterKind"], "software", text)
                        self.assertEqual(kv["isSoftware"], "true", text)
                        self.assertEqual(kv["native"], kv["software"])


if __name__ == "__main__":
    unittest.main()
