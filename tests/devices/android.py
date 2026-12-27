"""An Android phone in Google's emulator, on a Linux machine with KVM: `android` has Android 16, `android-10` Android 10,
the oldest one that btrc is tested on. The emulator, its systems, `adb` and the NDK come from the Nix store. The phone, its
files and its `adb` are ones of their own in `HOME/android`, away from those of the person who uses the machine.

A plain program runs with the rights of an app, `btrc.run` from tests/devices/app, as the programs of a person's app do:
adb's shell may do some things that no app may, and can't make a Unix socket. A finished `.apk` file in place of the
package is an app itself: it's installed, started, and taken off again, one at a time, because only one is on the
screen. Its folder is the `files` folder that the system gives to the app, and the intent that starts it has the
arguments as the texts `argument0`, `argument1` and so on: `am` would leave a backslash before each comma in a list.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from . import HOME, ROOT, Device, Streams, alone, app_of, made, through

STORE = Path("/nix/store")
SDK, JAVA = "libexec/android-sdk", "platforms/android-36"
# Everyone on this computer shares two phones and their adb server. A run that has to be alone names a folder of its own with
# BTRC_DEVICES_HOME, and other ports with BTRC_DEVICES_PORT, an even number up to 5680. An emulator takes that one and the next.
PORT = int(os.environ.get("BTRC_DEVICES_PORT") or 5600)
SERVER = 5641 if PORT == 5600 else PORT + 101  # the port of the adb server, which is no emulator's for a phone of one's own
PHONES = {"android": (36, PORT), "android-10": (29, PORT + 2)}  # the API level of each, and the port of its emulator
API = 29  # the oldest version that programs are built for, as spec/targets/android.btrd has it
FOLDERS = "/data/data/btrc.run"  # where each plain program has a folder: short, since the name of a Unix socket has at most 107 bytes
# What Android's names for the words of `[app.asks]` have in them.
RIGHTS = {"microphone": "RECORD_AUDIO", "camera": "CAMERA", "photos": "READ_(MEDIA|EXTERNAL)_", "location": "ACCESS_(FINE|COARSE)_LOCATION",
           "notifications": "POST_NOTIFICATIONS", "bluetooth": "BLUETOOTH_(SCAN|CONNECT)"}
BUSY = 600  # seconds that a phone may take for an answer, while this computer gives its time to others
# Puts a picture of the screen in place of each .png file that is empty at two looks.
LOOK = """look() {{
    for each in $before; do
        [ -f "$each" ] && [ ! -s "$each" ] && screencap -p > "$each.new" && cat "$each.new" > "$each" && rm "$each.new"
    done
    before=$(find . -name '*.png' -size 0)
}}
"""
# Starts the app whose rights the programs get, with the script `start` in place of its code. That script starts `serve`, which runs each file
# `command` in a folder whose name comes through `commands`. Then the app ends for Android, and `serve` leaves its groups first, so that Android
# neither ends it nor stops it when no app is on the screen.
SERVE = """home=/data/data/btrc.run
rm -rf $home/serve $home/serving $home/commands $home/moved
echo 'echo $$ > '$home'/serving; exec 3<> '$home'/commands; while read -r there <&3; do setsid sh $there/command & done' > $home/serve
echo 'setsid sh '$home'/serve & while [ ! -e '$home'/moved ]; do sleep 0.05; done' > $home/start
mkfifo $home/commands
chown $(stat -c %u:%g $home) $home/serve $home/start $home/commands
chcon $(ls -dZ $home | cut -d ' ' -f 1) $home/serve $home/start $home/commands
dumpsys deviceidle whitelist +btrc.run
setprop wrap.btrc.run "sh $home/start > /dev/null 2>&1 < /dev/null"
am start -n btrc.run/android.app.NativeActivity
for turn in $(seq 600); do [ -s $home/serving ] && break; sleep 0.1; done
setprop wrap.btrc.run ''
for each in /sys/fs/cgroup /acct /dev/memcg /dev/cpuset /dev/cpuctl /dev/stune; do cat $home/serving > $each/cgroup.procs; done 2> /dev/null
echo -900 > /proc/$(cat $home/serving)/oom_score_adj
touch $home/moved
am force-stop btrc.run
grep -q btrc.run /proc/$(cat $home/serving)/cmdline"""
SERVING = "grep -q btrc.run /proc/$(cat /data/data/btrc.run/serving)/cmdline && getprop sys.boot_completed"
# Makes the folder {0} of a run from an archive. The program gets the label of what an app brings with it, which is all that an app may start.
UNPACK = """mkdir {0} && cd {0} && tar -x -p && mkfifo in out errors ended || exit 125
chown -h -R $(stat -c %u:%g ..) . && chcon -h -R $(ls -dZ $PWD/.. | cut -d ' ' -f 1) . && chcon u:object_r:apk_data_file:s0 program"""
# Runs `command` in the folder {0} as the app, passes on what it reads and writes, and ends with its status. What it wrote has all been
# passed on once `cat` waits to read more, though something that the program started may still hold the other end. A `cat` whose own output
# is full waits in the call `write`, which has the number 1.
RUN = LOOK + """cd {0} || exit 125
exec 3<&0
cat out & output=$!
cat errors >&2 & errors=$!
cat <&3 > in & input=$!
(cd room; while [ -e ../command ] && sleep 0.05; do look; done) > /dev/null 2>&1 < /dev/null &
echo {0} > ../commands
status=$(cat ended)
rm command
exec 2> /dev/null
for each in $output $errors; do
    while [ -d /proc/$each ] && ! (grep -qE 'pipe_(read|wait)' /proc/$each/wchan && ! grep -q '^1 ' /proc/$each/syscall); do sleep 0.01; done
done
kill $output $errors $input
exit $status"""
# Lets the phone's firewall lead a connection to 127.0.0.1 to this computer, which the emulator has at 10.0.2.2. The phone hands out port
# numbers of its own that this computer doesn't, so that no program there gets one that leads here. And it doesn't ask the emulator for
# the hardware address of 10.0.2.2, which is always the same: a busy emulator answers late, and then there is "no route to host".
REACHING = """echo 1 > /proc/sys/net/ipv4/conf/all/route_localnet
ip -4 -o addr | grep -F ' 10.0.2.' | while read number card rest; do ip neigh replace 10.0.2.2 lladdr 52:55:0a:00:02:02 nud permanent dev $card; done
echo 10000 32000 > /proc/sys/net/ipv4/ip_local_port_range
back="POSTROUTING -s 127.0.0.1 -d 10.0.2.2 -j MASQUERADE"
iptables -w 60 -t nat -C $back 2> /dev/null || iptables -w 60 -t nat -A $back
"""
# Lets the kernel note who sends SIGTERM to whom.
NOTING = """cd /sys/kernel/tracing 2> /dev/null && [ -e events ] || cd /sys/kernel/debug/tracing || exit 0
echo 'sig == 15' > events/signal/signal_generate/filter
echo 1 > events/signal/signal_generate/enable
echo 1 > tracing_on"""
# Starts the app {0} with the activity {1} and the extras {2}, and waits until its process has ended. The property makes the
# system start the process with a script, which goes to the folder and takes a file for the output. The files get the owner
# and the label of the app's own folder. What the app ended with stands in the log of Zygote, which starts all apps: there
# it's the exit status of the shell that ran the script, so the script notes both processes. `loaded` gets the line that Android 16
# writes when it has loaded the program.
APP = LOOK + """home=/data/data/{0}
mkdir -p $home/files && cp -r {3}/room/. $home/files/ && cd $home/files || exit 125
echo 'cd '$home'/files; echo $$ $PPID > ../process; exec "$@" > ../output 2>&1 < /dev/null' > ../start
: > ../output
chown -R $(stat -c %u:%g $home) $home/files $home/start $home/output
restorecon -R $home 2> /dev/null
setprop wrap.{0} "sh $home/start"
am start -W -n {1} {2} > /dev/null
setprop wrap.{0} ''
read process parent < ../process || {{ echo 'the app has not started'; exit 125; }}
while kill -0 $process 2> /dev/null; do look; sleep 0.05; done > /dev/null
cp ../output {3}/output
cp -r $home/files/. {3}/room/
chown -R shell:shell {3}/room {3}/output
logcat -d --pid=$process -s nativeloader | grep 'Load .*libmain.so' > {3}/loaded
for turn in 1 2 3 4 5 6 7 8 9 10; do
    logcat -d -s Zygote:I | grep -E "Process ($process|$parent) exited" | tail -1 > {3}/ended
    [ -s {3}/ended ] && break
    sleep 0.1
done"""


def newest(pattern: str) -> Path | None:
    return next(iter(sorted(STORE.glob(pattern), reverse=True)), None)


class Emulator(Device):
    target, processor, says_no_to = "android", "x86_64", RIGHTS
    cc = f"cc-{API}"  # another branch can build for another version at the same time

    def __init__(self, name: str):
        super().__init__(name)
        self.level, self.port = PHONES[name]
        self.home, self.sdk = HOME / "android", HOME / "android/sdk"
        self.parts = self.found()
        # `adb` has a server of its own, and so no phone that is plugged into this computer.
        self.variables = {**os.environ, "ANDROID_HOME": str(self.sdk), "ANDROID_SDK_ROOT": str(self.sdk), "HOME": str(self.home),
                          "ANDROID_USER_HOME": str(self.home), "ANDROID_AVD_HOME": str(self.home / "avd"),
                          "ANDROID_ADB_SERVER_PORT": str(SERVER)}

    def found(self) -> dict[str, Path | None]:
        """The folders of an SDK, as the emulator looks for them, each from its own package. A look through the whole store
        takes most of a second, so a file keeps what it found."""
        kept, system = self.home / f"{self.name}.json", f"system-images/android-{self.level}/google_apis/x86_64"
        with contextlib.suppress(OSError, ValueError):
            parts = {name: Path(path) for name, path in json.loads(kept.read_text()).items()}
            if all(path.exists() for path in parts.values()):
                return parts
        parts = {"emulator": newest(f"*-android-sdk-emulator-*/{SDK}/emulator"),
                 "platform-tools": newest(f"*-android-sdk-platform-tools-*/{SDK}/platform-tools"),
                 "build-tools": newest(f"*-android-sdk-build-tools-*/{SDK}/build-tools/*"),
                 system: newest(f"*-android-sdk-system-image-{self.level}-google_apis-x86_64*/{SDK}/{system}"),
                 JAVA: newest(f"*-android-sdk-platforms-36*/{SDK}/{JAVA}"),
                 "ndk": newest(f"*-android-sdk-ndk-*/{SDK}/ndk/*/toolchains/llvm/prebuilt/*")}
        if all(parts.values()):
            self.home.mkdir(parents=True, exist_ok=True)
            new = kept.with_suffix(f".{uuid.uuid4().hex[:8]}")
            new.write_text(json.dumps({name: str(path) for name, path in parts.items()}))
            new.replace(kept)
        return parts

    def missing(self) -> str:
        if sys.platform != "linux" or not os.access("/dev/kvm", os.R_OK | os.W_OK):
            return "the emulator needs Linux with /dev/kvm"
        return ", ".join(f"the Nix store has no {name} of Android's SDK" for name, path in self.parts.items() if path is None)

    def compiler(self) -> tuple[list[str], Path | None]:
        # The headers of C come from the NDK and those of Java from the platform. A build looks for both in one folder, and
        # refuses a file of a platform that a link leads to, so those are copies: the classes, and since when Android has them.
        headers, usr = self.home / "headers", self.parts["ndk"] / "sysroot/usr"
        (headers / JAVA / "data").mkdir(parents=True, exist_ok=True)
        with alone(self.home / "copying"):
            if not (headers / "usr").is_symlink() or (headers / "usr").readlink() != usr:
                (headers / "usr").unlink(missing_ok=True)
                (headers / "usr").symlink_to(usr)
            for name in ("android.jar", "data/api-versions.xml"):
                there, copy = self.parts[JAVA] / name, headers / JAVA / name
                if not copy.exists() or copy.stat().st_size != there.stat().st_size:
                    shutil.copy(there, copy.with_suffix(".new"))
                    copy.with_suffix(".new").replace(copy)
        return [str(self.parts["ndk"] / "bin/clang"), f"--target={self.processor}-linux-android{API}", "-D_GNU_SOURCE"], headers

    def adb(self, *words, check: bool = True, timeout: float = BUSY) -> str:
        done = subprocess.run([self.parts["platform-tools"] / "adb", "-s", f"emulator-{self.port}", *map(str, words)], env=self.variables,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=timeout)
        if check and done.returncode:
            raise RuntimeError(f"adb {' '.join(map(str, words[:3]))} failed: {done.stderr.strip() or done.stdout.strip()}")
        return done.stdout.strip()

    def copy(self, source: list, target: list) -> None:
        """Copies a folder with its links, modes and times, which `adb push` doesn't. The words that begin with `shell` run on
        the phone. A folder that nobody may read arrives empty."""
        first, last = ([self.parts["platform-tools"] / "adb", "-s", f"emulator-{self.port}", *words] if words[0] == "shell" else words
                       for words in (source, target))
        with subprocess.Popen(first, env=self.variables, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as pack:
            done = subprocess.run(last, env=self.variables, stdin=pack.stdout, capture_output=True, text=True, errors="replace", timeout=BUSY)
            said = pack.stderr.read().decode(errors="replace")
        wrong = [line for line in f"{done.stderr}{said}".splitlines() if not re.search(r"Permission denied|previous errors|had errors", line)]
        if done.returncode or pack.returncode and wrong:
            raise RuntimeError(f"a folder couldn't be copied: {' '.join(wrong) or done.stderr}")

    def running(self, said: str = f"su 0 sh -c {shlex.quote(SERVING)}") -> bool:
        end = time.monotonic() + BUSY
        while True:  # a phone that is there but busy lets `adb` wait
            with contextlib.suppress(subprocess.TimeoutExpired):
                return self.adb("shell", said, check=False, timeout=60) == "1"
            if time.monotonic() > end:
                raise RuntimeError(f"{self.name} hasn't answered for 10 minutes: {self.home / f'{self.name}.log'} may say why")

    def booting(self, process: Path) -> bool:
        """Whether the emulator with the number in the file `process` is there, though Android may not answer yet."""
        try:
            here = Path("/proc") / process.read_text()
            line = here.joinpath("cmdline").read_bytes()
            if not line:  # it has ended, or it's just starting the emulator itself in its own place
                return here.joinpath("stat").read_text().rpartition(")")[2].split()[0] != "Z"
        except OSError:
            return False
        words = line.split(b"\0")
        return all(word.encode() in words for word in ("-avd", self.name, str(self.port)))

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
        said, process = self.home / f"{self.name}.log", self.home / f"{self.name}.pid"
        if not self.booting(process):  # who began it can have been ended meanwhile
            for port in (self.port, self.port + 1):
                with socket.socket() as other:
                    if other.connect_ex(("127.0.0.1", port)) == 0:
                        raise RuntimeError(f"there can't be a phone at {self.port}, since another program has port {port}: "
                                           "BTRC_DEVICES_PORT names other ones")
            if said.exists():  # why the last one ended
                said.replace(self.home / f"{self.name}.{time.strftime('%m%d-%H%M%S', time.localtime(said.stat().st_mtime))}.log")
                for old in sorted(self.home.glob(f"{self.name}.*-*.log"))[:-20]:
                    old.unlink()
            with said.open("w") as log:
                emulator = subprocess.Popen(
                    [self.sdk / "emulator/emulator", "-avd", self.name, "-port", str(self.port), "-no-window", "-no-audio", "-no-boot-anim",
                     "-no-snapshot", "-no-metrics", "-gpu", "swiftshader_indirect", "-camera-back", "none", "-camera-front", "none"],
                    env=self.variables, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
            process.write_text(str(emulator.pid))
            threading.Thread(target=emulator.wait, daemon=True).start()  # so that it's gone from the list of processes when it ends
        end = time.monotonic() + BUSY
        while not self.running("getprop sys.boot_completed"):
            if not self.booting(process) or time.monotonic() > end:
                raise RuntimeError(f"Android's emulator didn't start: {said} says why")
            time.sleep(1)
        # Nothing moves on its own in a picture, and the screen stays on.
        for setting in ("window_animation_scale", "transition_animation_scale", "animator_duration_scale"):
            self.adb("shell", "settings", "put", "global", setting, 0)
        self.adb("shell", "svc power stayon true; wm dismiss-keyguard")
        self.adb("shell", f"su 0 sh -c {shlex.quote(NOTING)}")
        apk = self.home / "run.apk"
        subprocess.run([made(ROOT / "tests/devices/app"), apk, self.home / "run.key"], check=True)
        self.adb("install", "-r", "-t", apk)
        self.adb("shell", f"su 0 sh -c {shlex.quote(SERVE)}")

    def stop(self) -> None:
        process = self.home / f"{self.name}.pid"  # `adb emu kill` needs a password from the home folder, which another emulator may have changed
        if self.booting(process):
            os.kill(int(process.read_text()), signal.SIGTERM)

    def built(self, package: Path, profile: str = "") -> Path:
        """A package whose btrc.toml has the table `[app]` becomes an app, and that needs a window on Android."""
        if package.suffix == ".apk" or not app_of(package):
            return package if package.suffix == ".apk" else super().built(package, profile)
        program = super().built(package, "app")
        apk = self.home / "apps" / hashlib.sha256(f"{package} {program}".encode()).hexdigest()[:16] / f"{package.name}.apk"
        with alone(self.home / "packing"):
            apk.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run([made(ROOT / "tools/android-package"), "apk", package, program, "--out", apk, "--key", self.home / "run.key"], check=True)
        return apk

    def run(self, program: Path, arguments: list[str], timeout: float, room: Path, streams: Streams, variables: dict[str, str],
            place: str = ".", there: str = "") -> int:
        """`place` is the folder in `room` where a plain program starts, and `there` the folder on the phone that gets `room`."""
        is_app = program.suffix == ".apk"
        there = there or self.folder("/data/local/tmp" if is_app else FOLDERS)
        root = "" if is_app else "su 0 "
        try:
            if is_app:
                self.adb("shell", "mkdir", "-p", f"{there}/room")
                self.copy(["tar", "-c", "--owner=shell:2000", "--group=shell:2000", "-C", room, "."], ["shell", "-T", f"tar -x -p -C {there}/room"])
                with alone(self.home / ("screen" if self.name == "android" else f"{self.name}.screen")):
                    done = self.app(program, arguments, timeout, there, streams)
            else:
                given = [f"{name}={value}" for name, value in {"HOME": FOLDERS, "TMPDIR": f"{FOLDERS}/cache", **variables}.items()]
                line = shlex.join(["env", *given, f"{there}/program", *arguments])
                (room.parent / "command").write_bytes(os.fsencode(
                    f"umask 022; {{ cd {shlex.quote(f'{there}/room/{place}')} && {line}; }} < {there}/in > {there}/out 2> {there}/errors"
                    f"{' 2>&1' * (streams.errors == subprocess.STDOUT)}; echo $? > {there}/ended"))
                try:
                    os.link(program.resolve(), room.parent / "program")
                except OSError:  # the program is on another disk
                    shutil.copy(program, room.parent / "program")
                self.copy(["tar", "-c", "-C", room.parent, "command", "program", "room"], ["shell", "-T", f"su 0 sh -c {shlex.quote(UNPACK.format(there))}"])
                done = self.shell(f"su 0 sh -c {shlex.quote(RUN.format(there))}", timeout, there, streams)
            after = room.with_name(f"{room.name}.after")  # `room` stays as it was if the way back fails
            after.mkdir()
            self.copy(["shell", "-T", f"{root}tar -c -C {there}/room ."], ["tar", "-x", "-p", "-C", after])
            shutil.rmtree(room)
            after.rename(room)
            return done
        finally:
            self.adb("shell", f"{root}rm -rf {there}")

    @contextlib.contextmanager
    def reaching(self, ports: set[tuple[str, int]]):
        """Inside of `with`, these ports of 127.0.0.1 on the phone, "tcp" or "udp", lead to the same ones of this computer. `adb reverse`
        isn't used for it: it takes each connection, also one that this computer refuses, and it lost what came right before the
        end of 88 connections of 100."""
        if not ports:
            yield
            return
        rules = "; ".join(f"iptables -w 60 -t nat -{{0}} OUTPUT -p {kind} -d 127.0.0.1 --dport {port} -j DNAT --to-destination 10.0.2.2:{port}"
                          for kind, port in sorted(ports))
        self.adb("shell", f"su 0 sh -c {shlex.quote('set -e; ' + REACHING + rules.format('A'))}")
        try:
            yield
        finally:
            self.adb("shell", f"su 0 sh -c {shlex.quote(rules.format('D'))}", check=False)

    @staticmethod
    def folder(inside: str = FOLDERS) -> str:
        """The name of a new folder on the phone, with this process's number."""
        return f"{inside}/btrc-{os.getpid()}-{uuid.uuid4().hex[:12]}"

    def tidy(self) -> None:
        for each in self.adb("shell", f"su 0 sh -c 'ls -d /data/local/tmp/btrc-* {FOLDERS}/btrc-*'", check=False).split():
            if (of := re.fullmatch(r"/\S+/btrc-(\d+)-\w+", each)) and not Path(f"/proc/{of[1]}").exists():
                self.end_all(each)
                self.adb("shell", f"su 0 rm -rf {each}", check=False)

    def end_all(self, of: str) -> None:
        """Ends each process of an app, by its whole name, or each that has the folder of a run in its command line."""
        if not re.fullmatch(r"/\S+/btrc-\d+-\w+|\w+(\.\w+)+", of):
            raise ValueError(f"{of} is neither an app nor the folder of a run")
        found = self.adb("shell", f"su 0 pgrep -f '(^| ){of.replace('.', '[.]')}([/: ]|$)'", check=False).split()
        if found := [each for each in found if each.isdecimal()]:
            self.adb("shell", f"su 0 kill -KILL {' '.join(found)}", check=False)

    def app(self, apk: Path, arguments: list[str], timeout: float, there: str, streams: Streams) -> int:
        """Installs an app, runs it until its process ends, and takes it off again."""
        name = subprocess.run([self.parts["build-tools"] / "aapt2", "dump", "packagename", apk], check=True, capture_output=True, text=True).stdout.strip()
        # A previous run may have left this package signed with another key.
        self.adb("uninstall", name, check=False)
        self.adb("install", "-r", "-t", "-g", apk)  # with -g it has every right that its manifest names
        try:
            for right in re.findall(r"(android\.permission\.\w+): granted=", self.adb("shell", "dumpsys", "package", name) if self.refuses else ""):
                if any(re.search(RIGHTS[word], right) for word in self.refuses):  # and it may not ask again
                    self.adb("shell", f"pm revoke {name} {right} && pm set-permission-flags {name} {right} user-fixed")
            activity = self.adb("shell", f"cmd package resolve-activity --brief {name}").splitlines()[-1]
            extras = shlex.join(word for at, each in enumerate(arguments) for word in ("--es", f"argument{at}", each))
            for again in (True, False):
                status = self.shell(f"su 0 sh -c {shlex.quote(APP.format(name, activity, extras, there))}", timeout, name, streams)
                ended = self.adb("shell", "cat", f"{there}/ended", check=False)
                loaded = self.level < 36 or "due to signal" not in ended or self.adb("shell", "cat", f"{there}/loaded", check=False).strip()
                if loaded or not again:
                    break
                # Android's own start of an app ends with a signal once in a while. Nothing of btrc has run then.
                with (self.home / f"{self.name}-not-loaded.txt").open("a") as notes:
                    notes.write(f"{time.strftime('%F %T')} {name}: Android ended before the program was loaded. {ended.strip()}\n")
            self.shell(f"cat {there}/output", BUSY, name, streams)
            if status or not (how := re.search(r"exited (cleanly \(|due to signal )(\d+)", ended)):
                raise RuntimeError(f"{apk.name} has no exit status. {ended}")
            return int(how[2]) + 128 * how[1].startswith("due")
        finally:
            self.adb("shell", "am", "force-stop", name, check=False)  # otherwise Android can start it again while it goes
            self.adb("uninstall", name, check=False)

    def threads(self, process: str) -> str:
        """Where the threads of a program are, and which processes there are for it."""
        return self.adb("shell", f"for p in $(pgrep -f '^{process}(/program|$)'); do su 0 debuggerd -b $p; done; "
                                 f"ps -A -o PID,PPID,ETIME,STAT,WCHAN,ARGS | grep -F {process} | cut -c1-300", check=False)

    def memory(self, number: int) -> bytes:
        said = self.adb("shell", f"for p in $(pgrep -f '^{FOLDERS}/btrc-{number}-[^/]*/program'); do echo $p; su 0 cat /proc/$p/maps; done")
        process, *lines = said.splitlines()
        reads = []
        for line in lines:  # Android's shell counts with 32 bits, so that the numbers of the pages are made here
            place, mode = line.split()[:2]
            start, end = (int(address, 16) >> 12 for address in place.split("-"))
            if mode.startswith("rw"):
                reads.append(f"dd if=/proc/{process}/mem bs=4096 skip={start} count={end - start} 2> /dev/null")
        with subprocess.Popen([self.parts["platform-tools"] / "adb", "-s", f"emulator-{self.port}", "shell", "-T", "su 0 sh"], env=self.variables,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as shell:
            return shell.communicate("\n".join(reads).encode(), BUSY)[0]

    @contextlib.contextmanager
    def reached(self, there: str):
        ports = set()

        def look() -> None:
            said = self.adb("shell", f"for p in $(pgrep -f '^{there}/program'); do su 0 ls -l /proc/$p/fd; done; su 0 cat /proc/net/tcp /proc/net/tcp6",
                            check=False)
            own = set(re.findall(r"socket:\[(\d+)\]", said))
            for line in map(str.split, said.splitlines()):
                if len(line) > 9 and line[3] == "0A" and line[9] in own and (port := int(line[1].rpartition(":")[2], 16)) not in ports:
                    try:
                        self.adb("forward", "--no-rebind", f"tcp:{port}", f"tcp:{port}")
                    except RuntimeError as error:  # such as another program that has this port here
                        print(error, file=sys.stderr)
                    ports.add(port)

        try:
            yield look
        finally:
            for port in ports:
                self.adb("forward", "--remove", f"tcp:{port}", check=False)

    def senders(self) -> str:
        """Who sent SIGTERM last, and which processes the system itself has ended."""
        noted = "cat /sys/kernel/tracing/trace /sys/kernel/debug/tracing/trace 2> /dev/null | grep sig=15 | tail -n 20; cut -d ' ' -f 1 /proc/uptime"
        return self.adb("shell", f"su 0 sh -c {shlex.quote(noted)}; logcat -d -v time | grep -iE 'lmkd|lowmemorykiller|killing' | tail -n 20", check=False)

    def shell(self, command: str, timeout: float, process: str, streams: Streams) -> int:
        """Runs a command on the phone. When the time is over, it ends each process with `process` in its command line, and says where the
        threads of the program were."""
        with through([self.parts["platform-tools"] / "adb", "-s", f"emulator-{self.port}", "shell", command], streams, self.variables) as shell:
            try:
                return shell.wait(timeout)
            except subprocess.TimeoutExpired:
                threads = self.threads(process)
                self.adb("shell", f"su 0 cat /data/data/{process}/output 2> /dev/null", check=False)
                self.end_all(process)
                shell.kill()
                raise TimeoutError(f"Its threads were here:\n{threads}\nIt wrote:") from None


DEVICE = Emulator
