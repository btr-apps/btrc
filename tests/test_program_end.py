"""The end of a program: what it has started ends with it, however it ends, and it can finish its work when it's asked to end.

One btrc program does it all. It starts children and writes their numbers to a file, and Python ends it from outside and looks at them.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_program_end
"""

from __future__ import annotations

import contextlib
import os
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from collections import deque
from pathlib import Path

from btrc import build
from manifests import manifest

# A process with numbers of its own for what it starts, as the first one of a container has. It needs no rights.
CONTAINER = ("unshare", "--user", "--map-root-user", "--pid", "--fork", "--mount-proc", "setsid")

TOOL = r"""import Library.Core.Concurrency.{MainQueue, Task};
import Library.Core.Memory.Runtime;
import Library.Core.Time.Clock;
import Library.System.{EndRequest, File, Path, Process};

/// A child that ends with the object that has it.
class Held {
	@closes const ChildProcess child;
	/// Set to the object itself where `main` has to return while the child runs: it then never ends, and nobody waits.
	Held? itself = null;

	Held(@closes ChildProcess child) {
		self.child = child;
	}

	~Held() {
		self.child.close();
	}
}

Held start(string program, Vector<string> args, bool keepsRunning = false) {
	return Held(Process.spawn(program, args, keepsRunning = keepsRunning));
}

/// Writes the numbers to the file `path` at once, for the test to read.
void tell(string path, Vector<i64> numbers) {
	string text = "";
	for one in numbers {
		text += f"{one}\n";
	}
	File.writeText(path + ".new", text);
	File.rename(path + ".new", path);
}

i32 main() {
	Vector<string> args = Runtime.args().sliceFrom(1);
	if (Path.fileName(Runtime.args()[0]).startsWith("rest-")) {
		Clock.sleepMillis((args[0].parseI64() || 0) * 1000);
		return 0;
	}
	string what = args[0];
	string path = args[1];
	string sleep = args[2];
	if (what == "chain") {
		// The last of three programs starts a shell, which starts the sleep.
		i64 depth = args[3].parseI64() || 0;
		tell(f"{path}{depth}", [i64(Process.pid())]);
		Held next = depth == 0 ? start("sh", ["-c", f"echo $$ > {path}.sh; {sleep} 600; echo more > {path}.more"]) : start(Process.executablePath(), ["chain", path, sleep, f"{depth - 1}"]);
		next.child.wait();
	} else if (what == "many") {
		Vector<Task<Held>> starting = [];
		for (i64 i = 0; i < (args[3].parseI64() || 0); i += 1) {
			starting.push(spawn(() => start(sleep, ["600"])));
		}
		Vector<Held> all = [];
		for each in starting {
			all.push(each.take());
		}
		tell(path, all.map((Held one) => i64(one.child.pid)));
		all[0].child.wait();
	} else if (what == "goesOn") {
		Held ends = start(sleep, ["600"]);
		Held goesOn = start(sleep, ["600"], keepsRunning = true);
		tell(path, [i64(ends.child.pid), i64(goesOn.child.pid)]);
		ends.child.wait();
	} else if (what == "again") {
		// The second child starts after the test has ended the guard.
		Held first = start(sleep, ["600"]);
		tell(path, [i64(first.child.pid)]);
		while (!File.exists(path + ".go")) {
			Clock.sleepMillis(1);
		}
		Held second = start(sleep, ["600"]);
		tell(path + ".2", [i64(second.child.pid)]);
		first.child.wait();
	} else if (what == "run") {
		Process.run("sh", ["-c", args[3]]);
	} else if (what == "beside") {
		// The guard looks for as long as the first child doesn't listen. The second one ends at once, and its pipe with it.
		Held deaf = start("sh", ["-c", f"trap '' TERM; exec {sleep} 600"]);
		Process.run("sh", ["-c", args[3]]);
		deaf.child.wait();
	} else if (what == "late") {
		try {
			Process.run(sleep, ["600"], timeoutMs = 200);
		} catch (PlatformError error) {
			Console.print(error.kind == ErrorKind.TimedOut ? "timed out" : error.message());
		}
	} else if (what == "restless") {
		// Starts one child after the other, and all of them stay.
		Vector<Held> all = [];
		File.writeText(path, "");
		while (true) {
			all.push(start(sleep, ["600"]));
		}
	} else if (what == "done") {
		Held child = start(sleep, ["600"]);
		tell(path, [i64(child.child.pid)]);
		child.itself = child;
		return 3;
	} else if (what == "asked") {
		// Ends a second after it was asked to, with a file that isn't there otherwise.
		// The thread that waits for the guard's end is there before the listener.
		Process.run("sh", ["-c", "exit 0"]);
		Vector<i64> asked = [];
		EndRequest.handle(() => { asked.push(Clock.monotonicMillis()); });
		tell(path, [i64(Process.pid())]);
		while (asked.isEmpty || Clock.monotonicMillis() - asked[0] < (args[3].parseI64() || 0)) {
			MainThread.waitForValues(100000000);
		}
		File.writeText(path + ".saved", f"{asked.length}");
		return 5;
	}
	return 0;
}
"""


def can_make_containers() -> bool:
    return sys.platform == "linux" and shutil.which(CONTAINER[0]) is not None and subprocess.run([*CONTAINER, "true"], capture_output=True).returncode == 0


class TestProgramEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        shared = tempfile.TemporaryDirectory(prefix="btrc-end-")
        cls.addClassCleanup(shared.cleanup)
        cls.shared = Path(shared.name)
        cls.tool = cls.built("EndTool", TOOL)

    @classmethod
    def built(cls, name: str, program: str) -> Path:
        package = cls.shared / name
        package.mkdir()
        (package / "btrc.toml").write_text(manifest(name, "Library.Core", "Library.System"))
        (package / "Main.btrc").write_text(program)
        result = build.build(package, cls.shared / "store", jobs=4)
        if result.diagnostics:
            raise AssertionError("\n".join(map(str, result.diagnostics)))
        return Path(result.executable)

    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="btrc-end-", dir=self.shared)
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "numbers"
        # The tool under a name of its own only sleeps, and the test finds those of its own program and no others.
        self.sleep = Path(folder.name) / f"rest-{os.getpid()}-{random.randrange(10**9)}"
        self.sleep.symlink_to(self.tool)
        self.addCleanup(self.end_sleeps)

    def start(self, what: str, *args, inside: tuple = ()) -> subprocess.Popen:
        # A shell turns Ctrl-C off for what it starts in the background, and `nohup` the end of the terminal. This test may be such a program.
        program = subprocess.Popen([*inside, self.tool, what, self.path, self.sleep, *map(str, args)], stdout=subprocess.PIPE,
                                   preexec_fn=lambda: [signal.signal(each, signal.SIG_DFL) for each in (signal.SIGINT, signal.SIGHUP)])
        self.addCleanup(program.stdout.close)
        self.addCleanup(program.wait)
        self.addCleanup(program.kill)
        return program

    def soon(self, is_true, limit: float = 60) -> bool:
        end = time.monotonic() + limit
        while not is_true():
            if time.monotonic() > end:
                return False
            time.sleep(0.01)
        return True

    def numbers(self, suffix: str = "") -> list[int]:
        """The numbers that the program has written to the file, once it's there."""
        file = Path(f"{self.path}{suffix}")
        self.assertTrue(self.soon(lambda: file.exists() and file.read_text().strip()), f"no {file.name}")
        return [int(one) for one in file.read_text().split()]

    def running(self) -> list[int]:
        """The sleeps of this test that run, with the shells that wait for them."""
        shown = subprocess.run(["ps", "-A", "-o", "pid=", "-o", "stat=", "-o", "args="], capture_output=True, text=True, check=True).stdout
        return [int(number) for number, state, args in (line.split(None, 2) for line in shown.splitlines() if len(line.split(None, 2)) == 3)
                if str(self.sleep) in args and not args.startswith(str(self.tool)) and "Z" not in state]

    def end_sleeps(self) -> None:
        for number in self.running():
            with contextlib.suppress(ProcessLookupError):
                os.kill(number, signal.SIGKILL)

    def guards(self, program: subprocess.Popen) -> list[int]:
        shown = subprocess.run(["ps", "-A", "-o", "pid=", "-o", "ppid=", "-o", "stat=", "-o", "args="], capture_output=True, text=True, check=True).stdout
        return [int(number) for number, parent, state, args in (line.split(None, 3) for line in shown.splitlines() if len(line.split(None, 3)) == 4)
                if int(parent) == program.pid and args.startswith("btrc-guard") and "Z" not in state]

    def runs(self, number: int) -> bool:
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(number)], capture_output=True, text=True).stdout.strip()
        return bool(state) and "Z" not in state

    def all_end(self, limit: float = 60) -> None:
        self.assertTrue(self.soon(lambda: not self.running(), limit), f"these still run: {self.running()}")

    def test_the_whole_chain_ends_when_the_first_program_is_killed(self):
        for sig in (signal.SIGKILL, signal.SIGSEGV):
            with self.subTest(sig.name):
                for file in self.path.parent.glob("numbers*"):
                    file.unlink()
                first = self.start("chain", 2)
                chain = [self.numbers(end)[0] for end in ("2", "1", "0", ".sh")]
                self.assertTrue(self.soon(lambda: len(self.running()) >= 2))
                first.send_signal(sig)
                first.wait()
                self.all_end()
                self.assertTrue(self.soon(lambda: not any(map(self.runs, chain))))
                self.assertFalse(Path(f"{self.path}.more").exists(), "the shell went on after its sleep was ended")

    def test_two_hundred_children_at_once(self):
        program = self.start("many", 200)
        self.assertEqual(len(set(self.numbers())), 200)
        program.kill()
        self.all_end()

    def test_a_child_that_may_go_on(self):
        program = self.start("goesOn")
        ends, goes_on = self.numbers()
        self.assertNotEqual(os.getsid(goes_on), os.getsid(ends))
        program.kill()
        self.assertTrue(self.soon(lambda: not self.runs(ends)))
        time.sleep(0.5)
        self.assertEqual(self.running(), [goes_on])

    def test_a_program_that_is_done(self):
        program = self.start("done")
        self.numbers()
        # The guard has none of the program's streams, so a reader of its output isn't held up.
        self.assertEqual(program.communicate(timeout=60)[0], b"")
        self.assertEqual(program.returncode, 3)
        self.all_end()

    def test_a_run_with_what_has_lost_its_parent_and_what_does_not_listen(self):
        # The inner shell ends at once. Its sleep still writes to the run's output, and doesn't end when it's asked.
        program = self.start("run", f"sh -c 'trap \"\" TERM; {self.sleep} 600 &'; trap '' TERM; {self.sleep} 601; {self.sleep} 602")
        self.assertTrue(self.soon(lambda: len(self.running()) == 3))
        program.kill()
        ended = time.monotonic()
        self.all_end()
        self.assertGreater(time.monotonic() - ended, 1.5, "nobody asked them first")

    def test_what_others_start_meanwhile_goes_on(self):
        """The number of a pipe is free once the pipe is closed, and macOS gives it to the next one. So while the guard ends the children, others
        in the same group get pipes with these numbers: programs that this test waits for, and shells that have lost their parent."""
        for _ in range(3):
            there = Path(f"{self.path}.there")
            there.unlink(missing_ok=True)
            program = self.start("beside", f": > {there}; exec {self.sleep} 601")
            self.assertTrue(self.soon(lambda: there.exists() and len(self.running()) == 2))
            program.kill()
            program.wait()
            open_ones, said = deque(), []
            end = time.monotonic() + 2
            while open_ones or time.monotonic() < end:
                # Each has a pipe, and the system gives a process only so many of them at once.
                if time.monotonic() < end and len(open_ones) < 64:
                    for script in ("sleep 0.3 && echo on", "(sleep 0.3 && echo on) &"):
                        open_ones.append(subprocess.Popen(["/bin/sh", "-c", script], stdout=subprocess.PIPE, text=True))
                else:
                    other = open_ones.popleft()
                    said.append((other.communicate()[0], other.returncode))
            wrong = [f"{'orphan' if i % 2 else 'program'} {one}" for i, one in enumerate(said) if one != ("on\n", 0)]
            self.assertEqual(wrong, [], f"of {len(said)} that others started")
            self.all_end()

    @unittest.skipUnless(can_make_containers(), "only where this user can make a container")
    def test_in_a_container_what_the_first_script_starts_itself_goes_on(self):
        """The first process of a container adopts whatever has lost its parent. If that's a script, its own processes look like that too."""
        script = f"""for round in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; do
            rm -f {self.path}; {self.tool} restless {self.path} {self.sleep} & program=$!; own=
            until [ -e {self.path} ]; do sleep 0.01; done
            for each in 1 2 3 4 5 6 7 8 9 10; do sleep 1 & own="$own $!"; [ $each != 7 ] || kill -9 $program; done
            for each in $own; do wait $each || echo "round $round: $each ended with $?"; done
        done; echo done"""
        ran = subprocess.run([*CONTAINER, "sh", "-c", script], capture_output=True, text=True, timeout=600)
        self.assertEqual(ran.stdout, "done\n", ran.stderr[-2000:])

    def test_a_child_that_is_just_starting(self):
        for _ in range(40):
            self.path.unlink(missing_ok=True)
            program = self.start("restless")
            self.assertTrue(self.soon(self.path.exists))
            time.sleep(random.random() * 0.05)
            program.kill()
            program.wait()
            self.all_end()

    def test_a_guard_that_was_killed_is_replaced(self):
        program = self.start("again")
        first = self.numbers()
        [guard] = self.guards(program)
        os.kill(guard, signal.SIGTERM)  # which it doesn't hear
        time.sleep(0.2)
        self.assertTrue(self.runs(guard))
        os.kill(guard, signal.SIGKILL)
        Path(f"{self.path}.go").touch()
        self.assertEqual(sorted(self.running()), sorted(first + self.numbers(".2")))
        program.kill()
        self.all_end()

    def test_a_guard_that_is_killed_between_two_children_is_replaced(self):
        """Nothing is told after its end, so only that itself can show it. One that is stopped before has the last news unread."""
        for is_stopped in (False, True):
            with self.subTest(is_stopped=is_stopped):
                for file in self.path.parent.glob("numbers*"):
                    file.unlink()
                program = self.start("again")
                self.numbers()
                ended = self.guards(program)
                self.assertEqual(len(ended), 1)
                if is_stopped:
                    os.kill(ended[0], signal.SIGSTOP)
                Path(f"{self.path}.go").touch()
                self.numbers(".2")
                for _ in range(4):
                    os.kill(ended[-1], signal.SIGKILL)
                    self.assertTrue(self.soon(lambda: set(self.guards(program)) - set(ended)), "no guard follows")
                    ended += set(self.guards(program)) - set(ended)
                self.assertEqual(len(self.running()), 2)
                program.kill()
                self.all_end()

    @unittest.skipUnless(sys.platform == "darwin", "macOS alone has this sandbox")
    def test_a_sandboxed_app_may_not_list_the_processes(self):
        """The App Sandbox refuses the list. It is tried here without an app, which would leave a container in the user's library."""
        inside = ("/usr/bin/sandbox-exec", "-p", "(version 1) (allow default) (deny process-info-listpids)")
        program = self.start("goesOn", inside=inside)
        ends, goes_on = self.numbers()
        program.kill()
        self.assertTrue(self.soon(lambda: not self.runs(ends)))
        self.assertTrue(self.runs(goes_on))
        ran = self.start("late", inside=inside)
        self.assertEqual(ran.communicate(timeout=60)[0], b"timed out\n")
        self.assertEqual(self.running(), [goes_on])

    def test_a_program_that_does_not_use_process_has_no_guard_in_it(self):
        childless = self.built("Childless", """import Library.System.{Directory, Env, File};
void main() { Console.print(File.exists("/") && Directory.list("/").length > 0 && Env.get("BTRC_GUARD") == "0"); }
""")
        self.assertIn(b"btrc-guard", self.tool.read_bytes())
        self.assertNotIn(b"btrc-guard", childless.read_bytes())
        ran = subprocess.run([childless], env={**os.environ, "BTRC_GUARD": "0"}, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        self.assertEqual(ran.stdout, "true\n")

    def test_a_program_that_is_asked_to_end_finishes_first(self):
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            with self.subTest(sig.name):
                saved = Path(f"{self.path}.saved")
                saved.unlink(missing_ok=True)
                self.path.unlink(missing_ok=True)
                program = self.start("asked", 200)
                self.numbers()
                program.send_signal(sig)
                program.send_signal(sig)
                self.assertEqual(program.wait(60), 5)
                self.assertEqual(saved.read_text(), "1")

    def test_a_second_ctrl_c_ends_a_program_that_still_works(self):
        program = self.start("asked", 60000)
        self.numbers()
        program.send_signal(signal.SIGTERM)
        time.sleep(1.5)
        program.send_signal(signal.SIGTERM)
        with self.assertRaises(subprocess.TimeoutExpired):
            program.wait(0.5)
        program.send_signal(signal.SIGINT)
        self.assertEqual(program.wait(60), -signal.SIGINT)
        self.assertFalse(Path(f"{self.path}.saved").exists())


if __name__ == "__main__":
    unittest.main()
