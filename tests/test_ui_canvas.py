"""The shapes of a canvas and the places of a picture, pixel by pixel in the software painter, and on AppKit beside it.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_ui_canvas.py
"""

from __future__ import annotations

import unittest

import test_stdlib_ui


class Painting(test_stdlib_ui.UiProgram):
    pass


if __name__ == "__main__":
    unittest.main()
