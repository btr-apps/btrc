"""Child processes, memory use, the standard streams and a few file calls of `Library.System`, checked from outside by Python.

One small btrc program runs one operation per command, as in `test_system_files`.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_system_process
"""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from btrc import build
from tests import real_headers

TOOL = r"""import Library.System.Clock;
import Library.System.Directory;
import Library.System.Env;
import Library.System.Error;
import Library.System.File;
import Library.System.MappedFile;
import Library.System.Path;
import Library.System.Process;
import Library.System.ProcessMetrics;
import Library.System.Terminal;
import ProcessTool.RawSignal;

/// Reads a byte of each page of the file through a mapping, which then goes away with its memory.
i64 readMapped(string path) {
	MappedFile mapped = MappedFile.openReadOnly(path);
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

void run(string command, string a, string b) {
	if (command == "shell") {
		ProcessOutput out = Process.run("/bin/sh", ["-c", a], timeoutMs = b.isEmpty ? null : i32(b.parseI64() || 0));
		Console.print(f"{out.exitCode} {out.stdout.length} {out.stdout.trim()}");
	} else if (command == "flood") {
		Console.print(Process.run("/bin/sh", ["-c", a]).stdout.length);
	} else if (command == "share") {
		Console.print(Process.run("cat", shareStdin = true).stdout);
	} else if (command == "feed") {
		MemoryRange<u8> given = MemoryRange.allocate<u8>(i64(a.parseI64() || 0));
		given.fill('x');
		Console.print(Process.run("cat", stdinData = given).stdout.length);
		Console.print(Process.runStatus("true", stdinData = given));
	} else if (command == "allocations") {
		i64 start = Runtime.allocationCount();
		i64 sum = 0;
		for (i32 i = 0; i < 100; i += 1) {
			sum += Clock.monotonicNanos() & 1;
			sum += Clock.realtimeNanos() & 1;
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
	} else if (command == "sample") {
		ProcessMetrics.sample();
		i64 start = Runtime.allocationCount();
		ProcessMetrics.sample();
		Console.print(Runtime.allocationCount() - start);
	} else if (command == "which") {
		Console.print(f"{Process.findExecutable(a) || "none"} {Process.runStatus(a, ["-c", "exit 3"], cwd = b)}");
	} else if (command == "sleep") {
		OnSignal handler = OnSignal((i32 number) => {});
		try {
			SignalAction action = SignalAction();
			action.setHandler(handler);
			sigaction(i32(SIGUSR1()), action, null);
			i64 nanos = i64(a.parseI64() || 0);
			i64 start = Clock.monotonicNanos();
			Console.print("asleep");
			Stdio.writeStdout("");
			Clock.sleepNanos(nanos);
			Console.print(Clock.monotonicNanos() - start >= nanos);
		} finally {
			handler.close();
		}
	} else if (command == "memory") {
		i64 mapped = readMapped(a);
		ProcessSnapshot now = ProcessMetrics.sample();
		Console.print(f"{mapped} {now.rssBytes} {now.peakRssBytes}");
	} else if (command == "mixed") {
		Console.print("one");
		Stdio.writeStdout("two\n");
		Console.print("three");
		Stdio.writeStderr("");
	} else if (command == "read") {
		string text = Stdio.readStdin(i64(a.parseI64() || 0));
		while (!text.isEmpty) {
			Console.print(f"[{text}]");
			text = Stdio.readStdin(i64(a.parseI64() || 0));
		}
	} else if (command == "list") {
		Console.print(Directory.list(a).length);
	} else if (command == "copy") {
		Console.print(File.copy(a, b));
	} else if (command == "map") {
		MappedFile.openReadOnly(a).close();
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

string kindName(SystemErrorKind kind) {
	switch (kind) {
		case SystemErrorKind.NotFound:
			return "NotFound";
		case SystemErrorKind.PermissionDenied:
			return "PermissionDenied";
		case SystemErrorKind.IsDirectory:
			return "IsDirectory";
		case SystemErrorKind.TimedOut:
			return "TimedOut";
		default:
			return f"of kind {i32(kind)}";
	}
}

i32 main() {
	Vector<string> args = Runtime.args();
	try {
		run(args[1], args[2], args.length > 3 ? args[3] : "");
	} catch (SystemError e) {
		Console.print(f"error {kindName(e.kind)} {e.osCode}");
		return 2;
	}
	return 0;
}
"""

# A handler for one signal, which `Library.System` has no call for.
TOOL_BINDINGS = """[[native.bindings]]
module = "ProcessTool.RawSignal"
conventions = "posix"
sdk-header = ["signal.h"]
symbols = ["sigaction", "SIGUSR1"]
[native.bindings.overrides.sigaction]
status = "errno"
[native.bindings.overrides.sigaction.parameters]
arg2 = "nullable"

[[native.bindings.callbacks]]
name = "OnSignal"
contextless = true
params = [{ name = "number", c-type = "int", type = "i32" }]

[[native.bindings.records]]
name = "SignalAction"
c-type = "struct sigaction"
fields = [{ name = "sa_handler", btrc = "setHandler", kind = "callback", callback = "OnSignal", fn-c-type = "void (*)(int)" }]
"""


class TestSystemProcess(unittest.TestCase):
    """Each test has its own `self.dir`. `run_tool` returns the program's output, or `error <kind> <code>`."""

    @classmethod
    def setUpClass(cls):
        cls.shared = tempfile.TemporaryDirectory(prefix="btrc-process-")
        cls.addClassCleanup(cls.shared.cleanup)
        package = Path(cls.shared.name) / "ProcessTool"
        package.mkdir()
        (package / "package.btrd").write_text(
            "package ProcessTool;\ndependency Library.Core;\ndependency Library.System;\n")
        (package / "btrc.toml").write_text(TOOL_BINDINGS)
        (package / "Main.btrc").write_text(TOOL)
        result = build.build(package, Path(cls.shared.name) / "store", jobs=4)
        if result.diagnostics:
            raise AssertionError("\n".join(map(str, result.diagnostics)))
        cls.tool = result.executable

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="btrc-process-", dir=self.shared.name)
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def start(self, *args, **options) -> subprocess.Popen:
        child = subprocess.Popen([self.tool, *map(str, args)], cwd=self.dir, stdout=subprocess.PIPE,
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

    # Child processes

    def test_a_child_reads_nothing_unless_it_is_given_something(self):
        self.assertEqual(self.run_tool("shell", "cat", given="not for the child"), "0 0 ")

    def test_a_child_that_has_ended_keeps_its_number_until_the_deadline(self):
        # The shell ends at once. What it started holds the pipe, so the run goes on until the deadline.
        child = self.start("shell", "echo $$ > number; sleep 60 &", "4000")
        number = self.dir / "number"
        while not (number.exists() and number.read_text().endswith("\n")):
            time.sleep(0.01)
        time.sleep(1)
        self.assertIsNone(child.poll(), "the machine is too slow for this test")
        os.kill(int(number.read_text()), 0)
        self.assertEqual(child.communicate(timeout=60)[0], "error TimedOut {}\n".format(60 if sys.platform == "darwin" else 110))

    def test_more_output_than_the_limit_is_an_error(self):
        self.assertEqual(self.run_tool("flood", "head -c 500000000 /dev/zero"), "error of kind 11 0")
        self.assertEqual(self.run_tool("flood", "head -c 500000000 /dev/zero >&2"), "error of kind 11 0")
        self.assertEqual(self.run_tool("flood", "head -c 60000000 /dev/zero"), "60000000")

    def test_a_child_reads_what_it_is_given(self):
        self.assertEqual(self.run_tool("share", "", given="shared"), "shared")
        # More than a pipe holds in both directions, and then a child that doesn't read it.
        self.assertEqual(self.run_tool("feed", "5000000"), "5000000\n0")
        self.assertEqual(self.run_tool("feed", "0"), "0\n0")

    def test_a_deadline_ends_what_the_child_started(self):
        self.assertRegex(self.run_tool("shell", "sleep 60 & echo $! > number; wait", "1000"), "^error TimedOut")
        number = int((self.dir / "number").read_text())
        for _ in range(500):
            try:
                os.kill(number, 0)
            except ProcessLookupError:
                return
            time.sleep(0.01)
        self.fail("what the child started still runs")

    def test_a_program_that_ignores_its_children_gets_no_wrong_code(self):
        # Linux then reaps the child itself, so nobody can say how it ended. macOS still tells.
        ignored = "import os, signal, sys; signal.signal(signal.SIGCHLD, signal.SIG_IGN); os.execv(sys.argv[1], sys.argv[1:])"
        done = subprocess.run([sys.executable, "-c", ignored, self.tool, "shell", "exit 3"], cwd=self.dir,
                              capture_output=True, text=True, timeout=60)
        self.assertIn(done.stdout, ("3 0 \n",) if sys.platform == "darwin" else ("error of kind 11 10\n",))

    # Memory and streams

    def test_a_clock_read_and_a_question_about_a_file_allocate_nothing(self):
        clocks, open_files, _, _ = self.run_tool("allocations", self.tool).split()
        self.assertEqual((clocks, open_files), ("0", "0"))

    def test_a_sample_allocates_little(self):
        # On Linux two byte ranges of five each: the file's text, and its path for C.
        self.assertLessEqual(int(self.run_tool("sample", "")), 10)

    def test_programs_are_found_without_the_variable_path(self):
        self.assertRegex(self.run_tool("which", "sh", "/", env={}), r"^/\S*/sh 3$")

    def test_a_signal_does_not_shorten_a_sleep(self):
        child = self.start("sleep", 500_000_000)
        self.assertEqual(child.stdout.readline(), "asleep\n")
        for _ in range(5):
            time.sleep(0.03)
            child.send_signal(signal.SIGUSR1)
        self.assertEqual(child.communicate(timeout=60), ("true\n", ""))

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

    def test_a_character_that_arrives_in_parts_is_read_whole(self):
        child = self.start("read", "4096", stdin=subprocess.PIPE)
        self.addCleanup(child.stdin.close)
        for part in (b"a\xe2", b"\x82", b"\xac b\xff", b"\xc3"):
            os.write(child.stdin.fileno(), part)
            time.sleep(0.5)
        self.assertEqual(child.communicate(timeout=60)[0], "[a]\n[\u20ac b\ufffd]\n[\ufffd]\n")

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
        self.assertEqual(done.stdout, "error of kind 11 5\n")

    def test_a_file_that_is_too_large_to_map_says_so(self):
        with open(self.dir / "huge", "wb") as file:
            for bits in (57, 52, 48):  # more than a program can address, and what the file system allows
                with contextlib.suppress(OSError):
                    file.truncate(1 << bits)
                    break
            else:
                self.fail("no file is that long here")
        self.assertEqual(self.run_tool("map", "huge"), "error of kind 11 12")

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
        for name in ("a/b.txt", "COM10", "nulls", "console", "a.b/.c", "./a", "a/../b"):
            with self.subTest(name):
                self.assertEqual(self.run_tool("isSafe", name), "true")


if __name__ == "__main__":
    unittest.main()
