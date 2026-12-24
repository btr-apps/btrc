"""Loops in code with `@realtime` or `@dsp` end: by a number that each round moves to a limit, or by `@proven("why")`.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest test_loop_ends
"""

import unittest

from test_language import Case

NO_END = ("nothing shows that this '{0}' ends: compare a number that each round moves with a limit, or say why it ends "
          "with '@proven(\"why\")'")


class LoopEnds(Case):
    def test_a_loop_whose_number_moves_to_a_limit_ends(self):
        before = (
            "@realtime i64 counts(i64 limit) {\n"
            "\ti64 sum = 0;\n"
            "\tfor (i64 i = 0; i < limit; i += 1) { sum += i; }\n"
            "\tfor (i64 i = limit; i > 0; i -= 1) { sum += i; }\n"
            "\tfor (i32 i = 0; i <= 10; i += 4) { sum += 1; }\n"
            "\ti64 low = 0;\n"
            "\ti64 high = limit;\n"
            "\twhile (low < high) {\n"
            "\t\tif ((low & 1) == 0) { low += 1; continue; }\n"
            "\t\tif (low > 5) { low += 2; } else { high -= 1; low += 1; }\n"
            "\t}\n"
            "\treturn sum + low;\n"
            "}\n\n"
            "// The step is above 0 because of the test before it.\n"
            "@realtime i64 blocks(i64 frames, i64 size) {\n"
            "\ti64 done = 0;\n"
            "\ti64 rounds = 0;\n"
            "\twhile (done < frames) {\n"
            "\t\ti64 n = Math.min(frames - done, size);\n"
            "\t\tif (n <= 0) { return -1; }\n"
            "\t\tdone += n;\n"
            "\t\trounds += 1;\n"
            "\t}\n"
            "\treturn rounds;\n"
            "}\n\n"
            "// And here because its parameter says so.\n"
            "@realtime i64 stepped(i64 frames, @range(min = 1) i64 step) {\n"
            "\ti64 rounds = 0;\n"
            "\ti64 at = 0;\n"
            "\tdo { at += step; rounds += 1; } while (at < frames);\n"
            "\treturn rounds;\n"
            "}\n\n"
            "@realtime i64 bytes(u64 value) {\n"
            "\ti64 count = 0;\n"
            "\tfor (u64 rest = value; rest != 0; rest >>= 8) { count += 1; }\n"
            "\treturn count;\n"
            "}\n\n"
            "@realtime i64 listed(Vector<i64> list) {\n"
            "\ti64 sum = 0;\n"
            "\tfor each in list { sum += each; }\n"
            "\ti64 at = 0;\n"
            "\twhile (at < list.length) {\n"
            "\t\twhile (at >= 0 && at < list.length && list[at] < 0) { at += 1; }\n"
            "\t\tat += 1;\n"
            "\t}\n"
            "\treturn sum + at;\n"
            "}\n\n"
            "struct Meter {\n"
            "\tpublic i64 sum = 0;\n"
            "\ti64 count = 4;\n\n"
            "\t@mut @realtime public void run() { for (i64 i = 0; i < self.count; i += 1) { self.sum += i; } }\n"
            "}\n\n"
            "@realtime i64 tries() {\n"
            "\ti64 count = 0;\n"
            "\t@proven(\"the third round leaves it\") while (true) { count += 1; if (count == 3) { break; } }\n"
            "\t@proven(\"the ninth round leaves it\") for (i64 i = 0; true; i += 1) { if (i == 9) { break; } }\n"
            "\treturn count;\n"
            "}\n\n"
            "// Code without the rule can wait for as long as it wants.\n"
            "i64 waits(i64 value) { i64 left = value; while (left != 0) { left -= 1; } return left; }\n\n"
        )
        self.prints(
            ["110", "4", "4", "3", "5", "6", "3", "0"],
            "Console.print(counts(10));", "Console.print(blocks(100, 32));", "Console.print(stepped(10, 3));",
            "Console.print(bytes(70000));", "Console.print(listed([1, -2, 3]));", "var meter = Meter();", "meter.run();",
            "Console.print(meter.sum);", "Console.print(tries());", "Console.print(waits(3));",
            before=before, corpus="Gallery",
        )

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

    def test_the_rule_reaches_what_the_code_calls(self):
        self.reports("Program.btrc:7:30: error E0136: 'mix' forbids 'unboundedLoop', reached 'unboundedLoop' via mix > "
                     "wait",
                     before="i64 wait(i64 start) {\n\ti64 n = start;\n\twhile (n != 5) { n += 2; }\n\treturn n;\n}\n\n"
                            "@realtime i64 mix() { return wait(1); }\n\n")

    def test_a_proof_needs_a_reason_and_a_loop(self):
        self.reports("Program.btrc:4:10: error E0001: expected '(', found 'while'",
                     "@proven while (true) { }")
        self.reports("Program.btrc:4:2: error E0142: '@proven' goes before a loop",
                     "@proven(\"why\") if (true) { }")


if __name__ == "__main__":
    unittest.main()
