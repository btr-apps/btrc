"""Containers whose memory runs out: a call that throws OutOfMemory leaves the container as it was.

The tests build with a copy of the runtime in which the program chooses the storage that there is no memory for: the
first that a call makes, then the second, until the call makes no more. Each time it can choose a later one too, which
is refused to what the call does about the first error.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_out_of_memory
"""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from btrc.build import build  # noqa: E402
from native_macos import live_session  # noqa: E402
from ui_views import VIEW_IMPORTS, VIEWS  # noqa: E402
from manifests import manifest  # noqa: E402

FAILING = """
const i64 FAIL_AT = i64(1) << 40;
/// From now on there is no memory for the storage with this number, counted from 1, and then none for the one that is
/// `again` after it. With 0 there is memory for all. The runtime of these tests takes the numbers from a request for more
/// room than there can be.
void failAt(i64 number, i64 again = 0) {
	try {
		Vector<u8> asked = Vector<u8>(FAIL_AT + number + (again << 20));
	} catch (OutOfMemory error) {}
}
/// Blocks of zeros beside whatever was made last. A container that writes behind its storage changes one.
class Beside {
	Vector<MemoryRange<u8>> blocks = [];
	public Beside() {
		for (i64 size = 16; size <= 2048; size *= 2) {
			for (i64 index = 0; index < 4; index += 1) { self.blocks.push(MemoryRange.allocate<u8>(size + size / 4)); }
		}
	}
	public bool isClean() {
		for block in self.blocks { for value in block { if (value != 0) { return false; } } }
		return true;
	}
}
"""

SUBJECTS = """
/// A container as the test sees it: something that has numbers.
class Subject {
	public string name;
	public Function<void(i64)> add;
	public Function<bool(i64)> has;
	public Function<void(i64)> remove;
	public Function<void()> clear;
	public Function<i64()> length;
	public Subject(string name, Function<void(i64)> add, Function<bool(i64)> has, Function<void(i64)> remove, Function<void()> clear, Function<i64()> length) {
		self.name = name;
		self.add = add;
		self.has = has;
		self.remove = remove;
		self.clear = clear;
		self.length = length;
	}
}
/// What the next value that ends does, if anything.
class End { public Function<void()>? call = null; }
class Item {
	public i64 id;
	End end;
	public Item(i64 id, End end) {
		self.id = id;
		self.end = end;
	}
	~Item() {
		Function<void()>? call = self.end.call;
		if (call != null) {
			self.end.call = null;
			try { call(); } catch (IError error) {}
		}
	}
}
class Key implements IHashable {
	public i64 id;
	Item item;
	public Key(i64 id, End end) {
		self.id = id;
		self.item = Item(id, end);
	}
	public u64 hashCode() { return u64(self.id); }
	public bool operator ==(Key other) { return self.id == other.id; }
}
const i64 KINDS = 7;
Subject make(i64 kind, End end) {
	if (kind == 0) {
		Map<i64, Item> map = {};
		return Subject("Map", (id) => { map[id] = Item(id, end); }, (id) => {
			Item? item = map[id];
			return item != null && item.id == id;
		}, (id) => { map.remove(id); }, () => { map.clear(); }, () => map.length);
	}
	if (kind == 1) {
		Set<Key> set = Set<Key>();
		return Subject("Set", (id) => { set.add(Key(id, end)); }, (id) => set.has(Key(id, end)), (id) => { set.remove(Key(id, end)); }, () => { set.clear(); }, () => set.length);
	}
	if (kind == 2) {
		WeightedCache<i64, Item> cache = WeightedCache<i64, Item>(1000000);
		return Subject("WeightedCache", (id) => { cache.put(id, Item(id, end)); }, (id) => {
			Item? item = cache.peek(id);
			return item != null && item.id == id;
		}, (id) => { cache.remove(id); }, () => { cache.clear(); }, () => cache.length);
	}
	if (kind == 3) {
		FlatIntMap flat = FlatIntMap(8);
		return Subject("FlatIntMap", (id) => { flat[id] = id * 3; }, (id) => flat[id] == id * 3, (id) => { flat.remove(id); }, () => { flat.clear(); }, () => flat.length);
	}
	if (kind == 4) {
		HandleTable<Item> table = HandleTable<Item>();
		MemoryRange<Handle<Item>> handles = MemoryRange.allocate<Handle<Item>>(1000);
		return Subject("HandleTable", (id) => { handles[id] = table.insert(Item(id, end)); }, (id) => {
			Item? item = table[handles[id]];
			return item != null && item.id == id;
		}, (id) => { table.remove(handles[id]); }, () => { table.clear(); }, () => table.length);
	}
	if (kind == 5) {
		Vector<Item> list = [];
		return Subject("Vector", (id) => { list.push(Item(id, end)); }, (id) => {
			for item in list { if (item.id == id) { return true; } }
			return false;
		}, (id) => {
			for (i64 index = list.length - 1; index >= 0; index -= 1) { if (list[index].id == id) { list.removeAt(index); } }
		}, () => { list.clear(); }, () => list.length);
	}
	Deque<Item> deque = Deque<Item>();
	return Subject("Deque", (id) => { deque.pushBack(Item(id, end)); }, (id) => {
		for (i64 index = 0; index < deque.length; index += 1) { if (deque[index].id == id) { return true; } }
		return false;
	}, (id) => {
		// The numbers go in order, so the one to remove is at the front.
		deque.popFront();
	}, () => { deque.clear(); }, () => deque.length);
}
"""


class OutOfMemory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(prefix="btrc-test-")
        cls.addClassCleanup(folder.cleanup)
        cls.root = Path(folder.name)
        shutil.copytree(ROOT / "spec", cls.root / "spec")
        runtime = cls.root / "spec" / "targets" / "c" / "runtime.btrd"
        text = runtime.read_text()
        for old, new in (
            ("_Thread_local int64_t btrc__allocations__ = 0;",
             "_Thread_local int64_t btrc__allocations__ = 0;\\n_Thread_local int64_t btrc__fail_at__[2] = {{0}};"),
            ("\\tsize_t room__ = (sizeof({O.symbol})",
             "\\textern _Thread_local int64_t btrc__fail_at__[2];\\n"
             "\\tif (slots__ >= INT64_C(1) << 40) {{\\n\\t\\tbtrc__fail_at__[0] = slots__ & 0xFFFFF;\\n"
             "\\t\\tbtrc__fail_at__[1] = (slots__ >> 20) & 0xFFFFF;\\n\\t\\treturn NULL;\\n\\t}}\\n"
             "\\tif (btrc__fail_at__[0] > 0) {{\\n\\t\\tbtrc__fail_at__[0] = btrc__fail_at__[0] - 1;\\n"
             "\\t\\tif (btrc__fail_at__[0] == 0) {{\\n\\t\\t\\tbtrc__fail_at__[0] = btrc__fail_at__[1];\\n"
             "\\t\\t\\tbtrc__fail_at__[1] = 0;\\n\\t\\t\\treturn NULL;\\n\\t\\t}}\\n\\t}}\\n"
             "\\tsize_t room__ = (sizeof({O.symbol})"),
        ):
            assert text.count(old) == 1, old
            text = text.replace(old, new)
        runtime.write_text(text)

    def prints(self, expected: list[str], packages: str, imports: str, code: str) -> None:
        with tempfile.TemporaryDirectory(dir=self.root) as folder:
            program = Path(folder) / "Failing"
            program.mkdir()
            (program / "btrc.toml").write_text(manifest("Failing", *(f"Library.{name}" for name in ("Core", *packages.split()))))
            names = "".join(f"import Library.{name};\n" for name in imports.split())
            (program / "Main.btrc").write_text(f"{names}{FAILING}{code}")
            result = build(program, self.root / "store", jobs=2, language=self.root / "spec")
            self.assertEqual(result.diagnostics, [])
            done = subprocess.run([result.executable], capture_output=True, text=True, timeout=120)
        self.assertEqual((done.stdout.splitlines(), done.stderr, done.returncode), (expected, "", 0))

    COLLECTIONS = "Core.Collections.WeightedCache Core.Collections.FlatIntMap Core.Collections.Handle Core.Collections.HandleTable Core.Collections.Deque"

    def test_a_call_that_fails_changes_nothing(self):
        self.prints(["failed true, wrong 0"], "", self.COLLECTIONS, SUBJECTS + """
/// One call with `size` numbers in the container, and with no memory for the storage with number `at`, nor for the one
/// that is `again` after it. Returns whether the call failed.
bool isFailing(i64 kind, i64 size, bool removes, i64 at, i64 again, Vector<string> wrong) {
	Subject subject = make(kind, End());
	for (i64 id = 0; id < size; id += 1) { subject.add(id); }
	bool hasFailed = false;
	failAt(at, again);
	try {
		if (removes) { subject.remove(0); } else { subject.add(size); }
	} catch (OutOfMemory error) {
		hasFailed = true;
	}
	failAt(0);
	i64 first = removes && !hasFailed ? 1 : 0;
	i64 end = removes || hasFailed ? size : size + 1;
	bool isRight = subject.length() == end - first;
	for (i64 id = 0; id < end + 3; id += 1) { if (subject.has(id) != (id >= first && id < end)) { isRight = false; } }
	Beside beside = Beside();
	for (i64 id = end; id < 120; id += 1) { subject.add(id); }
	for (i64 id = 0; id < 120; id += 1) { if (subject.has(id) != (id >= first)) { isRight = false; } }
	if (!isRight || !beside.isClean() || subject.length() != 120 - first) {
		wrong.push(f"{subject.name} with {size}, removes {removes}, no storage {at}, {again}");
	}
	return hasFailed;
}
void main() {
	Vector<string> wrong = [];
	i64 failed = 0;
	for (i64 kind = 0; kind < KINDS; kind += 1) {
		for (i64 size = 0; size < 100; size += 1) {
			for (i64 again = 0; again < 3; again += 1) {
				i64 at = 1;
				while (isFailing(kind, size, false, at, again, wrong)) { at += 1; failed += 1; }
				at = 1;
				while (size > 0 && isFailing(kind, size, true, at, again, wrong)) { at += 1; failed += 1; }
			}
		}
	}
	if (wrong.length > 0) { Console.print(wrong[0]); }
	Console.print(f"failed {failed > 50}, wrong {wrong.length}");
}
""")

    def test_a_destructor_that_adds_while_clear_ends_the_entries(self):
        self.prints(["failed true, wrong 0"], "", self.COLLECTIONS, SUBJECTS + """
void main() {
	Vector<string> wrong = [];
	i64 failures = 0;
	Vector<i64> sizes = [1, 3, 4, 8, 9, 16, 24, 40, 100];
	for (i64 kind = 0; kind < KINDS; kind += 1) {
		for size in sizes {
			for (i64 at = 1; at < 12; at += 1) {
				End end = End();
				Subject subject = make(kind, end);
				for (i64 id = 0; id < size; id += 1) { subject.add(id); }
				MemoryRange<i64> added = MemoryRange.allocate<i64>(1);
				end.call = () => {
					failAt(at);
					try {
						for (i64 id = 200; id < 210; id += 1) {
							subject.add(id);
							added[0] += 1;
						}
					} catch (OutOfMemory error) {
						failures += 1;
					}
					failAt(0);
				};
				subject.clear();
				end.call = null;
				Beside beside = Beside();
				bool isRight = subject.length() == added[0];
				for (i64 id = 0; id < 120; id += 1) { subject.add(id); }
				for (i64 id = 0; id < 120; id += 1) { if (!subject.has(id)) { isRight = false; } }
				for (i64 id = 200; id < 210; id += 1) { if (subject.has(id) != (id < 200 + added[0])) { isRight = false; } }
				if (!isRight || !beside.isClean()) { wrong.push(f"{subject.name} with {size}, no storage {at}"); }
			}
		}
	}
	if (wrong.length > 0) { Console.print(wrong[0]); }
	Console.print(f"failed {failures > 50}, wrong {wrong.length}");
}
""")

    def test_every_evicted_entry_is_heard_of(self):
        self.prints(["failed true, wrong 0"], "", "Core.Collections.WeightedCache", """
void main() {
	i64 wrong = 0;
	i64 failures = 0;
	for (i64 weight = 1; weight <= 12; weight += 1) {
		for (i64 at = 1; at < 8; at += 1) {
			MemoryRange<i64> heard = MemoryRange.allocate<i64>(1);
			WeightedCache<i64, i64> cache = WeightedCache<i64, i64>(12, (i64 key, i64 value) => { heard[0] += 1; });
			for (i64 id = 0; id < 12; id += 1) { cache.put(id, id); }
			failAt(at);
			bool hasFailed = false;
			try {
				cache.put(100, 100, weight);
			} catch (OutOfMemory error) {
				hasFailed = true;
				failures += 1;
			}
			failAt(0);
			if (heard[0] != cache.evictions || cache.length != 12 - heard[0] + (hasFailed ? 0 : 1)) { wrong += 1; }
			if (cache.has(100) == hasFailed) { wrong += 1; }
		}
	}
	Console.print(f"failed {failures > 5}, wrong {wrong}");
}
""")

    def test_a_view_tree_that_cannot_grow(self):
        self.prints(["failed true, wrong 0"], "UI", "Core.Collections.Handle UI.ControlCatalog UI.Tree.ViewTree UI.View.View", """
void main() {
	i64 wrong = 0;
	i64 failures = 0;
	for (i64 size = 0; size < 40; size += 1) {
		for (i64 at = 1; at < 100; at += 1) {
			ViewTree tree = ViewTree(4);
			for (i64 index = 0; index < size; index += 1) { tree.createNode(ControlKind.Label, f"node {index}"); }
			bool hasFailed = false;
			failAt(at);
			try {
				tree.createNode(ControlKind.Label, "one more");
			} catch (OutOfMemory error) {
				hasFailed = true;
			}
			failAt(0);
			if (tree.nodeCount != (hasFailed ? size : size + 1) || tree.findByTag("one more").isNone != hasFailed) { wrong += 1; }
			if (!hasFailed) { break; }
			failures += 1;
			for (i64 index = size; index < 40; index += 1) { tree.createNode(ControlKind.Label, f"node {index}"); }
			// No slot is lost, so the nodes are in the first ones.
			Set<i64> slots = Set<i64>();
			for (i64 index = 0; index < 40; index += 1) {
				Handle<View> node = tree.findByTag(f"node {index}");
				i64 slot = tree.slotOf(node) || -1;
				if (slot < 0 || slot >= 40 || !slots.add(slot) || tree.tagOf(node) != f"node {index}") { wrong += 1; }
			}
		}
	}
	Console.print(f"failed {failures > 50}, wrong {wrong}");
}
""")

    def test_a_subtree_that_is_destroyed_without_memory(self):
        self.prints(["failed 0, wrong 0"], "UI", """Core.Collections.Handle Core.Reactive.State UI.Backends.DrawnUIBackend
                    UI.ControlCatalog UI.ThemeCatalog UI.Tree.ControlHost UI.Tree.ViewTree UI.View.View""", """
class Heard {
	public i64 changes = 0;
	public i64 clicks = 0;
}
/// Whether the nodes with these tags are there, in this order under their parent, and nothing else is there.
bool hasChildren(ViewTree tree, Handle<View> parent, string name, i64 count) {
	Handle<View> child = tree.firstChildOf(parent);
	for (i64 index = 0; index < count; index += 1) {
		string tag = f"{name} {index}";
		if (child.isNone || tree.findByTag(tag) != child || tree.tagOf(child) != tag) { return false; }
		child = tree.nextSiblingOf(child);
	}
	return child.isNone && tree.childCountOf(parent) == count;
}
class Views {
	public ControlHost host = ControlHost(DrawnUIBackend(320, 240, ThemeMode.Dark), 4);
	public State<i64> state = State(0);
	public Heard heard = Heard();
	public Handle<View> top = Handle();
	public Handle<View> root = Handle();
	public Handle<View> other = Handle();
	public Views(i64 size) {
		State<i64> state = self.state;
		self.top = self.host.createNode(ControlKind.Window, "top");
		self.root = self.add(self.top, "root", ControlKind.Grid);
		self.other = self.add(self.top, "other", ControlKind.Grid);
		// Every third node has the later ones below it.
		Handle<View> parent = self.root;
		Heard heard = self.heard;
		for (i64 index = 0; index < size; index += 1) {
			Handle<View> child = self.add(parent, f"child {index}", index % 3 == 0 ? ControlKind.Grid : ControlKind.Button);
			self.host.bind(child, (_live) => { heard.changes += state.value; });
			self.host.onClick(child, (Handle<View> clicked) => { heard.clicks += 1; });
			if (index % 3 == 0) { parent = child; }
			if (index < 9) { self.add(self.other, f"other {index}"); }
		}
	}
	public Handle<View> add(Handle<View> parent, string tag, ControlKind kind = ControlKind.Label) {
		Handle<View> node = self.host.createNode(kind, tag);
		self.host.appendChild(parent, node);
		return node;
	}
}
/// Destroys a subtree through its tree or its host, and shows another one in its place, which the host counts.
bool isFailing(i64 size, bool isHosted, i64 at, i64 again, Heard wrong) {
	Views views = Views(size);
	ViewTree tree = views.host.tree;
	Vector<Handle<View>> children = Vector<Handle<View>>(size);
	for (i64 index = 0; index < size; index += 1) { children.push(tree.findByTag(f"child {index}")); }
	i64 others = Math.min(size, 9);
	Handle<View> shown = tree.createNode(ControlKind.Grid, "root");
	bool hasFailed = false;
	failAt(at, again);
	try {
		if (isHosted) {
			views.host.destroySubtree(views.root);
			views.host.appendChild(views.top, shown);
		} else {
			tree.destroySubtree(views.root);
			tree.appendChild(views.top, shown);
		}
	} catch (OutOfMemory error) {
		hasFailed = true;
	}
	failAt(0);
	views.state.value = 1;
	bool isRight = views.host.bindings.runChanged() == 0 && views.heard.changes == 0 && tree.nodeCount == others + 3 && !tree.isValid(views.root);
	for child in children {
		views.host.dispatchClick(child);
		isRight = isRight && !tree.isValid(child);
	}
	for (i64 index = 0; index < 20; index += 1) { views.add(shown, f"new {index}"); }
	isRight = isRight && views.heard.clicks == 0 && tree.nodeCount == others + 23 && tree.childCountOf(views.top) == 2;
	isRight = isRight && tree.findByTag("root") == shown && views.host.viewRebuilds == (isHosted ? 1 : 0);
	isRight = isRight && hasChildren(tree, views.other, "other", others) && hasChildren(tree, shown, "new", 20);
	if (!isRight) { wrong.changes += 1; }
	return hasFailed;
}
void main() {
	Heard wrong = Heard();
	i64 failures = 0;
	for (i64 size = 0; size < 40; size += 1) {
		for (i64 again = 0; again < 3; again += 1) {
			if (isFailing(size, false, 1, again, wrong)) { failures += 1; }
			if (isFailing(size, true, 1, again, wrong)) { failures += 1; }
		}
	}
	Console.print(f"failed {failures}, wrong {wrong.changes}");
}
""")

    def test_a_history_that_has_no_room(self):
        self.prints(["failed true, wrong 0"], "Commands", "Commands.{Command,Commands} Core.Data.JSON", """
class Value { public i64 now = 0; }
/// Commands of which "edit" can be undone.
Commands editing(Value value) {
	Commands commands = Commands();
	commands.register(Command("edit"), (args) => {
		args.commands.record(() => { value.now -= 1; }, () => { value.now += 1; });
		value.now += 1;
		return JSONValue.Null;
	});
	return commands;
}
/// One call for a history with `size` steps, of which `undone` are undone.
bool isFailing(i64 call, i64 size, i64 undone, i64 at, i64 again, Value wrong) {
	Value value = Value();
	Commands commands = editing(value);
	for (i64 index = 0; index < size; index += 1) { commands.execute("edit"); }
	for (i64 index = 0; index < undone; index += 1) { commands.undo(); }
	i64 before = value.now;
	bool hasFailed = false;
	failAt(at, again);
	try {
		if (call == 0) { commands.execute("edit"); }
		if (call == 1) { commands.transaction("many", () => { for (i64 index = 0; index < size; index += 1) { commands.execute("edit"); } }); }
		if (call == 2) { commands.undo(); }
		if (call == 3) { commands.redo(); }
	} catch (OutOfMemory error) {
		hasFailed = true;
	}
	failAt(0);
	i64 steps = size - undone;
	bool isRight = !commands.isRunning;
	if (hasFailed || (call == 2 && steps == 0) || (call == 3 && undone == 0) || (call == 1 && size == 0)) {
		isRight = isRight && value.now == before && commands.undoCount == steps && commands.redoCount == undone;
	} else if (call < 2) {
		isRight = isRight && value.now == before + (call == 0 ? 1 : size) && commands.undoCount == steps + 1 && commands.redoCount == 0;
	} else {
		i64 more = call == 2 ? -1 : 1;
		isRight = isRight && value.now == before + more && commands.undoCount == steps + more && commands.redoCount == undone - more;
	}
	while (commands.redo()) {}
	while (commands.undo()) {}
	wrong.now += isRight && value.now == 0 ? 0 : 1;
	return hasFailed;
}
void main() {
	Value wrong = Value();
	i64 failures = 0;
	for (i64 call = 0; call < 4; call += 1) {
		for (i64 size = 0; size < 36; size += 1) {
			for (i64 undone = 0; undone <= size; undone += 1) {
				for (i64 again = 0; again < 3; again += 1) {
					i64 at = 1;
					while (isFailing(call, size, undone, at, again, wrong)) { at += 1; failures += 1; }
				}
			}
		}
	}
	Console.print(f"failed {failures > 50}, wrong {wrong.now}");
}
""")

    def test_a_tile_that_has_no_room(self):
        # The slots need no memory, but the encoder that the upload is recorded in may: then the tile isn't there.
        self.prints(["failed true, wrong 0"], "GPU System", "GPU.CommandEncoder GPU.Device GPU.Format GPU.Tile GPU.TileStore", """
import Library.Core.Concurrency.JobQueue;
class Count { public i64 count = 0; }
/// A store with an encoder for its uploads.
class Tiles {
	public TileStore store;
	public GPUCommandEncoder encoder;
	public Tiles(GPUDevice device, i64 slots, JobGroup jobs) {
		self.store = TileStore(device, 4, 4, GPUFormat.R8Unorm, i32(slots), 1 << 20, jobs);
		self.encoder = device.createCommandEncoder();
	}
	public bool put(i64 index, TileLODState lod, MemoryRange<u8> pixels) {
		return self.store.put(self.encoder, TileKey(1, i32(index), 0), lod, pixels);
	}
	~Tiles() { self.store.close(); }
}
/// Whether every tile in the store is in a slot of its own, and no other slot is taken.
bool isWhole(TileStore store, i64 tiles) {
	Set<i64> used = Set<i64>();
	i64 found = 0;
	for (i64 index = 0; index < tiles; index += 1) {
		TileEntry? entry = store.tile(TileKey(1, i32(index), 0));
		if (entry == null) { continue; }
		found += 1;
		if (!used.add(i64(entry.layer) * 3 + i64(entry.mipLevel)) || entry.key.x != i32(index)) { return false; }
	}
	return found == store.residentCount;
}
/// One tile more for a store with `size` of them, or more detail of the last one that `isThere`.
bool isFailing(GPUDevice device, JobGroup jobs, i64 slots, i64 size, bool isThere, i64 at, i64 again, Count wrong) {
	Tiles tiles = Tiles(device, slots, jobs);
	TileStore store = tiles.store;
	MemoryRange<u8> low = MemoryRange.allocate<u8>(1);
	MemoryRange<u8> middle = MemoryRange.allocate<u8>(4);
	MemoryRange<u8> full = MemoryRange.allocate<u8>(16);
	for (i64 index = 0; index < size; index += 1) {
		store.beginView();
		tiles.put(index, TileLODState.LowRes, low);
	}
	i64 next = isThere ? size - 1 : size;
	store.beginView();
	bool hasFailed = false;
	failAt(at, again);
	try {
		tiles.put(next, TileLODState.MidRes, middle);
	} catch (OutOfMemory error) {
		hasFailed = true;
	}
	failAt(0);
	bool isRight = isWhole(store, size + 1) && (store.lodOf(TileKey(1, i32(next), 0)) == TileLODState.MidRes) != hasFailed;
	for (i64 index = size; index < size + 4; index += 1) {
		store.beginView();
		tiles.put(index, TileLODState.FullRes, full);
		isRight = isRight && isWhole(store, size + 4) && store.lodOf(TileKey(1, i32(index), 0)) == TileLODState.FullRes;
	}
	wrong.count += isRight ? 0 : 1;
	return hasFailed;
}
void main() {
	Count wrong = Count();
	i64 failures = 0;
	JobGroup jobs = JobGroup(1, 1);
	GPUDevice device = GPUDevice.createSoftware(); try {
	for (i64 slots = 1; slots < 20; slots += 1) {
		for (i64 size = 0; size < 24; size += 1) {
			for (i64 again = 0; again < 3; again += 1) {
				i64 at = 1;
				while (isFailing(device, jobs, slots, size, false, at, again, wrong)) { at += 1; failures += 1; }
				at = 1;
				while (size > 0 && isFailing(device, jobs, slots, size, true, at, again, wrong)) { at += 1; failures += 1; }
			}
		}
	}
	} finally { device.close(); }
	Console.print(f"failed {failures > 0}, wrong {wrong.count}");
}
""")

    MENU_CHANGES = """
void main() {
	Count wrong = Count();
	bool failedEach = true;
	for (i64 size = 0; size < 3; size += 1) {
		for (i64 again = 0; again < 2; again += 1) {
			i64 at = 1;
			while (isFailing(size, at, again, wrong)) { at += 1; }
			failedEach = failedEach && at > 1;
		}
	}
	Console.print(f"failed {failedEach}, wrong {wrong.count}");
}
"""

    @(live_session if sys.platform == "darwin" else lambda test: test)
    def test_a_menu_that_has_no_room(self):
        self.prints(["failed true, wrong 0"], "Commands UI", "Commands.Command Commands.Commands UI.Services.Menu", """
class Count { public i64 count = 0; }
class Holder {
	public Commands commands;
	public Vector<string> chosen = [];
	public Menu menu;
	public Holder(i64 size) {
		Commands commands = Commands();
		self.commands = commands;
		self.menu = Menu("File", [], commands);
		self.menu.setCommands(self.of("old", size));
	}
	~Holder() { self.menu.close(); }
	/// Two commands in each of `size` sections.
	public Vector<Command> of(string name, i64 size) {
		Vector<string> chosen = self.chosen;
		Vector<Command> made = [];
		for (i64 index = 0; index < size; index += 1) {
			for kind in ["item", "other"] {
				string id = f"{name} {kind} {index}";
				made.push(self.commands.action(id, "Item", () => { chosen.push(id); }, kind == "item" ? "Cmd+K" : "", section = f"{index}"));
			}
		}
		return made;
	}
	/// Whether the menu has the commands of `of(name, size)` and no others, and the lines between their sections.
	public bool has(string name, i64 size) {
		bool isRight = self.menu.itemCount == Math.max(0, size * 3 - 1);
		for (i64 row = 0; row < self.menu.itemCount; row += 1) {
			isRight = isRight && self.menu.isSeparatorAt(row) == (row % 3 == 2);
		}
		for other in ["old", "new"] {
			for (i64 index = 0; index < 4; index += 1) {
				for kind in ["item", "other"] {
					string id = f"{other} {kind} {index}";
					self.chosen.clear();
					bool isThere = self.menu.triggerItem(id);
					isRight = isRight && isThere == (other == name && index < size)
						&& (isThere ? self.chosen.length == 1 && self.chosen[0] == id : self.chosen.isEmpty);
				}
			}
		}
		return isRight;
	}
}
bool isFailing(i64 size, i64 at, i64 again, Count wrong) {
	Holder holder = Holder(size);
	Vector<Command> commands = holder.of("new", size + 1);
	bool hasFailed = false;
	failAt(at, again);
	try {
		holder.menu.setCommands(commands);
	} catch (OutOfMemory error) {
		hasFailed = true;
	}
	failAt(0);
	bool isRight = hasFailed ? holder.has("old", size) : holder.has("new", size + 1);
	holder.menu.setCommands(commands);
	isRight = isRight && holder.has("new", size + 1);
	holder.menu.setCommands([]);
	isRight = isRight && holder.has("new", 0);
	holder.menu.close();
	wrong.count += isRight && holder.menu.isClosed ? 0 : 1;
	return hasFailed;
}
""" + self.MENU_CHANGES)

    @(live_session if sys.platform == "darwin" else lambda test: test)
    def test_a_menu_bar_that_has_no_room(self):
        self.prints(["failed true, wrong 0"], "Commands UI", "Commands.Commands UI.Services.Menu", """
class Count { public i64 count = 0; }
class Holder {
	public Commands commands;
	public Vector<string> chosen = [];
	public MenuBar bar;
	public Holder(i64 size) {
		Commands commands = Commands();
		self.commands = commands;
		self.bar = MenuBar(commands);
		for (i64 index = 0; index < size; index += 1) { self.add(index); }
		self.bar.update();
	}
	~Holder() { self.bar.close(); }
	/// Adds a menu with a command in it, and one in a menu in it.
	public void add(i64 index, bool onBar = true) {
		Vector<string> chosen = self.chosen;
		for path in [f"Menu {index}", f"Menu {index}/More"] {
			self.commands.action(path, "Item", () => { chosen.push(path); }, "Cmd+K", onBar ? path : "");
		}
	}
	/// Keep both commands enabled off the bar until the last check. A stale submenu could still run one.
	public void take(i64 index, bool keepEnabled = true) {
		for path in [f"Menu {index}", f"Menu {index}/More"] { self.commands.unregister(path); }
		if (keepEnabled) { self.add(index, false); }
	}
	/// Only the menus from `first` up to `end` and their children should respond.
	public bool has(i64 first, i64 end) {
		bool isRight = self.bar.menuCount == end - first;
		for (i64 index = 0; index < end; index += 1) {
			for path in [f"Menu {index}", f"Menu {index}/More"] {
				self.chosen.clear();
				bool ran = self.bar.triggerItem(path);
				isRight = isRight && self.commands.isEnabled(path) && ran == (index >= first)
					&& (ran ? self.chosen.length == 1 && self.chosen[0] == path : self.chosen.isEmpty);
			}
		}
		return isRight;
	}
}
bool isFailing(i64 size, i64 at, i64 again, Count wrong) {
	Holder holder = Holder(size);
	holder.add(size);
	bool hasFailed = false;
	failAt(at, again);
	try {
		holder.bar.update();
	} catch (OutOfMemory error) {
		hasFailed = true;
	}
	failAt(0);
	bool isRight = holder.bar.menuCount == (hasFailed ? size : size + 1);
	holder.bar.update();
	isRight = isRight && holder.has(0, size + 1);
	// The first menu goes and another one comes, then all go.
	holder.take(0);
	holder.add(size + 1);
	holder.bar.update();
	isRight = isRight && holder.has(1, size + 2);
	for (i64 index = 1; index < size + 2; index += 1) { holder.take(index); }
	holder.bar.update();
	isRight = isRight && holder.has(size + 2, size + 2);
	for (i64 index = 0; index < size + 2; index += 1) { holder.take(index, false); }
	holder.bar.update();
	isRight = isRight && holder.bar.menuCount == 0 && !holder.bar.triggerItem(f"Menu {size + 1}") && !holder.bar.triggerItem(f"Menu {size + 1}/More");
	holder.bar.close();
	wrong.count += isRight && holder.bar.isClosed ? 0 : 1;
	return hasFailed;
}
""" + self.MENU_CHANGES)

    INPUT_CHANGES = """
void main() {
	Count wrong = Count();
	bool failedEach = true;
	for (i64 again = 0; again < 3; again += 1) {
		// Registering an action can use spare room. Each pass must also run out of room.
		bool failed = false;
		for (i64 size = 0; size < 40; size += 1) {
			i64 at = 1;
			while (isFailing(size, at, again, wrong)) { at += 1; failed = true; }
		}
		failedEach = failedEach && failed;
	}
	Console.print(f"failed {failedEach}, wrong {wrong.count}");
}
"""

    def test_an_input_map_that_has_no_room(self):
        self.prints(["failed true, wrong 0"], "Game", "Game.InputMap", """
class Count { public i64 count = 0; }
bool isFailing(i64 size, i64 at, i64 again, Count wrong) {
	InputMap input = InputMap(8);
	for (i64 action = 0; action < size; action += 1) { input.registerAction(u32(action)); }
	bool hasFailed = false;
	failAt(at, again);
	try {
		input.registerAction(u32(size));
	} catch (OutOfMemory error) {
		hasFailed = true;
	}
	failAt(0);
	bool isRight = input.actionCount == size + (hasFailed ? 0 : 1) && input.hasAction(u32(size)) != hasFailed;
	input.registerAction(u32(size));
	// Each action has a state of its own.
	input.setPointerButton(PointerButton.Left, true);
	input.bindPointerButton(u32(size), PointerButton.Left);
	input.tick(0.01);
	for (i64 action = 0; action <= size; action += 1) { isRight = isRight && input.isPressed(u32(action)) == (action == size); }
	wrong.count += isRight && input.actionCount == size + 1 ? 0 : 1;
	return hasFailed;
}
""" + self.INPUT_CHANGES)

    def test_a_binding_that_has_no_room(self):
        self.prints(["failed true, wrong 0"], "Game", "Game.InputMap", """
class Count { public i64 count = 0; }
/// Binds a new action, after `size` others that have a binding each.
bool isFailing(i64 size, i64 at, i64 again, Count wrong) {
	InputMap input = InputMap(8);
	for (i64 action = 0; action < size; action += 1) { input.bindPointerButton(u32(action), PointerButton.Right); }
	bool hasFailed = false;
	failAt(at, again);
	try {
		input.bindPointerButton(u32(size), PointerButton.Left);
	} catch (OutOfMemory error) {
		hasFailed = true;
	}
	failAt(0);
	input.setPointerButton(PointerButton.Left, true);
	input.tick(0.01);
	// The action is there with its binding, or not at all.
	bool isRight = input.hasAction(u32(size)) != hasFailed && input.actionCount == size + (hasFailed ? 0 : 1);
	if (!hasFailed) { isRight = isRight && input.isPressed(u32(size)); }
	// Each of the others has a state of its own, and follows its own button.
	for (i64 action = 0; action < size; action += 1) { isRight = isRight && !input.isPressed(u32(action)); }
	input.setPointerButton(PointerButton.Right, true);
	input.tick(0.01);
	for (i64 action = 0; action < size; action += 1) { isRight = isRight && input.isPressed(u32(action)); }
	wrong.count += isRight ? 0 : 1;
	return hasFailed;
}
""" + self.INPUT_CHANGES)

    def test_views_that_have_no_room(self):
        self.prints(["failed true, wrong 0"], "Geometry UI", VIEW_IMPORTS, VIEWS + """
class Count { public i64 count = 0; }
void check(Count wrong, string name, string what) {
	if (!what.isEmpty) {
		wrong.count += 1;
		Console.print(f"{name}: {what}");
	}
}
/// Makes a view, and leaves nothing behind when that fails.
bool isFailingToMake(i64 kind, i64 at, i64 again, Count wrong) {
	ControlHost host = ControlHost(DrawnUIBackend(320, 240, ThemeMode.Dark), 4);
	Handle<View> root = host.createNode(ControlKind.Window, "root");
	try {
		Shown shown = makeView(host, root, kind, () => failAt(at, again), () => failAt(0));
		shown.set(40);
		check(wrong, f"made {kind}", shown.incomplete());
		return false;
	} catch (OutOfMemory error) {
		check(wrong, f"view {kind}, storage {at}", host.tree.nodeCount == 1 ? "" : f"{host.tree.nodeCount - 1} nodes left");
	}
	return true;
}
/// Gives a view its first items, or others.
bool isFailingToSet(i64 kind, bool isFirst, i64 at, i64 again, Count wrong) {
	ControlHost host = ControlHost(DrawnUIBackend(320, 240, ThemeMode.Dark), 4);
	Shown shown = makeView(host, host.createNode(ControlKind.Window, "root"), kind, () => {}, () => {});
	if (!isFirst) { shown.set(40); }
	Function<void()> call = shown.prepare(45);
	bool hasFailed = false;
	failAt(at, again);
	try {
		call();
		shown.show();
	} catch (OutOfMemory error) { hasFailed = true; }
	failAt(0);
	string name = f"view {kind}, first {isFirst}, storage {at}";
	// What failed is shown together with the next change of anything.
	if (hasFailed) { shown.showAgain(); }
	check(wrong, name, isFirst && hasFailed ? shown.wrong() : shown.incomplete());
	shown.set(45);
	check(wrong, f"{name}, then", shown.incomplete());
	return hasFailed;
}
void main() {
	Count wrong = Count();
	bool failedEach = true;
	for (i64 kind = 0; kind < VIEW_KINDS; kind += 1) {
		for (i64 again = 0; again < 2; again += 1) {
			i64 at = 1;
			string step = "mount";
			try {
				while (isFailingToMake(kind, at, again, wrong)) { at += 1; }
				failedEach = failedEach && at > 1;
				for isFirst in [false, true] {
					step = isFirst ? "first items" : "replace items";
					at = 1;
					while (isFailingToSet(kind, isFirst, at, again, wrong)) { at += 1; }
					// The first items need slots. Replacements can reuse them.
					if (isFirst) { failedEach = failedEach && at > 1; }
				}
			} catch (OutOfMemory error) {
				failAt(0);
				Console.print(f"unexpected failure during {step}, view {kind}, storage {at}, again {again}");
				throw error;
			}
		}
	}
	Console.print(f"failed {failedEach}, wrong {wrong.count}");
}
""")

    def test_views_that_are_scrolled_and_have_no_room(self):
        self.prints(["failed true, wrong 0"], "Geometry UI", VIEW_IMPORTS, VIEWS + """
class Count { public i64 count = 0; }
/// Shows the items for the first time, or after a scroll, a change of what they show, or both.
bool isFailing(i64 kind, i64 what, i64 at, i64 again, Count wrong) {
	ControlHost host = ControlHost(DrawnUIBackend(320, 240, ThemeMode.Dark), 64);
	Shown shown = makeView(host, host.createNode(ControlKind.Window, "root"), kind, () => {}, () => {});
	// A log gets one more entry each time, so it needs some before it can be scrolled.
	for (i64 i = 0; what > 0 && i < (kind == 4 ? 10 : 1); i += 1) { shown.set(60); }
	Function<void()> items = what == 0 || what > 1 ? shown.prepare(55) : () => {};
	bool hasFailed = false;
	failAt(at, again);
	try {
		if ((what & 1) != 0) { shown.scrollTo(5); }
		items();
		shown.show();
	} catch (OutOfMemory error) {
		hasFailed = true;
	}
	failAt(0);
	if (hasFailed) { shown.showAgain(); }
	string now = what == 0 && hasFailed ? shown.wrong() : shown.incomplete();
	shown.set(55);
	string then = shown.incomplete();
	if (!now.isEmpty || !then.isEmpty) {
		wrong.count += 1;
		Console.print(f"view {kind}, change {what}, storage {at}: {now}, then {then}");
	}
	return hasFailed;
}
void main() {
	Count wrong = Count();
	bool failedEach = true;
	for (i64 again = 0; again < 3; again += 1) {
		for (i64 kind = 0; kind < VIEW_KINDS; kind += 1) {
			for (i64 what = 0; what < 4; what += 1) {
				i64 at = 1;
				while (isFailing(kind, what, at, again, wrong)) { at += 1; }
				if (what == 0) { failedEach = failedEach && at > 1; }
			}
		}
	}
	Console.print(f"failed {failedEach}, wrong {wrong.count}");
}
""")

    def test_draws_that_have_no_room(self):
        """The lists of vertices and triangles of the software device grow together, or the next draw writes behind one of them."""
        self.prints(["failed true, wrong 0"], "GPU", """GPU.CommandEncoder GPU.Device GPU.Format GPU.PipelineDesc GPU.RenderPassDesc GPU.Settings
GPU.ShaderModule GPU.SoftwareBackend GPU.SoftwareRaster""", """
const i32 SIZE = 16;
/// A device that draws each triangle into a pixel of its own, for as many rows as there are.
class Drawing {
	public GPUDevice device;
	public Drawing() {
		SoftwareBackend software = SoftwareBackend();
		software.registerVertexShader("corner", (input, out) => {
			i32 pixel = input.vertexId / 3;
			i32 corner = input.vertexId % 3;
			f32 x = f32(pixel % SIZE) + (corner == 1 ? 1.5 : 0.0);
			f32 y = f32(pixel / SIZE) + (corner == 2 ? 1.5 : 0.0);
			out.position = f32x4(x / f32(SIZE) * 2.0 - 1.0, 1.0 - y / f32(SIZE) * 2.0, 0.5, 1.0);
			out.setVarying(0, f32x4(f32(pixel % 7 + 1) / 8.0, f32(pixel % 5 + 1) / 8.0, 1.0, 1.0));
		});
		software.registerPixelShader("shown", (input) => { input.emit(input.varying(0)); });
		self.device = GPUDevice.create(software, GPULimits());
	}
	/// The picture, or nothing if there was no memory for the storage `failing` of the draw.
	public MemoryRange<u8>? draw(i64 failing = 0, i64 again = 0) {
		ColorTargetState color = ColorTargetState();
		GPURenderPipeline pipeline = self.device.createRenderPipeline(RenderPipelineDesc(ShaderModule.fromSoftware("corner", GPUShaderStage.Vertex), ShaderModule.fromSoftware("shown", GPUShaderStage.Pixel), colorTargets = [color])); try {
		GPUTexture target = self.device.createTexture(SIZE, SIZE, color.format, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC); try {
			GPUCommandEncoder encoder = self.device.createCommandEncoder();
			encoder.beginRenderPassWithDesc(RenderPassDesc([ColorAttachmentDesc(target.id, clearColor = f64x4(0.0, 0.0, 0.0, 0.0))]));
			encoder.setRenderPipeline(pipeline.id);
			encoder.draw(SIZE * SIZE * 3);
			encoder.endRenderPass();
			GPUCommandBuffer commands = encoder.finish();
			failAt(failing, again);
			try {
				self.device.queue.submit(commands);
			} catch (OutOfMemory error) {
				return null;
			} finally { failAt(0); }
			return target.readMipBytes(0);
		} finally { target.close(); } } finally { pipeline.close(); }
	}
}
void main() {
	Drawing first = Drawing();
	MemoryRange<u8>? right = first.draw();
	first.device.close();
	// No byte of a pixel is 0, and those between two rows are.
	i64 shown = 0;
	if (right != null) { for value in right { shown += value != 0 ? 1 : 0; } }
	i64 failed = 0;
	i64 wrong = shown == i64(SIZE * SIZE * 4) ? 0 : 1;
	for (i64 again = 0; again < 3; again += 1) {
		bool hasFailed = true;
		for (i64 at = 1; hasFailed; at += 1) {
			Drawing next = Drawing();
			hasFailed = next.draw(at, again) == null;
			failed += hasFailed ? 1 : 0;
			wrong += next.draw() == right ? 0 : 1;
			next.device.close();
		}
	}
	Console.print(f"failed {failed > 10}, wrong {wrong}");
}
""")

    def test_new_textures_that_have_no_room_for_zeros(self):
        """A texture stays new until its zeros are there, so the same commands work once there is memory again."""
        self.prints(["failed true, wrong 0"], "GPU", "GPU.CommandEncoder GPU.Device GPU.Format", """
const i32 SIZE = 16;
/// Copies both layers of a new texture into a buffer. There is no memory for the storage `failing` of that. Then there is, and
/// the same texture is copied, or another one if there was none.
bool isFailing(GPUDevice device, i64 failing, i64 again) {
	GPUBuffer bytes = device.createBuffer(SIZE * SIZE * 4, BUFFER_USAGE_COPY_DST); try {
		failAt(failing, again);
		try {
			GPUTexture made = twoLayers(device); try {
				return failsToCopy(device, made, bytes);
			} finally { made.close(); }
		} catch (OutOfMemory error) {
			failAt(0);
			GPUTexture made = twoLayers(device); try {
				copyOut(device, made, bytes);
			} finally { made.close(); }
			return true;
		}
	} finally { bytes.close(); }
}
bool failsToCopy(GPUDevice device, GPUTexture from, GPUBuffer to) {
	try {
		copyOut(device, from, to);
		failAt(0);
		return false;
	} catch (OutOfMemory error) {
		failAt(0);
		copyOut(device, from, to);
		return true;
	}
}
GPUTexture twoLayers(GPUDevice device) {
	return device.createTexture(SIZE, SIZE, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_COPY_SRC, arrayLayers = 2);
}
void copyOut(GPUDevice device, GPUTexture from, GPUBuffer to) {
	GPUCommandEncoder encoder = device.createCommandEncoder();
	encoder.copyTextureToBuffer(TextureRegion(from.id, 0, 0, SIZE, SIZE), BufferRows(to.id, 0, SIZE * 4));
	encoder.copyTextureToBuffer(TextureRegion(from.id, 0, 0, SIZE, SIZE, layer = 1), BufferRows(to.id, 0, SIZE * 4));
	device.queue.submit(encoder.finish());
}
void main() {
	i64 failed = 0;
	i64 wrong = 0;
	for (i64 again = 0; again < 3; again += 1) {
		bool hasFailed = true;
		for (i64 at = 1; hasFailed; at += 1) {
			GPUDevice device = GPUDevice.createSoftware(); try {
				hasFailed = isFailing(device, at, again);
				failed += hasFailed ? 1 : 0;
				// Two copies of zeros, one for each layer, and the two of the program.
				wrong += device.executed.copies == 4 ? 0 : 1;
				// Another texture beside it is new too.
				isFailing(device, 0, 0);
				wrong += device.executed.copies == 8 ? 0 : 1;
			} finally { device.close(); }
		}
	}
	Console.print(f"failed {failed > 10}, wrong {wrong}");
}
""")

    def test_a_script_that_has_no_room_for_a_call(self):
        """A call that finds no memory for its frame says so, and the script and the engine go on as if there were no such call."""
        self.prints(["failed true, caught true, wrong 0"], "Scripting", "Scripting.Engine Scripting.Permissions Scripting.Value", """
const string FUNCTIONS = "fn dive(n) { let a = n; let b = a + 1; if (n == 0) { return 0; } return dive(n - 1) + b - a; } fn careful(n) { let before = n + 1; let r = guarded(n); return [r, dive(n), before]; }";
void main() {
	i64 failed = 0;
	i64 caught = 0;
	i64 wrong = 0;
	for careful in [false, true] {
		string name = careful ? "careful" : "dive";
		string expected = careful ? "[50, 50, 51]" : "50";
		for (i64 again = 0; again < 3; again += 1) {
			bool hasFailed = true;
			for (i64 at = 1; hasFailed; at += 1) {
				hasFailed = false;
				ScriptPermissions permissions = ScriptPermissions();
				permissions.grant("guarded");
				ScriptEngine engine = ScriptEngine(permissions);
				// The script around this call goes on, whatever happens in it.
				engine.registerHostFunction("guarded", (arguments) => {
					try { return engine.call("dive", arguments); } catch (OutOfMemory error) { return ScriptValue.ofInt(-2); }
				});
				engine.eval(FUNCTIONS);
				Vector<ScriptValue> depth = [ScriptValue.ofInt(50)];
				failAt(at, again);
				ScriptValue? value = null;
				try { value = engine.call(name, depth); } catch (OutOfMemory error) { hasFailed = true; }
				failAt(0);
				string got = value?.toString() || "";
				if (got == "[-2, 50, 51]") { hasFailed = true; caught += 1; }
				else if (!hasFailed && got != expected) { wrong += 1; Console.print(f"{name} {at} {again}: {got}"); }
				failed += hasFailed ? 1 : 0;
				// Both functions run right afterwards, on the frames that are there now.
				if (engine.call(name, depth).toString() != expected || engine.call("dive", depth).toString() != "50") { wrong += 1; }
			}
		}
	}
	Console.print(f"failed {failed > 10}, caught {caught > 0}, wrong {wrong}");
}
""")


if __name__ == "__main__":
    unittest.main()
