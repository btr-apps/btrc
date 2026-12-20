"""The engine's law, held to a second language: Tally is defined in tests/tally/language and
nowhere else, and these tests build programs in it with the same Python that builds everything.

They cover what a language gets from the engine without writing any of it: a parser from its
patterns, checks from its signatures, shorthands that lower through their bodies, C from its
target's templates, a build that reruns only what an edit reaches, and a loader that refuses what
it doesn't understand.

From the repository root:
    nix develop -c python3 -m unittest tests.test_tally
"""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "compiler" / "python"))

from btrc.build import Result, build  # noqa: E402

TALLY = ROOT / "tests" / "tally"

SQUARES_C = """\
// Sums.Squares, written by the engine from Tally. Don't edit.

#include <stdint.h>

int32_t Sums__Squares__square(int32_t n);
int32_t Sums__Squares__sumOfSquares(int32_t n);

int32_t Sums__Squares__square(int32_t n) {
	return (int32_t)((uint32_t)n * (uint32_t)n);
}

int32_t Sums__Squares__sumOfSquares(int32_t n) {
	int32_t total = 0;
	{
		int32_t i = 1;
		int32_t limit = n;
		while (!(limit < i)) {
			total = (int32_t)((uint32_t)total + (uint32_t)Sums__Squares__square(i));
			i = (int32_t)((uint32_t)i + (uint32_t)1);
		}
	}
	return total;
}
"""


class Workspace:
    """A private copy of the Sums package and of the Tally language, with its own cache unless it
    is given one to share."""

    def __init__(self, test: unittest.TestCase, store: Path | None = None):
        directory = tempfile.TemporaryDirectory(prefix="btrc-test-")
        test.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.package, self.language = self.root / "Sums", self.root / "language"
        shutil.copytree(TALLY / "Sums", self.package)
        shutil.copytree(TALLY / "language", self.language)
        self.store = store or self.root / "store"

    def build(self, jobs: int = 1) -> Result:
        return build(self.package, self.store, jobs=jobs, language=self.language)

    def edit(self, path: Path, old: str, new: str) -> None:
        text = path.read_text()
        assert old in text, f"{old!r} isn't in {path.name}"
        path.write_text(text.replace(old, new, 1))

    def main(self, *lines: str) -> None:
        """Replaces what the program does when it starts."""
        text = (self.package / "Main.tally").read_text()
        body = "".join(f"\t{line}\n" for line in lines)
        (self.package / "Main.tally").write_text(f"{text[:text.index('start')]}start\n{body}end\n")

    def written(self, module: str) -> str:
        return (self.package / "build" / "c11" / f"{module}.c").read_text()

    def output(self, result: Result) -> list[str]:
        process = subprocess.run([str(result.executable)], capture_output=True, text=True, timeout=10, check=True)
        return process.stdout.splitlines()


class Program(unittest.TestCase):
    def setUp(self):
        self.workspace = Workspace(self)

    def run_main(self, *lines: str) -> list[str]:
        self.workspace.main(*lines)
        result = self.workspace.build()
        self.assertEqual(result.diagnostics, [])
        return self.workspace.output(result)

    def test_builds_and_runs(self):
        result = self.workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(self.workspace.output(result), ["385", "3000000000", "-2147483648", "yes"])

    def test_writes_c_from_the_templates(self):
        self.assertEqual(self.workspace.build().diagnostics, [])
        self.assertEqual(self.workspace.written("Sums.Squares"), SQUARES_C)

    def test_parentheses_go_only_where_c_needs_or_asks_for_them(self):
        output = self.run_main("let a: whole = 2",
                               "show a < 1 or a < 3 and a < 2",
                               "show (a < 1 or a < 3) and a < 2",
                               "show a < 3 and a < 4 and (a < 5 and a < 6)",
                               "show not (a < 1) and not not yes",
                               "show -(a - 5) * a - -a")
        self.assertEqual(output, ["no", "no", "yes", "yes", "8"])
        written = self.workspace.written("Sums.Main")
        self.assertIn('puts(a < 1 || (a < 3 && a < 2) ? "yes" : "no");', written)
        self.assertIn('puts((a < 1 || a < 3) && a < 2 ? "yes" : "no");', written)
        self.assertIn('puts(a < 3 && a < 4 && a < 5 && a < 6 ? "yes" : "no");', written)
        # An operator right before itself gets them too, so the two can't read as one symbol.
        self.assertIn('puts(!(a < 1) && !(!true) ? "yes" : "no");', written)

    def test_a_shorthands_own_names_never_meet_the_programs(self):
        # `count` keeps where it stops in a variable of its own called `limit`.
        output = self.run_main("let limit: whole = 3",
                               "let total: whole = 0",
                               "count i from 1 to limit",
                               "\traise total by limit",
                               "end",
                               "show total")
        self.assertEqual(output, ["9"])
        written = self.workspace.written("Sums.Main")
        self.assertIn("int32_t limit = 3;", written)
        self.assertIn("int32_t limit__2 = limit;", written)
        self.assertIn("total = (int32_t)((uint32_t)total + (uint32_t)limit);", written)

    def test_an_expression_after_code_can_use_what_the_code_declares(self):
        # `loop` takes a step and then a condition, and here the condition is about the step's variable.
        output = self.run_main("let total: whole = 0",
                               "loop let i: whole = 1 until 3 < i",
                               "\traise total by i",
                               "\traise i by 1",
                               "end",
                               "show total")
        self.assertEqual(output, ["6"])
        self.assertIn("\t\tint32_t i = 1;\n\t\twhile (!(3 < i)) {\n", self.workspace.written("Sums.Main"))

    def test_a_name_c_keeps_for_itself_is_written_with_a_number(self):
        output = self.run_main("let int: whole = 1",
                               "let printf: whole = 2",
                               "let EOF: whole = 3",
                               "show int + printf + EOF")
        self.assertEqual(output, ["6"])
        written = self.workspace.written("Sums.Main")
        for name in ("int__1", "printf__1", "EOF__1"):
            self.assertIn(f"int32_t {name} = ", written)

    def test_an_inner_variable_can_reuse_an_outer_name(self):
        output = self.run_main("let x: whole = 1",
                               "do",
                               "\tlet x: whole = x + 10",
                               "\tshow x",
                               "end",
                               "show x")
        self.assertEqual(output, ["11", "1"])

    def test_a_number_takes_the_type_of_its_place(self):
        output = self.run_main("let big: wide = 2147483647",
                               "show big + 1",
                               "let small: whole = 2147483647",
                               "show small + 1")
        self.assertEqual(output, ["2147483648", "-2147483648"])


class Incremental(unittest.TestCase):
    """After one full build, each kind of edit reruns only the units it can affect."""

    def setUp(self):
        self.workspace = Workspace(self)
        self.squares = self.workspace.package / "Squares.tally"
        self.assertEqual(self.workspace.build().diagnostics, [])

    def rebuild(self) -> list[str]:
        result = self.workspace.build()
        self.assertEqual(result.diagnostics, [])
        return result.ran()

    def test_second_build_reads_nothing_and_looks_nothing_up(self):
        result = self.workspace.build()
        self.assertEqual(result.ran(), [])
        self.assertEqual((result.files_read, result.lookups), (0, 0))

    def test_comment_edit_stops_after_parse(self):
        self.workspace.edit(self.squares, "// Squares and their sums.", "// Squares, and sums of them.")
        self.assertEqual(self.rebuild(), ["parse Sums.Squares"])

    def test_moving_a_unit_stops_after_parse(self):
        self.workspace.edit(self.squares, "// 1 + 4 + 9", "\n\n// Moved down.\n// 1 + 4 + 9")
        self.assertEqual(self.rebuild(), ["parse Sums.Squares"])

    def test_body_edit_reruns_one_unit_and_its_module(self):
        self.workspace.edit(self.squares, "give n * n", "give n * n * 1")
        self.assertEqual(self.rebuild(), ["parse Sums.Squares", "check Sums.Squares.square", "compile Sums.Squares",
                                          "link Sums"])

    def test_new_function_reaches_no_caller(self):
        self.workspace.edit(self.squares, "// 1 + 4 + 9", "share cube(n: whole) gives whole\n\tgive n * n * n\nend\n\n"
                                                         "// 1 + 4 + 9")
        self.assertEqual(self.rebuild(), ["parse Sums.Squares", "check Sums.Squares.cube", "compile Sums.Squares",
                                          "link Sums"])

    def test_renamed_parameter_reaches_no_caller(self):
        # The name changes the C but not the object file, so nothing is linked again either.
        self.workspace.edit(self.squares, "share square(n: whole) gives whole\n\tgive n * n",
                            "share square(side: whole) gives whole\n\tgive side * side")
        self.assertEqual(self.rebuild(), ["parse Sums.Squares", "check Sums.Squares.square", "compile Sums.Squares"])

    def test_changed_signature_reruns_only_the_units_that_name_it(self):
        # sumOfSquares calls square. The program's start calls sumOfSquares, so it isn't checked again.
        self.workspace.edit(self.squares, "share square(n: whole)", "share square(n: whole, scale: whole)")
        result = self.workspace.build()
        self.assertEqual(result.diagnostics, ["Squares.tally:12:18: error E0106: no 'square' takes (whole)"])
        self.assertEqual(result.ran(), ["parse Sums.Squares", "check Sums.Squares.square",
                                        "check Sums.Squares.sumOfSquares"])

    def test_fixing_an_error_brings_the_program_back(self):
        self.workspace.edit(self.squares, "give n * n", "give n * yes")
        self.assertEqual(self.workspace.build().diagnostics,
                         ["Squares.tally:5:9: error E0106: no '*' takes (whole, truth)"])
        self.assertFalse((self.workspace.package / "build" / "c11" / "Sums.Squares.c").exists())
        self.workspace.edit(self.squares, "give n * yes", "give n * n")
        result = self.workspace.build()
        self.assertEqual(self.workspace.output(result), ["385", "3000000000", "-2147483648", "yes"])


class Cache(unittest.TestCase):
    def test_a_clean_checkout_finds_everything_in_the_store(self):
        first = Workspace(self)
        self.assertEqual(first.build().diagnostics, [])
        second = Workspace(self, store=first.store)
        result = second.build()
        self.assertEqual(result.ran(), [])
        self.assertEqual(second.output(result), ["385", "3000000000", "-2147483648", "yes"])

    def test_workers_write_what_one_thread_writes(self):
        alone, together = Workspace(self), Workspace(self)
        first, second = alone.build(jobs=1), together.build(jobs=8)
        self.assertEqual((first.diagnostics, second.diagnostics), ([], []))
        self.assertEqual([step.unit for step in first.steps], [step.unit for step in second.steps])
        for module in ("Sums.Main", "Sums.Squares"):
            self.assertEqual(alone.written(module), together.written(module))
        self.assertEqual(alone.output(first), together.output(second))


class Errors(unittest.TestCase):
    """Every error names its file, line, column and code, and says what is wrong in the program's
    own terms."""

    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory(prefix="btrc-test-")
        cls.addClassCleanup(directory.cleanup)
        cls.store = Path(directory.name)  # shared, so the module that has no error is compiled once

    def reports(self, program: str, expected: str, before: str = "") -> None:
        """Builds a program that starts with these lines, on line 15 of Main.tally, with `before`
        ahead of its `start`, and holds the one error it gets against `expected`."""
        workspace = Workspace(self, store=self.store)
        workspace.main(*program.split("\n"))
        if before:
            main = workspace.package / "Main.tally"
            main.write_text(main.read_text().replace("start\n", f"{before}\nstart\n", 1))
        result = workspace.build()
        self.assertIsNone(result.executable)
        self.assertEqual(result.diagnostics, [f"Main.tally:{expected}"])

    def test_syntax(self):
        self.reports("show 1 +", "16:1: error E0001: expected an expression, found 'end'")
        self.reports("let x whole = 1", "15:8: error E0001: expected ':', found 'whole'")
        self.reports("let end: whole = 1", "15:6: error E0001: expected a name, found 'end'")
        self.reports("show 1 ? 2", "15:9: error E0001: nothing here starts with '?'")

    def test_names(self):
        self.reports("show missing", "15:7: error E0101: unknown name 'missing'")
        self.reports("show missing(1)", "15:7: error E0101: unknown name 'missing'")
        self.reports("let x: huge = 1", "15:9: error E0102: unknown type 'huge'")
        self.reports("let x: whole = 1\nlet x: whole = 2", "16:6: error E0111: 'x' is already declared in this scope")
        self.reports("let a__b: whole = 1", "15:6: error E0001: a name can't contain `__`")

    def test_a_function_only_defined_is_not_seen_from_another_module(self):
        workspace = Workspace(self, store=self.store)
        workspace.edit(workspace.package / "Squares.tally", "share square", "define square")
        workspace.main("show square(3)")
        self.assertEqual(workspace.build().diagnostics, ["Main.tally:15:7: error E0101: unknown name 'square'"])

    def test_types(self):
        self.reports("let x: whole = yes", "15:17: error E0103: expected whole, found truth")
        self.reports("when 5 then\nend", "15:7: error E0103: expected truth, found a number")
        self.reports("show yes + no", "15:11: error E0106: no '+' takes (truth, truth)")
        self.reports("let a: whole = 1\nlet b: wide = 2\nshow a + b", "17:9: error E0106: no '+' takes (whole, wide)")
        self.reports("show small(yes)", "15:7: error E0106: no 'small' takes (truth)")
        self.reports("show small(1, 2)", "15:7: error E0106: no 'small' takes (a number, a number)")

    def test_numbers(self):
        self.reports("show 5", "15:7: error E0104: nothing here says which number type this is")
        self.reports("let x: whole = 3000000000", "15:17: error E0105: 3000000000 doesn't fit in whole")

    def test_results(self):
        self.reports("give 1", "15:2: error E0103: 'give' is for a function that gives a result")
        wrong = "define half(n: whole) gives whole\n\tgive yes\nend\n"
        self.reports("show half(4)", "15:7: error E0103: expected whole, found truth", before=wrong)
        falls = "define half(n: whole) gives whole\n\twhen n < 1 then\n\t\tgive n\n\tend\nend\n"
        self.reports("show half(4)", "14:8: error E0109: 'half' gives whole, and it can run to its end without "
                                     "giving one", before=falls)

    def test_a_shorthand_reports_at_the_program_not_in_its_body(self):
        self.reports("count i from 1 to yes\nend", "15:20: error E0103: expected whole, found truth")
        self.reports("let x: truth = yes\nraise x by 1", "16:2: error E0103: expected a number, found truth")

    def test_an_expression_after_code_is_held_to_its_type_and_its_scope(self):
        self.reports("loop let i: whole = 1 until i\nend", "15:30: error E0103: expected truth, found whole")
        self.reports("loop let i: whole = 1 until 5\nend", "15:30: error E0103: expected truth, found a number")
        self.reports("loop let i: whole = 1 until 3 < i\nend\nshow i", "17:7: error E0101: unknown name 'i'")
        self.reports("loop let i: whole = 1 until 3 < j\n\tlet j: whole = 1\nend",
                     "15:34: error E0101: unknown name 'j'")

    def test_modules(self):
        self.reports("show yes", "14:5: error E0112: there's no module 'Sums.Missing'", before="use Sums.Missing\n")
        twice = "define small(n: wide) gives truth\n\tgive yes\nend\n"
        self.reports("show small(1)", "14:8: error E0111: 'small' is already declared in Sums.Main", before=twice)

    def test_a_program_starts_in_one_place(self):
        workspace = Workspace(self, store=self.store)
        (workspace.package / "Other.tally").write_text("start\n\tshow yes\nend\n")
        self.assertEqual(workspace.build().diagnostics,
                         ["error E0113: a program has one `start`, and this one has 2: Main.tally, Other.tally"])

    def test_a_file_starts_a_program_once(self):
        # The second start is refused where it is written, so the C compiler never sees two.
        workspace = Workspace(self, store=self.store)
        with (workspace.package / "Main.tally").open("a") as main:
            main.write("\nstart\n\tshow yes\nend\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics,
                         ["Main.tally:25:1: error E0113: a program has one `start`, and this is one more"])
        self.assertNotIn("compile Sums.Main", result.ran())

    def test_a_module_with_nothing_to_write_is_not_compiled(self):
        # C refuses a file with no declaration in it, and a module of nothing but imports has none.
        workspace = Workspace(self, store=self.store)
        (workspace.package / "Other.tally").write_text("use Sums.Squares\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertNotIn("compile Sums.Other", result.ran())
        self.assertEqual(workspace.output(result)[0], "385")


class DataAlone(unittest.TestCase):
    """A feature is added to a language by writing btrd, and by nothing else."""

    def setUp(self):
        self.workspace = Workspace(self)
        self.language = self.workspace.language / "tally.btrd"
        self.target = self.workspace.language / "c11.btrd"

    def add(self, path: Path, text: str) -> int:
        """Adds a declaration to a file of the language. Returns the line it starts on, after the
        empty line `text` begins with."""
        before = path.read_text()
        path.write_text(before + text)
        return before.count("\n") + 2

    def refused(self) -> list[str]:
        result = self.workspace.build()
        self.assertIsNone(result.executable)
        return result.diagnostics

    def test_a_core_feature_is_a_pattern_and_a_template(self):
        self.add(self.language, '\n@core("a > b", precedence = 4)\ntruth more<T : number>(T a, T b);\n')
        self.add(self.target, '\n@emit("{a} > {b}")\ncore more;\n')
        self.workspace.main("let a: whole = 2", "show a > 1 and not a > 2")
        result = self.workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(self.workspace.output(result), ["yes"])
        self.assertIn('puts(a > 1 && !(a > 2) ? "yes" : "no");', self.workspace.written("Sums.Main"))

    def test_a_shorthand_is_a_pattern_and_a_body(self):
        self.add(self.language, '\n@shorthand("lower name by amount")\nStatement lower<T : number>'
                                "(Variable<T> name, T amount) {\n\tset name = name - amount\n}\n")
        self.workspace.main("let a: wide = 10", "lower a by 3", "show a")
        result = self.workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(self.workspace.output(result), ["7"])

    AFTER = ('\n@core("after first when condition then body ... end")\n'
             "Statement after(Statement first, truth condition, @scope Statement body);\n",
             '\n@emit("{first}\\nif ({condition}) {{\\n\\t{body:\\n}\\n}}")\ncore after;\n')

    def test_a_core_feature_reads_an_expression_after_the_code_before_it(self):
        self.add(self.language, self.AFTER[0])
        self.add(self.target, self.AFTER[1])
        self.workspace.main("after let a: whole = 2 when a < 3 then", "\tshow a", "end", "show a + 1")
        result = self.workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(self.workspace.output(result), ["2", "3"])
        self.assertIn("\tint32_t a = 2;\n\tif (a < 3) {\n", self.workspace.written("Sums.Main"))
        self.workspace.main("after let a: whole = 2 when a then", "end")
        self.assertEqual(self.workspace.build().diagnostics,
                         ["Main.tally:15:30: error E0103: expected truth, found whole"])

    def test_an_expression_after_code_can_settle_the_type_its_feature_gives(self):
        # Nothing but `value` says what T is, and `value` is read after the code before it.
        self.add(self.language, '\n@core("after first take value")\nT take<T>(Statement first, T value);\n')
        self.add(self.target, '\n@emit("{first} {value}")\ncore take;\n')
        self.workspace.main("let x: wide = after let a: whole = 1 take a")
        self.assertEqual(self.workspace.build().diagnostics,
                         ["Main.tally:15:16: error E0103: expected wide, found whole"])

    def test_a_mistake_in_a_body_is_reported_where_the_shorthand_is_used(self):
        # This one's signature takes any variable, and its body then adds to it.
        self.add(self.language, '\n@shorthand("bump name")\nStatement bump<T>(Variable<T> name) {\n'
                                "\tset name = name + 1\n}\n")
        self.workspace.main("let a: truth = yes", "bump a")
        self.assertEqual(self.workspace.build().diagnostics,
                         ["Main.tally:16:2: error E0106: no '+' takes (truth, a number), in the body of 'bump'"])

    def test_an_annotation_the_engine_doesnt_declare_is_refused(self):
        line = self.add(self.language, '\n@fast @core("hurry")\nStatement hurry();\n')
        self.assertEqual(self.refused(), [f"error E0003: tally.btrd:{line}: there's no annotation @fast"])

    def test_an_annotation_in_the_wrong_place_is_refused(self):
        line = self.add(self.language, '\n@core("hold value")\nStatement hold(@scope truth value);\n')
        self.assertEqual(self.refused(), [f"error E0003: tally.btrd:{line + 1}: @scope goes on `code`, not on `value`"])

    def test_a_hole_of_no_known_kind_is_refused(self):
        line = self.add(self.language, '\n@core("hold value")\nStatement hold(Widget value);\n')
        self.assertEqual(self.refused(), [f"error E0003: tally.btrd:{line}: 'hold': 'value' takes no sort, type, type "
                                          f"parameter or kind there is"])

    def test_a_second_target_is_refused_until_the_build_can_pick_one(self):
        (self.workspace.language / "other.btrd").write_text('@separator("_")\ntarget other;\n')
        self.assertEqual(self.refused(), ["error E0003: tally: a language has one target for now, and this has 2"])

    def test_a_core_feature_without_a_template_is_refused(self):
        self.add(self.language, '\n@core("a > b", precedence = 4)\ntruth more<T : number>(T a, T b);\n')
        self.assertEqual(self.refused(), ["error E0003: c11.btrd:7: c11 and the language don't both have 'more'"])

    def test_a_template_that_names_no_hole_is_refused(self):
        self.add(self.language, '\n@core("a > b", precedence = 4)\ntruth more<T : number>(T a, T b);\n')
        line = self.add(self.target, '\n@emit("{a} > {c}")\ncore more;\n')
        self.assertEqual(self.refused(), [f"error E0003: c11.btrd:{line}: 'more' has no hole or type parameter 'c'"])

    def test_a_shorthand_that_runs_an_expression_twice_is_refused(self):
        line = self.add(self.language, '\n@shorthand("twice a", precedence = 7)\nT twice<T : number>(T a) {\n'
                                       "\ta + a\n}\n")
        self.assertEqual(self.refused(), [f"error E0003: tally.btrd:{line}: 'twice': its body must use 'a' once, and "
                                          f"uses it 2 times"])

    def test_a_shorthand_that_reaches_itself_is_refused(self):
        line = self.add(self.language, '\n@shorthand("again body ... end")\nStatement again(Statement body) {\n'
                                       "\tagain body end\n}\n")
        self.assertEqual(self.refused(), [f"error E0003: tally.btrd:{line}: 'again' reaches itself through its body"])

    def test_a_body_that_isnt_the_language_is_refused(self):
        line = self.add(self.language, '\n@shorthand("lower name by amount")\nStatement lower<T : number>'
                                       "(Variable<T> name, T amount) {\n\tset name = name minus amount\n}\n")
        self.assertEqual(self.refused(), [f"error E0003: tally.btrd:{line}: 'lower': in its body, expected the end of "
                                          f"the body, found 'minus'"])


if __name__ == "__main__":
    unittest.main()
