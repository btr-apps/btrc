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
    @unittest.expectedFailure  # E0108: 'wtitle' has no setter
    def test_a_struct_owns_its_utf16_text(self):
        workspace = Workspace(self)
        workspace.write("rec.h", "#include <stdint.h>\ntypedef struct {\n    const uint16_t *wtitle;\n} rich_rec_t;\n")
        workspace.write("btrc.toml", '[package]\nname = "Hello"\nstdlib = ["Library.Core"]\n'
                        '[[native.bindings]]\nmodule = "Hello.Raw"\nheader = ["rec.h"]\nsymbols = ["rich_rec_t"]\n'
                        '[native.bindings.fields]\n"rich_rec_t.wtitle" = "text"\n')
        workspace.main("rich_rec_t record = rich_rec_t();", "MemoryRange<u16> units = MemoryRange.allocate<u16>(1);",
                       "units[0] = 72;", "record.wtitle = units;", "units[0] = 0;",
                       "MemoryRange<u16>? text = record.wtitle;", 'if (text != null) { Console.print(f"{text.length} {text[0]}"); }',
                       "record.wtitle = null;", "Console.print(record.wtitle == null);", before="import Hello.Raw;\n")
        made = workspace.build()
        self.assertEqual(made.diagnostics, [])
        self.assertEqual(workspace.output(made), ["1 72", "true"])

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
