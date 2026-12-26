"""`alias Name = Type;`: another name for a type, which is the same type everywhere."""

import unittest

from test_language import Case


class Aliases(Case):
    def test_an_alias_needs_a_type_and_is_no_value(self):
        workspace = self.workspace("Gallery")
        workspace.write("Kinds.btrc", "import Gallery.Program;\n\npublic alias Far = Vector<Near>;\n")
        for declared, body, expected in (
                ("alias Missing = Nowhere;", "", "3:17: error E0102: unknown type 'Nowhere'"),
                ("alias Self = Self;", "", "3:14: error E0102: 'Self' stands for itself"),
                ("public alias Near = Vector<Far>;", "", "3:28: error E0102: 'Far' stands for itself"),
                ("alias Open = Vector;", "", "3:14: error E0102: 'Vector' takes 1 type argument, not 0"),
                ("alias Twice = i64;", "var value = Twice;", "6:14: error E0101: 'Twice' is a type, not a variable"),
                ("alias Twice = i64;\nalias Twice = f32;", "",
                 "4:7: error E0111: 'Twice' is already declared in Gallery.Program")):
            with self.subTest(declared=declared):
                workspace.main(body, before=f"import Gallery.Kinds;\n\n{declared}\n\n")
                self.assertIn(f"Program.btrc:{expected}", workspace.build().diagnostics)


if __name__ == "__main__":
    unittest.main()
