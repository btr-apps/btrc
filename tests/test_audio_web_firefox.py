"""The tests of sound and of MIDI in a page once more, in Firefox. Safari's driver presses with events that the page makes itself, and no browser lets a
page play for those."""

from __future__ import annotations

import unittest

from tests import real_headers, test_audio_web, test_midi_web, web_firefox


class InFirefox:
    browser = web_firefox.Firefox

    def setUp(self):
        if web_firefox.find_firefox() is None:
            real_headers.not_tested(f"{self.id()}: there is no Firefox")
            self.skipTest("there is no Firefox")
        super().setUp()


class WebAudioFirefoxTests(InFirefox, test_audio_web.WebAudioTests):
    pass


class WebAudioThreadFirefoxTests(InFirefox, test_audio_web.WebAudioThreadTests):
    pass


class MIDIFirefoxTests(InFirefox, test_midi_web.WindowTests):
    pass


class MIDIThreadFirefoxTests(InFirefox, test_midi_web.ThreadTests):
    pass


if __name__ == "__main__":
    unittest.main()
