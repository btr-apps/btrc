"""Textures that a compute function writes: `WriteTexture2D<rgba16float>` and `store`, on every target that has them.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_gpu_store
"""

import sys
import tempfile
import unittest
from pathlib import Path

from dxil_container import verify_dxil
from gpu_expected import needs_gpu, no_gpu
from test_gpu import build, verify_metal_live, verify_spirv
from test_gpu_math import GpuCase
from test_stdlib_gpu_vk_d3d12 import build_d3d12_program, find_wine, find_zig_bin, run_windows_program
from test_stdlib_gpu_xplat import make_gpu_app, run_shader_app

KERNELS = """
/// The place of each texel, scaled. The groups reach over the edges, and those places write nothing.
@gpu(compute, workgroup = [8, 8, 1]) public void places(WriteTexture2D<rgba16float> output, f32 scale) {
	u32x2 at = GPU.globalId().xy;
	u32x2 all = size(output);
	if (at.x < all.x && at.y < all.y) {
		store(output, at, f32x4(f32(at.x) * scale, f32(at.y), f32(all.x), -0.5));
	}
}

@gpu(compute, workgroup = [4, 4, 1]) public void copies(Texture2D<f32> input, WriteTexture2D<rgba8unorm> bytes, WriteTexture2D<rgba32float> floats) {
	u32x2 at = GPU.globalId().xy;
	if (at.x < size(bytes).x && at.y < size(bytes).y) {
		f32x4 color = load(input, at, 0);
		store(bytes, at, color * 0.25);
		store(floats, at, color);
	}
}
"""

MAIN = """
@NATIVE@import Library.GPU.{CommandEncoder, Device, Format, Queue, ShaderCalls, SoftwareBackend};
import Library.Core.Bytes.Bytes;
import Library.Core.MemoryRange;
import Stored.Kernels;

const i32 WIDE = 13;
const i32 HIGH = 5;

GPUTexture target(GPUDevice device, GPUFormat format) {
	return device.createTexture(WIDE, HIGH, format, TEXTURE_USAGE_STORAGE | TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_COPY_SRC);
}

void fill(GPUDevice device, GPUTexture first, GPUTexture bytes, GPUTexture floats) {
	ShaderCalls shaders = ShaderCalls(device);
	try {
		GPUCommandEncoder encoder = device.createCommandEncoder();
		encoder.beginComputePass();
		shaders.dispatch(encoder, GPU.call(places, first.argument(), 0.25), WIDE, HIGH);
		encoder.endComputePass();
		encoder.beginComputePass();
		shaders.dispatch(encoder, GPU.call(copies, first.argument(), bytes.argument(), floats.argument()), WIDE, HIGH);
		encoder.endComputePass();
		device.queue.submit(encoder.finish());
		device.queue.waitIdle();
		MemoryRange<u8> small = bytes.readMipBytes(0, 0);
		MemoryRange<u8> large = floats.readMipBytes(0, 0);
		i64 row = bytes.mipRowPitch(0);
		i64 wideRow = floats.mipRowPitch(0);
		i64[3] columns = [0, 2, 12];
		for at in columns {
			i64 b = row * 3 + at * 4;
			i64 f = wideRow * 3 + at * 16;
			Console.print(f"{small[b]} {small[b + 1]} {small[b + 2]} {small[b + 3]}, {Bytes.readF32LE(large, f)} {Bytes.readF32LE(large, f + 4)} {Bytes.readF32LE(large, f + 8)} {Bytes.readF32LE(large, f + 12)}");
		}
		try {
			GPUCommandEncoder wrong = device.createCommandEncoder();
			wrong.beginComputePass();
			shaders.dispatch(wrong, GPU.call(places, bytes.argument(), 0.25), WIDE, HIGH);
			wrong.endComputePass();
			device.queue.submit(wrong.finish());
			Console.print("nothing said");
		} catch (IError e) {
			Console.print("refused");
		}
	} finally {
		shaders.clear();
	}
}

void show(GPUDevice device) {
	GPUTexture first = target(device, GPUFormat.RGBA16Float);
	try {
		GPUTexture bytes = target(device, GPUFormat.RGBA8Unorm);
		try {
			GPUTexture floats = target(device, GPUFormat.RGBA32Float);
			try {
				fill(device, first, bytes, floats);
			} finally {
				floats.close();
			}
		} finally {
			bytes.close();
		}
	} finally {
		first.close();
	}
}

void main() {
	GPUDevice device = @DEVICE@;
	try {
		show(device);
	} finally {
		device.close();
	}
}
"""

SEEN = ["0 191 255 0, 0 3 13 -0.5", "32 191 255 0, 0.5 3 13 -0.5", "191 191 255 0, 3 3 13 -0.5", "refused"]

WRONG = {
    "@gpu(pixel) f32x4 paint(WriteTexture2D<rgba8unorm> output) { return f32x4(1.0); }": "E0136",
    "@gpu(compute) void half(WriteTexture2D<f32> output) {}": "E0102",
    "@gpu(compute) void read(WriteTexture2D<rgba8unorm> output, WriteBuffer<f32x4> to) { to[0] = load(output, u32x2(0), 0); }": "E0106",
}


class Stores(GpuCase):

    def test_the_shaders_are_right(self):
        package = self.package("Stored", {"Kernels.btrc": KERNELS})
        metal, = self.built(package, "metal").outputs
        verify_metal_live(str(metal), ("Stored_qKernels_qplaces", "Stored_qKernels_qcopies"))
        wgsl, = self.built(package, "wgsl").outputs
        self.assertEqual([each for each in ("rgba8unorm", "rgba16float", "rgba32float")
                          if f"texture_storage_2d<{each}, write>;" in Path(wgsl).read_text()], ["rgba8unorm", "rgba16float", "rgba32float"])
        self.validate("wgsl", str(wgsl))
        spirv, = self.built(package, "spirv").outputs
        verify_spirv(Path(spirv).read_bytes())
        self.validate("spirv", str(spirv))
        dxil = {Path(each).stem.rpartition(".")[2]: Path(each).read_bytes() for each in self.built(package, "dxil").outputs}
        self.assertEqual(verify_dxil(dxil["places"], (8, 8, 1))["resources"], [(2, 0, 1, 1), (6, 0, 0, 0)])
        self.assertEqual(verify_dxil(dxil["copies"], (4, 4, 1))["resources"], [(3, 0, 0, 0), (6, 0, 1, 1), (6, 0, 2, 2)])

    def test_errors(self):
        for text, code in WRONG.items():
            with self.subTest(text[:40]):
                found = build(self.package("Stored", {"Kernels.btrc": text}), self.store, target="metal", check_only=True).diagnostics
                self.assertEqual([each.partition(" error ")[2][:5] for each in found], [code], found)

    def lines(self, native: bool) -> list[str]:
        main = MAIN.replace("@DEVICE@", "openNativeDevice()" if native else "GPUDevice.createSoftware()").replace(
            "@NATIVE@", "import Library.GPU.NativeDevice;\n" if native else "")
        package = make_gpu_app(self.package("Folder", {}).parent, "Stored", main)
        (package / "Kernels.btrc").write_text(KERNELS)
        return run_shader_app(self.built(package).executable, native)

    def test_the_cpu_stores(self):
        self.assertEqual(self.lines(False), SEEN)

    @unittest.skipUnless(sys.platform in ("darwin", "linux"), "needs a GPU of this system")
    def test_the_gpu_stores_the_same(self):
        self.assertEqual(self.lines(True), SEEN)

    @unittest.skipUnless(sys.platform == "win32" or sys.platform.startswith("linux"), "needs Windows, or Linux with Wine")
    def test_direct3d_12_stores_the_same(self):
        if find_zig_bin() is None or (find_wine() is None and sys.platform != "win32"):
            no_gpu("d3d12", "found no zig to link a Windows program with, or no Wine to run it")
        main = MAIN.replace("@DEVICE@", "createForBackend(GPUBackendKind.D3D12)").replace(
            "@NATIVE@", "import Library.GPU.{Backend, NativeDevice, Settings};\n").replace("import Stored.Kernels;\n", KERNELS)
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            ran = run_windows_program(build_d3d12_program(tmp, "Stored", main), tmp)
            needs_gpu(ran)
            self.assertEqual((ran.returncode, ran.stdout.splitlines()), (0, SEEN), ran.stderr)


if __name__ == "__main__":
    unittest.main()
