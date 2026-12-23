"""End-to-end tests for declarative `Library.UI` (Step 18 Wave 1A).

Covers 9-backend `ControlCatalog`, `ServiceCatalog`, `MaterialCatalog` + `ThemeCatalog` WCAG AA/AAA
+ `IconCatalog` 5-family + reusable `command_schema` & `ui_schema` (`E0146` negative checks),
`E0141` `@closes` leak & double-close checks, dense SoA `ViewTree` + `ControlHost` + 6-pass
`LayoutEngine` (zero rebuilds on live resize, cycle rejection), 100k-item `VirtualIndex` +
`ViewportRecycler` + `LodRefinery`/`WorkScheduler` cancellation, `CommandBus` (MCP, revisions,
single-use confirmation tokens, coalesced undo/redo, `Primary+` `KeyChord`), `BasePrefabs`,
deterministic `GpuSdfBackend` PNG pixel-change/undo-restore verification, live macOS `RawAppKit` /
`AppKitBackend` linkage, and cross-target ISO C11 `-pedantic-errors` verification.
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

UI_STDLIB = ROOT / "stdlib" / "UI"
UI_DEPS = ("Library.Core", "Library.System", "Library.Media", "Library.UI")


class TestStdlibUi(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._shared_td = tempfile.TemporaryDirectory(prefix="btrc-ui-store-")
        cls._store = Path(cls._shared_td.name) / "store"

    @classmethod
    def tearDownClass(cls) -> None:
        cls._shared_td.cleanup()

    def _build_ui_prog(self, code: str, target: str = "", check_only: bool = False,
                       extra_files: dict[str, str] | None = None):
        td = tempfile.TemporaryDirectory(prefix="btrc-ui-std-")
        root = Path(td.name)
        pkg = root / "UiTestApp"
        pkg.mkdir()
        dep_lines = "\n".join(f"dependency {d};" for d in UI_DEPS)
        (pkg / "package.btrd").write_text(f"package UiTestApp;\n{dep_lines}\n")
        (pkg / "Main.btrc").write_text(code)
        for rel, txt in (extra_files or {}).items():
            p = pkg / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(txt)
        kw = {"jobs": 4, "check_only": check_only}
        if target:
            kw["target"] = target
        return td, build(pkg, self._store, **kw)

    def _run_ui_prog(self, code: str, target: str = "", extra_files: dict[str, str] | None = None,
                     env_extra: dict[str, str] | None = None) -> list[str]:
        td, res = self._build_ui_prog(code, target=target, extra_files=extra_files)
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

    def test_e0146_missing_backend_rows(self):
        """Dropping 1 backend row from controls, services, materials, or theme must fail with E0146."""
        cases = (
            ("BadControls", "ControlCatalog", "tables/controls.btrd", "tables/controls_emit.btrd",
             '@row("qt6_control"', "row WebView;", "qt6_control"),
            ("BadServices", "ServiceCatalog", "tables/services.btrd", "tables/services_emit.btrd",
             '@row("winui3_service"', "row Clipboard;", "winui3_service"),
            ("BadMaterials", "MaterialCatalog", "tables/materials.btrd", "tables/materials_emit.btrd",
             '@row("android_material"', "row HudGlass;", "android_material"),
            ("BadTheme", "ThemeCatalog", "tables/theme.btrd", "tables/theme_emit.btrd",
             '@row("high_contrast_color"', "row Accent;", "high_contrast_color"),
        )
        with tempfile.TemporaryDirectory(prefix="btrc-ui-e0146-") as raw:
            td = Path(raw)
            for name, mod, sch, tpl, pat1, pat2, exp in cases:
                with self.subTest(table=name):
                    pkg = td / name
                    shutil.copytree(UI_STDLIB, pkg, ignore=shutil.ignore_patterns("build"))
                    (pkg / "package.btrd").write_text(
                        f"package {name};\ndependency Library.Core;\ndependency Library.UI;\n"
                    )
                    (pkg / "btrc.toml").write_text(
                        f'[[generate]]\nmodule = "{name}.{mod}"\nschema = ["{sch}"]\ntemplate = "{tpl}"\n'
                    )
                    txt = (pkg / sch).read_text()
                    (pkg / sch).write_text("\n".join(
                        ln for ln in txt.splitlines() if not (pat1 in ln and pat2 in ln)
                    ) + "\n")
                    for stray in list(pkg.rglob("*.btrc")):
                        stray.unlink()
                    (pkg / "Main.btrc").write_text(f"import {name}.{mod};\nvoid main() {{}}\n")
                    res = build(pkg, self._store, jobs=2)
                    self.assertTrue(any("E0146" in d and exp in d for d in res.diagnostics), res.diagnostics)

    def test_e0141_closes_resources_leak_and_double_close(self):
        """Owned UI resources must fail compile-time E0141 on leak, double-close, and use-after-close."""
        e0141_cases = [
            ("UiSession.leak",
             "import Library.UI.Backends.GpuSdfBackend;\nvoid main() { UiSession s = UiSession(64, 64); }\n", ""),
            ("UiSession.doubleClose",
             "import Library.UI.Backends.GpuSdfBackend;\nvoid main() { UiSession s = UiSession(64, 64); s.close(); s.close(); }\n", ""),
            ("UiSession.useAfterClose",
             "import Library.UI.Backends.GpuSdfBackend;\nvoid main() { UiSession s = UiSession(64, 64); s.close(); s.sync(); }\n", ""),
            ("LodRefinery.leak",
             "import Library.System.WorkScheduler;\nimport Library.UI.Virtual.LodRefinery;\n"
             "void main() { WorkScheduler ws = WorkScheduler(1, 2); try { LodRefinery<i64> r = LodRefinery<i64>(4, 4, 4, 4, ws, 0); } finally { ws.shutdown(); } }\n",
             ""),
            ("LodRefinery.doubleClose",
             "import Library.System.WorkScheduler;\nimport Library.UI.Virtual.LodRefinery;\n"
             "void main() { WorkScheduler ws = WorkScheduler(1, 2); try { LodRefinery<i64> r = LodRefinery<i64>(4, 4, 4, 4, ws, 0); r.close(); r.close(); } finally { ws.shutdown(); } }\n",
             ""),
            ("LodRefinery.useAfterClose",
             "import Library.System.WorkScheduler;\nimport Library.UI.Virtual.LodRefinery;\n"
             "void main() { WorkScheduler ws = WorkScheduler(1, 2); try { LodRefinery<i64> r = LodRefinery<i64>(4, 4, 4, 4, ws, 0); r.close(); r.bestAvailable(1); } finally { ws.shutdown(); } }\n",
             ""),
        ]
        if sys.platform == "darwin" and os.environ.get("SDKROOT"):
            e0141_cases.extend([
                ("AppKitWindow.leak",
                 "import Library.UI.Backends.AppKitBackend;\nvoid main() { AppKitWindow w = AppKitWindow.create(\"Leak\"); }\n",
                 "macos"),
                ("AppKitWindow.doubleClose",
                 "import Library.UI.Backends.AppKitBackend;\nvoid main() { AppKitWindow w = AppKitWindow.create(\"Dbl\"); w.close(); w.close(); }\n",
                 "macos"),
                ("AppKitBackend.leak",
                 "import Library.UI.Backends.AppKitBackend;\nvoid main() { AppKitBackend b = AppKitBackend(); }\n",
                 "macos"),
                ("AppKitBackend.doubleClose",
                 "import Library.UI.Backends.AppKitBackend;\nvoid main() { AppKitBackend b = AppKitBackend(); b.close(); b.close(); }\n",
                 "macos"),
            ])
        for label, src, tgt in e0141_cases:
            with self.subTest(case=label):
                td, res = self._build_ui_prog(src, target=tgt, check_only=True)
                try:
                    self.assertTrue(any("E0141" in d for d in res.diagnostics), f"{label}: {res.diagnostics}")
                finally:
                    td.cleanup()

    def test_catalogs_wcag_icons_prefabs_and_reusable_schemas(self):
        """Verifies 9-backend catalogs, WCAG AA/AAA contrast, 5-family icons, SampleShell, 11 prefabs, and cross-package schemas."""
        custom_toml = (
            '[[generate]]\n'
            'module = "UiTestApp.CustomCommands"\n'
            'schema = ["@Library.UI:tables/command_schema.btrd", "custom_cmds.btrd"]\n'
            'template = "@Library.UI:tables/command_emit.btrd"\n\n'
            '[[generate]]\n'
            'module = "UiTestApp.CustomShell"\n'
            'schema = ["@Library.UI:tables/ui_schema.btrd", "custom_ui.btrd"]\n'
            'template = "@Library.UI:tables/ui_emit.btrd"\n'
        )
        custom_cmds = (
            '@row("command_catalog", doc = "Custom consumer commands.") row StudioExportCommands;\n'
            '@row("app_command", parent = "StudioExportCommands", code = 0, cmd_id = "app.bounce", category = "Export", label = "Bounce", '
            'doc = "Bounce \\"mix\\" C:\\\\audio\\nline2.", shortcut = "Primary+\\\\", menu_path = "File/Bounce", '
            'undoable = "false", destructive = "false", confirm = "false", qa_edge = "export:bounce") row Bounce;\n'
            '@row("app_command_param", parent = "Bounce", order = 0, ptype = "string", required = "true", doc = "Path \\"out\\" C:\\\\tmp\\nok.") row path;\n'
        )
        custom_ui = (
            '@row("ui_template", doc = "Mini dialog template.") row MiniDialog;\n'
            '@row("ui_node", parent = "MiniDialog", order = 0, kind = "Window", field_name = "root", title = "Mini", width = 320, height = 200, padding = 8, gap = 6) row root;\n'
            '@row("ui_node", parent = "MiniDialog", order = 1, kind = "Button", parent_node = "root", field_name = "goBtn", title = "Go", width = 90, height = 28) row goBtn;\n'
            '@row("ui_node", parent = "MiniDialog", order = 2, kind = "Toolbar", parent_node = "root", field_name = "hdrBar", height = 48) row hdrBar;\n'
        )
        lines = self._run_ui_prog("""import Library.Core.Data.JSON;
import Library.UI.BuiltinCommands;
import Library.UI.CommandTypes;
import Library.UI.ControlCatalog;
import Library.UI.IconCatalog;
import Library.UI.Layout.LayoutEngine;
import Library.UI.MaterialCatalog;
import Library.UI.Prefabs.BasePrefabs;
import Library.UI.SampleShell;
import Library.UI.ServiceCatalog;
import Library.UI.TestingHooks;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.ViewTree;
import UiTestApp.CustomCommands;
import UiTestApp.CustomShell;

void main() {
	// 1. 26 controls x 9 backends + ViewProp dirty masks.
	bool ctrlOk = CONTROL_KIND_COUNT == 26 && UI_BACKEND_COUNT == 9
		&& controlNativeClass(ControlKind.Button, UiBackendKind.AppKit) == "NSButton"
		&& controlNativeClass(ControlKind.Button, UiBackendKind.GTK4) == "GtkButton"
		&& controlNativeClass(ControlKind.Button, UiBackendKind.WinUI3) == "Microsoft.UI.Xaml.Controls.Button"
		&& controlNativeClass(ControlKind.Button, UiBackendKind.Web) == "button"
		&& controlNativeClass(ControlKind.GpuView, UiBackendKind.AppKit) == "MTKView"
		&& controlNativeClass(ControlKind.MaterialView, UiBackendKind.GpuSdf) == "SdfGlassBlur"
		&& controlIsFocusable(ControlKind.Slider) && !controlIsFocusable(ControlKind.Label)
		&& controlIsContainer(ControlKind.SplitLayout) && !controlIsContainer(ControlKind.Button)
		&& controlRole(ControlKind.SearchField) == "searchbox"
		&& parseControlKind("SplitLayout") == ControlKind.SplitLayout
		&& parseControlKind("NoSuchControl") == null
		&& viewPropMask(ViewProp.Title) == PROP_BIT_TITLE
		&& viewPropMask(ViewProp.Layout) == PROP_BIT_LAYOUT;

	// 2. 4 OS services x 9 backends + 7 translucent materials x 9 backends.
	bool svcMatOk = UI_SERVICE_COUNT == 4
		&& serviceIsAsync(UiServiceKind.FilePicker) && !serviceIsAsync(UiServiceKind.Clipboard)
		&& serviceNativeApi(UiServiceKind.Clipboard, UiBackendKind.AppKit) == "NSPasteboard"
		&& serviceNativeApi(UiServiceKind.FilePicker, UiBackendKind.GTK4) == "GtkFileDialog"
		&& serviceSupported(UiServiceKind.Menu, UiBackendKind.Web)
		&& !serviceSupported(UiServiceKind.TrayItem, UiBackendKind.UIKit)
		&& appkitVisualEffectMaterial(MaterialKind.HudGlass) == 13
		&& appkitVisualEffectMaterial(MaterialKind.SidebarGlass) == 7
		&& webMaterialCss(MaterialKind.PopoverGlass).contains("blur(28px)")
		&& materialBackendSpec(MaterialKind.SidebarGlass, UiBackendKind.WinUI3) == "MicaBackdrop(BaseAlt)";

	// 3. ThemeCatalog WCAG 2.1 AA/AAA verification + TypeScale/Spacing.
	f64 bwRatio = contrastRatio(ThemeColor(255, 255, 255), ThemeColor(0, 0, 0));
	bool themeOk = verifyContrast(ThemeMode.Light)
		&& verifyContrast(ThemeMode.Dark)
		&& verifyContrast(ThemeMode.HighContrast)
		&& bwRatio > 20.9 && bwRatio <= 21.01
		&& typeScaleSize(TypeScale.LargeTitle) > typeScaleSize(TypeScale.Body)
		&& spacingPx(SpacingToken.Lg) == 16;

	// 4. 5-family IconCatalog.
	bool iconOk = ICON_KIND_COUNT == 25
		&& iconForFamily(IconKind.Play, IconFamily.SfSymbol) == "play.fill"
		&& iconForFamily(IconKind.Play, IconFamily.FluentGlyph) == "E768"
		&& iconForFamily(IconKind.Play, IconFamily.Freedesktop) == "media-playback-start"
		&& iconForFamily(IconKind.Play, IconFamily.Material) == "play_arrow"
		&& iconForFamily(IconKind.Play, IconFamily.VectorPath).startsWith("M");

	// 5. BuiltinCommands + cross-package StudioExportCommands (quotes/backslash/newline JSON escape) & CustomShell (height-only node) + SampleShell + all 11 BasePrefabs.
	Vector<JSONValue>? builtinTools = JSON.asArray(JSON.parse(UiBuiltinCommands.mcpToolsListJson()));
	Vector<JSONValue>? customTools = JSON.asArray(JSON.parse(StudioExportCommands.mcpToolsListJson()));
	AppCommandDesc? bounceDesc = StudioExportCommands.find("app.bounce");
	bool cmdOk = builtinTools.length == 10
		&& customTools.length == 1
		&& UiBuiltinCommands.qaEdges().length == 10
		&& UiBuiltinCommands.cliHelpText().contains("ui.undo")
		&& StudioExportCommands.cliHelpText().contains("Primary+\\\\")
		&& bounceDesc.shortcut == "Primary+\\\\"
		&& JSON.asObject(JSON.parse(bounceDesc.paramsSchemaJson || "")) != null;

	ViewTree tree = ViewTree();
	WorkspaceShellRefs ws = buildWorkspaceShell(tree);
	MiniDialogRefs mini = buildMiniDialog(tree);
	SplitWorkspace split = SplitWorkspace();
	u64 spRoot = split.mount(tree, ws.canvas, SplitWorkspaceProps(0.3, true, MaterialKind.SidebarGlass));
	split.update(tree, spRoot, SplitWorkspaceProps(0.35, true, MaterialKind.HudGlass));
	AdaptiveToolbar tb = AdaptiveToolbar();
	u64 tbRoot = tb.mount(tree, split.contentHandle, AdaptiveToolbarProps("Session"));
	tb.update(tree, tbRoot, AdaptiveToolbarProps("Master"));
	SearchBar sb = SearchBar();
	u64 sbRoot = sb.mount(tree, tbRoot, SearchBarProps("Filter...", "kick"));
	sb.update(tree, sbRoot, SearchBarProps("Filter...", "snare"));
	InspectorForm insp = InspectorForm();
	u64 inspRoot = insp.mount(tree, split.sidebarHandle, InspectorFormProps("Channel"));
	PropertySlider ps = PropertySlider();
	u64 psRoot = ps.mount(tree, inspRoot, PropertySliderProps("Gain", 0.5, 0.0, 2.0));
	ps.update(tree, psRoot, PropertySliderProps("Gain", 1.25, 0.0, 2.0));
	RotaryKnob rk = RotaryKnob();
	u64 rkRoot = rk.mount(tree, inspRoot, RotaryKnobProps("Pan", 0.0, -1.0, 1.0));
	rk.update(tree, rkRoot, RotaryKnobProps("Pan", 0.5, -1.0, 1.0));
	LogViewer lv = LogViewer();
	u64 lvRoot = lv.mount(tree, split.contentHandle, LogViewerProps("Log", "ok"));
	CommandPalette cp = CommandPalette();
	u64 cpRoot = cp.mount(tree, ws.root, CommandPaletteProps("Run...", false));
	StatusBar st = StatusBar();
	u64 stRoot = st.mount(tree, ws.root, StatusBarProps("Idle", "48 kHz"));
	TelemetryOverlay ov = TelemetryOverlay();
	u64 ovRoot = ov.mount(tree, ws.root, TelemetryOverlayProps());
	AlertSheet al = AlertSheet();
	u64 alRoot = al.mount(tree, ws.root, AlertSheetProps("Delete", "Sure?", "Delete", "Cancel", true, false));
	bool destrOk = tree.backgroundOf(al.confirmHandle) == themeColor(ThemeMode.Dark, ColorToken.Danger).packedRgba
		&& tree.ariaLabelOf(al.confirmHandle) == "destructive";
	al.update(tree, alRoot, AlertSheetProps("Save", "Apply?", "Save", "Cancel", false, true));
	destrOk = destrOk && tree.backgroundOf(al.confirmHandle) == themeColor(ThemeMode.Dark, ColorToken.Accent).packedRgba;
	i64 beforeBadMount = tree.nodeCount;
	bool badMountClean = false;
	try {
		AlertSheet badAl = AlertSheet();
		badAl.mount(tree, ws.playBtn, AlertSheetProps("Bad", "Fail"));
	} catch (InvalidArgumentError e) {
		badMountClean = tree.nodeCount == beforeBadMount;
	}
	// Verify ui_emit height-only node sets preferred height = 48.0 via LayoutEngine.
	LayoutEngine miniLay = LayoutEngine();
	miniLay.solve(tree, mini.root, 320.0, 200.0);
	UiRect? hdrRect = miniLay.frame.rectOf(tree, mini.hdrBar);
	bool heightOnlyOk = Math.absFloat((hdrRect.height || -1.0) - 48.0) < 0.01;
	bool prefabOk = tree.titleOf(ws.playBtn) == "Play"
		&& tree.titleOf(mini.goBtn) == "Go"
		&& tree.textOf(tb.titleHandle) == "Master"
		&& tree.textOf(sbRoot) == "snare"
		&& Math.absFloat(tree.valueOf(ps.sliderHandle) - 1.25) < 0.001
		&& Math.absFloat(tree.valueOf(rk.dialHandle) - 0.5) < 0.001
		&& destrOk && badMountClean && heightOnlyOk
		&& tree.isValid(lvRoot) && tree.isValid(cpRoot) && tree.isValid(stRoot) && tree.isValid(ovRoot) && tree.isValid(alRoot);

	Console.print(ctrlOk && svcMatOk && themeOk && iconOk && cmdOk && prefabOk);
}
""", extra_files={"btrc.toml": custom_toml, "custom_cmds.btrd": custom_cmds, "custom_ui.btrd": custom_ui})
        self.assertEqual(lines, ["true"])

    def test_view_tree_layout_engine_and_control_host(self):
        """Verifies O(dirty_props) reconcile, cycle rejection, 6-pass layout, live resize viewRebuilds==0, focus, quietDepth, and slider gestures."""
        lines = self._run_ui_prog("""import Library.UI.Backends.GpuSdfBackend;
import Library.UI.ControlCatalog;
import Library.UI.TestingHooks;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.ViewTree;

void main() {
	GpuSdfBackend be = GpuSdfBackend(800, 600);
	ControlHost host = ControlHost(be, 64);
	ViewTree tree = host.tree;
	be.bindScene(tree, host.layout);

	u64 win = host.createNode(ControlKind.Window, "win");
	u64 topBar = host.createNode(ControlKind.Toolbar, "bar");
	tree.setHorizontal(topBar, true); tree.setPreferredSize(topBar, 0.0, 40.0); tree.setPaddingUniform(topBar, 6.0); tree.setGap(topBar, 8.0);
	u64 btn = host.createNode(ControlKind.Button, "btn");
	tree.setTitle(btn, "Run"); tree.setPreferredSize(btn, 80.0, 28.0);
	u64 lbl = host.createNode(ControlKind.Label, "lbl"); tree.setText(lbl, "Status");
	u64 sld = host.createNode(ControlKind.Slider, "sld");
	tree.setRange(sld, 0.0, 100.0); tree.setValue(sld, 25.0); tree.setFlexGrow(sld, 1.0);
	u64 split = host.createNode(ControlKind.SplitLayout, "split");
	tree.setHorizontal(split, true); tree.setSplitRatio(split, 0.25); tree.setFlexGrow(split, 1.0); tree.setGap(split, 4.0);
	u64 left = host.createNode(ControlKind.Panel, "left");
	u64 right = host.createNode(ControlKind.Grid, "right");
	tree.setGridColumns(right, 2); tree.setPaddingUniform(right, 8.0); tree.setGap(right, 8.0);
	u64 g0 = host.createNode(ControlKind.Button, "g0"); tree.setPreferredSize(g0, 0.0, 30.0);
	u64 g1 = host.createNode(ControlKind.Button, "g1"); tree.setPreferredSize(g1, 0.0, 30.0);
	u64 g2 = host.createNode(ControlKind.Button, "g2"); tree.setPreferredSize(g2, 0.0, 30.0);
	host.appendChild(win, topBar); host.appendChild(topBar, btn); host.appendChild(topBar, lbl); host.appendChild(topBar, sld);
	host.appendChild(win, split); host.appendChild(split, left); host.appendChild(split, right);
	host.appendChild(right, g0); host.appendChild(right, g1); host.appendChild(right, g2);

	// 1. Tree integrity: self-parent, cycle, non-container parent, NaN guards rejected.
	bool guardsOk = true;
	try { tree.appendChild(win, win); guardsOk = false; } catch (InvalidArgumentError e) {}
	try { tree.appendChild(right, win); guardsOk = false; } catch (InvalidArgumentError e) {}
	try { tree.appendChild(btn, lbl); guardsOk = false; } catch (InvalidArgumentError e) {}
	try { tree.setOpacity(btn, Math.nan()); guardsOk = false; } catch (InvalidArgumentError e) {}
	try { host.layout.solve(tree, win, Math.inf(), 400.0); guardsOk = false; } catch (InvalidArgumentError e) {}

	// 2. First sync (11 nodes) + steady-state zero-change solve + O(dirty_props) single-node update.
	i64 changed0 = host.syncFrame(800.0, 600.0);
	i64 changedRepeat = host.syncFrame(800.0, 600.0);
	i64 prevPropUpdates = be.propUpdateCount;
	tree.setValue(sld, 60.0);
	i64 flushedOne = host.syncFrame(800.0, 600.0);
	bool dirtyOk = changed0 == 11 && changedRepeat == 0 && flushedOne == 0
		&& (be.propUpdateCount - prevPropUpdates) == 1
		&& host.layout.textCache.hitCount > 0;

	// 3. Solved geometry verification (split ratio, grid 2-col row wrap).
	UiRect? leftR = host.layout.frame.rectOf(tree, left);
	UiRect? rightR = host.layout.frame.rectOf(tree, right);
	UiRect? g0R = host.layout.frame.rectOf(tree, g0);
	UiRect? g1R = host.layout.frame.rectOf(tree, g1);
	UiRect? g2R = host.layout.frame.rectOf(tree, g2);
	bool geomOk = leftR != null && rightR != null && g0R != null && g1R != null && g2R != null
		&& Math.absFloat(leftR.width - 199.0) < 1.5
		&& Math.absFloat(rightR.width - 597.0) < 1.5
		&& g1R.x > g0R.x && Math.absFloat(g1R.y - g0R.y) < 0.01
		&& g2R.y > g0R.y && Math.absFloat(g2R.x - g0R.x) < 0.01;

	// 4. Live resize sweep (20 sizes): viewRebuilds MUST stay 0 and solveZeroAlloc works.
	for (i64 k = 0; k < 20; k += 1) {
		f64 w = 640.0 + f64(k) * 32.0;
		f64 h = 400.0 + f64(k) * 16.0;
		host.syncFrame(w, h);
	}
	bool resizeOk = host.viewRebuilds == 0 && host.batchArrangeTransactions >= 20;

	// 5. quietDepth suppression, focus chain (skipping Label), slider preview/cancel/commit.
	i64 clicks = 0;
	host.onClick(btn, (u64 h) => { clicks += 1; });
	host.withQuiet(() => { host.dispatchClick(btn); });
	bool quietOk = clicks == 0 && host.quietDepth == 0;
	host.dispatchClick(btn);
	quietOk = quietOk && clicks == 1;

	u64? f1 = host.focusNext();
	u64? f2 = host.focusNext();
	bool focusOk = f1 != null && f2 != null && f1 != lbl && f2 != lbl && f1 != f2;

	i64 commits = 0;
	f64 lastVal = 0.0;
	host.onSliderChanged(sld, (u64 h, f64 v, bool committed) => {
		lastVal = v;
		if (committed) { commits += 1; }
	});
	host.beginSliderGesture(sld);
	host.dispatchSlider(sld, 80.0, false);
	host.cancelSliderGesture();
	f64 afterCancel = tree.valueOf(sld);
	host.dispatchSlider(sld, 90.0, true);
	bool sliderOk = Math.absFloat(afterCancel - 60.0) < 0.001
		&& Math.absFloat(tree.valueOf(sld) - 90.0) < 0.001
		&& Math.absFloat(lastVal - 90.0) < 0.001
		&& commits == 1;

	Console.print(f"{guardsOk}:{dirtyOk}:{geomOk}:{resizeOk}:{quietOk}:{focusOk}:{sliderOk}");
}
""")
        self.assertEqual(lines, ["true:true:true:true:true:true:true"])

    def test_virtual_index_100k_viewport_recycler_and_lod_refinery(self):
        """Verifies 100k-item uniform & Fenwick VirtualIndex, bounded ViewportRecycler, and LodRefinery cancellation."""
        lines = self._run_ui_prog("""import Library.System.WorkScheduler;
import Library.UI.Virtual.LodRefinery;
import Library.UI.Virtual.ViewportRecycler;
import Library.UI.Virtual.VirtualIndex;

void main() {
	// 1. Uniform 100,000 items O(1).
	VirtualIndex uni = VirtualIndex.uniform(100000, 30.0);
	var (uFirst, uEnd) = uni.visibleRange(1500000.0, 300.0, 2);
	bool uniOk = uni.itemCount == 100000 && Math.absFloat(uni.totalHeight - 3000000.0) < 0.01
		&& Math.absFloat(uni.offsetOf(50000) - 1500000.0) < 0.01
		&& uni.itemAtOffset(1500000.0) == 50000
		&& uni.itemAtOffset(Math.nan()) == 0
		&& uFirst == 49998 && uEnd == 50012;

	// 2. Variable-height 100,000 items O(log N) Fenwick tree.
	VirtualIndex varIdx = VirtualIndex.variable(100000, 20.0);
	varIdx.updateHeight(0, 50.0);
	varIdx.updateHeight(1000, 120.0);
	varIdx.updateHeight(50000, 80.0);
	varIdx.updateHeight(99999, 40.0);
	f64 off50k = varIdx.offsetOf(50000);
	f64 off50k1 = varIdx.offsetOf(50001);
	bool varOk = Math.absFloat(varIdx.totalHeight - (2000000.0 + 210.0)) < 0.01
		&& Math.absFloat(off50k - (50000.0 * 20.0 + 130.0)) < 0.01
		&& Math.absFloat(off50k1 - (off50k + 80.0)) < 0.01
		&& varIdx.itemAtOffset(off50k + 1.0) == 50000
		&& varIdx.itemAtOffset(off50k + 79.5) == 50000
		&& varIdx.itemAtOffset(off50k1 + 0.5) == 50001
		&& varIdx.itemAtOffset(varIdx.totalHeight + 500.0) == 99999;

	// 3. ViewportRecycler bounded slots across 0..100,000 scroll (down and up).
	ViewportRecycler<i64> rec = ViewportRecycler<i64>(32, 2);
	bool boundOk = true;
	for (i64 step = 0; step < 50; step += 1) {
		f64 y = f64(step) * 59000.0;
		rec.updateViewport(uni, y, 300.0, (i64 k) => k * 10);
		i64 winLen = rec.visibleEnd - rec.visibleFirst;
		if (rec.activeSlots > winLen || rec.activeSlots > rec.capacity) {
			boundOk = false;
		}
	}
	bool dirDown = rec.scrollDirection == 1;
	rec.updateViewport(uni, 0.0, 300.0, (i64 k) => k * 10);
	bool dirUp = rec.scrollDirection == -1 && rec.getResident(0) == 0 && rec.getResident(99999) == null;

	// 4. LodRefinery + WorkScheduler progressive refinement and atomic generation cancellation.
	WorkScheduler ws = WorkScheduler(2, 4);
	bool lodOk = false;
	try {
		LodRefinery<i64> ref = LodRefinery<i64>(16, 16, 16, 16, ws, 0);
		try {
			ref.setVisibleWindow(0, 10);
			ref.commitDirect(7, LodStage.Placeholder, 100);
			var (st0, v0) = ref.bestAvailable(7);
			ref.requestRefine(7, LodStage.Preview, 1, () => 200);
			ref.requestRefine(7, LodStage.Retina2x, 0, () => 400);
			i64 tries = 0;
			while (tries < 5000) {
				ref.drainCompleted(16);
				var (curSt, _) = ref.bestAvailable(7);
				if (curSt == LodStage.Retina2x) {
					break;
				}
				tries += 1;
			}
			var (st1, v1) = ref.bestAvailable(7);
			i64 oldGen = ref.generation;
			for (i64 k = 0; k < 20; k += 1) {
				ref.requestRefine(8, LodStage.Viewport, k, () => 999);
			}
			i64 newGen = ref.cancelStaleWork();
			ref.drainCompleted(64);
			var (st8, v8) = ref.bestAvailable(8);
			lodOk = st0 == LodStage.Placeholder && v0 == 100
				&& st1 == LodStage.Retina2x && v1 == 400
				&& newGen > oldGen && v8 == null;
		} finally {
			ref.close();
		}
	} finally {
		ws.shutdown();
	}

	Console.print(uniOk && varOk && boundOk && dirDown && dirUp && lodOk);
}
""")
        self.assertEqual(lines, ["true"])

    def test_command_bus_mcp_revisions_confirmations_and_keychords(self):
        """Verifies MCP tools/list, expectRevision conflicts, single-use confirmation tokens, undo coalescing, and Primary+ KeyChord."""
        lines = self._run_ui_prog("""import Library.Core.Commands.Commands;
import Library.Core.Data.JSON;
import Library.UI.BuiltinCommands;
import Library.UI.CommandTypes;
import Library.UI.Tree.CommandBus;

void main() {
	CommandBus bus = CommandBus();
	i64 zoomLevel = 100;
	i64 deletedCount = 0;

	AppCommandDesc zoomDesc = UiBuiltinCommands.describe(UiBuiltinCommandsKind.ZoomIn);
	bus.register(zoomDesc, (JSONValue params) => {
		i64 prev = zoomLevel;
		i64 next = zoomLevel + 10;
		zoomLevel = next;
		return CommandOutcome(JSONValue.Int(next), () => { zoomLevel = prev; }, () => { zoomLevel = next; });
	});

	AppCommandDesc delDesc = UiBuiltinCommands.describe(UiBuiltinCommandsKind.DeleteSelection);
	bus.register(delDesc, (JSONValue params) => {
		deletedCount += 1;
		return CommandOutcome(JSONValue.Int(deletedCount));
	});

	// 1. MCP tools/list.
	Map<string, JSONValue>? listEnv = JSON.asObject(JSON.parse(bus.handleMcpJson("{\\"method\\":\\"tools/list\\"}")));
	bool listOk = false;
	if (listEnv != null) {
		JSONValue? resV = listEnv["result"];
		if (resV != null) {
			Map<string, JSONValue>? resObj = JSON.asObject(resV);
			if (resObj != null) {
				JSONValue? toolsV = resObj["tools"];
				if (toolsV != null) {
					Vector<JSONValue>? tools = JSON.asArray(toolsV);
					listOk = tools.length == 2;
				}
			}
		}
	}

	// 2. Coalesced gesture undo/redo + expectRevision concurrency check.
	bus.history.beginGesture("ui.zoom");
	bus.execute("ui.zoomIn", JSONValue.Object(Map<string, JSONValue>()), 0, null, 100);
	bus.execute("ui.zoomIn", JSONValue.Object(Map<string, JSONValue>()), 1, null, 200);
	bus.history.endGesture();
	bool revOk = zoomLevel == 120 && bus.revision == 2 && bus.history.undoCount == 1;

	// Stale expectRevision rejected via MCP.
	string conflictJson = bus.handleMcpJson("{\\"method\\":\\"tools/call\\",\\"params\\":{\\"name\\":\\"ui.zoomIn\\",\\"expectRevision\\":0}}");
	Map<string, JSONValue>? cEnv = JSON.asObject(JSON.parse(conflictJson));
	bool conflictOk = false;
	if (cEnv != null) {
		JSONValue? cOkV = cEnv["ok"];
		if (cOkV != null) {
			conflictOk = JSON.asBool(cOkV) == false && zoomLevel == 120;
		}
	}

	// 3. KeyChord Primary+ resolution (Cmd on Apple, Ctrl on Linux/Windows) & undo/redo dispatch.
	KeyChord? kc = KeyChord.parse("Primary+Shift+Z");
	bool chordFmtOk = kc?.format(true) == "Shift+Cmd+Z" && kc?.format(false) == "Ctrl+Shift+Z";
	bool undoneApple = bus.dispatchShortcut("Cmd+Z", true);
	bool afterUndo = undoneApple && zoomLevel == 100;
	bool redoneLinux = bus.dispatchShortcut("Ctrl+Shift+Z", false);
	bool afterRedo = redoneLinux && zoomLevel == 120;

	// 4. Single-use destructive confirmation token + undo barrier.
	Map<string, JSONValue> delArgs = {"targetId": JSONValue.Text("clip-9")};
	JSONValue chal = bus.execute("ui.deleteSelection", JSONValue.Object(delArgs));
	string tok = "";
	Map<string, JSONValue>? chalObj = JSON.asObject(chal);
	if (chalObj != null) {
		JSONValue? tokV = chalObj["confirmationToken"];
		if (tokV != null) {
			tok = JSON.asString(tokV) || "";
		}
	}
	bool chalOk = tok.length > 0 && deletedCount == 0;
	bus.execute("ui.deleteSelection", JSONValue.Object(delArgs), bus.revision, tok);
	bool delApplied = deletedCount == 1 && bus.undoBarriers == 1 && !bus.history.canUndo;
	bool replayRejected = false;
	try {
		bus.execute("ui.deleteSelection", JSONValue.Object(delArgs), bus.revision, tok);
	} catch (InvalidArgumentError e) {
		replayRejected = true;
	}

	Console.print(listOk && revOk && conflictOk && chordFmtOk && afterUndo && afterRedo && chalOk && delApplied && replayRejected);
}
""")
        self.assertEqual(lines, ["true"])

    def test_gpu_sdf_backend_png_pixel_diff_and_undo_restore(self):
        """Renders deterministic PNG via GpuSdfBackend, verifies click changes pixels, and undo restores exact pixels."""
        lines = self._run_ui_prog("""import Library.Core.Commands.Commands;
import Library.Core.Data.JSON;
import Library.Media.Image;
import Library.Media.PngCodec;
import Library.UI.Backends.GpuSdfBackend;
import Library.UI.BuiltinCommands;
import Library.UI.CommandTypes;
import Library.UI.ControlCatalog;
import Library.UI.MaterialCatalog;
import Library.UI.TestingHooks;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.CommandBus;
import Library.UI.Tree.ViewTree;

void main() {
	UiSession ses = UiSession(320, 180, ThemeMode.Dark);
	try {
		ViewTree tree = ses.tree;
		CommandBus cmds = ses.commands;
		u64 win = ses.host.createNode(ControlKind.Window, "win"); tree.setPaddingUniform(win, 12.0); tree.setGap(win, 10.0);
		u64 bar = ses.host.createNode(ControlKind.Toolbar, "bar"); tree.setHorizontal(bar, true); tree.setPreferredSize(bar, 0.0, 36.0); tree.setGap(bar, 8.0); tree.setMaterial(bar, MaterialKind.ToolbarGlass);
		u64 btn = ses.host.createNode(ControlKind.Button, "actionBtn"); tree.setTitle(btn, "PLAY"); tree.setPreferredSize(btn, 88.0, 28.0);
		u64 sw = ses.host.createNode(ControlKind.Switch, "muteSw"); tree.setPreferredSize(sw, 48.0, 24.0);
		u64 sld = ses.host.createNode(ControlKind.Slider, "volSld"); tree.setRange(sld, 0.0, 100.0); tree.setValue(sld, 20.0); tree.setPreferredSize(sld, 240.0, 24.0);
		u64 prog = ses.host.createNode(ControlKind.ProgressIndicator, "prog"); tree.setProgress(prog, 0.45); tree.setPreferredSize(prog, 240.0, 12.0);
		ses.host.appendChild(win, bar); ses.host.appendChild(bar, btn); ses.host.appendChild(bar, sw);
		ses.host.appendChild(win, sld); ses.host.appendChild(win, prog);

		// Wire button click to an undoable command mutating Switch + Slider.
		AppCommandDesc toggleDesc = UiBuiltinCommands.describe(UiBuiltinCommandsKind.ZoomIn);
		cmds.register(toggleDesc, (JSONValue p) => {
			bool prevSw = tree.isChecked(sw);
			f64 prevVal = tree.valueOf(sld);
			tree.setChecked(sw, !prevSw);
			tree.setValue(sld, 85.0);
			return CommandOutcome(JSONValue.Bool(true), () => {
				tree.setChecked(sw, prevSw);
				tree.setValue(sld, prevVal);
			}, () => {
				tree.setChecked(sw, !prevSw);
				tree.setValue(sld, 85.0);
			});
		});
		ses.host.onClick(btn, (u64 h) => {
			cmds.execute("ui.zoomIn", JSONValue.Object(Map<string, JSONValue>()));
		});

		// 1. Focus action button, capture baseline PNG, and copy raw RGBA8 bytes.
		ses.host.setFocus(btn);
		MemoryRange<u8> png0 = ses.capturePng();
		ImageBuffer dec0 = PngCodec.decode(png0);
		bool pngOk = png0.length > 64 && png0[0] == 0x89 && png0[1] == 0x50 && dec0.width == 320 && dec0.height == 180;
		MemoryRange<u8> before = MemoryRange.allocate<u8>(dec0.bytes.length);
		before.copyFrom(dec0.bytes);

		// 2. Dispatch synthetic Click on button -> pixels must change deterministically.
		ses.dispatchEvent(UiSyntheticEvent.Click(btn));
		ImageBuffer frameAfter = ses.captureFrame();
		i64 diffPixels = 0;
		for (i64 i = 0; i < before.length; i += 4) {
			if (before[i] != frameAfter.bytes[i] || before[i + 1] != frameAfter.bytes[i + 1] || before[i + 2] != frameAfter.bytes[i + 2]) {
				diffPixels += 1;
			}
		}

		// 3. Undo via MCP -> framebuffer must match baseline byte-for-byte!
		ses.invokeMcpJson("{\\"method\\":\\"history/undo\\"}");
		ImageBuffer frameUndo = ses.captureFrame();
		bool undoRestored = before.equals(frameUndo.bytes);
		bool inspectOk = ses.inspectTree().length == 6 && ses.viewRebuildCount == 0;

		Console.print(f"{pngOk}:{diffPixels > 100}:{undoRestored}:{inspectOk}");
	} finally {
		ses.close();
	}
}
""")
        self.assertEqual(lines, ["true:true:true:true"])

    @unittest.skipUnless(sys.platform == "darwin" and bool(os.environ.get("SDKROOT")), "macOS SDK required")
    def test_macos_raw_appkit_linkage_and_backend(self):
        """Compiles & links live macOS RawAppKit + AppKitBackend: MaterialView, Switch state, nested coords, and close guards."""
        lines = self._run_ui_prog("""import Library.UI.Backends.AppKitBackend;
import Library.UI.ControlCatalog;
import Library.UI.MaterialCatalog;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.NodeStorage;
import Library.UI.Tree.ViewTree;

void main() {
	bool probeOk = probeAppKitRuntime();
	AppKitBackend be = AppKitBackend();
	ControlHost? hostRef = null;
	bool closedGuardOk = false;
	bool liveOk = false;
	try {
		ControlHost host = ControlHost(be, 32);
		hostRef = host;
		ViewTree tree = host.tree;
		u64 win = host.createNode(ControlKind.Window, "win");
		tree.setPadding(win, 10.0, 20.0, 10.0, 10.0);
		tree.setAlign(win, LayoutAlign.Start);
		u64 box = host.createNode(ControlKind.Panel, "box");
		tree.setPadding(box, 15.0, 25.0, 5.0, 5.0);
		tree.setAlign(box, LayoutAlign.Start);
		tree.setPreferredSize(box, 200.0, 150.0);
		u64 mat = host.createNode(ControlKind.MaterialView, "glass");
		tree.setMaterial(mat, MaterialKind.HudGlass);
		tree.setPreferredSize(mat, 100.0, 40.0);
		u64 sw = host.createNode(ControlKind.Switch, "sw");
		tree.setChecked(sw, true);
		tree.setPreferredSize(sw, 44.0, 24.0);
		host.appendChild(win, box);
		host.appendChild(box, mat);
		host.appendChild(box, sw);
		host.syncFrame(400.0, 300.0);

		// Verify depth-2 nested child constraint constants are parent-relative (15, 25), NOT world (25, 45).
		var (mx, my, mw, mh) = be.constraintConstants(mat) || (-1.0, -1.0, -1.0, -1.0);
		bool coordsOk = Math.absFloat(mx - 15.0) < 0.01 && Math.absFloat(my - 25.0) < 0.01
			&& Math.absFloat(mw - 100.0) < 0.01 && Math.absFloat(mh - 40.0) < 0.01;
		bool swOn = be.switchStateOf(sw) == 1;
		tree.setChecked(sw, false); host.syncFrame(400.0, 300.0);
		bool swOff = be.switchStateOf(sw) == 0;
		// Detach + reattach tail child `sw` at strictly identical geometry (15, 65, 44, 24) must rebuild constraints.
		host.removeChild(box, sw); host.appendChild(box, sw); host.syncFrame(400.0, 300.0);
		var (sx, sy, swW, swH) = be.constraintConstants(sw) || (-1.0, -1.0, -1.0, -1.0);
		bool reattachOk = Math.absFloat(sx - 15.0) < 0.01 && Math.absFloat(sy - 65.0) < 0.01 && Math.absFloat(swW - 44.0) < 0.01 && Math.absFloat(swH - 24.0) < 0.01;
		host.destroySubtree(box);
		liveOk = be.backendKind == UiBackendKind.AppKit && coordsOk && swOn && swOff && reattachOk && be.batchArrangeDepth == 0;
	} finally {
		be.close();
	}
	try { hostRef?.createNode(ControlKind.Button, "afterClose"); } catch (StateError e) { closedGuardOk = true; }
	Console.print(f"{probeOk}:{liveOk}:{closedGuardOk}");
}
""", target="macos", env_extra={"BTRC_GUI_BACKGROUND": "1"})
        self.assertEqual(lines, ["true:true:true"])

    def test_audit_regressions_soundness_and_safety(self):
        """Regression suite for all Round-1 Critical & High audit fixes."""
        lines = self._run_ui_prog("""import Library.Core.Bytes.Ascii;
import Library.Core.Commands.Commands;
import Library.Core.Data.JSON;
import Library.Media.Image;
import Library.System.WorkScheduler;
import Library.UI.Backends.GpuSdfBackend;
import Library.UI.BuiltinCommands;
import Library.UI.ControlCatalog;
import Library.UI.Layout.LayoutEngine;
import Library.UI.TestingHooks;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.CommandBus;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.ViewTree;
import Library.UI.Virtual.LodRefinery;
import Library.UI.Virtual.ViewportRecycler;
import Library.UI.Virtual.VirtualIndex;

class FailOnceSink implements IUiReconcileSink {
	i64 seen = 0;
	bool armed = true;
	public void onNodeDirty(ViewTree tree, u64 handle, u64 dirtyMask) {
		self.seen += 1;
		if (self.armed && self.seen == 1) { self.armed = false; throw StateError("boom"); }
	}
}

class ThrowArrangeBackend implements IUiBackend {
	i64 begins = 0;
	i64 ends = 0;
	@inline @realtime public UiBackendKind backendKind { get => UiBackendKind.GpuSdf; }
	public void createNativeNode(u64 handle, ControlKind kind) {}
	public void destroyNativeNode(u64 handle) {}
	public void attachChild(u64 parent, u64 child) {}
	public void detachChild(u64 parent, u64 child) {}
	public void updateProps(ViewTree tree, u64 handle, u64 dirtyMask) {}
	public void beginBatchArrange() { self.begins += 1; }
	public void arrangeNode(u64 handle, f64 x, f64 y, f64 width, f64 height) { throw StateError("arrange fail"); }
	public void endBatchArrange() { self.ends += 1; }
}

void main() {
	// 1. ViewTree dirtyQueue create/destroy recycling wrap + reconcile exception/re-entrancy safety.
	ViewTree vt = ViewTree(16);
	for (i64 i = 0; i < 200; i += 1) {
		u64 tmp = vt.createNode(ControlKind.Button, "");
		vt.setTitle(tmp, "x");
		vt.destroySubtree(tmp);
	}
	u64 a = vt.createNode(ControlKind.Button, "a");
	u64 b = vt.createNode(ControlKind.Button, "b");
	FailOnceSink fs = FailOnceSink();
	bool threwRec = false;
	try { vt.reconcile(fs); } catch (StateError e) { threwRec = true; }
	i64 afterRec = vt.reconcile(fs);
	bool vtOk = threwRec && afterRec == 2 && vt.dirtyNodeCount == 0;

	// 2. LodRefinery throwing/canceled jobs never leak SlotPool slots + commitDirect beats stale job.
	WorkScheduler ws = WorkScheduler(2, 2);
	bool lodOk = false;
	try {
		LodRefinery<i64> ref = LodRefinery<i64>(2, 2, 2, 2, ws, 0);
		try {
			ref.setVisibleWindow(0, 10);
			for (i64 k = 0; k < 20; k += 1) {
				ref.requestRefine(k % 2, LodStage.Preview, 0, () => { throw StateError("decode fail"); });
			}
			ref.cancelStaleWork();
			ref.requestRefine(1, LodStage.Preview, 0, () => 111);
			ref.commitDirect(1, LodStage.Preview, 777);
			for (i64 t = 0; t < 2000; t += 1) {
				ref.drainCompleted(16);
			}
			var (st1, v1) = ref.bestAvailable(1);
			ref.requestRefine(2, LodStage.Preview, 0, () => 222);
			for (i64 t = 0; t < 5000; t += 1) {
				ref.drainCompleted(16);
				var (_, vv) = ref.bestAvailable(2);
				if (vv == 222) { break; }
			}
			var (st2, v2) = ref.bestAvailable(2);
			lodOk = st1 == LodStage.Preview && v1 == 777 && st2 == LodStage.Preview && v2 == 222;
		} finally { ref.close(); }
	} finally { ws.shutdown(); }

	// 3. CommandBus argument-swap, stale-rev token rejection, 64-token cap, non-string confirmation, JSON-RPC id & code.
	CommandBus bus = CommandBus();
	i64 delRuns = 0;
	bus.register(UiBuiltinCommands.describe(UiBuiltinCommandsKind.DeleteSelection), (JSONValue p) => { delRuns += 1; return CommandOutcome(JSONValue.Int(delRuns)); });
	bus.register(UiBuiltinCommands.describe(UiBuiltinCommandsKind.ZoomIn), (JSONValue p) => CommandOutcome(JSONValue.Int(1)));
	Map<string, JSONValue> argsA = {"targetId": JSONValue.Text("a")};
	Map<string, JSONValue> argsB = {"targetId": JSONValue.Text("b")};
	Map<string, JSONValue>? c0 = JSON.asObject(bus.execute("ui.deleteSelection", JSONValue.Object(argsA)));
	string tok0 = "";
	if (c0 != null) { tok0 = JSON.asString(c0["confirmationToken"] || JSONValue.Null) || ""; }
	bool swapRej = false;
	try { bus.execute("ui.deleteSelection", JSONValue.Object(argsB), bus.revision, tok0); } catch (InvalidArgumentError e) { swapRej = true; }
	for (i64 k = 0; k < 66; k += 1) { bus.execute("ui.deleteSelection", JSONValue.Object(argsA)); }
	bool evicted = false;
	try { bus.execute("ui.deleteSelection", JSONValue.Object(argsA), bus.revision, tok0); } catch (InvalidArgumentError e) { evicted = true; }
	Map<string, JSONValue>? cStale = JSON.asObject(bus.execute("ui.deleteSelection", JSONValue.Object(argsA)));
	string tokStale = "";
	if (cStale != null) { tokStale = JSON.asString(cStale["confirmationToken"] || JSONValue.Null) || ""; }
	bus.execute("ui.zoomIn", JSONValue.Object(Map<string, JSONValue>()));
	bool staleRevRej = false;
	try { bus.execute("ui.deleteSelection", JSONValue.Object(argsA), null, tokStale); } catch (InvalidArgumentError e) { staleRevRej = true; }
	Map<string, JSONValue>? badConf = JSON.asObject(JSON.parse(bus.handleMcpJson("{\\"id\\":42,\\"method\\":\\"tools/call\\",\\"params\\":{\\"name\\":\\"ui.deleteSelection\\",\\"confirmation\\":123}}")));
	bool mcpErrOk = false;
	if (badConf != null) {
		Map<string, JSONValue>? errObj = JSON.asObject(badConf["error"] || JSONValue.Null);
		if (errObj != null) { mcpErrOk = JSON.asInt(badConf["id"] || JSONValue.Null) == 42 && JSON.asInt(errObj["code"] || JSONValue.Null) == -32602; }
	}
	bool busOk = swapRej && evicted && staleRevRej && delRuns == 0 && mcpErrOk;

	// 4. LayoutEngine recycled-slot diff + SplitLayout min/max & 3rd child zeroing + Grid 2D & column alignment.
	ViewTree lt = ViewTree(32); LayoutEngine le = LayoutEngine(32);
	u64 lw = lt.createNode(ControlKind.Window, "lw");
	u64 sp = lt.createNode(ControlKind.SplitLayout, "sp"); lt.setHorizontal(sp, true); lt.setSplitRatio(sp, 0.5); lt.setFlexGrow(sp, 1.0);
	u64 p0 = lt.createNode(ControlKind.Panel, "p0"); lt.setMinSize(p0, 120.0, 0.0);
	u64 p1 = lt.createNode(ControlKind.Panel, "p1"); lt.setMinSize(p1, 200.0, 0.0);
	u64 p2 = lt.createNode(ControlKind.Panel, "p2"); lt.setPreferredSize(p2, 99.0, 99.0);
	lt.appendChild(lw, sp); lt.appendChild(sp, p0); lt.appendChild(sp, p1); lt.appendChild(sp, p2);
	le.solve(lt, lw, 300.0, 100.0);
	UiRect? r1 = le.frame.rectOf(lt, p1); UiRect? r2 = le.frame.rectOf(lt, p2);
	bool splitOk = (r1.width || 0.0) >= 180.0 && r2.width == 0.0 && r2.height == 0.0;
	lt.destroySubtree(p2);
	u64 p2New = lt.createNode(ControlKind.Panel, "p2n"); lt.appendChild(sp, p2New);
	bool recycleDiffOk = le.solve(lt, lw, 300.0, 100.0) >= 1;
	u64 gw = lt.createNode(ControlKind.Window, "gw");
	u64 gr = lt.createNode(ControlKind.Grid, "gr"); lt.setGridColumns(gr, 2); lt.setGap(gr, 10.0); lt.setFlexGrow(gr, 1.0);
	u64 cA = lt.createNode(ControlKind.Button, "cA"); lt.setMaxSize(cA, 40.0, 30.0);
	u64 cB = lt.createNode(ControlKind.Button, "cB"); lt.setPreferredSize(cB, 40.0, 30.0);
	lt.appendChild(gw, gr); lt.appendChild(gr, cA); lt.appendChild(gr, cB);
	le.solve(lt, gw, 210.0, 100.0);
	UiRect? rB = le.frame.rectOf(lt, cB);
	bool gridOk = Math.absFloat((rB.x || -1.0) - 110.0) < 0.01;

	// 5. ControlHost hidden-ancestor rejection, focus clear, and batchArrange unwind safety.
	ThrowArrangeBackend tb = ThrowArrangeBackend(); ControlHost th = ControlHost(tb, 16);
	u64 tw = th.createNode(ControlKind.Window, "tw"); u64 tp = th.createNode(ControlKind.Panel, "tp"); u64 tbtn = th.createNode(ControlKind.Button, "tbtn");
	th.appendChild(tw, tp); th.appendChild(tp, tbtn);
	bool unwindOk = false;
	try { th.syncFrame(200.0, 100.0); } catch (StateError e) { unwindOk = tb.begins == 1 && tb.ends == 1; }
	GpuSdfBackend gb = GpuSdfBackend(200, 100); ControlHost ch = ControlHost(gb, 16);
	u64 cw = ch.createNode(ControlKind.Window, "cw"); u64 cp = ch.createNode(ControlKind.Panel, "cp"); u64 cbtn = ch.createNode(ControlKind.Button, "cbtn");
	ch.appendChild(cw, cp); ch.appendChild(cp, cbtn);
	ch.syncFrame(200.0, 100.0); ch.setFocus(cbtn); ch.setPointerCapture(cbtn); ch.tree.setVisible(cp, false);
	bool hiddenRej = !ch.dispatchClick(cbtn) && !ch.setFocus(cbtn) && ch.hitTest(5.0, 5.0) == cw;
	ch.syncFrame(200.0, 100.0);
	bool focusCleared = ch.focusedHandle == null && ch.focusNext() == null;
	ch.tree.setVisible(cp, true); ch.syncFrame(200.0, 100.0); ch.setFocus(cbtn); ch.setPointerCapture(cbtn);
	ch.tree.destroySubtree(cw); ch.syncFrame(200.0, 100.0);
	bool hostOk = unwindOk && hiddenRej && focusCleared && ch.focusedHandle == null && ch.capturedHandle == null;

	// 6. GpuSdfBackend Resize(1e20)/NaN guard, captureFrame clone isolation, VirtualIndex overflow/visibleRange, ViewportRecycler throw release.
	UiSession ses = UiSession(64, 64, ThemeMode.Dark, 16, true);
	bool safetiesOk = false;
	try {
		bool badRes = !ses.dispatchEvent(UiSyntheticEvent.Resize(1e20, 1e20)) && !ses.dispatchEvent(UiSyntheticEvent.Resize(Math.nan(), 64.0));
		ImageBuffer snap1 = ses.captureFrame(); u8 orig0 = snap1.bytes[0]; snap1.bytes[0] = u8(orig0 ^ 0xFF);
		bool isoOk = ses.captureFrame().bytes[0] == orig0 && ses.isAppleShortcuts;
		bool ovfOk = false;
		try { VirtualIndex.uniform(100, 1e308); } catch (InvalidArgumentError e) { ovfOk = true; }
		VirtualIndex vrIdx = VirtualIndex.uniform(100, 20.0);
		var (vf0, ve0) = vrIdx.visibleRange(1.0e308, 1.0e308, I64_MAX);
		var (vf1, ve1) = vrIdx.visibleRange(1.0e308, 1.0e308, 0);
		VirtualIndex maxIdx = VirtualIndex.uniform(I64_MAX, 1.0);
		var (mf0, me0) = maxIdx.visibleRange(1.0e19, 100.0, I64_MAX);
		var (mf1, me1) = maxIdx.visibleRange(1.0e19, 100.0, 2);
		bool vrOk = vf0 == 0 && ve0 == 100 && vf1 == 99 && ve1 == 100 && mf0 == 0 && me0 == I64_MAX && me1 == I64_MAX && mf1 <= me1;
		ViewportRecycler<i64> rec = ViewportRecycler<i64>(2, 0);
		VirtualIndex vidx = VirtualIndex.uniform(10, 20.0);
		bool recThrowOk = false;
		try { rec.updateViewport(vidx, 0.0, 40.0, (i64 k) => { throw StateError("bind"); }); } catch (StateError e) { recThrowOk = rec.activeSlots == 0; }
		rec.updateViewport(vidx, 0.0, 40.0, (i64 k) => k + 1);
		safetiesOk = badRes && isoOk && ovfOk && vrOk && recThrowOk && rec.activeSlots == 2 && rec.scrollHistoryCount == 2;
	} finally { ses.close(); }

	Console.print(f"{vtOk}:{lodOk}:{busOk}:{splitOk && recycleDiffOk && gridOk}:{hostOk}:{safetiesOk}");
}
""")
        self.assertEqual(lines, ["true:true:true:true:true:true"])

    def test_docs_samples_execute(self):
        """Compiles and executes all fenced btrc doc samples in stdlib/UI with Library.Core & Library.UI wired."""
        deps = [("Library.Core", ROOT / "stdlib" / "Core"), ("Library.UI", UI_STDLIB)]
        results = docs.run_samples([UI_STDLIB], self._store, deps=deps, parallel=4)
        self.assertGreaterEqual(len(results), 2)
        for item in results:
            self.assertEqual(item["mode"], "run", f"expected runnable doc sample: {item}")
            self.assertTrue(item["ok"], f"{item['file']}:{item['line']}: {item['message']}")

    def test_cross_target_c11_and_platform_checks(self):
        """Verifies portable ISO C11 `-pedantic-errors` compilation and cross-target checks (windows, web, c, host OS)."""
        src = """import Library.UI.Backends.GpuSdfBackend;
import Library.UI.Backends.NativeDispatch;
import Library.UI.BuiltinCommands;
import Library.UI.ControlCatalog;
import Library.UI.IconCatalog;
import Library.UI.Layout.LayoutEngine;
import Library.UI.MaterialCatalog;
import Library.UI.Prefabs.BasePrefabs;
import Library.UI.SampleShell;
import Library.UI.ServiceCatalog;
import Library.UI.TestingHooks;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.CommandBus;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.ViewTree;
import Library.UI.Virtual.ViewportRecycler;
import Library.UI.Virtual.VirtualIndex;

void main() {
	UiBackendKind bk = selectUiBackend("linux", false, true, false);
	UiSession ses = UiSession(160, 120, ThemeMode.Light);
	try {
		WorkspaceShellRefs refs = buildWorkspaceShell(ses.tree);
		ses.host.setRoot(refs.root);
		ses.sync();
		VirtualIndex idx = VirtualIndex.uniform(1000, 24.0);
		ViewportRecycler<i64> rec = ViewportRecycler<i64>(16, 2);
		rec.updateViewport(idx, 0.0, 120.0, (i64 k) => k);
		Console.print(f"{uiBackendLabel(bk)}:{displayRefreshPeriodMs(120.0)}:{verifyContrast(ThemeMode.Dark)}:{iconSfSymbol(IconKind.Play)}:{serviceNativeApi(UiServiceKind.Menu, bk)}:{materialBlurPx(MaterialKind.HudGlass)}:{UiBuiltinCommands.all().length}");
	} finally {
		ses.close();
	}
}
"""
        # 1. Full ISO C11 `-pedantic-errors` compile & run on portable `c` target.
        lines = self._run_ui_prog(src, target="c")
        self.assertEqual(lines, ["Qt 6:8.333333333333334:true:play.fill:QMenuBar/QMenu:24:10"])
        # 2. Cross-target check on non-POSIX targets (windows, web) and Linux when Linux SDK headers exist.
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
