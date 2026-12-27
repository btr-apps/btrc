"""One app on Android 16 and 10 in Google's emulator: what its controls, its undo and its list do when a person uses them, what stays
when Android makes its activity anew, and the files that a person saves and opens.

The emulator only runs on Linux with KVM. From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_ui_android
"""

import re
import tempfile
import unittest
from pathlib import Path

from tests.android_app import Person, packed
from tests.devices import device, run_on

APP, NAME = Path(__file__).parent / "ui_android", "btrc.uitest"
ROWS = 100_000
FILE = "btrc-ui-test.txt"
# What Library.Testing.UI.QuestionCheck wants.
ANSWERS = "Don't Save 0, Cancel 1, Save 2"


class OnAndroid:
    name = ""

    @classmethod
    def setUpClass(cls):
        cls.phone = device(cls.name)
        if why := cls.phone.missing():
            raise unittest.SkipTest(why)
        cls.folder = tempfile.TemporaryDirectory(prefix="btrc-ui-android-")
        cls.addClassCleanup(cls.folder.cleanup)
        cls.apk = packed(cls.phone, APP, cls.folder.name)
        cls.done = run_on(cls.name, cls.apk, ["controls", ROWS], timeout=180)
        said = [line[2:].partition(": ") for line in cls.done.output.splitlines() if line.startswith("> ")]
        cls.said = {step: words for step, _, words in said}

    def test_each_thing_that_a_person_does_is_one_step_to_undo(self):
        self.assertEqual({step: words for step, words in self.said.items() if "steps" in words}, {
            "switch": "0 80% true Studio, 1 steps, knob 80%",
            "slider": "0 30% true Studio, 2 steps, knob 30%",
            "picker": "1 30% true Studio, 3 steps, knob 30%",
            # The word is four edits of the keyboard, and undo takes all of them back at once.
            "word": "1 30% true Studio Two, 3 steps, knob 30%",
            "return, keyboard false": "1 30% true Studio Two, 4 steps, knob 30%",
            "button": "1 80% false Studio Two, 5 steps, knob 80%",
            "another activity": "1 80% false Studio Two, 5 steps, knob 80%",
            "undo of both": "1 30% true Studio, 3 steps, knob 30%",
        }, self.done.output)
        self.assertEqual(self.said.get("keyboard"), "true for 'Name'", self.done.output)

    def test_talkback_reads_from_the_top_to_the_bottom(self):
        self.assertEqual(self.said.get("order"), "Controls, Output Device, Speakers, Volume, Name, Studio, Start Muted, Reset Sound, Row 1, Row 2, Row 3, Row 4",
                         self.done.output)

    def test_a_long_list_has_only_the_rows_in_the_window(self):
        rows = r"Row (\d+) to Row (\d+), only those in the window, the last is (\d+) of (\d+)"
        seen = {step: re.fullmatch(rows, self.said.get(step, "")) for step in ("list", "middle", "end", "1 selected")}
        self.assertTrue(all(seen.values()), self.done.output)
        self.assertEqual(seen["list"][1], "1")
        self.assertTrue(int(seen["middle"][1]) <= ROWS // 2 <= int(seen["middle"][2]), self.done.output)
        # TalkBack hears the same, and in the activity that Android has made anew the list is where it was.
        for step in seen.values():
            self.assertEqual((step[2], step[4]), (step[3], str(ROWS)), self.done.output)
        self.assertEqual((seen["end"][2], seen["1 selected"][2]), (str(ROWS), str(ROWS)), self.done.output)

    def test_a_row_that_comes_into_view_asks_for_no_memory(self):
        done = run_on(self.name, self.apk, ["count", ROWS], timeout=180)
        counted = {part: (int(rows), int(own)) for part, rows, own in
                   re.findall(r"> (\w+): (\d+) rows, (\d+) allocations, \d+ objects of Java", done.output)}
        self.assertEqual(list(counted), ["steps", "bar", "rest", "throw"], done.output)
        self.assertGreater(min(rows for part, (rows, _) in counted.items() if part != "rest"), 50, done.output)
        self.assertEqual(counted["steps"][1], 0, done.output)
        self.assertLess(counted["bar"][1], counted["bar"][0] // 100, done.output)
        self.assertLess(counted["throw"][1] - counted["rest"][1], counted["throw"][0] // 10, done.output)

    def test_a_label_is_as_high_as_its_text(self):
        done = run_on(self.name, self.apk, ["texts"], timeout=120)
        seen = [tuple(map(int, each)) for each in re.findall(r"> (\d+) lines: (\d+) of (\d+)", done.output)]
        self.assertEqual([lines for lines, *_ in seen[:5]], [1, 2, 3, 10, 2], done.output)
        self.assertEqual(len(seen), 12, done.output)
        for lines, view, text in seen:
            self.assertLessEqual(abs(view - text), 1, (lines, done.output))

    def test_a_finger_finds_what_a_person_sees(self):
        scale = "settings put global animator_duration_scale "
        self.phone.adb("shell", scale + "1")
        self.addCleanup(self.phone.adb, "shell", scale + "0", check=False)
        done = run_on(self.name, self.apk, ["touches"], timeout=180)
        self.assertEqual([line[2:] for line in done.output.splitlines() if line.startswith("> ")], [
            "cover: fades", "behind: pressed",
            "sheet: open, its list is at the top", "a pull up: open, its list has scrolled",
            "a pull down: open, its list is at the top", "a pull down at the top: closed",
            "spoken: Touches, Behind, Open, Gain" + self.gain[0] + ", Expand Upper, Upper", "slider: Gain" + self.gain[1],
            "branch: opened, 1 open", "branch: closed, 0 open",
        ], done.output)

    def test_a_question_is_answered_in_the_dialog_of_the_system(self):
        self.addCleanup(self.phone.adb, "shell", "su 0 cmd uimode night no", check=False)
        press, asked = "input keyevent ", ("Clear Songs", True)
        person = Person(self.phone, NAME, [
            # Neither Return nor what leaves the question destroys the songs. After a touch Android only marks a button with the first key.
            asked, ("All songs go.", press + "ENTER ENTER"), ("nothing yet", False),
            asked, ("All songs go.", press + "ESCAPE"), ("nothing yet", False),
            asked, ("All songs go.", press + "BACK"), ("nothing yet", False),
            asked, ("(?i)cancel", True), ("nothing yet", False),
            # Android makes the activity anew for the dark theme, and the question is still there. Android 10 lets only root choose that.
            asked, ("All songs go.", "su 0 cmd uimode night yes; sleep 3"), ("All songs go.", False), ("(?i)clear songs", True), ("cleared", False),
            ("Send Songs", True), (r"Send Songs\?", press + "ENTER ENTER"), ("sent", False),
            ("Save Songs", True), ("the disk is full", False), ("OK", True), ("sent", False),
            *[step for answer in ("Don't Save", "Cancel", "Save") for step in (("Leave Songs", True), (f"(?i){answer}", True))],
            ("Leave Songs", True), (ANSWERS, False)])
        person.start()
        done = run_on(self.name, self.apk, ["questions"], timeout=300)
        self.assertEqual((person.missed, done.exit), ("", 0), done.output)
        self.assertEqual(re.findall(r"^> (.*)", done.output, re.MULTILINE), ["cleared", "sent", ANSWERS], done.output)

    def test_a_driver_that_answers_first_closes_the_dialog(self):
        done = run_on(self.name, self.apk, ["driver"], timeout=120)
        self.assertEqual(re.findall(r"^> (.*)", done.output, re.MULTILINE), ["driver: 1 answers, the first is 1"], done.output)

    def test_going_back_closes_the_dialog_and_not_the_app(self):
        # A person holds the key for a moment, in which the app shows some frames.
        person = Person(self.phone, NAME, [("Go back", f"input keyevent {self.held} BACK"), ("Still here", False)])
        person.start()
        done = run_on(self.name, self.apk, ["back"], timeout=180)
        self.assertEqual((person.missed, done.exit), ("", 0), done.output)

    def test_keys_that_come_at_once_find_their_fields(self):
        done = run_on(self.name, self.apk, ["keys"], timeout=120)
        self.assertEqual(re.findall(r"^> (.*)", done.output, re.MULTILINE), [
            "keys: 'onea' and 'twob'",
            # An arrow is a hundredth, and a page is a tenth.
            "slider: 62", "button: pressed at 51", "button: pressed at 52"], done.output)

    def test_the_title_is_large_until_a_person_scrolls(self):
        done = run_on(self.name, self.apk, ["title"], timeout=120)
        self.assertEqual(re.findall(r"^> (.*)", done.output, re.MULTILINE), [
            # The large title and the one in the bar, of which a person sees only one.
            "at rest: 'Songs' 1 and 0, the first row begins below it, Songs is read first",
            "scrolled: 'Songs' 0 and 1, the first row begins behind it, Songs is read first",
            "renamed: 'Albums' 0 and 1, the first row begins behind it, Albums is read first",
            "back at the top: 'Albums' 1 and 0, the first row begins below it, Albums is read first"], done.output)

    def test_two_fingers_and_held_keys_do_more_than_one_finger(self):
        done = run_on(self.name, self.apk, ["pointers"], timeout=120)
        self.assertEqual(re.findall(r"^> (.*)", done.output, re.MULTILINE), [
            "one finger: the curve is higher", "a second finger: the curve is as it was", "two fingers: 2 times as large, around 150, 150",
            "with Shift: 3 selected", "with Control: 2 selected", "shortcut: ran"], done.output)

    def test_a_stylus_does_what_a_finger_does(self):
        person = Person(self.phone, NAME, [
            ("Tones", "input stylus swipe {0} {1} {0} $(({1} - 100))"), ("Higher", False), ("(?i)press", "input stylus tap {0} {1}"), ("Pressed", False)])
        person.start()
        done = run_on(self.name, self.apk, ["stylus"], timeout=180)
        self.assertEqual((person.missed, done.exit), ("", 0), done.output)

    def test_the_app_reads_the_files_that_it_brings(self):
        done = run_on(self.name, self.apk, ["brought"], timeout=120)
        has = "the app brings no such file. It has files/empty.txt, files/inner/two.txt, files/one.txt"
        self.assertEqual(sorted(line[2:] for line in done.output.splitlines() if line.startswith("> ")), sorted([
            "files/one.txt: 8 bytes 'one file'", "files/empty.txt: 0 bytes ''", "files/inner/two.txt: 18 bytes 'a file in a folder'",
            f"App.file 'files/none.txt': {has}", f"App.file 'files/inner': {has}", "in pieces: one| fi|le",
        ]), done.output)

    def test_mobile_craft_controls_and_ergonomics(self):
        done = run_on(self.name, self.apk, ["craft"], timeout=120)
        self.assertEqual((re.findall(r"^> (.*)", done.output, re.MULTILINE), done.exit), ([
            "sizes: icon true, tabs true, fields true",
            "actions: pinged 1, tab 1, notice true",
        ], 0), done.output)

    def test_it_ends_without_an_error(self):
        self.assertEqual(self.done.exit, 0, self.done.output)

    def test_a_broken_contract_is_a_crash(self):
        done = run_on(self.name, self.apk, ["contract"], timeout=120)
        self.assertEqual(done.exit, 134, done.output)
        self.assertNotIn("> ", done.output)

    def test_a_person_saves_a_file_and_opens_it(self):
        clean = ("shell", f"rm -f /sdcard/Download/{FILE.partition('.')[0]}*")
        self.phone.adb(*clean, check=False)
        self.addCleanup(self.phone.adb, *clean, check=False)
        person = Person(self.phone, NAME, [
            ("Save File", True), ("(?i)save", True), (r"saved .*", False), ("Open File", True), (re.escape(FILE), True), (r"opened .*", False)])
        person.start()
        done = run_on(self.name, self.apk, ["files"], timeout=300)
        self.assertEqual((person.missed, done.exit), ("", 0), done.output)
        # Just after the writing, Android's own list still says that the file has no bytes. So the app hears how many were written.
        self.assertIn(f"> saved {FILE}, 8 bytes\n", done.output)
        self.assertIn("> read 'La la la'\n", done.output)
        self.assertIn(f"> opened {FILE}, 8 bytes, kept true\n", done.output)


class TestLook(unittest.TestCase):
    def test_the_look_of_a_window(self):
        with tempfile.TemporaryDirectory(prefix="btrc-look-android-") as folder:
            for name in ("android", "android-10"):
                with self.subTest(name):
                    phone = device(name)
                    if why := phone.missing():
                        self.skipTest(why)
                    done = run_on(name, packed(phone, APP.parent / "android_look", folder), timeout=180)
                    said = re.findall(r"^(?:step \d+: .*|\d+ of \d+ steps)", done.output, re.MULTILINE)
                    self.assertEqual((said, done.exit), (["20 of 20 steps"], 0), done.output)


class TestAndroid16(OnAndroid, unittest.TestCase):
    name = "android"
    held = "--duration 300"
    gain = ("", ": -6 dB")  # what TalkBack hears of a slider behind its name, and beside it


class TestAndroid10(OnAndroid, unittest.TestCase):
    name = "android-10"
    held = ""  # it can't hold one
    gain = (", -6 dB", ", -6 dB")  # it has no words of its own for a value


if __name__ == "__main__":
    unittest.main()
