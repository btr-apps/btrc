"""Runs what `kept_classes.py list` has printed, each class in a process of its own, as many side by side as there's memory for.

    python3 -B tests/run_classes.py <folder> <jobs> [<file with the names that go first>]

<folder> has the list in its file `classes`. It gets `summary`, a line for each class with its exit status, its name, "Ran N tests in X s" and
OK or FAILED, a file `<class>.log` with what it printed, and `memory` with the most that each had. A file `stop` in it starts no more classes.
A class that passes is kept at once (see kept_classes.py), so a run that somebody ends goes on there the next time.

On Linux this process is in a control group of its own, which has the limit:

    systemd-run --user --scope -q -p Delegate=yes -p MemoryMax=12G -p MemorySwapMax=2G python3 -B tests/run_classes.py ...

Then each class gets a group in it. That tells what the class has at each moment, with all processes that it started, and ends all of them with
the class. The next class starts when its share fits beside what the others have and will still take. What the system ended because there was
no memory left runs again alone. Without such a group only <jobs> counts.

Classes that use Android's emulator run one after another, with a phone of this run in BTRC_SUITE_PHONES, which ends with the run.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

KEPT = Path(__file__).with_name("kept_classes.py")
ROOT = Path(os.environ.get("BTRC_KEPT_ROOT") or Path(__file__).resolve().parents[1])
MOST = 1800  # seconds for one class
USUAL = 1500  # MB for a class that hasn't run yet
PHONE = 5000  # MB for the emulator, beside what its class has
PORT = 5620  # of this run's own phones. Those that everybody shares are at 5600.


def number(file: Path) -> int:
    text = file.read_text().strip()
    return sys.maxsize if text == "max" else int(text)


class Group:
    """A control group of Linux, or nothing on another system: then it has no limit and says that it uses nothing."""

    def __init__(self, folder: Path | None):
        self.folder = folder
        if folder:
            folder.mkdir(exist_ok=True)

    def enter(self) -> None:
        if self.folder:
            (self.folder / "cgroup.procs").write_text(str(os.getpid()))

    def now(self) -> int:
        """MB that nobody can take away from it. The rest is copies of files, which the system drops when it needs room."""
        if not self.folder:
            return 0
        files = sum(int(count) for name, count in map(str.split, (self.folder / "memory.stat").read_text().splitlines())
                    if name in ("inactive_file", "active_file"))
        return max(0, number(self.folder / "memory.current") - files) >> 20

    def is_short(self) -> bool:
        """Whether the system has ended one of its processes for want of memory."""
        return bool(self.folder) and re.search(r"^oom_kill [1-9]", (self.folder / "memory.events").read_text(), re.M) is not None

    def end(self, seconds: float = 0) -> None:
        """Ends every process in it, also those that have a session of their own. They get so many seconds to end by themselves."""
        if not self.folder or not self.folder.is_dir():
            return
        until = time.monotonic() + seconds
        for each in (self.folder / "cgroup.procs").read_text().split() if seconds else ():
            with contextlib.suppress(OSError):
                os.kill(int(each), signal.SIGTERM)
        while time.monotonic() < until and (self.folder / "cgroup.procs").read_text():
            time.sleep(0.2)
        (self.folder / "cgroup.kill").write_text("1")
        for _ in range(100):
            with contextlib.suppress(OSError):
                self.folder.rmdir()
                return
            time.sleep(0.05)


def own_group() -> Path | None:
    """The group of this process, once it can have groups for the classes in it. Its own processes go into one of these, since a group that
    has groups can't have processes."""
    if sys.platform != "linux":
        return None
    own = Path("/sys/fs/cgroup" + next(line[3:] for line in Path("/proc/self/cgroup").read_text().splitlines() if line.startswith("0::")))
    if not (own / "memory.max").is_file() or number(own / "memory.max") == sys.maxsize:
        return None
    others = (own / "cgroup.procs").read_text().split()
    (own / "runner").mkdir(exist_ok=True)
    for each in others:
        with contextlib.suppress(OSError):  # it has ended meanwhile
            (own / "runner/cgroup.procs").write_text(each)
    (own / "cgroup.subtree_control").write_text("+memory")
    return own


def uses_phone(name: str) -> bool:
    """Whether the file of a class starts a phone of Android."""
    text = (ROOT / "tests" / f"{name.split('.')[0]}.py").read_text()
    return bool(re.search(r"^\s*(from|import) (tests\.)?devices\b", text, re.M)) and "android" in text


def phones(folder: str) -> dict[str, str]:
    """The variables that give a class the phones of this run. All other devices stay those that everybody shares."""
    home, shared = Path(folder), Path.home() / ".cache/btrc/devices"
    home.mkdir(parents=True, exist_ok=True)
    for each in shared.iterdir():
        if not each.name.startswith(("android", "btrc-")) and not os.path.lexists(home / each.name):
            (home / each.name).symlink_to(each)
    return {"BTRC_DEVICES_HOME": str(home), "BTRC_DEVICES_PORT": str(PORT)}


def room(place: Path) -> None:
    """A folder for the files of a class. On btrfs it's a volume of its own, since all folders of a volume share one lock for small files."""
    if sys.platform != "linux" or subprocess.run(["btrfs", "subvolume", "create", place], capture_output=True).returncode:
        place.mkdir()


class Running:
    def __init__(self, run: Run, name: str, number_: int):
        self.run, self.name, self.began, self.phone = run, name, time.monotonic(), uses_phone(name)
        self.group = run.phones if self.phone else Group(run.own and run.own / f"c{number_}")
        self.place, self.log, more = Path(os.environ["TMPDIR"], str(number_)), run.folder / f"{name}.log", {}
        room(self.place)
        if self.phone and (home := os.environ.get("BTRC_SUITE_PHONES")):
            more = phones(home)
        with self.log.open("w") as log:
            self.process = subprocess.Popen([sys.executable, "-B", KEPT, "run", f"tests.{name}"], cwd=ROOT, stdout=log, stderr=log,
                                            stdin=subprocess.DEVNULL, start_new_session=True, preexec_fn=self.group.enter,
                                            env={**os.environ, "TMPDIR": str(self.place), **more})

    def wants(self) -> int:
        """MB that it can still take."""
        return max(0, self.run.share(self.name) - self.group.now())

    def has_ended(self) -> bool:
        if self.process.poll() is None and time.monotonic() - self.began > MOST:
            os.killpg(self.process.pid, signal.SIGKILL)
            self.process.wait()
            with self.log.open("a") as log:
                log.write(f"\nit took more than {MOST} s, so it was ended\n")
        return self.process.returncode is not None

    def finish(self) -> bool:
        """Notes how it went, and returns whether it has to run again."""
        most, short = (number(self.group.folder / "memory.peak") >> 20 if self.group.folder else 0), self.group.is_short()
        if not self.phone:  # an emulator stays for the next class that uses it
            self.group.end()
        shutil.rmtree(self.place, ignore_errors=True)
        if short and self.process.returncode and self.name not in self.run.again:
            return True
        text = self.log.read_text(errors="replace")
        ran, how = re.findall(r"^Ran .*", text, re.M)[-1:], re.findall(r"^(?:OK|FAILED).*", text, re.M)[-1:]
        with (self.run.folder / "summary").open("a") as file:
            file.write(" ".join([str(self.process.returncode), self.name, *ran, *how]) + "\n")
        if most:
            with (self.run.folder / "memory").open("a") as file:
                file.write(f"{self.name} {most}\n")
        return False


class Run:
    def __init__(self, folder: Path, jobs: int, first: list[str]):
        self.folder, self.jobs, self.own, self.again = folder, jobs, own_group(), set()
        self.limit = number(self.own / "memory.max") >> 20 if self.own else 0
        self.whole, self.phones = Group(self.own), Group(self.own and self.own / "phones")
        known = os.environ.get("BTRC_SUITE_MEMORY")  # what each class had the last time
        self.most = {name: int(most) for name, most in map(str.split, Path(known).read_text().splitlines())} if known and Path(known).is_file() else {}
        names = [line.split()[0] for line in (folder / "classes").read_text().splitlines()]
        self.left = sorted(names, key=lambda each: not any(f"{each}.".startswith(f"{one}.") for one in first))

    def share(self, name: str) -> int:
        """MB that a class is expected to take."""
        return self.most.get(name, USUAL)

    def next(self, running: list[Running]) -> str | None:
        """The first class that has room beside the others. A class that needs more than there is runs alone."""
        if len(running) >= self.jobs or (self.folder / "stop").exists():
            return None
        free = self.limit - self.whole.now() - sum(each.wants() for each in running) if self.own else sys.maxsize
        for each in self.left:
            alone = not running
            if each in self.again and not alone or uses_phone(each) and any(other.phone for other in running):
                continue
            if alone or self.share(each) + (PHONE if uses_phone(each) and each not in self.most else 0) <= free * 0.9:
                return each
        return None

    def all(self) -> None:
        running = []
        (self.folder / "summary").touch()
        try:
            self.loop(running)
        finally:  # also when somebody ends this process
            for each in running:
                with contextlib.suppress(OSError):
                    os.killpg(each.process.pid, signal.SIGKILL)
                each.group.end()
            self.phones.end(15)

    def loop(self, running: list[Running]) -> None:
        number_ = 0
        while running or self.left and not (self.folder / "stop").exists():
            while name := self.next(running):
                self.left.remove(name)
                number_ += 1
                running.append(Running(self, name, number_))
                time.sleep(0.2)  # a class has to show what it takes before the next one is looked at
            for each in [each for each in running if each.has_ended()]:
                running.remove(each)
                if each.finish():
                    self.again.add(each.name)
                    self.left.append(each.name)
            time.sleep(0.3)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    first = Path(sys.argv[3]).read_text().split() if len(sys.argv) > 3 and os.path.isfile(sys.argv[3]) else []
    Run(Path(sys.argv[1]).resolve(), int(sys.argv[2]), first).all()
