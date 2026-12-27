"""Windows of WinUI 3 that use themselves as a person does: `tests/winui_settings` with a list and with controls of several sizes,
`tests/winui_look`, what a screen reader gets of `tests/winui_spoken`, the menu in `tests/winui_menu`, the questions of `tests/winui_asking`
and the font that `tests/winui_fonts` brings.
All are built here. They run only where BTRC_WINUI=yes says that the runtime of the Windows App SDK is installed and its licence is accepted.

From the repository root:
    env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests/test_winui.py
"""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from btrc import build
from tests import native_sdks, real_headers

SECONDS = 300


class TestWinUI(unittest.TestCase):
    def _use(self, name: str, steps: str) -> None:
        """Builds the program in tests/`name`, and has it run where that's allowed. Its last line has to be `steps`."""
        with tempfile.TemporaryDirectory(prefix="btrc-winui-", ignore_cleanup_errors=True) as root:
            for each in (name, "ui_look"):
                shutil.copytree(Path(__file__).parent / each, Path(root, each), ignore=shutil.ignore_patterns("build"))
            with real_headers.system("windows", self) as sdk:
                with mock.patch.dict(os.environ, {"BTRC_CC": native_sdks._script(Path(root, "cc"), sdk.compiler)}):
                    result = build.build(Path(root, name), Path(root, "store"), target="windows", processor=sdk.processor, jobs=4)
                self.assertEqual(result.diagnostics, [], "\n".join(map(str, result.diagnostics)))
                sources = result.outputs or sorted(map(str, Path(root, name, "build").rglob("*.c")))
                program = sdk.link(sources, Path(root, name), "winui.exe")
            if os.environ.get("BTRC_WINUI") != "yes":
                real_headers.not_tested(f"{self.id()}: built, but BTRC_WINUI=yes hasn't said that it may run")
                return
            with mock.patch.dict(os.environ, {"BTRC_GUI_BACKGROUND": "1"}):
                done = real_headers.run_windows(self, program, Path(root, name), SECONDS)
            if done is not None:
                printed = done.stdout.replace("\r\n", "\n")
                self.assertEqual((printed.strip().rpartition("\n")[2].partition(",")[0], done.returncode), (steps, 0), printed + done.stderr)

    def test_a_settings_window_is_used(self) -> None:
        self._use("winui_settings", "35 of 35 steps")

    def test_the_look(self) -> None:
        self._use("winui_look", "20 of 20 steps")

    def test_a_screen_reader_gets_the_words_for_a_value(self) -> None:
        self._use("winui_spoken", "the reader has the words")

    def test_a_slider_has_its_menu(self) -> None:
        self._use("winui_menu", "the slider has its menu")

    def test_the_answers_to_a_question(self) -> None:
        self._use("winui_asking", "each answer gets back")

    def test_a_font_that_the_app_brings(self) -> None:
        self._use("winui_fonts", "the app's font is seen")


if __name__ == "__main__":
    unittest.main()
