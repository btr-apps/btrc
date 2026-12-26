"""What `btrc-drive` says with its exit code, and the inputs that it refuses.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_testing_checks.py
"""

from __future__ import annotations

import json
import os
import subprocess
import time
import unittest
from pathlib import Path

from test_testing_journeys import Player
from test_testing_tools import UI


class Drive(Player):
    maxDiff = None

    def test_the_exit_code_says_what_happened(self):
        self.assertEqual(self.tool.diagnostics + self.app.diagnostics, [])
        folder = Path(self.folder.name)
        socket, unread, empty = folder / "s.sock", folder / "unread.json", folder / "empty.json"
        unread.write_text("{")
        empty.write_text('{"steps": []}')

        def drive(*words: str, sock: Path = socket) -> subprocess.CompletedProcess[str]:
            return subprocess.run([self.tool.executable, "--sock", str(sock), *words], capture_output=True, text=True,
                                  timeout=20)

        done = [("ping",), ("click", "--tag", "play"), ("command", "player.view"), ("audit",), ("resize", "300", "200")]
        refused = [("click", "--tag", "stop"), ("click", "--tag", "nobody"), ("click", "290", "190"), ("undo",), ("redo",),
                   ("drag", "290", "190", "280", "180"), ("key", "Ctrl+J"), ("goals",), ("command", "nobody"),
                   ("events", '[{"type": "click", "tag": "play"}, {"type": "click", "tag": "stop"}]')]
        wrong = [("click",), ("nobody",), ("set-scale", "big"), ("events", "{"), ("command", "player.view", "{"),
                 ("cuj", str(unread)), ("cuj", str(empty)), ("cuj", str(folder / "nobody.json")), ("ping", "extra"),
                 ("diff", str(folder / "nobody.png"), str(folder / "nobody.png"))]
        app = subprocess.Popen([self.app.executable],
                               env={**os.environ, "BTRC_DRIVER_SOCK": str(socket), "BTRC_GUI_BACKGROUND": "1"})
        try:
            ends = time.monotonic() + 20
            while not socket.exists() and time.monotonic() < ends:
                time.sleep(0.02)
            for code, commands in ((0, done), (1, refused), (2, wrong)):
                for words in commands:
                    with self.subTest(words):
                        ran = drive(*words)
                        self.assertEqual(ran.returncode, code, ran.stdout + ran.stderr)
            self.assertEqual(drive("resize", "40", "20").returncode, 0)
            self.assertEqual(drive("audit").returncode, 1)
            self.assertEqual(drive("quit").returncode, 0)
        finally:
            app.kill()
            app.wait()
        self.assertEqual(drive("ping", sock=folder / "nobody.sock").returncode, 1)
        self.assertIn("Exit codes:", drive("--help").stdout)

    def test_invalid_inputs_fail_before_the_driver_writes_a_picture(self):
        self.assertEqual(self.tool.diagnostics, [])
        folder = Path(self.folder.name)
        missing, bad, output = folder / "missing.png", folder / "bad.png", folder / "out.png"
        bad.write_bytes(b"wrong format")
        for command, detail in ((["crop2x", missing, "0", "0", "1", "1", output], str(missing)),
                                (["filmstrip", output, bad], "PNG")):
            with self.subTest(command=command[0]):
                ran = subprocess.run([self.tool.executable, *command], text=True, capture_output=True, timeout=15)
                self.assertEqual((ran.returncode, ran.stdout), (2, ""), ran.stderr)
                self.assertIn(detail, ran.stderr)
                self.assertFalse(output.exists())

    def test_a_difference_needs_a_limit(self):
        script, shot = Path(self.folder.name) / "diff.json", str(Path(self.folder.name) / "shot.png")
        for limit in ({}, {"minChanged": 0}):
            script.write_text(json.dumps([{"op": "screenshot", "path": shot}, {"op": "diff", "before": shot, "after": shot, **limit}]))
            ran = subprocess.run([self.tool.executable, "run", "--cuj", str(script), self.app.executable],
                                 capture_output=True, text=True, timeout=60, env={**os.environ, "BTRC_GUI_BACKGROUND": "1"})
            self.assertEqual((ran.returncode, ran.stdout), (2, ""), ran.stderr)
            self.assertIn("step 1", ran.stderr)
            self.assertFalse(Path(shot).exists())  # no step ran
        self.assertEqual(self.lines("""import Library.Image.Image;
import Library.Testing.UI.ImageDiff;

void main() {
	Image image = Image.allocate(8, 8);
	try {
		ImageDiff.assertVisualChange(image, image, 0.0);
	} catch (InvalidArgumentError wrong) {
		Console.print("it can't fail");
	}
}
""", (*UI, "Library.Image")), ["it can't fail"])


if __name__ == "__main__":
    unittest.main()
