"""An app of a package in tests/ on Android: its APK, and a person who uses it together with the windows of the system."""

import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from xml.etree import ElementTree

from tests.devices import HOME, ROOT, script

BUILD = """import json, sys
from btrc.build import build
made = build(sys.argv[1], sys.argv[2], 16, target=sys.argv[3], processor=sys.argv[4], profile=sys.argv[5])
print(json.dumps([made.executable, list(map(str, made.diagnostics)) or [made.why]]))"""
STORE = os.environ.get("BTRC_DEVICES_STORE") or HOME / "store"
SEEN = "/data/local/tmp/btrc-seen.xml"


def built(package: Path, target: str = "", processor: str = "", profile: str = "", **variables: str) -> str:
    done = subprocess.run([sys.executable, "-B", "-c", BUILD, package, STORE, target, processor, profile],
                          capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(ROOT / "engine/python"), **variables})
    program, wrong = json.loads(done.stdout) if done.returncode == 0 else (None, [done.stderr])
    if program is None or any(wrong):
        raise RuntimeError(f"{package.name} doesn't build:\n" + "\n".join(wrong))
    return program


def packed(phone, package: Path, folder: str) -> Path:
    """The APK of the app in `package`, for the emulator `phone`."""
    phone.home.mkdir(parents=True, exist_ok=True)
    command, headers = phone.compiler()
    program = built(package, "android", phone.processor, "app", BTRC_CC=script(phone.home / phone.cc, command), SDKROOT=str(headers))
    apk = Path(folder, f"{package.name}.apk")
    subprocess.run([built(ROOT / "tools/android-package"), "apk", package, program, "--out", apk], check=True)
    return apk


class Person(threading.Thread):
    """Waits until the app `name` runs, and then does the steps: each is a pattern for the whole text of what to look for, and whether
    to tap it, or a command of the phone to run when it's there, with {0} and {1} for the middle of it. At the end the app is left with the key for back."""

    def __init__(self, phone, name: str, steps: list[tuple[str, bool | str]]):
        super().__init__(daemon=True)
        self.phone, self.name, self.steps, self.missed = phone, name, steps, ""

    def shell(self, *words: str) -> str:
        """What the phone says, or nothing if it's too busy to answer."""
        try:
            return self.phone.adb("shell", *words, check=False, timeout=30)
        except subprocess.TimeoutExpired:
            return ""

    def place(self, pattern: str, seconds: float = 60) -> tuple[int, int] | None:
        """The middle of what has the text or the name `pattern`, once it's there."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            seen = self.shell(f"rm -f {SEEN}; uiautomator dump {SEEN} > /dev/null; cat {SEEN}")
            nodes = ElementTree.fromstring(seen).iter("node") if seen.startswith("<?xml") else ()
            for node in nodes:
                if re.fullmatch(pattern, node.get("text", "")) or re.fullmatch(pattern, node.get("content-desc", "")):
                    left, top, right, bottom = map(int, re.findall(r"\d+", node.get("bounds", "")))
                    return (left + right) // 2, (top + bottom) // 2
            time.sleep(0.5)
        return None

    def run(self) -> None:
        while not self.shell("pidof", self.name):
            time.sleep(1)
        for pattern, taps in self.steps:
            if (place := self.place(pattern)) is None:
                self.missed = pattern
                break
            if taps:
                self.shell((taps if isinstance(taps, str) else "input tap {0} {1}").format(*place))
        self.shell("am", "force-stop", self.name) if self.missed else self.shell("input", "keyevent", "BACK")
