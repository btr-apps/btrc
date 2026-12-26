"""Windows of Library.UI in Safari in the iPhone's simulator: what they look like there, and what a page can find out by itself."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "engine" / "python"), str(ROOT / "tests")]

from tests import real_headers, test_ui_web, web_chrome, web_safari  # noqa: E402
from tests.devices import device, started  # noqa: E402


class UISafariTest(test_ui_web.WindowTest):
    def setUp(self):
        if why := device("safari").missing():
            real_headers.not_tested(f"{self.id()}: {why}")
            self.skipTest(why)
        super().setUp()

    def open(self, program: Path, lines: int = 0) -> web_chrome.Browser:
        folder = program.parent / "page"
        web_chrome.write_page(program, folder)
        started(device("safari"))
        browser = web_safari.Safari(seconds=240)
        self.addCleanup(browser.close)
        browser.open(folder)
        browser.wait_lines(lines)
        return browser

    def test_the_window_of_settings(self):
        browser = self.window("Settings", test_ui_web.SETTINGS)
        self.says(browser, "80")
        self.assertEqual(browser.ask("document.documentElement.scrollWidth - innerWidth"), 0)
        # Nothing is cut off, and every control lies in the box of its section, as high as a finger needs its row.
        self.assertEqual(browser.ask("[...document.querySelectorAll('#n0 .label')].filter((each) => each.scrollWidth > Math.ceil(each.getBoundingClientRect().width)).map((each) => each.innerText)"), [])
        self.assertEqual(browser.ask(test_ui_web.OUTSIDE), [])
        self.assertGreaterEqual(browser.ask("Math.min(...[...document.querySelectorAll('#n0 .row')].map((each) => each.getBoundingClientRect().height))"), 44)
        switch = "document.querySelector('#n0 input[type=checkbox]')"
        browser.click(*browser.middle(switch, "the switch"))
        self.shows(browser, f"{switch}.checked", True)
        browser.ask("(() => { const slider = document.querySelector('#n0 input[type=range]'); slider.value = 0.5; slider.dispatchEvent(new Event('input', { bubbles: true })); })()")
        self.says(browser, "50")
        self.press(browser, "Reset Sound")
        self.says(browser, "80")
        self.shows(browser, f"{switch}.checked", False)
        self.assertEqual(browser.errors, [])

    def test_every_text_can_be_read(self):
        browser = self.window("Read", test_ui_web.READ, "Library.Image")
        self.press(browser, "Choose")
        hard = []
        for look in range(3):
            self.says(browser, f"Look {look}")
            for asks in (False, True):
                if asks:
                    self.press(browser, "Ask")
                    self.shows(browser, "document.querySelector('dialog').open", True)
                    # The page behind the dialog takes nothing.
                    self.shows(browser, "document.querySelector('dialog').matches(':modal')", True)
                browser.wait(0.5)
                found = browser.contrasts()
                self.assertTrue({"Really?", "Yes"} <= set(found) if asks else {"A title", "Row 2", "Remove"} <= set(found), found)
                if look == 0:
                    found.pop("A link", None)  # the accent color is the person's own, unless the app has one
                hard += [f"look {look}: '{text}' {contrast:.1f}" for text, contrast in found.items() if contrast < 4.5 and (not asks or text in ("Really?", "Yes"))]
            self.press(browser, "Yes")
            self.shows(browser, "document.querySelector('dialog').open", False)
            self.press(browser, "Next Look")
        self.assertEqual(hard, [], "\n".join(hard))
        self.assertEqual(browser.errors, [])

    def test_a_list_has_elements_only_for_the_rows_that_show(self):
        browser = self.window("Rows", test_ui_web.ROWS)
        few = browser.ask("document.querySelectorAll('main *').length")
        for _ in range(3):
            self.press(browser, "Ten Times More")
        self.says(browser, "0 of 100000 are selected")
        self.assertLess(browser.ask("document.querySelectorAll('main *').length"), few * 1.3)
        browser.ask("document.querySelector('.scroll').scrollTop = 1e9")
        self.shows(browser, "[...document.querySelectorAll('[role=option]')].some((each) => each.checkVisibility() && each.innerText.startsWith('Row 99999'))", True)
        self.assertEqual(browser.errors, [])


if __name__ == "__main__":
    unittest.main()
