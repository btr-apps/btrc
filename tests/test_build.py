"""End to end: build the Hello package, edit it the way people do, and check what reruns.

From the repository root:
    nix develop -c python3 -m unittest discover -s tests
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
from btrc.store import Store  # noqa: E402
from benchmark import write_package  # noqa: E402


class Workspace:
    """A private copy of a corpus package, with its own cache."""

    def __init__(self, test: unittest.TestCase, corpus: str = "Hello"):
        directory = tempfile.TemporaryDirectory(prefix="btrc-test-")
        test.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.package = self.root / corpus
        shutil.copytree(ROOT / "tests" / "corpus" / corpus, self.package)
        self.store = self.root / "store"
        self.language = ROOT / "language"

    def build(self, jobs: int = 1, keep_days: float = 30) -> Result:
        return build(self.package, self.store, jobs=jobs, language=self.language, keep_days=keep_days)

    def edit(self, name: str, old: str, new: str) -> None:
        path = self.package / name
        text = path.read_text()
        assert old in text, f"{old!r} isn't in {name}"
        path.write_text(text.replace(old, new, 1))

    def output(self, result: Result) -> list[str]:
        process = subprocess.run([str(result.executable)], capture_output=True, text=True, timeout=10, check=True)
        return process.stdout.splitlines()


class Incremental(unittest.TestCase):
    """After one full build, each kind of edit should rerun only the units it can affect."""

    def setUp(self):
        self.workspace = Workspace(self)
        self.first = self.workspace.build()
        self.assertEqual(self.first.diagnostics, [])

    def rebuild(self) -> list[str]:
        result = self.workspace.build()
        self.assertEqual(result.diagnostics, [])
        return result.ran()

    def test_program_prints_wrapping_arithmetic(self):
        self.assertEqual(self.workspace.output(self.first), ["385", "3000000000", "-2147483648"])

    def test_second_build_reads_nothing_and_looks_nothing_up(self):
        result = self.workspace.build()
        self.assertEqual(result.ran(), [])
        self.assertEqual((result.files_read, result.lookups), (0, 0))
        self.assertEqual(self.workspace.output(result), ["385", "3000000000", "-2147483648"])

    def test_comment_edit_stops_after_parse(self):
        self.workspace.edit("Geometry.btrc", "//! Small integer helpers.", "//! Small integer helpers, edited.")
        self.assertEqual(self.rebuild(), ["parse Hello.Geometry"])

    def test_comment_inside_a_function_stops_after_parse(self):
        self.workspace.edit("Geometry.btrc", "return x * x;", "return x  *  x; // squared")
        self.assertEqual(self.rebuild(), ["parse Hello.Geometry"])

    def test_body_edit_reruns_one_function_and_its_module(self):
        self.workspace.edit("Geometry.btrc", "return x * x;", "return x * x * 1;")
        self.assertEqual(self.rebuild(), ["parse Hello.Geometry", "check Hello.Geometry.square",
                                          "compile Hello.Geometry", "link Hello"])

    def test_new_function_reaches_no_caller(self):
        self.workspace.edit("Geometry.btrc", "/// 1 + 4", "public i32 cube(i32 x) {\n\treturn x * x * x;\n}\n\n/// 1 + 4")
        self.assertEqual(self.rebuild(), ["parse Hello.Geometry", "check Hello.Geometry.cube",
                                          "compile Hello.Geometry", "link Hello"])

    def test_signature_change_reruns_only_functions_that_name_it(self):
        # Program.main calls sumOfSquares, not square, so it isn't checked again. The parameter's
        # name changes the C but not the object file, so the link is skipped too.
        self.workspace.edit("Geometry.btrc", "square(i32 x) {\n\treturn x * x;", "square(i32 value) {\n\treturn value * value;")
        self.assertEqual(self.rebuild(), ["parse Hello.Geometry", "check Hello.Geometry.square",
                                          "check Hello.Geometry.sumOfSquares", "compile Hello.Geometry"])

    def test_a_deleted_output_comes_back_from_the_store(self):
        Path(self.first.executable).unlink()
        result = self.workspace.build()
        self.assertEqual((result.ran(), result.files_read), ([], 0))
        self.assertEqual(self.workspace.output(result), ["385", "3000000000", "-2147483648"])

    def test_a_deleted_module_leaves_nothing_behind(self):
        extra = self.workspace.package / "Extra.btrc"
        extra.write_text("public i32 one() {\n\treturn 1;\n}\n")
        self.rebuild()
        build = self.workspace.package / "build"
        outputs = [build / "c" / "Hello.Extra.c", build / "objects" / "Hello.Extra.o",
                   build / "interfaces" / "Hello.Extra.btrd"]
        self.assertTrue(all(path.exists() for path in outputs))
        extra.unlink()
        self.assertEqual(self.rebuild(), [])  # the program is the first build's again, and the store has its link
        self.assertEqual([path for path in outputs if path.exists()], [])


class Scale(unittest.TestCase):
    def test_body_edit_costs_the_same_however_much_else_there_is(self):
        # The saved graph reaches only what read the edited function, so nothing else is looked up.
        lookups = {}
        for functions in (2, 6):
            workspace = Workspace(self)
            shutil.rmtree(workspace.package)
            workspace.package = write_package(workspace.root, modules=3, functions=functions)
            self.assertEqual(workspace.build().diagnostics, [])
            workspace.edit("Module0.btrc", "total + i * 0;", "total + i * 7;")
            result = workspace.build()
            self.assertEqual(result.diagnostics, [])
            lookups[functions] = result.lookups
        self.assertEqual(lookups[6], lookups[2])

    def test_a_new_name_reaches_only_functions_that_look_it_up(self):
        # Every function in Module1 has a local named `total`, so a public `total` in Module0, which
        # Module1 imports, changes what they mention but nothing they look up.
        workspace = Workspace(self)
        shutil.rmtree(workspace.package)
        workspace.package = write_package(workspace.root, modules=2, functions=3)
        self.assertEqual(workspace.build().diagnostics, [])
        with (workspace.package / "Module0.btrc").open("a") as module:
            module.write("public i32 total(i32 x) {\n\treturn x;\n}\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(result.ran(), ["parse Generated.Module0", "check Generated.Module0.total",
                                        "compile Generated.Module0", "link Generated"])


class Output(unittest.TestCase):
    def test_c_has_only_the_parentheses_and_headers_it_needs(self):
        workspace = Workspace(self)
        self.assertEqual(workspace.build().diagnostics, [])
        geometry = (workspace.package / "build" / "c" / "Hello.Geometry.c").read_text()
        self.assertEqual([line for line in geometry.splitlines() if line.startswith("#")], ["#include <stdint.h>"])
        self.assertIn("\treturn (int32_t)((uint32_t)x * (uint32_t)x);\n", geometry)
        # A `for` is a block that declares its variable around a `while`. The loop's own body
        # declares nothing, so it opens into the `while` without braces of its own.
        self.assertIn("\t{\n\t\tint32_t i = 1;\n\t\twhile (i <= n) {\n"
                      "\t\t\ttotal = (int32_t)((uint32_t)total + (uint32_t)Hello_Geometry_square(i));\n"
                      "\t\t\ti = (int32_t)((uint32_t)i + (uint32_t)1);\n\t\t}\n\t}\n", geometry)


    def test_mixed_operators_get_the_parentheses_clang_asks_for(self):
        workspace = Workspace(self)
        (workspace.package / "Program.btrc").write_text(
            "void main() {\n\tbool a = true;\n\tbool b = false;\n\ti32 x = 1;\n\ti32 y = 2;\n"
            "\tif (a && b || x < y) {\n\t\tConsole.print(x);\n\t}\n"
            "\tif ((a || b) && !(x == y)) {\n\t\tConsole.print(y);\n\t}\n"
            "\tif (x < y == y < x) {\n\t\tConsole.print(a);\n\t}\n"
            "\tConsole.print(a && b || !a);\n\tConsole.print(x - (y - x));\n}\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["1", "2", "false", "0"])
        program = (workspace.package / "build" / "c" / "Hello.Program.c").read_text()
        self.assertIn("\tif ((a && b) || x < y) {\n", program)
        self.assertIn("\tif ((a || b) && !(x == y)) {\n", program)
        self.assertIn("\tif (x < y == y < x) {\n", program)
        self.assertIn('puts((a && b) || !a ? "true" : "false");', program)


class Cache(unittest.TestCase):
    def test_sweep_keeps_only_what_the_last_build_used(self):
        workspace = Workspace(self)
        workspace.build()
        workspace.edit("Geometry.btrc", "return x * x;", "return x * x * 1;")
        workspace.build(keep_days=0)  # deletes the first build's square, Geometry compile and link
        workspace.edit("Geometry.btrc", "return x * x * 1;", "return x * x;")
        self.assertEqual(workspace.build().ran(), ["parse Hello.Geometry", "check Hello.Geometry.square",
                                                   "compile Hello.Geometry", "link Hello"])


    def test_sweep_keeps_everything_the_last_build_uses(self):
        workspace = Workspace(self)
        workspace.build()
        workspace.edit("Geometry.btrc", "return x * x;", "return x * x * 1;")
        workspace.build(keep_days=0)
        checkout = workspace.root / "checkout" / "Hello"
        shutil.copytree(workspace.package, checkout, ignore=shutil.ignore_patterns("build"))
        result = build(checkout, workspace.store, language=workspace.language)
        self.assertEqual((result.ran(), result.diagnostics), ([], []))


class Parallel(unittest.TestCase):
    def test_any_job_count_gives_the_same_c(self):
        serial, parallel = Workspace(self), Workspace(self)
        self.assertEqual(serial.build(jobs=1).diagnostics, [])
        result = parallel.build(jobs=4)
        self.assertEqual(result.diagnostics, [])
        names = sorted(path.name for path in (serial.package / "build" / "c").iterdir())
        self.assertEqual(names, ["Hello.Geometry.c", "Hello.Program.c"])
        for name in names:
            self.assertEqual((serial.package / "build" / "c" / name).read_bytes(),
                             (parallel.package / "build" / "c" / name).read_bytes())
        self.assertEqual(parallel.output(result), ["385", "3000000000", "-2147483648"])

    def test_workers_write_the_same_c_as_the_main_thread(self):
        serial, parallel = Workspace(self), Workspace(self)
        for workspace in (serial, parallel):
            shutil.rmtree(workspace.package)
            workspace.package = write_package(workspace.root, modules=16, functions=25)
        # Measured costs that make starting workers look free, so this build starts them at once. The
        # main thread runs units until a worker is free, so the package outlasts their start.
        store = Store(parallel.store)
        store.costs = {"warmup": 0.0, "parse": 1.0, "check": 1.0}
        store.save()
        self.assertEqual(serial.build(jobs=1).diagnostics, [])
        result = parallel.build(jobs=4)
        self.assertEqual(result.diagnostics, [])
        self.assertGreater(result.in_workers, 0)
        for path in sorted((serial.package / "build" / "c").iterdir()):
            self.assertEqual(path.read_bytes(), (parallel.package / "build" / "c" / path.name).read_bytes())


class Declarative(unittest.TestCase):
    def test_an_operator_added_to_core_btrd_parses_checks_and_runs(self):
        workspace = Workspace(self)
        workspace.language = workspace.root / "language"
        shutil.copytree(ROOT / "language", workspace.language)
        with (workspace.language / "core.btrd").open("a") as core:
            core.write('\n/// Another spelling of "not equal", added by a test.\n'
                       '@core("a <> b", precedence = 4) @emit("({a} != {b})")\n'
                       'bool differ<T : integer>(T a, T b);\n')
        workspace.edit("Program.btrc", "void main() {",
                       "void main() {\n\ti32 one = 1;\n\ti32 two = 2;\n\tif (one <> two) {\n\t\tConsole.print(one);\n\t}")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result)[0], "1")


class Shorthands(unittest.TestCase):
    """Features written in btrc, in language/features/, and lowered where they're used."""

    SWAP = '@shorthand("swap a, b")\nvoid swap<T>(@place T a, @place T b) {\n\tvar held = a;\n\ta = b;\n\tb = held;\n}\n'

    def workspace(self, feature: str | None = None, corpus: str = "Hello") -> Workspace:
        """A corpus package, with one more feature file in its own copy of the language."""
        workspace = Workspace(self, corpus)
        if feature is not None:
            workspace.language = workspace.root / "language"
            shutil.copytree(ROOT / "language", workspace.language)
            (workspace.language / "features" / "test.btrd").write_text(feature)
        return workspace

    def test_a_for_loop_owns_its_variable(self):
        workspace = self.workspace()
        (workspace.package / "Program.btrc").write_text(
            "void main() {\n\ti32 total = 0;\n"
            "\tfor (i32 i = 0; i < 3; i += 1) {\n\t\tfor (i32 j = 0; j < i; j += 1) {\n\t\t\ttotal += 1;\n\t\t}\n\t}\n"
            "\tfor (i32 i = 10; i > 7; i -= 1) {\n\t\tConsole.print(i);\n\t}\n"
            "\tConsole.print(total);\n}\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["10", "9", "8", "3"])

    def test_a_shorthand_variable_never_meets_yours(self):
        workspace = self.workspace(self.SWAP)
        (workspace.package / "Program.btrc").write_text(
            "void main() {\n\ti32 held = 1;\n\ti32 other = 2;\n\tswap held, other;\n\tswap held, other;\n"
            "\tswap held, other;\n\tConsole.print(held);\n\tConsole.print(other);\n}\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["2", "1"])
        program = (workspace.package / "build" / "c" / "Hello.Program.c").read_text()
        self.assertIn("\t{\n\t\tint32_t held__swap = held;\n\t\theld = other;\n\t\tother = held__swap;\n\t}\n", program)

    def test_an_error_in_a_shorthand_body_is_reported_where_it_is_used(self):
        workspace = self.workspace('@shorthand("reset variable")\n'
                                   'void reset<T : integer>(@place T variable) {\n\tvariable = true;\n}\n')
        (workspace.package / "Program.btrc").write_text("void main() {\n\ti32 x = 1;\n\treset x;\n}\n")
        self.assertEqual(workspace.build().diagnostics,
                         ["Program.btrc:3:2: error E0106: no '=' takes (i32, bool), in the body of 'reset'"])

    def test_editing_a_shorthand_checks_its_uses_again(self):
        workspace = self.workspace(self.SWAP)
        self.assertEqual(workspace.build().diagnostics, [])
        loops = workspace.language / "features" / "loops.btrd"
        loops.write_text(loops.read_text().replace("//! Loops built on `while`.", "//! Loops, edited."))
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertIn("check Hello.Geometry.sumOfSquares", result.ran())

    def test_the_language_refuses_a_shorthand_that_runs_a_value_twice_or_never_ends(self):
        cases = [('@shorthand("twice value")\nvoid twice(i32 value) {\n\tvalue;\n\tvalue;\n}\n',
                  "error E0003: features/test.btrd: 'twice': its body must use 'value' once, and uses it 2 times"),
                 ('@shorthand("again value")\nvoid again(i32 value) {\n\tagain value;\n}\n',
                  'error E0003: "again value" reaches itself through its body')]
        for feature, expected in cases:
            with self.subTest(expected):
                self.assertEqual(self.workspace(feature).build().diagnostics, [expected])


class Generics(unittest.TestCase):
    LARGER = ("\n/// The larger of two numbers.\n"
              "public T larger<T : integer>(T a, T b) {\n\tif (a > b) {\n\t\treturn a;\n\t}\n\treturn b;\n}\n\n"
              "/// The largest of three, through `larger`.\n"
              "public T largest<T : integer>(T a, T b, T c) {\n\treturn larger(larger(a, b), c);\n}\n")

    def workspace(self, main: str) -> Workspace:
        workspace = Workspace(self)
        with (workspace.package / "Geometry.btrc").open("a") as geometry:
            geometry.write(self.LARGER)
        self.program(workspace, main)
        return workspace

    def program(self, workspace: Workspace, main: str) -> None:
        body = "".join(f"\t{line}\n" for line in main.splitlines())
        (workspace.package / "Program.btrc").write_text(
            f"import Hello.Geometry;\n\nvoid main() {{\n\ti32 small = 3;\n\ti64 big = 3000000000;\n{body}}}\n")

    def test_a_generic_function_runs_for_each_type_it_is_called_with(self):
        workspace = self.workspace("Console.print(larger(small, 7));\nConsole.print(largest(big, 5, 4));")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["7", "3000000000"])
        instances = (workspace.package / "build" / "c" / "instances" / "Hello.Geometry.c").read_text()
        definitions = [line for line in instances.splitlines() if line.endswith("{") and not line.startswith("\t")]
        self.assertEqual(definitions, ["int32_t Hello_Geometry_larger__i32(int32_t a, int32_t b) {",
                                       "int64_t Hello_Geometry_larger__i64(int64_t a, int64_t b) {",
                                       "int64_t Hello_Geometry_largest__i64(int64_t a, int64_t b, int64_t c) {"])
        self.assertNotIn("larger", (workspace.package / "build" / "c" / "Hello.Geometry.c").read_text())

    def test_an_instance_two_modules_use_is_made_once(self):
        workspace = self.workspace("Console.print(larger(small, 7));")
        (workspace.package / "Other.btrc").write_text(
            "import Hello.Geometry;\n\npublic i32 atLeastOne(i32 x) {\n\treturn larger(x, 1);\n}\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["7"])
        self.assertIn("compile Hello.Geometry instances", result.ran())
        instances = (workspace.package / "build" / "c" / "instances" / "Hello.Geometry.c").read_text()
        self.assertEqual(instances.count("Hello_Geometry_larger__i32(int32_t a, int32_t b) {"), 1)

    def test_a_new_instantiation_checks_only_that_instance(self):
        workspace = self.workspace("Console.print(larger(small, 7));")
        self.assertEqual(workspace.build().diagnostics, [])
        self.program(workspace, "Console.print(larger(small, 7));\nConsole.print(larger(big, 5));")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(result.ran(), ["parse Hello.Program", "check Hello.Geometry.larger<i64>",
                                        "check Hello.Program.main", "compile Hello.Geometry instances",
                                        "compile Hello.Program", "link Hello"])
        self.assertEqual(workspace.output(result), ["7", "3000000000"])

    def test_errors_in_a_generic_body_are_reported_once_where_it_is_written(self):
        cases = [("T b = true;", "Geometry.btrc:18:8: error E0103: expected T, found bool"),
                 ("T b = 3000000000;", "Geometry.btrc:18:8: error E0105: 3000000000 doesn't fit in every type T can be")]
        for statement, expected in cases:
            with self.subTest(statement):
                workspace = Workspace(self)
                with (workspace.package / "Geometry.btrc").open("a") as geometry:
                    geometry.write(f"\npublic T broken<T : integer>(T a) {{\n\t{statement}\n\treturn b;\n}}\n")
                self.program(workspace, "Console.print(broken(small));\nConsole.print(broken(big));")
                self.assertEqual(workspace.build().diagnostics, [expected])

    def test_arguments_of_different_types_fit_no_generic_function(self):
        workspace = self.workspace("Console.print(larger(small, big));")
        self.assertEqual(workspace.build().diagnostics,
                         ["Program.btrc:6:16: error E0106: no 'larger' takes (i32, i64)"])


class Classes(unittest.TestCase):
    """Classes, and objects counted so that each one goes when the last reference to it does."""

    def test_each_object_goes_when_the_last_reference_to_it_does(self):
        workspace = Workspace(self, "Objects")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        # A counter says its count as it goes: those `rounds` makes, as each next one replaces it in
        # the loop's test, then the one a store replaces, the loop's variables, and last the
        # program's own, last declared first.
        self.assertEqual(workspace.output(result),
                         ["3", "0", "1", "2", "2", "3", "10", "20", "30", "31", "true", "22", "3"])

    def test_a_shorthand_hands_objects_on(self):
        workspace = Shorthands.workspace(self, Shorthands.SWAP, "Objects")
        (workspace.package / "Program.btrc").write_text(
            "import Objects.Counters;\n\nvoid main() {\n\tCounter a = Counter(1);\n\tCounter b = Counter(2);\n"
            "\tswap a, b;\n\tConsole.print(a.value());\n}\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["2", "1", "2"])

    def test_a_class_is_named_with_its_module(self):
        workspace = Workspace(self, "Objects")
        (workspace.package / "Program.btrc").write_text(
            "import Objects.Counters;\n\nclass Counter {\n}\n\nvoid main() {\n\tCounter counter = reaching(1, 3);\n}\n")
        self.assertEqual(workspace.build().diagnostics,
                         ["Program.btrc:7:20: error E0103: expected Objects.Program.Counter, found Objects.Counters.Counter"])

    def test_a_method_is_checked_on_its_own(self):
        workspace = Workspace(self, "Objects")
        self.assertEqual(workspace.build().diagnostics, [])
        workspace.edit("Counters.btrc", "\t\tself.count += self.step;", "\t\tself.count += self.step * 2;")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual([step for step in result.ran() if step.startswith("check")],
                         ["check Objects.Counters.Counter.add"])

    PRINT = "\tConsole.print(pair.swapped);"
    ADD = "\tpublic void add() {"
    SET = "\t\tself.left = left;\n"
    CASES = [
        ("Program.btrc", PRINT, "\tConsole.print(counter.count);",
         "Program.btrc:19:24: error E0115: 'count' is private to 'Counter'"),
        ("Program.btrc", PRINT, "\tConsole.print(counter.missing);",
         "Program.btrc:19:24: error E0101: 'Counter' has no member 'missing'"),
        ("Program.btrc", PRINT, "\tConsole.print(counter.step());",
         "Program.btrc:19:24: error E0101: 'step' is a field, not a method"),
        ("Program.btrc", PRINT, "\ti32 v = counter.value;",
         "Program.btrc:19:18: error E0101: 'value' is a method, so it's called: value(...)"),
        ("Program.btrc", PRINT, "\tcounter.starting(1);",
         "Program.btrc:19:10: error E0101: 'starting' is static, so it's called on its class: Counter.starting(...)"),
        ("Program.btrc", PRINT, "\tCounter.add();",
         "Program.btrc:19:10: error E0101: 'add' isn't static, so it's called on an object"),
        ("Program.btrc", PRINT, "\ti32 n = 1;\n\tn.add();", "Program.btrc:20:4: error E0101: i32 has no methods"),
        ("Program.btrc", PRINT, "\tConsole.print(Counter.step);",
         "Program.btrc:19:24: error E0101: 'step' is reached through an object, not through 'Counter'"),
        ("Program.btrc", PRINT, "\tcounter = 5;",
         "Program.btrc:19:12: error E0103: expected Objects.Counters.Counter, found a number"),
        ("Counters.btrc", ADD, "\tpublic void reset(Counter other) {\n\t\tother = Counter(0);\n\t}\n\n" + ADD,
         "Counters.btrc:17:3: error E0108: 'other' borrows its object from the caller, so it can't be assigned; "
         "copy it into a variable first"),
        ("Counters.btrc", "\t\tself.right = right;\n", "",
         "Counters.btrc:41:2: error E0116: the constructor must set 'right'"),
        ("Counters.btrc", SET, SET + "\t\tConsole.print(self.swapped);\n",
         "Counters.btrc:41:17: error E0116: 'self' can't be used until the constructor sets 'right'"),
        ("Counters.btrc", SET, SET + "\t\treturn;\n",
         "Counters.btrc:41:3: error E0116: the constructor returns before it sets 'right'"),
        ("Counters.btrc", "\tpublic Counter right;", "\tpublic Counter right = 5;",
         "Counters.btrc:36:2: error E0103: 'right' holds an object, which has no value to write here; the "
         "constructor sets it"),
        ("Counters.btrc", "\tpublic Counter right;", "\tpublic Counter right;\n\tpublic i32 right;",
         "Counters.btrc:37:2: error E0111: 'right' is already declared in this class"),
        ("Counters.btrc", "\tpublic i32 step = 1;", "\tpublic i32 step = 3000000000;",
         "Counters.btrc:6:2: error E0105: 3000000000 doesn't fit in i32"),
        ("Counters.btrc", "\tpublic i32 step = 1;", "\tpublic Missing step;",
         "Counters.btrc:6:2: error E0102: unknown type 'Missing'"),
        ("Counters.btrc", "\tpublic ~Counter() {", "\tpublic ~Other() {",
         "Counters.btrc:12:10: error E0001: a destructor is named after its class: ~Counter"),
        ("Counters.btrc", ADD, "\tpublic static i32 total;\n\n" + ADD,
         "Counters.btrc:16:16: error E0001: a field can't be static yet"),
    ]

    def test_errors_in_classes_name_the_place_and_the_problem(self):
        workspace = Workspace(self, "Objects")
        original = {name: (workspace.package / name).read_text() for name in ("Program.btrc", "Counters.btrc")}
        for name, old, new, expected in self.CASES:
            with self.subTest(new):
                for each, text in original.items():
                    (workspace.package / each).write_text(text)
                workspace.edit(name, old, new)
                self.assertEqual(workspace.build().diagnostics, [expected])


class Errors(unittest.TestCase):
    CASES = [
        ("i32 y = z;", "Program.btrc:2:10: error E0101: unknown name 'z'"),
        ("i32 y = 3000000000;", "Program.btrc:2:10: error E0105: 3000000000 doesn't fit in i32"),
        ("var y = 42;", "Program.btrc:2:10: error E0104:"),
        ("i32 y = true;", "Program.btrc:2:10: error E0103: expected i32, found bool"),
        ("bool b = true;\n\ti32 y = b + 1;", "Program.btrc:3:12: error E0106: no '+' takes (bool, a number)"),
        ("i32 y = ;", "Program.btrc:2:10: error E0001: expected an expression, found ';'"),
        ("Console.print(5);", "Program.btrc:2:10: error E0104:"),
        ("i32 y = cube(2);", "Program.btrc:2:10: error E0101: unknown name 'cube'"),
        ("5 = 6;", "Program.btrc:2:2: error E0108: only a variable or a field can be assigned to"),
        ("i32 y = 1;\n\tif (y = 2) {\n\t}", "Program.btrc:3:8: error E0103: expected bool, found void"),
        ("i32 a__b = 1;", "Program.btrc:2:6: error E0001: a name can't contain `__`"),
        ("for (i32 i = 0; i < 3; i += true) {\n\t}", "Program.btrc:2:27: error E0106: no '+=' takes (i32, bool)"),
        ("for (i32 i = 0; i < 3; i += 1) {\n\t}\n\tConsole.print(i);", "Program.btrc:4:16: error E0101: unknown name 'i'"),
        ("for (i32 i = 0; i < 3; i += 1) {\n\t\tConsole.print(missing);\n\t}",
         "Program.btrc:3:17: error E0101: unknown name 'missing'"),
    ]

    def test_errors_name_the_place_and_the_problem(self):
        workspace = Workspace(self)
        for statement, expected in self.CASES:
            with self.subTest(statement):
                (workspace.package / "Program.btrc").write_text(f"void main() {{\n\t{statement}\n}}\n")
                result = workspace.build()
                self.assertEqual(len(result.diagnostics), 1, result.diagnostics)
                self.assertTrue(result.diagnostics[0].startswith(expected), result.diagnostics[0])

    def test_errors_are_reported_again_after_an_unrelated_edit(self):
        workspace = Workspace(self)
        workspace.edit("Program.btrc", "void main() {", "void main() {\n\ti32 y = z;")
        first = workspace.build().diagnostics
        workspace.edit("Geometry.btrc", "//! Small integer helpers.", "//! Small integer helpers, edited.")
        result = workspace.build()
        self.assertEqual(result.ran(), ["parse Hello.Geometry"])
        self.assertEqual((len(first), result.diagnostics), (1, first))


if __name__ == "__main__":
    unittest.main()
