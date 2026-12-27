"""What a dialog or a popover does with the keyboard and the focus while it is open, and what it gives back when it closes.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_ui_dialogs.py
"""

from __future__ import annotations

import unittest

import test_stdlib_ui


class Dialogs(test_stdlib_ui.UiProgram):
    pass


if __name__ == "__main__":
    unittest.main()
