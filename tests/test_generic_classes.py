"""Generic classes and the type arguments that a call writes out, end to end: programs that build
and what they print, and the error a wrong program gets. test_language.py has generic functions
and the rest of the language.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import unittest

from test_language import Case

BOXES = ("//! Boxes.\n\n/// A box of one value.\npublic class Box<T> {\n\tpublic T value;\n\n"
         "\tpublic Box(T value) {\n\t\tself.value = value;\n\t}\n\n\tpublic T get() {\n\t\treturn self.value;\n\t}\n}\n\n"
         "/// A box of seven.\npublic Box<i64> seven() {\n\treturn Box(7);\n}\n")


class GenericClasses(Case):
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
