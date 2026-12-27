"""Tuples and destructuring: variadic Tuple<T...>, var (a, b) = ..., and _ discards.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest test_tuples
"""

import unittest

from test_language import Case


class Tuples(Case):
    def test_plain_tuples_emit_no_rc_helpers(self):
        before = "(i64, bool) pair() {\n\treturn (9, true);\n}\n\n"
        workspace = self.prints(
            ["9", "true"],
            "var p = pair();",
            "var q = p;",
            "var (a, b) = q;",
            "Console.print(a);",
            "Console.print(b);",
            before=before,
        )
        c_text = workspace.c("Hello.Program")
        self.assertIn("typedef struct Tuple__2__i64__0__bool__0", c_text)
        self.assertNotIn("Tuple__2__i64__0__bool__0__retain__", c_text)
        self.assertNotIn("Tuple__2__i64__0__bool__0__release__", c_text)


if __name__ == "__main__":
    unittest.main()
