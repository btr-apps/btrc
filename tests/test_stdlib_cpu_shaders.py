"""Compute functions on the software device: the CPU runs the body that a GPU runs.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_stdlib_cpu_shaders.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_stdlib_gpu_xplat import LANGUAGE, build, make_gpu_app

KERNELS = """
public struct Look {
	public f32 gain;
	public f32x2 lift;
}

@gpu(compute) public void brighten(ReadBuffer<f32x4> input, WriteBuffer<f32x4> output, u32 count, Look look) {
	u32 i = Gpu.globalId().x;
	if (i < count) {
		output[i] = input[i] * look.gain + f32x4(look.lift.x, look.lift.y, 0.0, 0.0);
	}
}

u32 place(u32 width) {
	return Gpu.globalId().y * width + Gpu.globalId().x;
}

const u32 TILE = 8;

/// Where each place is, in a grid of `width` by `height`.
@gpu(compute, workgroup = [TILE * 2, TILE, 1]) public void grid(ReadWriteBuffer<u32x4> output, u32 width, u32 height) {
	u32x3 at = Gpu.globalId();
	if (at.x >= width || at.y >= height) {
		return;
	}
	output[place(width)] = u32x4(at.x, at.y, Gpu.localId().x, Gpu.workgroupId().x);
	output[place(width)].x = at.x + 1;
}

@gpu(compute) public void past(ReadBuffer<f32> input, ReadWriteBuffer<f32> output) {
	output[Gpu.globalId().x] = input[Gpu.globalId().x + 1];
}

@gpu(compute) public void waits(ReadWriteBuffer<f32> output) {
	output[Gpu.globalId().x] = 1.0;
	workgroupBarrier();
}

/// Four numbers of a picture: a texel, a filtered place between two, the size of level 1, and a texel of a layer.
@gpu(compute) public void looks(Texture2D<f32> picture, Sampler smooth, Texture2DArray<u32> numbers,
	WriteBuffer<f32x4> output) {
	if (Gpu.globalId().x > 0) {
		return;
	}
	output[0] = load(picture, u32x2(1, 0), 0);
	output[1] = sampleLevel(picture, smooth, f32x2(0.5, 0.25), 0.0);
	u32x2 half = size(picture, 1);
	output[2] = f32x4(f32(half.x), f32(half.y), f32(layers(numbers)), 0.0);
	u32x4 whole = load(numbers, u32x2(0, 1), 1, 0);
	output[3] = f32x4(f32(whole.x), f32(whole.y), f32(whole.z), f32(whole.w));
}
"""

MAIN = """
import Library.GPU.ComputeKernels;
@NATIVE@import Library.GPU.{CommandEncoder, Device, Queue, ShaderCalls, SoftwareBackend};
import Library.GPU.{Formats, PipelineState, Resources};
import Library.Core.Bytes.Bytes;
import Library.Core.MemoryRange;
import Cpu.Kernels;

const u32 USAGE = BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST;

void run(GpuDevice device, ShaderCalls shaders, GpuCall call, i32 width, i32 height = 1) {
	GpuCommandEncoder encoder = device.createCommandEncoder();
	encoder.beginComputePass();
	shaders.dispatch(encoder, call, width, height);
	encoder.endComputePass();
	device.queue.submit(encoder.finish());
	device.queue.waitIdle();
}

bool brightens(GpuDevice device, ShaderCalls shaders) {
	GpuBuffer input = device.createBuffer(1024, USAGE);
	try {
		GpuBuffer output = device.createBuffer(1024, USAGE);
		try {
			MemoryRange<u8> given = MemoryRange.allocate<u8>(1024);
			for (i64 n = 0; n < 256; n += 1) {
				Bytes.writeF32LE(given, n * 4, f32(n));
			}
			input.writeBytes(0, given);
			run(device, shaders, Gpu.call(brighten, input.argument(), output.argument(), 64, Look(2.0, f32x2(1.0, 0.5))), 64);
			MemoryRange<u8> made = output.readBytes(0, 1024);
			bool right = true;
			for (i64 n = 0; n < 256; n += 1) {
				f32 wanted = f32(n) * 2.0 + (n % 4 == 0 ? f32(1.0) : (n % 4 == 1 ? f32(0.5) : f32(0.0)));
				right = right && Bytes.readF32LE(made, n * 4) == wanted;
			}
			return right;
		} finally {
			output.close();
		}
	} finally {
		input.close();
	}
}

bool grids(GpuDevice device, ShaderCalls shaders, i64 width, i64 height) {
	GpuBuffer output = device.createBuffer(width * height * 16 + 256, USAGE);
	try {
		run(device, shaders, Gpu.call(grid, output.argument(256), u32(width), u32(height)), i32(width), i32(height));
		MemoryRange<u8> made = output.readBytes(256, width * height * 16);
		bool right = true;
		for (i64 n = 0; n < width * height; n += 1) {
			i64 x = n % width;
			right = right && Bytes.readU32LE(made, n * 16) == u32(x + 1) && Bytes.readU32LE(made, n * 16 + 4) == u32(n / width);
			right = right && Bytes.readU32LE(made, n * 16 + 8) == u32(x % 16);
			right = right && Bytes.readU32LE(made, n * 16 + 12) == u32(x / 16);
		}
		return right;
	} finally {
		output.close();
	}
}

/// What `looks` sees in a picture of 2 by 2 texels, whose first row is black and white, and in two layers of numbers.
void look(GpuDevice device, ShaderCalls shaders, GpuTexture picture, GpuTexture numbers, GpuSampler smooth,
	GpuBuffer output) {
	MemoryRange<u8> rows = MemoryRange.allocate<u8>(1024);
	for (i64 n = 4; n < 8; n += 1) {
		rows[n] = 255;
	}
	for (i64 n = 0; n < 8; n += 1) {
		Bytes.writeU32LE(rows, 512 + n * 4, u32(n));
		Bytes.writeU32LE(rows, 768 + n * 4, u32(n + 8));
	}
	output.writeBytes(0, rows);
	GpuCommandEncoder encoder = device.createCommandEncoder();
	encoder.copyBufferToTexture(output.id, 0, 256, picture.id, 0, 0, 0, 2, 2);
	encoder.copyBufferToTextureLayer(output.id, 512, 256, numbers.id, 0, 1, 0, 0, 2, 2);
	device.queue.submit(encoder.finish());
	run(device, shaders, Gpu.call(looks, picture.argument(), smooth.argument(), numbers.argument(), output.argument()), 1);
	MemoryRange<u8> made = output.readBytes(0, 64);
	for (i64 n = 0; n < 4; n += 1) {
		f32x2 left = f32x2(Bytes.readF32LE(made, n * 16), Bytes.readF32LE(made, n * 16 + 4));
		f32x2 right = f32x2(Bytes.readF32LE(made, n * 16 + 8), Bytes.readF32LE(made, n * 16 + 12));
		Console.print(f"{left.x} {left.y} {right.x} {right.y}");
	}
}

/// Makes what `look` needs, and runs it. A picture of floats in place of the numbers is a fault.
void see(GpuDevice device, ShaderCalls shaders, GpuFormat numberFormat) {
	u32 usage = TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_COPY_DST;
	GpuTexture picture = device.createTexture(2, 2, GpuFormat.RGBA8Unorm, usage, 2);
	try {
		GpuTexture numbers = device.createTexture(2, 2, numberFormat, usage, 1, 2);
		try {
			GpuSampler smooth = device.createSampler();
			try {
				GpuBuffer output = device.createBuffer(1024, USAGE);
				try {
					look(device, shaders, picture, numbers, smooth, output);
				} catch (IError e) {
					Console.print(e.message());
				} finally {
					output.close();
				}
			} finally {
				smooth.close();
			}
		} finally {
			numbers.close();
		}
	} finally {
		picture.close();
	}
}

string fault(GpuDevice device, ShaderCalls shaders, GpuCall call) {
	try {
		run(device, shaders, call, 64);
	} catch (IError e) {
		return e.message();
	}
	return "none";
}

/// The bits that tone mapping gives for 4096 colors.
MemoryRange<u8> tones(GpuDevice device, ShaderCalls shaders) {
	GpuBuffer input = device.createBuffer(65536, USAGE);
	try {
		GpuBuffer output = device.createBuffer(65536, USAGE);
		try {
			MemoryRange<u8> given = MemoryRange.allocate<u8>(65536);
			for (i64 n = 0; n < 16384; n += 1) {
				Bytes.writeF32LE(given, n * 4, f32(n) * 0.0013);
			}
			input.writeBytes(0, given);
			run(device, shaders, Gpu.call(acesToneMapCompute, input.argument(), output.argument(), 4096, 1.25), 4096);
			return output.readBytes(0, 65536);
		} finally {
			output.close();
		}
	} finally {
		input.close();
	}
}

void all(GpuDevice device) {
	ShaderCalls shaders = ShaderCalls(device);
	Console.print(brightens(device, shaders));
	Console.print(f"{grids(device, shaders, 100, 7)} {grids(device, shaders, 1920, 1080)}");
	GpuBuffer small = device.createBuffer(256, USAGE);
	try {
		GpuBuffer other = device.createBuffer(256, USAGE);
		try {
			Console.print(fault(device, shaders, Gpu.call(past, small.argument(), other.argument())));
			Console.print(fault(device, shaders, Gpu.call(waits, small.argument())));
		} finally {
			other.close();
		}
	} finally {
		small.close();
	}
	see(device, shaders, GpuFormat.RGBA32Uint);
	see(device, shaders, GpuFormat.RGBA32Float);
	shaders.clear();
}

void main() {
	GpuDevice cpu = GpuDevice.createSoftware();
	try {
		all(cpu);
@GPU@	} finally { cpu.close(); }
}
"""

GPU = """		GpuDevice gpu = openNativeDevice();
		try {
			ShaderCalls onCpu = ShaderCalls(cpu);
			ShaderCalls onGpu = ShaderCalls(gpu);
			Console.print(f"{tones(cpu, onCpu) == tones(gpu, onGpu)} {brightens(gpu, onGpu)} {grids(gpu, onGpu, 100, 7)}");
			see(gpu, onGpu, GpuFormat.RGBA32Uint);
			onCpu.clear();
			onGpu.clear();
		} finally { gpu.close(); }
"""

PICTURE = ["1 1 1 1", "0.5 0.5 0.5 0.5", "1 1 2 0", "8 9 10 11"]


class CpuShaders(unittest.TestCase):

    def lines(self, native: bool) -> list[str]:
        with tempfile.TemporaryDirectory() as folder:
            main = MAIN.replace("@GPU@", GPU if native else "").replace(
                "@NATIVE@", "import Library.GPU.NativeDevice;\n" if native else "")
            package = make_gpu_app(Path(folder), "Cpu", main)
            (package / "Kernels.btrc").write_text(KERNELS)
            made = build.build(package, Path(folder) / "store", jobs=4, language=LANGUAGE)
            self.assertEqual(made.diagnostics, [])
            ran = subprocess.run([str(made.executable)], capture_output=True, text=True, timeout=60,
                                 env={**os.environ, "BTRC_GUI_BACKGROUND": "1"})
            self.assertEqual((ran.returncode, ran.stderr), (0, ""))
            return ran.stdout.splitlines()

    def test_a_whole_function_runs_on_every_core(self):
        """Buffers from an offset on, a structure as a value, places of a group in a helper, textures, and faults."""
        self.assertEqual(self.lines(False), [
            "true", "true true", "index 256 out of range for length 256",
            "a function that waits for its group with workgroupBarrier() can't run on the CPU", *PICTURE,
            "the texture at software shader slot 2 has other numbers than the function reads"])

    @unittest.skipUnless(sys.platform == "darwin", "needs macOS")
    def test_metal_gives_the_same_bits(self):
        self.assertEqual(self.lines(True)[-5:], ["true true true", *PICTURE])


if __name__ == "__main__":
    unittest.main()
