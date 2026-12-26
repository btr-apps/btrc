"""An iPhone in Apple's simulator, on a Mac with Xcode. The device is one of its own, `btrc-devices-iphone`. It takes a
gigabyte or more, so everyone who needs a simulator shares this one.

Its programs are processes of this Mac, so their folder is an ordinary one. A program that uses UIKit is installed and
launched as an app, one at a time, because only one is on the screen.
"""

from __future__ import annotations

import contextlib
import functools
import json
import os
import plistlib
import re
import select
import shutil
import signal
import subprocess
import sys
import uuid
from pathlib import Path

from . import HOME, Device, Streams, alone, through, wait

NAME, MODEL = "btrc-devices-iphone", "com.apple.CoreSimulator.SimDeviceType.iPhone-17e"
OLDEST = "17.0"  # the version of iOS that spec/targets/ios.btrd is for
NOTE_EXITSTATUS = 0x04000000  # of sys/event.h: a program that this one didn't start tells its exit status too
# Runs in the program before its `main`. It goes to the program's folder, and for an app it also takes the file for the
# output and waits until the exit status is watched. The program's own children get nothing of it. It's in C because simctl
# can't name the folder, and because btrc has no function yet that runs when a library is loaded.
ENTER = """#include <fcntl.h>
#include <stdlib.h>
#include <unistd.h>
__attribute__((constructor)) static void enter(void) {
    const char *room = getenv("BTRC_ROOM"), *output = getenv("BTRC_OUTPUT"), *go = getenv("BTRC_GO");
    if (room == NULL || chdir(room) != 0) {
        return;
    }
    if (output != NULL && go != NULL) {
        int file = open(output, O_WRONLY | O_CREAT | O_APPEND, 0644);
        (void)dup2(file, 1);
        (void)dup2(file, 2);
        (void)close(file);
        while (access(go, F_OK) != 0) {
            usleep(1000);
        }
    }
    (void)unsetenv("BTRC_ROOM");
    (void)unsetenv("BTRC_OUTPUT");
    (void)unsetenv("BTRC_GO");
    (void)unsetenv("DYLD_INSERT_LIBRARIES");
}
"""


def environment(**more: str) -> dict[str, str]:
    """Nix's development shell names an SDK of its own, which has no simulator."""
    return {name: value for name, value in os.environ.items() if name not in ("SDKROOT", "DEVELOPER_DIR")} | more


def xcrun(*words, check: bool = True, **more: str) -> str:
    done = subprocess.run(["/usr/bin/xcrun", *map(str, words)], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                          env=environment(**more))
    if check and done.returncode:
        raise RuntimeError(f"xcrun {' '.join(map(str, words[:3]))} failed: {done.stderr.strip()}")
    return done.stdout.strip()


@functools.cache
def clang() -> list[str]:
    sdk = ("--sdk", "iphonesimulator")
    return [xcrun(*sdk, "--find", "clang"), "-isysroot", xcrun(*sdk, "--show-sdk-path"), "-target",
            f"arm64-apple-ios{OLDEST}-simulator"]


def found() -> dict:
    """What the simulator knows about the device, or nothing before its first use."""
    every = json.loads(xcrun("simctl", "list", "devices", "--json"))["devices"]
    return next((each for devices in every.values() for each in devices if each["name"] == NAME and each["isAvailable"]), {})


class Simulator(Device):
    target, shares_files = "ios", True
    lacks = {"ChildProcesses": "iOS lets no app start another program"}

    def missing(self) -> str:
        if sys.platform != "darwin":
            return "Apple's simulator runs only on a Mac"
        if not os.path.exists("/usr/bin/xcrun") or not xcrun("--sdk", "iphonesimulator", "--show-sdk-path", check=False):
            return "it needs Xcode with the SDK of the simulator"
        runtimes = json.loads(xcrun("simctl", "list", "runtimes", "--json"))["runtimes"]
        if not any(each["isAvailable"] and each["platform"] == "iOS" for each in runtimes):
            return "Xcode has no iOS for the simulator: xcodebuild -downloadPlatform iOS"
        return "" if found() else f"the simulator has no {NAME}, and a run never makes one: xcrun simctl create {NAME} '{MODEL}'"

    def compiler(self) -> tuple[list[str], Path | None]:
        return clang(), Path(clang()[2])

    def running(self) -> bool:
        return found().get("state") == "Booted"

    # The device is everyone's, and macOS and the apps on this Mac ask its owner again about each new one. So nothing here
    # creates, erases, deletes or shuts down a device.
    def start(self) -> None:
        xcrun("simctl", "bootstatus", found()["udid"], "-b")

    def stop(self) -> None:
        raise RuntimeError(f"{NAME} stays on, because everyone uses it")

    def run(self, program: Path, arguments: list[str], timeout: float, room: Path, streams: Streams, variables: dict[str, str]) -> int:
        variables = {f"SIMCTL_CHILD_{name}": value for name, value in variables.items()} | {
            "SIMCTL_CHILD_BTRC_ROOM": str(room), "SIMCTL_CHILD_DYLD_INSERT_LIBRARIES": str(self.entering())}
        if b"/UIKit.framework/UIKit" in program.read_bytes():
            with alone(HOME / "iphone/screen"):
                return self.run_app(program, arguments, timeout, room, streams, variables)
        with through(["/usr/bin/xcrun", "simctl", "spawn", NAME, program, *arguments], streams, environment(**variables)) as process:
            try:
                wait(lambda: process.poll() is not None, timeout, room, self.picture)
            except TimeoutError:  # the program isn't a child of `simctl`
                process.kill()
                subprocess.run(["/usr/bin/pkill", "-KILL", "-f", f"^{re.escape(str(program))}"], check=False)
                raise
        return process.returncode

    def run_app(self, program: Path, arguments: list[str], timeout: float, room: Path, streams: Streams, variables: dict) -> int:
        name = f"dev.btrc.test.{uuid.uuid4().hex[:12]}"
        app, output, go = room.parent / f"{program.name}.app", room.parent / "output", room.parent / "go"
        app.mkdir()
        shutil.copy2(program, app / program.name)
        (app / "Info.plist").write_bytes(plistlib.dumps({
            "CFBundleIdentifier": name, "CFBundleName": program.name, "CFBundleExecutable": program.name,
            "CFBundlePackageType": "APPL", "CFBundleVersion": "1", "CFBundleShortVersionString": "1.0",
            "CFBundleSupportedPlatforms": ["iPhoneSimulator"], "MinimumOSVersion": OLDEST, "LSRequiresIPhoneOS": True,
            "UIDeviceFamily": [1, 2], "UILaunchScreen": {},
            "UIApplicationSceneManifest": {"UIApplicationSupportsMultipleScenes": False}}))
        xcrun("simctl", "install", NAME, app)
        try:
            output.touch()
            pid = int(xcrun("simctl", "launch", "--terminate-running-process", NAME, name, *arguments, **variables,
                            SIMCTL_CHILD_BTRC_OUTPUT=str(output), SIMCTL_CHILD_BTRC_GO=str(go)).rpartition(" ")[2])
            with contextlib.closing(select.kqueue()) as queue:
                queue.control([select.kevent(pid, select.KQ_FILTER_PROC, select.KQ_EV_ADD,
                                             select.KQ_NOTE_EXIT | NOTE_EXITSTATUS)], 0)
                go.touch()
                ended = []
                try:
                    wait(lambda: ended.extend(queue.control([], 1, 0)) or bool(ended), timeout, room, self.picture)
                except TimeoutError:
                    os.kill(pid, signal.SIGKILL)
                    raise
            status = os.waitstatus_to_exitcode(ended[0].data)
            return status if status >= 0 else 128 - status
        finally:
            streams.write(output.read_bytes())
            xcrun("simctl", "uninstall", NAME, name, check=False)

    def picture(self, file: Path) -> None:
        xcrun("simctl", "io", NAME, "screenshot", "--type=png", file)

    def entering(self) -> Path:
        """The library with ENTER, which every program on the device loads first."""
        library, source = self.home / "enter.dylib", self.home / "enter.c"
        with alone(self.home / "entering"):
            if not library.exists() or not source.exists() or source.read_text() != ENTER:
                source.write_text(ENTER)
                subprocess.run([*clang(), "-dynamiclib", source, "-o", library], check=True, env=environment())
        return library


DEVICE = Simulator
