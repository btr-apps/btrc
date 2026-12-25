"""Constants that a pipeline can set: `@specialize(0) const u32 TAPS = 9;`, on every target that has them.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_gpu_specialize.py
"""

import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

from test_gpu import build, verify_metal_live, verify_spirv
from test_gpu_math import GpuCase
from test_stdlib_gpu_xplat import make_gpu_app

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
"""

MAIN = """
@NATIVE@import Library.GPU.{CommandEncoder, Device, Queue, ShaderCalls, ShaderModule, SoftwareBackend};
import Library.Core.Bytes.Bytes;
import Special.Kernels;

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

void main() {
	Console.print(f"{TAPS}");
	GPUDevice device = @DEVICE@;
	try {
		show(device, []);
		show(device, [ShaderSpecConstant.fromU32(0, 5), ShaderSpecConstant.fromF32(1, 1.0), ShaderSpecConstant.fromI32(2, -50),
			ShaderSpecConstant.fromBool(3, true), ShaderSpecConstant.fromBool(200, false)]);
		show(device, [ShaderSpecConstant.fromU32(0, 0)]);
		show(device, []);
	} finally {
		device.close();
	}
}
"""

SEEN = ["3", "-1", "60", "-4", "-1"]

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
        package = self.package("Special", {"Kernels.btrc": KERNELS})
        metal, = self.built(package, "metal").outputs
        verify_metal_live(str(metal), ("Special_qKernels_qsums",))
        self.assertEqual(re.findall(r"function_constant\((\d+)\)", Path(metal).read_text()), ["0", "1", "2", "3", "200"])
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
        main = MAIN.replace("@DEVICE@", "openNativeDevice()" if native else "GPUDevice.createSoftware()").replace(
            "@NATIVE@", "import Library.GPU.NativeDevice;\n" if native else "")
        package = make_gpu_app(self.package("Folder", {}).parent, "Special", main)
        (package / "Kernels.btrc").write_text(KERNELS)
        ran = subprocess.run([str(self.built(package).executable)], capture_output=True, text=True, timeout=60,
                             env={**os.environ, "BTRC_GUI_BACKGROUND": "1"})
        self.assertEqual((ran.returncode, ran.stderr), (0, ""))
        return ran.stdout.splitlines()

    def test_the_cpu_uses_them(self):
        self.assertEqual(self.lines(False), SEEN)

    @unittest.skipUnless(sys.platform in ("darwin", "linux"), "needs a GPU of this system")
    def test_the_gpu_uses_them(self):
        self.assertEqual(self.lines(True), SEEN)


if __name__ == "__main__":
    unittest.main()
