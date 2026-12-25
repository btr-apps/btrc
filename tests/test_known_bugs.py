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
    @unittest.expectedFailure  # E0101: 'ChunkView' has no member 'levels'
    def test_a_view_counts_elements_of_a_numeric_pointer(self):
        workspace = Workspace(self)
        workspace.write("btrc.toml", '[package]\nname = "Hello"\nstdlib = ["Library.Core"]\n'
                        '[[native.bindings]]\nmodule = "Hello.Raw"\nheader = ["box.h"]\nsymbols = ["chunk_of"]\n'
                        '[native.bindings.fields]\n"Chunk.levels" = "count:level_count"\n')
        workspace.write("box.h", (
            "#include <stdint.h>\n"
            "typedef struct { const void *data; int64_t length; const float *levels; uint32_t level_count; } Chunk;\n"
            "static const uint8_t samples[8] = { 1, 2, 3, 4, 5, 6, 7, 8 };\nstatic const float levels[2] = { 0.5f, 2.0f };\n"
            "static inline void chunk_fill(Chunk *chunk, int64_t length) {\n    chunk->data = samples;\n"
            "    chunk->length = length;\n    chunk->levels = levels;\n    chunk->level_count = 2;\n}\n"
            "static inline const Chunk *chunk_of(int64_t length) { static Chunk chunk; chunk_fill(&chunk, length); return &chunk; }\n"))
        workspace.main("ChunkView? chunk = chunk_of(8);", "if (chunk == null) { return; }",
                       "ForeignReadView levels = chunk.levels;",
                       'Console.print(f"{levels.length()}: {levels.readF32At(4)} {levels.readF32At(8)}");',
                       before="import Hello.Raw;\n")
        made = workspace.build()
        self.assertEqual(made.diagnostics, [])
        self.assertEqual(workspace.output(made), ["8: 2 0"])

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
