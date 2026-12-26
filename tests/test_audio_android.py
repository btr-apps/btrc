"""An app with sound on Android: another app takes the sound, the app is put away, headphones are pulled, and a person is asked for
the microphone.

It presses the buttons of Android's emulator, which only runs on Linux. From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_audio_android
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

from tests.devices import HOME, ROOT, android, device, run_on, script

APP, NAME = Path(__file__).parent / "audio_android", "btrc.audiotest"
AWAY, AWAY_NAME = Path(__file__).parent / "audio_android_away", "btrc.audioaway"
BUILD = """import json, sys
from btrc.build import build
made = build(sys.argv[1], sys.argv[2], 4, target=sys.argv[3], processor=sys.argv[4], profile=sys.argv[5])
print(json.dumps([made.executable, list(map(str, made.diagnostics)) or [made.why]]))"""
STORE = os.environ.get("BTRC_DEVICES_STORE") or HOME / "store"
adb = android.Emulator.adb


installed = threading.Event()


def without_grant(self, *words, **more):
    """The runner gives an app every permission when it installs it. An app that a killed run has left has another key."""
    if words[0] == "install":
        for name in (NAME, AWAY_NAME):
            adb(self, "uninstall", name, check=False)
    said = adb(self, *(each for each in words if each != "-g"), **more)
    if words[0] == "install":
        installed.set()
    return said


def built(package, target="", processor="", profile="", **variables) -> str:
    done = subprocess.run([sys.executable, "-B", "-c", BUILD, package, STORE, target, processor, profile], capture_output=True, text=True,
                          env={**os.environ, "PYTHONPATH": str(ROOT / "engine/python"), **variables})
    program, wrong = json.loads(done.stdout) if done.returncode == 0 else (None, [done.stderr])
    if program is None or any(wrong):
        raise RuntimeError(f"{package.name} doesn't build:\n" + "\n".join(wrong))
    return program


def packed(phone, folder: str, package: Path = APP) -> Path:
    """The APK of an app."""
    command, headers = phone.compiler()[0], HOME / "android/headers"
    program = built(package, "android", phone.processor, "app", BTRC_CC=script(phone.home / phone.cc, command), SDKROOT=str(headers))
    apk = Path(folder, "audio.apk")
    subprocess.run([built(ROOT / "tools/android-package"), "apk", package, program, "--out", apk], check=True)
    return apk


class Person(threading.Thread):
    """Does what the app says: presses a button or a media key, looks for a text or at what Android shows of the app, pulls the headphones,
    puts the app away and brings it back."""

    def __init__(self, phone, name: str = NAME):
        super().__init__(daemon=True)
        self.phone, self.name, self.isOver, self.seen = phone, name, False, []

    def shell(self, *words) -> str:
        """What the phone says to a command, or nothing if it's too busy to answer: then the next look asks again."""
        try:
            return adb(self.phone, "shell", *words, check=False, timeout=30)
        except subprocess.TimeoutExpired:
            return ""

    def run(self):
        installed.wait()  # Android 10 can hang when it's asked something while it gets the app
        done, orders = 0, {
            "HEADPHONES": "su 0 am broadcast -a android.media.AUDIO_BECOMING_NOISY", "AWAY": "input keyevent HOME",
            "DARK": "su 0 cmd uimode night yes", "BACK": f"am start -n $(cmd package resolve-activity --brief {self.name} | tail -1)"}
        while not self.isOver:
            lines = self.shell(f"su 0 cat /data/data/{self.name}/output 2> /dev/null").splitlines()
            for line in lines[done:]:
                word, _, text = line.partition(" ")
                if word in ("TAP", "SEE"):
                    self.find(text, word == "TAP")
                elif word == "KEY":  # Android 10 has the command under its older name only.
                    self.shell(f"cmd media_session dispatch {text} 2> /dev/null || media dispatch {text}")
                elif word == "LOOK":
                    self.seen.append(self.look())
                    self.shell(f"su 0 touch /data/data/{self.name}/files/looked{text}")
                elif line in orders:
                    self.shell(orders[line])
            done = max(done, len(lines))
            time.sleep(0.3)

    def look(self) -> tuple[str, str, str]:
        """Whether a service holds the app, what the system's media controls show, and whether that plays."""
        services = self.shell(f"dumpsys activity services {self.name}")
        # The app's session goes from its name to the next one's, which is indented alike.
        session = re.search(rf"(?ms)^( *)\S*btrc \S*{re.escape(self.name)}\S* .*?(?=^\1\S|\Z)", self.shell("dumpsys media_session"))
        shown = re.search(r"description=(.*)", session[0]) if session else None
        state = re.search(r"state=PlaybackState \{state=([^,]+)", session[0]) if session else None
        return ("held" if "isForeground=true" in services else "free", shown[1].strip() if shown else "", state[1] if state else "")

    def find(self, text: str, press: bool):
        end = time.monotonic() + 60
        while not self.isOver and time.monotonic() < end:
            screen = self.shell("uiautomator dump /sdcard/btrc.xml > /dev/null 2>&1; cat /sdcard/btrc.xml; rm -f /sdcard/btrc.xml")
            for node in re.findall(r"<node [^>]*>", screen):
                shown, place = re.search(r' text="([^"]*)"', node), re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', node)
                if shown and place and re.fullmatch(text, shown[1], re.IGNORECASE):
                    left, top, right, bottom = map(int, place.groups())
                    if press:
                        self.shell("input", "tap", (left + right) // 2, (top + bottom) // 2)
                    self.seen.append(shown[1])
                    return
            time.sleep(0.3)
        self.seen.append(f"no '{text}'")


class AndroidAppTests(unittest.TestCase):
    maxDiff = None

    def check(self, name: str):
        phone = device(name)
        if why := phone.missing():
            self.skipTest(f"no {name} here: {why}")
        with tempfile.TemporaryDirectory(prefix="btrc-audio-") as folder, mock.patch.object(android.Emulator, "adb", without_grant):
            apk = packed(phone, folder)
            installed.clear()
            colors = adb(phone, "shell", "cmd uimode night", check=False).rpartition(" ")[2] if phone.running() else ""
            person = Person(phone)
            person.start()
            try:
                done = run_on(name, apk, timeout=600)
            finally:
                person.isOver = True
                installed.set()
                person.join()
                adb(phone, "shell", "su 0 cmd uimode night", colors or "no", check=False)
        print(done.output, person.seen, sep="\n")
        if "\ndone" not in done.output:  # which activities were in front, and when
            print(adb(phone, "shell", "logcat -d -b events -v time | grep -E ' [IW]/(wm|am_anr|am_crash|am_kill)' | tail -80", check=False))
        # The emulator's own driver of OpenGL writes there too.
        said = [each for each in done.output.splitlines() if not each.startswith("s_gl")]
        outputs = [each for each in said if each.startswith("output ")]
        self.assertEqual(outputs[0], "output Default")
        self.assertIn("output Speaker", outputs)
        self.assertIn("input Microphone", said)
        self.assertRegex(done.output, r"(?m)^late: \d+ of [1-9]\d* for music, \d+ of [1-9]\d* for an instrument$")
        paused, stopped, runs = (f"AudioStreamState.{state} ''" for state in ("Interrupted", "Stopped", "Running"))
        self.assertEqual((done.exit, [each for each in said if not each.startswith(("output ", "input ", "late: "))]), (0, [
            "0 devices before the app", "packed for many windows: false", "another app asks for the sound: 1", f"{paused}, {paused}",
            "another app asks for the sound: 1", f"{stopped}, {runs}", "AWAY", f"away: {paused}, {paused}, plays on: false", "BACK",
            f"back: {runs}, {runs}", "HEADPHONES", f"{stopped}, {runs}", "TAP Don.t allow|Deny",
            "MicrophoneAccess.Refused 'this program may not record: the user can allow it in the settings of the system, under "
            "privacy, microphone'", "SEE Records for a moment, to test btrc.", "TAP OK", "DARK", "dark, and the answer so far is ''", "TAP While using the app|Allow",
            "MicrophoneAccess.Allowed ''", "MicrophoneAccess.Allowed ''", f"records: {runs}", "done"]))

    def check_away(self, name: str):
        phone = device(name)
        if why := phone.missing():
            self.skipTest(f"no {name} here: {why}")
        with tempfile.TemporaryDirectory(prefix="btrc-audio-") as folder, mock.patch.object(android.Emulator, "adb", without_grant):
            songs = [Path(folder, f"song{number}.wav") for number in range(2)]
            for song in songs:
                with wave.open(str(song), "wb") as file:
                    file.setparams((1, 2, 8000, 0, "NONE", ""))
                    file.writeframes(bytes(2 * 8000 * 120))
            apk = packed(phone, folder, AWAY)
            installed.clear()
            person = Person(phone, AWAY_NAME)
            person.start()
            try:
                done = run_on(name, apk, timeout=600, files=songs)
            finally:
                person.isOver = True
                installed.set()
                person.join()
        print(done.output, person.seen, sep="\n")
        said = [each for each in done.output.splitlines() if not each.startswith("s_gl")]
        self.assertEqual((done.exit, said), (0, [
            "AWAY", "away: true, goes on: true ''", "LOOK 1", "KEY pause", "paused", "LOOK 2", "KEY next", "Blue in Green: true ''", "LOOK 3", "BACK",
            "back: true", "LOOK 4", "done"]))
        # Android 16 writes "PLAYING(3)", and Android 10 the number alone.
        self.assertEqual([(each[0], each[1], re.sub(r"\D", "", each[2])) for each in person.seen], [
            ("held", "So What, Miles Davis, Kind of Blue", "3"), ("free", "So What, Miles Davis, Kind of Blue", "2"),
            ("held", "Blue in Green, Miles Davis, Kind of Blue", "3"), ("free", "", "")])

    def test_an_app_on_android_16(self):
        self.check("android")

    def test_a_music_app_plays_on_while_it_is_put_away_on_android_16(self):
        self.check_away("android")

    def test_a_music_app_plays_on_while_it_is_put_away_on_android_10(self):
        self.check_away("android-10")

    def test_an_app_on_android_10(self):
        self.check("android-10")


if __name__ == "__main__":
    unittest.main()
