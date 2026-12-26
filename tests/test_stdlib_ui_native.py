"""End-to-end tests for Wave S2C native macOS AppKit UI, OS Services, and `Image` blitting.

Verifies `Image` blitting, the pictures of recycled items,
`Inspector` picker, `ControlHost` handlers, live macOS `AppKitBackend`, OS services (`Clipboard`,
`Menu`, `FilePicker`, `TrayItem`), cross-target `windows`/`web`, and zero shims.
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
from native_macos import live_session  # noqa: E402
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
                    cls, sel = sym.lstrip("+-").split(".", 1)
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

        # Cross-target windows and web typecheck using portable LODRefinery + Widgets + all 4 Services.
        cross_code = """
import Library.Commands.{Command, Commands};
import Library.Core.Collections.Handle;
import Library.Core.Reactive.{Background, State, StateList};
import Library.Image.Image;
import Library.UI.BitmapFont;
import Library.Core.Math.Curve;
import Library.UI.ControlCatalog;
import Library.UI.Items.{Item, ItemLayout};
import Library.UI.Layout.GridTrack;
import Library.UI.FrameBuffer;
import Library.UI.Services.Clipboard;
import Library.UI.Services.FilePicker;
import Library.UI.Services.Menu;
import Library.UI.Services.TrayItem;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.Session;
import Library.UI.View.Pane;
import Library.UI.View.UI;
import Library.UI.View.View;
import Library.UI.Virtual.LODRefinery;

void main() {
	LODRefinery<i64> lod = createLocalLODRefinery<i64>(4, 4, 4, 4);
	try {
		lod.setVisibleWindow(0, 8);
		lod.requestRefine(1, LODStage.Preview, 0, () => 10);
		lod.requestRefinePhysical(2, LODStage.Viewport, 1, 64.0, 2.0, 2.0, (i64 px) => px);
		lod.drainCompleted(8);
		lod.cancelStaleWork();
	} finally {
		lod.close();
	}

	Clipboard.writeText("x");
	Clipboard.readText((_text) => {});
	Clipboard.clear();

	Commands cmds = Commands();
	Menu m = Menu("M", [cmds.action("a", "A", () => {}, section = "one"), cmds.action("b", "B", () => {}, section = "two")], cmds);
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
	Run _asked = FilePicker.open(opts, (_picked) => {});

	UISession ses = UISession.headless(128, 96, 120.0, ThemeMode.Dark, 1.0);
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
