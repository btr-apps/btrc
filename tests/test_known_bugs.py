"""Known bugs. Each test is the smallest program that shows one, and says what should happen.

Every test is marked expectedFailure, so the tests pass while the bug is there and fail the day it
is fixed. The fix moves the test to test_language.py, test_build.py or a file next to them, without
the mark. The comment on each mark is what happens today.
"""

import unittest

from gpu_memory_cases import SLOW_GPU_SRC
from test_language import Case
from test_stdlib_gpu_xplat import run_gpu_app


class KnownBugs(Case):
    @unittest.expectedFailure  # the ring never checks whether the GPU finished the cancelled copy
    def test_cancelled_readback_reuses_its_slot_after_the_fence(self):
        self.assertEqual(run_gpu_app("CancelledCopy", SLOW_GPU_SRC + """
void main() {
	SlowGPU gpu = SlowGPU();
	GPUDevice dev = gpu.open(); try {
	GPUBuffer src = dev.createBuffer(4, BUFFER_USAGE_COPY_SRC); try {
		ReadbackRing ring = ReadbackRing(dev, 1, 4);
		GPUCommandEncoder enc = dev.createCommandEncoder();
		i64 ticket = ring.requestCopy(enc, src, 0, 4) || 0;
		i64 fence = dev.queue.submit(enc.finish());
		GPUCommandEncoder next = dev.createCommandEncoder();
		Console.print(ring.cancel(ticket));
		Console.print(ring.requestCopy(next, src, 0, 4) == null);
		gpu.done = fence;
		Console.print(ring.requestCopy(next, src, 0, 4) != null);
		next.reset();
	} finally { src.close(); } } finally { dev.close(); }
}
"""), ["true", "true", "true"])


if __name__ == "__main__":
    unittest.main()
