"""What recording GPU commands costs: a set or table is written once, and barriers don't grow with the draws.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_stdlib_gpu_commands.py
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import benchmark_gpu
import test_stdlib_gpu_xplat as gpu_apps
from gpu_expected import no_gpu
from test_stdlib_gpu_faults import copy_gpu, vulkan_drivers
from test_stdlib_gpu_rules import find_glslang

# The references that one more call of a frame takes on Vulkan, and gives back. Fewer is better: put the new number here then.
REFERENCES = {"draw": 1, "offset and draw": 4, "texture and draw": 9, "dispatch": 5}


def run_bindings(name: str, source: str) -> list[str]:
    """Run the check in Library.GPU, where it can use the private binding tables."""
    with tempfile.TemporaryDirectory() as folder:
        gpu = copy_gpu(Path(folder))
        (gpu / "CheckBindings.btrc").write_text("import Library.GPU.BindingSets;\n" + source)
        with mock.patch.object(gpu_apps, "STDLIB_GPU", gpu):
            return gpu_apps.run_gpu_app(name, "import Library.GPU.CheckBindings;\nvoid main() { checkBindings(); }\n")


# A table against a model of the GPU. `written` has what is in each set, as the backend's descriptors would.
MODEL_SRC = """import Library.Core.Math.Random;

class Model {
	GPUSetTable table = GPUSetTable(2);
	Vector<i64> written = Vector<i64>();
	Vector<i64> usedBy = Vector<i64>();
	i64 finished = 0;
	i64 writes = 0;
	i64 mistakes = 0;

	/// Binds resources `a` and `b` in submission `serial`, as a backend does.
	void bind(i64 a, i64 b, i64 serial, bool fails) {
		Vector<u64> key = [u64(a), 0, u64(b), 0];
		i64? found = self.table.find(key);
		i64 at = found || 0;
		if (found == null) {
			i64? free = self.table.take(self.finished, serial);
			at = free || 0;
			if (free == null) {
				at = self.table.add(4);
				for (i32 i = 0; i < 4; i += 1) {
					self.written.push(0);
					self.usedBy.push(0);
				}
			}
			// Nobody may write a set that the GPU still reads.
			self.mistakes += self.usedBy[at] > self.finished ? 1 : 0;
			self.written[at] = -1;
			if (fails) {
				return;
			}
			self.written[at] = a * 1000 + b;
			self.writes += 1;
			self.table.keep(at, key);
		}
		self.mistakes += self.written[at] == a * 1000 + b ? 0 : 1;
		self.table.use(at, serial);
		self.usedBy[at] = serial;
	}
}

public void checkBindings() {
	i64 seed = 0;
	while (seed < 20) {
		Random random = Random(u64(seed) + 1);
		Model model = Model();
		for (i64 serial = 1; serial <= 400; serial += 1) {
			for (i32 i = 0; i < 12; i += 1) {
				model.bind(random.nextRange(1, 30), random.nextRange(1, 4), serial, random.nextRange(0, 20) == 0);
				// Resources that a program uses for a while, and then never again.
				model.bind(serial / 10 + random.nextRange(1, 30), 5, serial, random.nextRange(0, 20) == 0);
			}
			model.finished = Math.max(model.finished, serial - random.nextRange(1, 4));
		}
		if (model.mistakes != 0) {
			Console.print(f"seed {seed}: {model.mistakes} mistakes");
		}
		seed += 1;
	}

	// An equal frame writes nothing.
	Model steady = Model();
	i64 first = 0;
	for (i64 serial = 1; serial <= 5; serial += 1) {
		for (i64 i = 1; i <= 100; i += 1) {
			steady.bind(i, i % 7, serial, false);
		}
		steady.finished = serial - 1;
		first = serial == 1 ? steady.writes : first;
	}
	Console.print(f"equal frames: {first} sets, then {steady.writes - first} more");

	// New resources in every frame take over the sets of old ones, and leave those alone that every frame uses.
	Model moving = Model();
	i64 most = 0;
	for (i64 serial = 1; serial <= 1000; serial += 1) {
		for (i64 i = 0; i < 100; i += 1) {
			moving.bind(1, i, serial, false);
		}
		for (i64 i = 0; i < 10; i += 1) {
			moving.bind(serial * 10 + i, 1, serial, false);
		}
		moving.finished = Math.max(serial - 2, 0);
		most = serial == 500 ? moving.table.length : most;
	}
	Console.print(f"new resources: {moving.writes} written, {moving.table.length - most} more sets after half of the frames, {moving.mistakes} mistakes");
}
"""

BINDS_SRC = """
public void checkBindings() {
	GPUStageBinds binds = GPUStageBinds();
	Vector<u64> key = Vector<u64>();
	Vector<i64> bindings = [0, 1, GPU_BIND_TEXTURES + 1];
	binds.bindBuffer(0, 7, 256);
	binds.bindBuffer(1, 8, 0);
	binds.bind(GPU_BIND_TEXTURES + 1, 9);
	Console.print(f"{binds.changed}, {binds.moved}, {binds.needBinding(4)}");
	binds.bound(3 | bindingBit(GPU_BIND_TEXTURES + 1));
	// The same again changes nothing, another offset only moves, and one past 4 GB needs another set.
	binds.bindBuffer(0, 7, 256);
	Console.print(f"{binds.changed}, {binds.moved}");
	binds.bindBuffer(0, 7, 512);
	Console.print(f"{binds.changed}, {binds.moved}");
	binds.fillKey(bindings, 1, key);
	Console.print(f"{key[0]}, {key[1]}, {key[3]}, {key[4]}");
	binds.fillKey(bindings, 0, key);
	Console.print(f"{key[1]}");
	binds.bindBuffer(0, 7, (i64(1) << 32) + 512);
	binds.fillKey(bindings, 1, key);
	Console.print(f"{binds.changed}, {key[1]}");
	// Push constants of another length need another set, and hide the buffer until one is bound again.
	binds.bound(7);
	binds.bindPushed(1, 3, 64, 16);
	binds.bound(7);
	binds.bindPushed(1, 3, 128, 16);
	Console.print(f"{binds.changed}, {binds.moved}, {binds.places[1].pushMemory}, {binds.places[0].pushMemory}");
	binds.bindPushed(1, 3, 128, 32);
	Console.print(f"{binds.changed}");
	binds.bindBuffer(1, 8, 0);
	Console.print(f"{binds.places[1].pushMemory}");
}
"""


def options(calls: int, driver: Path | None) -> argparse.Namespace:
    return argparse.Namespace(calls=calls, textures=24, jobs=4, loops=benchmark_gpu.LOOPS, driver=driver)


class GpuCommandTests(unittest.TestCase):
    def test_sets_are_found_again_and_never_written_while_in_use(self):
        self.assertEqual(run_bindings("Sets", MODEL_SRC), [
            "equal frames: 100 sets, then 0 more",
            "new resources: 10100 written, 0 more sets after half of the frames, 0 mistakes",
        ])

    def test_a_stage_tells_a_new_resource_from_a_new_offset(self):
        self.assertEqual(run_bindings("Binds", BINDS_SRC), [
            "131075, 0, false", "0, 0", "0, 1", "7, 0, 0, 9", "512", "1, 1", "0, 2, 3, -1", "2", "-1",
        ])

    def test_recording_the_same_commands_again_allocates_nothing(self):
        lines = gpu_apps.run_gpu_app("Repeat", """import Library.Core.Memory.Runtime;
import Library.GPU.CommandEncoder;
import Library.GPU.RenderPassDesc;

void record(GPUCommandEncoder enc, GPUCommandBuffer frame, MemoryRange<u8> block) {
	enc.reset();
	enc.beginComputePass();
	enc.setPushConstants(0, SHADER_STAGE_COMPUTE, block);
	enc.setPushConstants(1, SHADER_STAGE_COMPUTE, block);
	enc.endComputePass();
	enc.finishInto(frame);
}

void main() {
	GPUCommandEncoder enc = GPUCommandEncoder();
	GPUCommandBuffer frame = GPUCommandBuffer.empty();
	// Two blocks of the largest allowed size also grow the space for push constants.
	MemoryRange<u8> block = MemoryRange.allocate<u8>(4096);
	record(enc, frame, block);
	i64 before = Runtime.allocationCount();
	record(enc, frame, block);
	i64 allocated = Runtime.allocationCount() - before;
	Console.print(f"{allocated}");
}
""")
        self.assertEqual(lines, ["0"])

    @unittest.skipUnless(sys.platform.startswith("linux"), "needs Linux with a Vulkan driver")
    def test_vulkan_writes_no_set_twice_and_asks_once_for_a_barrier(self):
        if gpu_apps.find_vulkan_loader() is None or find_glslang() is None:
            no_gpu("vulkan", "found no Vulkan loader or no glslang")
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        made = benchmark_gpu.built(benchmark_gpu.ROOT, Path(directory.name) / "benchmark", "", 4, gpu_apps.gpu_app_store())
        made = benchmark_gpu.counting(made, 4)
        for driver in vulkan_drivers():
            with self.subTest(driver=driver):
                few, many = (benchmark_gpu.counts(made, options(calls, driver)) for calls in (50, 200))
                self.assertEqual(few.pop(""), many.pop(""))
                for loop, frames in many.items():
                    first, *equal = frames
                    for frame in equal:
                        self.assertEqual(frame["sets written"], 0, f"{loop}: an equal frame wrote sets")
                        self.assertEqual(frame["allocations"], 0, f"{loop}: an equal frame allocated")
                    # References for one more call, without those that a frame takes once.
                    taken = (equal[-1]["retain"] * 200 - few[loop][-1]["retain"] * 50) / 150
                    self.assertLessEqual(round(taken, 1), REFERENCES[loop], f"{loop}: references for each call")
                    # One set for each stage, and with other textures one for each of these.
                    most = 2 + (24 if loop == "texture and draw" else 0)
                    self.assertLessEqual(first["sets written"] * 200, most, f"{loop}: a new offset wrote sets")
                    if loop != "dispatch":
                        self.assertEqual(first["barriers"] * 200, few[loop][0]["barriers"] * 50, f"{loop}: barriers grow with the draws")


if __name__ == "__main__":
    unittest.main()
