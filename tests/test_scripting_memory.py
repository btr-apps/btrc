"""The memory of script values that refer to each other. Each program runs on a worker thread.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_scripting_memory
"""

from __future__ import annotations

import unittest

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


if __name__ == "__main__":
    unittest.main()
