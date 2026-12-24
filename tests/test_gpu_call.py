"""`Gpu.call(brighten, input, output, 1.5)`: a `@gpu` function and its arguments, checked when the program is built.

A program makes the call and prints what `GpuArguments` reads from it. The test then runs the kernel on this machine's
GPU with exactly those buffers and bytes, so the values are laid out as the shader reads them.
"""

import struct
import unittest
from pathlib import Path

import gpu_devices
from test_gpu import build
from test_gpu_math import GpuCase

KERNELS = """
public struct Look {
	public f32x3 tint;
	public f32 gain;
	public f32x2 at;
	public u32 mode;

	public Look(f32x3 tint, f32 gain, f32x2 at, u32 mode) {
		self.tint = tint;
		self.gain = gain;
		self.at = at;
		self.mode = mode;
	}
}

@gpu(compute)
public void brighten(ReadBuffer<f32x4> input, WriteBuffer<f32x4> output, f32 amount, Look look, f32x4x4 turn, f32x3 lift, u32x2 size) {
	u32 i = Gpu.globalId().x;
	f32x4 c = turn * input[i];
	f32x4 made = f32x4(c.x * look.tint.x + lift.x, c.y * look.tint.y + lift.y, c.z * look.tint.z + lift.z, f32(look.mode));
	if (i < size.x * size.y) {
		output[i] = made * (amount * look.gain) + f32x4(look.at.x, look.at.y, 0.0, 0.0);
	}
}

@gpu(pixel)
public f32x4 shade(Texture2D<f32> picture, Sampler smooth, f32 amount) {
	return sample(picture, smooth, f32x2(0.5, 0.5)) * amount;
}

@gpu(compute)
public void clear(ReadWriteBuffer<f32x4> output) { output[Gpu.globalId().x] = f32x4(0.0); }
"""

HOST = """
import Host.Kernels;
import Library.Core.Gpu.GpuArguments;
import Library.Core.MemoryRange;

i32 same(i32 x) { return x; }

void show(GpuCall call) {
	string name = GpuArguments.name(call);
	u32 count = GpuArguments.count(call);
	bool compute = GpuArguments.isCompute(call);
	Console.print(f"{name} {count} {compute}");
	MemoryRange<u8> bytes = MemoryRange.allocate<u8>(1024);
	for (u32 n = 0; n < count; n += 1) {
		switch (GpuArguments.at(call, n)) {
			case GpuArgument.Buffer(id, offset, read, written): Console.print(f"buffer {id} {offset} {read} {written}");
			case GpuArgument.Texture(id): Console.print(f"texture {id}");
			case GpuArgument.Sampler(id): Console.print(f"sampler {id}");
			case GpuArgument.Value(size): {
				bool copied = GpuArguments.copyValue(call, n, bytes) && !GpuArguments.copyValue(call, n, bytes, 1021)
					&& !GpuArguments.copyValue(call, n, bytes, -1) && !GpuArguments.copyValue(call, n, bytes, 9223372036854775807);
				Console.print(f"value {size} {copied}");
				for (i64 at = 0; at < i64(size); at += 1) { Console.print(bytes[at]); }
			}
			case GpuArgument.None: Console.print("none");
		}
	}
}

void main() {
	ReadWriteBuffer<f32x4> input = GpuArguments.buffer<f32x4>(0);
	ReadWriteBuffer<f32x4> output = GpuArguments.buffer<f32x4>(1, 256);
	Texture2D<f32> picture = GpuArguments.texture<Texture2D<f32>>(5);
	Sampler smooth = GpuArguments.texture<Sampler>(6);
	WHAT
}
"""

LOOK = "Look(f32x3(1.0, 2.0, 3.0), 2.0, f32x2(0.5, 0.25), 3)"
TURN = "f32x4x4(f32x4(0.0, 1.0, 0.0, 0.0), f32x4(1.0, 0.0, 0.0, 0.0), f32x4(0.0, 0.0, 2.0, 0.0), f32x4(0.0, 0.0, 0.0, 1.0))"
CALL = f"Gpu.call(brighten, input, output, 1.5, {LOOK}, {TURN}, f32x3(4.0, 5.0, 6.0), u32x2(8, 4))"


class GpuCalls(GpuCase):
    def host(self, what: str) -> Path:
        return self.package("Host", {"Kernels.btrc": KERNELS, "Main.btrc": HOST.replace("WHAT", what)})

    def test_a_call_carries_what_the_shader_reads(self):
        lines = iter(self.printed(self.host(f"show({CALL});")))
        self.assertEqual(next(lines), "Host_qKernels_qbrighten 7 true")
        self.assertEqual([next(lines), next(lines)], ["buffer 0 0 true false", "buffer 1 256 false true"])
        numbers = [float(n) for n in range(32 * 4)]
        given = [struct.pack("<128f", *numbers), bytes(32 * 16)]
        for each in (gpu_devices.Value, gpu_devices.StructValue, *[gpu_devices.Value] * 3):
            word, size, copied = next(lines).split()
            self.assertEqual((word, copied), ("value", "true"))
            given.append(each(int(next(lines)) for _ in range(int(size))))
        self.assertEqual(list(lines), [])
        self.assertEqual([len(each) for each in given[2:]], [4, 48, 64, 16, 8])
        wanted = [value for x, y, z, _ in zip(*[iter(numbers)] * 4)
                  for value in ((y + 4) * 3 + 0.5, (x * 2 + 5) * 3 + 0.25, (z * 6 + 6) * 3, 9.0)]
        for target in ("metal", "cuda", "spirv"):
            with self.subTest(target=target):
                text = KERNELS if target != "cuda" else KERNELS[:KERNELS.index("@gpu(pixel)")]
                path = self.built(self.package("Host", {"Kernels.btrc": text}), target).outputs[0]
                self.validate(target, path)
                made = gpu_devices.run(target, path, "Host_qKernels_qbrighten", given, 32)
                if made is None:
                    self.skipTest(f"no device for {target} here")
                self.assertEqual(list(struct.unpack("<128f", made[1])), wanted)

    def test_textures_and_samplers_are_named_too(self):
        lines = self.printed(self.host("show(Gpu.call(shade, picture, smooth, 1.0));\n\tshow(Gpu.call(clear, output));"))
        self.assertEqual(lines, ["Host_qKernels_qshade 3 false", "texture 5", "sampler 6", "value 4 true", "0", "0", "128",
                                 "63", "Host_qKernels_qclear 1 true", "buffer 1 256 true true"])

    def test_a_wrong_argument_is_an_error_of_the_build(self):
        wrong = {
            "Gpu.call(clear, picture)": "E0103: expected ReadWriteBuffer<f32x4>, found Texture2D<f32>",
            "Gpu.call(clear, GpuArguments.buffer<f32>(0))":
                "E0103: expected ReadWriteBuffer<f32x4>, found ReadWriteBuffer<f32>",
            "Gpu.call(clear)": "E0103: 'clear' takes 1 argument, not 0",
            "Gpu.call(shade, picture, smooth, true)": "E0103: expected f32, found bool",
            "Gpu.call(shade, picture, smooth, 1.0, 2.0)": "E0103: 'shade' takes 3 arguments, not 4",
            "Gpu.call(show, output)": "E0103: expected GpuCall, found ReadWriteBuffer<f32x4>",
            "Gpu.call(same, 1)": "E0136: 'Gpu.call' takes a function with effect 'gpuEntry', which 'same' doesn't have",
            "clear(output)": "E0103: expected GpuCall, found void",
        }
        package = self.host("")
        with (package / "Main.btrc").open("a") as file:
            for n, what in enumerate(wrong):
                file.write(f"\nvoid wrong{n}(ReadWriteBuffer<f32x4> output, Texture2D<f32> picture, Sampler smooth) {{ show({what}); }}\n")
        found = build(package, package.parent / "store").diagnostics
        self.assertEqual([each.partition(" error ")[2] for each in found], list(wrong.values()))

    def test_a_shader_makes_no_call(self):
        package = self.package("Host", {"Kernels.btrc": KERNELS + "\n@gpu(compute)\npublic void both(ReadWriteBuffer<f32x4> output) { "
                                        "GpuCall call = Gpu.call(clear, output); }\n"})
        self.assertEqual(build(package, package.parent / "store", target="metal").diagnostics,
                         ["Kernels.btrc:35:66: error E0136: 'Gpu.call' has effect 'gpuEntry', forbidden here (gpuEntry)"])


if __name__ == "__main__":
    unittest.main()
