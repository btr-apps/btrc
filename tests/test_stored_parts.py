"""A change to a part of a structure where it is stored: in the memory of a MemoryRange, and in a mutex.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_stored_parts
"""

import unittest

from test_language import Case

BEFORE = """
import Library.Core.Concurrency.Mutex;
struct Point {
    public f64 x = 0.0;
    public i64 hits = 0;
    @mut public void right() { self.x += 1.0; self.hits += 1; }
    @mut public void after(Function<void()> f) { f(); self.x += 10.0; }
}
class Room {
    Point[3] all;
    public Room() { self.all = [Point(), Point(), Point()]; }
    public MemoryRange<Point> range() { return @memoryRange(self.all); }
    ~Room() { Console.print("ended"); Console.print(self.all[2].x); }
}
class World {
    public MemoryRange<Point> all;
    public Point place { get; set; } = Point();
    public World() { self.all = Room().range(); }
    public void clear() { self.all = MemoryRange.allocate<Point>(1); }
    public Point copy() { return self.all[0]; }
}
"""


class StoredParts(Case):
    def test_an_element_of_a_range(self):
        """The method can replace the range in its field: the element that it changes stays until it ends."""
        self.prints(["0 3.5 1", "ended", "14", "1", "index 3", "0 1 2"],
                    "MemoryRange<Point> all = MemoryRange.allocate<Point>(3);",
                    "all[1].x = 1.5;", "all[1].x += 1.0;", "all[1].right();",
                    'Console.print(f"{all[0].x} {all[1].x} {all[1].hits}");',
                    "World w = World();", "w.all[2].x = 4.0;", "w.all[2].after(() => { w.clear(); });",
                    "Console.print(w.all.length);",
                    'try { all[3].x = 1.0; } catch (IndexError e) { Console.print(f"index {e.index}"); }',
                    "for (i64 i = 0; i < all.length; i += 1) { all[i].x = f64(i); }",
                    'Console.print(f"{all[0].x} {all[1].x} {all[2].x}");', before=BEFORE, corpus="Gallery")

    def test_an_element_whose_index_is_proven(self):
        """It can't throw, so it is an error if the index is checked."""
        self.prints(["2"], "MemoryRange<Point> all = MemoryRange.allocate<Point>(3);", "start(all);",
                    "Console.print(all[2].x);", corpus="Gallery", before=BEFORE + """
@noThrow void start(MemoryRange<Point> all) { for (i64 i = 0; i < all.length; i += 1) { all[i].x = f64(i); } }
""")

    def test_the_value_in_a_mutex(self):
        self.prints(["2 1", "6 2", "unlocked"], "Mutex<Point> m = Mutex<Point>(Point());",
                    "m.lock().value.x = 1.0;", "m.lock().value.right();",
                    "m.lock().value.x += 0.0;", 'Point now = m.lock().value; Console.print(f"{now.x} {now.hits}");',
                    "MutexGuard<Point> g = m.lock();", "g.value.x = g.value.x + 1.0;", "g.value.x += 2.0;",
                    "g.value.right();",
                    'Console.print(f"{g.value.x} {g.value.hits}");', "g.unlock();",
                    'try { g.value.x = 9.0; } catch (StateError e) { Console.print("unlocked"); }',
                    before=BEFORE, corpus="Gallery")

    def test_a_copy(self):
        """A property of any other class, and what a function returns, give a copy, so a change to it would be lost."""
        for line in ("w.place.x = 1.0;", "w.place.right();", "w.copy().x = 1.0;", "w.copy().right();"):
            with self.subTest(line):
                result = self.program(("World w = World();", line), BEFORE, "Gallery", {}).build()
                self.assertEqual([each.split("error ")[1][:5] for each in result.diagnostics], ["E0108"])

    def test_an_object_that_a_mutex_would_share(self):
        """The mutex takes an object for good, also as a part of its value."""
        for line in ("m.lock().value = Held(names);", "m.lock().value.names = names;"):
            with self.subTest(line):
                lines = "Vector<i64> names = [1];", "Mutex<Held> m = Mutex<Held>(Held([]));", line, "names.push(2);"
                before = BEFORE + "struct Held { public Vector<i64> names; }\n"
                result = self.program(lines, before, "Gallery", {}).build()
                self.assertNotEqual(result.diagnostics, [])


if __name__ == "__main__":
    unittest.main()
