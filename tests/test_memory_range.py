"""`MemoryRange`, which is a value: how long the memory that it looks at lives, when a list can't change its length,
what making one allocates, which index needs no check, and what a task may do with one.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_memory_range
"""

import unittest

import test_interop_safety
from test_language import Case

STATE = """
string state(Vector<i64> list) {
    try { list.push(0); list.pop(); return "free"; } catch (RangeOpenError error) { return "open"; }
}
MemoryRange<i64> one() { return MemoryRange.allocate<i64>(1); }
"""


SHOW = """
void show(Function<void()> call) {
    try {
        call();
        Console.print("fine");
    } catch (RangeError error) {
        Console.print(error.message());
    }
}
"""

ENDING = """
struct Point {
	public u64[4] x = [0; 4];
	public i32 tag = 0;
}

const i64 WORDS = 16;

class Seen { public u64 sum = 0; }

/// Hands out its state while it ends, so that the program sees what the destructor left.
class Cipher {
	public u32[WORDS] state = [0; WORDS];
	public Point[3] points = [Point(); 3];
	public Point one = Point();
	public u64 counter = 0;
	public bool ready = false;
	private Seen after;

	public Cipher(u64 seed, Seen after) {
		self.after = after;
		for (i64 i = 0; i < WORDS; i += 1) { self.state[i] = u32(seed) + u32(i) + 1; }
		for (i64 i = 0; i < 3; i += 1) { self.points[i].x[2] = 7; }
		self.one.x[1] = 5;
		self.one.tag = 3;
		self.counter = 9;
		self.ready = true;
	}

	@realtime @noThrow public void wipe() {
		@wipe(self.state);
		@wipe(self.points);
		@wipe(self.one);
		@wipe(self.counter);
		self.ready = false;
	}

	@realtime @noThrow public u64 sum() {
		u64 all = self.counter + self.one.x[1] + u64(self.one.tag) + (self.ready ? 1 : 0);
		for (i64 i = 0; i < WORDS; i += 1) { all += u64(self.state[i]); }
		for (i64 i = 0; i < 3; i += 1) { all += self.points[i].x[2]; }
		return all;
	}

	~Cipher() {
		self.wipe();
		self.after.sum = self.sum() + 100;
	}
}

u64 used(u64 seed, Seen after) {
	Cipher cipher = Cipher(seed, after);
	return cipher.sum();
}
"""


class Ranges(Case):
    def prints(self, expected: list[str], *lines: str, before: str = "", corpus: str = "Gallery", **modules: str):
        return super().prints(expected, *lines, before=before, corpus=corpus, **modules)

    def test_a_list_gives_a_range_of_values_whose_destructor_writes_a_static(self):
        self.prints(["clear", "reserve", "pop", "2 3 0", "2"], """
        look();
        Console.print(Item.ended);
        """, before="""
        class Item {
            public static i64 ended = 0;
            public i64 id;
            public Item(i64 id) { self.id = id; }
            ~Item() { Item.ended += 1; }
        }
        class Source {
            Vector<Item> items = [Item(1), Item(2)];
            public MemoryRange<Item> view() { return self.items.memoryRange(); }
            ~Source() {
                try {
                    try { self.items.clear(); } catch (RangeOpenError e) { Console.print("clear"); }
                    try { self.items.reserve(self.items.capacity + 1); } catch (RangeOpenError e) { Console.print("reserve"); }
                    try { self.items.pop(); } catch (RangeOpenError e) { Console.print("pop"); }
                } catch (IError e) { Console.print("unexpected error"); }
            }
        }
        void look() {
            // The range must already hold the items when the temporary source ends.
            MemoryRange<Item> range = Source().view();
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

    def test_a_map_finds_a_range_by_one_with_the_same_values_in_other_memory(self):
        self.prints(["true 7 -1", "true false"], 'MemoryRange<u8> key = "abc".toBytes();',
                    'MemoryRange<u8> same = "xabc".toBytes().subrange(1, 3);', "Map<MemoryRange<u8>, i64> map = {key: 7};",
                    'Console.print(f"{key == same} {map[same] || -1} {map[same.sliceTo(2)] || -1}");',
                    'Vector<string> names = ["one", "two"];', 'Vector<string> more = ["zero", "one", "two"];',
                    "Set<MemoryRange<string>> set = Set<MemoryRange<string>>();", "set.add(names.memoryRange());",
                    "MemoryRange<string> all = more.memoryRange();",
                    'Console.print(f"{set.has(all.sliceFrom(1))} {set.has(all)}");')

    def test_a_wipe_zeroes_the_part_alone_and_a_clone_has_memory_of_its_own(self):
        self.prints(["7 0 0 0 7", "7 7 false 0", "0 0"],
                    "MemoryRange<u32> words = MemoryRange.allocate<u32>(5);", "words.fill(7);", "MemoryRange<u32> other = words.clone();",
                    "words.subrange(1, 3).wipe();", 'Console.print(f"{words[0]} {words[1]} {words[2]} {words[3]} {words[4]}");',
                    'Console.print(f"{other[1]} {other[3]} {other == words} {words.subrange(0, 0).clone().length}");',
                    "Vector<u16> list = [1, 2];", "list.memoryRange().wipe();", "MemoryRange.allocate<u8>(0).wipe();",
                    'Console.print(f"{list[0]} {list[1]}");')

    def test_a_place_that_is_wiped_is_zero_also_when_an_object_ends(self):
        self.prints(["true", "100", "288", "0", "3 0 0 3"], """
        Seen after = Seen();
        Console.print(used(3, after) > 100);
        Console.print(after.sum);
        u8[32] key = [9; 32];
        i64 sum = 0;
        for (i64 i = 0; i < 32; i += 1) { sum += i64(key[i]); }
        @wipe(key);
        for (i64 i = 0; i < 32; i += 1) { sum += i64(key[i]) * 1000; }
        Console.print(sum);
        f64 value = 2.5;
        @wipe(value);
        Console.print(value);
        MemoryRange<u16> words = MemoryRange.allocate<u16>(6);
        words.fill(3);
        words.subrange(1, 3).wipe();
        words.subrange(0, 0).wipe();
        Console.print(f"{words[0]} {words[1]} {words[3]} {words[4]}");
        """, before=ENDING)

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

    def test_the_error_of_a_fill_names_its_start_and_its_count(self):
        self.prints(["start 3 with count 2 is out of range for length 4",
                     "start 9223372036854775807 with count 9223372036854775807 is out of range for length 4",
                     "start 0 with count -1 is out of range for length 4", "0 9"], """
        MemoryRange<i64> four = MemoryRange.allocate<i64>(4);
        show(() => { four.fillRange(7, 3, 2); });
        show(() => { four.fillRange(7, I64_MAX, I64_MAX); });
        show(() => { four.fillRange(7, 0, -1); });
        four.fillRange(9, 2, 2);
        Console.print(f"{four[1]} {four[3]}");
        """, before=SHOW)

    def test_the_error_of_a_copy_names_the_range_that_is_too_short(self):
        self.prints(["start 0 with count 3 is out of range for length 2", "start 3 with count 2 is out of range for length 4",
                     "start 9223372036854775807 with count 1 is out of range for length 2",
                     "start -1 with count 1 is out of range for length 4", "0 5"], """
        MemoryRange<i64> four = MemoryRange.allocate<i64>(4);
        MemoryRange<i64> two = MemoryRange.allocate<i64>(2);
        two.fill(5);
        show(() => { four.copyRange(1, two, 0, 3); });
        show(() => { four.copyRange(3, two, 0, 2); });
        show(() => { four.copyRange(0, two, I64_MAX, 1); });
        show(() => { four.copyRange(-1, two, 0, 1); });
        four.copyRange(2, two, 0, 2);
        Console.print(f"{four[1]} {four[3]}");
        """, before=SHOW)

    def test_a_list_is_open_until_the_last_copy_of_its_range_ends(self):
        self.prints(["free", "copy open 4", "free", "field open 2", "optional open", "free", "closure open 4", "free",
                     "struct open", "free", "list open 2", "free", "map open", "free"],
                    "Vector<i64> list = [1, 2, 3, 4];", "Console.print(state(list));", """
        {
            MemoryRange<i64> first = list.memoryRange();
            MemoryRange<i64> second = first;
            first = one();
            Console.print(f"copy {state(list)} {second[3]}");
            second = first;
            Console.print(state(list));
        }
        {
            Holder holder = Holder(list.memoryRange().subrange(1, 2));
            Console.print(f"field {state(list)} {holder.part[0]}");
            holder.maybe = holder.part;
            holder.part = one();
            Console.print(f"optional {state(list)}");
            holder.maybe = null;
            Console.print(state(list));
        }
        {
            Function<i64()>? last = null;
            { MemoryRange<i64> seen = list.memoryRange(); last = () => seen[seen.length - 1]; }
            Console.print(f"closure {state(list)} {last()}");
            last = null;
            Console.print(state(list));
        }
        {
            Pair pair = Pair(list.memoryRange(), one());
            Pair other = pair;
            pair = Pair(one(), one());
            Console.print(f"struct {state(list)}");
            other = pair;
            Console.print(state(list));
        }
        {
            Vector<MemoryRange<i64>> all = [list.memoryRange(), list.memoryRange().sliceFrom(2)];
            all.swapRemove(0);
            Console.print(f"list {state(list)} {all[0].length}");
            all.clear();
            Console.print(state(list));
        }
        Map<string, MemoryRange<i64>> named = {};
        named["a"] = list.memoryRange();
        Console.print(f"map {state(list)}");
        named.remove("a");
        Console.print(state(list));
        """, before=STATE + """
        class Holder {
            public MemoryRange<i64> part;
            public MemoryRange<i64>? maybe = null;
            public Holder(MemoryRange<i64> part) { self.part = part; }
        }
        struct Pair { public MemoryRange<i64> a; public MemoryRange<i64> b; }
        """)

    def test_a_range_keeps_its_memory_and_an_object_that_closes_its_own_ends(self):
        self.prints(["15 2", "10"], "MemoryRange<i64> kept = firstTwo();",
                    'Console.print(f"{kept[0] + kept[1]} {kept.length}");',
                    "for (i64 i = 0; i < 10; i += 1) { knot(); }",
                    "Console.print(Knot.ended);", before="""
        MemoryRange<i64> firstTwo() { Vector<i64> list = [7, 8, 9]; return list.memoryRange().sliceTo(2); }
        class Knot {
            public static i64 ended = 0;
            public Vector<Knot> list = [];
            public MemoryRange<Knot>? open = null;
            ~Knot() { Knot.ended += 1; }
        }
        void knot() { Knot made = Knot(); made.list.push(made); made.open = made.list.memoryRange(); made.open = null; made.list.clear(); }
        """)

    def test_only_new_memory_and_a_range_of_a_list_allocate(self):
        lines = []
        for made in ("MemoryRange.allocate<u8>(64)", "all.subrange(8, 16)", "all.sliceFrom(8).sliceTo(4)", "all",
                     "all.asBytes()", "all.reinterpret<u8>()", "fixed.memoryRange()", "empty.memoryRange()",
                     "list.memoryRange()", "list.memoryRange().subrange(1, 2)", "buffer.take()", "text.toBytes()"):
            lines.append(f"{{ i64 before = Runtime.allocationCount(); MemoryRange<u8> made = {made}; "
                         "i64 after = Runtime.allocationCount(); Console.print(after - before); }")
        lines.append("{ i64 before = Runtime.allocationCount(); i64 sum = 0; "
                     "for (i64 i = 0; i < 64; i += 4) { sum += total(all.subrange(i, 4)); } "
                     "for each in all { sum += each; } "
                     "i64 after = Runtime.allocationCount(); Console.print(after - before); }")
        self.prints(["1", *"0000000", "1", "1", "0", "1", "0"], "MemoryRange<u8> all = MemoryRange.allocate<u8>(64);",
                    "Array<u8> fixed = Array<u8>(4, u8(7));", "Vector<u8> empty = [];", "Vector<u8> list = [1, 2, 3];",
                    'string text = "text";', "ByteWriter buffer = ByteWriter();", "buffer.writeString(text);", *lines,
                    before="""
        import Library.Core.Bytes.ByteWriter;
        import Library.Core.Collections.Array;
        i64 total(MemoryRange<u8> part) { i64 sum = 0; for each in part { sum += each; } return sum; }
        """)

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
