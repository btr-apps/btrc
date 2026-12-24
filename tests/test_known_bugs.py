"""Known bugs. Each test is the smallest program that shows one, and says what should happen.

Every test is marked expectedFailure, so the tests pass while the bug is there and fail the day it
is fixed. The fix moves the test to test_language.py, test_build.py or a file next to them, without
the mark. The comment on each mark is what happens today.
"""

import subprocess
import sys
import unittest

from test_build import ROOT, Workspace
from test_interop_safety import Interop
from test_language import Case

# A function that calls itself with a bigger type each time: every instance of it needs another.
GROW = ("class Crate<T> {\n\tpublic T value;\n\n\tpublic Crate(T value) {\n\t\tself.value = value;\n\t}\n}\n\n"
        "i64 grow<U>(U a, i64 left) {\n\tif (left == 0) {\n\t\treturn 0;\n\t}\n"
        "\treturn 1 + grow<Crate<U>>(Crate<U>(a), left - 1);\n}\n\n")

class KnownBugs(Case):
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


class CallbacksInRecords(Interop):
    @unittest.expectedFailure  # the C compiler finds no `ops_added` in `struct outer`
    def test_a_callback_in_a_record_inside_a_record_is_called(self):
        self.prints(["3"], """symbols = ["add"]
[[native.bindings.callbacks]]
name = "Added"
sig-type = "added_fn"
thread = "caller"
[[native.bindings.records]]
name = "Outer"
c-type = "struct outer"
[[native.bindings.records.fields]]
name = "ops.added"
kind = "callback"
callback = "Added"
fn-c-type = "added_fn"
ctx-field = "ops.data"
""", """#include <stdint.h>
typedef void (*added_fn)(void *ctx, int32_t n);
struct outer { struct { added_fn added; void *data; } ops; };
static inline void add(struct outer *outer, int32_t n) { outer->ops.added(outer->ops.data, n); }
""", """void main() {
	Outer outer = Outer();
	Added added = Added((i32 n) => { Console.print(n); });
	try {
		outer.added(added);
		add(outer, 3);
	} finally {
		added.close();
	}
}
""")


if __name__ == "__main__":
    unittest.main()
