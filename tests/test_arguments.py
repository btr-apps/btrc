"""Named and default arguments on functions, methods, constructors, generics and optional calls.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import unittest

from test_language import Case
from manifests import manifest


class Arguments(Case):
    def test_editing_a_default_expression_does_not_recompile_callers(self):
        # Default expressions compile into helpers in the declaring module, so changing `0` to `42`
        # leaves the caller's generated C byte-identical and skips recompiling the caller.
        workspace = self.workspace("Hello")
        lib = "public i64 pick(i64 value = 0) {\n\treturn value;\n}\n"
        workspace.write("Lib.btrc", lib)
        workspace.main("Console.print(pick());", before="import Hello.Lib;\n\n")
        first = workspace.build()
        self.assertEqual(first.diagnostics, [])
        self.assertEqual(workspace.output(first), ["0"])
        caller_c_before = workspace.c("Hello.Program")

        workspace.write("Lib.btrc", lib.replace("= 0", "= 42"))
        second = workspace.build()
        self.assertEqual(second.diagnostics, [])
        self.assertEqual(workspace.output(second), ["42"])
        self.assertEqual(workspace.c("Hello.Program"), caller_c_before)
        self.assertNotIn("check Hello.Program.main", second.ran())
        self.assertNotIn("compile Hello.Program", second.ran())

    def test_renaming_a_parameter_rechecks_named_callers_only(self):
        workspace = self.workspace("Hello")
        lib = "public i64 pick(i64 value = 0) {\n\treturn value;\n}\n"
        workspace.write("Lib.btrc", lib)
        workspace.write("Pos.btrc", "import Hello.Lib;\n\npublic i64 pos() {\n\treturn pick(5);\n}\n")
        workspace.main("Console.print(pick(value = 7));", before="import Hello.Lib;\nimport Hello.Pos;\n\n")
        first = workspace.build()
        self.assertEqual(first.diagnostics, [])

        workspace.write("Lib.btrc", "public i64 pick(i64 amount = 0) {\n\treturn amount;\n}\n")
        second = workspace.build()
        self.assertEqual(second.diagnostics, ["Program.btrc:5:21: error E0103: 'pick' has no parameter 'value'"])
        self.assertIn("check Hello.Program.main", second.ran())
        self.assertNotIn("check Hello.Pos.pos", second.ran())

    def test_native_declaration_cannot_have_default_values(self):
        workspace = self.workspace("Hello")
        workspace.write("btrc.toml", manifest("Hello", native=True))
        workspace.main("Console.print(true);", before="@native i64 f(i64 x = 5);\n\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics,
                         ["Program.btrc:1:13: error E0103: 'f' can't declare default values with '@native'"])


if __name__ == "__main__":
    unittest.main()
