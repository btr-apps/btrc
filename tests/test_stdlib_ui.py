"""End-to-end tests for Mount-Once Reactive Retained `Library.UI` (Wave S2A).

Verifies catalogs that miss nothing,
hardware-rate agnosticism, `UI.items` with cells that are used again and focus/pointer pinning, unified Z-layered
`Grid`, 1,000,000 rows + physical-pixel `LODRefinery`, `@realtime`
`Animator`, nanosecond `GestureRecognizer` + `Keymap` + `Commands`, bindings that show
`State` and `Computed`, `DrawnUIBackend` frames + `UIInspectNode` S2A<->S2B
contract, live macOS `AppKitBackend` (zero Auto Layout), a screen of all that `UI` puts
together, doc samples, and cross-target ISO C11 `-pedantic-errors` compilation.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

import tool_commands  # noqa: E402
from btrc.build import build  # noqa: E402
from native_macos import live_macos  # noqa: E402
from manifests import manifest  # noqa: E402

UI_STDLIB = ROOT / "stdlib" / "UI"
UI_DEPS = ("Library.Core", "Library.Commands", "Library.Geometry", "Library.System", "Library.Image", "Library.UI")


class UiProgram(unittest.TestCase):
    """Builds and runs a program with Library.UI."""

    packages = UI_DEPS

    @classmethod
    def setUpClass(cls) -> None:
        cls._shared_td = tempfile.TemporaryDirectory(prefix="btrc-ui-store-")
        cls._store = Path(cls._shared_td.name) / "store"

    @classmethod
    def tearDownClass(cls) -> None:
        cls._shared_td.cleanup()

    def _build_ui_prog(self, code: str, target: str = "", check_only: bool = False):
        td = tempfile.TemporaryDirectory(prefix="btrc-ui-std-")
        root = Path(td.name)
        pkg = root / "UiTestApp"
        pkg.mkdir()
        (pkg / "btrc.toml").write_text(manifest("UiTestApp", *self.packages))
        (pkg / "Main.btrc").write_text(code)
        kw = {"jobs": 4, "check_only": check_only}
        if target:
            kw["target"] = target
        return td, build(pkg, self._store, **kw)

    def _run_ui_prog(self, code: str, target: str = "", env_extra: dict[str, str] | None = None) -> list[str]:
        td, res = self._build_ui_prog(code, target=target)
        try:
            if res.diagnostics:
                raise AssertionError("\n".join(res.diagnostics))
            env = {**os.environ, **(env_extra or {})}
            proc = subprocess.run([res.executable], cwd=td.name, capture_output=True, text=True, timeout=30, env=env)
            if proc.returncode != 0:
                raise AssertionError(f"exit={proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
            return proc.stdout.splitlines()
        finally:
            td.cleanup()


class TestStdlibUi(UiProgram):
    def test_a_catalog_misses_nothing(self):
        """A `switch` that forgets a control, material, color or icon is refused, and so is an icon without a glyph."""
        for module, enum in (("ControlCatalog", "ControlKind"), ("MaterialCatalog", "MaterialKind"),
                             ("ThemeCatalog", "Ink"), ("IconCatalog", "IconKind")):
            with self.subTest(enum=enum):
                source = (UI_STDLIB / f"{module}.btrc").read_text()
                values = re.findall(r"(\w+) = \d+", re.search(rf"enum {enum} : u8 \{{(.*?)\}}", source, re.S)[1])
                cases = "".join(f"\t\tcase {enum}.{value}: return 1;\n" for value in values[:-1])
                td, res = self._build_ui_prog(f"import Library.UI.{module};\n\n"
                                              f"i64 one({enum} kind) {{\n\tswitch (kind) {{\n{cases}\t}}\n}}\n\n"
                                              f"void main() {{ Console.print(one({enum}.{values[0]})); }}\n")
                td.cleanup()
                joined = "\n".join(res.diagnostics)
                self.assertIn(f"E0135: missing: '{enum}.{values[-1]}'", joined)
        with tempfile.TemporaryDirectory(prefix="btrc-ui-icons-") as raw:
            pkg = Path(raw) / "BadIcons"
            pkg.mkdir()
            (pkg / "btrc.toml").write_text(manifest("BadIcons", "Library.Core"))
            icons = (UI_STDLIB / "IconCatalog.btrc").read_text()
            self.assertEqual(icons.count('"E721", '), 1)
            (pkg / "IconCatalog.btrc").write_text(icons.replace('"E721", ', ""))
            (pkg / "Main.btrc").write_text("import BadIcons.IconCatalog;\nvoid main() {}\n")
            joined = "\n".join(build(pkg, self._store, jobs=2, check_only=True).diagnostics)
            self.assertIn("E0103: 'IconNames.IconNames' takes 5 arguments, not 4", joined)

    def test_catalogs_theme_wcag_and_hardware_agnosticism(self):
        """Verifies 20x9 controls, 4x9 services, 7x9 materials + Light/Dark tints, WCAG contrast, Corner, and refresh rate errors."""
        lines = self._run_ui_prog("""import Library.UI.Backends.NativeDispatch;
import Library.UI.ControlCatalog;
import Library.UI.IconCatalog;
import Library.UI.MaterialCatalog;
import Library.UI.ThemeCatalog;

void main() {
	bool countsOk = ControlKind.of(19) != null && ControlKind.of(20) == null && UIBackendKind.of(8) != null && UIBackendKind.of(9) == null && MaterialKind.of(6) != null && MaterialKind.of(7) == null && IconKind.of(24) != null && IconKind.of(25) == null;
	bool rolesOk = controlIsContainer(ControlKind.Grid) && controlIsContainer(ControlKind.Viewport) && !controlIsContainer(ControlKind.Button) && controlIsInteractive(ControlKind.Switch) && controlIsFocusable(ControlKind.TextField) && controlRole(ControlKind.Dialog) == "alertdialog";
	bool matOk = materialTint(ThemeMode.Light, MaterialKind.HUD) != materialTint(ThemeMode.Dark, MaterialKind.HUD) && materialTint(ThemeMode.Light, MaterialKind.Popover).r > 200 && materialTint(ThemeMode.Dark, MaterialKind.Popover).r < 60 && materialBlurPx(MaterialKind.Sidebar) > 0;
	bool wcagOk = verifyContrast(ThemeMode.Light) && verifyContrast(ThemeMode.Dark) && verifyContrast(ThemeMode.HighContrast) && themeMinContrast(ThemeMode.HighContrast) >= 7.0;
	bool tokensOk = STANDARD_PADDING == 12.0 && STANDARD_GAP == 8.0 && radiusPx(Corner.Small) == 4 && radiusPx(Corner.Full) >= 9999 && themeColor(ThemeMode.Dark, Ink.TextPrimary).contrast(themeColor(ThemeMode.Dark, Ink.Canvas)) >= 4.5;
	bool rateOk = Math.absFloat(displayRefreshPeriodMs(240.0) - (1000.0 / 240.0)) < 1e-9 && Math.absFloat(displayRefreshPeriodMs(144.0) - (1000.0 / 144.0)) < 1e-9;
	bool rejZero = false;
	bool rejNeg = false;
	bool rejNan = false;
	try { displayRefreshPeriodMs(0.0); } catch (InvalidArgumentError _e) { rejZero = true; }
	try { displayRefreshPeriodMs(-60.0); } catch (InvalidArgumentError _e) { rejNeg = true; }
	try { displayRefreshPeriodMs(Math.nan()); } catch (InvalidArgumentError _e) { rejNan = true; }
	Console.print(f"{countsOk}:{rolesOk}:{matOk}:{wcagOk}:{tokensOk}:{rateOk && rejZero && rejNeg && rejNan}");
}
""")
        self.assertEqual(lines, ["true:true:true:true:true:true"])

    def test_e0141_closes_obligations(self):
        """Enforces E0141 linear resource leak and double-close checks on UISession and LODRefinery."""
        leak_cases = (
            ("UiSessionLeak", """import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.Tree.ViewTree;
void main() { UISession ses = UISession.headless(64, 64, 144.0, ThemeMode.Dark); }
"""),
            ("UiSessionDoubleClose", """import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.Tree.ViewTree;
void main() {
	UISession ses = UISession.headless(64, 64, 144.0, ThemeMode.Dark);
	ses.close();
	ses.close();
}
"""),
            ("LodRefineryLeak", """import Library.Core.Concurrency.JobQueue;
import Library.UI.Virtual.LODRefinery;
void main() {
	LODRefinery<i64> r = LODRefinery<i64>(2, 2, 2, 2, JobGroup(1, 1), 0);
}
"""),
        )
        for name, src in leak_cases:
            with self.subTest(case=name):
                td, res = self._build_ui_prog(src, check_only=True)
                try:
                    self.assertTrue(res.diagnostics and all("E0141" in d for d in res.diagnostics), res.diagnostics)
                finally:
                    td.cleanup()

    def test_items_use_their_cells_again_and_keep_the_one_in_use(self):
        """A scroll makes no new cell. The cell that a person types in, or holds with the pointer, keeps its item meanwhile."""
        lines = self._run_ui_prog("""import Library.Core.Collections.Handle;
import Library.Core.Reactive.{State, StateList};
import Library.UI.Items.{Item, ItemLayout};
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.Session;
import Library.UI.View.UI;
import Library.UI.View.View;

/// The cells of `list` that can be seen, with their texts.
i64 seen(ControlHost host, View list, i64 first, i64 end) {
	i64 found = 0;
	Handle<View> cell = host.tree.firstChildOf(list.handle);
	while (!cell.isNone) {
		string text = host.tree.textOf(host.tree.firstChildOf(cell));
		for (i64 row = first; row < end; row += 1) {
			found += host.tree.isVisible(cell) && text == f"row-{row}" ? 1 : 0;
		}
		cell = host.tree.nextSiblingOf(cell);
	}
	return found;
}

void main() {
	UISession session = UISession.headless(200, 200, 120.0);
	try {
		ControlHost host = session.host;
		StateList<i64> numbers = StateList<i64>();
		for (i64 i = 0; i < 1000; i += 1) {
			numbers.add(i);
		}
		State<string> note = State("");
		i64 built = 0;
		View list = UI.items<i64>(numbers, (item) => {
			built += 1;
			return UI.row([UI.label(f"row-{item.value}"), UI.textField(note)]);
		}, ItemLayout.Rows(20.0));
		UI.window("Rows", 200, 200).body(list).mount(host);
		Function<void(i64)> scrollTo = (row) => {
			host.tree.setViewportCamera(list.handle, 0.0, f64(row) * 20.0);
			host.dispatchScroll(list.handle, 0.0, 0.0);
			session.sync();
		};
		Function<Handle<View>(string)> fieldOf = (text) => {
			Handle<View> cell = host.tree.firstChildOf(list.handle);
			while (!cell.isNone && host.tree.textOf(host.tree.firstChildOf(cell)) != text) {
				cell = host.tree.nextSiblingOf(cell);
			}
			return host.tree.nextSiblingOf(host.tree.firstChildOf(cell));
		};
		session.sync();
		i64 builtAtFirst = built;
		Console.print(f"at first: {seen(host, list, 0, 10)} of 10");
		host.setFocus(fieldOf("row-2"));
		host.capturedHandle = fieldOf("row-3");
		scrollTo(100);
		Console.print(f"far away: {seen(host, list, 100, 110)} of 10, in use {seen(host, list, 2, 4)}, others {seen(host, list, 0, 2) + seen(host, list, 4, 20)}");
		host.setFocus(Handle());
		scrollTo(200);
		Console.print(f"without the focus: {seen(host, list, 200, 210)} of 10, in use {seen(host, list, 2, 4)}");
		host.capturedHandle = Handle();
		scrollTo(300);
		Console.print(f"let go: {seen(host, list, 300, 310)} of 10, in use {seen(host, list, 2, 4)}");
		Console.print(f"at most two more cells: {built <= builtAtFirst + 2}");
	} finally {
		session.close();
	}
}
""")
        self.assertEqual(lines, ["at first: 10 of 10", "far away: 10 of 10, in use 2, others 0", "without the focus: 10 of 10, in use 1",
                                 "let go: 10 of 10, in use 0", "at most two more cells: true"])

    def test_unified_z_layered_grid_and_mount_once_reactive_bindings(self):
        """Tests unified Z-layered Grid (splits, responsive 12-col breakpoints, HUD invariance, zero rebuilds, snapping), and bindings that show states and end with their nodes."""
        lines = self._run_ui_prog("""import Library.Core.Collections.Handle;
import Library.Core.Reactive.Bindings;
import Library.Core.Reactive.State;
import Library.UI.Backends.DrawnUIBackend;
import Library.UI.ControlCatalog;
import Library.Geometry.{Point, Rect};
import Library.UI.Input.Drag;
import Library.UI.Layout.GridTrack;
import Library.UI.Layout.LayoutEngine;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.Session;
import Library.UI.Tree.ViewTree;
import Library.UI.View.View;

void main() {
	DrawnUIBackend be = DrawnUIBackend(1200, 600, ThemeMode.Dark, 2.0);
	ControlHost host = ControlHost(be, 64);
	host.backingScale = 2.0;
	ViewTree tree = host.tree;

	Handle<View> win = host.createNode(ControlKind.Window, "win");
	Handle<View> grid = host.createNode(ControlKind.Grid, "zgrid");
	tree.setFlexGrow(grid, 1.0);
	Vector<GridTrack> single = Vector<GridTrack>(1);
	single.push(GridTrack.fr(1.0));
	tree.setGridTrackColumns(grid, single, 0.0); tree.setGridTrackRows(grid, single, 0.0);
	Handle<View> stage = host.createNode(ControlKind.Canvas, "stage");
	tree.setGridPlacement(stage, 0, 0, 1, 1); tree.setZIndex(stage, 0);
	Handle<View> hud = host.createNode(ControlKind.Surface, "hud");
	tree.setGridPlacement(hud, 0, 0, 1, 1); tree.setZIndex(hud, 10); tree.setPreferredSize(hud, 200.0, 40.0);
	host.appendChild(win, grid); host.appendChild(grid, stage); host.appendChild(grid, hud);
	host.syncFrame(1000.0, 500.0);
	Rect? stBefore = host.layout.frame.rectOf(tree, stage);
	tree.setVisible(hud, false); host.syncFrame(1000.0, 500.0);
	Rect? stAfter = host.layout.frame.rectOf(tree, stage);
	bool zHUDInvariant = stBefore != null && stAfter != null && Math.absFloat(stBefore.width - 1000.0) < 0.01 && Math.absFloat(stAfter.width - stBefore.width) < 0.01 && Math.absFloat(stAfter.height - stBefore.height) < 0.01;
	Handle<View> split = host.createNode(ControlKind.Grid, "split");
	Vector<GridTrack> spCols = Vector<GridTrack>(2);
	spCols.push(GridTrack.fr(0.3, 100.0, 900.0, true)); spCols.push(GridTrack.fr(0.7, 100.0, 900.0, true));
	tree.setGridTrackColumns(split, spCols, 0.0); tree.setGridTrackRows(split, single, 0.0);
	Handle<View> left = host.createNode(ControlKind.Surface, "left");
	Handle<View> right = host.createNode(ControlKind.Surface, "right");
	tree.setGridPlacement(left, 0, 0, 1, 1); tree.setGridPlacement(right, 1, 0, 1, 1);
	host.appendChild(split, left); host.appendChild(split, right);
	host.root = split; host.syncFrame(1000.0, 400.0);
	f64 leftW0 = host.layout.frame.rectOf(tree, left).width || 0.0;
	tree.dragGridDivider(split, false, 0, 100.0, 1000.0); host.syncFrame(1000.0, 400.0);
	f64 leftW1 = host.layout.frame.rectOf(tree, left).width || 0.0;
	bool splitOk = Math.absFloat(leftW0 - 300.0) < 1.0 && Math.absFloat(leftW1 - 400.0) < 1.0 && host.viewRebuilds == 0;
	Handle<View> resp = host.createNode(ControlKind.Grid, "resp");
	Vector<GridBreakpoint> bps = Vector<GridBreakpoint>(3);
	bps.push(GridBreakpoint(0.0, 4, 0.0)); bps.push(GridBreakpoint(640.0, 8, 0.0)); bps.push(GridBreakpoint(1024.0, 12, 0.0));
	tree.setGridBreakpoints(resp, bps);
	Handle<View> tile = host.createNode(ControlKind.Surface, "tile");
	tree.setGridPlacement(tile, 0, 0, 2, 1);
	host.appendChild(resp, tile); host.root = resp;
	host.syncFrame(400.0, 200.0); f64 wSmall = host.layout.frame.rectOf(tree, tile).width || 0.0;
	host.syncFrame(800.0, 200.0); f64 wMed = host.layout.frame.rectOf(tree, tile).width || 0.0;
	host.syncFrame(1200.0, 200.0); f64 wLarge = host.layout.frame.rectOf(tree, tile).width || 0.0;
	Handle<View> wg = host.createNode(ControlKind.Grid, "wg");
	Vector<GridTrack> c3 = Vector<GridTrack>(3);
	c3.push(GridTrack.fr(1.0)); c3.push(GridTrack.fr(1.0)); c3.push(GridTrack.fr(1.0));
	tree.setGridTrackColumns(wg, c3, 0.0);
	Handle<View> w1 = host.createNode(ControlKind.Surface, "w1");
	Handle<View> w2 = host.createNode(ControlKind.Surface, "w2");
	tree.setPreferredSize(w1, 0.0, 40.0); tree.setPreferredSize(w2, 0.0, 40.0);
	tree.setGridPlacement(w1, -1, -1, 2, 1); tree.setGridPlacement(w2, -1, -1, 2, 1);
	host.appendChild(wg, w1); host.appendChild(wg, w2);
	host.root = wg; host.syncFrame(300.0, 200.0);
	Rect? rW2 = host.layout.frame.rectOf(tree, w2);
	bool wrapOk = rW2 != null && Math.absFloat(rW2.x) < 0.6 && rW2.y >= 39.5 && Math.absFloat(rW2.width - 200.0) < 0.6;
	bool bpOk = Math.absFloat(wSmall - 200.0) < 0.6 && Math.absFloat(wMed - 200.0) < 0.6 && Math.absFloat(wLarge - 200.0) < 0.6 && wrapOk && snapToBackingScale(10.3, 2.0) == 10.5;

	// 4. Bindings that show states, and end with their nodes.
	State<i64> count = State(5);
	Computed<string> summary = Computed(() => f"items={count.value}");
	State<f64> gain = State(0.25);
	Handle<View> lbl = host.createNode(ControlKind.Label, "reactLbl");
	Handle<View> sld = host.createNode(ControlKind.Slider, "reactSld");
	tree.setRange(sld, 0.0, 1.0);
	i64 userSliderCalls = 0;
	host.onSliderChanged(sld, (Handle<View> _h, f64 _v, DragPhase _c) => { userSliderCalls += 1; });
	host.bind(lbl, (live) => { live.tree.setText(lbl, summary.value); });
	host.bind(sld, (live) => { live.tree.setValue(sld, gain.value); });
	bool initBound = tree.textOf(lbl) == "items=5" && Math.absFloat(tree.valueOf(sld) - 0.25) < 1e-6 && tree.bindingCountOf(lbl) == 1;
	count.value = 42;
	gain.value = 0.75;
	bool ranBoth = host.bindings.runChanged() == 2;
	bool liveUpdated = ranBoth && tree.textOf(lbl) == "items=42" && Math.absFloat(tree.valueOf(sld) - 0.75) < 1e-6 && userSliderCalls == 0;
	host.destroySubtree(lbl);
	count.value = 99;
	bool endedWithNode = host.bindings.runChanged() == 0;
	// A session that is closed ends its bindings, so a later write runs none.
	State<i64> cCount = State(1);
	Computed<i64> cTwice = Computed(() => cCount.value * 2);
	i64 closeFires = 0;
	Handle<View> cLbl = Handle();
	i64 firesBeforeClose = 0;
	ViewTree? closeTree = null;
	Bindings? closeBindings = null;
	UISession closeSes = UISession.headless(120, 80, 144.0, ThemeMode.Dark);
	try {
		closeTree = closeSes.tree;
		closeBindings = closeSes.host.bindings;
		Handle<View> cWin = closeSes.host.createNode(ControlKind.Window, "cw");
		cLbl = closeSes.host.createNode(ControlKind.Label, "cl");
		closeSes.host.appendChild(cWin, cLbl);
		closeSes.host.bind(cLbl, (live) => { closeFires += 1; live.tree.setText(cLbl, f"{cTwice.value}"); });
		cCount.value = 3;
		closeSes.host.bindings.runChanged();
		firesBeforeClose = closeFires;
	} finally { closeSes.close(); }
	cCount.value = 9;
	bool noneLeft = closeBindings != null && closeBindings.runChanged() == 0 && firesBeforeClose == 2;
	bool cleanedUp = endedWithNode && noneLeft && !tree.isValid(lbl) && tree.bindingCountOf(lbl) == 0 && closeTree != null && !closeTree.isValid(cLbl) && closeTree.bindingCountOf(cLbl) == 0 && closeFires == firesBeforeClose;
	Console.print(f"{zHUDInvariant}:{splitOk}:{bpOk}:{initBound && liveUpdated && cleanedUp}");
}
""")
        self.assertEqual(lines, ["true:true:true:true"])

    def test_items_1m_rows_camera2d_and_physical_lod_refinery(self):
        """Verifies `UI.items` over 1,000,000 rows (viewport-relative coords), `PanZoom` and physical-pixel LODRefinery."""
        lines = self._run_ui_prog("""import Library.Core.Collections.Handle;
import Library.Core.Concurrency.JobQueue;
import Library.Core.Reactive.{State, StateList};
import Library.Geometry.{PanZoom, Point, Rect};
import Library.Image.Color;
import Library.UI.Items.{Item, ItemLayout};
import Library.UI.ThemeCatalog;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.Session;
import Library.UI.View.UI;
import Library.UI.View.View;
import Library.UI.Virtual.LODRefinery;

void main() {
	UISession session = UISession.headless(640, 480, 120.0, ThemeMode.Dark, 2.0);
	bool millionOk = false;
	try {
		ControlHost host = session.host;
		Vector<i64> many = Vector<i64>(1000000);
		for (i64 i = 0; i < 1000000; i += 1) {
			many.push(i);
		}
		StateList<i64> numbers = StateList<i64>(many);
		State<string> note = State("");
		i64 built = 0;
		View list = UI.items<i64>(numbers, (item) => {
			built += 1;
			return UI.textField(note).describe(f"#{item.index}");
		}, ItemLayout.Rows(32.0));
		UI.window("Rows", 640, 480).body(list).mount(host);
		session.sync();
		Function<void(i64)> scrollTo = (row) => {
			host.tree.setViewportCamera(list.handle, 0.0, f64(row) * 32.0);
			host.dispatchScroll(list.handle, 0.0, 0.0);
			session.sync();
		};
		Function<Rect?(string)> placeOf = (name) => {
			Handle<View> cell = host.tree.firstChildOf(list.handle);
			while (!cell.isNone && (!host.tree.isVisible(cell) || host.tree.ariaLabelOf(cell) != name)) {
				cell = host.tree.nextSiblingOf(cell);
			}
			return cell.isNone ? null : host.layout.frame.rectOf(host.tree, cell);
		};
		scrollTo(999500);
		Rect? top = placeOf("#999500");
		// The row that a person types in is kept when it's scrolled away, above the others, and never over them.
		Handle<View> cell = host.tree.firstChildOf(list.handle);
		while (host.tree.ariaLabelOf(cell) != "#999500") {
			cell = host.tree.nextSiblingOf(cell);
		}
		host.setFocus(cell);
		scrollTo(999520);
		Rect? kept = placeOf("#999500");
		millionOk = built <= 25 && top != null && Math.absFloat(top.y) < 1.0 && top.height == 32.0 && kept != null && kept.y < -100.0;
	} finally {
		session.close();
	}

	// PanZoom2D camera anchor invariance + value-struct copy independence & plain POD storage.
	PanZoom cam = PanZoom(10.0, 20.0, 1.0);
	PanZoom camCopy = cam;
	camCopy.panBy(99.0, 99.0);
	Point before = cam.toContent(Point(200.0, 150.0));
	cam.zoomAt(2.5, Point(200.0, 150.0));
	Point after = cam.toContent(Point(200.0, 150.0));
	MemoryRange<Rect> rectBuf = MemoryRange.allocate<Rect>(1);
	rectBuf[0] = Rect(1.0, 2.0, 3.0, 4.0);
	MemoryRange<Color> tcBuf = MemoryRange.allocate<Color>(1);
	tcBuf[0] = themeColor(ThemeMode.Dark, Ink.Accent);
	bool camOk = before.equalsApprox(after, 1e-6) && Math.absFloat(cam.zoom - 2.5) < 1e-6 && Math.absFloat(camCopy.x - 109.0) < 1e-6 && rectBuf[0] == Rect(1.0, 2.0, 3.0, 4.0) && f"{rectBuf[0]}".startsWith("Rect(") && tcBuf[0] == themeColor(ThemeMode.Dark, Ink.Accent) && f"{tcBuf[0]}" == "#4C9AFF";

	// Physical-pixel LODRefinery (LODStage.Full in the jobs of a JobGroup).
	i64 physPx = lodTargetPhysicalPixels(160.0, 1.5, 2.0);
	bool lodOk = false;
	{
		LODRefinery<i64> ref = LODRefinery<i64>(4, 4, 4, 4, JobGroup(2, 2), 0);
		try {
			ref.setVisibleWindow(0, 16);
			ref.requestRefinePhysical(7, LODStage.Full, 0, 160.0, 1.5, 2.0, (i64 px) => px * 2);
			for (i64 t = 0; t < 4000; t += 1) {
				ref.drainCompleted(16);
				var (st, v) = ref.bestAvailable(7);
				if (st == LODStage.Full && v == 960) {
					lodOk = true;
					break;
				}
			}
			ref.cancelStaleWork();
		} finally { ref.close(); }
	}

	Console.print(f"{millionOk}:{camOk}:{physPx == 480 && lodOk}");
}
""")
        self.assertEqual(lines, ["true:true:true"])

    def test_animator_gesture_keymap_and_command_dispatcher(self):
        """Tests @realtime Animator (spring velocity interrupt, bezier, arbitrary VRR dt, Reduce Motion) and Gesture/Keymap/Commands."""
        lines = self._run_ui_prog("""import Library.Commands.{Command, Commands};
import Library.Core.Collections.Handle;
import Library.Core.Data.JSON;
import Library.UI.ControlCatalog;
import Library.UI.Input.GestureRecognizer;
import Library.UI.Input.Keymap;
import Library.UI.Inspection;
import Library.UI.Motion.Animator;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.Tree.ViewTree;
import Library.UI.View.View;

@realtime f64 stepRealtime(Animator a, i64 slot, f64 dt) {
	a.tick(dt);
	return a.valueOf(slot);
}

void main() {
	// 1. Animator: spring interrupt preserving velocity, arbitrary 240Hz/360Hz/VRR dt, cubic bezier, Reduce Motion snap.
	Animator anim = Animator(16);
	i64 spSlot = anim.animateSpring(Handle(10), 1, 0.0, 100.0, Spring.snappy());
	for (i64 i = 0; i < 12; i += 1) {
		stepRealtime(anim, spSlot, 1.0 / 240.0);
	}
	f64 vMid = anim.velocityOf(spSlot);
	f64 xMid = anim.valueOf(spSlot);
	// Retarget mid-flight: velocity must be preserved smoothly (no discontinuity).
	i64 spSlot2 = anim.animateSpring(Handle(10), 1, 0.0, 20.0, Spring.snappy());
	bool interruptOk = spSlot2 == spSlot && vMid > 50.0 && Math.absFloat(anim.velocityOf(spSlot) - vMid) < 1e-6 && Math.absFloat(anim.valueOf(spSlot) - xMid) < 1e-6;
	// Advance with mixed VRR dt until settled and reclaimed.
	for (i64 i = 0; i < 400; i += 1) {
		f64 dt = (i % 3 == 0) ? (1.0 / 360.0) : ((i % 3 == 1) ? (1.0 / 144.0) : (1.0 / 90.0));
		anim.tick(dt);
	}
	bool settledOk = anim.activeCount == 0 && anim.endedCount >= 1;
	i64 bzSlot = anim.animateEasing(Handle(20), 2, 0.0, 50.0, Easing.easeInOut(0.2));
	anim.tick(0.1);
	f64 bzMid = anim.valueOf(bzSlot);
	anim.tick(0.15);
	bool bezierOk = bzMid > 15.0 && bzMid < 35.0 && anim.activeCount == 0;
	// Strongly overdamped spring (zeta = 50) rationalizes roots without cancellation or NaN.
	i64 odSlot = anim.animateSpring(Handle(25), 2, 0.0, 100.0, Spring(100.0, 1000.0, 1.0));
	for (i64 i = 0; i < 60; i += 1) { anim.tick(0.05); }
	f64 odVal = anim.valueOf(odSlot);
	bool overdampOk = Math.isFinite(odVal) && odVal > 20.0 && odVal <= 100.01;
	anim.reduceMotion = true;
	i64 rmSlot = anim.animateSpring(Handle(30), 3, 0.0, 1.0, Spring.gentle());
	i64 rmSlot2 = anim.animateEasing(Handle(31), 3, 0.0, 2.0, Easing.linear(0.2));
	MemoryRange<Spring> spBuf = MemoryRange.allocate<Spring>(1);
	spBuf[0] = Spring.snappy();
	Vector<Easing> bzBuf = [Easing.easeInOut(0.2)];
	bool reduceOk = anim.activeCount == 0 && rmSlot != rmSlot2 && Math.absFloat(anim.valueOf(rmSlot) - 1.0) < 1e-9 && Math.absFloat(anim.valueOf(rmSlot2) - 2.0) < 1e-9 && overdampOk && spBuf[0].stiffness == 420.0 && bzBuf[0].seconds == 0.2;

	// 2. GestureRecognizer (ns timestamps, Option fine 0.1x, live preview -> 1 coalesced Command undo -> Escape cancel) + Keymap Primary+.
	UISession ses = UISession.headless(320, 200, 240.0, ThemeMode.Dark, 1.0, 32, true);
	bool inputOk = false;
	try {
		f64 modelVal = 50.0;
		Handle<View> sld = ses.host.createNode(ControlKind.Slider, "gain");
		ses.tree.setRange(sld, 0.0, 100.0);
		ses.tree.setValue(sld, modelVal);
		Commands cmds = ses.commands;
		ViewTree sesTree = ses.tree;
		cmds.register(Command("param.setGain", "Set Gain", parameters = [CommandParameter("v", ParameterKind.Number)]), (args) => {
			f64 prev = modelVal;
			f64 next = args.number("v");
			modelVal = next;
			sesTree.setValue(sld, next);
			cmds.record(() => {
				modelVal = prev;
				sesTree.setValue(sld, prev);
			}, () => {
				modelVal = next;
				sesTree.setValue(sld, next);
			});
			return JSONValue.Number(next);
		});
		GestureRecognizer g = ses.gestures;
		// Live drag with Option fine 0.1x -> preview -> commit -> 1 undo entry!
		g.pointerDown(sld, 10.0, 100.0, 50.0, 0.0, 100.0, 1.0);
		GestureActionKind a1 = g.pointerMove(10.0, 70.0, false);
		f64 v1 = g.previewValue;
		GestureActionKind a2 = g.pointerMove(10.0, 60.0, true);
		f64 v2 = g.previewValue;
		GestureActionKind aUp = g.pointerUp(10.0, 60.0, 1030000000);
		ses.commands.execute("param.setGain", {"v": JSONValue.Number(g.previewValue)});
		bool dragCommitOk = a1 == GestureActionKind.DragPreview && a2 == GestureActionKind.DragPreview && aUp == GestureActionKind.DragCommit && Math.absFloat(v1 - 80.0) < 0.01 && Math.absFloat((v2 - v1) - 1.0) < 0.01 && ses.commands.undoCount == 1;
		// Keymap built-in Primary+Z (Cmd+Z on Apple) undoes the coalesced gesture!
		bool undoKey = ses.dispatchEvent(UISyntheticEvent.KeyPress("Primary+Z"));
		bool undoRestored = undoKey && Math.absFloat(modelVal - 50.0) < 1e-6;
		// Escape cancel during drag reverts preview cleanly.
		g.pointerDown(sld, 10.0, 100.0, 50.0, 0.0, 100.0, 1.0);
		g.pointerMove(10.0, 80.0, false);
		bool escOk = ses.dispatchEvent(UISyntheticEvent.KeyPress("Escape")) && Math.absFloat(g.previewValue - 50.0) < 1e-6;
		KeyChord kChord = KeyChord.parse("Primary+K") || KeyChord(KeyName.of("k"));
		inputOk = dragCommitOk && undoRestored && escOk && kChord.format(true) == "Cmd+K" && kChord.format(false) == "Ctrl+K";
	} finally { ses.close(); }
	Console.print(f"{interruptOk}:{settledOk}:{bezierOk}:{reduceOk}:{inputOk}");
}
""")
        self.assertEqual(lines, ["true:true:true:true:true"])

    def test_gpu_sdf_rgba_frame_scaling_and_inspection_contract(self):
        """Tests DrawnUIBackend's frames at 1x & 2x backingScale, Light vs Dark tints, undo pixel restore, and UIInspectNode.parentHandle."""
        lines = self._run_ui_prog("""import Library.Commands.{Command, Commands};
import Library.Core.Collections.Handle;
import Library.Core.Data.JSON;
import Library.Image.Image;
import Library.UI.ControlCatalog;
import Library.UI.Inspection;
import Library.UI.MaterialCatalog;
import Library.UI.FrameBuffer;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.Tree.ViewTree;
import Library.UI.View.View;

Image shot(UISession ses) { FrameBuffer into = FrameBuffer(); ses.captureFrame(into); return into.copy(); }
void main() {
	UISession ses = UISession.headless(240, 160, 144.0, ThemeMode.Dark, 1.0, 32, true);
	try {
		ViewTree tree = ses.tree;
		Handle<View> win = ses.host.createNode(ControlKind.Window, "win");
		tree.setPaddingUniform(win, 10.0);
		tree.setGap(win, 8.0);
		Handle<View> surf = ses.host.createNode(ControlKind.Surface, "bar");
		tree.setMaterial(surf, MaterialKind.HUD);
		tree.setPreferredSize(surf, 200.0, 40.0);
		Handle<View> btn = ses.host.createNode(ControlKind.Button, "go");
		tree.setTitle(btn, "RUN");
		tree.setPreferredSize(btn, 90.0, 28.0);
		Handle<View> sw = ses.host.createNode(ControlKind.Switch, "sw");
		tree.setPreferredSize(sw, 44.0, 24.0);
		Handle<View> hiddenChild = ses.host.createNode(ControlKind.Label, "hid");
		tree.setVisible(hiddenChild, false);
		ses.host.appendChild(win, surf);
		ses.host.appendChild(surf, btn);
		ses.host.appendChild(win, sw);
		ses.host.appendChild(win, hiddenChild);

		Commands sesCmds = ses.commands;
		sesCmds.action("demo.toggle", "Toggle", () => {
			bool prev = tree.isChecked(sw);
			tree.setChecked(sw, !prev);
			sesCmds.record(() => { tree.setChecked(sw, prev); }, () => { tree.setChecked(sw, !prev); });
		});
		ses.host.onClick(btn, (Handle<View> _h) => { sesCmds.execute("demo.toggle"); });
		ses.sync();

		// 1. Focus button and capture 1x Dark baseline + verify clone isolation.
		ses.host.setFocus(btn);
		Image dark1x = shot(ses);
		u8 orig0 = dark1x.bytes[0];
		dark1x.bytes[0] = u8(orig0 ^ 0xFF);
		Image dark1xClean = shot(ses);
		bool isoOk = dark1xClean.bytes[0] == orig0 && dark1xClean.width == 240 && dark1xClean.height == 160 && dark1xClean.backingScale == 1.0;

		// 2. Click button -> pixels change; undo -> exact byte-for-byte restore!
		ses.dispatchEvent(UISyntheticEvent.Click(btn));
		Image afterClick = shot(ses);
		i64 clickDiff = dark1xClean.differingPixels(afterClick);
		ses.commands.undo();
		Image afterUndo = shot(ses);
		bool undoOk = clickDiff > 50 && dark1xClean.differingPixels(afterUndo) == 0;

		// 3. Switch Light vs Dark -> Light material tint renders distinctly.
		ses.dispatchEvent(UISyntheticEvent.SetTheme(ThemeMode.Light));
		Image light1x = shot(ses);
		bool themeDiffOk = dark1xClean.differingPixels(light1x) > 5000 && ses.themeMode == ThemeMode.Light;

		// 4. Scale to 2x backingScale (1.0 / backingScale AA feather, 480x320 physical pixels) and inspect frozen S2A<->S2B contract.
		ses.dispatchEvent(UISyntheticEvent.SetScale(2.0));
		Image light2x = shot(ses);
		Image blank2x = Image.allocate(480, 320).forDisplay(2.0);
		blank2x.fill(themeColor(ThemeMode.Light, Ink.Canvas));
		bool scaleOk = light2x.width == 480 && light2x.height == 320 && light2x.backingScale == 2.0 && ses.backingScale == 2.0 && light2x.differingPixels(blank2x) > 5000;

		Vector<UIInspectNode> nodes = ses.inspectTree();
		UIInspectNode? winSnap = ses.inspectNode(win);
		UIInspectNode? btnSnap = ses.inspectNode(btn);
		UIInspectNode? hidSnap = ses.inspectNode(hiddenChild);
		bool inspectOk = nodes.length == 4 && winSnap != null && winSnap.parentHandle.isNone && btnSnap != null && btnSnap.parentHandle == surf && btnSnap.fontSize > 0.0 && btnSnap.foreground != null && btnSnap.background != null && hidSnap != null && hidSnap.parentHandle == win && !hidSnap.visible && ses.viewRebuildCount == 0;
		Console.print(f"{isoOk}:{undoOk}:{themeDiffOk}:{scaleOk}:{inspectOk}");
	} finally { ses.close(); }
}
""")
        self.assertEqual(lines, ["true:true:true:true:true"])

    def test_all_composed_scaffolds_with_distinct_tag_prefixes(self):
        """A screen of all that `UI` puts together from other views: two cards made by one function of the app, columns, a form,
        a bar, a popover, a dialog and a curve. A person uses each."""
        lines = self._run_ui_prog("""import Library.Commands.{Command, Commands, Field, Parameter};
import Library.Core.Collections.Handle;
import Library.Core.Math.Curve;
import Library.Core.Math.ParameterRange;
import Library.Core.Reactive.State;
import Library.Geometry.Rect;
import Library.Image.Color;
import Library.UI.ControlCatalog;
import Library.UI.Inspection;
import Library.UI.Layout.GridTrack;
import Library.UI.MaterialCatalog;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.NodeStorage;
import Library.UI.Layout.LayoutAlign;
import Library.UI.Tree.Session;
import Library.UI.View.UI;
import Library.UI.View.View;

/// A card of the app: a title, a state in the color of its tone, and what was measured.
View card(string name, string title, @lazy @ui Function<string()> state, Ink tone, Vector<View> metrics) {
	View heading = UI.row([UI.label(title).font(Font.Headline).grow(), UI.label(state()).color(tone).id(f"{name}.state")]);
	return UI.surface(UI.column([heading, UI.form(metrics).id(f"{name}.metrics")]), MaterialKind.Sidebar).id(name);
}

f64 widthOf(UISession session, View view) {
	Rect? frame = session.host.layout.frame.rectOf(session.tree, view.handle);
	return frame != null ? frame.width : 0.0;
}

/// Drags in `view` from one place to another, both as parts of its width and height, and lets go.
void drag(UISession session, View view, (f64, f64) from, (f64, f64) to) {
	Rect? frame = session.host.layout.frame.rectOf(session.tree, view.handle);
	if (frame != null) {
		var (x0, y0) = from;
		var (x1, y1) = to;
		session.dispatchEvent(UISyntheticEvent.Drag(view.handle, frame.x + x0 * frame.width, frame.y + y0 * frame.height, frame.x + x1 * frame.width, frame.y + y1 * frame.height, false, true));
		session.sync();
	}
}

void main() {
	UISession session = UISession.headless(1200, 800, 120.0, ThemeMode.Light, initialCapacity = 256);
	try {
		ControlHost host = session.host;
		Commands commands = session.commands;
		i64 runs = 0;
		commands.action("app.export", "Export project", () => { runs += 1; });
		Parameter gain = commands.number("app.gain", "Gain", 0.5, unit = Unit.Percent);
		Parameter pitch = commands.number("app.pitch", "Pitch", 1000.0, 20.0, 20000.0, Unit.Hertz, Taper.Logarithmic);
		Flag bypass = commands.flag("app.bypass", "Bypass");
		Choice mode = commands.choice("app.mode", "Mode", ["Fast", "Fine"]);
		Text name = commands.text("app.name", "Name", "Track 1");
		State<string> status = State("Ready");
		State<bool> isOpen = State(true);
		State<bool> asks = State(false);
		State<Curve> tones = State(Curve.through([(0.0, 0.0), (1.0, 1.0)]));

		// Splits, zoomed views, pictures and the command palette are in test_ui_screens.py, and items in test_ui_items.py.
		Vector<View> cards = [
			card("engine", "Engine", "OK", Ink.Success, [UI.label("1.2 ms").labeled("Latency")]),
			card("network", "Network", "Slow", Ink.Warning, [])
		];
		View flowing = UI.columns([GridBreakpoint(0.0, 4, 0.0), GridBreakpoint(640.0, 8, 0.0), GridBreakpoint(1024.0, 12, 0.0)], cards);
		View curve = UI.curveEditor(tones).size(200.0, 200.0);
		View dial = UI.slider(pitch);
		View level = UI.slider(gain);
		View settings = UI.form([
			UI.section("Parameters", [level, UI.toggle(bypass), UI.picker(mode), UI.textField(name)]),
			UI.section("Pitch", [UI.column([dial, UI.label(pitch.text).font(Font.Caption).id("pitch.text")])])
		]);
		View bar = UI.surface(UI.row([UI.label(status.value).font(Font.Caption).id("status").grow()]), MaterialKind.Toolbar).height(26.0);
		View tray = UI.popover(UI.column([UI.label("Sync"), UI.label(status.value)]), isOpen).size(280.0, 120.0);
		View sheet = UI.dialog(UI.column([UI.label("Export").color(Ink.TextPrimary).id("sheet.title"), UI.toggle(bypass)]).size(300.0, 100.0), asks);
		UI.window("App", 1200, 800).body(UI.layers([UI.column([flowing, curve, settings, bar]), tray.align(LayoutAlign.End), sheet])).mount(host);
		session.sync();

		// Columns: four, eight and twelve of them, each a hundred wide.
		bool columnsOk = true;
		Vector<f64> widths = [400.0, 800.0, 1200.0];
		for width in widths {
			session.dispatchEvent(UISyntheticEvent.Resize(width, 800.0));
			columnsOk = columnsOk && Math.absFloat(widthOf(session, cards[0]) - 100.0) < 0.6;
		}

		// A dialog and a popover are there while their state says so, and both follow the theme.
		bool wasHidden = !session.tree.isVisible(sheet.handle);
		asks.value = true;
		isOpen.value = false;
		session.sync();
		Handle<View> title = session.tree.findByTag("sheet.title");
		Color light = session.tree.foregroundOf(title) || Color.transparent;
		session.dispatchEvent(UISyntheticEvent.SetTheme(ThemeMode.Dark));
		session.sync();
		Color dark = session.tree.foregroundOf(title) || Color.transparent;
		bool overlaysOk = wasHidden && session.tree.isVisible(sheet.handle) && !session.tree.isVisible(tray.handle) && light != dark;
		asks.value = false;
		session.sync();

		// A drag on the line makes a point, and one on a point moves it. Its neighbors stay on their sides.
		drag(session, curve, (0.5, 0.5), (0.5, 0.2));
		MemoryRange<f64> table = MemoryRange.allocate<f64>(17);
		tones.value.fill<f64>(0.0, 1.0 / 16.0, table);
		bool rises = true;
		for (i64 i = 1; i < table.length; i += 1) {
			rises = rises && table[i] + 1e-9 >= table[i - 1];
		}
		bool curveOk = tones.value.length == 3 && rises && Math.absFloat(tones.value.at(0.5) - 0.8) < 0.02;
		drag(session, curve, (0.5, 0.21), (0.97, 0.5));
		Vector<CurvePoint> points = tones.value.points;
		curveOk = curveOk && points.length == 3 && points[0].x < points[1].x && points[1].x < points[2].x;
		drag(session, curve, (0.97, 0.5), (0.5, 3.0));
		curveOk = curveOk && tones.value.length == 2;
		drag(session, curve, (0.3, 0.7), (0.3, 0.1));
		session.dispatchEvent(UISyntheticEvent.DoubleClick(curve.handle));
		curveOk = curveOk && tones.value.length == 2 && Math.absFloat(tones.value.at(0.3) - 0.3) < 1e-9;

		// A slow drag of a slider goes up a little, and a double click takes it back.
		session.dispatchEvent(UISyntheticEvent.Drag(dial.handle, 0.0, 0.0, 0.0, -18.0, true, true));
		f64 fine = pitch.value;
		session.dispatchEvent(UISyntheticEvent.DoubleClick(dial.handle));
		session.sync();
		bool sliderOk = fine > 1000.0 && fine < 1100.0 && Math.absFloat(pitch.value - 1000.0) < 1e-3 && session.tree.textOf(session.tree.findByTag("pitch.text")) == "1 kHz";
		commands.execute("app.export");
		status.value = "Running";
		session.sync();

		Handle<View> good = session.tree.findByTag("engine.state");
		Handle<View> slow = session.tree.findByTag("network.state");
		bool cardsOk = good != slow && session.tree.foregroundOf(good) != session.tree.foregroundOf(slow) && session.tree.childCountOf(session.tree.findByTag("engine.metrics")) == 2;
		bool settingsOk = sliderOk && runs == 1 && session.tree.textOf(session.tree.findByTag("status")) == "Running" && session.tree.nodeCount >= 40;
		Console.print(f"{columnsOk}:{overlaysOk}:{curveOk}:{cardsOk}:{settingsOk}");
	} finally {
		session.close();
	}
}
""")
        self.assertEqual(lines, ["true:true:true:true:true"])

    @live_macos
    def test_macos_live_appkit_backend(self):
        """Compiles, links, and runs live macOS AppKitBackend: NSSwitch, NSVisualEffectView+NSAppearance, NSScrollView, BtrcUiFlippedView, CATransaction setFrame: (zero Auto Layout)."""
        lines = self._run_ui_prog("""import Library.UI.Backends.AppKitBackend;
import Library.Core.Collections.Handle;
import Library.UI.ControlCatalog;
import Library.Geometry.Rect;
import Library.UI.View.View;
import Library.UI.Virtual.ViewportMode;
import Library.UI.MaterialCatalog;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.NodeStorage;
import Library.UI.Layout.LayoutAlign;
import Library.UI.Tree.ViewTree;

void main() {
	bool probeOk = probeAppKitRuntime();
	var (scale, hz) = queryMainDisplayMetrics();
	bool metricsOk = scale > 0.0 && (hz == null || hz > 0.0);
	AppKitBackend be = AppKitBackend(ThemeMode.Dark);
	ControlHost? hostRef = null;
	bool liveOk = false;
	bool closedGuardOk = false;
	try {
		ControlHost host = ControlHost(be, 32);
		hostRef = host;
		ViewTree tree = host.tree;
		Handle<View> win = host.createNode(ControlKind.Window, "win");
		tree.setPadding(win, 10.0, 20.0, 10.0, 10.0);
		tree.setAlign(win, LayoutAlign.Start);
		Handle<View> box = host.createNode(ControlKind.Grid, "box");
		tree.setPadding(box, 15.0, 25.0, 5.0, 5.0);
		tree.setAlign(box, LayoutAlign.Start);
		tree.setPreferredSize(box, 240.0, 200.0);
		Handle<View> mat = host.createNode(ControlKind.Surface, "glass");
		tree.setMaterial(mat, MaterialKind.HUD);
		tree.setPreferredSize(mat, 100.0, 40.0);
		Handle<View> sw = host.createNode(ControlKind.Switch, "sw");
		tree.setChecked(sw, true);
		tree.setPreferredSize(sw, 44.0, 24.0);
		Handle<View> vp = host.createNode(ControlKind.Viewport, "vp");
		tree.setViewportMode(vp, ViewportMode.PanZoom2D);
		tree.setViewportContentSize(vp, 800.0, 600.0);
		tree.setPreferredSize(vp, 180.0, 100.0);
		Handle<View> vpChild = host.createNode(ControlKind.Label, "vpChild");
		tree.setPreferredSize(vpChild, 80.0, 24.0);
		tree.setLocalPosition(vpChild, 10.0, 20.0);
		host.appendChild(win, box);
		host.appendChild(box, mat);
		host.appendChild(box, sw);
		host.appendChild(box, vp);
		host.appendChild(vp, vpChild);
		host.syncFrame(400.0, 320.0);

		Rect? mf = be.nativeFrameOf(mat);
		bool coordsOk = mf != null && Math.absFloat(mf.x - 15.0) < 0.01 && Math.absFloat(mf.y - 25.0) < 0.01 && Math.absFloat(mf.width - 100.0) < 0.01 && Math.absFloat(mf.height - 40.0) < 0.01;
		bool swOn = be.nativeSwitchStateOf(sw) == true;
		tree.setChecked(sw, false);
		host.syncFrame(400.0, 320.0);
		bool swOff = be.nativeSwitchStateOf(sw) == false;
		bool darkApp = (be.nativeAppearanceNameOf(mat) || "") == "NSAppearanceNameDarkAqua";
		be.setThemeMode(ThemeMode.Light);
		bool lightApp = (be.nativeAppearanceNameOf(mat) || "") == "NSAppearanceNameAqua";
		// BtrcUiFlippedView + BtrcUiFlippedVisualEffectView + NSScrollView camera sync & child offset.
		bool flipped = be.isNativeFlipped(box) && be.isNativeFlipped(vp) && be.isNativeFlipped(mat);
		tree.setViewportCamera(vp, 32.0, 64.0, 1.0);
		host.syncFrame(400.0, 320.0);
		Rect? vis = be.scrollVisibleRectOf(vp);
		Rect? vcf = be.nativeFrameOf(vpChild);
		bool scrollOk = vis != null && vcf != null && Math.absFloat(vis.x - 32.0) < 1.0 && Math.absFloat(vis.y - 64.0) < 1.0 && Math.absFloat(vcf.x - 42.0) < 1.0 && Math.absFloat(vcf.y - 84.0) < 1.0 && (be.viewportMagnificationOf(vp) || 0.0) > 0.0;
		// Direct CATransaction setFrame: writes with zero dangling transactions.
		host.destroySubtree(box);
		liveOk = be.backendKind == UIBackendKind.AppKit && coordsOk && swOn && swOff && darkApp && lightApp && flipped && scrollOk && be.directFrameWriteCount >= 5 && be.batchArrangeDepth == 0;
	} finally {
		be.close();
	}
	try { hostRef?.createNode(ControlKind.Button, "afterClose"); } catch (StateError _e) { closedGuardOk = true; }
	Console.print(f"{probeOk}:{metricsOk}:{liveOk}:{closedGuardOk}");
}
""", target="macos", env_extra={"BTRC_GUI_BACKGROUND": "1"})
        self.assertEqual(lines, ["true:true:true:true"])

    def test_docs_samples_and_cross_target_c11(self):
        """Runs all stdlib/UI doc samples and checks ISO C11 `-pedantic-errors` + cross-targets."""
        deps = [
            ("Library.Core", ROOT / "stdlib" / "Core"),
            ("Library.Commands", ROOT / "stdlib" / "Commands"),
            ("Library.Geometry", ROOT / "stdlib" / "Geometry"),
            ("Library.System", ROOT / "stdlib" / "System"),
            ("Library.Image", ROOT / "stdlib" / "Image"),
            ("Library.UI", UI_STDLIB),
        ]
        results = tool_commands.run_samples([UI_STDLIB], deps=deps)
        self.assertGreaterEqual(len(results), 2)
        for item in results:
            self.assertEqual(item["mode"], "run", f"expected runnable doc sample: {item}")
            self.assertTrue(item["ok"], f"{item['file']}:{item['line']}: {item['message']}")

        src = """import Library.UI.Backends.DrawnUIBackend;
import Library.UI.Backends.NativeDispatch;
import Library.UI.ControlCatalog;
import Library.UI.IconCatalog;
import Library.UI.MaterialCatalog;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.Tree.ViewTree;
import Library.UI.View.Pane;
import Library.UI.View.UI;
import Library.UI.Virtual.VirtualIndex;

void main() {
	UIBackendKind bk = selectUIBackend("linux", false, true, false);
	UISession ses = UISession.headless(160, 120, 240.0, ThemeMode.Light);
	try {
		UI.window("App", 160, 120).body(UI.split([UI.pane(UI.label("List"), PaneRole.Sidebar), UI.pane(UI.label("Stage"))])).mount(ses.host);
		ses.sync();
		VirtualIndex idx = VirtualIndex.variable(1000, 24.0);
		Console.print(f"{uiBackendLabel(bk)}:{displayRefreshPeriodMs(240.0)}:{verifyContrast(ThemeMode.Dark)}:{iconSfSymbol(IconKind.Play)}:{materialBlurPx(MaterialKind.HUD)}:{idx.itemCount}");
	} finally {
		ses.close();
	}
}
"""
        lines = self._run_ui_prog(src, target="c")
        self.assertEqual(lines, ["Qt 6:4.166666666666667:true:play.fill:24:1000"])
        targets = ["windows", "web"]
        if sys.platform.startswith("linux"):
            targets.extend(["linux", "android"])
        for tgt in targets:
            with self.subTest(target=tgt):
                td, res = self._build_ui_prog(src, target=tgt, check_only=True)
                try:
                    self.assertEqual(res.diagnostics, [], f"target={tgt}: {res.diagnostics}")
                finally:
                    td.cleanup()
        self.assertFalse((UI_STDLIB / "build").exists(), "stdlib/UI left build/ behind")


if __name__ == "__main__":
    unittest.main()
