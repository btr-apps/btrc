"""Integration and live end-to-end binary tests for `UIMonkey`, `UIAppDriver`, `AutoQAHarness`, and pure-btrc `tools/btrc-drive`.

From the repository root:
    BTRC_GUI_BACKGROUND=1 nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest -v tests/test_btrc_drive.py
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build, executable_on_path  # noqa: E402

BTRC_DRIVE_PKG = ROOT / "tools" / "btrc-drive"


def _frame_mcp(payload: dict) -> bytes:
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body


def _parse_framed_mcp(raw: bytes) -> list[dict]:
    msgs: list[dict] = []
    pos = 0
    while pos < len(raw):
        sep = raw.find(b"\r\n\r\n", pos)
        if sep < 0:
            break
        hdr = raw[pos:sep].decode("ascii")
        length = 0
        for line in hdr.splitlines():
            if line.lower().startswith("content-length:"):
                length = int(line.split(":", 1)[1].strip())
        body_start = sep + 4
        body_end = body_start + length
        msgs.append(json.loads(raw[body_start:body_end].decode("utf-8")))
        pos = body_end
    return msgs


class TestBtrcDriveAndTestingUI(unittest.TestCase):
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

    def _pkg(self, code: str, deps: tuple[str, ...] = ("Library.Core", "Library.System", "Library.Media", "Library.UI", "Library.Testing")) -> Path:
        type(self)._counter += 1
        pkg = Path(self._tmp.name) / f"DriveCase_{type(self)._counter}"
        pkg.mkdir(parents=True, exist_ok=True)
        dep_lines = "\n".join(f"dependency {d};" for d in deps)
        (pkg / "package.btrd").write_text(f"package {pkg.name};\n{dep_lines}\n")
        (pkg / "Main.btrc").write_text(code)
        return pkg

    def _run(self, code: str, args: list[str] = (), env_extra: dict[str, str] | None = None) -> list[str]:
        pkg = self._pkg(code)
        res = build(pkg, self._store, jobs=4)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        env = {**os.environ, "BTRC_GUI_BACKGROUND": "1", **(env_extra or {})}
        proc = subprocess.run([res.executable, *args], capture_output=True, text=True, timeout=30, env=env)
        if proc.returncode != 0:
            raise AssertionError(f"exit={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}")
        return proc.stdout.splitlines()

    def _expect_diag(self, code_id: str, code: str,
                     deps: tuple[str, ...] = ("Library.Core", "Library.UI", "Library.Testing")) -> None:
        pkg = self._pkg(code, deps=deps)
        res = build(pkg, self._store, jobs=2, check_only=True)
        self.assertTrue(
            any(f"error {code_id}:" in d for d in res.diagnostics),
            f"expected error {code_id}, got: {res.diagnostics}",
        )

    def test_layout_audit_resize_sweep_playback_and_seeded_monkey(self):
        lines = self._run("""import Library.Core.Data.JSON;
import Library.Testing.Expect;
import Library.Testing.UIMonkey;
import Library.Testing.UITelemetry;
import Library.UI.Backends.GpuSdfBackend;
import Library.UI.ControlCatalog;
import Library.UI.TestingHooks;
import Library.UI.ThemeCatalog;

UiSession buildCleanApp() {
	UiSession ses = UiSession(640, 400, ThemeMode.Dark);
	try {
		u64 win = ses.host.createNode(ControlKind.Window, "win");
		ses.tree.setPaddingUniform(win, 8.0);
		ses.tree.setGap(win, 8.0);
		u64 bar = ses.host.createNode(ControlKind.Toolbar, "main_toolbar");
		ses.tree.setHorizontal(bar, true);
		ses.tree.setPreferredSize(bar, 0.0, 44.0);
		ses.tree.setPaddingUniform(bar, 6.0);
		ses.tree.setGap(bar, 8.0);
		u64 btn = ses.host.createNode(ControlKind.Button, "play_btn");
		ses.tree.setTitle(btn, "Play");
		ses.tree.setPreferredSize(btn, 84.0, 30.0);
		u64 sw = ses.host.createNode(ControlKind.Switch, "loop_sw");
		ses.tree.setPreferredSize(sw, 44.0, 26.0);
		u64 field = ses.host.createNode(ControlKind.TextField, "search_box");
		ses.tree.setPreferredSize(field, 180.0, 28.0);
		u64 sld = ses.host.createNode(ControlKind.Slider, "gain_sld");
		ses.tree.setRange(sld, 0.0, 100.0);
		ses.tree.setValue(sld, 50.0);
		ses.tree.setPreferredSize(sld, 140.0, 26.0);
		u64 canvas = ses.host.createNode(ControlKind.Panel, "canvas");
		ses.tree.setFlexGrow(canvas, 1.0);
		ses.host.appendChild(win, bar);
		ses.host.appendChild(bar, btn);
		ses.host.appendChild(bar, sw);
		ses.host.appendChild(bar, field);
		ses.host.appendChild(bar, sld);
		ses.host.appendChild(win, canvas);
		ses.sync();
		return ses;
	} catch (IError err) {
		ses.close();
		throw err;
	}
}

void main() {
	// 1. Clean layout audit + defensive violations copy + JSON serialization
	UiSession ses = buildCleanApp();
	try {
		LayoutAuditReport clean = LayoutAudit.audit(ses, 640.0, 400.0);
		Expect.isTrue(clean.passed);
		Expect.equal(clean.violations.length, 0);
		Expect.equal(clean.interactiveCount, 4);
		Expect.isTrue(clean.chromeRatio > 0.0 && clean.chromeRatio < 0.25 && clean.canvasArea > 0.0);
		Expect.isTrue(JSON.asObject(JSON.parse(clean.toJson())) != null);
		Console.print(true);

		// 2. Resize sweep: smallest -> mid -> largest -> smallest, viewRebuildCount == 0 & maxAllocDelta == 0
		UITelemetry tel = UITelemetry(60);
		ResizeSweepReport sweep = UIMonkey.benchmarkResizeSweep(ses, 320.0, 240.0, 960.0, 640.0, 9, tel);
		Expect.isTrue(sweep.passed);
		Expect.equal(sweep.steps, 9);
		Expect.equal(sweep.viewRebuildsBefore, 0);
		Expect.equal(sweep.viewRebuildsAfter, 0);
		Expect.equal(sweep.viewRebuildDelta, 0);
		Expect.equal(sweep.stats.maxAllocDelta, 0);
		Expect.equal(tel.totalFrames, 9);
		Expect.isTrue(JSON.asObject(JSON.parse(sweep.toJson())) != null);

		// 3. Continuous playback benchmark
		UITelemetry playTel = UITelemetry(60);
		PlaybackReport play = UIMonkey.benchmarkPlayback(ses, 6, playTel);
		Expect.isTrue(play.passed && play.frames == 6 && play.stats.maxAllocDelta == 0);
		Expect.isTrue(JSON.asObject(JSON.parse(play.toJson())) != null);
		Console.print(true);
	} finally {
		ses.close();
	}

	// 4. Deterministic seeded monkey reproducibility (same seed -> identical trace; diff seed -> distinct trace)
	UiSession m1 = buildCleanApp();
	try {
		UiSession m2 = buildCleanApp();
		try {
			UiSession m3 = buildCleanApp();
			try {
				UITelemetry t1 = UITelemetry(60);
				UITelemetry t2 = UITelemetry(60);
				UITelemetry t3 = UITelemetry(60);
				MonkeyRunReport r1 = UIMonkey.runSeededMonkey(m1, 4242, 24, t1);
				MonkeyRunReport r2 = UIMonkey.runSeededMonkey(m2, 4242, 24, t2);
				MonkeyRunReport r3 = UIMonkey.runSeededMonkey(m3, 9999, 24, t3);
				Expect.isTrue(r1.passed && r2.passed && r3.passed);
				Expect.equal(r1.viewRebuildDelta, 0);
				Expect.equal(r1.stepsExecuted, 24);
				Expect.equal(r1.actions.length, 24);
				bool same = true;
				bool diff = false;
				for (i64 i = 0; i < 24; i += 1) {
					if (r1.actions[i] != r2.actions[i]) { same = false; }
					if (r1.actions[i] != r3.actions[i]) { diff = true; }
				}
				Expect.isTrue(same && diff);
				Expect.isTrue(JSON.asObject(JSON.parse(r1.toJson())) != null);
				Console.print(true);
			} finally {
				m3.close();
			}
		} finally {
			m2.close();
		}
	} finally {
		m1.close();
	}

	// 5. LayoutAudit synthetic violation detection: overlap, clip, zero-area, truncated label, tiny hit target, excessive chrome
	Vector<UiInspectNode> defective = [
		UiInspectNode(1, "win", ControlKind.Window, "window", "App", "", 0.0, false, true, true, false, UiRect(0.0, 0.0, 200.0, 200.0), 6),
		UiInspectNode(2, "huge_bar", ControlKind.Toolbar, "toolbar", "", "", 0.0, false, true, true, false, UiRect(0.0, 0.0, 200.0, 160.0), 0),
		UiInspectNode(3, "btn_a", ControlKind.Button, "button", "Apply", "", 0.0, false, true, true, false, UiRect(10.0, 10.0, 60.0, 30.0), 0),
		UiInspectNode(4, "btn_b", ControlKind.Button, "button", "Cancel", "", 0.0, false, true, true, false, UiRect(40.0, 20.0, 60.0, 30.0), 0),
		UiInspectNode(5, "tiny_btn", ControlKind.Button, "button", "X", "", 0.0, false, true, true, false, UiRect(120.0, 10.0, 14.0, 14.0), 0),
		UiInspectNode(6, "zero_btn", ControlKind.Button, "button", "Zero", "", 0.0, false, true, true, false, UiRect(150.0, 10.0, 0.0, 0.0), 0),
		UiInspectNode(7, "clip_lbl", ControlKind.Label, "text", "", "Long text...", 0.0, false, true, true, false, UiRect(180.0, 170.0, 60.0, 20.0), 0)
	];
	LayoutAuditReport bad = LayoutAudit.auditNodes(defective, 200.0, 200.0);
	Expect.isFalse(bad.passed);
	// Defensive clone check
	Vector<LayoutViolation> vCopy = bad.violations;
	i64 origLen = vCopy.length;
	vCopy.clear();
	Expect.equal(bad.violations.length, origLen);
	bool sawOverlap = false;
	bool sawClip = false;
	bool sawZero = false;
	bool sawTrunc = false;
	bool sawTiny = false;
	bool sawChrome = false;
	for v in bad.violations {
		if (v.code == "sibling_overlap") { sawOverlap = true; }
		if (v.code == "viewport_clip") { sawClip = true; }
		if (v.code == "zero_area_interactive") { sawZero = true; }
		if (v.code == "truncated_label") { sawTrunc = true; }
		if (v.code == "undersized_hit_target") { sawTiny = true; }
		if (v.code == "excessive_chrome") { sawChrome = true; }
	}
	Expect.isTrue(sawOverlap && sawClip && sawZero && sawTrunc && sawTiny && sawChrome);
	Console.print(true);
}
""")
        self.assertEqual(lines, ["true"] * 4)

    def test_auto_qa_harness_headless_filmstrip_security_and_closes(self):
        lines = self._run("""import Library.Core.Data.JSON;
import Library.Media.Image;
import Library.Media.PngCodec;
import Library.System.File;
import Library.System.Path;
import Library.Testing.AutoQAHarness;
import Library.Testing.Expect;
import Library.Testing.Goals;
import Library.Testing.QASuite;
import Library.Testing.TestRunner;
import Library.Testing.UIAppDriver;
import Library.Testing.UIWatchdog;
import Library.UI.Backends.GpuSdfBackend;
import Library.UI.ControlCatalog;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.ViewTree;

void main() {
	UiSession ses = UiSession(480, 320, ThemeMode.Dark);
	try {
		UIWatchdog wd = UIWatchdog(500, 10);
		try {
			TestDir td = TestDir.create("aqa_");
			try {
				ViewTree tree = ses.tree;
				u64 win = ses.host.createNode(ControlKind.Window, "win");
				tree.setPaddingUniform(win, 8.0);
				tree.setGap(win, 8.0);
				u64 btn = ses.host.createNode(ControlKind.Button, "action");
				tree.setTitle(btn, "Start");
				tree.setPreferredSize(btn, 100.0, 32.0);
				u64 panel = ses.host.createNode(ControlKind.Panel, "stage");
				tree.setFlexGrow(panel, 1.0);
				tree.setBackground(panel, 0x203040FF);
				ses.host.appendChild(win, btn);
				ses.host.appendChild(win, panel);
				ses.sync();

				// 1. AutoQAHarness.runHeadlessSuite uniting LayoutAudit + ResizeSweep + Monkey + QASuite + Goals + Watchdog
				QASuite qa = QASuite("AppFSM", "idle", () => { tree.setTitle(btn, "Start"); })
					.addEdge("idle", "start", "running", () => { tree.setTitle(btn, "Stop"); })
					.addEdge("running", "stop", "idle", () => { tree.setTitle(btn, "Start"); });
				GoalRegistry goals = GoalRegistry()
					.addMilestone(MilestoneSpec("m1", "Core UI", 1))
					.addGoal(GoalSpec("no_rebuilds", "Zero Rebuilds", "perf", "view_rebuilds", GoalComparator.Equal, 0, "count", "test", "m1", 2))
					.addGoal(GoalSpec("no_allocs", "Zero Frame Allocs", "perf", "max_frame_allocs", GoalComparator.Equal, 0, "allocs", "test", "m1", 1))
					.addGoal(GoalSpec("full_cov", "Full Coverage", "qa", "edge_coverage_pct", GoalComparator.Equal, 100, "%", "test", "m1", 1));

				AutoQAReport rep = AutoQAHarness.runHeadlessSuite(ses, 320.0, 240.0, 640.0, 400.0, 5, 777, 10, 60, null, qa, goals, wd);
				wd.pause();
				Expect.isTrue(rep.passed);
				Expect.equal(rep.viewRebuildCount, 0);
				Expect.equal(rep.watchdogStallCount, 0);
				Expect.isTrue(Expect.notNull(rep.suiteReport).passed);
				Expect.isTrue(Expect.notNull(rep.goalReport).allPassed);
				Expect.isTrue(JSON.asObject(JSON.parse(rep.toJson())) != null);
				Console.print(true);

				// 2. captureFilmstripJourney + PNG write/decode round-trip
				Vector<FilmstripStep> steps = [
					FilmstripStep("initial", () => { tree.setBackground(panel, 0x203040FF); }),
					FilmstripStep("active", () => { tree.setBackground(panel, 0x20A060FF); tree.setTitle(btn, "Active"); }),
					FilmstripStep("reset", () => { tree.setBackground(panel, 0x203040FF); tree.setTitle(btn, "Start"); })
				];
				FilmstripJourneyResult film = AutoQAHarness.captureFilmstripJourney(ses, steps, 3, 120, 80);
				Expect.equal(film.frameCount, 3);
				Expect.notEqual(film.frameSha256s[0], film.frameSha256s[1]);
				Expect.equalText(film.frameSha256s[0], film.frameSha256s[2]);
				string stripPath = td.path("journey.png");
				i64 written = film.writePng(stripPath);
				Expect.greaterThan(written, 100);
				ImageBuffer decoded = PngCodec.decode(File.readBytes(stripPath));
				Expect.equal(decoded.width, film.sheet.width);
				Expect.equal(decoded.height, film.sheet.height);
				Expect.isTrue(JSON.asObject(JSON.parse(film.toJson())) != null);
				Console.print(true);

				// 3. Security: traversal, NUL, and symlink output paths rejected
				Expect.throws(() => { validateDriverOutputPath(""); });
				Expect.throws(() => { validateDriverOutputPath("../escape.png"); });
				Expect.throws(() => { validateDriverOutputPath("/tmp/../escape.png"); });
				string symPath = Path.join(td.root, "sym.png");
				File.symlink("/tmp", symPath);
				Expect.throws(() => { validateDriverOutputPath(symPath); });
				// bindFromEnv & serveIfDriverSockSet return null cleanly when BTRC_DRIVER_SOCK is unset
				UIAppDriver? envDrv = UIAppDriver.bindFromEnv(ses);
				bool envWasNull = envDrv == null;
				envDrv?.close();
				Expect.isTrue(envWasNull);
				Expect.isNull(AutoQAHarness.serveIfDriverSockSet(ses));
				Console.print(true);
			} finally {
				td.close();
			}
		} finally {
			wd.close();
		}
	} finally {
		ses.close();
	}
}
""")
        self.assertEqual(lines, ["true"] * 3)

        # Static @closes E0141 leak & double-close verification on UIAppDriver
        self._expect_diag(
            "E0141",
            "import Library.Testing.UIAppDriver;\nimport Library.UI.Backends.GpuSdfBackend;\n"
            "void main() { UiSession s = UiSession(64, 64); try { UIAppDriver d = UIAppDriver.bind(\"/tmp/b_lk.sock\", s); Console.print(d.isBackground); } finally { s.close(); } }\n",
        )
        self._expect_diag(
            "E0141",
            "import Library.Testing.UIAppDriver;\nimport Library.UI.Backends.GpuSdfBackend;\n"
            "void main() { UiSession s = UiSession(64, 64); try { UIAppDriver d = UIAppDriver.bind(\"/tmp/b_db.sock\", s); d.close(); d.close(); } finally { s.close(); } }\n",
        )

    def test_cross_target_c11_web_and_c(self):
        cross_pkg = self._pkg("""import Library.Testing.AutoQAHarness;
import Library.Testing.Expect;
import Library.Testing.UIAppDriver;
import Library.UI.Backends.GpuSdfBackend;
import Library.UI.ControlCatalog;
import Library.UI.ThemeCatalog;

void main() {
	UiSession ses = UiSession(160, 120, ThemeMode.Light);
	try {
		u64 w = ses.host.createNode(ControlKind.Window, "w");
		u64 b = ses.host.createNode(ControlKind.Button, "b");
		ses.tree.setTitle(b, "OK");
		ses.tree.setPreferredSize(b, 64.0, 28.0);
		ses.host.appendChild(w, b);
		ses.sync();
		AutoQAReport r = AutoQAHarness.runHeadlessSuite(ses, 120.0, 90.0, 240.0, 180.0, 3, 11, 4);
		Expect.isTrue(r.passed && r.viewRebuildCount == 0);
		Expect.isFalse(UIAppDriver.isBackgroundMode());
		Console.print("testing-ui-cross-ok");
	} finally {
		ses.close();
	}
}
""")
        res_web = build(cross_pkg, Path(self._tmp.name) / "store_web_ui", target="web", jobs=2)
        self.assertEqual(res_web.diagnostics, [], f"target=web failed: {res_web.diagnostics}")
        cc = executable_on_path("cc")
        exe = Path(self._tmp.name) / "testing_ui_web_oracle"
        comp = subprocess.run([cc, "-std=c11", "-pedantic-errors", *res_web.outputs, "-o", str(exe)],
                              capture_output=True, text=True)
        self.assertEqual(comp.returncode, 0, comp.stderr)
        oracle = subprocess.run([str(exe)], check=True, capture_output=True, text=True, timeout=20)
        self.assertEqual(oracle.stdout.strip(), "testing-ui-cross-ok")

    def test_driver_rpc_validation_security_and_monkey_guards(self):
        lines = self._run("""import Library.Core.Commands.Commands;
import Library.Core.Data.JSON;
import Library.Testing.AutoQAHarness;
import Library.Testing.Expect;
import Library.Testing.TestRunner;
import Library.Testing.UIAppDriver;
import Library.Testing.UIMonkey;
import Library.Testing.UITelemetry;
import Library.UI.Backends.GpuSdfBackend;
import Library.UI.CommandTypes;
import Library.UI.ControlCatalog;
import Library.UI.TestingHooks;
import Library.UI.ThemeCatalog;

i64 errCodeOf(string respJson) {
	Map<string, JSONValue> obj = Expect.notNull(JSON.asObject(JSON.parse(respJson)));
	Map<string, JSONValue> err = Expect.notNull(JSON.asObject(Expect.notNull(obj["error"])));
	return Expect.notNull(JSON.asInt(Expect.notNull(err["code"])));
}

void main() {
	UiSession ses = UiSession(320, 200, ThemeMode.Dark);
	try {
		u64 win = ses.host.createNode(ControlKind.Window, "win");
		u64 btn = ses.host.createNode(ControlKind.Button, "ok");
		ses.tree.setTitle(btn, "OK");
		ses.tree.setPreferredSize(btn, 80.0, 28.0);
		ses.host.appendChild(win, btn);
		ses.sync();
		AppCommandDesc desc = AppCommandDesc("app.ping", "Test", "Ping", "Ping", "", "", false, false, false, "", "{}", "t:ping");
		ses.commands.register(desc, (JSONValue params) => CommandOutcome(JSONValue.Object({"ok": JSONValue.Bool(true)})));

		TestDir td = TestDir.create("rpc_");
		try {
			UIAppDriver drv = UIAppDriver.bind(td.path("d.sock"), ses, null, null, null, 256);
			try {
				Expect.equal(errCodeOf(drv.handleJsonRpc("{broken")), -32700);
				Expect.equal(errCodeOf(drv.handleJsonRpc("[1,2]")), -32600);
				Expect.equal(errCodeOf(drv.handleJsonRpc("{\\"id\\":1}")), -32600);
				Expect.equal(errCodeOf(drv.handleJsonRpc("{\\"method\\":\\"ping\\",\\"pad\\":\\"" + "a".repeat(300) + "\\"}")), -32600);
				Expect.equal(errCodeOf(drv.handleJsonRpc("{\\"id\\":2,\\"method\\":\\"no.such\\"}")), -32601);
				Expect.equal(errCodeOf(drv.handleJsonRpc("{\\"id\\":3,\\"method\\":\\"click\\",\\"params\\":{\\"x\\":\\"nan\\",\\"y\\":1}}")), -32602);
				Expect.equal(errCodeOf(drv.handleJsonRpc("{\\"id\\":4,\\"method\\":\\"drag\\",\\"params\\":{\\"x0\\":0,\\"y0\\":0,\\"x1\\":10,\\"y1\\":10,\\"steps\\":999}}")), -32602);
				Expect.equal(errCodeOf(drv.handleJsonRpc("{\\"id\\":5,\\"method\\":\\"drag\\",\\"params\\":{\\"x0\\":0,\\"y0\\":0,\\"x1\\":10,\\"y1\\":10,\\"steps\\":0}}")), -32602);
				Expect.equal(errCodeOf(drv.handleJsonRpc("{\\"id\\":6,\\"method\\":\\"resize\\",\\"params\\":{\\"width\\":9000,\\"height\\":200}}")), -32602);
				// Extreme finite drag coordinates avoid (x1-x0) overflow; arguments: null defaults cleanly; pollOnce(0) does not block
				Map<string, JSONValue> dragOk = Expect.notNull(JSON.asObject(JSON.parse(drv.handleJsonRpc("{\\"id\\":7,\\"method\\":\\"drag\\",\\"params\\":{\\"x0\\":-1e308,\\"y0\\":-1e308,\\"x1\\":1e308,\\"y1\\":1e308,\\"steps\\":2}}"))));
				Expect.isTrue(dragOk.has("result"));
				Map<string, JSONValue> nullArgOk = Expect.notNull(JSON.asObject(JSON.parse(drv.handleJsonRpc("{\\"id\\":8,\\"method\\":\\"command\\",\\"params\\":{\\"id\\":\\"app.ping\\",\\"arguments\\":null}}"))));
				Expect.isTrue(nullArgOk.has("result"));
				Expect.isFalse(drv.pollOnce(0));
				Console.print(true);
			} finally {
				drv.close();
			}

			// validateDriverOutputPath: trailing slash, ".", "/", NUL, DEL rejected
			Expect.throws(() => { validateDriverOutputPath("/tmp/dir/"); });
			Expect.throws(() => { validateDriverOutputPath("."); });
			Expect.throws(() => { validateDriverOutputPath("/"); });
			MemoryRange<u8> nulPath = MemoryRange.allocate<u8>(4);
			nulPath[0] = 'a'; nulPath[1] = 0; nulPath[2] = 'b'; nulPath[3] = 'c';
			string nulStr = string.fromBytes(nulPath, 4);
			Expect.throws(() => { validateDriverOutputPath(nulStr); });
			MemoryRange<u8> delPath = MemoryRange.allocate<u8>(3);
			delPath[0] = 'a'; delPath[1] = 0x7F; delPath[2] = 'b';
			string delStr = string.fromBytes(delPath, 3);
			Expect.throws(() => { validateDriverOutputPath(delStr); });

			// Truncated title not masked by non-truncated text; maxAllocDelta > 0 fails resize/playback when budget == null
			Vector<UiInspectNode> truncNodes = [
				UiInspectNode(1, "hdr", ControlKind.Label, "text", "Title...", "clean", 0.0, false, true, true, false, UiRect(0.0, 0.0, 100.0, 24.0), 0)
			];
			LayoutAuditReport tRep = LayoutAudit.auditNodes(truncNodes, 200.0, 200.0);
			Expect.isFalse(tRep.passed);
			Expect.contains(tRep.violations[0].message, "Title...");
			UITelemetry dirtyTel = UITelemetry(60);
			dirtyTel.recordFrame(100, 100, 100, 100, 100, 100, 2);
			Expect.isFalse(UIMonkey.benchmarkResizeSweep(ses, 200.0, 150.0, 320.0, 200.0, 3, dirtyTel).passed);
			Expect.isFalse(UIMonkey.benchmarkPlayback(ses, 2, dirtyTel).passed);

			// captureFilmstripJourney validates cols/thumbW/thumbH BEFORE invoking steps
			i64 invoked = 0;
			bool badCols = false;
			try {
				AutoQAHarness.captureFilmstripJourney(ses, [FilmstripStep("s", () => { invoked += 1; })], 0, 80, 60);
			} catch (InvalidArgumentError e) {
				badCols = true;
			}
			Expect.isTrue(badCols && invoked == 0);
			Console.print(true);
		} finally {
			td.close();
		}
	} finally {
		ses.close();
	}
}
""")
        self.assertEqual(lines, ["true", "true"])

    def test_live_e2e_btrc_drive_binary_and_mcp(self):
        # 1. Build pure-btrc `tools/btrc-drive` binary from an isolated copy so repo tree stays build/-free
        drive_copy = Path(self._tmp.name) / "btrc_drive_copy"
        if drive_copy.exists():
            shutil.rmtree(drive_copy)
        shutil.copytree(BTRC_DRIVE_PKG, drive_copy)
        drive_res = build(drive_copy, self._store, jobs=4)
        self.assertEqual(drive_res.diagnostics, [], f"btrc-drive build failed: {drive_res.diagnostics}")
        drive_bin = drive_res.executable

        # Verify help subcommand, strict CLI rejections (before socket connect!), and unknown subcommand
        help_res = subprocess.run([drive_bin, "help"], capture_output=True, text=True, timeout=15)
        self.assertEqual(help_res.returncode, 0, help_res.stderr)
        self.assertIn("btrc-drive", help_res.stdout)
        for bad_args in (
            ["--sock", "/nonexistent/unused.sock", "no_such_cmd"],
            ["diff", "a.png", "b.png", "--min-changed"],
            ["diff", "a.png", "b.png", "--min-changed", "-1"],
            ["diff", "a.png", "b.png", "--max-changed", "-1"],
            ["filmstrip", "out.png", "a.png", "--cols"],
            ["filmstrip", "out.png", "--bogus", "a.png"],
        ):
            r = subprocess.run([drive_bin, *bad_args], capture_output=True, text=True, timeout=15)
            self.assertEqual(r.returncode, 1, f"expected rc=1 for {bad_args}: {r.stdout}")
        self.assertIn("unknown subcommand", subprocess.run(
            [drive_bin, "--sock", "/nonexistent/unused.sock", "no_such_cmd"], capture_output=True, text=True, timeout=15
        ).stderr)

        # 2. Build a real sample Library.UI app hosting UIAppDriver over BTRC_DRIVER_SOCK
        app_pkg = self._pkg("""import Library.Core.Commands.Commands;
import Library.Core.Data.JSON;
import Library.Testing.AutoQAHarness;
import Library.Testing.Goals;
import Library.Testing.UITelemetry;
import Library.UI.Backends.GpuSdfBackend;
import Library.UI.CommandTypes;
import Library.UI.ControlCatalog;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.ViewTree;

class AppState {
	public bool accentOn = false;
	public i64 clicks = 0;
	public AppState() {}
}

i32 main(Vector<string> args) {
	UiSession ses = UiSession(480, 320, ThemeMode.Dark);
	try {
		AppState st = AppState();
		ViewTree tree = ses.tree;
		ControlHost host = ses.host;
		GpuSdfBackend backend = ses.backend;
		u64 win = host.createNode(ControlKind.Window, "root_win");
		tree.setPaddingUniform(win, 10.0);
		tree.setGap(win, 10.0);
		u64 bar = host.createNode(ControlKind.Toolbar, "top_toolbar");
		tree.setHorizontal(bar, true);
		tree.setPreferredSize(bar, 0.0, 44.0);
		tree.setPaddingUniform(bar, 6.0);
		tree.setGap(bar, 8.0);
		u64 btn = host.createNode(ControlKind.Button, "accent_btn");
		tree.setTitle(btn, "Accent Off");
		tree.setPreferredSize(btn, 120.0, 30.0);
		u64 tf = host.createNode(ControlKind.TextField, "note_field");
		tree.setText(tf, "ready");
		tree.setPreferredSize(tf, 160.0, 28.0);
		u64 stage = host.createNode(ControlKind.Panel, "stage_panel");
		tree.setFlexGrow(stage, 1.0);
		tree.setBackground(stage, 0x1E2430FF);
		host.appendChild(win, bar);
		host.appendChild(bar, btn);
		host.appendChild(bar, tf);
		host.appendChild(win, stage);

		Function<void(bool)> applyAccent = (bool on) => {
			st.accentOn = on;
			tree.setBackground(stage, on ? 0xD84830FF : 0x1E2430FF);
			tree.setTitle(btn, on ? "Accent On" : "Accent Off");
			host.syncFrame(f64(backend.width), f64(backend.height));
		};
		host.onClick(btn, (u64 h) => {
			st.clicks += 1;
			applyAccent(!st.accentOn);
		});

		AppCommandDesc desc = AppCommandDesc(
			"app.set_accent",
			"View",
			"Set Accent",
			"Toggles the stage accent fill with undo/redo.",
			"Primary+T",
			"View/Accent",
			true,
			false,
			false,
			"",
			"{\\"type\\":\\"object\\",\\"properties\\":{\\"active\\":{\\"type\\":\\"boolean\\"}}}",
			"view:accent"
		);
		ses.commands.register(desc, (JSONValue params) => {
			bool prev = st.accentOn;
			bool next = !prev;
			Map<string, JSONValue>? obj = JSON.asObject(params);
			if (obj != null) {
				JSONValue? av = obj["active"];
				if (av != null) {
					bool? parsed = JSON.asBool(av);
					if (parsed != null) {
						next = parsed;
					}
				}
			}
			applyAccent(next);
			JSONValue res = JSONValue.Object({"active": JSONValue.Bool(next), "clicks": JSONValue.Int(st.clicks)});
			return CommandOutcome(res, () => { applyAccent(prev); }, () => { applyAccent(next); });
		});

		ses.sync();
		UITelemetry tel = UITelemetry(60);
		tel.recordFrame(100000, 100000, 100000, 100000, 100000, 100000, 0);
		GoalRegistry goals = GoalRegistry()
			.addMilestone(MilestoneSpec("e2e", "E2E Quality", 1))
			.addGoal(GoalSpec("zero_rebuilds", "Zero Rebuilds", "perf", "view_rebuilds", GoalComparator.Equal, 0, "count", "audit", "e2e", 1));

		AutoQAHarness.serveIfDriverSockSet(ses, tel, null, goals, 10);
		return 0;
	} finally {
		ses.close();
	}
}
""")
        app_res = build(app_pkg, self._store, jobs=4)
        self.assertEqual(app_res.diagnostics, [], f"sample app build failed: {app_res.diagnostics}")

        # 3. Launch sample UI app with BTRC_GUI_BACKGROUND=1 and isolated temp AF_UNIX socket
        with tempfile.TemporaryDirectory(prefix="bdrv_") as td_raw:
            td = Path(td_raw)
            sock = td / "ui.sock"
            before_png = td / "before.png"
            after_png = td / "after.png"
            undone_png = td / "undone.png"
            crop_png = td / "crop.png"
            strip_png = td / "strip.png"
            cuj_json = td / "journey.json"

            app_env = {**os.environ, "BTRC_GUI_BACKGROUND": "1", "BTRC_DRIVER_SOCK": str(sock)}
            proc = subprocess.Popen(
                [app_res.executable],
                env=app_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )

            def drive(*cli_args: str, expect_rc: int = 0) -> subprocess.CompletedProcess[str]:
                res = subprocess.run(
                    [drive_bin, "--sock", str(sock), "--timeout", "5000", *cli_args],
                    capture_output=True,
                    text=True,
                    timeout=20,
                    env={**os.environ, "BTRC_GUI_BACKGROUND": "1"},
                )
                self.assertEqual(
                    res.returncode,
                    expect_rc,
                    f"btrc-drive {cli_args} rc={res.returncode}\nstdout={res.stdout}\nstderr={res.stderr}",
                )
                return res

            try:
                deadline = time.monotonic() + 5.0
                while not sock.exists():
                    if proc.poll() is not None:
                        out, err = proc.communicate(timeout=5)
                        raise AssertionError(f"app exited early ({proc.returncode}): {out}\n{err}")
                    if time.monotonic() > deadline:
                        raise AssertionError(f"timed out waiting for driver socket {sock}")
                    time.sleep(0.02)

                # ping & inspect
                pong = json.loads(drive("ping").stdout)
                self.assertTrue(pong["pong"])
                self.assertTrue(pong["background"])
                self.assertEqual(pong["view_rebuilds"], 0)

                insp = json.loads(drive("inspect").stdout)
                tags = {n["tag"] for n in insp["nodes"]}
                self.assertIn("accent_btn", tags)
                self.assertIn("stage_panel", tags)

                # screenshot before -> command -> screenshot after -> diff (--min-changed 1 passes, --max-changed 0 fails)
                s_before = json.loads(drive("screenshot", str(before_png)).stdout)
                self.assertEqual((s_before["width"], s_before["height"]), (480, 320))
                self.assertTrue(before_png.exists())

                cmd_out = json.loads(drive("command", "app.set_accent", '{"active":true}').stdout)
                self.assertTrue(cmd_out["active"])

                s_after = json.loads(drive("screenshot", str(after_png)).stdout)
                self.assertNotEqual(s_before["sha256"], s_after["sha256"])

                diff_changed = json.loads(drive("diff", str(before_png), str(after_png), "--min-changed", "1").stdout)
                self.assertGreater(diff_changed["changed_pixels"], 0)
                drive("diff", str(before_png), str(after_png), "--max-changed", "0", expect_rc=1)

                # undo -> screenshot undone -> diff before vs undone (--max-changed 0 proves exact visual return)
                self.assertTrue(json.loads(drive("undo").stdout))
                s_undone = json.loads(drive("screenshot", str(undone_png)).stdout)
                self.assertEqual(s_before["sha256"], s_undone["sha256"])
                diff_back = json.loads(drive("diff", str(before_png), str(undone_png), "--max-changed", "0").stdout)
                self.assertEqual(diff_back["changed_pixels"], 0)

                # click, text, drag, resize, key, telemetry, audit, goals, crop2x, filmstrip, cuj
                self.assertTrue(json.loads(drive("click", "--tag", "accent_btn").stdout)["dispatched"])
                self.assertTrue(json.loads(drive("text", "updated-note", "--tag", "note_field").stdout)["dispatched"])
                self.assertTrue(json.loads(drive("drag", "20", "20", "120", "80", "4").stdout)["dispatched"])
                resz = json.loads(drive("resize", "640", "400").stdout)
                self.assertTrue(resz["dispatched"])
                self.assertEqual(resz["view_rebuilds"], 0)
                drive("key", "Primary+Z")

                crop_out = json.loads(drive("crop2x", str(after_png), "0", "0", "40", "30", str(crop_png)).stdout)
                self.assertEqual((crop_out["width"], crop_out["height"]), (80, 60))
                self.assertTrue(crop_png.exists())

                strip_out = json.loads(drive(
                    "filmstrip", str(strip_png),
                    f"before={before_png}", f"after={after_png}", f"undone={undone_png}",
                    "--cols", "3", "--thumb-w", "120", "--thumb-h", "80",
                ).stdout)
                self.assertEqual(strip_out["frames"], 3)
                self.assertTrue(strip_png.exists())

                tel = json.loads(drive("telemetry").stdout)
                self.assertEqual(tel["view_rebuilds"], 0)
                self.assertTrue(tel["attached"])

                aud = json.loads(drive("audit").stdout)
                self.assertTrue(aud["passed"], aud)

                gls = json.loads(drive("goals").stdout)
                self.assertTrue(gls["attached"])
                self.assertTrue(gls["report"]["all_passed"])

                cuj_json.write_text(json.dumps({
                    "name": "mini_cuj",
                    "steps": [
                        {"op": "ping"},
                        {"op": "inspect", "tag": "note_field"},
                        {"op": "diff", "before": str(before_png), "after": str(undone_png), "maxChanged": 0},
                    ],
                }))
                cuj_out = json.loads(drive("cuj", str(cuj_json)).stdout)
                self.assertTrue(cuj_out["passed"])
                self.assertEqual(cuj_out["steps"], 3)

                # stdio MCP bridge: test Content-Length framing (initialize + notifications/initialized + tools/list + tools/call)
                mcp_in = b"".join([
                    _frame_mcp({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
                    _frame_mcp({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                    _frame_mcp({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
                    _frame_mcp({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "app.set_accent", "arguments": {"active": True}}}),
                ])
                mcp_cl = subprocess.run(
                    [drive_bin, "--sock", str(sock), "mcp"],
                    input=mcp_in,
                    capture_output=True,
                    timeout=20,
                    env={**os.environ, "BTRC_GUI_BACKGROUND": "1"},
                )
                self.assertEqual(mcp_cl.returncode, 0, mcp_cl.stderr)
                cl_msgs = _parse_framed_mcp(mcp_cl.stdout)
                self.assertEqual([m["id"] for m in cl_msgs], [1, 2, 3])
                self.assertEqual(cl_msgs[0]["result"]["serverInfo"]["name"], "btrc-drive")
                tool_names = [t["name"] for t in cl_msgs[1]["result"]["tools"]]
                self.assertIn("app.set_accent", tool_names)
                self.assertTrue(cl_msgs[2]["result"]["result"]["active"])
                self.assertFalse(cl_msgs[2]["result"]["isError"])

                # stdio MCP bridge: test newline-delimited JSON-RPC framing + invalid {} (-32600) + exit notification
                nd_in = "\n".join([
                    json.dumps({"jsonrpc": "2.0", "id": 10, "method": "initialize", "params": {}}),
                    json.dumps({}),
                    json.dumps({"jsonrpc": "2.0", "id": 11, "method": "ping"}),
                    json.dumps({"jsonrpc": "2.0", "id": 12, "method": "tools/call", "params": {"name": "app.set_accent", "arguments": {"active": False}}}),
                    json.dumps({"jsonrpc": "2.0", "method": "exit"}),
                    json.dumps({"jsonrpc": "2.0", "id": 13, "method": "ping"}),
                ]) + "\n"
                mcp_nd = subprocess.run(
                    [drive_bin, "--sock", str(sock), "mcp"],
                    input=nd_in,
                    capture_output=True,
                    text=True,
                    timeout=20,
                    env={**os.environ, "BTRC_GUI_BACKGROUND": "1"},
                )
                self.assertEqual(mcp_nd.returncode, 0, mcp_nd.stderr)
                nd_msgs = [json.loads(ln) for ln in mcp_nd.stdout.splitlines() if ln.strip()]
                self.assertEqual([m["id"] for m in nd_msgs], [10, None, 11, 12])
                self.assertEqual(nd_msgs[1]["error"]["code"], -32600)
                self.assertFalse(nd_msgs[3]["result"]["result"]["active"])

                # MCP malformed Content-Length framing rejections & CLI strict connected arg validation
                for bad_mcp in (
                    b"Content-Length: -5\r\n\r\n{}",
                    b"Content-Length: +2\r\n\r\n{}",
                    b"Content-Length: 2\r\nContent-Length: 2\r\n\r\n{}",
                    b"BadHeaderLine\r\n\r\n{}",
                    b"Content-Length: 10\r\n",
                    b"Content-Length: 10\r\n\r\n{}",
                ):
                    r_bad = subprocess.run([drive_bin, "--sock", str(sock), "mcp"], input=bad_mcp, capture_output=True, timeout=15)
                    self.assertEqual(r_bad.returncode, 1, f"expected mcp error on {bad_mcp!r}")

                # text --help inputs literal "--help"; strict rejections on connected CLI flags
                self.assertTrue(json.loads(drive("text", "--help", "--tag", "note_field").stdout)["dispatched"])
                note_node = json.loads(drive("inspect", "--tag", "note_field").stdout)["node"]
                self.assertEqual(note_node["text"], "--help")
                for bad_conn in (
                    ("ping", "extra"),
                    ("inspect", "--handle"),
                    ("inspect", "--tag"),
                    ("inspect", "--handle", "9223372036854775808"),
                    ("drag", "0", "0", "10", "10", "999"),
                ):
                    drive(*bad_conn, expect_rc=1)

                # DriverClient response ID mismatch, missing result/error, and explicit "error": null handling
                def run_mock_rpc(reply_line: bytes) -> subprocess.CompletedProcess[str]:
                    msock = td / "mock.sock"
                    if msock.exists():
                        msock.unlink()
                    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    srv.bind(str(msock))
                    srv.listen(1)
                    srv.settimeout(5.0)
                    def _serve_one():
                        try:
                            conn, _ = srv.accept()
                            with conn:
                                conn.recv(4096)
                                conn.sendall(reply_line)
                        finally:
                            srv.close()
                    th = threading.Thread(target=_serve_one, daemon=True)
                    th.start()
                    try:
                        return subprocess.run([drive_bin, "--sock", str(msock), "ping"], capture_output=True, text=True, timeout=15)
                    finally:
                        th.join(timeout=5)

                self.assertEqual(run_mock_rpc(b'{"jsonrpc":"2.0","id":999,"result":{"pong":true}}\n').returncode, 1)
                self.assertEqual(run_mock_rpc(b'{"jsonrpc":"2.0","id":1}\n').returncode, 1)
                ok_null_err = run_mock_rpc(b'{"jsonrpc":"2.0","id":1,"error":null,"result":{"pong":true}}\n')
                self.assertEqual(ok_null_err.returncode, 0, ok_null_err.stderr)

                # quit -> app exits cleanly with exit code 0 and removes socket file
                q = json.loads(drive("quit").stdout)
                self.assertTrue(q["quitting"])
                out, err = proc.communicate(timeout=10)
                self.assertEqual(proc.returncode, 0, f"app exit={proc.returncode}\nstdout={out}\nstderr={err}")
                self.assertFalse(sock.exists())
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=5)

        self.assertFalse((BTRC_DRIVE_PKG / "build").exists(), "tools/btrc-drive left build/ behind")

    def test_driver_unwrap_mcp_jsonrpc2_and_legacy(self):
        lines = self._run("""import Library.Core.Commands.Commands;
import Library.Core.Data.JSON;
import Library.Media.Image;
import Library.Testing.Expect;
import Library.Testing.TestRunner;
import Library.Testing.UIAppDriver;
import Library.UI.TestingHooks;

class Rpc2DriverTarget implements IUiDriverTarget {
	public CommandDispatcher disp;
	public string? rawOverride = null;

	public Rpc2DriverTarget() {
		self.disp = CommandDispatcher();
		self.disp.register(CommandSpec("core.echo", "Echo"), (JSONValue p) => CommandOutcome(JSONValue.Object({"val": JSONValue.Int(42)})));
		self.disp.register(CommandSpec("core.nullop", "Null result"), (JSONValue p) => CommandOutcome(JSONValue.Null));
	}

	public Vector<UiInspectNode> inspectTree() {
		return Vector<UiInspectNode>();
	}

	public UiInspectNode? inspectNode(u64 handle) {
		return null;
	}

	public bool dispatchEvent(UiSyntheticEvent evt) {
		return false;
	}

	public string invokeMcpJson(string requestJson) {
		string? ov = self.rawOverride;
		return ov != null ? ov : self.disp.handleMcpJSON(requestJson);
	}

	public ImageBuffer captureFrame() {
		return ImageBuffer.allocateRGBA8(1, 1);
	}

	public i64 viewRebuildCount { get => 0; }
}

Map<string, JSONValue> parseObj(string text) {
	return Expect.notNull(JSON.asObject(JSON.parse(text)));
}

void main() {
	Rpc2DriverTarget target = Rpc2DriverTarget();
	TestDir td = TestDir.create("rpc2_unwrap_");
	try {
		UIAppDriver drv = UIAppDriver.bind(td.path("u.sock"), target);
		try {
			// 1. Live CommandDispatcher JSON-RPC 2.0 object result + tools/list
			Map<string, JSONValue> r1 = parseObj(drv.handleJsonRpc("{\\"jsonrpc\\":\\"2.0\\",\\"id\\":1,\\"method\\":\\"command\\",\\"params\\":{\\"id\\":\\"core.echo\\"}}"));
			Map<string, JSONValue> r1Body = Expect.notNull(JSON.asObject(Expect.notNull(r1["result"])));
			Expect.equal(Expect.notNull(JSON.asInt(Expect.notNull(r1Body["val"]))), 42);
			Expect.isFalse(r1.has("error"));
			Map<string, JSONValue> rList = parseObj(drv.handleJsonRpc("{\\"jsonrpc\\":\\"2.0\\",\\"id\\":2,\\"method\\":\\"tools/list\\"}"));
			Expect.isTrue(rList.has("result") && !rList.has("error"));

			// 2. Live CommandDispatcher JSON-RPC 2.0 `"result": null`
			Map<string, JSONValue> rNull = parseObj(drv.handleJsonRpc("{\\"jsonrpc\\":\\"2.0\\",\\"id\\":3,\\"method\\":\\"command\\",\\"params\\":{\\"id\\":\\"core.nullop\\"}}"));
			Expect.isTrue(rNull.has("result") && JSON.isNull(Expect.notNull(rNull["result"])) && !rNull.has("error"));

			// 3. Live CommandDispatcher JSON-RPC 2.0 `"error": {"code": -32601, "message": ...}`
			Map<string, JSONValue> rMiss = parseObj(drv.handleJsonRpc("{\\"jsonrpc\\":\\"2.0\\",\\"id\\":4,\\"method\\":\\"command\\",\\"params\\":{\\"id\\":\\"core.missing\\"}}"));
			Map<string, JSONValue> eMiss = Expect.notNull(JSON.asObject(Expect.notNull(rMiss["error"])));
			Expect.equal(Expect.notNull(JSON.asInt(Expect.notNull(eMiss["code"]))), MCP_ERR_METHOD_NOT_FOUND);

			// 4. JSON-RPC 2.0 explicit `"error": null` alongside `"result"`
			target.rawOverride = "{\\"jsonrpc\\":\\"2.0\\",\\"id\\":5,\\"error\\":null,\\"result\\":{\\"ok\\":1}}";
			Map<string, JSONValue> rErrNull = parseObj(drv.handleJsonRpc("{\\"jsonrpc\\":\\"2.0\\",\\"id\\":5,\\"method\\":\\"tools/list\\"}"));
			Map<string, JSONValue> rErrNullBody = Expect.notNull(JSON.asObject(Expect.notNull(rErrNull["result"])));
			Expect.equal(Expect.notNull(JSON.asInt(Expect.notNull(rErrNullBody["ok"]))), 1);

			// 5. Legacy `"ok": true` fallback
			target.rawOverride = "{\\"ok\\":true,\\"revision\\":3,\\"result\\":\\"legacy_val\\"}";
			Map<string, JSONValue> rLegOk = parseObj(drv.handleJsonRpc("{\\"jsonrpc\\":\\"2.0\\",\\"id\\":6,\\"method\\":\\"tools/list\\"}"));
			Expect.equalText(Expect.notNull(JSON.asString(Expect.notNull(rLegOk["result"]))), "legacy_val");

			// 6. Legacy `"ok": false` error envelope (even if `"result"` is also present)
			target.rawOverride = "{\\"ok\\":false,\\"result\\":\\"ignored\\",\\"error\\":{\\"code\\":-32001,\\"message\\":\\"conflict\\"}}";
			Map<string, JSONValue> rLegErr = parseObj(drv.handleJsonRpc("{\\"jsonrpc\\":\\"2.0\\",\\"id\\":7,\\"method\\":\\"tools/list\\"}"));
			Map<string, JSONValue> eLeg = Expect.notNull(JSON.asObject(Expect.notNull(rLegErr["error"])));
			Expect.equal(Expect.notNull(JSON.asInt(Expect.notNull(eLeg["code"]))), MCP_ERR_CONFLICT);
			Expect.equalText(Expect.notNull(JSON.asString(Expect.notNull(eLeg["message"]))), "conflict");

			// 7. Non-object MCP response returns MCP_ERR_INTERNAL (-32603)
			target.rawOverride = "[1, 2, 3]";
			Map<string, JSONValue> rNonObj = parseObj(drv.handleJsonRpc("{\\"jsonrpc\\":\\"2.0\\",\\"id\\":8,\\"method\\":\\"tools/list\\"}"));
			Map<string, JSONValue> eNonObj = Expect.notNull(JSON.asObject(Expect.notNull(rNonObj["error"])));
			Expect.equal(Expect.notNull(JSON.asInt(Expect.notNull(eNonObj["code"]))), MCP_ERR_INTERNAL);
			Console.print(true);
		} finally {
			drv.close();
		}
	} finally {
		td.close();
	}
}
""")
        self.assertEqual(lines, ["true"])


if __name__ == "__main__":
    unittest.main()
