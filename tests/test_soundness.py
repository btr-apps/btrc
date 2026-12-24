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

    def test_a_release_ends_what_is_proven_about_a_length(self):
        self.prints(["1", "caught"], "Vector<i64> v = [11, 22, 33];", "Killer? k = Killer(v);", "i64 i = 2;",
                    "if (i < v.length) {", "k = null;", "Console.print(v.length);",
                    'try { Console.print(v[i]); } catch (IError e) { Console.print("caught"); }', "}", before=KILLER)

    def test_every_kind_of_release_ends_what_is_proven(self):
        self.refuses_index("Killer? held = k;", "if (i < v.length) { held = null; return v[i]; }")
        self.refuses_index("if (i < v.length) { { Killer mine = Killer(v); } return v[i]; }")
        self.refuses_index("if (i < v.length) { Killer(v); return v[i]; }")
        self.refuses_index("if (i < v.length) { i64 n = Killer(v).v.length; return v[i]; }")
        self.refuses_index("if (Killer(v).v.length > 0 && i < v.length) { return v[i]; }")
        self.refuses_index("while (Killer(v).v.length > 0 && i < v.length) { return v[i]; }")
        self.refuses_index("if (i < v.length) { bool b = i > 0 && Killer(v).v.length > 0; return v[i]; }")
        self.refuses_index("Holder h = Holder();", "h.item = k;", "if (i < v.length) { h.item = null; return v[i]; }",
                           before="class Holder { public Killer? item = null; }")
        self.refuses_index("Slot s = Slot(k);", "if (i < v.length) { s.item = null; return v[i]; }",
                           before="struct Slot { public Killer? item; }")
        self.refuses_index("if (i < v.length) {", "for (i64 j = 0; j < 2; j += 1) {",
                           "if (j == 1) { return v[i]; }", "Killer mine = Killer(v);", "}", "}")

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

    # An error on its way out while a release runs a destructor

    def test_a_destructor_leaves_the_error_that_is_on_its_way_out_alone(self):
        before = """
        void mayThrow(bool really) { if (really) { throw StateError("inner"); } }
        @noThrow void quietly() { try { mayThrow(false); } catch (IError e) { Console.print("wrong catch"); } }
        class Held {
            public string how;
            public Held(string how) { self.how = how; }
            public ~Held() {
                if (self.how == "call") { quietly(); return; }
                try {
                    mayThrow(false);
                    if (self.how == "return") { return; }
                    mayThrow(self.how == "throw");
                } catch (IError e) {
                    Console.print(self.how == "throw" ? "its own" : "wrong catch");
                } finally { Console.print(self.how); }
            }
            public i64 size() { return 1; }
        }
        class Outer {
            public Held held;
            public Outer(Held held) { self.held = held; }
            public ~Outer() { try { mayThrow(true); } catch (IError e) { Console.print("outer's own"); } }
        }
        void fail() { throw StateError("outer"); }
        i64 failing(i64 n) { throw StateError("outer"); }
        void local(string how) { Held held = Held(how); fail(); }
        void owner() { Outer outer = Outer(Held("field")); fail(); }
        void list() { Vector<Held> all = [Held("a"), Held("b")]; fail(); }
        void closure() { Held held = Held("captured"); Function<i64()> size = () => held.size(); fail(); }
        void temporary() { i64 n = failing(Held("temporary").size()); }
        void task() { Task<Held> made = spawn(() => Held("result")); fail(); }
        void handler() { try { fail(); } catch (IError e) { Held held = Held("handler"); throw e; } }
        i64 returns() { try { Held held = Held("body"); return failing(1); } finally { Held held = Held("after"); } }
        void tried(Function<void()> work) {
            try { work(); Console.print("returned"); } catch (IError e) { Console.print(e.message()); }
        }
        """
        self.prints(["x", "outer", "return", "outer", "its own", "throw", "outer", "outer"],
                    'tried(() => { local("x"); });', 'tried(() => { local("return"); });',
                    'tried(() => { local("throw"); });', 'tried(() => { local("call"); });', before=before)
        self.prints(["outer's own", "field", "outer", "a", "b", "outer", "captured", "outer",
                     "temporary", "outer", "result", "outer", "handler", "outer",
                     "body", "after", "outer"],
                    "tried(owner);", "tried(list);", "tried(closure);", "tried(temporary);", "tried(task);",
                    "tried(handler);", "tried(() => { returns(); });", before=before)

    def test_a_destructor_cannot_let_an_error_out(self):
        found = self.reports_code("E0136", "Loose();", before="""
        class Loose { public ~Loose() { throw StateError("out"); } }
        """)
        self.assertIn("forbidden here (throws)", found)

    def test_a_destructor_that_calls_nothing_pays_nothing_for_errors(self):
        workspace = self.prints(["1"], "Count();", "Console.print(Count.ended);", before="""
        class Count { public static i64 ended = 0; public Count() {} public ~Count() { Count.ended += 1; } }
        """)
        self.assertNotIn("Count__destroy____body__", workspace.c("Gallery.Program"))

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
