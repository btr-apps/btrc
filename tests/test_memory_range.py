"""`MemoryRange`: a range has what its list has.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_memory_range
"""

import unittest

import test_storage
from test_language import Case


class Ranges(Case):
    def prints(self, expected: list[str], *lines: str, before: str = "", corpus: str = "Gallery", **modules: str):
        return super().prints(expected, *lines, before=before, corpus=corpus, **modules)

    def test_a_range_has_no_values_that_a_destructor_freed_while_the_range_was_made(self):
        workspace = test_storage.Containers.eager(self)
        workspace.main('look("cleared", three(), (list) => { list.clear(); });',
                       'look("grown", three(), (list) => { list.reserve(100); });',
                       'look("popped", three(), (list) => { list.pop(); });', before="""
        class Named { public string name; public Named(string name) { self.name = name; } }
        class Lost {
            Lost? me = null;
            Function<void()> act;
            public Lost(Function<void()> act) { self.act = act; }
            public void lose() { self.me = self; }
            ~Lost() {
                Function<void()> act = self.act;
                try { act(); } catch (IError error) { Console.print("refused"); }
            }
        }
        Vector<Named> three() { return [Named("a"), Named("b"), Named("c")]; }
        void look(string what, Vector<Named> list, Function<void(Vector<Named>)> change) {
            Lost(() => { change(list); }).lose();
            MemoryRange<Named> range = list.memoryRange();
            string text = what;
            for each in range { text = f"{text} {each.name}"; }
            bool open = false;
            try { list.push(Named("d")); } catch (RangeOpenError error) { open = true; }
            Console.print(f"{text} {open} {list.length}");
        }
        """)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["cleared true 0", "grown a b c true 3", "popped a b true 2"])

    def test_a_list_gives_a_range_of_values_whose_destructor_writes_a_static(self):
        self.prints(["2 3 0", "2"], """
        look();
        Console.print(Item.ended);
        """, before="""
        class Item {
            public static i64 ended = 0;
            public i64 id;
            public Item(i64 id) { self.id = id; }
            ~Item() { Item.ended += 1; }
        }
        void look() {
            Vector<Item> items = [Item(1), Item(2)];
            MemoryRange<Item> range = items.memoryRange();
            i64 sum = 0;
            for each in range { sum += each.id; }
            Console.print(f"{range.length} {sum} {Item.ended}");
        }
        """)

    def test_a_checked_read_or_write_leaves_its_throw_out_of_the_function_that_uses_it(self):
        """The error's code in each caller made it so large that a C compiler stopped inlining the reads."""
        workspace = self.prints(["7", "9"], "Vector<i64> list = [5, 7];", "Console.print(at(list, 1));",
                                "put(list, 1);", "Console.print(at(list, 1));", before="""
        i64 at(Vector<i64> list, i64 index) { return list[index]; }
        void put(Vector<i64> list, i64 index) { list[index] = 9; }
        """)
        written = workspace.c("Gallery.Program")
        self.assertGreaterEqual(written.count("throwOutside"), 2)
        self.assertNotIn("IndexError", written)


if __name__ == "__main__":
    unittest.main()
