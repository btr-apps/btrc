"""Methods of the library that make objects, with a change of the same object right after them, and with one inside them
where a function or a destructor of the program's runs there.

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
from ui_views import VIEW_IMPORTS, VIEWS  # noqa: E402

PLACES = """
/// What a change does, and how often one of the runs was wrong.
class Places {
	public static i64 changed = 0;
	public static i64 wrong = 0;
	public i64 heard = 0;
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

    def test_a_view_tree_that_grows_or_gives_up_nodes(self):
        self.none_wrong("UI", "Core.Collections.Handle UI.Tree.ViewTree UI.ControlCatalog UI.View.View", TREE + """(Function<void()>, Function<void()>, Function<bool()>) run(i64 which, i64 what) {
	ViewTree tree = ViewTree(4);
	Vector<string> tags = ["box", "box 2", "in box", "in box 2", "outer", "late", "late 0", "late 1", "late 2", "late 3", "late 4", "late 5", "more 0", "more 1", "more 2"];
	Handle<View> box = add(tree, "box");
	Handle<View> inner = add(tree, "box 2");
	Handle<View> leaf = add(tree, "in box");
	Handle<View> deep = add(tree, "in box 2");
	tree.appendChild(box, inner);
	tree.appendChild(box, leaf);
	tree.appendChild(inner, deep);
	Function<void()> call = () => { add(tree, "outer"); };
	if (which == 1) { call = () => { tree.destroySubtree(box); }; }
	Function<void()> change = () => { add(tree, "late"); };
	if (what == 1) { change = () => { for (i64 index = 0; index < 6; index += 1) { add(tree, f"late {index}"); } }; }
	if (what == 2) { change = () => { tree.destroySubtree(inner); }; }
	if (what == 3) { change = () => { tree.destroySubtree(box); }; }
	if (what == 4) { change = () => { tree.appendChild(box, add(tree, "late")); }; }
	Function<bool()> isRight = () => {
		if (!isWhole(tree, tags) || (which == 0) != !tree.findByTag("outer").isNone) { return false; }
		if ((what >= 2 && what <= 3) == tree.isValid(deep) && which == 0) { return false; }
		Handle<View> late = tree.findByTag("late");
		if (!late.isNone) {
			tree.destroySubtree(late);
			if (tree.isValid(late)) { return false; }
		}
		for (i64 index = 0; index < 3; index += 1) { add(tree, f"more {index}"); }
		return isWhole(tree, tags);
	};
	return (call, change, isRight);
}
void main() {
	for (i64 which = 0; which < 2; which += 1) {
		for (i64 what = 0; what < 5; what += 1) { inTurn(f"call {which} change {what}", () => run(which, what)); }
	}
	tell();
}
""")

    def test_a_node_that_gets_a_binding(self):
        self.none_wrong("UI", """Core.Collections.Handle Core.Reactive.Bindings Core.Reactive.State UI.ControlCatalog
                        UI.Tree.ViewTree UI.View.View""", TREE + """
(Function<void()>, Function<void()>, Function<bool()>) run(i64 what) {
	Bindings bindings = Bindings();
	State<i64> state = State(0);
	ViewTree tree = ViewTree(4);
	Places heard = Places();
	Handle<View> node = add(tree, "outer");
	Function<void()> attach = () => {
		tree.attachBinding(node, bindings.add(() => {
			state.value;
			heard.heard += 1;
		}));
	};
	Function<void()> change = attach;
	if (what == 1) { change = () => { tree.destroySubtree(node); }; }
	Function<bool()> isRight = () => {
		// As many functions run after a change as the node has bindings.
		heard.heard = 0;
		state.value = 1;
		i64 ran = bindings.runChanged();
		i64 expected = what == 0 ? 2 : 0;
		if (ran != expected || heard.heard != expected || tree.bindingCountOf(node) != expected) { return false; }
		if (what == 0) { tree.destroySubtree(node); }
		state.value = 2;
		return bindings.runChanged() == 0 && heard.heard == expected;
	};
	return (attach, change, isRight);
}
void main() {
	for (i64 what = 0; what < 2; what += 1) { inTurn(f"change {what}", () => run(what)); }
	tell();
}
""")

    def test_a_subtree_whose_bindings_use_the_tree_when_they_end(self):
        self.none_wrong("UI", """Core.Collections.Handle Core.Reactive.Bindings Core.Reactive.State UI.ControlCatalog
                        UI.Tree.ViewTree UI.View.View""", TREE + """
/// Belongs to a binding, and makes a change when that ends.
class Ending {
	Function<void()> change;
	public Ending(Function<void()> change) { self.change = change; }
	~Ending() {
		try {
			Function<void()> call = self.change;
			call();
		} catch (IError error) {}
	}
}
void follow(Bindings bindings, ViewTree tree, Handle<View> node, Function<void()> change) {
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
		Function<void()> change = () => {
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
	Function<void()> change = () => { commands.transaction("inner", () => { step(commands, done); }); };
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

    def test_a_tile_that_is_refined(self):
        self.none_wrong("GPU System", "GPU.CommandEncoder GPU.Device GPU.Formats GPU.Tile GPU.TileStore", """
import Library.Core.Concurrency.JobQueue;
class Tiles {
	public GPUDevice device;
	public TileStore store;
	GPUCommandEncoder encoder;
	public Tiles(@closes GPUDevice device, i32 slots) {
		self.device = device;
		self.store = TileStore(device, 8, 8, GPUFormat.R8Unorm, slots, 1 << 20, JobGroup(1));
		self.encoder = device.createCommandEncoder();
	}
	public void put(TileKey key, TileLODState lod) {
		self.store.beginView();
		self.store.put(self.encoder, key, lod, MemoryRange.allocate<u8>(self.store.tileBytes(tileMipLevel(lod))));
	}
	~Tiles() {
		self.store.close();
		self.device.close();
	}
}
(Function<void()>, Function<void()>, Function<bool()>) run(i64 slots, i64 what) {
	Tiles tiles = Tiles(GPUDevice.createSoftware(), i32(slots));
	for (i64 index = 0; index < slots; index += 1) { tiles.put(TileKey(0, i32(index), 0), TileLODState.LowRes); }
	Function<void()> change = () => { tiles.put(TileKey(1, 7, 0), TileLODState.LowRes); };
	if (what == 1) { change = () => { tiles.put(TileKey(1, 5, 0), TileLODState.FullRes); }; }
	if (what == 2) { change = () => { for (i64 index = 0; index < 4; index += 1) { tiles.put(TileKey(2, i32(index), 0), TileLODState.MidRes); } }; }
	Function<bool()> isRight = () => {
		// Each tile that is there has a slot of its own.
		Set<i64> used = Set<i64>();
		i64 found = 0;
		for (i64 level = 0; level < 3; level += 1) {
			for (i64 index = 0; index < 8; index += 1) {
				TileEntry? entry = tiles.store.tile(TileKey(i32(level), i32(index), 0));
				if (entry != null) {
					found += 1;
					if (!used.add(i64(entry.layer) * 3 + i64(entry.mipLevel))) { return false; }
				}
			}
		}
		return found == tiles.store.residentCount && tiles.store.tile(TileKey(1, 5, 0)) != null;
	};
	return (change, () => { tiles.put(TileKey(1, 5, 0), TileLODState.MidRes); }, isRight);
}
void main() {
	for (i64 slots = 1; slots <= 3; slots += 1) {
		for (i64 what = 0; what < 3; what += 1) { inTurn(f"slots {slots} change {what}", () => run(slots, what)); }
	}
	tell();
}
""")


    def test_items_that_are_shown_again(self):
        self.none_wrong("Geometry UI", VIEW_IMPORTS, VIEWS + """
(Function<void()>, Function<void()>, Function<bool()>) run(i64 kind, i64 what) {
	ControlHost host = ControlHost(DrawnUIBackend(320, 240, ThemeMode.Dark), 64);
	Shown shown = makeView(host, host.createNode(ControlKind.Window, "root"), kind, () => {}, () => {});
	Function<void()> change = () => shown.set(50);
	if (what == 1) { change = () => { shown.scrollTo(20); shown.show(); }; }
	if (what == 2) { change = () => shown.prepare(0)(); }
	Function<bool()> isRight = () => {
		shown.show();
		string wrong = what == 2 && kind != 4 ? shown.wrong() : shown.incomplete();
		shown.set(40);
		return wrong.isEmpty && shown.incomplete().isEmpty;
	};
	return (() => shown.set(40), change, isRight);
}
void main() {
	for (i64 kind = 0; kind < VIEW_KINDS; kind += 1) {
		for (i64 what = 0; what < 3; what += 1) { inTurn(f"view {kind} change {what}", () => run(kind, what)); }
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

    def test_a_node_that_gets_options_or_tracks(self):
        self.none_wrong("UI", "Core.Collections.Handle UI.ControlCatalog UI.Layout.GridTrack UI.Tree.ViewTree UI.View.View", """
(Function<void()>, Function<void()>, Function<bool()>) run(i64 which, bool grows) {
	ViewTree tree = ViewTree(4);
	Handle<View> node = tree.createNode(ControlKind.Grid, "node");
	Vector<string> options = ["a", "b"];
	Vector<GridTrack> tracks = [GridTrack.fixed(10.0), GridTrack.fr(1.0)];
	Function<void()> call = () => tree.setOptions(node, options);
	if (which == 1) { call = () => tree.setGridTrackColumns(node, tracks, 4.0); }
	if (which == 2) { call = () => tree.setGridTrackRows(node, tracks, 4.0); }
	// The other node takes the place of the first one.
	Function<void()> change = () => {
		tree.destroySubtree(node);
		tree.createNode(ControlKind.Grid, "other");
	};
	if (grows) { change = () => { for (i64 index = 0; index < 10; index += 1) { tree.createNode(ControlKind.Label, f"more {index}"); } }; }
	Function<bool()> isRight = () => {
		Handle<View> other = tree.findByTag("other");
		Handle<View> shown = other.isNone ? node : other;
		bool has = which == 0 ? tree.optionsOf(shown).length == 2 : tree.trackValueOf(shown, which == 2, 0) == 10.0;
		return has == other.isNone;
	};
	return (call, change, isRight);
}
void main() {
	for (i64 which = 0; which < 3; which += 1) {
		for grows in [false, true] { inTurn(f"call {which} grows {grows}", () => run(which, grows)); }
	}
	tell();
}
""")

    def test_a_state_that_changes_while_it_is_bound(self):
        self.none_wrong("UI", """Core.Collections.Handle Core.Reactive.State UI.Backends.DrawnUIBackend UI.ControlCatalog UI.ThemeCatalog
                        UI.Tree.ControlHost UI.Tree.ViewTree UI.View.View""", """
(Function<void()>, Function<void()>, Function<bool()>) run(i64 which) {
	ControlHost host = ControlHost(DrawnUIBackend(320, 240, ThemeMode.Dark), 16);
	ViewTree tree = host.tree;
	Handle<View> node = host.createNode(ControlKind.Slider, "node");
	State<string> text = State("old");
	State<f64> value = State(0.25);
	State<bool> on = State(true);
	Computed<string> twice = Computed(() => text.value);
	Function<void(ControlHost)> show = (live) => { live.tree.setText(node, text.value); };
	if (which == 1) { show = (live) => { live.tree.setTitle(node, text.value); }; }
	if (which == 2) { show = (live) => { live.tree.setText(node, twice.value); }; }
	if (which == 3) { show = (live) => { live.tree.setValue(node, value.value); }; }
	if (which == 4) { show = (live) => { live.tree.setChecked(node, on.value); }; }
	if (which == 5) { show = (live) => { live.tree.setVisible(node, on.value); }; }
	if (which == 6) { show = (live) => { live.tree.setEnabled(node, on.value); }; }
	Function<void(string, f64, bool)> set = (newText, newValue, isOn) => {
		text.value = newText;
		value.value = newValue;
		on.value = isOn;
	};
	Function<bool()> isSame = () => {
		if (which < 3) { return (which == 1 ? tree.titleOf(node) : tree.textOf(node)) == text.peek(); }
		if (which == 3) { return tree.valueOf(node) == value.peek(); }
		return (which == 4 ? tree.isChecked(node) : which == 5 ? tree.isVisible(node) : tree.isEnabled(node)) == on.peek();
	};
	Function<bool()> isRight = () => {
		host.bindings.runChanged();
		bool wasRight = isSame();
		set("last", 0.5, true);
		return wasRight && host.bindings.runChanged() == 1 && isSame() && !host.isQuiet;
	};
	return (() => { host.bind(node, show); }, () => set("new", 0.75, false), isRight);
}
void main() {
	for (i64 which = 0; which < 7; which += 1) { inTurn(f"binding {which}", () => run(which)); }
	tell();
}
""")

    def test_a_backend_that_fails_or_calls_back(self):
        """A backend that fails, moves the nodes or destroys one while the host tells it where they are."""
        self.none_wrong("Commands Geometry UI", """Commands.Command Commands.Commands Core.Collections.Handle Geometry.Rect
                        UI.ControlCatalog UI.ThemeCatalog UI.Tree.ControlHost UI.Tree.ViewTree UI.View.View""", """
/// Keeps what the host tells it, and calls `inside` in its call number `at`.
class Recorder implements IUIBackend {
	public Map<Handle<View>, Rect> places = Map<Handle<View>, Rect>();
	public Map<Handle<View>, Handle<View>> parents = Map<Handle<View>, Handle<View>>();
	public Set<Handle<View>> nodes = Set<Handle<View>>();
	public i64 calls = 0;
	public i64 at = -1;
	public Function<void()> inside = () => {};
	public Recorder() {}
	void count() {
		self.calls += 1;
		if (self.calls == self.at) {
			Function<void()> now = self.inside;
			now();
		}
	}
	public UIBackendKind backendKind { get => UIBackendKind.Drawn; }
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
	public void setMenu(Handle<View> _handle, Function<Vector<Command>()>? _shown, Commands _commands) {}
	public void updateProps(ViewTree tree, Handle<View> handle, u64 dirtyMask) {}
	public void beginBatchArrange() {}
	public void arrangeNode(Handle<View> handle, f64 x, f64 y, f64 width, f64 height) {
		self.count();
		self.places[handle] = Rect(x, y, width, height);
	}
	public void endBatchArrange() {}
	public void setThemeMode(ThemeMode mode) {}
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
        self.none_wrong("Geometry UI", """Core.Collections.Handle Geometry.Rect UI.ControlCatalog UI.Layout.LayoutEngine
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

    def test_an_input_map_that_gets_actions(self):
        self.none_wrong("Game", "Game.InputMap", """
(Function<void()>, Function<void()>, Function<bool()>) run(i64 what) {
	InputMap input = InputMap(8);
	Set<u32> actions = Set<u32>();
	Function<void(u32)> add = (action) => {
		actions.add(action);
		input.registerAction(action);
	};
	for (u32 action = 0; action < 8; action += 1) { add(action); }
	Function<void()> change = () => add(100);
	if (what == 1) { change = () => add(101); }
	if (what == 2) { change = () => { for (u32 action = 200; action < 230; action += 1) { add(action); } }; }
	Function<bool()> isRight = () => {
		if (input.actionCount != actions.length) { return false; }
		// Each action has a state of its own: only those bound so far are pressed.
		Vector<u32> all = actions.toVector();
		input.setPointerButton(PointerButton.Left, true);
		for (i64 bound = 0; bound < all.length; bound += 1) {
			input.bindPointerButton(all[bound], PointerButton.Left);
			input.tick(0.01);
			for (i64 index = 0; index < all.length; index += 1) {
				if (input.isPressed(all[index]) != (index <= bound)) { return false; }
			}
		}
		return true;
	};
	return (() => add(100), change, isRight);
}
void main() {
	for (i64 what = 0; what < 3; what += 1) { inTurn(f"change {what}", () => run(what)); }
	tell();
}
""")

    MENU = """
/// Commands that note when they run. Each number has a section of its own, and the second is in a menu in the menu.
class Holder {
	public Commands commands = Commands();
	public Vector<string> chosen = [];
	public Vector<Command> of(string name) {
		Vector<string> chosen = self.chosen;
		Vector<Command> made = [];
		for (i64 number = 1; number < 4; number += 1) {
			string id = f"{name} {number}";
			made.push(self.commands.action(id, "Item", () => { chosen.push(id); }, menu = number == 2 ? "File/More" : "File", section = f"{number}"));
		}
		return made;
	}
	/// Whether the commands of `name` can be chosen, and no others.
	public bool hasOnly(string name, Function<bool(string)> choose) {
		bool isRight = true;
		for other in ["old", "a", "b"] {
			for (i64 number = 1; number < 4; number += 1) {
				self.chosen.clear();
				bool isThere = choose(f"{other} {number}");
				isRight = isRight && isThere == (other == name) && self.chosen.length == (isThere ? 1 : 0);
			}
		}
		return isRight;
	}
}
"""

    def test_a_menu_that_gets_other_commands(self):
        self.none_wrong("Commands UI", "Commands.Command Commands.Commands UI.Services.Menu", self.MENU + """
class Shown {
	public Menu menu;
	public Shown(Vector<Command> commands, Commands all) { self.menu = Menu("File", commands, all); }
	~Shown() { self.menu.close(); }
}
(Function<void()>, Function<void()>, Function<bool()>) run(i64 what) {
	Holder holder = Holder();
	Vector<Command> first = holder.of("a");
	Vector<Command> second = what == 0 ? holder.of("b") : Vector<Command>();
	Shown shown = Shown(holder.of("old"), holder.commands);
	Function<void()> change = () => shown.menu.setCommands(second);
	if (what == 2) { change = () => shown.menu.close(); }
	Function<bool()> isRight = () => {
		if (what == 2) { return shown.menu.isClosed; }
		return shown.menu.itemCount == (what == 0 ? 5 : 0) && holder.hasOnly(what == 0 ? "b" : "", (id) => shown.menu.triggerItem(id));
	};
	return (() => shown.menu.setCommands(first), change, isRight);
}
void main() {
	for (i64 what = 0; what < 3; what += 1) { inTurn(f"change {what}", () => run(what)); }
	tell();
}
""")

    def test_a_menu_bar_whose_commands_change(self):
        self.none_wrong("Commands UI", "Commands.Command Commands.Commands UI.Services.Menu", self.MENU + """
class Shown {
	public MenuBar bar;
	public Shown(Commands all) { self.bar = MenuBar(all); }
	~Shown() { self.bar.close(); }
}
void take(Commands commands, string name) {
	for (i64 number = 1; number < 4; number += 1) { commands.unregister(f"{name} {number}"); }
}
(Function<void()>, Function<void()>, Function<bool()>) run(i64 what) {
	Holder holder = Holder();
	holder.of("old");
	Shown shown = Shown(holder.commands);
	Function<void()> call = () => { take(holder.commands, "old"); holder.of("a"); shown.bar.update(); };
	Function<void()> change = () => {
		for name in ["old", "a"] { take(holder.commands, name); }
		if (what == 0) { holder.of("b"); }
		shown.bar.update();
	};
	if (what == 2) { change = () => shown.bar.close(); }
	Function<bool()> isRight = () => {
		if (what == 2) { return shown.bar.isClosed; }
		shown.bar.update();
		return shown.bar.menuCount == (what == 0 ? 1 : 0) && holder.hasOnly(what == 0 ? "b" : "", (id) => shown.bar.triggerItem(id));
	};
	return (call, change, isRight);
}
void main() {
	for (i64 what = 0; what < 3; what += 1) { inTurn(f"change {what}", () => run(what)); }
	tell();
}
""")


if __name__ == "__main__":
    unittest.main()
