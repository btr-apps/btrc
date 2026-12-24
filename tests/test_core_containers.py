"""The containers of `Library.Core` when an element's destructor uses the container that is letting it go.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_core_containers
"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402

# `end` runs when the last reference to the item goes, with the item's number. A `@realtime` method leaves the
# destructor of a candidate for the cycle collector to its next collection. After a collection nothing is a candidate.
ITEM = """
class Item {
	public i64 id;
	Function<void(i64)>? end;
	public Item? other = null;
	public static i64 failed = 0;
	public Item(i64 id, Function<void(i64)>? end = null) {
		self.id = id;
		self.end = end;
	}
	public ~Item() {
		try {
			Function<void(i64)>? end = self.end;
			if (end != null) {
				end(self.id);
			}
		} catch (IError error) {
			Item.failed += 1;
		}
	}
}
string ids(IIterable<Item> items) {
	StringBuilder out = StringBuilder();
	for item in items {
		out.append(f"{item.id} ");
	}
	return out.toString();
}
i64 idOf(Item? item) {
	return item == null ? 0 : item.id;
}
void main() {
	run();
	Runtime.collectCycles();
	Console.print(f"errors in destructors: {Item.failed}");
}
"""


class Containers(unittest.TestCase):
    def prints(self, expected: list[str], imports: str, code: str) -> None:
        """Compares the lines that `run` in `code` prints, with `Item`, `ids` and `idOf` at hand."""
        with tempfile.TemporaryDirectory() as folder:
            package = Path(folder) / "Lists"
            package.mkdir()
            (package / "package.btrd").write_text("package Lists;\ndependency Library.Core;\n")
            names = "".join(f"import Library.Core.{name};\n" for name in imports.split())
            (package / "Main.btrc").write_text(f"{names}{ITEM}{code}")
            result = build(package, Path(folder) / "store", jobs=2)
            self.assertEqual(result.diagnostics, [])
            done = subprocess.run([result.executable], capture_output=True, text=True, timeout=60)
        self.assertEqual((done.stdout.splitlines(), done.stderr, done.returncode), ([*expected, "errors in destructors: 0"], "", 0))


class WhatADestructorSees(Containers):
    """The container is as the call leaves it before the first destructor runs."""

    def test_vector(self):
        self.prints(["1: ", "2: ", "3: ", "cleared 0", "3: 1 ", "resized 1", "1: 7 ", "set",
                     "7: 8 9 ", "removed", "8: 9 ", "swapped", "9: ", "popped"], "", """
void run() {
	Vector<Item> list = [];
	Function<void(i64)> see = (id) => { Console.print(f"{id}: {ids(list)}"); };
	for (i64 id = 1; id <= 3; id += 1) { list.push(Item(id, see)); }
	list.clear();
	Console.print(f"cleared {list.length}");
	list.push(Item(1, see));
	list.push(Item(3, see));
	list.resize(1, Item(0));
	Console.print(f"resized {list.length}");
	list[0] = Item(7, see);
	Console.print("set");
	list.push(Item(8, see));
	list.push(Item(9, see));
	list.removeAt(0);
	Console.print("removed");
	list.swapRemove(0);
	Console.print("swapped");
	list.pop();
	Console.print("popped");
}
""")

    def test_map(self):
        self.prints(["1: 1 false 5", "set", "5: 1 true 0", "removed", "2: 0 false 0", "3: 0 false 0", "cleared 0"],
                    "", """
void run() {
	Map<string, Item> map = Map<string, Item>();
	Function<void(i64)> see = (id) => {
		string first = f"{idOf(map["a"])}";
		Console.print(f"{id}: {map.length} {map.has("b")} {first}");
	};
	map["a"] = Item(1, see);
	map["a"] = Item(5, see);
	Console.print("set");
	map["b"] = Item(2, see);
	map.remove("a");
	Console.print("removed");
	map["c"] = Item(3, see);
	map.clear();
	Console.print(f"cleared {map.length}");
}
""")

    def test_deque(self):
        self.prints(["1: 2 3 4 ", "front", "4: 2 3 ", "back", "2: 6 3 ", "set", "6: ", "3: ", "cleared 0"],
                    "Collections.Deque", """
void run() {
	Deque<Item> deque = Deque<Item>();
	Function<void(i64)> see = (id) => { Console.print(f"{id}: {ids(deque)}"); };
	for (i64 id = 1; id <= 4; id += 1) { deque.pushBack(Item(id, see)); }
	deque.popFront();
	Console.print("front");
	deque.popBack();
	Console.print("back");
	deque[0] = Item(6, see);
	Console.print("set");
	deque.clear();
	Console.print(f"cleared {deque.length}");
}
""")

    def test_heap(self):
        self.prints(["1: 2", "popped", "2: 0", "3: 0", "cleared 0"], "Collections.Heap", """
void run() {
	Heap<Item> heap = Heap<Item>((a, b) => a.id - b.id);
	Function<void(i64)> see = (id) => { Console.print(f"{id}: {heap.length}"); };
	heap.push(Item(3, see));
	heap.push(Item(1, see));
	heap.push(Item(2, see));
	heap.pop();
	Console.print("popped");
	heap.clear();
	Console.print(f"cleared {heap.length}");
}
""")

    def test_interval_index(self):
        self.prints(["2", "1: 0 0", "2: 1 0", "cleared 2: 10 20 "], "Collections.IntervalIndex", """
void run() {
	IntervalIndex<Item> index = IntervalIndex<Item>();
	Function<void(i64)> see = (id) => {
		Console.print(f"{id}: {index.length} {index.queryPoint(5).length}");
		index.insert(20, 30, Item(id * 10));
	};
	index.insert(0, 10, Item(1, see));
	index.insert(0, 10, Item(2, see));
	Console.print(index.queryPoint(5).length);
	index.clear();
	Console.print(f"cleared {index.length}: {ids(index.queryPoint(25))}");
}
""")

    def test_ring_window(self):
        self.prints(["1: 2 3 (3)", "pushed", "2: (0)", "3: (0)", "cleared 0"], "Pools.RingWindow", """
void run() {
	RingWindow<Item> window = RingWindow<Item>(2);
	Function<void(i64)> see = (id) => { Console.print(f"{id}: {ids(window)}({window.totalPushed})"); };
	for (i64 id = 1; id <= 3; id += 1) {
		Runtime.collectCycles();
		window.push(Item(id, see));
	}
	Console.print("pushed");
	Runtime.collectCycles();
	window.clear();
	Console.print(f"cleared {window.length}");
}
""")

    def test_handle_table(self):
        self.prints(["1: 3 true", "set", "4: 2 false", "removed", "2: 0 false", "3: 0 false", "cleared 0"],
                    "Collections.HandleTable", """
void run() {
	HandleTable<Item> table = HandleTable<Item>();
	Box first = Box();
	Function<void(i64)> see = (id) => { Console.print(f"{id}: {table.length} {table.isValid(first.handle)}"); };
	first.handle = table.insert(Item(1, see));
	table.insert(Item(2, see));
	table.insert(Item(3, see));
	table.set(first.handle, Item(4, see));
	Console.print("set");
	table.remove(first.handle);
	Console.print("removed");
	table.clear();
	Console.print(f"cleared {table.length}");
}
class Box { public u64 handle = 0; }
""")

    def test_slab_pool(self):
        self.prints(["1: 3 true", "set", "4: 2 false", "released", "2: 0 false", "3: 0 false", "cleared 0"],
                    "Pools.SlabPool", """
void run() {
	SlabPool<Item> pool = SlabPool<Item>(4);
	Function<void(i64)> see = (id) => { Console.print(f"{id}: {pool.length} {pool.isOccupied(0)}"); };
	for (i64 id = 1; id <= 3; id += 1) { pool.acquire(Item(id, see)); }
	Runtime.collectCycles();
	pool.set(0, Item(4, see));
	Console.print("set");
	pool.release(0);
	Console.print("released");
	Runtime.collectCycles();
	pool.clear();
	Console.print(f"cleared {pool.length}");
}
""")

    def test_slot_pool(self):
        self.prints(["1: 1 1 -1", "evicted", "2: 1 2 0", "committed", "3: 0 -1 -1", "released"], "Pools.SlotPool", """
void run() {
	SlotPool<Item> pool = SlotPool<Item>(1);
	Function<void(i64)> see = (id) => { Console.print(f"{id}: {pool.length} {pool.keyOf(0)} {pool.findSlot(2)}"); };
	var (slot, generation) = pool.acquireSlot(0);
	pool.commit(slot, generation, Item(1, see));
	pool.acquireSlot(1);
	Console.print("evicted");
	pool.releaseSlot(0);
	var (again, next) = pool.acquireSlot(2);
	pool.commit(again, next, Item(2, see));
	Runtime.collectCycles();
	pool.commit(again, next, Item(3, see));
	Console.print("committed");
	pool.releaseSlot(0);
	Console.print("released");
}
""")

    def test_weighted_cache(self):
        self.prints(["1: 1 3 0", "replaced", "2: 1 4 4", "evicted", "4: 0 0 0", "cleared 0"],
                    "Collections.WeightedCache", """
void run() {
	WeightedCache<string, Item> cache = WeightedCache<string, Item>(4);
	Function<void(i64)> see = (id) => {
		string big = f"{idOf(cache.peek("big"))}";
		Console.print(f"{id}: {cache.length} {cache.totalWeight} {big}");
	};
	cache.put("a", Item(1, see), 1);
	cache.put("a", Item(2, see), 3);
	Console.print("replaced");
	cache.put("big", Item(4, see), 4);
	Console.print("evicted");
	cache.clear();
	Console.print(f"cleared {cache.length}");
}
""")

    def test_a_vector_that_is_replaced_or_dropped(self):
        self.prints(["1: 9 ", "2: 9 ", "replaced", "3: 1"], "", """
class Owner { public Vector<Item> items = []; }
void run() {
	Owner owner = Owner();
	Function<void(i64)> see = (id) => { Console.print(f"{id}: {ids(owner.items)}"); };
	for (i64 id = 1; id <= 2; id += 1) { owner.items.push(Item(id, see)); }
	owner.items = [Item(9)];
	Console.print("replaced");
	{
		Vector<Item> lost = [];
		lost.push(Item(3, (id) => { Console.print(f"{id}: {lost.length}"); }));
	}
	Runtime.collectCycles();
}
""")


class WhatADestructorChanges(Containers):
    """What a destructor adds to the container that is letting it go stays, and nothing ends twice."""

    def test_pushing_to_a_vector_that_is_cleared_or_shortened(self):
        # Each destructor pushes more than the vector has room for.
        for call, kept, ended in (("list.clear()", [], [10, 20, 30, 40]), ("list.resize(1, Item(0))", [1], [20, 30, 40])):
            added = [first + step for first in ended for step in range(5)]
            with self.subTest(call=call):
                self.prints(["".join(f"{number} " for number in kept + added), str(len(added))], "", f"""
void run() {{
	Vector<Item> list = Vector<Item>(4);
	Counter ended = Counter();
	for (i64 id = 1; id <= 4; id += 1) {{
		list.push(Item(id, (id) => {{
			for (i64 step = 0; step < 5; step += 1) {{
				list.push(Item(id * 10 + step, (added) => {{ ended.count += 1; }}));
			}}
		}}));
	}}
	{call};
	Console.print(ids(list));
	while (list.length > {len(kept)}) {{ list.pop(); }}
	Console.print(ended.count);
}}
class Counter {{ public i64 count = 0; }}
""")

    def test_changing_a_vector_that_is_cleared(self):
        self.prints(["7 ", "8 "], "", """
void run() {
	Vector<Item> list = [];
	Function<void(i64)> change = (id) => {
		list.push(Item(5));
		list.clear();
		list.resize(3, Item(6));
		while (list.length > 0) { list.removeAt(0); }
		list.push(Item(id + 4));
	};
	for (i64 id = 1; id <= 3; id += 1) { list.push(Item(id, change)); }
	list.clear();
	Console.print(ids(list));
	list = [Item(1), Item(2, change), Item(4, change)];
	list.resize(1, Item(0));
	Console.print(ids(list));
}
""")

    def test_adding_to_a_map_that_is_cleared(self):
        self.prints(["3 1 2 3", "0"], "", """
void run() {
	Map<i64, Item> map = Map<i64, Item>();
	for (i64 id = 1; id <= 3; id += 1) {
		map[id] = Item(id, (id) => { map[id] = Item(id); });
	}
	map.clear();
	Console.print(f"{map.length} {idOf(map[1])} {idOf(map[2])} {idOf(map[3])}");
	map.clear();
	Console.print(map.length);
}
""")

    def test_adding_to_a_deque_that_is_cleared(self):
        self.prints(["-3 -2 -1 11 12 21 22 31 32 "], "Collections.Deque", """
void run() {
	Deque<Item> deque = Deque<Item>();
	for (i64 id = -5; id <= 3; id += 1) {
		// The first few move the front, so that the values that are cleared go around the end of the ring.
		if (id <= 0) {
			deque.pushBack(Item(id));
			deque.popFront();
			continue;
		}
		deque.pushBack(Item(id, (id) => {
			deque.pushBack(Item(id * 10 + 1));
			deque.pushFront(Item(-id));
			deque.pushBack(Item(id * 10 + 2));
		}));
	}
	deque.clear();
	Console.print(ids(deque));
}
""")

    def test_pushing_to_a_ring_window_that_evicts_or_is_cleared(self):
        self.prints(["3 4 11 ", "3 4 11 ", "20 30 40 "], "Pools.RingWindow", """
void run() {
	RingWindow<Item> window = RingWindow<Item>(3);
	window.push(Item(1, (id) => {
		window.push(Item(11));
		Console.print(ids(window));
	}));
	for (i64 id = 2; id <= 4; id += 1) {
		Runtime.collectCycles();
		window.push(Item(id));
	}
	Console.print(ids(window));
	window.clear();
	for (i64 id = 2; id <= 4; id += 1) { window.push(Item(id, (id) => { window.push(Item(id * 10)); })); }
	Runtime.collectCycles();
	window.clear();
	Console.print(ids(window));
}
""")

    def test_adding_to_a_handle_table_that_is_cleared(self):
        self.prints(["3 true true true", "3"], "Collections.HandleTable", """
void run() {
	HandleTable<Item> table = HandleTable<Item>();
	Vector<u64> handles = [];
	Vector<u64> old = [];
	for (i64 id = 1; id <= 3; id += 1) {
		old.push(table.insert(Item(id, (id) => {
			for handle in old { table.remove(handle); }
			handles.push(table.insert(Item(id + 10)));
		})));
	}
	table.clear();
	Set<i64> found = Set<i64>();
	for handle in handles { found.add(idOf(table[handle])); }
	Console.print(f"{table.length} {found.has(11)} {found.has(12)} {found.has(13)}");
	Set<i64> slots = Set<i64>();
	for handle in handles { slots.add(HandleTable.handleSlot<Item>(handle)); }
	Console.print(slots.length);
}
""")

    def test_adding_to_a_slab_pool_that_is_cleared(self):
        self.prints(["3 11 12 13 true"], "Pools.SlabPool", """
void run() {
	SlabPool<Item> pool = SlabPool<Item>(4);
	Vector<i64> slots = [];
	for (i64 id = 1; id <= 3; id += 1) {
		pool.acquire(Item(id, (id) => { slots.push(pool.acquire(Item(id + 10))); }));
	}
	Runtime.collectCycles();
	pool.clear();
	StringBuilder found = StringBuilder();
	for slot in slots { found.append(f" {idOf(pool.get(slot))}"); }
	Console.print(f"{pool.length}{found.toString()} {slots[0] != slots[1] && slots[1] != slots[2] && slots[0] != slots[2]}");
}
""")

    def test_using_a_slot_pool_that_evicts_or_releases(self):
        self.prints(["evicted 2: 1 0 -1", "released 0"], "Pools.SlotPool", """
void run() {
	SlotPool<Item> pool = SlotPool<Item>(2);
	var (first, generation) = pool.acquireSlot(0);
	pool.commit(first, generation, Item(1, (id) => { pool.acquireSlot(5); }));
	var (second, next) = pool.acquireSlot(1);
	pool.commit(second, next, Item(2, (id) => { pool.releaseSlot(second); }));
	pool.setVisibleWindow(1, 3);
	pool.acquireSlot(2);
	Console.print(f"evicted {pool.length}: {pool.findSlot(1)} {pool.findSlot(2)} {pool.findSlot(5)}");
	pool.setVisibleWindow(0, 0);
	pool.evictInvisible();
	Console.print(f"released {pool.length}");
}
""")

    def test_using_a_weighted_cache_that_replaces_or_evicts(self):
        self.prints(["1 1 false", "2 2 true true", "0 0"], "Collections.WeightedCache", """
void run() {
	WeightedCache<string, Item> cache = WeightedCache<string, Item>(2);
	cache.put("a", Item(1, (id) => { cache.remove("a"); }), 1);
	cache.put("b", Item(2, (id) => { cache.put("c", Item(3), 1); }), 1);
	cache.put("a", Item(4), 2);
	Console.print(f"{cache.length} {cache.totalWeight} {cache.has("b")}");
	cache.clear();
	cache.put("b", Item(2, (id) => { cache.put("c", Item(3), 1); }), 2);
	cache.put("d", Item(4), 1);
	Console.print(f"{cache.length} {cache.totalWeight} {cache.has("c")} {cache.has("d")}");
	cache.clear();
	Console.print(f"{cache.length} {cache.totalWeight}");
}
""")

    def test_every_entry_that_a_weighted_cache_evicts_gets_its_call(self):
        # An owner frees a slot in that call, so an error in one call may not cost the others theirs.
        self.prints(["evict a", "evict b", "evict c", "error a", "1 3", "evict d", "0 0"], "Collections.WeightedCache", """
void run() {
	WeightedCache<string, i64> cache = WeightedCache<string, i64>(3, (string key, i64 value) => {
		Console.print(f"evict {key}");
		if (value > 0) {
			throw StateError(key);
		}
	});
	cache.put("a", 1);
	cache.put("b", 0);
	cache.put("c", 1);
	try {
		cache.put("d", 0, 3);
	} catch (StateError error) {
		Console.print(f"error {error.message()}");
	}
	Console.print(f"{cache.length} {cache.totalWeight}");
	cache.onEvict = (string key, i64 value) => {
		Console.print(f"evict {key}");
		cache.clear();
	};
	cache.put("e", 0, 3);
	Console.print(f"{cache.length} {cache.totalWeight}");
	cache.onEvict = null;
}
""")


class KeysInOrder(Containers):
    """`Map` and `Set`, which share one table."""

    def test_a_million_random_operations_match_a_simple_model(self):
        self.prints([f"{name} wrong 0" for name in ("numbers", "texts", "objects")] * 5, "Math.Random", """
class Key implements IHashable {
	public i64 id;
	public Key(i64 id) { self.id = id; }
	// Many keys have the same hash.
	public u64 hashCode() { return u64(self.id % 7); }
	public bool operator ==(Key other) { return self.id == other.id; }
}
/// Adds, removes and finds keys, which are the numbers below `range`, and does the same to two lists in the order in
/// which the keys were added.
i64 compare<K : IEquatable, V : IEquatable>(Function<K(i64)> keyOf, Function<V(i64)> valueOf, i64 range, i64 steps) {
	SplitMix64 random = SplitMix64(u64(range));
	Map<K, V> map = Map<K, V>();
	Set<K> set = Set<K>();
	Vector<i64> keys = [];
	Vector<V> values = [];
	i64 wrong = 0;
	for (i64 step = 0; step < steps; step += 1) {
		i64 number = random.nextRange(0, range);
		K key = keyOf(number);
		i64 at = keys.indexOf(number);
		i64 action = random.nextRange(0, 100);
		// They grow and shrink in turn.
		if (action < (step / (range * 3) % 2 == 0 ? 50 : 20)) {
			V value = valueOf(step);
			map[key] = value;
			if (set.add(key) != (at < 0)) { wrong += 1; }
			if (at < 0) {
				keys.push(number);
				values.push(value);
			} else {
				values[at] = value;
			}
		} else if (action < 70) {
			V? old = map.remove(key);
			if ((old != null) != (at >= 0) || set.remove(key) != (at >= 0)) { wrong += 1; }
			if (at >= 0) {
				if (old != null && !(old == values[at])) { wrong += 1; }
				keys.removeAt(at);
				values.removeAt(at);
			}
		} else if (action < 98) {
			V? value = map[key];
			if ((value != null) != (at >= 0) || map.has(key) != (at >= 0) || set.has(key) != (at >= 0)) { wrong += 1; }
			if (value != null && at >= 0 && !(value == values[at])) { wrong += 1; }
		} else if (action == 98 && keys.length > 0) {
			i64 index = random.nextRange(0, keys.length);
			K found = keyOf(keys[index]);
			if (!(map.keyAt(index) == found) || !(map.valueAt(index) == values[index]) || !(set.get(index) == found)) { wrong += 1; }
		} else if (random.nextRange(0, 400) == 0) {
			map.clear();
			set.clear();
			keys.clear();
			values.clear();
		}
		if (map.length != keys.length || set.length != keys.length || map.isEmpty != keys.isEmpty) { wrong += 1; }
	}
	i64 index = 0;
	for key, value in map {
		if (!(key == keyOf(keys[index])) || !(value == values[index])) { wrong += 1; }
		index += 1;
	}
	return index == keys.length ? wrong : -1;
}
void run() {
	Vector<i64> ranges = [4, 10, 25, 60, 150];
	for range in ranges {
		Console.print(f"numbers wrong {compare<i64, i64>((number) => number * 1000, (step) => step, range, 100000)}");
		Console.print(f"texts wrong {compare<string, string>((number) => f"key {number}", (step) => f"{step}", range, 60000)}");
		Console.print(f"objects wrong {compare<Key, Key>((number) => Key(number), (step) => Key(step), range, 40000)}");
	}
}
""")

    def test_what_a_map_and_a_set_allocate(self):
        # The map itself, its keys and its values. Then more room for both, and from 9 entries on a table too.
        self.prints(["map 1 3 3 5 5 8, with room 1 3 3 3 3 4", "set 1 2 2 3 3 5, with room 1 2 2 2 2 3",
                     "removing and adding 0", "clearing and filling 0", "a walk after removing 0", "a full cache 0"],
                    "Collections.WeightedCache", """
i64 entries(i64 count, i64 room) {
	i64 before = Runtime.allocationCount();
	Map<i64, i64> map = Map<i64, i64>(room);
	for (i64 i = 0; i < count; i += 1) { map[i] = i; }
	return Runtime.allocationCount() - before;
}
i64 keys(i64 count, i64 room) {
	i64 before = Runtime.allocationCount();
	Set<i64> set = Set<i64>(room);
	for (i64 i = 0; i < count; i += 1) { set.add(i); }
	return Runtime.allocationCount() - before;
}
string each(Function<i64(i64)> count) {
	return f"{count(0)} {count(1)} {count(4)} {count(5)} {count(8)} {count(9)}";
}
void run() {
	Console.print(f"map {each((n) => entries(n, 0))}, with room {each((n) => entries(n, n))}");
	Console.print(f"set {each((n) => keys(n, 0))}, with room {each((n) => keys(n, n))}");
	Map<i64, i64> map = Map<i64, i64>();
	for (i64 i = 0; i < 300; i += 1) { map[i] = i; }
	i64 before = 0;
	for (i64 i = 0; i < 10000; i += 1) {
		// By then it has as much room as it needs for the entries and the gaps.
		if (i == 1000) { before = Runtime.allocationCount(); }
		map[i + 300] = i;
		map.remove(i);
	}
	i64 count = Runtime.allocationCount() - before;
	Console.print(f"removing and adding {count}");
	before = Runtime.allocationCount();
	for (i64 round = 0; round < 10; round += 1) {
		map.clear();
		for (i64 i = 0; i < 300; i += 1) { map[i] = i; }
	}
	count = Runtime.allocationCount() - before;
	Console.print(f"clearing and filling {count}");
	before = Runtime.allocationCount();
	i64 sum = 0;
	for (i64 i = 0; i < 300; i += 3) { map.remove(i); }
	for key, value in map { sum += key - value; }
	count = Runtime.allocationCount() - before + sum;
	Console.print(f"a walk after removing {count}");
	WeightedCache<i64, i64> cache = WeightedCache<i64, i64>(100);
	for (i64 i = 0; i < 1000; i += 1) { cache.put(i, i); }
	before = Runtime.allocationCount();
	for (i64 i = 1000; i < 9000; i += 1) { cache.put(i, i); }
	count = Runtime.allocationCount() - before;
	Console.print(f"a full cache {count}");
}
""")

    def test_growing_and_removing_keep_the_order_in_which_keys_were_added(self):
        self.prints(["wrong 0", "b c a", "3 4 5 6 7 8 9 1"], "", """
void run() {
	i64 wrong = 0;
	Map<string, i64> map = Map<string, i64>();
	Set<string> set = Set<string>();
	for (i64 count = 1; count <= 700; count += 1) {
		map[f"key {count * 7919 % 1000}"] = count;
		set.add(f"key {count * 7919 % 1000}");
		i64 expected = 0;
		for key, value in map {
			expected += 1;
			if (value != expected || key != f"key {expected * 7919 % 1000}" || set.get(expected - 1) != key) { wrong += 1; }
		}
		if (expected != count) { wrong += 1; }
	}
	Console.print(f"wrong {wrong}");
	Map<string, i64> small = {"a": 1, "b": 2, "c": 3};
	// A new value leaves a key where it is, and a key that was removed comes back at the end.
	small["b"] = 5;
	small.remove("a");
	small["a"] = 6;
	Console.print(string.join(small.keys(), " "));
	Set<i64> numbers = Set<i64>();
	for (i64 i = 1; i <= 9; i += 1) { numbers.add(i); }
	numbers.remove(1);
	numbers.remove(2);
	numbers.add(1);
	Console.print(string.join(numbers.toVector().map<string>((number) => f"{number}"), " "));
}
""")

    def test_a_loop_whose_body_changes_the_map(self):
        # The loop goes by an entry's number. So it reaches what the body adds, and skips one entry after each removal.
        self.prints(["1 2 3 11 12 13 ", "1 3 5 7 9 11 ", "2 4 6 8 10 12 "], "", """
void run() {
	Map<i64, i64> map = {1: 1, 2: 2, 3: 3};
	StringBuilder seen = StringBuilder();
	for key, value in map {
		seen.append(f"{key} ");
		if (key < 10) { map[key + 10] = value; }
	}
	Console.print(seen.toString());
	map.clear();
	seen.clear();
	for (i64 i = 1; i <= 12; i += 1) { map[i] = i; }
	for key, value in map {
		seen.append(f"{key} ");
		map.remove(key);
	}
	Console.print(seen.toString());
	seen.clear();
	for key, value in map { seen.append(f"{key} "); }
	Console.print(seen.toString());
}
""")

    def test_a_key_whose_own_code_changes_the_map(self):
        # `==` and `hashCode` are the program's, and a search calls them.
        self.prints(["found 2, 40 entries", "found 0, 0 entries", "found 2, 1 entries", "added 2, 41 entries",
                     "grown 9, 49 entries", "wrong 0"], "", """
/// What the next call of `==`, or of `hashCode`, does before it answers.
class Hook {
	public Function<void()>? once = null;
	public bool isAtHash = false;
	public void call(bool isHash) {
		Function<void()>? call = self.once;
		if (call != null && isHash == self.isAtHash) {
			self.once = null;
			call();
		}
	}
}
class Key implements IHashable {
	public i64 id;
	Hook hook;
	public Key(i64 id, Hook hook) {
		self.id = id;
		self.hook = hook;
	}
	public u64 hashCode() {
		self.hook.call(true);
		return 1;
	}
	public bool operator ==(Key other) {
		self.hook.call(false);
		return self.id == other.id;
	}
}
void add(Map<Key, Item> map, Hook hook, i64 from, i64 to) {
	for (i64 id = from; id <= to; id += 1) { map[Key(id, hook)] = Item(id); }
}
Map<Key, Item> filled(Hook hook, i64 count) {
	Map<Key, Item> map = Map<Key, Item>();
	add(map, hook, 1, count);
	return map;
}
void run() {
	Hook hook = Hook();
	Map<Key, Item> map = filled(hook, 3);
	hook.once = () => { add(map, hook, 4, 40); };
	i64 found = idOf(map[Key(2, hook)]);
	Console.print(f"found {found}, {map.length} entries");
	hook.once = () => { map.clear(); };
	found = idOf(map[Key(2, hook)]);
	Console.print(f"found {found}, {map.length} entries");
	map = filled(hook, 3);
	hook.once = () => {
		map.remove(Key(1, hook));
		map.remove(Key(3, hook));
	};
	found = idOf(map[Key(2, hook)]);
	Console.print(f"found {found}, {map.length} entries");
	hook.once = () => { add(map, hook, 3, 41); };
	map[Key(1, hook)] = Item(2);
	Console.print(f"added {idOf(map[Key(1, hook)])}, {map.length} entries");
	// The ninth key makes the table, for which each of the other keys gives its hash once more.
	map = filled(hook, 8);
	hook.isAtHash = true;
	i64 calls = 0;
	Function<void()>? again = null;
	again = () => {
		calls += 1;
		if (calls == 4) { add(map, hook, 10, 49); }
		if (calls < 4) { hook.once = again; }
	};
	hook.once = again;
	map[Key(9, hook)] = Item(9);
	Console.print(f"grown {idOf(map[Key(9, hook)])}, {map.length} entries");
	i64 wrong = 0;
	for key, value in map { if (key.id != value.id || idOf(map[key]) != key.id) { wrong += 1; } }
	Console.print(f"wrong {wrong}");
}
""")

    def test_every_value_ends_once_in_a_map_with_gaps(self):
        # The collector visits the gaps too, and so does the end of the map.
        self.prints(["structs 33 66 101", "enums 33 66 101", "functions 33 66 101", "objects or null 33 66 101"], "", """
struct Pair {
	public Item first;
	public Item? second = null;
	public Pair(Item first) { self.first = first; }
}
enum Choice { Neither, One(Item item), Both(string text, Item item) }
class Count { public static i64 ended = 0; }
void use<V>(string name, Function<V(Item)> valueOf) {
	Count.ended = 0;
	Function<void(i64)> end = (id) => { Count.ended += 1; };
	Map<i64, V> map = Map<i64, V>();
	for (i64 id = 1; id <= 100; id += 1) { map[id] = valueOf(Item(id, end)); }
	for (i64 id = 3; id <= 100; id += 3) { map.remove(id); }
	i64 first = Count.ended;
	{ Map<i64, V> candidate = map; }
	Runtime.collectCycles();
	// The first number closes the gaps, and the next removals make new ones.
	map.keyAt(0);
	map[200] = valueOf(Item(200, end));
	for (i64 id = 1; id <= 100; id += 3) { map.remove(id); }
	i64 second = Count.ended - 1;
	map = Map<i64, V>();
	Console.print(f"{name} {first} {second} {Count.ended}");
}
void run() {
	use<Pair>("structs", (item) => Pair(item));
	use<Choice>("enums", (item) => item.id % 2 == 0 ? Choice.One(item) : Choice.Both("both", item));
	use<Function<i64()>>("functions", (item) => () => item.id);
	use<Item?>("objects or null", (item) => item);
}
""")

    def test_a_map_that_the_collector_changes_while_it_grows_or_gives_up_a_value(self):
        # As for a vector, below: one of these rounds starts the collector inside the call, where the destructor of an
        # object that was lost adds entries to the same map and removes others.
        for call, added in (("map[100] = Item(100, end)", 1), ("map.remove(3)", 0), ("map.clear()", 0),
                            ("map[3] = Item(103, end)", 1)):
            with self.subTest(call=call):
                self.prints(["inside true, wrong 0"], "", f"""
class Round {{
	public bool calling = false;
	public bool inside = false;
	public i64 ended = 0;
	public i64 made = 0;
	public i64 wrong = 0;
	public bool isOver = false;
}}
void lose(Item item) {{ item.other = item; }}
Round play(i64 candidates, i64 count) {{
	Round round = Round();
	Map<i64, Item> map = Map<i64, Item>();
	Function<void(i64)> end = (id) => {{ round.ended += 1; }};
	for (i64 id = 1; id <= count; id += 1) {{ map[id] = Item(id, end); }}
	if (count > 8) {{ map.remove(2); }}
	round.made = count + {added};
	Vector<Item> others = [];
	for (i64 index = 0; index < candidates; index += 1) {{ others.push(Item(0)); }}
	// A collection that finds something sets the number of candidates that starts the next one back to its smallest.
	lose(Item(0));
	Runtime.collectCycles();
	lose(Item(5, (id) => {{
		round.inside = round.calling;
		round.isOver = !round.calling;
		map.remove(1);
		for (i64 id = 201; id <= 230; id += 1) {{
			map[id] = Item(id, end);
			round.made += 1;
		}}
	}}));
	for (i64 index = 0; index < candidates; index += 1) {{ others.push(others[index]); }}
	round.calling = true;
	{call};
	round.calling = false;
	bool wasBefore = round.isOver;
	Runtime.collectCycles();
	for key, value in map {{
		if (value.id != key && value.id != 103 || idOf(map[key]) != value.id) {{ round.wrong += 1; }}
	}}
	if (!wasBefore && idOf(map[230]) != 230 || map.has(1)) {{ round.wrong += 1; }}
	return round;
}}
void run() {{
	bool inside = false;
	i64 wrong = 0;
	// These many entries fill the room, with the one that was removed.
	Vector<i64> counts = [8, 12, 24];
	for count in counts {{
		for (i64 candidates = 200; candidates < 270; candidates += 1) {{
			Round round = play(candidates, count);
			inside = inside || round.inside;
			wrong += round.wrong;
			if (round.ended != round.made) {{ wrong += 1; }}
		}}
	}}
	Console.print(f"inside {{inside}}, wrong {{wrong}}");
}}
""")


class TheCollector(Containers):
    """The cycle collector runs the destructors of what it finds, so it starts only where an object or a function value is
    made, and not at a release halfway through a method."""

    def test_the_collector_waits_until_a_vector_has_given_up_a_value(self):
        # A release makes its object a candidate, and enough candidates make a collection due. So in one of these rounds
        # it is due inside the call. The destructor of an object that was lost changes the same list, after the call.
        for call, left in (("pop()", "1 "), ("removeAt(0)", "4 "), ("swapRemove(0)", "2 ")):
            with self.subTest(call=call):
                self.prints([f"inside false, wrong 0, left {left}"], "", f"""
class Round {{
	public bool calling = false;
	public bool inside = false;
	public i64 ended = 0;
	public string left = "";
}}
void lose(Item item) {{ item.other = item; }}
Round play(i64 candidates) {{
	Round round = Round();
	Vector<Item> list = [];
	Function<void(i64)> end = (id) => {{ round.ended += 1; }};
	for (i64 id = 1; id <= 4; id += 1) {{ list.push(Item(id, end)); }}
	Vector<Item> others = [];
	for (i64 index = 0; index < candidates; index += 1) {{ others.push(Item(0)); }}
	// A collection that finds something sets the number of candidates that starts the next one back to its smallest.
	lose(Item(0));
	Runtime.collectCycles();
	lose(Item(5, (id) => {{
		round.inside = round.calling;
		list.{call};
		list.{call};
	}}));
	for (i64 index = 0; index < candidates; index += 1) {{ others.push(others[index]); }}
	round.calling = true;
	list.{call};
	round.calling = false;
	Runtime.collectCycles();
	round.left = ids(list);
	return round;
}}
void run() {{
	bool inside = false;
	i64 wrong = 0;
	string left = "";
	for (i64 candidates = 200; candidates < 270; candidates += 1) {{
		Round round = play(candidates);
		inside = inside || round.inside;
		left = round.left;
		// Three items end in the calls, and the last one ends with the list.
		if (round.ended != 4) {{ wrong += 1; }}
	}}
	Console.print(f"inside {{inside}}, wrong {{wrong}}, left {{left}}");
}}
""")
