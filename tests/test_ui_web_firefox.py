"""The tests of windows in a page once more, in Firefox."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "engine" / "python"), str(ROOT / "tests")]

from tests import real_headers, test_ui_web, web_firefox  # noqa: E402


class UIFirefoxTest(test_ui_web.UIWebTest):
    browser = web_firefox.Firefox
    bar_takes_room = False  # on Linux it lies over the list

    def setUp(self):
        if web_firefox.find_firefox() is None:
            real_headers.not_tested(f"{self.id()}: there is no Firefox")
            self.skipTest("there is no Firefox")
        super().setUp()


if __name__ == "__main__":
    unittest.main()
