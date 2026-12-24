"""Methods of the library that make objects, with a destructor that uses the same object at each of these places.

The cycle collector starts where the program makes an object and runs the destructors of what it finds. So a method that
makes one can find its own object changed after that. Each test runs a call again and again, and the collector starts
at the first object that the call makes, then at the second, until it makes no more.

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

PLACES = """
/// It could be in a cycle, so the collector looks at it after each release.
class Old { public Old? other = null; }
/// What a change does, and at which of the objects that a call makes.
class Places {
	public static i64 left = 0;
	public static i64 changed = 0;
	public static i64 wrong = 0;
	public i64 heard = 0;
}
/// Refers to itself, so that only the collector ends it. Its destructor makes the next change, or leaves another one
/// that the collector finds where the next object is made.
class Lost {
	Lost? me = null;
	Function<void()> change;
	Vector<Old> old;
	public Lost(Function<void()> change, Vector<Old> old) {
		self.change = change;
		self.old = old;
	}
	public void lose() { self.me = self; }
	~Lost() {
		try {
			if (Places.left == 0) { return; }
			Places.left -= 1;
			if (Places.left == 0) {
				Places.changed += 1;
				Function<void()> call = self.change;
				call();
			} else {
				makeDue(self.change, self.old);
			}
		} catch (IError error) {}
	}
}
/// Loses an object, and lets go of enough others that the next object which is made starts the collector.
void makeDue(Function<void()> change, Vector<Old> old) {
	Lost(change, old).lose();
	for (i64 index = 0; index < old.length; index += 1) { Old one = old[index]; }
}
/// Runs `call` with `change` inside it at each place in turn. `make` returns both and a check for one run.
i64 atEachPlace(string name, Function<(Function<void()>, Function<void()>, Function<bool()>)()> make) {
	Vector<Old> old = [];
	for (i64 index = 0; index < 300; index += 1) { old.push(Old()); }
	i64 places = 0;
	while (places < 500) {
		var (call, change, isRight) = make();
		// A collection that finds something sets the number of candidates that starts the next one back to its smallest.
		Lost(change, old).lose();
		Runtime.collectCycles();
		Places.changed = 0;
		Places.left = places + 1;
		makeDue(change, old);
		string error = "";
		try {
			call();
		} catch (IError thrown) {
			error = thrown.message();
		}
		Places.left = 0;
		if (Places.changed == 0) { break; }
		places += 1;
		if (!isRight()) {
			Places.wrong += 1;
			Console.print(f"{name}, object {places}: wrong {error}");
		}
	}
	Runtime.collectCycles();
	return places;
}
void tell(i64 places) { Console.print(f"wrong {Places.wrong} inside {places > 0}"); }
"""

TREE = """
/// Whether every node is in a slot of its own, with its own text, and is found by its tag.
bool isWhole(ViewTree tree, Vector<string> tags) {
	Set<i64> slots = Set<i64>();
	i64 live = 0;
	for tag in tags {
		u64? handle = tree.findByTag(tag);
		if (handle == null) { continue; }
		live += 1;
		i64 slot = tree.slotOf(handle) || -1;
		if (!slots.add(slot) || tree.handleAtSlot(slot) != handle || tree.tagOf(handle) != tag || tree.textOf(handle) != tag) {
			return false;
		}
	}
	return live == tree.nodeCount;
}
u64 add(ViewTree tree, string tag) {
	u64 node = tree.createNode(tag.startsWith("box") ? ControlKind.Grid : ControlKind.Label, tag);
	tree.setText(node, tag);
	return node;
}
"""


class DestructorsInside(unittest.TestCase):
    def none_wrong(self, package: str, imports: str, code: str) -> None:
        with tempfile.TemporaryDirectory() as folder:
            program = Path(folder) / "Inside"
            program.mkdir()
            packages = "".join(f"dependency Library.{name};\n" for name in ("Core", *package.split()))
            (program / "package.btrd").write_text(f"package Inside;\n{packages}")
            names = "".join(f"import Library.{name};\n" for name in imports.split())
            (program / "Main.btrc").write_text(f"{names}{PLACES}{code}")
            result = build(program, Path(folder) / "store", jobs=2)
            self.assertEqual(result.diagnostics, [])
            done = subprocess.run([result.executable], capture_output=True, text=True, timeout=120)
        self.assertEqual((done.stdout.splitlines(), done.stderr, done.returncode), (["wrong 0 inside true"], "", 0))

    def test_a_view_tree_that_grows_or_gives_up_nodes(self):
        self.none_wrong("UI", "UI.Tree.ViewTree UI.ControlCatalog", TREE + """(Function<void()>, Function<void()>, Function<bool()>) run(i64 which, i64 what) {
	ViewTree tree = ViewTree(4);
	Vector<string> tags = ["box", "box 2", "in box", "in box 2", "outer", "late", "late 0", "late 1", "late 2", "late 3", "late 4", "late 5", "more 0", "more 1", "more 2"];
	u64 box = add(tree, "box");
	u64 inner = add(tree, "box 2");
	u64 leaf = add(tree, "in box");
	u64 deep = add(tree, "in box 2");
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
		if (!isWhole(tree, tags) || (which == 0) != (tree.findByTag("outer") != null)) { return false; }
		if ((what >= 2 && what <= 3) == tree.isValid(deep) && which == 0) { return false; }
		u64? late = tree.findByTag("late");
		if (late != null) {
			tree.destroySubtree(late);
			if (tree.isValid(late)) { return false; }
		}
		for (i64 index = 0; index < 3; index += 1) { add(tree, f"more {index}"); }
		return isWhole(tree, tags);
	};
	return (call, change, isRight);
}
void main() {
	i64 places = 0;
	for (i64 which = 0; which < 2; which += 1) {
		for (i64 what = 0; what < 5; what += 1) { places += atEachPlace(f"call {which} change {what}", () => run(which, what)); }
	}
	tell(places);
}
""")

    def test_a_node_that_gets_a_subscription(self):
        self.none_wrong("UI", "UI.Tree.ViewTree UI.ControlCatalog Core.Reactive.Reactive", TREE + """
(Function<void()>, Function<void()>, Function<bool()>) run(i64 what) {
	ReactiveGraph graph = ReactiveGraph();
	StateCell<i64> cell = StateCell<i64>(graph, 0);
	ViewTree tree = ViewTree(4);
	Places heard = Places();
	u64 node = add(tree, "outer");
	Function<void()> attach = () => { tree.attachSubscription(node, cell.subscribe((i64 value) => { heard.heard += 1; })); };
	Function<void()> change = attach;
	if (what == 1) { change = () => { tree.destroySubtree(node); }; }
	Function<bool()> isRight = () => {
		// As many listeners hear of a change as the node has subscriptions.
		cell.set(1);
		i64 expected = what == 0 ? 2 : 0;
		if (heard.heard != expected || tree.subscriptionCountOf(node) != expected) { return false; }
		if (what == 0) { tree.destroySubtree(node); }
		cell.set(2);
		return heard.heard == expected;
	};
	return (attach, change, isRight);
}
void main() {
	i64 places = 0;
	for (i64 what = 0; what < 2; what += 1) { places += atEachPlace(f"change {what}", () => run(what)); }
	tell(places);
}
""")

    def test_a_subtree_whose_listeners_use_the_tree_when_they_end(self):
        self.none_wrong("UI", "UI.Tree.ViewTree UI.ControlCatalog Core.Reactive.Reactive", TREE + """
/// Belongs to a listener, and makes a change when that ends.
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
void listen(ViewTree tree, u64 node, StateCell<i64> cell, Function<void()> change) {
	Ending ending = Ending(change);
	tree.attachSubscription(node, cell.subscribe((i64 value) => { Ending same = ending; }));
}
void main() {
	Vector<string> tags = ["box", "box 2", "in box", "in box 2", "late 1", "late 2", "late 3", "late 4", "more 0", "more 1", "more 2", "more 3"];
	for (i64 what = 0; what < 4; what += 1) {
		ReactiveGraph graph = ReactiveGraph();
		StateCell<i64> cell = StateCell<i64>(graph, 0);
		ViewTree tree = ViewTree(4);
		u64 box = add(tree, "box");
		u64 inner = add(tree, "box 2");
		u64 leaf = add(tree, "in box");
		u64 deep = add(tree, "in box 2");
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
		for node in [box, inner, leaf, deep] { listen(tree, node, cell, change); }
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
	tell(1);
}
""")

    def test_a_transaction_that_ends(self):
        self.none_wrong("", "Core.Commands.Commands", """
class Done { public i64 undone = 0; public i64 steps = 0; }
CommandRecord record(Done done) {
	return CommandRecord(1, "step", () => { done.undone += 1; }, () => {});
}
(Function<void()>, Function<void()>, Function<bool()>) run(i64 which, i64 what) {
	CommandHistory history = CommandHistory();
	Done done = Done();
	CommandRecord later = record(done);
	history.beginTransaction("outer");
	history.push(record(done));
	history.push(record(done));
	Function<void()> call = () => { history.commitTransaction(); };
	if (which == 1) { call = () => { history.rollbackTransaction(); }; }
	Function<void()> change = () => {
		history.beginTransaction("inner");
		history.push(later);
		history.commitTransaction();
	};
	if (what == 1) { change = () => { history.push(later); }; }
	if (what == 2) { change = () => { history.commitTransaction(); }; }
	if (what == 3) { change = () => { history.rollbackTransaction(); }; }
	Function<bool()> isRight = () => {
		if (history.isInTransaction) { return false; }
		while (history.undo()) { done.steps += 1; }
		// Each command is undone once, and the two of the transaction are one step.
		return done.undone == (what == 1 ? 3 : 2) && done.steps <= 1;
	};
	return (call, change, isRight);
}
void main() {
	i64 places = 0;
	for (i64 which = 0; which < 2; which += 1) {
		for (i64 what = 0; what < 4; what += 1) { places += atEachPlace(f"call {which} change {what}", () => run(which, what)); }
	}
	tell(places);
}
""")

    def test_a_tile_that_is_refined(self):
        self.none_wrong("GPU System", "GPU.TilePyramid System.WorkScheduler", """
class Tiles {
	public TilePyramidCache cache;
	public Tiles(@closes TilePyramidCache cache) { self.cache = cache; }
	~Tiles() { self.cache.close(); }
}
(Function<void()>, Function<void()>, Function<bool()>) run(i64 slots, i64 what) {
	// The collector doesn't start while a worker runs, so there is none any more when the call does.
	WorkScheduler scheduler = WorkScheduler(1, 2);
	try {
		Tiles tiles = Tiles(TilePyramidCache(slots, 1024, 1024, scheduler, 0));
		MemoryRange<u8> pixels = MemoryRange.allocate<u8>(100);
		for (i64 index = 0; index < slots; index += 1) { tiles.cache.refineTileSync(TileKey(0, i32(index), 0), TileLodState.LowRes, pixels); }
		Function<void()> change = () => { tiles.cache.refineTileSync(TileKey(1, 7, 0), TileLodState.LowRes, pixels); };
		if (what == 1) { change = () => { tiles.cache.refineTileSync(TileKey(1, 5, 0), TileLodState.FullRes, pixels); }; }
		if (what == 2) { change = () => { for (i64 index = 0; index < 4; index += 1) { tiles.cache.refineTileSync(TileKey(2, i32(index), 0), TileLodState.MidRes, pixels); } }; }
		Function<bool()> isRight = () => {
			// Each tile that is there has a slot of its own.
			Set<i64> used = Set<i64>();
			i64 found = 0;
			for (i64 level = 0; level < 3; level += 1) {
				for (i64 index = 0; index < 8; index += 1) {
					TileEntry? entry = tiles.cache.tile(TileKey(i32(level), i32(index), 0));
					if (entry != null) {
						found += 1;
						if (!used.add(entry.slotIndex)) { return false; }
					}
				}
			}
			bool isThere = tiles.cache.tile(TileKey(1, 5, 0)) != null;
			bool isRight = found == tiles.cache.residentCount && found == tiles.cache.activeSlotCount && isThere;
			return isRight;
		};
		return (() => { tiles.cache.refineTileSync(TileKey(1, 5, 0), TileLodState.MidRes, pixels); }, change, isRight);
	} finally {
		scheduler.close();
	}
}
void main() {
	i64 places = 0;
	for (i64 slots = 1; slots <= 3; slots += 1) {
		for (i64 what = 0; what < 3; what += 1) { places += atEachPlace(f"slots {slots} change {what}", () => run(slots, what)); }
	}
	tell(places);
}
""")


    def test_a_viewport_that_is_shown_again(self):
        self.none_wrong("UI", """UI.Backends.GpuSdfBackend UI.ControlCatalog UI.Geometry UI.ThemeCatalog UI.Tree.ControlHost
                        UI.Tree.ElementPool UI.Virtual.Viewport UI.Virtual.VirtualIndex""", """
/// The item and the text of each cell, in order.
string shown(ControlHost host, Viewport view) {
	StringBuilder text = StringBuilder();
	for cell in view.visibleCells() { text.append(f"{cell.itemIndex}={host.tree.textOf(cell.slot.rootHandle)} "); }
	return text.toString();
}
(Function<void()>, Function<void()>, Function<bool()>) run(bool isUniform, i64 what) {
	ControlHost host = ControlHost(GpuSdfBackend(320, 240, ThemeMode.Dark), 64);
	u64 root = host.createNode(ControlKind.Viewport, "root");
	ElementPool pool = ElementPool();
	pool.registerTemplate(1, (ControlHost host, u64 parent, i64 index) => {
		u64 row = host.createNode(ControlKind.Label, f"row {index}");
		host.appendChild(parent, row);
		return PoolSlot(1, index, row, Vector<u64>());
	}, (ControlHost host, PoolSlot slot) => { host.tree.setText(slot.rootHandle, ""); });
	VirtualIndex rows = isUniform ? VirtualIndex.uniform(1000, 32.0) : VirtualIndex.variable(1000, 32.0);
	Viewport view = Viewport(ViewportMode.ScrollY, rows, pool, 1, 640.0, 160.0, 1, 1.0, 1, 0.0);
	Function<void(i64)> show = (items) => {
		view.syncVisible(host, root, items, (ControlHost host, PoolSlot slot, i64 item, Rect _at) => {
			host.tree.setText(slot.rootHandle, f"{item}");
		});
	};
	Function<void()> change = () => show(1000);
	if (what == 1) { change = () => { view.scrollTo(0.0, 6400.0); show(1000); }; }
	if (what == 2) { change = () => show(0); }
	Function<bool()> isRight = () => {
		string now = shown(host, view);
		bool isEmpty = what == 2 && now.isEmpty;
		if (pool.activeSlotCount != view.visibleCells().length || host.tree.nodeCount != 1 + pool.totalSlotCount) { return false; }
		for cell in view.visibleCells() {
			if (cell.slot.boundItemKey != cell.itemIndex) { return false; }
		}
		show(1000);
		return isEmpty || now == shown(host, view);
	};
	return (() => show(1000), change, isRight);
}
void main() {
	i64 places = 0;
	for (i64 what = 0; what < 3; what += 1) {
		places += atEachPlace(f"rows of one height, change {what}", () => run(true, what));
		places += atEachPlace(f"rows of any height, change {what}", () => run(false, what));
	}
	tell(places);
}
""")

    # An older call gives back a slot that a newer one took, and goes on to bind items outside the window.
    @unittest.expectedFailure
    def test_a_recycler_that_scrolls_while_it_binds(self):
        self.none_wrong("UI", "UI.Virtual.ViewportRecycler UI.Virtual.VirtualIndex", """
bool shows(ViewportRecycler<string> recycler, i64 first) {
	for (i64 item = first; item < first + 4; item += 1) {
		if (recycler.residentOf(item) != f"{item}") { return false; }
	}
	return recycler.visibleFirst == first && recycler.visibleEnd == first + 4 && recycler.activeSlots == 4;
}
/// Shows items 0 to 3. Binding item 2 shows four items from `first` on, or none for -1, and then fails if `throws` is true.
bool isRight(i64 slots, i64 first, bool throws) {
	VirtualIndex index = VirtualIndex.uniform(1000, 10.0);
	ViewportRecycler<string> recycler = ViewportRecycler<string>(slots, 0);
	bool hasFailed = false;
	try {
		recycler.updateViewport(index, 0.0, 40.0, (item) => {
			if (item == 2) {
				if (first < 0) { recycler.clear(); } else { recycler.updateViewport(index, f64(first) * 10.0, 40.0, (inner) => f"{inner}"); }
				if (throws) { throw StateError("no picture"); }
			}
			return f"{item}";
		});
	} catch (StateError error) {
		hasFailed = true;
	}
	if (first < 0) { return hasFailed == throws && recycler.activeSlots == 0; }
	// Item 2 has no picture when it is in the window and failed, until the window is shown again.
	bool isMissing = throws && first <= 2;
	if (hasFailed != throws || shows(recycler, first) == isMissing || recycler.activeSlots != (isMissing ? 3 : 4)) { return false; }
	recycler.updateViewport(index, f64(first) * 10.0, 40.0, (item) => f"{item}");
	return shows(recycler, first);
}
(Function<void()>, Function<void()>, Function<bool()>) run(i64 slots) {
	VirtualIndex index = VirtualIndex.uniform(1000, 10.0);
	ViewportRecycler<string> recycler = ViewportRecycler<string>(slots, 0);
	Function<void()> call = () => { recycler.updateViewport(index, 0.0, 40.0, (item) => f"{item}"); };
	Function<void()> change = () => { recycler.updateViewport(index, 1000.0, 40.0, (item) => f"{item}"); };
	return (call, change, () => shows(recycler, recycler.visibleFirst));
}
void main() {
	i64 places = 0;
	for (i64 slots = 4; slots <= 12; slots += 4) {
		for first in [i64(-1), 0, 1, 2, 3, 100] {
			for throws in [false, true] {
				if (!isRight(slots, first, throws)) {
					Places.wrong += 1;
					Console.print(f"{slots} slots, to {first}, throws {throws}: wrong");
				}
			}
		}
		places += atEachPlace(f"{slots} slots", () => run(slots));
	}
	tell(places);
}
""")

    # The older payload gives back the slot that a newer one took.
    @unittest.expectedFailure
    def test_a_refinery_that_gets_a_payload_while_it_makes_one(self):
        self.none_wrong("UI", "UI.Virtual.LodRefinery", """
class Refinery {
	public LodRefinery<i64> stages;
	public Refinery(@closes LodRefinery<i64> stages) { self.stages = stages; }
	~Refinery() { self.stages.close(); }
}
i64 make() {
	Vector<i64> made = [1, 2, 3];
	return made.length;
}
(Function<void()>, Function<void()>, Function<bool()>) run(i64 item, bool throws) {
	Refinery refinery = Refinery(createLocalLodRefinery<i64>(1, 1, 1, 1));
	refinery.stages.requestRefine(1, LodStage.Preview, 0, () => {
		i64 made = make();
		if (throws) { throw StateError("no picture"); }
		return made;
	});
	Function<void()> call = () => { refinery.stages.drainCompleted(); };
	Function<void()> change = () => { refinery.stages.commitDirect(item, LodStage.Preview, 7); };
	Function<bool()> isRight = () => {
		var (_stage, first) = refinery.stages.bestAvailable(1);
		var (_other, second) = refinery.stages.bestAvailable(2);
		// There is one slot, and whichever payload came last has it.
		return item == 1 ? first == 7 && second == null : (second == 7 && first == null) || (first == 3 && second == null && !throws);
	};
	return (call, change, isRight);
}
void main() {
	i64 places = 0;
	for item in [i64(1), 2] {
		for throws in [false, true] { places += atEachPlace(f"item {item} throws {throws}", () => run(item, throws)); }
	}
	tell(places);
}
""")

    def test_a_layout_that_grows(self):
        self.none_wrong("UI", "UI.Geometry UI.Layout.LayoutEngine UI.Tree.ViewTree UI.ControlCatalog", """
void addRows(ViewTree tree, u64 root, Vector<u64> rows, i64 count) {
	for (i64 index = 0; index < count; index += 1) {
		u64 row = tree.createNode(ControlKind.Label);
		tree.setText(row, "row");
		tree.appendChild(root, row);
		rows.push(row);
	}
}
(Function<void()>, Function<void()>, Function<bool()>) run(i64 more) {
	ViewTree tree = ViewTree(16);
	LayoutEngine engine = LayoutEngine(4);
	u64 root = tree.createNode(ControlKind.Grid);
	Vector<u64> rows = Vector<u64>(2048);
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
		frame.rectTupleAtSlot(frame.capacity - 1);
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
void main() { tell(atEachPlace("as many rows", () => run(0)) + atEachPlace("more rows", () => run(900))); }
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
	i64 places = 0;
	for (i64 what = 0; what < 3; what += 1) { places += atEachPlace(f"change {what}", () => run(what)); }
	tell(places);
}
""")

    @unittest.skipIf(sys.platform == "darwin", "no collection starts while a menu's items are callbacks that C has")
    def test_a_menu_that_gets_other_items(self):
        self.none_wrong("UI", "UI.Services.Menu", """
class Holder {
	public Menu menu;
	public Vector<string> chosen;
	public Holder(Vector<MenuItemSpec> items) {
		Vector<string> chosen = Vector<string>();
		self.chosen = chosen;
		self.menu = Menu("File", items, null, (string id) => { chosen.push(id); });
	}
	~Holder() { self.menu.close(); }
}
Vector<MenuItemSpec> itemsOf(string name) {
	return [MenuItemSpec.item(f"{name} 1", "One"), MenuItemSpec.separator(),
		MenuItemSpec.submenuItem(f"{name} more", "More", [MenuItemSpec.item(f"{name} 2", "Two")]), MenuItemSpec.item(f"{name} 3", "Three")];
}
(Function<void()>, Function<void()>, Function<bool()>) run(i64 what) {
	Vector<MenuItemSpec> first = itemsOf("a");
	Vector<MenuItemSpec> second = what == 0 ? itemsOf("b") : Vector<MenuItemSpec>();
	Holder holder = Holder(itemsOf("old"));
	Function<void()> change = () => holder.menu.setItems(second);
	if (what == 2) { change = () => holder.menu.close(); }
	Function<bool()> isRight = () => {
		if (what == 2) { return holder.menu.isClosed; }
		bool isRight = holder.menu.itemCount == second.length;
		for name in ["old", "a", "b"] {
			for (i64 number = 1; number < 4; number += 1) {
				string id = f"{name} {number}";
				holder.chosen.clear();
				bool isThere = holder.menu.triggerItem(id);
				isRight = isRight && isThere == (what == 0 && name == "b") && holder.chosen.length == (isThere ? 1 : 0);
			}
		}
		return isRight;
	};
	return (() => holder.menu.setItems(first), change, isRight);
}
void main() {
	i64 places = 0;
	for (i64 what = 0; what < 3; what += 1) { places += atEachPlace(f"change {what}", () => run(what)); }
	tell(places);
}
""")


if __name__ == "__main__":
    unittest.main()
