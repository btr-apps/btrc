"""`==` of structs and fixed arrays in shaders. It's the code that the language makes from the fields, as on the CPU, so
both have to say the same of the same values: see `equalFields` and `arrayEqual` in spec/language/structs.btrd.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_gpu_equal.py
"""

import struct
import unittest
from pathlib import Path

from dxil_container import verify_dxil
from test_gpu_math import INPUTS, GpuCase

CELLS = INPUTS + """
struct Edge {
	public u32 from;
	public u32 to;
}

struct Cell {
	public f32x3 at;
	public Edge edge;
	public f32x4x4 turn;
	public i32[3] marks;
	public Edge[2] near;
}

Cell cell(u32 seed) {
	f32 x = f32(seed % 97);
	f32x4 row = f32x4(x, 1.0, 2.0, 3.0);
	Edge edge = Edge(seed, seed + 1);
	return Cell(f32x3(x, 0.5, 1.0), edge, f32x4x4(row, row, row, row), [1, i32(seed), 3], [Edge(1, 2), edge]);
}

/// The cell, or one that differs from it in one place.
Cell changed(Cell cell, u32 where) {
	Cell made = cell;
	if (where == 1) {
		made.at.z = 9.0;
	} else if (where == 2) {
		made.edge.to += 1;
	} else if (where == 3) {
		f32x4 row = f32x4(0.0, 0.0, 0.0, 9.0);
		made.turn = f32x4x4(cell.turn[0], cell.turn[1], cell.turn[2], row);
	} else if (where == 4) {
		made.marks[2] = 9;
	} else if (where == 5) {
		made.near[1].to = 0;
	}
	return made;
}

u32 compared(u32 i) {
	Cell one = cell(i);
	Cell other = changed(one, i % 8);
	u32 parts = (one.edge == other.edge ? 4 : 0) + (one.marks == other.marks ? 8 : 0) + (one.near != other.near ? 16 : 0);
	return (one == other ? 1 : 0) + (one != other ? 2 : 0) + parts;
}
"""
CASES = {"compared": "f32(compared(i))"}


class GpuEqual(GpuCase):
    def test_the_cpu_finds_every_field_that_differs(self):
        same = 1 + 4 + 8
        wanted = [same, 2 + 4 + 8, 2 + 8, 2 + 4 + 8, 2 + 4, 2 + 4 + 8 + 16, same, same]
        found = self.on_the_cpu(CASES, CELLS)[:16]
        self.assertEqual([struct.unpack("f", struct.pack("I", bits))[0] for bits in found], wanted * 2)

    def test_the_gpu_says_the_same(self):
        self.compare(CASES, CELLS)

    def test_every_target_accepts_the_shader(self):
        self.shader("wgsl", CASES, CELLS)
        self.shader("spirv", CASES, CELLS)
        verify_dxil(Path(self.shader("dxil", CASES, CELLS)).read_bytes(), (64, 1, 1))


if __name__ == "__main__":
    unittest.main()
