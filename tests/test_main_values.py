"""What wakes a window: values of other threads, and writes of states that it shows. At rest nothing does.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests BTRC_GUI_BACKGROUND=1 python3 -B -m unittest tests/test_main_values.py
"""

from __future__ import annotations

import os
import subprocess
import unittest

import test_stdlib_ui
from native_macos import live_session

CLOSED = """import Library.Core.Concurrency.{MainQueue, Task};
import Library.Core.Reactive.State;
import Library.Core.Time.Clock;
import Library.UI.View.{UI, Window};

void main() {
	State<i64> number = State(0);
	MainQueue<i64>? numbers = null;
	UI.run((_commands) => {
		Window first = UI.window("First", 240.0, 120.0);
		first.body(UI.label("first"));
		Window second = UI.window("Second", 240.0, 120.0);
		second.body(UI.label(f"{number.value}"));
		MainQueue<i64> values = MainQueue<i64>((step) => {
			switch (step) {
				case 0:
					first.close();
				case 1:
					Console.print("a value after the first window has closed");
				default:
					second.close();
			}
		});
		numbers = values;
		MainSender<i64> sender = values.sender;
		VoidTask sending = spawn(() => {
			for (i64 i = 0; i < 3; i += 1) {
				Clock.sleepNanos(500000000);
				sender.send(i);
			}
		});
		sending.detach();
		return [first, second];
	}, () => { Console.print("ends"); });
}
"""


class MainValues(test_stdlib_ui.UiProgram):
    @live_session
    def test_values_arrive_after_the_first_window_has_closed(self):
        folder, made = self._build_ui_prog(CLOSED)
        self.addCleanup(folder.cleanup)
        self.assertEqual(made.diagnostics, [])
        done = subprocess.run([made.executable], capture_output=True, text=True, timeout=60,
                              env={**os.environ, "BTRC_GUI_BACKGROUND": "1"})
        self.assertEqual((done.returncode, done.stdout.splitlines()), (0, ["a value after the first window has closed", "ends"]), done.stderr)


if __name__ == "__main__":
    unittest.main()
