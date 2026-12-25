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
    @unittest.expectedFailure  # NVIDIA's driver can't resolve txq.array_size for a texture object (CUDA error 500).
    def test_a_layer_count_uses_a_query_the_cuda_driver_supports(self):
        workspace = self.workspace()
        workspace.write("btrc.toml", '[package]\nname = "Hello"\nstdlib = ["Library.Core"]\n')
        workspace.write("Program.btrc", """@gpu(compute) public void k(Texture2DArray<f32> pages, WriteBuffer<u32> out) {
    out[GPU.globalId().x] = layers(pages);
}
""")
        result = workspace.build(target="ptx")
        self.assertEqual(result.diagnostics, [])
        [path] = result.outputs
        self.assertNotIn("txq.array_size", (workspace.root / path).read_text())

    @unittest.expectedFailure  # The store takes its owner from the failing branch of the index check.
    def test_a_valid_index_allocates_nothing_when_storing_a_reference(self):
        self.prints(["0", "true"], "Slots slots = Slots();", "Item item = Item();",
                    "i64 before = Runtime.allocationCount();", "slots.set(1, item);",
                    "Console.print(Runtime.allocationCount() - before);", "Console.print(slots.all[1].item != null);",
                    before="""import Library.Core.Memory.Runtime;
class Item {}
struct Slot { public Item? item = null; }
class Slots {
    public Slot[2] all = [Slot(); 2];
    public void set(i64 index, Item item) { self.all[index].item = item; }
}
""", corpus="Gallery")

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
