"""`UI.items`: what its cells show when items, scrolls and errors come while it shows others.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_ui_items.py
"""

import unittest

import test_stdlib_ui


class Items(test_stdlib_ui.UiProgram):
    pass


if __name__ == "__main__":
    unittest.main()
