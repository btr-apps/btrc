"""What a script may use: calls back from the host, compiling, memory in use, time, cancelling, whole numbers, and host functions by permission.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_scripting_limits.py
"""

from __future__ import annotations

import unittest

from test_stdlib_scripting_structs import _SharedStoreTestCase

DEPS = ["Library.Core", "Library.Scripting"]

HEADER = """
import Library.Core.Time.{Duration, ManualClock, Stopwatch};
import Library.Scripting.{Canceller, Engine, Error, Permissions, Value};

string attempt(ScriptEngine engine, string source) {
	try {
		return engine.eval(source).toString();
	} catch (ScriptCancelledError e) {
		return f"cancelled: {e.text}";
	} catch (ScriptBudgetError e) {
		return f"limit: {e.text}";
	} catch (ScriptSandboxError e) {
		return f"denied: {e.text}";
	} catch (ScriptRuntimeError e) {
		return f"error: {e.text}";
	}
}

/// Default permissions with every host function in `granted`.
ScriptPermissions granting(Vector<string> granted) {
	ScriptPermissions permissions = ScriptPermissions();
	for name in granted {
		permissions.grant(name);
	}
	return permissions;
}
"""


class ScriptLimits(_SharedStoreTestCase):
    def program(self, body: str) -> list[str]:
        return self._run(DEPS, HEADER + body)

    def test_the_memory_limit_is_for_what_is_in_use(self):
        lines = self.program("""
import Library.Core.Memory.Runtime;

/// Calls `frame` many times, and says how many worked.
string calls(ScriptEngine engine, string source, i64 count = 20000) {
	engine.eval(source);
	i64 done = 0;
	try {
		while (done < count) {
			engine.call("frame", [ScriptValue.ofInt(done)]);
			done += 1;
		}
	} catch (ScriptBudgetError e) {
		return f"{done} calls, then {e.text}";
	}
	return f"all {done} calls";
}

void main() {
	Console.print(calls(ScriptEngine(), "fn frame(t) { let x = t * 2; return x; }"));
	Console.print(calls(ScriptEngine(), "fn frame(t) { let xs = range(20); push(xs, str(t) + \\"!\\"); let m = {a: xs}; m[str(t)] = split(\\"a,b\\", \\",\\"); let f = (y) => y + t; return f(len(xs)); }"));
	Console.print(calls(ScriptEngine(), "let queue = []; fn frame(t) { push(queue, t); return pop(queue); }"));
	Console.print(calls(ScriptEngine(), "fn frame(t) { try { throw \\"no \\" + str(t); } catch (e) { return e; } }"));
	ScriptEngine many = ScriptEngine();
	for (i64 i = 0; i < 20000; i += 1) { many.eval("let xs = [1, 2, 3]; len(xs)"); }
	Console.print(f"20000 scripts, {many.memoryItemsUsed} items in use");

	// What stays in use still has its limit, however the script holds on to it.
	Console.print(calls(ScriptEngine(), "let all = []; fn frame(t) { push(all, t); }"));
	Console.print(calls(ScriptEngine(), "let all = {}; fn frame(t) { all[str(t)] = t; }"));
	Console.print(calls(ScriptEngine(), "let all = []; fn frame(t) { push(all, () => t); }"));
	Console.print(calls(ScriptEngine(), "fn frame(t) { print(t); }"));
	// One byte of a text keeps all of it: these are 100 items of 64 bytes for each call.
	string big = "let big = \\"0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef\\"; ";
	string grow = "let t = \\"\\"; for (let i = 0; i < 100; i += 1) { t = t + big; }";
	Console.print(calls(ScriptEngine(), big + "let all = []; fn frame(n) { " + grow + " push(all, slice(t, 0, 1)); }"));
	Console.print(calls(ScriptEngine(), big + "let all = []; fn frame(n) { " + grow + " push(all, split(t, \\"9a\\")[1]); }"));
	Console.print(calls(ScriptEngine(), big + "let all = {}; fn frame(n) { " + grow + " all[t + str(n)] = 1; }"));
	Console.print(calls(ScriptEngine(), big + "let all = []; fn frame(n) { " + grow + " let m = {}; m[t] = 1; push(all, keys(m)[0]); }"));

	// A script that stopped at the limit goes on once it uses less, and what the host prints out is given back.
	ScriptEngine engine = ScriptEngine();
	Console.print(calls(engine, "let all = []; fn frame(t) { push(all, t); }"));
	Console.print(attempt(engine, "all = null; let xs = range(9000); len(xs)"));
	ScriptEngine printer = ScriptEngine();
	for (i64 i = 0; i < 20000; i += 1) { printer.eval("print(\\"line\\")"); printer.clearOutput(); }
	Console.print(printer.memoryItemsUsed);

	// The host's own list costs only what the script adds. What a host function returns counts.
	Vector<ScriptValue> rows = [];
	for (i64 i = 0; i < 50000; i += 1) { rows.push(ScriptValue.ofInt(i)); }
	ScriptEngine host = ScriptEngine(granting(["read"]));
	host.registerHostFunction("read", (args) => ScriptValue.ofText("0123456789abcdef".repeat(4000)));
	host.setGlobal("rows", ScriptValue.ofList(rows));
	Console.print(calls(host, "fn frame(t) { push(rows, t); }"));
	host.setGlobal("rows", ScriptValue.ofNull());
	Console.print(calls(host, "fn frame(t) { let text = read(); return len(text); }", 100));
	Console.print(calls(host, "let all = []; fn frame(t) { push(all, read()); }", 100));

	// The engine frees a list that holds itself. Without that, the third script would have no room for its list.
	ScriptEngine cycles = ScriptEngine();
	string line = "let a = range(4000); a[0] = a; a = null; 1";
	i64 done = 0;
	for (i64 i = 0; i < 50; i += 1) { if (attempt(cycles, line) == "1") { done += 1; } }
	Console.print(f"{done} cycles, {cycles.memoryItemsUsed} items in use");
}
""")
        stop = "memory item budget exceeded (10000)"
        self.assertEqual(lines[:4], ["all 20000 calls"] * 4)
        self.assertEqual(lines[4], "20000 scripts, 5 items in use")
        counts = []
        for line in lines[5:13]:
            self.assertTrue(line.endswith(f" calls, then {stop}"), line)
            counts.append(int(line.split()[0]))
        numbers, keys, functions, printed, slices, pieces, names, copies = counts
        self.assertTrue(9900 < numbers < 10000 and 4900 < keys < 5000 and 3300 < functions < 3400 and 9400 < printed < 10000, counts)
        self.assertTrue(all(90 < n < 100 for n in (slices, pieces, names, copies)), counts)
        self.assertEqual(lines[13:16], [lines[5], "9000", "0"])
        self.assertTrue(lines[16].startswith("99"), lines[16])
        self.assertEqual(lines[17], "all 100 calls")
        self.assertEqual(lines[18], f"9 calls, then {stop}")
        self.assertEqual(lines[19], "50 cycles, 1 items in use")

    def test_an_integer_that_is_too_large_is_an_error(self):
        lines = self.program("""
void main() {
	string least = "(-9223372036854775807 - 1)";
	for source in ["9223372036854775807 + 1", "-9223372036854775807 - 2", "3037000500 * 3037000500", "3 * -3074457345618258603",
			f"-1 * {least}", f"{least} * -1", f"-{least}", "let n = 9223372036854775807; n += 1; n", f"0 - {least}"] {
		Console.print(attempt(ScriptEngine(), source));
	}
	Console.print(attempt(ScriptEngine(), "let r = 0; try { r = 9223372036854775807 * 2; } catch (e) { r = e; } r"));
	// The largest and the least one themselves are fine.
	for source in ["9223372036854775806 + 1", "-9223372036854775807 - 1", "4611686018427387904 * -2", f"{least} * 1", f"0 * {least}",
			f"{least} + 9223372036854775807", "-1 * 9223372036854775807", "-9223372036854775807", "9223372036854775807 + 1.0"] {
		Console.print(attempt(ScriptEngine(), source));
	}
}
""")
        most, least = "9223372036854775807", "-9223372036854775808"
        self.assertEqual(lines[:10], [
            f"error: integer overflow in {most} + 1", f"error: integer overflow in -{most} - 2",
            "error: integer overflow in 3037000500 * 3037000500", "error: integer overflow in 3 * -3074457345618258603",
            f"error: integer overflow in -1 * {least}", f"error: integer overflow in {least} * -1",
            f"error: integer overflow in -({least})", f"error: integer overflow in {most} + 1",
            f"error: integer overflow in 0 - {least}", f"integer overflow in {most} * 2"])
        self.assertEqual(lines[10:-1], [most, least, least, least, "0", "-1", f"-{most}", f"-{most}"])
        self.assertEqual(float(lines[-1]), 2.0 ** 63)


if __name__ == "__main__":
    unittest.main()
