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

    def test_what_the_host_still_has_stays_as_it_is(self):
        lines = self.program("""
void test() {
	ScriptEngine engine = engineOf(2000);
	engine.eval(ringSource());
	string churn = "churn(500)";

	// A value, whose neighbours only refer to each other.
	ScriptValue ring = engine.eval("ring(5)");
	Console.print(f"{engine.eval(churn)} {around(ring)}");

	// The list in a value, without the value.
	Vector<ScriptValue> list = engine.eval("fn own() { let a = [7, 8]; push(a, a); return a; } own()").asList();
	engine.eval(churn);
	Console.print(f"{list.length} {list[0]} {list[2].asList() === list}");

	// A list and a map of the host.
	Vector<ScriptValue> mine = [engine.eval("ring(3)")];
	Map<string, ScriptValue> named = {"ring": engine.eval("ring(2)")};
	engine.eval(churn);
	Console.print(f"{around(mine[0])} {around(named["ring"] || ScriptValue.ofNull())}");

	// A function, and the variables that it shares with another one.
	ScriptValue count = engine.eval("fn counter() { let n = {count: 0}; let up = () => { n.count += 1; return n.count; }; n.up = up; return up; } counter()");
	engine.eval(churn);
	engine.setGlobal("up", count);
	Console.print(engine.eval("up(); up() + 40").toString());

	// Two values of one list of the host are still one list, when the host has only what leads to them.
	ScriptValue pair = ScriptValue.ofNull();
	{
		Vector<ScriptValue> shared = [ScriptValue.ofInt(1), ScriptValue.ofNull()];
		engine.eval("fn pairOf(a, b) { let p = {a: a, b: b}; a[1] = p; return {pair: p}; }");
		pair = engine.call("pairOf", [ScriptValue.ofList(shared), ScriptValue.ofList(shared)]);
	}
	engine.eval(churn);
	engine.setGlobal("held", pair);
	Console.print(engine.eval("held.pair.a[0] = 9; held.pair.b[0]").toString());

	// A host function has its arguments and what it keeps, while the script that it calls frees others.
	Vector<ScriptValue> kept = [];
	engine.registerHostFunction("keep", (args) => {
		kept.push(args[0]);
		engine.call("churn", [ScriptValue.ofInt(300)]);
		return args[1];
	});
	Console.print(f"{around(engine.eval("keep(ring(3), ring(4))"))} {around(kept[0])}");
	engine.registerHostFunction("keep", (args) => ScriptValue.ofNull());

	// The lists inside a list of the host that a script has linked to each other.
	{
		Vector<ScriptValue> rows = [];
		for (i64 i = 0; i < 3; i += 1) { rows.push(ScriptValue.ofMap({"name": ScriptValue.ofInt(i)})); }
		engine.setGlobal("rows", ScriptValue.ofList(rows));
	}
	ScriptValue row = engine.eval("rows[0].next = rows[1]; rows[1].next = rows[2]; rows[2].next = rows[0]; let row = rows[1]; rows = null; row");
	engine.eval("row = null");
	engine.eval(churn);
	Console.print(around(row));
}
""")
        self.assertEqual(lines, ["500 01234", "3 7 true", "012 01", "42", "9", "0123 012", "120"])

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

    def test_a_search_leaves_the_variables_of_functions_that_are_in_use(self):
        """A search has gone through a function that is in use, or started before there was one. Then its variable gets an
        object that the search never sees, since it was in a list at the end of the search. Another function has the same
        variable, and nothing refers to that one. The variable has to keep its object: for a function in a list (`pairs`), in
        a call that is running (`locals`), and in a function that runs and is nowhere else (`runs`)."""
        hide = "let hide = () => { let r = {}; r.f = () => [v, r]; return 0; }; hide(); hide = 0;"
        check = "waste(n); v = take(); let id = v.id; waste(n); return v.id == id;"
        first = ("let late = []; let made = 0; let taken = 0; for (let i = 0; i < 200; i += 1) { push(late, {id: made}); made += 1; }")
        second = (
            "fn take() { let at = taken % 200; let x = late[at]; late[at] = {id: made}; made += 1; taken += 1; return x; }"
            " fn waste(n) { for (let i = 0; i < n; i += 1) { let r = {}; r.r = r; } return n; }"
            f" fn pair(n) {{ let v = 0; {hide} waste(n); return {{get: () => v, set: (x) => {{ v = x; return x.id; }}}}; }}"
            f" fn local(n) {{ let v = 0; {hide} {check} }} fn locals(n) {{ return local(n); }}"
            f" fn running(n) {{ let v = 0; {hide} return () => {{ {check} }}; }} fn runs(n) {{ return running(n)(); }}"
            " let all = []; fn pairs(n) { all = []; for (let i = 0; i < 300; i += 1) { push(all, {pair: pair(n), id: 0 - 1});"
            " if (i >= 20) { let p = all[i - 20]; p.id = p.pair.set(take()); } } waste(4000);"
            " for (let i = 0; i < 280; i += 1) { if (all[i].pair.get().id != all[i].id) { return false; } } return true; }")
        lines = self.program(f"""
string outcome(string name, i64 size, i64 calls) {{
	ScriptEngine engine = engineOf(20000);
	Vector<ScriptValue> list = [];
	for (i64 i = 0; i < 100000; i += 1) {{ list.push(ScriptValue.ofInt(i)); }}
	engine.eval("{first}");
	keepForSearch(engine, list);
	engine.eval("{second}");
""" + """
	i64 right = 0;
	for (i64 i = 0; i < calls; i += 1) {
		try {
			right += engine.call(name, [ScriptValue.ofInt(size)]).asBool() ? 1 : 0;
		} catch (ScriptError e) {
			return f"{name} {size}: {e.message()}";
		}
	}
	return f"{name} {size}: {right}";
}

void test() {
	Console.print(outcome("pairs", 10, 2));
	Console.print(outcome("pairs", 25, 2));
	for size in [i64(1500), 2000, 3000] {
		Console.print(outcome("locals", size, 5));
		Console.print(outcome("runs", size, 5));
	}
}
""")
        self.assertEqual(lines, ["pairs 10: 2", "pairs 25: 2", *(f"{name} {size}: 5" for size in (1500, 2000, 3000) for name in ("locals", "runs"))])

    def test_closing_an_engine_frees_what_the_host_has_let_go(self):
        lines = self.program("""
import Library.Core.Memory.WeakRef;

WeakRef<Vector<ScriptValue>> cycleIn(ScriptEngine engine) {
	return WeakRef<Vector<ScriptValue>>(engine.eval("fn own() { let a = [1]; let f = () => a; a[0] = f; return a; } let kept = own(); kept").asList());
}

WeakRef<Vector<ScriptValue>> dropped() {
	return cycleIn(ScriptEngine());
}

string failing(ScriptEngine engine, string source) {
	try {
		return engine.eval(source).toString();
	} catch (StateError e) {
		return e.text;
	}
}

void test() {
	// A host function refers to its engine, which therefore never ends by itself.
	ScriptEngine engine = engineOf(2000);
	engine.eval(ringSource());
	engine.registerHostFunction("close", (args) => { engine.close(); return ScriptValue.ofNull(); });
	WeakRef<Vector<ScriptValue>> cycle = cycleIn(engine);
	Console.print(f"{cycle.value != null} {failing(engine, "1; close(); 2")} {failing(engine, "3")}");
	ScriptValue ring = engine.eval("print('line'); ring(4)");
	engine.close();
	Console.print(f"{cycle.value != null} {engine.memoryItemsUsed > 0} {around(ring)} {engine.output().length} {engine.getGlobal("kept") == null}");
	Console.print(failing(engine, "1"));
	ring = ScriptValue.ofNull();
	engine.close();
	Console.print(engine.memoryItemsUsed);
	// An engine that nothing refers to closes itself.
	Console.print(dropped().value != null);

	// Only a global first defined by the script counts. Closing twice leaves the list the host still has.
	ScriptEngine mixed = ScriptEngine();
	mixed.setGlobal("given", ScriptValue.ofInt(7));
	ScriptValue held = mixed.eval("[given]");
	i64 listItems = mixed.memoryItemsUsed;
	mixed.eval("let own = given;");
	mixed.setGlobal("own", ScriptValue.ofInt(8));
	Console.print(mixed.memoryItemsUsed == listItems + 1);
	mixed.close();
	Console.print(f"{mixed.getGlobal("given") == null} {mixed.getGlobal("own") == null} {mixed.memoryItemsUsed == listItems}");
	mixed.close();
	Console.print(f"{mixed.memoryItemsUsed == listItems} {held.asList()[0]}");
}
""")
        self.assertEqual(lines, ["true a script is running 3", "false true 0123 0 true", "the script engine is closed",
                                 "0", "false", "true", "true true true", "true 7"])

    def test_a_limit_stops_the_search_and_leaves_everything_as_it_was(self):
        lines = self.program("""
void test() {
	Vector<i64> looks = [0, 0];
	ScriptPermissions permissions = granting([]);
	permissions.maxInstructions = 10000000;
	permissions.maxMemoryItems = 90000;
	permissions.limitTime(Duration.fromMillis(10), () => { looks[0] += looks[1]; return looks[0] * 1000000; });
	ScriptEngine engine = ScriptEngine(permissions);
	engine.eval("let all = []; for (let i = 0; i < 20000; i += 1) { push(all, [i]); all[i][0] = i % 2 == 0 ? all : i; } fn check() { let sum = 0; for (let x in all) { sum += x[0] == all ? 1 : 2; } return sum; }");
	looks[1] = 1;
	Console.print(attempt(engine, "let more = range(40000)"));
	i64 stopped = looks[0];
	looks[1] = 0;
	Console.print(f"{stopped < 20} {engine.eval("len(all)")} {engine.eval("all[7][0] + len(all[6][0])")}");
	engine.eval("all = null");
	Console.print(attempt(engine, "len(range(40000))"));
}
""")
        self.assertEqual(lines, ["limit: time limit exceeded (10ms)", "true 20000 20007", "40000"])

    def test_a_search_that_costs_more_than_a_call_may_use_goes_on_in_the_next_one(self):
        lines = self.program("""
ScriptPermissions limits(i64 instructions, i64 items) {
	ScriptPermissions permissions = ScriptPermissions();
	permissions.maxInstructions = instructions;
	permissions.maxMemoryItems = items;
	return permissions;
}

/// Calls `frame` many times, and says how many worked, or which was the first that didn't.
string calls(ScriptEngine engine, i64 count, i64 expected) {
	for (i64 i = 0; i < count; i += 1) {
		try {
			i64 result = engine.call("frame", [ScriptValue.ofInt(i)]).asInt();
			if (result != expected) { return f"call {i} gave {result}"; }
		} catch (ScriptError e) {
			return f"{i} calls, then {e.message()}";
		}
	}
	return f"all {count} calls";
}

void test() {
	// Everything stays in use, and there is room for it.
	ScriptEngine growing = ScriptEngine(limits(1000, 1000000));
	growing.eval("let world = []; fn frame(t) { for (let i = 0; i < 10; i += 1) { push(world, {id: i}); } return 1; }");
	Console.print(calls(growing, 1500, 1));

	// A scan would cost more than a call may use. The host's numbers have no script references.
	Vector<ScriptValue> numbers = [];
	for (i64 i = 0; i < 400000; i += 1) { numbers.push(ScriptValue.ofInt(i)); }
	ScriptEngine reading = ScriptEngine(limits(20000, 10000));
	reading.setGlobal("numbers", ScriptValue.ofList(numbers));
	reading.eval("fn frame(t) { return len(range(4200)); }");
	Console.print(calls(reading, 100, 4200));

	// Each call leaves a ring behind. When there is no more room a call has to end the search, or gets on with it at least.
	ScriptEngine rings = ScriptEngine(limits(1000, 3000));
	keepForSearch(rings, numbers);
	rings.eval(ringSource());
	rings.eval("fn frame(t) { ring(10); return 1; }");
	i64 worked = 0;
	i64 stopped = 0;
	i64 most = 0;
	for (i64 i = 0; i < 1500; i += 1) {
		try {
			rings.call("frame", [ScriptValue.ofInt(i)]);
			worked += 1;
			stopped = 0;
		} catch (ScriptBudgetError e) {
			stopped += 1;
			most = Math.max(most, stopped);
		}
	}
	Console.print(worked > 500 && most < 100 ? "goes on" : f"{worked} calls, and {most} in a row stopped");
}
""")
        self.assertEqual(lines, ["all 1500 calls", "all 100 calls", "goes on"])

    def test_a_text_for_another_engine_stays_while_the_next_one_comes(self):
        lines = self.program("""
void test() {
	// There is room for the two texts of one call, but not for those of two.
	ScriptEngine there = engineOf(100);
	there.eval("fn sizes(a, b) { return len(a) * 10000 + len(b); }");
	ScriptEngine here = engineOf(100000);
	here.setGlobal("sizes", there.getGlobal("sizes") || ScriptValue.ofNull());
	here.eval("fn text(n) { let s = \\"0123456789abcdef\\"; for (let i = 0; i < n; i += 1) { s = s + s; } return s; } let small = text(5); let large = text(8);");
	Console.print(attempt(here, "let wrong = 0; for (let i = 0; i < 50; i += 1) { if (sizes(small, large) != 5124096) { wrong += 1; } } wrong"));
	Console.print(there.memoryItemsUsed <= 100);

	// Reading a list of another engine again and again stays in the limit too, and a text that is longer than the limit stops the script.
	ScriptEngine list = engineOf(100000);
	ScriptValue texts = list.eval("let all = []; for (let i = 0; i < 40; i += 1) { let s = \\"0123456789abcdef\\"; for (let k = 0; k < 6; k += 1) { s = s + s; } push(all, s + i); } all");
	there.setGlobal("texts", texts);
	Console.print(attempt(there, "let sum = 0; for (let i = 0; i < 400; i += 1) { sum += len(texts[i % 40]); } sum"));
	Console.print(there.memoryItemsUsed <= 100);
	there.setGlobal("box", here.eval("[large + large]"));
	Console.print(attempt(there, "box[0]"));
}
""")
        self.assertEqual(lines, ["0", "true", "410300", "true", "limit: memory item budget exceeded (100)"])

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
