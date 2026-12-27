"""What an edit of a function changes in the code that uses it as a value. What functions do is in tests/packages/Language."""

from __future__ import annotations

import unittest

from test_build import Workspace
from test_language import Case


class VectorFunctionalAndInline(Case):
    def test_incremental_nothrow_toggle_and_parallel_determinism(self):
        ws = Workspace(self, "Gallery")
        ws.write("Callee.btrc", "public i64 work(i64 x) { return x + 1; }\n")
        ws.main(
            "var f = work;",
            "Console.print(f(4));",
            before="import Gallery.Callee;\n\n",
        )
        res1 = ws.build(jobs=1)
        self.assertEqual(res1.diagnostics, [])
        c_before = ws.c("Gallery.Program")
        self.assertIn("btrc__failed__", c_before)
        # Parallel build emits byte-identical C.
        ws2 = Workspace(self, "Gallery")
        ws2.write("Callee.btrc", "public i64 work(i64 x) { return x + 1; }\n")
        ws2.main("var f = work;", "Console.print(f(4));", before="import Gallery.Callee;\n\n")
        self.assertEqual(ws2.build(jobs=4).diagnostics, [])
        self.assertEqual(c_before, ws2.c("Gallery.Program"))
        # Adding @noThrow to work removes `btrc__failed__` on `f(4)`!
        ws.write("Callee.btrc", "@noThrow public i64 work(i64 x) { return x + 1; }\n")
        self.assertEqual(ws.build().diagnostics, [])
        self.assertNotIn("btrc__failed__", ws.c("Gallery.Program"))


if __name__ == "__main__":
    unittest.main()
