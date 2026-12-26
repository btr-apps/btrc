"""Packages: a package that depends on other packages, and what each can see of the others.

The Gallery package of tests/corpus is a program that uses the Shapes package beside it.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import unittest

from test_language import Case

from btrc.manifest import FORM, OLD
from manifests import manifest
from shared_tools import own_store

MAIN = "import Shapes.Boxes;\n\n"  # with this before `main`, the first line of its body is line 4
LIDS = """//! Lids. Without `public` or `private`, a declaration or a member is for the Shapes package.

class Crate {
\tpublic i64 side = 1;
}

/// A lid.
public class Lid {
\ti64 weight = 2;
\tprivate i64 secret = 3;
\tpublic i64 size = 4;

\tLid(i64 weight) {
\t\tself.weight = weight;
\t}

\tpublic static Lid light() {
\t\treturn Lid(1);
\t}

\ti64 heavy() {
\t\treturn self.weight * 2;
\t}

\tpublic i64 total() {
\t\treturn self.weight + self.secret;
\t}
}

const i64 DEPTH = 5;
public const i64 WIDTH = 6;

/// What a lid weighs, with its crate.
public i64 weigh(Lid lid) {
\treturn lid.weight + lid.heavy() + DEPTH + Crate().side;
}
"""
STACKS = "import Shapes.Lids;\n\npublic i64 stack() {\n\tLid lid = Lid(3);\n\treturn lid.weight + lid.heavy() + DEPTH;\n}\n"
TOKEN = ("class Token {\n\tpublic i64 n;\n\n\tprivate Token(i64 n) {\n\t\tself.n = n;\n\t}\n\n"
         "\tpublic static Token of(i64 n) {\n\t\treturn Token(n);\n\t}\n}\n\n")
USES_SHAPES = manifest("Gallery", folders={"Shapes": "../Shapes"})


class Packages(Case):
    def test_a_package_can_use_the_packages_it_depends_on(self):
        own_store(self)  # it asks what ran, and a shared store can have this very package
        workspace = self.workspace("Gallery")
        workspace.add("Shapes", manifest("Shapes"), Unused="public i64 one() {\n\treturn 1;\n}\n")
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
        workspace.add("Shapes", manifest("Shapes"), Lids=LIDS, Stacks=STACKS)
        imports = "import Shapes.Boxes;\nimport Shapes.Lids;\nimport Shapes.Stacks;\n\n"
        # Inside the Shapes package, a module uses what another declares without `public`.
        workspace.main("Console.print(weigh(Lid.light()));", "Console.print(stack());",
                       "Console.print(Lid.light().total() + WIDTH + Lid.light().size);", before=imports)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["9", "14", "14"])
        hidden = "isn't exported, so only its package can use it"
        for line, expected in (
                ("Console.print(area(3));", "21: error E0103: expected Box, found a number"),
                ("Console.print(scale(3));", f"16: error E0115: 'scale' {hidden}"),
                ("Lid lid = Lid(2);", f"12: error E0115: 'Lid.Lid' {hidden}"),
                ("Console.print(Lid.light().weight);", f"28: error E0115: 'weight' {hidden}"),
                ("Console.print(Lid.light().heavy());", f"28: error E0115: 'heavy' {hidden}"),
                ("Console.print(Lid.light().secret);", "28: error E0115: 'secret' is private to 'Lid'"),
                ("Crate crate = Crate();", "2: error E0102: unknown type 'Crate'"),
                ("Console.print(DEPTH);", "16: error E0101: unknown name 'DEPTH'")):
            workspace.main(line, before=imports)
            self.assertEqual(workspace.build().diagnostics, [f"Program.btrc:6:{expected}"])

    def test_a_prelude_needs_no_import(self):
        # The prelude package Library.Core declares `Math`.
        workspace = self.workspace("Gallery")
        workspace.main("Console.print(Math.exp(0.0));")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["1"])
        self.assertIn("double Library__Core__Math__Math__exp(double x) {\n", workspace.c("Library.Core.Math"))
        # What a module declares itself, or imports by name, comes before the prelude's.
        own = "class Math {\n\tpublic static i64 max(i64 a, i64 b) {\n\t\treturn 7;\n\t}\n}\n\n"
        core = manifest("Library.Core", prelude=True, native=True)
        workspace.add("Core", core, Numbers="public i64 twice(i64 n) {\n\treturn n * 2;\n}\n")
        workspace.add("Shapes", manifest("Shapes"), Math="public " + own.replace("7", "8"),
                      Numbers="public i64 twice(i64 n) {\n\treturn n * 3;\n}\n")
        for expected, before in ((["2", "4"], ""), (["7", "4"], own), (["8", "4"], "import Shapes.Math;\n\n"),
                                 (["2", "6"], "import Shapes.Numbers;\n\n")):
            workspace.main("i64 one = 1;", "Console.print(Math.max(one, 2));", "Console.print(twice(2));", before=before)
            result = workspace.build()
            self.assertEqual(result.diagnostics, [])
            self.assertEqual(workspace.output(result), expected)
        # A package gets the prelude that it depends on, and a prelude's own modules import one another.
        workspace.main("Console.print(four());", before="import Shapes.Sums;\n\n")
        workspace.add("Shapes", manifest("Shapes"), Sums="public i64 four() {\n\ti64 n = 3;\n\treturn Math.max(n, 4);\n}\n")
        (workspace.root / "Shapes" / "Math.btrc").unlink()
        self.assertEqual(workspace.build().diagnostics, ["../Shapes/Sums.btrc:3:9: error E0101: unknown name 'Math'"])
        workspace.add("Shapes", manifest("Shapes", folders={"Library.Core": "../Core"}))
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["4"])
        workspace.add("Core", core, Numbers="public i64 twice(i64 n) {\n\treturn Math.max(n, 0) * 2;\n}\n")
        workspace.main("Console.print(twice(2));")
        self.assertEqual(workspace.build().diagnostics, ["../Core/Numbers.btrc:2:9: error E0101: unknown name 'Math'"])
        workspace.add("Core", core, Numbers=(
            "import Library.Core.Math;\n\npublic i64 twice(i64 n) {\n\treturn Math.max(n, 0) * 2;\n}\n"))
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["4"])

    def test_private_is_for_the_class_itself(self):
        self.prints(["3"], "Console.print(Token.of(3).n);", before=TOKEN)
        self.reports("Program.btrc:14:16: error E0115: 'Token.Token' is private to 'Token'", "Token token = Token(3);",
                     before=TOKEN)

    def test_a_declaration_says_once_who_can_use_it(self):
        twice = "a declaration says once who can use it, and '{}' says it again"
        for expected, before in (
                ("2:9: error E0122: " + twice.format("private"), "class Box {\n\tpublic private i32 n = 1;\n}\n\n"),
                ("2:10: error E0122: " + twice.format("public"), "class Box {\n\tprivate public i32 n = 1;\n}\n\n"),
                ("2:9: error E0122: " + twice.format("public"),
                 "class Box {\n\tpublic public i32 one() {\n\t\treturn 1;\n\t}\n}\n\n"),
                ("1:8: error E0122: " + twice.format("public"), "public public i32 one() {\n\treturn 1;\n}\n\n"),
                ("1:1: error E0122: 'public' is for a declaration with a name, which other code can use",
                 "public import Hello.Geometry;\n\n")):
            with self.subTest(before):
                self.reports(f"Program.btrc:{expected}", "Console.print(true);", before=before)
        # The entry point has no name for other code to use.
        workspace = self.workspace()
        workspace.write("Program.btrc", "public void main() {\n\tConsole.print(true);\n}\n")
        self.assertEqual(workspace.build().diagnostics, [
            "Program.btrc:1:1: error E0122: 'public' is for a declaration with a name, which other code can use"])

    def test_a_module_imports_from_its_package_and_from_the_packages_it_depends_on(self):
        # Gallery uses Shapes, and Shapes uses Deep. Gallery doesn't use Deep, so it can't import from it.
        workspace = self.workspace("Gallery")
        workspace.add("Shapes", manifest("Shapes", folders={"Deep": "../Deep"}),
                      Sums="import Deep.Numbers;\n\npublic i64 sum() {\n\treturn two() + 1;\n}\n")
        workspace.add("Deep", manifest("Deep"), Numbers="public i64 two() {\n\treturn 2;\n}\n")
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

    def test_an_import_can_name_several_modules_that_start_the_same_way(self):
        workspace = self.workspace("Gallery")
        workspace.add("Shapes", manifest("Shapes"), Lids=LIDS)
        (workspace.root / "Shapes" / "Solids").mkdir()
        (workspace.root / "Shapes" / "Solids" / "Cubes.btrc").write_text(
            "public i64 volume(i64 side) {\n\treturn side * side * side;\n}\n")
        for before, expected in (("import Shapes.{Boxes, Lids, Solids.Cubes};", ["40"]),
                                 ("import Shapes.{Boxes,};\nimport Shapes.{Lids, Solids.Cubes};", ["40"]),
                                 ("import Shapes.{};\nimport Shapes.Solids.{Cubes};\nimport Shapes.{Lids, Boxes};", ["40"])):
            workspace.main("Console.print(area(Box(2)) + weigh(Lid.light()) + volume(3));", before=f"{before}\n\n")
            result = workspace.build()
            self.assertEqual(result.diagnostics, [])
            self.assertEqual(workspace.output(result), expected)
        # What the modules start with is no module by itself, and each module is one that exists.
        for before, expected in (
                ("import Shapes.{Boxes, Missing};", "1:23: error E0112: there's no module 'Shapes.Missing'"),
                ("import Shapes.{Boxes};\nimport Shapes;", "2:8: error E0112: there's no module 'Shapes'"),
                ("import Shapes.{Boxes, Solids.{Cubes}};", "1:29: error E0001: expected '}', found '.'"),
                ("import Shapes.{Boxes,,};", "1:22: error E0001: expected a name, found ','"),
                ("import Shapes.;", "1:15: error E0001: expected '{', found ';'")):
            workspace.main("Console.print(true);", before=f"{before}\n\n")
            self.assertEqual(workspace.build().diagnostics, [f"Program.btrc:{expected}"])

    def test_an_error_in_a_module_that_another_one_imports_is_reported_there(self):
        workspace = self.workspace("Gallery")
        workspace.add("Shapes", manifest("Shapes"), Lids="public i64 one( {\n\treturn 1;\n}\n")
        workspace.main("Console.print(true);", before="import Shapes.Lids;\n\n")
        self.assertEqual(workspace.build().diagnostics, ["../Shapes/Lids.btrc:1:17: error E0001: expected a parameter, found '{'"])

    def test_a_folder_with_a_package_file_of_its_own_is_another_package(self):
        workspace = self.workspace("Gallery")
        workspace.write("btrc.toml", manifest("Gallery", folders={"Parts.Small": "Inner"}))
        workspace.add("Gallery/Inner", manifest("Parts.Small"), Things="public i64 three() {\n\treturn 3;\n}\n")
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
        workspace.add("Shapes", manifest("Shapes", folders={"Gallery": "../Gallery"}),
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
                (manifest("Gallery", folders={"Missing": "../Missing"}),
                 "../Missing/btrc.toml: error E0004: a package needs a btrc.toml"),
                (manifest("Gallery", folders={"Boxes": "../Shapes"}),
                 "error E0004: btrc.toml:6: the package in ../Shapes is 'Shapes', not 'Boxes'"),
                (manifest("Gallery", "Shapes"), "error E0004: btrc.toml:3: no package 'Shapes' comes with btrc"),
                ('[dependencies]\nShapes = { path = "../Shapes" }\n', f"error E0004: btrc.toml: {FORM}"),
                ('[package]\nname = "Gallery"\npath = "../Shapes"\n', "btrc.toml:3:1: error E0144: 'package.path' isn't one "
                 "of its keys, which are name, stdlib, prelude, native"),
                ('[package]\nname = "Gallery"\nprelude = 1\n',
                 "btrc.toml:3:1: error E0144: 'package.prelude' has to be true or false"),
                ('[package]\nname = "Gallery"\n\n[dependencies]\nShapes = { path = 3 }\n',
                 "btrc.toml:5:1: error E0144: 'dependencies.Shapes.path' has to be a text"),
                (manifest("Gallery.class"),
                 "error E0004: btrc.toml:2: a package is named with names of the language, and 'class' isn't one"),
                (manifest("Gallery."), "btrc.toml:2:1: error E0144: 'Gallery.' in 'package.name' isn't the name of a package"),
                (manifest("Gallery.Rooms(i32 a)"), "btrc.toml:2:1: error E0144: 'Gallery.Rooms(i32 a)' in 'package.name' isn't "
                 "the name of a package"),
                ('[package]\nname = "Gallery"\nstdlib = [1]\n', "btrc.toml:3:1: error E0144: 'package.stdlib' has to be a text"),
                ('[package]\nname = "Gallery"\nnative = 1\n',
                 "btrc.toml:3:1: error E0144: 'package.native' has to be true or false"),
                ('[package]\nname = "Gallery"\n[dependencies.Shapes]\npath = "../Shapes"\nbranch = "1"\n', "btrc.toml:5:1: "
                 "error E0144: 'dependencies.Shapes.branch' isn't one of its keys, which are path, git, version")):
            workspace.write("btrc.toml", declared)
            self.assertEqual(workspace.build().diagnostics, [expected])
        workspace.write(OLD, "")
        obsolete = f"{OLD}: error E0004: delete this file: {FORM}"
        self.assertEqual(workspace.build().diagnostics, [expected, obsolete])
        workspace.write("btrc.toml", USES_SHAPES)
        self.assertEqual(workspace.build().diagnostics, [obsolete])
        (workspace.package / OLD).unlink()
        workspace.main("Console.print(area(Box(2)));", before=MAIN)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["4"])

    def test_two_modules_of_one_name_are_reported(self):
        # The package `Gallery` has a module `Gallery.Rooms.Walls`, and so has the package `Gallery.Rooms`.
        workspace = self.workspace("Gallery")
        workspace.main("Console.print(true);")
        workspace.write("btrc.toml", manifest("Gallery", folders={"Gallery.Rooms": "../Rooms"}))
        (workspace.package / "Rooms").mkdir()
        workspace.write("Rooms/Walls.btrc", "public i64 wall() {\n\treturn 5;\n}\n")
        workspace.add("Rooms", manifest("Gallery.Rooms"), Walls="public i64 wall() {\n\treturn 6;\n}\n")
        self.assertEqual(workspace.build().diagnostics,
                         ["error E0004: two modules are named 'Gallery.Rooms.Walls': ../Rooms/Walls.btrc and "
                          "Rooms/Walls.btrc"])


if __name__ == "__main__":
    unittest.main()
