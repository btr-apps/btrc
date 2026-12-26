"""Passwords from the terminal: nothing of them is shown, and the terminal is what it was, however the program ends.

    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest test_system_password
"""

from __future__ import annotations

import contextlib
import os
import pty
import secrets
import select
import signal
import subprocess
import sys
import tempfile
import termios
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import shared_tools
from btrc.build import build
from manifests import manifest
from test_net_limits import LimitsTestCase
from tests import native_sdks, real_headers

PROMPT = "Password: "
# So many seconds a program has for its next step, on a machine with much other work.
WAIT = 120
PROGRAM = """import Library.Core.Bytes.Hex;
import Library.Core.Concurrency.Task;
import Library.Core.Memory.Runtime;
import Library.Core.Text.SecretText;
import Library.Core.Time.Clock;
import Library.System.{Signal, SignalListener, Terminal};

void ask(i64 count) {
	for (i64 i = 0; i < count; i += 1) {
		try {
			SecretText? password = Stdio.readPassword("Password: ", 16);
			Console.print(password == null ? "none" : f"{password} {Hex.encode(password.bytes)}");
		} catch (FormatError e) {
			Console.print(e.message());
		}
	}
}

/// A call that breaks this ends the program with an exit status.
@requires(count > 0) i64 moreThanNone(i64 count) {
	return count;
}

void main() {
	switch (Runtime.arg(1)) {
		case "listens":
			SignalListener signals = SignalListener([Signal.SIGINT]);
			try {
				ask(1);
				Console.print(signals.next(20000) == Signal.SIGINT);
			} finally {
				signals.close();
			}
		case "threads":
			Vector<VoidTask> others = [];
			for (i64 i = 0; i < 3; i += 1) {
				others.push(spawn(() => {
					Clock.sleepMillis(600000);
				}));
			}
			ask(1);
		case "ends":
			i64 none = Runtime.arg(2).length;
			VoidTask _ending = spawn(() => {
				Clock.sleepMillis(3000);
				Console.print(moreThanNone(none));
			});
			ask(1);
		case "keeps", "drops":
			SecretText? kept = Stdio.readPassword("Password: ");
			if (Runtime.arg(1) == "drops") {
				kept = null;
			}
			Console.print("ready");
			SecretText? _wait = Stdio.readPassword("");
			Console.print(kept == null);
		case "reads":
			ask(1);
			Console.print(Stdio.readStdin());
		default:
			ask(2);
	}
}
"""

# Starts a program in a process group of its own, as a shell does, says when it's stopped, and lets it go on after a second.
SHELL = """import os, signal, sys, time
signal.signal(signal.SIGTTOU, signal.SIG_IGN)
pid = os.fork()
if not pid:
    os.setpgid(0, 0)
    os.tcsetpgrp(0, os.getpid())
    signal.signal(signal.SIGTTOU, signal.SIG_DFL)
    os.execv(sys.argv[1], sys.argv[1:])
_, status = os.waitpid(pid, os.WUNTRACED)
os.tcsetpgrp(0, os.getpgrp())
print("stopped", os.WIFSTOPPED(status) and os.WSTOPSIG(status) == signal.SIGTSTP, flush=True)
time.sleep(1)
os.tcsetpgrp(0, pid)
os.kill(-pid, signal.SIGCONT)
_, status = os.waitpid(pid, 0)
os.tcsetpgrp(0, os.getpgrp())
sys.exit(os.waitstatus_to_exitcode(status))
"""


class TestPasswords(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        cls.package = Path(cls.folder.name) / "Asking"
        cls.package.mkdir()
        (cls.package / "btrc.toml").write_text(manifest("Asking", "Library.Core", "Library.System"))
        (cls.package / "Main.btrc").write_text(PROGRAM)
        cls.program = cls.built()

    @classmethod
    def built(cls) -> str:
        made = build(cls.package, Path(cls.folder.name) / "store", jobs=4)
        if made.diagnostics:
            raise AssertionError("\n".join(made.diagnostics))
        return str(made.executable)

    def setUp(self) -> None:
        self.shown = b""

    def start(self, *words: str, shell: bool = False) -> None:
        """Starts the program in a session of its own, whose terminal it reads from."""
        command = [sys.executable, "-B", "-c", SHELL] if shell else []
        self.pid, self.terminal = pty.fork()
        if self.pid == 0:
            # A shell that runs the tests in the background ignores these, and programs that it starts do so too.
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            signal.signal(signal.SIGQUIT, signal.SIG_DFL)
            os.execv((command or [self.program])[0], [*command, self.program, *words])
        self.addCleanup(self.stop, self.pid, self.terminal)
        self.before = termios.tcgetattr(self.terminal)

    def stop(self, pid: int, terminal: int) -> None:
        with contextlib.suppress(ProcessLookupError, ChildProcessError):
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
        os.close(terminal)

    def read(self, seconds: float) -> None:
        """Adds what the terminal shows. When no program has it open any more, Linux says so with an error."""
        if select.select([self.terminal], [], [], seconds)[0]:
            with contextlib.suppress(OSError):
                self.shown += os.read(self.terminal, 4096)

    def until(self, wanted: bytes) -> None:
        end = time.monotonic() + WAIT
        while wanted not in self.shown:
            self.assertGreater(end, time.monotonic(), self.shown)
            self.read(0.1)

    def ask(self) -> None:
        """Waits until the program has asked. The terminal shows nothing by then."""
        self.shown = b""
        self.until(PROMPT.encode())
        self.assertFalse(termios.tcgetattr(self.terminal)[3] & termios.ECHO)

    def type(self, keys: str) -> None:
        os.write(self.terminal, keys.encode())

    def is_as_before(self) -> None:
        self.assertEqual(self.before, termios.tcgetattr(self.terminal))

    def ended(self) -> int:
        """How the program ended, which it does while the terminal still has a reader."""
        end = time.monotonic() + WAIT
        while True:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                return status
            self.assertGreater(end, time.monotonic(), self.shown)
            self.read(0.05)

    def test_what_is_typed(self) -> None:
        self.start("asks")
        self.ask()
        self.type("öpen\x7f\x7fen!\n")
        self.until("(secret) c3b670656e21\r\n".encode())
        self.assertTrue(self.shown.startswith(f"{PROMPT}\r\n(secret) c3b670656e21\r\n".encode()), self.shown)
        if self.shown.count(PROMPT.encode()) < 2:
            self.until(b"\r\n" + PROMPT.encode())
        self.type("0123456789abcdefg\n")
        self.until(b"at most 16 bytes")
        self.assertNotIn(b"0123", self.shown)
        self.assertEqual(0, self.ended())
        self.is_as_before()

    def test_the_end_of_the_input(self) -> None:
        self.start("listens")
        self.ask()
        self.type("\x04")
        self.until(b"none\r\n")
        self.is_as_before()

    def test_keys_that_end_the_program(self) -> None:
        for words in ("asks", "threads"):
            for keys, number in (("abc\x03", signal.SIGINT), ("abc\x1c\n", signal.SIGQUIT)):
                with self.subTest(words=words, signal=number.name):
                    self.start(words)
                    self.ask()
                    self.type(keys)
                    status = self.ended()
                    self.assertTrue(os.WIFSIGNALED(status) and os.WTERMSIG(status) == number, (status, self.shown))
                    self.is_as_before()

    def test_a_listener_takes_ctrl_c(self) -> None:
        self.start("listens")
        self.ask()
        self.type("abc\x03")
        self.until(b"none\r\ntrue\r\n")
        self.assertEqual(0, self.ended())
        self.is_as_before()

    def test_a_program_that_is_stopped_asks_again(self) -> None:
        self.start("reads", shell=True)
        self.ask()
        self.type("abc\x1a")
        self.until(b"stopped True\r\n")
        self.is_as_before()
        self.ask()
        self.type("de\n")
        self.until(b"(secret) 6465\r\n")
        self.type("the rest\n")
        self.assertEqual(0, self.ended())
        self.is_as_before()

    def test_another_thread_ends_the_program(self) -> None:
        self.start("ends", "")
        self.ask()
        self.assertGreater(os.waitstatus_to_exitcode(self.ended()), 0)
        self.is_as_before()

    def test_the_password_leaves_nothing_in_memory(self) -> None:
        if not sys.platform.startswith("linux"):
            self.skipTest("only Linux shows a program's memory without a debugger")
        shared_tools.without_sanitizer("it takes terabytes of addresses, too many to read them all")
        with shared_tools.nothing_given_back(Path(self.folder.name)):
            program = self.built()
        password = secrets.token_hex(24)
        pieces = [password[at:at + 8].encode() for at in range(0, len(password) - 7, 4)]
        for step in ("keeps", "drops"):
            for terminal in (True, False):
                with self.subTest(step=step, terminal=terminal):
                    above, below = pty.openpty() if terminal else os.pipe()[::-1]
                    child = subprocess.Popen([program, step], stdin=below, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                    try:
                        if terminal:
                            end = time.monotonic() + WAIT
                            while termios.tcgetattr(above)[3] & termios.ECHO:
                                self.assertGreater(end, time.monotonic())
                                time.sleep(0.01)
                        os.write(above, f"{password}\n".encode())
                        self.assertEqual(b"ready\n", child.stdout.readline())
                        held = shared_tools.memory_of(child)
                    finally:
                        child.kill()
                        child.communicate()
                        os.close(above)
                        os.close(below)
                    found = [piece for piece in pieces if piece in held]
                    self.assertEqual(pieces if step == "keeps" else [], found)

    def test_another_program_gives_it(self) -> None:
        ran = subprocess.run([self.program, "reads"], input="öpen!\r\nthe rest\n".encode(), capture_output=True, timeout=WAIT)
        self.assertEqual("(secret) c3b670656e21\nthe rest\n\n", ran.stdout.decode())
        self.assertEqual(b"", ran.stderr)
        ran = subprocess.run([self.program, "asks"], input=b"last", capture_output=True, timeout=WAIT)
        self.assertEqual(b"(secret) 6c617374\nnone\n", ran.stdout)



# What a console of Windows has to do for the test: this program gives itself one, and presses keys in it.
CONSOLE = """
[[native.bindings]]
module = "AskingOnWindows.RawConsole"
os = ["windows"]
conventions = "windows"
sdk-header = ["windows.h"]
symbols = [
	"FreeConsole", "AllocConsole", "SetStdHandle", "STD_INPUT_HANDLE", "CreateFileW", "GENERIC_READ", "GENERIC_WRITE", "FILE_SHARE_READ",
	"FILE_SHARE_WRITE", "OPEN_EXISTING", "GetConsoleMode", "ENABLE_ECHO_INPUT", "WriteConsoleInputW", "GenerateConsoleCtrlEvent",
	"CTRL_C_EVENT", "KEY_EVENT",
]

[native.bindings.resources]
ConsoleInput = { types = ["HANDLE"], ownership = "borrowed", send = true }

[native.bindings.overrides.CreateFileW]
status = "invalidWin"
[native.bindings.overrides.CreateFileW.parameters]
arg0 = "wide_text"
arg3 = "nullable"
arg6 = "nullable"
[native.bindings.overrides.GetConsoleMode.parameters]
arg1 = "out"
[native.bindings.overrides.WriteConsoleInputW.parameters]
arg3 = "out"

[native.bindings.fields]
"INPUT_RECORD.Event" = "memory"
"""
ON_WINDOWS = """import AskingOnWindows.RawConsole;
import Library.Core.Bytes.{Bytes, Hex};
import Library.Core.Concurrency.Task;
import Library.Core.Memory.Runtime;
import Library.Core.Text.{SecretText, UTF8};
import Library.Core.Time.Clock;
import Library.System.{Signal, SignalListener, Terminal};

ConsoleInput openInput() {
	return CreateFileW(UTF8.encodeUTF16UnitsNullTerminated("CONIN$"), u32(GENERIC_READ() | GENERIC_WRITE()), u32(FILE_SHARE_READ() | FILE_SHARE_WRITE()), null, u32(OPEN_EXISTING()), 0, null);
}

bool isShown(ConsoleInput input) {
	return (GetConsoleMode(input) & u32(ENABLE_ECHO_INPUT())) != 0;
}

/// Presses and releases a key for each of `keys`, as soon as the console shows nothing.
@send void typeHidden(string keys) {
	ConsoleInput input = openInput();
	while (isShown(input)) {
		Clock.sleepMillis(1);
	}
	press(input, keys);
}

@send void press(ConsoleInput input, string keys) {
	for key in UTF8.encodeUTF16Units(keys) {
		for isDown in [true, false] {
			INPUT_RECORD record = INPUT_RECORD();
			record.EventType = u16(KEY_EVENT());
			// A KEY_EVENT_RECORD: whether the key goes down, how often, its number, its place on the keyboard, and the character.
			Bytes.writeU32LE(record.Event, 0, isDown ? 1 : 0);
			Bytes.writeU16LE(record.Event, 4, 1);
			Bytes.writeU16LE(record.Event, 6, key == 8 || key == 13 ? key : 0);
			Bytes.writeU16LE(record.Event, 10, key);
			WriteConsoleInputW(input, record, 1);
		}
	}
}

string ask(ConsoleInput input) {
	string said = "none";
	try {
		SecretText? password = Stdio.readPassword("Password: ", 16);
		said = password == null ? "none" : f"{password} {Hex.encode(password.bytes)}";
	} catch (FormatError e) {
		said = e.message();
	}
	return f"{said}, {isShown(input) ? "shown again" : "still hidden"}";
}

void main() {
	if (Runtime.args().contains("own")) {
		try {
			FreeConsole();
		} catch (PlatformError none) {}
		AllocConsole();
	}
	ConsoleInput input = openInput();
	SetStdHandle(u32(STD_INPUT_HANDLE()), input);
	// 0x08 takes back what is before it, and 0x1A at the beginning of a line ends the input.
	for text in ["\\u{F6}pex\\u{8}n\\u{1F600}\\r", "0123456789abcdefg\\r", "\\u{1A}\\r", "\\r"] {
		VoidTask typing = spawn(() => { typeHidden(text); });
		Console.print(ask(input));
		typing.join();
	}
	SignalListener signals = SignalListener([Signal.SIGINT]);
	try {
		Task<bool> asking = spawn(() => {
			ConsoleInput keys = openInput();
			while (isShown(keys)) {
				Clock.sleepMillis(1);
			}
			GenerateConsoleCtrlEvent(u32(CTRL_C_EVENT()), 0);
			i64 end = Clock.monotonicMillis() + 20000;
			while (!isShown(keys) && Clock.monotonicMillis() < end) {
				Clock.sleepMillis(1);
			}
			bool isBack = isShown(keys);
			// A key ends the read, which on a keyboard Ctrl-C itself does.
			press(keys, "\\r");
			return isBack;
		});
		string _said = ask(input);
		Console.print(f"Ctrl-C shows it again: {asking.join()}, and the listener has it: {signals.next(20000) == Signal.SIGINT}");
	} finally {
		signals.close();
	}
}
"""


def drained(terminal: int) -> None:
    """Reads what a terminal gets until nobody has it open, so that nobody waits for room in it."""
    with contextlib.suppress(OSError):
        while os.read(terminal, 4096):
            pass


class TestPasswordsOnWindows(LimitsTestCase):
    def test_a_console_shows_nothing_of_a_password(self) -> None:
        package = self.tmp / "AskingOnWindows"
        package.mkdir()
        (package / "btrc.toml").write_text(manifest(package.name, "Library.Core", "Library.System") + CONSOLE)
        (package / "Main.btrc").write_text(ON_WINDOWS)
        with real_headers.system("windows", self, "x86_64") as sdk:
            with mock.patch.dict(os.environ, {"BTRC_CC": str(native_sdks._script(self.tmp / "cc", sdk.compiler))}):
                made = build(package, self.tmp / "store", target="windows", processor="x86_64", jobs=4)
            self.assertEqual(made.diagnostics, [], "\n".join(map(str, made.diagnostics)))
            sources = made.outputs or sorted(map(str, (package / "build" / "windows-x86_64").rglob("*.c")))
            program = sdk.link(sources, self.tmp, "asking.exe")
        wine = real_headers.wine()
        if wine is None:
            real_headers.not_tested(f"{self.id()}: built, but there is no Wine to run it")
            return
        home = self.tmp / "wine"
        home.mkdir()
        environment = {"PATH": os.environ.get("PATH", ""), "LANG": "C.UTF-8", "HOME": str(home), "XDG_RUNTIME_DIR": str(home), "WINEPREFIX": str(home / "prefix"),
                       "TERM": "xterm", "WINEDEBUG": "-all", "WINEDLLOVERRIDES": "winemenubuilder.exe=d;mscoree=d;mshtml=d"}
        self.addCleanup(subprocess.run, [Path(wine).with_name("wineserver"), "-k"], env=environment, timeout=60, check=False)
        # Windows gives the program a console with a window. Wine has no display for one here, but makes a console out of a terminal.
        above, below = pty.openpty()
        drain = threading.Thread(target=drained, args=(above,), daemon=True)
        drain.start()
        try:
            done = subprocess.run([wine, program, *["own"] * real_headers.REAL_WINDOWS], cwd=self.tmp, env=environment, capture_output=True, encoding="utf-8", errors="replace",
                                  stdin=subprocess.DEVNULL if real_headers.REAL_WINDOWS else below, timeout=900, check=False)
        finally:
            os.close(below)
        self.assertEqual(done.stdout.replace("\r", "").splitlines(), [
            "(secret) c3b670656ef09f9880, shown again", "a password has at most 16 bytes here, shown again", "none, shown again", "(secret) , shown again",
            "Ctrl-C shows it again: true, and the listener has it: true"], done.stderr)


if __name__ == "__main__":
    unittest.main()
