"""Known bugs. Each test is the smallest program that shows one, and says what should happen.

Every test is marked expectedFailure, so the tests pass while the bug is there and fail the day it
is fixed. The fix moves the test to test_language.py, test_build.py or a file next to them, without
the mark. The comment on each mark is what happens today.
"""

import subprocess
import sys
import unittest

from test_build import ROOT, Workspace
from test_language import Case

# A function that calls itself with a bigger type each time: every instance of it needs another.
GROW = ("class Crate<T> {\n\tpublic T value;\n\n\tpublic Crate(T value) {\n\t\tself.value = value;\n\t}\n}\n\n"
        "i64 grow<U>(U a, i64 left) {\n\tif (left == 0) {\n\t\treturn 0;\n\t}\n"
        "\treturn 1 + grow<Crate<U>>(Crate<U>(a), left - 1);\n}\n\n")

class KnownBugs(Case):
    @unittest.skipUnless(sys.platform.startswith("linux"), "needs a CUDA driver")
    @unittest.expectedFailure  # The CUDA device allocates on every frame, even after its rings are full.
    def test_binding_and_dispatching_on_cuda_allocate_nothing_after_warmup(self):
        workspace = self.workspace()
        workspace.write("btrc.toml", '[package]\nname = "Hello"\nstdlib = ["Library.Core", "Library.GPU"]\n')
        workspace.write("Program.btrc", """import Library.Core.Memory.Runtime;
import Library.GPU.{CommandEncoder, CUDABackend, Device, Queue, RenderPassDesc, Settings, ShaderCalls};

@gpu(compute) public void fill(WriteBuffer<u32> out, u32 value) { out[GPU.globalId().x] = value; }

void main() {
    GPUDevice dev = GPUDevice.create(CUDABackend.open()); try {
    GPUBuffer b = dev.createBuffer(256, BUFFER_USAGE_STORAGE); try {
    GPUComputePipeline pipe = dev.createComputePipeline(ShaderCalls(dev).module(GPU.call(fill, b.argument(), 1))); try {
        for (i32 extra = 0; extra < 4; extra += 1) {
            GPUCommandEncoder enc = dev.createCommandEncoder();
            enc.beginComputePass();
            enc.setComputePipeline(pipe.id);
            enc.bindBuffer(0, b.id);
            enc.setPushConstants(1, SHADER_STAGE_COMPUTE, MemoryRange.allocate<u8>(4));
            if (extra == 1) { enc.bindBuffer(0, b.id); }
            if (extra == 2) { enc.setPushConstants(1, SHADER_STAGE_COMPUTE, MemoryRange.allocate<u8>(4)); }
            enc.dispatch(1);
            if (extra == 3) { enc.dispatch(1); }
            enc.endComputePass();
            GPUCommandBuffer commands = enc.finish();
            dev.queue.waitFor(dev.queue.submit(commands));
            i64 before = Runtime.allocationCount();
            i64 mark = dev.queue.submit(commands);
            i64 sent = Runtime.allocationCount();
            dev.queue.waitFor(mark);
            i64 done = Runtime.allocationCount();
            Console.print(f"{sent - before} {done - sent}");
        }
    } finally { pipe.close(); } } finally { b.close(); } } finally { dev.close(); }
}
""")
        result = workspace.build(jobs=4)
        self.assertEqual(result.diagnostics, [])
        ran = subprocess.run([result.executable], capture_output=True, text=True, timeout=60,
                             env={"LD_LIBRARY_PATH": "/run/opengl-driver/lib:/usr/lib/x86_64-linux-gnu:/usr/lib64:/usr/lib"})
        if "no CUDA" in ran.stderr or "CUDA found no GPU" in ran.stderr:
            self.skipTest(ran.stderr)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertEqual(ran.stdout.splitlines(), ["0 0"] * 4)

    @unittest.expectedFailure  # the build never ends: it makes one instance after another
    def test_a_function_that_needs_itself_for_a_bigger_type_each_time_is_reported(self):
        workspace = Workspace(self)
        workspace.main("Console.print(grow<i64>(1, 3));", before=GROW)
        # In a process of its own, so that the test ends when the build doesn't.
        process = subprocess.run([sys.executable, "-B", "-m", "btrc", "build", str(workspace.package), "--store",
                                  str(workspace.store), "--jobs", "1"], cwd=ROOT / "engine" / "python",
                                 capture_output=True, text=True, timeout=20)
        self.assertEqual(process.returncode, 1)
        self.assertIn("error E0132: ", process.stderr)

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
