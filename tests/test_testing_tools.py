"""The test tools tell the truth: each check here is shown failing when what it checks is wrong or was never measured.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_testing_tools.py
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import manifest as packages  # noqa: E402
from btrc.build import build  # noqa: E402
from tests import real_headers  # noqa: E402
from manifests import manifest  # noqa: E402

CORE = ("Library.Core", "Library.System", "Library.Testing")


class Programs(unittest.TestCase):
    """Writes packages into a temporary folder, and builds and runs them against one store."""

    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        cls.store = Path(cls.folder.name) / "store"

    def package(self, name: str, files: dict[str, str], uses: tuple[str, ...] = CORE) -> Path:
        folder = Path(self.folder.name) / self.id().rsplit(".", 1)[-1] / name
        folder.mkdir(parents=True)
        folders = {Path(use).name: use for use in uses if "/" in use}
        (folder / "btrc.toml").write_text(manifest(name, *(use for use in uses if "/" not in use), folders=folders))
        for file, text in files.items():
            (folder / file).write_text(text)
        return folder

    def lines(self, text: str, uses: tuple[str, ...] = CORE) -> list[str]:
        """What a program prints, once it built without an error and exited with 0."""
        made = build(self.package("Program", {"Program.btrc": text}, uses), self.store, jobs=2)
        self.assertEqual(made.diagnostics, [])
        ran = subprocess.run([made.executable], capture_output=True, text=True, timeout=60)
        self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
        return ran.stdout.splitlines()


class TestCommand(Programs):
    SUITE = """import Library.Testing.Expect;
import Library.Testing.TestRunner;

i32 main(Vector<string> args) {
	TestSuite suite = TestSuite("Sums")
		.add("adds", () => { Expect.equal(i64(1) + 1, 2); })
		.add("subtracts", () => { Expect.equal(i64(3) - 1, 1); });
	TestSummary summary = TestRunner().addSuite(suite).runAll(args.length > 1 ? args[1] : "");
	Console.print(summary.toHumanSummary());
	return summary.allPassed ? 0 : 1;
}
"""

    def command(self, package: Path, *more: str) -> tuple[int, str]:
        ran = subprocess.run([sys.executable, "-B", "-m", "btrc.cli", "test", str(package), *more,
                              "--store", str(self.store)], capture_output=True, text=True, timeout=300,
                             env={**os.environ, "PYTHONPATH": str(ROOT / "engine" / "python")})
        return ran.returncode, ran.stdout + ran.stderr

    def test_a_package_with_dependencies_and_doc_samples(self):
        self.package("Greeter", {"Greeter.btrc": 'public string greet(string name) {\n\treturn f"hello {name}";\n}\n'},
                     ("Library.Core",))
        text = """import Greeter.Greeter;

/// ```btrc
/// import Polite.Polite;
///
/// void main() {
/// 	Console.print(politely("Ada")); // => hello Ada, please
/// }
/// ```
public string politely(string name) {
	return greet(name) + ", please";
}
"""
        polite = self.package("Polite", {"Polite.btrc": text}, ("Library.Core", "../Greeter"))
        self.assertEqual(self.command(polite), (0, ""))
        (polite / "Polite.btrc").write_text(text.replace('", please"', '"!"'))
        code, output = self.command(polite)
        self.assertEqual(code, 1)
        self.assertIn("Polite.btrc:4: doc sample failed: expected\nhello Ada, please\nbut it printed\nhello Ada!\n", output)

    def test_a_failing_test_is_named(self):
        code, output = self.command(self.package("Sums", {"Program.btrc": self.SUITE}))
        self.assertEqual(code, 1)
        self.assertIn("[PASS] Sums.adds", output)
        self.assertIn("[FAIL] Sums.subtracts", output)
        self.assertIn("exit code 1", output)

    def test_a_filter_that_matches_nothing_fails(self):
        sums = self.package("Sums", {"Program.btrc": self.SUITE})
        self.assertEqual(self.command(sums, "adds")[0], 0)
        code, output = self.command(sums, "multiplies")
        self.assertEqual(code, 1)
        self.assertIn("no test ran", output)

    def test_a_program_that_does_not_end_is_stopped(self):
        text = "import Library.Core.Time.Clock;\nvoid main() {\n\twhile (true) { Clock.sleepMillis(50); }\n}\n"
        code, output = self.command(self.package("Endless", {"Program.btrc": text}))
        self.assertEqual(code, 1)
        self.assertRegex(output, r"Endless.* didn't end in [1-9]\d* seconds")

    def test_a_package_with_nothing_to_test_fails(self):
        code, output = self.command(self.package("Silent", {"Silent.btrc": "public i32 one() {\n\treturn 1;\n}\n"}, ()))
        self.assertEqual(code, 1)
        self.assertIn("nothing to test", output)


class Measurements(Programs):
    """What nobody measured is never 0, and a check that asks for it fails."""

    SUITE = """import Library.Core.Time.Clock;
import Library.Testing.QASuite;

class App {
	public string state = "closed";
	public bool stuck = false;
	Vector<i64> waits = [];
	public App() {}

	public void open(i64 millis) {
		self.waits = [millis]; // allocates, whatever the clock does
		Clock.sleepMillis(millis);
		self.state = self.stuck ? "closed" : "open";
	}
}

void show(QACoverageReport report) {
	Console.print(f"{report.passed} {report.visitedStates}/{report.totalStates} {report.visitedEdges}/{report.totalEdges}");
	for v in report.violations {
		Console.print(f"{v.code}: {v.message}");
	}
}

QASuite suite(App app, i64 millis, QABudget? budget) {
	return QASuite("App", "closed", () => { app.state = "closed"; }, () => app.state, budget)
		.addEdge("closed", "open", "open", () => { app.open(millis); });
}
"""

    def test_nothing_is_timed_on_a_target_whose_clock_reads_0(self):
        package = self.package("Program", {"Program.btrc": self.SUITE.replace("import Library.Testing.QASuite;", """import Library.Testing.QASuite;
import Library.Core.Data.JSON;
import Library.Testing.TestRunner;
import Library.Testing.UIWatchdog;""") + """
void main() {
	show(suite(App(), 0, QABudget(120.0)).verifyFullCoverage());
	Console.print(TestSuite("Sums").add("adds", () => {}).run().toHumanSummary());
	UIWatchdog dog = UIWatchdog(25, 5);
	try {
		dog.beat(0);
		dog.beat(1);
		Console.print(f"{dog.isMeasuring} {JSON.stringify(dog.toJSONValue()).contains("not measured")}");
	} finally {
		dog.close();
	}
}
"""})
        # WASI has a monotonic clock now. Give only this program a clock that never starts.
        core = package.parent / "Core"
        shutil.copytree(ROOT / "stdlib/Core", core, ignore=shutil.ignore_patterns("build", "*.md"))
        clock = core / "Time/Clock.btrc"
        text = clock.read_text()
        self.assertEqual(text.count("return Clock.read(false);"), 1)
        clock.write_text(text.replace("return Clock.read(false);", "return 0;"))
        libraries = packages.stdlib_packages() | {"Library.Core": str(core)}
        with real_headers.system("web", self) as web, mock.patch.object(packages, "stdlib_packages", return_value=libraries):
            made = build(package, self.store, target="web", jobs=2)
            self.assertEqual(made.diagnostics, [])
            program = web.link(made.outputs, package, "without-time.wasm")
        ran = real_headers.run_wasi(program, timeout=60)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertEqual([line.split(": ")[0] for line in ran.stdout.splitlines()], [
            "false 2/2 1/1", "frame_time_not_measured", "frame_allocs", "rss_not_measured",
            "[PASS] Sums.adds (not measured)", "Summary", "false true"])


UI = (*CORE, "Library.Commands", "Library.Geometry", "Library.Image", "Library.UI", "Library.Testing.UI")

WINDOW = """import Library.Core.Collections.Handle;
import Library.Testing.UI.AutoQAHarness;
import Library.Testing.UI.UIMonkey;
import Library.Testing.UITelemetry;
import Library.Testing.UIWatchdog;
import Library.Testing.QASuite;
import Library.UI.ControlCatalog;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.Session;
import Library.UI.Tree.ViewTree;
import Library.UI.View.View;

Handle<View> window(UISession session, f64 width, f64 height) {
	Handle<View> made = session.host.createNode(ControlKind.Window, "window");
	session.tree.setPreferredSize(made, width, height);
	return made;
}

Handle<View> button(UISession session, Handle<View> parent, string tag) {
	Handle<View> made = session.host.createNode(ControlKind.Button, tag);
	session.tree.setTitle(made, "Play");
	session.tree.setPreferredSize(made, 80.0, 32.0);
	session.host.appendChild(parent, made);
	return made;
}

string codes(Vector<QAViolation> found) {
	Vector<string> codes = Vector<string>();
	for v in found {
		codes.push(v.code);
	}
	return codes.isEmpty ? "passes" : string.join(codes, " ");
}
"""


class Windows(Programs):
    def test_only_the_allocations_of_the_app_are_counted(self):
        self.assertEqual(self.lines("""import Library.Commands.Commands;
import Library.Image.Color;
import Library.Testing.QASuite;
import Library.Core.Collections.Handle;
import Library.Testing.UI.UIMonkey;
import Library.Testing.UITelemetry;
import Library.UI.Inspection;
import Library.UI.Question;
import Library.UI.FrameBuffer;
import Library.UI.ThemeCatalog;
import Library.UI.View.View;

class Waste {}

/// An app that takes every event and makes `waste` objects for each of them and for each frame, or draws nothing.
class Idle implements IUIDriverTarget {
	i64 waste;
	bool blank;
	public Idle(i64 waste, bool blank = false) { self.waste = waste; self.blank = blank; }
	private void work() { for (i64 i = 0; i < self.waste; i += 1) { Waste(); } }
	public Vector<UIInspectNode> inspectTree() { return Vector<UIInspectNode>(); }
	public UIInspectNode? inspectNode(Handle<View> handle) { return null; }
	public Question? question { get => null; }
	public Handle<View> pressedNode { get => Handle(); }
	public bool dispatchEvent(UISyntheticEvent ev) { self.work(); return true; }
	private Commands none = Commands();
	public Commands commands { get => self.none; }
	public void captureFrame(FrameBuffer into) { self.work(); if (!self.blank) { into.resize(8, 8); into.surface.setColorAt(4, 4, Color.white); } }
	public i64 viewRebuildCount { get => 0; }
	public f64 displayRefreshHz { get => 120.0; }
	public f64 backingScale { get => 1.0; }
	public ThemeMode themeMode { get => ThemeMode.Dark; }
}

string codes(Vector<QAViolation> found) {
	return string.join(found.map<string>((v) => v.code), " ");
}

void show(Idle app) {
	ResizeSweepReport swept = UIMonkey.benchmarkResizeSweep(app, 320.0, 240.0, 640.0, 400.0, 5, UITelemetry(120.0));
	PlaybackReport played = UIMonkey.benchmarkPlayback(app, 3, UITelemetry(120.0));
	i64 most = 0;
	for (u64 seed = 0; seed < 30; seed += 1) { // one event each, so that every kind of event is measured alone
		most = Math.max(most, UIMonkey.runSeededMonkey(app, seed, 1, UITelemetry(120.0)).stats.maxAllocDelta || -1);
	}
	Console.print(f"{swept.stats.maxAllocDelta || -1} {played.stats.maxAllocDelta || -1} {most}");
	Console.print(f"{swept.passed} {codes(swept.violations)} {played.passed} {codes(played.violations)}");
}

void main() {
	show(Idle(0));
	show(Idle(1));
	Console.print(codes(UIMonkey.benchmarkPlayback(Idle(0, true), 1, UITelemetry(120.0)).violations));
}
""", UI), ["0 0 0", "true  true ", "1 1 3", "false frame_allocs false frame_allocs", "empty_framebuffer"])

    def test_the_first_key_after_a_change_of_commands_allocates_nothing(self):
        self.assertEqual(self.lines("""import Library.Commands.Commands;
import Library.Testing.Measure;
import Library.UI.Input.Keymap;

void check(Keymap keys, Commands commands) {
	i64 before = Measure.allocations();
	KeyDispatchOutcome outcome = keys.dispatch("Space", commands, false);
	i64 made = Measure.allocations() - before;
	Console.print(f"{outcome == KeyDispatchOutcome.Activate} {made} {keys.lookupCommand("Ctrl+K", false) || "none"} {keys.lookupCommand("Ctrl+L", false) || "none"}");
}

void main() {
	Commands commands = Commands();
	Keymap keys = Keymap();
	keys.bindShortcuts(commands);
	check(keys, commands);
	commands.action("clear", "Clear", () => {}, shortcut = "Primary+K");
	check(keys, commands);
	commands.action("later", "Later", () => {}, shortcut = "Primary+L");
	commands.action("clear", "Clear", () => {}, shortcut = "Primary+L");
	check(keys, commands);
	commands.unregister("clear");
	check(keys, commands);
	// A disabled command leaves Space to the focused button.
	commands.action("play", "Play", () => {}, shortcut = "Space", isEnabled = () => false);
	check(keys, commands);
}
""", UI), ["true 0 none none", "true 0 clear none", "true 0 none clear", "true 0 none later", "true 0 none later"])
