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

    @unittest.expectedFailure  # the struct as a key prints "true -1": the two are equal, and the map doesn't find the key
    def test_a_struct_with_its_own_equality_and_no_hash_is_no_key(self):
        self.refuses_as_key("struct")

    @unittest.expectedFailure  # the class as a key prints "true 7", but every key of the map has the hash 0
    def test_a_class_with_its_own_equality_and_no_hash_is_no_key(self):
        self.refuses_as_key("class")

    def refuses_as_key(self, kind: str):
        workspace = self.program(("Map<Name, i64> ages = Map<Name, i64>();", 'ages[Name("ann", 1)] = 7;',
                                  'Console.print(f"{Name("ann", 1) == Name("ann", 2)} {ages[Name("ann", 2)] || -1}");'),
                                 kind + """ Name {
    public string text;
    public i64 line; // where the name was read, which is no part of it
    public Name(string text, i64 line) { self.text = text; self.line = line; }
    public bool operator ==(Name other) { return self.text == other.text; }
}""", "Gallery", {})
        result = workspace.build()
        self.assertIsNone(result.executable)
        self.assertIn("hashCode", " ".join(result.diagnostics))

    @unittest.expectedFailure  # E0103: expected IIterable<i32>, found Vector<T>
    def test_a_list_in_a_call_takes_the_type_of_its_items_from_an_interface(self):
        self.prints(["3"], "Console.print(sum([1, 2]));", before="""i32 sum(IIterable<i32> items) {
    i32 all = 0;
    for each in items { all += each; }
    return all;
}
""", corpus="Gallery")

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
