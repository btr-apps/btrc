"""tools/btrc-editor as a debug server: sessions as an editor has them, with a real engine and LLDB behind it."""

import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402
from patience import next_message  # noqa: E402

XCODE = "/Applications/Xcode.app/Contents/Developer/usr/bin/lldb-dap"
BUSY = """//! Main: counts in two threads for some seconds.

import Library.Core.Concurrency.Task;

i64 count(i64 from) {
	i64 made = from;
	for (i64 at = 0; at < 10000000000; at += 1) {
		made = made + 1 & 1048575;
	}
	return made;
}

void main() {
	Task<i64> other = spawn(() => count(5));
	Console.print(f"{count(7)} {other.join()}");
}
"""
SLEEPY = """//! Main: sleeps for two minutes. Its child sleeps for args[1] seconds, on its own if there is an args[2].

import Library.Core.Time.Clock;
import Library.System.Process;

void main(Vector<string> args) {
	ChildProcess? child = args.length > 1 ? Process.spawn("sleep", [args[1]], keepsRunning = args.length > 2) : null;
	try {
		for (i64 at = 0; at < 12000; at += 1) {
			Clock.sleepMillis(10);
		}
	} finally {
		child?.close();
	}
}
"""


def processes() -> dict[tuple[int, str], tuple[int, str]]:
    """Each process that runs, by its number and its start, with its parent's number and its name."""
    found = {}
    for line in subprocess.run(["ps", "-axo", "pid=,ppid=,stat=,lstart=,comm="], capture_output=True, text=True,
                               check=True).stdout.splitlines():
        pid, parent, state, *start, name = line.split(maxsplit=8)
        if not state.startswith("Z"):  # it has ended, and only its parent hasn't noticed
            found[int(pid), " ".join(start)] = int(parent), name
    return found


def below(root: int) -> dict[tuple[int, str], str]:
    """A process with all that it has started, and what those have started."""
    now, found = processes(), [root]
    for each in found:  # which grows
        found += [pid for (pid, _), (parent, _) in now.items() if parent == each]
    return {key: name for key, (_, name) in now.items() if key[0] in found}


def reason_to_skip() -> str:
    if sys.platform != "darwin":
        return "" if shutil.which("lldb-dap") else "there is no lldb-dap here"
    if not (shutil.which("lldb-dap") or os.path.exists(XCODE)):
        return "there is no lldb-dap here"
    said = subprocess.run(["/usr/sbin/DevToolsSecurity", "-status"], capture_output=True, text=True).stdout
    return "" if "enabled" in said else "macOS would ask somebody for a password"


class Session:
    """The editor's side of a debugging session."""

    def __init__(self, server: str, environment: dict[str, str]):
        self.environment = environment
        self.process = subprocess.Popen([server, "dap"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=environment)
        self.messages: queue.Queue = queue.Queue()
        self.events: list[dict] = []
        self.answers: dict[int, dict] = {}
        self.sent = 0
        self.started: dict[tuple[int, str], str] = {}  # each process that `look` has seen below this one
        threading.Thread(target=self.read, daemon=True).start()

    def read(self) -> None:
        while line := self.process.stdout.readline():
            size = int(line.split(b":")[1])
            self.process.stdout.readline()
            self.messages.put(json.loads(self.process.stdout.read(size)))

    def look(self) -> None:
        if self.process.poll() is None:
            self.started |= below(self.process.pid)

    def take(self) -> None:
        message = next_message(self.messages, self.environment)
        if message["type"] == "event":
            self.events.append(message)
        else:
            self.answers[message["request_seq"]] = message

    def send(self, command: str, **given) -> int:
        self.sent += 1
        body = json.dumps({"seq": self.sent, "type": "request", "command": command, "arguments": given}).encode()
        self.process.stdin.write(b"Content-Length: %d\r\n\r\n%s" % (len(body), body))
        self.process.stdin.flush()
        return self.sent

    def answer(self, number: int) -> dict:
        while number not in self.answers:
            self.take()
        return self.answers.pop(number)

    def ask(self, command: str, **given) -> dict:
        answer = self.answer(self.send(command, **given))
        assert answer["success"], answer
        return answer.get("body", {})

    def event(self, name: str) -> dict:
        while not (found := [each for each in self.events if each["event"] == name]):
            assert not (refused := [each for each in self.answers.values() if not each["success"]]), refused
            self.take()
        self.events.remove(found[0])
        return found[0]["body"]


class Debugger(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if reason := reason_to_skip():
            raise unittest.SkipTest(reason)
        home = tempfile.TemporaryDirectory()
        cls.addClassCleanup(home.cleanup)
        store = os.environ.get("BTRC_EDITOR_STORE") or home.name
        made = build(ROOT / "tools" / "btrc-editor", store)
        assert made.diagnostics == [], made.diagnostics
        cls.program = made.executable
        # Nix's shell sets ZERO_AR_DATE, which a program built elsewhere doesn't have.
        others = {name: value for name, value in os.environ.items() if name != "ZERO_AR_DATE"}
        cls.environment = {**others, "PYTHONPATH": str(ROOT / "engine" / "python"), "BTRC_ENGINE": json.dumps(
            [sys.executable, "-B", "-m", "btrc.cli", "--store", store])}
        cls.package = Path(home.name).resolve() / "Tracks"
        shutil.copytree(ROOT / "tests" / "corpus" / "Tracks", cls.package, ignore=shutil.ignore_patterns("build"))

    def build(self) -> None:
        """Builds the package as `btrc-build build` does, which puts the program into the store."""
        subprocess.run([*json.loads(self.environment["BTRC_ENGINE"]), "build", str(self.package), "--profile", "debug"],
                       env=self.environment, check=True, capture_output=True)

    def start(self, package: Path, *args: str) -> int:
        """Starts a session, and returns the number of the request that starts the program."""
        self.session = Session(self.program, self.environment)
        self.addCleanup(self.finish, self.session)
        self.session.ask("initialize", adapterID="btrc")
        return self.session.send("launch", package=str(package), args=args)

    def line(self, name: str, text: str) -> int:
        lines = (self.package / name).read_text().splitlines()
        return next(number for number, line in enumerate(lines, 1) if text in line)

    def run_to(self, *places: tuple[str, str], thrown: bool = False) -> None:
        """Runs the program with breakpoints at the lines of files that have these texts."""
        launch = self.start(self.package)
        self.session.event("initialized")
        for name in {name for name, _ in places}:
            lines = [self.line(name, text) for each, text in places if each == name]
            found = self.session.ask("setBreakpoints", source={"path": str(self.package / name)},
                                     breakpoints=[{"line": line} for line in lines])["breakpoints"]
            self.assertEqual([each["line"] for each in found], lines)
        self.session.ask("setExceptionBreakpoints", filters=["thrown"] if thrown else [])
        self.session.ask("configurationDone")
        self.assertTrue(self.session.answer(launch)["success"])

    def stopped(self) -> tuple[str, list[tuple]]:
        """Why the program has stopped, and the name and the line of each function that it is in."""
        self.why = self.session.event("stopped")
        self.thread = self.why["threadId"]
        return self.why["reason"], self.functions(self.thread)

    def functions(self, thread: int) -> list[tuple]:
        found = self.session.ask("stackTrace", threadId=thread, startFrame=0, levels=20)["stackFrames"]
        self.frame = found[0]["id"] if found else 0
        return [(each["name"], each["line"]) for each in found] or [("", 0)]

    def go(self, command: str) -> tuple[str, list[tuple]]:
        self.session.ask(command, threadId=self.thread)
        return self.stopped()

    def inside(self, number: int, **part) -> list[tuple]:
        return [(each["name"], each["type"], each["value"], each["variablesReference"])
                for each in self.session.ask("variables", variablesReference=number, **part)["variables"]]

    def variables(self) -> dict[str, tuple]:
        [scope] = self.session.ask("scopes", frameId=self.frame)["scopes"]
        return {name: rest for name, *rest in self.inside(scope["variablesReference"])}

    def end(self) -> None:
        self.session.look()
        self.session.ask("disconnect")
        self.assertEqual(self.session.process.wait(60), 0)
        self.assert_gone(self.session.started)

    def assert_gone(self, started: dict) -> None:
        """Waits until none of these processes runs. One that still does after a while is ended, which is a failure."""
        until = time.monotonic() + 30
        while (left := {key: name for key, name in started.items() if key in processes()}) and time.monotonic() < until:
            time.sleep(0.05)
        for pid, _ in left:
            os.kill(pid, signal.SIGKILL)
        self.assertEqual(left, {})

    def finish(self, session: Session) -> None:
        """Ends a session in every case, with all that it has started."""
        session.look()
        session.process.kill()
        session.process.wait()
        session.process.stdin.close()
        session.process.stdout.close()
        self.assert_gone(session.started)

    def package_of(self, name: str, text: str) -> Path:
        package = self.package.parent / name
        package.mkdir()
        (package / "btrc.toml").write_text(manifest(name, "Library.Core", "Library.System"))
        (package / "Main.btrc").write_text(text)
        return package

    def run_freely(self, package: Path, *args: str) -> None:
        launch = self.start(package, *args)
        self.session.event("initialized")
        self.session.ask("configurationDone")
        self.assertTrue(self.session.answer(launch)["success"])

    def test_values(self):
        self.run_to(("Main.btrc", 'Console.print(f"{sign}'))
        self.assertEqual(self.stopped(), ("breakpoint", [("main", self.line("Main.btrc", 'Console.print(f"{sign}'))]))
        found = self.variables()
        self.assertEqual({name: (kind, value) for name, (kind, value, _) in found.items() if name in (
            "sign", "state", "trim", "undo", "tag", "byte", "none", "some", "other", "isLoud", "sum", "result")}, {
            "sign": ("string", '"𝄞 \\"a\\""'), "state": ("State", "State.Playing"),
            "trim": ("Edit", "Edit.Trim(start = 1, end = 20)"), "undo": ("Edit", "Edit.Undo"),
            "tag": ("Tag", "Tag.Snare"), "byte": ("u8", "200"), "none": ("i64?", "null"), "some": ("i64?", "4"),
            "other": ("Track?", "null"), "isLoud": ("bool", "true"), "sum": ("i64", "14"), "result": ("i64", "24")})
        self.assertEqual([each[:3] for each in self.inside(found["names"][2])], [
            ("[0]", "string", '"a"'), ("[1]", "string", '"b"')])
        self.assertEqual([each[:3] for each in self.inside(found["counts"][2])], [
            ('"kick"', "i64", "3"), ('"snare"', "i64", "5"), ('"hat"', "i64", "8")])
        first = {name: rest for name, *rest in self.inside(found["first"][2])}
        self.assertEqual((first["name"][1], first["count"][1]), ('"drums"', "3"))
        self.assertEqual([each[2] for each in self.inside(first["beats"][2])], ["1", "2", "3"])
        # A removed key leaves a gap in the map's storage, which no part of the answer shows.
        self.assertEqual([each[0] for each in self.inside(found["many"][2], start=65, count=6)],
                         ["66", "67", "68", "69", "71", "72"])
        for text, value in (("many.length", "98"), ("many[2]", '"2"'), ("places[1].x", "3"), ("trim.end", "20"),
                            ("first.beats[2]", "3"), ("beats", "{4, 2}")):
            found = self.session.ask("evaluate", expression=text, frameId=self.frame, context="hover")
            self.assertEqual(found["result"], value, text)
        self.assertFalse(self.session.answer(self.session.send(
            "evaluate", expression="many[70]", frameId=self.frame, context="hover"))["success"])
        self.end()

    def test_steps(self):
        self.run_to(("Main.btrc", "i64 sum = first.sum"), ("Main.btrc", "i64 result ="))
        at = self.line("Main.btrc", "i64 sum = first.sum")
        self.assertEqual(self.stopped(), ("breakpoint", [("main", at)]))
        reason, functions = self.go("stepIn")
        self.assertEqual((reason, functions), (
            "step", [("Track.sum", self.line("Track.btrc", "i64 total = self.count")), ("main", at)]))
        self.assertEqual(self.go("next")[1][0], ("Track.sum", self.line("Track.btrc", "for (i64 at = from")))
        self.assertEqual([name for name, _ in self.go("stepOut")[1]], ["main"])
        result = self.line("Main.btrc", "i64 result =")
        self.assertEqual(self.go("continue"), ("breakpoint", [("main", result)]))
        # The lambda is on another line than its call, and has the variable that it holds.
        function, main = self.go("stepIn")[1]
        self.assertEqual((function[1], main), (self.line("Main.btrc", "=> each * sum"), ("main", result)))
        self.assertEqual({name: value for name, (_, value, _) in self.variables().items()}, {"each": "2", "sum": "8"})
        # The function that called it, at the same stop, and then this one again.
        inner, outer = (each["id"] for each in self.session.ask(
            "stackTrace", threadId=self.thread, startFrame=0, levels=2)["stackFrames"])
        self.frame = outer
        self.assertEqual({name: value for name, (_, value, _) in self.variables().items() if name in ("each", "tag")},
                         {"tag": "Tag.Snare"})
        self.frame = inner
        self.assertEqual(self.variables()["each"][1], "2")
        seen = [self.go("stepIn")[1][0][0] for _ in range(2)]
        self.assertIn("twice", seen)  # the other call on the line
        self.end()

    def test_deep(self):
        self.run_to(("Main.btrc", "return 0;"))
        self.stopped()
        found = self.session.ask("stackTrace", threadId=self.thread, startFrame=50, levels=20)
        self.assertEqual((len(found["stackFrames"]), found["stackFrames"][-1]["name"], found["totalFrames"]),
                         (12, "main", 62))
        self.end()

    def test_throw(self):
        self.run_to(thrown=True)
        reason, functions = self.stopped()
        self.assertEqual((reason, functions), ("exception", [
            ("Track.fail", self.line("Track.btrc", "throw StateError")),
            ("main", self.line("Main.btrc", "first.fail()"))]))
        self.assertIn("it failed", self.why["text"])
        self.end()

    def test_a_program_that_was_linked_before(self):
        """The store has the program already after an edit that is undone, and in a copy of the package."""
        text = "i32 twice(i32 number) {\n\treturn number * 2;\n}\n\ni32 main() {\n\treturn twice(3) - 6;\n}\n"
        first = self.package = self.package_of("Twice", text)

        def stops() -> None:
            self.build()
            self.run_to(("Main.btrc", "return number"))
            self.assertEqual(self.stopped(), ("breakpoint", [("twice", 2), ("main", 6)]))
            self.end()

        for body in (text, text.replace("* 2", "+ number"), text):
            (first / "Main.btrc").write_text(body)
            self.build()
        stops()
        self.package = first.parent / "copy" / "Twice"
        shutil.copytree(first, self.package, ignore=shutil.ignore_patterns("build"))
        shutil.rmtree(first)
        stops()

    def test_threads(self):
        self.run_freely(self.package_of("Busy", BUSY))
        threads = self.session.ask("threads")["threads"]
        self.assertTrue(threads)  # an editor can pause only a thread
        while True:
            self.session.ask("pause", threadId=threads[0]["id"])
            self.assertEqual(self.stopped()[0], "pause")
            threads = self.session.ask("threads")["threads"]
            if len(threads) == 2 and {self.functions(each["id"])[0][0] for each in threads} == {"count"}:
                break
            self.session.ask("continue", threadId=self.thread)  # it hasn't come so far yet
        for thread, value in zip(threads, ("7", "5")):
            names = [name for name, _ in self.functions(thread["id"])]
            self.assertEqual(names[0], "count", names)
            self.assertEqual(self.variables()["from"][1], value)
            self.thread = thread["id"]
            self.assertEqual(self.go("next")[1][0][0], "count")
            self.assertEqual(self.thread, thread["id"])  # no other one stopped
            self.assertEqual(self.variables()["from"][1], value)
        self.end()

    def test_nothing_outlives_a_session(self):
        """The program ends with its debugger, however that ends and whatever the program does just then."""
        package = self.package_of("Sleepy", SLEEPY)

        def end(state: str, way, *rest) -> None:
            self.run_freely(package)
            session = self.session
            session.look()
            self.assertTrue(any("Sleepy" in name for name in session.started.values()), session.started)
            if state != "runs":
                session.ask("pause", threadId=1)
            if state == "is stopped":
                self.stopped()
            try:
                way(session, *rest)
            finally:
                self.assert_gone(session.started)

        def without_editor(session: Session) -> None:
            session.process.stdin.close()

        def killed(session: Session, sign: signal.Signals) -> None:
            session.process.send_signal(sign)

        def without_debugger(session: Session, *names: str) -> None:
            for (pid, _), name in session.started.items():
                if any(each in name for each in names):
                    os.kill(pid, signal.SIGKILL)
            session.event("terminated")
            self.assert_gone({key: name for key, name in session.started.items() if "Sleepy" in name})
            session.ask("disconnect")

        for state in ("runs", "is stopping", "is stopped"):
            for way in ((without_editor,), (killed, signal.SIGTERM), (killed, signal.SIGKILL),
                        (without_debugger, "lldb-dap"), (without_debugger, "lldb-server", "debugserver")):
                with self.subTest(state=state, way=[getattr(each, "__name__", each) for each in way]):
                    end(state, *way)

        # A child ends with the program, as it does without a debugger, unless the program started it to go on.
        for words, name in ((("100",), ""), (("100",), "lldb-dap"), (("100", "alone"), "")):
            with self.subTest(arguments=words, killed=name):
                self.run_freely(package, *words)
                child, until = None, time.monotonic() + 60
                while child is None and time.monotonic() < until:
                    self.session.look()
                    child = next((key for key, each in self.session.started.items() if "sleep" in each), None)
                self.assertIsNotNone(child)
                if len(words) > 1:
                    del self.session.started[child]
                    self.addCleanup(os.kill, child[0], signal.SIGKILL)  # which fails if it has gone
                if name:
                    without_debugger(self.session, name)
                else:
                    self.session.ask("disconnect")
                self.assert_gone(self.session.started)
                if len(words) > 1:
                    self.assertIn(child, processes())

    def test_errors_of_the_compiler(self):
        launch = self.start(self.package_of(
            "Wrong", "//! Main: has a mistake.\n\nvoid main() {\n\tConsole.print(5 + missing);\n}\n"))
        answer = self.session.answer(launch)
        self.assertFalse(answer["success"])
        self.assertIn("Main.btrc:4:", answer["message"])
        self.assertIn("missing", answer["message"])
        self.end()


if __name__ == "__main__":
    unittest.main()
