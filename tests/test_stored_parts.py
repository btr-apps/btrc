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
