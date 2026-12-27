"""Sound on a phone's own devices: Apple's simulator on a Mac, and Google's emulator on Linux. It plays only silence, and of what a
microphone hears it keeps nothing.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_audio_phones
"""

import shutil
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path

from tests.devices import device, run_on
from tests.devices.iphone import xcrun

PROGRAM, AWAY = Path(__file__).parent / "audio_phone", Path(__file__).parent / "audio_iphone_away"


class Person(threading.Thread):
    """Opens the settings when the app has written AWAY, and goes back to the app after some seconds."""

    def __init__(self, phone, said: Path):
        super().__init__(daemon=True)
        self.phone, self.said, self.is_over = phone, said, threading.Event()

    def run(self):
        while not (self.said.exists() and "AWAY" in self.said.read_text()):
            if self.is_over.wait(0.2):
                return
        xcrun("simctl", "launch", self.phone.known, "com.apple.Preferences")
        time.sleep(8)
        xcrun("simctl", "launch", self.phone.known, "btrc.audioaway")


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

    def check_away(self, plays_on: bool) -> list[str]:
        """What the app writes that a person puts away while its song plays."""
        phone = device("iphone")
        if why := phone.missing():
            self.skipTest(f"no iphone here: {why}")
        with tempfile.TemporaryDirectory(prefix="btrc-audio-") as held:
            folder = Path(held).resolve()
            with wave.open(str(folder / "song.wav"), "wb") as file:
                file.setparams((1, 2, 8000, 0, "NONE", ""))
                file.writeframes(bytes(2 * 8000 * 120))
            app = shutil.copytree(AWAY, folder / "app")
            if not plays_on:
                (app / "btrc.toml").write_text((app / "btrc.toml").read_text().replace("background-sound = true\n", ""))
            person = Person(phone, folder / "said")
            person.start()
            try:
                done = run_on("iphone", app, [folder, "plays on" if plays_on else "waits"], timeout=240, files=[folder / "song.wav"])
            finally:
                person.is_over.set()
                person.join()
            said = (folder / "said").read_text() if (folder / "said").exists() else ""
        self.assertEqual(done.exit, 0, f"{done.output}\n{said}")
        return said.splitlines()

    def test_a_music_app_plays_on_while_a_person_puts_it_away_on_an_iphone(self):
        plays = "true AudioStreamState.Running ''"
        self.assertEqual(self.check_away(True), ["AWAY", f"away: {plays}, goes on: true", f"back: {plays}"])

    def test_the_sound_of_another_app_waits_until_a_person_comes_back_on_an_iphone(self):
        self.assertEqual(self.check_away(False), [
            "AWAY", "away: true AudioStreamState.Interrupted '', goes on: false", "back: true AudioStreamState.Running ''"])


if __name__ == "__main__":
    unittest.main()
