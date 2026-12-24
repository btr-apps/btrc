"""When the objects end that only the condition of an `if`, or the value of a `switch`, needs."""

import unittest

from test_soundness import Programs

NAMED = """
class Named {
    public string name;
    public Named(string name) { self.name = name; }
    public ~Named() { Console.print(self.name); }
    public bool isLong() { return self.name.length > 3; }
    public bool check() { if (self.name.isEmpty) { throw StateError("no name"); } return true; }
    public i64 length { get { return self.name.length; } }
    public Shape shape() { return Shape.Text(f"<{self.name}>"); }
}
enum Color { Red, Green }
enum Shape { Empty, Text(string text) }
struct Pair { public string left; public Shape shape; }
class Holder { public Shape shape; public Holder(string text) { self.shape = Shape.Text(text); }
    public ~Holder() { Console.print("holder"); } }
Color colorOf(Named named) { return named.isLong() ? Color.Red : Color.Green; }
"""


class Conditions(Programs):
    def prints(self, expected, *lines, before=NAMED, **options):
        return super().prints(expected, *lines, before=before, **options)

    def test_a_condition_ends_its_objects_before_the_branch(self):
        self.prints(["ab", "short", "after"], """
            if (Named("ab").isLong()) { Console.print("long"); } else { Console.print("short"); }
            Console.print("after");""")
        self.prints(["abcd", "long", "after"], """
            if (Named("abcd").isLong()) { Console.print("long"); }
            Console.print("after");""")
        self.prints(["ab", "abcd", "second"], """
            if (Named("ab").isLong()) { Console.print("first"); }
            else if (Named("abcd").isLong()) { Console.print("second"); }
            else { Console.print("third"); }""")
        self.prints(["b", "a", "both"], """
            if (Named("a").check() && Named("b").check()) { Console.print("both"); }""")

    def test_that_holds_for_every_way_out_of_the_branch(self):
        self.prints(["x", "7", "abcd", "no name", "l0", "0", "l1", "out"], """
            Console.print(chosen("x"));
            try { fail("abcd"); } catch (StateError e) { Console.print(e.message()); }
            for (i64 i = 0; i < 3; i += 1) {
                if (Named(f"l{i}").length == 2) { if (i == 1) { break; } Console.print(i); continue; }
            }
            Console.print("out");""", before=NAMED + """
            i64 chosen(string name) { if (Named(name).length == 1) { return 7; } return 8; }
            void fail(string name) { if (Named(name).isLong()) { throw StateError("no name"); } }""")
        self.prints(["", "-", "caught no name"], """
            try { if (Named("-").check() && Named("").check()) { Console.print("never"); } }
            catch (StateError e) { Console.print(f"caught {e.message()}"); }""")

    def test_a_switch_ends_them_too_and_keeps_its_value(self):
        self.prints(["abc", "three"], """
            switch (Named("abc").length) { case 3: Console.print("three"); default: Console.print("other"); }""")
        self.prints(["abc", "green"], """
            switch (colorOf(Named("abc"))) { case Color.Red: Console.print("red"); case Color.Green: Console.print("green"); }""")
        self.prints(["abc", "<abc>"], """
            switch (Named("abc").shape()) { case Shape.Text(text): Console.print(text); case Shape.Empty: Console.print("empty"); }""")
        self.prints(["holder", "<x>"], """
            string x = "x";
            switch (Holder(f"<{x}>").shape) { case Shape.Text(text): Console.print(text); case Shape.Empty: Console.print("empty"); }""")

    def test_a_mutex_locked_in_a_condition_is_free_in_the_branch(self):
        self.prints(["5", "6", "7", "8", "free"], """
            Mutex<i64> n = Mutex<i64>(0);
            if (n.lock().value == 0) { n.lock().value = 5; }
            Console.print(n.lock().value);
            if (n.lock().value == 0) { Console.print("wrong"); } else { n.lock().value = 6; }
            Console.print(n.lock().value);
            if (n.lock().value == 0) { Console.print("wrong"); }
            else if (n.lock().value == 6) { n.lock().value = 7; }
            Console.print(n.lock().value);
            switch (n.lock().value) { case 7: n.lock().value = 8; default: Console.print("wrong"); }
            Console.print(n.lock().value);
            Console.print(n.tryLock() == null ? "locked" : "free");""", before="")


if __name__ == "__main__":
    unittest.main()
