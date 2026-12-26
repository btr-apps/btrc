"""End-to-end tests for Mount-Once Reactive Retained `Library.UI` (Wave S2A).

Verifies roles, tints and contrast,
hardware-rate agnosticism, `UI.items` with cells that are used again and focus/pointer pinning, unified Z-layered
`Grid`, 1,000,000 rows + physical-pixel `LODRefinery`, `@realtime`
nanosecond `GestureRecognizer` + `Keymap` + `Commands`, bindings that show
`State` and `Computed`, `DrawnUIBackend` frames + `UIInspectNode` S2A<->S2B
contract, live macOS `AppKitBackend` (zero Auto Layout), a screen of all that `UI` puts
together, doc samples, and cross-target ISO C11 `-pedantic-errors` compilation.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

import tool_commands  # noqa: E402
from btrc.build import build  # noqa: E402
from tests import real_headers  # noqa: E402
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

    def _run_ui_prog(self, code: str, target: str = "", env_extra: dict[str, str] | None = None, arguments: tuple[str, ...] = ()) -> list[str]:
        td, res = self._build_ui_prog(code, target=target)
        try:
            if res.diagnostics:
                raise AssertionError("\n".join(res.diagnostics))
            env = {**os.environ, **(env_extra or {})}
            proc = subprocess.run([res.executable, *arguments], cwd=td.name, capture_output=True, text=True, timeout=30, env=env)
            if proc.returncode != 0:
                raise AssertionError(f"exit={proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
            return proc.stdout.splitlines()
        finally:
            td.cleanup()


class TestStdlibUi(UiProgram):
<<<<<<< HEAD
    def test_catalogs_theme_wcag_and_hardware_agnosticism(self):
        """Check control roles, tints, contrast, spacing and corners."""
        lines = self._run_ui_prog("""import Library.UI.ControlCatalog;
import Library.UI.Layout.ViewLook;
import Library.UI.MaterialCatalog;
import Library.UI.ThemeCatalog;

void main() {
	bool rolesOk = controlIsContainer(ControlKind.Grid) && controlIsContainer(ControlKind.Viewport) && !controlIsContainer(ControlKind.Button) && controlIsInteractive(ControlKind.Switch) && controlIsFocusable(ControlKind.TextField) && controlRole(ControlKind.Dialog) == "alertdialog";
	bool matOk = materialTint(ThemeMode.Light, MaterialKind.HUD) != materialTint(ThemeMode.Dark, MaterialKind.HUD) && materialTint(ThemeMode.Light, MaterialKind.Popover).r > 200 && materialTint(ThemeMode.Dark, MaterialKind.Popover).r < 60 && materialBlurPx(MaterialKind.Sidebar) > 0;
	bool wcagOk = verifyContrast(ThemeMode.Light) && verifyContrast(ThemeMode.Dark) && verifyContrast(ThemeMode.HighContrast)
		&& themeMinContrast(ThemeMode.Light) >= 4.5 && themeMinContrast(ThemeMode.Dark) >= 4.5 && themeMinContrast(ThemeMode.HighContrast) >= 7.0;
	ViewLook look = ViewLook(gap = 6.0, smallCorner = 3.0);
	bool sizesOk = look.gap == 6.0 && look.padding == 12.0 && look.radiusOf(Corner.Small) == 3.0 && look.radiusOf(Corner.Full) > 1000.0;
	Console.print(f"{rolesOk}:{matOk}:{wcagOk}:{sizesOk}");
}
""")
        self.assertEqual(lines, ["true:true:true:true"])

=======
>>>>>>> main
    def test_what_has_to_be_closed_is_not_left_open(self):
        """One line for each class of UI with `@closes`. What else E0141 refuses is in test_closes."""
        left_open = [
            ("UISession", "UISession.headless(64, 64, 144.0)", "Library.UI.Tree.Session"),
            ("LODRefinery<i64>", "LODRefinery<i64>(2, 2, 2, 2, JobGroup(1, 1), 0)", "Library.Core.Concurrency.JobQueue",
             "Library.UI.Virtual.LODRefinery"),
            ("TrayItem", 'TrayItem("VPN")', "Library.UI.Services.TrayItem"),
            ("Menu", 'Menu("File", [], Commands())', "Library.Commands.Commands", "Library.UI.Services.Menu"),
            ("MenuBar", "MenuBar(Commands())", "Library.Commands.Commands", "Library.UI.Services.Menu"),
        ]
        if sys.platform == "darwin":
            left_open += [("AppKitWindow", 'AppKitWindow.create("Leak")', "Library.UI.Backends.AppKitBackend"),
                          ("AppKitBackend", "AppKitBackend()", "Library.UI.Backends.AppKitBackend")]
        for name, made, *modules in left_open:
            with self.subTest(name):
                imports = "".join(f"import {module};\n" for module in modules)
                td, res = self._build_ui_prog(f"{imports}void main() {{ {name} left = {made}; }}\n", check_only=True)
                td.cleanup()
                self.assertTrue(res.diagnostics and all("E0141" in d for d in res.diagnostics), res.diagnostics)

    @live_macos
    def test_macos_live_appkit_backend(self):
        """Compiles, links, and runs live macOS AppKitBackend: NSSwitch, NSVisualEffectView+NSAppearance, NSScrollView, BtrcUiFlippedView, CATransaction setFrame: (zero Auto Layout)."""
        lines = self._run_ui_prog("""import Library.UI.Backends.{AppKitBackend, AppKitWindow};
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

		Rect? mf = be.shown.frameOf(mat);
		bool coordsOk = mf != null && Math.abs(mf.x - 15.0) < 0.01 && Math.abs(mf.y - 25.0) < 0.01 && Math.abs(mf.width - 100.0) < 0.01 && Math.abs(mf.height - 40.0) < 0.01;
		bool swOn = be.shown.switchStateOf(sw) == true;
		tree.setChecked(sw, false);
		host.syncFrame(400.0, 320.0);
		bool swOff = be.shown.switchStateOf(sw) == false;
		bool darkApp = (be.shown.appearanceOf(mat) || "") == "NSAppearanceNameDarkAqua";
		be.setThemeMode(ThemeMode.Light);
		bool lightApp = (be.shown.appearanceOf(mat) || "") == "NSAppearanceNameAqua";
		// BtrcUiFlippedView + BtrcUiFlippedVisualEffectView + NSScrollView camera sync & child offset.
		bool flipped = be.shown.isFlipped(box) && be.shown.isFlipped(vp) && be.shown.isFlipped(mat);
		tree.setViewportCamera(vp, 32.0, 64.0, 1.0);
		host.syncFrame(400.0, 320.0);
		Rect? vis = be.shown.visibleRectOf(vp);
		Rect? vcf = be.shown.frameOf(vpChild);
		bool scrollOk = vis != null && vcf != null && Math.abs(vis.x - 32.0) < 1.0 && Math.abs(vis.y - 64.0) < 1.0 && Math.abs(vcf.x - 42.0) < 1.0 && Math.abs(vcf.y - 84.0) < 1.0;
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
        # A sample that opens a window or a dialog of the system is only shown.
        results = [item for item in results if item["mode"] != "ignore"]
        self.assertGreaterEqual(len(results), 2)
        for item in results:
            self.assertEqual(item["mode"], "run", f"expected runnable doc sample: {item}")
            self.assertTrue(item["ok"], f"{item['file']}:{item['line']}: {item['message']}")

        src = """import Library.UI.Backends.DrawnUIBackend;
import Library.UI.IconCatalog;
import Library.UI.MaterialCatalog;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.Tree.ViewTree;
import Library.UI.View.Pane;
import Library.UI.View.UI;
import Library.UI.Virtual.VirtualIndex;

void main() {
	UISession ses = UISession.headless(160, 120, 240.0, ThemeMode.Light);
	try {
		UI.window("App", 160, 120).body(UI.split([UI.pane(UI.label("List"), PaneRole.Sidebar), UI.pane(UI.label("Stage"))])).mount(ses.host);
		ses.sync();
		VirtualIndex idx = VirtualIndex.variable(1000, 24.0);
		Console.print(f"{verifyContrast(ThemeMode.Dark)}:{iconSfSymbol(IconKind.Play)}:{materialBlurPx(MaterialKind.HUD)}:{idx.itemCount}");
	} finally {
		ses.close();
	}
}
"""
        lines = self._run_ui_prog(src, target="c")
        self.assertEqual(lines, ["true:play.fill:24:1000"])
        targets = ["windows", "web"]
        if sys.platform.startswith("linux"):
            targets.extend(["linux", "android"])
        for tgt in targets:
            with self.subTest(target=tgt), real_headers.for_target(tgt, self):
                td, res = self._build_ui_prog(src, target=tgt, check_only=True)
                try:
                    self.assertEqual(res.diagnostics, [], f"target={tgt}: {res.diagnostics}")
                finally:
                    td.cleanup()
        self.assertFalse((UI_STDLIB / "build").exists(), "stdlib/UI left build/ behind")


if __name__ == "__main__":
    unittest.main()
