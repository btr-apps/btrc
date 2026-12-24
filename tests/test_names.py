"""Names: what a name is, and the names that C can't use as they are.

The C target joins a package, a module and a name with `__`, and the names that it makes itself
end with `__`. So a name of a program has no `__` and doesn't end with `_`, and then no two names
are the same in C.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import unittest

from test_language import Case
from manifests import manifest

ONE = "public i64 one() {\n\treturn 1;\n}\n"
JOINED = "error E0001: a name can't contain `__` or end with `_`"


class Names(Case):
    def test_a_name_has_the_letters_of_ascii(self):
        self.prints(["7"], "i64 _count9 = 3;", "i64 Count = 4;", "Console.print(_count9 + Count);")
        self.reports("Program.btrc:4:8: error E0001: nothing here starts with 'ö'", "i64 größe = 3;", "Console.print(größe);")
        self.reports("Program.btrc:4:6: error E0001: nothing here starts with 'ü'", "i64 über = 3;", "Console.print(über);")
        # A comment can have any letter.
        self.prints(["true"], "Console.print(true); // größe über")

    def test_two_names_are_never_the_same_name_in_c(self):
        # `Geo_` and `one` would be joined as `Geo` and `_one` are.
        self.prints(["1"], "Console.print(_one());", before="import Hello.Geo;\n\n", Geo=ONE.replace("one", "_one"))
        for line, column in (("i32 a__b = 1;", 6), ("i32 a_ = 1;", 6), ("i32 _ = 1;", 6), ("i32 __ = 1;", 6),
                             ("i32 a___ = 1;", 6), ("Console.print(true); // a_ b__c", None)):
            if column is None:
                self.prints(["true"], line)
            else:
                self.reports(f"Program.btrc:4:{column}: {JOINED}", line)
        # A name in a string or a comment is no name, and each name is reported once.
        result = self.program(('Console.print(true); // a__b "c_"', "i32 a__b__c_ = 1;", "i32 d_ = a__b__c_;"), "", "Hello",
                              {}).build()
        self.assertEqual(result.diagnostics, [f"Program.btrc:{where}: {JOINED}" for where in ("3:6", "4:6", "4:11")])

    def test_a_method_can_have_the_name_of_a_function_that_the_target_makes(self):
        for name in ("new", "retain", "release", "store", "destroy", "set"):
            workspace = self.prints(["3"], f"Console.print(Note().{name}());", before=(
                f"class Note {{\n\tpublic i64 pitch = 3;\n\n\tpublic i64 {name}() {{\n\t\treturn self.pitch;\n\t}}\n\n"
                "\t~Note() {\n\t}\n}\n\n"))
            # The target's own names end with `__`, which no name of a program does.
            program = workspace.c("Hello.Program")
            self.assertIn(f"int64_t Hello__Program__Note__{name}__direct__(void *self__) {{\n", program)
            self.assertIn("void Hello__Program__Note__release__(Hello__Program__Note *object) {\n", program)

    def test_a_field_can_have_a_name_that_c_reserves(self):
        for name in ("int", "EOF", "NULL", "_Atomic"):
            workspace = self.prints(["9", "5"], "Note note = Note();", f"Console.print(note.{name} + note.twice());",
                                    f"note.{name} = 4;", f"note.{name} += 1;", f"Console.print(note.{name});", before=(
                                        f"class Note {{\n\tpublic i64 {name} = 3;\n\n\tpublic i64 twice() {{\n"
                                        f"\t\treturn self.{name} * 2;\n\t}}\n}}\n\n"))
            self.assertIn(f"\tint64_t {name}__;\n", workspace.c("Hello.Program"))
        # A field that is an object is retained and released under the same name.
        self.prints(["3", "true"], "Pair pair = Pair(Note());", "Console.print(pair.int.pitch);", "pair.NULL = pair.int;",
                    "Console.print(pair.NULL != null);", before=(
                        "class Note {\n\tpublic i64 pitch = 3;\n}\n\nclass Pair {\n\tpublic Note int;\n\tpublic Note? NULL = null;\n\n"
                        "\tpublic Pair(Note first) {\n\t\tself.int = first;\n\t}\n}\n\n"))

    def test_a_name_can_be_a_macro_of_the_windows_headers(self):
        for name in ("near", "far", "pascal", "cdecl", "small", "hyper", "min", "environ", "s_addr", "lstrlen"):
            workspace = self.program(("Note note = Note(1);", f"i64 {name} = note.{name};", f"Function<i64()> held = () => {name} + 1;",
                                      f"Console.print(held() + note.sum({name}));"), (
                f"class Note {{\n\tpublic i64 {name};\n\n\tpublic Note(i64 {name}) {{\n\t\tself.{name} = {name};\n\t}}\n\n"
                f"\tpublic i64 sum(i64 {name}) {{\n\t\treturn self.{name} + {name};\n\t}}\n}}\n\n"), "Hello", {})
            workspace.target = "windows"
            self.assertEqual(workspace.build().diagnostics, [])
            program = workspace.c("Hello.Program")
            self.assertIn(f"\tint64_t {name}__;\n", program)
            self.assertNotRegex(program, rf"\b{name}\b")

    def test_a_module_cant_declare_the_name_of_a_module_inside_it(self):
        workspace = self.workspace()
        (workspace.package / "Program").mkdir()
        workspace.write("Program/Note.btrc", "public i64 middle() {\n\treturn 61;\n}\n")
        workspace.main("Console.print(Note.middle() + middle());", before=(
            "import Hello.Program.Note;\n\nclass Note {\n\tpublic static i64 middle() {\n\t\treturn 60;\n\t}\n}\n\n"))
        self.assertEqual(workspace.build().diagnostics, [
            "Program.btrc:3:7: error E0111: 'Note' is already declared: Hello.Program.Note is a module"])
        # Any other name is fine, and so is the same name in another module.
        workspace.main("Console.print(Tone.middle() + middle());", before=(
            "import Hello.Program.Note;\n\nclass Tone {\n\tpublic static i64 middle() {\n\t\treturn 60;\n\t}\n}\n\n"))
        workspace.write("Geo.btrc", "class Note {\n}\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["121"])

    def test_a_file_whose_name_is_no_name_is_no_module(self):
        one = "a module is named with names of the language, and '{}' isn't one"
        for file, part in (("Bad-Name.btrc", "Bad-Name"), ("My Folder/One.btrc", "My Folder"), ("class.btrc", "class"),
                           ("2nd.btrc", "2nd"), ("Geo__x.btrc", "Geo__x"), ("Geo_.btrc", "Geo_"), ("Größe.btrc", "Größe")):
            workspace = self.workspace()
            (workspace.package / file).parent.mkdir(exist_ok=True)
            workspace.write(file, ONE)
            result = workspace.build()
            self.assertEqual(result.diagnostics, [f"{file}: error E0004: {one.format(part)}"])
            self.assertEqual([step for step in result.ran() if "parse" in step and "Hello.Program" not in step
                              and "Hello.Geometry" not in step], [])  # the file is never read
        for name in ("class", "He__llo", "Hello_", "Hello.class"):
            workspace = self.workspace()
            workspace.write("btrc.toml", manifest(name))
            wrong = name.rpartition(".")[2]
            self.assertEqual(workspace.build().diagnostics, [
                f"error E0004: btrc.toml:2: a package is named with names of the language, and '{wrong}' isn't one"])


if __name__ == "__main__":
    unittest.main()
