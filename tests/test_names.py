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


class Names(Case):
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
        for name in ("class", "He__llo", "Hello_"):
            workspace = self.workspace()
            workspace.write("btrc.toml", manifest(name))
            self.assertEqual(workspace.build().diagnostics, [
                f"error E0004: btrc.toml:2: a package is named with names of the language, and '{name}' isn't one"])


if __name__ == "__main__":
    unittest.main()
