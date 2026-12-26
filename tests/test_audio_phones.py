"""Sound on a phone's own devices: Apple's simulator on a Mac, and Google's emulator on Linux. It plays only silence, and of what a
microphone hears it keeps nothing.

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

    def test_an_app_asks_for_the_microphone_of_an_iphone(self):
        if why := device("iphone").missing():
            self.skipTest(f"no iphone here: {why}")
        no = ("MicrophoneAccess.Refused 'this program may not record: the user can allow it in the settings of the system, under privacy, "
              "microphone'\n")
        for refuses, said in ((), "MicrophoneAccess.Allowed ''\n"), (("microphone",), no):
            with self.subTest(refuses):
                done = run_on("iphone", Path(__file__).parent / "audio_session", ["ask"], refuses=refuses)
                self.assertEqual((done.exit, done.output), (0, said))

    def test_a_microphone_opens_while_a_game_plays_on_an_iphone(self):
        if why := device("iphone").missing():
            self.skipTest(f"no iphone here: {why}")
        done = run_on("iphone", Path(__file__).parent / "audio_session", ["record"], timeout=150)
        runs, heard = "true AudioStreamState.Running", "heard something: "
        said = [each for each in done.output.splitlines() if not each.startswith(heard)]
        self.assertEqual((done.exit, said), (0, [
            "true AVAudioSessionCategoryAmbient", "AVAudioSessionCategoryPlayAndRecord", f"true {runs} AVAudioSessionCategoryPlayAndRecord", runs]))
        if f"{heard}true" not in done.output:
            self.skipTest("the simulator gets only silence from this Mac: may it use the microphone?")


if __name__ == "__main__":
    unittest.main()
