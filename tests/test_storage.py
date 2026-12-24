"""What a container promises: its values end once, each destructor finds the container whole, and it takes no more
memory or time than it needs. And where the cycle collector starts, because it runs destructors too.
"""

import os
import subprocess
import unittest
from unittest import mock

from manifests import here
from test_build import Workspace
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

    def eager(self, corpus: str = "Gallery") -> Workspace:
        """A workspace whose cycle collector starts wherever it can, and not only after 256 possible cycles."""
        workspace = self.workspace(corpus)
        runtime = workspace.own_language() / "targets" / "c" / "runtime.btrd"
        text = runtime.read_text()
        for often, always, times in (("btrc__gc_threshold__ = 256;", "btrc__gc_threshold__ = 1;", 2),
                                     ("btrc__gc_threshold__ < 65536", "btrc__gc_threshold__ < 1", 1)):
            self.assertEqual(text.count(often), times)
            text = text.replace(often, always)
        runtime.write_text(text)
        return workspace

    def test_a_container_is_whole_wherever_a_destructor_can_run(self):
        workspace = self.eager("Containers")
        result = workspace.build(jobs=4)
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["done"])

    def test_the_collector_starts_only_where_an_object_or_a_function_value_is_made(self):
        workspace = self.eager()
        workspace.main("Ring ring = Ring(1);", "ring.next = ring;", "leave(2);", "Ring? other = ring.next;",
                       "other = null;", 'Console.print("released");', "ring = Ring(3);", 'Console.print("made");',
                       "leave(4);", "Function<bool()> get = () => ring.next == null;", "Console.print(get());",
                       before="""
        class Ring {
            public Ring? next = null;
            i64 id;
            public Ring(i64 id) { self.id = id; }
            ~Ring() { Console.print(self.id); }
        }
        void leave(i64 id) { Ring ring = Ring(id); ring.next = ring; }
        """)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["released", "2", "made", "1", "4", "true", "3"])

    def test_a_store_goes_to_the_object_that_was_there_before_the_value(self):
        workspace = self.eager()
        workspace.main('Swap("next", (o) => { o.a.next = Point(5); });',
                       'Swap("run", (o) => { Point two = o.b; o.a.run = () => two.id; });',
                       'Swap("add", (o) => { o.a.id += Point(5).id; });',
                       'Swap("spot", (o) => { o.a.spot.x += Point(5).id; });',
                       'Swap("property", (o) => { o.a.size += swapped(o).id; });',
                       'Swap("item", (o) => { o.a.items[0] += swapped(o).id; });',
                       'Swap("call", (o) => { o.a.next = swapped(o); });',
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
        class Lost {
            Lost? me = null;
            Function<void()> act;
            public Lost(Function<void()> act) { self.act = act; }
            public void lose() { self.me = self; }
            ~Lost() { try { Function<void()> act = self.act; act(); } catch (IError error) { } }
        }
        class Swap {
            public Swap(string name, Function<void(Two)> store) {
                Two two = Two();
                Console.print(name);
                Lost(() => { two.a = two.b; }).lose();
                store(two);
            }
        }
        Point swapped(Two two) { two.a = two.b; return Point(5); }
        i64 fails(Two two) { two.a = two.b; throw Error("no"); }
        """)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), [
            "next", "ends 1 0 true false", "ends 2 0 false false", "run", "ends 1 0 false true", "ends 2 0 false false",
            "add", "ends 6 0 false false", "ends 2 0 false false", "spot", "ends 1 5 false false", "ends 2 0 false false",
            "property", "ends 6 0 false false", "ends 2 0 false false", "item", "ends 1 0 false false",
            "ends 2 0 false false", "call", "ends 1 0 true false", "ends 2 0 false false", "throws", "ends 1 0 false false",
            "ends 2 0 false false", "ends 1 0 true false", "variable: 2 0 false false", "ends 2 0 false false"])

    def test_a_collection_that_finds_nothing_to_look_at_is_not_due_any_more(self):
        workspace = self.workspace("Gallery")
        runtime = workspace.own_language() / "targets" / "c" / "runtime.btrd"
        look = "size_t nroots__ = btrc__gc_count__;"
        text = runtime.read_text()
        self.assertEqual(text.count(look), 1)
        runtime.write_text(text.replace(look, look + '\\n\\t\\tputs(\\"looks\\");').replace(
            '"stdlib.h")\nhelper gcImpl', '"stdio.h", "stdlib.h")\nhelper gcImpl'))
        workspace.main("fill();", 'Console.print("made");',
                       "for (i64 i = 0; i < 10; i += 1) { Ring ring = Ring(); ring.id = i; }", before="""
        class Ring { public Ring? next = null; public i64 id = 0; }
        void fill() {
            Vector<Ring> rings = Vector<Ring>(700);
            for (i64 i = 0; i < 700; i += 1) { rings.push(Ring()); }
            for (i64 i = 0; i < 700; i += 1) { Ring ring = rings[i]; ring.id = i; }
        }
        """)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        printed = workspace.output(result)
        self.assertEqual(printed[printed.index("made"):], ["made", "looks", "looks"])  # the second when it ends

    def test_a_cycle_that_a_destructor_leaves_gets_its_own_destructors(self):
        self.prints(["3", "2", "1", "0", "none"], "Ring(3).close();",
                    "for (i64 i = 0; i < 4; i += 1) { Runtime.collectCycles(); }", 'Console.print("none");', before="""
        class Ring {
            Ring? same = null;
            i64 left;
            public Ring(i64 left) { self.left = left; }
            public void close() { self.same = self; }
            ~Ring() {
                Console.print(self.left);
                if (self.left > 0) { Ring(self.left - 1).close(); }
            }
        }
        """)

    def test_an_object_made_in_a_destructor_starts_no_collection_inside_the_one_that_runs(self):
        workspace = self.eager()
        workspace.main("for (i64 i = 0; i < 20; i += 1) { Ring.leave(3); }", "Runtime.collectCycles();",
                       'Console.print(f"{Ring.ended > 20} {Ring.most}");', before="""
        class Ring {
            public static i64 ended = 0;
            public static i64 most = 0;
            static i64 running = 0;
            Ring? same = null;
            i64 left;
            public Ring(i64 left) { self.left = left; }
            public static void leave(i64 left) { Ring ring = Ring(left); ring.same = ring; }
            ~Ring() {
                Ring.running += 1;
                Ring.most = Math.max(Ring.most, Ring.running);
                Ring.ended += 1;
                for (i64 i = 0; i < 3; i += 1) { if (self.left > 0) { Ring.leave(self.left - 1); } }
                Ring.running -= 1;
            }
        }
        """)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["true 1"])

    def test_garbage_in_containers_only_is_collected_as_it_is_made(self):
        self.prints(["true", "0"], "i64 few = most(2000);", "Console.print(most(20000) <= few * 2);",
                    "Runtime.collectCycles();", "Console.print(Count.made - Count.ended);", before=COUNTED + """
        class Node { public Vector<Node> next = []; public Map<i64, Leaf> leaves = {}; }
        i64 most(i64 rounds) {
            Count.most = 0;
            for (i64 i = 0; i < rounds; i += 1) {
                Node one = Node();
                Node two = Node();
                one.leaves[i] = Leaf();
                one.next.push(two);
                two.next.push(one);
            }
            return Count.most;
        }
        """)

    def test_what_a_destructor_of_a_cycle_stores_ends_with_the_cycle(self):
        self.prints(["10 0"], "for (i64 i = 0; i < 5; i += 1) { pair(); }", "Runtime.collectCycles();",
                    'Console.print(f"{Count.made} {Count.made - Count.ended}");', before=COUNTED + """
        class Node {
            public Vector<Leaf> leaves = [];
            public Node? other = null;
            ~Node() { try { self.leaves.push(Leaf()); } catch (IError error) {} }
        }
        void pair() { Node one = Node(); Node two = Node(); one.other = two; two.other = one; }
        """)

    def test_what_a_destructor_adds_to_its_own_cycle_ends_with_it(self):
        self.prints(["3 0", "41 0", "2 0"], *(
            f"{name}(true).join(); for (i64 i = 0; i < 2; i += 1) {{ Runtime.collectCycles(); }} Count.show();"
            for name in ("Few", "Many", "Boxed")), before=COUNTED + """
        class Few {
            Vector<Few> all = [];
            bool first;
            Leaf leaf = Leaf();
            public Few(bool first) { self.first = first; }
            public void join() { self.all.push(self); }
            ~Few() {
                try { if (self.first) { for (i64 i = 0; i < 2; i += 1) { self.all.push(Few(false)); } } } catch (IError e) { }
            }
        }
        class Many {
            Vector<Many> all = [];
            bool first;
            Leaf leaf = Leaf();
            public Many(bool first) { self.first = first; }
            public void join() { self.all.push(self); }
            ~Many() {
                try { if (self.first) { for (i64 i = 0; i < 40; i += 1) { self.all.push(Many(false)); } } } catch (IError e) { }
            }
        }
        class Box { Boxed inside; Leaf leaf = Leaf(); public Box(Boxed inside) { self.inside = inside; } }
        class Boxed {
            Boxed? same = null;
            Box? box = null;
            Leaf leaf = Leaf();
            public Boxed(bool first) { }
            public void join() { self.same = self; }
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

    @unittest.expectedFailure  # a realtime function never makes an object a candidate for the collector: phase 2
    def test_a_cycle_that_a_realtime_function_drops_is_found(self):
        self.prints(["1 0"], "Player player = Player();", "player.fill();", "Runtime.collectCycles();", "player.drop();",
                    "Runtime.collectCycles();", "Count.show();", before=COUNTED + """
        class Voice { public Voice? me = null; Leaf leaf = Leaf(); }
        class Player {
            Voice? one = null;
            public void fill() { Voice voice = Voice(); voice.me = voice; self.one = voice; }
            @realtime public void drop() { self.one = null; }
        }
        """)

    @unittest.expectedFailure  # each destructor ends the next object while it runs, so the stack grows: phase 2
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

    def test_a_destructor_in_a_cycle_finds_what_its_container_has(self):
        for container, put, take in (
                ("Pools.SlabPool", "ME.peers.acquire(OTHER);", "Node? taken = self.peers.release(0);"),
                ("Pools.SlotPool", "{ var (slot, turn) = ME.peers.acquireSlot(7); ME.peers.commit(slot, turn, OTHER); }",
                 "Node? taken = self.peers.payloadOf(0); self.peers.releaseSlot(0);"),
                ("Pools.RingWindow", "ME.peers.push(OTHER);", "Node? taken = self.peers.newest(); self.peers.clear();"),
                ("Collections.Deque", "ME.peers.pushBack(OTHER);", "Node? taken = self.peers.popFront();"),
                ("Collections.HandleTable", "ME.peers.insert(OTHER);",
                 "Node? taken = self.peers.remove(self.peers.handleAt(0));")):
            name = container.partition(".")[2]
            both = (put + " " + put.replace("ME", "two").replace("OTHER", "one")).replace("ME", "one").replace("OTHER", "two")
            with self.subTest(name):
                self.prints(["20 true", "0"], "for (i64 i = 0; i < 10; i += 1) { pair(); }", "Runtime.collectCycles();",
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
        void pair() {{ Node one = Node(1); Node two = Node(2); {both} }}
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

    def test_a_push_does_not_make_the_collector_look_at_the_list_again(self):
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
        code = "\n".join(each.read_text() for each in (workspace.package / "build" / here()).rglob("*.c"))
        self.assertIn("uint8_t *", code)
        self.assertNotRegex(code, r"destroy\w*\(uint8_t \*")

    def test_a_finished_text_never_changes(self):
        self.prints(["hello world", "helloXXXXXX", "hello world", "hello world!", "hello world"], """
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
        self.prints(["hello", "helloXX", "hello", "helloXX!"], """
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
