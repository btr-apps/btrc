"""Collection literals and loops over collections: Vector literals, Map literals and for ... in.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import unittest

from test_language import Case

NOTE = (
    "class Note {\n"
    "\tpublic i64 pitch;\n\n"
    "\tpublic Note(i64 pitch) {\n"
    "\t\tself.pitch = pitch;\n"
    "\t}\n\n"
    "\t~Note() {\n"
    "\t\tConsole.print(0 - self.pitch);\n"
    "\t}\n"
    "}\n\n"
)


class Collections(Case):
    def test_vector_literals_build_vectors_and_infer_types(self):
        before = (
            "i64 total(Vector<i64> xs) {\n"
            "\ti64 sum = 0;\n"
            "\tfor (i64 i = 0; i < xs.length(); i += 1) {\n"
            "\t\tsum += xs.get(i);\n"
            "\t}\n"
            "\treturn sum;\n"
            "}\n\n"
            "Vector<i64> empty() {\n"
            "\treturn [];\n"
            "}\n\n"
        )
        self.prints(
            ["2", "kick", "snare", "6", "0", "30", "3", "true", "false", "10", "3", "2"],
            'var names = ["kick", "snare"];',
            "Console.print(names.length());",
            "Console.print(names.get(0));",
            "Console.print(names.get(1));",
            "Vector<i64> numbers = [1, 2, 3];",
            "Console.print(total(numbers));",
            "Console.print(empty().length());",
            "Console.print(total([10, 20]));",
            "var widened = [i32(1), i64(2)];",
            "Console.print(total(widened));",
            "Vector<i64?> maybe = [1, null];",
            "Console.print(maybe.get(0) != null);",
            "Console.print(maybe.get(1) != null);",
            "Vector<Vector<i64>> grid = [[1, 2], [3, 4]];",
            "Console.print(total(grid.get(0)) + total(grid.get(1)));",
            "Vector<i64>? optional = [1, 2, 3];",
            "Console.print(optional?.length() || 0);",
            "numbers = [100, 200];",
            "Console.print(numbers.length());",
            before=before, corpus="Gallery")

    def test_vector_literals_stay_expressions_under_short_circuit_and_release_objects(self):
        # Short-circuiting evaluates only the chosen branch, and reference-counted items are released cleanly.
        self.prints(
            ["1", "2", "-2", "10", "-1"],
            "bool flag = false;",
            "var chosen = flag ? [Note(9)] : [Note(1)];",
            "Console.print(chosen.get(0).pitch);",
            "Console.print([Note(2)].get(0).pitch);",
            "Console.print(i64(10));",
            before=NOTE, corpus="Gallery")

    def test_vector_literal_errors_are_reported(self):
        # Empty or untyped literals with no expected type report E0104.
        self.reports("Program.btrc:2:11: error E0104: can't infer which type this is",
                     "var xs = [];", before="", corpus="Gallery")
        self.reports("Program.btrc:2:11: error E0104: can't infer which type this is",
                     "var xs = [1, 2];", before="", corpus="Gallery")
        # Mixed incompatible element types report E0106 / E0103.
        self.reports("Program.btrc:2:11: error E0106: no '[' takes (string, a number)",
                     'var xs = ["a", 1];', before="", corpus="Gallery")
        self.reports("Program.btrc:2:19: error E0106: no '[' takes (a number, bool)",
                     "Vector<i64> xs = [1, true];", before="", corpus="Gallery")
        self.reports("Program.btrc:2:10: error E0103: expected i64, found Vector<T>",
                     "i64 x = [1, 2];", before="", corpus="Gallery")
        # A package with no prelude reports E0133.
        self.reports("Program.btrc:4:11: error E0133: 'Vector' is needed here, and no prelude of this package "
                     "declares it", "var xs = [i64(1)];")


if __name__ == "__main__":
    unittest.main()
