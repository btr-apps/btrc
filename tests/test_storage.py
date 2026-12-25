"""What a container promises: its values end once, each destructor finds the container whole, and it takes no more
memory or time than it needs. And what a destructor can do to other objects.
"""

import os
import subprocess
import unittest
from unittest import mock

from test_language import Case

COUNTED = """
class Count {
    public static i64 made = 0;
    public static i64 ended = 0;
    public static i64 most = 0;
    public static void show() { Console.print(f"{Count.made} {Count.made - Count.ended}"); Count.made = 0; Count.ended = 0; }
}
class Leaf {
    public Leaf() { Count.made += 1; Count.most = Math.max(Count.most, Count.made - Count.ended); }
    ~Leaf() { Count.ended += 1; }
}
"""


class Containers(Case):
    def prints(self, expected: list[str], *lines: str, before: str = "", corpus: str = "Gallery", **modules: str):
        return super().prints(expected, *lines, before=before, corpus=corpus, **modules)

    def test_a_container_is_whole_wherever_a_destructor_can_run(self):
        workspace = self.workspace("Containers")
        result = workspace.build(jobs=4)
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["done"])

    def test_an_object_ends_where_its_last_reference_goes(self):
        self.prints(["2", "released", "1", "made", "4", "true", "3"], "Ring ring = Ring(1);", "leave(2);",
                    'Console.print("released");', "ring = Ring(3);", 'Console.print("made");', "leave(4);",
                    "Function<bool()> get = () => ring.next == null;", "Console.print(get());", before="""
        class Ring {
            public Ring? next = null;
            i64 id;
            public Ring(i64 id) { self.id = id; }
            ~Ring() { Console.print(self.id); }
        }
        void leave(i64 id) { Ring ring = Ring(id); }
        """)

    def test_a_store_goes_to_the_object_that_was_there_before_the_value(self):
        workspace = self.workspace("Gallery")
        workspace.main('Swap("next", (o) => { o.a.next = swapped(o); });',
                       'Swap("run", (o) => { o.a.run = runs(o); });',
                       'Swap("add", (o) => { o.a.id += swapped(o).id; });',
                       'Swap("spot", (o) => { o.a.spot.x += swapped(o).id; });',
                       'Swap("property", (o) => { o.a.size += swapped(o).id; });',
                       'Swap("item", (o) => { o.a.items[0] += swapped(o).id; });',
                       'Swap("throws", (o) => { try { o.a.id += fails(o); } catch (Error e) { } });',
                       'Point one = Point(1);', 'Function<Point()> change = () => { one = Point(2); return Point(5); };',
                       'one.next = change();', 'Console.print(f"variable: {one.text()}");', before="""
        struct Spot { public i64 x = 0; }
        class Point {
            public i64 id;
            public Spot spot = Spot();
            public Point? next = null;
            public Function<i64()>? run = null;
            public Vector<i64> items = [0];
            public i64 size { get => self.id; set { self.id = value; } }
            public Point(i64 id) { self.id = id; }
            public string text() {
                return f"{self.id} {self.spot.x + self.items[0]} {self.next != null} {self.run != null}";
            }
            ~Point() { try { if (self.id != 5) { Console.print(f"ends {self.text()}"); } } catch (IError error) { } }
        }
        class Two { public Point a = Point(1); public Point b = Point(2); }
        /// Puts another object in the place of the first one when it ends.
        class Last {
            Two two;
            public Last(Two two) { self.two = two; }
            ~Last() { self.two.a = self.two.b; }
        }
        class Swap {
            public Swap(string name, Function<void(Two)> store) {
                Two two = Two();
                Console.print(name);
                store(two);
            }
        }
        Point swapped(Two two) { Last last = Last(two); return Point(5); }
        Function<i64()> runs(Two two) { Last last = Last(two); return () => 5; }
        i64 fails(Two two) { Last last = Last(two); throw Error("no"); }
        """)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), [
            "next", "ends 1 0 true false", "ends 2 0 false false", "run", "ends 1 0 false true", "ends 2 0 false false",
            "add", "ends 6 0 false false", "ends 2 0 false false", "spot", "ends 1 5 false false", "ends 2 0 false false",
            "property", "ends 6 0 false false", "ends 2 0 false false", "item", "ends 1 0 false false",
            "ends 2 0 false false", "throws", "ends 1 0 false false", "ends 2 0 false false", "ends 1 0 true false",
            "variable: 2 0 false false", "ends 2 0 false false"])

    def test_an_object_made_in_a_destructor_ends_inside_it(self):
        self.prints(["800 4"], "for (i64 i = 0; i < 20; i += 1) { Ring.leave(3); }",
                    'Console.print(f"{Ring.ended} {Ring.most}");', before="""
        class Ring {
            public static i64 ended = 0;
            public static i64 most = 0;
            static i64 running = 0;
            i64 left;
            public Ring(i64 left) { self.left = left; }
            public static void leave(i64 left) { Ring ring = Ring(left); }
            ~Ring() {
                Ring.running += 1;
                Ring.most = Math.max(Ring.most, Ring.running);
                Ring.ended += 1;
                for (i64 i = 0; i < 3; i += 1) { if (self.left > 0) { Ring.leave(self.left - 1); } }
                Ring.running -= 1;
            }
        }
        """)

    def test_objects_in_the_lists_of_others_end_as_soon_as_a_list_lets_go(self):
        self.prints(["1", "0"], "Console.print(most(20000));", "Console.print(Count.made - Count.ended);", before=COUNTED + """
        class Node { public Vector<Node> next = []; public Map<i64, Leaf> leaves = {}; }
        i64 most(i64 rounds) {
            for (i64 i = 0; i < rounds; i += 1) {
                Node one = Node();
                Node two = Node();
                one.leaves[i] = Leaf();
                one.next.push(two);
                two.next.push(one);
                one.next.clear();
            }
            return Count.most;
        }
        """)

    def test_what_a_destructor_stores_in_its_object_ends_with_it(self):
        self.prints(["10 0"], "for (i64 i = 0; i < 5; i += 1) { pair(); }",
                    'Console.print(f"{Count.made} {Count.made - Count.ended}");', before=COUNTED + """
        class Node {
            public Vector<Leaf> leaves = [];
            public Node? other = null;
            ~Node() { try { self.leaves.push(Leaf()); } catch (IError error) {} }
        }
        void pair() { Node one = Node(); Node two = Node(); one.other = two; }
        """)

    def test_objects_that_a_destructor_adds_to_its_own_object_end_with_it(self):
        # The last one gives itself to an object that it keeps, so both stay.
        self.leaves(["1 x Boxed.box -> Box.inside -> Boxed", "made at Program.btrc:41; '@weak' on Box.inside ends this"],
                    *(f"{name}(true); Count.show();" for name in ("Few", "Many", "Boxed")), printed=["3 0", "41 0", "2 2"],
                    before=COUNTED + """
        class Few {
            Vector<Few> all = [];
            bool first;
            Leaf leaf = Leaf();
            public Few(bool first) { self.first = first; }
            ~Few() {
                try { if (self.first) { for (i64 i = 0; i < 2; i += 1) { self.all.push(Few(false)); } } } catch (IError e) { }
            }
        }
        class Many {
            Vector<Many> all = [];
            bool first;
            Leaf leaf = Leaf();
            public Many(bool first) { self.first = first; }
            ~Many() {
                try { if (self.first) { for (i64 i = 0; i < 40; i += 1) { self.all.push(Many(false)); } } } catch (IError e) { }
            }
        }
        class Box { Boxed inside; Leaf leaf = Leaf(); public Box(Boxed inside) { self.inside = inside; } }
        class Boxed {
            Box? box = null;
            Leaf leaf = Leaf();
            public Boxed(bool first) { }
            ~Boxed() { try { self.box = Box(self); } catch (IError e) { } }
        }
        """)

    def test_an_object_lasts_while_a_method_changes_a_struct_in_it(self):
        self.prints(["107", "2 0", "205", "500", "3 0", "314", "4 0", "400"], "Outer o = Outer();", *(
            f'{each}; Console.print(f"{{o.a.id}} {{o.a.slip.n}}");' for each in (
                "o.a.slip.change(o, Inner(2))", "o.a.slip.size = Inner(5).slip.other(o)", "o.a.slip.from = o")), before="""
        struct Slip {
            public i64 n = 0;
            public i64 size { get => self.n; set { self.n = value; } }
            public Outer from { get => Outer(); set { value.a = Inner(4); self.n = 14; } }
            @mut public void change(Outer o, Inner other) { o.a = other; self.n = 7; }
            public i64 other(Outer o) { o.a = Inner(3); return 5; }
        }
        class Inner {
            public i64 id;
            public Slip slip = Slip();
            public Inner(i64 id) { self.id = id; }
            ~Inner() { Console.print(self.slip.n + self.id * 100); }
        }
        class Outer { public Inner a = Inner(1); }
        """)

    def test_an_object_whose_constructor_throws_lasts_as_long_as_something_has_it(self):
        make = 'try { Late late = Late(register); Console.print(late.n); } catch (StateError e) { Console.print("caught"); }'
        self.prints(["caught", "1", "ab 5", "1 1", "null", "0 -1", "caught", "1 0"], "Register register = Register();",
                    make, "Console.print(register.all.length);",
                    'Console.print(f"{register.all[0].name} {register.all[0].n}");', "register.last = register.all[0];",
                    "Count.show();", "register.all.clear();", 'Console.print(register.last == null ? "null" : "kept");',
                    "Count.show();", "register.full = true;", make, "Count.show();", before=COUNTED + """
        class Register { public Vector<Late> all = []; @weak public Late? last = null; public bool full = false; }
        class Late {
            public string name = "a" + "b";
            public i64 n = 5;
            Leaf leaf = Leaf();
            public Late(Register register) {
                if (!register.full) { register.all.push(self); }
                throw StateError("late");
            }
            ~Late() { Console.print("never"); }
        }
        """)

    def test_a_constant_can_be_an_object(self):
        self.prints(["5", "6", "6!", "6", "2", "7"], "const Item one = make(5);", "Console.print(one.n);", "one.n = 6;",
                    "Console.print(use(one));", 'const string text = f"{one.n}!";', "Console.print(text);",
                    "const Holder holder = Holder(one);", "Console.print(holder.item.n);", "const Vector<i64> list = [1, 2];",
                    "Console.print(list.length);", "const Item? other = make(7);",
                    "if (other != null) { Console.print(other.n); }", before="""
        class Item { public i64 n; public Item(i64 n) { self.n = n; } }
        struct Holder { public Item item; }
        Item make(i64 n) { return Item(n); }
        i64 use(Item item) { return item.n; }
        """)

    def test_a_ring_that_a_realtime_function_lets_go_of_is_in_the_report(self):
        self.leaves(["1 x Voice.me -> Voice", "made at Program.btrc:5; '@weak' on Voice.me ends this"],
                    "Player player = Player();", "player.fill();", "player.drop();", before="""
        class Voice { public Voice? me = null; }
        class Player {
            Voice? one = null;
            public void fill() { Voice voice = Voice(); voice.me = voice; self.one = voice; }
            @realtime public void drop() { self.one = null; }
        }
        """)

    def test_a_long_chain_whose_destructors_clear_their_lists_ends(self):
        self.prints(["made", "done"], "Node? root = chain(100000);", 'Console.print("made");', "root = null;",
                    'Console.print("done");', before="""
        class Node {
            public Vector<Node> next = [];
            ~Node() { try { self.next.clear(); } catch (IError e) { } }
        }
        Node chain(i64 length) {
            Node root = Node();
            for (i64 i = 0; i < length; i += 1) { Node next = Node(); next.next.push(root); root = next; }
            return root;
        }
        """)

    def test_a_destructor_finds_what_its_container_has(self):
        for container, put, take in (
                ("Memory.SlotPool", "{ var (slot, turn) = ME.peers.acquireSlot(7); ME.peers.commit(slot, turn, OTHER); }",
                 "Node? taken = self.peers.payloadOf(0); self.peers.releaseSlot(0);"),
                ("Collections.RingWindow", "ME.peers.push(OTHER);", "Node? taken = self.peers.newest(); self.peers.clear();"),
                ("Collections.Deque", "ME.peers.pushBack(OTHER);", "Node? taken = self.peers.popFront();"),
                ("Collections.HandleTable", "ME.peers.insert(OTHER);",
                 "Node? taken = self.peers.remove(self.peers.handleAt(0));")):
            name = container.partition(".")[2]
            fill = put.replace("ME", "one").replace("OTHER", "two")
            with self.subTest(name):
                self.prints(["10 true", "0"], "for (i64 i = 0; i < 10; i += 1) { pair(); }",
                            'Console.print(f"{Count.found} {Count.right}");', "Console.print(Count.left);", before=f"""
        import Library.Core.{container};
        class Count {{ public static i64 found = 0; public static bool right = true; public static i64 left = 0; }}
        class Node {{
            public {name}<Node> peers = {name}<Node>(2);
            i64 id;
            public Node(i64 id) {{ self.id = id; Count.left += 1; }}
            ~Node() {{
                Count.left -= 1;
                try {{
                    {take}
                    if (taken != null) {{ Count.found += 1; Count.right = Count.right && taken.id == 3 - self.id; }}
                }} catch (IError error) {{}}
            }}
        }}
        void pair() {{ Node one = Node(1); Node two = Node(2); {fill} }}
        """)

    def test_an_array_made_from_items_that_fail_keeps_none_of_them(self):
        self.prints(["6 at 6", "0"], """
        try { Array.fromIterable<Leaf>(Six()); } catch (IndexError error) { Console.print(f"{Count.made} at {error.index}"); }
        Console.print(Count.made - Count.ended);
        """, before="import Library.Core.Collections.Array;" + COUNTED + """
        class Six implements IIterable<Leaf> {
            public i64 length { get => 10; }
            public Leaf get(i64 index) {
                if (index == 6) { throw IndexError(index, 6); }
                return Leaf();
            }
        }
        """)

    def test_a_list_can_be_added_to_itself(self):
        self.prints(["1 2 3 1 2 3", "0"], "Vector<i64> list = [1, 2, 3];", "list.extend(list);",
                    'Console.print(f"{list[0]} {list[1]} {list[2]} {list[3]} {list[4]} {list[5]}");',
                    "Vector<i64> none = [];", "none.extend(none);", "Console.print(none.length);")

    def test_a_push_counts_no_reference_to_the_storage_of_its_list(self):
        workspace = self.prints(["2"], "Vector<Node> list = [];", "list.push(Node());", "list.push(Node());",
                                "Console.print(list.length);", before="class Node { public Node? next = null; }")
        text = workspace.c("Library.Core.Vector", instances=True)
        body = text[text.index("Vector__push__1__Gallery__Program__Node__0__direct__(void *self__, Gallery__Program__Node * value__1) {"):]
        self.assertNotIn("Storage__1__Gallery__Program__Node__0__re", body[:body.index("\n}\n")])

    # Text

    def test_plain_values_end_without_a_step_for_each(self):
        workspace = self.workspace("Gallery")
        workspace.main("Vector<u8> bytes = [1, 2, 3];", "bytes.clear();", "Console.print(bytes.length);")
        self.assertEqual(["0"], workspace.output(workspace.build(jobs=4)))
        # Memory.destroy is generic. For bytes its first check returns before the loop.
        code = workspace.c("Library.Core.Memory.Memory", instances=True)
        self.assertRegex(code, r"destroy__1__u8__0\(uint8_t \* (\w+), int64_t \w+\) \{\s+"
                               r"if \(!\w+__holdsReferences__1__u8__0\(\1\)\) \{\s+return;\s+\}")
        self.assertRegex(code, r"holdsReferences__1__u8__0\(uint8_t \* (\w+)\) \{\s+"
                               r"return !btrc__copy__\(\1, \1, \(size_t\)0 \* sizeof\(uint8_t\)\);")
        self.assertRegex(code, r"bool btrc__copy__\([^)]+\) \{\s+if \(bytes__ > 0U\) \{\s+"
                               r"memmove\([^)]+\);\s+\}\s+return true;\s+\}")

    def prints_in_core(self, expected: list[str], code: str):
        """What this code prints as a function of Core, which alone can use a `TextWriter` by its name."""
        workspace = self.workspace("Gallery")
        (workspace.root / "Core" / "Shown.btrc").write_text(
            "import Library.Core.String;\nimport Library.Core.Text.TextWriter;\n\n"
            f"public void showInCore() {{\n{code}\n}}\n")
        workspace.write("Program.btrc", "import Library.Core.Shown;\n\nvoid main() { showInCore(); }\n")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), expected)

    def test_a_finished_text_never_changes(self):
        self.prints_in_core(["hello world", "helloXXXXXX", "hello world", "hello world!", "hello world"], """
        TextWriter one = TextWriter(64);
        one.append("hello");
        TextWriter two = one;
        one.append(" world");
        string text = one.finish();
        two.append("XXXXXX");
        Console.print(text);
        Console.print(two.finish());
        Console.print(one.finish());
        one.append("!");
        Console.print(one.finish());
        Console.print(text);
        """)

    def test_a_copy_of_a_writer_keeps_its_own_text_when_the_other_is_finished(self):
        self.prints_in_core(["hello", "helloXX", "hello", "helloXX!"], """
        TextWriter one = TextWriter(64);
        one.append("hello");
        TextWriter two = one;
        two.append("XX");
        string text = one.finish();
        Console.print(text);
        Console.print(two.finish());
        two.append("!");
        Console.print(text);
        Console.print(two.finish());
        """)

    # Threads

    def test_tasks_can_read_an_empty_list_and_a_finished_text(self):
        self.prints(["0", "0"], "Vector<i64> list = [];", "i64 before = Runtime.allocationCount();",
                    "MemoryRange<i64> one = list.memoryRange();", "MemoryRange<i64> two = list.memoryRange();",
                    "Console.print(Runtime.allocationCount() - before);", "Console.print(one.length + two.length);")
        workspace = self.workspace("Gallery")
        checked = workspace.root / "checked-cc"
        checked.write_text('#!/bin/sh\nexec cc -fsanitize=thread "$@"\n')
        checked.chmod(0o755)
        trial = subprocess.run([str(checked), "-x", "c", "-", "-o", str(workspace.root / "trial")], text=True,
                               input="int main(void) { return 0; }\n", capture_output=True)
        if trial.returncode or subprocess.run([str(workspace.root / "trial")], capture_output=True).returncode:
            self.skipTest("a program with ThreadSanitizer does not build or run here")
        with mock.patch.dict(os.environ, BTRC_CC=str(checked)):
            workspace.store = workspace.root / "store"
            workspace.main("i64 sum = 0;", "for (i64 i = 0; i < 200; i += 1) {", "\tVector<i64> list = [];",
                           "\tStringBuilder builder = StringBuilder();", '\tbuilder.append("hello");',
                           "\tstring text = builder.toString();", "\tTask<i64> one = spawn(() => list.memoryRange().length);",
                           "\tTask<i64> two = spawn(() => list.memoryRange().length + text.length);",
                           "\tsum += builder.toString().length + one.join() + two.join();", "}", "Console.print(sum);")
            result = workspace.build(jobs=4)
        self.assertEqual(result.diagnostics, [])
        ran = subprocess.run([str(result.executable)], capture_output=True, text=True)
        self.assertEqual((ran.stdout, ran.stderr[:2000]), ("2000\n", ""))


if __name__ == "__main__":
    unittest.main()
