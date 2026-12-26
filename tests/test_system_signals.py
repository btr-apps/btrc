"""`btrc-build live` and `btrc-build debug` end what they have started when a signal reaches only the command. What a `SignalListener`
does by itself is checked by `tests/system`, on every system.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_system_signals
"""

import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import tool_commands
from test_build import Workspace
from tool_commands import LiveRun

# A program that has something to save when it's asked to end, and that Ctrl-C doesn't end.
SAVES = ("SignalListener signals = SignalListener();", "try {", '\tConsole.print("open");', "\tConsoleOutput.flush();",
         "\twhile (signals.next() == Signal.SIGINT) { }", '\tConsole.print("saved");', "} finally {", "\tsignals.close();", "}")
IMPORTS = "import Library.Core.Text.ConsoleOutput;\nimport Library.System.{Signal, SignalListener};\n\n"
# It takes the place of LLDB: it goes on after Ctrl-C, and ends with 7 when it's asked to.
DEBUGGER = """#!/bin/sh
trap 'echo stopped >> "$0.log"' INT
trap 'echo asked >> "$0.log"; exit 7' TERM
echo started >> "$0.log"
while :; do sleep 0.05; done
"""


def runs(process: int) -> bool:
    try:
        os.kill(process, 0)
    except ProcessLookupError:
        return False
    return True


@unittest.skipIf(sys.platform == "win32", "it sends signals")
class Signals(unittest.TestCase):
    def workspace(self, *lines: str, before: str = "") -> Workspace:
        ws = Workspace(self, "Hello")
        (ws.package / "btrc.toml").write_text('[package]\nname = "Hello"\nstdlib = ["Library.Core", "Library.System"]\n')
        ws.main(*lines, before=before)
        return ws

    def test_live_ends_its_program(self):
        ws = self.workspace(*SAVES, before=IMPORTS)
        run = LiveRun(self, ws.package, ws.language)
        run.until(lambda: "open" in run.output.read_text())
        program = run.until_events("start")[0]["process"]
        os.kill(run.process.pid, signal.SIGTERM)
        self.assertEqual(run.ended(), (128 + signal.SIGTERM, "open\nsaved\n", ""))
        self.assertFalse(runs(program))

    def test_debug_ends_the_debugger_but_not_for_ctrl_c(self):
        ws, folder = self.workspace('Console.print("hello");'), Path(tempfile.mkdtemp(prefix="btrc-debugger-"))
        debugger, log = folder / "lldb", folder / "lldb.log"
        debugger.write_text(DEBUGGER)
        debugger.chmod(0o755)
        command = subprocess.Popen(
            [sys.executable, "-B", "-m", "btrc.cli", "debug", str(ws.package), "--store", tool_commands.STORE, "--jobs", "4"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True,
            env={**os.environ, "PYTHONPATH": str(tool_commands.ROOT / "engine/python"), "PATH": f"{folder}:{os.environ['PATH']}"})
        self.addCleanup(command.kill)
        end = time.monotonic() + 300
        while not log.exists() and command.poll() is None and time.monotonic() < end:
            time.sleep(0.02)
        self.assertTrue(log.exists(), command.poll() is not None and command.communicate())
        os.kill(command.pid, signal.SIGINT)
        time.sleep(0.5)
        self.assertIsNone(command.poll())
        command.terminate()
        self.assertEqual((*command.communicate(timeout=60), command.returncode), ("", "", 7))
        self.assertEqual(log.read_text(), "started\nasked\n")


if __name__ == "__main__":
    unittest.main()
