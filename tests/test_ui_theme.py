#!/usr/bin/env python3
"""The look of an app that has one of its own: its colors in each mode, its corners and its fonts, from the first picture on and after a
change, and an error for a text that can't be read."""

from __future__ import annotations

import unittest

import test_stdlib_ui


class Themes(test_stdlib_ui.UiProgram):
    pass


if __name__ == "__main__":
    unittest.main()
