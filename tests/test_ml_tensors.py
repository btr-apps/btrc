"""What `Library.ML.Tensor` and `Library.ML.Quantization` compute, against the rules of the formats and of numpy.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_ml_tensors
"""

from __future__ import annotations

import random
import struct
import unittest

from test_stdlib_scripting_structs import _SharedStoreTestCase

DEPS = ["Library.Core", "Library.ML"]

HEADER = """
import Library.ML.{Autograd, DTypeTables, Quantization, Tensor};
"""


def f32(value: float) -> float:
    """`value` as the nearest number of 32 bits, as C computes with `float`."""
    return struct.unpack("<f", struct.pack("<f", value))[0]


def q4_0(values: list[float]) -> bytes:
    """One block of 32 numbers by the formula of ggml's `quantize_row_q4_0_ref`: the number that is farthest from 0 becomes
    -8, whatever its sign, and the others are rounded by adding 8.5 and cutting off the fraction."""
    largest = 0.0
    for value in values:
        if abs(value) > abs(largest):
            largest = value
    scale = f32(largest / -8)
    inverse = f32(1 / scale) if scale else 0.0
    nibbles = [min(15, int(f32(f32(value * inverse) + 8.5))) for value in values]
    return struct.pack("<e", scale) + bytes(low | high << 4 for low, high in zip(nibbles[:16], nibbles[16:]))


def q8_0(values: list[float]) -> bytes:
    """One block of 32 numbers by the formula of ggml's `quantize_row_q8_0_ref`, which rounds halves away from 0."""
    scale = f32(max(map(abs, values)) / 127)
    inverse = f32(1 / scale) if scale else 0.0
    rounded = []
    for value in values:
        scaled = f32(value * inverse)
        whole = int(abs(scaled) + 0.5)
        rounded.append(whole if scaled >= 0 else -whole)
    return struct.pack("<e32b", scale, *rounded)


def blocks() -> list[list[float]]:
    """Blocks of 32 numbers that a mistake in a formula changes."""
    numbers = random.Random(4)
    found = [
        [float(i) for i in range(-16, 16)],
        [float(i) for i in range(-15, 17)],
        [0.0] * 32,
        [-1.0] * 32,
        [(-1.0) ** i for i in range(32)],
        [i / 2 - 8 for i in range(32)],
        [i / 2 - 7.5 for i in range(32)],
        # Halves of Q8_0's scale, which 64 bits round differently from 32.
        [f32(1.3), *(f32((i * 4 + 0.5) * f32(f32(1.3) / 127)) for i in range(31))],
    ]
    for size in (1.0, 1e-3, 300.0):
        found += [[f32(numbers.gauss(0, size)) for _ in range(32)] for _ in range(20)]
    return found


class Tensors(_SharedStoreTestCase):
    def program(self, body: str) -> list[str]:
        return self._run(DEPS, HEADER + body)

    def test_the_layout_of_the_largest_tensors_of_published_models(self):
        """The embedding of Gemma 3 27B has 262,208 rows of 5,376 numbers, more than 2^30."""
        lines = self.program("""
void main() {
	var (count, strides) = Tensor.checkedLayout([262208, 5376]);
	Console.print(f"{count} {strides[0]}");
	var (most, _) = Tensor.checkedLayout([TENSOR_MAX_ELEMENTS / 4096, 4096]);
	Console.print(most == TENSOR_MAX_ELEMENTS);
	try {
		Tensor.checkedLayout([TENSOR_MAX_ELEMENTS / 4096 + 1, 4096]);
	} catch (OutOfMemory e) {
		Console.print("too large");
	}
}
""")
        self.assertEqual(lines, ["1409630208 5376", "true", "too large"])

    def test_blocks_have_the_bytes_that_ggml_writes(self):
        found = blocks()
        rows = ", ".join(str(list(struct.unpack("<32I", struct.pack("<32f", *block)))) for block in found)
        lines = self.program("""
string hex(MemoryRange<u8> bytes, i64 start, i64 count) {
	StringBuilder all = StringBuilder();
	for (i64 i = start; i < start + count; i += 1) {
		all.append(f"{bytes[i]} ");
	}
	return all.toString();
}

void main() {
	Vector<Vector<u32>> bits = [""" + rows + """];
	Tensor values = Tensor.zeros([bits.length * 32]);
	for (i64 i = 0; i < bits.length * 32; i += 1) {
		values[i] = Math.f32FromBits(bits[i / 32][i % 32]);
	}
	MemoryRange<u8> q4 = Quantization.quantizeQ4_0(values);
	MemoryRange<u8> q8 = Quantization.quantizeQ8_0(values);
	for (i64 block = 0; block < bits.length; block += 1) {
		Console.print(hex(q4, block * 18, 18));
		Console.print(hex(q8, block * 34, 34));
	}
}
""")
        read = [bytes(map(int, line.split())) for line in lines]
        for block, values in enumerate(found):
            with self.subTest(values=values):
                self.assertEqual(read[block * 2].hex(" "), q4_0(values).hex(" "))
                self.assertEqual(read[block * 2 + 1].hex(" "), q8_0(values).hex(" "))

    def test_what_is_not_a_number_stays_visible(self):
        """numpy and PyTorch give NaN for relu, with the gradient that comes in, and the place of the first NaN for argmax."""
        lines = self.program("""
void main() {
	f32 none = f32(Math.nan());
	Tensor values = Tensor.zeros([5]);
	values[0] = -1.0;
	values[1] = none;
	values[2] = 2.0;
	values[4] = none;
	Tensor kept = values.relu();
	Console.print(f"{kept[0]} {Math.isNaN(f64(kept[1]))} {kept[2]} {kept[3]}");
	Console.print(values.argmax());
	AutogradTape tape = AutogradTape();
	VarNode given = tape.param(values);
	tape.backward(tape.sum(tape.relu(given)));
	Console.print(f"{given.grad[0]} {given.grad[1]} {given.grad[2]} {given.grad[3]}");
}
""")
        self.assertEqual(lines, ["0 true 2 0", "1", "0 1 1 0"])

    def test_products_of_matrices_are_the_sums_of_the_plain_loop(self):
        """With sizes below, at and above the blocks that `matMul` works in, down to the last bit."""
        lines = self.program("""
void compare(i64 rows, i64 inner, i64 columns) {
	Tensor a = Tensor.randn([rows, inner], 5, 1.0);
	Tensor b = Tensor.randn([inner, columns], 6, 1.0);
	Tensor c = a.matMul(b);
	i64 different = 0;
	for (i64 i = 0; i < rows; i += 1) {
		for (i64 j = 0; j < columns; j += 1) {
			f32 sum = 0.0;
			for (i64 p = 0; p < inner; p += 1) {
				sum += a.at2D(i, p) * b.at2D(p, j);
			}
			if (Math.f32ToBits(sum) != Math.f32ToBits(c.at2D(i, j))) {
				different += 1;
			}
		}
	}
	Console.print(f"{c.dim(0)}x{c.dim(1)}: {different}");
}

void main() {
	compare(1, 1, 1);
	compare(3, 7, 5);
	compare(2, 64, 512);
	compare(2, 67, 515);
	compare(70, 130, 3);
	compare(1, 2, 1025);
}
""")
        self.assertEqual(lines, ["1x1: 0", "3x5: 0", "2x512: 0", "2x515: 0", "70x3: 0", "1x1025: 0"])

    def test_the_kernels_give_the_numbers_of_a_tensor(self):
        lines = self._run([*DEPS, "Library.System", "Library.GPU"], """
import Library.Core.Bytes.Bytes;
import Library.Core.MemoryRange;
import Library.GPU.{CommandEncoder, Device, PipelineState, Queue, Resources, ShaderCalls};
import Library.ML.{MlKernels, Tensor};

const u32 USAGE = BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST;

/// Whole numbers from -8 to 8, whose products and sums an f32 has exactly, in whatever order they are added.
Tensor numbers(i64 rows, i64 columns, i64 seed) {
	Tensor out = Tensor.zeros([rows, columns]);
	i64 state = seed;
	for (i64 i = 0; i < out.elementCount; i += 1) {
		state = (state * 1103515245 + 12345) % 2147483648;
		out.data[i] = f32((state / 65536) % 17 - 8);
	}
	return out;
}

void fill(GpuBuffer buffer, Tensor tensor) {
	MemoryRange<u8> bytes = MemoryRange.allocate<u8>(tensor.elementCount * 4);
	for (i64 i = 0; i < tensor.elementCount; i += 1) {
		Bytes.writeF32LE(bytes, i * 4, tensor.data[i]);
	}
	buffer.writeBytes(0, bytes);
}

/// Runs a kernel for `width` by `height` places, and says whether `output` then has the numbers of `wanted`.
bool gives(GpuDevice device, ShaderCalls shaders, GpuCall call, i64 width, i64 height, GpuBuffer output, Tensor wanted) {
	GpuCommandEncoder encoder = device.createCommandEncoder();
	encoder.beginComputePass();
	shaders.dispatch(encoder, call, i32(width), i32(height));
	encoder.endComputePass();
	device.queue.submit(encoder.finish());
	device.queue.waitIdle();
	MemoryRange<u8> made = output.readBytes(0, wanted.elementCount * 4);
	for (i64 i = 0; i < wanted.elementCount; i += 1) {
		if (Bytes.readF32LE(made, i * 4) != wanted.data[i]) {
			return false;
		}
	}
	return true;
}

bool product(GpuDevice device, ShaderCalls shaders, i64 rows, i64 inner, i64 columns) {
	Tensor a = numbers(rows, inner, 1);
	Tensor b = numbers(inner, columns, 2);
	GpuBuffer left = device.createBuffer(a.elementCount * 4, USAGE);
	try {
		fill(left, a);
		GpuBuffer right = device.createBuffer(b.elementCount * 4, USAGE);
		try {
			fill(right, b);
			GpuBuffer output = device.createBuffer(rows * columns * 4, USAGE);
			try {
				GpuCall call = Gpu.call(mlMatMul, left.argument(), right.argument(), output.argument(), MatMulSize(u32(rows), u32(columns), u32(inner)));
				return gives(device, shaders, call, columns, rows, output, a.matMul(b));
			} finally { output.close(); }
		} finally { right.close(); }
	} finally { left.close(); }
}

bool elements(GpuDevice device, ShaderCalls shaders, i64 count) {
	Tensor x = numbers(1, count, 3);
	Tensor y = numbers(1, count, 4);
	GpuBuffer first = device.createBuffer(x.elementCount * 4, USAGE);
	try {
		fill(first, x);
		GpuBuffer second = device.createBuffer(y.elementCount * 4, USAGE);
		try {
			fill(second, y);
			GpuBuffer output = device.createBuffer(count * 4, USAGE);
			try {
				bool isRight = gives(device, shaders, Gpu.call(mlReluCompute, first.argument(), output.argument(), u32(count)), count, 1, output, x.relu());
				GpuCall sum = Gpu.call(mlSaxpyCompute, first.argument(), second.argument(), output.argument(), u32(count), f32(0.5));
				return isRight && gives(device, shaders, sum, count, 1, output, x.scale(0.5).add(y));
			} finally { output.close(); }
		} finally { second.close(); }
	} finally { first.close(); }
}

void main() {
	GpuDevice device = GpuDevice.createSoftware();
	try {
		ShaderCalls shaders = ShaderCalls(device);
		// One number, sizes that are no multiple of a group or of four rows, and more than one block of `Tensor.matMul`.
		Console.print(f"{product(device, shaders, 1, 1, 1)} {product(device, shaders, 5, 7, 3)} {product(device, shaders, 65, 131, 600)}");
		Console.print(f"{elements(device, shaders, 1)} {elements(device, shaders, 1000)}");
		shaders.clear();
	} finally {
		device.close();
	}
}
""")
        self.assertEqual(lines, ["true true true", "true true"])


if __name__ == "__main__":
    unittest.main()
