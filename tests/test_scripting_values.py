"""Values that the host, a script and another engine share: who keeps them, and what frees them.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_scripting_values
"""

from __future__ import annotations

import unittest

from test_scripting_limits import DEPS, HEADER
from test_stdlib_scripting_structs import _SharedStoreTestCase

SHARED = HEADER + """
ScriptEngine engineOf(i64 items) {
	ScriptPermissions permissions = granting(["keep", "drop", "close"]);
	permissions.maxInstructions = 100000000;
	permissions.maxMemoryItems = items;
	return ScriptEngine(permissions);
}

ScriptValue global(ScriptEngine engine, string name) {
	return engine.getGlobal(name) || ScriptValue.ofNull();
}
"""


class ScriptValues(_SharedStoreTestCase):
    def program(self, body: str) -> list[str]:
        return self._run(DEPS, SHARED + body)

    def test_a_script_value_can_change_once_its_reader_has_joined(self):
        for made, read, change, expected in (
                ('ScriptValue value = engine.eval("[1, 2]");', "value.isList", "value.asList().clear();", "true"),
                ('Vector<ScriptValue> value = engine.eval("[1, 2]").asList();', "value.length", "value.clear();", "2"),
                ('Map<string, ScriptValue> value = engine.eval("let m = {a: 1}; m").asMap();', "value.length", "value.clear();", "1")):
            with self.subTest(made):
                start = f"""void main() {{
	ScriptEngine engine = ScriptEngine();
	{made}
	var reader = spawn(() => {{ Console.print({read}); }});
"""
                self.assertEqual(self.program(start + f"\treader.join();\n\t{change}\n}}\n"), [expected])
                with self.assertRaisesRegex(AssertionError, "E0136: .*another thread uses"):
                    self.program(start + f"\t{change}\n\treader.join();\n}}\n")

    def test_the_host_lets_go_of_a_list_at_any_time(self):
        lines = self.program("""
import Library.Core.Memory.WeakRef;
void main() {
	// While the script reads the same list, and gets more memory.
	ScriptEngine engine = engineOf(3000);
	Vector<Vector<ScriptValue>> held = [];
	engine.registerHostFunction("keep", (args) => { held.push(args[0].asList()); held[held.length - 1].push(ScriptValue.ofInt(9)); return ScriptValue.ofNull(); });
	engine.registerHostFunction("drop", (args) => { held.clear(); return ScriptValue.ofInt(i64(args.length)); });
	string reading = "let xs = range(40); let sum = 0; for (let i = 0; i < 2000; i += 1) { if (i % 7 == 0) { keep(xs); } sum += xs[i % len(xs)]; if (i % 7 == 3) { drop(); } let more = [xs, [i]]; } str([len(xs), sum])";
	i64 length = 40 + 286;
	string result = engine.eval(reading).toString();
	Console.print(f"{result.startsWith(f"[{length}, ")} {held.length} {engine.memoryItemsUsed < 3000}");

	// During a collection: only a list of the host has the list of the script, and only a dropped list of the script has that.
	WeakRef<Vector<ScriptValue>> seen = WeakRef<Vector<ScriptValue>>([]);
	{
		Vector<ScriptValue> outer = [];
		Vector<ScriptValue> inner = engine.eval("range(30)").asList();
		seen = WeakRef<Vector<ScriptValue>>(inner);
		outer.push(ScriptValue.ofList(inner));
		engine.setGlobal("outer", ScriptValue.ofList(outer));
	}
	engine.eval("let ring = [outer]; push(ring, ring); outer = null; ring = null;");
	engine.eval("for (let i = 0; i < 3000; i += 1) { let r = [i]; r[0] = r; }");
	Console.print(f"{seen.value != null}");

	// After close(), and after the engine is gone.
	Vector<ScriptValue> late = engine.eval("range(50)").asList();
	engine.close();
	late.push(ScriptValue.ofText("more"));
	Console.print(f"{late.length} {late[50]}");
	late = [];
	engine.close();
	Console.print(engine.memoryItemsUsed);
	{
		ScriptEngine short = engineOf(3000);
		late = short.eval("let a = range(20); push(a, a); a").asList();
	}
	late.push(ScriptValue.ofInt(1));
	Console.print(f"{late.length} {late[20].asList() === late}");
	WeakRef<Vector<ScriptValue>> last = WeakRef<Vector<ScriptValue>>(late);
	late = [];
	Console.print(last.value != null);
}
""")
        self.assertEqual(lines, ["true 0 true", "false", "51 more", "0", "22 true", "false"])

    def test_a_list_of_the_host_goes_with_the_scripts_that_have_it(self):
        lines = self.program("""
void main() {
	ScriptEngine engine = engineOf(3000);
	engine.eval("let last = null; fn frame(list, map) { let own = {list: list, map: map}; push(list, own); map.own = own; last = own; return len(list); }");
	i64 most = 0;
	for (i64 i = 0; i < 20000; i += 1) {
		Vector<ScriptValue> list = [ScriptValue.ofInt(i)];
		// Two values of one list, and the list of another one.
		Map<string, ScriptValue> map = {"list": ScriptValue.ofList(list), "lists": ScriptValue.ofList([ScriptValue.ofList(list)])};
		engine.call("frame", [ScriptValue.ofList(list), ScriptValue.ofMap(map)]);
		most = Math.max(most, engine.memoryItemsUsed);
	}
	Console.print(most <= 3000);
	// The last ones are still there, and still the same list.
	Console.print(engine.eval("last.map.list[0] = 'x'; last.list[1].map.name = 'y'; str([last.list[0], last.map.lists[0][0], last.map.name])").toString());
	// One that the host still has stays the host's.
	Vector<ScriptValue> mine = [ScriptValue.ofInt(1)];
	engine.call("frame", [ScriptValue.ofList(mine), ScriptValue.ofMap({})]);
	engine.eval("last = null");
	engine.eval("for (let i = 0; i < 3000; i += 1) { let r = [i]; r[0] = r; }");
	mine[0] = ScriptValue.ofInt(2);
	Console.print(f"{mine.length} {(mine[1].asMap()["list"] || ScriptValue.ofNull()).asList() === mine}");
	mine.clear(); // it has a map that has it
}
""")
        self.assertEqual(lines, ["true", "[x, x, y]", "2 true"])

    def test_values_of_two_engines_that_refer_to_each_other_are_freed(self):
        lines = self.program("""
import Library.Core.Memory.WeakRef;
void link(ScriptEngine a, ScriptEngine b) {
	a.eval("let mine = {name: 'a', get: null}; mine.get = () => mine;");
	b.eval("let mine = {name: 'b', get: null}; mine.get = () => mine;");
	a.setGlobal("other", global(b, "mine"));
	b.setGlobal("other", global(a, "mine"));
	a.eval("mine.other = other;");
	b.eval("mine.other = other; other = null;");
}

void main() {
	ScriptEngine a = engineOf(3000);
	ScriptEngine b = engineOf(3000);
	link(a, b);
	Console.print(a.eval("str([mine.other.name, mine.other.other.name, mine.other.get().other.name, other.other.get().name])").toString());
	// A change of one engine is one for both.
	b.eval("mine.other.name = 'changed'; push(mine.list = [], mine.other);");
	Console.print(a.eval("mine.name + str(len(mine.other.list))").toString());
	a.close();
	Console.print(b.eval("mine.other.name").toString());
	b.close();
	Console.print(f"{a.memoryItemsUsed} {b.memoryItemsUsed}");

	// What the host has of either keeps it, also after both engines are gone.
	ScriptValue kept = ScriptValue.ofNull();
	WeakRef<Map<string, ScriptValue>> seen = WeakRef<Map<string, ScriptValue>>({});
	{
		ScriptEngine c = engineOf(3000);
		ScriptEngine d = engineOf(3000);
		link(c, d);
		kept = global(c, "mine");
	}
	Map<string, ScriptValue> map = kept.asMap();
	Console.print(f"{(map["other"] || ScriptValue.ofNull()).asMap()["name"] || ScriptValue.ofNull()}");
	seen = WeakRef<Map<string, ScriptValue>>(map);
	map = {};
	kept = ScriptValue.ofNull();
	Console.print(seen.value != null);
}
""")
        self.assertEqual(lines, ["[b, a, a, a]", "changed1", "changed", "0 0", "b", "false"])

    def test_a_script_that_returns_near_its_instruction_limit(self):
        self.assertEqual(self.program("""
void main() {
	ScriptEngine engine = ScriptEngine(ScriptPermissions.strict(64, 8, 100));
	Console.print(engine.eval("42").asInt());
}
"""), ["42"])

    def test_the_budget_ends_at_the_same_instruction_every_time(self):
        lines = self.program("""
/// How far a script gets with `budget` instructions, and what the engine can do after it.
(string, i64) stopped(string source, i64 budget) {
	ScriptPermissions permissions = ScriptPermissions();
	permissions.maxInstructions = budget;
	ScriptEngine engine = ScriptEngine(permissions);
	engine.eval("let n = 0; let list = [0]; fn count() { for (let i = 0; i < 100000; i += 1) { n += 1; } } fn fail() { for (let i = 0; i < 100000; i += 1) { n += 1; if (i == 9) { let x = list[i]; } } }");
	string result = attempt(engine, source);
	i64 used = engine.instructionsUsed;
	i64 reached = global(engine, "n").asInt();
	string again = attempt(engine, "n = 0; 5");
	return (f"{result} {used - budget} {reached} {again}", used);
}

void main() {
	// The script gets to the end of the budget.
	bool isSteady = true;
	for (i64 budget = 400; budget < 500; budget += 1) {
		var (line, _) = stopped("count()", budget);
		isSteady = isSteady && line.startsWith(f"limit: instruction budget exceeded ({budget}) 1 ") && line.endsWith(" 5");
	}
	Console.print(isSteady);
	// Give each path exactly the instructions it used, then stop it one instruction earlier.
	for source in ["fail()", "try { fail(); } catch (e) { n = 100; } n"] {
		var (_, cost) = stopped(source, 1000);
		var (exact, _) = stopped(source, cost);
		var (shorter, _) = stopped(source, cost - 1);
		Console.print(exact);
		Console.print(shorter.startsWith(f"limit: instruction budget exceeded ({cost - 1}) 1 ") && shorter.endsWith(" 5"));
	}
}
""")
        self.assertEqual(lines, ["true", "error: list index 9 out of range (length 1) 0 10 5", "true", "100 0 100 5", "true"])

    def test_a_branch_with_another_number_of_operands_is_refused(self):
        lines = self._run(DEPS, """
import Library.Scripting.{Bytecode, Engine, Error, Opcode, Value};

void main() {
	// One way to instruction 4 leaves a value behind that the other one doesn't have.
	CompiledFunction top = CompiledFunction("<script>");
	Vector<ScriptInstruction> code = top.chunk.code;
	// A literal condition would let the translator remove one of those paths.
	i64 flag = top.chunk.addConstant(ScriptValue.ofText("flag"));
	code.push(ScriptInstruction(ScriptOpcode.GetGlobal, flag, 0, 1));
	code.push(ScriptInstruction(ScriptOpcode.JumpIfFalse, 4, 0, 1));
	code.push(ScriptInstruction(ScriptOpcode.LoadNull, 0, 0, 1));
	code.push(ScriptInstruction(ScriptOpcode.Nop, 0, 0, 1));
	code.push(ScriptInstruction(ScriptOpcode.LoadNull, 0, 0, 1));
	code.push(ScriptInstruction(ScriptOpcode.Return, 0, 0, 1));
	try {
		ScriptEngine engine = ScriptEngine();
		engine.setGlobal("flag", ScriptValue.ofBool(true));
		engine.run(CompiledScript([top]));
		Console.print("ran");
	} catch (ScriptRuntimeError e) {
		Console.print(e.text);
	}
}
""")
        self.assertEqual(lines, ["invalid bytecode: instruction 4 of '<script>' has 0 operands or 1"])


if __name__ == "__main__":
    unittest.main()
