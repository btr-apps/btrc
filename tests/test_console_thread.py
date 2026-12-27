"""Threads print while another one writes, with the thread sanitizer. tests/packages/System has what the program prints."""

import subprocess
import tempfile
import unittest
from pathlib import Path

from shared_tools import thread_sanitizer
from test_bindings import make_package
from test_build import build

IMPORTS = """import Library.Core.Concurrency.Task;
import Library.Core.Memory.Runtime;
import Library.Core.Text.ConsoleOutput;

"""


class Printing(unittest.TestCase):
    def run_program(self, source: str) -> subprocess.CompletedProcess:
        folder = tempfile.TemporaryDirectory(prefix="btrc-console-")
        self.addCleanup(folder.cleanup)
        result = build(make_package(Path(folder.name), "Printing", {"Main.btrc": IMPORTS + source}), Path(folder.name) / "store")
        self.assertEqual(result.diagnostics, [])
        return subprocess.run([result.executable], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60)

    def test_the_thread_sanitizer_finds_nothing(self):
        with tempfile.TemporaryDirectory() as folder, thread_sanitizer(self, Path(folder)):
            done = self.run_program("""void main() {
	ConsoleOutput.useThread();
	Vector<VoidTask> tasks = [];
	for (i64 t = 0; t < 4; t += 1) {
		tasks.push(spawn(() => { for (i64 i = 0; i < 2000; i += 1) { Console.print("a line"); } }));
	}
	for task in tasks { task.join(); }
	throw StateError("the thread still writes");
}
""")
        lines = done.stdout.splitlines()
        self.assertEqual((lines[:8000] == ["a line"] * 8000, lines[8000:]), (True, ["unhandled error: the thread still writes"]))


if __name__ == "__main__":
    unittest.main()
