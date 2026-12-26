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
            "\tfor (i64 i = 0; i < xs.length; i += 1) {\n"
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
            "Console.print(names.length);",
            "Console.print(names.get(0));",
            "Console.print(names.get(1));",
            "Vector<i64> numbers = [1, 2, 3];",
            "Console.print(total(numbers));",
            "Console.print(empty().length);",
            "Console.print(total([10, 20]));",
            "var widened = [i32(1), i64(2)];",
            "Console.print(total(widened));",
            "Vector<i64?> maybe = [1, null];",
            "Console.print(maybe.get(0) != null);",
            "Console.print(maybe.get(1) != null);",
            "Vector<Vector<i64>> grid = [[1, 2], [3, 4]];",
            "Console.print(total(grid.get(0)) + total(grid.get(1)));",
            "Vector<i64>? optional = [1, 2, 3];",
            "Console.print(optional.length);",
            "numbers = [100, 200];",
            "Console.print(numbers.length);",
            before=before, corpus="Gallery")

    def test_a_list_in_a_call_takes_the_type_of_its_items_from_an_interface(self):
        self.prints(["3", "0"], "Console.print(sum([1, 2]));", "Console.print(sum([]));",
                    before="""i32 sum(IIterable<i32> items) {
    i32 all = 0;
    for each in items { all += each; }
    return all;
}
""", corpus="Gallery")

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
        self.reports("Program.btrc:2:11: error E0104: can't infer which type this is: write out its type, such as "
                     "Vector<i64>, or a number's, such as i64(1)",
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
                     "declares it: Library.Core does", "var xs = [i64(1)];")

    def test_for_in_iterates_vectors_custom_iterables_and_generics(self):
        before = (
            "class Range implements IIterable<i64> {\n"
            "\tpublic i64 start;\n"
            "\tpublic i64 count;\n\n"
            "\tpublic Range(i64 start, i64 count) {\n"
            "\t\tself.start = start;\n"
            "\t\tself.count = count;\n"
            "\t}\n\n"
            "\tpublic i64 length { get => self.count; }\n\n"
            "\tpublic i64 get(i64 index) {\n"
            "\t\treturn self.start + index;\n"
            "\t}\n"
            "}\n\n"
            "i64 countAll<T>(IIterable<T> items) {\n"
            "\ti64 seen = 0;\n"
            "\tfor item in items {\n"
            "\t\tseen += 1;\n"
            "\t}\n"
            "\treturn seen;\n"
            "}\n\n"
        )
        # Iterates over Vector<T>, inline literals, empty vectors, custom IIterable<T>, nested loops,
        # generic functions, and keeps its internal variables (`source`, `index`) hygienic.
        self.prints(
            ["kick", "snare", "60", "13", "0", "3", "2", "99", "88"],
            "i64 source = 99;",
            "i64 index = 88;",
            'for name in ["kick", "snare"] {',
            "\tConsole.print(name);",
            "}",
            "i64 total = 0;",
            "for n in [i64(10), 20, 30] {",
            "\ttotal += n;",
            "}",
            "Console.print(total);",
            "i64 rangeSum = 0;",
            "for n in Range(3, 4) {",
            "\tif (n == 5) {",
            "\t\tcontinue;",
            "\t}",
            "\trangeSum += n;",
            "}",
            "Console.print(rangeSum);",
            "Vector<i64> none = [];",
            "i64 emptyCount = 0;",
            "for x in none {",
            "\temptyCount += 1;",
            "}",
            "Console.print(emptyCount);",
            "Console.print(countAll([i64(1), 2, 3]));",
            "i64 nested = 0;",
            "for row in [[i64(1)], [i64(2), 3]] {",
            "\tfor cell in row {",
            "\t\tif (cell == 3) {",
            "\t\t\tbreak;",
            "\t\t}",
            "\t\tnested += 1;",
            "\t}",
            "}",
            "Console.print(nested);",
            "Console.print(source);",
            "Console.print(index);",
            before=before, corpus="Gallery")

    def test_for_in_releases_objects_on_continue_break_and_return(self):
        before = NOTE + (
            "i64 findPitch(Vector<Note> notes, i64 wanted) {\n"
            "\tfor note in notes {\n"
            "\t\tif (note.pitch == wanted) {\n"
            "\t\t\treturn note.pitch;\n"
            "\t\t}\n"
            "\t}\n"
            "\treturn 0;\n"
            "}\n\n"
        )
        self.prints(
            ["2", "10", "-1", "-2", "-3"],
            "var notes = [Note(1), Note(2), Note(3)];",
            "Console.print(findPitch(notes, 2));",
            "Console.print(i64(10));",
            before=before, corpus="Gallery")

    def test_for_in_errors_and_narrowing_are_reported(self):
        # Non-iterable value, optional iterable, missing prelude, and narrowing inside loop body.
        self.reports("Program.btrc:3:11: error E0103: expected IIterable<T>, found i64",
                     "i64 n = 5;", "for x in n {", "\tConsole.print(x);", "}", before="", corpus="Gallery")
        self.reports("Program.btrc:3:11: error E0119: this may have no value: check it with `!= null` first",
                     "Vector<i64>? xs = null;", "for x in xs {", "\tConsole.print(x);", "}", before="",
                     corpus="Gallery")
        self.reports("Program.btrc:5:2: error E0133: 'IIterable' is needed here, and no prelude of this package "
                     "declares it: Library.Core does", "i64 n = 5;", "for x in n {", "}")
        self.reports("Program.btrc:5:18: error E0119: this may have no value: check it with `!= null` first",
                     "i64? a = 5;", "if (a != null) {", "\tfor x in [i64(1), 2] {", "\t\tConsole.print(a);",
                     "\t\ta = null;", "\t}", "}", before="", corpus="Gallery")

    def test_map_literals_and_for_in_map_work_with_inference_and_objects(self):
        before = NOTE + (
            "i64 findByName(Map<string, Note> items) {\n"
            "\tfor name, note in items {\n"
            "\t\tif (note.pitch == 2) {\n"
            "\t\t\treturn note.pitch;\n"
            "\t\t}\n"
            "\t}\n"
            "\treturn 0;\n"
            "}\n\n"
        )
        self.prints(
            ["2", "kick: 3", "snare: 1", "0", "3", "size=1", "2", "b: 1", "10", "-1", "-1", "-2", "-3"],
            'Map<string, i64> plays = {"kick": 3, "snare": 1};',
            "Console.print(plays.length);",
            "for name, count in plays {",
            '\tConsole.print(f"{name}: {count}");',
            "}",
            "Map<string, i64> empty = {};",
            "Console.print(empty.length);",
            'var widened = {"a": i32(1), "b": i64(2)};',
            "i64 total = 0;",
            "for key, value in widened {",
            "\ttotal += value;",
            "}",
            "Console.print(total);",
            # A map literal inside an f-string's braces nests braces properly.
            'Console.print(f"size={ {"x": i64(1)}.length }");',
            # Reference-counted values and short-circuiting release cleanly.
            'var notes = {"one": Note(1), "two": Note(2), "three": Note(3)};',
            "Console.print(findByName(notes));",
            "bool flag = false;",
            'var chosen = flag ? {"a": Note(9)} : {"b": Note(1)};',
            "for label, note in chosen {",
            '\tConsole.print(f"{label}: {note.pitch}");',
            "}",
            "Console.print(i64(10));",
            before=before, corpus="Gallery")

    def test_a_loop_over_anything_that_gives_pairs(self):
        self.prints(["n0 0", "n2 4", "3", "3", "11", "12", "13", "one 1", "two 2", "1", "2", "c"],
                    "Squares squares = Squares();",
                    "for name, square in squares {", "\tif (square == 1) { continue; }",
                    '\tConsole.print(f"{name} {square}");', "}", "Console.print(squares.made);",
                    'Vector<(string, i64)> pairs = [("a", 1), ("b", 2), ("c", 3)];', "i64 total = 0;",
                    'for key, value in pairs { total += value; if (key == "b") { break; } }', "Console.print(total);",
                    "for key, value in pairs { value += 10; Console.print(value); }", "Function<void()> later = () => {};",
                    "for key, value in pairs { later = () => { Console.print(key); }; }", "showBoxes();", "later();",
                    before="class Squares implements IIterable<(string, i64)> {\n\tpublic i64 made = 0;\n"
                           "\tpublic Squares() {}\n\tpublic i64 length { get => 3; }\n"
                           "\tpublic (string, i64) get(i64 index) {\n"
                           "\t\tself.made += 1;\n\t\treturn (f\"n{index}\", index * index);\n\t}\n"
                           "}\nclass Box {\n\tpublic i64 size;\n\tpublic Box(i64 size) { self.size = size; }\n"
                           "\tpublic ~Box() { Console.print(self.size); }\n}\n"
                           "void showBoxes() {\n"
                           '\tVector<(Box, string)> boxes = [(Box(1), "one"), (Box(2), "two")];\n'
                           '\tfor box, name in boxes { Console.print(f"{name} {box.size}"); }\n}', corpus="Gallery")
        # The error is the same with an empty store, with a full one, and when another function has used a map before.
        lines = "Vector<(i64, i64, i64)> list = [];", "for a, b in list { }"
        workspace = self.program(lines, "", "Gallery", {})
        for before in ("", "", "i64 sum(Map<string, i64> all) { i64 n = 0; for k, v in all { n += v; } return n; }"):
            workspace.main(*lines, before=before)
            self.assertEqual([each.partition(": error ")[2] for each in workspace.build().diagnostics],
                             ["E0103: expected Map<K, V>, found Vector<(i64, i64, i64)>"])

    def test_map_literal_and_map_loop_errors_are_reported(self):
        self.reports("Program.btrc:2:10: error E0104: can't infer which type this is",
                     "var m = {};", before="", corpus="Gallery")
        for literal, all_of_it, number in (('{"a": 1}', "Map<string, i64>", "i64(1)"),
                                           ('{"a": -0.5}', "Map<string, f64>", "f64(-0.5)"),
                                           ('{"a": [1, 2]}', "Map<string, Vector<i64>>", "i64(1)")):
            self.reports("Program.btrc:2:10: error E0104: can't infer which type this is: write out its type, such as "
                         f"{all_of_it}, or a number's, such as {number}", f"var m = {literal};", before="",
                         corpus="Gallery")
        self.prints(["3", "3"], 'Map<string, i64> all = {"a": 3};', 'var one = {"a": i64(3)};',
                    'Console.print(all["a"] || 0);', 'Console.print(one["a"] || 0);', before="", corpus="Gallery")
        self.reports("Program.btrc:2:10: error E0106: no '{' takes (string, string, i64, bool)",
                     'var m = {"a": i64(1), "b": true};', before="", corpus="Gallery")
        self.reports("Program.btrc:2:15: error E0001: expected ':', found '1'",
                     'var m = {"a" 1};', before="", corpus="Gallery")
        self.reports("Program.btrc:2:23: error E0001: expected an expression, found ','",
                     'var m = {"a": i64(1),, };', before="", corpus="Gallery")
        self.reports("Program.btrc:3:14: error E0103: expected Map<K, V>, found i64",
                     "i64 n = 5;", "for k, v in n {", "}", before="", corpus="Gallery")
        self.reports("Program.btrc:3:14: error E0119: this may have no value: check it with `!= null` first",
                     "Map<string, i64>? m = null;", "for k, v in m {", "}", before="", corpus="Gallery")
        self.reports("Program.btrc:4:10: error E0133: 'Map' is needed here, and no prelude of this package "
                     "declares it: Library.Core does", "var m = {i64(1): i64(2)};")
        self.reports("Program.btrc:5:2: error E0133: 'Map' is needed here, and no prelude of this package "
                     "declares it: Library.Core does", "i64 n = 5;", "for k, v in n {", "}")


if __name__ == "__main__":
    unittest.main()
