"""Constants that a pipeline can set: `@specialize(0) const u32 TAPS = 9;`, on every target that has them.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_gpu_specialize.py
"""

import os
import re
import sys
import unittest
from pathlib import Path

from dxil_container import digest, wide, words
from gpu_expected import no_gpu
from test_gpu import build, verify_dxil_files, verify_metal_live, verify_spirv
from test_gpu_math import GpuCase
from test_stdlib_gpu_vk_d3d12 import build_d3d12_program, find_wine, run_windows_program
from test_stdlib_gpu_xplat import find_zig_bin, make_gpu_app, run_shader_app

KERNELS = """
@specialize(0) public const u32 TAPS = 3;
@specialize(1) const f32 GAIN = 0.5;
@specialize(2) const i32 SHIFT = -4;
@specialize(3) const bool DOUBLED = false;
@specialize(200) const bool SIGNED = true;

f32 weight(u32 tap) {
	return f32(tap) * (GAIN * 2.0);
}

@gpu(compute, workgroup = [4, 1, 1]) public void sums(WriteBuffer<f32> output) {
	f32 sum = f32(SHIFT);
	for (u32 tap = 0; tap < TAPS; tap += 1) {
		sum += weight(tap);
	}
	if (DOUBLED) {
		sum *= 2.0;
	}
	output[GPU.globalId().x] = SIGNED ? sum : abs(sum);
}

// All bits of each constant.
@gpu(compute, workgroup = [4, 1, 1]) public void kept(WriteBuffer<u32> whole, WriteBuffer<f32> fraction) {
	u32 i = GPU.globalId().x;
	whole[i] = i == 0 ? TAPS : (i == 1 ? u32(SHIFT) : (i == 2 ? u32(DOUBLED ? 1 : 0) : u32(SIGNED ? 1 : 0)));
	fraction[i] = GAIN;
}
"""

STAGES = """
// A triangle over everything, or over nothing without `SIGNED`.
@gpu(vertex) public f32x4 corner() {
	u32 i = GPU.vertexIndex();
	return SIGNED ? f32x4(i == 1 ? 3.0 : -1.0, i == 2 ? 3.0 : -1.0, 0.0, 1.0) : f32x4(-3.0, -3.0, 0.0, 1.0);
}

@gpu(pixel) public f32x4 shade() {
	return f32x4(GAIN * 0.4, f32(TAPS) * 0.2, DOUBLED ? 1.0 : 0.0, 1.0);
}
"""

MAIN = """
@NATIVE@import Library.GPU.{CommandEncoder, Device, Format, Queue, RenderPassDesc, Settings, ShaderCalls, ShaderModule, SoftwareBackend};
import Library.Core.Bytes.Bytes;
@KERNELS@

void show(GPUDevice device, Vector<ShaderSpecConstant> constants) {
	ShaderCalls shaders = ShaderCalls(device, constants);
	GPUBuffer output = device.createBuffer(16, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_SRC);
	try {
		GPUCommandEncoder encoder = device.createCommandEncoder();
		encoder.beginComputePass();
		shaders.dispatch(encoder, GPU.call(sums, output.argument()), 4);
		encoder.endComputePass();
		device.queue.submit(encoder.finish());
		device.queue.waitIdle();
		Console.print(f"{Bytes.readF32LE(output.readBytes(0, 16), 12)}");
	} finally {
		shaders.clear();
		output.close();
	}
}

/// Prints what the shaders have as the constants' bits, and the color that they draw.
void showAll(GPUDevice device, u32 taps, u32 gain, u32 shift, bool doubled, bool signed) {
	ShaderCalls shaders = ShaderCalls(device, [ShaderSpecConstant(0, ShaderSpecKind.Uint32, taps), ShaderSpecConstant(1, ShaderSpecKind.Float32, gain),
		ShaderSpecConstant(2, ShaderSpecKind.Int32, shift), ShaderSpecConstant.fromBool(3, doubled), ShaderSpecConstant.fromBool(200, signed)]);
	GPUBuffer whole = device.createBuffer(16, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_SRC); try {
	GPUBuffer fraction = device.createBuffer(16, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_SRC); try {
	GPUTexture color = device.createTexture(4, 4, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC); try {
		GPUCommandEncoder encoder = device.createCommandEncoder();
		encoder.beginComputePass();
		shaders.dispatch(encoder, GPU.call(kept, whole.argument(), fraction.argument()), 4);
		encoder.endComputePass();
		encoder.beginRenderPass(ColorAttachmentDesc(color.id));
		shaders.draw(encoder, GPU.call(corner), GPU.call(shade), 3);
		encoder.endRenderPass();
		device.queue.submit(encoder.finish());
		device.queue.waitIdle();
		const MemoryRange<u8> found = whole.readBytes(0, 16);
		const MemoryRange<u8> seen = color.readMipBytes(0, 0);
		Console.print(f"{Bytes.readU32LE(found, 0)} {Bytes.readU32LE(fraction.readBytes(0, 16), 0)} {Bytes.readU32LE(found, 4)} {Bytes.readU32LE(found, 8)} "
			+ f"{Bytes.readU32LE(found, 12)}: {seen[0]} {seen[1]} {seen[2]}");
	} finally { color.close(); } } finally { fraction.close(); } } finally { whole.close(); }
	shaders.clear();
}

@MORE@
void main() {
	Console.print(f"{TAPS}");
	GPUDevice device = @DEVICE@;
	try {
		show(device, []);
		show(device, [ShaderSpecConstant.fromU32(0, 5), ShaderSpecConstant.fromF32(1, 1.0), ShaderSpecConstant.fromI32(2, -50),
			ShaderSpecConstant.fromBool(3, true), ShaderSpecConstant.fromBool(200, false)]);
		show(device, [ShaderSpecConstant.fromU32(0, 0)]);
		show(device, []);
		showAll(device, 5, 0x3F800000, 0x80000000, true, true);
		showAll(device, 0x80000000, 0x80000000, 0x7FFFFFFF, false, false);
		showAll(device, 0xFFFFFFFF, 0x7F7FFFFF, 0xFFFF0000, true, false);
		showAll(device, 0, 0x7F800000, 0x0000FFFF, false, true);
@LAST@	} finally {
		device.close();
	}
}
"""

# A shader with another constant in it, first with the digest that then belongs to it and then with the one from before.
DIGESTS = """
const u32[@COUNT@] CHANGED = [@WORDS@];
const u32[4] OLD_DIGEST = [@OLD@];

void take(GPUDevice device, string what, bool old) {
	MemoryRange<u8> code = MemoryRange.allocate<u8>(CHANGED.length * 4);
	for (i64 i = 0; i < CHANGED.length; i += 1) {
		Bytes.writeU32LE(code, i * 4, old && i >= 1 && i < 5 ? OLD_DIGEST[i - 1] : CHANGED[i]);
	}
	try {
		device.createComputePipeline(ShaderModule.fromDXIL("sums", GPUShaderStage.Compute, code, 4, 1, 1)).close();
		Console.print(f"{what}: taken");
	} catch (Error e) {
		Console.print(f"{what}: refused");
	}
}
"""

SEEN = ["3", "-1", "60", "-4", "-1", "5 1065353216 2147483648 1 1: 102 255 255", "2147483648 2147483648 2147483647 0 0: 0 0 0",
        "4294967295 2139095039 4294901760 1 0: 0 0 0", "0 2139095040 65535 0 1: 255 0 0"]

# The constants in a file of Direct3D: the number of each, what it is (0 a float, 1 an integer, 2 a truth value), and its value there.
FIELDS = [(0, 1, 3), (1, 0, 0x3F000000), (2, 1, -4), (3, 2, 0), (200, 2, 1)]

WRONG = {
    "@specialize(300) const f32 GAIN = 0.5;": "E0105",
    "@specialize(0) const f64 GAIN = 0.5;": "E0103",
    "@specialize(0) const u32 TAPS = 3 + 4;": "E0001",
    "@specialize(0) const u32 TAPS = 3;\n@gpu(compute, workgroup = [TAPS, 1, 1]) public void sums(WriteBuffer<f32> output) {}": "E0102",
    "@specialize(0) const u32 TAPS = 3;\n@gpu(compute) public void sums(WriteBuffer<f32> output) { f32[4] all = [1.0, 2.0, 3.0, 4.0]; "
    "output[0] = all[TAPS]; }": "E0136",
}


class Specialized(GpuCase):

    def test_the_shaders_have_the_constants(self):
        package = self.package("Special", {"Kernels.btrc": KERNELS + STAGES})
        metal, = self.built(package, "metal").outputs
        verify_metal_live(str(metal), ("Special_qKernels_qsums",))
        self.assertEqual(re.findall(r"function_constant\((\d+)\)", Path(metal).read_text()), ["0", "1", "2", "3", "200"])
        # DXIL has only numbers there, so each has a place where a pipeline writes another one.
        found = verify_dxil_files(self.built(package, "dxil").outputs, (4, 1, 1))
        self.assertEqual({name: sorted(each["constants"]) for name, each in found.items()}, {
            "sums": FIELDS, "kept": FIELDS, "corner": FIELDS[-1:], "shade": [each for each in FIELDS if each[0] in (0, 1, 3)]})
        spirv, = self.built(package, "spirv").outputs
        verify_spirv(Path(spirv).read_bytes())
        self.validate("spirv", str(spirv))

    def test_web_constants_are_overrides(self):
        wgsl, = self.built(self.package("Special", {"Kernels.btrc": KERNELS}), "wgsl").outputs
        self.assertEqual(re.findall(r"@id\((\d+)\) override \w+: (\w+) = ([^;]*);", Path(wgsl).read_text()), [
            ("0", "u32", "3"), ("1", "f32", "0.5"), ("2", "i32", "-4"), ("3", "bool", "false"), ("200", "bool", "true")])
        self.validate("wgsl", str(wgsl))

    def test_a_constant_is_data_on_every_target(self):
        """No target can have a constant that is made of one that a pipeline sets."""
        source = "@specialize(1) const f32 GAIN = 0.5;\nconst f32 WEIGHT = GAIN * 2.0;\n"
        why = ("Kernels.btrc:2:20: error E0118: 'GAIN' can get its value from outside the program, so only code reads "
               "it, and no constant")
        for target in ("metal", "spirv", "wgsl", "c"):
            with self.subTest(target):
                found = build(self.package("Special", {"Kernels.btrc": source}), self.store, target=target, check_only=True)
                self.assertEqual(found.diagnostics, [why])

    def test_errors(self):
        for text, code in WRONG.items():
            with self.subTest(text[:40]):
                found = build(self.package("Special", {"Kernels.btrc": text}), self.store, target="metal", check_only=True).diagnostics
                self.assertEqual([each.partition(" error ")[2][:5] for each in found], [code], found)

    def test_a_target_without_them_says_so(self):
        found = build(self.package("Special", {"Kernels.btrc": KERNELS}), self.store, target="ptx").diagnostics
        self.assertEqual({each.partition(" error ")[2] for each in found}, {"E0143: target 'ptx' doesn't support '@specialize'"}, found)

    def lines(self, native: bool) -> list[str]:
        main = MAIN.replace("@MORE@", "").replace("@LAST@", "").replace("@DEVICE@", "openNativeDevice()" if native else "GPUDevice.createSoftware()").replace(
            "@NATIVE@", "import Library.GPU.NativeDevice;\n" if native else "").replace("@KERNELS@", "import Special.Kernels;")
        package = make_gpu_app(self.package("Folder", {}).parent, "Special", main)
        (package / "Kernels.btrc").write_text(KERNELS + STAGES)
        return run_shader_app(self.built(package).executable, native)

    def test_the_cpu_uses_them(self):
        self.assertEqual(self.lines(False), SEEN)

    @unittest.skipUnless(sys.platform in ("darwin", "linux"), "needs a GPU of this system")
    def test_the_gpu_uses_them(self):
        self.assertEqual(self.lines(True), SEEN)

    @unittest.skipUnless(sys.platform == "win32" or sys.platform.startswith("linux"), "needs Windows, or Linux with Wine")
    def test_direct3d_12_uses_them(self):
        if find_zig_bin() is None or (find_wine() is None and sys.platform != "win32"):
            no_gpu("d3d12", "found no zig to link a Windows program with, or no Wine to run it")
        sums = next(Path(each) for each in self.built(self.package("Special", {"Kernels.btrc": KERNELS}), "dxil").outputs if Path(each).stem.endswith("sums"))
        code = sums.read_bytes()
        at = next(at for number, _, at in verify_dxil_files([sums], (4, 1, 1))["sums"]["places"] if number == 1)
        value = int.from_bytes(code, "little") ^ (wide(0x3F000000) ^ wide(0x3F800000)) << at
        code, old = bytearray(value.to_bytes(len(code), "little")), code[4:20]
        code[4:20] = digest(bytes(code[20:]))
        more = DIGESTS.replace("@COUNT@", str(len(code) // 4)).replace("@WORDS@", ", ".join(map(str, words(bytes(code))))).replace(
            "@OLD@", ", ".join(map(str, words(old))))
        source = MAIN.replace("@DEVICE@", "createForBackend(GPUBackendKind.D3D12)").replace("@NATIVE@", "import Library.GPU.NativeDevice;\n").replace(
            "@MORE@", more).replace("@LAST@", '\t\ttake(device, "its own digest", false);\n\t\ttake(device, "the digest from before", true);\n')
        tmp = self.package("Folder", {}).parent
        ran = run_windows_program(build_d3d12_program(tmp, "Special", source.replace("@KERNELS@", KERNELS + STAGES)), tmp)
        self.assertEqual((ran.returncode, ran.stderr, ran.stdout.splitlines()[:-1]), (0, "", [*SEEN, "its own digest: taken"]))
        if sys.platform == "win32" or os.environ.get("BTRC_WINDOWS_LIVE"):  # vkd3d takes either
            self.assertEqual(ran.stdout.splitlines()[-1], "the digest from before: refused")


if __name__ == "__main__":
    unittest.main()
