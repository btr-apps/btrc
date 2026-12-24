"""End-to-end build, live execution, `@closes` (`E0141`), and cross-target ISO C11 `-pedantic-errors` tests for lightweight `Library.Testing` (`deps: Core, System`).

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_limits.py tests/test_stdlib_testing.py
"""

from __future__ import annotations

import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build, executable_on_path  # noqa: E402
from tests import real_headers  # noqa: E402


def _make_synthetic_elf64() -> bytes:
    """Minimal valid little-endian ELF64 image with `.symtab` containing `exported_fn` at 0x401000 (size 64)."""
    strtab = b"\x00exported_fn\x00layout_pass\x00"
    o_exp = 1
    o_lay = 1 + len("exported_fn") + 1
    sym0 = b"\x00" * 24
    sym1 = struct.pack("<IBBHQQ", o_exp, (1 << 4) | 2, 0, 1, 0x401000, 64)
    sym2 = struct.pack("<IBBHQQ", o_lay, (1 << 4) | 2, 0, 1, 0x402000, 128)
    symtab = sym0 + sym1 + sym2
    shoff = 64
    sym_off = 256
    str_off = sym_off + len(symtab)
    ehdr = bytearray(64)
    ehdr[0:4] = b"\x7fELF"
    ehdr[4] = 2
    ehdr[5] = 1
    ehdr[6] = 1
    struct.pack_into("<HHIQQQIHHHHHH", ehdr, 16, 2, 0x3E, 1, 0, 0, shoff, 0, 64, 0, 0, 64, 3, 0)
    sh_null = b"\x00" * 64
    sh_sym = struct.pack("<IIQQQQIIQQ", 0, 2, 0, 0, sym_off, len(symtab), 2, 0, 8, 24)
    sh_str = struct.pack("<IIQQQQIIQQ", 0, 3, 0, 0, str_off, len(strtab), 0, 0, 1, 0)
    return bytes(ehdr) + sh_null + sh_sym + sh_str + symtab + strtab


class TestLibraryTesting(unittest.TestCase):
    _tmp: tempfile.TemporaryDirectory[str]
    _store: Path
    _counter: int = 0

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._store = Path(cls._tmp.name) / "store"
        cls._counter = 0

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _pkg(
        self,
        code: str,
        deps: tuple[str, ...] = ("Library.Core", "Library.System", "Library.Testing"),
        toml: str = "",
        extra_files: dict[str, str] | None = None,
    ) -> Path:
        type(self)._counter += 1
        pkg = Path(self._tmp.name) / f"TestingCase_{type(self)._counter}"
        pkg.mkdir(parents=True, exist_ok=True)
        dep_lines = "\n".join(f"dependency {d};" for d in deps)
        (pkg / "package.btrd").write_text(f"package {pkg.name};\n{dep_lines}\n")
        if toml:
            (pkg / "btrc.toml").write_text(toml)
        for rel, content in (extra_files or {}).items():
            p = pkg / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)
        (pkg / "Main.btrc").write_text(code)
        return pkg

    def _run(
        self,
        code: str,
        deps: tuple[str, ...] = ("Library.Core", "Library.System", "Library.Testing"),
        args: list[str] = (),
        toml: str = "",
        extra_files: dict[str, str] | None = None,
    ) -> list[str]:
        pkg = self._pkg(code, deps=deps, toml=toml, extra_files=extra_files)
        res = build(pkg, self._store, jobs=4)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = subprocess.run([res.executable, *args], capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            raise AssertionError(f"exit={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}")
        return proc.stdout.splitlines()

    def _expect_diag(
        self,
        code_id: str,
        code: str,
        deps: tuple[str, ...] = ("Library.Core", "Library.Testing"),
    ) -> None:
        pkg = self._pkg(code, deps=deps)
        res = build(pkg, self._store, jobs=2, check_only=True)
        self.assertTrue(
            any(f"error {code_id}:" in d for d in res.diagnostics),
            f"expected error {code_id}, got: {res.diagnostics}",
        )

    def test_package_dependencies_and_purified_layout(self):
        testing_dir = ROOT / "stdlib" / "Testing"
        pkg_text = (testing_dir / "package.btrd").read_text()
        dep_lines = [ln.strip() for ln in pkg_text.splitlines() if ln.strip().startswith("dependency ")]
        self.assertEqual(dep_lines, ["dependency Library.Core;", "dependency Library.System;"])
        for removed in (
            "UnixSocket.btrc",
            "PosixUnixSocket.btrc",
            "ProcessMetrics.btrc",
            "PosixMetrics.btrc",
            "PngDiff.btrc",
            "UIMonkey.btrc",
            "UIAppDriver.btrc",
            "AutoQAHarness.btrc",
            "tables/sample_goals.btrd",
        ):
            self.assertFalse((testing_dir / removed).exists(), f"relocated/demo file still present: {removed}")
        # Ensure zero hardcoded RefreshPreset / 60Hz defaults in QaTables
        qa_table_text = (testing_dir / "QaTables.btrc").read_text()
        self.assertNotIn("refresh_preset", qa_table_text)
        self.assertNotIn("Hz60", qa_table_text)
        self.assertNotRegex(qa_table_text, r"60|16\.6|16_?66")
        self.assertFalse((testing_dir / "build").exists())

    def test_expect_test_runner_and_test_dir(self):
        lines = self._run("""import Library.Core.Data.JSON;
import Library.System.File;
import Library.System.Path;
import Library.Testing.Expect;
import Library.Testing.TestRunner;

void main() {
	// 1. Expect assertions (passing paths)
	Expect.isTrue(i64(2) + 2 == 4);
	Expect.isFalse(i64(1) > 2);
	Expect.equal(i64(42), 42);
	Expect.equal("btrc", "btrc");
	Expect.equalText("btrc", "btrc");
	Expect.equalNumber(i64(100), 100);
	Expect.notEqual(i64(1), 2);
	Expect.near(3.14159, 3.1416, 1e-3);
	Expect.lessThan(i64(3), 5);
	Expect.lessOrEqual(i64(5), 5);
	Expect.greaterThan(i64(9), 4);
	Expect.greaterOrEqual(i64(4), 4);
	Expect.contains("hello world", "world");
	Vector<i64> nums = [10, 20, 30];
	Expect.containsItem(nums, 20);
	i64? optVal = 77;
	i64 unwrapped = Expect.notNull(optVal);
	i64? nilVal = null;
	Expect.isNull(nilVal);
	string caughtMsg = Expect.throws(() => { throw InvalidArgumentError("bad-input"); }, "bad-input");
	Console.print(unwrapped == 77 && caughtMsg.contains("bad-input"));

	// 2. Expect failure diagnostics (AssertionError properties + NaN/Inf guards)
	bool failedNearNan = false;
	try {
		Expect.near(Math.nan(), 1.0, 0.1, "nan-check");
	} catch (AssertionError e) {
		failedNearNan = e.check == "near" && e.detail == "nan-check" && e.message().contains("near");
	}
	bool failedThrows = false;
	try {
		Expect.throws(() => { i64 x = 1; }, "boom");
	} catch (AssertionError e) {
		failedThrows = e.check == "throws" && e.actual.contains("no error");
	}
	bool failedEq = false;
	try {
		Expect.equalText("left", "right", "mismatch");
	} catch (AssertionError e) {
		failedEq = e.check == "equal" && e.expected == "\\"right\\"" && e.actual == "\\"left\\"";
	}
	Expect.throws(() => { Expect.near(1.0, 1.0, Math.inf()); }, "tolerance");
	Expect.throws(() => { Expect.near(1.0, 1.0, -0.1); }, "tolerance");
	Expect.throws(() => { Expect.lessOrEqual(Math.nan(), 5.0); }, "lessOrEqual");
	Expect.throws(() => { Expect.greaterOrEqual(Math.nan(), 5.0); }, "greaterOrEqual");
	Console.print(failedNearNan && failedThrows && failedEq);

	// 3. TestSuite + TestRunner filtering, timing, toJSONValue/toJSON, and human reports
	TestSuite suite = TestSuite("MathSuite")
		.add("adds", () => { Expect.equal(i64(1) + 2, 3); }, "fast")
		.add("fails", () => { Expect.equalNumber(i64(1), 2, "intentional"); }, "slow")
		.add("near_pi", () => { Expect.near(Math.pi(), 3.14159, 1e-4); }, "fast");
	TestRunner runner = TestRunner().addSuite(suite);
	TestSummary full = runner.runAll();
	Console.print(full.total == 3 && full.passed == 2 && full.failed == 1 && full.skipped == 0 && !full.allPassed);
	TestSummary filtered = runner.runAll("fast");
	Console.print(filtered.total == 3 && filtered.passed == 2 && filtered.failed == 0 && filtered.skipped == 1 && filtered.allPassed);
	JSONValue parsed = JSON.parse(full.toJSON());
	Expect.isTrue(JSON.asObject(full.toJSONValue()) != null);
	string human = full.toHumanSummary();
	Vector<TestResult> copyRes = full.results;
	copyRes.clear();
	Expect.equal(full.results.length, 3);
	TestSummary satSum = TestSummary([TestResult("S", "a", TestStatus.Passed, I64_MAX - 5), TestResult("S", "b", TestStatus.Passed, 100)]);
	Expect.equal(Expect.notNull(satSum.totalDurationNanos), I64_MAX);
	Console.print(JSON.asObject(parsed) != null && human.contains("[PASS] MathSuite.adds") && human.contains("[FAIL] MathSuite.fails"));

	// 4. TestDir isolation, Path.parent, File.linkInfo symlink validation, and recursive cleanup
	Expect.throws(() => { TestDir _a = TestDir.create("../bad"); _a.close(); }, "prefix");
	Expect.throws(() => { TestDir _b = TestDir.create("a/b"); _b.close(); }, "prefix");
	Expect.throws(() => { TestDir _c = TestDir.create("a\\\\b"); _c.close(); }, "prefix");
	string dirRoot = "";
	TestDir td = TestDir.create("btrc_ut_");
	try {
		dirRoot = td.root;
		string nested = td.writeText("sub/deep/hello.txt", "world");
		Expect.isTrue(td.exists("sub/deep/hello.txt"));
		Expect.equalText(td.readText("sub/deep/hello.txt"), "world");
		td.writeBytes("bin/data.bin", "ABC".toBytes());
		MemoryRange<u8> raw = td.readBytes("bin/data.bin");
		Expect.equal(raw.length, 3);
		bool badDotDot = false;
		try { td.path("../escape.txt"); } catch (InvalidArgumentError e) { badDotDot = e.message().contains("safe relative"); }
		bool badAbs = false;
		try { td.path("/etc/passwd"); } catch (InvalidArgumentError e) { badAbs = e.message().contains("safe relative"); }
		bool badDot = false;
		try { td.path("."); } catch (InvalidArgumentError e) { badDot = e.message().contains("non-root"); }
		bool badSubDot = false;
		try { td.path("sub/.."); } catch (InvalidArgumentError e) { badSubDot = e.message().contains("non-root"); }
		File.symlink("/tmp", Path.join(dirRoot, "esc_link"));
		bool badLink = false;
		try { td.path("esc_link"); } catch (InvalidArgumentError e) { badLink = e.message().contains("symlink"); }
		bool badLinkSub = false;
		try { td.path("esc_link/file.txt"); } catch (InvalidArgumentError e) { badLinkSub = e.message().contains("symlink"); }
		Console.print(!nested.isEmpty && !td.isClosed && badDotDot && badAbs && badDot && badSubDot && badLink && badLinkSub);
	} finally {
		td.close();
	}
	Console.print(!File.exists(dirRoot));
}
""")
        self.assertEqual(lines, ["true"] * 7)

        # Static @closes E0141 leak and double-close checks on TestDir
        self._expect_diag("E0141", 'import Library.Testing.TestRunner;\nvoid main() { TestDir td = TestDir.create("leak_"); Console.print(td.root); }\n')
        self._expect_diag("E0141", 'import Library.Testing.TestRunner;\nvoid main() { TestDir td = TestDir.create("dbl_"); td.close(); td.close(); }\n')

    def test_qa_suite_pcg32_and_live_hz_budget(self):
        lines = self._run("""import Library.Core.Data.JSON;
import Library.Testing.Expect;
import Library.Testing.QaSuite;

class PlayerModel {
	public string state = "idle";
	public i64 plays = 0;
	public bool valid = true;
	public PlayerModel() {}
}

void main() {
	PlayerModel m = PlayerModel();
	QaBudget budget144 = QaBudget.forRefreshHz(144.0).withMaxFrameAllocs(0).withMaxRssBytes(512000000).withMaxHitches(0);
	Expect.near(budget144.displayRefreshHz, 144.0, 1e-6);
	Expect.equal(budget144.frameBudgetNanos, 6944444);

	QaSuite suite = QaSuite("TransportFSM", "idle", () => { m.state = "idle"; m.valid = true; }, () => m.state, budget144)
		.addEdge("idle", "play", "playing", () => { m.state = "playing"; m.plays += 1; })
		.addEdge("playing", "pause", "paused", () => { m.state = "paused"; })
		.addEdge("paused", "resume", "playing", () => { m.state = "playing"; })
		.addEdge("playing", "stop", "idle", () => { m.state = "idle"; })
		.addEdge("paused", "stop", "idle", () => { m.state = "idle"; })
		.addInvariant("model_valid", () => m.valid)
		.addJourney("play_pause_resume_stop", ["play", "pause", "resume", "stop"]);

	// 1. Shortest path & 100% state/edge coverage with live 144Hz budget
	Vector<QaEdge> sp = Expect.notNull(suite.shortestPath("idle", "paused"));
	Expect.equal(sp.length, 2);
	suite.recordFrameSample(4000000, 0, 16000000);
	QaCoverageReport rep = suite.verifyFullCoverage();
	Expect.isTrue(rep.passed);
	Expect.equal(rep.totalStates, 3);
	Expect.equal(rep.visitedStates, 3);
	Expect.equal(rep.totalEdges, 5);
	Expect.equal(rep.visitedEdges, 5);
	Expect.near(rep.stateCoveragePct, 100.0, 1e-6);
	Expect.near(rep.edgeCoveragePct || 0.0, 100.0, 1e-6);
	Expect.isTrue(JSON.asObject(rep.toJSONValue()) != null);
	Expect.isTrue(JSON.asObject(JSON.parse(rep.toJSON())) != null);
	Console.print(true);

	// 2. Deterministic PCG32 seeded monkey reproducibility
	QaCoverageReport mk1 = suite.runMonkey(1337, 30);
	QaCoverageReport mk2 = suite.runMonkey(1337, 30);
	QaCoverageReport mk3 = suite.runMonkey(9001, 30);
	Expect.isTrue(mk1.passed && mk2.passed && mk1.executedSteps == 30 && mk2.executedSteps == 30 && mk1.trace[0] == "<reset>");
	bool identical = true;
	bool differs = false;
	for (i64 i = 0; i < 30; i += 1) {
		if (mk1.trace[i] != mk2.trace[i]) {
			identical = false;
		}
		if (mk1.trace[i] != mk3.trace[i]) {
			differs = true;
		}
	}
	Console.print(identical && differs);

	// 3. QaBudget enforcement at live 144Hz (6.94ms) + alloc + hitch failures
	suite.recordFrameSample(10000000, 1, 16000000);
	QaCoverageReport budgetFail = suite.verifyFullCoverage();
	Expect.isFalse(budgetFail.passed);
	bool sawBudget = false;
	bool sawAlloc = false;
	bool sawHitch = false;
	for v in budgetFail.violations {
		if (v.code == "frame_budget") { sawBudget = true; }
		if (v.code == "frame_allocs") { sawAlloc = true; }
		if (v.code == "hitch_count") { sawHitch = true; }
	}
	Console.print(sawBudget && sawAlloc && sawHitch);

	// 4. Unreachable state/edge detection, tricky '->' names, defensive copies, and Hz validation
	QaSuite broken = QaSuite("BrokenFSM", "start", () => { m.state = "start"; }, () => m.state)
		.addEdge("start", "go", "mid", () => { m.state = "mid"; })
		.addState("island")
		.addEdge("island", "orphan", "mid", () => { m.state = "mid"; });
	QaCoverageReport badRep = broken.verifyFullCoverage();
	Expect.isFalse(badRep.passed);
	Expect.equal(badRep.unreachableStates.length, 1);
	Expect.equal(badRep.unreachableEdges.length, 1);
	Expect.isNull(broken.shortestPath("start", "island"));
	QaSuite tricky = QaSuite("TrickyFSM", "a->b", () => { m.state = "a->b"; }, () => m.state)
		.addEdge("a->b", "tick", "a->b", () => {})
		.addEdge("a->b", "c", "end", () => { m.state = "end"; })
		.addEdge("a->b", "c", "end", () => { m.state = "end"; })
		.addEdge("a->b", "to_a", "a", () => { m.state = "a"; })
		.addEdge("a", "b->c", "end", () => { m.state = "end"; });
	QaCoverageReport trickyRep = tricky.verifyFullCoverage();
	Expect.isTrue(trickyRep.passed && trickyRep.totalEdges == 5 && trickyRep.visitedEdges == 5);
	Vector<string> traceCopy = trickyRep.trace;
	traceCopy.clear();
	Expect.greaterThan(trickyRep.trace.length, 0);
	Expect.throws(() => { QaBudget(0.0); });
	Expect.throws(() => { QaBudget(-120.0); });
	Expect.throws(() => { QaBudget(Math.nan()); });
	Expect.throws(() => { QaBudget(1000000001.0); });
	Console.print(true);
}
""")
        self.assertEqual(lines, ["true"] * 4)

    def test_vrr_qa_tables_ui_telemetry_and_live_watchdog_with_symbolication(self):
        elf_path = Path(self._tmp.name) / "watchdog_syms.elf"
        elf_path.write_bytes(_make_synthetic_elf64())
        lines = self._run("""import Library.Core.Data.JSON;
import Library.Core.Time.Duration;
import Library.System.Clock;
import Library.System.Env;
import Library.System.File;
import Library.System.Symbols;
import Library.Testing.Expect;
import Library.Testing.QaTables;
import Library.Testing.TestRunner;
import Library.Testing.UiTelemetry;
import Library.Testing.UiWatchdog;

void main() {
	// 1. Dynamic VRR / high-Hz / VR frame budgets (zero hardcoded 60/120/240 presets)
	Expect.equal(qaPhaseCount(), 7);
	Expect.equal(qaSeverityCount(), 4);
	Expect.equalText(qaPhaseName(QaPhase.Reconcile), "reconcile");
	Expect.isTrue(qaPhaseIsRealtimeCritical(QaPhase.Audio) && !qaPhaseIsRealtimeCritical(QaPhase.Layout));
	Expect.equal(frameBudgetNanosForHz(59.94), 16683350);
	Expect.equal(frameBudgetNanosForHz(90.0), 11111111);
	Expect.equal(frameBudgetNanosForHz(144.0), 6944444);
	Expect.equal(frameBudgetNanosForHz(240.0), 4166667);
	Expect.equal(frameBudgetNanosForHz(360.0), 2777778);
	Expect.equal(frameBudgetNanosForHz(480.0), 2083333);
	Expect.equal(frameBudgetNanosForHz(540.0), 1851852);
	Expect.equal(hitchThresholdNanosForHz(120.0, 1.5), 12500000);
	Expect.throws(() => { frameBudgetNanosForHz(0.0); });
	Expect.throws(() => { frameBudgetNanosForHz(-60.0); });
	Expect.throws(() => { frameBudgetNanosForHz(Math.nan()); });
	Expect.throws(() => { frameBudgetNanosForHz(Math.inf()); });
	Expect.throws(() => { frameBudgetNanosForHz(1000000001.0); });
	Expect.throws(() => { hitchThresholdNanosForHz(120.0, 0.5); });
	Expect.throws(() => { UiTelemetry(0.0); });
	Expect.throws(() => { UiTelemetry(1000000001.0); });
	Console.print(true);

	// 2. UiTelemetry 2,048-frame ring wrap-around, percentiles, hitches, and BTRC_TELEMETRY_OUT export
	UiTelemetry tel = UiTelemetry(90.0);
	Expect.equal(tel.capacity, 2048);
	Expect.near(tel.displayRefreshHz, 90.0, 1e-6);
	for (i64 i = 0; i < 2100; i += 1) {
		i64 ns = ((i % 100) + 1) * 100000;
		tel.recordFrame(ns / 6, ns / 6, ns / 6, ns / 6, ns / 6, ns - (ns / 6) * 5, 0, ns);
	}
	TelemetryStats st = tel.summarize();
	Expect.equal(st.sampleCount, 2048);
	Expect.equal(st.totalFrames, 2100);
	Expect.equal(st.hitchCount, 0);
	Expect.isTrue(st.withinBudget);
	Expect.isTrue(st.p50Ns > 0 && st.p95Ns >= st.p50Ns && st.p99Ns >= st.p95Ns && st.maxNs >= st.p99Ns);

	// Push one hitch frame with allocDelta > 0 -> withinBudget flips false
	tel.recordFrame(1000000, 1000000, 1000000, 20000000, 1000000, 1000000, 3);
	Expect.equal(Expect.notNull(Expect.notNull(tel.latest).allocDelta), 3);
	Expect.equal(tel[0].frameIndex, 53);
	Expect.equal(Expect.notNull(tel[tel.length - 1].allocDelta), 3);
	Expect.throws(() => { tel.recordFrame(1, 1, 1, 1, 1, 1, 0, -5); });
	TelemetryStats st2 = tel.summarize();
	Expect.equal(st2.hitchCount, 1);
	Expect.equal(Expect.notNull(st2.maxAllocDelta), 3);
	Expect.isFalse(st2.withinBudget);
	Expect.isTrue(JSON.asObject(tel.toJSONValue(false)) != null);

	// Large-duration overflow-safe mean & Math.satAdd alloc saturation
	UiTelemetry bigTel = UiTelemetry.forRefreshHz(240.0, 1.5);
	i64 hugeNs = I64_MAX - 10;
	bigTel.recordFrame(0, 0, 0, 0, 0, 0, I64_MAX - 1, hugeNs);
	bigTel.recordFrame(0, 0, 0, 0, 0, 0, 10, hugeNs);
	bigTel.recordFrame(0, 0, 0, 0, 0, 0, 10, hugeNs);
	TelemetryStats bigSt = bigTel.summarize();
	Expect.equal(bigSt.meanNs, hugeNs);
	Expect.equal(Expect.notNull(bigSt.totalAllocDelta), I64_MAX);

	TestDir td = TestDir.create("tel_");
	try {
		string outPath = td.path("telemetry.json");
		Env.set("BTRC_TELEMETRY", "1");
		Env.set("BTRC_TELEMETRY_OUT", outPath);
		Expect.isTrue(UiTelemetry.isEnvEnabled());
		string? wrote = tel.exportToEnvPathIfSet(false);
		Expect.equalText(Expect.notNull(wrote), outPath);
		JSONValue parsed = JSON.parse(File.readText(outPath));
		Expect.isTrue(JSON.asObject(parsed) != null);
		Env.unset("BTRC_TELEMETRY");
		Env.unset("BTRC_TELEMETRY_OUT");
	} finally {
		td.close();
	}
	Console.print(true);

	// 3. Live UiWatchdog background thread stall detection + Library.System.Symbols.SymbolResolver (.length)
	MemoryRange<u8> elfBytes = File.readBytes(Runtime.arg(1));
	SymbolResolver elfSr = SymbolResolver.fromBinaryBytes(elfBytes);
	Expect.greaterOrEqual(elfSr.length, 2);
	UiWatchdog wd = UiWatchdog(25, 5, elfSr);
	try {
		wd.beat(42, QaPhase.Layout, 0x401010);
		Clock.sleepMillis(75);
		wd.pause();
		Expect.greaterOrEqual(wd.stallCount, 1);
		Expect.greaterOrEqual(wd.maxStallNanos, 25000000);
		Vector<StallEvent> evs = wd.stallEvents();
		Expect.greaterOrEqual(evs.length, 1);
		StallEvent first = evs[0];
		Expect.equal(first.frameIndex, 42);
		Expect.equal(first.phase, QaPhase.Layout);
		Expect.equalText(first.symbolName, "exported_fn+0x10");
		Expect.isTrue(JSON.asObject(wd.toJSONValue()) != null);
		Expect.isTrue(JSON.asObject(JSON.parse(wd.toJSON())) != null);
	} finally {
		wd.close();
	}

	// 4. UiWatchdog.forRefreshHz + stall ring wraparound (>256) + prompt close with large pollIntervalMs
	UiWatchdog hzWd = UiWatchdog.forRefreshHz(120.0, 2.0);
	try {
		Expect.equal(hzWd.stallThresholdNanos, 17000000);
		Expect.greaterOrEqual(hzWd.pollIntervalMs, 1);
	} finally {
		hzWd.close();
	}
	SymbolResolver sr = SymbolResolver.fromSymbols([
		SymbolEntry("alias_lbl", 0x5000, 0, true),
		SymbolEntry("outer_fn", 0x5000, 64, true),
		SymbolEntry("inner_fn", 0x5010, 16, true)
	]);
	Expect.equal(sr.length, 3);
	Expect.equalText(Expect.notNull(sr.resolve(0x5000)), "outer_fn");
	Expect.equalText(Expect.notNull(sr.resolve(0x5018)), "inner_fn+0x8");
	Expect.equalText(Expect.notNull(sr.resolve(0x5030)), "outer_fn+0x30");
	i64 tCloseStart = Clock.monotonicNanos();
	UiWatchdog wrapWd = UiWatchdog(10, 500, sr);
	try {
		for (i64 i = 0; i < 270; i += 1) {
			i64 baseNs = i * 100000000;
			wrapWd.beatAt(baseNs, i, QaPhase.Paint, 0x5030);
			Expect.isTrue(wrapWd.pollOnce(baseNs + 20000000));
		}
		wrapWd.pause();
		Vector<StallEvent> wrapped = wrapWd.stallEvents();
		Expect.equal(wrapWd.stallCount, 270);
		Expect.equal(wrapped.length, 256);
		Expect.equal(wrapped[0].frameIndex, 14);
		Expect.equal(wrapped[255].frameIndex, 269);
		Expect.equalText(wrapped[255].symbolName, "outer_fn+0x30");
		Expect.isTrue(wrapWd.symbolResolver != null);
		wrapWd.symbolResolver = null;
		Expect.isNull(wrapWd.symbolResolver);
		Expect.equalText(wrapWd.stallEvents()[255].symbolName, "");
		wrapWd.symbolResolver = sr;
		Expect.equalText(wrapWd.stallEvents()[255].symbolName, "outer_fn+0x30");
	} finally {
		wrapWd.close();
	}
	Expect.lessThan(Clock.monotonicNanos() - tCloseStart, 350000000);
	i64 overMs = I64_MAX / NANOS_PER_MILLI + 1;
	Expect.throws(() => { UiWatchdog _o1 = UiWatchdog(overMs, 5); _o1.close(); });
	Expect.throws(() => { UiWatchdog _o2 = UiWatchdog(25, overMs); _o2.close(); });
	Console.print(true);
}
""", args=[str(elf_path)])
        self.assertEqual(lines, ["true"] * 3)

        # Static @closes E0141 leak and double-close checks on UiWatchdog
        self._expect_diag("E0141", "import Library.Testing.UiWatchdog;\nvoid main() { UiWatchdog wd = UiWatchdog(32, 5); Console.print(wd.stallCount); }\n")
        self._expect_diag("E0141", "import Library.Testing.UiWatchdog;\nvoid main() { UiWatchdog wd = UiWatchdog(32, 5); wd.close(); wd.close(); }\n")

    def test_namespaced_goals_f64_multi_catalog_and_cross_target_c11(self):
        # 1. Two independent namespaced goal_catalog modules imported simultaneously (zero symbol collision!) with f64 targets
        consumer_toml = (
            '[[generate]]\n'
            'module = "PerfGoals"\n'
            'schema = ["@Library.Testing:tables/goals_schema.btrd", "tables/perf_goals.btrd"]\n'
            'template = "@Library.Testing:tables/goals_emit.btrd"\n\n'
            '[[generate]]\n'
            'module = "SafetyGoals"\n'
            'schema = ["@Library.Testing:tables/goals_schema.btrd", "tables/safety_goals.btrd"]\n'
            'template = "@Library.Testing:tables/goals_emit.btrd"\n'
        )
        perf_goals_btrd = (
            '@row("goal_catalog", doc = "Performance Goals")\n'
            'row PerfCatalog;\n'
            '@row("milestone", parent = "PerfCatalog", id = "v1", title = "Release V1", order = 1)\n'
            'row V1;\n'
            '@row("goal", parent = "PerfCatalog", id = "canvas_ratio", title = "Canvas ratio \\"pro\\"\\\\line1\\nline2", category = "design", metric = "content_ratio", comparator = "GreaterOrEqual", target = "0.65", unit = "ratio", verify_cmd = "btrc-build \\"test\\"\\\\run", milestone = "v1", weight = 2)\n'
            'row CanvasRatio;\n'
            '@row("goal", parent = "PerfCatalog", id = "p99_120hz", title = "120Hz frame p99", category = "perf", metric = "frame_p99_ms", comparator = "LessOrEqual", target = "8.33", unit = "ms", verify_cmd = "btrc-build bench", milestone = "v1", weight = 1)\n'
            'row P99_120Hz;\n'
        )
        safety_goals_btrd = (
            '@row("goal_catalog", doc = "Safety Goals")\n'
            'row SafetyCatalog;\n'
            '@row("milestone", parent = "SafetyCatalog", id = "s1", title = "Zero Leaks", order = 1)\n'
            'row S1;\n'
            '@row("goal", parent = "SafetyCatalog", id = "leaks_zero", title = "Zero leaks", category = "safety", metric = "leaks", comparator = "Equal", target = "0", unit = "count", verify_cmd = "btrc-build test", milestone = "s1", weight = 1)\n'
            'row LeaksZero;\n'
        )
        lines = self._run(
            """import Library.Core.Data.JSON;
import Library.Testing.Expect;
import Library.Testing.Goals;
import PerfGoals;
import SafetyGoals;

void main() {
	// Both generated catalogs coexist cleanly under their own class namespaces
	Expect.equal(PerfCatalog.goalCount(), 2);
	Expect.equal(SafetyCatalog.goalCount(), 1);
	GoalRegistry perfReg = PerfCatalog.buildRegistry();
	GoalRegistry safeReg = SafetyCatalog.buildRegistry();
	Expect.equal(perfReg.goalCount, 2);
	Expect.equal(safeReg.goalCount, 1);

	// Verify :escape round-trip, compile-time GoalComparator.*, and f64 target threshold
	GoalSpec g0 = Expect.notNull(perfReg.goal("canvas_ratio"));
	Expect.isTrue(g0.title.contains("\\"pro\\"") && g0.title.contains("\\\\") && g0.title.contains("\\n"));
	Expect.isTrue(g0.verifyCmd.contains("\\"test\\"") && g0.verifyCmd.contains("\\\\"));
	Expect.equal(g0.comparator, GoalComparator.GreaterOrEqual);
	Expect.near(g0.target, 0.65, 1e-9);
	Expect.isTrue(g0.evaluate(0.72) && !g0.evaluate(0.50));
	Expect.isTrue(JSON.asObject(JSON.parse(PerfCatalog.catalogJSON())) != null);

	// Free comparator helpers (no GoalComparatorOps wrapper)
	Expect.equal(Expect.notNull(parseGoalComparator("gte")), GoalComparator.GreaterOrEqual);
	Expect.equalText(goalComparatorName(GoalComparator.LessOrEqual), "lte");
	Expect.isTrue(goalComparatorMatches(GoalComparator.LessThan, 4.2, 4.5));
	Expect.isFalse(goalComparatorMatches(GoalComparator.Equal, Math.nan(), 1.0));
	Expect.equalText(goalStatusName(GoalStatus.Passed), "passed");

	// Evaluate fractional metrics on PerfCatalog and integer metrics on SafetyCatalog
	Map<string, f64> perfMeas = Map<string, f64>();
	perfMeas["content_ratio"] = 0.78;
	perfMeas["frame_p99_ms"] = 9.5;
	GoalReport perfRep = PerfCatalog.evaluate(perfMeas);
	Expect.isFalse(perfRep.allPassed);
	Expect.equal(perfRep.passedGoals, 1);
	Expect.equal(perfRep.failedGoals, 1);
	Expect.near(perfRep.progressPercent, 66.666666, 1e-3);
	Expect.isTrue(JSON.asObject(perfRep.toJSONValue()) != null);
	Expect.isTrue(JSON.asObject(JSON.parse(perfRep.toJSON())) != null);

	Map<string, f64> safeMeas = Map<string, f64>();
	safeMeas["leaks"] = 0.0;
	GoalReport safeRep = SafetyCatalog.evaluate(safeMeas);
	Expect.isTrue(safeRep.allPassed && safeRep.passedGoals == 1);

	// Weight saturation guard
	GoalSpec heavy1 = GoalSpec("h1", "H1", "c", "m1", GoalComparator.Equal, 1.0, "u", "cmd", "v1", I64_MAX - 5);
	GoalSpec heavy2 = GoalSpec("h2", "H2", "c", "m2", GoalComparator.Equal, 1.0, "u", "cmd", "v1", 100);
	GoalReport satRep = GoalReport([GoalEvaluation(heavy1, GoalStatus.Passed, 1.0), GoalEvaluation(heavy2, GoalStatus.Passed, 1.0)]);
	Expect.equal(satRep.totalWeight, I64_MAX);
	Expect.equal(satRep.passedWeight, I64_MAX);
	Console.print(true);
}
""",
            deps=("Library.Core", "Library.Testing"),
            toml=consumer_toml,
            extra_files={
                "tables/perf_goals.btrd": perf_goals_btrd,
                "tables/safety_goals.btrd": safety_goals_btrd,
            },
        )
        self.assertEqual(lines, ["true"])

        # 2. Cross-target ISO C11 -pedantic-errors verification on web (+ live C11 oracle), windows, and host (Core + System + Testing ONLY!)
        cross_pkg = self._pkg(
            """import Library.Core.Commands.Commands;
import Library.Core.Compression.Zip;
import Library.Core.Math.Int128;
import Library.Core.Text.Regex;
import Library.Core.Time.DateTime;
import Library.Core.Time.Duration;
import Library.System.Sync;
import Library.System.WorkScheduler;
import Library.Testing.Expect;
import Library.Testing.Goals;
import Library.Testing.QaSuite;
import Library.Testing.QaTables;
import Library.Testing.TestRunner;
import Library.Testing.UiTelemetry;
import Library.Testing.UiWatchdog;

@realtime bool checkDateTimeAndInt128Rt(DateTime a, DateTime b) {
	Duration diff = b - a;
	Duration diff2 = b.diff(a);
	Int128 one = Int128.one();
	Int128 bits = one.bitOr(Int128.fromI64(2)).bitAnd(Int128.fromI64(3)).bitXor(one).bitNot();
	return a < b && !(b < a) && !(a < a) && diff == diff2 && bits != one;
}

void main() {
	Expect.equal(qaPhaseCount(), 7);
	Expect.equal(frameBudgetNanosForHz(144.0), 6944444);
	DateTime d1 = DateTime(2025, 12, 31, 23, 59, 59, 999999999);
	DateTime d2 = DateTime(2026, 1, 1, 0, 0, 0, 0);
	DateTime dNeg1 = DateTime(-5, 6, 15, 12, 30, 45, 100);
	DateTime dNeg2 = DateTime(-5, 6, 15, 12, 30, 45, 200);
	Expect.isTrue(checkDateTimeAndInt128Rt(d1, d2) && dNeg1 < dNeg2 && d2.subtract(Duration.fromNanos(1)) == d1);
	Expect.isTrue(d2.subtract(Duration.fromSeconds(60)) == DateTime(2025, 12, 31, 23, 59, 0, 0));
	Int128 i1 = Int128.one();
	Expect.isTrue(i1 == Int128.fromI64(1) && Int128.fromI64(3).bitAnd(Int128.fromI64(5)) == i1 && Int128.fromI64(3).bitOr(Int128.fromI64(5)) == Int128.fromI64(7) && Int128.fromI64(3).bitXor(Int128.fromI64(5)) == Int128.fromI64(6) && Int128.zero().bitNot() == Int128.fromI64(-1));
	Expect.isTrue(CommandParam("x", ParamKind.Int, true, "d") == CommandParam("x", ParamKind.Int, true, "d"));
	Expect.isTrue(JournalEntry(1, JournalEventKind.Exec, "cmd", "{}", 10) == JournalEntry(1, JournalEventKind.Exec, "cmd", "{}", 10));
	Expect.isTrue(RegexMatch(1, 3, "ab") == RegexMatch(1, 3, "ab"));
	Expect.isTrue(ZipEntry("f.txt", 0, 0, 0, 0, 0) == ZipEntry("f.txt", 0, 0, 0, 0, 0));
	Expect.isTrue(StallEvent(0, 10, 20, 1, QaPhase.Input, 0, "fn") == StallEvent(0, 10, 20, 1, QaPhase.Input, 0, "fn"));
	Expect.isTrue(MilestoneSpec("m1", "M1", 1) == MilestoneSpec("m1", "M1", 1));
	TestSuite s = TestSuite("Cross").add("ok", () => { Expect.isTrue(true); });
	TestSummary sum = s.run();
	Expect.isTrue(sum.allPassed && sum.passed == 1);
	UiTelemetry tel = UiTelemetry(144.0);
	tel.recordFrame(100, 100, 100, 100, 100, 100, 0);
	FrameMetrics fm = tel[0];
	TelemetryStats st = tel.summarize();
	MemoryRange<FrameMetrics> fmBuf = MemoryRange.allocate<FrameMetrics>(1);
	fmBuf[0] = fm;
	MemoryRange<u8> fmRaw = fmBuf.asBytes();
	MemoryRange<TelemetryStats> stBuf = MemoryRange.allocate<TelemetryStats>(1);
	stBuf[0] = st;
	MemoryRange<QaBudget> qbBuf = MemoryRange.allocate<QaBudget>(1);
	qbBuf[0] = QaBudget.forRefreshHz(144.0);
	Expect.isTrue(stBuf[0] == st && fmBuf[0] == fm && fmRaw.length > 0 && qbBuf[0] == QaBudget.forRefreshHz(144.0));
	UiWatchdog wd = UiWatchdog(10, 5);
	try {
		wd.beatAt(1000, 1, QaPhase.Input, 0);
		Expect.isTrue(wd.pollOnce(20000000));
	} finally {
		wd.close();
	}
	WorkScheduler ws = WorkScheduler(1, 1);
	bool singleThreaded = false;
	try {
		singleThreaded = ws.workerCount == 0;
	} finally {
		ws.close();
	}
	if (singleThreaded) {
		Mutex mu = Mutex();
		CondVar cv = CondVar();
		mu.lock();
		bool threw = false;
		try {
			cv.wait(mu);
		} catch (StateError e) {
			threw = e.message().contains("unsupported");
		} finally {
			mu.unlock();
		}
		Expect.isTrue(threw);
	}
	Vector<string> at = ["a"];
	QaSuite qa = QaSuite("Mini", "a", () => { at[0] = "a"; }, () => at[0], QaBudget.forRefreshHz(144.0)).addEdge("a", "go", "b", () => { at[0] = "b"; });
	qa.recordFrameSample(4000000, 0, 16000000);
	Expect.isTrue(qa.verifyFullCoverage().passed);
	GoalRegistry reg = GoalRegistry().addGoal(GoalSpec("g", "Canvas", "design", "ratio", GoalComparator.GreaterOrEqual, 0.65, "ratio", "test"));
	Map<string, f64> m = {"ratio": 0.75};
	Expect.isTrue(reg.evaluate(m).allPassed);
	Console.print("cross-c11-ok");
}
""",
            deps=("Library.Core", "Library.System", "Library.Testing"),
        )
        res_web = build(cross_pkg, Path(self._tmp.name) / "store_web", target="web", jobs=2)
        self.assertEqual(res_web.diagnostics, [], f"target=web failed: {res_web.diagnostics}")
        self.assertTrue(res_web.outputs)
        cc = executable_on_path("cc")
        exe = Path(self._tmp.name) / "testing_web_c11_oracle"
        comp = subprocess.run([cc, "-std=c11", "-pedantic-errors", *res_web.outputs, "-o", str(exe)], capture_output=True, text=True)
        self.assertEqual(comp.returncode, 0, comp.stderr)
        oracle = subprocess.run([str(exe)], check=True, capture_output=True, text=True, timeout=20)
        self.assertEqual(oracle.stdout.strip(), "cross-c11-ok")

        # Verify target=windows compiles to C11 cleanly and reports hasBackgroundThreads() == false (zero watchdog spin)
        with self.subTest(target="windows"), real_headers.for_target("windows", self):
            res_win = build(cross_pkg, Path(self._tmp.name) / "store_win", target="windows", jobs=2)
            self.assertEqual(res_win.diagnostics, [], f"target=windows failed: {res_win.diagnostics}")
            win_plat_c = next(Path(p) for p in res_win.outputs if "Library.Testing.PlatformBackend" in p).read_text()
            self.assertIn("return false;", win_plat_c)
            self.assertNotIn("return true;", win_plat_c)

        # Also verify host target builds & executes cleanly
        res_host = build(cross_pkg, Path(self._tmp.name) / "store_host", jobs=2)
        self.assertEqual(res_host.diagnostics, [], f"host build failed: {res_host.diagnostics}")
        host_run = subprocess.run([res_host.executable], check=True, capture_output=True, text=True, timeout=20)
        self.assertEqual(host_run.stdout.strip(), "cross-c11-ok")

        self.assertFalse((ROOT / "stdlib" / "Testing" / "build").exists())

    def test_ui_driver_output_path_drive_traversal_and_ancestor_symlinks(self):
        """Regression: validateDriverOutputPath rejects drive-relative traversal (C:.., C:., C:)
        and symlinked ancestor directories even when the final leaf file does not yet exist."""
        pkg = self._pkg(
            """import Library.System.Directory;
import Library.System.File;
import Library.System.Path;
import Library.Testing.Expect;
import Library.Testing.TestRunner;
import Library.Testing.UI.UiDriver;

void main() {
	// Drive-relative and colon-segment traversal rejections
	Expect.throws(() => { validateDriverOutputPath("C:"); });
	Expect.throws(() => { validateDriverOutputPath("C:."); });
	Expect.throws(() => { validateDriverOutputPath("C:.."); });
	Expect.throws(() => { validateDriverOutputPath("C:\\\\"); });
	Expect.throws(() => { validateDriverOutputPath("C:..\\\\escape.png"); });
	Expect.throws(() => { validateDriverOutputPath("C:dir\\\\..\\\\escape.png"); });
	Expect.throws(() => { validateDriverOutputPath("/tmp/C:.."); });
	Expect.throws(() => { validateDriverOutputPath("/tmp/C:."); });
	Expect.throws(() => { validateDriverOutputPath("/tmp/C:/out.png"); });
	Expect.throws(() => { validateDriverOutputPath("foo/D:/bar.png"); });

	// Valid Windows and drive-relative non-traversal paths pass
	validateDriverOutputPath("C:\\\\Users\\\\alice\\\\shot.png");
	validateDriverOutputPath("C:shot.png");

	// Ancestor symlink rejection even when the leaf file does not exist yet
	TestDir td = TestDir.create("uidrv_anc_");
	try {
		string realDir = Path.join(td.root, "real_dir");
		string symDir = Path.join(td.root, "sym_dir");
		Directory.create(realDir);
		File.symlink(realDir, symDir);
		validateDriverOutputPath(Path.join(realDir, "new_file.png"));
		Expect.throws(() => { validateDriverOutputPath(Path.join(symDir, "new_file.png")); });
		Expect.throws(() => { validateDriverOutputPath(Path.join(symDir, "nested/new_file.png")); });
		Console.print("driver-path-ok");
	} finally {
		td.close();
	}
}
""",
            deps=("Library.Core", "Library.System", "Library.Testing", "Library.Testing.UI"),
        )
        res = build(pkg, Path(self._tmp.name) / "store_uidrv_path", jobs=2)
        self.assertEqual(res.diagnostics, [], f"build failed: {res.diagnostics}")
        out = subprocess.run([res.executable], check=True, capture_output=True, text=True, timeout=20)
        self.assertEqual(out.stdout.strip(), "driver-path-ok")


if __name__ == "__main__":
    unittest.main()
