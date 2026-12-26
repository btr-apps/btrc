"""Windows of Library.UI in Safari in the iPhone's simulator: what they look like there, and what a page can find out by itself."""

from __future__ import annotations

import base64
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "engine" / "python"), str(ROOT / "tests")]

from tests import real_headers, test_ui_web, web_chrome, web_safari  # noqa: E402
from tests.devices import device, started  # noqa: E402


# How many pixels differ between the element that `{element}` gives and a plain one of Safari's that `{plain}` makes, of the same size and
# on the same ground. Both are seen in the picture `data`.
PLACES = """(() => {{ const own = {element}, box = own.getBoundingClientRect(), plain = document.createElement('div'); plain.id = 'plain'; plain.popover = 'manual';
    plain.innerHTML = {plain}; plain.style = `position:fixed;inset:auto auto 20px 20px;margin:0;padding:0;border:0;overflow:visible;background:var(--ink1);width:${{box.width}}px;height:${{box.height}}px`;
    document.body.append(plain); plain.showPopover(); const beside = plain.firstChild; beside.style.margin = 0; beside.style.display = 'block'; const at = beside.getBoundingClientRect();
    return [[box.x, box.y, box.width, box.height], [at.x, at.y, at.width, at.height]]; }})()"""
DIFFERENT = """(async () => {{ const picture = await createImageBitmap(await (await fetch('data:image/png;base64,{data}')).blob()), scale = devicePixelRatio;
    const context = new OffscreenCanvas(picture.width, picture.height).getContext('2d'); context.drawImage(picture, 0, 0);
    const [one, other] = {places}.map(([x, y, width, height]) => context.getImageData(Math.round(x * scale), Math.round(y * scale), Math.round(width * scale), Math.round(height * scale)).data);
    let found = 0, seen = new Set(); for (let i = 0; i < one.length; i += 4) {{ seen.add(one[i] << 16 | one[i + 1] << 8 | one[i + 2]);
        if ([0, 1, 2].some((part) => Math.abs(one[i + part] - other[i + part]) > 24)) found++; }}
    document.getElementById('plain').remove(); return [found / (one.length / 4), seen.size]; }})()"""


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

    def is_safari_s(self, browser: web_chrome.Browser, element: str, plain: str) -> None:
        """Whether this element looks in the picture as Safari draws its own."""
        ours, beside = browser.ask(PLACES.format(element=element, plain=repr(plain)))
        for own, wanted in zip(ours[2:], beside[2:]):
            self.assertLess(abs(own - wanted), 1)  # a width is rounded up to a whole one
        ours[2:] = beside[2:]
        data = base64.b64encode(browser.screenshot()).decode()
        differ, colors = browser.ask(DIFFERENT.format(data=data, places=[ours, beside]))
        self.assertGreater(colors, 4)
        self.assertLess(differ, 0.02, f"{element} doesn't look like {plain}")

    def test_the_window_of_settings(self):
        browser = self.window("Settings", test_ui_web.SETTINGS)
        self.says(browser, "80")
        self.assertEqual(browser.ask("document.documentElement.scrollWidth - innerWidth"), 0)
        # Nothing is cut off, and every control lies in the box of its section, as high as a finger needs its row.
        self.assertEqual(browser.ask(test_ui_web.CUT), [])
        self.assertEqual(browser.ask(test_ui_web.OUTSIDE), [])
        self.assertGreaterEqual(browser.ask("Math.min(...[...document.querySelectorAll('#n0 .row')].map((each) => each.getBoundingClientRect().height))"), 44)
        switch = "document.querySelector('#n0 input[type=checkbox]')"
        browser.click(*browser.middle(switch, "the switch"))
        self.shows(browser, f"{switch}.checked", True)
        browser.wait(1)  # it moves over
        self.is_safari_s(browser, switch, '<input type="checkbox" switch checked>')
        browser.ask("(() => { const slider = document.querySelector('#n0 input[type=range]'); slider.value = 0.5; slider.dispatchEvent(new Event('input', { bubbles: true })); })()")
        self.says(browser, "50")
        self.press(browser, "Reset Sound")
        self.says(browser, "80")
        self.shows(browser, f"{switch}.checked", False)
        self.assertEqual(browser.errors, [])

    def test_every_text_can_be_read(self):
        browser = self.window("Read", test_ui_web.READ, "Library.Image")
        self.press(browser, "Choose")
        self.assertEqual(browser.ask(test_ui_web.CUT), [])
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
