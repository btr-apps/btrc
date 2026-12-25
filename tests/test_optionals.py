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

    def test_an_optional_of_an_optional_is_that_optional(self):
        self.prints(["true", "false"], "i64?? a = 5;", "i64? b = a;", "Console.print(b != null);", "a = null;", "b = a;",
                    "Console.print(b != null);")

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

    def test_an_optional_field_is_released_with_its_object(self):
        self.prints(["false", "true", "9", "true", "true", "true", "6", "false", "4"], "Slot slot = Slot();",
                    "Console.print(slot.item != null);", "slot.item = Counter(9);", "Console.print(slot.item != null);",
                    "Counter other = Counter(4);", "slot.item = other;", "Console.print(full(slot.item));",
                    "Console.print(full(other));", "Console.print(full(Counter(6)));", "Console.print(full(null));",
                    before=COUNTERS + self.SLOT, corpus="Objects")

    def test_an_optional_isnt_its_value(self):
        for expected, lines in (
                ("4:10: error E0103: expected i64, found an optional", ["i64 a = null;"]),
                ("4:11: error E0103: expected i64?, found bool", ["i64? a = true;"]),
                ("4:10: error E0104: can't infer which type this is", ["var a = null;"]),
                ("4:6: error E0102: 'void?' is no type: void has no values", ["void? a = null;"]),
                ("4:2: error E0102: unknown type 'Missing'", ["Missing? a = null;"])):
            with self.subTest(lines):
                self.reports(f"Program.btrc:{expected}", *lines)
        self.reports("Program.btrc:4:15: error E0103: expected Counter?, found a number", "Counter? c = 5;",
                     before=COUNTERS, corpus="Objects")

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
    NO_VARIABLE = "error E0119: this may have no value: put it in a variable, and check that with `!= null` first"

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

    def test_a_variable_is_narrowed_after_a_test_that_leaves_otherwise(self):
        # After an `if` a variable is narrowed if it is at the end of each path that goes on.
        self.prints(["7", "9", "3"], "i64? a = pick(true);", "i64? b = pick(false);", "if (a == null) {", "\treturn;", "}",
                    "Console.print(a + 2);", "if (b == null) {", "\tb = 4;", "} else {", "\tConsole.print(b);", "}",
                    "Console.print(a + b);", "i64? c = pick(true);", "i64? d = pick(true);",
                    "if (c == null || d == null) {", "\treturn;", "}", "Console.print(c - d + 3);", before=self.PICK)
        self.reports(f"Program.btrc:13:16: {self.UNCHECKED}", "i64? a = pick(true);", "if (a == null) {",
                     "\tConsole.print(false);", "}", "Console.print(a);", before=self.PICK)

    def test_a_shorthand_cannot_invalidate_a_local_declared_inside_its_argument(self):
        self.prints(["7"], "spawn(() => {", "\ti64? value = 6;", "\tif (value == null) { return; }",
                    "\tConsole.print(value + 1);", "}).join();", before="import Library.Core.Concurrency.Task;\n",
                    corpus="Gallery")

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

    def test_a_loop_narrows_what_it_doesnt_assign(self):
        # The test narrows `n` for the body and for the step. A variable that was narrowed before a loop stays
        # narrowed in it if the loop doesn't assign it.
        self.prints(["6", "6", "10"], "Node head = Node(1);", "head.next = Node(2);", "Node? last = head.next;",
                    "if (last != null) {", "\tlast.next = Node(3);", "}", "i64 total = 0;",
                    "for (Node? n = head; n != null; n = n.next) {", "\ttotal += n.value;", "}", "Console.print(total);",
                    "Node? m = head;", "total = 0;", "while (m != null) {", "\ttotal += m.value;", "\tm = m.next;", "}",
                    "Console.print(total);", "i64? a = 5;", "i64 count = 0;", "while (count < 2) {", "\tcount += a;", "}",
                    "Console.print(count + a);", before=self.NODES)
        # A loop can run its code again. So what it assigns anywhere isn't narrowed in it, and what it narrows
        # isn't narrowed after it. The step and the condition of a `do` loop run after a `continue` as well.
        for expected, lines in (
                ("20:17", ["i64? a = 5;", "while (true) {", "\tConsole.print(a);", "\ta = null;", "}"]),
                ("23:16", ["i64? a = null;", "while (true) {", "\ta = 5;", "\tbreak;", "}", "Console.print(a);"]),
                ("19:39", ["i64 total = 0;", "for (i64? a = 5; a != null; total += a) {", "\ta = null;", "}"]),
                ("25:11", ["i64? a = 5;", "do {", "\ta = 6;", "\tif (true) {", "\t\ta = null;", "\t\tcontinue;", "\t}",
                           "} while (a > 5);"])):
            with self.subTest(lines):
                self.reports(f"Program.btrc:{expected}: {self.UNCHECKED}", *lines, before=self.NODES)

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

    def test_an_expression_in_parentheses_can_test_a_variable_itself(self):
        # The read of `next` in the parentheses is narrowed by the test beside it, not by anything before it.
        self.prints(["5", "3", "false"], "i64? next = 5;", "if (next != null) {", "\tConsole.print(next);", "}",
                    "next = null;", "i64 other = (next != null ? next : 3);", "Console.print(other);",
                    "Console.print((next != null && (next > 3)));")
        self.reports(f"Program.btrc:7:18: {self.UNCHECKED}", "i64? next = 5;", "if (next != null) {", "\tnext = null;",
                     "\tConsole.print((next));", "}")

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

    def test_the_object_of_a_call_that_may_not_happen_is_evaluated_once(self):
        # The statement keeps it, and releases it at its end: -7 is the node that `find` made. A call on what
        # such a call returns may not happen either.
        self.prints(["7", "-7", "14", "-7", "2", "4", "2", "2", "-2", "-1", "-2"], "find(true)?.show();",
                    "find(false)?.show();", "Console.print(find(true)?.twice() || 0);", "Node head = Node(1);",
                    "head.next = Node(2);", "Node? first = head;", "first?.following()?.show();",
                    "first?.following()?.following()?.show();", "Console.print(first?.following()?.twice() || 0);",
                    "Console.print(first?.following().value || 0);", "Node? made = first?.made();", "made?.show();",
                    before=self.CALLS)

    def test_a_method_call_on_an_optional_says_that_it_may_not_happen(self):
        checked = f"{self.MAY_NOT_HAPPEN}, or check it with `!= null` first"
        for expected, lines in (
                (f"48:2: {checked}", ["Node? node = find(true);", "node.show();"]),
                (f"48:8: {checked}", ["Node? node = find(true);", "(node).show();"]),
                (f"47:12: {self.MAY_NOT_HAPPEN}", ["find(true).show();"]),
                (f"48:11: {self.MAY_NOT_HAPPEN}", ["Node head = Node(1);", "head.next.show();"]),
                # `?.` is for an object that may be missing, and it calls a method as `.` does.
                ("48:6: error E0106: no '?.' takes (Node)", ["Node node = Node(1);", "node?.show();"]),
                ("48:6: error E0103: 'Node.add' takes 1 argument, not 0", ["Node? node = find(true);", "node?.add();"]),
                ("48:12: error E0103: expected i64, found bool", ["Node? node = find(true);", "node?.add(true);"]),
                ("48:8: error E0101: 'Node' has no member 'hide'", ["Node? node = find(true);", "node?.hide();"]),
                ("48:8: error E0101: 'value' is a field of 'Node', not a function",
                 ["Node? node = find(true);", "node?.value();"])):
            with self.subTest(lines):
                self.reports(f"Program.btrc:{expected}", *lines, before=self.CALLS)

    def test_a_call_that_may_not_happen_and_returns_nothing_has_no_value(self):
        for expected, line in (("6: error E0103: 'x' can't be void?, which has no values", "var x = node?.show();"),
                               ("14: error E0103: expected i64, found void?", "i64 x = node?.show();"),
                               ("19: error E0106: no '!=' takes (void?)", "if (node?.show() != null) {\n\t}"),
                               ("15: error E0106: no '||' takes (void?, void?)", "node?.show() || node?.show();"),
                               ("16: error E0103: expected i64, found void?", "node?.add(node?.show());")):
            with self.subTest(line):
                self.reports(f"Program.btrc:48:{expected}", "Node? node = find(true);", line, before=self.CALLS)

    def test_only_a_variable_is_narrowed(self):
        # A call can change a field, so a test of one tells nothing about the next read of it.
        self.prints(["7"], "Node head = Node(1);", "head.next = Node(7);", "Node? next = head.next;",
                    "if (next != null) {", "\tConsole.print(next.value);", "}", before=self.NODES)
        self.reports(f"Program.btrc:20:26: {self.NO_VARIABLE}", "Node head = Node(1);", "if (head.next != null) {",
                     "\tConsole.print(head.next.value);", "}", before=self.NODES)
        self.reports(f"Program.btrc:9:16: {self.NO_VARIABLE}", "Console.print(pick(true) + 1);", before=self.PICK)

    def test_null_as_one_value_of_a_conditional_makes_it_an_optional(self):
        self.prints(["true", "false", "true", "false"], "bool flag = true;", "i64 count = 3;",
                    "i64? a = flag ? count : null;", "Console.print(a != null);", "var b = flag ? null : count;",
                    "Console.print(b != null);", "i64? c = flag ? 3 : null;", "Console.print(c != null);",
                    "c = flag ? null : 4;", "Console.print(c != null);")
        self.reports("Program.btrc:5:15: error E0104: can't infer which type this is", "bool flag = true;",
                     "var a = flag ? 3 : null;")
        self.reports("Program.btrc:5:15: error E0103: expected i64, found an optional", "bool flag = true;",
                     "i64 a = flag ? 3 : null;")

    def test_the_error_is_at_the_first_optional_that_has_to_be_checked(self):
        both = "i64 both(i64? a, i64 b) {\n\treturn b;\n}\n\n"
        self.reports(f"Program.btrc:15:24: {self.UNCHECKED}", "i64? a = pick(true);", "i64? b = pick(true);",
                     "Console.print(both(a, b));", before=self.PICK + both)
        self.reports(f"Program.btrc:11:16: {self.UNCHECKED}", "i64? a = pick(true);", "i64? b = pick(true);",
                     "Console.print(a + b);", before=self.PICK)


class GenericFunctions(Case):
    OR_ELSE = "T orElse<T>(T? value, T other) {\n\treturn value || other;\n}\n\n"

    def test_a_value_goes_where_a_generic_function_takes_an_optional(self):
        # The type parameter takes its type from the value, and the wider type if a later argument has one.
        self.prints(["5", "5", "2", "2", "5", "5"], "i64 n = 5;", "i64? none = null;", "i32 k = 2;",
                    "Console.print(orElse(n, n));", "Console.print(orElse(none, n));",
                    "Console.print(orElse(n, 2) - 3);", "Console.print(orElse(k, n));",
                    "Console.print(twice(n) || 1);", "Console.print(twice(none) || 5);",
                    before=self.OR_ELSE + "T? twice<T>(T?? value) {\n\treturn value;\n}\n\n")
        self.prints(["3", "3", "3"], "Counter counter = Counter(3);", "Counter? none = null;",
                    "Console.print(orElse(counter, counter).value());",
                    "Console.print(orElse(none, counter).value());", before=COUNTERS + self.OR_ELSE, corpus="Objects")
        self.reports("Program.btrc:7:21: error E0103: expected an optional, found bool", "bool flag = true;",
                     "Console.print(half(flag));",
                     before="T half<T : number>(T? value) {\n\treturn value || 1;\n}\n\n")


if __name__ == "__main__":
    unittest.main()
