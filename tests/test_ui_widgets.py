"""What the widgets of the UI library leave in the tree when they can't be made.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_ui_widgets.py
"""

import unittest

from test_testing_tools import UI, Programs


class Widgets(Programs):
    def test_an_error_while_a_widget_is_made_leaves_no_nodes(self):
        """Each widget is made with a backend that fails at its first call, then with one that fails at its second, and so on."""
        self.assertEqual(self.lines("""import Library.Commands.Commands;
import Library.Core.Collections.Handle;
import Library.Testing.Goals;
import Library.Testing.UI.DevOverlays;
import Library.UI.ControlCatalog;
import Library.UI.Layouts.AlertDialog;
import Library.UI.Layouts.ColumnGrid;
import Library.UI.Layouts.TrayPopover;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.ViewTree;
import Library.UI.View.View;
import Library.UI.Widgets.Chrome;
import Library.UI.Widgets.CommandPalette;
import Library.UI.Widgets.CurveEditor;
import Library.UI.Widgets.Inspector;
import Library.UI.Widgets.Knob;

/// Has one object for each node, and fails at its call number `at`.
class Failing implements IUiBackend {
	public Set<Handle<View>> nodes = Set<Handle<View>>();
	public i64 calls = 0;
	public i64 at = -1;
	public Failing() {}
	void count() {
		self.calls += 1;
		if (self.calls == self.at) { throw StateError("no more views"); }
	}
	public UiBackendKind backendKind { get => UiBackendKind.GpuSdf; }
	public void createNativeNode(Handle<View> handle, ControlKind _kind) {
		self.count();
		self.nodes.add(handle);
	}
	public void destroyNativeNode(Handle<View> handle) { self.nodes.remove(handle); }
	public void attachChild(Handle<View> _parent, Handle<View> _child) { self.count(); }
	public void detachChild(Handle<View> _parent, Handle<View> _child) {}
	public void updateProps(ViewTree _tree, Handle<View> _handle, u64 _dirtyMask) { self.count(); }
	public void beginBatchArrange() {}
	public void arrangeNode(Handle<View> _handle, f64 _x, f64 _y, f64 _width, f64 _height) {}
	public void endBatchArrange() {}
	public void setThemeMode(ThemeMode _mode) {}
	public void resizeSurface(f64 _width, f64 _height) {}
	public void setBackingScale(f64 _scale) {}
}

/// Makes something with a backend that fails at its first call, then at its second, until it doesn't fail any more.
void tryAll(string name, Function<Function<void()>(ControlHost, Handle<View>)> prepare) {
	i64 failed = 0;
	i64 left = 0;
	while (true) {
		Failing backend = Failing();
		ControlHost host = ControlHost(backend, 16);
		Handle<View> root = host.createNode(ControlKind.Window, "root");
		Function<void()> make = prepare(host, root);
		i64 before = host.tree.nodeCount;
		backend.calls = 0;
		backend.at = failed + 1;
		try {
			make();
			Console.print(f"{name}: {failed > 1} {left}");
			return;
		} catch (StateError _error) {
			failed += 1;
			left += host.tree.nodeCount - before + backend.nodes.length - before;
		}
	}
}

void main() {
	tryAll("StatusBar", (host, root) => () => { StatusBar(host, root, "a"); });
	tryAll("segment", (host, root) => {
		StatusBar bar = StatusBar(host, root, "a");
		return () => { bar.addSegment(host, "k", "text", 1.0); };
	});
	tryAll("StatusCard", (host, root) => () => { StatusCard(host, root, "a", "title", "state"); });
	tryAll("metric", (host, root) => {
		StatusCard card = StatusCard(host, root, "a", "title", "state");
		return () => { card.addMetric(host, "k", "label", "1"); };
	});
	tryAll("CommandPalette", (host, root) => () => { CommandPalette(host, root, "a", Commands()); });
	tryAll("CurveEditor", (host, root) => () => { CurveEditor(host, root, "a", 4); });
	tryAll("Inspector", (host, root) => () => { Inspector(host, root, "a"); });
	tryAll("header", (host, root) => {
		Inspector inspector = Inspector(host, root, "a");
		return () => { inspector.addSectionHeader(host, "title"); };
	});
	tryAll("switch", (host, root) => {
		Inspector inspector = Inspector(host, root, "a");
		return () => { inspector.addSwitch(host, "label", true); };
	});
	tryAll("picker", (host, root) => {
		Inspector inspector = Inspector(host, root, "a");
		return () => { inspector.addPicker(host, "label", "one"); };
	});
	tryAll("text", (host, root) => {
		Inspector inspector = Inspector(host, root, "a");
		return () => { inspector.addTextField(host, "label", "text"); };
	});
	tryAll("Knob", (host, root) => () => { Knob(host, root, "a", "label"); });
	tryAll("LabeledSlider", (host, root) => () => { LabeledSlider(host, root, "a", "label"); });
	tryAll("AlertDialog", (host, root) => () => { AlertDialog(host, root, "a", "title", "message"); });
	tryAll("ColumnGrid", (host, root) => () => { ColumnGrid(host, root, "a"); });
	tryAll("TrayPopover", (host, root) => () => { TrayPopover(host, root, "a", "title"); });
	tryAll("action", (host, root) => {
		TrayPopover tray = TrayPopover(host, root, "a", "title");
		return () => { tray.addAction(host, "label", (_node) => {}); };
	});
	tryAll("TelemetryOverlay", (host, root) => () => { TelemetryOverlay(host, root, "a"); });
	tryAll("GoalsDrawer", (host, root) => () => { GoalsDrawer(host, root, "a"); });
	GoalRegistry goals = GoalRegistry()
		.addMilestone(MilestoneSpec("m1", "Core", 1))
		.addGoal(GoalSpec("one", "One", "perf", "metric", GoalComparator.Equal, 0.0, "count", "test", "m1"))
		.addGoal(GoalSpec("two", "Two", "perf", "other", GoalComparator.Equal, 0.0, "count", "test", ""));
	tryAll("goals", (host, root) => {
		GoalsDrawer drawer = GoalsDrawer(host, root, "a");
		return () => { drawer.applyReport(host, goals.evaluate({"metric": 0.0}), goals.milestones); };
	});
}
""", UI), [
            f"{name}: true 0" for name in ("StatusBar", "segment", "StatusCard", "metric", "CommandPalette", "CurveEditor", "Inspector", "header",
                                           "switch", "picker", "text", "Knob", "LabeledSlider", "AlertDialog", "ColumnGrid", "TrayPopover", "action",
                                           "TelemetryOverlay", "GoalsDrawer", "goals")])


if __name__ == "__main__":
    unittest.main()
