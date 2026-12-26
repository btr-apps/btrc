"""`MemoryRange`, which is a value: how long the memory that it looks at lives, when a list can't change its length,
what making one allocates, which index needs no check, and what a task may do with one.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_memory_range
"""

import unittest

import test_interop_safety
from test_language import Case


class Ranges(Case):
    def prints(self, expected: list[str], *lines: str, before: str = "", corpus: str = "Gallery", **modules: str):
        return super().prints(expected, *lines, before=before, corpus=corpus, **modules)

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

    def test_a_property_and_an_element_of_a_list_are_no_place_to_wipe(self):
        result = self.program([], """
        class Key {
            public u64 half { get; private set; } = 7;
            public Vector<u64> parts = [1, 2];
            public Key() {}
            public void both() { @wipe(self.half); }
            public void part() { @wipe(self.parts[0]); }
        }
        """, "Gallery", {}).build()
        why = "error E0108: '@wipe' needs a variable or a field, not a call"
        self.assertEqual([why in each for each in result.diagnostics], [True, True], result.diagnostics)

    def test_a_proven_index_reads_the_memory_and_nothing_else(self):
        workspace = self.prints(["10"], "MemoryRange<i64> numbers = MemoryRange.allocate<i64>(4);", "numbers.fill(2);",
                                "numbers[3] = 4;", "Console.print(sum(numbers));", before="""
        i64 sum(MemoryRange<i64> numbers) {
            i64 sum = 0;
            for (i64 i = 0; i < numbers.length; i += 1) { sum += numbers[i]; }
            return sum;
        }
        """)
        text = workspace.c("Gallery.Program")
        body = text[text.index("Gallery__Program__sum(const Library__Core__MemoryRange__MemoryRange__1__i64__0 *numbers) {"):]
        body = body[:body.index("\n}\n")]
        self.assertIn("MemoryRange__getUnchecked__1__i64__0(&(*numbers), i)", body)
        for each in ("failed", "retain", "release"):
            self.assertNotIn(each, body)

    def test_a_proof_ends_where_the_variable_gets_another_range(self):
        for proven, lines in (
                (True, "for (i64 i = 0; i < own.length; i += 1) { n += own[i]; } return n;"),
                (True, "i64 most = own.length; for (i64 i = 0; i < most; i += 1) { n += own[i]; } return n;"),
                (True, "for each in own { n += each; } return n;"),
                (True, "if (n >= 0 && n < own.length) { own[n] = 1; } return n;"),
                (False, "if (n >= 0 && n < own.length) { return other[n]; } return n;"),
                (False, "if (n >= 0 && n < own.length) { own = other; return own[n]; } return n;"),
                (False, "if (n >= 0 && n < own.length) { if (n == 2) { own = other; } return own[n]; } return n;"),
                (False, "i64 most = own.length; for (i64 i = 0; i < most; i += 1) { n += own[i]; own = other; } "
                        "return n;"),
                (False, "MemoryRange<i64> copy = own; own = other; if (n >= 0 && n < own.length) { return copy[n]; } "
                        "return n;"),
                (False, "Pair p = Pair(own, other); if (n >= 0 && n < p.a.length) { p.a = other; return p.a[n]; } "
                        "return n;"),
        ):
            before = """
            struct Pair { public MemoryRange<i64> a; public MemoryRange<i64> b; }
            @noThrow i64 read(MemoryRange<i64> given, MemoryRange<i64> other, i64 n) {
                MemoryRange<i64> own = given;
                %s
            }
            """ % lines
            with self.subTest(lines):
                result = self.program(("MemoryRange<i64> all = MemoryRange.allocate<i64>(4);",
                                       "Console.print(read(all, all.sliceTo(1), 2));"), before, "Gallery", {}).build()
                self.assertEqual([], result.diagnostics if proven else [])
                self.assertEqual([] if proven else ["E0136"],
                                 [each.split("error ")[1][:5] for each in result.diagnostics])

    def test_tasks_read_parts_of_one_list(self):
        before = """
        @send i64 total(const MemoryRange<i64> part) { i64 sum = 0; for each in part { sum += each; } return sum; }
        i64 suffixes(const MemoryRange<i64> part) {
            i64 sum = 0;
            for (i64 n = 0; n < 100; n += 1) { sum += total(part.sliceFrom(n)); }
            return sum;
        }
        MemoryRange<i64> five() { MemoryRange<i64> own = MemoryRange.allocate<i64>(3); own.fill(5); return own; }
        """
        start = ("Vector<i64> list = [];", "for (i64 i = 0; i < 1000; i += 1) { list.push(i); }",
                 "{", "MemoryRange<i64> all = list.memoryRange();")
        self.prints(["41878200", "5", "1001"], *start, """
            const MemoryRange<i64> first = all.subrange(0, 250);
            const MemoryRange<i64> second = all.subrange(250, 250);
            const MemoryRange<i64> third = all.subrange(500, 250);
            const MemoryRange<i64> fourth = all.subrange(750, 250);
            Task<i64> a = spawn(() => suffixes(first));
            Task<i64> b = spawn(() => suffixes(second));
            Task<i64> c = spawn(() => suffixes(third));
            Task<i64> d = spawn(() => suffixes(fourth));
            Console.print(a.join() + b.join() + c.join() + d.join());
        }
        """, "Task<MemoryRange<i64>> made = spawn(() => five());", "Console.print(made.join()[2]);", "list.push(1);",
                    "Console.print(list.length);", before=before)

        # Joining the items of a vector doesn't prove that every reader of the list has ended.
        found = self.program((*start, """
            Vector<Task<i64>> tasks = [];
            for (i64 i = 0; i < 4; i += 1) {
                const MemoryRange<i64> part = all.subrange(i * 250, 250);
                tasks.push(spawn(() => suffixes(part)));
            }
            for each in tasks { each.join(); }
        }
        """, "list.push(1);"), before, "Gallery", {}).build().diagnostics
        self.assertEqual(1, len(found), found)
        self.assertIn("error E0136: 'main' reaches a write to an object via main > Vector.push: "
                      "another thread uses 'list', and no variable has its task", found[0])

    def test_a_task_can_change_its_own_object_while_reading_a_shared_range(self):
        before = """
        interface ICounts { void add(); }
        class Counter implements ICounts { public i64 n = 0; public void add() { self.n += 1; } }
        """
        lines = "ICounts mine = Counter(); mine.add(); return {};"
        self.prints(["1"], f"Task<i64> task = spawn(() => {{ {lines.format(1)} }});", "Console.print(task.join());",
                    before=before)
        reading = ("MemoryRange<i64> all = MemoryRange.allocate<i64>(1);", "all[0] = 7;",
                   f"Task<i64> task = spawn(() => {{ {lines.format('all[0]')} }});")
        self.prints(["7"], *reading, "Console.print(task.join());", before=before)
        found = self.program((*reading, "all.fill(1);", "Console.print(task.join());"),
                             before, "Gallery", {}).build().diagnostics
        self.assertEqual(1, len(found), found)
        self.assertIn("error E0136: a write to a range isn't allowed here: another thread uses 'all' until 'task' is joined",
                      found[0])


class RangesInC(test_interop_safety.Interop):
    def test_a_list_is_open_while_c_has_a_part_of_it(self):
        self.prints(["5 5 2", "4"], test_interop_safety.CallsWithCallbacks.MANIFEST, test_interop_safety.EACH, """
        class Count { public i64 seen = 0; public i64 refused = 0; }
        void main() {
            Vector<u8> list = [1, 2, 3];
            Count count = Count();
            Seen seen = Seen((i32 byte) => {
                count.seen += byte;
                try { list.push(9); } catch (IError error) { count.refused += 1; }
            });
            try {
                i32 total = each_byte(seen, "ok", list.memoryRange().subrange(1, 2), null);
                Console.print(f"{total} {count.seen} {count.refused}");
            } finally {
                seen.close();
            }
            list.push(4);
            Console.print(list.length);
        }
        """)


if __name__ == "__main__":
    unittest.main()
