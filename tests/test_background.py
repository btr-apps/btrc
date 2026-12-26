"""Background and MainQueue: work on other threads whose results come back to the main thread, in a program and in a window."""

import subprocess
import unittest

import test_stdlib_ui

# Work that nobody waits for: of five, one was replaced and one taken back.
UNHEARD = """
import Library.Core.Concurrency.MainQueue;
import Library.Core.Reactive.Background;

void main() {{
	Background<i64> kept = Background(0);
	Background<i64> canceled = Background(0);
	canceled.run(() => {{ Console.print("runs"); return 1; }});
	canceled.cancel();
	kept.run(() => {{ Console.print("runs"); return 1; }});
	kept.run(() => {{ Console.print("runs"); return 2; }});
	Run.start<i64>(() => {{ Console.print("runs"); return 3; }}, (_made) => {{}});
	Run last = kept.run(() => 4);
	{}
	Console.print(kept.peek());
}}
"""


class BackgroundWork(test_stdlib_ui.UiProgram):
    def test_a_program_says_that_its_work_never_ran(self):
        """The threads start when the main thread looks for values. Without that the work waits for ever."""
        heard = "while (!last.isDone) { MainThread.waitForValues(1000000000); }"
        said = ("the program ended with jobs in the background that never ran: 2, "
                "because the main thread never called MainThread.waitForValues\n")
        for looks, value, error in (("", "0", said), (heard, "4", "")):
            with self.subTest(looks):
                folder, made = self._build_ui_prog(UNHEARD.format(looks))
                self.addCleanup(folder.cleanup)
                self.assertEqual([], made.diagnostics)
                done = subprocess.run([str(made.executable)], capture_output=True, text=True, timeout=60)
                self.assertEqual((0, error, value), (done.returncode, done.stderr, done.stdout.splitlines()[-1]))


if __name__ == "__main__":
    unittest.main()
