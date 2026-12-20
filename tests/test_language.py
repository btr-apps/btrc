"""The language, end to end: programs that build and what they print, the error a wrong program
gets, and what the language's own files can and can't declare.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import tempfile
import unittest
from pathlib import Path

from test_build import HELLO, ROOT, Workspace

GEOMETRY = "import Hello.Geometry;\n\n"  # with this before `main`, the first line of its body is line 4
COUNTERS = "import Objects.Counters;\n\n"
OBJECTS = ["3", "0", "1", "2", "2", "3", "10", "20", "30", "31", "true", "22", "3"]  # what the Objects package prints

GEOMETRY_C = """// Hello.Geometry, written by btrc. Don't edit.

#include <stdint.h>

int32_t Hello__Geometry__square(int32_t x);
int32_t Hello__Geometry__sumOfSquares(int32_t n);

int32_t Hello__Geometry__square(int32_t x) {
	return (int32_t)((uint32_t)x * (uint32_t)x);
}

int32_t Hello__Geometry__sumOfSquares(int32_t n) {
	int32_t total = 0;
	{
		int32_t i = 1;
		while (i <= n) {
			{
				total = (int32_t)((uint32_t)total + (uint32_t)Hello__Geometry__square(i));
			}
			i = (int32_t)((uint32_t)i + (uint32_t)1);
		}
	}
	return total;
}
"""


class Case(unittest.TestCase):
    """Builds programs in a cache the whole class shares, so a module that many tests leave alone
    is compiled once."""

    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory(prefix="btrc-test-")
        cls.addClassCleanup(directory.cleanup)
        cls.store = Path(directory.name)

    def workspace(self, corpus: str = "Hello") -> Workspace:
        return Workspace(self, corpus, store=self.store)

    def program(self, lines: tuple, before: str, corpus: str, modules: dict) -> Workspace:
        workspace = self.workspace(corpus)
        for name, text in modules.items():
            workspace.write(f"{name}.btrc", text)
        workspace.main(*lines, before=before)
        return workspace

    def prints(self, expected: list[str], *lines: str, before: str = GEOMETRY, corpus: str = "Hello",
               **modules: str) -> Workspace:
        """Builds a program whose `main` has these lines, after `before`, and checks what it prints."""
        workspace = self.program(lines, before, corpus, modules)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), expected)
        return workspace

    def reports(self, expected: str, *lines: str, before: str = GEOMETRY, corpus: str = "Hello", **modules: str) -> None:
        """Builds a program whose `main` has these lines, after `before`, and checks the one error
        it gets. btrc reports it, so the C compiler never sees the program."""
        result = self.program(lines, before, corpus, modules).build()
        self.assertIsNone(result.executable)
        self.assertEqual(result.diagnostics, [expected])


class Programs(Case):
    def test_c_is_written_from_the_templates(self):
        workspace = self.workspace()
        self.assertEqual(workspace.build().diagnostics, [])
        self.assertEqual(workspace.c("Hello.Geometry"), GEOMETRY_C)

    def test_an_operator_gets_parentheses_only_where_c_needs_them_or_clang_asks_for_them(self):
        workspace = self.prints(["1", "2", "false", "0", "true", "true", "5"],
                                "bool a = true;", "bool b = false;", "i32 x = 1;", "i32 y = 2;",
                                "if (a && b || x < y) {", "\tConsole.print(x);", "}",
                                "if ((a || b) && !(x == y)) {", "\tConsole.print(y);", "}",
                                "if (x < y == y < x) {", "\tConsole.print(a);", "}",
                                "Console.print(a && b || !a);", "Console.print(x - (y - x));",
                                "Console.print(x < 3 && x < 4 && (x < 5 && x < 6));", "Console.print(!(x < 1) && !!a);",
                                "Console.print(-(x - 5) * x - -x);")
        program = workspace.c("Hello.Program")
        self.assertIn("\tif ((a && b) || x < y) {\n", program)
        self.assertIn("\tif ((a || b) && !(x == y)) {\n", program)
        self.assertIn("\tif (x < y == y < x) {\n", program)
        self.assertIn('puts((a && b) || !a ? "true" : "false");', program)
        self.assertIn('puts(x < 3 && x < 4 && x < 5 && x < 6 ? "true" : "false");', program)
        # An operator right before itself gets parentheses too, so the two can't be read as one symbol.
        self.assertIn('puts(!(x < 1) && !(!a) ? "true" : "false");', program)

    def test_a_number_has_the_type_its_context_expects(self):
        self.prints(["2147483648", "-2147483648"], "i64 big = 2147483647;", "Console.print(big + 1);",
                    "i32 small = 2147483647;", "Console.print(small + 1);")

    def test_a_for_loop_has_its_own_variable(self):
        self.prints(["10", "9", "8", "3"], "i32 total = 0;",
                    "for (i32 i = 0; i < 3; i += 1) {", "\tfor (i32 j = 0; j < i; j += 1) {", "\t\ttotal += 1;", "\t}", "}",
                    "for (i32 i = 10; i > 7; i -= 1) {", "\tConsole.print(i);", "}", "Console.print(total);")

    def test_a_block_has_its_own_variables(self):
        workspace = self.prints(["11", "1"], "i32 x = 1;", "{", "\ti32 x = x + 10;", "\tConsole.print(x);", "}",
                                "Console.print(x);")
        self.assertIn("int32_t x__2 = (int32_t)((uint32_t)x + (uint32_t)10);", workspace.c("Hello.Program"))
        self.prints(["2"], "{", "\t{", "\t\ti32 x = 1;", "\t}", "}", "i32 x = 2;", "Console.print(x);")
        self.prints(["5"], "{", "\tfor (i32 i = 0; i < 1; i += 1) {", "\t}", "}", "i32 i = 5;", "Console.print(i);")

    def test_a_name_that_c_reserves_is_written_with_a_number(self):
        workspace = self.prints(["10", "true"], "i32 int = 1;", "i32 printf = 2;", "i32 EOF = 3;", "i32 puts = 4;",
                                "Console.print(int + printf + EOF + puts);", "Console.print(true);")
        for name in ("int__1", "printf__1", "EOF__1", "puts__1"):
            self.assertIn(f"int32_t {name} = ", workspace.c("Hello.Program"))

    def test_a_function_can_return_from_every_branch_or_from_a_block(self):
        self.prints(["1"], "Console.print(f(true));",
                    before="i32 f(bool b) {\n\tif (b) {\n\t\treturn 1;\n\t} else {\n\t\treturn 2;\n\t}\n}\n\n")
        self.prints(["1"], "Console.print(f());", before="i32 f() {\n\t{\n\t\treturn 1;\n\t}\n}\n\n")

    def test_a_module_of_only_imports_is_not_compiled(self):
        # C refuses a file with no declaration in it.
        workspace = self.workspace()
        workspace.write("Other.btrc", GEOMETRY)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertNotIn("compile Hello.Other", result.ran())
        self.assertEqual(workspace.output(result), HELLO)

    def test_modules_with_similar_names_get_different_names_in_c(self):
        self.prints(["1", "2"], "Console.print(x_one());", "Console.print(one());",
                    before="import Hello.Geo;\nimport Hello.Geo_x;\n\n",
                    Geo="public i32 x_one() {\n\treturn 1;\n}\n", Geo_x="public i32 one() {\n\treturn 2;\n}\n")


class Generics(Case):
    LARGER = ("\n/// The larger of two numbers.\n"
              "public T larger<T : integer>(T a, T b) {\n\tif (a > b) {\n\t\treturn a;\n\t}\n\treturn b;\n}\n\n"
              "/// The largest of three, through `larger`.\n"
              "public T largest<T : integer>(T a, T b, T c) {\n\treturn larger(larger(a, b), c);\n}\n")
    START = ("i32 small = 3;", "i64 big = 3000000000;")

    def geometry(self, more: str = LARGER) -> dict[str, str]:
        """The Geometry module with generic functions added, which start on line 17."""
        return {"Geometry": (ROOT / "tests" / "corpus" / "Hello" / "Geometry.btrc").read_text() + more}

    def test_a_generic_function_is_instantiated_for_each_type_it_is_called_with(self):
        workspace = self.prints(["7", "3000000000"], *self.START, "Console.print(larger(small, 7));",
                                "Console.print(largest(big, 5, 4));", **self.geometry())
        instances = (workspace.package / "build" / "c" / "instances" / "Hello.Geometry.c").read_text()
        definitions = [line for line in instances.splitlines() if line.endswith("{") and not line.startswith("\t")]
        self.assertEqual(definitions, ["int32_t Hello__Geometry__larger__i32(int32_t a, int32_t b) {",
                                       "int64_t Hello__Geometry__larger__i64(int64_t a, int64_t b) {",
                                       "int64_t Hello__Geometry__largest__i64(int64_t a, int64_t b, int64_t c) {"])
        self.assertNotIn("larger", workspace.c("Hello.Geometry"))

    def test_an_instance_that_two_modules_use_is_generated_once(self):
        other = "import Hello.Geometry;\n\npublic i32 atLeastOne(i32 x) {\n\treturn larger(x, 1);\n}\n"
        workspace = self.prints(["7"], *self.START, "Console.print(larger(small, 7));", Other=other, **self.geometry())
        instances = (workspace.package / "build" / "c" / "instances" / "Hello.Geometry.c").read_text()
        self.assertEqual(instances.count("Hello__Geometry__larger__i32(int32_t a, int32_t b) {"), 1)

    def test_a_new_instance_checks_only_that_instance(self):
        workspace = Workspace(self)
        workspace.write("Geometry.btrc", self.geometry()["Geometry"])
        workspace.main(*self.START, "Console.print(larger(small, 7));", before=GEOMETRY)
        self.assertEqual(workspace.build().diagnostics, [])
        workspace.main(*self.START, "Console.print(larger(small, 7));", "Console.print(larger(big, 5));", before=GEOMETRY)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(result.ran(), ["parse Hello.Program", "check Hello.Geometry.larger<i64>",
                                        "check Hello.Program.main", "compile Hello.Geometry instances",
                                        "compile Hello.Program", "link Hello"])
        self.assertEqual(workspace.output(result), ["7", "3000000000"])

    def test_an_error_in_a_generic_function_is_reported_once_where_it_is_written(self):
        cases = [("T b = true;", "Geometry.btrc:18:8: error E0103: expected T, found bool"),
                 ("T b = 3000000000;", "Geometry.btrc:18:8: error E0105: 3000000000 doesn't fit in every type T can be"),
                 ("i32 b = a;", "Geometry.btrc:18:10: error E0103: expected i32, found T")]
        for statement, expected in cases:
            with self.subTest(statement):
                broken = f"\npublic T broken<T : integer>(T a) {{\n\t{statement}\n\treturn b;\n}}\n"
                self.reports(expected, *self.START, "Console.print(broken(small));", "Console.print(broken(big));",
                             **self.geometry(broken))

    def test_a_call_that_fits_no_type_is_an_error(self):
        self.reports("Program.btrc:6:16: error E0106: no 'larger' takes (i32, i64)", *self.START,
                     "Console.print(larger(small, big));", **self.geometry())
        self.reports("Program.btrc:4:16: error E0106: no 'larger' takes (bool, bool)",
                     "Console.print(larger(true, false));", **self.geometry())
        self.reports("Program.btrc:4:16: error E0104: can't infer which integer type this is",
                     "Console.print(larger(1, 2));", **self.geometry())
        self.reports("Geometry.btrc:17:19: error E0102: unknown category 'shape'", "Console.print(true);",
                     **self.geometry("\npublic T same<T : shape>(T a) {\n\treturn a;\n}\n"))


class Classes(Case):
    """Classes. Their objects are reference counted: each is destroyed when its last reference is
    dropped."""

    BOX = ("\npublic class Box {\n\tpublic Counter item;\n\n\tpublic Box(Counter item) {\n\t\tself.item = item;\n\t}\n\n"
           "\tpublic void replace(Counter seen) {\n\t\tself.item = Counter(99);\n\t\tConsole.print(true);\n"
           "\t\tConsole.print(seen.value());\n\t}\n}\n")

    def test_each_object_is_destroyed_when_its_last_reference_is_dropped(self):
        # A counter prints its count when it is destroyed. First the ones `rounds` makes, each when
        # the next one replaces it in the loop's condition. Then the one an assignment replaces, the
        # loop's variables, and last the program's own variables, last declared first.
        workspace = self.workspace("Objects")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), OBJECTS)

    def test_an_argument_outlives_the_field_it_was_read_from(self):
        # `replace` assigns to the field its argument came from, and then still uses the argument.
        counters = (ROOT / "tests" / "corpus" / "Objects" / "Counters.btrc").read_text()
        self.prints(["true", "1", "1", "99"], "Box box = Box(Counter(1));", "box.replace(box.item);", before=COUNTERS,
                    corpus="Objects", Counters=counters + self.BOX)

    def test_a_class_without_a_constructor_gets_one_that_takes_nothing(self):
        self.prints(["3"], "Box box = Box();", "Console.print(box.v);", before="import Hello.Shapes;\n\n",
                    Shapes="public class Box {\n\tpublic i32 v = 3;\n}\n")

    def test_classes_of_two_modules_with_one_name_are_two_types(self):
        self.reports("Program.btrc:7:20: error E0103: expected Objects.Program.Counter, found Objects.Counters.Counter",
                     "Counter counter = reaching(1, 3);", before=COUNTERS + "class Counter {\n}\n\n", corpus="Objects")

    def test_a_method_is_checked_by_itself(self):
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
    ERRORS = [
        ("Program.btrc", PRINT, "\tConsole.print(counter.count);",
         "Program.btrc:19:24: error E0115: 'count' is private to 'Counter'"),
        ("Program.btrc", PRINT, "\tConsole.print(counter.missing);",
         "Program.btrc:19:24: error E0101: 'Counter' has no member 'missing'"),
        ("Program.btrc", PRINT, "\tConsole.print(counter.step());",
         "Program.btrc:19:24: error E0101: 'step' is a field of 'Counter', not a function"),
        ("Program.btrc", PRINT, "\ti32 v = counter.value;",
         "Program.btrc:19:18: error E0101: 'value' is a function of 'Counter', not a field"),
        ("Program.btrc", PRINT, "\tcounter.starting(1);",
         "Program.btrc:19:10: error E0101: 'starting' is called on 'Counter' itself, not on an object"),
        ("Program.btrc", PRINT, "\tCounter.add();",
         "Program.btrc:19:10: error E0101: 'add' is called on an object, not on 'Counter' itself"),
        ("Program.btrc", PRINT, "\ti32 n = 1;\n\tn.add();", "Program.btrc:20:2: error E0103: expected an object, found i32"),
        ("Program.btrc", PRINT, "\tConsole.print(Counter.step);",
         "Program.btrc:19:16: error E0101: 'Counter' is a type, not a variable"),
        ("Program.btrc", PRINT, "\tcounter = 5;",
         "Program.btrc:19:10: error E0106: no '=' takes (Objects.Counters.Counter, an integer)"),
        ("Program.btrc", PRINT, "\tConsole.print(counter == counter);",
         "Program.btrc:19:24: error E0106: no '==' takes (Objects.Counters.Counter, Objects.Counters.Counter)"),
        ("Counters.btrc", ADD, "\tpublic void reset(Counter other) {\n\t\tother = Counter(0);\n\t}\n\n" + ADD,
         "Counters.btrc:17:3: error E0108: 'other' borrows its object from the caller, so it can't be assigned; "
         "copy it into a variable first"),
        ("Counters.btrc", ADD, "\tpublic void set(i32 self) {\n\t}\n\n" + ADD,
         "Counters.btrc:16:22: error E0111: 'self' is already declared in this scope"),
        ("Counters.btrc", "\t\tself.right = right;\n", "",
         "Counters.btrc:39:9: error E0116: the constructor must set 'right'"),
        ("Counters.btrc", SET, SET + "\t\tConsole.print(self.swapped);\n",
         "Counters.btrc:41:17: error E0116: 'self' can't be used until the constructor sets 'right'"),
        ("Counters.btrc", SET, SET + "\t\treturn;\n",
         "Counters.btrc:41:3: error E0116: the constructor returns before it sets 'right'"),
        ("Counters.btrc", "\tpublic Counter right;", "\tpublic Counter right = 5;",
         "Counters.btrc:36:9: error E0103: expected a value, found Objects.Counters.Counter"),
        ("Counters.btrc", "\tpublic Counter right;", "\tpublic Counter right;\n\tpublic i32 right;",
         "Counters.btrc:37:13: error E0111: 'right' is already declared in 'Pair'"),
        ("Counters.btrc", "\tpublic i32 step = 1;", "\tpublic i32 step = 3000000000;",
         "Counters.btrc:6:20: error E0105: 3000000000 doesn't fit in i32"),
        ("Counters.btrc", "\tpublic i32 step = 1;", "\tpublic Missing step;",
         "Counters.btrc:6:9: error E0102: unknown type 'Missing'"),
        ("Counters.btrc", "\tpublic ~Counter() {", "\tpublic ~Other() {",
         "Counters.btrc:12:10: error E0102: unknown type 'Other'"),
        ("Counters.btrc", ADD, "\tpublic static i32 total;\n\n" + ADD,
         "Counters.btrc:16:25: error E0001: expected '(', found ';'"),
    ]

    def test_an_error_in_a_class_says_where_and_what(self):
        workspace = self.workspace("Objects")
        original = {name: (workspace.package / name).read_text() for name in ("Program.btrc", "Counters.btrc")}
        for name, old, new, expected in self.ERRORS:
            with self.subTest(new):
                for each, text in original.items():
                    workspace.write(each, text)
                workspace.edit(name, old, new)
                self.assertEqual(workspace.build().diagnostics, [expected])


class Errors(Case):
    """Every error says its file, line, column and code, and says what is wrong in the program's
    own terms."""

    def test_syntax(self):
        self.reports("Program.btrc:4:10: error E0001: expected an expression, found ';'", "i32 y = ;")
        self.reports("Program.btrc:4:19: error E0001: expected an expression, found ')'", "Console.print(1 +);")
        self.reports("Program.btrc:4:8: error E0001: expected '=', found '1'", "i32 x 1;")
        self.reports("Program.btrc:4:6: error E0001: expected a name, found 'while'", "i32 while = 1;")
        self.reports("Program.btrc:4:18: error E0001: nothing here starts with '?'", "Console.print(1 ? 2);")
        self.reports("Program.btrc:4:6: error E0001: a name can't contain `__`", "i32 a__b = 1;")
        self.reports("Program.btrc:1:16: error E0001: expected '{', found ';'", "Console.print(cube(2));",
                     before="i32 cube(i32 x);\n\n")
        self.reports("Program.btrc:1:1: error E0001: expected a declaration, found 'static'", "Console.print(f());",
                     before="static i32 f() {\n\treturn 1;\n}\n\n")

    def test_a_program_cant_write_annotations(self):
        # Annotations are for the language's own files. A program can't add C with @emit, and can't
        # claim something that no check enforces.
        self.reports("Program.btrc:1:1: error E0001: nothing here starts with '@'", "Console.print(f());",
                     before='@emit("41 + 1")\ni32 f() {\n\treturn 1;\n}\n\n')
        self.reports("Program.btrc:1:1: error E0001: nothing here starts with '@'", "Console.print(true);",
                     before="@realtime\n")

    def test_names(self):
        self.reports("Program.btrc:4:10: error E0101: unknown name 'z'", "i32 y = z;")
        self.reports("Program.btrc:4:10: error E0101: unknown name 'cube'", "i32 y = cube(2);")
        self.reports("Program.btrc:4:16: error E0101: unknown name 'sumOfSquares'", "Console.print(sumOfSquares);")
        self.reports("Program.btrc:4:2: error E0102: unknown type 'huge'", "huge x = 1;")
        self.reports("Program.btrc:1:7: error E0102: unknown type 'huge'", "Console.print(true);",
                     before="i32 f(huge x) {\n\treturn 1;\n}\n\n")
        self.reports("Program.btrc:5:6: error E0111: 'x' is already declared in this scope", "i32 x = 1;", "i32 x = 2;")
        self.reports("Program.btrc:6:16: error E0101: unknown name 'i'",
                     "for (i32 i = 0; i < 3; i += 1) {", "}", "Console.print(i);")
        self.reports("Program.btrc:5:17: error E0101: unknown name 'missing'",
                     "for (i32 i = 0; i < 3; i += 1) {", "\tConsole.print(missing);", "}")

    def test_types(self):
        self.reports("Program.btrc:4:10: error E0103: expected i32, found bool", "i32 y = true;")
        self.reports("Program.btrc:4:6: error E0103: expected bool, found an integer", "if (5) {", "}")
        self.reports("Program.btrc:5:12: error E0106: no '+' takes (bool, an integer)", "bool b = true;", "i32 y = b + 1;")
        self.reports("Program.btrc:6:18: error E0106: no '+' takes (i32, i64)", "i32 a = 1;", "i64 b = 2;",
                     "Console.print(a + b);")
        self.reports("Program.btrc:4:16: error E0106: no 'square' takes (bool)", "Console.print(square(true));")
        self.reports("Program.btrc:4:16: error E0106: no 'square' takes (an integer, an integer)",
                     "Console.print(square(1, 2));")
        self.reports("Program.btrc:5:2: error E0106: no 'Console.print' takes (void)", "Console.print(f());",
                     before="void f() {\n}\n\n")
        self.reports("Program.btrc:4:27: error E0106: no '+=' takes (i32, bool)", "for (i32 i = 0; i < 3; i += true) {", "}")

    def test_numbers(self):
        self.reports("Program.btrc:4:10: error E0105: 3000000000 doesn't fit in i32", "i32 y = 3000000000;")
        self.reports("Program.btrc:4:10: error E0104: can't infer which type this is", "var y = 42;")
        self.reports("Program.btrc:4:16: error E0104: can't infer which integer type this is", "Console.print(5);")

    def test_assignment(self):
        # Assignment has no value, so `if (a = b)` is an error.
        self.reports("Program.btrc:5:8: error E0103: expected bool, found void", "i32 y = 1;", "if (y = 2) {", "}")
        self.reports("Program.btrc:4:2: error E0108: '=' needs an expression that can be assigned to", "5 = 6;")
        self.reports("Program.btrc:4:2: error E0108: '=' needs an expression that can be assigned to", "square(1) = 2;")

    def test_returns(self):
        self.reports("Program.btrc:4:2: error E0103: 'return' can't have a value here: this function returns nothing",
                     "return 1;")
        self.reports("Program.btrc:2:2: error E0109: 'return' needs a value here: 'f' returns i32", "Console.print(f());",
                     before="i32 f() {\n\treturn;\n}\n\n")
        self.reports("Program.btrc:2:9: error E0103: expected i32, found bool", "Console.print(half(4));",
                     before="i32 half(i32 n) {\n\treturn true;\n}\n\n")
        self.reports("Program.btrc:1:5: error E0109: 'half' returns i32, but it can reach its end without returning",
                     "Console.print(half(4));", before="i32 half(i32 n) {\n\tif (n < 1) {\n\t\treturn n;\n\t}\n}\n\n")

    def test_modules(self):
        self.reports("Program.btrc:1:8: error E0112: there's no module 'Hello.Missing'", "Console.print(true);",
                     before="import Hello.Missing;\n\n")
        self.reports("Program.btrc:5:6: error E0111: 'small' is already declared in Hello.Program",
                     "Console.print(small(1));",
                     before="bool small(i32 n) {\n\treturn true;\n}\n\nbool small(i64 n) {\n\treturn true;\n}\n\n")
        # A function without `public` belongs to its module.
        self.reports("Program.btrc:4:16: error E0101: unknown name 'hidden'", "Console.print(hidden(1));",
                     Geometry="i32 hidden(i32 x) {\n\treturn x;\n}\n")
        # An unknown type in a signature is reported once, where it is written, and not at each call.
        self.reports("Geometry.btrc:1:8: error E0102: unknown type 'huge'", "Console.print(g());",
                     Geometry="public huge g() {\n\treturn 1;\n}\n")

    def test_a_program_has_one_main(self):
        workspace = self.workspace()
        workspace.write("Other.btrc", "void main() {\n\tConsole.print(true);\n}\n")
        self.assertEqual(workspace.build().diagnostics,
                         ["error E0113: a program has one `main`, and this one has 2: Other.btrc, Program.btrc"])
        # A second `main` in one file is reported where it is written, so the C compiler never sees two.
        workspace = self.workspace()
        workspace.main("Console.print(true);", before="void main() {\n\tConsole.print(false);\n}\n\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics,
                         ["Program.btrc:5:1: error E0113: a program has one `main`, and this is one more"])
        self.assertNotIn("compile Hello.Program", result.ran())

    def test_a_package_has_a_package_file(self):
        workspace = self.workspace()
        workspace.write("package.btrd", '@version("0.1.0")\npackage Hello;\n')
        self.assertEqual(workspace.build().diagnostics, ["error E0004: package.btrd:1: there's no annotation @version"])
        (workspace.package / "package.btrd").unlink()
        self.assertEqual(workspace.build().diagnostics, ["package.btrd: error E0004: a package needs a package.btrd"])


class LanguageFiles(Case):
    """A feature is added to the language by writing btrd, and by nothing else: no Python changes."""

    EXCHANGE = ('\n@shorthand("exchange a, b;")\nStatement exchange<T>(@assignable T a, @assignable T b) {\n'
                "\t{\n\t\tvar held = a;\n\t\ta = b;\n\t\tb = held;\n\t}\n}\n")
    DIFFER = '\n@core("a <> b", precedence = 4)\nbool differ<T : integer>(T a, T b);\n'
    AFTER = ('\n@core("after first when (condition) block")\nStatement after(Statement first, bool condition, Block block);\n',
             '\n@emit("{first}\\nif ({condition}) {block}")\ncore after;\n')

    def language(self, language: str = "", target: str = "", corpus: str = "Hello") -> Workspace:
        """A workspace whose own copy of the language has `language` added to btrc.btrd, on line
        310 after an empty line, and `target` added to c.btrd, on line 245."""
        workspace = self.workspace(corpus)
        folder = workspace.own_language()
        for name, text in (("btrc.btrd", language), ("c.btrd", target)):
            with (folder / name).open("a") as file:
                file.write(text)
        return workspace

    def prints(self, expected: list[str], *lines: str, language: str = "", target: str = "", before: str = "",
               corpus: str = "Hello") -> Workspace:
        workspace = self.language(language, target, corpus)
        workspace.main(*lines, before=before)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), expected)
        return workspace

    def refused(self, expected: str, language: str = "", target: str = "") -> None:
        result = self.language(language, target).build()
        self.assertIsNone(result.executable)
        self.assertEqual(result.diagnostics, [f"error E0003: {expected}"])

    def test_a_core_feature_is_a_pattern_and_a_template(self):
        workspace = self.prints(["1"], "i32 one = 1;", "i32 two = 2;", "if (one <> two) {", "\tConsole.print(one);", "}",
                                language=self.DIFFER, target='\n@emit("{a} != {b}")\ncore differ;\n')
        self.assertIn("\tif (one != two) {\n", workspace.c("Hello.Program"))

    def test_a_shorthand_is_a_pattern_and_a_body(self):
        # The body's variable `held` and the program's are different variables.
        workspace = self.prints(["2", "1"], "i32 held = 1;", "i32 other = 2;", "exchange held, other;",
                                "exchange held, other;", "exchange held, other;", "Console.print(held);",
                                "Console.print(other);", language=self.EXCHANGE)
        self.assertIn("\t{\n\t\tint32_t held__2 = held;\n\t\theld = other;\n\t\tother = held__2;\n\t}\n",
                      workspace.c("Hello.Program"))

    def test_a_shorthand_works_on_objects(self):
        self.prints(["2", "1", "2"], "Counter a = Counter(1);", "Counter b = Counter(2);", "exchange a, b;",
                    "Console.print(a.value());", language=self.EXCHANGE, before=COUNTERS, corpus="Objects")

    def test_a_statement_can_start_with_a_symbol(self):
        increment = ('\n@shorthand("++ variable;")\nStatement increment<T : integer>(@assignable T variable) {\n'
                     "\tvariable += 1;\n}\n")
        self.prints(["2"], "i32 x = 1;", "++ x;", "Console.print(x);", language=increment)

    def test_an_expression_after_code_can_use_what_the_code_declares(self):
        # `after` takes a statement and then a condition, and here the condition uses the
        # statement's variable.
        workspace = self.prints(["2", "3"], "after i32 a = 2; when (a < 3) {", "\tConsole.print(a);", "}",
                                "Console.print(a + 1);", language=self.AFTER[0], target=self.AFTER[1])
        self.assertIn("\tint32_t a = 2;\n\tif (a < 3) {\n", workspace.c("Hello.Program"))
        for lines, expected in [(("after i32 a = 2; when (a) {", "}"), "2:25: error E0103: expected bool, found i32"),
                                (("after i32 a = 2; when (b < 3) {", "\ti32 b = 1;", "}"),
                                 "2:25: error E0101: unknown name 'b'")]:
            workspace = self.language(*self.AFTER)
            workspace.main(*lines)
            self.assertEqual(workspace.build().diagnostics, [f"Program.btrc:{expected}"])

    def test_an_expression_after_code_can_decide_the_type_of_its_feature(self):
        # Only `value` says what T is, and `value` is checked after the statement before it.
        workspace = self.language('\n@core("after first take value")\nT take<T>(Statement first, T value);\n',
                                  '\n@emit("{first} {value}")\ncore take;\n')
        workspace.main("i64 x = after i32 a = 1; take a;")
        self.assertEqual(workspace.build().diagnostics, ["Program.btrc:2:10: error E0103: expected i64, found i32"])

    def test_an_error_in_a_shorthands_body_is_reported_where_the_shorthand_is_used(self):
        # This one's signature takes any integer variable, and its body then assigns a bool to it.
        workspace = self.language('\n@shorthand("reset variable;")\nStatement reset<T : integer>(@assignable T variable) '
                                  "{\n\tvariable = true;\n}\n")
        workspace.main("i32 x = 1;", "reset x;")
        self.assertEqual(workspace.build().diagnostics,
                         ["Program.btrc:3:2: error E0106: no '=' takes (i32, bool), in the body of 'reset'"])

    def test_editing_a_shorthand_checks_its_uses_again(self):
        workspace = Workspace(self)
        language = workspace.own_language() / "btrc.btrd"
        self.assertEqual(workspace.build().diagnostics, [])
        language.write_text(language.read_text().replace("left = left + value\n", "left = value + left\n"))
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertIn("check Hello.Geometry.sumOfSquares", result.ran())
        self.assertEqual(workspace.output(result), HELLO)

    def test_what_the_compiler_doesnt_declare_is_refused(self):
        self.refused("btrc.btrd:310: there's no annotation @fast", '\n@fast @core("hurry;")\nStatement hurry();\n')
        self.refused("btrc.btrd:311: @scope goes on `code`, not on `value`",
                     '\n@core("keep value;")\nStatement keep(@scope bool value);\n')
        self.refused("btrc.btrd:310: @entry takes 0 values, and this has 1",
                     '\n@core("keep value;") @entry(1)\nStatement keep(bool value);\n')
        self.refused("btrc.btrd:310: 'keep': the kind of 'value' is no kind, type or type parameter",
                     '\n@core("keep value;")\nStatement keep(Widget value);\n')
        self.refused("btrc.btrd:310: 'keep': its result, Widget, is no kind, type or type parameter",
                     '\n@core("keep value;")\nWidget keep(bool value);\n')
        self.refused("btrc.btrd:310: a language's files don't declare a `package`", "\npackage Hello;\n")

    def test_a_wrong_feature_is_refused(self):
        self.refused("btrc.btrd:310: 'block' is already declared", '\n@core("keep value;")\nStatement block(bool value);\n')
        self.refused("btrc.btrd:310: 'keep': its pattern names each of its parameters once, except the object of a "
                     "member function", '\n@core("keep;")\nStatement keep(bool value);\n')
        # Only a target's file has the target's code.
        self.refused("btrc.btrd:310: @emit goes on `template`, not on `feature`",
                     '\n@core("a <> b", precedence = 4) @emit("{a} != {b}")\nbool differ<T : integer>(T a, T b);\n')

    def test_a_core_feature_and_its_template_must_match(self):
        self.refused("c.btrd:7: c has no template for 'differ'", self.DIFFER)
        self.refused("c.btrd:245: c has a template for 'differ', which the language doesn't declare",
                     target='\n@emit("{a} != {b}")\ncore differ;\n')
        self.refused("c.btrd:245: c already has a template for 'equal'", target='\n@emit("{a} != {b}")\ncore equal;\n')
        self.refused("c.btrd:245: 'differ' has no parameter or type parameter 'c'", self.DIFFER,
                     '\n@emit("{a} != {c}")\ncore differ;\n')

    def test_a_second_target_is_refused_until_the_build_can_choose_one(self):
        workspace = self.language()
        (workspace.language / "other.btrd").write_text('@separator("_")\ntarget other;\n')
        self.assertEqual(workspace.build().diagnostics,
                         ["error E0003: btrc: a language has one target for now, and this has 2"])

    def test_a_wrong_shorthand_is_refused(self):
        # A body evaluates each expression it is given exactly once.
        self.refused("btrc.btrd:310: 'twice': its body must use 'a' once, and uses it 2 times",
                     '\n@shorthand("twice a", precedence = 7)\nT twice<T : integer>(T a) {\n\ta + a\n}\n')
        self.refused("btrc.btrd:310: 'ignore': its body must use 'a' once, and uses it 0 times",
                     '\n@shorthand("ignore a;")\nStatement ignore<T : integer>(T a) {\n\t{\n\t}\n}\n')
        self.refused("btrc.btrd:310: 'again' is recursive: its body uses it, directly or through another shorthand",
                     '\n@shorthand("again block")\nStatement again(Block block) {\n\tagain block\n}\n')
        self.refused("btrc.btrd:310: 'ping' is recursive: its body uses it, directly or through another shorthand",
                     '\n@shorthand("ping block")\nStatement ping(Block block) {\n\tpong block\n}\n'
                     '\n@shorthand("pong block")\nStatement pong(Block block) {\n\tping block\n}\n')
        # A body is written in the language itself, and is one statement or one expression.
        self.refused("btrc.btrd:310: 'lower': in its body, expected ';', found 'minus'",
                     '\n@shorthand("lower name by amount;")\nStatement lower<T : integer>(@assignable T name, T amount) '
                     "{\n\tname = name minus amount;\n}\n")
        self.refused("btrc.btrd:310: 'both': in its body, expected the end of the body, found 'a'",
                     '\n@shorthand("both a;")\nStatement both<T : integer>(@assignable T a) {\n\ta = a;\n\ta = a;\n}\n')


if __name__ == "__main__":
    unittest.main()
