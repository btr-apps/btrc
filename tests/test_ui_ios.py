"""One app on iPhones with iOS 26 and iOS 27 in the simulator: what its controls, its undo and its list do when a person uses them, and
how its form looks. And its two windows on an iPad.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_ui_ios
"""

import re
import unittest
from pathlib import Path

from tests.devices import device, run_on
from tests.devices.iphone import xcrun

APP = Path(__file__).parent / "ui_ios"
ROWS = 100_000
HEARD = "AccessibilityEnabled", "ApplicationAccessibilityEnabled"


def run(phone: str, *words: str):
    """Runs the app while accessibility is on in the device, as with VoiceOver, and puts that back. Without it, UIKit has no name for a
    button and asks an app for no elements."""
    defaults = "simctl", "spawn", device(phone).known, "defaults"
    before = {each: xcrun(*defaults, "read", "com.apple.Accessibility", each, check=False) for each in HEARD}
    try:
        for each in HEARD:
            xcrun(*defaults, "write", "com.apple.Accessibility", each, "-bool", "true")
        return run_on(phone, APP, [ROWS, *words])
    finally:
        for each, was in before.items():
            xcrun(*defaults, "write", "com.apple.Accessibility", each, "-bool", "true" if was == "1" else "false")


class TestPhone(unittest.TestCase):
    phone = "iphone"

    @classmethod
    def setUpClass(cls):
        if why := device(cls.phone).missing():
            raise unittest.SkipTest(why)
        cls.done = run(cls.phone)
        said = [line[2:].partition(": ") for line in cls.done.output.splitlines() if line.startswith("> ")]
        cls.said = {step: words for step, _, words in said}

    def test_each_thing_that_a_person_does_is_one_step_to_undo(self):
        self.assertEqual({step: words for step, words in self.said.items() if "steps" in words}, {
            "switch": "0 80% true Studio, 1 steps, knob 80%",
            "slider": "0 30% true Studio, 2 steps, knob 30%",
            "picker": "1 30% true Studio, 3 steps, knob 30%",
            "field, keyboard true": "1 30% true Studio 2, 3 steps, knob 30%",
            "return, keyboard false": "1 30% true Studio 2, 4 steps, knob 30%",
            "reset while the knob glides": "1 80% false Studio 2, 6 steps, knob 80%",
            "slider again": "1 60% false Studio 2, 7 steps, knob 60%",
            "undo of both": "1 20% true Studio 2, 5 steps, knob 20%",
        }, self.done.output)

    def test_a_long_list_has_only_the_rows_in_the_window(self):
        seen = {step: re.fullmatch(r"Row (\d+) to Row (\d+), only those in the window", self.said.get(step, ""))
                for step in ("list", "middle", "end")}
        self.assertTrue(all(seen.values()), self.done.output)
        self.assertEqual(seen["list"][1], "1")
        self.assertTrue(int(seen["middle"][1]) <= ROWS // 2 <= int(seen["middle"][2]), self.done.output)
        self.assertEqual(seen["end"][2], str(ROWS))

    def test_it_ends_without_an_error(self):
        self.assertEqual(self.done.exit, 0, self.done.output)

    def test_the_look(self):
        """A window that takes a picture after each of its steps and looks at the pixels. Its pictures are in `done.files`."""
        done = run_on(self.phone, APP.parent / "uikit_look")
        self.assertIn("20 of 20 steps", done.output, done.output)
        self.assertEqual(done.exit, 0, done.output)

    def test_a_screen_reader_finds_each_row_also_after_its_cell_shows_another(self):
        """It keeps the element that it stands on, whose row can go out of the window meanwhile. A slider says its number as the app writes it."""
        done = run(self.phone, "reader")
        self.assertEqual(done.exit, 0, done.output)
        self.assertEqual([line[2:] for line in done.output.splitlines() if line.startswith("> ")], [
            "top: Row 1, Row 2",
            "middle: only those in the window, all rows true, the row left behind says nothing",
            "back: Row 2, the same element true",
            "forty places: all rows true, the one left behind says nothing",
            "top again: Row 2",
            "slider: -6 dB, then -45 dB",
        ], done.output)

    def test_a_question_is_the_systems_own_and_gets_one_answer(self):
        """Escape leaves it by what an answer is for, and not by an English word. Return never destroys anything."""
        done = run(self.phone, "question")
        self.assertEqual(done.exit, 0, done.output)
        german = "Alle Titel löschen? | Sie sind dann weg. | Löschen destroys | Abbrechen cancels"
        self.assertEqual([line[2:] for line in done.output.splitlines() if line.startswith("> ")], [
            "asked: Delete All Songs? | This can't be undone. | Delete All Songs destroys | Cancel cancels, answers [], cleared 0, types in nothing",
            "a tap: no alert, answers [], cleared 1, types in Name",
            f"in German: {german}, answers [], cleared 1, types in nothing",
            f"Return: {german}, answers [], cleared 1, types in nothing",
            "Escape: no alert, answers [0], cleared 1, types in Name",
            "a driver before it shows: no alert, answers [0, 1], cleared 1, types in Name",
            "a tap and a driver: no alert, answers [0, 1, 1], cleared 1, types in Name",
            "nobody needs it: no alert, answers [0, 1, 1], cleared 1, types in Name",
            "another: Restart? |  | Restart, Return | Cancel cancels, answers [0, 1, 1], cleared 1, types in nothing",
            "what failed: Restart didn't work | the server is gone | OK, answers [0, 1, 1], cleared 1, types in nothing",
            "read: no alert, answers [0, 1, 1], cleared 1, types in Name",
            "a sheet over the field: types in nothing",
            "the sheet has gone: types in Name",
            "each answer: Don't Save 0, Cancel 1, Save 2",
        ], done.output)

    def test_texts_have_the_colors_of_the_system_also_when_a_person_asks_for_more_contrast(self):
        """iOS has a second set of its colors for that, and an app that runs gets it at once. A text needs 4.5 to 1 there. As usual the
        system itself stays below that, and then only its own colors count."""
        done = run(self.phone, "contrast")
        self.assertEqual(done.exit, 0, done.output)
        least = {when: float(ratio) for when, ratio in re.findall(r"^> (.*): the system's, at least ([\d.]+) to 1$", done.output, re.MULTILINE)}
        self.assertEqual(list(least), ["as usual", "with more contrast"], done.output)
        self.assertGreaterEqual(least["as usual"], 3, done.output)
        self.assertGreaterEqual(least["with more contrast"], 4.5, done.output)

    def test_a_list_goes_on_under_the_title_and_begins_below_it(self):
        """The large title shrinks into the bar of the system while the list scrolls, and the last row comes out above the home indicator.
        The first row is at the title's end also after the window has turned and turned back, and a dialog lies over the title."""
        done = run(self.phone, "bar")
        self.assertEqual(done.exit, 0, done.output)
        self.assertEqual([line[2:] for line in done.output.splitlines() if line.startswith("> ")], [
            "top: Row 1 begins where the title ends true",
            "middle: the title has shrunk true, rows go up to the edge true",
            "end: the last row is above the home indicator true",
            "top again: the title is whole true, Row 1 begins where it ends true",
            "turned: on its side true, Row 1 begins where the title ends true",
            "turned back: on its side false, the title is whole true, Row 1 begins where it ends true",
            "dialog: over the title true, VoiceOver stays in it true",
            "dialog gone: over the title false",
        ], done.output)

    def test_mobile_craft_controls_and_ergonomics(self):
        """Native Section 9c controls (UIDatePicker, UIColorWell, UIStepper), 44pt icon/tab touch targets, haptics, announcements, Liquid Glass notice, and privacy shield."""
        done = run(self.phone, "craft")
        self.assertEqual(done.exit, 0, done.output)
        self.assertEqual([line[2:] for line in done.output.splitlines() if line.startswith("> ")], [
            "native: date true, color true, stepper true, icon true, tabs true",
            "actions: pinged 1, glass true, notice true",
        ], done.output)

    def test_a_form_has_round_groups_with_room_around_and_in_them(self):
        """UIKit tells a program the shape of a group only while a table is shown in the view of a controller, from iOS 27 on."""
        done = run(self.phone, "form")
        self.assertEqual(done.exit, 0, done.output)
        found = re.search(r"^> form: margins (\d+) and (\d+), room (\d+) and (\d+), corner (\d+)$", done.output, re.MULTILINE)
        self.assertIsNotNone(found, done.output)
        left, right, before, after, corner = map(int, found.groups())
        self.assertEqual(left, right, found[0])
        self.assertGreaterEqual(min(left, before, after), 12, found[0])
        self.assertGreaterEqual(corner, 6, found[0])


class TestPhone27(TestPhone):
    phone = "iphone27"


class TestPad(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if why := device("ipad").missing():
            raise unittest.SkipTest(why)

    def test_the_keyboard_opens_no_window_and_tab_goes_from_control_to_control(self):
        """An iPad connects a scene of its own for the keyboard, which isn't a window that the app should fill."""
        done = run("ipad", "keys")
        self.assertEqual(done.exit, 0, done.output)
        self.assertEqual([line[2:] for line in done.output.splitlines() if line.startswith("> ")], [
            "with the keyboard: true, windows added: 0",
            "Tab: Start Muted, keyboard false",
            "Tab again: Reset Sound",
            "back: Start Muted",
            "back again: nothing, keyboard true",
        ], done.output)

    def test_a_window_that_the_program_closes_takes_its_question_along(self):
        done = run("ipad", "closing")
        self.assertEqual(done.exit, 0, done.output)
        self.assertEqual([line[2:] for line in done.output.splitlines() if line.startswith("> ")], [
            "asked: Save the changes? |  | Save, Return | Cancel cancels, windows 2",
            "the question has gone: answers [], windows 1",
        ], done.output)

    def test_a_window_behind_closes_too(self):
        """iPadOS leaves it open and says nothing until it's in front, so it comes there first."""
        done = run("ipad", "closing", "behind")
        self.assertEqual(done.exit, 0, done.output)
        self.assertEqual([line[2:] for line in done.output.splitlines() if line.startswith("> ")], [
            "asked: behind, windows 2",
            "the question has gone: answers [], windows 1",
        ], done.output)

    def test_each_window_has_one_scene_with_its_title(self):
        done = run("ipad", "windows")
        self.assertEqual(done.exit, 0, done.output)
        titles = re.search(r"^> scenes: (.*)$", done.output, re.MULTILINE)
        self.assertIsNotNone(titles, done.output)
        self.assertEqual(sorted(titles[1].split(", ")), ["Phone", "Second"])


if __name__ == "__main__":
    unittest.main()
