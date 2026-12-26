"""Generic classes and the type arguments that a call writes out, end to end: programs that build
and what they print, and the error a wrong program gets. test_language.py has generic functions
and the rest of the language.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import unittest

from test_language import Case

# A box of one value, which counts how often it is read and prints that count when it is destroyed.
BOX = ("class Box<T> {\n\tpublic T value;\n\tprivate i32 reads = 0;\n\n"
       "\tpublic Box(T value) {\n\t\tself.value = value;\n\t}\n\n"
       "\tpublic ~Box() {\n\t\tConsole.print(1000 + self.reads);\n\t}\n\n"
       "\tpublic T get() {\n\t\tself.reads += 1;\n\t\treturn self.value;\n\t}\n\n"
       "\tpublic void set(T value) {\n\t\tself.value = value;\n\t}\n\n"
       "\tpublic Box<T> copy() {\n\t\treturn Box(self.value);\n\t}\n\n"
       "\tpublic bool readAsOften(Box<T> other) {\n\t\treturn self.reads == other.reads;\n\t}\n\n"
       "\tpublic static Box<T> of(T value) {\n\t\treturn Box(value);\n\t}\n}\n\n")  # the first line of `main` is line 36
PLAIN = "class Plain<T> {\n\tpublic T value;\n\n\tpublic Plain(T value) {\n\t\tself.value = value;\n\t}\n}\n\n"
PAIR = ("class Pair<A, B> {\n\tpublic A first;\n\tpublic B second;\n\n\tpublic Pair(A first, B second) {\n"
        "\t\tself.first = first;\n\t\tself.second = second;\n\t}\n\n\tpublic Pair<B, A> swapped() {\n"
        "\t\treturn Pair(self.second, self.first);\n\t}\n}\n\n")
# A cell of one value, with methods that have type parameters of their own.
CELL = ("class Cell<T> {\n\tpublic T value;\n\n\tpublic Cell(T value) {\n\t\tself.value = value;\n\t}\n\n"
        "\tpublic Pair<T, U> with<U>(U other) {\n\t\treturn Pair(self.value, other);\n\t}\n\n"
        "\tpublic U twice<U : number>(U other) {\n\t\treturn other + other;\n\t}\n\n"
        "\tpublic static Cell<T> of(T value) {\n\t\treturn Cell(value);\n\t}\n\n"
        "\tpublic static Cell<U> other<U>(U value) {\n\t\treturn Cell(value);\n\t}\n}\n\n")
TOOLS = ("class Tools {\n\tpublic static T pick<T>(T a, T b) {\n\t\treturn b;\n\t}\n\n"
         "\tpublic T same<T>(T a) {\n\t\treturn a;\n\t}\n}\n\n")
FIRST = "T first<T>(T a, T b) {\n\treturn a;\n}\n\n"  # with only this before `main`, the first line of its body is line 6
BOXES = ("//! Boxes.\n\n/// A box of one value.\npublic class Box<T> {\n\tpublic T value;\n\n"
         "\tpublic Box(T value) {\n\t\tself.value = value;\n\t}\n\n\tpublic T get() {\n\t\treturn self.value;\n\t}\n}\n\n"
         "/// A box of seven.\npublic Box<i64> seven() {\n\treturn Box(7);\n}\n")


class GenericClasses(Case):
    def test_a_generic_class_is_a_type_for_each_type_it_is_used_with(self):
        workspace = self.prints(["5", "7", "true", "1.5", "1000", "1001", "1002"], "Box<i64> whole = Box(5);",
                                "Console.print(whole.get());", "whole.set(7);", "Console.print(whole.get());",
                                "Box<bool> flag = Box(true);", "Console.print(flag.get());", "Box<f64> half = Box(1.5);",
                                "Console.print(half.value);", before=BOX)
        # Each instance is a struct of its own in C, named after the class and its type arguments. The
        # module's instances are in one file, and each is there once.
        c = workspace.c("Hello.Program", instances=True)
        for name in ("Hello__Program__Box__1__i64__0", "Hello__Program__Box__1__bool__0", "Hello__Program__Box__1__f64__0"):
            self.assertEqual(c.count(f"{name} *{name}__new__(void) {{\n"), 1)
        self.assertIn("struct Hello__Program__Box__1__f64__0 {\n\tunion {\n\t\tbtrc__object__ object__;\n\t};\n"
                      "\tdouble value;\n\tint32_t reads;\n};\n", c)
        self.assertIn("int64_t Hello__Program__Box__get__1__i64__0__direct__(void *self__) {\n", c)
        # A method is generated for the types that a call can reach it with. For the others, the class's
        # table has what a method without code has there.
        self.assertNotIn("Hello__Program__Box__set__1__bool__0__direct__(void *self__", c)
        self.assertIn("#define Hello__Program__Box__set__1__bool__0__direct__ btrc__abstract__\n", c)

    def test_a_generic_class_of_another_module(self):
        # Its instances are in the file of the module that declares it, whichever module uses them.
        workspace = self.prints(["12", "true"], "Box<i64> box = Box(5);", "Box<bool> flag = Box(true);",
                                "Console.print(box.get() + seven().get());", "Console.print(flag.get());",
                                before="import Hello.Boxes;\n\n", Boxes=BOXES)
        self.assertEqual(workspace.c("Hello.Boxes", instances=True).count("__new__(void) {\n"), 2)
        self.assertNotIn("__new__(void) {\n", workspace.c("Hello.Program") + workspace.c("Hello.Boxes"))
        # An edit of a member's body checks that member again, and its instances. The class and its
        # other members aren't checked again, and only the instances are compiled.
        workspace.edit("Boxes.btrc", "return self.value;", "T held = self.value;\n\t\treturn held;")
        result = workspace.build()
        self.assertEqual(sorted(result.ran()), [
            "check Hello.Boxes.Box.get", "check Hello.Boxes.Box.get<bool>", "check Hello.Boxes.Box.get<i64>",
            "compile Hello.Boxes instances", "link Hello", "parse Hello.Boxes"])
        self.assertEqual(workspace.output(result), ["12", "true"])


if __name__ == "__main__":
    unittest.main()


class TypeArguments(Case):
    def test_a_call_can_write_out_its_type_arguments(self):
        # A number has no type by itself, so here only the call says which type each of these is of.
        workspace = self.prints(["5", "6", "true", "true", "3", "1.5", "3"], "var box = Plain<i64>(5);",
                                "Console.print(box.value);", "var two = Plain<Plain<i64>>(Plain<i64>(6));",
                                "Console.print(two.value.value);", "var none = Plain<i64?>(null);",
                                "Console.print(none.value == null);", "var pair = Pair<i64, bool>(5, true);",
                                "Console.print(pair.swapped().first);", "i64 n = 3;",
                                "Console.print(first<i64>(n, 4));", "Console.print(first<f64>(1, 2) + 0.5);",
                                "i32 small = 3;", "Console.print(first<i64>(small, n));", before=PLAIN + PAIR + FIRST)
        c = workspace.c("Hello.Program")
        self.assertIn("\tHello__Program__Plain__1__i64__0 * call__1 = Hello__Program__Plain__Plain__1__i64__0(5);\n", c)
        self.assertIn("= Hello__Program__first__1__f64__0(1.0, 2.0);\n", c)
        # The types that a call writes out are the ones it has: a wider argument doesn't change them.
        self.reports("Program.btrc:8:34: error E0103: expected i32, found i64", "i32 small = 3;", "i64 n = 4;",
                     "Console.print(first<i32>(small, n));", before=FIRST)
        # A static function of a generic class takes the class's.
        self.prints(["5", "1001"], "var box = Box.of<i64>(5);", "Console.print(box.get());", before=BOX)

    def test_a_method_can_have_type_parameters_of_its_own(self):
        # The object gives the class's type parameters their types. The arguments or the call give the method's.
        workspace = self.prints(["5", "true", "1.5", "42", "4", "2.5", "3", "true"], "Cell<i64> cell = Cell(5);",
                                "bool flag = true;", "Pair<i64, bool> pair = cell.with(flag);",
                                "Console.print(pair.first);", "Console.print(pair.second);",
                                "Console.print(cell.with<f64>(1.5).second);", "Console.print(cell.twice<i32>(21));",
                                "i64 n = 3;", "Console.print(Tools.pick(n, 4));",
                                "Console.print(Tools.pick<f64>(1, 2.5));", "Tools tools = Tools();",
                                "Console.print(tools.same(n));", "Console.print(tools.same<bool>(true));",
                                before=CELL + PAIR + TOOLS)
        # The method is instantiated once for each pair of them.
        c = workspace.c("Hello.Program", instances=True)
        for types in ("2__i64__0__bool__0", "2__i64__0__f64__0"):
            self.assertEqual(c.count(f"Hello__Program__Cell__with__{types}__direct__(void *self__, "), 2)
        # It is called the same way through `?.`, and on a variable that had no value and now has one.
        self.prints(["true", "false", "false"], "Console.print(paired(Cell(5)));", "Console.print(paired(null));",
                    "Cell<i64>? cell = null;", "cell = Cell(5);", "Console.print(cell.with<bool>(false).second);",
                    before=CELL + PAIR + "bool paired(Cell<i64>? cell) {\n\tvar pair = cell?.with<bool>(true);\n"
                                         "\treturn pair != null;\n}\n\n")
        # A static function takes the class's type parameters first, then its own.
        self.prints(["1.5", "true"], "var cell = Cell.other<i64, f64>(1.5);", "Console.print(cell.value);",
                    "Cell<i64> other = Cell.other<bool, i64>(5);", "Console.print(other.value == 5);",
                    before=CELL + PAIR)
