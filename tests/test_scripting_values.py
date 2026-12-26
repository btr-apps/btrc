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


if __name__ == "__main__":
    unittest.main()
