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

# `f` drops the last reference to a Part, which had one owner after `make` and two after `share`.
DROP = """
class Count { public i64 gone = 0; }
class Part { Count count; public Part(Count count) { self.count = count; } ~Part() { self.count.gone += 1; } }
class Holder { public Part? held = null; public Holder() {} }
void make(Holder a, Count count) { a.held = Part(count); }
void share(Holder a, Count count) { Part part = Part(count); a.held = part; }
@realtime void f(Holder a) { a.held = null; }
"""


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

    @unittest.expectedFailure  # it prints 1 and 1: `f` runs the destructor and `free`, which can wait for another thread
    def test_realtime_code_frees_nothing(self):
        self.prints(["0", "1"], "Count count = Count();", "Holder a = Holder();", "make(a, count);", "f(a);",
                    "Console.print(count.gone);", "Count next = Count();", "Console.print(count.gone);",
                    before=DROP, corpus="Gallery")

    @unittest.expectedFailure  # it prints 1000: they wait for the collector, which never runs beside another thread
    def test_what_realtime_code_drops_is_freed_beside_another_thread(self):
        self.prints(["0"], "Count count = Count();", "Holder a = Holder();", "Atomic<bool> stop = Atomic<bool>(false);",
                    "var other = spawn(() => { while (!stop.get()) { i64 cores = Thread.cpuCount(); } });",
                    "for (i64 n = 0; n < 1000; n += 1) { share(a, count); f(a); }", "Count next = Count();",
                    "i64 left = 1000 - count.gone;", "stop.set(true);", "other.join();", "Console.print(left);",
                    before=DROP, corpus="Gallery")


if __name__ == "__main__":
    unittest.main()
