"""`@gpu(compute, workgroup = [8, 8, 1])`: the size of the groups in which a compute function runs, on every target.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_gpu_workgroup.py
"""

import unittest
from pathlib import Path

from dxil_container import verify_dxil
from test_gpu import build, verify_metal_live, verify_spirv
from test_gpu_math import GpuCase

KERNELS = """
const u32 TILE = 4;

@gpu(compute, workgroup = [TILE * 2, TILE, 2]) public void tiles(ReadWriteBuffer<u32> output) {
	output[GPU.localId().y] = 1;
}

@gpu(compute) public void row(ReadWriteBuffer<u32> output) { output[GPU.localId().x] = 1; }
"""

HOST = """
import Host.Kernels;
import Library.Core.Collections.Handle;
import Library.Core.GPU.GPUArguments;

public class Stored { public Stored() {} }

void main() {
	ReadWriteBuffer<u32> output = GPUArguments.buffer(Handle<Stored>());
	u32x3 small = GPUArguments.workgroup(GPU.call(tiles, output));
	u32x3 usual = GPUArguments.workgroup(GPU.call(row, output));
	Console.print(f"{small.x} {small.y} {small.z}, {usual.x} {usual.y} {usual.z}");
}
"""

NO_NUMBER = "E0102: a length is a whole number, or a constant of a module that is one"
WRONG = {
    "[0, 1, 1]": "E0102: a length is a whole number from 1, not 0",
    "[8, 8, TILE - 4]": "E0102: a length is a whole number from 1, not 0",
    "[70000, 1, 1]": "E0105: 70000 doesn't fit in u16",
    "[8, SIDE, 1]": f"{NO_NUMBER}, not 'SIDE'",
}


class Workgroups(GpuCase):
    def outputs(self, target: str) -> dict[str, Path]:
        made = self.built(self.package("Shaders", {"Kernels.btrc": KERNELS}), target)
        return {Path(each).name: Path(each) for each in made.outputs}

    def test_text_targets_have_the_size(self):
        metal, = self.outputs("metal").values()
        for size, name in (("8 * 4 * 2", "tiles"), ("64 * 1 * 1", "row")):
            self.assertIn(f"[[max_total_threads_per_threadgroup({size})]] kernel void Shaders_qKernels_q{name}(", metal.read_text())
        verify_metal_live(str(metal), ("Shaders_qKernels_qtiles", "Shaders_qKernels_qrow"))
        wgsl, = self.outputs("wgsl").values()
        self.assertEqual([line for line in wgsl.read_text().splitlines() if "@workgroup_size" in line],
                         ["@compute @workgroup_size(8, 4, 2)", "@compute @workgroup_size(64, 1, 1)"])
        self.validate("wgsl", str(wgsl))
        for name, path in self.outputs("ptx").items():
            self.assertIn(".reqntid 8, 4, 2" if "tiles" in name else ".reqntid 64, 1, 1", path.read_text())
            self.validate("ptx", str(path))

    def test_binary_targets_have_the_size(self):
        spirv, = self.outputs("spirv").values()
        verify_spirv(spirv.read_bytes())
        self.validate("spirv", str(spirv))
        data = spirv.read_bytes()
        words = [int.from_bytes(data[at:at + 4], "little") for at in range(0, len(data), 4)]
        at, sizes = 5, []
        while at < len(words):
            if words[at] & 0xFFFF == 16 and words[at + 2] == 17:  # OpExecutionMode, LocalSize
                sizes.append(words[at + 3:at + 6])
            at += words[at] >> 16
        self.assertEqual(sizes, [[8, 4, 2], [64, 1, 1]])
        for name, path in self.outputs("dxil").items():
            verify_dxil(path.read_bytes(), (8, 4, 2) if "tiles" in name else (64, 1, 1))

    def test_a_call_has_the_size(self):
        """The host makes its pipeline from it, and counts the groups of a dispatch."""
        lines = self.printed(self.package("Host", {"Kernels.btrc": KERNELS, "Main.btrc": HOST}))
        self.assertEqual(lines, ["8 4 2, 64 1 1"])

    def test_a_size_is_three_numbers_from_1(self):
        lines = "".join(f"@gpu(compute, workgroup = {size}) void wrong{n}(ReadWriteBuffer<u32> output) {{}}\n"
                        for n, size in enumerate(WRONG))
        package = self.package("Shaders", {"Kernels.btrc": f"const u32 TILE = 4;\n{lines}"})
        found = build(package, self.store, target="metal")
        self.assertEqual([each.partition(" error ")[2] for each in found.diagnostics], list(WRONG.values()))


if __name__ == "__main__":
    unittest.main()
