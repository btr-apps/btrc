"""Integration and live end-to-end tests for `Library.Testing.UI` (`ImageDiff`, `LayoutAudit`, `UiMonkey`, `UiDriver`, `AutoQaHarness`, `DevOverlays`) and pure-btrc `tools/btrc-drive`.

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
from manifests import manifest  # noqa: E402

BTRC_DRIVE_PKG = ROOT / "tools" / "btrc-drive"

DEFAULT_UI_TEST_DEPS = (
    "Library.Core",
    "Library.Commands",
    "Library.System",
    "Library.Net",
    "Library.Image",
    "Library.Crypto",
    "Library.Geometry",
    "Library.UI",
    "Library.Testing",
    "Library.Testing.UI",
)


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

    def _pkg(self, code: str, deps: tuple[str, ...] = DEFAULT_UI_TEST_DEPS) -> Path:
        type(self)._counter += 1
        pkg = Path(self._tmp.name) / f"DriveCase_{type(self)._counter}"
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "btrc.toml").write_text(manifest(pkg.name, *deps))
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

    def _expect_diag(self, code_id: str, code: str, deps: tuple[str, ...] = DEFAULT_UI_TEST_DEPS) -> None:
        pkg = self._pkg(code, deps=deps)
        res = build(pkg, self._store, jobs=2, check_only=True)
        self.assertTrue(
            any(f"error {code_id}:" in d for d in res.diagnostics),
            f"expected error {code_id}, got: {res.diagnostics}",
        )

    def test_image_diff(self):
        lines = self._run("""import Library.Core.Data.JSON;
import Library.Geometry.Rect;
import Library.Image.{Color, Image, PngCodec};
import Library.Testing.Expect;
import Library.Testing.UI.ImageDiff;
import Library.UI.PixelSurface;

void main() {
	Image fA = Image.allocate(8, 8).forDisplay(2.0);
	Image fB = Image.allocate(8, 8).forDisplay(2.0);
	fA.fill(Color.hex(0x285078FF));
	fB.fill(Color.hex(0x285078FF));

	// 1. PNG round-trip
	MemoryRange<u8> pngA = PngCodec.encode(fA);
	MemoryRange<u8> pngB0 = PngCodec.encode(fB);
	ImageDiffResult same = ImageDiff.compare(PngCodec.decode(pngA), PngCodec.decode(pngB0));
	Expect.equal(same.changedPixels, 0);
	Expect.equal(same.totalPixels, 64);
	Expect.equal(same.beforeSha256.length, 64);
	Expect.equalText(same.beforeSha256, same.afterSha256);
	Image imgA = fA.clone();
	Image imgB = fB.clone();
	ImageDiff.assertNoJump(imgA, imgB, 0.0);
	Expect.throws(() => { ImageDiff.assertVisualChange(imgA, imgB, 0.01); }, "assertVisualChange");
	Console.print(true);

	// 2. Mutate 4x4 top-left quadrant (16/64 = 0.25) and verify ROI + diff image
	for (i64 y = 0; y < 4; y += 1) {
		for (i64 x = 0; x < 4; x += 1) {
			fB.setColorAt(x, y, Color.hex(0x8C5078FF));
		}
	}
	ImageDiffResult diff = ImageDiff.compare(fA, fB);
	Expect.equal(diff.changedPixels, 16);
	Expect.near(diff.changedFraction, 0.25, 1e-6);
	Expect.equal(diff.maxChannelDelta, 100);
	Expect.notEqual(diff.beforeSha256, diff.afterSha256);
	Color atMr = diff.diffImage.colorAt(1, 1); u8 mr = atMr.r; u8 mg = atMr.g; u8 mb = atMr.b; u8 ma = atMr.a;
	Expect.isTrue(mr == 255 && mg == 0 && mb == 200 && ma == 255);
	ImageDiffResult roiQuiet = ImageDiff.compare(fA, fB, Rect(4.0, 4.0, 4.0, 4.0));
	Expect.equal(roiQuiet.changedPixels, 0);
	Expect.throws(() => { ImageDiff.compare(fA, fB, Rect(6.0, 6.0, 4.0, 4.0)); }, "exceeds image bounds");
	Expect.isTrue(JSON.asObject(diff.toJSONValue()) != null);
	Expect.isTrue(JSON.asObject(JSON.parse(diff.toJSON())) != null);
	Console.print(true);

	// 3. crop2x exact 2x replication + composeFilmstrip + edge guards
	Image imgB2 = fB;
	Image z = ImageDiff.crop2x(imgB2, 3, 3, 2, 2);
	Expect.equal(z.width, 4);
	Expect.equal(z.height, 4);
	Color atR00 = z.colorAt(0, 0); u8 r00 = atR00.r;
	Color atR22 = z.colorAt(2, 2); u8 r22 = atR22.r;
	Expect.isTrue(r00 == 140 && r22 == 40);
	Image sheet = ImageDiff.composeFilmstrip([imgA, imgB2, diff.diffImage], ["before", "after", "diff"], 2, 36, 16);
	Image decoded = PngCodec.decode(PngCodec.encode(sheet));
	Expect.equal(decoded.width, sheet.width);
	Expect.equal(decoded.height, sheet.height);
	// Verify crisp 5x7 ASCII glyph pixels (mixed text ink & label bg, distinct labels, whole-glyph truncation with zero sheared overflow)
	i64 tileStepX = 36 + 2 + 8;
	i64 ink0 = 0;
	i64 bg0 = 0;
	bool headerDiffers = false; bool sheared = false;
	for (i64 ly = 8; ly < 19; ly += 1) {
		for (i64 lx = 0; lx < 36; lx += 1) {
			Color atR0 = sheet.colorAt(8 + lx, ly); u8 r0 = atR0.r; u8 g0 = atR0.g; u8 b0 = atR0.b;
			Color atR1 = sheet.colorAt(8 + tileStepX + lx, ly); u8 r1 = atR1.r; u8 g1 = atR1.g; u8 b1 = atR1.b;
			if (r0 == 235 && g0 == 240 && b0 == 248) { ink0 += 1; if (lx >= 32) { sheared = true; } }
			if (r0 == 34 && g0 == 38 && b0 == 46) { bg0 += 1; }
			if (r0 != r1 || g0 != g1 || b0 != b1) { headerDiffers = true; }
		}
	}
	Expect.isTrue(ink0 > 20 && bg0 > 20 && headerDiffers && !sheared);
	Expect.throws(() => { ImageDiff.compare(imgA, Image.allocate(4, 4)); }, "mismatch");
	Expect.throws(() => { ImageDiff.compare(imgA, imgB2, null, 256); }, "channelTolerance");
	Expect.throws(() => { ImageDiff.crop2x(imgA, 6, 6, 4, 4); }, "out of image bounds");
	Console.print(true);
}
""")
        self.assertEqual(lines, ["true"] * 3)

    def test_layout_audit_parent_handle_z_layers_text_overflow_and_wcag(self):
        lines = self._run("""import Library.Core.Data.JSON;
import Library.Core.Collections.Handle;
import Library.Image.Color;
import Library.Testing.Expect;
import Library.Testing.UI.LayoutAudit;
import Library.UI.ControlCatalog;
import Library.Geometry.Rect;
import Library.UI.Inspection;
import Library.UI.MaterialCatalog;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.NodeStorage;
import Library.UI.Tree.Session;
import Library.UI.View.UI;
import Library.UI.View.View;

void main() {
	// 1. Live UiSession with hidden child (proving parentHandle fixes pre-order stack corruption!) + layers
	UiSession ses = UiSession.headless(640, 400, 120.0, ThemeMode.Dark);
	try {
		Handle<View> win = ses.host.createNode(ControlKind.Window, "win");
		ses.tree.setPaddingUniform(win, 8.0);
		ses.tree.setGap(win, 8.0);

		Handle<View> bar = ses.host.createNode(ControlKind.Toolbar, "main_toolbar");
		ses.tree.setHorizontal(bar, true);
		ses.tree.setPreferredSize(bar, 0.0, 44.0);
		ses.tree.setPaddingUniform(bar, 6.0);
		ses.tree.setGap(bar, 8.0);
		Handle<View> hiddenBtn = ses.host.createNode(ControlKind.Button, "hidden_btn");
		ses.tree.setTitle(hiddenBtn, "Hidden");
		ses.tree.setVisible(hiddenBtn, false);
		Handle<View> playBtn = ses.host.createNode(ControlKind.Button, "play_btn");
		ses.tree.setTitle(playBtn, "Play");
		ses.tree.setPreferredSize(playBtn, 84.0, 30.0);
		Handle<View> searchBox = ses.host.createNode(ControlKind.TextField, "search_box");
		ses.tree.setPreferredSize(searchBox, 180.0, 28.0); ses.tree.setPlaceholder(searchBox, "Search");
		ses.host.appendChild(bar, hiddenBtn);
		ses.host.appendChild(bar, playBtn);
		ses.host.appendChild(bar, searchBox);
		ses.host.appendChild(win, bar);

		// Layers: a stage with a button, and over it a panel with a label -> zero false overlap!
		View layerStage = UI.column([]);
		View hudPanel = UI.surface(UI.label("Live 120Hz").id("hud_lbl"), MaterialKind.Hud).size(220, 36).align(LayoutAlign.End);
		UI.layers([layerStage, hudPanel]).grow().mount(ses.host, win);
		Handle<View> stageBtn = ses.host.createNode(ControlKind.Button, "stage_btn");
		ses.tree.setTitle(stageBtn, "Stage");
		ses.tree.setPreferredSize(stageBtn, 100.0, 32.0);
		ses.host.appendChild(layerStage.handle, stageBtn);

		ses.sync();
		LayoutAuditReport clean = LayoutAudit.audit(ses);
		Expect.isTrue(clean.passed);
		Expect.equal(clean.violations.length, 0);
		Expect.isTrue(clean.contentRatio > 0.75 && clean.chromeRatio < 0.25);
		Expect.isTrue(JSON.asObject(clean.toJSONValue()) != null);
		Expect.isTrue(JSON.asObject(JSON.parse(clean.toJSON())) != null);
		Console.print(true);
	} finally {
		ses.close();
	}

	// 2. Unified synthetic audit: overlap, clip, zero-area interactive & leaf, tiny hit, ellipsis, TextMeasureCache overflow, WCAG low contrast, excessive chrome, Popover/Dialog overlay exemption
	Color darkBg = themeColor(ThemeMode.Dark, Ink.Surface);
	Color goodFg = themeColor(ThemeMode.Dark, Ink.TextPrimary);
	Color badLowContrastFg = Color(42, 44, 50);
	Vector<UiInspectNode> defective = [
		UiInspectNode(Handle(1), Handle(), "win", ControlKind.Window, "window", "App", "", 0.0, false, true, true, false, Rect(0.0, 0.0, 200.0, 200.0), 8, 13.0, goodFg, darkBg, 0),
		UiInspectNode(Handle(2), Handle(1), "huge_bar", ControlKind.Toolbar, "toolbar", "", "", 0.0, false, true, true, false, Rect(0.0, 0.0, 200.0, 160.0), 0, 13.0, goodFg, darkBg, 0),
		UiInspectNode(Handle(3), Handle(1), "btn_a", ControlKind.Button, "button", "Apply", "", 0.0, false, true, true, false, Rect(10.0, 10.0, 60.0, 30.0), 0, 13.0, goodFg, darkBg, 0),
		UiInspectNode(Handle(4), Handle(1), "btn_b", ControlKind.Button, "button", "Cancel", "", 0.0, false, true, true, false, Rect(40.0, 20.0, 60.0, 30.0), 0, 13.0, goodFg, darkBg, 0),
		UiInspectNode(Handle(5), Handle(1), "tiny_btn", ControlKind.Button, "button", "X", "", 0.0, false, true, true, false, Rect(120.0, 10.0, 14.0, 14.0), 0, 13.0, goodFg, darkBg, 0),
		UiInspectNode(Handle(6), Handle(1), "zero_btn", ControlKind.Button, "button", "Zero", "", 0.0, false, true, true, false, Rect(150.0, 10.0, 0.0, 0.0), 0, 13.0, goodFg, darkBg, 0),
		UiInspectNode(Handle(7), Handle(1), "zero_lbl", ControlKind.Label, "text", "", "Empty", 0.0, false, true, true, false, Rect(150.0, 40.0, 0.0, 0.0), 0, 13.0, goodFg, darkBg, 0),
		UiInspectNode(Handle(8), Handle(1), "overflow_lbl", ControlKind.Label, "text", "", "Extremely long label exceeding narrow width", 0.0, false, true, true, false, Rect(10.0, 170.0, 40.0, 22.0), 0, 14.0, badLowContrastFg, darkBg, 0),
		UiInspectNode(Handle(9), Handle(1), "clip_lbl", ControlKind.Label, "text", "Title...", "clean", 0.0, false, true, true, false, Rect(180.0, 170.0, 60.0, 20.0), 0, 13.0, goodFg, darkBg, 0),
		// Popover overlay child positioned beyond viewport must NOT trigger viewport_clip
		UiInspectNode(Handle(10), Handle(1), "pop", ControlKind.Popover, "dialog", "", "", 0.0, false, true, true, false, Rect(180.0, 180.0, 80.0, 40.0), 1, 13.0, goodFg, darkBg, 20),
		UiInspectNode(Handle(11), Handle(10), "pop_lbl", ControlKind.Label, "text", "", "Tip", 0.0, false, true, true, false, Rect(184.0, 184.0, 60.0, 24.0), 0, 13.0, goodFg, darkBg, 0)
	];
	LayoutAuditReport bad = LayoutAudit.auditNodes(defective, 200.0, 200.0, LAYOUT_MIN_HIT_TARGET_PX, LAYOUT_MAX_CHROME_RATIO, ThemeMode.Dark);
	Expect.isFalse(bad.passed);
	Set<string> codes = Set<string>();
	bool popClipped = false;
	for v in bad.violations {
		codes.add(v.code);
		if (v.tag == "pop_lbl" && v.code == "viewport_clip") {
			popClipped = true;
		}
	}
	Expect.isFalse(popClipped);
	Expect.isTrue(codes.has("sibling_overlap") && codes.has("viewport_clip") && codes.has("zero_area_interactive") && codes.has("zero_area_node") && codes.has("undersized_hit_target") && codes.has("truncated_label") && codes.has("text_overflow") && codes.has("low_contrast") && codes.has("excessive_chrome"));

	// HighContrast enforces 7.0:1 AAA contrast (pair passing 4.5 AA fails 7.0 AAA)
	Color aaOnlyFg = Color(128, 128, 128);
	Color blackBg = Color(0, 0, 0);
	Vector<UiInspectNode> hcNodes = [
		UiInspectNode(Handle(1), Handle(), "hc_lbl", ControlKind.Label, "text", "", "AA", 0.0, false, true, true, false, Rect(10.0, 10.0, 80.0, 24.0), 0, 13.0, aaOnlyFg, blackBg, 0)
	];
	Expect.isTrue(LayoutAudit.auditNodes(hcNodes, 200.0, 200.0, 24.0, 0.65, ThemeMode.Dark).passed);
	Expect.isFalse(LayoutAudit.auditNodes(hcNodes, 200.0, 200.0, 24.0, 0.65, ThemeMode.HighContrast).passed);

	// Descendants of clipping ControlKind.Viewport are exempt from viewport_clip (overscan/scrolled cells), while an overflowing Viewport itself is still caught.
	Vector<UiInspectNode> vpScrolled = [
		UiInspectNode(Handle(1), Handle(), "win", ControlKind.Window, "window", "App", "", 0.0, false, true, true, false, Rect(0.0, 0.0, 200.0, 200.0), 1, 13.0, goodFg, darkBg, 0),
		UiInspectNode(Handle(2), Handle(1), "list_vp", ControlKind.Viewport, "viewport", "", "", 0.0, false, true, true, false, Rect(0.0, 0.0, 200.0, 200.0), 2, 13.0, goodFg, darkBg, 0),
		UiInspectNode(Handle(3), Handle(2), "overscan_top", ControlKind.Grid, "group", "", "", 0.0, false, true, true, false, Rect(0.0, -24.0, 200.0, 32.0), 1, 13.0, goodFg, darkBg, 0),
		UiInspectNode(Handle(4), Handle(3), "overscan_lbl", ControlKind.Label, "text", "", "Row 0", 0.0, false, true, true, false, Rect(4.0, -20.0, 120.0, 24.0), 0, 13.0, goodFg, darkBg, 0),
		UiInspectNode(Handle(5), Handle(2), "overscan_bot", ControlKind.Label, "text", "", "Row 9", 0.0, false, true, true, false, Rect(4.0, 190.0, 120.0, 24.0), 0, 13.0, goodFg, darkBg, 0)
	];
	LayoutAuditReport vpClean = LayoutAudit.auditNodes(vpScrolled, 200.0, 200.0, 24.0, 0.65, ThemeMode.Dark);
	Expect.isTrue(vpClean.passed && vpClean.violations.isEmpty);
	Vector<UiInspectNode> vpBadSelf = [
		UiInspectNode(Handle(1), Handle(), "win", ControlKind.Window, "window", "App", "", 0.0, false, true, true, false, Rect(0.0, 0.0, 200.0, 200.0), 1, 13.0, goodFg, darkBg, 0),
		UiInspectNode(Handle(2), Handle(1), "bad_vp", ControlKind.Viewport, "viewport", "", "", 0.0, false, true, true, false, Rect(180.0, 0.0, 60.0, 200.0), 0, 13.0, goodFg, darkBg, 0)
	];
	LayoutAuditReport vpSelfRep = LayoutAudit.auditNodes(vpBadSelf, 200.0, 200.0, 24.0, 0.65, ThemeMode.Dark);
	Expect.isTrue(!vpSelfRep.passed && vpSelfRep.violations.length == 1 && vpSelfRep.violations[0].code == "viewport_clip");
	Console.print(true);
}
""")
        self.assertEqual(lines, ["true", "true"])

    def test_ui_monkey_auto_qa_harness_dev_overlays_and_security(self):
        lines = self._run("""import Library.Core.Data.JSON;
import Library.Core.Collections.Handle;
import Library.Image.{Color, Image};
import Library.Image.PngCodec;
import Library.System.File;
import Library.System.Path;
import Library.Testing.Expect;
import Library.Testing.Goals;
import Library.Testing.Measure;
import Library.Testing.QaSuite;
import Library.Testing.TestRunner;
import Library.Testing.UiTelemetry;
import Library.Testing.UiWatchdog;
import Library.Testing.UI.AutoQaHarness;
import Library.Testing.UI.DevOverlays;
import Library.Testing.UI.DriverTools;
import Library.Testing.UI.UiDriver;
import Library.Testing.UI.UiMonkey;
import Library.UI.ControlCatalog;
import Library.UI.Layouts.Widget;
import Library.UI.MaterialCatalog;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.NodeStorage;
import Library.UI.Tree.Session;
import Library.UI.Tree.ViewTree;
import Library.UI.View.UI;
import Library.UI.View.View;

UiSession buildSampleSession(f64 refreshHz) {
	UiSession ses = UiSession.headless(640, 400, refreshHz, ThemeMode.Dark);
	try {
		Handle<View> win = ses.host.createNode(ControlKind.Window, "win");
		ses.tree.setPaddingUniform(win, 8.0);
		ses.tree.setGap(win, 8.0);
		Handle<View> bar = ses.host.createNode(ControlKind.Toolbar, "bar");
		ses.tree.setHorizontal(bar, true);
		ses.tree.setPreferredSize(bar, 0.0, 44.0);
		ses.tree.setPaddingUniform(bar, 6.0);
		ses.tree.setGap(bar, 8.0);
		Handle<View> btn = ses.host.createNode(ControlKind.Button, "go");
		ses.tree.setTitle(btn, "Start");
		ses.tree.setPreferredSize(btn, 96.0, 30.0);
		Handle<View> tf = ses.host.createNode(ControlKind.TextField, "box");
		ses.tree.setPreferredSize(tf, 160.0, 28.0); ses.tree.setPlaceholder(tf, "Search");
		Handle<View> stage = ses.host.createNode(ControlKind.Surface, "stage");
		ses.tree.setFlexGrow(stage, 1.0);
		ses.tree.setBackground(stage, Color.hex(0x203040FF));
		ses.host.appendChild(bar, btn);
		ses.host.appendChild(bar, tf);
		ses.host.appendChild(win, bar);
		ses.host.appendChild(win, stage);
		ses.sync();
		return ses;
	} catch (IError err) {
		ses.close();
		throw err;
	}
}

void main() {
	// 1. ResizeSweep + Playback at live 144Hz, then PCG32 UiMonkey determinism on identical fresh sessions
	UiSession bench = buildSampleSession(144.0);
	try {
		UiTelemetry tb = UiTelemetry(144.0);
		ResizeSweepReport sw = UiMonkey.benchmarkResizeSweep(bench, 320.0, 240.0, 800.0, 600.0, 7, tb);
		Expect.isTrue(sw.passed && sw.viewRebuildDelta == 0 && Measure.text(sw.stats.maxAllocDelta) == Measure.text(Measure.between(Measure.allocations(), Measure.allocations())));
		PlaybackReport pb = UiMonkey.benchmarkPlayback(bench, 4, tb);
		Expect.isTrue(pb.passed && pb.frames == 4);
	} finally {
		bench.close();
	}
	UiSession m1 = buildSampleSession(144.0);
	try {
		UiSession m2 = buildSampleSession(144.0);
		try {
			UiSession m3 = buildSampleSession(144.0);
			try {
				MonkeyRunReport r1 = UiMonkey.runSeededMonkey(m1, 4242, 18, UiTelemetry(144.0));
				MonkeyRunReport r2 = UiMonkey.runSeededMonkey(m2, 4242, 18, UiTelemetry(144.0));
				MonkeyRunReport r3 = UiMonkey.runSeededMonkey(m3, 9999, 18, UiTelemetry(144.0));
				Expect.isTrue(r1.passed && r2.passed && r3.passed && r1.actions.length == 18);
				bool diffSeed = false;
				for (i64 i = 0; i < 18; i += 1) {
					Expect.equalText(r1.actions[i], r2.actions[i]);
					if (r1.actions[i] != r3.actions[i]) {
						diffSeed = true;
					}
				}
				Expect.isTrue(diffSeed);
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

	// 2. AutoQaHarness live target.displayRefreshHz + fractional content_ratio goal + filmstrip + DevOverlays
	UiSession ses = buildSampleSession(144.0);
	try {
		UiWatchdog wd = UiWatchdog(500, 10);
		try {
			TestDir td = TestDir.create("aqa_");
			try {
				ViewTree tree = ses.tree;
				Handle<View> btn = tree.findByTag("go");
				Handle<View> stage = tree.findByTag("stage");
				Expect.isTrue(!btn.isNone && !stage.isNone);

				QaSuite qa = QaSuite("AppFSM", "idle", () => { tree.setTitle(btn, "Start"); }, () => tree.titleOf(btn) == "Stop" ? "running" : "idle")
					.addEdge("idle", "start", "running", () => { tree.setTitle(btn, "Stop"); })
					.addEdge("running", "stop", "idle", () => { tree.setTitle(btn, "Start"); });
				GoalRegistry goals = GoalRegistry()
					.addMilestone(MilestoneSpec("m1", "Core UI", 1))
					.addGoal(GoalSpec("no_rebuilds", "Zero Rebuilds", "perf", "view_rebuilds", GoalComparator.Equal, 0.0, "count", "test", "m1", 2))
					.addGoal(GoalSpec("canvas_ratio", "Canvas Ratio", "design", "content_ratio", GoalComparator.GreaterOrEqual, 0.65, "ratio", "audit", "m1", 1))
					.addGoal(GoalSpec("full_cov", "Full Coverage", "qa", "edge_coverage_pct", GoalComparator.Equal, 100.0, "%", "test", "m1", 1));

				// Omit displayRefreshHz -> queries live ses.displayRefreshHz (144.0Hz)
				AutoQaReport rep = AutoQaHarness.runHeadlessSuite(ses, 320.0, 240.0, 640.0, 400.0, 5, 777, 10, null, null, qa, goals, wd);
				wd.pause();
				Expect.isTrue(rep.passed);
				Expect.near(rep.telemetryStats.displayRefreshHz, 144.0, 1e-6);
				Expect.equal(rep.viewRebuildCount, 0);
				Expect.isTrue(Expect.notNull(rep.goalReport).allPassed);
				Expect.isTrue(JSON.asObject(rep.toJSONValue()) != null);

				// Filmstrip capture + PNG round-trip
				Vector<FilmstripStep> steps = [
					FilmstripStep("init", () => { tree.setBackground(stage, Color.hex(0x203040FF)); }),
					FilmstripStep("hot", () => { tree.setBackground(stage, Color.hex(0x20A060FF)); }),
					FilmstripStep("back", () => { tree.setBackground(stage, Color.hex(0x203040FF)); })
				];
				FilmstripJourneyResult film = AutoQaHarness.captureFilmstripJourney(ses, steps, 3, 120, 80);
				Expect.equal(film.frameCount, 3);
				Expect.notEqual(film.frameSha256s[0], film.frameSha256s[1]);
				Expect.equalText(film.frameSha256s[0], film.frameSha256s[2]);
				string stripPath = td.path("journey.png");
				Expect.greaterThan(film.writePng(stripPath), 100);
				Image dec = PngCodec.decode(File.readBytes(stripPath));
				Expect.equal(dec.width, film.sheet.width);

				// DevOverlays: TelemetryOverlay (no hardcoded "60 fps") + GoalsDrawer consuming GoalReport directly
				View hudPanel = UI.surface(UI.column([])).size(360, 280).align(LayoutAlign.End);
				View layers = UI.layers([UI.column([]), hudPanel]).grow();
				layers.mount(ses.host, stage);
				TelemetryOverlay hud = TelemetryOverlay(ses.host, hudPanel.handle, "tel_hud", "Perf HUD", ThemeMode.Dark);
				Expect.equalText(tree.textOf(hud.meanLabelHandle), "Mean --");
				UiTelemetry liveTel = UiTelemetry(144.0);
				liveTel.recordFrame(100000, 100000, 100000, 200000, 100000, 100000, 0);
				hud.updateFromTelemetry(ses.host, liveTel, true);
				Expect.contains(tree.textOf(hud.meanLabelHandle), "144.0Hz");
				hud.setThemeMode(ses.host, ThemeMode.Light);
				Expect.equal(hud.themeMode, ThemeMode.Light);
				Expect.isTrue(Expect.notNull(ses.inspectNode(hud.hitchesLabelHandle)).foreground == themeColor(ThemeMode.Light, Ink.Success));
				Expect.isTrue(Expect.notNull(ses.inspectNode(hud.allocsLabelHandle)).foreground == themeColor(ThemeMode.Light, Ink.Success));
				hud.update(ses.host, TelemetryStats(144.0, 6944444, sampleCount = 1, totalFrames = 1, hitchCount = 2, p50Ns = 100000, p95Ns = 100000, p99Ns = 100000, maxNs = 100000, meanNs = 100000, maxAllocDelta = 3, totalAllocDelta = 3), null);
				hud.setThemeMode(ses.host, ThemeMode.Dark);
				Expect.isTrue(Expect.notNull(ses.inspectNode(hud.hitchesLabelHandle)).foreground == themeColor(ThemeMode.Dark, Ink.Danger));
				Expect.isTrue(Expect.notNull(ses.inspectNode(hud.allocsLabelHandle)).foreground == themeColor(ThemeMode.Dark, Ink.Warning));

				GoalsDrawer drawer = GoalsDrawer(ses.host, hudPanel.handle, "goals_a", "Sprint Goals", ThemeMode.Dark);
				GoalReport gr = Expect.notNull(rep.goalReport);
				drawer.applyReport(ses.host, gr, goals.milestones);
				Expect.equal(drawer.goalRowCount, 3);
				i64 nodesBeforeRefresh = tree.nodeCount;
				drawer.applyReport(ses.host, gr, goals.milestones);
				Expect.equal(tree.nodeCount, nodesBeforeRefresh);
				drawer.applyReport(ses.host, gr, [MilestoneSpec("m1", "Renamed Core", 1)]);
				Expect.equalText(tree.textOf(tree.findByTag(scopedTag("goals_a", "ms_0"))), "Renamed Core");
				drawer.setThemeMode(ses.host, ThemeMode.HighContrast);
				Expect.equal(drawer.themeMode, ThemeMode.HighContrast);
				drawer.setOpen(ses.host, false);
				Expect.isFalse(drawer.isOpen);
				hud.unmount(ses.host);
				drawer.unmount(ses.host);
				layers.unmount(ses.host);
				Console.print(true);

				// Security: validateDriverOutputPath rejects "/tmp/.", ".", "/", "..", trailing sep, NUL, DEL, symlink
				Expect.throws(() => { validateDriverOutputPath(""); });
				Expect.throws(() => { validateDriverOutputPath("/tmp/."); });
				Expect.throws(() => { validateDriverOutputPath("/tmp/dir/"); });
				Expect.throws(() => { validateDriverOutputPath("."); });
				Expect.throws(() => { validateDriverOutputPath("/"); });
				Expect.throws(() => { validateDriverOutputPath("../escape.png"); });
				Expect.throws(() => { validateDriverOutputPath("/tmp/../escape.png"); });
				MemoryRange<u8> nulPath = MemoryRange.allocate<u8>(4);
				nulPath[0] = 'a'; nulPath[1] = 0; nulPath[2] = 'b'; nulPath[3] = 'c';
				Expect.throws(() => { validateDriverOutputPath(string.fromBytes(nulPath, 4)); });
				string symPath = Path.join(td.root, "sym.png");
				File.symlink("/tmp", symPath);
				Expect.throws(() => { validateDriverOutputPath(symPath); });
				Expect.isNull(AutoQaHarness.serveIfDriverSockSet(ses));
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

        # Static @closes E0141 leak & double-close verification on UiDriver
        for body in (
            'UiDriver d = UiDriver.bind("/tmp/b_lk.sock", s); Console.print(d.isClosed);',
            'UiDriver d = UiDriver.bind("/tmp/b_db.sock", s); d.close(); d.close();',
        ):
            self._expect_diag("E0141", f'import Library.Testing.UI.UiDriver;\nimport Library.UI.Tree.Session;\nvoid main() {{ UiSession s = UiSession.headless(64, 64, 120.0); try {{ {body} }} finally {{ s.close(); }} }}\n')

    def test_driver_answers_mcp_and_cross_target_web_c11(self):
        lines = self._run("""import Library.Core.Concurrency.Task;
import Library.Geometry.Rect;
import Library.Commands.{Command, Commands, MCPServer};
import Library.Core.Collections.Handle;
import Library.Core.Data.JSON;
import Library.Net.UnixSocket;
import Library.Core.Time.Clock;
import Library.Testing.Expect;
import Library.Testing.TestRunner;
import Library.Testing.UI.UiDriver;
import Library.UI.{ControlCatalog, Inspection, PixelSurface, ThemeCatalog};
import Library.UI.View.View;

class Rpc2DriverTarget implements IUiDriverTarget {
	private Commands appCommands = Commands();
	public Handle<View> lastTargetHandle = Handle();
	public ThemeMode activeTheme = ThemeMode.Dark;
	public f64 activeScale = 2.0;
	public f64 lastSliderVal = 0.0;
	public i64 toggleCount = 0;
	public bool rejectToggle = false;
	public Rpc2DriverTarget() {
		self.appCommands.register(Command("core.echo", "Echo"), (args) => JSONValue.Object({"val": JSONValue.Int(42)}));
		self.appCommands.register(Command("core.nullop", "Null result"), (args) => JSONValue.Null);
		self.appCommands.register(Command("core.fails", "Fails"), (args) => {
			throw StateError("it broke");
			return JSONValue.Null;
		});
	}
	public Vector<UiInspectNode> inspectTree() {
		return [
			UiInspectNode(Handle(1), Handle(), "focused_btn", ControlKind.Button, "button", "OK", "", 0.0, false, true, true, true, Rect(0.0, 0.0, 80.0, 30.0), 0),
			UiInspectNode(Handle(2), Handle(), "editor_tf", ControlKind.TextField, "textfield", "", "", 0.0, false, true, true, false, Rect(0.0, 40.0, 160.0, 30.0), 0),
			UiInspectNode(Handle(3), Handle(), "main_vp", ControlKind.Viewport, "viewport", "", "", 0.0, false, true, true, false, Rect(0.0, 80.0, 200.0, 120.0), 0),
			UiInspectNode(Handle(4), Handle(), "vol_sl", ControlKind.Slider, "slider", "", "", 0.5, false, true, true, false, Rect(0.0, 210.0, 120.0, 24.0), 0),
			UiInspectNode(Handle(5), Handle(), "mute_sw", ControlKind.Switch, "switch", "", "", 0.0, false, true, true, false, Rect(0.0, 240.0, 44.0, 24.0), 0)
		];
	}
	public UiInspectNode? inspectNode(Handle<View> handle) { return null; }
	public bool dispatchEvent(UiSyntheticEvent evt) {
		switch (evt) {
			case UiSyntheticEvent.TextInput(t, _): self.lastTargetHandle = t; return true;
			case UiSyntheticEvent.Scroll(t, _, _): self.lastTargetHandle = t; return true;
			case UiSyntheticEvent.SetTheme(m): self.activeTheme = m; return true;
			case UiSyntheticEvent.SetScale(sc): self.activeScale = sc; return true;
			case UiSyntheticEvent.SetSlider(t, v, _): self.lastTargetHandle = t; self.lastSliderVal = v; return true;
			case UiSyntheticEvent.ToggleSwitch(t):
				if (!self.rejectToggle) { self.lastTargetHandle = t; self.toggleCount += 1; } return !self.rejectToggle;
			default: return false;
		}
	}
	public Commands commands { get => self.appCommands; }
	public void captureFrame(FrameBuffer into) { into.resize(1, 1); }
	public i64 viewRebuildCount { get => 0; }
	public Handle<View> pressedNode { get => Handle(); }
	public f64 displayRefreshHz { get => 120.0; }
	public f64 backingScale { get => self.activeScale; }
	public ThemeMode themeMode { get => self.activeTheme; }
}

Map<string, JSONValue> parseObj(string text) { return Expect.notNull(JSON.asObject(JSON.parse(text))); }

/// The driver's answer to a call of `tool`.
Map<string, JSONValue> answerOf(UiDriver drv, string tool, string arguments = "{}") {
	JSONValue parameters = JSONValue.Object({"name": JSONValue.Text(tool), "arguments": JSON.parse(arguments)});
	return parseObj(Expect.notNull(drv.answer(JSON.stringify(JSONValue.Object({"jsonrpc": JSONValue.Text("2.0"), "id": JSONValue.Int(1), "method": JSONValue.Text("tools/call"), "params": parameters})))));
}

/// What a tool answers, which its result has as text.
JSONValue called(UiDriver drv, string tool, string arguments = "{}") {
	Map<string, JSONValue> result = Expect.notNull(JSON.asObject(answerOf(drv, tool, arguments)["result"]));
	Expect.isTrue(JSON.asBool(result["isError"]) == false);
	return JSON.parse(Expect.notNull(JSON.asString(Expect.notNull(JSON.asObject(Expect.notNull(JSON.asArray(result["content"]))[0]))["text"])));
}

/// The number of the error that an answer has.
i64 refusalOf(Map<string, JSONValue> answer) {
	Expect.isFalse(answer.has("result"));
	return Expect.notNull(JSON.asInt(Expect.notNull(JSON.asObject(answer["error"]))["code"]));
}

bool testPollOnceRoundTrip(UiDriver drv, UnixStream cli) {
	VoidTask sender = spawn(() => { cli.sendLine("{\\"jsonrpc\\":\\"2.0\\",\\"id\\":15,\\"method\\":\\"tools/call\\",\\"params\\":{\\"name\\":\\"ping\\"}}"); });
	bool handled = false;
	for (i64 tries = 0; tries < 50 && !handled; tries += 1) {
		handled = drv.pollOnce(0);
		if (!handled) { Clock.sleepMillis(5); }
	}
	sender.join();
	string? reply = cli.recvLine(1024, 1000);
	if (!handled || reply == null) { return false; }
	Map<string, JSONValue>? res = JSON.asObject(Expect.notNull(parseObj(reply)["result"]));
	return res != null && JSON.asBool(Expect.notNull(JSON.asObject(res["structuredContent"]))["pong"]) == true;
}

void main() {
	Rpc2DriverTarget target = Rpc2DriverTarget();
	TestDir td = TestDir.create("rpc2_unwrap_");
	try {
		string sockPath = td.path("u.sock");
		UiDriver drv = UiDriver.bind(sockPath, target, null, null, null, 512);
		try {
			// The app's commands, one that fails, and one that isn't there
			Expect.equal(Expect.notNull(JSON.asInt(Expect.notNull(JSON.asObject(called(drv, "core.echo")))["val"])), 42);
			Expect.isTrue(JSON.isNull(called(drv, "core.nullop")));
			Map<string, JSONValue> broke = Expect.notNull(JSON.asObject(answerOf(drv, "core.fails")["result"]));
			Expect.isTrue(JSON.asBool(broke["isError"]) == true && JSON.stringify(Expect.notNull(broke["content"])).contains("it broke"));
			Expect.equal(refusalOf(answerOf(drv, "core.missing")), i64(RpcError.InvalidArguments));
			string tools = Expect.notNull(drv.answer("{\\"jsonrpc\\":\\"2.0\\",\\"id\\":4,\\"method\\":\\"tools/list\\"}"));
			Expect.isTrue(tools.contains("core.echo") && tools.contains("toggleSwitch") && tools.contains("undo"));
			// A focused Button must not steal the default node of an input
			called(drv, "textInput", "{\\"text\\":\\"hi\\"}");
			Expect.equal(target.lastTargetHandle, Handle<View>(2));
			called(drv, "scroll", "{\\"deltaY\\":12}");
			Expect.equal(target.lastTargetHandle, Handle<View>(3));
			called(drv, "setTheme", "{\\"mode\\":\\"high_contrast\\"}");
			Expect.equal(target.activeTheme, ThemeMode.HighContrast);
			called(drv, "setScale", "{\\"scale\\":1.5}");
			Expect.near(target.activeScale, 1.5, 1e-6);
			called(drv, "setSlider", "{\\"value\\":0.75}");
			Expect.isTrue(target.lastTargetHandle == Handle<View>(4) && Math.absFloat(target.lastSliderVal - 0.75) < 1e-6);
			Map<string, JSONValue> togOk = Expect.notNull(JSON.asObject(called(drv, "toggleSwitch", "{\\"checked\\":true}")));
			Expect.isTrue(target.lastTargetHandle == Handle<View>(5) && target.toggleCount == 1 && JSON.asBool(togOk["checked"]) == true);
			target.rejectToggle = true;
			Map<string, JSONValue> togFail = Expect.notNull(JSON.asObject(called(drv, "toggleSwitch", "{\\"checked\\":true}")));
			Expect.isTrue(JSON.asBool(togFail["dispatched"]) == false && !togFail.has("checked"));
			target.rejectToggle = false;
			// Several inputs in one call, by the short names of a journey too
			Map<string, JSONValue> both = Expect.notNull(JSON.asObject(called(drv, "events", "{\\"events\\":[{\\"type\\":\\"theme\\",\\"mode\\":\\"dark\\"},{\\"type\\":\\"setScale\\",\\"scale\\":2}]}")));
			Expect.isTrue(JSON.asInt(both["dispatched"]) == 2 && target.activeTheme == ThemeMode.Dark && target.activeScale == 2.0);
			Expect.equal(refusalOf(answerOf(drv, "events", "{\\"events\\":[{\\"type\\":\\"inspect\\"}]}")), i64(RpcError.InvalidArguments));
			Expect.equal(refusalOf(answerOf(drv, "setTheme", "{\\"mode\\":\\"sepia\\"}")), i64(RpcError.InvalidArguments));
			// Malformed RPC requests, bounds checks, and pollOnce(0) fragmented-line read timeout floor (>=500ms, never 1ms)
			Expect.equal(refusalOf(parseObj(Expect.notNull(drv.answer("{broken")))), i64(RpcError.Parse));
			Expect.equal(refusalOf(answerOf(drv, "resize", "{\\"width\\":9000,\\"height\\":200}")), i64(RpcError.InvalidArguments));
			Expect.equal(refusalOf(answerOf(drv, "textInput", "{\\"text\\":\\"" + "x".repeat(600) + "\\"}")), i64(RpcError.InvalidRequest));
			Expect.isFalse(drv.pollOnce(0));
			UnixStream cli = UnixStream.connect(sockPath);
			try { Expect.isTrue(testPollOnceRoundTrip(drv, cli)); } finally { cli.close(); }
			Console.print(true);
		} finally { drv.close(); }
	} finally { td.close(); }
}
""")
        self.assertEqual(lines, ["true"])

        # Cross-target ISO C11 -pedantic-errors verification of Library.Testing.UI on target=web
        cross_pkg = self._pkg("""import Library.Testing.Expect;
import Library.Core.Collections.Handle;
import Library.Testing.UI.AutoQaHarness;
import Library.Testing.UI.UiDriver;
import Library.UI.ControlCatalog;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.View.View;

void main() {
	UiSession ses = UiSession.headless(160, 120, 120.0, ThemeMode.Light);
	try {
		Handle<View> w = ses.host.createNode(ControlKind.Window, "w");
		Handle<View> b = ses.host.createNode(ControlKind.Button, "b");
		ses.tree.setTitle(b, "OK");
		ses.tree.setPreferredSize(b, 64.0, 28.0);
		ses.host.appendChild(w, b); ses.host.onClick(b, (Handle<View> clicked) => {});
		ses.sync();
		AutoQaReport r = AutoQaHarness.runHeadlessSuite(ses, 120.0, 90.0, 240.0, 180.0, 3, 11, 20);
		Expect.isTrue(r.passed && r.viewRebuildCount == 0);
		Expect.isFalse(UiDriver.isBackgroundMode());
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
        comp = subprocess.run([cc, "-std=c11", "-pedantic-errors", *res_web.outputs, "-o", str(exe)], capture_output=True, text=True)
        self.assertEqual(comp.returncode, 0, comp.stderr)
        oracle = subprocess.run([str(exe)], check=True, capture_output=True, text=True, timeout=20)
        self.assertEqual(oracle.stdout.strip(), "testing-ui-cross-ok")

    def test_live_e2e_btrc_drive_binary_cli_roi_filmstrip_run_and_mcp(self):
        # 1. Build pure-btrc `tools/btrc-drive` binary from an isolated copy so repo tree stays build/-free
        drive_copy = Path(self._tmp.name) / "btrc_drive_copy"
        if drive_copy.exists():
            shutil.rmtree(drive_copy)
        shutil.copytree(BTRC_DRIVE_PKG, drive_copy)
        drive_res = build(drive_copy, self._store, jobs=4)
        self.assertEqual(drive_res.diagnostics, [], f"btrc-drive build failed: {drive_res.diagnostics}")
        drive_bin = drive_res.executable

        # Verify Library.Commands.CommandLine help, subcommand help, and strict rejections before socket connect
        help_res = subprocess.run([drive_bin, "help"], capture_output=True, text=True, timeout=15)
        self.assertEqual(help_res.returncode, 0, help_res.stderr)
        self.assertIn("btrc-drive", help_res.stdout)
        self.assertIn("filmstrip", help_res.stdout)
        self.assertIn("events", help_res.stdout)
        self.assertIn("run", help_res.stdout)
        for bad_args in (
            ["--sock", "/nonexistent/unused.sock", "no_such_cmd"],
            ["diff", "a.png", "b.png", "--min-changed"],
            ["diff", "a.png", "b.png", "--min-changed", "-1"],
            ["diff", "a.png", "b.png", "--roi", "1,2,3"],
            ["filmstrip", "out.png", "a.png", "--cols"],
            ["filmstrip", "out.png", "--bogus", "a.png"],
        ):
            r = subprocess.run([drive_bin, *bad_args], capture_output=True, text=True, timeout=15)
            self.assertEqual(r.returncode, 2, f"expected rc=2 for {bad_args}: {r.stdout}")

        # 2. Build a real new Library.UI app hosting UiDriver over Library.Net.UnixSocket
        app_pkg = self._pkg("""import Library.Commands.{Command, Commands, Parameter};
import Library.Core.Collections.Handle;
import Library.Core.Data.JSON;
import Library.Image.Color;
import Library.Testing.Goals;
import Library.Testing.UiTelemetry;
import Library.Testing.UI.AutoQaHarness;
import Library.UI.ControlCatalog;
import Library.UI.View.View;
import Library.UI.Virtual.ViewportMode;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.Session;
import Library.UI.Tree.ViewTree;

class AppState {
	public bool accentOn = false;
	public i64 clicks = 0;
	public AppState() {}
}

i32 main(Vector<string> args) {
	UiSession ses = UiSession.headless(480, 320, 120.0, ThemeMode.Dark);
	try {
		AppState st = AppState();
		ViewTree tree = ses.tree;
		ControlHost host = ses.host;
		Handle<View> win = host.createNode(ControlKind.Window, "root_win");
		tree.setPaddingUniform(win, 10.0);
		tree.setGap(win, 10.0);
		Handle<View> bar = host.createNode(ControlKind.Toolbar, "top_toolbar");
		tree.setHorizontal(bar, true);
		tree.setPreferredSize(bar, 0.0, 44.0);
		tree.setPaddingUniform(bar, 6.0);
		tree.setGap(bar, 8.0);
		Handle<View> btn = host.createNode(ControlKind.Button, "accent_btn");
		tree.setTitle(btn, "Accent Off");
		tree.setPreferredSize(btn, 120.0, 30.0);
		Handle<View> tf = host.createNode(ControlKind.TextField, "note_field");
		tree.setText(tf, "ready");
		tree.setPreferredSize(tf, 140.0, 28.0); tree.setAriaLabel(tf, "Note");
		Handle<View> sl = host.createNode(ControlKind.Slider, "gain_slider");
		tree.setPreferredSize(sl, 90.0, 26.0); tree.setAriaLabel(sl, "Gain");
		Handle<View> sw = host.createNode(ControlKind.Switch, "mute_switch");
		tree.setPreferredSize(sw, 44.0, 26.0); tree.setAriaLabel(sw, "Mute");
		Handle<View> vp = host.createNode(ControlKind.Viewport, "main_viewport");
		tree.setViewportMode(vp, ViewportMode.ScrollY);
		tree.setFlexGrow(vp, 1.0);
		Handle<View> stage = host.createNode(ControlKind.Surface, "stage_panel");
		tree.setFlexGrow(stage, 1.0);
		tree.setBackground(stage, Color.hex(0x1E2430FF));
		host.appendChild(bar, btn);
		host.appendChild(bar, tf);
		host.appendChild(bar, sl);
		host.appendChild(bar, sw);
		host.appendChild(vp, stage);
		host.appendChild(win, bar);
		host.appendChild(win, vp);

		Function<void(bool)> applyAccent = (bool on) => {
			st.accentOn = on;
			tree.setBackground(stage, on ? Color.hex(0xD84830FF) : Color.hex(0x1E2430FF));
			tree.setTitle(btn, on ? "Accent On" : "Accent Off");
			host.syncFrame(host.viewportWidth > 0.0 ? host.viewportWidth : 480.0, host.viewportHeight > 0.0 ? host.viewportHeight : 320.0);
		};
		host.onClick(btn, (Handle<View> h) => {
			st.clicks += 1;
			applyAccent(!st.accentOn);
		});

		Command accent = Command("app.set_accent", "Set Accent", "Toggle stage accent fill", "Primary+T", "View/Accent", [
			CommandParameter("active", ParameterKind.Flag, false, "Enable accent")
		]);
		ses.commands.register(accent, (args) => {
			bool prev = st.accentOn;
			bool next = args.flag("active", !prev);
			applyAccent(next);
			args.commands.record(() => { applyAccent(prev); }, () => { applyAccent(next); });
			return JSONValue.Object({"active": JSONValue.Bool(next), "clicks": JSONValue.Int(st.clicks)});
		});

		ses.sync();
		UiTelemetry tel = UiTelemetry(120.0);
		tel.recordFrame(100000, 100000, 100000, 100000, 100000, 100000, 0);
		GoalRegistry goals = GoalRegistry()
			.addMilestone(MilestoneSpec("e2e", "E2E Quality", 1))
			.addGoal(GoalSpec("zero_rebuilds", "Zero Rebuilds", "perf", "view_rebuilds", GoalComparator.Equal, 0.0, "count", "audit", "e2e", 1));

		AutoQaHarness.serveIfDriverSockSet(ses, tel, null, goals, 10);
		return 0;
	} finally {
		ses.close();
	}
}
""")
        app_res = build(app_pkg, self._store, jobs=4)
        self.assertEqual(app_res.diagnostics, [], f"sample app build failed: {app_res.diagnostics}")

        # 3. Launch sample UI app with BTRC_GUI_BACKGROUND=1 over AF_UNIX and exercise every CLI/CUJ/MCP surface
        with tempfile.TemporaryDirectory(prefix="bdrv_") as td_raw:
            td = Path(td_raw)
            sock, before_png, after_png, undone_png = td / "ui.sock", td / "before.png", td / "after.png", td / "undone.png"
            crop_png, strip_png, cuj_strip_png, cuj_json = td / "crop.png", td / "strip.png", td / "cuj_strip.png", td / "journey.json"
            bg_env = {**os.environ, "BTRC_GUI_BACKGROUND": "1"}
            proc = subprocess.Popen([app_res.executable], env={**bg_env, "BTRC_DRIVER_SOCK": str(sock)}, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

            def drive(*cli_args: str, expect_rc: int = 0) -> subprocess.CompletedProcess[str]:
                res = subprocess.run([drive_bin, "--sock", str(sock), "--timeout", "5000", *cli_args], capture_output=True, text=True, timeout=20, env=bg_env)
                self.assertEqual(res.returncode, expect_rc, f"btrc-drive {cli_args} rc={res.returncode}\nstdout={res.stdout}\nstderr={res.stderr}")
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

                pong = json.loads(drive("ping").stdout)
                self.assertTrue(pong["pong"] and pong["background"] and pong["display_refresh_hz"] == 120.0)
                # Verify pollOnce read-timeout floor (>=500ms) survives a 40ms fragmented JSON-RPC line on a 10ms poll loop
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as raw_cli:
                    raw_cli.settimeout(5.0); raw_cli.connect(str(sock))
                    raw_cli.sendall(b'{"jsonrpc":"2.0","id":99,'); time.sleep(0.04); raw_cli.sendall(b'"method":"tools/call","params":{"name":"ping"}}\n')
                    self.assertTrue(json.loads(raw_cli.recv(4096).decode("utf-8"))["result"]["structuredContent"]["pong"])
                self.assertIn("stage_panel", {n["tag"] for n in json.loads(drive("inspect").stdout)["nodes"]})
                # screenshot before -> command -> screenshot after -> diff full + diff --roi -> undo
                s_before = json.loads(drive("screenshot", str(before_png)).stdout)
                self.assertEqual((s_before["width"], s_before["height"]), (480, 320))
                self.assertTrue(json.loads(drive("command", "app.set_accent", '{"active":true}').stdout)["active"])
                s_after = json.loads(drive("screenshot", str(after_png)).stdout)
                self.assertNotEqual(s_before["sha256"], s_after["sha256"])
                self.assertGreater(json.loads(drive("diff", str(before_png), str(after_png), "--min-changed", "1").stdout)["changed_pixels"], 0)
                diff_roi_quiet = json.loads(drive("diff", str(before_png), str(after_png), "--roi", "0,0,8,8", "--max-changed", "0").stdout)
                self.assertEqual((diff_roi_quiet["changed_pixels"], diff_roi_quiet["total_pixels"]), (0, 64))
                self.assertGreater(json.loads(drive("diff", str(before_png), str(after_png), "--roi", "100,120,40,40", "--min-changed", "100").stdout)["changed_pixels"], 100)
                drive("diff", str(before_png), str(after_png), "--max-changed", "0", expect_rc=1)
                self.assertTrue(json.loads(drive("undo").stdout))
                self.assertEqual(s_before["sha256"], json.loads(drive("screenshot", str(undone_png)).stdout)["sha256"])
                # events, click, text (`-- --help`), drag, scroll (+/-), set-theme/scale/slider/toggle-switch, resize, key, crop2x, filmstrip
                self.assertEqual(json.loads(drive("events", '[{"type":"click","tag":"accent_btn"},{"type":"text","tag":"note_field","text":"via-events"}]').stdout)["dispatched"], 2)
                self.assertTrue(json.loads(drive("text", "--tag", "note_field", "--", "--help").stdout)["dispatched"])
                self.assertEqual(json.loads(drive("inspect", "--tag", "note_field").stdout)["node"]["text"], "--help")
                self.assertTrue(json.loads(drive("drag", "300", "32", "340", "32", "4").stdout)["dispatched"])
                self.assertTrue(json.loads(drive("scroll", "--tag", "main_viewport", "40").stdout)["dispatched"])
                self.assertTrue(json.loads(drive("scroll", "--tag", "main_viewport", "-120").stdout)["dispatched"])
                self.assertEqual(json.loads(drive("set-theme", "light").stdout)["mode"], "light")
                self.assertEqual(json.loads(drive("set-theme", "dark").stdout)["mode"], "dark")
                self.assertEqual(json.loads(drive("set-scale", "2").stdout)["backing_scale"], 2.0)
                self.assertEqual(json.loads(drive("set-scale", "1").stdout)["backing_scale"], 1.0)
                self.assertTrue(json.loads(drive("set-slider", "--tag", "gain_slider", "0.75").stdout)["dispatched"])
                self.assertAlmostEqual(json.loads(drive("inspect", "--tag", "gain_slider").stdout)["node"]["value"], 0.75)
                sw1 = json.loads(drive("toggle-switch", "--tag", "mute_switch", "--checked", "true").stdout)
                sw2 = json.loads(drive("toggle-switch", "--tag", "mute_switch", "--checked", "true").stdout)
                self.assertTrue(sw1["checked"] and sw1["toggled"] and sw2["checked"] and not sw2["toggled"])
                resz = json.loads(drive("resize", "640", "400").stdout)
                self.assertTrue(resz["dispatched"] and resz["view_rebuilds"] == 0)
                self.assertTrue(json.loads(drive("redo").stdout) and json.loads(drive("key", "Primary+Z").stdout)["dispatched"])
                crop_out = json.loads(drive("crop2x", str(after_png), "0", "0", "40", "30", str(crop_png)).stdout)
                self.assertEqual((crop_out["width"], crop_out["height"]), (80, 60))
                eq_dir = td / "k=v"
                eq_dir.mkdir()
                eq_png = eq_dir / "shot.png"
                shutil.copyfile(before_png, eq_png)
                self.assertEqual(json.loads(drive("filmstrip", str(strip_png), f"before={before_png}", str(eq_png), "--cols", "2", "--thumb-w", "120", "--thumb-h", "80").stdout)["frames"], 2)
                self.assertTrue((seen := json.loads(drive("telemetry").stdout))["attached"] and seen["thread_allocs"] > 0 and "heap_allocs" not in seen["process"] and json.loads(drive("audit").stdout)["passed"] and json.loads(drive("goals").stdout)["report"]["all_passed"])

                # CUJ script: diff ROI + filmstrip + audit/goals assertions (assertPassed & maxViolations)
                cuj_json.write_text(json.dumps({"name": "roi_and_filmstrip_cuj", "steps": [
                    {"op": "ping"},
                    {"op": "diff", "before": str(before_png), "after": str(after_png), "roi": {"x": 100, "y": 120, "width": 40, "height": 40}, "minChanged": 100},
                    {"op": "filmstrip", "out": str(cuj_strip_png), "frames": [{"label": "a", "path": str(before_png)}, {"label": "b", "path": str(after_png)}], "cols": 2, "thumbW": 100, "thumbH": 70},
                ]}))
                cuj_out = json.loads(drive("cuj", str(cuj_json)).stdout)
                self.assertTrue(cuj_out["passed"] and cuj_out["steps"] == 3 and cuj_strip_png.exists())
                bad_cuj = td / "fail_audit.json"
                bad_cuj.write_text(json.dumps({"name": "fail_audit", "steps": [{"op": "resize", "width": 140, "height": 120}, {"op": "audit", "assertPassed": True}, {"op": "resize", "width": 640, "height": 400}]}))
                bad_out = json.loads(drive("cuj", str(bad_cuj), expect_rc=1).stdout)
                self.assertTrue((not bad_out["passed"]) and bad_out["failed_steps"] == 1)
                soft_cuj = td / "soft_audit.json"
                soft_cuj.write_text(json.dumps({"name": "soft_audit", "steps": [{"op": "resize", "width": 140, "height": 120}, {"op": "audit", "assertPassed": False}, {"op": "resize", "width": 640, "height": 400}, {"op": "goals", "assertPassed": True}]}))
                self.assertTrue(json.loads(drive("cuj", str(soft_cuj)).stdout)["passed"])
                fail_diff_cuj = td / "fail_diff.json"
                fail_diff_cuj.write_text(json.dumps({"name": "fail_diff", "steps": [
                    {"op": "diff", "before": str(before_png), "after": str(after_png), "maxChanged": 0},
                    {"op": "diff", "before": str(before_png), "after": str(after_png), "minChanged": 999999},
                ]}))
                fail_diff_out = json.loads(drive("cuj", str(fail_diff_cuj), expect_rc=1).stdout)
                self.assertFalse(fail_diff_out["passed"])
                self.assertEqual(fail_diff_out["failed_steps"], 2)
                self.assertFalse(fail_diff_out["results"][0]["step_passed"])
                self.assertIn("maxChanged", fail_diff_out["results"][0]["assertion_error"])
                self.assertFalse(fail_diff_out["results"][1]["step_passed"])
                self.assertIn("minChanged", fail_diff_out["results"][1]["assertion_error"])

                # stdio MCP bridge (Content-Length + NDJSON) + full UiDriver tool catalog
                mcp_in = b"".join([
                    _frame_mcp({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
                    _frame_mcp({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                    _frame_mcp({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
                    _frame_mcp({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "app.set_accent", "arguments": {"active": True}}}),
                    _frame_mcp({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "setTheme", "arguments": {"mode": "light"}}}),
                    _frame_mcp({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "setScale", "arguments": {"scale": 1.0}}}),
                    _frame_mcp({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "inspect", "arguments": {"tag": "stage_panel"}}}),
                    _frame_mcp({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "telemetry", "arguments": {}}}),
                    _frame_mcp({"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "layoutAudit", "arguments": {}}}),
                    b"Content-Length: 2\r\n\r\n\xff\xfe",  # no UTF-8: an error, and the next message is read
                    _frame_mcp({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "undo", "arguments": {}}}),
                ])
                mcp_cl = subprocess.run([drive_bin, "--sock", str(sock), "mcp"], input=mcp_in, capture_output=True, timeout=20, env=bg_env)
                self.assertEqual(mcp_cl.returncode, 0, mcp_cl.stderr)
                cl_msgs = _parse_framed_mcp(mcp_cl.stdout)
                self.assertEqual([m["id"] for m in cl_msgs], [1, 2, 3, 4, 5, 6, 7, 8, None, 9])
                self.assertEqual(cl_msgs.pop(8)["error"]["code"], -32700)
                expected_tools = {
                    "app.set_accent",
                    "inspect", "screenshot", "click", "drag", "textInput", "keyPress", "resize", "scroll",
                    "layoutAudit", "telemetry", "goals", "undo", "redo",
                    "setTheme", "setScale", "setSlider", "toggleSwitch",
                }
                self.assertTrue(expected_tools <= {t["name"] for t in cl_msgs[1]["result"]["tools"]})
                found = [m["result"].get("structuredContent") for m in cl_msgs]
                self.assertTrue(found[2]["active"] and found[3]["mode"] == "light" and found[4]["backing_scale"] == 1.0)
                self.assertEqual(found[5]["node"]["tag"], "stage_panel")
                self.assertTrue(found[6]["attached"])
                self.assertTrue(found[7]["passed"])
                self.assertTrue(found[8]["result"])
                for bad_conn in (("ping", "extra"), ("inspect", "--handle", "9223372036854775808"), ("drag", "0", "0", "10", "10", "999")):
                    drive(*bad_conn, expect_rc=2)

                # Mock driver: (a) response missing 'result' fails MCPBridge (-32603); (b) failing goals fails CUJ (passed=False, rc=1)
                for mname, reply, run_fn in (
                    ("mock_no_res.sock", b'{"jsonrpc":"2.0","id":1}\n', lambda ms: self.assertEqual(json.loads(subprocess.run([drive_bin, "--sock", str(ms), "mcp"], input='{"jsonrpc":"2.0","id":9,"method":"tools/call","params":{"name":"x","arguments":{}}}\n', capture_output=True, text=True, timeout=15).stdout.strip())["error"]["code"], -32603)),
                    ("mock_fail_g.sock", json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"isError": False, "content": [{"type": "text", "text": json.dumps({"attached": True, "report": {"all_passed": False, "failed_goals": 1, "pending_goals": 0}})}]}}).encode() + b"\n", lambda ms: self.assertFalse(json.loads(subprocess.run([drive_bin, "--sock", str(ms), "cuj", str(td / "fail_goals.json")], capture_output=True, text=True, timeout=15).stdout)["passed"])),
                ):
                    if mname == "mock_fail_g.sock":
                        (td / "fail_goals.json").write_text(json.dumps({"name": "fg", "steps": [{"op": "goals", "assertPassed": True}]}))
                    msock = td / mname
                    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    srv.bind(str(msock)); srv.listen(1); srv.settimeout(5.0)
                    def _serve(s=srv, rep=reply):
                        try:
                            conn, _ = s.accept()
                            with conn:
                                conn.recv(4096); conn.sendall(rep)
                        finally:
                            s.close()
                    th = threading.Thread(target=_serve, daemon=True); th.start()
                    try:
                        run_fn(msock)
                    finally:
                        th.join(timeout=5)

                # Clean quit
                self.assertTrue(json.loads(drive("quit").stdout)["quitting"])
                out, err = proc.communicate(timeout=10)
                self.assertEqual(proc.returncode, 0, f"app exit={proc.returncode}\n{out}\n{err}")
                self.assertFalse(sock.exists())
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try: proc.wait(timeout=5)
                    except subprocess.TimeoutExpired: proc.kill(); proc.wait(timeout=5)

            # 4. Managed `btrc-drive run --cuj <script.json> <appBin>` launch, stale --sock rejection & clean teardown
            stale_sock = td / "stale.sock"
            stale_sock.write_text("stale")
            stale_res = subprocess.run([drive_bin, "--sock", str(stale_sock), "run", app_res.executable], capture_output=True, text=True, timeout=15, env=bg_env)
            self.assertEqual(stale_res.returncode, 1)
            self.assertIn("already exists", stale_res.stderr)
            run_cuj = td / "managed_run.json"
            run_cuj.write_text(json.dumps({"name": "managed", "steps": [{"op": "ping"}, {"op": "audit"}]}))
            run_out = subprocess.run([drive_bin, "--timeout", "5000", "run", "--cuj", str(run_cuj), app_res.executable], capture_output=True, text=True, timeout=25, env=bg_env)
            self.assertEqual(run_out.returncode, 0, f"run failed:\nstdout={run_out.stdout}\nstderr={run_out.stderr}")
            run_json = json.loads(run_out.stdout)
            self.assertTrue(run_json["passed"] and run_json["steps"] == 2)

        self.assertFalse((BTRC_DRIVE_PKG / "build").exists(), "tools/btrc-drive left build/ behind")
        self.assertFalse((ROOT / "stdlib" / "Testing" / "UI" / "build").exists(), "stdlib/Testing/UI left build/ behind")


if __name__ == "__main__":
    unittest.main()
