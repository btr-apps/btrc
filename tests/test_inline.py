"""@inline functions, methods, operators and properties across modules and interfaces.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import unittest

from test_language import Case


class Inline(Case):
    def test_editing_toggling_inline_rebuilds_callers_across_modules(self):
        workspace = self.workspace("Hello")
        workspace.write("Lib.btrc", "@inline public i64 calc(i64 x) {\n\treturn x + 1;\n}\n")
        workspace.main("Console.print(calc(10));", before="import Hello.Lib;\n\n")
        first = workspace.build()
        self.assertEqual(first.diagnostics, [])
        self.assertEqual(workspace.output(first), ["11"])

        workspace.write("Lib.btrc", "@inline public i64 calc(i64 x) {\n\treturn x + 5;\n}\n")
        second = workspace.build()
        self.assertEqual(second.diagnostics, [])
        self.assertEqual(workspace.output(second), ["15"])
        self.assertIn("compile Hello.Program", second.ran())

        workspace.write("Lib.btrc", "public i64 calc(i64 x) {\n\treturn x + 7;\n}\n")
        third = workspace.build()
        self.assertEqual(third.diagnostics, [])
        self.assertEqual(workspace.output(third), ["17"])
        self.assertNotIn("static inline int64_t Hello__Lib__calc", workspace.c("Hello.Program"))

        workspace.write("Lib.btrc", "@inline public i64 calc(i64 x) {\n\treturn x + 9;\n}\n")
        fourth = workspace.build()
        self.assertEqual(fourth.diagnostics, [])
        self.assertEqual(workspace.output(fourth), ["19"])
        self.assertIn("static inline int64_t Hello__Lib__calc", workspace.c("Hello.Program"))


if __name__ == "__main__":
    unittest.main()
