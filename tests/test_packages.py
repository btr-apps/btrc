"""Packages: a package that depends on other packages, and what each can see of the others.

The Gallery package of tests/corpus is a program that uses the Shapes package beside it.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import unittest

from test_language import Case

MAIN = "import Shapes.Boxes;\n\n"  # with this before `main`, the first line of its body is line 4
USES_SHAPES = 'package Gallery;\n\n@path("../Shapes")\ndependency Shapes;\n'
ONE_PACKAGE = ("a package file is `package Name;`, and then a `dependency Name;` for each package it uses")


class Packages(Case):
    def test_a_package_can_use_the_packages_it_depends_on(self):
        workspace = self.workspace("Gallery")
        workspace.add("Shapes", "package Shapes;\n", Unused="public i64 one() {\n\treturn 1;\n}\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["9"])
        # A module of the other package is parsed, checked and compiled like one of its own. One that
        # nothing imports is never read.
        ran = result.ran()
        for step in ("parse Shapes.Boxes", "check Shapes.Boxes.area", "compile Shapes.Boxes", "link Gallery"):
            self.assertIn(step, ran)
        self.assertEqual([step for step in ran if "Unused" in step], [])
        self.assertIn("int64_t Shapes__Boxes__area(Shapes__Boxes__Box * box);\n", workspace.c("Gallery.Program"))
        # A build that changes nothing does nothing, and an edit in the other package rebuilds what uses it.
        self.assertEqual(workspace.build().ran(), [])
        boxes = workspace.root / "Shapes" / "Boxes.btrc"
        boxes.write_text(boxes.read_text().replace("return side;", "return side + 1;"))
        result = workspace.build()
        self.assertEqual(workspace.output(result), ["12"])
        self.assertEqual(result.ran(), ["parse Shapes.Boxes", "check Shapes.Boxes.scale", "compile Shapes.Boxes",
                                        "link Gallery"])

    def test_another_package_sees_only_what_is_public(self):
        workspace = self.workspace("Gallery")
        for line, expected in (("Console.print(scale(3));", "16: error E0101: unknown name 'scale'"),
                               ("Console.print(area(3));", "21: error E0103: expected Box, found a number")):
            workspace.main(line, before=MAIN)
            self.assertEqual(workspace.build().diagnostics, [f"Program.btrc:4:{expected}"])

    def test_a_module_imports_from_its_package_and_from_the_packages_it_depends_on(self):
        # Gallery uses Shapes, and Shapes uses Deep. Gallery doesn't use Deep, so it can't import from it.
        workspace = self.workspace("Gallery")
        workspace.add("Shapes", 'package Shapes;\n\n@path("../Deep")\ndependency Deep;\n',
                      Sums="import Deep.Numbers;\n\npublic i64 sum() {\n\treturn two() + 1;\n}\n")
        workspace.add("Deep", "package Deep;\n", Numbers="public i64 two() {\n\treturn 2;\n}\n")
        workspace.main("Console.print(sum());", before="import Shapes.Sums;\n\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["3"])
        workspace.main("Console.print(two());", before="import Deep.Numbers;\n\n")
        self.assertEqual(workspace.build().diagnostics, ["Program.btrc:1:8: error E0112: there's no module "
                                                         "'Deep.Numbers'"])
        # An error in another package's module is reported with the way to its file.
        (workspace.root / "Deep" / "Numbers.btrc").write_text("public i64 two() {\n\treturn true;\n}\n")
        workspace.main("Console.print(sum());", before="import Shapes.Sums;\n\n")
        self.assertEqual(workspace.build().diagnostics,
                         ["../Deep/Numbers.btrc:2:9: error E0103: expected i64, found bool"])

    def test_a_folder_with_a_package_file_of_its_own_is_another_package(self):
        workspace = self.workspace("Gallery")
        workspace.write("package.btrd", 'package Gallery;\n\n@path("Inner")\ndependency Parts.Small;\n')
        workspace.add("Gallery/Inner", "package Parts.Small;\n", Things="public i64 three() {\n\treturn 3;\n}\n")
        workspace.main("Console.print(three());", before="import Parts.Small.Things;\n\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["3"])
        self.assertIn("int64_t Parts__Small__Things__three(void);\n", workspace.c("Gallery.Program"))
        workspace.main("Console.print(three());", before="import Gallery.Inner.Things;\n\n")
        self.assertEqual(workspace.build().diagnostics, ["Program.btrc:1:8: error E0112: there's no module "
                                                         "'Gallery.Inner.Things'"])

    def test_two_packages_can_depend_on_each_other(self):
        workspace = self.workspace("Gallery")
        workspace.add("Shapes", 'package Shapes;\n\n@path("../Gallery")\ndependency Gallery;\n',
                      Rooms="import Gallery.Walls;\n\npublic i64 room() {\n\treturn wall() * 4;\n}\n")
        workspace.write("Walls.btrc", "public i64 wall() {\n\treturn 5;\n}\n")
        workspace.main("Console.print(room());", before="import Shapes.Rooms;\n\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["20"])

    def test_a_wrong_package_file_is_reported(self):
        workspace = self.workspace("Gallery")
        workspace.main("Console.print(true);")
        for declared, expected in (
                ('package Gallery;\n\n@path("../Missing")\ndependency Missing;\n',
                 "../Missing/package.btrd: error E0004: a package needs a package.btrd"),
                ('package Gallery;\n\n@path("../Shapes")\ndependency Boxes;\n',
                 "error E0004: package.btrd:3: the package in ../Shapes is 'Shapes', not 'Boxes'"),
                ("package Gallery;\n\ndependency Shapes;\n", "error E0004: package.btrd:3: 'Shapes' needs one @path"),
                ('@path("../Shapes")\ndependency Shapes;\n\npackage Gallery;\n',
                 f"error E0004: package.btrd: {ONE_PACKAGE}"),
                ("package Gallery;\npackage Other;\n", f"error E0004: package.btrd: {ONE_PACKAGE}"),
                ("package Gallery;\n\nvoid f();\n", f"error E0004: package.btrd: {ONE_PACKAGE}"),
                ('@path("../Shapes")\npackage Gallery;\n',
                 "error E0004: package.btrd:1: @path goes on `dependency`, not on `package`"),
                ('package Gallery;\n\n@path(3)\ndependency Shapes;\n',
                 "error E0004: package.btrd:3: the first value of @path is a string in quotes"),
                ("package Gallery.;\n", "error E0004: package.btrd:1: expected a name, found ';'"),
                ("package Gallery.Rooms(i32 a);\n", "error E0004: package.btrd:1: expected ';', found '('")):
            workspace.write("package.btrd", declared)
            self.assertEqual(workspace.build().diagnostics, [expected])
        workspace.write("package.btrd", USES_SHAPES)
        workspace.main("Console.print(area(Box(2)));", before=MAIN)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["4"])

    def test_two_modules_of_one_name_are_reported(self):
        # The package `Gallery` has a module `Gallery.Rooms.Walls`, and so has the package `Gallery.Rooms`.
        workspace = self.workspace("Gallery")
        workspace.main("Console.print(true);")
        workspace.write("package.btrd", 'package Gallery;\n\n@path("../Rooms")\ndependency Gallery.Rooms;\n')
        (workspace.package / "Rooms").mkdir()
        workspace.write("Rooms/Walls.btrc", "public i64 wall() {\n\treturn 5;\n}\n")
        workspace.add("Rooms", "package Gallery.Rooms;\n", Walls="public i64 wall() {\n\treturn 6;\n}\n")
        self.assertEqual(workspace.build().diagnostics,
                         ["error E0004: two modules are named 'Gallery.Rooms.Walls': ../Rooms/Walls.btrc and "
                          "Rooms/Walls.btrc"])


if __name__ == "__main__":
    unittest.main()
