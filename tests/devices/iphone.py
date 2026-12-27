"""Two iPhones and an iPad in Apple's simulator, on a Mac with Xcode. Each takes a gigabyte or more, so everyone who needs one
shares these three.

Its programs are processes of this Mac, so their folder is an ordinary one. A program that uses UIKit is installed and
launched as an app, one at a time, because only one is on the screen. `tools/apple-app` makes the app, and one that it has made runs as it is.
While a test has an app on the screen, its other programs are plain ones, also btrc-drive, which uses UIKit but shows nothing: launched
as an app it would send the one that it drives to the background.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import os
import plistlib
import select
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

from . import ROOT, Device, Streams, Unsettled, alone, app_of, end_each, made, preparing, taken, through, wait

PHONE, KIND = "btrc-devices-iphone", "com.apple.CoreSimulator.SimDeviceType"
MODELS = {  # `iphone` has iOS 26 and `iphone27` has iOS 27, which draws some controls in another way
    "iphone": (PHONE, f"{KIND}.iPhone-17e"), "iphone27": ("btrc-step3-iphone27", f"{KIND}.iPhone-18-Pro"),
    "ipad": ("btrc-step3-ipad", f"{KIND}.iPad-Pro-11-inch-M5-12GB")}
OLDEST = "17.0"  # the version of iOS that spec/targets/ios.btrd is for
NOTE_EXITSTATUS = 0x04000000  # of sys/event.h: a program that this one didn't start tells its exit status too
# Runs in the program before its `main`. It goes to the program's folder, and for an app it also takes the file for the
# output and waits until the exit status is watched. The program's own children get nothing of it. It's in C because simctl
# can't name the folder, and because btrc has no function yet that runs when a library is loaded.
ENTER = """#include <fcntl.h>
#include <stdlib.h>
#include <unistd.h>
__attribute__((constructor)) static void enter(void) {
    const char *room = getenv("BTRC_ROOM"), *output = getenv("BTRC_OUTPUT"), *go = getenv("BTRC_GO"), *temporary = getenv("BTRC_TMPDIR");
    const char *errors = getenv("BTRC_ERRORS");
    if (room == NULL || chdir(room) != 0) {
        return;
    }
    if (output != NULL && errors != NULL && go != NULL) {
        int file = open(output, O_WRONLY | O_CREAT | O_APPEND, 0644);
        int other = open(errors, O_WRONLY | O_CREAT | O_APPEND, 0644); // the same one for a test that wants the lines in their order
        (void)dup2(file, 1);
        (void)dup2(other, 2);
        (void)close(file);
        (void)close(other);
        while (access(go, F_OK) != 0) {
            if (access(output, F_OK) != 0) { // the folder of both is gone, and so is whoever started this
                _exit(1);
            }
            usleep(1000);
        }
    }
    if (temporary != NULL) { // iOS gives an app a folder of its own, whose name is too long for that of a socket
        (void)setenv("TMPDIR", temporary, 1);
    }
    (void)unsetenv("BTRC_TMPDIR");
    (void)unsetenv("BTRC_ROOM");
    (void)unsetenv("BTRC_OUTPUT");
    (void)unsetenv("BTRC_ERRORS");
    (void)unsetenv("BTRC_GO");
    (void)unsetenv("DYLD_INSERT_LIBRARIES");
}
"""


# What an app may do is in its signature on a device. The simulator reads it from this section of the program, and without a name there
# the app has no Keychain.
RIGHTS = """<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict><key>application-identifier</key><string>btrc.tests</string></dict></plist>
"""


def environment(**more: str) -> dict[str, str]:
    """Nix's development shell names an SDK of its own, which has no simulator."""
    return {name: value for name, value in os.environ.items() if name not in ("SDKROOT", "DEVELOPER_DIR")} | more


def xcrun(*words, check: bool = True, limit: float | None = None, **more: str) -> str:
    done = subprocess.run(["/usr/bin/xcrun", *map(str, words)], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                          env=environment(**more), timeout=limit)
    if check and done.returncode:
        raise RuntimeError(f"xcrun {' '.join(map(str, words[:3]))} failed: {done.stderr.strip()}")
    return done.stdout.strip()


@functools.cache
def clang() -> list[str]:
    sdk = ("--sdk", "iphonesimulator")
    return [xcrun(*sdk, "--find", "clang"), "-isysroot", xcrun(*sdk, "--show-sdk-path"), "-target",
            f"arm64-apple-ios{OLDEST}-simulator"]


def has_windows(program: Path) -> bool:
    return b"/UIKit.framework/UIKit" in program.read_bytes()


def held_by_other(lock: Path) -> bool:
    if not lock.exists():
        return False
    with lock.open() as file:
        return not taken(file)


def packed(package: Path, program: Path, app: Path) -> Path:
    """The app `app` of a program, by what the package says about it."""
    subprocess.run([made(ROOT / "tools/apple-app"), "app", package, program, "--out", app], check=True, timeout=60)
    return app


class Simulator(Device):
    target, shares_files, says_no_to = "ios", True, ("microphone", "photos", "location")
    lacks = {"ChildProcesses": "iOS lets no app start another program"}

    def __init__(self, name: str):
        super().__init__(name)
        self.known, self.model = MODELS[name]

    def found(self) -> dict:
        """What the simulator knows about the device, or nothing when there's none."""
        every = json.loads(xcrun("simctl", "list", "devices", "--json"))["devices"]
        return next((each for devices in every.values() for each in devices if each["name"] == self.known and each["isAvailable"]), {})

    def missing(self) -> str:
        if sys.platform != "darwin":
            return "Apple's simulator runs only on a Mac"
        if not os.path.exists("/usr/bin/xcrun") or not xcrun("--sdk", "iphonesimulator", "--show-sdk-path", check=False):
            return "it needs Xcode with the SDK of the simulator"
        runtimes = json.loads(xcrun("simctl", "list", "runtimes", "--json"))["runtimes"]
        if not any(each["isAvailable"] and each["platform"] == "iOS" for each in runtimes):
            return "Xcode has no iOS for the simulator: xcodebuild -downloadPlatform iOS"
        return "" if self.found() else f"the simulator has no {self.known}, and a run never makes one: xcrun simctl create {self.known} '{self.model}'"

    def compiler(self) -> tuple[list[str], Path | None]:
        rights = self.home / f"rights-{hashlib.sha256(RIGHTS.encode()).hexdigest()[:12]}.plist"
        if not rights.exists():
            (new := rights.with_suffix(f".{os.getpid()}")).write_text(RIGHTS)
            new.replace(rights)
        section = f"-Wl,-sectcreate,__TEXT,__entitlements,{rights}"
        return [*clang(), "--start-no-unused-arguments", section, "--end-no-unused-arguments"], Path(clang()[2])

    def running(self) -> bool:
        return self.found().get("state") == "Booted"

    # The device is everyone's, and macOS and the apps on this Mac ask its owner again about each new one. So nothing here
    # creates, erases, deletes or shuts down a device.
    def start(self) -> None:
        xcrun("simctl", "bootstatus", self.found()["udid"], "-b")

    def stop(self) -> None:
        raise RuntimeError(f"{self.known} stays on, because everyone uses it")

    def built(self, package: Path, profile: str = "") -> Path:
        """A program with windows becomes an app, by what `[app]` in its btrc.toml says, and so does one that has this table."""
        if package.suffix == ".app" or not has_windows(program := super().built(package, profile)) and not app_of(package):
            return package if package.suffix == ".app" else program
        app = self.home / "apps" / hashlib.sha256(f"{package} {program}".encode()).hexdigest()[:16] / f"{program.name}.app"
        with alone(self.home / "packing"):
            app.parent.mkdir(parents=True, exist_ok=True)
            return packed(package, program, app)

    def run(self, program: Path, arguments: list[str], timeout: float, room: Path, streams: Streams, variables: dict[str, str]) -> int:
        variables = {f"SIMCTL_CHILD_{name}": value for name, value in variables.items()} | {
            "SIMCTL_CHILD_BTRC_ROOM": str(room), "SIMCTL_CHILD_DYLD_INSERT_LIBRARIES": str(self.entering())}
        # Without the runner a test has one program at a time.
        shown = Path(f"{os.environ.get('BTRC_DEVICES_STARTED', room)}.app")
        if program.suffix == ".app" or has_windows(program) and not held_by_other(shown):
            return self.run_app(program, arguments, timeout, room, streams, variables, shown)
        with through(["/usr/bin/xcrun", "simctl", "spawn", self.known, program, *arguments], streams, environment(**variables)) as process:
            try:
                wait(lambda: process.poll() is not None, timeout, room, self.picture)
            except TimeoutError:  # the program isn't a child of `simctl`
                process.kill()
                end_each(lambda words: words[:1] == [str(program)])
                raise
        return process.returncode

    def answered(self, command: str, *words, **more: str) -> str:
        """What the device does for an app through its service for `simctl`. That one can stop answering for good when this Mac has far
        too much to do. Then only the service starts again, and the device stays on."""
        try:
            return xcrun("simctl", command, *words, limit=300, **more)
        except subprocess.TimeoutExpired:
            xcrun("simctl", "spawn", self.known, "launchctl", "kickstart", "-k", "system/com.apple.CoreSimulator.bridge", check=False, limit=60)
        try:
            return xcrun("simctl", command, *words, limit=300, **more)
        except subprocess.TimeoutExpired:
            raise Unsettled(f"simctl {command} gave no answer in 5 minutes, twice") from None

    def run_app(self, program: Path, arguments: list[str], timeout: float, room: Path, streams: Streams, variables: dict, shown: Path) -> int:
        """The app holds the lock `shown` as long as it has the screen."""
        if held_by_other(shown):
            raise RuntimeError(f"another app of the same test has the screen, so {program.name} would wait for ever")
        with contextlib.ExitStack() as held:
            with preparing():
                # `room` can be any folder, also one that has nothing to do with the tests.
                beside = Path(os.path.realpath(held.enter_context(tempfile.TemporaryDirectory(prefix="btrc-app-"))))
                output, go = beside / "output", beside / "go"
                errors = output if streams.are_one() else beside / "errors"
                if program.suffix != ".app":  # a test has built it, so nobody has said how the app is called
                    (nameless := beside / "package").mkdir()
                    (nameless / "btrc.toml").write_text(f'[package]\nname = "{program.name}"\n')
                    program = packed(nameless, program, beside / f"{program.name}.app")
                name = plistlib.loads((program / "Info.plist").read_bytes())["CFBundleIdentifier"]
                if "SIMCTL_CHILD_TMPDIR" in variables:
                    variables["SIMCTL_CHILD_BTRC_TMPDIR"] = variables["SIMCTL_CHILD_TMPDIR"]
                held.enter_context(alone(self.home / "screen"))
                self.end_last()
                held.enter_context(alone(shown))
                for file in {output, errors}:
                    held.callback(lambda file=file: streams.write(file.read_bytes(), errors=file is not output) if file.exists() else None)
                self.answered("install", self.known, program)
                held.callback(xcrun, "simctl", "uninstall", self.known, name, check=False)
                for word in filter(self.asks.__contains__, self.says_no_to):  # simctl has the same names for these
                    self.answered("privacy", self.known, "revoke" if word in self.refuses else "grant", word, name)
                output.touch()
                variables |= {"SIMCTL_CHILD_BTRC_OUTPUT": str(output), "SIMCTL_CHILD_BTRC_ERRORS": str(errors), "SIMCTL_CHILD_BTRC_GO": str(go)}
                pid = int(self.answered("launch", "--terminate-running-process", self.known, name, *arguments, **variables).rpartition(" ")[2])
                (self.home / "last").write_text(str(pid))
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

    def end_last(self) -> None:
        """Ends the last app if it still runs: a test that kills its program ends only the process here. Who has the screen calls it."""
        with contextlib.suppress(FileNotFoundError, ProcessLookupError):
            pid = (self.home / "last").read_text()
            running = subprocess.run(["/bin/ps", "-p", pid, "-o", "command="], capture_output=True, text=True).stdout
            if f"/{self.found()['udid']}/data/Containers/Bundle/Application/" in running:
                os.kill(int(pid), signal.SIGKILL)

    def picture(self, file: Path) -> None:
        xcrun("simctl", "io", self.known, "screenshot", "--type=png", file)

    def entering(self) -> Path:
        """The library with ENTER, which every program on the device loads first. Each version has its own, since other branches run too."""
        library = self.home / f"enter-{hashlib.sha256(ENTER.encode()).hexdigest()[:12]}.dylib"
        with alone(self.home / "entering"):
            if not library.exists():
                (source := library.with_suffix(".c")).write_text(ENTER)
                subprocess.run([*clang(), "-dynamiclib", source, "-o", made := library.with_suffix(".new")], check=True, env=environment())
                made.rename(library)
        return library


DEVICE = Simulator
