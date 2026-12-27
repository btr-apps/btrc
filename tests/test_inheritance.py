"""Inheritance, end to end: a class that extends another, methods that replace the parent's,
abstract classes and interfaces. Programs that build and what they print, and the error a wrong
program gets.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import unittest

from test_language import Case


# A square replaces one method and one property of a shape.
SQUARES = """public class Shape {
\tpublic i64 sides = 0;
\tpublic void grow(i64 by) { if (by < 0) { throw StateError("no"); } self.sides += by; }
\tpublic i64 area() { return 1; }
\tpublic i64 width { get => self.sides; }
\tpublic i64 height { get => 5; }
}

class Square extends Shape {
\tpublic override i64 area() { return 6; }
\tpublic override i64 height { get => 3; }
}
"""


class Inheritance(Case):
    def test_a_method_that_no_class_overrides_is_called_without_the_table(self):
        lines = ("Vector<Shape> all = [Shape(), Square()];", "all[1].grow(2);", "Console.print(all[1].area() * 100 + all[1].width * 10 + all[1].height);",
                 "var area = all[1].area;", "Console.print(area());", "try { all[0].grow(-1); } catch (StateError error) { Console.print(error.message()); }")
        workspace = self.prints(["623", "6", "no"], *lines, before=SQUARES, corpus="Gallery")
        c = workspace.c("Gallery.Program")
        direct, table = ("#if {}\n#define Gallery__Program__Shape__{} Gallery__Program__Shape__{}__direct__\n#else\n".format(number, "{0}", "{0}") for number in (1, 0))
        for name, form in (("grow", direct), ("width", direct), ("area", table), ("height", table)):
            self.assertIn(form.format(name), c)
        # Another module can override one more, and then all calls of it look into the table, in every file.
        workspace.write("Wide.btrc", "import Gallery.Program;\n\nclass Wide extends Shape { public override i64 width { get => 9; } }\n"
                        "public i64 wide() { Shape shape = Wide(); return shape.width; }\n")
        workspace.main(*lines, "Console.print(wide());", before="import Gallery.Wide;\n" + SQUARES)
        result = workspace.build()
        self.assertEqual((result.diagnostics, workspace.output(result)), ([], ["623", "6", "no", "9"]))
        c = workspace.c("Gallery.Program")
        self.assertIn(table.format("width"), c)
        self.assertIn(direct.format("grow"), c)


if __name__ == "__main__":
    unittest.main()
