"""Checked effect annotations, override subtyping, runtime contracts, and cache isolation.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_effects.py
"""

import unittest

from test_language import Case


class Effects(Case):
    """@noThrow, @realtime, @dsp, @alloc, @ui, @blocking, @allocates, @arenaAllocates, @requires, @ensures."""

    def test_incremental_invalidation_and_parallel_determinism(self):
        helper = "public i64 calc(i64 x) {\n\treturn x + 1;\n}\n"
        main_before = (
            "import Gallery.Helper;\n\n"
            "@noThrow\n"
            "i64 useCalc(i64 x) {\n"
            "\treturn calc(x);\n"
            "}\n\n"
        )
        ws = self.program(("Console.print(useCalc(4));",), main_before, "Gallery", {"Helper": helper})
        first = ws.build()
        self.assertEqual(first.diagnostics, [])
        self.assertEqual(ws.output(first), ["5"])
        # Editing Helper.calc to throw invalidates cross-module effect check on Program.useCalc.
        ws.edit("Helper.btrc", "return x + 1;", 'throw Error("boom");')
        bad = ws.build()
        self.assertEqual(bad.diagnostics, [
            "Program.btrc:5:9: error E0136: 'useCalc' forbids 'throws', reached 'throws' via useCalc > calc"])
        # Reverting Helper.calc makes it pass again cleanly.
        ws.edit("Helper.btrc", 'throw Error("boom");', "return x + 2;")
        fixed = ws.build()
        self.assertEqual(fixed.diagnostics, [])
        self.assertEqual(ws.output(fixed), ["6"])
        # Toggling @noThrow on Helper.calc updates caller C to drop btrc__failed__().
        self.assertIn("btrc__failed__", ws.c("Gallery.Program"))
        ws.edit("Helper.btrc", "public i64 calc", "@noThrow\npublic i64 calc")
        fast = ws.build()
        self.assertEqual(fast.diagnostics, [])
        use_body = ws.c("Gallery.Program").split("int64_t Gallery__Program__useCalc(int64_t x) {")[1].split("\n}\n")[0]
        self.assertNotIn("btrc__failed__", use_body)
        # Parallel build (jobs=4) produces byte-identical C to jobs=1.
        ws1 = self.program(("Console.print(useCalc(4));",), main_before, "Gallery", {"Helper": "@noThrow\n" + helper})
        ws4 = self.program(("Console.print(useCalc(4));",), main_before, "Gallery", {"Helper": "@noThrow\n" + helper})
        self.assertEqual(ws1.build(jobs=1).diagnostics, [])
        self.assertEqual(ws4.build(jobs=4).diagnostics, [])
        for mod in ("Gallery.Program", "Gallery.Helper"):
            self.assertEqual(ws1.c(mod), ws4.c(mod))


if __name__ == "__main__":
    unittest.main()
