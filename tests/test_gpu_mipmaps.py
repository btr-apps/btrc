"""`generateMipmaps` makes the same levels on every device, for each kind of texture, whether passes can draw to it or not.

The software device's levels are the measure: a texel is a linear sample of the level above at its own center. Metal doesn't say
how it weighs the texels of an odd side, so there only the even ones are compared. Direct3D 12 is Wine's here, or that of Windows
11 with BTRC_WINDOWS_LIVE and the `wine` of a Windows guest first on PATH.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_gpu_mipmaps
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_gpu_math import GpuCase
from test_stdlib_gpu_faults import find_lavapipe
from test_stdlib_gpu_vk_d3d12 import build_d3d12_program, find_cuda_driver, find_wine, find_zig_bin, run_windows_program
from test_stdlib_gpu_xplat import LANGUAGE, cross_target_sdkroot, find_vulkan_loader, make_gpu_app
from test_stdlib_gpu_xplat import build as program_builder

PROGRAM = """import Library.Core.Bytes.{Bits, Bytes};
import Library.Core.Math;
import Library.Core.MemoryRange;
import Library.GPU.{Backend, CommandEncoder, Device, Format, NativeDevice, PipelineDesc, Queue, RenderPassDesc, Settings};

/// How far a value of 1.0 can be off: filters count in steps of 1/256, and formats of 8 bits round once more. In the dark, a small
/// step of light is a larger one of sRGB.
const f32 CLOSE = 0.0125;
const f32 CLOSE_SRGB = 0.02;

/// Some value from 0 to 255 for a place in a texture.
u8 valueAt(i64 x, i64 y, i64 layer, i64 channel) {
	return u8((x * 37 + y * 91 + layer * 53 + channel * 17 + x * y * 13) & 255);
}

/// Fills the first level, has the device make the others, and returns those as numbers up to 1.
Vector<f32> levels(GPUDevice dev, GPUTextureDesc desc) {
	Vector<f32> found = [];
	bool isHalf = desc.format == GPUFormat.RGBA16Float;
	i64 texel = bytesPerPixel(desc.format);
	i64 channels = isHalf ? 4 : texel;
	i64 row = Math.alignUp(i64(desc.width) * texel, 256);
	GPUTexture tex = dev.createTextureWithDesc(desc); try {
	GPUBuffer from = dev.createBuffer(row * i64(desc.height), BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST); try {
		for (i32 layer = 0; layer < desc.depthOrArrayLayers; layer += 1) {
			MemoryRange<u8> bytes = MemoryRange.allocate<u8>(from.byteLength);
			for (i64 y = 0; y < i64(desc.height); y += 1) {
				for (i64 x = 0; x < i64(desc.width); x += 1) {
					for (i64 c = 0; c < channels; c += 1) {
						u8 value = valueAt(x, y, i64(layer), c);
						if (isHalf) {
							Bytes.writeU16LE(bytes, y * row + (x * 4 + c) * 2, Bits.f32ToF16Bits(f32(value) / 255.0));
						} else {
							bytes[y * row + x * texel + c] = value;
						}
					}
				}
			}
			from.writeBytes(0, bytes);
			GPUCommandEncoder copy = dev.createCommandEncoder();
			copy.copyBufferToTexture(BufferRows(from.id, 0, row), TextureRegion(tex.id, 0, 0, desc.width, desc.height, 0, layer));
			dev.queue.submit(copy.finish());
			dev.queue.waitIdle();  // the next layer is written over these bytes
		}
		GPUCommandEncoder make = dev.createCommandEncoder();
		make.generateMipmaps(tex.id);
		dev.queue.submit(make.finish());
		for (i32 mip = 1; mip < desc.mipLevels; mip += 1) {
			i32 layers = desc.dimension == GPUTextureDimension.D3 ? Math.max(1, desc.depthOrArrayLayers >> mip) : desc.depthOrArrayLayers;
			for (i32 layer = 0; layer < layers; layer += 1) {
				MemoryRange<u8> bytes = tex.readMipBytes(mip, layer);
				i64 pitch = tex.mipRowPitch(mip);
				for (i64 y = 0; y < i64(Math.max(1, desc.height >> mip)); y += 1) {
					for (i64 at = 0; at < i64(Math.max(1, desc.width >> mip)) * channels; at += 1) {
						found.push(isHalf ? Bits.f16BitsToF32(Bytes.readU16LE(bytes, y * pitch + at * 2)) : f32(bytes[y * pitch + at]) / 255.0);
					}
				}
			}
		}
	} finally { from.close(); } } finally { tex.close(); }
	return found;
}

void compare(GPUDevice dev, GPUDevice software, string what, GPUTextureDesc desc) {
	Vector<f32> own = levels(dev, desc);
	Vector<f32> right = levels(software, desc);
	f32 most = 0.0;
	for (i64 i = 0; i < right.length; i += 1) {
		most = Math.max(most, Math.abs(own[i] - right[i]));
	}
	string name = f"{webgpuFormatName(desc.format)} {what}{(desc.usage & TEXTURE_USAGE_RENDER_TARGET) != 0 ? ", which can be drawn to" : ""}";
	Console.print(own.length == right.length && most <= (desc.format == GPUFormat.RGBA8UnormSRGB ? CLOSE_SRGB : CLOSE) ? f"{name}: {own.length} values" : f"{name}: {own.length} values, off by {most}");
}

void main() {
	GPUDevice dev = OPENED; try {
	GPUDevice software = GPUDevice.createSoftware(); try {
		Console.print(f"on {dev.adapterInfo.name}");
		bool odd = dev.adapterInfo.kind != GPUBackendKind.Metal;
		for usage in [TEXTURE_USAGE_COPY_SRC | TEXTURE_USAGE_COPY_DST, TEXTURE_USAGE_COPY_SRC | TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_RENDER_TARGET] {
			if ((dev.formatSupport(GPUFormat.RGBA8Unorm).usages & usage) != usage) {
				continue;
			}
			for format in [GPUFormat.RGBA8Unorm, GPUFormat.RGBA8UnormSRGB, GPUFormat.R8Unorm, GPUFormat.RGBA16Float] {
				compare(dev, software, "even", GPUTextureDesc(64, 16, format, usage, mipLevels = 7));
				compare(dev, software, "odd", odd ? GPUTextureDesc(45, 23, format, usage, mipLevels = 6) : GPUTextureDesc(64, 32, format, usage, mipLevels = 7));
			}
			compare(dev, software, "array", GPUTextureDesc(32, 16, GPUFormat.RGBA8Unorm, usage, GPUTextureDimension.D2Array, 6, 5));
			compare(dev, software, "cube", GPUTextureDesc(16, 16, GPUFormat.RGBA8Unorm, usage, GPUTextureDimension.Cube, 5, 6));
			compare(dev, software, "volume", GPUTextureDesc(16, 8, GPUFormat.RGBA8Unorm, usage, GPUTextureDimension.D3, 5, 8));
			// The smaller one goes where the larger one was drawn, and only a part of the levels is there.
			compare(dev, software, "part", GPUTextureDesc(12, 12, GPUFormat.RGBA8Unorm, usage, mipLevels = 2));
		}
		again(dev);
	} finally { software.close(); } } finally { dev.close(); }
}

/// Two textures in the same commands, the larger one last, and a texture whose levels are read by the commands that made them.
void again(GPUDevice dev) {
	u32 usage = TEXTURE_USAGE_COPY_SRC | TEXTURE_USAGE_COPY_DST;
	GPUFormat format = dev.formatSupport(GPUFormat.BGRA8Unorm).canFilter ? GPUFormat.BGRA8Unorm : GPUFormat.RGBA8Unorm;
	GPUTexture small = dev.createTexture(8, 8, format, usage, 4); try {
	GPUTexture large = dev.createTexture(128, 128, format, usage, 8); try {
	GPUBuffer ones = dev.createBuffer(128 * 512, BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST); try {
	GPUBuffer seen = dev.createBuffer(512, BUFFER_USAGE_COPY_DST); try {
		MemoryRange<u8> bytes = MemoryRange.allocate<u8>(ones.byteLength);
		bytes.fill(200);
		ones.writeBytes(0, bytes);
		GPUCommandEncoder encoder = dev.createCommandEncoder();
		encoder.copyBufferToTexture(BufferRows(ones.id, 0, 512), TextureRegion(small.id, 0, 0, 8, 8));
		encoder.copyBufferToTexture(BufferRows(ones.id, 0, 512), TextureRegion(large.id, 0, 0, 128, 128));
		encoder.generateMipmaps(small.id);
		encoder.generateMipmaps(large.id);
		encoder.copyTextureToBuffer(TextureRegion(small.id, 0, 0, 1, 1, 3), BufferRows(seen.id, 0, 256));
		encoder.copyTextureToBuffer(TextureRegion(large.id, 0, 0, 1, 1, 7), BufferRows(seen.id, 256, 256));
		dev.queue.submit(encoder.finish());
		MemoryRange<u8> read = seen.readBytes(0, 512);
		Console.print(f"two at once: {read[0]} {read[3]} {read[256]} {read[259]}");
	} finally { seen.close(); } } finally { ones.close(); } } finally { large.close(); } } finally { small.close(); }
}
"""


def values(width: int, height: int, mips: int, channels: int, layers: int = 1, is_volume: bool = False) -> int:
    """How many numbers the levels after the first have."""
    return sum(max(1, width >> m) * max(1, height >> m) * channels * (max(1, layers >> m) if is_volume else layers) for m in range(1, mips))


def expected(odd: tuple[int, int, int] = (45, 23, 6), kinds: tuple[str, ...] = ("", ", which can be drawn to")) -> list[str]:
    lines = []
    for drawn in kinds:
        for name, channels in (("rgba8unorm", 4), ("rgba8unorm-srgb", 4), ("r8unorm", 1), ("rgba16float", 4)):
            lines.append(f"{name} even{drawn}: {values(64, 16, 7, channels)} values")
            lines.append(f"{name} odd{drawn}: {values(*odd, channels)} values")
        lines += [f"rgba8unorm array{drawn}: {values(32, 16, 6, 4, 5)} values", f"rgba8unorm cube{drawn}: {values(16, 16, 5, 4, 6)} values",
                  f"rgba8unorm volume{drawn}: {values(16, 8, 5, 4, 8, True)} values", f"rgba8unorm part{drawn}: {values(12, 12, 2, 4)} values"]
    return [*lines, "two at once: 200 200 200 200"]


class Mipmaps(GpuCase):
    maxDiff = None

    def built_here(self, tmp: Path, kind: str) -> str:
        source = PROGRAM.replace("OPENED", f"createForBackend(GPUBackendKind.{kind})")
        if kind == "CUDA":  # no system's own kind of device
            source = "import Library.GPU.CUDABackend;\n" + PROGRAM.replace("OPENED", "GPUDevice.create(CUDABackend.open())")
        app = make_gpu_app(tmp, "Mipmaps", source)
        made = program_builder.build(app, Path(self.store), jobs=4, language=LANGUAGE)
        self.assertEqual(made.diagnostics, [])
        return str(made.executable)

    def check(self, ran: subprocess.CompletedProcess, lines: list[str]) -> str:
        if "found no GPU" in ran.stderr:
            self.skipTest(ran.stderr.strip())
        self.assertEqual((ran.returncode, ran.stderr), (0, ""), ran.stdout)
        device, *found = ran.stdout.splitlines()
        print(device, file=sys.stderr)
        self.assertEqual(found, lines, device)
        return device

    def run_here(self, executable: str, **more: str) -> subprocess.CompletedProcess:
        return subprocess.run([executable], capture_output=True, text=True, timeout=300, env={**os.environ, "BTRC_GUI_BACKGROUND": "1", **more})

    @unittest.skipUnless(sys.platform == "darwin", "needs macOS")
    def test_metal(self):
        with tempfile.TemporaryDirectory() as folder:
            self.check(self.run_here(self.built_here(Path(folder), "Metal")), expected((64, 32, 7)))

    @unittest.skipUnless(sys.platform.startswith("linux"), "needs Linux with a Vulkan driver")
    def test_vulkan(self):
        loader = find_vulkan_loader()
        if loader is None:
            self.skipTest("found no Vulkan loader")
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            with cross_target_sdkroot("linux", tmp):
                executable = self.built_here(tmp, "Vulkan")
            for driver in (None, *filter(None, [find_lavapipe()])):
                with self.subTest(driver=driver or "this computer's"):
                    device = self.check(self.run_here(executable, LD_LIBRARY_PATH=str(loader), **({"VK_DRIVER_FILES": driver} if driver else {})), expected())
                    self.assertEqual("llvmpipe" in device, driver is not None, "another driver ran than the one asked for")

    @unittest.skipUnless(sys.platform.startswith("linux"), "needs Linux with an NVIDIA GPU")
    def test_cuda(self):
        """No kernel or pass draws to its textures, so there is one kind."""
        driver = find_cuda_driver()
        if driver is None:
            self.skipTest("found no NVIDIA driver with CUDA")
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            with cross_target_sdkroot("linux", tmp):
                executable = self.built_here(tmp, "CUDA")
            self.check(self.run_here(executable, LD_LIBRARY_PATH=str(driver)), expected(kinds=("",)))

    @unittest.skipUnless(sys.platform == "win32" or sys.platform.startswith("linux"), "needs Windows, or Linux with Wine")
    def test_direct3d_12(self):
        if find_zig_bin() is None or (find_wine() is None and sys.platform != "win32"):
            self.skipTest("found no zig to link a Windows program with, or no Wine to run it")
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            self.check(run_windows_program(build_d3d12_program(tmp, "Mipmaps", PROGRAM.replace("OPENED", "createForBackend(GPUBackendKind.D3D12)")), tmp), expected())


if __name__ == "__main__":
    unittest.main()
