"""An Android phone in Google's emulator, on a Linux machine with KVM: `android` has Android 16, `android-10` Android 10,
the oldest one that btrc is tested on. The emulator, its systems, `adb` and the NDK come from the Nix store. The phone, its
files and its `adb` are ones of their own in `HOME/android`, away from those of the person who uses the machine.

A plain program runs in adb's shell. A package whose build folder has an APK is installed and started as an app, one at a
time, because only one is on the screen.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

from . import HOME, Device

STORE = Path("/nix/store")
SDK = "libexec/android-sdk"
PHONES = {"android": (36, 5600), "android-10": (29, 5602)}  # the API level of each, and the port of its emulator
API = 28  # the oldest version that programs are built for, which is the first with `aligned_alloc` and `posix_spawn`
# Runs `../program` with the arguments, and meanwhile puts a picture of the screen in place of each .png file that is
# empty at two looks. {0} is the folder and {1} the command.
RUN = """cd {0}/room || exit 125
look() {{ find . -name '*.png' -size 0; }}
while sleep 0.05; do for each in $before; do
    [ -f "$each" ] && [ ! -s "$each" ] && screencap -p "$each.new" && mv "$each.new" "$each"
done; before=$(look); done > /dev/null 2>&1 < /dev/null &
looking=$!
{1} 2>&1 < /dev/null
status=$?
kill $looking 2> /dev/null
exit $status"""


def newest(pattern: str) -> Path | None:
    return next(iter(sorted(STORE.glob(pattern), reverse=True)), None)


class Emulator(Device):
    target, processor = "android", "x86_64"

    def __init__(self, name: str):
        super().__init__(name)
        self.level, self.port = PHONES[name]
        self.home, self.sdk = HOME / "android", HOME / "android/sdk"
        # The folders of an SDK, as the emulator looks for them, each from its own package.
        system = f"system-images/android-{self.level}/google_apis/x86_64"
        self.parts = {"emulator": newest(f"*-android-sdk-emulator-*/{SDK}/emulator"),
                      "platform-tools": newest(f"*-android-sdk-platform-tools-*/{SDK}/platform-tools"),
                      system: newest(f"*-android-sdk-system-image-{self.level}-google_apis-x86_64*/{SDK}/{system}"),
                      "ndk": newest(f"*-android-sdk-ndk-*/{SDK}/ndk/*/toolchains/llvm/prebuilt/*")}
        # `adb` has a server of its own, and so no phone that is plugged into this computer.
        self.variables = {**os.environ, "ANDROID_HOME": str(self.sdk), "ANDROID_SDK_ROOT": str(self.sdk), "HOME": str(self.home),
                          "ANDROID_USER_HOME": str(self.home), "ANDROID_AVD_HOME": str(self.home / "avd"),
                          "ANDROID_ADB_SERVER_PORT": "5641"}

    def missing(self) -> str:
        if sys.platform != "linux" or not os.access("/dev/kvm", os.R_OK | os.W_OK):
            return "the emulator needs Linux with /dev/kvm"
        return ", ".join(f"the Nix store has no {name} of Android's SDK" for name, path in self.parts.items() if path is None)

    def compiler(self) -> tuple[list[str], Path | None]:
        ndk = self.parts["ndk"]
        return [str(ndk / "bin/clang"), f"--target={self.processor}-linux-android{API}", "-D_GNU_SOURCE"], ndk / "sysroot"

    def adb(self, *words, check: bool = True, timeout: float = 120) -> str:
        done = subprocess.run([self.parts["platform-tools"] / "adb", "-s", f"emulator-{self.port}", *map(str, words)], env=self.variables,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=timeout)
        if check and done.returncode:
            raise RuntimeError(f"adb {' '.join(map(str, words[:3]))} failed: {done.stderr.strip() or done.stdout.strip()}")
        return done.stdout.strip()

    def running(self) -> bool:
        return self.adb("shell", "getprop", "sys.boot_completed", check=False) == "1"

    def start(self) -> None:
        phone = self.home / "avd" / f"{self.name}.avd"
        phone.mkdir(parents=True, exist_ok=True)
        for name, path in self.parts.items():
            (self.sdk / name).parent.mkdir(parents=True, exist_ok=True)
            (self.sdk / name).unlink(missing_ok=True)
            (self.sdk / name).symlink_to(path)
        phone.with_suffix(".ini").write_text(f"path={phone}\ntarget=android-{self.level}\n")
        (phone / "config.ini").write_text("".join(f"{key}={value}\n" for key, value in {
            "AvdId": self.name, "abi.type": "x86_64", "hw.cpu.arch": "x86_64", "hw.cpu.ncore": 4, "hw.ramSize": 3072,
            "hw.lcd.width": 1080, "hw.lcd.height": 2400, "hw.lcd.density": 420, "hw.keyboard": "yes", "hw.gpu.enabled": "yes",
            "disk.dataPartition.size": "4G", "tag.id": "google_apis", "target": f"android-{self.level}",
            "image.sysdir.1": f"system-images/android-{self.level}/google_apis/x86_64/"}.items()))
        with (self.home / f"{self.name}.log").open("w") as log:
            emulator = subprocess.Popen(
                [self.sdk / "emulator/emulator", "-avd", self.name, "-port", str(self.port), "-no-window", "-no-audio", "-no-boot-anim",
                 "-no-snapshot", "-no-metrics", "-gpu", "swiftshader_indirect", "-camera-back", "none", "-camera-front", "none"],
                env=self.variables, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
        end = time.monotonic() + 600
        while not self.running():
            if emulator.poll() is not None or time.monotonic() > end:
                raise RuntimeError(f"Android's emulator didn't start: {self.home / f'{self.name}.log'} says why")
            time.sleep(1)
        emulator.returncode = 0  # it goes on when this process ends, and Python needn't warn of that
        # Nothing moves on its own in a picture, and the screen stays on.
        for setting in ("window_animation_scale", "transition_animation_scale", "animator_duration_scale"):
            self.adb("shell", "settings", "put", "global", setting, 0)
        self.adb("shell", "svc power stayon true; wm dismiss-keyguard")

    def stop(self) -> None:
        self.adb("emu", "kill")

    def run(self, program: Path, arguments: list[str], timeout: float, room: Path) -> tuple[int, str]:
        there, output = f"/data/local/tmp/btrc-{uuid.uuid4().hex[:12]}", room.parent / "output"
        shutil.copy2(program, room.parent / "program")
        self.adb("shell", "mkdir", "-p", f"{there}/room")  # `adb push` makes no folder that is empty
        try:
            self.adb("push", room.parent / "program", room, there)
            command = RUN.format(there, shlex.join([f"{there}/program", *arguments]))
            with output.open("wb") as file:
                done = subprocess.run([self.parts["platform-tools"] / "adb", "-s", f"emulator-{self.port}", "shell", command], env=self.variables,
                                      stdin=subprocess.DEVNULL, stdout=file, stderr=subprocess.STDOUT, timeout=timeout)
            shutil.rmtree(room)
            room.mkdir()
            self.adb("pull", f"{there}/room/.", room)
            return done.returncode, text(output)
        except subprocess.TimeoutExpired:
            self.adb("shell", f"pkill -KILL -f {there}", check=False)
            raise TimeoutError(f"it ran longer than {timeout:g} s. It wrote:\n{text(output)}") from None
        finally:
            self.adb("shell", "rm", "-rf", there)


def text(file: Path) -> str:
    # The device's shell says in a line of its own that a signal ended the program, which the exit status says too.
    return re.sub(r"(?m)^(Aborted|Segmentation fault|Killed|Terminated|Bus error|Illegal instruction)( \(core dumped\))? *\n\Z", "",
                  file.read_bytes().decode(errors="replace"))


DEVICE = Emulator
