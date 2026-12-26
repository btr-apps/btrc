"""The language, end to end: programs that build and what they print, and the error a wrong
program gets. A part of the language with many tests has a file of its own, like test_optionals.py.
test_language_files.py has what the language's own files can declare.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_build import HELLO, ROOT, Workspace

GEOMETRY = "import Hello.Geometry;\n\n"  # with this before `main`, the first line of its body is line 4
COUNTERS = "import Objects.Counters;\n\n"
OBJECTS = ["3", "0", "1", "2", "2", "3", "10", "20", "30", "31", "true", "22", "3"]  # what the Objects package prints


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

    def leaves(self, expected: list[str], *lines: str, printed: list[str] = (), before: str = "", corpus: str = "Gallery",
               **modules: str) -> None:
        """Builds a program for debugging and checks which objects it leaves that keep each other: for each kind of ring one
        line that names it and one that says what ends it. Without any, the program ends like every other."""
        workspace = self.program(lines, before, corpus, modules)
        result = workspace.build(profile="debug")
        self.assertEqual(result.diagnostics, [])
        ran = subprocess.run([result.executable], capture_output=True, text=True, timeout=60,
                             env={**os.environ, "BTRC_REPORT": "fail"})
        headline, *said = [line.strip() for line in ran.stderr.splitlines()] or [""]
        self.assertEqual((ran.stdout.splitlines(), said, headline, ran.returncode), (
            [*printed], expected, "btrc: these objects are never freed, because they keep each other:" if expected else "",
            1 if expected else 0))

    def reports(self, expected: str, *lines: str, before: str = GEOMETRY, corpus: str = "Hello", **modules: str) -> None:
        """Builds a program whose `main` has these lines, after `before`, and checks the one error
        it gets. btrc reports it, so the C compiler never sees the program."""
        result = self.program(lines, before, corpus, modules).build()
        self.assertIsNone(result.executable)
        self.assertEqual(result.diagnostics, [expected])


class Programs(Case):
    def test_an_operator_gets_parentheses_only_where_c_needs_them_or_clang_asks_for_them(self):
        workspace = self.prints(["1", "2", "false", "0", "true", "true", "5"],
                                "bool lhs = true;", "bool rhs = false;", "i32 x = 1;", "i32 y = 2;",
                                "if (lhs && rhs || x < y) {", "\tConsole.print(x);", "}",
                                "if ((lhs || rhs) && !(x == y)) {", "\tConsole.print(y);", "}",
                                "if (x < y == y < x) {", "\tConsole.print(lhs);", "}",
                                "Console.print(lhs && rhs || !lhs);", "Console.print(x - (y - x));",
                                "Console.print(x < 3 && x < 4 && (x < 5 && x < 6));", "Console.print(!(x < 1) && !!lhs);",
                                "Console.print(-(x - 5) * x - -x);")
        program = workspace.c("Hello.Program")
        self.assertIn("\tif ((lhs && rhs) || x < y) {\n", program)
        self.assertIn("\tif ((lhs || rhs) && !(x == y)) {\n", program)
        self.assertIn("\tif (x < y == y < x) {\n", program)
        self.assertIn('((lhs && rhs) || !lhs);', program)
        self.assertIn('(x < 3 && x < 4 && x < 5 && x < 6);', program)
        # An operator right before itself gets parentheses too, so the two can't be read as one symbol.
        self.assertIn('(!(x < 1) && !(!lhs));', program)

    def test_a_block_has_its_own_variables(self):
        workspace = self.prints(["11", "1"], "i32 x = 1;", "{", "\ti32 x = x + 10;", "\tConsole.print(x);", "}",
                                "Console.print(x);")
        self.assertIn("int32_t x__2 = (int32_t)((uint32_t)x + (uint32_t)10);", workspace.c("Hello.Program"))
        self.prints(["2"], "{", "\t{", "\t\ti32 x = 1;", "\t}", "}", "i32 x = 2;", "Console.print(x);")
        self.prints(["5"], "{", "\tfor (i32 i = 0; i < 1; i += 1) {", "\t}", "}", "i32 i = 5;", "Console.print(i);")

    def test_a_name_that_c_reserves_is_written_with_a_number(self):
        workspace = self.prints(["10", "true"], "i32 int = 1;", "i32 stdin = 2;", "i32 EOF = 3;", "i32 stderr = 4;",
                                "Console.print(int + stdin + EOF + stderr);", "Console.print(true);")
        for name in ("int__1", "stdin__1", "EOF__1", "stderr__1"):
            self.assertIn(f"int32_t {name} = ", workspace.c("Hello.Program"))

    def test_a_name_from_a_function_that_the_target_supplies_is_reserved_before_anything_calls_it(self):
        """So the name of a variable doesn't depend on which of these functions a build has met before."""
        # The target uses fwrite and fflush, and numbers arguments as a__1, a__2, ...
        workspace = self.prints(["6"], "i32 fwrite = 1;", "i32 fflush = 2;", "i32 a = 3;",
                                "Console.print(fwrite + fflush + a);")
        for name in ("fwrite__1", "fflush__1", "a__0n1"):
            self.assertIn(f"int32_t {name} = ", workspace.c("Hello.Program"))

    def test_a_module_of_only_imports_is_not_compiled(self):
        # C refuses a file with no declaration in it.
        workspace = self.workspace()
        workspace.write("Other.btrc", GEOMETRY)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertNotIn("compile Hello.Other", result.ran())
        self.assertEqual(workspace.output(result), HELLO)


class Numbers(Case):
    """Numbers. Every type says its size, a number written in a program takes the type its context
    expects, a narrower number widens by itself, and narrowing is written out."""

    def test_a_narrower_number_widens_by_itself(self):
        before = "i64 twice(i64 n) {\n\treturn n * 2;\n}\n\nf64 half(i32 n) {\n\treturn n;\n}\n\n"
        workspace = self.prints(["3000000001", "201", "200.5", "0.75", "true", "false", "6", "400", "7", "7", "7.5"],
                                "i32 smallValue = 1;", "i64 b = 3000000000;", "u8 c = 200;", "f32 d = 0.5;", "f64 e = 0.25;",
                                "Console.print(smallValue + b);", "Console.print(c + smallValue);", "Console.print(c + d);",
                                "Console.print(d + e);", "Console.print(b > smallValue);", "Console.print(c < smallValue);",
                                "Console.print(twice(smallValue + 2));", "Console.print(twice(c));", "b = smallValue + 6;",
                                "Console.print(b);", "Console.print(half(7));", "e = d;", "e += 7;", "Console.print(e);",
                                before=before)
        program = workspace.c("Hello.Program")
        self.assertIn("(int64_t)((uint64_t)(int64_t)smallValue + (uint64_t)b)", program)
        self.assertIn("\treturn (double)n;\n", program)
        self.assertIn("\te = (double)d;\n", program)

    def test_narrowing_is_written_out(self):
        # Between integers it wraps around. From a floating-point number it drops the fraction and
        # stops at the type's lowest and highest value, and what is not a number gives 0.
        workspace = self.prints(["44", "44", "-1", "3", "-3", "127", "0", "9223372036854775807", "-9223372036854775808",
                                 "0", "300", "0.5", "4000000000", "18446744073709551615"],
                                "i64 wide = 300;", "Console.print(u8(wide));", "Console.print(i8(wide));",
                                "u32 all = 0xFFFFFFFF;", "Console.print(i32(all));", "f64 x = 3.99;",
                                "Console.print(i32(x));", "Console.print(i32(-x));", "Console.print(i8(x * 1000.0));",
                                "Console.print(u8(-x));", "Console.print(i64(x * 1e300));",
                                "Console.print(i64(-x * 1e300));", "Console.print(i32(x * 1e300 * 1e300 - x * 1e300 * 1e300));",
                                "Console.print(f32(wide));", "Console.print(f32(0.5 + x - x));",
                                "Console.print(i64(u32(4000000000)));", "i32 minus = -1;", "Console.print(u64(minus));")
        # What narrowing from a floating-point number needs in C is written once in the file.
        self.assertEqual(workspace.c("Hello.Program").count("static inline int32_t btrc__to__int32_t__(double value) {"), 1)
        self.reports("Program.btrc:4:10: error E0106: no 'i32' takes (bool)", "i32 a = i32(true);")
        self.reports("Program.btrc:4:10: error E0106: no 'i32' takes (a number, a number)", "i32 a = i32(1, 2);")
        self.reports("Program.btrc:5:11: error E0106: no 'bool' takes (i32)", "i32 a = 1;", "bool b = bool(a);")

    def test_an_operator_binds_as_tightly_as_its_precedence_says(self):
        # From tightest: `* /`, `+ -`, `<< >>`, `&`, `^`, `|`, comparisons, `== !=`, `&&`, `||`.
        workspace = self.prints(["true", "8", "1", "13", "true", "-3"], "i32 lhs = 12;", "i32 rhs = 10;",
                                "Console.print(lhs & rhs == 8);", "Console.print(1 + 1 << 2 + lhs - lhs);",
                                "Console.print(1 | 2 ^ 6 & rhs + lhs - lhs);", "Console.print(lhs | 1 & 3 + lhs - lhs);",
                                "Console.print(lhs >> 1 < rhs || lhs == rhs && lhs < rhs);",
                                "Console.print(-1 - 1 - 1 + lhs - lhs);")
        program = workspace.c("Hello.Program")
        self.assertIn('((lhs & rhs) == 8);', program)


class Statements(Case):
    """Loops, the conditional and constants."""

    LIMITS = ("public const i64 MAX_TRACKS = 128;\nconst i32 HIDDEN = 3;\n"
              "public const i64 DOUBLE = MAX_TRACKS * 2 + HIDDEN;\npublic const f64 HALF = 0.5;\n"
              "public const bool ON = true;\npublic const u8 LETTER = 'a';\n")
    IMPORT = "import Hello.Limits;\n\n"

    def test_continue_in_a_for_loop_still_runs_the_step(self):
        workspace = self.prints(["0", "2", "3"], "for (i32 i = 0; i < 6; i++) {", "\tif (i == 1) {", "\t\tcontinue;",
                                "\t}", "\tif (i == 4) {", "\t\tbreak;", "\t}", "\tConsole.print(i);", "}")
        self.assertIn("\t\tfor (; i < 6; i = (int32_t)((uint32_t)i + (uint32_t)1)) {\n", workspace.c("Hello.Program"))
        self.prints(["5", "4", "3"], "i32 i = 5;", "for (; i > 2; i--) {", "\tConsole.print(i);", "}")

    def test_a_constant_names_a_value_that_is_known_when_the_program_is_built(self):
        workspace = self.prints(["128", "259", "1.5", "true", "97", "-1", "1", "3"], "Console.print(MAX_TRACKS);",
                                "Console.print(DOUBLE);", "Console.print(HALF * 3);", "Console.print(ON);",
                                "Console.print(LETTER);", "const i32 local = 4;", "Console.print(local + OWN);",
                                "i64 MAX_TRACKS = 1;", "Console.print(MAX_TRACKS);", "Console.print(HIDDEN);",
                                before=self.IMPORT + "const i32 OWN = -5;\n\n", Limits=self.LIMITS)
        self.assertIn("#define Hello__Limits__MAX_TRACKS ((int64_t)128)\n", workspace.c("Hello.Program"))
        self.assertIn("\tint32_t const local = 4;\n", workspace.c("Hello.Program"))

    def test_a_new_value_for_a_constant_checks_nothing_else(self):
        workspace = self.prints(["259"], "Console.print(DOUBLE);", before=self.IMPORT, Limits=self.LIMITS)
        workspace.edit("Limits.btrc", "128", "256")
        result = workspace.build()
        self.assertEqual(result.ran(), ["parse Hello.Limits", "check Hello.Limits.MAX_TRACKS", "compile Hello.Program",
                                        "link Hello"])
        self.assertEqual(workspace.output(result), ["515"])


class Generics(Case):
    LARGER = ("\n/// The larger of two numbers.\n"
              "public T larger<T : integer>(T lhs, T rhs) {\n\tif (lhs > rhs) {\n\t\treturn lhs;\n\t}\n\treturn rhs;\n}\n\n"
              "/// The largest of three, through `larger`.\n"
              "public T largest<T : integer>(T lhs, T rhs, T c) {\n\treturn larger(larger(lhs, rhs), c);\n}\n")
    START = ("i32 small = 3;", "i64 big = 3000000000;")

    def geometry(self, more: str = LARGER) -> dict[str, str]:
        """The Geometry module with generic functions added, which start on line 17."""
        return {"Geometry": (ROOT / "tests" / "corpus" / "Hello" / "Geometry.btrc").read_text() + more}

    def test_a_generic_function_is_instantiated_for_each_type_it_is_called_with(self):
        workspace = self.prints(["7", "3000000000"], *self.START, "Console.print(larger(small, 7));",
                                "Console.print(largest(big, 5, 4));", **self.geometry())
        instances = workspace.c("Hello.Geometry", instances=True)
        definitions = [line for line in instances.splitlines()
                       if line.endswith("{") and not line.startswith(("\t", "static inline "))]
        # An instance has its types in its name: how many there are, then each one.
        self.assertEqual(definitions, ["int32_t Hello__Geometry__larger__1__i32__0(int32_t lhs, int32_t rhs) {",
                                       "int64_t Hello__Geometry__larger__1__i64__0(int64_t lhs, int64_t rhs) {",
                                       "int64_t Hello__Geometry__largest__1__i64__0(int64_t lhs, int64_t rhs, int64_t c) {"])
        self.assertNotIn("larger", workspace.c("Hello.Geometry"))

    def test_an_instance_that_two_modules_use_is_generated_once(self):
        other = "import Hello.Geometry;\n\npublic i32 atLeastOne(i32 x) {\n\treturn larger(x, 1);\n}\n"
        workspace = self.prints(["7"], *self.START, "Console.print(larger(small, 7));", Other=other, **self.geometry())
        instances = workspace.c("Hello.Geometry", instances=True)
        self.assertEqual(instances.count("Hello__Geometry__larger__1__i32__0(int32_t lhs, int32_t rhs) {"), 1)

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

    def test_a_generic_function_with_an_error_has_no_instances(self):
        # The instance for i32 has no error of its own. It is neither checked nor compiled.
        workspace = Workspace(self)
        workspace.main("i32 small = 3;", "Console.print(broken(small));",
                       before="T broken<T : integer>(T a) {\n\ti32 b = a;\n\treturn a;\n}\n\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, ["Program.btrc:2:10: error E0103: expected i32, found T"])
        self.assertEqual([step for step in result.ran() if "<" in step or "instances" in step], [])

    def test_arguments_of_two_types_give_the_type_parameter_the_wider_one(self):
        # An i32 and an i64 are both an i64, so this is `larger<i64>`, whichever comes first.
        workspace = self.prints(["3000000000", "3000000000", "3"], *self.START, "Console.print(larger(small, big));",
                                "Console.print(larger(big, small));", "u8 byte = 2;",
                                "Console.print(larger(byte, small));", **self.geometry())
        self.assertIn("Hello__Geometry__larger__1__i64__0((int64_t)small, big)", workspace.c("Hello.Program"))
        self.assertIn("Hello__Geometry__larger__1__i32__0((int32_t)byte, small)", workspace.c("Hello.Program"))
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
         "Program.btrc:19:17: error E0103: expected i32, found Function<i32()>"),
        ("Program.btrc", PRINT, "\tcounter.starting(1);",
         "Program.btrc:19:10: error E0101: 'starting' is called on 'Counter' itself, not on an object"),
        ("Program.btrc", PRINT, "\tCounter.add();",
         "Program.btrc:19:10: error E0101: 'add' is called on an object, not on 'Counter' itself"),
        ("Program.btrc", PRINT, "\ti32 n = 1;\n\tn.add();",
         "Program.btrc:20:2: error E0103: expected a composite, found i32"),
        # A call of a member names its function too, so the error says which argument is wrong, or how many there
        # should be.
        ("Program.btrc", PRINT, "\tcounter.add(1);", "Program.btrc:19:2: error E0103: 'Counter.add' takes 0 arguments, not 1"),
        ("Program.btrc", PRINT, "\tpair.left.add(1);",
         "Program.btrc:19:11: error E0103: 'Counter.add' takes 0 arguments, not 1"),
        ("Program.btrc", PRINT, "\tCounter.starting(true);", "Program.btrc:19:19: error E0103: expected i32, found bool"),
        ("Program.btrc", PRINT, "\tConsole.print(Counter.step);",
         "Program.btrc:19:24: error E0101: 'step' is a field of an object, not of 'Counter' itself"),
        ("Program.btrc", PRINT, "\tcounter = 5;",
         "Program.btrc:19:10: error E0106: no '=' takes (Counter, a number)"),
        ("Program.btrc", PRINT, "\tConsole.print(counter == counter);",
         "Program.btrc:19:24: error E0106: no '==' takes (Counter, Counter)"),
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
         "Counters.btrc:36:25: error E0103: expected Counter, found a number"),
        ("Counters.btrc", "\tpublic Counter right;", "\tpublic Counter right;\n\tpublic i32 right;",
         "Counters.btrc:37:13: error E0111: 'right' is already declared in 'Pair'"),
        ("Counters.btrc", "\tpublic i32 step = 1;", "\tpublic i32 step = 3000000000;",
         "Counters.btrc:6:20: error E0105: 3000000000 doesn't fit in i32"),
        ("Counters.btrc", "\tpublic i32 step = 1;", "\tpublic Missing step;",
         "Counters.btrc:6:9: error E0102: unknown type 'Missing'"),
        ("Counters.btrc", "\tpublic ~Counter() {", "\tpublic ~Other() {",
         "Counters.btrc:12:10: error E0102: unknown type 'Other'"),
        ("Counters.btrc", ADD, "\tpublic static i32 total;\n\n" + ADD,
         "Counters.btrc:16:25: error E0001: expected '(' or '<', found ';'"),
    ]

    def test_a_conditional_of_objects_gives_one_of_them(self):
        workspace = self.prints(["10", "9", "2", "1"], "Counter firstValue = Counter(1);", "Counter b = Counter(2);",
                                "Counter c = firstValue.value() > 0 ? firstValue : b;",
                                "Counter d = firstValue.value() > 5 ? firstValue : Counter(9);",
                                "Console.print(c.value() + d.value());", before=COUNTERS, corpus="Objects")
        # The conditional retains the one that a variable has already, and the new one is constructed only on its arm.
        c = workspace.c("Objects.Program")
        self.assertIn("Objects__Counters__Counter__retain__(firstValue)", c)
        self.assertIn("Objects__Counters__Counter__Counter(9);", c)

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

    def test_a_type_in_a_file_with_a_syntax_error_brings_no_other_error(self):
        """Every rule that looks into a value passes over what isn't known, since the file itself says what is wrong."""
        before = """import Gallery.Kinds;
import Library.Core.Concurrency.{Mutex, Task};

struct Row {
	i64 at;
	Kinds? kinds;
	Vector<Kinds> all;
}

struct Twice {
	Row row;
	Row[2] rows;
	(Row, i64) pair;
}

enum Found {
	Nothing,
	One(Row row, Kinds kinds)
}

class Table {
	const Map<string, Row> rows = {};
	Twice? twice = null;
	private Row last;

	Table(Row last) {
		self.last = last;
	}

	~Table() {
		Console.print(self.last.at);
	}

	@send i64 count() {
		return self.rows.length;
	}

	void put(string name, Row row) {
		self.rows[name] = row;
		self.last = row;
	}
}

Row? find(Table table, string name) {
	return table.rows[name];
}

Task<i64> later(Table table) {
	return spawn(() => table.count());
}

i64 numberOf(Found found) {
	switch (found) {
		case Found.Nothing:
			return 0;
		case Found.One(row, kinds):
			return row.at;
	}
}

T same<T>(T value) {
	return value;
}

"""
        self.reports("Kinds.btrc:3:15: error E0001: expected a name, found '='",
                     "Table table = Table(Row(1, null, []));", "Row? row = same(find(table, \"a\"));",
                     "if (row != null) {", "\ttable.put(\"b\", row);", "}", "Vector<Row> rows = [];",
                     "rows.sortBy((a, b) => a.at - b.at);", "Console.print(later(table).join() + rows.length);",
                     "var held = Mutex<Table>(table);",
                     before=before, corpus="Gallery", Kinds="public class Kinds {\n\tpublic i32 v = 3;\n\toverride i32 = ;\n}\n")

    def test_a_program_cant_supply_target_code_or_use_an_unknown_annotation(self):
        self.reports("Program.btrc:1:7: error E0001: expected a type, found '\"41 + 1\"'", "Console.print(f());",
                     before='@emit("41 + 1")\ni32 f() {\n\treturn 1;\n}\n\n')
        self.reports("Program.btrc:1:2: error E0101: unknown annotation '@bogus'", "Console.print(true);",
                     before="@bogus\nvoid f() {}\n")

    def test_a_loop_that_only_a_return_ends(self):
        """No `return` is needed behind it, in a function, a getter or a closure, and none for what it leaves open."""
        self.prints(["4", "3", "closed", "10", "6"], "Console.print(root(10));", "Console.print(waited());",
                    "Function<i64(i64)> up = (n) => { while (true) { n += 1; if (n % 5 == 0) { return n; } } };",
                    "Console.print(up(5));", "Console.print(Steps().next);", corpus="Gallery", before="""i64 root(i64 n) {
	i64 at = 0;
	while (true) { at += 1; if (at * at > n) { return at; } }
}
class Door { public i64 passed = 0; @closes public void close() { Console.print(self.passed); } }
string waited() {
	Door door = Door();
	while (true && !false) {
		door.passed += 1;
		if (door.passed < 3) { continue; }
		door.close();
		return "closed";
	}
}
class Steps {
	i64 at = 1;
	public i64 next { get { do { self.at += 1; if (self.at % 6 == 0) { return self.at; } } while (true); } }
}
""")
        # A `break` of this loop goes on behind it, one of a loop or a `switch` inside doesn't.
        for inside, error in (("if (n > 3) { break; }", True), ("while (n < 9) { n += 1; break; }", False),
                              ("switch (n) { case 1: n = 2; break; default: n = 3; }", False)):
            before = f"i64 f(i64 n) {{\n\twhile (true) {{ {inside} if (n > 5) {{ return n; }} n += 1; }}\n}}\n"
            errors = ["Program.btrc:1:5: error E0109: 'f' returns i64, but it can reach its end without returning"]
            with self.subTest(inside=inside):
                workspace = self.workspace()
                workspace.main("Console.print(f(6));", before=before)
                self.assertEqual(workspace.build().diagnostics, errors * error)
        self.reports("Program.btrc:1:5: error E0109: 'f' returns i64, but it can reach its end without returning",
                     "Console.print(f(true));", before="i64 f(bool on) {\n\twhile (on || false) { return 1; }\n}\n")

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


if __name__ == "__main__":
    unittest.main()
