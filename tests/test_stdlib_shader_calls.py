"""`ShaderCalls`: typed calls of `@gpu` functions, run on this machine's GPU by the GPU package.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_stdlib_shader_calls.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from gpu_expected import needs_gpu, no_gpu
from test_stdlib_gpu_faults import vulkan_drivers
from test_stdlib_gpu_vk_d3d12 import build_d3d12_program, find_wine, find_zig_bin, run_windows_program
from test_stdlib_gpu_xplat import LANGUAGE, build, cross_target_sdkroot, find_vulkan_loader, gpu_app_store, make_gpu_app

KERNELS = """
public struct Look { public f32 gain; public f32x2 lift; }

@gpu(compute) public void brighten(ReadBuffer<f32x4> input, WriteBuffer<f32x4> output, u32 count, Look look) {
	u32 i = GPU.globalId().x;
	if (i < count) { output[i] = input[i] * look.gain + f32x4(look.lift.x, look.lift.y, 0.0, 0.0); }
}

// Both functions have a parameter in slot 0, a buffer in one and a value in the other.
@gpu(vertex) public f32x4 corner(ReadBuffer<f32x4> corners, f32x4 shift) { return corners[GPU.vertexIndex()] + shift; }

@gpu(pixel) public f32x4 shade(f32x4 color, f32 gain) { return color * gain; }
"""

MAIN = """
import Library.GPU.{CommandEncoder, Device, Kernels, NativeDevice, PipelineDesc, Queue, RenderPassDesc, ShaderCalls};
import Library.GPU.Settings;
import Library.GPU.Format;
import Library.Core.Bytes.Bytes;
import Library.Core.Collections.Handle;
import Library.Core.MemoryRange;
import Library.Image.{Color, Image, PixelFormat};
import Calls.Kernels;

const i32 SIDE = 8;

/// Runs `brighten` over 64 places and compares each number.
bool computes(GPUDevice device, ShaderCalls shaders) {
	u32 usage = BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST;
	GPUBuffer input = device.createBuffer(1024, usage);
	try {
		GPUBuffer output = device.createBuffer(1024, usage);
		try {
			MemoryRange<u8> given = MemoryRange.allocate<u8>(1024);
			for (i64 n = 0; n < 256; n += 1) { Bytes.writeF32LE(given, n * 4, f32(n)); }
			input.writeBytes(0, given);
			GPUCommandEncoder encoder = device.createCommandEncoder();
			encoder.beginComputePass();
			shaders.dispatch(encoder, GPU.call(brighten, input.argument(), output.argument(), 64, Look(2.0, f32x2(1.0, 0.5))), 64);
			encoder.endComputePass();
			device.queue.submit(encoder.finish());
			device.queue.waitIdle();
			MemoryRange<u8> made = output.readBytes(0, 1024);
			bool right = true;
			for (i64 n = 0; n < 256; n += 1) {
				f32 wanted = f32(n) * 2.0 + (n % 4 == 0 ? f32(1.0) : (n % 4 == 1 ? f32(0.5) : f32(0.0)));
				right = right && Bytes.readF32LE(made, n * 4) == wanted;
			}
			return right;
		} finally { output.close(); }
	} finally { input.close(); }
}

/// Draws a triangle over the left half and the same one, moved and in another color, over the right half, and
/// compares a pixel of each.
bool draws(GPUDevice device, ShaderCalls shaders) {
	GPUBuffer corners = device.createBuffer(48, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_DST);
	try {
		MemoryRange<u8> given = MemoryRange.allocate<u8>(48);
		Vector<f32> places = [-1.0, -3.0, 0.0, 1.0, -1.0, 3.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0];
		for (i64 n = 0; n < places.length; n += 1) { Bytes.writeF32LE(given, n * 4, places[n]); }
		corners.writeBytes(0, given);
		GPUTexture color = device.createTexture(SIDE, SIDE, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC);
		try {
			f32x4 red = f32x4(1.0, 0.0, 0.0, 1.0);
			f32x4 green = f32x4(0.0, 1.0, 0.0, 1.0);
			GPUCall place = GPU.call(corner, corners.argument(), f32x4(0.0));
			GPURenderPipeline pipeline = device.createRenderPipeline(RenderPipelineDesc(shaders.module(place), shaders.module(GPU.call(shade, red, 1.0)), label = "typed"));
			try {
				GPUCommandEncoder encoder = device.createCommandEncoder();
				encoder.beginRenderPass(ColorAttachmentDesc(color.id));
				encoder.setRenderPipeline(pipeline.id);
				shaders.bind(encoder, place);
				shaders.bind(encoder, GPU.call(shade, red, 1.0));
				encoder.draw(3);
				shaders.bind(encoder, GPU.call(corner, corners.argument(), f32x4(1.0, 0.0, 0.0, 0.0)));
				shaders.bind(encoder, GPU.call(shade, green, 1.0));
				encoder.draw(3);
				encoder.endRenderPass();
				device.queue.submit(encoder.finish());
				device.queue.waitIdle();
				MemoryRange<u8> seen = color.readMipBytes(0, 0);
				i64 row = color.mipRowPitch(0) * 4;
				return seen[row] == 255 && seen[row + 1] == 0 && seen[row + 16] == 0 && seen[row + 17] == 255;
			} finally { pipeline.close(); }
		} finally { color.close(); }
	} finally { corners.close(); }
}

/// Shows a picture of four colors in the right half of two frames, and then in a texture that can be read. The image has a
/// format that no GPU has.
bool showsPicture(GPUDevice device, ShaderCalls shaders) {
	Image image = Image.allocate(4, 4, PixelFormat.RGB8);
	image.fillRect(0, 0, 2, 2, Color(255, 0, 0));
	image.fillRect(2, 0, 2, 2, Color(0, 255, 0));
	image.fillRect(0, 2, 2, 2, Color(0, 0, 255));
	image.fillRect(2, 2, 2, 2, Color(255, 255, 255));
	GPUTexture picture = device.createTextureFromImage(image); try {
	GPUSampler smooth = device.createSampler(); try {
	IGPUSwapchain chain = device.createSwapchain(SwapchainDesc(2 * SIDE, SIDE)); try {
		GPUCall corner = GPU.call(pictureCorner, f32x4(0.5, 0.0, 1.0, 1.0));
		GPUCall color = GPU.call(pictureColor, picture.argument(), smooth.argument());
		bool right = picture.mipLevels == 3;
		for (i64 n = 0; n < 2; n += 1) {
			Handle<GPUTexture> shown = Handle<GPUTexture>();
			i64? ticket = device.queue.drawFrame(chain, (encoder, frame) => {
				shown = frame.textureId;
				encoder.beginRenderPass(ColorAttachmentDesc(frame.textureId));
				shaders.draw(encoder, corner, color, 6);
				encoder.endRenderPass();
			});
			right = right && ticket != null && !shown.isNone;
			device.queue.waitIdle();
		}
		return right && showsColors(device, shaders, corner, color);
	} finally { chain.close(); } } finally { smooth.close(); } } finally { picture.close(); }
}

/// Draws the picture into a texture, and compares a pixel of each quarter and two beside the picture.
bool showsColors(GPUDevice device, ShaderCalls shaders, GPUCall corner, GPUCall color) {
	GPUTexture target = device.createTexture(2 * SIDE, SIDE, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC); try {
		GPUCommandEncoder encoder = device.createCommandEncoder();
		encoder.beginRenderPass(ColorAttachmentDesc(target.id));
		shaders.draw(encoder, corner, color, 6);
		encoder.endRenderPass();
		device.queue.submit(encoder.finish());
		MemoryRange<u8> seen = target.readMipBytes();
		i64 pitch = target.mipRowPitch(0);
		Vector<string> found = [];
		for (i64 y = 1; y < SIDE; y += SIDE - 3) {
			for x in [1, SIDE + 1, 2 * SIDE - 2] {
				i64 at = y * pitch + i64(x) * 4;
				found.push(f"{seen[at]},{seen[at + 1]},{seen[at + 2]}");
			}
		}
		return string.join(found, " ") == "0,0,0 255,0,0 0,255,0 0,0,0 0,0,255 255,255,255";
	} finally { target.close(); }
}

void main() {
	GPUDevice device = openNativeDevice();
	try {
		ShaderCalls shaders = ShaderCalls(device);
		Console.print(f"{device.adapterInfo.name}: {computes(device, shaders)} {draws(device, shaders)} {showsPicture(device, shaders)}");
		Console.print(f"messages call it {shaders.module(GPU.call(shade, f32x4(0.0), 1.0)).name}");
		shaders.clear();
	} finally { device.close(); }
}
"""


class ShaderCalls(unittest.TestCase):
    """The program has the shaders of its own system, so it runs on that system's GPU backend."""

    def built(self, tmp: Path) -> str:
        package = make_gpu_app(tmp, "Calls", MAIN)
        (package / "Kernels.btrc").write_text(KERNELS)
        made = build.build(package, gpu_app_store(), jobs=4, language=LANGUAGE)
        self.assertEqual(made.diagnostics, [])
        return str(made.executable)

    def check(self, executable: str, **environment: str) -> None:
        self.right(subprocess.run([executable], capture_output=True, text=True, timeout=60,
                                  env={**os.environ, "BTRC_GUI_BACKGROUND": "1", **environment}))

    def right(self, ran: subprocess.CompletedProcess) -> None:
        needs_gpu(ran)
        self.assertEqual((ran.returncode, ran.stderr), (0, ""))
        self.assertRegex(ran.stdout, r"^.+: true true true\nmessages call it shade\n$")

    @unittest.skipUnless(sys.platform == "darwin", "needs macOS")
    def test_metal_gets_what_the_calls_pass(self):
        with tempfile.TemporaryDirectory() as folder:
            self.check(self.built(Path(folder)))

    @unittest.skipUnless(sys.platform.startswith("linux"), "needs Linux with a Vulkan driver")
    def test_vulkan_gets_what_the_calls_pass(self):
        if (loader := find_vulkan_loader()) is None:
            no_gpu("vulkan", "found no Vulkan loader")
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            with cross_target_sdkroot("linux", tmp):
                executable = self.built(tmp)
            for driver in vulkan_drivers():
                with self.subTest(driver=driver or "this computer's"):
                    self.check(executable, LD_LIBRARY_PATH=str(loader), **({"VK_DRIVER_FILES": driver} if driver else {}))

    @unittest.skipUnless(sys.platform == "win32" or sys.platform.startswith("linux"), "needs Windows, or Linux with Wine")
    def test_direct3d_12_gets_what_the_calls_pass(self):
        if find_zig_bin() is None or (find_wine() is None and sys.platform != "win32"):
            no_gpu("d3d12", "found no zig to link a Windows program with, or no Wine to run it")
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            (tmp / "Calls").mkdir()
            (tmp / "Calls" / "Kernels.btrc").write_text(KERNELS)
            self.right(run_windows_program(build_d3d12_program(tmp, "Calls", MAIN), tmp))


if __name__ == "__main__":
    unittest.main()
