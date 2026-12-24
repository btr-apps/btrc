"""Random scripts, and what stops them. The scripts of these seeds are those of 3,200 that the first engine for scripts, which went
through the bytecode one instruction at a time, ended in another way or with another count.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_scripting_random
"""

from __future__ import annotations

import unittest

from test_scripting_limits import DEPS
from test_stdlib_scripting_structs import _SharedStoreTestCase

# The error, and how many instructions the script has done by then. A script that reaches its memory limit makes the engine end
# its search for values that nothing has any more. That is work too, so these scripts can count some more.
#
# In 445, `'a longer text' + 1` needs memory for the text of the number while it makes the text of both.
STOPS = {
    385: ("line 16: memory item budget exceeded (35)", 110),
    434: ("line 14: instruction budget exceeded (100000)", 100001),
    445: ("line 46: memory item budget exceeded (33)", 103),
    515: ("line 10: memory item budget exceeded (46)", 880),
    880: ("line 26: memory item budget exceeded (16)", 38),
    940: ("line 1: memory item budget exceeded (7)", 32),
    1135: ("line 15: cannot order 'map' and 'int'", 764),
    1730: ("line 127: memory item budget exceeded (69)", 270),
    1735: ("line 17: memory item budget exceeded (46)", 83),
    2050: ("line 1: memory item budget exceeded (8)", 17),
    2275: ("line 16: memory item budget exceeded (33)", 111),
    2330: ("line 21: memory item budget exceeded (16)", 52),
    2455: ("line 46: memory item budget exceeded (33)", 72),
    2530: ("line 11: memory item budget exceeded (11)", 38),
    2620: ("line 7: string index must be an integer", 25),
    2660: ("line 8: memory item budget exceeded (20)", 64),
    2995: ("line 49: memory item budget exceeded (40)", 210),
    3050: ("line 31: memory item budget exceeded (15)", 70),
    3110: ("line 3: memory item budget exceeded (22)", 41),
    3160: ("line 1: memory item budget exceeded (13)", 25),
}
MOST_SEARCH_WORK = 64

GENERATOR = r"""import Library.Scripting.{Engine, Error, Permissions, Value};

/// Makes random scripts. The same seed gives the same script with every build.
class Generator {
	i64 state;
	Vector<string> variables = [];
	Vector<string> functions = [];
	i64 names = 0;
	i64 depth = 0;
	i64 loops = 0;
	bool inFunction = false;

	Generator(i64 seed) {
		self.state = seed * 7919 + 17;
	}

	i64 next(i64 n) {
		self.state = (self.state * 1103515245 + 12345) % 2147483648;
		return self.state / 65536 % n;
	}

	string pick(Vector<string> from) {
		return from.isEmpty ? "null" : from[self.next(from.length)];
	}

	string fresh(string prefix) {
		self.names += 1;
		return f"{prefix}{self.names}";
	}

	string number() {
		switch (self.next(14)) {
			case 0:
				return "0";
			case 1:
				return "9223372036854775807";
			case 2:
				return "(-9223372036854775807 - 1)";
			case 3:
				return "1.5";
			case 4:
				return "0.1";
			case 5:
				return "(-1)";
			case 6:
				return "300";
			case 7:
				return "-2.25";
			case 8:
				return "4000000000";
			default:
				return f"{self.next(9)}";
		}
	}

	string text() {
		return self.pick(["'a'", "'b'", "'abc'", "''", "'x,y,z'", "'12'", "' 7 '", "'1.5'", "'a longer text that has more than sixty-four bytes, so that it counts as work'"]);
	}

	string key() {
		return self.pick(["x", "y", "z", "id", "next", "n"]);
	}

	string expression() {
		self.depth += 1;
		string made = self.depth > 5 ? self.simple() : self.compound();
		self.depth -= 1;
		return made;
	}

	string simple() {
		i64 kind = self.next(10);
		if (kind < 5 && !self.variables.isEmpty) {
			return self.pick(self.variables);
		}
		if (kind < 8) {
			return self.number();
		}
		return kind == 8 ? self.text() : self.pick(["true", "false", "null", "len", "[]", "{}"]);
	}

	string compound() {
		switch (self.next(34)) {
			case 0:
				return f"({self.expression()} + {self.expression()})";
			case 1:
				return f"({self.expression()} - {self.expression()})";
			case 2:
				return f"({self.expression()} * {self.expression()})";
			case 3:
				return f"({self.expression()} / {self.expression()})";
			case 4:
				return f"({self.expression()} % {self.expression()})";
			case 5:
				return f"({self.expression()} {self.pick(["<", "<=", ">", ">="])} {self.expression()})";
			case 6:
				return f"({self.expression()} {self.pick(["==", "!="])} {self.expression()})";
			case 7:
				return f"({self.expression()} && {self.expression()})";
			case 8:
				return f"({self.expression()} || {self.expression()})";
			case 9:
				return f"!{self.expression()}";
			case 10:
				return f"-{self.expression()}";
			case 11:
				return f"({self.expression()} ? {self.expression()} : {self.expression()})";
			case 12:
				return f"[{self.expression()}, {self.expression()}, {self.expression()}]";
			case 13:
				return "{" + f"{self.key()}: {self.expression()}, {self.key()}: {self.expression()}" + "}";
			case 14:
				return f"{self.simple()}[{self.expression()}]";
			case 15:
				return f"{self.simple()}.{self.key()}";
			case 16:
				return f"{self.simple()}.{self.key()}";
			case 17:
				return f"str({self.expression()})";
			case 18:
				return f"len({self.expression()})";
			case 19:
				return f"{self.pick(["type", "int", "float", "abs", "keys", "values", "pop"])}({self.expression()})";
			case 20:
				return f"{self.pick(["min", "max", "contains", "split", "join", "push"])}({self.expression()}, {self.expression()})";
			case 21:
				return f"slice({self.expression()}, {self.next(4)}, {self.next(6)})";
			case 22:
				return f"range({self.next(6)})";
			case 23:
				return self.functions.isEmpty ? self.simple() : f"{self.pick(self.functions)}({self.arguments()})";
			case 24:
				return self.functions.isEmpty ? self.simple() : f"{self.pick(self.functions)}({self.arguments()})";
			case 25:
				return f"((v) => (v + {self.simple()}))({self.expression()})";
			case 26:
				return f"(() => {self.simple()})";
			case 27:
				return f"{self.simple()}({self.simple()})";
			case 28:
				return "{" + f"'{self.key()}': {self.expression()}" + "}";
			case 29:
				return f"join([{self.simple()}, {self.simple()}], {self.text()})";
			case 30:
				return f"({self.simple()} < {self.next(100)})";
			case 31:
				return f"({self.simple()} == {self.next(4)})";
			default:
				return self.simple();
		}
	}

	string arguments() {
		i64 count = self.next(12) == 0 ? self.next(4) : 2;
		StringBuilder text = StringBuilder();
		for (i64 i = 0; i < count; i += 1) {
			text.append(i > 0 ? ", " : "");
			text.append(self.simple());
		}
		return text.toString();
	}

	string block(i64 count) {
		i64 known = self.variables.length;
		i64 functions = self.functions.length;
		StringBuilder text = StringBuilder();
		text.append("{\n");
		for (i64 i = 0; i < count; i += 1) {
			text.append(self.statement());
		}
		text.append("}");
		self.variables.resize(known, "");
		self.functions.resize(functions, "");
		return text.toString();
	}

	string statement() {
		if (self.depth > 4) {
			return f"{self.expression()};\n";
		}
		self.depth += 1;
		string made = self.anyStatement();
		self.depth -= 1;
		return made + "\n";
	}

	string anyStatement() {
		switch (self.next(24)) {
			case 0:
				return f"if ({self.expression()}) {self.block(2)}";
			case 1:
				return f"if ({self.expression()}) {self.block(1)} else {self.block(2)}";
			case 2:
				string loop = self.fresh("i");
				i64 count = self.next(8);
				string head = f"for (let {loop} = 0; {loop} < {count}; {loop} += 1) ";
				self.variables.push(loop);
				self.loops += 1;
				string body = self.block(3);
				self.loops -= 1;
				self.variables.pop();
				return head + body;
			case 3:
				string each = self.fresh("e");
				string head = f"for (let {each} in {self.expression()}) ";
				self.variables.push(each);
				self.loops += 1;
				string body = self.block(2);
				self.loops -= 1;
				self.variables.pop();
				return head + body;
			case 4:
				string counter = self.fresh("w");
				self.loops += 1;
				string made = f"let {counter} = 0; while ({counter} < {self.next(6)}) " + "{ " + f"{counter} += 1; {self.block(2)}" + " }";
				self.loops -= 1;
				self.variables.push(counter);
				return made;
			case 5:
				string caught = self.fresh("c");
				string body = self.block(2);
				self.variables.push(caught);
				string handler = self.block(1);
				self.variables.pop();
				return f"try {body} catch ({caught}) " + "{ " + f"print('caught', {caught}); {handler}" + " }";
			case 6:
				string name = self.fresh("f");
				string a = self.fresh("a");
				string b = self.fresh("b");
				i64 known = self.variables.length;
				bool outer = self.inFunction;
				i64 loops = self.loops;
				self.loops = 0;
				self.inFunction = true;
				self.variables.push(a);
				self.variables.push(b);
				string body = self.block(3);
				string result = self.simple();
				self.inFunction = outer;
				self.loops = loops;
				self.variables.resize(known, "");
				self.functions.push(name);
				return f"fn {name}({a}, {b}) " + "{ " + f"{body} return {result};" + " }";
			case 7:
				return self.variables.isEmpty ? "0;" : f"{self.pick(self.variables)} = {self.expression()};";
			case 8:
				return self.variables.isEmpty ? "0;" : f"{self.pick(self.variables)} = {self.expression()};";
			case 9:
				return self.variables.isEmpty ? "0;" : f"{self.pick(self.variables)}.{self.key()} = {self.expression()};";
			case 10:
				return self.variables.isEmpty ? "0;" : f"{self.pick(self.variables)}[{self.expression()}] = {self.expression()};";
			case 11:
				return self.variables.isEmpty ? "0;" : f"{self.pick(self.variables)} += {self.expression()};";
			case 12:
				return self.inFunction ? f"if ({self.simple()} == {self.simple()}) " + "{ " + f"return {self.expression()};" + " }" : f"{self.expression()};";
			case 13:
				return self.loops > 0 ? f"if ({self.simple()} == {self.next(4)}) " + "{ " + self.pick(["break;", "continue;"]) + " }" : f"{self.expression()};";
			case 14:
				return f"throw {self.expression()};";
			case 15:
				return f"print({self.expression()});";
			case 16:
				return f"print({self.expression()}, {self.simple()});";
			case 17:
				string made = self.fresh("g");
				string text = f"let {made} = " + "() => { " + f"return {self.expression()};" + " };";
				self.variables.push(made);
				return text;
			default:
				string name = self.fresh("v");
				string text = f"let {name} = {self.expression()};";
				self.variables.push(name);
				return text;
		}
	}

	string script() {
		StringBuilder text = StringBuilder();
		i64 count = 4 + self.next(12);
		bool catches = self.next(4) > 0;
		for (i64 i = 0; i < count; i += 1) {
			string made = self.statement();
			// A declaration stays outside, because its name ends with the block.
			if (catches && !made.startsWith("let ") && !made.startsWith("fn ")) {
				made = "try { " + made + "} catch (e0) { print('error', e0); }\n";
			}
			text.append(made);
		}
		text.append(self.simple());
		return text.toString();
	}

	/// The limits for a script. Every third one has a small budget, and every fifth one little memory.
	ScriptPermissions limits(i64 seed) {
		ScriptPermissions made = ScriptPermissions.standard();
		if (seed % 3 == 0) {
			made.maxInstructions = 1 + self.next(400);
		}
		if (seed % 5 == 0) {
			made.maxMemoryItems = 5 + self.next(200);
		}
		if (seed % 11 == 0) {
			made.maxCallDepth = 1 + self.next(4);
		}
		return made;
	}
}
"""

STOPPED = r"""
void main() {
	Vector<i64> seeds = [SEEDS];
	for seed in seeds {
		Generator generator = Generator(seed);
		string source = generator.script();
		ScriptEngine engine = ScriptEngine(generator.limits(seed));
		string end = "none";
		try { engine.eval(source); } catch (ScriptError error) { end = error.message(); }
		Console.print(f"{seed}|{end}|{engine.instructionsUsed}");
	}
}
"""

# The loop has instructions that need only registers, and one that changes a list of the host's.
EVERY_LIMIT = r"""
void main() {
	i64 wrong = 0;
	for (i64 limit = 1; limit <= 400; limit += 1) {
		ScriptPermissions permissions = ScriptPermissions.standard();
		permissions.maxInstructions = limit;
		ScriptEngine engine = ScriptEngine(permissions);
		Vector<ScriptValue> seen = [ScriptValue.ofInt(0)];
		string end = "none";
		try {
			engine.setGlobal("seen", ScriptValue.ofList(seen));
			engine.eval("fn count() { let n = 0; while (true) { n += 1; let half = n / 2; let isSmall = half < 3; let one = 1; let none = null; seen[0] = n; let sum = n + one; } }\ncount();");
		} catch (ScriptBudgetError error) {
			end = error.text;
		}
		if (end != f"instruction budget exceeded ({limit})" || engine.instructionsUsed != limit + 1) {
			wrong += 1;
			Console.print(f"{limit}: {end}, {engine.instructionsUsed}");
		}
	}
	Console.print(f"{wrong} wrong");
}
"""


class RandomScripts(_SharedStoreTestCase):
    def test_scripts_stop_where_they_should(self):
        lines = self._run(DEPS, GENERATOR + STOPPED.replace("SEEDS", ", ".join(map(str, STOPS))))
        found = {int(seed): (error, int(count)) for seed, error, count in (line.split("|") for line in lines)}
        self.assertEqual({seed: error for seed, (error, _) in found.items()}, {seed: error for seed, (error, _) in STOPS.items()})
        for seed, (error, least) in STOPS.items():
            most = least + (0 if "instruction budget" in error else MOST_SEARCH_WORK)
            self.assertTrue(least <= found[seed][1] <= most, f"seed {seed}: {found[seed][1]} instructions, not {least} to {most}")

    def test_every_instruction_limit_stops_right_after_it(self):
        program = "import Library.Scripting.{Engine, Error, Permissions, Value};\n" + EVERY_LIMIT
        self.assertEqual(self._run(DEPS, program), ["0 wrong"])


if __name__ == "__main__":
    unittest.main()
