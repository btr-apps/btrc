"""What a program with a window prints: a thread writes it, whole lines in their order, and all of it before the program ends."""

import subprocess
import tempfile
import unittest
from pathlib import Path

from shared_tools import thread_sanitizer
from test_bindings import make_package
from test_build import build

LINES = 30000
MANY = f"""	ConsoleOutput.useThread();
	for (i64 i = 0; i < {LINES}; i += 1) {{ Console.print(i); }}
"""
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

    def test_lines_of_several_threads_stay_whole(self):
        for start in ("", "\tConsoleOutput.useThread();\n"):
            done = self.run_program("void main() {\n" + start + """	Vector<VoidTask> tasks = [];
	for (i64 t = 0; t < 4; t += 1) {
		i64 who = t;
		tasks.push(spawn(() => { for (i64 i = 0; i < 5000; i += 1) { Console.print(f"{who}{who}{who}{who}{who}{who}"); } }));
	}
	for task in tasks { task.join(); }
	Console.print("x".repeat(300000));
	Console.printError("to the error stream");
	Console.print("last");
}
""")
            *many, long, error, last = done.stdout.splitlines()
            self.assertEqual({line: many.count(line) for line in set(many)}, {str(who) * 6: 5000 for who in range(4)})
            self.assertEqual((len(long), error, last, done.returncode), (300000, "to the error stream", "last", 0))

    def test_every_line_is_there_before_the_program_says_why_it_stops(self):
        printed = [str(number) for number in range(LINES)]
        done = self.run_program("@requires(isRight) void need(bool isRight) {}\nvoid main() {\n" + MANY + "\tneed(Runtime.allocationCount() < 0);\n}\n")
        *lines, why = done.stdout.splitlines()
        self.assertEqual((lines == printed, done.returncode), (True, 1))
        self.assertIn("precondition failed in need", why)
        done = self.run_program("void main() {\n" + MANY + "\tthrow StateError(\"nobody catches this\");\n}\n")
        *lines, why = done.stdout.splitlines()
        self.assertEqual((lines == printed, why, done.returncode), (True, "unhandled error: nobody catches this", 1))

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

    def test_a_line_costs_no_allocation(self):
        done = self.run_program("void main() {\n" + MANY + """	i64 before = Runtime.allocationCount();
	for (i64 i = 0; i < 100; i += 1) { Console.print("a line"); }
	i64 made = Runtime.allocationCount() - before;
	Console.print(f"made {made}");
}
""")
        self.assertEqual(done.stdout.splitlines()[-1], "made 0")


if __name__ == "__main__":
    unittest.main()
