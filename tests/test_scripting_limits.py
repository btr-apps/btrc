"""What a script may use: calls back from the host, compiling, memory in use, time, cancelling, whole numbers, and host functions by permission.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_scripting_limits.py
"""

from __future__ import annotations

import unittest

from test_stdlib_scripting_structs import _SharedStoreTestCase

DEPS = ["Library.Core", "Library.Scripting"]

HEADER = """
import Library.Core.Time.{Duration, Timer};
import Library.Scripting.{Engine, Error, Limits, Permissions, Value};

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
	ScriptPermissions permissions = ScriptPermissions.standard();
	for name in granted {
		permissions.grant(name);
	}
	return permissions;
}
"""


class ScriptLimits(_SharedStoreTestCase):
    def program(self, body: str) -> list[str]:
        return self._run(DEPS, HEADER + body)

    def test_a_host_function_can_call_the_script(self):
        lines = self.program("""
void main() {
	ScriptEngine engine = ScriptEngine(granting(["twice", "nested", "fails", "loops", "again"]));
	engine.registerHostFunction("twice", (args) => engine.call("double", args));
	engine.registerHostFunction("again", (args) => engine.call("deeper", []));
	engine.registerHostFunction("nested", (args) => engine.eval("let inner = twice(4); inner + 1"));
	engine.registerHostFunction("fails", (args) => engine.call("boom", args));
	engine.registerHostFunction("loops", (args) => {
		try { engine.call("forever", []); } catch (ScriptBudgetError e) {}
		return ScriptValue.ofInt(1);
	});
	engine.eval("fn double(n) { return n * 2; } fn boom() { try { throw \\"inner\\"; } catch (e) { throw e + \\" again\\"; } } fn forever() { while (true) {} } fn deeper() { return again(); }");
	Console.print(attempt(engine, "fn run() { let a = 5; let r = twice(21); return a + r; } run()"));
	Console.print(attempt(engine, "let r = twice(21); r + 1"));
	Console.print(attempt(engine, "let xs = [1, twice(2), twice(twice(3)), nested()]; str(xs)"));
	// An error goes through the host function to the script's own `catch`, and to nobody else's.
	Console.print(attempt(engine, "let a = 1; let out = \\"\\"; try { a = 2; fails(); a = 3; } catch (e) { out = e; } out + str(a)"));
	Console.print(attempt(engine, "fails()"));
	// A call back uses the same limits as the script around it.
	Console.print(attempt(engine, "loops(); \\"went on\\""));
	Console.print(attempt(engine, "fn dive(n) { return twice(n) + dive(n + 1); } dive(0)"));
	Console.print(attempt(engine, "deeper()"));
	Console.print(attempt(engine, "twice(1) + twice(2)"));
}
""")
        self.assertEqual(lines, [
            "47", "43", "[1, 4, 12, 9]", "inner again2", "error: inner again",
            "limit: instruction budget exceeded (100000)", "limit: call stack depth exceeded (64)",
            "limit: too many calls from host functions inside each other (16)", "6"])

    def test_the_memory_limit_is_for_what_is_in_use(self):
        lines = self.program("""
import Library.Core.Runtime;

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

	// A list that holds itself is in use until the cycle collector frees it.
	ScriptEngine cycles = ScriptEngine();
	string line = "let a = range(4000); a[0] = a; a = null; 1";
	i64 done = 0;
	for (i64 i = 0; i < 50; i += 1) { if (attempt(cycles, line) == "1") { done += 1; } Runtime.collectCycles(); }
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

    def test_time_and_cancelling_hold_inside_one_builtin_call(self):
        lines = self.program("""
/// A text and a part that is almost in it everywhere, which takes 32768 x 32768 steps to find out.
string slow() {
	return "let s = \\"aaaaaaaaaaaaaaaa\\"; for (let i = 0; i < 12; i += 1) { s = s + s; } let n = slice(s, 0, 32768) + \\"b\\"; ";
}

ScriptPermissions large() {
	ScriptPermissions permissions = ScriptPermissions.standard();
	permissions.maxInstructions = 1000000000000;
	permissions.maxMemoryItems = 1000000000;
	return permissions;
}

/// Each look at this clock takes a millisecond.
ScriptEngine timed(ManualClock clock, i64 millis) {
	ScriptPermissions permissions = large();
	permissions.limitTime(Duration.fromMillis(millis), () => {
		clock.advance(Duration.fromMillis(1));
		return clock.nowNanos();
	});
	return ScriptEngine(permissions);
}

void main() {
	for call in ["contains(s, n)", "split(s, n)", "range(1000000000)", "while (true) {}"] {
		ManualClock clock = ManualClock();
		ScriptEngine engine = timed(clock, 50);
		string said = attempt(engine, slow() + "try { " + call + "; } catch (e) { 0 }");
		Console.print(f"{said} at {clock.nowNanos() / 1000000} ms; then {attempt(engine, "1 + 1")}");
	}

	// The instruction limit holds inside a builtin too.
	Console.print(attempt(ScriptEngine(), slow() + "contains(s, n)"));

	// Cancelled in the middle of one builtin call, by the clock that the limits look at.
	ScriptPermissions permissions = large();
	Vector<ScriptCanceller> cancellers = [];
	Vector<i64> looks = [0];
	permissions.limitTime(Duration.fromSeconds(1000), () => {
		looks[0] += 1;
		if (looks[0] == 40) { cancellers[0].cancel(); }
		return 0;
	});
	ScriptEngine engine = ScriptEngine(permissions);
	cancellers.push(engine.canceller);
	Console.print(attempt(engine, slow() + "contains(s, n)"));
	Console.print(attempt(engine, "1 + 1"));
	engine.canceller.reset();
	Console.print(attempt(engine, "1 + 1"));

	// Cancelled from another thread.
	ScriptEngine endless = ScriptEngine(large());
	ScriptCanceller canceller = endless.canceller;
	var other = spawn(() => { canceller.cancel(); });
	Console.print(attempt(endless, "while (true) {}"));
	other.join();
}
""")
        self.assertEqual(lines, [
            *["limit: time limit exceeded (50ms) at 52 ms; then 2"] * 4,
            "limit: instruction budget exceeded (100000)",
            "cancelled: the script was cancelled", "cancelled: the script was cancelled", "2",
            "cancelled: the script was cancelled"])

    @unittest.expectedFailure  # Compiling has no limit: each script compiles to its end, and the engine then runs it.
    def test_compiling_counts_like_running(self):
        lines = self.program("""
/// Stops with the 50th look at the clock, which takes a millisecond, or is cancelled with the 20th.
ScriptEngine watched(bool cancels) {
	ScriptPermissions permissions = ScriptPermissions.standard();
	permissions.maxInstructions = 1000000000000;
	Vector<ScriptCanceller> cancellers = [];
	Vector<i64> looks = [0];
	permissions.limitTime(Duration.fromMillis(50), () => {
		looks[0] += 1;
		if (cancels && looks[0] == 20) { cancellers[0].cancel(); }
		return looks[0] * 1000000;
	});
	ScriptEngine engine = ScriptEngine(permissions);
	cancellers.push(engine.canceller);
	return engine;
}

string compiled(ScriptEngine engine, string source) {
	try {
		engine.compile(source);
		return "compiled";
	} catch (ScriptCancelledError e) {
		return f"cancelled: {e.text}";
	} catch (ScriptBudgetError e) {
		return f"limit: {e.text}";
	}
}

void main() {
	// Nothing calls the function, so running the script is one instruction or two.
	StringBuilder numbers = StringBuilder();
	StringBuilder names = StringBuilder();
	for (i64 i = 0; i < 60000; i += 1) {
		numbers.append(f"{i}; ");
		if (i < 1000) { names.append(f"let v{i} = 0; "); }
	}
	for (i64 i = 0; i < 20000; i += 1) { names.append("v0; "); }
	Vector<string> sources = ["fn unused() { " + numbers.toString() + "}", "fn unused() { " + names.toString() + "}", "/* " + "comment ".repeat(200000) + "*/ 1", "'" + "text ".repeat(300000) + "'"];
	for source in sources {
		Console.print(compiled(watched(false), source));
		Console.print(attempt(watched(false), source));
		Console.print(attempt(watched(true), source));
	}
	ScriptEngine engine = ScriptEngine();
	Console.print(attempt(engine, sources[0]));
	Console.print(attempt(engine, "1 + 1"));
	// A host function that calls the engine uses the limits of the script around it.
	ScriptEngine outer = ScriptEngine(granting(["more"]));
	outer.registerHostFunction("more", (args) => { outer.compile("1; ".repeat(1000)); return ScriptValue.ofInt(1); });
	Console.print(attempt(outer, "let n = 0; while (true) { n += more(); }"));
}
""")
        self.assertEqual(lines, [
            *["limit: time limit exceeded (50ms)", "limit: time limit exceeded (50ms)", "cancelled: the script was cancelled"] * 4,
            "limit: instruction budget exceeded (100000)", "2", "limit: instruction budget exceeded (100000)"])

    @unittest.expectedFailure  # The compiler takes any number of them, and the VM then says "invalid bytecode".
    def test_too_many_variables_in_a_function_are_an_error_of_the_compiler(self):
        lines = self.program("""
string compiled(i64 variables, i64 captured) {
	StringBuilder source = StringBuilder();
	source.append("fn outer() { ");
	for (i64 i = 0; i < variables; i += 1) { source.append(f"let v{i} = {i}; "); }
	source.append("fn inner() { return 0");
	for (i64 i = 0; i < captured; i += 1) { source.append(f" + v{i}"); }
	source.append("; } return inner(); } outer()");
	try {
		return ScriptEngine().eval(source.toString()).toString();
	} catch (ScriptCompileError e) {
		return f"compiler: {e.text}";
	} catch (ScriptRuntimeError e) {
		return f"error: {e.text}";
	}
}

void main() {
	Console.print(compiled(1000, 256));
	Console.print(compiled(1100, 1));
	Console.print(compiled(1000, 257));
}
""")
        self.assertEqual(lines, [str(sum(range(256))), "compiler: a function has more than 1024 variables",
                                 "compiler: a function uses more than 256 variables of the functions around it"])

    @unittest.expectedFailure  # The results wrap around: the first one is -9223372036854775808.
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

    def test_a_host_function_needs_its_permission(self):
        lines = self.program("""
void main() {
	Vector<string> ran = [];
	for policy in [ScriptPermissions.standard(), ScriptPermissions.strict(1000, 8, 100), ScriptPermissions.readOnly(), granting(["files.write"]), granting(["read"])] {
		ScriptEngine engine = ScriptEngine(policy);
		engine.registerHostFunction("deleteFile", (args) => { ran.push("deleted"); return ScriptValue.ofText("ran"); }, "files.write");
		engine.registerHostFunction("read", (args) => ScriptValue.ofText("read it"));
		// The policy was copied: a grant that comes later changes nothing.
		policy.grant("files.write");
		Console.print(attempt(engine, "try { deleteFile(\\"/etc/hosts\\"); } catch (e) { 0 }") + "; " + attempt(engine, "let f = read; f()"));
	}
	Console.print(ran.length);
	ScriptPermissions some = granting(["a", "b"]);
	some.revoke("a");
	Console.print(f"{some.isGranted("a")} {some.isGranted("b")} {some.clone().isGranted("b")} {some.isGranted("len")}");
}
""")
        write = "denied: host function 'deleteFile' needs the permission 'files.write'"
        read = "denied: host function 'read' needs the permission 'read'"
        self.assertEqual(lines, [
            f"{write}; {read}", f"{write}; {read}", f"{write}; {read}", f"null; {read}", f"{write}; read it",
            "1", "false true true false"])


if __name__ == "__main__":
    unittest.main()
