"""Child processes, memory use, the standard streams and a few file calls of `Library.System`, checked from outside by Python.

One small btrc program runs one operation per command, as in `test_system_files`.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_system_process
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from btrc import build

TOOL = r"""import Library.System.Directory;
import Library.System.Env;
import Library.System.Error;
import Library.System.File;
import Library.System.MappedFile;
import Library.System.Path;
import Library.System.Process;
import Library.System.ProcessMetrics;
import Library.System.Terminal;

/// Fills this much memory and gives it back.
void useMemory(i64 bytes) {
	MemoryRange<u8> big = MemoryRange.allocate<u8>(bytes);
	for (i64 at = 0; at < bytes; at += 4096) {
		big[at] = 1;
	}
}

void run(string command, string a, string b) {
	if (command == "shell") {
		ProcessOutput out = Process.run("/bin/sh", ["-c", a], timeoutMs = b.isEmpty ? null : i32(b.parseI64() || 0));
		Console.print(f"{out.exitCode} {out.stdout.length} {out.stdout.trim()}");
	} else if (command == "flood") {
		Console.print(Process.run("/bin/sh", ["-c", a]).stdout.length);
	} else if (command == "memory") {
		useMemory(200000000);
		Console.print(ProcessMetrics.sample().rssBytes);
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

    def run_tool(self, *args, given: str = "", limit: float = 60) -> str:
        done = subprocess.run([self.tool, *map(str, args)], cwd=self.dir, capture_output=True, text=True,
                              timeout=limit, input=given)
        self.assertIn(done.returncode, (0, 2), done.stderr)
        return done.stdout.removesuffix("\n")

    # Child processes

    @unittest.expectedFailure
    # The child reads the input of the program that started it.
    def test_a_child_reads_nothing_unless_it_is_given_something(self):
        self.assertEqual(self.run_tool("shell", "cat", given="not for the child"), "0 0 ")

    @unittest.expectedFailure
    # The number is free by then, so another process could have it: SIGKILL would end that one.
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

    @unittest.expectedFailure
    # It keeps all of it, however much that is, and doesn't look at the clock while there is something to read.
    def test_more_output_than_the_limit_is_an_error(self):
        self.assertEqual(self.run_tool("flood", "head -c 500000000 /dev/zero"), "error of kind 11 0")
        self.assertEqual(self.run_tool("flood", "head -c 500000000 /dev/zero >&2"), "error of kind 11 0")
        self.assertEqual(self.run_tool("flood", "head -c 60000000 /dev/zero"), "60000000")

    # Memory and streams

    @unittest.expectedFailure
    # It's the most that the program has used so far, except on Windows.
    def test_memory_that_was_given_back_no_longer_counts(self):
        self.assertLess(int(self.run_tool("memory", "")), 150_000_000)

    @unittest.expectedFailure
    # What Console.print wrote stays in its buffer meanwhile, so "two" comes first.
    def test_console_and_stdio_keep_their_order(self):
        self.assertEqual(self.run_tool("mixed", ""), "one\ntwo\nthree")

    @unittest.expectedFailure
    # Each part of the character is a text of its own.
    def test_a_character_that_arrives_in_parts_is_read_whole(self):
        child = self.start("read", "4096", stdin=subprocess.PIPE)
        self.addCleanup(child.stdin.close)
        for part in (b"a\xe2", b"\x82", b"\xac b\xff", b"\xc3"):
            os.write(child.stdin.fileno(), part)
            time.sleep(0.5)
        self.assertEqual(child.communicate(timeout=60)[0], "[a]\n[\u20ac b\ufffd]\n[\ufffd]\n")

    @unittest.expectedFailure
    # It returns one byte of the character at a time.
    def test_a_short_read_returns_whole_characters(self):
        self.assertEqual(self.run_tool("read", "1", given="a\u20acb"), "[a]\n[\u20ac]\n[b]")

    # Files

    @unittest.expectedFailure
    # The error looks like the end of the folder: the list is just shorter.
    def test_a_folder_that_cannot_be_read_to_its_end_is_an_error(self):
        if not shutil.which("strace"):
            self.fail("NOT TESTED: strace, which makes the system call fail, is not here")
        (self.dir / "files").mkdir()
        for i in range(3000):
            (self.dir / "files" / f"a file with a long name, number {i}").touch()
        done = subprocess.run(["strace", "-f", "-qq", "-o", "/dev/null", "-e", "trace=getdents64",
                               "-e", "inject=getdents64:error=EIO:when=2", self.tool, "list", self.dir / "files"],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.stdout, "error of kind 11 5\n")

    @unittest.expectedFailure
    # Every failure is reported as "invalid argument" (22).
    def test_a_file_that_is_too_large_to_map_says_so(self):
        with open(self.dir / "huge", "wb") as file:
            try:
                file.truncate(1 << 57)
            except OSError:
                self.fail("NOT TESTED: this file system has no files of that length")
        self.assertEqual(self.run_tool("map", "huge"), "error of kind 11 12")

    @unittest.skipIf(os.geteuid() == 0, "root may read every folder")
    @unittest.expectedFailure
    # The folder is opened for reading, which a copy has no use for.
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
        running = subprocess.Popen([self.dir / "program", "60"], stdout=subprocess.DEVNULL)
        self.addCleanup(running.wait)
        self.addCleanup(running.kill)
        (self.dir / "newer").write_text("new")
        self.assertEqual(self.run_tool("copy", "newer", "program"), "3")

    if sys.platform.startswith("linux"):
        # It fails with "text file busy".
        test_a_running_program_can_be_replaced = unittest.expectedFailure(test_a_running_program_can_be_replaced)

    @unittest.expectedFailure
    # Opening works on every POSIX system, and removing is "permission denied" on a Mac.
    def test_a_folder_is_not_a_file(self):
        (self.dir / "folder").mkdir()
        for command in ("openRead", "remove", "copy"):
            with self.subTest(command):
                self.assertRegex(self.run_tool(command, "folder", "other"), "^error IsDirectory")

    @unittest.expectedFailure
    # Windows would open a device, a stream of another file, or a file with a shorter name.
    def test_names_that_mean_something_else_on_windows_are_not_safe(self):
        for name in ("NUL", "sub/NUL", "aux.txt", "COM1", "com9.log", "LPT\u00b9", "CONIN$", "ab:c", "a/b:stream", "a.", "a /b"):
            with self.subTest(name):
                self.assertEqual(self.run_tool("isSafe", name), "false")
        for name in ("a/b.txt", "COM10", "nulls", "console", "a.b/.c", "./a", "a/../b"):
            with self.subTest(name):
                self.assertEqual(self.run_tool("isSafe", name), "true")


if __name__ == "__main__":
    unittest.main()
