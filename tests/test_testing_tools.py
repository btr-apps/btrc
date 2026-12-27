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
        self.assertEqual(self.lines("""import Library.Testing.QASuite;

void show(Vector<QAViolation> found) {
	Vector<string> codes = Vector<string>();
	for v in found {
		codes.push(v.code);
	}
	Console.print(codes.isEmpty ? "passes" : string.join(codes, " "));
}

void main() {
	QABudget budget = QABudget(120.0);
	show(budget.evaluate(null, null, null, 0));
	show(QABudget(120.0, maxFrameAllocs = null, maxRSSBytes = 0).evaluate(1000000, null, null, 0));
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
import Library.Testing.UITelemetry;

void show(UITelemetry telemetry) {
	TelemetryStats stats = telemetry.summarize();
	Map<string, JSONValue> shown = JSON.asObject(stats.toJSONValue()) || {};
	bool says = JSON.asString(shown["max_alloc_delta"]) == "not measured";
	Console.print(f"{stats.withinBudget} {stats.maxAllocDelta == null} {says} {JSON.asString(shown["p99_ns"]) || "timed"}");
}

void main() {
	UITelemetry telemetry = UITelemetry(120.0);
	show(telemetry);
	telemetry.recordFrame(1000, 1000, 1000, 1000, 1000, 1000, 0);
	show(telemetry);
	telemetry.recordFrame(1000, 1000, 1000, 1000, 1000, 1000);
	show(telemetry);
	UITelemetry stopped = UITelemetry(120.0);
	stopped.recordFrame(0, 0, 0, 0, 0, 0, 0);
	show(stopped);
}
"""), ["false true true not measured", "true false false timed", "false true true timed", "false false false not measured"])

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
	show(suite(App(), 30, QABudget(120.0, maxFrameAllocs = null)).verifyFullCoverage());
	show(suite(App(), 30, QABudget(120.0, maxHitches = 9)).verifyFullCoverage());
	QASuite recorded = suite(App(), 30, QABudget(120.0));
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
import Library.Testing.UIWatchdog;

void main() {
	UIWatchdog given = UIWatchdog(25, 1000);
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
	UIWatchdog live = UIWatchdog(25, 5);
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

    def test_a_worker_can_record_a_heartbeat(self):
        self.assertEqual(self.lines("""import Library.Testing.UIWatchdog;

(WatchdogSender, @send Function<Vector<StallEvent>()>) work() {
	UIWatchdog dog = UIWatchdog(10, 100000);
	try {
		WatchdogSender sender = dog.sender;
		Vector<i64> frames = [1, 2];
		parallel for frame in frames { sender.beatAt(1000000, frame); }
		Console.print(dog.pollOnce(21000000));
		return (sender, dog.reader());
	} finally {
		dog.close();
	}
}

void main() {
	var (sender, read) = work();
	sender.beatAt(91000000, 3);
	Vector<StallEvent> stalls = read();
	Console.print(f"{stalls.length} {stalls[0].stallDurationNanos}");
}
"""), ["true", "1 20000000"])

    def test_a_heartbeat_never_waits(self):
        """What a heartbeat ends goes into a ring. When that is full, the stall is dropped and counted."""
        self.assertEqual(self.lines("""import Library.Core.Time.Clock;
import Library.Testing.UIWatchdog;

void beatFromFour(WatchdogSender shown) {
	Vector<i64> threads = [1, 2, 3, 4];
	parallel for _thread in threads {
		for (i64 i = 0; i < 200000; i += 1) {
			shown.beat(i);
		}
	}
}

/// Four threads beat at the same time, while the watchdog's own looks.
void manyThreads() {
	UIWatchdog busy = UIWatchdog(200, 1);
	try {
		for (i64 round = 0; round < 2; round += 1) {
			beatFromFour(busy.sender);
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
	UIWatchdog dog = UIWatchdog(10, 100000);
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
	UIWatchdog looked = UIWatchdog(10, 100000);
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
    def test_a_view_that_is_built_again_is_counted(self):
        self.assertEqual(self.lines(WINDOW + """
void main() {
	UISession session = UISession.headless(640, 400, 120.0);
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
		UITelemetry telemetry = UITelemetry(120.0);
		ResizeSweepReport kept = UIMonkey.benchmarkResizeSweep(session, 320.0, 240.0, 640.0, 400.0, 4, telemetry);
		Console.print(f"{kept.passed} {codes(kept.violations)}");
		Handle<View> badge = button(session, root, "badge");
		ControlHost host = session.host;
		host.onClick(last, (Handle<View> clicked) => {
			host.destroySubtree(badge);
			badge = host.createNode(ControlKind.Button, "badge");
			host.appendChild(root, badge);
		});
		MonkeyRunReport clicked = UIMonkey.runSeededMonkey(session, 7, 40, UITelemetry(120.0));
		Console.print(f"{clicked.passed} {clicked.viewRebuildDelta > 0} {codes(clicked.violations)}");
	} finally {
		session.close();
	}
}
""", UI), ["0", "200", "200", "true passes", "false true view_rebuild_during_monkey"])

    def test_the_audit_sees_unreadable_text_and_buttons_without_a_name(self):
        self.assertEqual(self.lines(WINDOW + """import Library.Image.Color;
import Library.Testing.UI.LayoutAudit;

void audit(string what, Function<void(UISession, Handle<View>)> build) {
	UISession session = UISession.headless(640, 400, 120.0);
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

void label(UISession session, Handle<View> panel, Color color, f64 width, string text) {
	Handle<View> made = session.host.createNode(ControlKind.Label, "label");
	session.tree.setText(made, text);
	session.tree.setForeground(made, color);
	session.tree.setPreferredSize(made, width, 24.0);
	session.host.appendChild(panel, made);
}

void main() {
	audit("white on white", (UISession s, Handle<View> panel) => { label(s, panel, Color.white, 200.0, "Hello"); });
	audit("almost clear black", (UISession s, Handle<View> panel) => { label(s, panel, Color(0, 0, 0, 32), 200.0, "Hello"); });
	audit("black on white", (UISession s, Handle<View> panel) => { label(s, panel, Color.black, 200.0, "Hello"); });
	audit("waiting", (UISession s, Handle<View> panel) => { label(s, panel, Color.black, 200.0, "Loading..."); });
	audit("opens a dialog", (UISession s, Handle<View> panel) => { s.tree.setTitle(button(s, panel, "open"), "Open..."); });
	audit("no name", (UISession s, Handle<View> panel) => { s.tree.setTitle(button(s, panel, "open"), " "); });
}
""", UI), ["white on white: low_contrast", "almost clear black: low_contrast", "black on white: passes", "waiting: passes",
           "opens a dialog: passes", "no name: unnamed_control"])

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

    def test_a_resize_and_a_captured_frame_allocate_nothing(self):
        self.assertEqual(self.lines(WINDOW + """import Library.Image.Image;
import Library.Testing.Measure;
import Library.UI.FrameBuffer;

void main() {
	UISession session = UISession.headless(640, 400, 120.0);
	try {
		button(session, window(session, 640.0, 400.0), "play");
		session.sync();
		ResizeSweepReport swept = UIMonkey.benchmarkResizeSweep(session, 320.0, 240.0, 640.0, 400.0, 9, UITelemetry(120.0));
		PlaybackReport played = UIMonkey.benchmarkPlayback(session, 3, UITelemetry(120.0));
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
	for text in ["primary+a", "Ctrl+A", "control+a", "Alt+a", "option+a", "opt+a", " Shift + A ", "cmd+a", "command+a", "meta+a", "SUPER+a", "Ctrl+Alt+Shift+Cmd+Right", "Escape", "audiovolumemute", "é"] {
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
""", UI), ["⌘A Ctrl+A a", *["⌃A Ctrl+A a"] * 2, *["⌥A Alt+A a"] * 3, "⇧A Shift+A a", *["⌘A Meta+A a"] * 4,
           "⌃⌥⇧⌘→ Ctrl+Alt+Shift+Meta+Right right", "⎋ Esc escape", "AUDIOVOLUMEMUTE AUDIOVOLUMEMUTE audiovolumemute", "é é é", *["true"] * 7, "clear none none", "true true 0", "0 0 0 0 0"])

    def test_the_harness_fails_a_goal_nobody_measured_and_an_app_that_did_nothing(self):
        self.assertEqual(self.lines(WINDOW + """import Library.Core.Data.JSON;
import Library.Testing.Goals;
import Library.Testing.UI.UIDriver;
import Library.UI.Inspection;

string status(AutoQAReport report) {
	GoalReport? goals = report.goalReport;
	return f"{report.passed} {codes(report.violations)} {goals != null ? goals.pendingGoals : 0}";
}

AutoQAReport check(UISession session, string metric) {
	GoalRegistry goals = GoalRegistry()
		.addMilestone(MilestoneSpec("m1", "First", 1))
		.addGoal(GoalSpec("goal", "Goal", "perf", metric, GoalComparator.LessOrEqual, 1000.0, "count", "test", "m1", 1));
	return AutoQAHarness.runHeadlessSuite(session, 320.0, 240.0, 640.0, 400.0, 3, 5, 6, null, null, null, goals);
}

void main() {
	UISession session = UISession.headless(640, 400, 120.0);
	try {
		session.host.onClick(button(session, window(session, 640.0, 400.0), "play"), (Handle<View> clicked) => {});
		session.sync();
		Console.print(status(check(session, "view_rebuilds")));
		Console.print(status(check(session, "edge_coverage_pct")));
		Console.print(status(check(session, "watchdog_stalls")));
		u64 seed = 0;
		MonkeyRunReport ran = UIMonkey.runSeededMonkey(session, seed, 1, UITelemetry(120.0));
		while (ran.dispatchedCount > 0 && seed < 100) {
			seed += 1;
			ran = UIMonkey.runSeededMonkey(session, seed, 1, UITelemetry(120.0));
		}
		Console.print(f"{ran.passed} {codes(ran.violations)}");
	} finally {
		session.close();
	}
}
""", UI), ["true passes 0", "false goals_failed 1", "false goals_failed 1", "false monkey_did_nothing"])

    def test_a_list_follows_the_scroll_and_selects_the_clicked_row(self):
        self.assertEqual(self.lines(WINDOW + """import Library.Core.Reactive.{Selection, StateList};
import Library.Geometry.{Point, Rect};
import Library.UI.Input.Pointer;
import Library.UI.Inspection;
import Library.UI.Items.{Item, ItemLayout};
import Library.UI.View.UI;

UIInspectNode? shown(UISession session, string text) {
	for node in session.inspectTree() {
		if (node.text == text) {
			return node;
		}
	}
	return null;
}

void main() {
	UISession session = UISession.headless(640, 400, 120.0);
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
		Console.print(session.dispatchEvent(UISyntheticEvent.Scroll(view.handle, 0.0, 200000.0)));
		UIInspectNode? song = shown(session, "Song 5002");
		Console.print(f"{shown(session, "Song 0") != null} {song != null} {shown(session, "Song 4998") != null} {shown(session, "Song 4997") != null}");
		if (song != null) {
			Rect at = song.frame;
			session.dispatchEvent(UISyntheticEvent.PointerDown(Pointer(Point(at.x + 4.0, at.y + 4.0), 1)));
			session.dispatchEvent(UISyntheticEvent.PointerUp(Pointer(Point(at.x + 4.0, at.y + 4.0), 2)));
			session.sync();
			string? first = list.first(selection);
			Console.print(f"picked {selection.length} {first || "none"}");
			UIInspectNode? before = shown(session, "Song 5001");
			UIInspectNode? picked = shown(session, "Song 5002");
			UIInspectNode? other = shown(session, "Song 5003");
			if (picked != null && other != null && before != null) {
				Console.print(f"{picked.background != other.background} {before.background == other.background}");
			}
		}
		session.dispatchEvent(UISyntheticEvent.Scroll(view.handle, 0.0, -400.0));
		session.dispatchEvent(UISyntheticEvent.Scroll(view.handle, 0.0, 400.0));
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

bool shows(UISession session, string text) {
	for node in session.inspectTree() {
		if (node.text == text) {
			return true;
		}
	}
	return false;
}

/// Whether the item at the start and the one far on are shown, before the scroll, after it and after scrolling back.
void follow(string name, UISession session, Handle<View> root, View made, bool sideways, string first, string far) {
	Handle<View> view = made.id(name).mount(session.host, root);
	session.sync();
	string seen = f"{shows(session, first)} {shows(session, far)}";
	f64 x = sideways ? 100000.0 : 0.0;
	f64 y = sideways ? 0.0 : 100000.0;
	bool taken = session.dispatchEvent(UISyntheticEvent.Scroll(view, x, y));
	seen += f", {taken} {shows(session, first)} {shows(session, far)}";
	session.dispatchEvent(UISyntheticEvent.Scroll(view, -x, -y));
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
	UISession session = UISession.headless(640, 400, 120.0);
	try {
		Handle<View> root = window(session, 640.0, 400.0);
		@ui Function<View(Item<string>)> cell = (song) => UI.label(song.value);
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
        self.assertEqual(self.lines(WINDOW + """import Library.Geometry.{Point, Rect};
import Library.UI.Input.Pointer;
import Library.UI.Inspection;

Handle<View> inside(UISession session, Handle<View> parent, ControlKind kind, string tag) {
	Handle<View> made = session.host.createNode(kind, tag);
	session.tree.setPreferredSize(made, 60.0, 20.0);
	session.host.appendChild(parent, made);
	return made;
}

void main() {
	UISession session = UISession.headless(640, 400, 120.0);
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
			Console.print(session.dispatchEvent(UISyntheticEvent.Click(node)));
		}
		session.dispatchEvent(UISyntheticEvent.DoubleClick(title));
		UIInspectNode? seen = session.inspectNode(title);
		if (seen != null) {
			Rect at = seen.frame;
			session.dispatchEvent(UISyntheticEvent.PointerDown(Pointer(Point(at.x + 2.0, at.y + 2.0), 1)));
			session.dispatchEvent(UISyntheticEvent.PointerUp(Pointer(Point(at.x + 2.0, at.y + 2.0), 2)));
		}
		Console.print("a button keeps its click, and so does a label with a handler");
		session.dispatchEvent(UISyntheticEvent.Click(play));
		session.dispatchEvent(UISyntheticEvent.Click(alone));
		host.onClick(title, (Handle<View> clicked) => { Console.print(f"title {clicked == title}"); });
		session.dispatchEvent(UISyntheticEvent.Click(title));
		session.tree.setEnabled(card, false);
		Console.print(session.dispatchEvent(UISyntheticEvent.Click(cover)));
	} finally {
		session.close();
	}
}
""", UI), ["card true", "true", "card true", "true", "card true", "true", "card twice true", "card true",
           "a button keeps its click, and so does a label with a handler", "title true", "false"])
