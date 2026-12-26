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
import Library.ML.{Autograd, DType, Quantization, Tensor};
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


if __name__ == "__main__":
    unittest.main()
