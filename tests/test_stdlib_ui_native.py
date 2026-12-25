"""End-to-end tests for Wave S2C native macOS AppKit UI, OS Services, and `Image` blitting.

Verifies `Image` blitting, the pictures of recycled items,
`Inspector` picker, `ControlHost` handlers, live macOS `AppKitBackend`, OS services (`Clipboard`,
`Menu`, `FilePicker`, `TrayItem`), `E0141` `@closes`, cross-target `windows`/`web`, and zero shims.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from native_macos import live_macos, live_session  # noqa: E402
from tests import real_headers  # noqa: E402
from manifests import manifest  # noqa: E402

UI_STDLIB = ROOT / "stdlib" / "UI"
UI_DEPS = ("Library.Core", "Library.Commands", "Library.Geometry", "Library.System", "Library.Image", "Library.UI")


class TestStdlibUiNative(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._shared_td = tempfile.TemporaryDirectory(prefix="btrc-ui-native-store-")
        cls._store = Path(cls._shared_td.name) / "store"

    @classmethod
    def tearDownClass(cls) -> None:
        cls._shared_td.cleanup()

    def _build_prog(self, code: str, target: str = "", check_only: bool = False):
        td = tempfile.TemporaryDirectory(prefix="btrc-ui-native-")
        root = Path(td.name)
        pkg = root / "UiNativeApp"
        pkg.mkdir()
        (pkg / "btrc.toml").write_text(manifest("UiNativeApp", *UI_DEPS))
        (pkg / "Main.btrc").write_text(code)
        kw: dict[str, object] = {"jobs": 4, "check_only": check_only}
        if target:
            kw["target"] = target
        return td, build(pkg, self._store, **kw)

    def _run_prog(self, code: str, env_extra: dict[str, str] | None = None) -> list[str]:
        td, res = self._build_prog(code)
        try:
            if res.diagnostics:
                raise AssertionError("\n".join(res.diagnostics))
            env = {**os.environ, "BTRC_GUI_BACKGROUND": "1", **(env_extra or {})}
            proc = subprocess.run([res.executable], capture_output=True, text=True, timeout=30, env=env)
            if proc.returncode != 0:
                raise AssertionError(f"exit={proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
            return proc.stdout.splitlines()
        finally:
            td.cleanup()

    def test_gpu_sdf_image_blitting_and_premultiplied_bilinear(self):
        """GpuSdfBackend blits Images with exact color, rounded-corner clipping, and zero dark alpha fringe."""
        lines = self._run_prog("""
import Library.Image.{Color, Image};
import Library.UI.BitmapFont;
import Library.Core.Collections.Handle;
import Library.UI.ControlCatalog;
import Library.UI.PixelSurface;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.View.View;

Image shot(UiSession ses) { FrameBuffer into = FrameBuffer(); ses.captureFrame(into); return into.copy(); }
void main() {
	UiSession ses = UiSession.headless(240, 180, 120.0, ThemeMode.Light, 1.0);
	try {
		Handle<View> root = ses.host.createNode(ControlKind.Window, "root");
		Handle<View> img = ses.host.createNode(ControlKind.Image, "img");
		Handle<View> fringe = ses.host.createNode(ControlKind.Canvas, "fringe");
		Handle<View> pk = ses.host.createNode(ControlKind.Picker, "pk");
		Handle<View> seg = ses.host.createNode(ControlKind.SegmentedControl, "seg");
		ses.host.appendChild(root, img);
		ses.host.appendChild(root, fringe);
		ses.host.appendChild(root, pk);
		ses.host.appendChild(root, seg);

		ses.tree.setBackground(root, Color.hex(0xFFFFFFFF));
		ses.tree.setLocalPosition(img, 10.0, 10.0);
		ses.tree.setPreferredSize(img, 80.0, 80.0);
		ses.tree.setCornerRadius(img, 20.0);

		Image src = Image.allocate(16, 16);
		src.fill(Color.hex(0x2080F0FF));
		ses.tree.setImage(img, src);

		// Premultiplied bilinear fringe test: opaque white next to transparent black (0,0,0,0) over a pure white Surface.
		Handle<View> whiteBg = ses.host.createNode(ControlKind.Surface, "white_bg");
		ses.host.appendChild(root, whiteBg);
		ses.tree.setLocalPosition(whiteBg, 98.0, 8.0);
		ses.tree.setPreferredSize(whiteBg, 84.0, 44.0);
		ses.tree.setBackground(whiteBg, Color.hex(0xFFFFFFFF));
		ses.tree.setBorderColor(whiteBg, Color.hex(0xFFFFFFFF));
		ses.tree.setZIndex(whiteBg, 1);

		ses.tree.setLocalPosition(fringe, 100.0, 10.0);
		ses.tree.setPreferredSize(fringe, 80.0, 40.0);
		ses.tree.setBorderWidth(fringe, 0.0);
		ses.tree.setZIndex(fringe, 2);
		Image edge = Image.allocate(2, 1);
		edge.setColorAt(0, 0, Color.hex(0xFFFFFFFF));
		edge.setColorAt(1, 0, Color.hex(0x00000000));
		ses.tree.setImage(fringe, edge);

		Vector<string> opts = ["Alpha", "Beta"];
		ses.tree.setOptions(pk, opts);
		ses.tree.setSelectedIndex(pk, 1);
		ses.tree.setLocalPosition(pk, 10.0, 105.0);
		ses.tree.setPreferredSize(pk, 110.0, 28.0);

		ses.tree.setOptions(seg, opts);
		ses.tree.setSelectedIndex(seg, 0);
		ses.tree.setLocalPosition(seg, 10.0, 140.0);
		ses.tree.setPreferredSize(seg, 140.0, 28.0);

		ses.sync();
		Image cap = shot(ses);
		Color center = cap.colorAt(50, 50);
		Color corner = cap.colorAt(11, 11);
		bool centerOk = center.r == 0x20 && center.g == 0x80 && center.b == 0xF0;
		bool cornerClipped = corner.r > 240 && corner.g > 240 && corner.b > 240;

		bool zeroFringe = true;
		i64 minChan = 255;
		i64 badX = -1;
		for (i64 x = 100; x < 180; x += 1) {
			Color fp = cap.colorAt(x, 30);
			i64 cMin = Math.min(i64(fp.r), Math.min(i64(fp.g), i64(fp.b)));
			if (cMin < minChan) {
				minChan = cMin;
				badX = x;
			}
			if (cMin < 254) {
				zeroFringe = false;
			}
		}

		// Clearing image removes blitted pixels.
		ses.tree.setImage(img, null);
		ses.sync();
		Image afterClear = shot(ses);
		Color clearedPx = afterClear.colorAt(50, 50);
		bool clearedOk = clearedPx.r != 0x20 || clearedPx.b != 0xF0;

		// Blocker #1: Ancestor ControlKind.Viewport clips overflowing child Surfaces and Labels.
		Handle<View> clipVp = ses.host.createNode(ControlKind.Viewport, "clip_vp");
		Handle<View> clipChild = ses.host.createNode(ControlKind.Surface, "clip_child");
		Handle<View> clipLbl = ses.host.createNode(ControlKind.Label, "clip_lbl");
		ses.host.appendChild(root, clipVp);
		ses.host.appendChild(clipVp, clipChild);
		ses.host.appendChild(clipVp, clipLbl);
		ses.tree.setLocalPosition(clipVp, 10.0, 10.0);
		ses.tree.setPreferredSize(clipVp, 40.0, 40.0);
		ses.tree.setLocalPosition(clipChild, 0.0, 0.0);
		ses.tree.setPreferredSize(clipChild, 90.0, 20.0);
		ses.tree.setBackground(clipChild, Color.hex(0xFF0000FF));
		ses.tree.setBorderWidth(clipChild, 0.0);
		ses.tree.setLocalPosition(clipLbl, 0.0, 24.0);
		ses.tree.setPreferredSize(clipLbl, 100.0, 14.0);
		ses.tree.setText(clipLbl, "OVERFLOWWWWW");
		ses.tree.setForeground(clipLbl, Color.hex(0x000000FF));
		ses.sync();
		Image clipCap = shot(ses);
		Color inVp = clipCap.colorAt(25, 20);
		Color outVp = clipCap.colorAt(70, 20);
		Color outLbl = clipCap.colorAt(70, 38);
		bool vpClipOk = inVp.r == 255 && inVp.g == 0 && outVp.r > 240 && outVp.g > 240 && outLbl.r > 240;

		// Round-2 #2: Huge viewport extent (> i64_max) clamps in f64 before i64 cast without UB or false cull.
		Handle<View> hugeVp = ses.host.createNode(ControlKind.Viewport, "huge_vp");
		Handle<View> hugeChild = ses.host.createNode(ControlKind.Surface, "huge_child");
		ses.host.appendChild(root, hugeVp);
		ses.host.appendChild(hugeVp, hugeChild);
		ses.tree.setLocalPosition(hugeVp, 0.0, 0.0);
		ses.tree.setPreferredSize(hugeVp, 1.0e20, 1.0e20);
		ses.tree.setLocalPosition(hugeChild, 60.0, 60.0);
		ses.tree.setPreferredSize(hugeChild, 20.0, 20.0);
		ses.tree.setBackground(hugeChild, Color.hex(0x00FF00FF));
		ses.tree.setBorderWidth(hugeChild, 0.0);
		ses.sync();
		Image hugeCap = shot(ses);
		Color hugePx = hugeCap.colorAt(70, 70);
		bool hugeVpOk = hugePx.r == 0 && hugePx.g == 255 && hugePx.b == 0;

		// Audit #11 + #13: Shared BitmapFont superset glyphs, themeModeName/themeModeWireName/parseThemeMode, and LevelIndicator range parity.
		Image fontSurf = Image.allocate(80, 16);
		fontSurf.fill(Color.hex(0x000000FF));
		BitmapFont.drawText5x7(fontSurf, 2, 2, "_=,?()[]%#|", Color.white, 1, 0, 0, 80, 16);
		i64 drawn = 0; // The letters of which at least one dot is there.
		for (i64 letter = 0; letter < 11; letter += 1) {
			bool hasDot = false;
			for (i64 dot = 0; dot < 35; dot += 1) {
				hasDot = hasDot || fontSurf.colorAt(2 + letter * 6 + dot % 5, 2 + dot / 5).r == 255;
			}
			drawn += hasDot ? 1 : 0;
		}
		bool fontOk = drawn == 11 && fontSurf.colorAt(2, 8).r == 255;
		bool themeNameOk = themeColor(ThemeMode.Dark, Ink.Accent) == Color(0x4C, 0x9A, 0xFF) && themeModeName(ThemeMode.Dark) == "Dark" && themeModeWireName(ThemeMode.Light) == "light" && themeModeWireName(ThemeMode.Dark) == "dark" && themeModeWireName(ThemeMode.HighContrast) == "high_contrast" && parseThemeMode("high_contrast") == ThemeMode.HighContrast && parseThemeMode("light") == ThemeMode.Light && parseThemeMode("nope") == null;

		Handle<View> lvlRange = ses.host.createNode(ControlKind.LevelIndicator, "lvl_range");
		ses.host.appendChild(root, lvlRange);
		ses.tree.setLocalPosition(lvlRange, 10.0, 148.0);
		ses.tree.setPreferredSize(lvlRange, 100.0, 12.0);
		ses.tree.setZIndex(lvlRange, 10);
		ses.tree.setRange(lvlRange, -20.0, 20.0);
		ses.tree.setValue(lvlRange, 10.0);
		ses.sync();
		Image lvlCap = shot(ses);
		Color lvlAcc = themeColor(ThemeMode.Light, Ink.Accent);
		Color lvlFilled = lvlCap.colorAt(60, 154);
		Color lvlEmpty = lvlCap.colorAt(95, 154);
		bool lvlOk = lvlFilled.r == lvlAcc.r && lvlFilled.g == lvlAcc.g && lvlFilled.b == lvlAcc.b && lvlEmpty != lvlAcc;

		Console.print(f"{centerOk}:{cornerClipped}:{zeroFringe}:{minChan}:{badX}:{clearedOk}:{vpClipOk}:{hugeVpOk}:{fontOk}:{themeNameOk}:{lvlOk}:{ses.tree.optionsOf(pk).length}:{ses.tree.imageOf(img) == null}");
	} finally {
		ses.close();
	}
}
""")
        self.assertEqual(lines, ["true:true:true:255:-1:true:true:true:true:true:true:2:true"])

    def test_widgets_image_binding_picker_zoom_and_local_lod(self):
        """Verifies the pictures of recycled items, a picker of a command, and LodRefinery."""
        lines = self._run_prog("""
import Library.Commands.{Command, Commands};
import Library.Commands.Parameter;
import Library.Core.Collections.Handle;
import Library.Core.Math.Curve;
import Library.Core.Reactive.{Outline, Selection, State, StateList};
import Library.Core.Data.JSON;
import Library.Image.{Color, Image};
import Library.UI.BitmapFont;
import Library.UI.ControlCatalog;
import Library.UI.Input.Drag;
import Library.Geometry.Rect;
import Library.UI.View.UI;
import Library.UI.View.View;
import Library.UI.Virtual.ViewportMode;
import Library.UI.Inspection;
import Library.UI.Items.{Item, ItemLayout};
import Library.UI.PixelSurface;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.Session;
import Library.UI.Tree.ViewTree;
import Library.UI.Virtual.LodRefinery;

void main() {
	UiSession ses = UiSession.headless(400, 300, 120.0, ThemeMode.Dark, 1.0);
	try {
		Handle<View> root = ses.host.createNode(ControlKind.Window, "root");
		Handle<View> spot = ses.host.createNode(ControlKind.Canvas, "spot");
		ses.host.appendChild(root, spot);
		Image green = Image.allocate(16, 12);
		green.fill(Color.hex(0x10D040FF));
		ses.tree.setImage(spot, green);
		bool imageOk = ses.tree.imageOf(spot) != null;

		// Every second item has a picture. A cell that gets another item in a scroll shows its picture, or none.
		Vector<i64> twenty = Vector<i64>();
		for (i64 i = 0; i < 20; i += 1) {
			twenty.push(i);
		}
		State<StateList<i64>> numbers = State<StateList<i64>>(StateList<i64>(twenty));
		Function<View(Item<i64>)> picture = (number) => UI.image(number.value % 2 == 0 ? green : null).describe(f"{number.value}");
		ViewTree shownTree = ses.tree;
		Function<i64(Handle<View>, bool)> count = (items, isRight) => {
			i64 found = 0;
			Handle<View> cell = shownTree.firstChildOf(items);
			while (!cell.isNone) {
				bool isEven = (shownTree.ariaLabelOf(cell).parseI64() || 1) % 2 == 0;
				found += shownTree.isVisible(cell) && (shownTree.imageOf(cell) != null == isEven) == isRight ? 1 : 0;
				cell = shownTree.nextSiblingOf(cell);
			}
			return found;
		};
		Handle<View> grid = UI.items<i64>(numbers.value, picture, ItemLayout.Grid(80.0), gap = 4.0).size(170.0, 180.0).mount(ses.host, root);
		ses.sync();
		bool gridImgBound = count(grid, true) >= 6 && count(grid, false) == 0;
		ses.dispatchEvent(UiSyntheticEvent.Scroll(grid, 0.0, 250.0));
		ses.sync();
		gridImgBound = gridImgBound && count(grid, true) >= 6 && count(grid, false) == 0;
		numbers.value = StateList<i64>([1]);
		ses.sync();
		bool gridImgCleared = count(grid, true) == 1 && ses.tree.imageOf(ses.tree.firstChildOf(grid)) == null;

		StateList<i64> three = StateList<i64>([0, 2, 3]);
		Selection chosen = Selection();
		Handle<View> strip = UI.items<i64>(three, picture, ItemLayout.Strip(60.0), chosen).size(200.0, 60.0).mount(ses.host, root);
		ses.sync();
		bool stripImgBound = count(strip, true) == 3 && count(strip, false) == 0;

		// UI.picker + ControlHost.{onSelected, onDoubleClick, onScroll} + cleanup.
		Choice codec = ses.commands.choice("codec.select", "Format", ["RAW", "HEIF", "PNG"]);
		View picker = UI.picker(codec);
		UI.form([picker]).mount(ses.host, root);
		Handle<View> pk = picker.handle;
		ses.host.dispatchSelect(pk, 2);
		bool oobSelect = ses.host.dispatchSelect(pk, 99);
		bool pickerOk = codec.value == 2 && !oobSelect && ses.tree.selectedIndexOf(pk) == 2 && ses.tree.optionsOf(pk).length == 3;
		ses.tree.setOptions(pk, Vector<string>());
		bool emptyResetOk = ses.tree.selectedIndexOf(pk) == 0;

		// Blocker #2: UiSession.dispatchEvent slider drag (PointerDown/Move/Up), double-click via PointerUp, and clamped Scroll.
		Handle<View> dragSld = ses.host.createNode(ControlKind.Slider, "drag_sld");
		Handle<View> dblBtn = ses.host.createNode(ControlKind.Button, "dbl_btn");
		Handle<View> scrollVp = ses.host.createNode(ControlKind.Viewport, "scroll_vp");
		ses.host.appendChild(root, dragSld);
		ses.host.appendChild(root, dblBtn);
		ses.host.appendChild(root, scrollVp);
		ses.tree.setLocalPosition(dragSld, 10.0, 10.0);
		ses.tree.setPreferredSize(dragSld, 100.0, 24.0);
		ses.tree.setRange(dragSld, 0.0, 100.0);
		ses.tree.setValue(dragSld, 20.0);
		ses.tree.setLocalPosition(dblBtn, 10.0, 50.0);
		ses.tree.setPreferredSize(dblBtn, 80.0, 28.0);
		ses.tree.setLocalPosition(scrollVp, 120.0, 10.0);
		ses.tree.setPreferredSize(scrollVp, 100.0, 100.0);
		ses.tree.setViewportMode(scrollVp, ViewportMode.ScrollY);
		ses.tree.setViewportContentSize(scrollVp, 100.0, 250.0);
		ses.sync();

		i64 previewCalls = 0;
		i64 commitCalls = 0;
		f64 committedVal = 0.0;
		ses.host.onSliderChanged(dragSld, (_h, v, phase) => {
			if (phase == DragPhase.End) {
				commitCalls += 1;
				committedVal = v;
			} else {
				previewCalls += 1;
			}
		});
		ses.dispatchEvent(UiSyntheticEvent.PointerDown(20.0, 20.0, 1000000));
		ses.dispatchEvent(UiSyntheticEvent.PointerMove(70.0, 20.0, 2000000));
		ses.dispatchEvent(UiSyntheticEvent.PointerUp(70.0, 20.0, 3000000));
		bool dragOk = previewCalls == 1 && commitCalls == 1 && Math.absFloat(committedVal - 70.0) < 0.1;

		// Round-2 #1: Slider click/double-click without drag clears sliderActive so later Escape does not revert; disabled PointerDown does not capture.
		ses.dispatchEvent(UiSyntheticEvent.PointerDown(20.0, 20.0, 4000000));
		ses.dispatchEvent(UiSyntheticEvent.PointerUp(20.0, 20.0, 4100000));
		ses.dispatchEvent(UiSyntheticEvent.PointerDown(20.0, 20.0, 4200000));
		ses.dispatchEvent(UiSyntheticEvent.PointerUp(20.0, 20.0, 4300000));
		ses.tree.setValue(dragSld, 42.0);
		ses.dispatchEvent(UiSyntheticEvent.KeyPress("Escape"));
		bool noStaleEsc = Math.absFloat(ses.tree.valueOf(dragSld) - 42.0) < 0.01;
		ses.tree.setEnabled(dragSld, false);
		bool disDown = ses.dispatchEvent(UiSyntheticEvent.PointerDown(20.0, 20.0, 5000000));
		bool disGateOk = !disDown && ses.host.capturedHandle.isNone && !ses.gestures.isActive;
		ses.tree.setEnabled(dragSld, true);

		i64 ptrDbl = 0;
		ses.host.onDoubleClick(dblBtn, (Handle<View> _h) => { ptrDbl += 1; });
		ses.dispatchEvent(UiSyntheticEvent.PointerDown(30.0, 60.0, 10000000));
		ses.dispatchEvent(UiSyntheticEvent.PointerUp(30.0, 60.0, 11000000));
		ses.dispatchEvent(UiSyntheticEvent.PointerDown(30.0, 60.0, 12000000));
		ses.dispatchEvent(UiSyntheticEvent.PointerUp(30.0, 60.0, 13000000));
		bool ptrDblOk = ptrDbl == 1;

		bool sc1 = ses.dispatchEvent(UiSyntheticEvent.Scroll(scrollVp, 50.0, 500.0));
		bool scrollClampOk = sc1 && Math.absFloat(ses.tree.viewportScrollXOf(scrollVp)) < 0.01 && Math.absFloat(ses.tree.viewportScrollYOf(scrollVp) - 150.0) < 0.01;
		ses.tree.setEnabled(scrollVp, false);
		bool scDisabled = ses.dispatchEvent(UiSyntheticEvent.Scroll(scrollVp, 0.0, -50.0));
		bool scrollGateOk = !scDisabled && Math.absFloat(ses.tree.viewportScrollYOf(scrollVp) - 150.0) < 0.01;

		// Major #14 + Audit #11: 24 by 24 points for the points of a curve, and for the button that opens a node of a tree.
		State<Curve> tones = State(Curve.through([(0.0, 0.0), (0.5, 0.5), (1.0, 1.0)]));
		Handle<View> curve = UI.curveEditor(tones).size(200.0, 200.0).mount(ses.host, root);
		StateList<i64> nodes = StateList<i64>([1, 2]);
		Outline<i64> outline = nodes.outline((number) => number, (number) => number - 1, Selection());
		Handle<View> rows = UI.items<i64>(outline, (number) => UI.branch<i64>(outline, number, UI.label(f"{number.value}")), ItemLayout.Rows(28.0)).size(300.0, 200.0).mount(ses.host, root);
		outline.toggle(nodes.keyAt(0));
		chosen.set<i64>(three.keyAt(1));
		bool propOk = outline.length == 2 && three.first(chosen) == 2;
		ses.sync();
		Rect area = ses.host.layout.frame.rectOf(ses.tree, curve) || Rect();
		bool pointsOk = true;
		Vector<(f64, f64)> edges = [(-11.9, 0.0), (11.9, 0.0), (0.0, -11.9), (0.0, 11.9)];
		for edge in edges {
			var (x, y) = edge;
			ses.dispatchEvent(UiSyntheticEvent.Drag(curve, area.centerX + x, area.centerY + y, area.centerX, area.centerY, false, true));
			pointsOk = pointsOk && tones.value.length == 3;
		}
		Rect? tvDiscRect = ses.host.layout.frame.rectOf(ses.tree, ses.tree.firstChildOf(ses.tree.firstChildOf(rows)));
		bool curveHitOk = pointsOk && tvDiscRect != null && tvDiscRect.width >= 24.0 && propOk;

		i64 dblCount = 0;
		f64 scrollSum = 0.0;
		ses.host.onDoubleClick(spot, (Handle<View> _h) => { dblCount += 1; });
		ses.host.onScroll(spot, (Handle<View> _h, f64 dx, f64 dy) => { scrollSum += dx + dy; });
		ses.host.dispatchDoubleClick(spot);
		ses.host.dispatchScroll(spot, 3.0, -7.0);
		ses.host.destroySubtree(spot);
		ses.host.dispatchDoubleClick(spot);
		bool eventsOk = dblCount == 1 && Math.absFloat(scrollSum + 4.0) < 0.001 && dragOk && noStaleEsc && disGateOk && ptrDblOk && scrollClampOk && scrollGateOk && emptyResetOk && curveHitOk;

		// Portable 4-arg LodRefinery inline mode (matches windows/web API).
		LodRefinery<i64> lod = createLocalLodRefinery<i64>(4, 4, 4, 4);
		bool lodOk = false;
		try {
			lod.setVisibleWindow(0, 10);
			lod.requestRefine(1, LodStage.Preview, 5, () => 111);
			lod.requestRefinePhysical(2, LodStage.Viewport, 1, 100.0, 2.0, 2.0, (i64 px) => px);
			lod.requestRefine(3, LodStage.Full, 0, () => 999);
			lod.commitDirect(3, LodStage.Full, 777);
			i64 drained = lod.drainCompleted(8);
			var (st1, v1) = lod.bestAvailable(1);
			var (st2, v2) = lod.bestAvailable(2);
			var (st3, v3) = lod.bestAvailable(3);
			lod.requestRefine(4, LodStage.Preview, 0, () => 555);
			lod.cancelStaleWork();
			i64 staleDrained = lod.drainCompleted(8);
			lodOk = drained == 2 && staleDrained == 0 && v1 == 111 && v2 == 400 && v3 == 777 && st1 == LodStage.Preview && st2 == LodStage.Viewport && st3 == LodStage.Full && lod.staleDroppedCount == 2;
		} finally {
			lod.close();
		}

		Console.print(f"{imageOk}:{gridImgBound}:{gridImgCleared}:{stripImgBound}:{pickerOk}:{eventsOk}:{lodOk}");
	} finally {
		ses.close();
	}
}
""")
        self.assertEqual(lines, ["true:true:true:true:true:true:true"])

    @live_macos
    def test_live_macos_appkit_controls_actions_events_and_capture(self):
        """Mounts all 15+ real macOS AppKit controls, fires real BtrcUiActionTarget callbacks, pumps events, and captures live Retina RGBA8 frames."""
        lines = self._run_prog("""
import Library.Image.{Color, Image};
import Library.UI.Backends.AppKitBackend;
import Library.Core.Collections.Handle;
import Library.UI.BitmapFont;
import Library.UI.ControlCatalog;
import Library.Geometry.Rect;
import Library.UI.View.View;
import Library.UI.Virtual.ViewportMode;
import Library.UI.IconCatalog;
import Library.UI.Inspection;
import Library.UI.MaterialCatalog;
import Library.UI.PixelSurface;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.Session;

Image shot(UiSession ses) { FrameBuffer into = FrameBuffer(); ses.captureFrame(into); return into.copy(); }
void main() {
	AppKitWindow win = AppKitWindow.create("BtrcNativeTest", ThemeMode.Dark);
	try {
		win.setContentSize(420.0, 320.0);
		win.show();
		AppKitWindow win2 = AppKitWindow.create("SecondWin", ThemeMode.Light);
		try {
			win2.setContentSize(160.0, 120.0);
		} finally {
			win2.close();
		}

		AppKitBackend be = AppKitBackend(ThemeMode.Dark);
		try {
			be.attachWindow(win);
			UiSession ses = UiSession.withBackend(be, 420.0, 320.0, 120.0, be, ThemeMode.Dark, win.backingScaleFactor, 128, true);
			try {
				be.attachHost(ses.host);
				Handle<View> root = ses.host.createNode(ControlKind.Window, "root");
				Handle<View> vp = ses.host.createNode(ControlKind.Viewport, "vp");
				Handle<View> grid = ses.host.createNode(ControlKind.Grid, "grid");
				Handle<View> surf = ses.host.createNode(ControlKind.Surface, "surf");
				Handle<View> lbl = ses.host.createNode(ControlKind.Label, "lbl");
				Handle<View> btn = ses.host.createNode(ControlKind.Button, "btn");
				Handle<View> tf = ses.host.createNode(ControlKind.TextField, "tf");
				Handle<View> sf = ses.host.createNode(ControlKind.SearchField, "sf");
				Handle<View> sld = ses.host.createNode(ControlKind.Slider, "sld");
				Handle<View> sw = ses.host.createNode(ControlKind.Switch, "sw");
				Handle<View> pk = ses.host.createNode(ControlKind.Picker, "pk");
				Handle<View> seg = ses.host.createNode(ControlKind.SegmentedControl, "seg");
				Handle<View> prog = ses.host.createNode(ControlKind.ProgressIndicator, "prog");
				Handle<View> lvl = ses.host.createNode(ControlKind.LevelIndicator, "lvl");
				Handle<View> img = ses.host.createNode(ControlKind.Image, "img");

				ses.host.appendChild(root, img);
				ses.host.appendChild(root, surf);
				ses.host.appendChild(root, lbl);
				ses.host.appendChild(root, btn);
				ses.host.appendChild(root, tf);
				ses.host.appendChild(root, sf);
				ses.host.appendChild(root, sld);
				ses.host.appendChild(root, sw);
				ses.host.appendChild(root, pk);
				ses.host.appendChild(root, seg);
				ses.host.appendChild(root, prog);
				ses.host.appendChild(root, lvl);
				ses.host.appendChild(root, vp);
				ses.host.appendChild(vp, grid);

				// Exact top-left pure red image to prove orientation and exact sRGB readback.
				ses.tree.setLocalPosition(img, 12.0, 12.0);
				ses.tree.setPreferredSize(img, 80.0, 80.0);
				Image red = Image.allocate(16, 16);
				red.fill(Color.hex(0xFF0000FF));
				ses.tree.setImage(img, red);

				ses.tree.setLocalPosition(surf, 104.0, 12.0);
				ses.tree.setPreferredSize(surf, 120.0, 44.0);
				ses.tree.setMaterial(surf, MaterialKind.Sidebar);
				ses.tree.setBackground(surf, Color.hex(0x243448FF));
				ses.tree.setCornerRadius(surf, 8.0);
				ses.tree.setBorderWidth(surf, 1.0);
				ses.tree.setBorderColor(surf, Color.hex(0x5588CCFF));

				ses.tree.setLocalPosition(lbl, 104.0, 64.0);
				ses.tree.setPreferredSize(lbl, 140.0, 22.0);
				ses.tree.setText(lbl, "Native AppKit");
				ses.tree.setFontSize(lbl, 15.0);
				ses.tree.setForeground(lbl, Color.hex(0xF0F4F8FF));

				ses.tree.setLocalPosition(btn, 12.0, 104.0);
				ses.tree.setPreferredSize(btn, 110.0, 32.0);
				ses.tree.setTitle(btn, "Run");
				ses.tree.setIcon(btn, IconKind.Play);
				ses.tree.setFontSize(btn, 13.0);

				ses.tree.setLocalPosition(tf, 132.0, 104.0);
				ses.tree.setPreferredSize(tf, 120.0, 26.0);
				ses.tree.setText(tf, "hello");
				ses.tree.setPlaceholder(tf, "Name");

				ses.tree.setLocalPosition(sf, 262.0, 104.0);
				ses.tree.setPreferredSize(sf, 140.0, 26.0);
				ses.tree.setText(sf, "filter");
				ses.tree.setPlaceholder(sf, "Search");

				ses.tree.setLocalPosition(sld, 12.0, 148.0);
				ses.tree.setPreferredSize(sld, 140.0, 24.0);
				ses.tree.setRange(sld, 0.0, 100.0);
				ses.tree.setValue(sld, 42.0);

				ses.tree.setLocalPosition(sw, 168.0, 148.0);
				ses.tree.setPreferredSize(sw, 44.0, 24.0);
				ses.tree.setChecked(sw, true);

				Vector<string> pkOpts = ["WireGuard", "IKEv2", "Auto"];
				ses.tree.setLocalPosition(pk, 12.0, 184.0);
				ses.tree.setPreferredSize(pk, 130.0, 28.0);
				ses.tree.setOptions(pk, pkOpts);
				ses.tree.setSelectedIndex(pk, 1);

				Vector<string> segOpts = ["Grid", "Loupe"];
				ses.tree.setLocalPosition(seg, 154.0, 184.0);
				ses.tree.setPreferredSize(seg, 130.0, 28.0);
				ses.tree.setOptions(seg, segOpts);
				ses.tree.setSelectedIndex(seg, 1);

				ses.tree.setLocalPosition(prog, 12.0, 224.0);
				ses.tree.setPreferredSize(prog, 140.0, 16.0);
				ses.tree.setProgress(prog, 0.65);

				ses.tree.setLocalPosition(lvl, 164.0, 224.0);
				ses.tree.setPreferredSize(lvl, 120.0, 18.0);
				ses.tree.setRange(lvl, 0.0, 10.0);
				ses.tree.setValue(lvl, 8.0);

				// Blocker #4: Viewport with contentSize == 0 still gets non-zero documentView sized to viewport.
				ses.tree.setLocalPosition(vp, 12.0, 250.0);
				ses.tree.setPreferredSize(vp, 120.0, 48.0);
				ses.tree.setViewportMode(vp, ViewportMode.Fixed);
				ses.tree.setPreferredSize(grid, 100.0, 30.0);

				i64 btnClicks = 0;
				bool swVal = false;
				i64 swCalls = 0;
				f64 sldVal = -1.0;
				i64 pkSel = -1;
				i64 segSel = -1;
				string tfVal = "";
				string sfVal = "";
				ses.host.onClick(btn, (Handle<View> _h) => { btnClicks += 1; });
				ses.host.onToggled(sw, (Handle<View> _h, bool on) => { swCalls += 1; swVal = on; });
				ses.host.onSliderChanged(sld, (_h, v, _phase) => { sldVal = v; });
				ses.host.onSelected(pk, (Handle<View> _h, i64 idx) => { pkSel = idx; });
				ses.host.onSelected(seg, (Handle<View> _h, i64 idx) => { segSel = idx; });
				ses.host.onTextChanged(tf, (Handle<View> _h, string txt) => { tfVal = txt; });
				ses.host.onTextChanged(sf, (Handle<View> _h, string txt) => { sfVal = txt; });

				ses.sync();
				i64 pumped = be.pumpEvents(16);

				bool classesOk = be.nativeControlClassOf(sf) == "NSSearchField"
					&& be.nativeControlClassOf(pk) == "NSPopUpButton"
					&& be.nativeControlClassOf(seg) == "NSSegmentedControl"
					&& be.nativeControlClassOf(prog) == "NSProgressIndicator"
					&& be.nativeControlClassOf(lvl) == "NSLevelIndicator"
					&& be.nativeControlClassOf(img) == "NSImageView"
					&& be.nativeControlClassOf(btn) == "NSButton"
					&& be.nativeControlClassOf(sw) == "NSSwitch"
					&& be.nativeControlClassOf(sld) == "NSSlider"
					&& be.nativeControlClassOf(vp) == "NSScrollView"
					&& be.isNativeFlipped(root);

				bool propsOk = be.nativeSelectedIndexOf(pk) == 1
					&& be.nativeSelectedIndexOf(seg) == 1
					&& Math.absFloat((be.nativeProgressOf(prog) || 0.0) - 0.65) < 0.01
					&& Math.absFloat((be.nativeProgressOf(lvl) || 0.0) - 8.0) < 0.01
					&& be.nativeHasImageOf(img)
					&& be.nativeSwitchStateOf(sw) == true;

				// Blocker #3: Duplicate Picker option titles never trigger NSRangeException.
				Vector<string> dupOpts = ["Auto", "Auto", "Manual"];
				ses.tree.setSelectedIndex(pk, 2);
				ses.tree.setOptions(pk, dupOpts);
				ses.sync();
				Rect? vpVis = be.scrollVisibleRectOf(vp);
				bool docNonZero = vpVis != null && vpVis.width >= 100.0 && vpVis.height >= 40.0;
				propsOk = propsOk && docNonZero;
				ses.tree.setOptions(pk, pkOpts);
				ses.tree.setSelectedIndex(pk, 1);
				ses.sync();

				bool actBtn = be.triggerNativeClick(btn);
				bool actSw = be.triggerNativeAction(sw);
				bool actSld = be.triggerNativeAction(sld);
				bool actPk = be.triggerNativeAction(pk);
				bool actSeg = be.triggerNativeAction(seg);
				bool actTf = be.triggerNativeAction(tf);
				bool actSf = be.triggerNativeAction(sf);
				bool actionsOk = actBtn && actSw && actSld && actPk && actSeg && actTf && actSf
					&& btnClicks == 1 && swCalls == 1 && swVal
					&& Math.absFloat(sldVal - 42.0) < 0.01
					&& pkSel == 1 && segSel == 1
					&& tfVal == "hello" && sfVal == "filter";

				// Live IFrameCapture through UiSession (backed by AppKitBackend.captureFrame).
				Image cap = shot(ses);
				i64 sc = Math.max(1, i64(Math.round(cap.backingScale)));
				Color redPx = cap.colorAt(52 * sc, 52 * sc);
				Color bgPx = cap.colorAt(390 * sc, 290 * sc);
				Color expectedBg = themeColor(ThemeMode.Dark, Ink.Canvas);
				i64 nonBg = 0;
				for (i64 y = 0; y < cap.height; y += 2) {
					for (i64 x = 0; x < cap.width; x += 2) {
						if (cap.colorAt(x, y) != expectedBg) {
							nonBg += 1;
						}
					}
				}
				bool redExact = redPx.r == 255 && redPx.g == 0 && redPx.b == 0 && redPx.a == 255;
				bool bgDark = bgPx.r == expectedBg.r && bgPx.g == expectedBg.g && bgPx.b == expectedBg.b;
				bool captureOk = cap.width >= 420 && cap.height >= 320 && redExact && bgDark && nonBg > 1500;

				be.setThemeMode(ThemeMode.Light);
				bool lightOk = be.nativeAppearanceNameOf(root) == "NSAppearanceNameAqua";
				be.setThemeMode(ThemeMode.Dark);
				bool darkOk = be.nativeAppearanceNameOf(root) == "NSAppearanceNameDarkAqua";

				// Audit #13: UiSession.dispatchEvent SetTheme, Resize, and SetScale forward cleanly to AppKitBackend in lockstep.
				bool evLight = ses.dispatchEvent(UiSyntheticEvent.SetTheme(ThemeMode.Light));
				bool sesLightOk = evLight && ses.themeMode == ThemeMode.Light && be.themeMode == ThemeMode.Light && be.nativeAppearanceNameOf(root) == "NSAppearanceNameAqua" && be.nativeAppearanceNameOf(surf) == "NSAppearanceNameAqua";
				bool evHc = ses.dispatchEvent(UiSyntheticEvent.SetTheme(ThemeMode.HighContrast));
				string hcRootApp = be.nativeAppearanceNameOf(root) || "";
				string hcSurfApp = be.nativeAppearanceNameOf(surf) || "";
				bool hcNameOk = hcRootApp == "NSAppearanceNameAccessibilityHighContrastDarkAqua" || hcRootApp == "NSAppearanceNameDarkAqua";
				bool sesHcOk = evHc && ses.themeMode == ThemeMode.HighContrast && be.themeMode == ThemeMode.HighContrast && hcNameOk && hcSurfApp == hcRootApp;
				bool evResize = ses.dispatchEvent(UiSyntheticEvent.Resize(300.0, 220.0));
				Rect? resizedRoot = be.nativeFrameOf(root);
				bool sesResizeOk = evResize && resizedRoot != null && Math.absFloat(resizedRoot.width - 300.0) < 0.5 && Math.absFloat(resizedRoot.height - 220.0) < 0.5 && ses.viewRebuildCount == 0;
				bool evScale2 = ses.dispatchEvent(UiSyntheticEvent.SetScale(2.0));
				Image cap2x = shot(ses);
				bool evScale1 = ses.dispatchEvent(UiSyntheticEvent.SetScale(1.0));
				Image cap1x = shot(ses);
				bool sesScaleOk = evScale2 && evScale1 && Math.absFloat(cap2x.backingScale - 2.0) < 0.001 && cap2x.width == 600 && cap2x.height == 440 && Math.absFloat(cap1x.backingScale - 1.0) < 0.001 && cap1x.width == 300 && cap1x.height == 220 && Math.absFloat(be.backingScale - 1.0) < 0.001;

				Console.print(f"{classesOk}:{propsOk}:{actionsOk}:{captureOk}:{lightOk && darkOk}:{sesLightOk && sesHcOk && sesResizeOk && sesScaleOk}:{pumped >= 0}");
			} finally {
				ses.close();
			}
		} finally {
			be.close();
		}
	} finally {
		win.close();
	}
}
""")
        self.assertEqual(lines, ["true:true:true:true:true:true:true"])

    @live_session
    def test_live_macos_os_services(self):
        """Verifies live macOS Clipboard (named pasteboard), Menu (real NSMenuItem separator & Commands), FilePicker panels, and TrayItem."""
        lines = self._run_prog("""
import Library.Commands.{Command, Commands};
import Library.Core.Data.JSON;
import Library.UI.Services.Clipboard;
import Library.UI.Services.FilePicker;
import Library.UI.Services.Menu;
import Library.UI.Services.TrayItem;

class ClosedMenuBox {
	Menu m;

	ClosedMenuBox(@closes Menu m) {
		self.m = m;
	}

	void closeMenu() {
		self.m.close();
	}
}

void main() {
	// Read-only probe on generalPasteboard + full roundtrip on isolated named pasteboard (never clobbers user clipboard).
	string? _gen = Clipboard.readText();
	string board = "com.btrc.ui.test.native.s2c";
	bool wOk = Clipboard.writeTextNamed(board, "btrc-native-clip");
	string? rVal = Clipboard.readTextNamed(board);
	Clipboard.clearNamed(board);
	string? afterClear = Clipboard.readTextNamed(board);
	bool clipOk = wOk && rVal == "btrc-native-clip" && afterClear == null;

	// Menu + real NSMenuItem.separatorItem + submenu + disabled item + MenuBar + ContextMenu -> Commands.
	Commands cmds = Commands();
	i64 newCount = 0;
	i64 subCount = 0;
	i64 disabledCount = 0;
	cmds.action("doc.new", "New", () => { newCount += 1; });
	cmds.action("doc.export", "Export", () => { subCount += 1; });
	cmds.action("doc.locked", "Locked", () => { disabledCount += 1; });

	Vector<MenuItemSpec> subSpecs = Vector<MenuItemSpec>();
	subSpecs.push(MenuItemSpec.item("doc.export", "Export PNG", "Mod+Shift+E"));

	Vector<MenuItemSpec> fileSpecs = Vector<MenuItemSpec>();
	fileSpecs.push(MenuItemSpec.item("doc.new", "New", "Mod+N"));
	fileSpecs.push(MenuItemSpec.separator());
	fileSpecs.push(MenuItemSpec.item("doc.locked", "Locked", "", false));
	fileSpecs.push(MenuItemSpec.submenuItem("doc.sub", "Export", subSpecs));

	bool menuOk = false;
	bool trayOk = false;
	Menu fileMenu = Menu("File", fileSpecs, cmds);
	try {
		bool sepOk = !fileMenu.isSeparatorAt(0) && fileMenu.isSeparatorAt(1) && !fileMenu.isSeparatorAt(2);
		bool trigMain = fileMenu.triggerItem("doc.new");
		bool trigSub = fileMenu.triggerItem("doc.export");
		bool trigLocked = fileMenu.triggerItem("doc.locked");
		bool trigSubParent = fileMenu.triggerItem("doc.sub");

		MenuBar bar = MenuBar(cmds);
		try {
			bar.addMenu("File", fileSpecs);
			bar.install();
			bool barOk = bar.isNative && bar.menuCount == 1 && bar.triggerItem("doc.new");

			ContextMenu ctx = ContextMenu("Ctx", subSpecs, cmds);
			try {
				bool ctxOk = ctx.isNative && ctx.itemCount == 1 && ctx.triggerItem("doc.export");
				menuOk = fileMenu.isNative && fileMenu.itemCount == 4 && sepOk && trigMain && trigSub && !trigLocked && !trigSubParent
					&& newCount == 2 && subCount == 2 && disabledCount == 0 && barOk && ctxOk;
			} finally {
				ctx.close();
			}
		} finally {
			bar.close();
		}

		// Live NSStatusBar / NSStatusItem lifecycle + Major #10 closed-menu guard.
		TrayItem tray = TrayItem("VPN", "Connected", "shield");
		try {
			tray.menu = fileMenu;
			bool beforeClose = tray.isNative && tray.nativeTitle == "VPN" && tray.nativeTooltip == "Connected" && tray.hasNativeIcon && tray.hasNativeMenu && !tray.isClosed;
			tray.title = "VPN2";
			tray.tooltip = "Idle";
			bool mutated = tray.nativeTitle == "VPN2" && tray.nativeTooltip == "Idle";
			tray.menu = null;
			ClosedMenuBox deadBox = ClosedMenuBox(Menu("Dead", Vector<MenuItemSpec>()));
			deadBox.closeMenu();
			bool rejectedClosedMenu = false;
			try {
				tray.menu = deadBox.m;
			} catch (StateError _e) {
				rejectedClosedMenu = true;
			}
			trayOk = beforeClose && mutated && !tray.hasNativeMenu && rejectedClosedMenu;
		} finally {
			tray.close();
		}
	} finally {
		fileMenu.close();
	}

	// Non-blocking NSOpenPanel & NSSavePanel probes + Major #5 option validation.
	Vector<string> exts = [".png", "raw"];
	FilePickerOptions openOpts = FilePickerOptions("Choose Photos", true, true, true, exts);
	bool extNormalized = openOpts.allowedExtensions.length == 2 && openOpts.allowedExtensions[0] == "png";
	FilePickerResult openRes = FilePicker.probeOpenPanel(openOpts);
	FilePickerOptions saveOpts = FilePickerOptions("Export Image", true, false, false, exts, "render.png");
	FilePickerResult saveRes = FilePicker.probeSavePanel(saveOpts);
	bool rejBadName = false;
	bool rejBadDir = false;
	bool rejBadExt = false;
	bool rejNoChoice = false;
	try { FilePickerOptions("T", true, false, false, null, "../bad.png"); } catch (InvalidArgumentError _e) { rejBadName = true; }
	try { FilePickerOptions("T", true, false, false, null, "", "/tmp/../etc"); } catch (InvalidArgumentError _e) { rejBadDir = true; }
	Vector<string> badExts = ["*.png"];
	try { FilePickerOptions("T", true, false, false, badExts); } catch (InvalidArgumentError _e) { rejBadExt = true; }
	try { FilePicker.probeOpenPanel(FilePickerOptions("T", false, false)); } catch (InvalidArgumentError _e) { rejNoChoice = true; }
	bool pickerOk = extNormalized && openRes.accepted && openRes.firstPath == "Choose Photos" && saveRes.accepted && saveRes.firstPath == "render.png" && rejBadName && rejBadDir && rejBadExt && rejNoChoice;

	Console.print(f"{clipOk}:{menuOk}:{trayOk}:{pickerOk}");
}
""")
        self.assertEqual(lines, ["true:true:true:true"])

    def test_e0141_native_closes_obligations(self):
        """Enforces E0141 linear resource leak and double-close checks across TrayItem, Menu, MenuBar, ContextMenu, and AppKit."""
        leak_cases = [
            ("TrayItemLeak", """import Library.UI.Services.TrayItem;
void main() { TrayItem t = TrayItem("VPN"); }
"""),
            ("TrayItemDoubleClose", """import Library.UI.Services.TrayItem;
void main() {
	TrayItem t = TrayItem("VPN");
	t.close();
	t.close();
}
"""),
            ("MenuLeak", """import Library.UI.Services.Menu;
void main() {
	Vector<MenuItemSpec> items = Vector<MenuItemSpec>();
	Menu m = Menu("File", items);
}
"""),
            ("MenuBarLeak", """import Library.UI.Services.Menu;
void main() { MenuBar b = MenuBar(); }
"""),
            ("ContextMenuLeak", """import Library.UI.Services.Menu;
void main() {
	Vector<MenuItemSpec> items = Vector<MenuItemSpec>();
	ContextMenu c = ContextMenu("Ctx", items);
}
"""),
        ]
        if sys.platform == "darwin":
            leak_cases.extend([
                ("AppKitWindowLeak", """import Library.UI.Backends.AppKitBackend;
void main() { AppKitWindow w = AppKitWindow.create("Leak"); }
"""),
                ("AppKitBackendLeak", """import Library.UI.Backends.AppKitBackend;
void main() { AppKitBackend b = AppKitBackend(); }
"""),
            ])
        for name, code in leak_cases:
            with self.subTest(case=name):
                td, res = self._build_prog(code, check_only=True)
                try:
                    self.assertTrue(res.diagnostics and all("E0141" in d for d in res.diagnostics), f"{name}: expected only E0141, got {res.diagnostics}")
                finally:
                    td.cleanup()

    def test_cross_target_windows_web_and_zero_shims(self):
        """Verifies windows and web cross-target checks, zero C/ObjC shims in stdlib/UI, and zero unused bound symbols."""
        # Zero native C/ObjC shim files under stdlib/UI.
        shims = [p for p in UI_STDLIB.rglob("*") if p.is_file() and p.suffix in (".c", ".h", ".m", ".mm")]
        self.assertEqual(shims, [], f"Native C/ObjC shims forbidden in stdlib/UI: {shims}")

        # Zero unused bound symbols in stdlib/UI/btrc.toml.
        manifest = tomllib.loads((UI_STDLIB / "btrc.toml").read_text())
        all_src = "\n".join(p.read_text() for p in UI_STDLIB.rglob("*.btrc"))
        unused: list[tuple[str, str]] = []
        for nb in manifest.get("native", {}).get("bindings", []):
            mod = nb["module"]
            for sym in nb.get("symbols", []):
                if "." in sym:
                    cls, sel = sym.split(".", 1)
                    fn = f"{cls}_{sel.rstrip(':').replace(':', '_')}"
                    fn_is = f"{cls}_is{sel[0].upper()}{sel[1:]}" if ":" not in sel else ""
                    used = bool(re.search(rf"\b{re.escape(fn)}\b", all_src)) or (
                        bool(fn_is) and bool(re.search(rf"\b{re.escape(fn_is)}\b", all_src))
                    )
                else:
                    used = bool(re.search(rf"\b{re.escape(sym)}\b", all_src))
                if not used:
                    unused.append((mod, sym))
        self.assertEqual(unused, [], f"Unused bound symbols in stdlib/UI/btrc.toml: {unused}")

        # Cross-target windows and web typecheck using portable LodRefinery + Widgets + all 4 Services.
        cross_code = """
import Library.Commands.{Command, Commands};
import Library.Core.Collections.Handle;
import Library.Core.Reactive.{State, StateList};
import Library.Image.Image;
import Library.UI.BitmapFont;
import Library.Core.Math.Curve;
import Library.UI.ControlCatalog;
import Library.UI.Items.{Item, ItemLayout};
import Library.UI.Layout.GridTrack;
import Library.UI.PixelSurface;
import Library.UI.Services.Clipboard;
import Library.UI.Services.FilePicker;
import Library.UI.Services.Menu;
import Library.UI.Services.TrayItem;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.View.Pane;
import Library.UI.View.UI;
import Library.UI.View.View;
import Library.UI.Virtual.LodRefinery;

void main() {
	LodRefinery<i64> lod = createLocalLodRefinery<i64>(4, 4, 4, 4);
	try {
		lod.setVisibleWindow(0, 8);
		lod.requestRefine(1, LodStage.Preview, 0, () => 10);
		lod.requestRefinePhysical(2, LodStage.Viewport, 1, 64.0, 2.0, 2.0, (i64 px) => px);
		lod.drainCompleted(8);
		lod.cancelStaleWork();
	} finally {
		lod.close();
	}

	Clipboard.writeText("x");
	string? _txt = Clipboard.readText();
	Clipboard.clear();

	Commands cmds = Commands();
	Vector<MenuItemSpec> items = Vector<MenuItemSpec>();
	items.push(MenuItemSpec.item("a", "A"));
	items.push(MenuItemSpec.separator());
	Menu m = Menu("M", items, cmds);
	try {
		bool _sep = m.isSeparatorAt(1);
		TrayItem t = TrayItem("T");
		try {
			t.menu = m;
		} finally {
			t.close();
		}
	} finally {
		m.close();
	}

	FilePickerOptions opts = FilePickerOptions("Open");
	FilePickerResult _o = FilePicker.probeOpenPanel(opts);
	FilePickerResult _s = FilePicker.probeSavePanel(opts);

	UiSession ses = UiSession.headless(128, 96, 120.0, ThemeMode.Dark, 1.0);
	try {
		Handle<View> root = ses.host.createNode(ControlKind.Window, "root");
		UI.split([UI.pane(UI.image(Image.allocate(32, 24))), UI.pane(UI.canvas((_canvas) => {}), PaneRole.Inspector)]).mount(ses.host, root);
		StateList<i64> numbers = StateList<i64>([1, 2, 3]);
		UI.items<i64>(numbers, (number) => UI.label(f"{number.value}"), ItemLayout.Grid(40.0)).mount(ses.host, root);
		UI.items<i64>(numbers, (number) => UI.label(f"{number.value}"), ItemLayout.Strip(40.0)).mount(ses.host, root);
		State<Curve> tones = State(Curve.flat(0.5));
		View form = UI.form([UI.section("Track", [UI.slider(cmds.number("gain", "Gain", 0.5)), UI.toggle(cmds.flag("mute", "Mute"))])]);
		UI.layers([UI.columns([GridBreakpoint(0.0, 2)], [form, UI.curveEditor(tones)]), UI.dialog(UI.label("Export"), State(false))]).mount(ses.host, root);
		ses.sync();
	} finally {
		ses.close();
	}
}
"""
        for target in ("windows", "web"):
            with self.subTest(target=target), real_headers.for_target(target, self):
                td, res = self._build_prog(cross_code, target=target, check_only=True)
                try:
                    self.assertEqual(res.diagnostics, [], f"target={target}: {res.diagnostics}")
                finally:
                    td.cleanup()


if __name__ == "__main__":
    unittest.main()
