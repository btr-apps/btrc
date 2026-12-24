"""End-to-end tests for Mount-Once Reactive Retained `Library.UI` (Wave S2A).

Verifies zero `Library.Media` dependency, 9-backend declarative `complete` (`E0146`) catalogs,
hardware-rate agnosticism, `ElementPool` recycling & focus/pointer/IME pinning, unified Z-layered
`Grid`, `Viewport(Camera2D)` at 1,000,000 rows + physical-pixel `LodRefinery`, `@realtime`
`Animator`, nanosecond `GestureRecognizer` + `Keymap` + `CommandDispatcher`, reactive `StateCell`/
`ComputedCell` mount-once bindings, `GpuSdfBackend` `RgbaFrame` + `UiInspectNode` S2A<->S2B
contract, live macOS `AppKitBackend` (zero Auto Layout), all 20 thin composed scaffolds with
distinct `tagPrefix`es, doc samples, and cross-target ISO C11 `-pedantic-errors` compilation.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import docs  # noqa: E402
from btrc.build import build  # noqa: E402
from native_macos import live_macos  # noqa: E402

UI_STDLIB = ROOT / "stdlib" / "UI"
UI_DEPS = ("Library.Core", "Library.System", "Library.UI")


class TestStdlibUi(unittest.TestCase):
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
        dep_lines = "\n".join(f"dependency {d};" for d in UI_DEPS)
        (pkg / "package.btrd").write_text(f"package UiTestApp;\n{dep_lines}\n")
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
            proc = subprocess.run([res.executable], capture_output=True, text=True, timeout=30, env=env)
            if proc.returncode != 0:
                raise AssertionError(f"exit={proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
            return proc.stdout.splitlines()
        finally:
            td.cleanup()

    def test_e0146_completeness_matrices(self):
        """Dropping any joined row or required field from controls, services, materials, theme, or icons fails E0146."""
        cases = (
            ("BadControls", "ControlCatalog", "tables/controls.btrd", "tables/controls_emit.btrd",
             '@row("qt6_control"', "row WebView;", "E0146", "qt6_control", None),
            ("BadServices", "ServiceCatalog", "tables/services.btrd", "tables/services_emit.btrd",
             '@row("winui3_service"', "row Clipboard;", "E0146", "winui3_service", None),
            ("BadMaterialsBackend", "MaterialCatalog", "tables/materials.btrd", "tables/materials_emit.btrd",
             '@row("android_material"', "row Hud;", "E0146", "android_material", None),
            ("BadMaterialsTheme", "MaterialCatalog", "tables/materials.btrd", "tables/materials_emit.btrd",
             '@row("light_material"', "row Popover;", "E0146", "light_material", None),
            ("BadTheme", "ThemeCatalog", "tables/theme.btrd", "tables/theme_emit.btrd",
             '@row("high_contrast_color"', "row Accent;", "E0146", "high_contrast_color", None),
            ("BadIcons", "IconCatalog", "tables/icons.btrd", "tables/icons_emit.btrd",
             None, None, "E0144", "fluent_glyph", ('fluent_glyph = "E721", ', "")),
        )
        with tempfile.TemporaryDirectory(prefix="btrc-ui-e0146-") as raw:
            td = Path(raw)
            for name, mod, sch, tpl, pat1, pat2, err_code, exp, replace_pair in cases:
                with self.subTest(table=name):
                    pkg = td / name
                    pkg.mkdir()
                    shutil.copytree(UI_STDLIB / "tables", pkg / "tables")
                    (pkg / "package.btrd").write_text(f"package {name};\ndependency Library.Core;\n")
                    (pkg / "btrc.toml").write_text(
                        f'[[generate]]\nmodule = "{name}.{mod}"\nschema = ["{sch}"]\ntemplate = "{tpl}"\n'
                    )
                    txt = (pkg / sch).read_text()
                    if replace_pair is not None:
                        (pkg / sch).write_text(txt.replace(replace_pair[0], replace_pair[1], 1))
                    else:
                        (pkg / sch).write_text("\n".join(
                            ln for ln in txt.splitlines() if not (pat1 in ln and pat2 in ln)
                        ) + "\n")
                    (pkg / "Main.btrc").write_text(f"import {name}.{mod};\nvoid main() {{}}\n")
                    res = build(pkg, self._store, jobs=2, check_only=True)
                    joined = "\n".join(res.diagnostics)
                    self.assertIn(err_code, joined, joined)
                    self.assertIn(exp, joined, joined)

    def test_catalogs_theme_wcag_and_hardware_agnosticism(self):
        """Verifies 20x9 controls, 4x9 services, 7x9 materials + Light/Dark tints, WCAG contrast, RadiusToken, and refresh rate errors."""
        lines = self._run_ui_prog("""import Library.UI.Backends.NativeDispatch;
import Library.UI.ControlCatalog;
import Library.UI.IconCatalog;
import Library.UI.MaterialCatalog;
import Library.UI.ServiceCatalog;
import Library.UI.ThemeCatalog;

void main() {
	bool countsOk = CONTROL_KIND_COUNT == 20 && UI_BACKEND_COUNT == 9 && UI_SERVICE_COUNT == 4 && MATERIAL_KIND_COUNT == 7 && ICON_KIND_COUNT == 25;
	bool rolesOk = controlIsContainer(ControlKind.Grid) && controlIsContainer(ControlKind.Viewport) && !controlIsContainer(ControlKind.Button) && controlIsInteractive(ControlKind.Switch) && controlIsFocusable(ControlKind.TextField) && controlRole(ControlKind.Dialog) == "alertdialog";
	bool peersOk = backendPeerName(ControlKind.Switch, UiBackendKind.AppKit) == "NSSwitch" && backendPeerName(ControlKind.Viewport, UiBackendKind.AppKit) == "NSScrollView" && serviceNativeApi(UiServiceKind.FilePicker, UiBackendKind.Gtk4Adw).length > 0;
	bool matOk = materialTintRgba(ThemeMode.Light, MaterialKind.Hud) != materialTintRgba(ThemeMode.Dark, MaterialKind.Hud) && rgbaR(materialTintRgba(ThemeMode.Light, MaterialKind.Popover)) > 200 && rgbaR(materialTintRgba(ThemeMode.Dark, MaterialKind.Popover)) < 60 && materialBlurPx(MaterialKind.Sidebar) > 0;
	bool wcagOk = verifyContrast(ThemeMode.Light) && verifyContrast(ThemeMode.Dark) && verifyContrast(ThemeMode.HighContrast) && themeMinContrast(ThemeMode.HighContrast) >= 7.0;
	bool tokensOk = spacingPx(SpacingToken.Md) == 12 && radiusPx(RadiusToken.Sm) == 4 && radiusPx(RadiusToken.Full) >= 9999 && contrastRatioRgba(themeColorRgba(ThemeMode.Dark, ColorToken.TextPrimary), themeColorRgba(ThemeMode.Dark, ColorToken.Canvas)) >= 4.5;
	bool rateOk = Math.absFloat(displayRefreshPeriodMs(240.0) - (1000.0 / 240.0)) < 1e-9 && Math.absFloat(displayRefreshPeriodMs(144.0) - (1000.0 / 144.0)) < 1e-9;
	bool rejZero = false;
	bool rejNeg = false;
	bool rejNan = false;
	try { displayRefreshPeriodMs(0.0); } catch (InvalidArgumentError _e) { rejZero = true; }
	try { displayRefreshPeriodMs(-60.0); } catch (InvalidArgumentError _e) { rejNeg = true; }
	try { displayRefreshPeriodMs(Math.nan()); } catch (InvalidArgumentError _e) { rejNan = true; }
	Console.print(f"{countsOk}:{rolesOk}:{peersOk}:{matOk}:{wcagOk}:{tokensOk}:{rateOk && rejZero && rejNeg && rejNan}");
}
""")
        self.assertEqual(lines, ["true:true:true:true:true:true:true"])

    def test_e0141_closes_obligations(self):
        """Enforces E0141 linear resource leak and double-close checks on UiSession and LodRefinery."""
        leak_cases = (
            ("UiSessionLeak", """import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.Tree.ViewTree;
void main() { UiSession ses = UiSession.headless(64, 64, 144.0, ThemeMode.Dark); }
"""),
            ("UiSessionDoubleClose", """import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.Tree.ViewTree;
void main() {
	UiSession ses = UiSession.headless(64, 64, 144.0, ThemeMode.Dark);
	ses.close();
	ses.close();
}
"""),
            ("LodRefineryLeak", """import Library.System.WorkScheduler;
import Library.UI.Virtual.LodRefinery;
void main() {
	WorkScheduler ws = WorkScheduler(1, 1);
	try { LodRefinery<i64> r = LodRefinery<i64>(2, 2, 2, 2, ws, 0); } finally { ws.close(); }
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

    def test_element_pool_recycling_and_pinning(self):
        """Proves multi-node ElementPool recycling avoids subview churn, pins focus/pointer/IME, and resets cleanly."""
        lines = self._run_ui_prog("""import Library.UI.Backends.GpuSdfBackend;
import Library.UI.ControlCatalog;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.ElementPool;

void main() {
	GpuSdfBackend be = GpuSdfBackend(320, 240, ThemeMode.Dark);
	ControlHost host = ControlHost(be, 64);
	u64 root = host.createNode(ControlKind.Viewport, "root");
	ElementPool pool = ElementPool();
	i64 resetCalls = 0;
	pool.registerTemplate(1, (ControlHost h, u64 parent, i64 slotIdx) => {
		u64 row = h.createNode(ControlKind.Grid, f"tpl_{slotIdx}");
		u64 lbl = h.createNode(ControlKind.Label, f"tpl_{slotIdx}_lbl");
		u64 btn = h.createNode(ControlKind.Button, f"tpl_{slotIdx}_btn");
		h.appendChild(row, lbl);
		h.appendChild(row, btn);
		h.appendChild(parent, row);
		Vector<u64> parts = Vector<u64>(2);
		parts.push(lbl);
		parts.push(btn);
		return PoolSlot(1, slotIdx, row, parts);
	}, (ControlHost h, PoolSlot slot) => {
		resetCalls += 1;
		h.tree.setText(slot.partHandle(0), "");
		h.tree.setTitle(slot.partHandle(1), "");
	});

	// Acquire 10 rows (0..9), bind text + click callback.
	for (i64 i = 0; i < 10; i += 1) {
		PoolSlot s = pool.acquire(host, root, 1, i);
		host.tree.setText(s.partHandle(0), f"row-{i}");
		host.onClick(s.partHandle(1), (u64 _h) => {});
	}
	i64 mountedInitial = pool.totalMountedCount;

	// Pin row 2 (focus), row 3 (pointer), row 4 (IME) and scroll window to [100, 108).
	pool.pinFocus(2, true);
	pool.pinPointer(3, true);
	pool.pinIme(4, true);
	i64 released1 = pool.releaseOutsideWindow(host, 100, 108);
	bool pinsHeld = released1 == 7 && pool.evictionRefusedCount == 3 && pool.isPinned(2) && pool.isPinned(3) && pool.isPinned(4) && pool.slotForItem(2) != null && pool.slotForItem(3) != null && pool.slotForItem(4) != null && pool.slotForItem(0) == null;

	// Acquiring 7 new items (100..106) reuses the 7 freed slots with ZERO new mounts!
	for (i64 i = 100; i < 107; i += 1) {
		PoolSlot s = pool.acquire(host, root, 1, i);
		// Verify reset cleared stale text before rebind.
		if (!host.tree.textOf(s.partHandle(0)).isEmpty) {
			Console.print("stale-text");
			return;
		}
		host.tree.setText(s.partHandle(0), f"row-{i}");
	}
	bool recycledZeroChurn = pool.totalMountedCount == mountedInitial && pool.totalRecycledCount == 7 && resetCalls == 7;

	pool.pinFocus(2, false);
	bool releasedPin = pool.release(host, 2) && pool.slotForItem(2) == null;
	// Acquiring an active pinned item with a DIFFERENT templateId throws StateError.
	pool.registerTemplate(2, (ControlHost h, u64 parent, i64 idx) => {
		u64 x = h.createNode(ControlKind.Label, f"t2_{idx}");
		h.appendChild(parent, x);
		return PoolSlot(2, idx, x, Vector<u64>());
	}, (ControlHost _h, PoolSlot _s) => {});
	bool wrongTplThrew = false;
	try { pool.acquire(host, root, 2, 3); } catch (StateError _e) { wrongTplThrew = true; }
	Console.print(f"{mountedInitial == 10}:{pinsHeld}:{recycledZeroChurn}:{releasedPin && wrongTplThrew}");
}
""")
        self.assertEqual(lines, ["true:true:true:true"])

    def test_unified_z_layered_grid_and_mount_once_reactive_bindings(self):
        """Tests unified Z-layered Grid (splits, responsive 12-col breakpoints, HUD invariance, zero rebuilds, snapping) + StateCell/ComputedCell cleanup."""
        lines = self._run_ui_prog("""import Library.Core.Reactive.Reactive;
import Library.UI.Backends.GpuSdfBackend;
import Library.UI.ControlCatalog;
import Library.UI.Geometry;
import Library.UI.Layout.GridTrack;
import Library.UI.Layout.LayoutEngine;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.ElementPool;
import Library.UI.Tree.Session;
import Library.UI.Tree.ViewTree;

void main() {
	GpuSdfBackend be = GpuSdfBackend(1200, 600, ThemeMode.Dark, 2.0);
	ControlHost host = ControlHost(be, 64);
	host.backingScale = 2.0;
	ViewTree tree = host.tree;

	u64 win = host.createNode(ControlKind.Window, "win");
	u64 grid = host.createNode(ControlKind.Grid, "zgrid");
	tree.setFlexGrow(grid, 1.0);
	Vector<GridTrack> single = Vector<GridTrack>(1);
	single.push(GridTrack.fr(1.0));
	tree.setGridTrackColumns(grid, single, 0.0); tree.setGridTrackRows(grid, single, 0.0);
	u64 stage = host.createNode(ControlKind.Canvas, "stage");
	tree.setGridPlacement(stage, 0, 0, 1, 1); tree.setZIndex(stage, 0);
	u64 hud = host.createNode(ControlKind.Surface, "hud");
	tree.setGridPlacement(hud, 0, 0, 1, 1); tree.setZIndex(hud, 10); tree.setPreferredSize(hud, 200.0, 40.0);
	host.appendChild(win, grid); host.appendChild(grid, stage); host.appendChild(grid, hud);
	host.syncFrame(1000.0, 500.0);
	Rect? stBefore = host.layout.frame.rectOf(tree, stage);
	tree.setVisible(hud, false); host.syncFrame(1000.0, 500.0);
	Rect? stAfter = host.layout.frame.rectOf(tree, stage);
	bool zHudInvariant = stBefore != null && stAfter != null && Math.absFloat(stBefore.width - 1000.0) < 0.01 && Math.absFloat(stAfter.width - stBefore.width) < 0.01 && Math.absFloat(stAfter.height - stBefore.height) < 0.01;
	u64 split = host.createNode(ControlKind.Grid, "split");
	Vector<GridTrack> spCols = Vector<GridTrack>(2);
	spCols.push(GridTrack.fr(0.3, 100.0, 900.0, true)); spCols.push(GridTrack.fr(0.7, 100.0, 900.0, true));
	tree.setGridTrackColumns(split, spCols, 0.0); tree.setGridTrackRows(split, single, 0.0);
	u64 left = host.createNode(ControlKind.Surface, "left");
	u64 right = host.createNode(ControlKind.Surface, "right");
	tree.setGridPlacement(left, 0, 0, 1, 1); tree.setGridPlacement(right, 1, 0, 1, 1);
	host.appendChild(split, left); host.appendChild(split, right);
	host.root = split; host.syncFrame(1000.0, 400.0);
	f64 leftW0 = host.layout.frame.rectOf(tree, left).width || 0.0;
	tree.dragGridDivider(split, false, 0, 100.0, 1000.0); host.syncFrame(1000.0, 400.0);
	f64 leftW1 = host.layout.frame.rectOf(tree, left).width || 0.0;
	bool splitOk = Math.absFloat(leftW0 - 300.0) < 1.0 && Math.absFloat(leftW1 - 400.0) < 1.0 && host.viewRebuilds == 0;
	u64 resp = host.createNode(ControlKind.Grid, "resp");
	Vector<GridBreakpoint> bps = Vector<GridBreakpoint>(3);
	bps.push(GridBreakpoint(0.0, 4, 0.0)); bps.push(GridBreakpoint(640.0, 8, 0.0)); bps.push(GridBreakpoint(1024.0, 12, 0.0));
	tree.setGridBreakpoints(resp, bps);
	u64 tile = host.createNode(ControlKind.Surface, "tile");
	tree.setGridPlacement(tile, 0, 0, 2, 1);
	host.appendChild(resp, tile); host.root = resp;
	host.syncFrame(400.0, 200.0); f64 wSmall = host.layout.frame.rectOf(tree, tile).width || 0.0;
	host.syncFrame(800.0, 200.0); f64 wMed = host.layout.frame.rectOf(tree, tile).width || 0.0;
	host.syncFrame(1200.0, 200.0); f64 wLarge = host.layout.frame.rectOf(tree, tile).width || 0.0;
	u64 wg = host.createNode(ControlKind.Grid, "wg");
	Vector<GridTrack> c3 = Vector<GridTrack>(3);
	c3.push(GridTrack.fr(1.0)); c3.push(GridTrack.fr(1.0)); c3.push(GridTrack.fr(1.0));
	tree.setGridTrackColumns(wg, c3, 0.0);
	u64 w1 = host.createNode(ControlKind.Surface, "w1");
	u64 w2 = host.createNode(ControlKind.Surface, "w2");
	tree.setPreferredSize(w1, 0.0, 40.0); tree.setPreferredSize(w2, 0.0, 40.0);
	tree.setGridPlacement(w1, -1, -1, 2, 1); tree.setGridPlacement(w2, -1, -1, 2, 1);
	host.appendChild(wg, w1); host.appendChild(wg, w2);
	host.root = wg; host.syncFrame(300.0, 200.0);
	Rect? rW2 = host.layout.frame.rectOf(tree, w2);
	bool wrapOk = rW2 != null && Math.absFloat(rW2.x) < 0.6 && rW2.y >= 39.5 && Math.absFloat(rW2.width - 200.0) < 0.6;
	bool bpOk = Math.absFloat(wSmall - 200.0) < 0.6 && Math.absFloat(wMed - 200.0) < 0.6 && Math.absFloat(wLarge - 200.0) < 0.6 && wrapOk && snapToBackingScale(10.3, 2.0) == 10.5;

	// 4. Mount-once Reactive StateCell + ComputedCell bindings & unmount Subscription cleanup.
	ReactiveGraph graph = ReactiveGraph();
	StateCell<i64> count = StateCell<i64>(graph, 5);
	ComputedCell<string> summary = ComputedCell<string>(graph, () => f"items={count.get()}");
	StateCell<f64> gain = StateCell<f64>(graph, 0.25);
	u64 lbl = host.createNode(ControlKind.Label, "reactLbl");
	u64 sld = host.createNode(ControlKind.Slider, "reactSld");
	tree.setRange(sld, 0.0, 1.0);
	i64 userSliderCalls = 0;
	host.onSliderChanged(sld, (u64 _h, f64 _v, bool _c) => { userSliderCalls += 1; });
	host.bindComputedText(lbl, summary);
	host.bindValue(sld, gain);
	bool initBound = tree.textOf(lbl) == "items=5" && Math.absFloat(tree.valueOf(sld) - 0.25) < 1e-6 && tree.subscriptionCountOf(lbl) == 1;
	count.set(42);
	gain.set(0.75);
	bool liveUpdated = tree.textOf(lbl) == "items=42" && Math.absFloat(tree.valueOf(sld) - 0.75) < 1e-6 && userSliderCalls == 0;
	host.destroySubtree(lbl);
	count.set(99);
	// UiSession.close() tears down subscriptions so later StateCell writes never fire.
	StateCell<i64> cCell = StateCell<i64>(graph, 1);
	ComputedCell<i64> cComp = ComputedCell<i64>(graph, () => cCell.get() * 2);
	i64 closeFires = 0;
	u64 cLbl = 0;
	i64 firesBeforeClose = 0;
	ViewTree? closeTree = null;
	UiSession closeSes = UiSession.headless(120, 80, 144.0, ThemeMode.Dark);
	try {
		closeTree = closeSes.tree;
		u64 cWin = closeSes.host.createNode(ControlKind.Window, "cw");
		cLbl = closeSes.host.createNode(ControlKind.Label, "cl");
		closeSes.host.appendChild(cWin, cLbl);
		closeSes.host.bindComputed<i64>(cLbl, cComp, (ControlHost h, u64 n, i64 v) => { closeFires += 1; h.tree.setText(n, f"{v}"); });
		cCell.set(3);
		firesBeforeClose = closeFires;
	} finally { closeSes.close(); }
	cCell.set(9);
	bool cleanedUp = !tree.isValid(lbl) && tree.subscriptionCountOf(lbl) == 0 && closeTree != null && !closeTree.isValid(cLbl) && closeTree.subscriptionCountOf(cLbl) == 0 && closeFires == firesBeforeClose;
	Console.print(f"{zHudInvariant}:{splitOk}:{bpOk}:{initBound && liveUpdated && cleanedUp}");
}
""")
        self.assertEqual(lines, ["true:true:true:true"])

    def test_viewport_1m_rows_camera2d_and_physical_lod_refinery(self):
        """Verifies Viewport(Camera2D) at 1,000,000 rows (viewport-relative coords) and physical-pixel LodRefinery."""
        lines = self._run_ui_prog("""import Library.System.WorkScheduler;
import Library.UI.Backends.GpuSdfBackend;
import Library.UI.ControlCatalog;
import Library.UI.Geometry;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.ElementPool;
import Library.UI.Virtual.LodRefinery;
import Library.UI.Virtual.Viewport;
import Library.UI.Virtual.VirtualIndex;

void main() {
	GpuSdfBackend be = GpuSdfBackend(640, 480, ThemeMode.Dark, 2.0);
	ControlHost host = ControlHost(be, 64);
	host.backingScale = 2.0;
	u64 vpNode = host.createNode(ControlKind.Viewport, "vp1m");
	ElementPool pool = ElementPool();
	pool.registerTemplate(1, (ControlHost h, u64 parent, i64 idx) => {
		u64 row = h.createNode(ControlKind.Label, f"r_{idx}");
		h.appendChild(parent, row);
		return PoolSlot(1, idx, row, Vector<u64>());
	}, (ControlHost h, PoolSlot slot) => { h.tree.setText(slot.rootHandle, ""); });

	VirtualIndex idx1m = VirtualIndex.uniform(1000000, 32.0);
	Viewport vp = Viewport(ViewportMode.ScrollY, idx1m, pool, 1, 640.0, 480.0, 2, 2.0, 1, 0.0);
	vp.scrollTo(0.0, 999500.0 * 32.0);
	i64 bound = vp.syncVisible(host, vpNode, 1000000, (ControlHost h, PoolSlot slot, i64 item, Rect _r) => {
		h.tree.setText(slot.rootHandle, f"#{item}");
	});
	Rect rel999500 = vp.cellViewportRect(999500);
	// Pinned slot scrolled off-screen is repositioned to negative off-screen coords (never overlaps visible rows).
	pool.pinFocus(999500, true);
	PoolSlot? pinSlot = pool.slotForItem(999500);
	vp.scrollTo(0.0, 999520.0 * 32.0);
	vp.syncVisible(host, vpNode, 1000000, (ControlHost h, PoolSlot slot, i64 item, Rect _r) => { h.tree.setText(slot.rootHandle, f"#{item}"); });
	host.root = vpNode;
	host.syncFrame(640.0, 480.0);
	Rect? pinRect = pinSlot != null ? host.layout.frame.rectOf(host.tree, pinSlot.rootHandle) : null;
	bool pinMovedOff = pinRect != null && pinRect.y < -100.0;
	bool millionOk = bound > 0 && bound <= 25 && pool.totalMountedCount <= 25 && Math.absFloat(rel999500.y) < 1.0 && rel999500.height == 32.0 && pinMovedOff;

	// PanZoom2D camera anchor invariance + value-struct copy independence & plain POD storage.
	Camera2D cam = Camera2D(10.0, 20.0, 1.0);
	Camera2D camCopy = cam;
	camCopy.panBy(99.0, 99.0);
	var (wbx, wby) = cam.viewportToWorld(200.0, 150.0);
	cam.zoomAt(2.5, 200.0, 150.0);
	var (wax, way) = cam.viewportToWorld(200.0, 150.0);
	MemoryRange<Rect> rectBuf = MemoryRange.allocate<Rect>(1);
	rectBuf[0] = Rect(1.0, 2.0, 3.0, 4.0);
	MemoryRange<ThemeColor> tcBuf = MemoryRange.allocate<ThemeColor>(1);
	tcBuf[0] = themeColor(ThemeMode.Dark, ColorToken.Accent);
	bool camOk = Math.absFloat(wbx - wax) < 1e-6 && Math.absFloat(wby - way) < 1e-6 && Math.absFloat(cam.zoom - 2.5) < 1e-6 && Math.absFloat(camCopy.x - 109.0) < 1e-6 && rectBuf[0] == Rect(1.0, 2.0, 3.0, 4.0) && f"{rectBuf[0]}".startsWith("Rect(") && tcBuf[0] == themeColor(ThemeMode.Dark, ColorToken.Accent) && f"{tcBuf[0]}".startsWith("ThemeColor(");

	// Physical-pixel LodRefinery (LodStage.Full + WorkScheduler.close()).
	i64 physPx = lodTargetPhysicalPixels(160.0, 1.5, 2.0);
	WorkScheduler ws = WorkScheduler(2, 2);
	bool lodOk = false;
	try {
		LodRefinery<i64> ref = LodRefinery<i64>(4, 4, 4, 4, ws, 0);
		try {
			ref.setVisibleWindow(0, 16);
			ref.requestRefinePhysical(7, LodStage.Full, 0, 160.0, 1.5, 2.0, (i64 px) => px * 2);
			for (i64 t = 0; t < 4000; t += 1) {
				ref.drainCompleted(16);
				var (st, v) = ref.bestAvailable(7);
				if (st == LodStage.Full && v == 960) {
					lodOk = true;
					break;
				}
			}
			ref.cancelStaleWork();
		} finally { ref.close(); }
	} finally { ws.close(); }

	Console.print(f"{millionOk}:{camOk}:{physPx == 480 && lodOk}");
}
""")
        self.assertEqual(lines, ["true:true:true"])

    def test_animator_gesture_keymap_and_command_dispatcher(self):
        """Tests @realtime Animator (spring velocity interrupt, bezier, arbitrary VRR dt, Reduce Motion) and Gesture/Keymap/CommandDispatcher."""
        lines = self._run_ui_prog("""import Library.Core.Commands.Commands;
import Library.Core.Data.JSON;
import Library.UI.ControlCatalog;
import Library.UI.Input.GestureRecognizer;
import Library.UI.Input.Keymap;
import Library.UI.Inspection;
import Library.UI.Motion.Animator;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.Tree.ViewTree;

@realtime f64 stepRealtime(Animator a, i64 slot, f64 dt) {
	a.tick(dt);
	return a.valueOf(slot);
}

void main() {
	// 1. Animator: spring interrupt preserving velocity, arbitrary 240Hz/360Hz/VRR dt, cubic bezier, Reduce Motion snap.
	Animator anim = Animator(16);
	i64 spSlot = anim.animateSpring(10, 1, 0.0, 100.0, SpringSpec.snappy());
	for (i64 i = 0; i < 12; i += 1) {
		stepRealtime(anim, spSlot, 1.0 / 240.0);
	}
	f64 vMid = anim.velocityOf(spSlot);
	f64 xMid = anim.valueOf(spSlot);
	// Retarget mid-flight: velocity must be preserved smoothly (no discontinuity).
	i64 spSlot2 = anim.animateSpring(10, 1, 0.0, 20.0, SpringSpec.snappy());
	bool interruptOk = spSlot2 == spSlot && vMid > 50.0 && Math.absFloat(anim.velocityOf(spSlot) - vMid) < 1e-6 && Math.absFloat(anim.valueOf(spSlot) - xMid) < 1e-6;
	// Advance with mixed VRR dt until settled and reclaimed.
	for (i64 i = 0; i < 400; i += 1) {
		f64 dt = (i % 3 == 0) ? (1.0 / 360.0) : ((i % 3 == 1) ? (1.0 / 144.0) : (1.0 / 90.0));
		anim.tick(dt);
	}
	bool settledOk = anim.activeCount == 0 && anim.reclaimedCount >= 1;
	i64 bzSlot = anim.animateBezier(20, 2, 0.0, 50.0, BezierSpec.easeInOut(0.2));
	anim.tick(0.1);
	f64 bzMid = anim.valueOf(bzSlot);
	anim.tick(0.15);
	bool bezierOk = bzMid > 15.0 && bzMid < 35.0 && anim.activeCount == 0;
	// Strongly overdamped spring (zeta = 50) rationalizes roots without cancellation or NaN.
	i64 odSlot = anim.animateSpring(25, 2, 0.0, 100.0, SpringSpec(100.0, 1000.0, 1.0));
	for (i64 i = 0; i < 60; i += 1) { anim.tick(0.05); }
	f64 odVal = anim.valueOf(odSlot);
	bool overdampOk = Math.isFinite(odVal) && odVal > 20.0 && odVal <= 100.01;
	anim.reduceMotion = true;
	i64 rmSlot = anim.animateSpring(30, 3, 0.0, 1.0, SpringSpec.gentle());
	i64 rmSlot2 = anim.animateBezier(31, 3, 0.0, 2.0, BezierSpec.linear(0.2));
	MemoryRange<SpringSpec> spBuf = MemoryRange.allocate<SpringSpec>(1);
	spBuf[0] = SpringSpec.snappy();
	MemoryRange<BezierSpec> bzBuf = MemoryRange.allocate<BezierSpec>(1);
	bzBuf[0] = BezierSpec.easeInOut(0.2);
	bool reduceOk = anim.activeCount == 0 && rmSlot != rmSlot2 && Math.absFloat(anim.valueOf(rmSlot) - 1.0) < 1e-9 && Math.absFloat(anim.valueOf(rmSlot2) - 2.0) < 1e-9 && overdampOk && spBuf[0].stiffness == 420.0 && bzBuf[0].durationSeconds == 0.2;

	// 2. GestureRecognizer (ns timestamps, Option fine 0.1x, live preview -> 1 coalesced Command undo -> Escape cancel) + Keymap Primary+.
	UiSession ses = UiSession.headless(320, 200, 240.0, ThemeMode.Dark, 1.0, 32, true);
	bool inputOk = false;
	try {
		f64 modelVal = 50.0;
		u64 sld = ses.host.createNode(ControlKind.Slider, "gain");
		ses.tree.setRange(sld, 0.0, 100.0);
		ses.tree.setValue(sld, modelVal);
		CommandDispatcher cmds = ses.commands;
		ViewTree sesTree = ses.tree;
		cmds.register(
			CommandSpec("param.setGain", "Set Gain"),
			(JSONValue args) => {
				f64 prev = modelVal;
				Map<string, JSONValue>? obj = JSON.asObject(args);
				f64 next = obj != null ? (JSON.asNumber(obj["v"] || JSONValue.Null) || prev) : prev;
				modelVal = next;
				sesTree.setValue(sld, next);
				return CommandOutcome(JSONValue.Number(next), () => {
					modelVal = prev;
					sesTree.setValue(sld, prev);
				}, () => {
					modelVal = next;
					sesTree.setValue(sld, next);
				});
			}
		);
		GestureRecognizer g = ses.gestures;
		// Live drag with Option fine 0.1x -> preview -> commit -> 1 undo entry!
		g.pointerDown(sld, 10.0, 100.0, 1000000000, 50.0, 0.0, 100.0, 1.0);
		GestureActionKind a1 = g.pointerMove(10.0, 70.0, 1010000000, false);
		f64 v1 = g.previewValue;
		GestureActionKind a2 = g.pointerMove(10.0, 60.0, 1020000000, true);
		f64 v2 = g.previewValue;
		GestureActionKind aUp = g.pointerUp(10.0, 60.0, 1030000000);
		Map<string, JSONValue> pMap = {"v": JSONValue.Number(g.previewValue)};
		ses.commands.execute("param.setGain", JSONValue.Object(pMap));
		bool dragCommitOk = a1 == GestureActionKind.DragPreview && a2 == GestureActionKind.DragPreview && aUp == GestureActionKind.DragCommit && Math.absFloat(v1 - 80.0) < 0.01 && Math.absFloat((v2 - v1) - 1.0) < 0.01 && ses.commands.history.undoCount == 1;
		// Keymap built-in Primary+Z (Cmd+Z on Apple) undoes the coalesced gesture!
		bool undoKey = ses.dispatchEvent(UiSyntheticEvent.KeyPress("Primary+Z"));
		bool undoRestored = undoKey && Math.absFloat(modelVal - 50.0) < 1e-6;
		// Escape cancel during drag reverts preview cleanly.
		g.pointerDown(sld, 10.0, 100.0, 2000000000, 50.0, 0.0, 100.0, 1.0);
		g.pointerMove(10.0, 80.0, 2010000000, false);
		bool escOk = ses.dispatchEvent(UiSyntheticEvent.KeyPress("Escape")) && Math.absFloat(g.previewValue - 50.0) < 1e-6;
		KeyChord kChord = KeyChord.parse("Primary+K") || KeyChord(true, false, false, false, false, "k");
		inputOk = dragCommitOk && undoRestored && escOk && kChord.format(true) == "Cmd+K" && kChord.format(false) == "Ctrl+K";
	} finally { ses.close(); }
	Console.print(f"{interruptOk}:{settledOk}:{bezierOk}:{reduceOk}:{inputOk}");
}
""")
        self.assertEqual(lines, ["true:true:true:true:true"])

    def test_gpu_sdf_rgba_frame_scaling_and_inspection_contract(self):
        """Tests GpuSdfBackend RgbaFrame at 1x & 2x backingScale, Light vs Dark tints, undo pixel restore, and UiInspectNode.parentHandle."""
        lines = self._run_ui_prog("""import Library.Core.Commands.Commands;
import Library.Core.Data.JSON;
import Library.UI.ControlCatalog;
import Library.UI.Inspection;
import Library.UI.MaterialCatalog;
import Library.UI.PixelSurface;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.Tree.ViewTree;

RgbaFrame shot(UiSession ses) { FrameBuffer into = FrameBuffer(); ses.captureFrame(into); return into.frame; }
void main() {
	UiSession ses = UiSession.headless(240, 160, 144.0, ThemeMode.Dark, 1.0, 32, true);
	try {
		ViewTree tree = ses.tree;
		u64 win = ses.host.createNode(ControlKind.Window, "win");
		tree.setPaddingUniform(win, 10.0);
		tree.setGap(win, 8.0);
		u64 surf = ses.host.createNode(ControlKind.Surface, "bar");
		tree.setMaterial(surf, MaterialKind.Hud);
		tree.setPreferredSize(surf, 200.0, 40.0);
		u64 btn = ses.host.createNode(ControlKind.Button, "go");
		tree.setTitle(btn, "RUN");
		tree.setPreferredSize(btn, 90.0, 28.0);
		u64 sw = ses.host.createNode(ControlKind.Switch, "sw");
		tree.setPreferredSize(sw, 44.0, 24.0);
		u64 hiddenChild = ses.host.createNode(ControlKind.Label, "hid");
		tree.setVisible(hiddenChild, false);
		ses.host.appendChild(win, surf);
		ses.host.appendChild(surf, btn);
		ses.host.appendChild(win, sw);
		ses.host.appendChild(win, hiddenChild);

		CommandDispatcher sesCmds = ses.commands;
		sesCmds.register(CommandSpec("demo.toggle", "Toggle"), (JSONValue _a) => {
			bool prev = tree.isChecked(sw);
			tree.setChecked(sw, !prev);
			return CommandOutcome(JSONValue.Bool(!prev), () => { tree.setChecked(sw, prev); }, () => { tree.setChecked(sw, !prev); });
		});
		ses.host.onClick(btn, (u64 _h) => { sesCmds.execute("demo.toggle", JSONValue.Object(Map<string, JSONValue>())); });
		ses.sync();

		// 1. Focus button and capture 1x Dark baseline + verify clone isolation.
		ses.host.setFocus(btn);
		RgbaFrame dark1x = shot(ses);
		u8 orig0 = dark1x.bytes[0];
		dark1x.bytes[0] = u8(orig0 ^ 0xFF);
		RgbaFrame dark1xClean = shot(ses);
		bool isoOk = dark1xClean.bytes[0] == orig0 && dark1xClean.width == 240 && dark1xClean.height == 160 && dark1xClean.backingScale == 1.0;

		// 2. Click button -> pixels change; MCP undo -> exact byte-for-byte restore!
		ses.dispatchEvent(UiSyntheticEvent.Click(btn));
		RgbaFrame afterClick = shot(ses);
		i64 clickDiff = dark1xClean.diffPixelCount(afterClick);
		ses.invokeMcpJson("{\\"method\\":\\"history/undo\\"}");
		RgbaFrame afterUndo = shot(ses);
		bool undoOk = clickDiff > 50 && dark1xClean.diffPixelCount(afterUndo) == 0;

		// 3. Switch Light vs Dark -> Light material tint renders distinctly.
		ses.dispatchEvent(UiSyntheticEvent.SetTheme(ThemeMode.Light));
		RgbaFrame light1x = shot(ses);
		bool themeDiffOk = dark1xClean.diffPixelCount(light1x) > 5000 && ses.themeMode == ThemeMode.Light;

		// 4. Scale to 2x backingScale (1.0 / backingScale AA feather, 480x320 physical pixels) and inspect frozen S2A<->S2B contract.
		ses.dispatchEvent(UiSyntheticEvent.SetScale(2.0));
		RgbaFrame light2x = shot(ses);
		RgbaFrame blank2x = RgbaFrame.allocate(480, 320, 2.0);
		blank2x.clearRgba(themeColorRgba(ThemeMode.Light, ColorToken.Canvas));
		bool scaleOk = light2x.width == 480 && light2x.height == 320 && light2x.backingScale == 2.0 && ses.backingScale == 2.0 && light2x.diffPixelCount(blank2x) > 5000;

		Vector<UiInspectNode> nodes = ses.inspectTree();
		UiInspectNode? winSnap = ses.inspectNode(win);
		UiInspectNode? btnSnap = ses.inspectNode(btn);
		UiInspectNode? hidSnap = ses.inspectNode(hiddenChild);
		bool inspectOk = nodes.length == 4 && winSnap != null && winSnap.parentHandle == null && btnSnap != null && btnSnap.parentHandle == surf && btnSnap.fontSize > 0.0 && btnSnap.fgRgba != 0 && btnSnap.bgRgba != 0 && hidSnap != null && hidSnap.parentHandle == win && !hidSnap.visible && ses.viewRebuildCount == 0;
		Console.print(f"{isoOk}:{undoOk}:{themeDiffOk}:{scaleOk}:{inspectOk}");
	} finally { ses.close(); }
}
""")
        self.assertEqual(lines, ["true:true:true:true:true"])

    def test_all_20_composed_scaffolds_with_distinct_tag_prefixes(self):
        """Mounts all 20 Layouts/Widgets with distinct tagPrefixes proving zero tag collisions and real child primitive mounts."""
        lines = self._run_ui_prog("""import Library.Core.Commands.Commands;
import Library.Core.Data.JSON;
import Library.UI.Backends.GpuSdfBackend;
import Library.UI.ControlCatalog;
import Library.UI.Geometry;
import Library.UI.IconCatalog;
import Library.UI.Layouts.AlertDialog;
import Library.UI.Layouts.ColumnGrid;
import Library.UI.Layouts.OverlayLayout;
import Library.UI.Layouts.ThreePaneLayout;
import Library.UI.Layouts.TrayPopover;
import Library.UI.Layouts.TwoPaneLayout;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.ElementPool;
import Library.UI.Widgets.Chrome;
import Library.UI.Widgets.CommandPalette;
import Library.UI.Widgets.CurveEditor;
import Library.UI.Widgets.FramebufferView;
import Library.UI.Widgets.GridView;
import Library.UI.Widgets.Inspector;
import Library.UI.Widgets.Knob;
import Library.UI.Widgets.ListView;
import Library.UI.Widgets.LogView;
import Library.UI.Widgets.StripView;
import Library.UI.Widgets.TreeView;
import Library.UI.Widgets.ZoomCanvas;

void main() {
	GpuSdfBackend be = GpuSdfBackend(1280, 800, ThemeMode.Light);
	ControlHost host = ControlHost(be, 256);
	CommandDispatcher cmds = CommandDispatcher();
	i64 cmdRuns = 0;
	cmds.register(CommandSpec("app.export", "Export project"), (JSONValue _a) => {
		cmdRuns += 1;
		return CommandOutcome(JSONValue.Int(cmdRuns));
	});
	cmds.register(CommandSpec("app.gain", "Update gain"), (JSONValue _a) => {
		cmdRuns += 1;
		return CommandOutcome(JSONValue.Int(cmdRuns));
	});

	u64 root = host.createNode(ControlKind.Window, "app");

	// 1-6: All 6 Layouts (mount TWO TwoPaneLayouts to prove distinct tagPrefix collision safety).
	ThreePaneLayout workspace = ThreePaneLayout(host, root, "ws");
	TwoPaneLayout splitA = TwoPaneLayout(host, workspace.mainHandle, "splitA", true, 0.4);
	TwoPaneLayout splitB = TwoPaneLayout(host, splitA.secondPaneHandle, "splitB", false, 0.5);
	ColumnGrid colGrid = ColumnGrid(host, splitB.firstPaneHandle, "cg12");
	OverlayLayout overlay = OverlayLayout(host, splitB.secondPaneHandle, "ov");
	TrayPopover tray = TrayPopover(host, root, "tray", "Sync", "Idle", 280.0, 260.0, ThemeMode.Light);
	AlertDialog dlgLight = AlertDialog(host, root, "dlgL", "Delete?", "Confirm action", "Delete", "Cancel", true, ThemeMode.Light);
	u32 lightSheetBg = host.tree.backgroundOf(host.tree.findByTag("dlgL.sheet") || 0) || 0;
	dlgLight.setThemeMode(host, ThemeMode.Dark);
	u32 darkSheetBg = host.tree.backgroundOf(host.tree.findByTag("dlgL.sheet") || 0) || 0;
	u64? sA = host.tree.findByTag("splitA.first");
	u64? sB = host.tree.findByTag("splitB.first");
	bool layoutsOk = sA != null && sB != null && sA != sB && lightSheetBg != darkSheetBg && workspace.rootHandle != 0 && colGrid.maxColumns == 12 && tray.rootHandle != 0 && overlay.stageHandle != overlay.hudHandle;

	// 7-11: Virtualized ListView, GridView, StripView, TreeView, LogView.
	ListView<string> lv = ListView<string>(host, workspace.sidebarHandle, "lv", 28.0, 2, (i64 i, string s) => f"{i}:{s}");
	Vector<string> lvItems = Vector<string>();
	for (i64 i = 0; i < 40; i += 1) { lvItems.push(f"item-{i}"); }
	lv.setItems(host, lvItems, 240.0, 200.0);

	GridView<i64> gv = GridView<i64>(host, splitA.firstPaneHandle, "gv", 4, 100.0, 100.0);
	gv.setItemCount(host, 500, 440.0, 300.0);

	StripView<string> sv = StripView<string>(host, overlay.stageHandle, "sv", 80.0, 64.0);
	sv.setItems(host, lvItems, 400.0);

	TreeView<string> tv = TreeView<string>(host, workspace.sidebarHandle, "tv");
	Vector<TreeNodeItem<string>> tNodes = Vector<TreeNodeItem<string>>();
	tNodes.push(TreeNodeItem<string>(1, -1, "src", "dir", IconKind.Folder, "2", false));
	tNodes.push(TreeNodeItem<string>(2, 1, "Main.btrc", "file", IconKind.File, "1KB", false));
	tv.setNodes(host, tNodes, 240.0, 200.0);
	i64 beforeExp = tv.visibleRowCount;
	tv.toggleExpanded(host, 1, 240.0, 200.0);
	i64 afterExp = tv.visibleRowCount;

	LogView logV = LogView(host, workspace.sidebarHandle, "log", 64);
	logV.append(host, LogLevel.Info, "boot complete", 10);
	logV.append(host, LogLevel.Error, "disk warning", 20);
	logV.setFilter(host, "disk");
	bool virtWidgetsOk = lv.activeRowSlotCount > 0 && gv.activeTileSlotCount > 0 && gv.targetTilePhysicalPixels(2.0) == 200 && sv.activeCellSlotCount > 0 && beforeExp == 1 && afterExp == 2 && logV.storedEntryCount == 2 && logV.visibleEntryCount == 1;

	// 12-14: ZoomCanvas, FramebufferView, CurveEditor.
	ZoomCanvas zc = ZoomCanvas(host, overlay.stageHandle, "zc", 800.0, 600.0);
	zc.zoomAround(host, 2.0, 100.0, 100.0);
	zc.setSplitWipe(host, true, 0.4);
	zc.setCropRect(host, true, Rect(0.1, 0.1, 0.8, 0.8));

	FramebufferView fbv = FramebufferView(host, overlay.stageHandle, "fb", 320, 240, FrameScaleMode.IntegerScale);
	fbv.setOverlayText(host, "320x240");
	Rect intRect = fbv.computeTargetRect(700.0, 500.0, 1.0);

	CurveEditor ce = CurveEditor(host, workspace.inspectorHandle, "curve");
	ce.addPoint(host, 0.5, 0.8);
	MemoryRange<f64> lut = MemoryRange.allocate<f64>(17);
	ce.bakeLut(lut);
	bool monotonic = true;
	for (i64 i = 1; i < lut.length; i += 1) {
		if (lut[i] + 1e-9 < lut[i - 1]) { monotonic = false; }
	}
	bool mediaNeutralOk = zc.isWipeEnabled && zc.isCropEnabled && Math.absFloat(intRect.width - 640.0) < 0.01 && Math.absFloat(intRect.height - 480.0) < 0.01 && ce.pointCount == 3 && monotonic && Math.absFloat(ce.evaluate(0.5) - 0.8) < 1e-6;

	// 15-20: Knob, LabeledSlider, Inspector, CommandPalette, StatusBar, StatusCard.
	Inspector insp = Inspector(host, workspace.inspectorHandle, "insp", cmds);
	insp.addSectionHeader(host, "Parameters");
	LabeledSlider ls = insp.addSlider(host, "Gain", 0.0, 100.0, 50.0, "app.gain", "v", "%");
	Knob kb = insp.addKnob(host, "Freq", 20.0, 20000.0, 1000.0, ValueTaper.Logarithmic, "app.gain", "v", "Hz");
	f64 k0 = kb.value;
	kb.applyDragDelta(host, -18.0, true, false);
	f64 kFine = kb.value;
	kb.resetToDefault(host);
	bool knobOk = kFine > k0 && Math.absFloat(kb.value - 1000.0) < 1e-3 && ls.sliderHandle != 0;
	insp.addSwitch(host, "Bypass", false, "app.gain", "b");
	insp.addPicker(host, "Mode", "Fast", 0);
	insp.addTextField(host, "Name", "Track 1", "Enter name");

	CommandPalette pal = CommandPalette(host, root, "pal", cmds);
	pal.setOpen(host, true);
	pal.setQuery(host, "export");
	pal.executeMatch(host, 0);

	StatusBar sb = StatusBar(host, root, "sb", 26.0, ThemeMode.Light);
	sb.addSegment(host, "state", "Ready", 1.0);
	sb.setSegmentText(host, "state", "Running");

	StatusCard cardA = StatusCard(host, workspace.inspectorHandle, "cardA", "Engine", "OK", StatusTone.Success, ThemeMode.Light);
	StatusCard cardB = StatusCard(host, workspace.inspectorHandle, "cardB", "Network", "Warn", StatusTone.Warning, ThemeMode.Dark);
	cardA.addMetric(host, "lat", "Latency", "1.2ms");
	u32 cardALight = host.tree.backgroundOf(cardA.rootHandle) || 0;
	u32 cardBDark = host.tree.backgroundOf(cardB.rootHandle) || 0;
	bool chromeOk = knobOk && pal.matchCount == 1 && cmdRuns >= 2 && sb.segmentCount == 1 && cardALight != cardBDark && cardA.metricCount == 1 && host.tree.nodeCount >= 60;

	// Audit behavioral proofs: ColumnGrid 4->8->12 breakpoints, ThreePaneLayout stage expansion on hide,
	// OverlayLayout full-size stage + compact HUD, GridView K-col + non-overlapping tile children,
	// StripView distinct X cells, CurveEditor compact Reset + positioned handles, LogView O(1) ring eviction.
	ControlHost lh = ControlHost(GpuSdfBackend(1200, 600, ThemeMode.Dark), 128);
	ColumnGrid cgTest = ColumnGrid(lh, null, "cgT", 0.0, 12, 0.0);
	u64 cgItem = lh.createNode(ControlKind.Surface, "cgItem");
	cgTest.place(lh, cgItem, 0, 0, 1, 1);
	lh.root = cgTest.rootHandle;
	lh.syncFrame(400.0, 200.0);
	f64 cgW4 = lh.layout.frame.rectOf(lh.tree, cgItem).width || 0.0;
	lh.syncFrame(800.0, 200.0);
	f64 cgW8 = lh.layout.frame.rectOf(lh.tree, cgItem).width || 0.0;
	lh.syncFrame(1200.0, 200.0);
	f64 cgW12 = lh.layout.frame.rectOf(lh.tree, cgItem).width || 0.0;
	bool cgBpOk = Math.absFloat(cgW4 - 100.0) < 0.6 && Math.absFloat(cgW8 - 100.0) < 0.6 && Math.absFloat(cgW12 - 100.0) < 0.6;

	ThreePaneLayout tpTest = ThreePaneLayout(lh, null, "tpT", 240.0, 280.0, 0.0);
	lh.root = tpTest.rootHandle;
	lh.syncFrame(1000.0, 400.0);
	f64 mainW0 = lh.layout.frame.rectOf(lh.tree, tpTest.mainHandle).width || 0.0;
	tpTest.setSidebarVisible(lh, false);
	tpTest.setInspectorVisible(lh, false);
	lh.syncFrame(1000.0, 400.0);
	f64 mainW1 = lh.layout.frame.rectOf(lh.tree, tpTest.mainHandle).width || 0.0;
	bool threePaneOk = Math.absFloat(mainW0 - 480.0) < 1.0 && Math.absFloat(mainW1 - 1000.0) < 1.0;

	OverlayLayout ovTest = OverlayLayout(lh, null, "ovT");
	lh.root = ovTest.rootHandle;
	lh.syncFrame(800.0, 500.0);
	Rect? ovStage0 = lh.layout.frame.rectOf(lh.tree, ovTest.stageHandle);
	Rect? ovHud0 = lh.layout.frame.rectOf(lh.tree, ovTest.hudHandle);
	ovTest.setHudVisible(lh, false);
	lh.syncFrame(800.0, 500.0);
	Rect? ovStage1 = lh.layout.frame.rectOf(lh.tree, ovTest.stageHandle);
	bool ovOk = ovStage0 != null && ovHud0 != null && ovStage1 != null && Math.absFloat(ovStage0.width - 800.0) < 0.5 && ovHud0.width < 300.0 && Math.absFloat(ovStage1.width - 800.0) < 0.5;

	GridView<i64> gvTest = GridView<i64>(lh, null, "gvT", 3, 100.0, 100.0, 10.0, 0);
	gvTest.setItemCount(lh, 9, 320.0, 320.0);
	lh.root = gvTest.rootHandle;
	lh.syncFrame(320.0, 320.0);
	PoolSlot? gs0 = gvTest.pool.slotForItem(0);
	PoolSlot? gs1 = gvTest.pool.slotForItem(1);
	PoolSlot? gs3 = gvTest.pool.slotForItem(3);
	Rect? gr0 = gs0 != null ? lh.layout.frame.rectOf(lh.tree, gs0.rootHandle) : null;
	Rect? gr1 = gs1 != null ? lh.layout.frame.rectOf(lh.tree, gs1.rootHandle) : null;
	Rect? gr3 = gs3 != null ? lh.layout.frame.rectOf(lh.tree, gs3.rootHandle) : null;
	Rect? gi0 = gs0 != null ? lh.layout.frame.rectOf(lh.tree, gs0.partHandle(0)) : null;
	Rect? gc0 = gs0 != null ? lh.layout.frame.rectOf(lh.tree, gs0.partHandle(1)) : null;
	bool gvLayoutOk = gr0 != null && gr1 != null && gr3 != null && gi0 != null && gc0 != null && gr1.x > gr0.x + 90.0 && gr3.y > gr0.y + 90.0 && gc0.y > gi0.y + 40.0;

	StripView<string> svTest = StripView<string>(lh, null, "svT", 80.0, 60.0, 0);
	svTest.setItems(lh, lvItems, 320.0);
	lh.root = svTest.rootHandle;
	lh.syncFrame(320.0, 60.0);
	PoolSlot? ss0 = svTest.pool.slotForItem(0);
	PoolSlot? ss1 = svTest.pool.slotForItem(1);
	Rect? sr0 = ss0 != null ? lh.layout.frame.rectOf(lh.tree, ss0.rootHandle) : null;
	Rect? sr1 = ss1 != null ? lh.layout.frame.rectOf(lh.tree, ss1.rootHandle) : null;
	bool svLayoutOk = sr0 != null && sr1 != null && Math.absFloat((sr1.x - sr0.x) - 80.0) < 1.0;

	CurveEditor ceTest = CurveEditor(lh, null, "ceT", 8, 200.0, 200.0);
	ceTest.addPoint(lh, 0.5, 0.75);
	lh.root = ceTest.rootHandle;
	lh.syncFrame(200.0, 200.0);
	Rect? rstR = lh.layout.frame.rectOf(lh.tree, ceTest.resetButtonHandle);
	Rect? p0R = lh.layout.frame.rectOf(lh.tree, ceTest.pointNodeHandle(0));
	Rect? p1R = lh.layout.frame.rectOf(lh.tree, ceTest.pointNodeHandle(1));
	bool ceLayoutOk = rstR != null && p0R != null && p1R != null && rstR.width <= 60.0 && p1R.x > p0R.x + 50.0 && p1R.y < p0R.y - 50.0;

	LogView ringLog = LogView(lh, null, "rlT", 16);
	for (i64 k = 0; k < 24; k += 1) { ringLog.append(lh, LogLevel.Info, f"line-{k}", k); }
	bool logRingOk = ringLog.storedEntryCount == 16 && ringLog.visibleEntryCount == 16;

	// Round-1 regression checks: TwoPaneLayout.dragDivider ratio sync, cyclic TreeView guard, CurveEditor spacing/order.
	f64 rBefore = splitA.splitRatio;
	splitA.dragDivider(host, 100.0, 1000.0);
	bool twoPaneRatioOk = Math.absFloat(splitA.splitRatio - (rBefore + 0.1)) < 0.02;
	TreeView<i64> cycTv = TreeView<i64>(lh, null, "cyc");
	Vector<TreeNodeItem<i64>> cycNodes = Vector<TreeNodeItem<i64>>();
	cycNodes.push(TreeNodeItem<i64>(1, -1, "root", 1, IconKind.Folder, "", true));
	cycNodes.push(TreeNodeItem<i64>(2, 1, "child", 2, IconKind.Folder, "", true));
	cycNodes.push(TreeNodeItem<i64>(1, 2, "cycle", 3, IconKind.Folder, "", true));
	cycNodes.push(TreeNodeItem<i64>(-1, -1, "bad", 4, IconKind.File, "", true));
	cycTv.setNodes(lh, cycNodes, 200.0, 200.0);
	i64 dupPt = ceTest.addPoint(lh, 0.501, 0.4);
	ceTest.movePoint(lh, 1, 0.9999, 0.5);
	var (cx0, _cy0) = ceTest.pointAt(0); var (cx1, _cy1) = ceTest.pointAt(1); var (cx2, _cy2) = ceTest.pointAt(2);
	bool curveGuardOk = dupPt == -1 && cx0 < cx1 && cx1 < cx2;
	bool auditOk = cgBpOk && threePaneOk && ovOk && gvLayoutOk && svLayoutOk && ceLayoutOk && logRingOk && twoPaneRatioOk && cycTv.visibleRowCount == 2 && curveGuardOk;
	Console.print(f"{layoutsOk}:{virtWidgetsOk}:{mediaNeutralOk}:{chromeOk}:{auditOk}");
}
""")
        self.assertEqual(lines, ["true:true:true:true:true"])

    @live_macos
    def test_macos_live_appkit_backend(self):
        """Compiles, links, and runs live macOS AppKitBackend: NSSwitch, NSVisualEffectView+NSAppearance, NSScrollView, BtrcUiFlippedView, CATransaction setFrame: (zero Auto Layout)."""
        lines = self._run_ui_prog("""import Library.UI.Backends.AppKitBackend;
import Library.UI.ControlCatalog;
import Library.UI.Geometry;
import Library.UI.MaterialCatalog;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.ElementPool;
import Library.UI.Tree.NodeStorage;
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
		u64 win = host.createNode(ControlKind.Window, "win");
		tree.setPadding(win, 10.0, 20.0, 10.0, 10.0);
		tree.setAlign(win, LayoutAlign.Start);
		u64 box = host.createNode(ControlKind.Grid, "box");
		tree.setPadding(box, 15.0, 25.0, 5.0, 5.0);
		tree.setAlign(box, LayoutAlign.Start);
		tree.setPreferredSize(box, 240.0, 200.0);
		u64 mat = host.createNode(ControlKind.Surface, "glass");
		tree.setMaterial(mat, MaterialKind.Hud);
		tree.setPreferredSize(mat, 100.0, 40.0);
		u64 sw = host.createNode(ControlKind.Switch, "sw");
		tree.setChecked(sw, true);
		tree.setPreferredSize(sw, 44.0, 24.0);
		u64 vp = host.createNode(ControlKind.Viewport, "vp");
		tree.setViewportMode(vp, ViewportMode.PanZoom2D);
		tree.setViewportContentSize(vp, 800.0, 600.0);
		tree.setPreferredSize(vp, 180.0, 100.0);
		u64 vpChild = host.createNode(ControlKind.Label, "vpChild");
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
		liveOk = be.backendKind == UiBackendKind.AppKit && coordsOk && swOn && swOff && darkApp && lightApp && flipped && scrollOk && be.directFrameWriteCount >= 5 && be.batchArrangeDepth == 0;
	} finally {
		be.close();
	}
	try { hostRef?.createNode(ControlKind.Button, "afterClose"); } catch (StateError _e) { closedGuardOk = true; }
	Console.print(f"{probeOk}:{metricsOk}:{liveOk}:{closedGuardOk}");
}
""", target="macos", env_extra={"BTRC_GUI_BACKGROUND": "1"})
        self.assertEqual(lines, ["true:true:true:true"])

    def test_docs_samples_and_cross_target_c11(self):
        """Runs all stdlib/UI doc samples (zero Library.Media!) and checks ISO C11 `-pedantic-errors` + cross-targets."""
        deps = [
            ("Library.Core", ROOT / "stdlib" / "Core"),
            ("Library.System", ROOT / "stdlib" / "System"),
            ("Library.UI", UI_STDLIB),
        ]
        results = docs.run_samples([UI_STDLIB], self._store, deps=deps, parallel=4)
        self.assertGreaterEqual(len(results), 2)
        for item in results:
            self.assertEqual(item["mode"], "run", f"expected runnable doc sample: {item}")
            self.assertTrue(item["ok"], f"{item['file']}:{item['line']}: {item['message']}")

        src = """import Library.UI.Backends.GpuSdfBackend;
import Library.UI.Backends.NativeDispatch;
import Library.UI.ControlCatalog;
import Library.UI.IconCatalog;
import Library.UI.Layouts.ThreePaneLayout;
import Library.UI.MaterialCatalog;
import Library.UI.ServiceCatalog;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.Tree.ViewTree;
import Library.UI.Virtual.VirtualIndex;

void main() {
	UiBackendKind bk = selectUiBackend("linux", false, true, false);
	UiSession ses = UiSession.headless(160, 120, 240.0, ThemeMode.Light);
	try {
		ThreePaneLayout ws = ThreePaneLayout(ses.host, null, "ws");
		ses.host.root = ws.rootHandle;
		ses.sync();
		VirtualIndex idx = VirtualIndex.uniform(1000, 24.0);
		Console.print(f"{uiBackendLabel(bk)}:{displayRefreshPeriodMs(240.0)}:{verifyContrast(ThemeMode.Dark)}:{iconSfSymbol(IconKind.Play)}:{serviceNativeApi(UiServiceKind.Menu, bk)}:{materialBlurPx(MaterialKind.Hud)}:{idx.itemCount}");
	} finally {
		ses.close();
	}
}
"""
        lines = self._run_ui_prog(src, target="c")
        self.assertEqual(lines, ["Qt 6:4.166666666666667:true:play.fill:QMenuBar/QMenu:24:1000"])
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
