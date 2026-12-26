"""Loops in code with `@realtime` or `@dsp` end: by a number that each round moves to a limit, or by `@proven("why")`.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest test_loop_ends
"""

import unittest

from test_language import Case

NO_END = ("nothing shows that this '{0}' ends: compare a number that each round moves with a limit, or say why it ends "
          "with '@proven(\"why\")'")


class LoopEnds(Case):
    def test_a_loop_that_nothing_shows_to_end_is_an_error(self):
        wrong = {
            "while (n != 5) { n += 2; }": "while",
            "while (n > 0.5) { n = n * 0.5; }": "while",
            "while (true) { n += 1; }": "while",
            "for (i64 i = 0; i < n; i += step) { }": "for",  # a step of 0
            "for (i64 i = 0; i < n; i -= 1) { }": "for",
            "for (u64 i = 9; i >= 0; i -= 1) { }": "for",  # every number of the type is at least 0
            "for (i64 i = 0; i < n; i += 1) { n += 1; }": "for",
            "i64 i = 0; while (i < n) { if (i != 3) { i += 1; } }": "while",
            "i64 i = 0; while (i < n) { if (i == 3) { continue; } i += 1; }": "while",
        }
        for rule in ("@realtime", "@dsp"):
            for code, loop in wrong.items():
                with self.subTest(rule=rule, code=code):
                    kind = "f64" if "0.5" in code else "i64"
                    result = self.program((), f"{rule} void run({kind} start, i64 step) {{\n\t{kind} n = start;\n"
                                          f"\t{code}\n}}\n\n", "Hello", {}).build()
                    self.assertEqual(len(result.diagnostics), 1, result.diagnostics)
                    self.assertIn(f"error E0136: {NO_END.format(loop)}", result.diagnostics[0])


if __name__ == "__main__":
    unittest.main()
