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

    def test_keys_that_are_chosen_to_want_the_same_slot(self):
        # Whoever knows how a hash becomes a slot can send keys that all want the same one, so that each search compares
        # them all. These hashes did that before the map had a seed. The two texts have the same hashCode.
        self.prints(["2000 found, few compared true", "true 9625390261332436968 1 2", "first second third fourth"], "", """
class Key implements IHashable {
	public static i64 compared = 0;
	u64 hash;
	public Key(u64 hash) { self.hash = hash; }
	public u64 hashCode() { return self.hash; }
	public bool operator ==(Key other) {
		Key.compared += 1;
		return self.hash == other.hash;
	}
}
Key chosen(i64 number) {
	u64 mixed = u64(number) * 0xF1DE83E19937733D;
	return Key(mixed ^ (mixed >> 32));
}
void run() {
	Map<Key, i64> map = Map<Key, i64>();
	for (i64 number = 1; number <= 2000; number += 1) { map[chosen(number)] = number; }
	Key.compared = 0;
	i64 found = 0;
	for (i64 number = 1; number <= 2000; number += 1) { found += map[chosen(number)] == number ? 1 : 0; }
	Console.print(f"{found} found, few compared {Key.compared < 10000}");
	string text = "8yn0iYCKYHlIj4-BwPqk";
	string same = "GReLUrM4wMqfg9yzV3KQ";
	Map<string, i64> numbers = {text: 1, same: 2};
	Console.print(f"{text.hashCode() == same.hashCode()} {"foobar".hashCode()} {numbers.getOr(text, 0)} {numbers.getOr(same, 0)}");
	Set<string> words = Set<string>();
	for word in ["first", "second", "third", "first", "fourth"] { words.add(word); }
	string order = "";
	for word in words { order += word + " "; }
	Console.print(order.trim());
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
        # In one of these rounds a collection is due inside the call, and the destructor of an object that was lost adds
        # entries to the same map and removes others. It runs where the call makes an item, and otherwise after the call.
        for call, added, inside in (("map[100] = Item(100, end)", 1, "true"), ("map.remove(3)", 0, "false"),
                                    ("map.clear()", 0, "false"), ("map[3] = Item(103, end)", 1, "true")):
            with self.subTest(call=call):
                self.prints([f"inside {inside}, wrong 0"], "", f"""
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

    def test_a_key_that_adds_another_at_every_comparison(self):
        # The search starts again after each change, and gives up with an error.
        self.prints(["gives up " * 8, "ends " * 8, "in order"], "Collections.WeightedCache", KEY + """
void run() {
	Map<Key, i64> map = Map<Key, i64>();
	Set<Key> set = Set<Key>();
	WeightedCache<Key, i64> cache = WeightedCache<Key, i64>(100000);
	map[Key(1)] = 1;
	set.add(Key(1));
	cache.put(Key(1), 1);
	i64 next = 100;
	bool isInside = false;
	Function<void()> add = () => {
		if (!isInside) {
			isInside = true;
			next += 1;
			map[Key(next)] = 1;
			set.add(Key(next));
			cache.put(Key(next), 1);
			isInside = false;
		}
	};
	Key asks = Key(2);
	Vector<Function<void()>> calls = [
		() => { map.has(asks); }, () => { map[asks] = 5; }, () => { map.remove(asks); }, () => { set.has(asks); },
		() => { set.add(asks); }, () => { cache.get(asks); }, () => { cache.put(asks, 5); }, () => { cache.remove(asks); }
	];
	asks.atEqual = add;
	tell(calls);
	asks.atEqual = null;
	asks.atHash = add;
	tell(calls);
	i64 last = 0;
	for key, value in map {
		if (key.id > 2 && key.id <= last) { Console.print("wrong"); }
		last = key.id == 2 ? last : key.id;
	}
	Console.print("in order");
}
void tell(Vector<Function<void()>> calls) {
	StringBuilder out = StringBuilder();
	for call in calls {
		try {
			call();
			out.append("ends ");
		} catch (StateError error) {
			out.append("gives up ");
		}
	}
	Console.print(out.toString());
}
""")

    def test_a_key_that_replaces_a_value_whose_destructor_clears_the_map(self):
        self.prints(["nothing, 0 entries"], "", KEY + """
void run() {
	Map<Key, Item> map = Map<Key, Item>();
	for (i64 id = 0; id < 6; id += 1) { map[Key(id)] = Item(id); }
	map[Key(1)] = Item(1, (id) => { map.clear(); });
	Key asks = Key(3);
	asks.atEqual = () => {
		asks.atEqual = null;
		map[Key(1)] = Item(2);
	};
	Item? got = map[asks];
	Console.print(f"{got == null ? "nothing" : "something"}, {map.length} entries");
}
""")

    def test_a_search_compares_a_key_only_when_the_hash_is_the_same(self):
        self.prints(["1000 0"], "", KEY + """
void run() {
	Map<Key, i64> map = Map<Key, i64>();
	for (i64 id = 0; id < 1000; id += 1) { map[Key(id, 1000000)] = id; }
	Key.compared = 0;
	for (i64 id = 0; id < 1000; id += 1) { map.has(Key(id, 1000000)); }
	i64 found = Key.compared;
	for (i64 id = 1000; id < 2000; id += 1) { map.has(Key(id, 1000000)); }
	Console.print(f"{found} {Key.compared - found}");
}
""")

    def test_a_cache_that_is_used_from_inside_stays_within_its_weight(self):
        # `onEvict`, `==` and the destructor of a value put, remove and clear while `put` makes room.
        self.prints(["over 0, whole true, inside true"], "Collections.WeightedCache Math.Random", KEY + """
void run() {
	SplitMix64 random = SplitMix64(7);
	WeightedCache<Key, Item> cache = WeightedCache<Key, Item>(20);
	i64 depth = 0;
	i64 over = 0;
	i64 calls = 0;
	Function<void()>? change = null;
	change = () => {
		calls += 1;
		if (cache.totalWeight > cache.maxWeight) { over += 1; }
		if (depth < 3) {
			depth += 1;
			i64 action = random.nextRange(0, 20);
			i64 id = random.nextRange(0, 40);
			if (action < 12) { cache.put(Key(id, 5), Item(id, (ended) => { Function<void()>? call = change; if (call != null) { call(); } }), random.nextRange(0, 9)); }
			else if (action < 17) { cache.remove(Key(id, 5)); }
			else if (action < 19) { cache.get(Key(id, 5)); }
			else if (random.nextRange(0, 10) == 0) { cache.clear(); }
			depth -= 1;
		}
	};
	cache.onEvict = (key, value) => { Function<void()>? call = change; if (call != null) { call(); } };
	bool isWhole = true;
	for (i64 step = 0; step < 6000; step += 1) {
		Key asks = Key(random.nextRange(0, 40), 5);
		asks.atEqual = step % 3 == 0 ? change : null;
		try {
			cache.put(asks, Item(asks.id), random.nextRange(0, 22));
		} catch (StateError error) {
			// It was changed at a hundred comparisons in a row.
		}
		asks.atEqual = null;
		if (cache.totalWeight > cache.maxWeight) { over += 1; }
		i64 seen = 0;
		for (i64 id = 0; id < 40; id += 1) {
			Item? item = cache.peek(Key(id, 5));
			if (item != null) { seen += 1; }
		}
		isWhole = isWhole && seen == cache.length;
	}
	change = null;
	cache.onEvict = null;
	// Everything but the last entry has to go, in whatever order it was used.
	cache.put(Key(100), Item(100), 20);
	isWhole = isWhole && cache.length == 1 && cache.totalWeight == 20;
	Console.print(f"over {over}, whole {isWhole}, inside {calls > 10000}");
}
""")

    def test_entries_that_are_added_while_clear_ends_the_others(self):
        # Each of the 30 values that end adds two entries, which the container keeps, and no value ends twice or never.
        self.prints(["map 60, made 90, ended 30, wrong 0", "cache 60, made 90, ended 30, wrong 0", "all ended"],
                    "Collections.WeightedCache", """
class Counts {
	public static i64 made = 0;
	public static i64 ended = 0;
}
void play(string name, Function<void(i64, Item)> put, Function<Item?(i64)> get, Function<void()> clear, Function<i64()> length) {
	Counts.made = 0;
	Counts.ended = 0;
	i64 wrong = 0;
	for (i64 id = 0; id < 30; id += 1) {
		Counts.made += 1;
		put(id, Item(id, (ended) => {
			Counts.ended += 1;
			for (i64 next = ended + 100; next <= ended + 200; next += 100) {
				Counts.made += 1;
				put(next, Item(next, (last) => { Counts.ended += 1; }));
			}
		}));
	}
	clear();
	for (i64 id = 0; id < 30; id += 1) {
		if (get(id) != null || idOf(get(id + 100)) != id + 100 || idOf(get(id + 200)) != id + 200) { wrong += 1; }
	}
	Console.print(f"{name} {length()}, made {Counts.made}, ended {Counts.ended}, wrong {wrong}");
}
void run() {
	Map<i64, Item> map = {};
	play("map", (key, item) => { map[key] = item; }, (key) => map[key], () => { map.clear(); }, () => map.length);
	map.clear();
	bool isAll = Counts.ended == 90;
	WeightedCache<i64, Item> cache = WeightedCache<i64, Item>(1000);
	play("cache", (key, item) => { cache.put(key, item); }, (key) => cache[key], () => { cache.clear(); }, () => cache.length);
	cache.clear();
	Console.print(isAll && Counts.ended == 90 ? "all ended" : "not all ended");
}
""")

    def test_a_cache_matches_a_simple_model(self):
        self.prints(["wrong 0"], "Collections.WeightedCache Math.Random", """
class Entry {
	public i64 key;
	public i64 value;
	public i64 weight;
	public Entry(i64 key, i64 value, i64 weight) { self.key = key; self.value = value; self.weight = weight; }
}
void run() {
	i64 wrong = 0;
	Vector<i64> budgets = [3, 30, 200];
	for budget in budgets {
		SplitMix64 random = SplitMix64(u64(budget));
		WeightedCache<i64, i64> cache = WeightedCache<i64, i64>(budget);
		StringBuilder evicted = StringBuilder();
		cache.onEvict = (key, value) => { evicted.append(f"{key}={value} "); };
		// The entry that was used last is the last one.
		Vector<Entry> model = [];
		for (i64 step = 0; step < 40000; step += 1) {
			i64 key = random.nextRange(0, budget * 2);
			i64 at = -1;
			i64 used = 0;
			for (i64 index = 0; index < model.length; index += 1) {
				if (model[index].key == key) { at = index; }
				used += model[index].weight;
			}
			i64 action = random.nextRange(0, 100);
			if (used != cache.totalWeight || model.length != cache.length || cache.has(key) != (at >= 0)) { wrong += 1; }
			if (action < 55) {
				i64 weight = random.nextRange(0, action == 0 ? budget + 3 : 4);
				if (at >= 0) { used -= model.removeAt(at).weight; }
				StringBuilder expected = StringBuilder();
				if (weight <= budget) {
					while (used + weight > budget) {
						Entry entry = model.removeAt(0);
						used -= entry.weight;
						expected.append(f"{entry.key}={entry.value} ");
					}
					model.push(Entry(key, step, weight));
				}
				evicted.clear();
				if (cache.put(key, step, weight) != (weight <= budget) || evicted.toString() != expected.toString()) { wrong += 1; }
			} else if (action < 90) {
				i64? value = cache.get(key);
				if ((value != null) != (at >= 0) || (at >= 0 && value != model[at].value)) { wrong += 1; }
				if (at >= 0) { model.push(model.removeAt(at)); }
			} else if (action < 99) {
				i64? value = cache.remove(key);
				if ((value != null) != (at >= 0)) { wrong += 1; }
				if (at >= 0) { model.removeAt(at); }
			} else if (random.nextRange(0, 20) == 0) {
				cache.clear();
				model.clear();
			}
		}
	}
	Console.print(f"wrong {wrong}");
}
""")

    def test_containers_of_a_cycle_that_ends(self):
        # The collector runs the destructors of a cycle one after another, and the keys or the values can end first.
        self.prints(["165 destructors, wrong 0"], "Collections.FlatIntMap Collections.WeightedCache", """
class Table {
	public Map<i64, Item> map = {};
	public Set<string> set = Set<string>();
	public WeightedCache<i64, Item> cache = WeightedCache<i64, Item>(40);
	public FlatIntMap flat = FlatIntMap();
	public Vector<Cell> cells = [];
}
class Cell {
	Table table;
	i64 id;
	public static i64 ended = 0;
	public static i64 wrong = 0;
	public Cell(Table table, i64 id) {
		self.table = table;
		self.id = id;
		self.fill();
	}
	void fill() {
		self.table.map[self.id] = Item(self.id);
		self.table.set.add(f"{self.id}");
		self.table.cache.put(self.id, Item(self.id));
		self.table.flat.put(self.id, self.id);
	}
	bool isWrong(Item? item) { return item != null && item.id != self.id; }
	~Cell() {
		Cell.ended += 1;
		try {
			Table table = self.table;
			if (self.isWrong(table.map[self.id]) || self.isWrong(table.cache[self.id])) { Cell.wrong += 1; }
			if (self.id % 3 == 0) {
				table.map.remove(self.id);
				table.set.remove(f"{self.id}");
				table.cache.remove(self.id);
				table.flat.remove(self.id);
			}
			self.fill();
			if (table.map[self.id] == null || table.cache[self.id] == null || !table.set.has(f"{self.id}")
				|| table.flat[self.id] != self.id) { Cell.wrong += 1; }
			for key, value in table.map { if (value.id != key) { Cell.wrong += 1; } }
			if (self.id % 4 == 0) {
				table.map.clear();
				table.set.clear();
				table.cache.clear();
			}
		} catch (IError error) {
			Cell.wrong += 1;
		}
	}
}
void make(i64 count) {
	Table table = Table();
	for (i64 id = 0; id < count; id += 1) { table.cells.push(Cell(table, id)); }
}
void run() {
	Vector<i64> counts = [1, 4, 8, 9, 13, 30, 100];
	for count in counts {
		make(count);
		Runtime.collectCycles();
	}
	Console.print(f"{Cell.ended} destructors, wrong {Cell.wrong}");
}
""")

    def test_a_collection_that_is_due_anywhere_in_a_call(self):
        # For each number of candidates it is due at another place in the call. It runs where the call makes an object,
        # and there the destructor of an object that was lost changes the container. Then every entry is there once.
        changes = {
            "clear": "map.clear();", "add": "for (i64 id = 200; id < 260; id += 1) { PUT; }",
            "remove": "for (i64 id = 0; id < 12; id += 2) { map.remove(KEY); }",
            "replace": "for (i64 id = 0; id < 12; id += 1) { PUT; }",
        }
        calls = {
            "get": "GET;", "has": "map.has(KEY);", "update": "PUT;", "new": "id = 300; PUT;", "remove": "map.remove(KEY);",
            "remove the last": "id = size - 1; map.remove(KEY);", "clear": "map.clear();",
        }
        kinds = {
            "Map<i64, Item>": ("id", "map[id] = Item(id)", "Item? got = map[id]"),
            "Set<Key>": ("Key(id, 7)", "map.add(Key(id, 7))", "map.get(0)"),
            "WeightedCache<i64, Item>": ("id", "map.put(id, Item(id))", "Item? got = map.get(id)"),
        }
        code, uses = [], []
        for kind, (key, put, get) in kinds.items():
            made = f"{kind}(50)" if "Cache" in kind else f"{kind}()"
            for change in changes.values():
                for call in calls.values():
                    name = f"case{len(uses)}"
                    uses.append(f"\tplay((candidates, size) => {name}(candidates, size));\n")
                    text = f"""
void {name}(i64 candidates, i64 size) {{
	{kind} map = {made};
	for (i64 id = 0; id < size; id += 1) {{ PUT; }}
	for (i64 id = 4; id < size - 1; id += 2) {{ map.remove(KEY); }}
	State.isOn = false;
	Vector<Item> others = [];
	for (i64 index = 0; index < candidates; index += 1) {{ others.push(Item(0)); }}
	lose(Item(0));
	Runtime.collectCycles();
	lose(Item(0, (ended) => {{ if (State.isOn) {{ State.isOn = false; State.inside += 1; {change} }} }}));
	for (i64 index = 0; index < candidates; index += 1) {{ others.push(others[index]); }}
	State.isOn = true;
	i64 id = 3;
	{call}
	State.isOn = false;
	i64 seen = 0;
	for (id = 0; id <= 300; id += 1) {{ if (map.has(KEY)) {{ seen += 1; }} }}
	if (seen != map.length) {{ State.wrong += 1; }}
}}"""
                    code.append(text.replace("PUT", put).replace("GET", get).replace("KEY", key))
        self.prints(["inside true, wrong 0"], "Collections.WeightedCache", KEY + """
class State {
	public static bool isOn = false;
	public static i64 inside = 0;
	public static i64 wrong = 0;
}
void lose(Item item) { item.other = item; }
void play(Function<void(i64, i64)> one) {
	Vector<i64> sizes = [8, 13];
	for size in sizes {
		for (i64 candidates = 225; candidates < 256; candidates += 1) { one(candidates, size); }
	}
}
void run() {
""" + "".join(uses) + """	Console.print(f"inside {State.inside > 100}, wrong {State.wrong}");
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

    def test_a_hash_that_throws_loses_no_key(self):
        self.prints(["thrown true, wrong 0"], "Collections.WeightedCache", self.THROWING + """
/// Adds a key to `count` others while the hash throws at each call in turn. Then all of them are there.
i64 play(i64 count, Function<(Function<void(Key)>, Function<bool(Key)>)()> make) {
	i64 wrong = 0;
	for (i64 at = 1; at < 40; at += 1) {
		var (add, has) = make();
		for (i64 id = 0; id < count; id += 1) { add(Key(id)); }
		Hash.calls = 0;
		Hash.throwsAt = at;
		bool hasThrown = false;
		try {
			add(Key(count));
		} catch (StateError error) {
			hasThrown = true;
		}
		Hash.throwsAt = 0;
		for (i64 id = 0; id < count; id += 1) { if (!has(Key(id))) { wrong += 1; } }
		if (has(Key(count)) == hasThrown) { wrong += 1; }
		add(Key(count));
		for (i64 id = 0; id <= count; id += 1) { if (!has(Key(id))) { wrong += 1; } }
		if (!hasThrown) { break; }
		Hash.thrown += 1;
	}
	return wrong;
}
void run() {
	i64 wrong = 0;
	for (i64 count = 0; count < 30; count += 1) {
		wrong += play(count, () => {
			Map<Key, i64> map = {};
			return ((Key key) => { map[key] = key.id; }, (Key key) => map[key] == key.id);
		});
		wrong += play(count, () => {
			Set<Key> set = Set<Key>();
			return ((Key key) => { set.add(key); }, (Key key) => set.has(key));
		});
		wrong += play(count, () => {
			WeightedCache<Key, i64> cache = WeightedCache<Key, i64>(100);
			return ((Key key) => { cache.put(key, key.id); }, (Key key) => cache.peek(key) == key.id);
		});
	}
	Console.print(f"thrown {Hash.thrown > 90}, wrong {wrong}");
}
""")

    def test_a_key_whose_hash_changes_gets_lost_and_nothing_else(self):
        self.prints(["wrong 0"], "Collections.WeightedCache", self.THROWING + """
void run() {
	i64 wrong = 0;
	Vector<i64> salts = [1, -1, 7, 77, 1000, i64(1) << 40];
	for (i64 size = 1; size <= 20; size += 1) {
		for (i64 changed = 0; changed < size; changed += 1) {
			for salt in salts {
				WeightedCache<Key, i64> cache = WeightedCache<Key, i64>(size + 1);
				Map<Key, i64> map = {};
				Set<Key> set = Set<Key>();
				Vector<Key> keys = [];
				for (i64 id = 0; id < size; id += 1) {
					keys.push(Key(id));
					cache.put(keys[id], id);
					map[keys[id]] = id;
					set.add(keys[id]);
				}
				keys[changed].salt = salt;
				// The table grows, and then the cache lets the first entries go, the changed one among them.
				for (i64 id = size; id < size * 3 + 10; id += 1) {
					keys.push(Key(id));
					cache.put(keys[id], id);
					map[keys[id]] = id;
					set.add(keys[id]);
					if (id == size + 1) { keys[changed].salt = salt * 3; }
					for (i64 other = 0; other <= id; other += 1) {
						i64? cached = cache.peek(keys[other]);
						i64? mapped = map[keys[other]];
						if (cached != null && cached != other || mapped != null && mapped != other) { wrong += 1; }
						if (other != changed && (mapped == null || !set.has(keys[other]) || (cached != null) != (other >= id - size))) { wrong += 1; }
					}
				}
				if (cache.length != size + 1 || cache.totalWeight != size + 1) { wrong += 1; }
			}
		}
	}
	Console.print(f"wrong {wrong}");
}
""")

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
