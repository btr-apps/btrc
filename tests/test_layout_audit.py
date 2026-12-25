"""Pictures that differ and layouts with faults: what `ImageDiff` and `LayoutAudit` of `Library.Testing.UI` say about them.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_layout_audit.py
"""

from __future__ import annotations

import unittest

from test_testing_tools import UI, Programs


class Pictures(Programs):
    def test_image_diff(self):
        lines = self.lines("""import Library.Core.Data.JSON;
import Library.Geometry.Rect;
import Library.Image.{Color, Image, PNGCodec};
import Library.Testing.Expect;
import Library.Testing.UI.ImageDiff;
import Library.UI.FrameBuffer;

void main() {
	Image fA = Image.allocate(8, 8).forDisplay(2.0);
	Image fB = Image.allocate(8, 8).forDisplay(2.0);
	fA.fill(Color.hex(0x285078FF));
	fB.fill(Color.hex(0x285078FF));

	// 1. PNG round-trip
	MemoryRange<u8> pngA = PNGCodec.encode(fA);
	MemoryRange<u8> pngB0 = PNGCodec.encode(fB);
	ImageDiffResult same = ImageDiff.compare(PNGCodec.decode(pngA), PNGCodec.decode(pngB0));
	Expect.equal(same.changedPixels, 0);
	Expect.equal(same.totalPixels, 64);
	Expect.equal(same.beforeSha256.length, 64);
	Expect.equal(same.beforeSha256, same.afterSha256);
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
	Image decoded = PNGCodec.decode(PNGCodec.encode(sheet));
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
""", UI)
        self.assertEqual(lines, ["true"] * 3)


class Layouts(Programs):
    def test_layout_audit_parent_handle_z_layers_text_overflow_and_wcag(self):
        lines = self.lines("""import Library.Core.Data.JSON;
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
import Library.UI.Layout.LayoutAlign;
import Library.UI.Tree.Session;
import Library.UI.View.UI;
import Library.UI.View.View;

void main() {
	// 1. Live UISession with hidden child (proving parentHandle fixes pre-order stack corruption!) + layers
	UISession ses = UISession.headless(640, 400, 120.0, ThemeMode.Dark);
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
		View hudPanel = UI.surface(UI.label("Live 120Hz").id("hud_lbl"), MaterialKind.HUD).size(220, 36).align(LayoutAlign.End);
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
	Vector<UIInspectNode> defective = [
		UIInspectNode(Handle(1), Handle(), "win", ControlKind.Window, "window", "App", "", 0.0, false, true, true, false, Rect(0.0, 0.0, 200.0, 200.0), 8, 13.0, goodFg, darkBg, 0),
		UIInspectNode(Handle(2), Handle(1), "huge_bar", ControlKind.Toolbar, "toolbar", "", "", 0.0, false, true, true, false, Rect(0.0, 0.0, 200.0, 160.0), 0, 13.0, goodFg, darkBg, 0),
		UIInspectNode(Handle(3), Handle(1), "btn_a", ControlKind.Button, "button", "Apply", "", 0.0, false, true, true, false, Rect(10.0, 10.0, 60.0, 30.0), 0, 13.0, goodFg, darkBg, 0),
		UIInspectNode(Handle(4), Handle(1), "btn_b", ControlKind.Button, "button", "Cancel", "", 0.0, false, true, true, false, Rect(40.0, 20.0, 60.0, 30.0), 0, 13.0, goodFg, darkBg, 0),
		UIInspectNode(Handle(5), Handle(1), "tiny_btn", ControlKind.Button, "button", "X", "", 0.0, false, true, true, false, Rect(120.0, 10.0, 14.0, 14.0), 0, 13.0, goodFg, darkBg, 0),
		UIInspectNode(Handle(6), Handle(1), "zero_btn", ControlKind.Button, "button", "Zero", "", 0.0, false, true, true, false, Rect(150.0, 10.0, 0.0, 0.0), 0, 13.0, goodFg, darkBg, 0),
		UIInspectNode(Handle(7), Handle(1), "zero_lbl", ControlKind.Label, "text", "", "Empty", 0.0, false, true, true, false, Rect(150.0, 40.0, 0.0, 0.0), 0, 13.0, goodFg, darkBg, 0),
		UIInspectNode(Handle(8), Handle(1), "overflow_lbl", ControlKind.Label, "text", "", "Extremely long label exceeding narrow width", 0.0, false, true, true, false, Rect(10.0, 170.0, 40.0, 22.0), 0, 14.0, badLowContrastFg, darkBg, 0),
		UIInspectNode(Handle(9), Handle(1), "clip_lbl", ControlKind.Label, "text", "Title...", "clean", 0.0, false, true, true, false, Rect(180.0, 170.0, 60.0, 20.0), 0, 13.0, goodFg, darkBg, 0),
		// Popover overlay child positioned beyond viewport must NOT trigger viewport_clip
		UIInspectNode(Handle(10), Handle(1), "pop", ControlKind.Popover, "dialog", "", "", 0.0, false, true, true, false, Rect(180.0, 180.0, 80.0, 40.0), 1, 13.0, goodFg, darkBg, 20),
		UIInspectNode(Handle(11), Handle(10), "pop_lbl", ControlKind.Label, "text", "", "Tip", 0.0, false, true, true, false, Rect(184.0, 184.0, 60.0, 24.0), 0, 13.0, goodFg, darkBg, 0)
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
	Vector<UIInspectNode> hcNodes = [
		UIInspectNode(Handle(1), Handle(), "hc_lbl", ControlKind.Label, "text", "", "AA", 0.0, false, true, true, false, Rect(10.0, 10.0, 80.0, 24.0), 0, 13.0, aaOnlyFg, blackBg, 0)
	];
	Expect.isTrue(LayoutAudit.auditNodes(hcNodes, 200.0, 200.0, 24.0, 0.65, ThemeMode.Dark).passed);
	Expect.isFalse(LayoutAudit.auditNodes(hcNodes, 200.0, 200.0, 24.0, 0.65, ThemeMode.HighContrast).passed);

	// Descendants of clipping ControlKind.Viewport are exempt from viewport_clip (overscan/scrolled cells), while an overflowing Viewport itself is still caught.
	Vector<UIInspectNode> vpScrolled = [
		UIInspectNode(Handle(1), Handle(), "win", ControlKind.Window, "window", "App", "", 0.0, false, true, true, false, Rect(0.0, 0.0, 200.0, 200.0), 1, 13.0, goodFg, darkBg, 0),
		UIInspectNode(Handle(2), Handle(1), "list_vp", ControlKind.Viewport, "viewport", "", "", 0.0, false, true, true, false, Rect(0.0, 0.0, 200.0, 200.0), 2, 13.0, goodFg, darkBg, 0),
		UIInspectNode(Handle(3), Handle(2), "overscan_top", ControlKind.Grid, "group", "", "", 0.0, false, true, true, false, Rect(0.0, -24.0, 200.0, 32.0), 1, 13.0, goodFg, darkBg, 0),
		UIInspectNode(Handle(4), Handle(3), "overscan_lbl", ControlKind.Label, "text", "", "Row 0", 0.0, false, true, true, false, Rect(4.0, -20.0, 120.0, 24.0), 0, 13.0, goodFg, darkBg, 0),
		UIInspectNode(Handle(5), Handle(2), "overscan_bot", ControlKind.Label, "text", "", "Row 9", 0.0, false, true, true, false, Rect(4.0, 190.0, 120.0, 24.0), 0, 13.0, goodFg, darkBg, 0)
	];
	LayoutAuditReport vpClean = LayoutAudit.auditNodes(vpScrolled, 200.0, 200.0, 24.0, 0.65, ThemeMode.Dark);
	Expect.isTrue(vpClean.passed && vpClean.violations.isEmpty);
	Vector<UIInspectNode> vpBadSelf = [
		UIInspectNode(Handle(1), Handle(), "win", ControlKind.Window, "window", "App", "", 0.0, false, true, true, false, Rect(0.0, 0.0, 200.0, 200.0), 1, 13.0, goodFg, darkBg, 0),
		UIInspectNode(Handle(2), Handle(1), "bad_vp", ControlKind.Viewport, "viewport", "", "", 0.0, false, true, true, false, Rect(180.0, 0.0, 60.0, 200.0), 0, 13.0, goodFg, darkBg, 0)
	];
	LayoutAuditReport vpSelfRep = LayoutAudit.auditNodes(vpBadSelf, 200.0, 200.0, 24.0, 0.65, ThemeMode.Dark);
	Expect.isTrue(!vpSelfRep.passed && vpSelfRep.violations.length == 1 && vpSelfRep.violations[0].code == "viewport_clip");
	Console.print(true);
}
""", UI)
        self.assertEqual(lines, ["true", "true"])


if __name__ == "__main__":
    unittest.main()
