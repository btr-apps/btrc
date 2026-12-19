"""Known bugs. Each test is the smallest program that shows one, and says what should happen.

Every test is marked expectedFailure, so the suite passes while the bug stands and fails the day
it is fixed. The fix moves the test to test_build.py without the mark. The comment on each mark
is what happens today.
"""

import shutil
import unittest

from test_build import ROOT, Workspace

COUNTERS = "import Objects.Counters;\n"


class KnownBugs(unittest.TestCase):
    def build(self, files: dict[str, str], corpus: str) -> tuple[list[str], list[str]]:
        """Builds a corpus package with these files written over it. Returns the diagnostics, and
        what the program prints when there are none."""
        workspace = Workspace(self, corpus)
        for name, text in files.items():
            (workspace.package / name).write_text(text)
        result = workspace.build()
        return result.diagnostics, [] if result.diagnostics else workspace.output(result)

    def prints(self, expected: list[str], program: str, corpus: str = "Hello", **modules: str) -> None:
        files = {"Program.btrc": program} | {f"{name}.btrc": text for name, text in modules.items()}
        self.assertEqual(self.build(files, corpus), ([], expected))

    def refused(self, program: str, code: str = "", corpus: str = "Hello") -> None:
        """btrc refuses the program itself, with this error if one is named: the C compiler never
        sees it."""
        diagnostics, _ = self.build({"Program.btrc": program}, corpus)
        self.assertEqual(len(diagnostics), 1, diagnostics)
        self.assertNotIn("E0900", diagnostics[0])
        self.assertIn(code, diagnostics[0])

    # Memory.

    @unittest.expectedFailure  # the counter is freed when the field lets go of it, then read
    def test_an_argument_outlives_the_field_it_came_from(self):
        box = ("public class Box {\n\tpublic Counter item;\n\tpublic Box(Counter item) {\n\t\tself.item = item;\n\t}\n"
               "\tpublic void replace(Counter seen) {\n\t\tself.item = Counter(99);\n\t\tConsole.print(true);\n"
               "\t\tConsole.print(seen.value());\n\t}\n}\n")
        counters = (ROOT / "tests" / "corpus" / "Objects" / "Counters.btrc").read_text()
        program = COUNTERS + "void main() { Box box = Box(Counter(1)); box.replace(box.item); }"
        self.prints(["true", "1", "1", "99"], program, "Objects", Counters=counters + box)

    # Programs that should build, and don't.

    @unittest.expectedFailure  # E0102: unknown type 'Hello.Shapes.Box'
    def test_a_class_with_no_constructor_is_made_from_another_module(self):
        self.prints(["3"], "import Hello.Shapes;\nvoid main() { Box box = Box(); Console.print(box.v); }",
                    Shapes="public class Box { public i32 v = 3; }")

    @unittest.expectedFailure  # E0109: 'f' returns i32, so it must end with `return`
    def test_a_function_may_return_in_both_branches(self):
        self.prints(["1"], "i32 f(bool b) { if (b) { return 1; } else { return 2; } }\n"
                           "void main() { Console.print(f(true)); }")

    @unittest.expectedFailure  # E0109: the same
    def test_a_function_may_return_inside_a_block(self):
        self.prints(["1"], "i32 f() { { return 1; } }\nvoid main() { Console.print(f()); }")

    # Programs btrc accepts whose C the compiler or linker then refuses.

    @unittest.expectedFailure  # E0900: the blocks are dropped from the C, so `x` is declared twice
    def test_a_name_is_free_again_after_the_block_that_declared_it(self):
        self.prints(["2"], "void main() { { { i32 x = 1; } } i32 x = 2; Console.print(x); }")

    @unittest.expectedFailure  # E0900: the same, for a loop's variable
    def test_a_name_is_free_again_after_a_loop_in_a_block(self):
        self.prints(["5"], "void main() { { for (i32 i = 0; i < 1; i += 1) { } } i32 i = 5; Console.print(i); }")

    @unittest.expectedFailure  # E0900: both functions are Hello_Geo_x_one in C
    def test_two_modules_never_share_a_c_name(self):
        self.prints(["1", "2"], "import Hello.Geo;\nimport Hello.Geo_x;\n"
                                "void main() { Console.print(x_one()); Console.print(one()); }",
                    Geo="public i32 x_one() { return 1; }", Geo_x="public i32 one() { return 2; }")

    @unittest.expectedFailure  # E0900: the C calls `puts`, which is now the local
    def test_a_local_may_have_the_name_of_a_c_function(self):
        self.prints(["true"], "void main() { i32 puts = 1; Console.print(true); }")

    @unittest.expectedFailure  # E0900: the literal is written as a C constant that doesn't fit
    def test_a_field_may_start_at_the_smallest_i64(self):
        self.prints(["-9223372036854775808"], "class Box { public i64 low = -9223372036854775808; public Box() { } }\n"
                                              "void main() { Box box = Box(); Console.print(box.low); }")

    @unittest.expectedFailure  # E0900: nothing defines `cube`
    def test_a_function_needs_a_body(self):
        self.refused("i32 cube(i32 x);\nvoid main() { Console.print(cube(2)); }")

    @unittest.expectedFailure  # E0900: the C function has two parameters named self
    def test_a_parameter_cannot_be_named_self(self):
        self.refused("class Box { public Box() { } public void set(i32 self) { } }\nvoid main() { Box box = Box(); }")

    # Programs btrc accepts and shouldn't.

    @unittest.expectedFailure  # accepted, and the program prints 42: a call to `f` becomes that C
    def test_a_program_cannot_write_target_text(self):
        self.refused('@emit("41 + 1")\ni32 f() { return 1; }\nvoid main() { Console.print(f()); }')

    @unittest.expectedFailure  # accepted, and nothing checks what it promises
    def test_an_annotation_nothing_enforces_is_refused(self):
        self.refused("@realtime\nvoid main() { Console.print(true); }")

    @unittest.expectedFailure  # accepted, and it means nothing
    def test_only_a_member_can_be_static(self):
        self.refused("static i32 f() { return 1; }\nvoid main() { Console.print(f()); }")

    # Errors that name the wrong problem.

    @unittest.expectedFailure  # E0103: expected bool, found Objects.Counters.Counter
    def test_comparing_objects_says_nothing_compares_them(self):
        self.refused(COUNTERS + "void main() { Counter a = Counter(1); Console.print(a == a); }", "E0106", "Objects")

    # The language files.

    @unittest.expectedFailure  # the feature loads, and `++ x;` is then a syntax error
    def test_a_statement_may_start_with_a_symbol(self):
        workspace = Workspace(self)
        workspace.language = workspace.root / "language"
        shutil.copytree(ROOT / "language", workspace.language)
        (workspace.language / "features" / "test.btrd").write_text(
            '@shorthand("++ variable")\nvoid increment<T : integer>(@place T variable) {\n\tvariable += 1;\n}\n')
        (workspace.package / "Program.btrc").write_text("void main() { i32 x = 1; ++ x; Console.print(x); }")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["2"])

    @unittest.expectedFailure  # every function is checked again
    def test_a_comment_edit_in_the_language_checks_nothing_again(self):
        workspace = Workspace(self)
        workspace.language = workspace.root / "language"
        shutil.copytree(ROOT / "language", workspace.language)
        workspace.build()
        loops = workspace.language / "features" / "loops.btrd"
        loops.write_text(loops.read_text().replace("//! Loops built on `while`.", "//! Loops, edited."))
        self.assertEqual([step for step in workspace.build().ran() if step.startswith("check ")], [])


if __name__ == "__main__":
    unittest.main()
