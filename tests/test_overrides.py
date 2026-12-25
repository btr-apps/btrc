"""Restrictions of overrides and tasks: what an override in another module or package keeps, and what a build checks again."""

from unittest import mock

from test_soundness import Programs

from btrc import effect_graph
from manifests import manifest


class Overrides(Programs):
    def test_an_override_keeps_the_restrictions_of_its_callers(self):
        base = "public class Base { public Base() {} public i64 size() { return 1; } }"
        use = """
        import Gallery.Base;
        import Gallery.Loud;
        @realtime i64 tick(Base base) { return base.size(); }
        @ui i64 draw(Base base) { return base.size(); }
        """
        loud = "import Gallery.Base;\npublic class Loud extends Base {{ public Loud() {{ super(); }} {} }}"
        lines = ("Console.print(tick(Loud()) + draw(Loud()));",
                 "Console.print(spawn(() => { Base mine = Loud(); return mine.size(); }).join());")
        self.prints(["4", "2"], *lines, before=use, Base=base,
                    Loud=loud.format("public override i64 size() { return 2; }"))
        workspace = self.program(lines, use, "Gallery", {"Base": base, "Loud": loud.format(
            'static i64 calls = 0; '
            'public override i64 size() { Loud.calls += 1; Base made = Base(); Console.print("size"); return 2; }')})
        found = workspace.build().diagnostics
        self.assertEqual(4, len(found), found)  # one for each restriction that it breaks
        for who, effect in (("'tick'", "allocates"), ("'tick'", "blocks"), ("'draw'", "blocks"),
                            ("closure in 'main'", "sharedMut")):
            self.assertTrue(any(f"{who} forbids '{effect}'" in each and "Base.size > Loud.size" in each
                                for each in found), found)

    def test_an_override_in_another_package_keeps_the_restrictions_of_its_callers(self):
        workspace = self.program(("Task<f64> area = spawn(() => { Base mine = Loud(); return mine.size(); });",
                                  "Console.print(area.join() + draw(Loud()));"), """
        import Bases.Base;
        import Bases.User;
        class Loud extends Base {
            static i64 calls = 0;
            public Loud() { super(); }
            public override f64 size() { Loud.calls += 1; Console.print("size"); return 2.0; }
        }
        """, "Gallery", {})
        workspace.add("Bases", manifest("Bases", folders={"Library.Core": "../Core"}),
                      Base="public class Base { public Base() {} public f64 size() { return 1.0; } }",
                      User="import Bases.Base;\n@ui public f64 draw(Base base) { return base.size(); }")
        declared = workspace.package / "btrc.toml"
        declared.write_text(declared.read_text() + 'Bases = { path = "../Bases" }\n')
        found = workspace.build().diagnostics
        self.assertEqual(2, len(found), found)
        self.assertTrue(any("'draw' forbids 'blocks'" in each for each in found), found)
        self.assertTrue(any("closure in 'main' forbids 'sharedMut'" in each for each in found), found)

    def test_an_implementation_in_another_package_keeps_the_restrictions_of_its_callers(self):
        workspace = self.program(("Console.print(spawn(() => asked(Loud())).join());",), """
        import Bases.IAsked;
        import Bases.User;
        class Loud implements IAsked {
            static i64 calls = 0;
            public Loud() {}
            public i64 ask() { Loud.calls += 1; return 2; }
        }
        """, "Gallery", {})
        workspace.add("Bases", manifest("Bases", folders={"Library.Core": "../Core"}),
                      IAsked="public interface IAsked { i64 ask(); }",
                      User="import Bases.IAsked;\npublic i64 asked(IAsked each) { return each.ask(); }")
        declared = workspace.package / "btrc.toml"
        declared.write_text(declared.read_text() + 'Bases = { path = "../Bases" }\n')
        found = workspace.build().diagnostics
        self.assertEqual(1, len(found), found)
        self.assertIn("reached 'sharedMut' via main > asked > IAsked.ask > Loud.ask", found[0])

    def test_an_override_checks_nothing_again_but_the_restrictions(self):
        base = "public class Base { public Base() {} public i64 size() { return 1; } }"
        user = "import Gallery.Base;\n@ui public i64 draw(Base base) { return base.size(); }"
        workspace = self.prints(["1"], "Base base = Base();", "Console.print(draw(base));",
                                before="import Gallery.Base;\nimport Gallery.User;\nimport Gallery.Other;\n",
                                Base=base, User=user, Other="public class Other { public Other() {} }")

        def rebuilt(text: str, errors: int = 0) -> list[str]:
            workspace.write("Other.btrc", text)
            result = workspace.build()
            self.assertEqual(errors, len(result.diagnostics), result.diagnostics)
            return [each for each in result.ran() if each.startswith("check") and " Gallery.Other" not in each]

        other = "import Gallery.Base;\npublic class Other extends Base {{ public Other() {{ super(); }} {} }}"
        self.assertEqual([], rebuilt(other.format("")))
        self.assertEqual([], rebuilt(other.format("public override i64 size() { return 2; }")))
        self.assertEqual([], rebuilt(other.format("public override i64 size() { return 3; }")))
        self.assertEqual([], rebuilt(other.format(
            'public override i64 size() { Console.print("size"); return 3; }'), errors=1))
        self.assertEqual([], rebuilt(other.format("public override i64 size() { return 3; }")))

    def test_the_restrictions_are_searched_again_only_when_what_code_does_changes(self):
        workspace = self.prints(["3"], "Console.print(draw(1));",
                                before="i64 less(i64 n) { return n - 1; }\ni64 more(i64 n) { return n + 2; }\n"
                                       "@ui i64 draw(i64 n) { return more(n); }\n")
        for old, new, searches in (("n + 2", "n + 5", 0), ("return n + 5", "return less(n + 5)", 1),
                                   ("n - 1", "n - 2", 0)):
            workspace.edit("Program.btrc", old, new)
            with mock.patch.object(effect_graph, "verify", wraps=effect_graph.verify) as search:
                self.assertEqual([], workspace.build().diagnostics)
            self.assertEqual(searches, search.call_count, new)

    def test_what_a_task_captures_is_checked_again_when_its_type_changes(self):
        workspace = self.prints(["3"], "Fixed three = Fixed();", "Console.print(spawn(() => three.size()).join());",
                                before="import Gallery.Fixed;\n",
                                Fixed="public class Fixed { public i64 n = 0; @send public i64 size() { return 3; } }")
        workspace.write("Fixed.btrc", "public class Fixed { public i64 n = 0; public i64 size() { self.n += 1; return 3; } }")
        self.assertIn("sharedMut", str(workspace.build().diagnostics))
