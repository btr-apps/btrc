"""What the widgets of the UI library leave in the tree when they can't be made.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_ui_widgets.py
"""

import unittest

from test_testing_tools import UI, Programs


class Widgets(Programs):
    def test_an_error_while_a_widget_is_made_leaves_no_nodes(self):
        """Each widget is made with a backend that fails at its first call, then with one that fails at its second, and so on."""
        self.assertEqual(self.lines("""import Library.Commands.{Command, Commands};
import Library.Core.Collections.Handle;
import Library.Core.Math.Curve;
import Library.Core.Reactive.State;
import Library.Testing.Goals;
import Library.Testing.UI.GoalsView;
import Library.Testing.UI.TelemetryView;
import Library.UI.ControlCatalog;
import Library.UI.Layout.GridTrack;
import Library.UI.MaterialCatalog;
import Library.UI.Theme;
import Library.UI.ThemeCatalog;
import Library.Geometry.Point;
import Library.Image.Color;
import Library.UI.Backends.UIBackend;
import Library.UI.Layout.{FormLook, TextMeasurer, ViewLook};
import Library.UI.Tree.{ControlHost, Session, ViewTree};
import Library.UI.View.UI;
import Library.UI.View.View;

/// Has one object for each node, and fails at its call number `at`.
class Failing implements IUIBackend {
	public Set<Handle<View>> nodes = Set<Handle<View>>();
	public i64 calls = 0;
	public i64 at = -1;
	public Failing() {}
	void count() {
		self.calls += 1;
		if (self.calls == self.at) { throw StateError("no more views"); }
	}
	public UIBackendKind backendKind { get => UIBackendKind.Drawn; }
	public ITextMeasurer texts { get => DrawnTextMeasurer(); }
	public void attachSession(UISession? _session) {}
	@noThrow public void askForFrame() {}
	public void showWindow() {}
	public void closeWindow() {}
	public void createNativeNode(Handle<View> handle, ControlKind _kind) {
		self.count();
		self.nodes.add(handle);
	}
	public void destroyNativeNode(Handle<View> handle) { self.nodes.remove(handle); }
	public void attachChild(Handle<View> _parent, Handle<View> _child) { self.count(); }
	public void detachChild(Handle<View> _parent, Handle<View> _child) {}
	public void setMenu(Handle<View> _handle, @ui Function<Vector<Command>(Point?)>? _shown, Commands _commands) {}
	public void updateProps(ViewTree _tree, Handle<View> _handle, u64 _dirtyMask) { self.count(); }
	public void beginBatchArrange() {}
	public void arrangeNode(Handle<View> _handle, f64 _x, f64 _y, f64 _width, f64 _height) {}
	public void endBatchArrange() {}
	public void shiftNode(Handle<View> _handle, f64 _x, f64 _y) {}
	public void setThemeMode(ThemeMode _mode) {}
	public Color colorOf(Ink ink) { return themeColor(ThemeMode.Dark, ink); }
	public FormLook formLook { get => desktopFormLook(); }
	public ViewLook viewLook { get => ViewLook(); }
	public bool reducesMotion { get => false; }
	public bool hasHighContrast { get => false; }
	public void useTheme(Theme? _theme) {}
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
	tryAll("bar", (host, root) => () => {
		UI.surface(UI.row([UI.label("text").font(Font.Caption).grow()]), MaterialKind.Toolbar).height(26.0).mount(host, root);
	});
	tryAll("CommandPalette", (host, root) => () => { UI.commandPalette(Commands(), State(false)).mount(host, root); });
	tryAll("curve", (host, root) => () => { UI.curveEditor(State(Curve.flat(0.5))).mount(host, root); });
	tryAll("form", (host, root) => {
		Commands commands = Commands();
		return () => {
			UI.form([
				UI.section("title", [UI.slider(commands.number("a", "label", 0.5)), UI.toggle(commands.flag("b", "label"))]),
				UI.picker(commands.choice("c", "label", ["one"])), UI.textField(commands.text("d", "label", "text"))
			]).mount(host, root);
		};
	});
	tryAll("dialog", (host, root) => () => { UI.dialog(UI.label("text"), State(true)).mount(host, root); });
	tryAll("popover", (host, root) => () => { UI.popover(UI.label("text"), State(true)).mount(host, root); });
	tryAll("columns", (host, root) => () => { UI.columns([GridBreakpoint(0.0, 2)], [UI.label("a"), UI.label("b")]).mount(host, root); });
	tryAll("telemetry", (host, root) => () => { telemetryView(null).mount(host, root); });
	GoalRegistry goals = GoalRegistry()
		.addMilestone(MilestoneSpec("m1", "Core", 1))
		.addGoal(GoalSpec("one", "One", "perf", "metric", GoalComparator.Equal, 0.0, "count", "test", "m1"))
		.addGoal(GoalSpec("two", "Two", "perf", "other", GoalComparator.Equal, 0.0, "count", "test", ""));
	tryAll("goals", (host, root) => () => { goalsView(goals.evaluate({"metric": 0.0}), goals.milestones).mount(host, root); });
}
""", UI), [
            f"{name}: true 0" for name in ("bar", "CommandPalette", "curve", "form", "dialog", "popover", "columns",
                                           "telemetry", "goals")])

    def test_nothing_is_left_of_a_window_that_has_ended(self):
        """Each kind of widget in a window that is closed, and in one that is dropped. Only the loop made here is left."""
        self.assertEqual(self.lines("""import Library.Commands.{Command, Commands, Parameter};
import Library.Commands.Field;
import Library.Core.Collections.Handle;
import Library.Core.Data.JSON;
import Library.Core.Math.Curve;
import Library.Core.Reactive.{Filtered, Outline, Selection, State, StateList, StateRing};
import Library.Geometry.{PanZoom, Point, Rect};
import Library.Image.Color;
import Library.UI.ControlCatalog;
import Library.UI.Input.Drag;
import Library.UI.Items.{Item, ItemLayout};
import Library.UI.Layout.GridTrack;
import Library.UI.Theme;
import Library.UI.ThemeCatalog;
import Library.UI.Backends.UIBackend;
import Library.UI.Layout.{FormLook, TextMeasurer, ViewLook};
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.Session;
import Library.UI.Tree.ViewTree;
import Library.UI.View.{Pane, UI};
import Library.UI.View.View;
import Library.UI.View.Window;
import Library.UI.Virtual.ViewportMode;

interface IWatched {
	string left { get; }
}
/// Says whether an object is still there after everything that led to it from outside has ended.
class Watched<T : object> implements IWatched {
	string name;
	@weak T? it;
	public Watched(string name, T it) {
		self.name = name;
		self.it = it;
	}
	public string left { get => self.it == null ? "" : f" {self.name}"; }
}

void tell(string what, Vector<IWatched> all) {
	string left = "";
	for each in all { left += each.left; }
	if (!left.isEmpty) { Console.print(f"{what}:{left}"); }
}

/// Makes something in a window, shows it, and ends the window, with `close` or without.
void ends(string what, Function<void(ControlHost, Handle<View>, Vector<IWatched>)> make) {
	Vector<IWatched> all = Vector<IWatched>();
	inSession(make, all);
	tell(f"{what} closed", all);
	all = Vector<IWatched>();
	inHost(make, all);
	tell(f"{what} dropped", all);
}

void inSession(Function<void(ControlHost, Handle<View>, Vector<IWatched>)> make, Vector<IWatched> all) {
	UISession session = UISession.headless(320, 240, 120.0);
	try {
		ControlHost host = session.host;
		Handle<View> root = host.createNode(ControlKind.Window, "root");
		host.tree.setPreferredSize(root, 320.0, 240.0);
		host.root = root;
		make(host, root, all);
		session.sync();
		all.push(Watched<ControlHost>("host", host));
		all.push(Watched<ViewTree>("tree", host.tree));
		all.push(Watched<Commands>("commands", session.commands));
		all.push(Watched<IUIBackend>("backend", session.backend));
	} finally {
		session.close();
	}
}

void inHost(Function<void(ControlHost, Handle<View>, Vector<IWatched>)> make, Vector<IWatched> all) {
	ControlHost host = ControlHost(Quiet(), 16);
	Handle<View> root = host.createNode(ControlKind.Window, "root");
	host.root = root;
	make(host, root, all);
	host.syncFrame(320.0, 240.0);
	all.push(Watched<ControlHost>("host", host));
	all.push(Watched<ViewTree>("tree", host.tree));
	all.push(Watched<IUIBackend>("backend", host.backend));
}

class Quiet implements IUIBackend {
	public Quiet() {}
	public UIBackendKind backendKind { get => UIBackendKind.Drawn; }
	public ITextMeasurer texts { get => DrawnTextMeasurer(); }
	public void attachSession(UISession? _session) {}
	@noThrow public void askForFrame() {}
	public void showWindow() {}
	public void closeWindow() {}
	public void createNativeNode(Handle<View> _handle, ControlKind _kind) {}
	public void destroyNativeNode(Handle<View> _handle) {}
	public void attachChild(Handle<View> _parent, Handle<View> _child) {}
	public void detachChild(Handle<View> _parent, Handle<View> _child) {}
	public void setMenu(Handle<View> _handle, @ui Function<Vector<Command>(Point?)>? _shown, Commands _commands) {}
	public void updateProps(ViewTree _tree, Handle<View> _handle, u64 _dirtyMask) {}
	public void beginBatchArrange() {}
	public void arrangeNode(Handle<View> _handle, f64 _x, f64 _y, f64 _width, f64 _height) {}
	public void endBatchArrange() {}
	public void shiftNode(Handle<View> _handle, f64 _x, f64 _y) {}
	public void setThemeMode(ThemeMode _mode) {}
	public Color colorOf(Ink ink) { return themeColor(ThemeMode.Dark, ink); }
	public FormLook formLook { get => desktopFormLook(); }
	public ViewLook viewLook { get => ViewLook(); }
	public bool reducesMotion { get => false; }
	public bool hasHighContrast { get => false; }
	public void useTheme(Theme? _theme) {}
	public void resizeSurface(f64 _width, f64 _height) {}
	public void setBackingScale(f64 _scale) {}
}

/// Leads back to itself, so it's always left. That shows that this program would notice.
class Loop {
	public Loop? me = null;
	public Loop() {}
}

void useSession(Vector<IWatched> all) {
	UISession session = UISession.headless(320, 240, 120.0);
	try {
		ControlHost host = session.host;
		Commands commands = session.commands;
		Handle<View> root = host.createNode(ControlKind.Window, "root");
		host.root = root;
		commands.action("window.size", "Size", () => { host.tree.setPreferredSize(root, 100.0, 100.0); }, shortcut = "Mod+S");
		State<f64> width = State<f64>(100.0);
		host.bind(root, (shown) => shown.tree.setPreferredSize(root, width.value, 100.0));
		State<bool> isSeen = State(true);
		UI.label("it moves").visible(isSeen.value).animate().mount(host, root);
		host.onClick(root, (_node) => { commands.execute("window.size"); });
		commands.register(Command("window.reset", "Reset", needsConfirmation = true), (_args) => JSONValue.Null);
		View reset = UI.button(commands.all()[1]);
		reset.mount(host, root);
		host.dispatchClick(reset.handle);
		for (i64 i = 0; i < 5; i += 1) {
			isSeen.value = i < 2;
			session.frame(0.008, () => {});
		}
		all.push(Watched<ControlHost>("host", host));
		all.push(Watched<ViewTree>("tree", host.tree));
		all.push(Watched<Commands>("commands", commands));
		all.push(Watched<IUIBackend>("backend", session.backend));
		all.push(Watched<State<f64>>("state", width));
	} finally {
		session.close();
	}
}

void main() {
	Vector<IWatched> used = Vector<IWatched>();
	useSession(used);
	tell("session", used);
	ends("loop", (_host, _root, all) => {
		Loop loop = Loop();
		loop.me = loop;
		all.push(Watched<Loop>("loop", loop));
	});
	ends("nothing", (_host, _root, _all) => {});
	ends("items", (host, root, all) => {
		StateList<string> list = StateList<string>(["a", "b"]);
		Selection selection = Selection();
		State<ItemLayout> layout = State<ItemLayout>(ItemLayout.Rows(20.0));
		Filtered<string> some = list.filtered((item) => item != "c");
		View view = UI.items<string>(some, (item) => UI.label(item.value), layout.value, selection);
		view.mount(host, root);
		selection.set<string>(list.keyAt(0));
		all.push(Watched<StateList<string>>("list", list));
		all.push(Watched<Filtered<string>>("filtered", some));
		all.push(Watched<Selection>("selection", selection));
		all.push(Watched<View>("view", view));
	});
	ends("rows", (host, root, all) => {
		StateList<i64> nodes = StateList<i64>([0, 1]);
		Selection opened = Selection();
		Outline<i64> tree = nodes.outline((node) => node, (node) => node - 1, opened);
		tree.toggle(nodes.keyAt(0));
		View view = UI.items<i64>(tree, (node) => UI.branch<i64>(tree, node, UI.label(f"{node.value}")), ItemLayout.Rows(20.0));
		view.mount(host, root);
		all.push(Watched<StateList<i64>>("nodes", nodes));
		all.push(Watched<Outline<i64>>("tree", tree));
		all.push(Watched<View>("view", view));
	});
	ends("log", (host, root, all) => {
		StateRing<string> lines = StateRing<string>(4);
		lines.add("a");
		View view = UI.items<string>(lines, (line) => UI.label(line.value), ItemLayout.Rows(20.0), followsEnd = true);
		view.mount(host, root);
		all.push(Watched<StateRing<string>>("lines", lines));
		all.push(Watched<View>("view", view));
	});
	ends("document", (host, root, all) => {
		Commands commands = Commands();
		StateList<string> list = commands.list<string>(["a", "b"]);
		Parameter volume = commands.number("a.volume", "Volume", 0.5);
		commands.action("a.add", "Add", () => { list.add("c"); });
		commands.execute("a.add");
		commands.undo();
		View view = UI.column([UI.slider(volume), UI.items<string>(list, (item) => UI.label(item.value), ItemLayout.Strip(40.0))]);
		view.mount(host, root);
		all.push(Watched<Commands>("changed", commands));
		all.push(Watched<StateList<string>>("list", list));
		all.push(Watched<Parameter>("volume", volume));
		all.push(Watched<View>("view", view));
	});
	ends("screen", (host, _root, all) => {
		State<bool> isOpen = State<bool>(true);
		State<PanZoom> camera = State<PanZoom>(PanZoom());
		State<string> name = State<string>("a");
		View side = UI.scroll(UI.column([UI.label(name.value), UI.textField(name), UI.toggle(isOpen)]));
		View stage = UI.zoomable(UI.canvas((_canvas) => {}), Size(100.0, 100.0), camera);
		Window window = UI.window("Screen", 320, 240).body(UI.split([UI.pane(side, PaneRole.Sidebar, open = isOpen), UI.pane(stage)]));
		window.mount(host);
		all.push(Watched<State<bool>>("isOpen", isOpen));
		all.push(Watched<State<PanZoom>>("camera", camera));
		all.push(Watched<State<string>>("name", name));
		all.push(Watched<View>("side", side));
		all.push(Watched<View>("stage", stage));
		all.push(Watched<Window>("window", window));
	});
	ends("binding", (host, root, all) => {
		State<string> name = State<string>("a");
		Computed<string> twice = Computed<string>(() => name.value + name.value);
		Handle<View> label = host.createChild(root, ControlKind.Label, "l");
		host.bind(label, (shown) => shown.tree.setText(label, twice.value));
		name.value = "b";
		all.push(Watched<State<string>>("state", name));
		all.push(Watched<Computed<string>>("computed", twice));
	});
	ends("palette", (host, root, all) => {
		Commands commands = Commands();
		commands.action("a.b", "Text", () => {});
		State<bool> isOpen = State<bool>(true);
		View palette = UI.commandPalette(commands, isOpen);
		palette.mount(host, root);
		all.push(Watched<View>("palette", palette));
		all.push(Watched<State<bool>>("isOpen", isOpen));
		all.push(Watched<Commands>("listed", commands));
	});
	ends("curve", (host, root, all) => {
		State<Curve> tones = State(Curve.through([(0.0, 0.0), (1.0, 1.0)]));
		View curve = UI.curveEditor(tones);
		curve.mount(host, root);
		host.dispatchDrag(curve.handle, Drag(DragPhase.End, Point(10.0, 10.0), Point(20.0, 20.0)));
		all.push(Watched<View>("curve", curve));
		all.push(Watched<State<Curve>>("tones", tones));
	});
	ends("form", (host, root, all) => {
		Commands commands = Commands();
		Flag mute = commands.flag("mute", "label");
		View form = UI.form([UI.section("title", [UI.toggle(mute)]), UI.picker(commands.choice("input", "label", ["one"])), UI.textField(commands.text("name", "label", "text"))]);
		form.mount(host, root);
		all.push(Watched<View>("form", form));
		all.push(Watched<Flag>("mute", mute));
		all.push(Watched<Commands>("changed", commands));
	});
	ends("columns", (host, root, all) => {
		State<bool> isOpen = State(true);
		View columns = UI.columns([GridBreakpoint(0.0, 2)], [UI.label("a"), UI.dialog(UI.label("b"), isOpen), UI.popover(UI.label("c"), isOpen)]);
		columns.mount(host, root);
		all.push(Watched<View>("columns", columns));
		all.push(Watched<State<bool>>("isOpen", isOpen));
	});
}
""", (*UI, "Library.Commands")), ["loop closed: loop", "loop dropped: loop"])


if __name__ == "__main__":
    unittest.main()
