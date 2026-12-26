"""The memory of script values that refer to each other. Each program runs on a worker thread.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_scripting_memory
"""

from __future__ import annotations

import unittest

from shared_tools import without_sanitizer
from test_scripting_limits import DEPS, HEADER
from test_stdlib_scripting_structs import _SharedStoreTestCase

RING = ("fn ring(n) { let first = {name: 0}; let last = first; for (let i = 1; i < n; i += 1) { let m = {name: i, back: last};"
        " last.next = m; last = m; } last.next = first; first.back = last; return first; }"
        " fn churn(n) { for (let i = 0; i < n; i += 1) { ring(4); } return n; } ")

PROGRAM = HEADER + f"""
string ringSource() {{ return "{RING}"; }}
""" + """
ScriptEngine engineOf(i64 items) {
	ScriptPermissions permissions = granting(["keep", "close"]);
	permissions.maxInstructions = 100000000;
	permissions.maxMemoryItems = items;
	return ScriptEngine(permissions);
}

void closeEmpty(ScriptEngine engine) {
	engine.close();
	if (engine.memoryItemsUsed != 0) {
		throw StateError(f"close left {engine.memoryItemsUsed} memory items in use");
	}
}

/// Let the script read a text so the collector has a slot to look for in the host's list.
void keepForSearch(ScriptEngine engine, Vector<ScriptValue> list) {
	engine.setGlobal("numbers", ScriptValue.ofList(list));
	if (!list.isEmpty) {
		list[0] = ScriptValue.ofText("first");
		engine.eval("numbers[0]");
	}
}

/// The names of a ring of maps from `first` on, until it comes back to it.
string around(ScriptValue first) {
	StringBuilder names = StringBuilder();
	ScriptValue at = first;
	for (i64 i = 0; i < 20; i += 1) {
		names.append((at.asMap()["name"] || ScriptValue.ofNull()).toString());
		at = at.asMap()["next"] || ScriptValue.ofNull();
		if (at.asMap() === first.asMap()) {
			return names.toString();
		}
	}
	return names.toString() + " and no end";
}

void main() {
	spawn(() => { test(); }).join();
}
"""


class ScriptMemory(_SharedStoreTestCase):
    def program(self, body: str) -> list[str]:
        return self._run(DEPS, PROGRAM + body)

    def test_values_that_only_refer_to_each_other_are_freed(self):
        without_sanitizer("120,000 calls need more than the minute of processor time that a test's program gets")
        lines = self.program("""
string calls(string source) {
	ScriptEngine engine = ScriptEngine();
	engine.eval(source);
	i64 before = engine.memoryItemsUsed;
	i64 most = 0;
	for (i64 i = 0; i < 20000; i += 1) {
		try {
			engine.call("frame", [ScriptValue.ofInt(i)]);
		} catch (ScriptError e) {
			return f"{i} calls, then {e.message()}";
		}
		most = Math.max(most, engine.memoryItemsUsed);
	}
	return most <= 4096 ? "all" : f"{most} items, and {before} at the start";
}

void test() {
	Console.print(calls("fn frame(t) { fn fact(n) { return n <= 1 ? 1 : n * fact(n - 1); } return fact(5); }"));
	Console.print(calls("fn frame(t) { let parent = {name: 'p'}; let child = {parent: parent}; parent.child = child; return t; }"));
	Console.print(calls("fn frame(t) { let a = [t]; a[0] = a; return t; }"));
	Console.print(calls("fn frame(t) { let o = {}; let get = () => o; let set = (v) => { o.value = v; }; set(get); return get().value == get; }"));
	Console.print(calls("let last = null; fn frame(t) { let node = {back: last}; if (last != null) { last.next = node; } last = t % 100 == 0 ? null : node; }"));
	Console.print(calls("fn frame(t) { let xs = range(100); push(xs, xs); try { throw [xs, str(t)]; } catch (e) { return len(e); } }"));
}
""")
        self.assertEqual(lines, ["all"] * 6)

    def test_a_script_gives_the_same_with_any_limit_or_stops_at_it(self):
        """A script links and unlinks 12 objects at random, and prints what it finds. With little memory in reserve a collection
        comes at almost every place that takes memory."""
        script = (
            "let seed = SEED; fn next(n) { seed = (seed * 1103515245 + 12345) % 2147483648; return seed / 65536 % n; }"
            " let table = []; let made = 0;"
            " fn object(links) { made += 1; return {id: made, links: links}; }"
            " for (let i = 0; i < 12; i += 1) { push(table, object([])); }"
            " fn show(o, depth) { if (depth == 0) { return '.'; } let s = str(o.id) + '('; for (let l in o.links) { s = s + show(l, depth - 1); }"
            " if (contains(o, 'pair')) { let p = o.pair(); s = s + '!' + show(p[0], depth - 1) + show(p[1], depth - 1); } return s + ')'; }"
            " fn both(a, b) { return [a, b, {a: a, b: [b, a]}]; }"
            " fn step() { let kind = next(7); let a = table[next(12)]; let b = table[next(12)];"
            " if (kind == 0) { table[next(12)] = object([a, b]); }"
            " if (kind == 1 && len(a.links) < 4) { push(a.links, b); }"
            " if (kind == 2) { a.links = [b, object([a])]; }"
            " if (kind == 3) { a.pair = () => both(b, a); }"
            " if (kind == 4) { let t = both(object([a]), object([b])); t[2].b[0].links[0].links = [t[1], t[0]]; }"
            " if (kind == 5) { let m = {}; for (let k in split('x,y,z', ',')) { m[k + str(next(3))] = object([b, a]); } for (let v in values(m)) { v.links[1] = m[keys(m)[0]]; }"
            " a.links = slice(values(m), 0, 2); }"
            " if (kind == 6) { print(show(a, 3) + str([a.id, b.id])); } }"
            " for (let i = 0; i < 1500; i += 1) { step(); } made")
        lines = self.program(f"""
string outcome(i64 seed, i64 items) {{
	ScriptEngine engine = engineOf(items);
	string said = attempt(engine, source().replace("SEED", f"{{seed}}"));
	StringBuilder all = StringBuilder();
	for line in engine.output() {{ all.append(line); }}
	string text = all.toString();
	closeEmpty(engine);
	return f"{{said}} {{text.length}} {{text.hashCode()}}";
}}

string source() {{ return "{script}"; }}
""" + """
void test() {
	for (i64 seed = 1; seed < 6; seed += 1) {
		string right = outcome(seed, 1000000);
		i64 same = 0;
		i64 stopped = 0;
		for (i64 items = 1000; items <= 4000; items += 150) {
			string got = outcome(seed, items);
			if (got == right) {
				same += 1;
			} else if (got.startsWith("limit: memory")) {
				stopped += 1;
			} else {
				Console.print(f"{items}: {got}, and not {right}");
			}
		}
		Console.print(f"{right.split(" ")[0].length > 2} {same} {stopped}");
	}
}
""")
        self.assertEqual(len(lines), 5, lines)
        for line in lines:
            made, same, stopped = line.split()
            self.assertEqual((made, int(same) + int(stopped)), ("true", 21), lines)
            self.assertGreaterEqual(int(same), 8, lines)

    def test_a_script_gives_the_same_while_a_search_is_under_way(self):
        """600 calls change 12 objects at random, and functions that share variables. In the second engine a search has to go
        through a long list of the host too, so it lasts for many calls."""
        script = (
            "let seed = SEED; fn next(n) { seed = (seed * 1103515245 + 12345) % 2147483648; return seed / 65536 % n; }"
            " let table = []; let made = 0; fn object(links) { made += 1; return {id: made, links: links}; }"
            " for (let i = 0; i < 12; i += 1) { push(table, object([])); }"
            " fn show(o, depth) { if (depth == 0) { return '.'; } let s = str(o.id) + '('; for (let l in o.links) { s = s + show(l, depth - 1); }"
            " if (contains(o, 'get')) { s = s + '?' + show(o.get(), depth - 1); } return s + ')'; }"
            " fn frame() { let kind = next(8); let a = table[next(12)]; let b = table[next(12)];"
            " if (kind == 0) { table[next(12)] = object([a, b]); }"
            " if (kind == 1) { a.links = [b, object([a])]; }"
            " if (kind == 2) { print(show(a, 3)); }"
            " if (kind == 3) { let n = object([a]); a.get = () => n; b.set = (v) => { n = v; }; }"
            " if (kind == 4 && contains(a, 'set')) { a.set(object([b, table[next(12)]])); }"
            " if (kind == 5 && contains(a, 'set') && contains(b, 'get')) { a.set(b.get()); }"
            " if (kind == 6) { let n = object([b]); let ring = {}; let f = () => { let g = () => n; ring.g = g; return g; }; ring.f = f; f();"
            " let more = []; for (let i = 0; i < 20; i += 1) { push(more, [ring, i]); } n = object([a, n]); push(more, more); a.links = [n, ring.g()]; a.links = [n]; }"
            " if (kind == 7) { if (contains(a, 'get')) { let g = a.get; a.get = () => g(); } if (len(show(a, 9)) > 3000) { a.links = []; a.get = () => b; } }"
            " return 0; }")
        lines = self.program(f"""
string outcome(i64 seed, i64 items, i64 numbers) {{
	ScriptEngine engine = engineOf(items);
	Vector<ScriptValue> list = [];
	for (i64 i = 0; i < numbers; i += 1) {{ list.push(ScriptValue.ofInt(i)); }}
	keepForSearch(engine, list);
	engine.eval("{script}".replace("SEED", f"{{seed}}"));
""" + """
	try {
		for (i64 i = 0; i < 600; i += 1) { engine.call("frame", []); }
	} catch (ScriptError e) {
		return e.message();
	}
	StringBuilder all = StringBuilder();
	for line in engine.output() { all.append(line); }
	string text = all.toString();
	closeEmpty(engine);
	return f"{text.length} {text.hashCode()}";
}

void test() {
	for (i64 seed = 1; seed < 9; seed += 1) {
		string right = outcome(seed, 1000000, 0);
		string got = outcome(seed, 8000, 150000);
		Console.print(got == right ? "same" : f"{got}, and not {right}");
	}
}
""")
        self.assertEqual(lines, ["same"] * 8)

    def test_a_clock_may_change_a_list_or_call_the_engine_during_a_search(self):
        lines = self.program("""
void test() {
	Vector<ScriptValue> rows = [];
	for (i64 i = 0; i < 6; i += 1) { rows.push(ScriptValue.ofMap({"n": ScriptValue.ofInt(i)})); }
	Vector<ScriptEngine> engines = [];
	Vector<i64> looks = [0];
	ScriptPermissions permissions = granting([]);
	permissions.maxInstructions = 100000000;
	permissions.maxMemoryItems = 200;
	permissions.limitTime(Duration.fromSeconds(1000), () => {
		looks[0] += 1;
		if (looks[0] % 5 == 0 && rows.length > 2) { rows.pop(); }
		if (looks[0] % 7 == 0 && looks[0] < 700) { engines[0].eval("let a = [1]; push(a, a); 1"); }
		return 0;
	});
	ScriptEngine engine = ScriptEngine(permissions);
	engines.push(engine);
	// A search looks at the clock after it has gone through the rows, because this list comes after them.
	Vector<ScriptValue> numbers = [];
	for (i64 i = 0; i < 8000; i += 1) { numbers.push(ScriptValue.ofInt(i)); }
	engine.setGlobal("numbers", ScriptValue.ofList(numbers));
	ScriptValue? held = engine.getGlobal("numbers");
	engine.setGlobal("numbers", ScriptValue.ofNull());
	engine.setGlobal("rows", ScriptValue.ofList(rows));
	// The rows lead to each other, and nothing but the host's list leads to them.
	engine.eval("fn tie() { let n = len(rows); for (let i = 0; i < n; i += 1) { rows[i].next = rows[(i + 1) % n]; } } tie(); rows = null; 0");
	Console.print(attempt(engine, "let done = 0; for (let i = 0; i < 3000; i += 1) { let a = {}; let b = [a, a, a]; a.b = b; done += 1; } done"));
	Console.print(held == null);
	StringBuilder all = StringBuilder();
	for row in rows {
		all.append((row.asMap()["n"] || ScriptValue.ofNull()).toString());
		all.append((((row.asMap()["next"] || ScriptValue.ofNull()).asMap()["n"]) || ScriptValue.ofNull()).toString());
	}
	Console.print(f"{looks[0] > 20} {all.toString()}");
	rows.clear(); // the clock has them, and they have the engine
}
""")
        self.assertEqual(lines, ["3000", "false", "true 0112"])

    def test_the_search_takes_time_in_proportion_to_what_the_script_allocates(self):
        """With 1,000 maps in use all the time, 20,000 frames that make two maps, first without and then with a cycle."""
        lines = self.program("""
i64 work(string frame) {
	ScriptEngine engine = ScriptEngine();
	engine.eval("let world = []; for (let i = 0; i < 1000; i += 1) { push(world, {i: i}); } fn frame() { " + frame + " }");
	i64 all = 0;
	for (i64 i = 0; i < 20000; i += 1) {
		engine.call("frame", []);
		all += engine.instructionsUsed;
	}
	return all / 20000;
}

void test() {
	Console.print(f"{work("let p = {c: 1}; let c = {p: p}; p.c = 1; return 1;")} {work("let p = {c: 1}; let c = {p: p}; p.c = c; return 1;")}");
}
""")
        without, with_cycle = map(int, lines[0].split())
        self.assertLess(with_cycle, without + 5, lines)


if __name__ == "__main__":
    unittest.main()
