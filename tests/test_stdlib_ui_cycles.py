"""Regression tests for `Library.UI` ARC cycle freedom, `~ViewTree()` ending its bindings,
zero-alloc recycled `TreeView` disclosure dispatch, and Grid placement overflow caps.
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

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402

UI_DEPS = ("Library.Core", "Library.Geometry", "Library.System", "Library.UI")


class TestStdlibUiCycles(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._shared_td = tempfile.TemporaryDirectory(prefix="btrc-ui-cycles-store-")
        cls._store = Path(cls._shared_td.name) / "store"

    @classmethod
    def tearDownClass(cls) -> None:
        cls._shared_td.cleanup()

    def _run_prog(self, code: str) -> list[str]:
        with tempfile.TemporaryDirectory(prefix="btrc-ui-cycles-") as raw:
            pkg = Path(raw) / "UiCycleApp"
            pkg.mkdir()
            (pkg / "btrc.toml").write_text(manifest("UiCycleApp", *UI_DEPS))
            (pkg / "Main.btrc").write_text(code)
            res = build(pkg, self._store, jobs=4)
            if res.diagnostics:
                raise AssertionError("\n".join(res.diagnostics))
            env = {**os.environ, "BTRC_GUI_BACKGROUND": "1"}
            proc = subprocess.run([res.executable], capture_output=True, text=True, timeout=30, env=env)
            if proc.returncode != 0:
                raise AssertionError(f"exit={proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
            return proc.stdout.splitlines()

    def test_widget_cycles_viewtree_dtor_treeview_scroll_and_grid_caps(self):
        """Verifies all 6 widgets collect without unmount, ~ViewTree closes subs, scrolled TreeView toggles, and grid caps."""
        lines = self._run_prog("""import Library.Core.Commands.Commands;
import Library.Core.Collections.Handle;
import Library.Core.Data.JSON;
import Library.Core.Reactive.Bindings;
import Library.Core.Reactive.State;
import Library.Core.Memory.WeakRef;
import Library.UI.Backends.GpuSdfBackend;
import Library.UI.ControlCatalog;
import Library.Geometry.Rect;
import Library.UI.IconCatalog;
import Library.UI.Layout.GridTrack;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.ElementPool;
import Library.UI.Tree.ViewTree;
import Library.UI.View.View;
import Library.UI.Widgets.CommandPalette;
import Library.UI.Widgets.CurveEditor;
import Library.UI.Widgets.Knob;
import Library.UI.Widgets.LogView;
import Library.UI.Widgets.TreeView;

class BoxI64 {
	public i64 count = 0;
}

WeakRef<ControlHost> mountAllSixWidgetsAndDrop(CommandDispatcher cmds) {
	GpuSdfBackend be = GpuSdfBackend(640, 480, ThemeMode.Dark);
	ControlHost host = ControlHost(be, 128);
	WeakRef<ControlHost> weakHost = WeakRef<ControlHost>(host);
	Handle<View> root = host.createNode(ControlKind.Window, "root");

	CommandPalette pal = CommandPalette(host, root, "pal", cmds);
	pal.setOpen(host, true);
	host.dispatchSetText(pal.searchFieldHandle, "ping");

	CurveEditor ce = CurveEditor(host, root, "ce");
	ce.addPoint(host, 0.5, 0.7);
	host.dispatchClick(ce.resetButtonHandle);

	Knob kb = Knob(host, root, "kb", "Gain", 0.0, 10.0, 5.0);
	host.dispatchSlider(kb.dialHandle, 0.8, true);

	LabeledSlider ls = LabeledSlider(host, root, "ls", "Vol", 0.0, 100.0, 25.0, "%");
	host.dispatchSlider(ls.sliderHandle, 60.0, true);

	LogView lv = LogView(host, root, "lv", 32);
	lv.append(host, LogLevel.Info, "alpha");
	lv.append(host, LogLevel.Warn, "beta");
	host.dispatchSetText(lv.searchFieldHandle, "beta");

	TreeView<i64> tv = TreeView<i64>(host, root, "tv", 24.0, 16.0, 1);
	Vector<TreeNodeItem<i64>> nodes = Vector<TreeNodeItem<i64>>();
	nodes.push(TreeNodeItem<i64>(1, -1, "Folder", 1, IconKind.Folder, "", false));
	nodes.push(TreeNodeItem<i64>(2, 1, "Child", 2, IconKind.File, "", false));
	tv.setNodes(host, nodes, 240.0, 120.0);
	PoolSlot? s0 = tv.pool.slotForItem(0);
	if (s0 != null) {
		host.dispatchClick(s0.partHandle(0));
	}
	bool callbacksWorked = pal.matchCount == 1 && ce.pointCount == 2 && kb.value > 7.5 && lv.visibleEntryCount == 1 && tv.visibleRowCount == 2;
	if (!callbacksWorked) {
		throw StateError("widget callbacks did not execute while mounted");
	}
	return weakHost;
}

void bindInScopedViewTree(Bindings bindings, State<i64> state, BoxI64 hits) {
	ViewTree tree = ViewTree(16);
	Handle<View> lbl = tree.createNode(ControlKind.Label, "lbl");
	tree.attachBinding(lbl, bindings.add(() => {
		state.value;
		hits.count += 1;
	}));
	state.value = 1;
	bindings.runChanged();
}

void main() {
	// (a) All 6 widgets + ControlHost collect immediately on scope exit without unmount() or collectCycles().
	CommandDispatcher cmds = CommandDispatcher();
	cmds.register(CommandSpec("app.ping", "Ping"), (JSONValue _a) => CommandOutcome(JSONValue.Bool(true)));
	WeakRef<ControlHost> weakHost = mountAllSixWidgetsAndDrop(cmds);
	bool arcFreedImmediately = weakHost.value == null;

	// (b) Dropping a ViewTree with a binding ends it, so a later write doesn't run it.
	Bindings bindings = Bindings();
	State<i64> state = State(0);
	BoxI64 hits = BoxI64();
	bindInScopedViewTree(bindings, state, hits);
	i64 hitsBeforeDrop = hits.count;
	state.value = 2;
	bool viewTreeDtorOk = hitsBeforeDrop == 2 && bindings.runChanged() == 0 && hits.count == 2;

	// (c) Scrolling TreeView recycles slots and dispatches disclosure toggles cleanly via slot-bound handler.
	GpuSdfBackend be = GpuSdfBackend(320, 200, ThemeMode.Dark);
	ControlHost host = ControlHost(be, 128);
	Handle<View> root = host.createNode(ControlKind.Window, "win");
	TreeView<i64> tv = TreeView<i64>(host, root, "scrolltv", 20.0, 16.0, 1);
	Vector<TreeNodeItem<i64>> nodes = Vector<TreeNodeItem<i64>>();
	for (i64 i = 1; i <= 40; i += 1) {
		nodes.push(TreeNodeItem<i64>(i * 10, -1, f"Group {i}", i, IconKind.Folder, "", false));
		if (i % 2 == 1) {
			nodes.push(TreeNodeItem<i64>(i * 10 + 1, i * 10, f"Leaf {i}", i, IconKind.File, "", false));
		}
	}
	tv.setNodes(host, nodes, 300.0, 100.0);
	i64 initialMounted = tv.pool.totalMountedCount;
	// Scroll far enough to force slot release + recycling.
	tv.view.scrollTo(0.0, 25.0 * 20.0);
	tv.syncVisible(host, 300.0, 100.0);
	bool recycledSlots = tv.pool.totalRecycledCount > 0 && tv.pool.totalMountedCount <= initialMounted + 4;
	// Row 26 is Group 27 (odd -> has child Leaf 27); row 25 is Group 26 (even -> leaf, no children).
	PoolSlot? leafSlot = tv.pool.slotForItem(25);
	PoolSlot? parentSlot = tv.pool.slotForItem(26);
	i64 rowsBefore = tv.visibleRowCount;
	if (leafSlot != null) {
		host.dispatchClick(leafSlot.partHandle(0));
	}
	i64 rowsAfterLeafClick = tv.visibleRowCount;
	if (parentSlot != null) {
		host.dispatchClick(parentSlot.partHandle(0));
	}
	i64 rowsAfterExpand = tv.visibleRowCount;
	// Re-fetch active slot for row 26 and collapse back.
	PoolSlot? parentSlot2 = tv.pool.slotForItem(26);
	if (parentSlot2 != null) {
		host.dispatchClick(parentSlot2.partHandle(0));
	}
	i64 rowsAfterCollapse = tv.visibleRowCount;
	bool scrollToggleOk = recycledSlots && rowsBefore == 40 && rowsAfterLeafClick == 40 && rowsAfterExpand == 41 && rowsAfterCollapse == 40;
	tv.unmount(host);

	// (d) Grid placement overflow caps + LayoutEngine safety + refactored property setters.
	Handle<View> grid = host.createNode(ControlKind.Grid, "capgrid");
	Handle<View> child = host.createNode(ControlKind.Surface, "capchild");
	host.appendChild(grid, child);
	bool rejHugeCol = false;
	bool rejHugeRow = false;
	bool rejHugeSpan = false;
	bool rejNegCol = false;
	try { host.tree.setGridPlacement(child, MAX_GRID_PLACEMENT_INDEX + 1, 0); } catch (InvalidArgumentError _e) { rejHugeCol = true; }
	try { host.tree.setGridPlacement(child, 0, I64_MAX); } catch (InvalidArgumentError _e) { rejHugeRow = true; }
	try { host.tree.setGridPlacement(child, 0, 0, I64_MAX, 1); } catch (InvalidArgumentError _e) { rejHugeSpan = true; }
	try { host.tree.setGridPlacement(child, -2, 0); } catch (InvalidArgumentError _e) { rejNegCol = true; }
	host.tree.setGridPlacement(child, MAX_GRID_PLACEMENT_INDEX, MAX_GRID_PLACEMENT_INDEX, MAX_GRID_PLACEMENT_INDEX, MAX_GRID_PLACEMENT_INDEX);
	host.root = grid;
	host.capturedHandle = child;
	bool capPropOk = host.capturedHandle == child && host.root == grid;
	host.capturedHandle = Handle();
	host.syncFrame(200.0, 200.0);
	Rect? solved = host.layout.frame.rectOf(host.tree, child);
	bool gridCapOk = rejHugeCol && rejHugeRow && rejHugeSpan && rejNegCol && capPropOk && solved != null && Math.isFinite(solved.width);

	Console.print(f"{arcFreedImmediately}:{viewTreeDtorOk}:{scrollToggleOk}:{gridCapOk}");
}
""")
        self.assertEqual(lines, ["true:true:true:true"])

    def test_rect_helpers_sparse_images_and_ui_value_equality(self):
        """Verifies Rect helpers, sparse NodeStorage.images lifecycle, and UI value-struct equality."""
        lines = self._run_prog("""import Library.UI.ControlCatalog;
import Library.Geometry.{Point, Rect};
import Library.Core.Collections.Handle;
import Library.UI.PixelSurface;
import Library.UI.Tree.ViewTree;
import Library.UI.View.View;
import Library.UI.Virtual.LodRefinery;
import Library.UI.Widgets.CommandPalette;
import Library.UI.Widgets.LogView;

void main() {
	Rect r = Rect(10.0, 20.0, 100.0, 50.0);
	Rect ins = r.insetBy(Insets(5.0, 10.0, 15.0, 10.0));
	Rect clamped = r.insetBy(Insets(80.0, 40.0, 80.0, 40.0));
	Rect off = r.offsetBy(3.0, -4.0);
	Rect uni = r.unionWith(Rect(50.0, 0.0, 100.0, 30.0));
	Rect empUni = Rect(0.0, 0.0, 0.0, 0.0).unionWith(r);
	bool rectOk = r.origin == Point(10.0, 20.0) && r.size == Size(100.0, 50.0)
		&& ins == Rect(15.0, 30.0, 80.0, 30.0) && clamped == Rect(90.0, 60.0, 0.0, 0.0)
		&& off == Rect(13.0, 16.0, 100.0, 50.0) && uni == Rect(10.0, 0.0, 140.0, 70.0)
		&& empUni == r && r.unionWith(Rect(0.0, 0.0, 0.0, 0.0)) == r;

	ViewTree vt = ViewTree();
	Handle<View> n1 = vt.createNode(ControlKind.Canvas, "c1");
	Handle<View> n2 = vt.createNode(ControlKind.Label, "l1");
	vt.clearDirty();
	vt.setImage(n2, null);
	bool noDirtyOnNull = vt.dirtyMaskOf(n2) == 0 && vt.imageOf(n1) == null && vt.imageOf(n2) == null;
	vt.setImage(n1, RgbaFrame.allocate(2, 2));
	bool dirtyOnSet = (vt.dirtyMaskOf(n1) & PROP_BIT_IMAGE) != 0;
	RgbaFrame? got = vt.imageOf(n1);
	bool imgSetOk = got != null && got.width == 2 && got.height == 2 && vt.imageOf(n2) == null;
	vt.clearDirty();
	vt.setImage(n1, null);
	bool dirtyOnClear = (vt.dirtyMaskOf(n1) & PROP_BIT_IMAGE) != 0 && vt.imageOf(n1) == null;
	vt.setImage(n1, RgbaFrame.allocate(1, 1));
	vt.destroySubtree(n1);
	Handle<View> recycled = vt.createNode(ControlKind.Canvas, "c2");
	bool imgRecycleOk = vt.imageOf(recycled) == null;

	LodRefinery<f32x4> ref = createLocalLodRefinery<f32x4>(4, 4, 4, 4);
	bool lodOk = false;
	try {
		ref.requestRefine(1, LodStage.Preview, 0, () => f32x4(1.0, 2.0, 3.0, 4.0));
		ref.drainCompleted(4);
		var (st, val) = ref.bestAvailable(1);
		lodOk = st == LodStage.Preview && val != null && val.x == f32(1.0) && val.w == f32(4.0);
	} finally {
		ref.close();
	}

	bool eqOk = LogEntry(LogLevel.Info, "hi", 10, 1) == LogEntry(LogLevel.Info, "hi", 10, 1)
		&& LogEntry(LogLevel.Info, "hi", 10, 1) != LogEntry(LogLevel.Warn, "hi", 10, 1)
		&& PaletteCommandItem("open", "Open file") == PaletteCommandItem("open", "Open file")
		&& PaletteCommandItem("open", "Open file") != PaletteCommandItem("save", "Open file");

	Console.print(f"{rectOk}:{noDirtyOnNull && dirtyOnSet && imgSetOk && dirtyOnClear && imgRecycleOk}:{lodOk && eqOk}");
}
""")
        self.assertEqual(lines, ["true:true:true"])


if __name__ == "__main__":
    unittest.main()
