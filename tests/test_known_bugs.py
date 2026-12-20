"""Known bugs. Each test is the smallest program that shows one, and says what should happen.

Every test is marked expectedFailure, so the tests pass while the bug is there and fail the day it
is fixed. The fix moves the test to test_language.py, test_build.py or a file next to them, without
the mark. The comment on each mark is what happens today.
"""

import unittest

from test_build import Workspace
from test_language import Case


class KnownBugs(Case):
    @unittest.expectedFailure  # E0900: the linker finds Hello__Geo___one twice
    def test_two_functions_never_get_the_same_name_in_c(self):
        self.prints(["1", "2"], "Console.print(_one());", "Console.print(one());",
                    before="import Hello.Geo;\nimport Hello.Geo_;\n\n",
                    Geo="public i32 _one() {\n\treturn 1;\n}\n", Geo_="public i32 one() {\n\treturn 2;\n}\n")

    @unittest.expectedFailure  # E0900: the C compiler finds Hello__Program__Note__retain twice
    def test_a_method_can_have_the_name_of_a_function_that_the_target_makes(self):
        for name in ("new", "retain", "release", "store", "destroy"):
            self.prints(["3"], f"Console.print(Note().{name}());", before=(
                f"class Note {{\n\tpublic i64 pitch = 3;\n\n\tpublic i64 {name}() {{\n\t\treturn self.pitch;\n\t}}\n\n"
                "\t~Note() {\n\t}\n}\n\n"))

    @unittest.expectedFailure  # E0900: the C compiler rejects a struct with a member named `int`
    def test_a_field_can_have_a_name_that_c_reserves(self):
        for name in ("int", "EOF", "NULL", "_Atomic"):
            self.prints(["9"], "Note note = Note();", f"Console.print(note.{name} + note.twice());", before=(
                f"class Note {{\n\tpublic i64 {name} = 3;\n\n\tpublic i64 twice() {{\n\t\treturn self.{name} * 2;\n"
                "\t}\n}\n\n"))

    @unittest.expectedFailure  # E0900: the linker finds Hello__Program__Note__middle twice
    def test_a_module_cant_declare_the_name_of_a_module_inside_it(self):
        workspace = self.workspace()
        (workspace.package / "Program").mkdir()
        workspace.write("Program/Note.btrc", "public i64 middle() {\n\treturn 61;\n}\n")
        workspace.main("Console.print(Note.middle() + middle());", before=(
            "import Hello.Program.Note;\n\nclass Note {\n\tpublic static i64 middle() {\n\t\treturn 60;\n\t}\n}\n\n"))
        self.assertEqual(workspace.build().diagnostics, [
            "Program.btrc:3:7: error E0111: 'Note' is already declared: Hello.Program.Note is a module"])

    @unittest.expectedFailure  # E0900: the C compiler rejects `Hello__Bad-Name__one`
    def test_a_file_whose_name_is_no_name_is_reported(self):
        one = "a module is named with names of the language, and '{}' isn't one"
        for file, part in (("Bad-Name.btrc", "Bad-Name"), ("My Folder/One.btrc", "My Folder"), ("class.btrc", "class"),
                           ("2nd.btrc", "2nd"), ("Geo__x.btrc", "Geo__x"), ("Geo_.btrc", "Geo_")):
            workspace = self.workspace()
            (workspace.package / file).parent.mkdir(exist_ok=True)
            workspace.write(file, "public i64 one() {\n\treturn 1;\n}\n")
            self.assertEqual(workspace.build().diagnostics, [f"{file}: error E0004: {one.format(part)}"])
        for name in ("class", "He__llo", "Hello_"):
            workspace = self.workspace()
            workspace.write("package.btrd", f"package {name};\n")
            self.assertEqual(workspace.build().diagnostics, [
                f"error E0004: package.btrd:1: a package is named with names of the language, and '{name}' isn't one"])

    @unittest.expectedFailure  # `größe` is a name today, and `über` isn't
    def test_a_name_has_the_letters_of_ascii(self):
        self.reports("Program.btrc:4:8: error E0001: nothing here starts with 'ö'", "i64 größe = 3;", "Console.print(größe);")
        self.reports("Program.btrc:4:6: error E0001: nothing here starts with 'ü'", "i64 über = 3;", "Console.print(über);")

    @unittest.expectedFailure  # every declaration is checked again, and every module compiled
    def test_a_comment_edit_in_the_language_checks_nothing_again(self):
        workspace = Workspace(self)
        language = workspace.own_language() / "btrc.btrd"
        workspace.build()
        language.write_text(language.read_text().replace("/// Negation.", "/// Negation of a number."))
        self.assertEqual([step for step in workspace.build().ran() if step.startswith("check ")], [])


if __name__ == "__main__":
    unittest.main()
