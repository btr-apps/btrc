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
from gpu_expected import no_gpu
from test_gpu_math import GpuCase
from test_stdlib_gpu_xplat import LANGUAGE, build, cross_target_sdkroot, find_vulkan_loader, gpu_app_store, make_gpu_app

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

WAYS = """
public struct Pair { public f32x4 place; public u32 number; public f32x4 color; }

@gpu(compute)
public void ways(ReadWriteBuffer<Pair> pairs, WriteBuffer<f32x4x4> many, ReadWriteBuffer<u32> plain, ReadWriteBuffer<GPUAtomic<u32>> counts) {
	u32 at = GPU.globalId().x;
	if (at != 0) {
		return;
	}
	pairs[at].number += 1;
	pairs[at].place.x = 2.0;
	pairs[at].color += pairs[at + 1].place;
	Pair whole = pairs[at];
	whole.number = 3;
	pairs[at + 1] = whole;
	many[at + 1] = f32x4x4(f32x4(1.0, 0.0, 0.0, 0.0), f32x4(0.0, 1.0, 0.0, 0.0), f32x4(0.0, 0.0, 1.0, 0.0), f32x4(0.0, 0.0, 0.0, 1.0));
	plain[at] <<= 1;
	plain[counts[1].add(1)] += 2;
	plain[at + 5]++;
	plain[at + 1] = 4;
	plain[at] += 1;
}
"""

EXCHANGED = """
struct Two { ReadBuffer<u32> one; ReadBuffer<u32> two; }

u32 through(ReadBuffer<u32> from, ReadBuffer<u32> other, bool isOther, u32 at) {
	if (isOther) {
		from = other;
	}
	return from[at];
}

/// The odd threads exchange the buffers of 4 elements and those of 64. Each thread reads and writes the element of its number.
@gpu(compute)
public void exchanged(ReadBuffer<u32> few, ReadBuffer<u32> many, ReadWriteBuffer<u32> toFew, ReadWriteBuffer<u32> toMany, WriteBuffer<u32> seen) {
	u32 me = GPU.globalId().x;
	bool isOdd = (me & 1) == 1;
	var chosen = isOdd ? many : few;
	seen[me * 8] = chosen[me];
	seen[me * 8 + 1] = through(many, few, isOdd, me);
	Two two = Two(few, many);
	ReadBuffer<u32>[2] both = [few, many];
	Two turned = isOdd ? Two(many, few) : Two(few, many);
	if (isOdd) {
		two.one = two.two;
	} else {
		both[0] = both[1];
	}
	seen[me * 8 + 4] = two.one[me];
	seen[me * 8 + 5] = turned.two[me];
	seen[me * 8 + 6] = isOdd ? both[me & 1][me] : few[me];
	seen[me * 8 + 7] = both[0][me];
	if (isOdd) {
		var before = few;
		few = many;
		many = before;
		toFew = toMany;
	}
	seen[me * 8 + 2] = few[me];
	seen[me * 8 + 3] = many[me];
	toFew[me] = 100 + me;
}
"""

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
		told("the end of a buffer", () => call(dev, shaders, to, 32, from));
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
REFUSED = ["a buffer of no bytes: ", "both elements: no error", "half an element: the shader declares 16 bytes for buffer 0, and it has 8", "the end of a buffer: "]


class Outside(GpuCase):
    def outside(self, target: str, inside: list[bytes]) -> list[bytes]:
        """What the kernel leaves in its buffers, after it was checked that nothing around them changed."""
        path = self.built(self.package("Shaders", {"Kernels.btrc": KERNELS}), target).outputs[0]
        given = [Longer.by(each, AROUND) for each in inside]
        made = gpu_devices.run(target, path, "Shaders_qKernels_qoutside", [*given, bytes(16 * THREADS)], THREADS)
        if made is None:
            no_gpu(gpu_devices.KINDS[target], "this machine has no such GPU")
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
        # A whole element isn't written. A part of one and an atomic one are those of the last element.
        self.assertEqual(made[:2], INSIDE[:2])
        self.assertEqual(struct.unpack("<16f", made[2]), (*range(13), 7, 14, 15))
        self.assertEqual(made[3][:12], INSIDE[3][:12])

    def test_a_buffer_brings_its_length_along(self) -> None:
        """A variable, a parameter, a field or an array's element that gets another buffer gets that one's length too. A read
        outside gives 0 on CUDA and the last element on Metal."""
        few, many = [1, 2, 3, 4], [*range(1001, 1065)]
        for target in ("ptx", "metal"):
            path = self.built(self.package("Shaders", {"Kernels.btrc": EXCHANGED}), target).outputs[0]
            given = [struct.pack(f"<{len(each)}I", *each) for each in (few, many, few, many)]
            made = gpu_devices.run(target, path, "Shaders_qKernels_qexchanged", [*(Longer.by(each, AROUND) for each in given), bytes(32 * THREADS)], THREADS)
            if made is None:
                continue
            with self.subTest(target=target):
                short = [*few, *[0 if target == "ptx" else few[-1]] * (THREADS - len(few))]
                read = [(many[n], short[n]) if n % 2 else (short[n], many[n]) for n in range(THREADS)]
                self.assertEqual([*struct.iter_unpack("<8I", made[4])], [two * 4 for two in read])
                self.assertEqual(made[:2], [each + AROUND for each in given[:2]])
                self.assertEqual(made[2], struct.pack("<4I", 100, 2, 102, 4) + AROUND)
                self.assertEqual(made[3], struct.pack("<64I", *(100 + n if n % 2 else many[n] for n in range(THREADS))) + AROUND)

    def test_ways_to_write_an_element(self) -> None:
        """Inside a buffer, an element, a part of one and a change of one, on both GPUs that btrc checks the index for."""
        for target in ("ptx", "metal"):
            path = self.built(self.package("Shaders", {"Kernels.btrc": WAYS}), target).outputs[0]
            pairs, plain = struct.pack("<4f4I4f", 1, 2, 3, 4, 5, 0, 0, 0, 6, 7, 8, 9), struct.pack("<6I", 1, 2, 3, 4, 5, 6)
            made = gpu_devices.run(target, path, "Shaders_qKernels_qways", [pairs * 2, bytes(128), plain, struct.pack("<2I", 0, 3)], 1)
            if made is None:
                continue
            with self.subTest(target=target):
                changed = (2, 2, 3, 4, 6, 0, 0, 0, 7, 9, 11, 13)
                self.assertEqual(struct.unpack("<4f4I4f", made[0][:48]), changed)
                last = struct.unpack("<4f4I4f", made[0][48:])
                self.assertEqual((last[:5], last[8:]), ((*changed[:4], 3), changed[8:]))
                self.assertEqual(struct.unpack("<32f", made[1]), (*[0] * 16, *(float(n % 5 == 0) for n in range(16))))
                self.assertEqual(struct.unpack("<6I", made[2]), (3, 4, 3, 6, 5, 7))
                self.assertEqual(struct.unpack("<2I", made[3]), (0, 4))


class Refused(unittest.TestCase):
    def test_a_buffer_without_room_for_an_element(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            with cross_target_sdkroot("macos" if sys.platform == "darwin" else "linux", tmp):
                made = build.build(make_gpu_app(tmp, "Refused", REFUSED_SRC), gpu_app_store(), jobs=4, language=LANGUAGE)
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
