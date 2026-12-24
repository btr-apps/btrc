"""What the script language means: the variables of loops, and long chains of branches.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_scripting_language
"""

from __future__ import annotations

import unittest

from test_scripting_limits import DEPS, HEADER
from test_stdlib_scripting_structs import _SharedStoreTestCase


class ScriptLanguage(_SharedStoreTestCase):
    def results(self, sources: list[str]) -> list[str]:
        """What each script gives, in an engine of its own."""
        shown = "".join('\tConsole.print(attempt(ScriptEngine(), "' + source.replace('"', '\\"') + '"));\n' for source in sources)
        return self._run(DEPS, HEADER + "\nvoid main() {\n" + shown + "}\n")

    @unittest.expectedFailure  # They share one variable, so each function gives the last value.
    def test_each_turn_of_a_loop_has_its_own_variables(self):
        call = " let r = []; for (let f in fs) { push(r, f()); } str(r)"
        self.assertEqual(self.results([
            "let fs = []; for (let i = 0; i < 3; i += 1) { push(fs, () => i); }" + call,
            "let fs = []; for (let x in ['a', 'b', 'c']) { push(fs, () => x); }" + call,
            "let fs = []; let n = 0; while (n < 3) { let m = n * 10; push(fs, () => m); n += 1; }" + call,
            "let fs = []; for (let i = 0; i < 6; i += 1) { if (i % 2 == 0) { continue; } push(fs, () => i); if (i == 5) { break; } }" + call,
            "let fs = []; for (let x in [1, 2]) { let empty; push(fs, () => empty); empty = x; }" + call,
            "let fs = []; for (let x in [1, 2]) { try { throw 'e' + str(x); } catch (e) { push(fs, () => e); } }" + call,
            "let fs = []; for (let x in [1, 2]) { fn fact(n) { return n <= 0 ? x : fact(n - 1); } push(fs, () => fact(3)); }" + call,
            "let fs = []; for (let x in [1, 2]) { fn own() { return x; } push(fs, () => own()); }" + call,
            "let fs = []; for (let i = 0; i < 2; i += 1) { for (let j = 0; j < 2; j += 1) { push(fs, () => () => i * 10 + j); } }"
            " let r = []; for (let f in fs) { push(r, f()()); } str(r)",
            "fn made() { let fs = []; for (let i = 0; i < 3; i += 1) { push(fs, () => i); } return fs; } let fs = made();" + call,
        ]), ["[0, 1, 2]", "[a, b, c]", "[0, 10, 20]", "[1, 3, 5]", "[1, 2]", "[e1, e2]", "[1, 2]", "[1, 2]", "[0, 1, 10, 11]", "[0, 1, 2]"])

    @unittest.expectedFailure  # The second turn changes what a function of the first one sees.
    def test_functions_of_one_turn_share_its_variables(self):
        self.assertEqual(self.results([
            # What a function changes, the loop and the other functions of the same turn see.
            "let r = []; for (let i = 0; i < 6; i += 1) { let skip = () => { i += 1; }; skip(); push(r, i); } str(r)",
            "let r = []; for (let x in [1, 2]) { let n = 0; let up = () => { n += x; }; up(); up(); push(r, n); } str(r)",
            "let gs = []; for (let i = 0; i < 2; i += 1) { let n = i; push(gs, [() => { n += 1; }, () => n]); }"
            " gs[0][0](); gs[0][0](); gs[1][0](); str([gs[0][1](), gs[1][1]()])",
            # The step of a loop changes the variable of the next turn.
            "let first = null; for (let i = 0; i < 3; i += 1) { if (first == null) { first = () => i; } } first()",
            "let n = 0; let f = () => n; for (let i = 0; i < 3; i += 1) { n += i; } f()",
            "let f = null; let r = []; for (let i = 0; i < 3; i += 1) { if (f != null) { push(r, f()); } f = () => i; } str(r)",
        ]), ["[1, 3, 5]", "[2, 4]", "[2, 2]", "0", "3", "[0, 1]"])

    @unittest.expectedFailure  # "expression or statement nesting too deep (max 64)"
    def test_a_chain_of_branches_is_not_nested(self):
        branches = "if (n == 0) { return 'b0'; }" + "".join(f" else if (n == {i}) {{ return 'b{i}'; }}" for i in range(1, 99))
        choices = "".join(f"n == {i} ? 'c{i}' : " for i in range(100))
        lines = self._run(DEPS, HEADER + f"""
string source() {{
	StringBuilder all = StringBuilder();
{"".join(f'	all.append("{part}");' + chr(10) for part in _parts("fn branch(n) { " + branches + " else { return 'none'; } } fn choice(n) { return " + choices + "'none'; }"))}
	return all.toString();
}}

void main() {{
	ScriptEngine engine = ScriptEngine();
	engine.eval(source());
	string script = "str([branch(0), branch(1), branch(60), branch(98), branch(99), choice(0), choice(60), choice(99), choice(100)])";
	Console.print(attempt(engine, script));
}}
""")
        self.assertEqual(lines, ["[b0, b1, b60, b98, none, c0, c60, c99, none]"])


def _parts(text: str) -> list[str]:
    return [text[i:i + 1000] for i in range(0, len(text), 1000)]


if __name__ == "__main__":
    unittest.main()
