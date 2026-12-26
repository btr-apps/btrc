"""The containers of `Library.Core` when an element's destructor uses the container that is letting it go.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_core_containers
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import core_imports, manifest  # noqa: E402

# `end` runs when the last reference to the item goes, with the item's number. What a `@realtime` method lets go of ends
# where the method returns to code that isn't.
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
	Console.print(f"errors in destructors: {Item.failed}");
}
"""


class Containers(unittest.TestCase):
    def prints(self, expected: list[str], imports: str, code: str, compiler: str = "cc") -> None:
        """Compares the lines that `run` in `code` prints, with `Item`, `ids` and `idOf` at hand."""
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "compiler"
            script.write_text(f'#!/bin/sh\nexec {compiler} "$@"\n')
            script.chmod(0o755)
            package = Path(folder) / "Lists"
            package.mkdir()
            (package / "btrc.toml").write_text(manifest("Lists", "Library.Core"))
            names = "".join(f"import Library.Core.{name};\n" for name in imports.split())
            (package / "Main.btrc").write_text(f"{core_imports(names + ITEM + code)}{names}{ITEM}{code}")
            with mock.patch.dict(os.environ, {"BTRC_CC": str(script)}):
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
        # clear drops the oldest item first. After the realtime call, the last item dropped ends first.
        self.prints(["1: 2 3 (3)", "pushed", "3: (0)", "2: (0)", "cleared 0"], "Collections.RingWindow", """
void run() {
	RingWindow<Item> window = RingWindow<Item>(2);
	Function<void(i64)> see = (id) => { Console.print(f"{id}: {ids(window)}({window.totalPushed})"); };
	for (i64 id = 1; id <= 3; id += 1) {
		window.push(Item(id, see));
	}
	Console.print("pushed");
	window.clear();
	Console.print(f"cleared {window.length}");
}
""")

    def test_handle_table(self):
        self.prints(["1: 3 true", "set", "4: 2 false", "removed", "2: 0 false", "3: 0 false", "cleared 0"],
                    "Collections.Handle Collections.HandleTable", """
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
class Box { public Handle<Item> handle = Handle<Item>(); }
""")

    def test_handle_map(self):
        self.prints(["1: 3 true", "set", "4: 2 false", "removed 5 0 0", "2: 0 false", "3: 0 false", "cleared 0 0"],
                    "Collections.Handle Collections.HandleMap", """
void run() {
	HandleAllocator<string> names = HandleAllocator<string>();
	HandleMap<string, Item> map = HandleMap<string, Item>();
	Handle<string> first = names.allocate();
	Function<void(i64)> see = (id) => { Console.print(f"{id}: {map.length} {map.has(first)}"); };
	map[first] = Item(1, see);
	map[names.allocate()] = Item(2, see);
	map[names.allocate()] = Item(3, see);
	map[first] = Item(4, see);
	Console.print("set");
	map.remove(first);
	i64 sum = 0;
	for (i64 slot = 0; slot < map.slotCount; slot += 1) { sum += idOf(map.valueAt(slot)); }
	Console.print(f"removed {sum} {idOf(map.valueAt(first.slot))} {idOf(map.valueAt(-1))}");
	map.clear();
	Console.print(f"cleared {map.length} {map.slotCount}");
}
""")

    def test_a_handle_map_whose_table_uses_a_slot_again(self):
        self.prints(["true 1 0 false", "the handle was removed, and its slot has another one", "0 2 1", "ends 2", "0 0 3 1",
                     "0 3 4 2", "4 0 1", "the handle belongs to another table", "the handle is missing", "0 0 1", "0 5 1"],
                    "Collections.Handle Collections.HandleMap", """
void change(HandleMap<string, Item> map, Handle<string> handle, Item item) {
	try { map[handle] = item; } catch (StateError error) { Console.print(error.message()); }
}
void run() {
	HandleAllocator<string> names = HandleAllocator<string>();
	HandleMap<string, Item> map = HandleMap<string, Item>();
	Handle<string> first = names.allocate();
	map[first] = Item(1);
	names.release(first);
	Handle<string> second = names.allocate();
	Console.print(f"{second.slot == first.slot} {idOf(map[first])} {idOf(map[second])} {map.has(Handle<string>())}");
	map[second] = Item(2, (id) => { Console.print(f"ends {id}"); });
	change(map, first, Item(9));
	Console.print(f"{idOf(map[first])} {idOf(map[second])} {map.length}");
	names.release(second);
	Handle<string> third = names.allocate();
	map[third] = Item(3);
	Console.print(f"{idOf(map[first])} {idOf(map[second])} {idOf(map[third])} {map.length}");
	Handle<string> far = third;
	for (i64 i = 0; i < 100; i += 1) { far = names.allocate(); }
	i64 before = idOf(map[far]);
	map[far] = Item(4);
	Console.print(f"{before} {idOf(map[third])} {idOf(map[far])} {map.length}");
	Item? gone = map.remove(far);
	Console.print(f"{idOf(gone)} {idOf(map[far])} {map.length}");
	Handle<string> other = HandleAllocator<string>().allocate();
	change(map, other, Item(9));
	change(map, Handle<string>(), Item(9));
	Console.print(f"{idOf(map[other])} {idOf(map[Handle<string>()])} {map.length}");
	map.remove(third);
	map[other] = Item(5);
	Console.print(f"{idOf(map[third])} {idOf(map[other])} {map.length}");
}
""")

    def test_a_handle_that_is_not_in_use(self):
        self.prints(["true false -1", "the item was removed", "the item belongs to another table", "the item is missing", "0 1 none",
                     "2 true", "1048575", "1 1 1", "2"], "Collections.Handle", """
string refusal(HandleAllocator<Item> items, Handle<Item> handle) {
	try {
		items.requireSlot(handle, "the item");
		return "none";
	} catch (StateError error) {
		return error.message();
	}
}
void run() {
	HandleAllocator<Item> items = HandleAllocator<Item>();
	HandleAllocator<Item> others = HandleAllocator<Item>();
	Handle<Item> first = items.allocate();
	Handle<Item> other = others.allocate();
	Console.print(f"{items.release(first)} {items.release(first)} {items.slotOf(first)}");
	Console.print(refusal(items, first));
	Console.print(refusal(items, other));
	Console.print(refusal(items, Handle<Item>()));
	Console.print(f"{items.length} {items.slotCount} {items.handleAt(0)}");
	Handle<Item> last = items.allocate();
	Console.print(f"{last.generation} {Handle<Item>(last.bits) == last && items.handleAt(0) == last}");
	// After its last use the slot rests, so the next handle is one of another slot.
	while (last.slot == 0 && last.generation < 1048575) {
		items.release(last);
		last = items.allocate();
	}
	Console.print(last.generation);
	items.release(last);
	last = items.allocate();
	Console.print(f"{last.slot} {last.generation} {items.length}");
	items.clear();
	items.reserve(1000);
	i64 room = items.capacity;
	for (i64 i = 0; i < 1000; i += 1) { items.allocate(); }
	Console.print(items.capacity == room ? i64(2) : 0);
}
""")

    def test_a_list_that_others_are_added_to_moves_seldom(self):
        self.prints(["3000 5"], "Vector", """
void run() {
	Vector<Item> list = Vector<Item>(100);
	Vector<Item> three = [Item(0), Item(1), Item(2)];
	i64 moves = 0;
	for (i64 round = 0; round < 1000; round += 1) {
		i64 room = list.capacity;
		list.extend(three);
		moves += list.capacity == room ? 0 : 1;
	}
	Console.print(f"{list.length} {moves}");
}
""")

    def test_what_was_pushed_to_a_window(self):
        self.prints(["0 2 4 0", "true false 7", "0"], "Collections.RingWindow", """
void run() {
	RingWindow<Item> window = RingWindow<Item>(3);
	for (i64 id = 0; id < 5; id += 1) { window.push(Item(id)); }
	Console.print(f"{idOf(window.pushedAt(1))} {idOf(window.pushedAt(2))} {idOf(window.pushedAt(4))} {idOf(window.pushedAt(5))}");
	Console.print(f"{window.setPushed(3, Item(7))} {window.setPushed(1, Item(8))} {window[1].id}");
	window.clear();
	Console.print(idOf(window.pushedAt(3)));
}
""")

    def test_slot_pool(self):
        self.prints(["1: 1 1 -1", "evicted", "2: 1 2 0", "committed", "3: 0 -1 -1", "released"], "Memory.SlotPool", """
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
        self.prints(["1: 9 ", "2: 9 ", "replaced", "3: gone"], "", """
class Owner { public Vector<Item> items = []; }
void run() {
	Owner owner = Owner();
	Function<void(i64)> see = (id) => { Console.print(f"{id}: {ids(owner.items)}"); };
	for (i64 id = 1; id <= 2; id += 1) { owner.items.push(Item(id, see)); }
	owner.items = [Item(9)];
	Console.print("replaced");
	{
		Vector<Item> lost = [];
		lost.push(Item(3, (id) => { Console.print(@weak(lost) == null ? f"{id}: gone" : f"{id}: there"); }));
	}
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
	list.clear(); // the item that stays has the list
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
        # The deferred destructors push in the order in which they run, starting with item 4.
        self.prints(["3 4 11 ", "3 4 11 ", "40 30 20 "], "Collections.RingWindow", """
void run() {
	RingWindow<Item> window = RingWindow<Item>(3);
	window.push(Item(1, (id) => {
		window.push(Item(11));
		Console.print(ids(window));
	}));
	for (i64 id = 2; id <= 4; id += 1) {
		window.push(Item(id));
	}
	Console.print(ids(window));
	window.clear();
	for (i64 id = 2; id <= 4; id += 1) { window.push(Item(id, (id) => { window.push(Item(id * 10)); })); }
	window.clear();
	Console.print(ids(window));
}
""")

    def test_adding_to_a_handle_table_that_is_cleared(self):
        self.prints(["3 true true true", "3"], "Collections.Handle Collections.HandleTable", """
void run() {
	HandleTable<Item> table = HandleTable<Item>();
	Vector<Handle<Item>> handles = [];
	Vector<Handle<Item>> old = [];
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
	for handle in handles { slots.add(handle.slot); }
	Console.print(slots.length);
}
""")

    def test_adding_to_a_handle_map_that_is_cleared(self):
        self.prints(["3 11 12 13", "0"], "Collections.Handle Collections.HandleMap", """
void run() {
	HandleAllocator<string> names = HandleAllocator<string>();
	HandleMap<string, Item> map = HandleMap<string, Item>();
	Vector<Handle<string>> handles = [];
	for (i64 id = 1; id <= 3; id += 1) {
		handles.push(names.allocate());
		// The first one's destructor gives the last handle its new value, and so on.
		map[handles[id - 1]] = Item(id, (id) => { map[handles[3 - id]] = Item(id + 10); });
	}
	map.clear();
	Console.print(f"{map.length} {idOf(map[handles[2]])} {idOf(map[handles[1]])} {idOf(map[handles[0]])}");
	map.clear();
	Console.print(map.length);
}
""")

    def test_using_a_slot_pool_that_evicts_or_releases(self):
        self.prints(["evicted 2: 1 0 -1", "released 0"], "Memory.SlotPool", """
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


class GivenUp(Containers):
    """The destructor of what a method gives up runs when the container is whole, and not halfway through the method."""

    def test_a_destructor_that_changes_the_vector_which_gave_the_value_up(self):
        for call, left in (("pop()", "1 "), ("removeAt(0)", "4 "), ("swapRemove(0)", "2 ")):
            with self.subTest(call=call):
                self.prints([f"wrong 0, left {left}"], "", f"""
class Round {{ public i64 ended = 0; public i64 seen = 0; public string left = ""; }}
Round play() {{
	Round round = Round();
	Vector<Item> list = [];
	Function<void(i64)> end = (id) => {{
		round.ended += 1;
		if (round.ended > 1) {{ return; }}
		// The first one that ends takes two more out, and each has its own number and finds a vector without a gap.
		round.seen = list.length;
		list.{call};
		list.{call};
		for item in list {{ if (item.id < 1 || item.id > 4) {{ round.seen = -1; }} }}
	}};
	for (i64 id = 1; id <= 4; id += 1) {{ list.push(Item(id, end)); }}
	list.{call};
	round.left = ids(list);
	list.clear();
	return round;
}}
void run() {{
	Round round = play();
	// Three items end in the calls, and the last one when the list is cleared.
	i64 wrong = round.ended == 4 && round.seen == 3 ? 0 : 1;
	Console.print(f"wrong {{wrong}}, left {{round.left}}");
}}
""")


class WithNothingInIt(Containers):
    """An empty container has no memory, and C allows no copy from an address that is null, not even of no bytes. UBSan
    stops the program at such a copy, with a C library that says so in its headers, as glibc does."""

    def test_every_change_of_an_empty_container(self):
        self.prints(["done"], """Collections.Array Collections.Deque Collections.FlatIntMap Collections.Handle Collections.HandleMap Collections.HandleTable Collections.Heap
                    Collections.IntervalIndex Collections.PersistentMap Collections.WeightedCache Bytes.ByteWriter""", """
void check<T>(T value) {
	HandleTable<T> handles = HandleTable<T>();
	handles.clear();
	handles.remove(Handle<T>());
	handles.remove(handles.insert(value));
	handles.clear();
	for (i64 count = 0; count < 20; count += 1) { handles.insert(value); }

	HandleMap<T, T> beside = HandleMap<T, T>();
	beside.clear();
	beside.remove(handles.handleAt(0));
	beside.reserve(0);
	for (i64 slot = 0; slot < 20; slot += 1) { beside[handles.handleAt(slot)] = value; }
	beside.clear();

	Vector<T>().clear();
	Vector<T>().pop();
	Vector<T>().reverse();
	Vector<T>().reserve(0);
	Vector<T>().resize(0, value);
	Vector<T>().extend(Vector<T>());
	Vector<T>().clone().push(value);
	Vector<T>().slice(0, 0).insert(0, value);
	Vector<T>().sortBy((T a, T b) => 0);
	MemoryRange<T> nothing = Vector<T>().memoryRange();
	nothing.fill(value);
	nothing.copyFrom(nothing.subrange(0, 0));

	Array<T> none = Array<T>(0);
	none.fill(value);
	none.copyRange(0, none.clone(), 0, 0);
	none.slice(0, 0).memoryRange().fill(value);
	Array.fromIterable<T>(none);

	Deque<T> front = Deque<T>();
	front.clear();
	front.popFront();
	front.popBack();
	front.reserve(0);
	front.pushFront(value);
	Deque<T>().pushBack(value);

	Heap<T> heap = Heap<T>((T a, T b) => 0);
	heap.clear();
	heap.pop();
	heap.push(value);

	IntervalIndex<T> spans = IntervalIndex<T>();
	spans.clear();
	spans.queryPoint(0);
	spans.insert(0, 1, value);
	spans.queryPoint(0);

	Map<i64, T> map = Map<i64, T>();
	map.clear();
	map.remove(1);
	map.keys();
	map.values();
	map[1] = value;
	map.remove(1);
	map.clear();
	map[1] = value;

	Set<i64> set = Set<i64>();
	set.clear();
	set.remove(1);
	set.toVector();
	set.unionWith(set).intersectWith(set).differenceWith(set).add(1);

	WeightedCache<i64, T> cache = WeightedCache<i64, T>(4);
	cache.clear();
	cache.remove(1);
	for (i64 key = 0; key < 20; key += 1) { cache.put(key, value); }

	PersistentMap<i64, T> tree = PersistentMap<i64, T>();
	tree.remove(1).entries();
	tree.set(1, value).remove(1).set(2, value);
}
void run() {
	check<i64>(7);
	check<bool>(true);
	check<string>("seven");
	check<Item>(Item(7));
	check<Item?>(null);

	FlatIntMap numbers = FlatIntMap(0);
	numbers.clear();
	numbers.remove(1);
	numbers[1] = 2;

	ByteWriter bytes = ByteWriter();
	bytes.clear();
	bytes.writeBytes(bytes.toMemoryRange());
	bytes.writeString("");
	bytes.writeBytes(bytes.take());
	bytes.toString();
	bytes.writeU8(1);

	StringBuilder text = StringBuilder();
	text.appendBytes("".toBytes());
	text.append(text.toString() + "" + string.fromBytes("".toBytes()));
	text.append("done");
	Console.print(text.toString());
}
""", "cc -fsanitize=undefined -fno-sanitize-recover=undefined")
