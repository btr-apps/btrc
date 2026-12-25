"""Known bugs. Each test is the smallest program that shows one, and says what should happen.

Every test is marked expectedFailure, so the tests pass while the bug is there and fail the day it
is fixed. The fix moves the test to test_language.py, test_build.py or a file next to them, without
the mark. The comment on each mark is what happens today.
"""

import subprocess
import sys
import unittest
from pathlib import Path

from test_build import ROOT, Workspace
from test_language import Case
from test_testing_journeys import Player
from test_testing_tools import Programs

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


class DriverInput(Player):
    @unittest.expectedFailure  # a missing or malformed input is reported as an app failure
    def test_invalid_inputs_fail_before_the_driver_writes_a_picture(self):
        self.assertEqual(self.tool.diagnostics, [])
        folder = Path(self.folder.name)
        source, output = folder / "bad.png", folder / "out.png"
        for command in (["crop2x", source, "0", "0", "1", "1", output], ["filmstrip", output, source]):
            ran = subprocess.run([self.tool.executable, *command], text=True, capture_output=True, timeout=15)
            self.assertEqual((ran.returncode, ran.stdout), (2, ""), ran.stderr)
            self.assertFalse(output.exists())
            source.write_bytes(b"wrong format")


class WorkerBeat(Programs):
    @unittest.expectedFailure  # E0136: the worker could have to close the watchdog and wait for it
    def test_a_worker_can_record_a_heartbeat(self):
        self.assertEqual(self.lines("""import Library.Testing.UIWatchdog;

void work(IUIWatchdog dog) {
	Vector<i64> frames = [1, 2];
	parallel for frame in frames { dog.beat(frame); }
}

void main() {
	UIWatchdog dog = UIWatchdog(10000, 10000);
	try {
		work(dog);
		Console.print(dog.pollOnce(I64_MAX));
	} finally {
		dog.close();
	}
}
"""), ["true"])


if __name__ == "__main__":
    unittest.main()
