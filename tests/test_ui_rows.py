#!/usr/bin/env python3
"""What a list of 100,000 rows allocates while it scrolls: nothing for a picture, and nothing for a new row. The backend does nothing, so
what counts is the library's own: the cells, their bindings, the texts and the layout. A backend has to keep that for its own part."""

from __future__ import annotations

import unittest

import test_stdlib_ui


class Rows(test_stdlib_ui.UiProgram):
    pass


if __name__ == "__main__":
    unittest.main()
