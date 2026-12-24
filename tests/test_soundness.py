"""What the compiler promises and must keep: a proven index stays in range, a restriction covers what a
release runs, and releasing an object of any size works. Each program here broke one of those.
"""

import unittest

from test_language import Case

# Its destructor empties the vector it was given, so a release can shorten a vector that was measured.
KILLER = """
class Killer {
    Vector<i64> v;
    public Killer(Vector<i64> v) { self.v = v; }
    public ~Killer() { try { while (self.v.length > 1) { self.v.pop(); } } catch (IError e) { } }
}
"""
# A task's destructor waits for its thread, and `Loud`'s prints.
TASK = """
i64 slow() { return 7; }
class Loud { public ~Loud() { Console.print("printed"); } }
"""


class Soundness(Case):
    def prints(self, expected: list[str], *lines: str, before: str = "", corpus: str = "Gallery", **modules: str):
        return super().prints(expected, *lines, before=before, corpus=corpus, **modules)

    def reports_code(self, code: str, *lines: str, before: str = "", corpus: str = "Gallery", **modules: str) -> str:
        result = self.program(lines, before, corpus, modules).build()
        self.assertIsNone(result.executable)
        self.assertEqual([code], [each.partition("error ")[2][:5] for each in result.diagnostics], result.diagnostics)
        return result.diagnostics[0]

    def refuses_index(self, *lines: str, before: str = "") -> None:
        """`third` has these lines and is @noThrow, so it compiles only if its `v[i]` is proven."""
        body = "\n".join(lines)
        third = f"@noThrow i64 third(Vector<i64> v, Killer? k) {{\ni64 i = 2;\n{body}\nreturn -1;\n}}\n"
        self.assertIn("throws", self.reports_code("E0136", "Vector<i64> v = [11, 22, 33];",
                                                  "Console.print(third(v, Killer(v)));", before=before + KILLER + third))

    # A proven index

    @unittest.expectedFailure  # prints 1 and then 33, which it reads past the end of the vector
    def test_a_release_ends_what_is_proven_about_a_length(self):
        self.prints(["1", "caught"], "Vector<i64> v = [11, 22, 33];", "Killer? k = Killer(v);", "i64 i = 2;",
                    "if (i < v.length) {", "k = null;", "Console.print(v.length);",
                    'try { Console.print(v[i]); } catch (IError e) { Console.print("caught"); }', "}", before=KILLER)

    @unittest.expectedFailure  # each of these compiles
    def test_every_kind_of_release_ends_what_is_proven(self):
        self.refuses_index("Killer? held = k;", "if (i < v.length) { held = null; return v[i]; }")
        self.refuses_index("if (i < v.length) { { Killer mine = Killer(v); } return v[i]; }")
        self.refuses_index("if (i < v.length) { Killer(v); return v[i]; }")
        self.refuses_index("if (i < v.length) { i64 n = Killer(v).v.length; return v[i]; }")

    def test_a_release_that_runs_no_code_keeps_what_is_proven(self):
        self.prints(["33"], "Vector<i64> v = [11, 22, 33];", "Console.print(third(v));", before="""
        @noThrow i64 third(Vector<i64> v) {
            string? label = "x";
            i64 i = 2;
            if (i < v.length) { label = null; return v[i]; }
            return -1;
        }
        """)

    # What a release runs

    @unittest.expectedFailure  # each of these compiles, and the realtime or UI function prints or waits
    def test_a_restriction_covers_the_destructor_that_a_release_runs(self):
        for effect, type, made in (("@realtime", "Loud", "Loud()"), ("@realtime", "Task<i64>", "spawn(slow)"),
                                   ("@ui", "Task<i64>", "spawn(slow)")):
            holder = f"class Holder {{ public {type}? item = null; {effect} public void drop() {{ self.item = null; }} }}"
            found = self.reports_code("E0136", "Holder h = Holder();", f"h.item = {made};", "h.drop();",
                                      before=TASK + holder)
            self.assertIn("forbids 'blocks'", found)
            self.assertIn(f"via Holder.drop > {type.partition('<')[0]}", found)

    # The depth of what is released

    @unittest.expectedFailure  # signal 11: each object's release calls the next one's
    def test_releasing_a_long_list_uses_no_stack(self):
        self.prints(["done"], "Node? head = null;",
                    "for (i64 i = 0; i < 1000000; i += 1) { Node n = Node(); n.next = head; head = n; }",
                    "head = null;", 'Console.print("done");', before="class Node { public Node? next = null; }")

    # Threads

    @unittest.expectedFailure  # compiles, and loses about half of what the two threads add
    def test_threads_cannot_share_a_static_field_that_changes(self):
        found = self.reports_code("E0136", "var a = spawn(() => { work(); });", "a.join();", before="""
        class Shared { public static i64 total = 0; }
        void work() { Shared.total += 1; }
        """)
        self.assertIn("sharedMut", found)


if __name__ == "__main__":
    unittest.main()
