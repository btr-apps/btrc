"""Small types of the stdlib that never change are values: making one allocates only what it holds.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_value_types
"""

import unittest

from test_language import Case

COUNT = """import Library.Core.Collections.PersistentMap;
import Library.Core.Data.{JSON, JSONNode};
import Library.Core.Memory.BufferPool;

i64 made(Function<void()> work) {
    work();
    i64 before = Runtime.allocationCount();
    work();
    return Runtime.allocationCount() - before;
}
"""


class Values(Case):
    def test_the_items_of_a_document_take_one_object(self):
        """It is the cursor, which remembers where the last item was. Copies share it."""
        self.prints(["1", "1", "6 3", "3 1 3"], 'JSONNode node = JSON.read("[1, 2, 3]");',
                    "i64 sum = 0; i64 count = 0;",
                    "Console.print(made(() => { sum = 0; for each in node.items { sum += each.integer; } }));",
                    "Console.print(made(() => { count = node.items.length; }));", 'Console.print(f"{sum} {count}");',
                    "var items = node.items;", "var same = items;",
                    'Console.print(f"{items[2].integer} {same[0].integer} {items[2].integer}");',
                    before=COUNT, corpus="Gallery")

    def test_an_empty_map_and_a_copy_of_one_take_none(self):
        self.prints(["0", "true false 2 1"], "PersistentMap<string, i64> last = PersistentMap<string, i64>();",
                    "Console.print(made(() => { last = PersistentMap<string, i64>(); var copy = last; }));",
                    'var one = last.set("a", 1);', 'var two = one.set("b", 2);',
                    'Console.print(f"{two.has("b")} {one.has("b")} {two.length} {one.length}");',
                    before=COUNT, corpus="Gallery")


if __name__ == "__main__":
    unittest.main()
