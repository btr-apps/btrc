"""Child processes, memory use, the standard streams and a few file calls of `Library.System`, checked from outside by Python.

One small btrc program runs one operation per command, as in `test_system_files`.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_system_process
"""

from __future__ import annotations

import contextlib
import errno
import os
import pty
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from btrc import build
from tests import real_headers
from manifests import manifest, tables

TOOL = r"""import Library.Core.Concurrency.Task;
import Library.Core.Memory.Runtime;
import Library.Core.Text.ConsoleOutput;
import Library.Core.Time.{Duration, Stopwatch};
import Library.Core.Time.Clock;
import Library.System.Directory;
import Library.System.Env;
import Library.System.File;
import Library.System.MappedFile;
import Library.System.OtherProcess;
import Library.System.Path;
import Library.System.Process;
import Library.System.ProcessMetrics;
import Library.System.Signal;
import Library.System.Terminal;
import ProcessTool.RawSignal;

/// Reads a byte of each page of the file through a mapping, which then goes away with its memory.
i64 readMapped(string path) {
	MappedFile mapped = MappedFile.openRead(path);
	try {
		i64 sum = 0;
		for (i64 at = 0; at < mapped.length; at += 4096) {
			sum += mapped.readByteAt(at);
		}
		return sum + ProcessMetrics.sample().rssBytes;
	} finally {
		mapped.close();
	}
}

/// The nanoseconds that the longest of `count` runs of a program that does nothing takes.
i64 longestRun(i32 count) {
	i64 longest = 0;
	for (i32 i = 0; i < count; i += 1) {
		i64 start = Clock.monotonicNanos();
		Process.run("true");
		longest = Math.max(longest, Clock.monotonicNanos() - start);
	}
	return longest;
}

File? openNothing() {
	try {
		return File.openRead("/dev/null");
	} catch (PlatformError full) {
		return null;
	}
}

/// Starts a child when this program has no descriptor left.
void spawnWhenFull(string script) {
	File? file = openNothing();
	if (file == null) {
		run("spawn", script, "");
		return;
	}
	try {
		spawnWhenFull(script);
	} finally {
		file.close();
	}
}

void run(string command, string a, string b) {
	if (command == "shell") {
		ProcessOutput out = Process.run("/bin/sh", ["-c", a], timeoutMs = b.isEmpty ? null : i32(b.parseI64() || 0));
		Console.print(f"{out.exitCode} {out.stdout.length} {out.stdout.trim()}");
	} else if (command == "late") {
		// Five runs that reach a limit: 300 ms, or `b` bytes of output. Prints the errors and the milliseconds of the quickest, and
		// then waits for input, so that others can look.
		i64 quickest = I64_MAX;
		for (i32 i = 0; i < 5; i += 1) {
			i64 start = Clock.monotonicNanos();
			try {
				if (b.isEmpty) {
					Process.run("/bin/sh", ["-c", a], timeoutMs = 300);
				} else {
					Process.run("/bin/sh", ["-c", a], timeoutMs = 60000, maxOutputBytes = b.parseI64() || 0);
				}
			} catch (PlatformError e) {
				Console.print(kindName(e.kind));
			}
			quickest = Math.min(quickest, Clock.monotonicNanos() - start);
		}
		Stdio.writeStdout(f"{quickest / 1000000}\n");
		Stdio.readStdin(1);
	} else if (command == "flood") {
		Console.print(Process.run("/bin/sh", ["-c", a]).stdout.length);
	} else if (command == "spawn") {
		ChildProcess child = Process.spawn("/bin/sh", ["-c", a]);
		try {
			Console.print(child.wait());
		} finally {
			child.close();
		}
	} else if (command == "full") {
		spawnWhenFull(a);
	} else if (command == "share") {
		Console.print(Process.run("cat", shareStdin = true).stdout);
	} else if (command == "status") {
		Console.print(Process.runStatus("/bin/sh", ["-c", a]));
	} else if (command == "program") {
		Console.print(Process.run(a).stdout);
	} else if (command == "device") {
		Console.print(Process.run("cat", ["/dev/stdin"], stdinData = a.toBytes()).stdout);
	} else if (command == "both") {
		Task<string> other = spawn(() => Process.run("/bin/sh", ["-c", b], timeoutMs = 60000).stdout.trim());
		try {
			Process.run("/bin/sh", ["-c", a], timeoutMs = 1000);
		} catch (PlatformError e) {
			Console.print(f"{kindName(e.kind)} and {other.join()}");
		}
	} else if (command == "beside") {
		Task<i64> other = spawn(() => {
			i64 wrong = 0;
			for (i32 i = 0; i < 12; i += 1) {
				wrong += Process.runStatus("true") == 0 ? 0 : 1;
			}
			return wrong;
		});
		for (i32 i = 0; i < 3; i += 1) {
			try {
				Process.run("/bin/sh", ["-c", a], timeoutMs = 1000);
			} catch (PlatformError e) {}
		}
		Console.print(f"{other.join()} wrong");
	} else if (command == "hidden") {
		// Runs that reach a limit of 300 ms while the program `a` runs beside them. Prints the milliseconds of the quickest.
		Task<i64> other = spawn(() => {
			i64 wrong = 0;
			for (i32 i = 0; i < 20; i += 1) {
				wrong += Process.runStatus(a, ["0.2"]) == 0 ? 0 : 1;
			}
			return wrong;
		});
		i64 quickest = I64_MAX;
		for (i32 i = 0; i < 3; i += 1) {
			i64 start = Clock.monotonicNanos();
			try {
				Process.run("sleep", ["60"], timeoutMs = 300);
			} catch (PlatformError e) {}
			quickest = Math.min(quickest, Clock.monotonicNanos() - start);
		}
		Console.print(f"{other.join()} {quickest / 1000000}");
	} else if (command == "neighbours") {
		Vector<Task<i64>> quick = [];
		for (i32 i = 0; i < 6; i += 1) {
			quick.push(spawn(() => longestRun(200)));
		}
		Vector<Task<i32>> slow = [];
		for (i32 i = 0; i < 120; i += 1) {
			slow.push(spawn(() => Process.runStatus("sleep", ["10"])));
		}
		i64 longest = 0;
		for one in quick {
			longest = Math.max(longest, one.join());
		}
		Console.print(longest < 8000000000 ? "fast" : f"{longest} ns");
	} else if (command == "clock") {
		Console.print(Clock.monotonicNanos());
	} else if (command == "allocations") {
		Stopwatch watch = Stopwatch.startNew();
		Deadline deadline = Deadline.after(Duration.fromSeconds(60));
		BudgetTimer budget = BudgetTimer(Duration.fromSeconds(60));
		i64 start = Runtime.allocationCount();
		i64 sum = 0;
		for (i32 i = 0; i < 100; i += 1) {
			sum += (Clock.monotonicNanos() + Clock.monotonicMillis() + Clock.realtimeNanos() + Clock.unixMillis() + Clock.unixSeconds()) & 1;
			sum += (watch.elapsed().totalNanos + watch.lap().totalNanos + deadline.remaining().totalNanos + budget.remaining().totalNanos) & 1;
			sum += deadline.isExpired || budget.isExpired ? 1 : 0;
		}
		i64 clocks = Runtime.allocationCount() - start;
		File file = File.openRead(a);
		try {
			sum += file.fileInfo().size & 1;
			start = Runtime.allocationCount();
			for (i32 i = 0; i < 100; i += 1) {
				sum += file.fileInfo().size & 1;
			}
		} finally {
			file.close();
		}
		i64 infos = Runtime.allocationCount() - start;
		start = Runtime.allocationCount();
		for (i32 i = 0; i < 100; i += 1) {
			sum += File.info(a).size & 1;
		}
		Console.print(f"{clocks} {infos} {Runtime.allocationCount() - start} {sum >= 0}");
	} else if (command == "peak") {
		Console.print(ProcessMetrics.sample().peakRSSBytes / 1048576);
	} else if (command == "end") {
		i32 pid = i32(a.parseI64() || 0);
		OtherProcess? found = OtherProcess.find(pid);
		if (found == null) {
			Console.print("none");
			return;
		}
		bool ran = found.isRunning;
		found.kill(Signal.SIGKILL);
		while (found.isRunning) {
			Clock.sleepMillis(1);
		}
		Console.print(f"{ran} {OtherProcess.find(pid) == null}");
	} else if (command == "sample") {
		ProcessMetrics.sample();
		i64 start = Runtime.allocationCount();
		ProcessMetrics.sample();
		Console.print(Runtime.allocationCount() - start);
	} else if (command == "which") {
		Console.print(f"{Process.findExecutable(a) || "none"} {Process.runStatus(a, ["-c", "exit 3"], cwd = b)}");
	} else if (command == "sleep") {
		handle_signal();
		i64 nanos = i64(a.parseI64() || 0);
		Stdio.writeStdout("asleep\n");
		i64 start = Clock.monotonicNanos();
		Clock.sleepNanos(nanos);
		Console.print(Clock.monotonicNanos() - start >= nanos);
	} else if (command == "memory") {
		i64 mapped = readMapped(a);
		ProcessSnapshot now = ProcessMetrics.sample();
		Console.print(f"{mapped} {now.rssBytes} {now.peakRSSBytes}");
	} else if (command == "mixed") {
		if (a == "thread") {
			ConsoleOutput.useThread();
			for (i64 i = 0; i < 30000; i += 1) { Console.print(i); }
		}
		Console.print("one");
		Stdio.writeStdout("two\n");
		Console.print("three");
		Stdio.writeStderr("");
	} else if (command == "shared") {
		if (b == "thread") { ConsoleOutput.useThread(); }
		Console.print("one");
		ChildProcess child = Process.spawn("/bin/sh", ["-c", a]);
		try {
			child.wait();
		} finally {
			child.close();
		}
		Console.print("three");
	} else if (command == "read") {
		string text = Stdio.readStdin(i64(a.parseI64() || 0));
		while (!text.isEmpty) {
			Stdio.writeStdout(f"[{text}]\n");
			text = Stdio.readStdin(i64(a.parseI64() || 0));
		}
	} else if (command == "list") {
		Console.print(Directory.list(a).length);
	} else if (command == "copy") {
		Console.print(File.copy(a, b));
	} else if (command == "map") {
		MappedFile.openRead(a).close();
	} else if (command == "remove") {
		File.remove(a);
	} else if (command == "openRead") {
		File.openRead(a).close();
	} else if (command == "isSafe") {
		Console.print(Path.isSafeRelative(a));
	} else {
		throw InvalidArgumentError(f"unknown command {command}");
	}
}

string kindName(ErrorKind kind) {
	switch (kind) {
		case ErrorKind.NotFound:
			return "NotFound";
		case ErrorKind.PermissionDenied:
			return "PermissionDenied";
		case ErrorKind.IsDirectory:
			return "IsDirectory";
		case ErrorKind.TimedOut:
			return "TimedOut";
		case ErrorKind.Unsupported:
			return "Unsupported";
		case ErrorKind.TooMuchOutput:
			return "TooMuchOutput";
		case ErrorKind.Other:
			return "Other";
		default:
			return f"of kind {i32(kind)}";
	}
}

i32 main() {
	Vector<string> args = Runtime.args();
	try {
		run(args[1], args[2], args.length > 3 ? args[3] : "");
	} catch (PlatformError e) {
		Console.print(f"error {kindName(e.kind)} {e.code}");
		return 2;
	}
	return 0;
}
"""

# A handler for one signal, which `Library.System` has no call for.
TOOL_BINDINGS = """[[native.bindings]]
module = "ProcessTool.RawSignal"
conventions = "posix"
header = ["handler.h"]
symbols = ["handle_signal"]
"""
HANDLER = """#include <signal.h>
static void nothing(int number) { (void)number; }
static inline int handle_signal(void) {
	struct sigaction action = { 0 };
	action.sa_handler = nothing;
	return sigaction(SIGUSR1, &action, NULL);
}
"""


class TestSystemProcess(unittest.TestCase):
    """Each test has its own `self.dir`. `run_tool` returns the program's output, or `error <kind> <code>`."""

    @classmethod
    def setUpClass(cls):
        cls.shared = tempfile.TemporaryDirectory(prefix="btrc-process-")
        cls.addClassCleanup(cls.shared.cleanup)
        package = Path(cls.shared.name) / "ProcessTool"
        package.mkdir()
        (package / "btrc.toml").write_text(
            manifest("ProcessTool", "Library.Core", "Library.System"))
        tables(package, TOOL_BINDINGS)
        (package / "handler.h").write_text(HANDLER)
        (package / "Main.btrc").write_text(TOOL)
        result = build.build(package, Path(cls.shared.name) / "store", jobs=4)
        if result.diagnostics:
            raise AssertionError("\n".join(map(str, result.diagnostics)))
        cls.tool = result.executable

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="btrc-process-", dir=self.shared.name)
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def start(self, *args, through: tuple[str, ...] = (), **options) -> subprocess.Popen:
        """Starts the tool, by the program `through` if there is one."""
        child = subprocess.Popen([*through, self.tool, *map(str, args)], cwd=self.dir, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True, **options)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        self.addCleanup(child.stderr.close)
        self.addCleanup(child.stdout.close)
        return child

    def run_tool(self, *args, given: str = "", limit: float = 60, env: dict[str, str] | None = None) -> str:
        done = subprocess.run([self.tool, *map(str, args)], cwd=self.dir, capture_output=True, text=True,
                              timeout=limit, input=given, env=env)
        self.assertIn(done.returncode, (0, 2), done.stderr)
        return done.stdout.removesuffix("\n")

    def beside(self, script: str) -> str:
        """What a command of the shell prints where the tool runs, which can be another device. A process has its number there."""
        return self.run_tool("shell", script).split(" ", 2)[2]

    # Child processes

    def test_a_child_reads_nothing_unless_it_is_given_something(self):
        self.assertEqual(self.run_tool("shell", "cat", given="not for the child"), "0 0 ")

    def test_a_child_that_has_ended_keeps_its_number_until_the_deadline(self):
        # The shell ends at once. What it started holds the pipe, so the run goes on until the deadline.
        ended = self.run_tool("shell", "(sleep 1; kill -0 $$ && echo there > number; sleep 60) &", "4000")
        self.assertEqual(ended, "error TimedOut {}".format(60 if sys.platform == "darwin" else 110))
        self.assertTrue((self.dir / "number").exists())

    def processes(self) -> list[tuple[int, int, str, str]]:
        """Parent, process id, state and command of every process."""
        shown = map(str.split, self.beside("ps -A -o ppid= -o pid= -o stat= -o args=").splitlines())
        return [(int(parent), int(number), state, " ".join(command)) for parent, number, state, *command in shown]

    def check_late_runs(self, kind: str, script: str, *limit: str, through: tuple[str, ...] = ()) -> int:
        """Five runs of `script`, in which `@` is a sleep, end soon after their limit and leave no sleep behind. Returns the tool's pid."""
        asleep = f"sleep {1000000 + os.getpid()}"
        child = self.start("late", script.replace("@", asleep), *limit, through=through, stdin=subprocess.PIPE)
        self.addCleanup(child.stdin.close)
        lines = [child.stdout.readline().strip() for _ in range(6)]
        for _, number, _, command in self.processes():
            if command == asleep:
                self.addCleanup(self.end, number)
        self.assertEqual(lines[:5], [kind] * 5)
        self.assertLess(int(lines[5]), 1200)
        for _ in range(100):
            left = [each for each in self.processes() if each[3] == asleep and "Z" not in each[2]]
            if not left:
                break
            time.sleep(0.01)
        self.assertEqual(left, [])
        return child.pid

    # Python that becomes the program in its arguments, which then adopts processes that have lost their parent, as process 1 does.
    ADOPTER = "import ctypes, os, sys; ctypes.CDLL(None).prctl(36, 1); os.execv(sys.argv[1], sys.argv[1:])"

    def test_a_limit_after_the_child_has_ended(self):
        for kind, script, *limit in (("TimedOut", "@ & exit 3"),
                                     ("TooMuchOutput", "(sleep 0.2; head -c 5000 /dev/zero; @) & exit 3", "1000")):
            with self.subTest(kind):
                number = self.check_late_runs(kind, script, *limit)
                # The guard of the tool ends after the tool.
                self.assertEqual([each for each in self.processes() if each[0] == number and not each[3].startswith("btrc-guard")], [])

    def test_a_child_that_ends_just_when_its_time_is_up(self):
        # It starts what it leaves behind while the run already looks for that.
        self.check_late_runs("TimedOut", "sleep 0.3; @ & exit 3")

    def test_a_deadline_ends_processes_that_keep_handing_over(self):
        # Each starts the next one and ends, so whatever a look at all of them finds is about to end. That's true for `ps` too.
        (self.dir / "hop").write_text("[ $1 = 0 ] || [ -e stop ] || { : > alive; sleep 0.002; sh hop $(($1 - 1)) & }\n")
        self.addCleanup((self.dir / "stop").touch)
        self.check_late_runs("TimedOut", "sh hop 5000 & exit 3")
        (self.dir / "alive").unlink()
        time.sleep(1)
        self.assertFalse((self.dir / "alive").exists())

    @unittest.skipUnless(sys.platform == "linux", "elsewhere process 1 adopts every process that has lost its parent")
    def test_a_deadline_ends_what_this_program_has_adopted(self):
        first = ("unshare", "-Urpf", "--mount-proc")
        for name, through in (("adopter", (sys.executable, "-c", self.ADOPTER)), ("process 1", first)):
            with self.subTest(name):
                if through == first and subprocess.run([*first, "true"], capture_output=True).returncode:
                    self.skipTest("this system lets nobody but root make a process 1")
                self.check_late_runs("TimedOut", "(@ &); @", through=through)

    @unittest.skipUnless(sys.platform == "linux", "only Linux then says that the process has ended")
    def test_a_deadline_ends_a_program_whose_first_thread_has_ended(self):
        # The system call ends only the thread that makes it.
        (self.dir / "leader").write_text(
            "import ctypes, os, platform, threading, time\n"
            "with open(f'number{os.getppid()}', 'w') as file: print(os.getpid(), file=file)\n"
            "threading.Thread(target=time.sleep, args=(60,)).start()\n"
            "ctypes.CDLL(None).syscall({'x86_64': 60, 'aarch64': 93}[platform.machine()], 0)\n")
        for script in (f"exec {sys.executable} leader", f"{sys.executable} leader & exit 0"):
            with self.subTest(script):
                self.assertRegex(self.run_tool("shell", script, "3000"), "^error TimedOut")
                [written] = self.dir.glob("number*")
                self.addCleanup(self.end, number := int(written.read_text()))
                written.unlink()
                for _ in range(100):
                    if not (gone := not Path(f"/proc/{number}").exists()):
                        time.sleep(0.02)
                self.assertTrue(gone, "its other thread still runs")

    @unittest.skipUnless(sys.platform == "linux", "elsewhere nothing has to be read")
    def test_a_deadline_does_not_wait_for_a_neighbour_that_cannot_be_read(self):
        # Of a program that this user may run but not read, Linux doesn't show the file. `sudo` is one.
        shutil.copy(shutil.which("sleep"), self.dir / "sleep")
        (self.dir / "sleep").chmod(0o111)
        for through in ((), (sys.executable, "-c", self.ADOPTER)):
            with self.subTest(through[:1]):
                wrong, millis = self.start("hidden", self.dir / "sleep", through=through).communicate(timeout=60)[0].split()
                self.assertEqual(wrong, "0")
                self.assertLess(int(millis), 1000)

    @unittest.skipIf(os.geteuid() == 0, "root may run every program")
    def test_a_program_that_this_user_may_not_run_is_passed_over(self):
        for name, mode in (("first", 0o611), ("second", 0o755)):
            (self.dir / name).mkdir()
            (self.dir / name / "tt").write_text(f"#!/bin/sh\necho {name}\n")
            (self.dir / name / "tt").chmod(mode)
        self.assertEqual(self.run_tool("program", "tt", env={"PATH": "first:second"}), "second\n")
        self.assertEqual(self.run_tool("program", "tt", env={"PATH": "first"}), "error NotFound 2")

    def test_more_output_than_the_limit_is_an_error(self):
        self.assertEqual(self.run_tool("flood", "head -c 500000000 /dev/zero"), "error TooMuchOutput 0")
        self.assertEqual(self.run_tool("flood", "head -c 500000000 /dev/zero >&2"), "error TooMuchOutput 0")
        self.assertEqual(self.run_tool("flood", "head -c 60000000 /dev/zero"), "60000000")

    def test_a_deadline_ends_what_the_child_started(self):
        self.assertRegex(self.run_tool("shell", "sleep 60 & echo $! > number; wait", "1000"), "^error TimedOut")
        self.assertFalse(self.is_running(self.number_in("number")))

    def test_a_program_that_ignores_its_children_gets_no_wrong_code(self):
        # Linux then reaps the child itself, so nobody can say how it ended. macOS still tells.
        ignored = "import os, signal, sys; signal.signal(signal.SIGCHLD, signal.SIG_IGN); os.execv(sys.argv[1], sys.argv[1:])"
        done = subprocess.run([sys.executable, "-c", ignored, self.tool, "shell", "exit 3"], cwd=self.dir,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.stdout, "3 0 \n" if sys.platform == "darwin" else f"error Other {errno.ECHILD}\n")

    def in_terminal(self, *args) -> tuple[int, int]:
        """Starts the tool as the first program of a new terminal. Returns its process id and our end of the terminal."""
        number, ours = pty.fork()
        if number == 0:
            os.chdir(self.dir)
            for number in (signal.SIGINT, signal.SIGQUIT):  # a test run in the background ignores them, a terminal's shell doesn't
                signal.signal(number, signal.SIG_DFL)
            os.execv(self.tool, [self.tool, *args])
        # macOS lets no program end whose last words nobody has read, unless its terminal is gone.
        self.addCleanup(os.waitpid, number, 0)
        self.addCleanup(os.close, ours)
        self.addCleanup(self.end, number)
        return number, ours

    def read_until(self, ours: int, want: str, times: int = 1, limit: float = 10) -> None:
        """Reads what the terminal shows, the typed text included, until `want` was there so many times."""
        text, end = "", time.monotonic() + limit
        while text.count(want) < times:
            self.assertTrue(select.select([ours], [], [], max(0, end - time.monotonic()))[0], f"no {want!r} in {text!r}")
            part = ""
            with contextlib.suppress(OSError):  # Linux says so when the program has ended
                part = os.read(ours, 1000).decode()
            self.assertTrue(part, f"it ended without {want!r} in {text!r}")
            text += part

    def number_in(self, name: str, limit: float = 30) -> int:
        """The process id that a shell writes to the file `name`."""
        file, end = self.dir / name, time.monotonic() + limit
        while not (file.exists() and file.read_text().endswith("\n")):
            self.assertLess(time.monotonic(), end, f"no file {name}")
            time.sleep(0.01)
        return int(file.read_text())

    def end(self, number: int) -> None:
        self.beside(f"kill -9 {number} 2>&1")

    def is_running(self, number: int, limit: float = 5) -> bool:
        """Whether the process still runs after `limit` seconds. Returns as soon as it has ended."""
        end = time.monotonic() + limit
        while time.monotonic() < end:
            state = self.beside(f"ps -o stat= -p {number}").strip()
            if not state or "Z" in state or "E" in state:  # macOS shows E while a program's last output waits to be read
                return False
            time.sleep(0.05)
        return True

    def test_a_child_reads_from_the_terminal(self):
        _, ours = self.in_terminal("share", "")
        os.write(ours, b"typed\n\x04")
        self.read_until(ours, "typed", times=2)
        _, ours = self.in_terminal("shell", "read word < /dev/tty; echo $word again")
        os.write(ours, b"secret\n")
        self.read_until(ours, "secret again")

    def test_control_c_ends_the_child_too(self):
        number, ours = self.in_terminal("shell", "echo $$ > number; exec sleep 60", "60000")
        child = self.number_in("number")
        self.addCleanup(self.end, child)
        os.write(ours, b"\x03")
        # On macOS the end of a terminal's first program waits until its last output is read, and holds up its child for as long.
        self.read_until(ours, "^C")
        self.assertFalse(self.is_running(number))
        self.assertFalse(self.is_running(child))

    def test_a_deadline_ends_a_process_that_has_lost_its_parent(self):
        self.assertRegex(self.run_tool("shell", "(sleep 60 & echo $! > number); sleep 60", "1000"), "^error TimedOut")
        self.assertFalse(self.is_running(self.number_in("number")))

    def test_a_deadline_leaves_others_that_hold_the_output_alone(self):
        # A program that was there before gets the child's output over a socket, as the first `ssh` to a computer does from the next.
        with socket.socket(socket.AF_UNIX) as listener:
            with contextlib.chdir(self.dir):  # macOS takes 103 bytes for a socket's path, and the folder's can be longer
                listener.bind("s")
            listener.listen()
            helper = subprocess.Popen(
                [sys.executable, "-c", "import socket, sys, time; s = socket.socket(fileno=int(sys.argv[1])); "
                 "c = s.accept()[0]; held = socket.recv_fds(c, 1, 2); c.send(b'x'); time.sleep(60)",
                 str(listener.fileno())], pass_fds=[listener.fileno()])
        self.addCleanup(helper.wait)
        self.addCleanup(helper.kill)
        give = ("import socket; c = socket.socket(socket.AF_UNIX); c.connect('s'); socket.send_fds(c, [b'x'], [1, 2]); c.recv(1); "
                "open('given', 'w').close()")
        daemon = ("import os, time; os.fork() and os._exit(0); os.setsid(); f = open('number', 'w'); print(os.getpid(), file=f); "
                  "f.close(); time.sleep(60)")
        script = f"{sys.executable} -c \"{give}\"; {sys.executable} -c \"{daemon}\"; sleep 60"
        self.assertRegex(self.run_tool("shell", script, "10000"), "^error TimedOut")
        self.assertTrue((self.dir / "given").exists())
        in_own_session = self.number_in("number")
        self.addCleanup(self.end, in_own_session)
        self.assertTrue(self.is_running(in_own_session, 1))
        self.assertIsNone(helper.poll())

    @unittest.skipUnless(sys.platform == "linux", "elsewhere process 1 adopts every process that has lost its parent")
    def test_a_deadline_leaves_a_child_alone_that_is_not_its_own_program_yet(self):
        if not shutil.which("strace"):
            real_headers.not_tested(f"{self.id()}: it needs strace, which makes the start of a program slow")
            self.skipTest("no strace")
        # Until then the child of another run is a copy of the tool and holds every pipe that the tool has. As one that adopts
        # processes, the tool has to tell it from what its own run has left behind.
        slow = ("strace", "-f", "-qq", "-o", "/dev/null", "-e", "trace=execve", "-e", "inject=execve:delay_enter=300000")
        done = subprocess.run([*slow, sys.executable, "-c", self.ADOPTER, self.tool, "beside", "(sleep 60 &); sleep 60"], cwd=self.dir,
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(done.stdout, "0 wrong\n", done.stderr)

    def test_a_deadline_ends_only_its_own_run(self):
        self.assertEqual(self.run_tool("both", "sleep 60 & wait", "(sleep 3; echo late) & sleep 2; echo now"), "TimedOut and now\nlate")

    def test_a_deadline_ends_a_run_whose_child_it_may_not_end(self):
        if not shutil.which("strace"):
            real_headers.not_tested(f"{self.id()}: it needs strace, which makes the system call fail")
            self.skipTest("no strace")
        start = time.monotonic()
        done = subprocess.run(["strace", "-qq", "-o", "/dev/null", "-e", "trace=kill,pidfd_send_signal",
                               "-e", "inject=kill,pidfd_send_signal:error=EPERM", self.tool, "shell", "exec sleep 30", "500"],
                              capture_output=True, text=True, timeout=60)
        self.assertRegex(done.stdout, "^error TimedOut")
        self.assertLess(time.monotonic() - start, 20)

    @unittest.skipIf(sys.platform == "darwin", "it can there")
    def test_a_run_on_a_linux_without_process_descriptors(self):
        if not shutil.which("strace"):
            real_headers.not_tested(f"{self.id()}: it needs strace, which makes the system call fail")
            self.skipTest("no strace")
        strace = ["strace", "-qq", "-o", self.dir / "calls", "-e", "trace=pidfd_open", "-e", "inject=pidfd_open:error=ENOSYS"]
        shown = subprocess.run([*strace, self.tool, "shell", "exec >&- 2>&-; sleep 0.3; exit 6", "20000"],
                               capture_output=True, text=True, timeout=60).stdout
        self.assertEqual(shown, "6 0 \n")
        self.assertIn("ENOSYS", (self.dir / "calls").read_text())
        late = subprocess.run([*strace, self.tool, "shell", "sleep 60", "300"], capture_output=True, text=True, timeout=30).stdout
        self.assertIn("TimedOut", late)

    def test_a_child_can_open_its_input_by_name(self):
        self.assertEqual(self.run_tool("device", "given"), "given")

    def test_the_status_of_a_child_that_writes_much(self):
        self.assertEqual(self.run_tool("status", "head -c 70000000 /dev/zero; exit 3"), "3")

    def test_a_script_that_does_not_name_its_program(self):
        script = self.dir / "script"
        script.write_text("echo ran\n")
        script.chmod(0o755)
        self.assertEqual(self.run_tool("program", script), "error Unsupported 8")

    @unittest.skipUnless(sys.platform == "darwin", "Linux opens a pipe that no other program gets in one call")
    def test_a_child_does_not_wait_for_a_neighbour(self):
        self.assertEqual(self.run_tool("neighbours", ""), "fast")

    def test_a_child_gets_no_other_descriptor(self):
        for command, output in (("shell", "0 7 closed\n"), ("spawn", "closed\n0\n")):
            with self.subTest(command), open(self.tool, "rb") as file:
                done = subprocess.run([self.tool, command, f"[ -e /dev/fd/{file.fileno()} ] && echo open || echo closed"],
                                      pass_fds=[file.fileno()], capture_output=True, text=True, timeout=60)
                self.assertEqual(done.stdout, output)

    # Python that becomes the program in its arguments, which then has descriptor 30 and may have no more than 20.
    LOWERED = ("import os, resource, sys; os.dup2(0, 30); resource.setrlimit(resource.RLIMIT_NOFILE, (20, 20)); "
               "os.execv(sys.argv[1], sys.argv[1:])")

    def test_a_child_gets_no_descriptor_above_the_limit(self):
        for command, output in (("shell", "0 7 closed\n"), ("spawn", "closed\n0\n")):
            with self.subTest(command):
                child = self.start(command, "[ -e /dev/fd/30 ] && echo open || echo closed", through=(sys.executable, "-c", self.LOWERED))
                self.assertEqual(child.communicate(timeout=60)[0], output)

    @unittest.skipUnless(sys.platform == "linux", "elsewhere the system closes them in the child")
    def test_a_program_with_no_free_descriptor_cannot_start_a_child(self):
        # It can't find out what a child would get, so it says that instead of handing something over.
        child = self.start("full", "echo started", through=(sys.executable, "-c", self.LOWERED))
        self.assertRegex(child.communicate(timeout=60)[0], "^error .* 24\n$")

    def test_a_process_of_another_program_can_be_ended(self):
        with subprocess.Popen(["sleep", "60"]) as other:
            self.addCleanup(other.kill)
            self.assertEqual(self.run_tool("end", str(other.pid)), "true true")  # though nobody has waited for it
            self.assertEqual(other.wait(60), -signal.SIGKILL)
            self.assertEqual(self.run_tool("end", str(other.pid)), "none")
        self.assertEqual(self.run_tool("end", "0"), "none")

    @unittest.skipUnless(sys.platform == "darwin", "Linux keeps them")
    def test_a_child_gets_every_byte_of_a_variable(self):
        done = subprocess.run([self.tool, "shell", "printf %s \"$ODD\" | od -An -tx1"], capture_output=True, text=True,
                              env={**os.environb, b"ODD": b"a\xff\xfe"}, timeout=60)
        self.assertEqual(done.stdout.split()[2:], ["61", "ff", "fe"])

    # Memory and streams

    def test_a_clock_read_and_a_question_about_a_file_allocate_nothing(self):
        (self.dir / "file").write_text("a file")
        clocks, open_files, _, _ = self.run_tool("allocations", "file").split()
        self.assertEqual((clocks, open_files), ("0", "0"))

    def test_a_sample_allocates_little(self):
        # On Linux two byte ranges of five each: the file's text, and its path for C.
        self.assertLessEqual(int(self.run_tool("sample", "")), 10)

    def test_the_peak_of_memory_is_of_this_program(self):
        ballast = bytearray(b"x") * 200 * 2**20  # Linux counts it for a program that is started from here
        self.assertLess(int(self.run_tool("peak", "")), 50)
        del ballast

    def test_programs_are_found_without_the_variable_path(self):
        self.assertRegex(self.run_tool("which", "sh", "/", env={}), r"^/\S*/sh 3$")

    def test_the_clock_stands_still_while_the_machine_sleeps(self):
        clock = time.CLOCK_UPTIME_RAW if sys.platform == "darwin" else time.CLOCK_MONOTONIC
        before = time.clock_gettime_ns(clock)
        shown = int(self.run_tool("clock", ""))
        self.assertTrue(before <= shown <= time.clock_gettime_ns(clock), (before, shown))

    def test_a_long_sleep_is_one_call(self):
        if not shutil.which("strace"):
            real_headers.not_tested(f"{self.id()}: it needs strace, which counts the calls")
            self.skipTest("no strace")
        calls = self.dir / "calls"
        # Clock.pause waits on a private futex on Linux. Count any extra sleeps too.
        done = subprocess.run(["strace", "-qq", "-o", calls, "-e", "trace=futex,nanosleep,clock_nanosleep",
                               self.tool, "sleep", "2200000000"], check=True, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.stdout, "asleep\ntrue\n")
        waits = [line for line in calls.read_text().splitlines() if "FUTEX_WAIT" in line or "nanosleep(" in line]
        self.assertEqual(len(waits), 1, waits)

    def test_a_signal_does_not_shorten_a_sleep(self):
        child = self.start("sleep", 500_000_000)
        self.assertEqual(child.stdout.readline(), "asleep\n")
        for _ in range(5):
            time.sleep(0.03)
            child.send_signal(signal.SIGUSR1)
        self.assertEqual(child.communicate(timeout=60), ("true\n", ""))
        self.assertEqual(child.returncode, 0)

    def test_memory_that_was_given_back_no_longer_counts(self):
        with open(self.dir / "zeros", "wb") as file:
            for _ in range(200):
                file.write(bytes(1_000_000))
        mapped, now, peak = map(int, self.run_tool("memory", "zeros").split())
        self.assertGreater(mapped, 200_000_000)
        self.assertGreaterEqual(peak, mapped)
        self.assertLess(now, 100_000_000)

    def test_console_and_stdio_keep_their_order(self):
        self.assertEqual(self.run_tool("mixed", ""), "one\ntwo\nthree")
        # With a window a thread writes what `Console` prints.
        self.assertEqual(self.run_tool("mixed", "thread").splitlines(), [*map(str, range(30000)), "one", "two", "three"])

    def test_a_child_writes_after_what_was_printed_before_it(self):
        self.assertEqual(self.run_tool("shared", "echo two"), "one\ntwo\nthree")
        self.assertEqual(self.run_tool("shared", "echo two", "thread"), "one\ntwo\nthree")

    def test_a_character_that_arrives_in_parts_is_read_whole(self):
        child = self.start("read", "4096", stdin=subprocess.PIPE)
        self.addCleanup(child.stdin.close)
        os.write(child.stdin.fileno(), b"a\xe2")
        self.assertEqual(child.stdout.readline(), "[a]\n")
        for part in (b"\x82", b"\xac b\xff"):
            os.write(child.stdin.fileno(), part)
            time.sleep(0.5)
        self.assertEqual(child.stdout.readline(), "[\u20ac b\ufffd]\n")
        os.write(child.stdin.fileno(), b"\xc3")
        self.assertEqual(child.communicate(timeout=60)[0], "[\ufffd]\n")

    def test_a_short_read_returns_whole_characters(self):
        self.assertEqual(self.run_tool("read", "1", given="a\u20acb"), "[a]\n[\u20ac]\n[b]")

    # Files

    def test_a_folder_that_cannot_be_read_to_its_end_is_an_error(self):
        if not shutil.which("strace"):
            real_headers.not_tested(f"{self.id()}: it needs strace, which makes the system call fail")
            self.skipTest("no strace")
        (self.dir / "files").mkdir()
        for i in range(3000):
            (self.dir / "files" / f"a file with a long name, number {i}").touch()
        done = subprocess.run(["strace", "-f", "-qq", "-o", "/dev/null", "-e", "trace=getdents64",
                               "-e", "inject=getdents64:error=EIO:when=2", self.tool, "list", self.dir / "files"],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.stdout, f"error Other {errno.EIO}\n")

    def test_a_file_that_is_too_large_to_map_says_so(self):
        with open(self.dir / "huge", "wb") as file:
            for bits in (57, 52, 48):  # more than a program can address, and what the file system allows
                with contextlib.suppress(OSError):
                    file.truncate(1 << bits)
                    break
            else:
                self.fail("no file is that long here")
        self.assertEqual(self.run_tool("map", "huge"), f"error Other {errno.ENOMEM}")

    @unittest.skipIf(os.geteuid() == 0, "root may read every folder")
    def test_a_folder_that_may_be_written_but_not_read_takes_a_copy(self):
        (self.dir / "from").write_text("new")
        box = self.dir / "box"
        box.mkdir()
        (box / "to").write_text("old")
        box.chmod(0o300)
        self.addCleanup(box.chmod, 0o700)
        self.assertEqual(self.run_tool("copy", "from", "box/to"), "3")
        self.assertEqual((box / "to").read_text(), "new")

    def test_a_running_program_can_be_replaced(self):
        shutil.copy(shutil.which("sleep"), self.dir / "program")
        (self.dir / "program").chmod(0o755)
        running = subprocess.Popen([self.dir / "program", "60"], stdout=subprocess.DEVNULL)
        self.addCleanup(running.wait)
        self.addCleanup(running.kill)
        (self.dir / "newer").write_text("new")
        self.assertEqual(self.run_tool("copy", "newer", "program"), "3")

    def test_a_folder_is_not_a_file(self):
        (self.dir / "folder").mkdir()
        for command in ("openRead", "remove", "copy"):
            with self.subTest(command):
                self.assertRegex(self.run_tool(command, "folder", "other"), "^error IsDirectory")

    def test_names_that_mean_something_else_on_windows_are_not_safe(self):
        for name in ("NUL", "sub/NUL", "aux.txt", "COM1", "com9.log", "LPT\u00b9", "CONIN$", "ab:c", "a/b:stream", "a.", "a /b"):
            with self.subTest(name):
                self.assertEqual(self.run_tool("isSafe", name), "false")
        for name in ("a/b.txt", "COM10", "nulls", "console", "a.b/.c", "./a", "a..b", "..a/b"):
            with self.subTest(name):
                self.assertEqual(self.run_tool("isSafe", name), "true")

    def test_a_name_with_two_dots_can_lead_out_through_a_link(self):
        outside, inside = self.dir / "outside", self.dir / "archive"
        (outside / "folder").mkdir(parents=True)
        inside.mkdir()
        (outside / "secret").write_text("theirs")
        (inside / "a").symlink_to(outside / "folder")
        self.assertEqual((inside / "a/../secret").read_text(), "theirs")
        for name in ("a/../secret", "a/..", "..", "../a", "a/b/../../c", "./a/../b", "a/./../b"):
            with self.subTest(name):
                self.assertEqual(self.run_tool("isSafe", name), "false")


if __name__ == "__main__":
    unittest.main()
