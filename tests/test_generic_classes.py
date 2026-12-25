"""Generic classes and the type arguments that a call writes out, end to end: programs that build
and what they print, and the error a wrong program gets. test_language.py has generic functions
and the rest of the language.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import unittest

from test_language import COUNTERS, Case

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
NODE = ("class Node<T : number> {\n\tpublic T value;\n\tpublic Node<T>? next;\n\n"
        "\tpublic Node(T value, Node<T>? next) {\n\t\tself.value = value;\n\t\tself.next = next;\n\t}\n\n"
        "\tpublic T sum() {\n\t\tNode<T>? next = self.next;\n\t\tif (next != null) {\n"
        "\t\t\treturn self.value + next.sum();\n\t\t}\n\t\treturn self.value;\n\t}\n}\n\n")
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

    def test_a_generic_class_of_objects_keeps_them_and_releases_them(self):
        # The box keeps the counter it is given. `set` releases the one it had, and the box's end the last.
        self.prints(["5", "5", "7", "107", "1003", "7"], "Box<Counter> box = Box(Counter(5));",
                    "Console.print(box.get().value());", "box.set(Counter(7));", "Console.print(box.get().value());",
                    "Console.print(box.get().value() + 100);", before=COUNTERS + BOX, corpus="Objects")

    def test_a_member_can_name_its_class_with_other_type_arguments(self):
        self.prints(["true", "5", "11", "true", "1001", "1001"], "Pair<i64, bool> pair = Pair(5, true);",
                    "Pair<bool, i64> other = pair.swapped();", "Console.print(other.first);",
                    "Console.print(other.second);", "Box<i64> box = Box(5);", "Box<i64> copy = box.copy();",
                    "copy.set(6);", "Console.print(box.get() + copy.get());", "Console.print(box.readAsOften(copy));",
                    before=PAIR + BOX)
        # A class can refer to itself, and a member can be private to every instance of its class.
        self.prints(["3"], "Node<i64> last = Node(1, null);", "Node<i64> first = Node(2, last);",
                    "Console.print(first.sum());", before=NODE)

    def test_type_arguments_can_be_instances_and_optionals(self):
        self.prints(["5", "6", "true", "64", "true", "false"], "Plain<Plain<i64>> two = Plain(Plain(5));",
                    "Console.print(two.value.value);", "Plain<Plain<Plain<i64>>> three = Plain(Plain(Plain(6)));",
                    "Console.print(three.value.value.value);", "Plain<Plain<i64>?> none = Plain(null);",
                    "Console.print(none.value == null);", "i64 a = 256;", "i64 b = 2;", "Console.print(a >> b);",
                    "Console.print(a > b);", "Console.print(a < b >> 1);", before=PLAIN)

    def test_the_type_arguments_are_inferred_from_the_arguments_or_from_the_type_that_is_expected(self):
        self.prints(["5", "7", "4", "9"], "i64 n = 5;", "var box = Plain(n);", "Console.print(box.value);",
                    "Plain<i64> other = Plain(7);", "Console.print(other.value);", "Slot<i32> slot = Slot();",
                    "Console.print(slot.value || 4);", "Console.print(boxed(n).value + 4);",
                    before=PLAIN + "class Slot<T> {\n\tpublic T? value = null;\n}\n\n"
                                   "Plain<T> boxed<T>(T value) {\n\tPlain<T> made = Plain(value);\n\treturn made;\n}\n\n")

    def test_a_static_function_of_a_generic_class_is_called_on_its_name(self):
        self.prints(["5", "1000"], "Box<i64> box = Box.of(5);", "Console.print(box.value);", before=BOX)

    def test_a_type_parameter_of_a_class_can_ask_for_a_category(self):
        slot = ("class Slot<T : number> {\n\tpublic T value;\n\n\tpublic Slot(T value) {\n\t\tself.value = value;\n\t}\n\n"
                "\tpublic T twice() {\n\t\treturn self.value + self.value;\n\t}\n}\n\n")
        self.prints(["42"], "Slot<i32> slot = Slot(21);", "Console.print(slot.twice());", before=slot)
        self.reports("Program.btrc:14:2: error E0102: 'Slot<bool>' is no type: it takes a number, not bool",
                     "Slot<bool> slot = Slot(true);", before=slot)

    def test_a_generic_class_is_checked_once_for_every_type(self):
        # The error is in the class, so it is reported there, once, whatever the program uses the class with.
        self.reports("Program.btrc:3:9: error E0116: the constructor must set 'value'",
                     "Box<i64> whole = Box(5);", "Box<bool> flag = Box(true);",
                     before="class Box<T> {\n\tpublic T value;\n\tpublic Box(T value) {}\n}\n\n")

        for expected, old, new in (
                ("15:21: error E0106: no '+' takes (T, T)", "return self.value;", "return self.value + self.value;"),
                ("2:19: error E0103: expected T, found a number", "public T value;", "public T value = 0;"),
                ("23:14: error E0103: expected Box<T>, found T", "return Box(self.value);", "return self.value;"),
                ("9:10: error E0103: expected Box<T>, found Plain", "~Box()", "~Plain()")):
            with self.subTest(new):
                self.reports(f"Program.btrc:{expected}", "Box<i64> whole = Box(5);", "Box<bool> flag = Box(true);",
                             before=BOX.replace(old, new) + PLAIN)

    def test_a_wrong_use_of_a_generic_class_is_reported(self):
        for expected, lines in (
                ("36:2: error E0102: 'Box' takes 1 type argument, not 2", ["Box<i64, bool> box = Box(5);"]),
                ("36:2: error E0102: 'Box' takes 1 type argument, not 0", ["Box box = Box(5);"]),
                ("36:2: error E0102: 'Box' takes 1 type argument, not 0", ["Box<> box = Box(5);"]),
                ("36:2: error E0102: 'Box' takes 1 type argument, not 0", ["Box<Box<>> box = Box(5);"]),
                ("36:2: error E0102: 'i64' isn't a generic type", ["i64<bool> box = 5;"]),
                ("36:2: error E0102: 'Box<void>' is no type: void has no values", ["Box<void> box = Box(5);"]),
                ("36:6: error E0102: unknown type 'Missing'", ["Box<Missing> box = Box(5);"]),
                ("36:17: error E0103: expected Box<i64>, found Box<bool>", ["Box<i64> box = Box(true);"]),
                ("37:20: error E0103: expected Box<bool>, found Box<i64>", ["Box<i64> box = Box(5);", "Box<bool> other = box;"]),
                ("36:12: error E0104: can't infer which type this is: write out its type, such as Box<i64>, or a number's, such as i64(5)",
                 ["var box = Box(5);"]),
                ("36:12: error E0104: can't infer which type this is: write out its type, such as Box<i64>, or a number's, such as i64(5)",
                 ["var box = Box.of(5);"]),
                ("37:20: error E0115: 'reads' is private to 'Box'", ["Box<i64> box = Box(5);", "Console.print(box.reads);"]),
                ("37:20: error E0101: 'Box' has no member 'missing'", ["Box<i64> box = Box(5);", "Console.print(box.missing);"]),
                ("37:16: error E0103: 'Box.get' takes 0 arguments, not 1", ["Box<i64> box = Box(5);", "Console.print(box.get(3));"]),
                ("37:10: error E0103: expected i64, found bool", ["Box<i64> box = Box(5);", "box.set(true);"]),
                ("36:21: error E0101: 'get' is called on an object, not on 'Box' itself", ["Box<i64> box = Box.get();"]),
                ("36:16: error E0101: 'Box' is a type, not a variable", ["Console.print(Box);"])):
            with self.subTest(lines):
                self.reports(f"Program.btrc:{expected}", *lines, before=BOX)
        self.reports("Program.btrc:1:14: error E0111: 'T' is already declared in 'Two'", "Two<i64, i64> two = Two();",
                     before="class Two<T, T> {\n\tpublic T? value = null;\n}\n\n")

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

    def test_a_type_argument_can_be_a_type_parameter_of_the_function_it_is_written_in(self):
        self.prints(["3", "true", "1.5", "2"], "i64 n = 3;", "Console.print(outer(n));", "Console.print(outer(true));",
                    "Console.print(outer<f64>(1.5));", "Console.print(count<i64>(n, 2));",
                    before=FIRST + "T outer<T>(T a) {\n\treturn first<T>(a, a);\n}\n\ni64 count<U>(U a, i64 left) {\n"
                                   "\tif (left == 0) {\n\t\treturn 0;\n\t}\n\treturn 1 + count<U>(a, left - 1);\n}\n\n")
        # A method writes its class's and its own.
        nested = ("\tpublic Plain<Plain<T>> nested() {\n\t\treturn Plain<Plain<T>>(Plain<T>(self.value));\n\t}\n\n"
                  "\tpublic Plain<U> other<U>(U a) {\n\t\tvar made = Plain<U>(a);\n\t\treturn made;\n\t}\n\n"
                  "\tpublic Plain<Plain<U>> both<U>(U a) {\n\t\treturn self.other<Plain<U>>(self.other<U>(a));\n\t}\n")
        # The two calls need two instances of nested. The last result's virtual table needs no third one.
        self.prints(["5", "1.5", "5"], "Plain<i64> plain = Plain(5);",
                    "Console.print(plain.nested().nested().value.value.value);",
                    "Console.print(plain.both<f64>(1.5).value.value);",
                    "Console.print(plain.both(plain).value.value.value);", before=PLAIN[:-3] + "\n" + nested + "}\n\n")
        self.reports("Program.btrc:6:20: error E0103: expected i64, found U", "i64 n = 3;", "Console.print(outer(n));",
                     before=FIRST + "U outer<U>(U a) {\n\treturn first<i64>(a, a);\n}\n\n")

    def test_a_generic_method_is_checked_once_for_every_type(self):
        # `U` can be any type, so the body can't add to one. The error is the method's, not each call's.
        self.reports("Program.btrc:9:16: error E0106: no '+' takes (U, a number)", "Cell<i64> cell = Cell(5);",
                     "Console.print(cell.wrong(true));", "Console.print(cell.wrong<f64>(2.5));",
                     before="class Cell<T> {\n\tpublic T value;\n\n\tpublic Cell(T value) {\n\t\tself.value = value;\n"
                            "\t}\n\n\tpublic U wrong<U>(U other) {\n\t\treturn other + 1;\n\t}\n}\n\n")

    def test_wrong_type_arguments_are_reported(self):
        for line, expected in (
                ("Console.print(first<i64, bool>(n, 4));", "22: error E0103: 'first' takes 1 type argument, not 2"),
                ("Console.print(twice<i64>(n));", "22: error E0103: 'twice' takes 0 type arguments, not 1"),
                ("Console.print(first<Missing>(n, 4));", "22: error E0102: unknown type 'Missing'"),
                ("Console.print(first<n>(n, 4));", "22: error E0102: unknown type 'n'"),
                ("Console.print(first<bool>(n, 4));", "28: error E0103: expected bool, found i64"),
                ("Console.print(n<i64>(4));", "16: error E0101: unknown name 'n'"),
                ("bool flag = first<i64>(n, 4);", "14: error E0103: expected bool, found i64"),
                ("Console.print(first<>(1, 2));", "16: error E0104: can't infer which number type this is"),
                ("Console.print(first<i64(n, 4));", "22: error E0106: no 'i64' takes (i64, a number)")):
            self.reports(f"Program.btrc:11:{expected}", "i64 n = 3;", line,
                         before=FIRST + "i64 twice(i64 a) {\n\treturn a + a;\n}\n\n")
        cell = "Cell<i64> cell = Cell(5);"
        for line, expected in (
                ("Console.print(cell.with<i64, f64>(1.5));", "26: error E0103: 'Cell.with' takes 1 type argument, not 2"),
                ("Console.print(cell.twice<bool>(true));", "27: error E0103: expected a number, found bool"),
                ("Console.print(cell.twice(true));", "27: error E0103: expected a number, found bool"),
                ("Cell<bool> other = Cell<i64>(5);", "21: error E0103: expected Cell<bool>, found Cell<i64>"),
                ("var other = Cell<i64>(true);", "24: error E0103: expected i64, found bool"),
                ("var other = Cell<i64, bool>(5);", "19: error E0103: 'Cell.Cell' takes 1 type argument, not 2"),
                ("var other = Cell.other(cell);", "14: error E0104: can't infer which type 'T' is: write it out in "
                                                  "the call")):
            self.reports(f"Program.btrc:41:{expected}", cell, line, before=CELL + PAIR)
        self.reports("Program.btrc:40:13: error E0121: this may have no value: call the method with `?.`, or check it "
                     "with `!= null` first", "Console.print(paired(null));",
                     before=CELL + PAIR + "bool paired(Cell<i64>? cell) {\n\tvar pair = cell.with<bool>(true);\n"
                                          "\treturn pair.second;\n}\n\n")

    def test_a_comparison_is_not_read_as_type_arguments(self):
        both = "bool both(bool x, bool y) {\n\treturn x && y;\n}\n\n"
        lines = ("i64 a = 1;", "i64 b = 2;", "i64 c = 3;", "i64 d = 4;")
        self.prints(["true", "true", "false", "false"], *lines, "Console.print(a < b);",
                    "Console.print(a < b == (b < c));", "Console.print((a < b) == (b > (c)));",
                    "Console.print(both(a < b, c > d));", before=both)
        # A name, `<`, types, `>` and `(` are a call with type arguments, as they are in C#.
        self.reports("Program.btrc:10:25: error E0102: unknown type 'b'", *lines,
                     "Console.print(both(a < b, c > (d)));", before=both)
        # An error after a `<` is the one that the comparison gets.
        self.reports("Program.btrc:6:15: error E0001: expected ')', found '{'", "i64 i = 0;", "i64 n = 3;",
                     "while (i < n {", "\ti += 1;", "}")
        self.reports("Program.btrc:5:20: error E0001: expected an expression, found ')'", "i64 a = 1;",
                     "Console.print(a < );")
