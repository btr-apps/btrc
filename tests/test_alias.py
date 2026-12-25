"""`alias Name = Type;`: another name for a type, which is the same type everywhere."""

import unittest

from test_language import Case

KINDS = """//! Types and other names for them.

const i64 SIZE = 4;
public enum Color { Red, Green }
public class Pair<T> {
\tpublic T first;
\tpublic T second;

\tpublic Pair(T first, T second) {
\t\tself.first = first;
\t\tself.second = second;
\t}
}
public class Base {
\tpublic i64 n;

\tpublic Base(i64 n) {
\t\tself.n = n;
\t}
}
public alias Shade = Color;
public alias Row = f32[SIZE];
public alias Work = Function<i64(i64)>;
public alias Whole = Pair<i64>;
public alias Wholes = Vector<Whole>;
public alias Root = Base;
"""
BEFORE = """import Gallery.Kinds;

class Leaf extends Root {
\tpublic Leaf(i64 n) {
\t\tsuper(n);
\t}
}

i64 run(Work work, i64 n) {
\treturn work(n);
}

"""


class Aliases(Case):
    def test_an_alias_is_the_type_that_it_stands_for(self):
        workspace = self.workspace("Gallery")
        workspace.write("Kinds.btrc", KINDS)
        workspace.main(
            "Shade shade = Color.Green;", "Console.print(shade == Shade.Green);",
            "Row row = [1.0, 2.0, 3.0, 4.0];", "Console.print(row[2]);",
            "Console.print(run((n) => n + 1, 4));",
            "Wholes pairs = [Whole(1, 2), Pair(3, 4)];", "Console.print(pairs[0].second + pairs[1].first);",
            "Vector<Pair<i64>> same = pairs;", "Console.print(same.length);",
            "Root root = Leaf(5);", "Console.print(root.n + Root(6).n);",
            "Console.print(Whole.name);", before=BEFORE)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["true", "3", "5", "5", "2", "11", "Pair<i64>"])
        # Another type for a name reaches the module that uses the name.
        workspace.write("Kinds.btrc", KINDS.replace("Whole = Pair<i64>", "Whole = Pair<f64>"))
        self.assertEqual(workspace.build().diagnostics, [
            "Program.btrc:21:27: error E0103: expected Vector<Pair<i64>>, found Vector<Pair<f64>>"])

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

    def test_alias_is_still_a_name(self):
        workspace = self.workspace("Gallery")
        workspace.main("i64 alias = 3;", "Console.print(alias);")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["3"])


if __name__ == "__main__":
    unittest.main()
