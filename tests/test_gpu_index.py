"""An index past the end of a buffer, a negative one, and a buffer without room for an element: no shader reads or changes
memory that isn't the buffer's.

`Outside` gives a kernel buffers with more bytes behind them than it is told of, on the GPUs that check no index: Metal and
CUDA. The other test makes the calls that the device refuses, on the software device and on this machine's GPU.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_gpu_index
"""

import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import gpu_devices
from gpu_devices import Longer
from test_gpu_math import GpuCase
from test_stdlib_gpu_xplat import LANGUAGE, build, cross_target_sdkroot, find_vulkan_loader, make_gpu_app

KERNELS = """
/// Every thread is outside of the first four buffers, on both sides and by up to 4 billion elements.
@gpu(compute)
public void outside(ReadBuffer<u32> from, WriteBuffer<u32> to, ReadWriteBuffer<f32x4> both, ReadWriteBuffer<GPUAtomic<u32>> counts, WriteBuffer<u32> seen) {
	u32 me = GPU.globalId().x;
	u32 after = 4 + me;
	i32 before = -1 - i32(me);
	i64 longBefore = -1 - i64(me);
	seen[me * 4] = from[after];
	seen[me * 4 + 1] = from[before];
	seen[me * 4 + 2] = from[longBefore];
	seen[me * 4 + 3] = counts[after].get();
	to[after] = 7;
	to[before] = 7;
	both[after] = f32x4(7.0, 7.0, 7.0, 7.0);
	both[after].y = 7.0;
	both[before] += f32x4(7.0, 7.0, 7.0, 7.0);
	counts[after].add(7);
	counts[before].max(700);
	counts[after].set(7);
	u32 old = counts[after].get();
	while (!counts[after].trySet(old, old + 1)) {
		old = counts[after].get();
	}
}
"""
THREADS = 64
INSIDE = [struct.pack("<4I", 1, 2, 3, 4), struct.pack("<4I", 5, 6, 7, 8), struct.pack("<16f", *range(16)), struct.pack("<4I", 9, 10, 11, 12)]
AROUND = b"\xEE" * 2048

REFUSED_SRC = """import Library.Core.GPU.GPUArguments;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.NativeDevice;
import Library.GPU.Settings;
import Library.GPU.ShaderCalls;

@gpu(compute)
public void twice(ReadBuffer<f32x4> from, WriteBuffer<f32x4> to) {
	u32 me = GPU.globalId().x;
	to[me & 1] = from[me & 1] * 2.0;
}

void told(string what, Function<void()> run) {
	try {
		run();
		Console.print(f"{what}: no error");
	} catch (InvalidArgumentError e) {
		Console.print(f"{what}: {e.message()}");
	} catch (IndexError e) {
		Console.print(f"{what}: {e.message()}");
	}
}

void call(GPUDevice dev, ShaderCalls shaders, GPUBuffer from, i64 offset, GPUBuffer to) {
	GPUCommandEncoder enc = dev.createCommandEncoder();
	enc.beginComputePass();
	shaders.dispatch(enc, GPU.call(twice, from.argument(offset), to.argument()), 64);
	enc.endComputePass();
	dev.queue.submit(enc.finish());
}

void refuse(GPUDevice dev) {
	ShaderCalls shaders = ShaderCalls(dev);
	GPUBuffer from = dev.createBuffer(256 + 8, BUFFER_USAGE_STORAGE); try {
	GPUBuffer to = dev.createBuffer(32, BUFFER_USAGE_STORAGE); try {
		told("a buffer of no bytes", () => dev.createBuffer(0, BUFFER_USAGE_STORAGE).close());
		told("both elements", () => call(dev, shaders, from, 0, to));
		told("half an element", () => call(dev, shaders, from, 256, to));
	} finally { to.close(); } } finally { from.close(); }
}

void main() {
	GPUDevice software = GPUDevice.createSoftware(); try {
		refuse(software);
	} finally { software.close(); }
	GPUDevice? own = null;
	try {
		own = openNativeDevice();
	} catch (StateError e) {}
	if (own != null) {
		try {
			refuse(own);
		} finally { own.close(); }
	}
}
"""
REFUSED = ["a buffer of no bytes: ", "both elements: no error", "half an element: the shader declares 16 bytes for buffer 0, and it has 8"]


class Outside(GpuCase):
    def outside(self, target: str, inside: list[bytes]) -> list[bytes]:
        """What the kernel leaves in its buffers, after it was checked that nothing around them changed."""
        path = self.built(self.package("Shaders", {"Kernels.btrc": KERNELS}), target).outputs[0]
        given = [Longer.by(each, AROUND) for each in inside]
        made = gpu_devices.run(target, path, "Shaders_qKernels_qoutside", [*given, bytes(16 * THREADS)], THREADS)
        if made is None:
            self.skipTest("this machine has no such GPU")
        for name, before, after in zip(("from", "to", "both", "counts"), inside, made):
            self.assertEqual(after[len(before):], AROUND, f"memory after `{name}`")
        return [*(after[:len(before)] for before, after in zip(inside, made)), made[-1]]

    def test_cuda_gives_zero_and_changes_nothing(self) -> None:
        for inside in (INSIDE, [b""] * 4):  # and without a check of the device, buffers of no bytes
            made = self.outside("ptx", inside)
            self.assertEqual(made, [*inside, bytes(16 * THREADS)])

    def test_metal_stays_inside(self) -> None:
        made = self.outside("metal", INSIDE)
        seen = struct.unpack(f"<{4 * THREADS}I", made[-1])
        self.assertLessEqual(set(seen[0::4]) | set(seen[1::4]) | set(seen[2::4]), {0, 1, 2, 3, 4})
        self.assertNotIn(0xEEEEEEEE, seen)
        self.assertEqual(made[0], INSIDE[0])


class Refused(unittest.TestCase):
    def test_a_buffer_without_room_for_an_element(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            with cross_target_sdkroot("macos" if sys.platform == "darwin" else "linux", tmp):
                made = build.build(make_gpu_app(tmp, "Refused", REFUSED_SRC), tmp / "store", jobs=4, language=LANGUAGE)
            self.assertEqual(made.diagnostics, [])
            env = {**os.environ, "BTRC_GUI_BACKGROUND": "1"}
            if (loader := find_vulkan_loader()) is not None:
                env["LD_LIBRARY_PATH"] = str(loader)
            ran = subprocess.run([str(made.executable)], capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual((ran.returncode, ran.stderr), (0, ""), ran.stdout)
        lines = ran.stdout.splitlines()
        self.assertIn(len(lines), (len(REFUSED), 2 * len(REFUSED)))
        for line, start in zip(lines, REFUSED * 2):
            self.assertTrue(line.startswith(start) and not (line.endswith("no error") and line != start), line)


if __name__ == "__main__":
    unittest.main()
