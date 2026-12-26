"""Methods of the library that run a function or a destructor of the program's, which changes the same object. And two
after which it changes: a refinery that makes a payload, and a layout that grows.

Making an object runs no other code. So what a method finds after that is what it left, unless it called a function
that it was given or ended an object with a destructor.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_destructors_inside
"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402

PLACES = """
/// What a change does, and how often one of the runs was wrong.
class Places {
	public static i64 changed = 0;
	public static i64 wrong = 0;
}
/// Runs `call` and then `change`. `make` returns both and a check for one run.
void inTurn(string name, Function<(Function<void()>, Function<void()>, Function<bool()>)()> make) {
	var (call, change, isRight) = make();
	string error = "";
	for step in [call, change] {
		try {
			step();
		} catch (IError thrown) {
			error = thrown.message();
		}
	}
	if (!isRight()) {
		Places.wrong += 1;
		Console.print(f"{name}: wrong {error}");
	}
}
void tell() { Console.print(f"wrong {Places.wrong}"); }
"""

TREE = """
/// Whether every node is in a slot of its own, with its own text, and is found by its tag.
bool isWhole(ViewTree tree, Vector<string> tags) {
	Set<i64> slots = Set<i64>();
	i64 live = 0;
	for tag in tags {
		Handle<View> handle = tree.findByTag(tag);
		if (handle.isNone) { continue; }
		live += 1;
		i64 slot = tree.slotOf(handle) || -1;
		if (!slots.add(slot) || tree.handleAtSlot(slot) != handle || tree.tagOf(handle) != tag || tree.textOf(handle) != tag) {
			return false;
		}
	}
	return live == tree.nodeCount;
}
Handle<View> add(ViewTree tree, string tag) {
	Handle<View> node = tree.createNode(tag.startsWith("box") ? ControlKind.Grid : ControlKind.Label, tag);
	tree.setText(node, tag);
	return node;
}
"""


class DestructorsInside(unittest.TestCase):
    def none_wrong(self, package: str, imports: str, code: str) -> None:
        with tempfile.TemporaryDirectory() as folder:
            program = Path(folder) / "Inside"
            program.mkdir()
            (program / "btrc.toml").write_text(manifest("Inside", *(f"Library.{name}" for name in ("Core", *package.split()))))
            names = "".join(f"import Library.{name};\n" for name in imports.split())
            (program / "Main.btrc").write_text(f"{names}{PLACES}{code}")
            result = build(program, Path(folder) / "store", jobs=2)
            self.assertEqual(result.diagnostics, [])
            done = subprocess.run([result.executable], capture_output=True, text=True, timeout=120)
        self.assertEqual((done.stdout.splitlines(), done.stderr, done.returncode), (["wrong 0"], "", 0))

    def test_a_subtree_whose_bindings_use_the_tree_when_they_end(self):
        self.none_wrong("UI", """Core.Collections.Handle Core.Reactive.Bindings Core.Reactive.State UI.ControlCatalog
                        UI.Tree.ViewTree UI.View.View""", TREE + """
/// Belongs to a binding, and makes a change when that ends.
class Ending {
	@ui Function<void()> change;
	public Ending(@ui Function<void()> change) { self.change = change; }
	~Ending() {
		try {
			@ui Function<void()> call = self.change;
			call();
		} catch (IError error) {}
	}
}
void follow(Bindings bindings, ViewTree tree, Handle<View> node, @ui Function<void()> change) {
	Ending ending = Ending(change);
	tree.attachBinding(node, bindings.add(() => { Ending same = ending; }));
}
void main() {
	Vector<string> tags = ["box", "box 2", "in box", "in box 2", "late 1", "late 2", "late 3", "late 4", "more 0", "more 1", "more 2", "more 3"];
	for (i64 what = 0; what < 4; what += 1) {
		Bindings bindings = Bindings();
		ViewTree tree = ViewTree(4);
		Handle<View> box = add(tree, "box");
		Handle<View> inner = add(tree, "box 2");
		Handle<View> leaf = add(tree, "in box");
		Handle<View> deep = add(tree, "in box 2");
		tree.appendChild(box, inner);
		tree.appendChild(box, leaf);
		tree.appendChild(inner, deep);
		Places.changed = 0;
		@ui Function<void()> change = () => {
			Places.changed += 1;
			add(tree, f"late {Places.changed}");
		};
		if (what == 1) { change = () => { tree.destroySubtree(box); }; }
		if (what == 2) { change = () => { tree.destroySubtree(inner); }; }
		if (what == 3) {
			change = () => {
				Places.changed += 1;
				tree.appendChild(box, add(tree, f"late {Places.changed}"));
			};
		}
		for node in [box, inner, leaf, deep] { follow(bindings, tree, node, change); }
		bool isRight = true;
		try {
			tree.destroySubtree(box);
			for (i64 index = 0; index < 4; index += 1) { add(tree, f"more {index}"); }
			isRight = isWhole(tree, tags) && !tree.isValid(box) && !tree.isValid(deep);
		} catch (IError error) {
			isRight = false;
		}
		if (!isRight) {
			Places.wrong += 1;
			Console.print(f"change {what}: wrong");
		}
	}
	tell();
}
""")

    def test_a_transaction_that_ends(self):
        self.none_wrong("Commands", "Commands.Commands", """
class Done { public i64 made = 0; public i64 undone = 0; public i64 steps = 0; }
void step(Commands commands, Done done) {
	commands.record(() => { done.undone += 1; }, () => { done.made += 1; });
	done.made += 1;
}
(Function<void()>, Function<void()>, Function<bool()>) run(i64 which, i64 what) {
	Commands commands = Commands();
	Done done = Done();
	@ui Function<void()> change = () => { commands.transaction("inner", () => { step(commands, done); }); };
	if (what == 1) { change = () => { step(commands, done); }; }
	if (what == 2) { change = () => { commands.undo(); }; }
	if (what == 3) { change = () => { commands.redo(); }; }
	Function<void()> call = () => {
		commands.transaction("outer", () => {
			step(commands, done);
			try { change(); } catch (IError error) {}
			step(commands, done);
			if (which == 1) { throw StateError("stop"); }
		});
	};
	Function<bool()> isRight = () => {
		if (commands.isRunning) { return false; }
		while (commands.undo()) { done.steps += 1; }
		// Each change is undone once, and the two of the transaction are one step.
		return done.undone == done.made && done.made >= 2 && done.steps <= (what == 0 ? 2 : 1);
	};
	return (call, () => {}, isRight);
}
void main() {
	for (i64 which = 0; which < 2; which += 1) {
		for (i64 what = 0; what < 4; what += 1) { inTurn(f"call {which} change {what}", () => run(which, what)); }
	}
	tell();
}
""")

    def test_a_refinery_that_gets_a_payload_while_it_makes_one(self):
        self.none_wrong("UI", "UI.Virtual.LODRefinery", """
class Refinery {
	public LODRefinery<i64> stages;
	public Refinery(@closes LODRefinery<i64> stages) { self.stages = stages; }
	~Refinery() { self.stages.close(); }
}
i64 make() {
	Vector<i64> made = [1, 2, 3];
	return made.length;
}
(Function<void()>, Function<void()>, Function<bool()>) run(i64 item, bool throws) {
	Refinery refinery = Refinery(createLocalLODRefinery<i64>(1, 1, 1, 1));
	refinery.stages.requestRefine(1, LODStage.Preview, 0, () => {
		i64 made = make();
		if (throws) { throw StateError("no picture"); }
		return made;
	});
	Function<void()> call = () => { refinery.stages.drainCompleted(); };
	Function<void()> change = () => { refinery.stages.commitDirect(item, LODStage.Preview, 7); };
	Function<bool()> isRight = () => {
		var (_stage, first) = refinery.stages.bestAvailable(1);
		var (_other, second) = refinery.stages.bestAvailable(2);
		// There is one slot, and whichever payload came last has it.
		return item == 1 ? first == 7 && second == null : (second == 7 && first == null) || (first == 3 && second == null && !throws);
	};
	return (call, change, isRight);
}
void main() {
	for item in [i64(1), 2] {
		for throws in [false, true] { inTurn(f"item {item} throws {throws}", () => run(item, throws)); }
	}
	tell();
}
""")

    def test_a_backend_that_fails_or_calls_back(self):
        """A backend that fails, moves the nodes or destroys one while the host tells it where they are."""
        self.none_wrong("Commands Geometry Image UI", """Commands.Command Commands.Commands Core.Collections.Handle Geometry.Rect
                        UI.Backends.UIBackend UI.ControlCatalog UI.Layout.FormLook UI.Layout.TextMeasurer UI.Layout.ViewLook UI.Theme UI.ThemeCatalog Image.Color UI.Tree.ControlHost UI.Tree.Session UI.Tree.ViewTree UI.View.View Geometry.Point""", """
/// Keeps what the host tells it, and calls `inside` in its call number `at`.
class Recorder implements IUIBackend {
	public Map<Handle<View>, Rect> places = Map<Handle<View>, Rect>();
	public Map<Handle<View>, Handle<View>> parents = Map<Handle<View>, Handle<View>>();
	public Set<Handle<View>> nodes = Set<Handle<View>>();
	public i64 calls = 0;
	public i64 at = -1;
	public @ui Function<void()> inside = () => {};
	public Recorder() {}
	void count() {
		self.calls += 1;
		if (self.calls == self.at) {
			@ui Function<void()> now = self.inside;
			now();
		}
	}
	public UIBackendKind backendKind { get => UIBackendKind.Drawn; }
	public ITextMeasurer texts { get => DrawnTextMeasurer(); }
	public void attachSession(UISession? _session) {}
	@noThrow public void askForFrame() {}
	public void showWindow() {}
	public void closeWindow() {}
	public void createNativeNode(Handle<View> handle, ControlKind kind) {
		self.count();
		self.nodes.add(handle);
	}
	public void destroyNativeNode(Handle<View> handle) {
		self.nodes.remove(handle);
		self.parents.remove(handle);
		self.count();
	}
	public void attachChild(Handle<View> parent, Handle<View> child) {
		self.count();
		self.parents[child] = parent;
	}
	public void detachChild(Handle<View> parent, Handle<View> child) {
		self.parents.remove(child);
		self.count();
	}
	public void setMenu(Handle<View> _handle, @ui Function<Vector<Command>(Point?)>? _shown, Commands _commands) {}
	public void updateProps(ViewTree tree, Handle<View> handle, u64 dirtyMask) {}
	public void beginBatchArrange() {}
	public void arrangeNode(Handle<View> handle, f64 x, f64 y, f64 width, f64 height) {
		self.count();
		self.places[handle] = Rect(x, y, width, height);
	}
	public void endBatchArrange() {}
	public void shiftNode(Handle<View> _handle, f64 _x, f64 _y) {}
	public void setThemeMode(ThemeMode mode) {}
	public Color colorOf(Ink ink) { return themeColor(ThemeMode.Dark, ink); }
	public FormLook formLook { get => desktopFormLook(); }
	public ViewLook viewLook { get => ViewLook(); }
	public bool reducesMotion { get => false; }
	public bool hasHighContrast { get => false; }
	public void useTheme(Theme? _theme) {}
	public void resizeSurface(f64 width, f64 height) {}
	public void setBackingScale(f64 scale) {}
}
class Window {
	public Recorder backend;
	public ControlHost host;
	public Handle<View> root = Handle();
	public Vector<Handle<View>> rows = Vector<Handle<View>>();
	public Window() {
		Recorder recorder = Recorder();
		self.backend = recorder;
		self.host = ControlHost(recorder, 16);
		self.root = self.host.createNode(ControlKind.Window, "root");
		for (i64 index = 0; index < 4; index += 1) {
			Handle<View> row = self.host.createNode(ControlKind.Grid, f"row {index}");
			self.host.appendChild(self.root, row);
			self.host.appendChild(row, self.host.createNode(ControlKind.Label, f"text {index}"));
			self.rows.push(row);
		}
	}
	public void sync() { self.host.syncFrame(320.0, 240.0); }
	public void move(f64 by) { self.host.tree.setPadding(self.root, by, by, by, by); }
	/// Whether the backend has the nodes of the tree, each under its parent and, if `isPlaced`, where the layout put it.
	public bool isRight(bool isPlaced) {
		ViewTree tree = self.host.tree;
		bool isRight = self.backend.nodes.length == tree.nodeCount && !self.backend.places.has(Handle());
		for node in self.backend.nodes {
			Rect? place = self.host.layout.frame.rectOf(tree, node);
			Rect? told = self.backend.places[node];
			isRight = isRight && tree.isValid(node) && (self.backend.parents[node] || Handle()) == tree.parentOf(node);
			if (isPlaced && place != null) {
				isRight = isRight && told != null && told.x == place.x && told.y == place.y && told.width == place.width && told.height == place.height;
			}
		}
		return isRight;
	}
}
/// Moves the nodes, and does something else at one of the calls. Returns whether there was such a call.
bool moves(i64 what, i64 at) {
	Window window = Window();
	window.sync();
	window.backend.calls = 0;
	window.backend.at = at;
	window.backend.inside = () => {
		if (what == 1 || what == 4) { window.move(40.0); }
		if (what == 2 || what == 3) { window.host.destroySubtree(window.rows[3]); }
		if (what != 0 && what != 2) { window.sync(); }
		if (what == 0 || what == 4) { throw StateError("no place"); }
	};
	window.move(20.0);
	try { window.sync(); } catch (StateError error) {}
	bool wasCalled = window.backend.calls >= at;
	window.backend.at = -1;
	bool isRight = window.isRight(what == 1 || what == 3);
	window.sync();
	if (!isRight || !window.isRight(true)) {
		Places.wrong += 1;
		Console.print(f"frame, change {what} at {at}: wrong");
	}
	window.backend.inside = () => {}; // its function has the window
	return wasCalled;
}
/// Adds or destroys nodes, and fails at one of the calls.
bool fails(bool destroys, i64 at) {
	Window window = Window();
	window.sync();
	i64 before = window.host.tree.nodeCount;
	window.backend.calls = 0;
	window.backend.at = at;
	window.backend.inside = () => { throw StateError("no view"); };
	bool hasFailed = false;
	try {
		if (destroys) { window.host.destroySubtree(window.rows[1]); } else { window.host.appendChild(window.rows[1], window.host.createNode(ControlKind.Label, "late")); }
	} catch (StateError error) {
		hasFailed = true;
	}
	window.backend.at = -1;
	Handle<View> late = window.host.tree.findByTag("late");
	// A new node without a parent is still the caller's.
	bool isRight = destroys ? window.host.tree.nodeCount == before - 2 : late.isNone || !hasFailed || window.host.tree.parentOf(late).isNone;
	if (!isRight || !window.isRight(false)) {
		Places.wrong += 1;
		Console.print(f"destroys {destroys}, error at {at}: wrong");
	}
	return hasFailed;
}
void main() {
	i64 places = 0;
	for (i64 what = 0; what < 5; what += 1) {
		i64 at = 1;
		while (moves(what, at)) { at += 1; places += 1; }
	}
	for destroys in [false, true] {
		i64 at = 1;
		while (fails(destroys, at)) { at += 1; places += 1; }
	}
	if (places == 0) { Console.print("the backend was never called"); }
	tell();
}
""")

    def test_a_layout_that_grows(self):
        self.none_wrong("Geometry UI", """Core.Collections.Handle Geometry.Rect UI.ControlCatalog UI.Layout.LayoutEngine UI.Layout.LayoutFrame
                        UI.Tree.ViewTree UI.View.View""", """
void addRows(ViewTree tree, Handle<View> root, Vector<Handle<View>> rows, i64 count) {
	for (i64 index = 0; index < count; index += 1) {
		Handle<View> row = tree.createNode(ControlKind.Label);
		tree.setText(row, "row");
		tree.appendChild(root, row);
		rows.push(row);
	}
}
(Function<void()>, Function<void()>, Function<bool()>) run(i64 more) {
	ViewTree tree = ViewTree(16);
	LayoutEngine engine = LayoutEngine(4);
	Handle<View> root = tree.createNode(ControlKind.Grid);
	Vector<Handle<View>> rows = Vector<Handle<View>>(2048);
	addRows(tree, root, rows, 100);
	Function<void()> solve = () => { engine.solve(tree, root, 640.0, 480.0); };
	Function<void()> change = () => {
		addRows(tree, root, rows, more);
		solve();
	};
	Function<bool()> isRight = () => {
		LayoutFrame frame = engine.frame;
		if (frame.capacity <= rows.length) { return false; }
		// Each of the frame's arrays has as many places as it says.
		frame.rectAtSlot(frame.capacity - 1);
		frame.invalidateSlot(frame.capacity - 1);
		frame.topoSlotAt(frame.capacity - 1);
		f64 bottom = -1.0;
		for row in rows {
			Rect? at = frame.rectOf(tree, row);
			if (at == null || at.y <= bottom) { return false; }
			bottom = at.y;
		}
		return true;
	};
	return (solve, change, isRight);
}
void main() {
	inTurn("as many rows", () => run(0));
	inTurn("more rows", () => run(900));
	tell();
}
""")


if __name__ == "__main__":
    unittest.main()
