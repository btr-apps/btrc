"""Optionals, end to end: programs that build and what they print, and the error a wrong program
gets. test_language.py has the rest of the language.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import unittest

from test_language import COUNTERS, Case


class Optionals(Case):
    """A `T?` is a T or no value. Every other type always has a value."""

    PICKS = ("public i64? pick(bool yes) {\n\tif (yes) {\n\t\treturn 4;\n\t}\n\treturn null;\n}\n\n"
             "public bool has(i64? value) {\n\treturn value != null;\n}\n\n"
             "public class Holder {\n\tpublic i64? count = 3;\n}\n")
    SLOT = "class Slot {\n\tpublic Counter? item = null;\n}\n\nbool full(Counter? item) {\n\treturn item != null;\n}\n\n"

    def test_an_optional_has_a_value_or_none(self):
        workspace = self.prints(["true", "false", "true", "false", "true"], "i64? lhs = 5;", "i64? rhs = null;",
                                "Console.print(lhs != null);", "Console.print(rhs != null);", "Console.print(rhs == null);",
                                "lhs = null;", "rhs = 7;", "Console.print(lhs != null);", "Console.print(rhs != null);")
        # In C it is the value and whether it is there. A file declares that struct once.
        c = workspace.c("Hello.Program")
        self.assertEqual(c.count("typedef struct Optional__1__i64__0 Optional__1__i64__0;\n"), 1)
        self.assertEqual(c.count("struct Optional__1__i64__0 {\n\tint64_t value;\n\tbool present;\n};\n"), 1)
        self.assertIn("\tOptional__1__i64__0 lhs = (Optional__1__i64__0){ .value = 5, .present = true };\n"
                      "\tOptional__1__i64__0 rhs = (Optional__1__i64__0){ .present = false };\n", c)

    def test_a_value_is_an_optional_where_one_is_expected(self):
        # An i32 is an i64? as well: it widens first. Each module that names the type declares its struct.
        workspace = self.prints(["true", "true", "false", "true", "false", "true"], "i32 small = 3;", "i64? wide = small;",
                                "Console.print(wide != null);", "Console.print(pick(true) != null);",
                                "Console.print(pick(false) != null);", "Console.print(has(small));",
                                "Console.print(has(null));", "Holder holder = Holder();",
                                "Console.print(holder.count != null);", before="import Hello.Picks;\n\n", Picks=self.PICKS)
        self.assertIn("Hello__Picks__has((Optional__1__i64__0){ .value = (int64_t)small, .present = true })",
                      workspace.c("Hello.Program"))
        for module in ("Hello.Program", "Hello.Picks"):
            self.assertEqual(workspace.c(module).count("struct Optional__1__i64__0 {"), 1)

    def test_an_optional_object_is_the_reference_or_none(self):
        # `rhs` keeps the first counter after `lhs` drops it, until `rhs` gets the second one.
        workspace = self.prints(["false", "true", "1", "7", "5"], "Counter? lhs = Counter(1);", "Counter? rhs = null;",
                                "Console.print(rhs != null);", "rhs = lhs;", "lhs = null;", "Console.print(rhs != null);",
                                "Counter plain = Counter(5);", "rhs = plain;", "i32 seven = 7;", "Console.print(seven);",
                                before=COUNTERS, corpus="Objects")
        c = workspace.c("Objects.Program")
        self.assertIn("\tObjects__Counters__Counter * rhs = NULL;\n", c)
        self.assertIn("\tObjects__Counters__Counter__store__(&lhs, NULL);\n", c)
        self.assertNotIn("Optional", c)

    PICK = "i64? pick(bool some) {\n\tif (some) {\n\t\treturn 5;\n\t}\n\treturn null;\n}\n\n"
    NODES = ("class Node {\n\tpublic i64 value = 0;\n\tpublic Node? next = null;\n\n\tpublic Node(i64 value) {\n"
             "\t\tself.value = value;\n\t}\n}\n\ni64 valueOf(Node? node) {\n\tif (node == null) {\n\t\treturn -1;\n\t}\n"
             "\treturn node.value;\n}\n\n")
    CALLS = ("class Node {\n\tpublic i64 value = 0;\n\tpublic Node? next = null;\n\n\tpublic Node(i64 value) {\n"
             "\t\tself.value = value;\n\t}\n\n\t~Node() {\n\t\tConsole.print(-self.value);\n\t}\n\n"
             "\tpublic i64 twice() {\n\t\treturn self.value * 2;\n\t}\n\n"
             "\tpublic void show() {\n\t\tConsole.print(self.value);\n\t}\n\n"
             "\tpublic void add(i64 more) {\n\t\tself.value += more;\n\t}\n\n"
             "\tpublic Node? following() {\n\t\treturn self.next;\n\t}\n\n"
             "\tpublic Node made() {\n\t\treturn Node(self.value + 1);\n\t}\n}\n\n"
             "Node? find(bool some) {\n\tif (some) {\n\t\treturn Node(7);\n\t}\n\treturn null;\n}\n\n"
             "i64 loud() {\n\tConsole.print(i64(100));\n\treturn 1;\n}\n\n")  # the first line of `main` is line 47
    UNCHECKED = "error E0119: this may have no value: check it with `!= null` first"
    MAY_NOT_HAPPEN = "error E0121: this may have no value: call the method with `?.`"

    def test_a_test_narrows_a_variable(self):
        # Where `lhs != null` is true, `lhs` is an i64: in the block of an `if`, to the right of `&&`, and in the
        # first value of `?:`. Where `lhs == null` is false, it is one too: in an `else`, and to the right of `||`.
        workspace = self.prints(["6", "7", "5", "true", "5", "8"], "i64? lhs = pick(true);", "if (lhs != null) {",
                                "\tConsole.print(lhs + 1);", "}", "if (lhs == null) {", "\tConsole.print(false);",
                                "} else {", "\tConsole.print(lhs + 2);", "}", "if (lhs != null && lhs > 3) {",
                                "\tConsole.print(lhs);", "}", "Console.print(lhs == null || lhs > 3);",
                                "i64 rhs = lhs != null ? lhs : 0;", "Console.print(rhs);", "if (!(lhs == null)) {",
                                "\tConsole.print(lhs + 3);", "}", before=self.PICK)
        self.assertRegex(workspace.c("Hello.Program"),
                         r"\tif \(lhs\.present\) \{\n\t\t\w+\(\(int64_t\)\(\(uint64_t\)lhs\.value \+ \(uint64_t\)1\)\);\n")
        for expected, lines in (
                ("10:16", ["i64? a = pick(true);", "Console.print(a + 1);"]),
                ("10:10", ["i64? a = pick(true);", "i64 b = a;"]),
                ("10:19", ["i64? a = pick(true);", "if (a != null || a > 3) {", "}"]),
                ("10:19", ["i64? a = pick(true);", "if (a == null && a > 3) {", "}"]),
                ("10:26", ["i64? a = pick(true);", "i64 b = a != null ? 0 : a + 1;"]),
                ("13:16", ["i64? a = pick(true);", "if (a != null) {", "\tConsole.print(a);", "}", "Console.print(a);"])):
            with self.subTest(lines):
                self.reports(f"Program.btrc:{expected}: {self.UNCHECKED}", *lines, before=self.PICK)

    def test_a_variable_stays_narrowed_until_it_is_assigned(self):
        # A variable that gets a value which isn't optional is narrowed from there. So is a copy of a narrowed one.
        workspace = self.prints(["6", "9", "11", "true", "8"], "i64? lhs = 5;", "Console.print(lhs + 1);", "lhs += 2;",
                                "lhs++;", "Console.print(lhs + 1);", "i64? rhs = lhs;", "Console.print(rhs + 3);",
                                "Console.print(lhs != null);", "lhs = pick(false);", "lhs = 7;", "Console.print(lhs + 1);",
                                before=self.PICK)
        self.assertIn("\tOptional__1__i64__0 rhs = lhs;\n", workspace.c("Hello.Program"))
        for expected, lines in (("11:16", ["i64? a = 5;", "a = pick(true);", "Console.print(a);"]),
                                ("11:16", ["i64? a = 5;", "a = null;", "Console.print(a);"]),
                                ("12:17", ["i64? a = pick(true);", "if (a != null) {", "\ta = pick(true);",
                                           "\tConsole.print(a);", "}"])):
            with self.subTest(lines):
                self.reports(f"Program.btrc:{expected}: {self.UNCHECKED}", *lines, before=self.PICK)

    def test_a_narrowed_object_is_the_object(self):
        workspace = self.prints(["4", "-1", "7", "7"], "Console.print(valueOf(Node(4)));", "Console.print(valueOf(null));",
                                "Node? node = Node(7);", "Node same = node;", "Console.print(same.value);",
                                "Console.print(valueOf(node));", before=self.NODES)
        self.assertIn("\t}\n\treturn node->value;\n}\n", workspace.c("Hello.Program"))

    def test_a_method_is_called_on_a_narrowed_variable(self):
        find = "Counter? find(bool some) {\n\tif (some) {\n\t\treturn Counter(2);\n\t}\n\treturn null;\n}\n\n"
        workspace = self.prints(["3", "3"], "Counter? counter = find(true);", "if (counter != null) {", "\tcounter.add();",
                                "\tConsole.print(counter.value());", "}", before=COUNTERS + find, corpus="Objects")
        self.assertIn("\tif (counter != NULL) {\n\t\tObjects__Counters__Counter__add(counter);\n",
                      workspace.c("Objects.Program"))
        self.reports(f"Program.btrc:12:2: {self.MAY_NOT_HAPPEN}, or check it with `!= null` first",
                     "Counter? counter = find(true);", "counter.add();", before=COUNTERS + find, corpus="Objects")
        self.reports("Program.btrc:12:10: error E0101: 'Counter' has no member 'reset'", "Counter? counter = find(true);",
                     "counter.reset();", before=COUNTERS + find, corpus="Objects")

    def test_an_optional_or_another_value(self):
        # `a || b` is the value of `a`, or `b` where `a` has none. Only there does `b` run.
        loud = "i64 loud() {\n\tConsole.print(i64(100));\n\treturn 1;\n}\n\n"
        workspace = self.prints(["3", "5", "5", "100", "1", "9", "5", "true"], "i64? none = pick(false);",
                                "i64 x = none || 3;", "Console.print(x);", "Console.print(pick(true) || 3);",
                                "Console.print(pick(true) || loud());", "Console.print(none || loud());",
                                "Console.print(none || pick(false) || 9);", "Console.print(none || pick(true) || 9);",
                                "i64? both = none || pick(true);", "Console.print(both != null);",
                                before=self.PICK + loud)
        # A variable is read twice. What a call returns is kept in a variable of its own for the statement.
        c = workspace.c("Hello.Program")
        self.assertIn("\tint64_t x = none.present ? none.value : 3;\n", c)
        self.assertIn("\tOptional__1__i64__0 call__2 = Hello__Program__pick(true);\n", c)
        self.assertRegex(c, r"\tOptional__1__i64__0 value__1 = call__2;\n\t\w+\(value__1\.present \? value__1\.value : 3\);\n")
        # On a `bool?` it could mean two things, so it is refused. Two bools, and a `bool?` that a test has
        # narrowed, are the `||` of two bools.
        self.prints(["true", "true"], "bool? flag = false;", "Console.print(true || false);", "if (flag != null) {",
                    "\tConsole.print(flag || true);", "}")
        self.reports("Program.btrc:7:21: error E0121: `||` on a `bool?` is ambiguous: write `== true` to test it",
                     "bool? flag = maybe();", "Console.print(flag || false);", before="bool? maybe() {\n\treturn null;\n}\n\n")
        for expected, lines in (
                ("10:18: error E0106: no '||' takes (i64?, bool)", ["i64? a = pick(true);", "Console.print(a || true);"]),
                ("10:18: error E0106: no '||' takes (i64, a number)", ["i64 a = 2;", "Console.print(a || 3);"]),
                ("9:16: error E0104: can't infer which type this is", ["Console.print(null || 3);"])):
            with self.subTest(lines):
                self.reports(f"Program.btrc:{expected}", *lines, before=self.PICK)

    def test_an_optional_object_or_another(self):
        # The counter that `find` returns moves to the variable that the test reads, and lives until its statement ends,
        # unless another variable keeps it. A field is read once, since a call could change it between the test and the read.
        find = "Counter? find(bool some) {\n\tif (some) {\n\t\treturn Counter(7);\n\t}\n\treturn null;\n}\n\n"
        workspace = self.prints(["7", "7", "1", "1", "3", "3", "7", "1"], "Counter spare = Counter(1);",
                                "Counter kept = find(true) || spare;", "Console.print((find(true) || spare).value());",
                                "Console.print((find(false) || spare).value());", "Slot slot = Slot();",
                                "Console.print((slot.item || spare).value());", "slot.item = Counter(3);",
                                "Console.print((slot.item || spare).value());", before=COUNTERS + self.SLOT + find,
                                corpus="Objects")
        c = workspace.c("Objects.Program")
        self.assertIn("\tObjects__Counters__Counter * call__2 = Objects__Program__find(true);\n", c)
        self.assertIn("\tObjects__Counters__Counter * value__1 = call__2;\n"
                      "\tObjects__Counters__Counter * kept = value__1 != NULL ? "
                      "Objects__Counters__Counter__retain__(value__1) : Objects__Counters__Counter__retain__(spare);\n"
                      "\tObjects__Counters__Counter__store__(&value__1, NULL);\n", c)

    def test_a_field_read_through_an_optional_is_an_optional(self):
        # Where there is no node, no field is read: `head.next.next.value` stops at the missing one.
        workspace = self.prints(["2", "0", "9", "2", "2"], "Node head = Node(1);", "head.next = Node(2);",
                                "Node? second = head.next;", "i64? found = second.value;", "Console.print(found || 0);",
                                "Node? none = null;", "Console.print(none.value || 0);",
                                "Console.print(head.next.next.value || 9);", "Console.print(head.next.value || 9);",
                                "if (second != null) {", "\ti64 plain = second.value;", "\tConsole.print(plain);", "}",
                                before=self.NODES)
        self.assertIn("\tOptional__1__i64__0 found = second != NULL ? (Optional__1__i64__0){ .value = second->value, "
                      ".present = true } : (Optional__1__i64__0){ .present = false };\n", workspace.c("Hello.Program"))
        for expected, line in (("19:8: error E0108: '=' needs an expression that can be assigned to", "second.value = 3;"),
                               ("19:23: error E0101: 'Node' has no member 'size'", "Console.print(second.size || 0);")):
            with self.subTest(line):
                self.reports(f"Program.btrc:{expected}", "Node? second = Node(1).next;", line, before=self.NODES)

    def test_an_optional_equals_a_value_where_it_has_that_value(self):
        more = ("bool? maybe(bool some) {\n\tif (some) {\n\t\treturn true;\n\t}\n\treturn null;\n}\n\n"
                "i64 loud() {\n\tConsole.print(i64(100));\n\treturn 5;\n}\n\n")
        workspace = self.prints(["true", "false", "false", "false", "true", "true", "false", "true", "100", "false", "5"],
                                "i64? some = pick(true);", "Console.print(some == 5);", "Console.print(some == 6);",
                                "Console.print(some != 5);", "i64? none = pick(false);", "Console.print(none == 5);",
                                "Console.print(none != 5);", "Console.print(maybe(true) == true);",
                                "Console.print(maybe(false) == true);", "Console.print(maybe(false) != false);",
                                "Console.print(none == loud());", "if (some == 5) {", "\ti64 plain = some;",
                                "\tConsole.print(plain);", "}", before=self.PICK + more)
        self.assertIn("(some.present && some.value == 5);\n", workspace.c("Hello.Program"))
        # Two optionals are compared too: they are equal where neither has a value.
        self.prints(["true", "false", "true", "true", "false"], "i64? a = pick(true);", "i64? b = pick(true);",
                    "Console.print(a == b);", "b = pick(false);", "Console.print(a == b);", "a = pick(false);",
                    "Console.print(a == b);", "Console.print(5 == pick(true));", "Console.print(5 == b);", before=self.PICK)

    def test_a_method_is_called_only_where_there_is_an_object(self):
        # Where there is none, nothing is called and the arguments aren't evaluated: `loud` prints one line.
        workspace = self.prints(["7", "100", "8", "16", "0", "true", "-8"], "Node? some = find(true);", "some?.show();",
                                "Node? none = null;", "none?.show();", "some?.add(loud());", "none?.add(loud());",
                                "some?.show();", "Console.print(some?.twice() || 0);", "Console.print(none?.twice() || 0);",
                                "i64? doubled = some?.twice();", "Console.print(doubled == 16);", before=self.CALLS)
        self.assertIn("\tif (some != NULL) {\n\t\tHello__Program__Node__show(some);\n", workspace.c("Hello.Program"))


if __name__ == "__main__":
    unittest.main()
