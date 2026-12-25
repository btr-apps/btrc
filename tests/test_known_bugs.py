"""Known bugs. Each test is the smallest program that shows one, and says what should happen.

Every test is marked expectedFailure, so the tests pass while the bug is there and fail the day it
is fixed. The fix moves the test to test_language.py, test_build.py or a file next to them, without
the mark. The comment on each mark is what happens today.
"""

import unittest

from test_language import Case


class KnownBugs(Case):
    @unittest.expectedFailure  # The second frame has to grow the command list it got from the buffer.
    def test_recording_the_same_commands_again_allocates_nothing(self):
        from test_stdlib_gpu_xplat import run_gpu_app
        lines = run_gpu_app("Repeat", """import Library.Core.Memory.Runtime;
import Library.GPU.CommandEncoder;

void record(GPUCommandEncoder enc, GPUCommandBuffer frame) {
	enc.reset();
	enc.beginComputePass();
	enc.endComputePass();
	enc.finishInto(frame);
}

void main() {
	GPUCommandEncoder enc = GPUCommandEncoder();
	GPUCommandBuffer frame = GPUCommandBuffer.empty();
	record(enc, frame);
	i64 before = Runtime.allocationCount();
	record(enc, frame);
	i64 allocated = Runtime.allocationCount() - before;
	Console.print(f"{allocated}");
}
""")
        self.assertEqual(lines, ["0"])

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
