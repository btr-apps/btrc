"""Sound on a phone's own devices, which only plays silence: Apple's simulator on a Mac, and Google's emulator on Linux.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_audio_phones
"""

import unittest
from pathlib import Path

from tests.devices import device, run_on

PROGRAM = Path(__file__).parent / "audio_phone"


class PhoneTests(unittest.TestCase):
    def test_streams_and_files_play_on_the_phones_own_devices(self):
        for name in ("iphone", "android", "android-10"):
            with self.subTest(name):
                if why := device(name).missing():
                    self.skipTest(f"no {name} here: {why}")
                done = run_on(name, PROGRAM, timeout=120)
                self.assertEqual(done.exit, 0, done.output)
                self.assertRegex(done.output, r"(?m)^ended 1 times at 5 s, \d+ gaps, ''$", done.output)
                self.assertTrue(done.output.endswith("main returns while it plays\n"), done.output)

    def test_two_hosts_a_call_pulled_headphones_and_a_new_audio_server_on_an_iphone(self):
        if why := device("iphone").missing():
            self.skipTest(f"no iphone here: {why}")
        done = run_on("iphone", Path(__file__).parent / "audio_session", timeout=120)
        running = "AudioStreamState.Running true ''"
        self.assertEqual((done.exit, done.output.splitlines()), (0, [
            "true AVAudioSessionCategoryAmbient", "AVAudioSessionCategoryPlayback", "true AudioStreamState.Running",
            "AudioStreamState.Interrupted true '', AudioStreamState.Interrupted true ''",
            f"AudioStreamState.Stopped false '', {running}", f"AudioStreamState.Stopped false '', {running}",
            f"{running}, {running}", "main returns while it plays"]))


if __name__ == "__main__":
    unittest.main()
