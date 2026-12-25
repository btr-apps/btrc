"""Regression tests for `Library.UI` ARC cycle freedom, `~ViewTree()` ending its bindings,
the buttons that open the recycled rows of a tree, and Grid placement overflow caps.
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

UI_DEPS = ("Library.Core", "Library.Commands", "Library.Geometry", "Library.System", "Library.Image", "Library.UI")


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
        """Verifies all 6 widgets collect without unmount, ~ViewTree closes subs, scrolled rows of a tree open, and grid caps."""
        lines = self._run_prog("""import Library.Commands.Commands;
import Library.Commands.Parameter;
import Library.Core.Collections.Handle;
import Library.Core.Data.JSON;
import Library.Core.Math.Curve;
import Library.Core.Reactive.Bindings;
import Library.Core.Memory.WeakRef;
import Library.Core.Reactive.{Filtered, Outline, Selection, State, StateList, StateRing};
import Library.UI.Backends.DrawnUIBackend;
import Library.UI.ControlCatalog;
import Library.Geometry.{Point, Rect};
import Library.UI.Input.Drag;
import Library.UI.Items.{Item, ItemLayout};
import Library.UI.Layout.GridTrack;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.ViewTree;
import Library.UI.View.UI;
import Library.UI.View.View;

class BoxI64 {
	public i64 count = 0;
}

/// The button that opens the node whose label is `text`, or none when no cell shows it.
Handle<View> openerOf(ControlHost host, Handle<View> rows, string text) {
	Handle<View> cell = host.tree.firstChildOf(rows);
	while (!cell.isNone) {
		Handle<View> opener = host.tree.firstChildOf(cell);
		if (host.tree.isVisible(cell) && host.tree.textOf(host.tree.nextSiblingOf(opener)) == text) {
			return opener;
		}
		cell = host.tree.nextSiblingOf(cell);
	}
	return Handle();
}

/// How many cells of a view of items can be seen.
i64 shownCells(ControlHost host, Handle<View> items) {
	i64 shown = 0;
	Handle<View> cell = host.tree.firstChildOf(items);
	while (!cell.isNone) {
		shown += host.tree.isVisible(cell) ? 1 : 0;
		cell = host.tree.nextSiblingOf(cell);
	}
	return shown;
}

struct Node {
	public const i64 number;
	public const i64 above;
	public const string name;

	public Node(i64 number, i64 above, string name) {
		self.number = number;
		self.above = above;
		self.name = name;
	}
}

WeakRef<ControlHost> mountAllSixWidgetsAndDrop(Commands cmds) {
	DrawnUIBackend be = DrawnUIBackend(640, 480, ThemeMode.Dark);
	ControlHost host = ControlHost(be, 128);
	WeakRef<ControlHost> weakHost = WeakRef<ControlHost>(host);
	Handle<View> root = host.createNode(ControlKind.Window, "root");

	Handle<View> palette = UI.commandPalette(cmds, State<bool>(true)).mount(host, root);
	host.syncFrame(640.0, 1600.0);
	host.dispatchSetText(host.focusedHandle, "ping");
	host.syncFrame(640.0, 1600.0);
	Handle<View> found = host.tree.nextSiblingOf(host.tree.firstChildOf(host.tree.firstChildOf(palette)));
	i64 matches = shownCells(host, found);

	State<Curve> tones = State<Curve>(Curve.through([(0.0, 0.0), (1.0, 1.0)]));
	Handle<View> curve = UI.curveEditor(tones).size(200.0, 200.0).mount(host, root);
	host.syncFrame(640.0, 1600.0);
	Rect plot = host.layout.frame.rectOf(host.tree, curve) || Rect();
	host.dispatchDrag(curve, Drag(DragPhase.End, plot.center, Point(plot.centerX, plot.y + 60.0)));
	i64 pointsMade = tones.value.length;
	host.dispatchDoubleClick(curve);

	Parameter gain = cmds.number("drop.gain", "Gain", 5.0, 0.0, 10.0);
	Handle<View> slider = UI.slider(gain).mount(host, root);
	host.dispatchSlider(slider, 0.8, true);

	StateRing<string> lines = StateRing<string>(32);
	State<string> wanted = State<string>("");
	Filtered<string> entries = lines.filtered((line) => line.contains(wanted.value));
	View filter = UI.searchField(wanted);
	filter.mount(host, root);
	UI.items<string>(entries, (line) => UI.label(line.value), ItemLayout.Rows(22.0), followsEnd = true).mount(host, root);
	lines.add("alpha");
	lines.add("beta");
	host.dispatchSetText(filter.handle, "beta");

	StateList<Node> nodes = StateList<Node>([Node(1, -1, "Folder"), Node(2, 1, "Child")]);
	Outline<Node> outline = nodes.outline((node) => node.number, (node) => node.above, Selection());
	Handle<View> rows = UI.items<Node>(outline, (node) => UI.branch<Node>(outline, node, UI.label(node.value.name)), ItemLayout.Rows(24.0)).height(120.0).mount(host, root);
	host.syncFrame(640.0, 1600.0);
	host.dispatchClick(openerOf(host, rows, "Folder"));
	host.syncFrame(640.0, 1600.0);
	bool callbacksWorked = matches == 1 && pointsMade == 3 && tones.value.length == 2 && gain.value > 7.5 && entries.length == 1 && outline.length == 2;
	if (!callbacksWorked) {
		throw StateError(f"widget callbacks did not execute while mounted: {matches} {pointsMade} {tones.value.length} {gain.value} {entries.length} {outline.length}");
	}
	return weakHost;
}

bool bindInScopedViewTree(Bindings bindings, State<i64> state, BoxI64 hits) {
	ViewTree tree = ViewTree(16);
	Handle<View> lbl = tree.createNode(ControlKind.Label, "lbl");
	Handle<View> gone = tree.createNode(ControlKind.Label, "gone");
	// Both nodes read the shared state. Only the one we remove reads the other.
	State<i64> other = State(0);
	for node in [lbl, lbl, gone, gone] {
		bool goes = node == gone;
		tree.attachBinding(node, bindings.add(() => {
			state.value;
			if (goes) { other.value; }
			hits.count += 1;
		}));
	}
	if (hits.count != 4 || tree.bindingCountOf(lbl) != 2 || tree.bindingCountOf(gone) != 2) { return false; }
	hits.count = 0;
	other.value = 1;
	if (bindings.runChanged() != 2 || hits.count != 2) { return false; }
	tree.destroySubtree(gone);
	other.value = 2;
	if (tree.bindingCountOf(gone) != 0 || bindings.runChanged() != 0 || hits.count != 2) { return false; }
	hits.count = 0;
	state.value = 1;
	return tree.bindingCountOf(lbl) == 2 && bindings.runChanged() == 2 && hits.count == 2;
}

void main() {
	// (a) All 6 widgets and the ControlHost end where their scope does, without unmount().
	Commands cmds = Commands();
	cmds.action("app.ping", "Ping", () => {});
	WeakRef<ControlHost> weakHost = mountAllSixWidgetsAndDrop(cmds);
	bool arcFreedImmediately = weakHost.value == null;

	// (b) Dropping a ViewTree ends the bindings of its nodes, so a later write runs none.
	Bindings bindings = Bindings();
	State<i64> state = State(0);
	BoxI64 hits = BoxI64();
	bool removedOnlyOne = bindInScopedViewTree(bindings, state, hits);
	state.value = 2;
	bool viewTreeDtorOk = removedOnlyOne && bindings.runChanged() == 0 && hits.count == 2;

	// (c) The rows of a tree are recycled in a scroll, and the button of a row opens the node that it shows then.
	DrawnUIBackend be = DrawnUIBackend(320, 200, ThemeMode.Dark);
	ControlHost host = ControlHost(be, 128);
	Handle<View> root = host.createNode(ControlKind.Window, "win");
	Vector<Node> nodes = Vector<Node>();
	for (i64 i = 1; i <= 40; i += 1) {
		nodes.push(Node(i * 10, -1, f"Group {i}"));
		if (i % 2 == 1) {
			nodes.push(Node(i * 10 + 1, i * 10, f"Leaf {i}"));
		}
	}
	Outline<Node> outline = StateList<Node>(nodes).outline((node) => node.number, (node) => node.above, Selection());
	View tv = UI.items<Node>(outline, (node) => UI.branch<Node>(outline, node, UI.label(node.value.name)), ItemLayout.Rows(20.0));
	Handle<View> rows = tv.mount(host, root);
	host.root = root;
	host.syncFrame(300.0, 100.0);
	i64 initialMounted = host.tree.childCountOf(rows);
	Handle<View> first = openerOf(host, rows, "Group 1");
	bool openedFirst = host.dispatchClick(first);
	host.syncFrame(300.0, 100.0);
	i64 rowsAfterFirst = outline.length;
	// A cell with the focus keeps its item. Let the scroll reuse this one.
	bool hadFocus = host.focusedHandle == first;
	host.setFocus(Handle());
	// Group 27 is odd, so it has Leaf 27 under it. Group 26 has nothing.
	host.tree.setViewportCamera(rows, 0.0, 26.0 * 20.0);
	host.dispatchScroll(rows, 0.0, 520.0);
	host.syncFrame(300.0, 100.0);
	bool recycledSlots = host.tree.childCountOf(rows) == initialMounted && openerOf(host, rows, "Group 1").isNone;
	Handle<View> leaf = openerOf(host, rows, "Group 26");
	bool noOpener = !leaf.isNone && !host.tree.isVisible(leaf) && !host.dispatchClick(leaf);
	host.syncFrame(300.0, 100.0);
	i64 rowsAfterLeafClick = outline.length;
	host.dispatchClick(openerOf(host, rows, "Group 27"));
	host.syncFrame(300.0, 100.0);
	i64 rowsAfterExpand = outline.length;
	bool isLeafShown = !openerOf(host, rows, "Leaf 27").isNone;
	host.dispatchClick(openerOf(host, rows, "Group 27"));
	host.syncFrame(300.0, 100.0);
	i64 rowsAfterCollapse = outline.length;
	bool scrollToggleOk = openedFirst && hadFocus && recycledSlots && rowsAfterFirst == 41 && noOpener && rowsAfterLeafClick == 41
		&& rowsAfterExpand == 42 && isLeafShown && rowsAfterCollapse == 41 && openerOf(host, rows, "Leaf 27").isNone;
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
        """Verifies Rect helpers, what a slot has while its tree grows and after its node goes, and equality."""
        lines = self._run_prog("""import Library.Image.Image;
import Library.UI.ControlCatalog;
import Library.Geometry.{Point, Rect};
import Library.Core.Collections.Handle;
import Library.UI.Layout.GridTrack;
import Library.UI.FrameBuffer;
import Library.UI.Tree.ViewTree;
import Library.UI.View.View;
import Library.UI.Virtual.LODRefinery;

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

	ViewTree vt = ViewTree(4);
	Handle<View> n1 = vt.createNode(ControlKind.Canvas, "c1");
	Handle<View> n2 = vt.createNode(ControlKind.Label, "l1");
	vt.clearDirty();
	vt.setImage(n2, null);
	bool noDirtyOnNull = vt.dirtyMaskOf(n2) == 0 && vt.imageOf(n1) == null && vt.imageOf(n2) == null;
	vt.setImage(n1, Image.allocate(2, 2));
	bool dirtyOnSet = (vt.dirtyMaskOf(n1) & PROP_BIT_IMAGE) != 0;
	Image? got = vt.imageOf(n1);
	bool imgSetOk = got != null && got.width == 2 && got.height == 2 && vt.imageOf(n2) == null;
	vt.clearDirty();
	vt.setImage(n1, null);
	bool dirtyOnClear = (vt.dirtyMaskOf(n1) & PROP_BIT_IMAGE) != 0 && vt.imageOf(n1) == null;
	vt.setImage(n1, Image.allocate(1, 1));
	vt.setOptions(n1, ["a", "b"]);
	vt.setGridTrackColumns(n1, [GridTrack.fixed(10.0)]);
	vt.setGridTrackRows(n1, [GridTrack.fixed(20.0)]);
	// The node keeps them when the tree grows, and the next node in its slot has none of them.
	for (i64 i = 0; i < 10; i += 1) { vt.createNode(ControlKind.Label, f"more {i}"); }
	bool growOk = vt.imageOf(n1) != null && vt.optionsOf(n1).length == 2
		&& vt.trackValueOf(n1, false, 0) == 10.0 && vt.trackValueOf(n1, true, 0) == 20.0;
	vt.destroySubtree(n1);
	Handle<View> recycled = vt.createNode(ControlKind.Canvas, "c2");
	bool slotOk = growOk && vt.imageOf(recycled) == null && vt.optionsOf(recycled).isEmpty
		&& vt.trackValueOf(recycled, false, 0) == null && vt.trackValueOf(recycled, true, 0) == null;

	LODRefinery<f32x4> ref = createLocalLODRefinery<f32x4>(4, 4, 4, 4);
	bool lodOk = false;
	try {
		ref.requestRefine(1, LODStage.Preview, 0, () => f32x4(1.0, 2.0, 3.0, 4.0));
		ref.drainCompleted(4);
		var (st, val) = ref.bestAvailable(1);
		lodOk = st == LODStage.Preview && val != null && val.x == f32(1.0) && val.w == f32(4.0);
	} finally {
		ref.close();
	}

	bool eqOk = GridTrack.fixed(10.0) == GridTrack.fixed(10.0)
		&& GridTrack.fixed(10.0) != GridTrack.fr(10.0);

	Console.print(f"{rectOk}:{noDirtyOnNull && dirtyOnSet && imgSetOk && dirtyOnClear && slotOk}:{lodOk && eqOk}");
}
""")
        self.assertEqual(lines, ["true:true:true"])


if __name__ == "__main__":
    unittest.main()
