"""Known bugs. Each test is the smallest program that shows one, and says what should happen.

Every test is marked expectedFailure, so the tests pass while the bug is there and fail the day it
is fixed. The fix moves the test to test_language.py, test_build.py or a file next to them, without
the mark. The comment on each mark is what happens today.
"""

import json
import os
import subprocess
import sys
import unittest
from unittest import mock

from test_btrc_drive import _socket_dir
from test_testing_tools import Programs, UI

from test_build import ROOT, Workspace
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


class DriverBugs(Programs):
    @unittest.expectedFailure  # E0136: dropping a driver command on the UI thread could join the watchdog
    def test_driver_commands_can_report_stalls_without_owning_the_watchdog(self):
        with _socket_dir() as folder, mock.patch.dict(os.environ, BTRC_GUI_BACKGROUND="1", TMPDIR=folder):
            lines = self.lines(r"""import Library.Core.Concurrency.MainQueue;
import Library.System.Symbols;
import Library.Testing.TestRunner;
import Library.Testing.UI.UIDriver;
import Library.Testing.UIWatchdog;
import Library.UI.Tree.Session;

void main() {
	UISession session = UISession.headless(64, 64, 120.0);
	try {
		UIWatchdog dog = UIWatchdog(10, 100000);
		try {
			TestDir td = TestDir.create("wd_");
			try {
				UIDriver driver = UIDriver.bind(td.path("w.sock"), session, watchdog = dog);
				try {
					dog.beatAt(1000000, 7, instructionAddress = 0x5000);
					dog.beatAt(21000000, 8);
					dog.symbolResolver = SymbolResolver.fromSymbols([SymbolEntry("paint", 0x5000, 64, true)]);
					string answer = "";
					driver.answer("{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/call\",\"params\":{\"name\":\"telemetry\"}}", (reply) => { answer = reply; });
					while (answer == "") { MainThread.waitForValues(1000000000); }
					Console.print(answer);
				} finally { driver.close(); }
				Console.print(dog.isClosed);
			} finally { td.close(); }
		} finally { dog.close(); }
	} finally { session.close(); }
}
""", UI)
        report = json.loads(json.loads(lines[0])["result"]["content"][0]["text"])["watchdog"]
        self.assertEqual(report["stall_count"], 1)
        self.assertEqual(report["events"][0]["frame"], 7)
        self.assertEqual(report["events"][0]["symbol"], "paint")
        self.assertEqual(lines[1], "false")


if __name__ == "__main__":
    unittest.main()
