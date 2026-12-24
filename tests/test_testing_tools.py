"""The test tools tell the truth: each check here is shown failing when what it checks is wrong or was never measured.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_testing_tools.py
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import cli  # noqa: E402
from btrc.build import build, executable_on_path  # noqa: E402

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
        lines = [f'@path("{use}")\ndependency {Path(use).name};' if "/" in use else f"dependency {use};" for use in uses]
        (folder / "package.btrd").write_text("\n".join([f"package {name};", *lines]) + "\n")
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
        self.assertRegex(output, r"Polite\.btrc:\d+: doc sample failed: .*expected=\['hello Ada, please'\] got=\['hello Ada!'\]")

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
        text = "import Library.System.Clock;\nvoid main() {\n\twhile (true) { Clock.sleepMillis(50); }\n}\n"
        package, errors = self.package("Endless", {"Program.btrc": text}), io.StringIO()
        with mock.patch.object(cli, "TEST_SECONDS", 1), redirect_stderr(errors):
            self.assertEqual(cli.main(["test", str(package), "--store", str(self.store)]), 1)
        self.assertIn("timed out after 1 seconds", errors.getvalue())

    def test_a_package_with_nothing_to_test_fails(self):
        code, output = self.command(self.package("Silent", {"Silent.btrc": "public i32 one() {\n\treturn 1;\n}\n"}, ()))
        self.assertEqual(code, 1)
        self.assertIn("nothing to test", output)


class Expectations(Programs):
    def test_vectors_are_compared_item_by_item(self):
        self.assertEqual(self.lines("""import Library.Testing.Expect;

void main() {
	Vector<i64> takes = [1, 2, 3];
	Vector<string> names = ["kick", "snare"];
	Expect.equalItems(takes, [1, 2, 3]);
	Expect.equalItems(names, ["kick", "snare"]);
	Console.print(Expect.throws(() => { Expect.equalItems(takes, [1, 5, 3]); }));
	Console.print(Expect.throws(() => { Expect.equalItems(takes, [1, 2]); }));
	Console.print(Expect.throws(() => { Expect.equalItems(names, ["kick", "hat"], "drums"); }));
}
"""), ["assertion failed [equalItems]: expected equal items, got another item 1",
       "assertion failed [equalItems]: expected 2 items, got 3 items",
       "assertion failed [equalItems] (drums): expected equal items, got another item 1"])

    # Today it says "expected equal values, got unequal values". A generic function can't make text of a value that it
    # only knows to be equatable, and nothing tells a function where it was called. Both need a change to the language.
    @unittest.expectedFailure
    def test_equal_shows_both_values_and_where_it_was_called(self):
        [said] = self.lines("""import Library.Testing.Expect;

void main() {
	Console.print(Expect.throws(() => { Expect.equal(i64(3), 4); }));
}
""")
        self.assertRegex(said, r"expected 4, got 3")
        self.assertIn("Program.btrc:4", said)


class Measurements(Programs):
    """What nobody measured is never 0, and a check that asks for it fails."""

    def test_a_budget_fails_when_what_it_asks_for_was_not_measured(self):
        self.assertEqual(self.lines("""import Library.Testing.QaSuite;

void show(Vector<QaViolation> found) {
	Vector<string> codes = Vector<string>();
	for v in found {
		codes.push(v.code);
	}
	Console.print(codes.isEmpty ? "passes" : string.join(codes, " "));
}

void main() {
	QaBudget budget = QaBudget.forRefreshHz(120.0);
	show(budget.evaluate(null, null, null, 0));
	show(budget.withMaxFrameAllocs(null).withMaxRssBytes(0).evaluate(1000000, null, null, 0));
	show(budget.evaluate(1000000, 3, 1000, 0));
	show(budget.evaluate(1000000, 0, 1000, 0));
}
"""), ["frame_time_not_measured frame_allocs_not_measured rss_not_measured", "passes", "frame_allocs", "passes"])

    def test_telemetry_without_measurements_is_not_within_budget(self):
        self.assertEqual(self.lines("""import Library.Core.Data.JSON;
import Library.Testing.UiTelemetry;

void show(UiTelemetry telemetry) {
	TelemetryStats stats = telemetry.summarize();
	Map<string, JSONValue> shown = JSON.asObject(stats.toJSONValue()) || {};
	bool says = JSON.asString(shown["max_alloc_delta"]) == "not measured";
	Console.print(f"{stats.withinBudget} {stats.maxAllocDelta == null} {says} {JSON.asString(shown["p99_ns"]) || "timed"}");
}

void main() {
	UiTelemetry telemetry = UiTelemetry(120.0);
	show(telemetry);
	telemetry.recordFrame(1000, 1000, 1000, 1000, 1000, 1000, 0);
	show(telemetry);
	telemetry.recordFrame(1000, 1000, 1000, 1000, 1000, 1000);
	show(telemetry);
	UiTelemetry stopped = UiTelemetry(120.0);
	stopped.recordFrame(0, 0, 0, 0, 0, 0, 0);
	show(stopped);
}
"""), ["false true true not measured", "true false false timed", "false true true timed", "false false false not measured"])

    SUITE = """import Library.System.Clock;
import Library.Testing.QaSuite;

class App {
	public string state = "closed";
	public bool stuck = false;
	public App() {}

	public void open(i64 millis) {
		Clock.sleepMillis(millis);
		self.state = self.stuck ? "closed" : "open";
	}
}

void show(QaCoverageReport report) {
	Console.print(f"{report.passed} {report.visitedStates}/{report.totalStates} {report.visitedEdges}/{report.totalEdges}");
	for v in report.violations {
		Console.print(f"{v.code}: {v.message}");
	}
}

QaSuite suite(App app, i64 millis, QaBudget? budget) {
	return QaSuite("App", "closed", () => { app.state = "closed"; }, () => app.state, budget)
		.addEdge("closed", "open", "open", () => { app.open(millis); });
}
"""

    def test_a_suite_fails_when_the_app_is_not_where_the_suite_says(self):
        self.assertEqual(self.lines(self.SUITE + """
void main() {
	App app = App();
	show(suite(app, 0, null).verifyFullCoverage());
	app.stuck = true;
	show(suite(app, 0, null).verifyFullCoverage());
	show(suite(app, 0, null).runMonkey(7, 3));
}
"""), ["true 2/2 1/1", "false 1/2 0/1",
       'state_not_reached: edge "closed->open->open" should end in state "open", and the app is in "closed"',
       "false 1/2 0/1",
       'state_not_reached: edge "closed->open->open" should end in state "open", and the app is in "closed"'])

    def test_a_suite_holds_its_own_steps_to_its_budget(self):
        self.assertEqual([line.split(":")[0] for line in self.lines(self.SUITE + """
void main() {
	QaBudget timed = QaBudget.forRefreshHz(120.0).withMaxFrameAllocs(null);
	show(suite(App(), 30, timed).verifyFullCoverage());
	show(suite(App(), 30, timed.withMaxFrameAllocs(0).withMaxHitches(9)).verifyFullCoverage());
	QaSuite recorded = suite(App(), 30, timed.withMaxFrameAllocs(0));
	recorded.recordFrameSample(1000000, 0);
	show(recorded.verifyFullCoverage());
}
""")], ["false 2/2 1/1", "frame_budget", "hitch_count", "false 2/2 1/1", "frame_budget", "frame_allocs_not_measured",
        "true 2/2 1/1"])

    def test_a_stall_is_as_long_as_the_app_was_stuck(self):
        self.assertEqual(self.lines("""import Library.System.Clock;
import Library.Testing.UiWatchdog;

void main() {
	UiWatchdog given = UiWatchdog(25, 1000);
	try {
		given.beatAt(1000000000, 1);
		given.beatAt(1010000000, 2);
		Console.print(given.stallCount);
		given.beatAt(1310000000, 3);
		given.beatAt(1320000000, 4);
		StallEvent only = given.stallEvents()[0];
		Console.print(f"{given.stallCount} {only.frameIndex} {only.stallDurationNanos} {given.maxStallNanos}");
		given.pause();
		given.beatAt(9000000000, 5);
		Console.print(given.stallCount);
	} finally {
		given.close();
	}
	UiWatchdog live = UiWatchdog(25, 5);
	try {
		live.beat(7);
		Clock.sleepMillis(150);
		live.beat(8);
		StallEvent stuck = live.stallEvents()[0];
		Console.print(f"{live.stallCount} {stuck.frameIndex} {stuck.stallDurationNanos >= 150000000} {live.isMeasuring}");
	} finally {
		live.close();
	}
}
"""), ["0", "1 2 300000000 300000000", "1", "1 7 true true"])

    def test_nothing_is_timed_on_a_target_whose_clock_reads_0(self):
        package = self.package("Program", {"Program.btrc": self.SUITE.replace("import Library.Testing.QaSuite;", """import Library.Testing.QaSuite;
import Library.Testing.TestRunner;
import Library.Testing.UiWatchdog;""") + """
void main() {
	show(suite(App(), 0, QaBudget.forRefreshHz(120.0)).verifyFullCoverage());
	Console.print(TestSuite("Sums").add("adds", () => {}).run().toHumanSummary());
	UiWatchdog dog = UiWatchdog(25, 5);
	try {
		dog.beat(0);
		dog.beat(1);
		Console.print(f"{dog.isMeasuring} {dog.toJSON().contains("not measured")}");
	} finally {
		dog.close();
	}
}
"""})
        made = build(package, self.store, target="web", jobs=2)
        self.assertEqual(made.diagnostics, [])
        program = package / "web"
        subprocess.run([executable_on_path("cc"), "-std=c11", "-w", *made.outputs, "-o", str(program)], check=True, timeout=120)
        ran = subprocess.run([str(program)], check=True, capture_output=True, text=True, timeout=60)
        self.assertEqual([line.split(": ")[0] for line in ran.stdout.splitlines()], [
            "false 2/2 1/1", "frame_time_not_measured", "frame_allocs_not_measured", "rss_not_measured",
            "[PASS] Sums.adds (not measured)", "Summary", "false true"])


UI = (*CORE, "Library.UI", "Library.Testing.UI")

WINDOW = """import Library.Testing.UI.AutoQaHarness;
import Library.Testing.UI.UiMonkey;
import Library.Testing.UiTelemetry;
import Library.Testing.UiWatchdog;
import Library.Testing.QaSuite;
import Library.UI.ControlCatalog;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.Session;
import Library.UI.Tree.ViewTree;

u64 window(UiSession session, f64 width, f64 height) {
	u64 made = session.host.createNode(ControlKind.Window, "window");
	session.tree.setPreferredSize(made, width, height);
	return made;
}

u64 button(UiSession session, u64 parent, string tag) {
	u64 made = session.host.createNode(ControlKind.Button, tag);
	session.tree.setTitle(made, "Play");
	session.tree.setPreferredSize(made, 80.0, 32.0);
	session.host.appendChild(parent, made);
	return made;
}

string codes(Vector<QaViolation> found) {
	Vector<string> codes = Vector<string>();
	for v in found {
		codes.push(v.code);
	}
	return codes.isEmpty ? "passes" : string.join(codes, " ");
}
"""


class Windows(Programs):
    def test_a_view_that_is_built_again_is_counted(self):
        self.assertEqual(self.lines(WINDOW + """
void main() {
	UiSession session = UiSession.headless(640, 400, 120.0);
	try {
		u64 root = window(session, 640.0, 400.0);
		u64 last = button(session, root, "play");
		session.sync();
		Console.print(session.viewRebuildCount);
		for (i64 i = 0; i < 200; i += 1) {
			session.host.destroySubtree(last);
			last = button(session, root, "play");
			session.sync();
		}
		Console.print(session.viewRebuildCount);
		button(session, root, "stop");
		Console.print(session.viewRebuildCount);
		UiTelemetry telemetry = UiTelemetry(120.0);
		ResizeSweepReport kept = UiMonkey.benchmarkResizeSweep(session, 320.0, 240.0, 640.0, 400.0, 4, telemetry);
		Console.print(f"{kept.passed} {codes(kept.violations)}");
		u64 badge = button(session, root, "badge");
		ControlHost host = session.host;
		host.onClick(last, (u64 clicked) => {
			host.destroySubtree(badge);
			badge = host.createNode(ControlKind.Button, "badge");
			host.appendChild(root, badge);
		});
		MonkeyRunReport clicked = UiMonkey.runSeededMonkey(session, 7, 40, UiTelemetry(120.0));
		Console.print(f"{clicked.passed} {clicked.viewRebuildDelta > 0} {codes(clicked.violations)}");
	} finally {
		session.close();
	}
}
""", UI), ["0", "200", "200", "true passes", "false true view_rebuild_during_monkey"])

    def test_the_audit_sees_unreadable_text_and_buttons_without_a_name(self):
        self.assertEqual(self.lines(WINDOW + """import Library.Testing.UI.LayoutAudit;

void audit(string what, Function<void(UiSession, u64)> build) {
	UiSession session = UiSession.headless(640, 400, 120.0);
	try {
		u64 root = window(session, 640.0, 400.0);
		u64 panel = session.host.createNode(ControlKind.Surface, "panel");
		session.tree.setBackground(panel, 0xFFFFFFFF);
		session.tree.setPreferredSize(panel, 400.0, 200.0);
		session.host.appendChild(root, panel);
		build(session, panel);
		session.sync();
		LayoutAuditReport report = LayoutAudit.audit(session);
		Vector<string> found = Vector<string>();
		for v in report.violations {
			found.push(v.code);
		}
		Console.print(f"{what}: {found.isEmpty ? "passes" : string.join(found, " ")}");
	} finally {
		session.close();
	}
}

void label(UiSession session, u64 panel, u32 color, f64 width, string text) {
	u64 made = session.host.createNode(ControlKind.Label, "label");
	session.tree.setText(made, text);
	session.tree.setForeground(made, color);
	session.tree.setPreferredSize(made, width, 24.0);
	session.host.appendChild(panel, made);
}

void main() {
	audit("white on white", (UiSession s, u64 panel) => { label(s, panel, 0xFFFFFFFF, 200.0, "Hello"); });
	audit("almost clear black", (UiSession s, u64 panel) => { label(s, panel, 0x00000020, 200.0, "Hello"); });
	audit("black on white", (UiSession s, u64 panel) => { label(s, panel, 0x000000FF, 200.0, "Hello"); });
	audit("waiting", (UiSession s, u64 panel) => { label(s, panel, 0x000000FF, 200.0, "Loading..."); });
	audit("opens a dialog", (UiSession s, u64 panel) => { s.tree.setTitle(button(s, panel, "open"), "Open..."); });
	audit("no name", (UiSession s, u64 panel) => { s.tree.setTitle(button(s, panel, "open"), " "); });
}
""", UI), ["white on white: low_contrast", "almost clear black: low_contrast", "black on white: passes", "waiting: passes",
           "opens a dialog: passes", "no name: unnamed_control"])

    def test_the_harness_fails_a_goal_nobody_measured_and_an_app_that_did_nothing(self):
        self.assertEqual(self.lines(WINDOW + """import Library.Core.Data.JSON;
import Library.Testing.Goals;
import Library.Testing.UI.UiDriver;
import Library.UI.Inspection;

string status(AutoQaReport report) {
	GoalReport? goals = report.goalReport;
	return f"{report.passed} {codes(report.violations)} {goals != null ? goals.pendingGoals : 0}";
}

AutoQaReport check(UiSession session, string metric) {
	GoalRegistry goals = GoalRegistry()
		.addMilestone(MilestoneSpec("m1", "First", 1))
		.addGoal(GoalSpec("goal", "Goal", "perf", metric, GoalComparator.LessOrEqual, 1000.0, "count", "test", "m1", 1));
	return AutoQaHarness.runHeadlessSuite(session, 320.0, 240.0, 640.0, 400.0, 3, 5, 6, null, null, null, goals);
}

void main() {
	UiSession session = UiSession.headless(640, 400, 120.0);
	try {
		button(session, window(session, 640.0, 400.0), "play");
		session.sync();
		Console.print(status(check(session, "view_rebuilds")));
		Console.print(status(check(session, "edge_coverage_pct")));
		Console.print(status(check(session, "watchdog_stalls")));
		u64 seed = 0;
		MonkeyRunReport ran = UiMonkey.runSeededMonkey(session, seed, 1, UiTelemetry(120.0));
		while (ran.dispatchedCount > 0 && seed < 100) {
			seed += 1;
			ran = UiMonkey.runSeededMonkey(session, seed, 1, UiTelemetry(120.0));
		}
		Console.print(f"{ran.passed} {codes(ran.violations)}");
	} finally {
		session.close();
	}
}
""", UI), ["true passes 0", "false goals_failed 1", "false goals_failed 1", "false monkey_did_nothing"])

    def test_a_list_follows_the_scroll_and_selects_the_clicked_row(self):
        self.assertEqual(self.lines(WINDOW + """import Library.UI.Geometry;
import Library.UI.Inspection;
import Library.UI.ThemeCatalog;
import Library.UI.Widgets.ListView;

UiInspectNode? shown(UiSession session, string text) {
	for node in session.inspectTree() {
		if (node.text == text) {
			return node;
		}
	}
	return null;
}

void main() {
	UiSession session = UiSession.headless(640, 400, 120.0);
	try {
		u64 root = window(session, 640.0, 400.0);
		ListView<string> list = ListView<string>(session.host, root, "songs", 40.0, 2, (i64 _index, string song) => song);
		Vector<string> songs = Vector<string>();
		for (i64 i = 0; i < 100000; i += 1) {
			songs.push(f"Song {i}");
		}
		list.setItems(session.host, songs, 640.0, 400.0);
		list.onSelect((i64 index, string song) => { Console.print(f"picked {index} {song}"); });
		session.sync();
		Console.print(f"{shown(session, "Song 0") != null} {shown(session, "Song 5000") != null}");
		Console.print(session.dispatchEvent(UiSyntheticEvent.Scroll(list.rootHandle, 0.0, 200000.0)));
		UiInspectNode? song = shown(session, "Song 5002");
		Console.print(f"{shown(session, "Song 0") != null} {song != null} {list.view.visibleFirst}");
		if (song != null) {
			Rect at = song.frame;
			session.dispatchEvent(UiSyntheticEvent.PointerDown(at.x + 4.0, at.y + 4.0, 1));
			session.dispatchEvent(UiSyntheticEvent.PointerUp(at.x + 4.0, at.y + 4.0, 2));
			session.sync();
			u32 accent = themeColorRgba(ThemeMode.Dark, ColorToken.Accent);
			UiInspectNode? picked = shown(session, "Song 5002");
			UiInspectNode? other = shown(session, "Song 5003");
			Console.print(f"{picked != null && picked.bgRgba == accent} {other != null && other.bgRgba == accent}");
		}
		session.dispatchEvent(UiSyntheticEvent.Scroll(list.rootHandle, 0.0, -400.0));
		session.dispatchEvent(UiSyntheticEvent.Scroll(list.rootHandle, 0.0, 400.0));
		Console.print(f"{list.selectedIndex} {list.totalRowSlotCount < 20} {session.viewRebuildCount}");
	} finally {
		session.close();
	}
}
""", UI), ["true false", "true", "false true 4998", "picked 5002 Song 5002", "true false", "5002 true 0"])


class Journeys(Programs):
    PLAYER = WINDOW + """import Library.Core.Commands.Commands;
import Library.Core.Data.JSON;
import Library.Core.Time.Duration;
import Library.Core.Time.Timer;
import Library.System.Clock;

void main() {
	UiSession session = UiSession.headless(640, 400, 120.0);
	try {
		u64 root = window(session, 640.0, 400.0);
		u64 play = button(session, root, "play");
		u64 stop = button(session, root, "stop");
		session.tree.setEnabled(stop, false);
		ControlHost host = session.host;
		bool playing = false;
		Deadline loaded = Clock.deadlineAfter(Duration.fromMillis(300));
		host.onClick(play, (u64 clicked) => {
			playing = !playing;
			host.tree.setTitle(clicked, playing ? "Pause" : "Play");
		});
		session.commands.register(CommandSpec("player.view", "What the player shows"), (JSONValue params) => {
			Map<string, JSONValue> track = {"name": JSONValue.Text("Intro"), "loaded": JSONValue.Bool(loaded.isExpired)};
			return CommandOutcome(JSONValue.Object({"playing": JSONValue.Bool(playing), "volume": JSONValue.Int(1), "track": JSONValue.Object(track)}));
		});
		session.sync();
		AutoQaHarness.serveIfDriverSockSet(session, UiTelemetry(120.0));
	} finally {
		session.close();
	}
}
"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        tool = Path(cls.folder.name) / "btrc-drive"
        shutil.copytree(ROOT / "tools" / "btrc-drive", tool)
        app = Path(cls.folder.name) / "Player"
        app.mkdir()
        (app / "package.btrd").write_text("package Player;\n" + "".join(f"dependency {use};\n" for use in UI))
        (app / "Player.btrc").write_text(cls.PLAYER)
        cls.tool, cls.app = build(tool, cls.store, jobs=2), build(app, cls.store, jobs=2)

    def journey(self, *steps: dict) -> tuple[bool, list]:
        """Whether a journey through the player passes, and why each of its steps fails (None for one that doesn't)."""
        self.assertEqual(self.tool.diagnostics + self.app.diagnostics, [])
        script = Path(self.folder.name) / f"{self.id()}.json"
        script.write_text(json.dumps({"name": "player", "steps": steps}))
        ran = subprocess.run([self.tool.executable, "run", "--cuj", str(script), self.app.executable],
                             capture_output=True, text=True, timeout=60, env={**os.environ, "BTRC_GUI_BACKGROUND": "1"})
        self.assertTrue(ran.stdout, ran.stderr)
        shown = json.loads(ran.stdout)
        self.assertEqual(ran.returncode, 0 if shown["passed"] else 1)
        return shown["passed"], [step.get("assertion_error") if isinstance(step, dict) else None
                                 for step in shown["results"]]

    def test_input_that_nobody_took_fails(self):
        self.assertEqual(self.journey(
            {"op": "click", "tag": "play"},
            {"op": "click", "tag": "stop"},
            {"op": "click", "tag": "stop", "dispatched": False},
            {"op": "click", "tag": "play", "dispatched": False},
            {"op": "events", "events": [{"type": "click", "tag": "play"}, {"type": "click", "tag": "stop"}]},
            {"op": "undo"},
        ), (False, [None, "the app took nothing", None, "the app took the input, and the step expects it to take nothing",
                    "the app took 1 of 2 events", "there was nothing to undo"]))

    def test_expect_and_query_compare_what_the_app_shows(self):
        view = {"op": "query", "id": "player.view"}
        self.assertEqual(self.journey(
            {**view, "expect": {"playing": False, "volume": 1.0, "track": {"name": "Intro"}}},
            {"op": "expect", "title": "Play"},
            {"op": "expect", "tag": "stop", "expect": {"enabled": False}},
            {"op": "expect", "tag": "record", "absent": True},
            {"op": "click", "tag": "play"},
            {"op": "expect", "tag": "play", "expect": {"title": "Pause"}},
            {**view, "expect": {"playing": True}},
        ), (True, [None] * 7))
        self.assertEqual(self.journey(
            {**view, "expect": {"track": {"name": "Outro"}}},
            {**view, "expect": {"track": {"length": 3}}},
            {"op": "expect", "tag": "play", "expect": {"title": "Pause"}},
            {"op": "expect", "tag": "play", "absent": True},
            {"op": "expect", "title": "Record"},
            {"op": "inspect", "tag": "record"},
        ), (False, ['track.name is "Intro" (expected "Outro")', "track.length is missing (expected 3)",
                    'title is "Play" (expected "Pause")', "the app still has this node", "the app has no such node",
                    "the app has no such node"]))

    def test_wait_lasts_until_what_it_expects_or_its_limit(self):
        loaded = {"op": "wait", "id": "player.view", "expect": {"track": {"loaded": True}}}
        self.assertEqual(self.journey(
            {"op": "query", "id": "player.view", "expect": {"track": {"loaded": False}}},
            {**loaded, "timeoutMs": 40}, loaded,
            {"op": "wait", "ms": 10}, {"op": "wait", "tag": "play"},
            {"op": "wait", "title": "Pause", "timeoutMs": 40},
        ), (False, [None, "track.loaded is false (expected true)", None, None, None, "the app has no such node"]))


if __name__ == "__main__":
    unittest.main()
