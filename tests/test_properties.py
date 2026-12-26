"""Properties on classes and interfaces: computed, auto-properties, inheritance and optional reads.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import unittest

from test_language import Case


class Properties(Case):
    def test_a_property_without_code_is_inline_unless_the_program_replaces_one_of_that_name(self):
        workspace, more = self.workspace("Hello"), "import Hello.Mod;\n\n"
        workspace.write("Mod.btrc", "public class Counter {\n\t@realtime public i64 n { get; private set; } = 1;\n"
                                    "\tpublic i64 last { get; set; } = 5;\n\tpublic void step() { self.n += 1; }\n}\n")
        lines = ("Counter c = Counter();", "c.step();", "c.last += 1;", "Console.print(c.n * 10 + c.last);")
        workspace.main(*lines, before=more)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["26"])
        setter = "static inline void Hello__Mod__Counter__last__0n1__direct__("
        for each in ("c->Counter__n__backing__", "c->Counter__last__backing__", setter):  # reading one calls nothing
            self.assertIn(each, workspace.c("Hello.Program"))

        more += "class Fast extends Counter {\n\t@realtime public override i64 n { get => 7; }\n}\n\n"
        workspace.main("Counter c = Fast();", *lines[1:], before=more)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["76"])
        self.assertNotIn("c->Counter__n__backing__", workspace.c("Hello.Program"))
        self.assertNotIn("static inline int64_t Hello__Mod__Counter__n__direct__(", workspace.c("Hello.Program"))
        for each in ("c->Counter__last__backing__", setter):
            self.assertIn(each, workspace.c("Hello.Program"))


if __name__ == "__main__":
    unittest.main()
