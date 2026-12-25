"""Known bugs. Each test is the smallest program that shows one, and says what should happen.

Every test is marked expectedFailure, so the tests pass while the bug is there and fail the day it
is fixed. The fix moves the test to test_language.py, test_build.py or a file next to them, without
the mark. The comment on each mark is what happens today.
"""

import unittest

from test_language import Case
from test_stdlib_gpu_memory import SLOW_GPU_SRC, TILE_SRC
from test_stdlib_gpu_xplat import run_gpu_app


class KnownBugs(Case):
    @unittest.expectedFailure  # the first draw list has only the left tile and leaves a gap on the right
    def test_the_first_draw_list_covers_the_view(self):
        self.assertEqual(run_gpu_app("TilePreview", SLOW_GPU_SRC + TILE_SRC + """
import Library.Core.Concurrency.JobQueue;

void main() {
	GPUDevice dev = GPUDevice.createSoftware(); try {
	TileStore store = TileStore(dev, 16, 16, GPUFormat.R8Unorm, 4, 4096, JobGroup(2, 1)); try {
	BlockingQueue<i64> held = BlockingQueue<i64>();
	BlockingQueue<i64> gate = BlockingQueue<i64>();
	TilePyramid pic = TilePyramid(store, 32, 16, (TileKey tile, TileLODState stage, MemoryRange<u8> into, i64 rowPitch) => {
		if (tile.level > 0 || tile.x == 1) { held.push(1); gate.pop(); }
		paint(tile, stage, into, rowPitch);
	}); try {
		frame(dev, store, pic, 0.0, 0.0, 24.0, 16.0, 1.0);
		held.pop();
		held.pop();
		frame(dev, store, pic, 0.0, 0.0, 24.0, 16.0, 1.0);
		Console.print(f"{pic.drawCount} drawn, {pic.missingCount} missing");
		gate.push(1);
		gate.push(1);
	} finally { pic.close(); } } finally { store.close(); } } finally { dev.close(); }
}
"""), ["0 drawn, 1 missing"])

    @unittest.expectedFailure  # E0103: expected IIterable<i32>, found Vector<T>
    def test_a_list_in_a_call_takes_the_type_of_its_items_from_an_interface(self):
        self.prints(["3"], "Console.print(sum([1, 2]));", before="""i32 sum(IIterable<i32> items) {
    i32 all = 0;
    for each in items { all += each; }
    return all;
}
""", corpus="Gallery")


if __name__ == "__main__":
    unittest.main()
