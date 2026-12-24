"""What a script's work counts: every step whose cost depends on the length of a text, a list, a map or a script.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_scripting_work
"""

from __future__ import annotations

import unittest

from test_scripting_limits import DEPS, HEADER
from test_stdlib_scripting_structs import _SharedStoreTestCase

# A text of 64 KB is the work of 1,024 instructions.
TEXT_BYTES = 65536
ITERATIONS = 20

PROGRAM = HEADER + """
import Library.Scripting.Bytecode;

const i64 TEXT_BYTES = 65536;

ScriptPermissions roomy() {
	ScriptPermissions permissions = granting(["again", "text"]);
	permissions.maxInstructions = 1000000000000;
	permissions.maxMemoryItems = 1000000000;
	return permissions;
}

/// KEY in a source is a name of 64 KB, LOCALS makes 1,000 variables, and SUM reads 256 of them.
string filled(string source) {
	StringBuilder locals = StringBuilder();
	StringBuilder sum = StringBuilder();
	for (i64 i = 0; i < 1000; i += 1) { locals.append(f"let v{i} = 0; "); }
	for (i64 i = 0; i < 256; i += 1) { sum.append(f"v{i} + "); }
	return source.replace("KEY", "k".repeat(TEXT_BYTES)).replace("LOCALS", locals.toString()).replace("SUM", sum.toString() + "0");
}

/// What `source` counts after `setup`.
i64 counted(string setup, string source, ScriptPermissions? permissions = null) {
	string key = "k".repeat(TEXT_BYTES);
	ScriptEngine engine = ScriptEngine(permissions || roomy());
	engine.setGlobal("big", ScriptValue.ofText(key));
	engine.setGlobal("same", ScriptValue.ofText("k".repeat(TEXT_BYTES)));
	engine.registerHostFunction("text", (args) => ScriptValue.ofText(key));
	CompiledScript inner = engine.compile("if (false) { " + "1; ".repeat(16384) + "}");
	engine.registerHostFunction("again", (args) => engine.run(inner));
	engine.eval(filled(setup));
	CompiledScript script = engine.compile(filled(source));
	engine.run(script);
	return engine.instructionsUsed;
}
"""


class ScriptWork(_SharedStoreTestCase):
    def program(self, body: str) -> list[str]:
        return self._run(DEPS, PROGRAM + body)

    def count_steps(self, steps: dict[str, tuple[str, str]]) -> dict[str, int]:
        """How much more 20 iterations of a loop count with each step in them than without it, for one iteration."""
        body = "".join(
            f'\tConsole.print(counted("{setup}", "for (let i = 0; i < {ITERATIONS}; i += 1) {{ {step} }} 0"));\n'
            for setup, step in [("0", "0;"), *steps.values()])
        empty, *counts = map(int, self.program("\nvoid main() {\n" + body.replace("\\", "\\\\") + "}\n"))
        self.assertEqual(len(counts), len(steps))
        return {name: (count - empty) // ITERATIONS for name, count in zip(steps, counts)}

    def test_a_step_that_goes_through_a_text_counts_its_length(self):
        counts = self.count_steps({
            "a map literal": ("0", "let m = {KEY: 1};"),
            "equal maps": ("let a = {}; a[big] = 1; let b = {}; b[big] = 1;", "a == b;"),
            "a map's value": ("let a = {}; a[big] = 1;", "a[big];"),
            "an old key": ("let a = {}; a[big] = 1;", "a[big] = 2;"),
            "a new key": ("0", "let a = {}; a[big] = 1;"),
            "contains, of a map": ("let a = {};", "contains(a, big);"),
            "contains, of a text": ("0", "contains(big, 'x');"),
            "contains, of a list": ("let a = [same];", "contains(a, big);"),
            "equal texts": ("0", "big == same;"),
            "texts in order": ("0", "big < same;"),
            "a longer text": ("0", "big + 'x';"),
            "split": ("0", "split(big, 'x');"),
            "join": ("let a = [big];", "join(a, '');"),
            "str": ("let a = [big];", "str(a);"),
            "keys": ("let a = {}; a[big] = 1;", "keys(a);"),
            "int": ("0", "try { int(big); } catch (e) { 0; }"),
            "print": ("0", "print(big);"),
            "a throw": ("0", "try { throw big; } catch (e) { 0; }"),
            "a host's text": ("0", "text();"),
        })
        length = TEXT_BYTES // 64
        self.assertEqual({name: count for name, count in counts.items() if not length <= count <= 5 * length}, {})

    def test_a_step_that_goes_through_a_list_or_a_script_counts_its_length(self):
        long_list = "let xs = []; for (let i = 0; i < 1600; i += 1) { push(xs, 1); }"
        counts = self.count_steps({
            "text of 1,600 values": (long_list, "str(xs);"),
            "a script of 32,772 instructions": ("0", "again();"),
            "a call with 1,000 variables": ("fn f(stop) { if (stop) { return 0; } LOCALS return 0; }", "f(true);"),
            "a function that captures 256 variables": (
                "fn f() { LOCALS return () => { return () => { return SUM; }; }; } let g = f();", "g();"),
        })
        least = dict(zip(counts, (1600, 32772 // 16, 1000 // 16, 256 // 16)))
        self.assertEqual({name: count for name, count in counts.items() if not least[name] <= count <= 2 * least[name] + 40}, {})

    def test_the_length_of_a_name_costs_nothing_when_the_script_runs(self):
        """1,000 iterations with a name of 1 MB, in at most 200 times the time that going over it once takes."""
        lines = self._run([*DEPS, "Library.System"], HEADER + """
import Library.Scripting.Bytecode;
import Library.System.ProcessMetrics;

void main() {
	string name = "n".repeat(1048576);
	i64 start = ProcessMetrics.sample().cpuNanos;
	u64 hash = 0;
	for (i64 i = 0; i < 10; i += 1) { hash += name.hashCode(); }
	i64 tenTimes = ProcessMetrics.sample().cpuNanos - start;
	ScriptEngine engine = ScriptEngine(granting(["run"]));
	Vector<CompiledScript> scripts = [];
	engine.registerHostFunction("run", (args) => engine.run(scripts[0]));
	string there = "let NAME = 0; for (let i = 0; i < 1000; i += 1) { NAME = NAME + 1; } NAME";
	string absent = "let total = 0; for (let i = 0; i < 1000; i += 1) { try { NAME; } catch (e) { total += 1; } } total";
	for source in [there.replace("NAME", name), absent.replace("NAME", name + "2")] {
		scripts.clear();
		scripts.push(engine.compile(source));
		start = ProcessMetrics.sample().cpuNanos;
		string said = attempt(engine, "run()");
		i64 taken = ProcessMetrics.sample().cpuNanos - start;
		Console.print(taken <= tenTimes * 20 ? said : f"{said} in {taken} ns, and {tenTimes / 10} ns for the name ({hash})");
	}
}
""")
        self.assertEqual((lines[0], lines[1].split(":")[0]), ("1000", "limit"), lines)

    def test_the_compiler_counts_the_length_of_the_names_it_compares(self):
        """100 variables of a function, and 100 statements that read the first. The names differ in their last bytes, after 8
        bytes and then after 8 KB that are the same."""
        lines = self.program("""
i64 compiling(string source) {
	ScriptEngine engine = ScriptEngine(roomy());
	engine.compile(source);
	return engine.instructionsUsed;
}

void main() {
	Vector<i64> lengths = [8, 8192];
	for bytes in lengths {
		string name = "n".repeat(bytes);
		StringBuilder declared = StringBuilder();
		StringBuilder read = StringBuilder();
		for (i64 i = 100; i < 200; i += 1) {
			declared.append(f"let {name}{i} = 0; ");
			read.append(f"{name}100; ");
		}
		i64 both = compiling("fn f() { " + declared.toString() + read.toString() + "}");
		Console.print(both - compiling(f"/*{name.repeat(200)}*/"));
	}
}
""")
        short, long = map(int, lines)
        # Each of the 100 reads compares 100 names, and each declaration the ones before it: 14,950 names of 128 units.
        self.assertTrue(14950 * 128 <= long <= 2 * 14950 * 128 and short < 5000, lines)

    def test_the_compiler_counts_tokens_that_make_no_instruction(self):
        lines = self.program("""
void main() {
	ScriptEngine engine = ScriptEngine(roomy());
	engine.compile(";".repeat(1048576));
	Console.print(engine.instructionsUsed);
}
""")
        self.assertIn(int(lines[0]) - 1048576 // 64, range(1048576 // 16 - 100, 1048576 // 16 + 100))

    def test_the_time_limit_holds_while_a_builtin_looks_for_what_is_not_there(self):
        lines = self.program("""
void main() {
	ScriptPermissions permissions = roomy();
	Vector<i64> looks = [0];
	permissions.limitTime(Duration.fromMillis(50), () => {
		looks[0] += 1;
		return looks[0] * 1000000;
	});
	ScriptEngine engine = ScriptEngine(permissions);
	engine.setGlobal("large", ScriptValue.ofText("a".repeat(16777216)));
	Console.print(f"{attempt(engine, "contains(large, 'b')")} after {looks[0]} looks");
}
""")
        self.assertEqual(lines, ["limit: time limit exceeded (50ms) after 52 looks"])


class ScriptErrorLines(_SharedStoreTestCase):
    def test_the_error_of_a_limit_has_the_line_of_the_script(self):
        lines = self._run(DEPS, HEADER + """
string where(ScriptPermissions permissions, string source) {
	ScriptEngine engine = ScriptEngine(permissions);
	engine.registerHostFunction("inner", (args) => engine.call("loops", []));
	try {
		return engine.eval(source).toString();
	} catch (ScriptCancelledError e) {
		return f"cancelled in line {e.line}";
	} catch (ScriptSandboxError e) {
		return f"line {e.line}: {e.text}";
	}
}

void main() {
	Console.print(where(granting([]), "let n = 0;\\nwhile (true) {\\n\\tn += 1; }"));
	Console.print(where(granting([]), "let xs = [];\\n\\nxs = range(100000);\\n"));
	Console.print(where(granting([]), "let t = 'abcdefgh';\\nwhile (true) {\\n\\n\\tt = t + t; }"));
	Console.print(where(granting(["inner"]), "fn loops() {\\n\\twhile (true) {} }\\n\\ninner();"));
	Console.print(where(granting([]), "fn deep() {\\n\\treturn deep(); }\\n\\ndeep();"));
	Console.print(where(granting([]), "\\n\\n" + "1; ".repeat(60000) + "\\n"));
	Console.print(where(granting([]), "\\n1;\\n\\n'" + "text ".repeat(2000000) + "'\\n"));
	ScriptPermissions timed = granting([]);
	Vector<i64> looks = [0];
	timed.maxInstructions = 1000000;
	timed.limitTime(Duration.fromMillis(9), () => { looks[0] += 1; return looks[0] * 1000000; });
	Console.print(where(timed, "\\nwhile (true) {}"));
	ScriptPermissions cancelled = granting([]);
	Vector<ScriptEngine> engines = [];
	cancelled.limitTime(Duration.fromMillis(1000), () => 0);
	ScriptEngine engine = ScriptEngine(cancelled);
	engine.canceller.cancel();
	try { engine.eval("1;\\n2;"); } catch (ScriptCancelledError e) { Console.print(f"cancelled in line {e.line}"); }
}
""")
        instructions = "instruction budget exceeded (100000)"
        self.assertEqual(lines[0].split(": ")[1], instructions)
        self.assertIn(lines[0].split(":")[0], ("line 2", "line 3"))
        self.assertEqual(lines[1:], [
            "line 3: memory item budget exceeded (10000)", "line 4: memory item budget exceeded (10000)",
            f"line 2: {instructions}", "line 2: call stack depth exceeded (64)", f"line 3: {instructions}",
            f"line 4: {instructions}", "line 2: time limit exceeded (9ms)", "cancelled in line 1"])


if __name__ == "__main__":
    unittest.main()
