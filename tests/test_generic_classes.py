"""Generic classes, end to end: programs that build and what they print, and the error a wrong
program gets. test_language.py has generic functions and the rest of the language.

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
            self.assertEqual(c.count(f"{name} *{name}__new(void) {{\n"), 1)
        self.assertIn("struct Hello__Program__Box__1__f64__0 {\n\tint64_t references__;\n\tdouble value;\n"
                      "\tint32_t reads;\n};\n", c)
        self.assertIn("int64_t Hello__Program__Box__get__1__i64__0(Hello__Program__Box__1__i64__0 * self) {\n", c)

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
        for expected, old, new in (
                ("15:21: error E0106: no '+' takes (T, T)", "return self.value;", "return self.value + self.value;"),
                ("5:9: error E0116: the constructor must set 'value'", "\t\tself.value = value;\n\t}\n\n\tpublic ~", "\t}\n\n\tpublic ~"),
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
                ("36:12: error E0104: can't infer which type this is", ["var box = Box(5);"]),
                ("36:12: error E0104: can't infer which type this is", ["var box = Box.of(5);"]),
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
        self.assertEqual(workspace.c("Hello.Boxes", instances=True).count("__new(void) {\n"), 2)
        self.assertNotIn("__new(void) {\n", workspace.c("Hello.Program") + workspace.c("Hello.Boxes"))
        # An edit of a member's body checks that member again, and its instances. The class and its
        # other members aren't checked again, and only the instances are compiled.
        workspace.edit("Boxes.btrc", "return self.value;", "T held = self.value;\n\t\treturn held;")
        result = workspace.build()
        self.assertEqual(sorted(result.ran()), [
            "check Hello.Boxes.Box.get", "check Hello.Boxes.Box.get<bool>", "check Hello.Boxes.Box.get<i64>",
            "compile Hello.Boxes instances", "link Hello", "parse Hello.Boxes"])
        self.assertEqual(workspace.output(result), ["12", "true"])
        # A class that a module doesn't export is no type outside it.
        self.reports("Program.btrc:4:2: error E0102: unknown type 'Box'", "Box<i64> box = Box(5);",
                     before="import Hello.Boxes;\n\n", Boxes=BOXES.replace("public class", "class"))


if __name__ == "__main__":
    unittest.main()
