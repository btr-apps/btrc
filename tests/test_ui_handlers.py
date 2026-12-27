"""What a handler of Library.UI and a command can't do: wait. The library says it, and the app writes nothing for it.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_ui_handlers.py
"""

from __future__ import annotations

import unittest

import test_stdlib_ui


class Handlers(test_stdlib_ui.UiProgram):
    pass


if __name__ == "__main__":
    unittest.main()
