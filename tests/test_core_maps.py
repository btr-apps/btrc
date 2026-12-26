"""`Map`, `Set` and `WeightedCache`, which share one table of keys, against simple models and against the program's code.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_core_maps
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from test_core_containers import Containers  # noqa: E402


# A key that counts how often it is compared, and runs what a test gives it.
KEY = """
class Key implements IHashable {
	public static i64 compared = 0;
	public i64 id;
	i64 hashes;
	public Function<void()>? atEqual = null;
	public Function<void()>? atHash = null;
	/// Keys have `hashes` different hashes.
	public Key(i64 id, i64 hashes = 1) {
		self.id = id;
		self.hashes = hashes;
	}
	public u64 hashCode() {
		Function<void()>? call = self.atHash;
		if (call != null) { call(); }
		return u64(self.id % self.hashes);
	}
	public bool operator ==(Key other) {
		Key.compared += 1;
		Function<void()>? call = self.atEqual || other.atEqual;
		if (call != null) { call(); }
		return self.id == other.id;
	}
}
"""


class TheProgramInside(Containers):
    """Code of the program that a call of a container runs, and that uses the same container."""

    def test_a_destructor_that_changes_the_container_where_a_call_makes_its_operand(self):
        # The key or the value that a call is given is made by a function that ends another object, whose destructor changes
        # the same container. Then every entry is there once.
        changes = {
            "clear": "map.clear();", "add": "for (i64 id = 200; id < 260; id += 1) { PUT; }",
            "remove": "for (i64 id = 0; id < 12; id += 2) { map.remove(KEY); }",
            "replace": "for (i64 id = 0; id < 12; id += 1) { PUT; }",
        }
        calls = {
            "get": "GET;", "has": "map.has(after(held, KEY));", "update": "ADD;", "new": "id = 300; ADD;",
            "remove": "map.remove(after(held, KEY));", "remove the last": "id = size - 1; map.remove(after(held, KEY));",
            "clear": "after(held, map).clear();",
        }
        kinds = {
            "Map<i64, Item>": ("id", "map[id] = Item(id)", "map[id] = after(held, Item(id))", "Item? got = map[after(held, id)]"),
            "Set<Key>": ("Key(id, 7)", "map.add(Key(id, 7))", "map.add(after(held, Key(id, 7)))",
                         "Key? got = after(held, map).length > 0 ? map.get(0) : null"),
            "WeightedCache<i64, Item>": ("id", "map.put(id, Item(id))", "map.put(id, after(held, Item(id)))",
                                         "Item? got = map[after(held, id)]"),
        }
        code, uses = [], []
        for kind, (key, put, add, get) in kinds.items():
            made = f"{kind}(50)" if "Cache" in kind else f"{kind}()"
            for change in changes.values():
                for call in calls.values():
                    name = f"case{len(uses)}"
                    uses.append(f"\tplay((size) => {name}(size));\n")
                    text = f"""
void {name}(i64 size) {{
	{kind} map = {made};
	for (i64 id = 0; id < size; id += 1) {{ PUT; }}
	for (i64 id = 4; id < size - 1; id += 2) {{ map.remove(KEY); }}
	Held held = Held(Item(0, (ended) => {{ State.inside += 1; {change} }}));
	i64 id = 3;
	{call}
	i64 seen = 0;
	for (id = 0; id <= 300; id += 1) {{ if (map.has(KEY)) {{ seen += 1; }} }}
	if (seen != map.length) {{ State.wrong += 1; }}
}}"""
                    code.append(text.replace("PUT", put).replace("ADD", add).replace("GET", get).replace("KEY", key))
        self.prints([f"inside {2 * len(uses)}, wrong 0"], "Collections.WeightedCache", KEY + """
class Held {
	public Item? item;
	public Held(Item item) { self.item = item; }
}
class State {
	public static i64 inside = 0;
	public static i64 wrong = 0;
}
/// Gives `value` back, and ends the object that changes the container before that.
T after<T>(Held held, T value) {
	held.item = null;
	return value;
}
void play(Function<void(i64)> one) {
	Vector<i64> sizes = [8, 13];
	for size in sizes { one(size); }
}
void run() {
""" + "".join(uses) + """	Console.print(f"inside {State.inside}, wrong {State.wrong}");
}
""" + "\n".join(code))

    THROWING = """
/// Which call of `hashCode` throws, counted from 1.
class Hash { public static i64 calls = 0; public static i64 throwsAt = 0; public static i64 thrown = 0; }
class Key implements IHashable {
	public i64 id;
	public i64 salt = 0;
	public Key(i64 id) { self.id = id; }
	public u64 hashCode() {
		Hash.calls += 1;
		if (Hash.calls == Hash.throwsAt) { throw StateError("no hash"); }
		return u64(self.id + self.salt);
	}
	public bool operator ==(Key other) { return self.id == other.id; }
}
"""

    def test_every_evicted_entry_is_heard_of_when_a_hash_throws(self):
        self.prints(["thrown true, wrong 0, 0 left"], "Collections.WeightedCache", self.THROWING + """
class Value {
	public static i64 live = 0;
	public Value() { Value.live += 1; }
	~Value() { Value.live -= 1; }
}
void run() {
	i64 wrong = 0;
	i64 thrown = 0;
	for (i64 weight = 1; weight <= 5; weight += 1) {
		for (i64 at = 1; at < 10; at += 1) {
			i64 heard = 0;
			i64 before = Value.live;
			WeightedCache<Key, Value> cache = WeightedCache<Key, Value>(5, (Key key, Value value) => { heard += 1; });
			for (i64 id = 0; id < 5; id += 1) { cache.put(Key(id), Value()); }
			Hash.calls = 0;
			Hash.throwsAt = at;
			try {
				cache.put(Key(9), Value(), weight);
			} catch (StateError error) {
				thrown += 1;
			}
			Hash.throwsAt = 0;
			if (heard != cache.evictions || Value.live - before != cache.length) { wrong += 1; }
			cache.clear();
			if (Value.live != before) { wrong += 1; }
		}
	}
	Console.print(f"thrown {thrown > 5}, wrong {wrong}, {Value.live} left");
}
""")


if __name__ == "__main__":
    unittest.main()
