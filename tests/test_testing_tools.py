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
        text = "import Library.Core.Time.Clock;\nvoid main() {\n\twhile (true) { Clock.sleepMillis(50); }\n}\n"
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
"""), ["assertion failed [equalItems] at Program.Program:8: expected 5 as item 1, got 2",
       "assertion failed [equalItems] at Program.Program:9: expected 2 items, got 3 items",
       "assertion failed [equalItems] at Program.Program:10 (drums): expected \"hat\" as item 1, got \"snare\""])

    def test_a_failed_check_shows_the_values(self):
        said = self.lines("""import Library.Testing.Expect;

struct Take {
	public string name;
	public i64 bars = 4;
}

void failing(Function<void()> check) {
	Console.print(Expect.throws(check));
}

void main() {
	Vector<i64> takes = [1, 2];
	i64? chosen = 7;
	failing(() => { Expect.equal(i64(3), 4); });
	failing(() => { Expect.equal("", "kick "); });
	failing(() => { Expect.equal("a".repeat(300), "b"); });
	failing(() => { Expect.equal(Take("intro"), Take("intro", 8)); });
	failing(() => { Expect.notEqual("kick", "kick"); });
	failing(() => { Expect.lessThan(i64(7), 5); });
	failing(() => { Expect.lessOrEqual(f64(2.5), 1.5); });
	failing(() => { Expect.greaterThan(i64(4), 4); });
	failing(() => { Expect.greaterOrEqual(i64(3), 4); });
	failing(() => { Expect.containsItem(takes, 3); });
	failing(() => { Expect.isNull(chosen); });
}
""")
        expected = [("equal", "4, got 3"), ("equal", '"kick ", got ""'), ("equal", f'"b", got "{"a" * 300}"'),
                    ("equal", 'Take(name = "intro", bars = 8), got Take(name = "intro", bars = 4)'),
                    ("notEqual", 'another value than "kick"'), ("lessThan", "less than 5, got 7"),
                    ("lessOrEqual", "at most 1.5, got 2.5"), ("greaterThan", "more than 4, got 4"),
                    ("greaterOrEqual", "at least 4, got 3"), ("containsItem", "a list with 3, got [1, 2]"),
                    ("isNull", "null, got 7")]
        self.assertEqual(said, [f"assertion failed [{check}] at Program.Program:{line}: expected {values}"
                                for line, (check, values) in enumerate(expected, 15)])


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

    def test_a_process_says_when_nobody_counted_its_allocations(self):
        self.assertEqual(self.lines("""import Library.Core.Data.JSON;
import Library.System.ProcessMetrics;

string counted(ProcessSnapshot sample) {
	return JSON.stringify((JSON.asObject(sample.toJSONValue()) || Map<string, JSONValue>())["heap_allocs"] || JSONValue.Text("nothing"));
}

void main() {
	ProcessSnapshot alone = ProcessMetrics.sample();
	ProcessSnapshot before = ProcessMetrics.sample(10);
	ProcessSnapshot after = ProcessMetrics.sample(25);
	Console.print(f"{counted(alone)} {counted(before)} {counted(ProcessMetrics.sample(0))}");
	Console.print(f"{ProcessMetrics.diff(before, after).allocDelta == 15} {ProcessMetrics.diff(before, alone).allocDelta == -10}");
	ProcessSnapshot none = ProcessSnapshot(1, 2, 3);
	Console.print(f"{none == ProcessSnapshot(1, 2, 3)} {none == ProcessSnapshot(1, 2, 3, 0)} {ProcessDelta(1, 2, 3, 0) == ProcessDelta(1, 2, 3, null)}");
}
"""), ["null 10 0", "true false", "true false false"])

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

    SUITE = """import Library.Core.Time.Clock;
import Library.Testing.QaSuite;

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
""")], ["false 2/2 1/1", "frame_budget", "hitch_count", "false 2/2 1/1", "frame_budget", "frame_allocs",
        "true 2/2 1/1"])

    def test_allocations_are_counted_for_each_thread(self):
        self.assertEqual(self.lines("""import Library.Core.Concurrency.Task;
import Library.Core.Memory.Runtime;
import Library.Testing.Measure;

class Node {
	public i64 id;
	public Node(i64 id) { self.id = id; }
}

i64 make(i64 count) {
	i64 before = Measure.allocations();
	for (i64 i = 0; i < count; i += 1) {
		Node(i);
	}
	return Measure.allocations() - before;
}

void main() {
	Console.print(f"{make(0)} {make(100)}");
	i64 before = Runtime.allocationCount();
	Task<i64> other = spawn(() => make(1000));
	Console.print(other.join());
	Console.print(Runtime.allocationCount() - before < 1000);
}
"""), ["0 100", "1000", "true"])

    def test_a_stall_is_as_long_as_the_app_was_stuck(self):
        self.assertEqual(self.lines("""import Library.Core.Time.Clock;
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

    def test_a_heartbeat_never_waits(self):
        """What a heartbeat ends goes into a ring. When that is full, the stall is dropped and counted."""
        self.assertEqual(self.lines("""import Library.Core.Time.Clock;
import Library.Testing.UiWatchdog;

void beatFromFour(IUiWatchdog shown) {
	Vector<i64> threads = [1, 2, 3, 4];
	parallel for _thread in threads {
		for (i64 i = 0; i < 200000; i += 1) {
			shown.beat(i);
		}
	}
}

/// Four threads beat at the same time, while the watchdog's own looks.
void manyThreads() {
	UiWatchdog busy = UiWatchdog(200, 1);
	try {
		for (i64 round = 0; round < 2; round += 1) {
			beatFromFour(busy);
			Console.print(f"{busy.stallCount}");
			Clock.sleepMillis(400);
			Console.print(f"{busy.stallCount}");
		}
		busy.beat(1);
		Console.print(f"{busy.stallCount} {busy.stallEvents()[1].stallDurationNanos >= 400000000} {busy.droppedEventCount}");
	} finally {
		busy.close();
	}
}

void main() {
	// Only heartbeats, and nobody looks: more stalls end than fit.
	UiWatchdog dog = UiWatchdog(10, 100000);
	try {
		for (i64 i = 0; i < 301; i += 1) {
			dog.beatAt(1 + i * 100000000, i);
		}
		Vector<StallEvent> found = dog.stallEvents();
		Console.print(f"{dog.stallCount} {dog.droppedEventCount} {found.length} {found[0].frameIndex} {found[255].frameIndex} {found[255].stallDurationNanos}");
		// Now there is room again.
		dog.beatAt(1 + 301 * 100000000, 301);
		found = dog.stallEvents();
		Console.print(f"{dog.stallCount} {found[found.length - 1].frameIndex} {found.length}");
	} finally {
		dog.close();
	}
	// A look finds the stall, and the heartbeat that ends it gives it its length.
	UiWatchdog looked = UiWatchdog(10, 100000);
	try {
		looked.beatAt(1000, 7);
		Console.print(f"{looked.pollOnce(20001000)} {looked.pollOnce(30001000)} {looked.stallCount} {looked.maxStallNanos}");
		looked.beatAt(90001000, 8);
		Console.print(f"{looked.stallCount} {looked.stallEvents()[0].stallDurationNanos} {looked.stallEvents()[0].frameIndex} {looked.maxStallNanos}");
	} finally {
		looked.close();
	}
	manyThreads();
}
"""), ["300 44 256 0 255 100000000", "301 300 212", "true false 1 30000000", "1 90000000 7 90000000", "0", "1", "1", "2", "2 true 0"])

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
            "false 2/2 1/1", "frame_time_not_measured", "frame_allocs", "rss_not_measured",
            "[PASS] Sums.adds (not measured)", "Summary", "false true"])


UI = (*CORE, "Library.Commands", "Library.Geometry", "Library.Image", "Library.UI", "Library.Testing.UI")

WINDOW = """import Library.Core.Collections.Handle;
import Library.Testing.UI.AutoQaHarness;
import Library.Testing.UI.UiMonkey;
import Library.Testing.UiTelemetry;
import Library.Testing.UiWatchdog;
import Library.Testing.QaSuite;
import Library.UI.ControlCatalog;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.Session;
import Library.UI.Tree.ViewTree;
import Library.UI.View.View;

Handle<View> window(UiSession session, f64 width, f64 height) {
	Handle<View> made = session.host.createNode(ControlKind.Window, "window");
	session.tree.setPreferredSize(made, width, height);
	return made;
}

Handle<View> button(UiSession session, Handle<View> parent, string tag) {
	Handle<View> made = session.host.createNode(ControlKind.Button, tag);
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
		Handle<View> root = window(session, 640.0, 400.0);
		Handle<View> last = button(session, root, "play");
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
		Handle<View> badge = button(session, root, "badge");
		ControlHost host = session.host;
		host.onClick(last, (Handle<View> clicked) => {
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
        self.assertEqual(self.lines(WINDOW + """import Library.Image.Color;
import Library.Testing.UI.LayoutAudit;

void audit(string what, Function<void(UiSession, Handle<View>)> build) {
	UiSession session = UiSession.headless(640, 400, 120.0);
	try {
		Handle<View> root = window(session, 640.0, 400.0);
		Handle<View> panel = session.host.createNode(ControlKind.Surface, "panel");
		session.tree.setBackground(panel, Color.hex(0xFFFFFFFF));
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

void label(UiSession session, Handle<View> panel, Color color, f64 width, string text) {
	Handle<View> made = session.host.createNode(ControlKind.Label, "label");
	session.tree.setText(made, text);
	session.tree.setForeground(made, color);
	session.tree.setPreferredSize(made, width, 24.0);
	session.host.appendChild(panel, made);
}

void main() {
	audit("white on white", (UiSession s, Handle<View> panel) => { label(s, panel, Color.white, 200.0, "Hello"); });
	audit("almost clear black", (UiSession s, Handle<View> panel) => { label(s, panel, Color(0, 0, 0, 32), 200.0, "Hello"); });
	audit("black on white", (UiSession s, Handle<View> panel) => { label(s, panel, Color.black, 200.0, "Hello"); });
	audit("waiting", (UiSession s, Handle<View> panel) => { label(s, panel, Color.black, 200.0, "Loading..."); });
	audit("opens a dialog", (UiSession s, Handle<View> panel) => { s.tree.setTitle(button(s, panel, "open"), "Open..."); });
	audit("no name", (UiSession s, Handle<View> panel) => { s.tree.setTitle(button(s, panel, "open"), " "); });
}
""", UI), ["white on white: low_contrast", "almost clear black: low_contrast", "black on white: passes", "waiting: passes",
           "opens a dialog: passes", "no name: unnamed_control"])

    def test_only_the_allocations_of_the_app_are_counted(self):
        self.assertEqual(self.lines("""import Library.Commands.Commands;
import Library.Image.Color;
import Library.Testing.QaSuite;
import Library.Core.Collections.Handle;
import Library.Testing.UI.UiMonkey;
import Library.Testing.UiTelemetry;
import Library.UI.Inspection;
import Library.UI.PixelSurface;
import Library.UI.ThemeCatalog;
import Library.UI.View.View;

class Waste {}

/// An app that takes every event and makes `waste` objects for each of them and for each frame, or draws nothing.
class Idle implements IUiDriverTarget {
	i64 waste;
	bool blank;
	public Idle(i64 waste, bool blank = false) { self.waste = waste; self.blank = blank; }
	private void work() { for (i64 i = 0; i < self.waste; i += 1) { Waste(); } }
	public Vector<UiInspectNode> inspectTree() { return Vector<UiInspectNode>(); }
	public UiInspectNode? inspectNode(Handle<View> handle) { return null; }
	public Handle<View> pressedNode { get => Handle(); }
	public bool dispatchEvent(UiSyntheticEvent ev) { self.work(); return true; }
	private Commands none = Commands();
	public Commands commands { get => self.none; }
	public void captureFrame(FrameBuffer into) { self.work(); if (!self.blank) { into.resize(8, 8); into.surface.setColorAt(4, 4, Color.white); } }
	public i64 viewRebuildCount { get => 0; }
	public f64 displayRefreshHz { get => 120.0; }
	public f64 backingScale { get => 1.0; }
	public ThemeMode themeMode { get => ThemeMode.Dark; }
}

string codes(Vector<QaViolation> found) {
	return string.join(found.map<string>((v) => v.code), " ");
}

void show(Idle app) {
	ResizeSweepReport swept = UiMonkey.benchmarkResizeSweep(app, 320.0, 240.0, 640.0, 400.0, 5, UiTelemetry(120.0));
	PlaybackReport played = UiMonkey.benchmarkPlayback(app, 3, UiTelemetry(120.0));
	i64 most = 0;
	for (u64 seed = 0; seed < 30; seed += 1) { // one event each, so that every kind of event is measured alone
		most = Math.max(most, UiMonkey.runSeededMonkey(app, seed, 1, UiTelemetry(120.0)).stats.maxAllocDelta || -1);
	}
	Console.print(f"{swept.stats.maxAllocDelta || -1} {played.stats.maxAllocDelta || -1} {most}");
	Console.print(f"{swept.passed} {codes(swept.violations)} {played.passed} {codes(played.violations)}");
}

void main() {
	show(Idle(0));
	show(Idle(1));
	Console.print(codes(UiMonkey.benchmarkPlayback(Idle(0, true), 1, UiTelemetry(120.0)).violations));
}
""", UI), ["0 0 0", "true  true ", "1 1 3", "false frame_allocs false frame_allocs", "empty_framebuffer"])

    def test_a_resize_and_a_captured_frame_allocate_nothing(self):
        self.assertEqual(self.lines(WINDOW + """import Library.Image.Image;
import Library.Testing.Measure;
import Library.UI.PixelSurface;

void main() {
	UiSession session = UiSession.headless(640, 400, 120.0);
	try {
		button(session, window(session, 640.0, 400.0), "play");
		session.sync();
		ResizeSweepReport swept = UiMonkey.benchmarkResizeSweep(session, 320.0, 240.0, 640.0, 400.0, 9, UiTelemetry(120.0));
		PlaybackReport played = UiMonkey.benchmarkPlayback(session, 3, UiTelemetry(120.0));
		Console.print(f"{Measure.text(swept.stats.maxAllocDelta)} {Measure.text(played.stats.maxAllocDelta)}");
		FrameBuffer buffer = FrameBuffer();
		session.captureFrame(buffer);
		Image kept = buffer.copy();
		i64 grown = 0;
		for (i64 width = 320; width < 960; width += 16) { // the window's edge is dragged, and every frame captured
			session.backend.resizeSurface(f64(width), 400.0);
			i64 start = Measure.allocations();
			session.captureFrame(buffer);
			grown += Measure.allocations() > start ? 1 : 0;
		}
		Console.print(f"{grown} {buffer.width}x{buffer.height} {buffer.copy().bytes.length}");
		session.backend.resizeSurface(320.0, 240.0);
		session.captureFrame(buffer);
		Console.print(f"{kept.width}x{kept.height} {kept.differingPixels(buffer.copy())}");
	} finally {
		session.close();
	}
}
""", UI), ["0 0", "3 944x400 1510400", "320x240 0"])

    def test_a_key_press_is_compared_as_numbers(self):
        self.assertEqual(self.lines("""import Library.Commands.Commands;
import Library.Testing.Measure;
import Library.UI.Input.Keymap;

i64 cost(Keymap keys, Commands commands, string chord) {
	i64 before = Measure.allocations();
	keys.dispatch(chord, commands, true);
	return Measure.allocations() - before;
}

void main() {
	for text in ["primary+a", "Ctrl+A", "control+a", "Alt+a", "option+a", "opt+a", " Shift + A ", "cmd+a", "command+a", "meta+a", "SUPER+a", "Ctrl+Alt+Shift+Cmd+ArrowRight", "audiovolumemute", "é"] {
		KeyChord? chord = KeyChord.parse(text);
		Console.print(chord != null ? f"{chord.format(true)} {chord.format(false)} {chord.key}" : "none");
	}
	for text in ["", "+", "Ctrl+", "Ctrl++", "Hyper+a", "a+b", "seventeenbytename"] {
		Console.print(KeyChord.parse(text) == null);
	}
	Keymap keys = Keymap();
	Commands commands = Commands();
	keys.bind("Primary+Shift+K", "clear");
	Console.print(f"{keys.lookupCommand("shift+cmd+k", true) || "none"} {keys.lookupCommand("shift+cmd+k", false) || "none"} {keys.lookupCommand("Cmd+K", true) || "none"}");
	Console.print(f"{keys.press(KeyChord(KeyName.of("Tab"), shift = true), commands, true) == KeyDispatchOutcome.FocusPrev} {keys.unbind("Ctrl+Shift+K")} {keys.bindingCount}");
	Console.print(f"{cost(keys, commands, "Escape")} {cost(keys, commands, "Shift+Tab")} {cost(keys, commands, "Primary+Shift+Z")} {cost(keys, commands, "Enter")} {cost(keys, commands, "?+?")}");
}
""", UI), ["Cmd+A Ctrl+A a", "Ctrl+A Ctrl+A a", "Ctrl+A Ctrl+A a", "Alt+A Alt+A a", "Alt+A Alt+A a", "Alt+A Alt+A a",
           "Shift+A Shift+A a", *["Cmd+A Meta+A a"] * 4,
           "Ctrl+Alt+Shift+Cmd+ARROWRIGHT Ctrl+Alt+Shift+Meta+ARROWRIGHT arrowright", "AUDIOVOLUMEMUTE AUDIOVOLUMEMUTE audiovolumemute",
           "é é é", *["true"] * 7, "clear none none", "true true 0", "0 0 0 0 0"])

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
		session.host.onClick(button(session, window(session, 640.0, 400.0), "play"), (Handle<View> clicked) => {});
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
        self.assertEqual(self.lines(WINDOW + """import Library.Core.Reactive.{Selection, StateList};
import Library.Geometry.Rect;
import Library.UI.Inspection;
import Library.UI.Items.{Item, ItemLayout};
import Library.UI.View.UI;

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
		Vector<string> songs = Vector<string>();
		for (i64 i = 0; i < 100000; i += 1) {
			songs.push(f"Song {i}");
		}
		StateList<string> list = StateList<string>(songs);
		Selection selection = Selection();
		View view = UI.items<string>(list, (song) => UI.label(song.value), ItemLayout.Rows(40.0), selection);
		UI.window("Songs", 640, 400).body(view).mount(session.host);
		session.sync();
		Console.print(f"{shown(session, "Song 0") != null} {shown(session, "Song 5000") != null}");
		Console.print(session.dispatchEvent(UiSyntheticEvent.Scroll(view.handle, 0.0, 200000.0)));
		UiInspectNode? song = shown(session, "Song 5002");
		Console.print(f"{shown(session, "Song 0") != null} {song != null} {shown(session, "Song 4998") != null} {shown(session, "Song 4997") != null}");
		if (song != null) {
			Rect at = song.frame;
			session.dispatchEvent(UiSyntheticEvent.PointerDown(at.x + 4.0, at.y + 4.0, 1));
			session.dispatchEvent(UiSyntheticEvent.PointerUp(at.x + 4.0, at.y + 4.0, 2));
			session.sync();
			string? first = list.first(selection);
			Console.print(f"picked {selection.length} {first || "none"}");
			UiInspectNode? before = shown(session, "Song 5001");
			UiInspectNode? picked = shown(session, "Song 5002");
			UiInspectNode? other = shown(session, "Song 5003");
			if (picked != null && other != null && before != null) {
				Console.print(f"{picked.background != other.background} {before.background == other.background}");
			}
		}
		session.dispatchEvent(UiSyntheticEvent.Scroll(view.handle, 0.0, -400.0));
		session.dispatchEvent(UiSyntheticEvent.Scroll(view.handle, 0.0, 400.0));
		Console.print(f"{selection.has<string>(list.keyAt(5002))} {session.tree.childCountOf(view.handle) < 20} {session.viewRebuildCount}");
	} finally {
		session.close();
	}
}
""", UI), ["true false", "true", "false true true false", "picked 1 Song 5002", "true true", "true true 0"])

    def test_every_view_of_items_follows_the_scroll(self):
        self.assertEqual(self.lines(WINDOW + """import Library.Core.Reactive.{Outline, Selection, StateList, StateRing};
import Library.UI.Inspection;
import Library.UI.Items.{Item, ItemLayout};
import Library.UI.View.UI;

bool shows(UiSession session, string text) {
	for node in session.inspectTree() {
		if (node.text == text) {
			return true;
		}
	}
	return false;
}

/// Whether the item at the start and the one far on are shown, before the scroll, after it and after scrolling back.
void follow(string name, UiSession session, Handle<View> root, View made, bool sideways, string first, string far) {
	Handle<View> view = made.id(name).mount(session.host, root);
	session.sync();
	string seen = f"{shows(session, first)} {shows(session, far)}";
	f64 x = sideways ? 100000.0 : 0.0;
	f64 y = sideways ? 0.0 : 100000.0;
	bool taken = session.dispatchEvent(UiSyntheticEvent.Scroll(view, x, y));
	seen += f", {taken} {shows(session, first)} {shows(session, far)}";
	session.dispatchEvent(UiSyntheticEvent.Scroll(view, -x, -y));
	Console.print(f"{name}: {seen}, {shows(session, first)} {shows(session, far)}");
	made.unmount(session.host);
}

void main() {
	Vector<string> songs = Vector<string>();
	StateRing<string> lines = StateRing<string>(4000);
	for (i64 i = 0; i < 20000; i += 1) {
		songs.push(f"Song {i}");
		if (i < 4000) {
			lines.add(songs[i]);
		}
	}
	StateList<string> list = StateList<string>(songs);
	UiSession session = UiSession.headless(640, 400, 120.0);
	try {
		Handle<View> root = window(session, 640.0, 400.0);
		Function<View(Item<string>)> cell = (song) => UI.label(song.value);
		follow("list", session, root, UI.items<string>(list, cell, ItemLayout.Rows(40.0)), false, "Song 0", "Song 2502");
		// Four columns of 154 points, so 100000 points are 617 lines.
		follow("grid", session, root, UI.items<string>(list, cell, ItemLayout.Grid(150.0), gap = 8.0), false, "Song 0", "Song 2472");
		follow("strip", session, root, UI.items<string>(list, cell, ItemLayout.Strip(100.0)), true, "Song 0", "Song 1002");
		Vector<i64> numbers = [];
		for (i64 i = 0; i < 20000; i += 1) {
			numbers.push(i);
		}
		Outline<i64> tree = StateList<i64>(numbers).outline((number) => number, (_number) => -1, Selection());
		follow("tree", session, root, UI.items<i64>(tree, (node) => UI.branch<i64>(tree, node, UI.label(songs[node.value])), ItemLayout.Rows(40.0)), false, "Song 0", "Song 2502");
		follow("log", session, root, UI.items<string>(lines, cell, ItemLayout.Rows(40.0)), false, "Song 0", "Song 2502");
		Console.print(session.viewRebuildCount);
	} finally {
		session.close();
	}
}
""", UI), [f"{name}: true false, true false true, true false" for name in ("list", "grid", "strip", "tree", "log")] + ["0"])

    def test_a_click_reaches_the_container_it_is_in(self):
        self.assertEqual(self.lines(WINDOW + """import Library.Geometry.Rect;
import Library.UI.Inspection;

Handle<View> inside(UiSession session, Handle<View> parent, ControlKind kind, string tag) {
	Handle<View> made = session.host.createNode(kind, tag);
	session.tree.setPreferredSize(made, 60.0, 20.0);
	session.host.appendChild(parent, made);
	return made;
}

void main() {
	UiSession session = UiSession.headless(640, 400, 120.0);
	try {
		ControlHost host = session.host;
		Handle<View> root = window(session, 640.0, 400.0);
		Handle<View> card = inside(session, root, ControlKind.Surface, "card");
		session.tree.setPreferredSize(card, 200.0, 200.0);
		Handle<View> group = inside(session, card, ControlKind.Grid, "group");
		Handle<View> title = inside(session, group, ControlKind.Label, "title");
		Handle<View> cover = inside(session, group, ControlKind.Image, "cover");
		Handle<View> play = inside(session, group, ControlKind.Button, "play");
		Handle<View> alone = inside(session, root, ControlKind.Label, "alone");
		host.onClick(card, (Handle<View> clicked) => { Console.print(f"card {clicked == card}"); });
		host.onDoubleClick(card, (Handle<View> clicked) => { Console.print(f"card twice {clicked == card}"); });
		session.sync();
		for node in [title, cover, card] {
			Console.print(session.dispatchEvent(UiSyntheticEvent.Click(node)));
		}
		session.dispatchEvent(UiSyntheticEvent.DoubleClick(title));
		UiInspectNode? seen = session.inspectNode(title);
		if (seen != null) {
			Rect at = seen.frame;
			session.dispatchEvent(UiSyntheticEvent.PointerDown(at.x + 2.0, at.y + 2.0, 1));
			session.dispatchEvent(UiSyntheticEvent.PointerUp(at.x + 2.0, at.y + 2.0, 2));
		}
		Console.print("a button keeps its click, and so does a label with a handler");
		session.dispatchEvent(UiSyntheticEvent.Click(play));
		session.dispatchEvent(UiSyntheticEvent.Click(alone));
		host.onClick(title, (Handle<View> clicked) => { Console.print(f"title {clicked == title}"); });
		session.dispatchEvent(UiSyntheticEvent.Click(title));
		session.tree.setEnabled(card, false);
		Console.print(session.dispatchEvent(UiSyntheticEvent.Click(cover)));
	} finally {
		session.close();
	}
}
""", UI), ["card true", "true", "card true", "true", "card true", "true", "card twice true", "card true",
           "a button keeps its click, and so does a label with a handler", "title true", "false"])


class Player(Programs):
    """btrc-drive, and a player for it to drive."""

    PLAYER = WINDOW + """import Library.Commands.{Command, Commands};
import Library.Core.Data.JSON;
import Library.Core.Time.Duration;
import Library.Core.Time.Timer;
import Library.Core.Time.Clock;

void main() {
	UiSession session = UiSession.headless(640, 400, 120.0);
	try {
		Handle<View> root = window(session, 640.0, 400.0);
		Handle<View> play = button(session, root, "play");
		Handle<View> stop = button(session, root, "stop");
		session.tree.setEnabled(stop, false);
		ControlHost host = session.host;
		bool playing = false;
		Deadline loaded = Deadline.after(Duration.fromMillis(300));
		host.onClick(play, (Handle<View> clicked) => {
			playing = !playing;
			host.tree.setTitle(clicked, playing ? "Pause" : "Play");
		});
		session.commands.register(Command("player.view", description = "What the player shows"), (args) => {
			Map<string, JSONValue> track = {"name": JSONValue.Text("Intro"), "loaded": JSONValue.Bool(loaded.isExpired)};
			return JSONValue.Object({"playing": JSONValue.Bool(playing), "volume": JSONValue.Int(1), "track": JSONValue.Object(track)});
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
        (app / "btrc.toml").write_text(manifest("Player", *UI))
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


class Journeys(Player):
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
