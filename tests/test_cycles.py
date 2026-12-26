"""Objects that keep each other: a debug build lists them when the program ends, with what ends each ring. And what ends by
itself: an object without references, also one that realtime code lets go of.
"""

from __future__ import annotations

import os
import unittest

from test_build import run_program
from test_language import Case

NODE = """class Node {
    public i64 id;
    public Node? next = null;
    public Node? child = null;
    @weak public Node? back = null;
    public Node(i64 id) { self.id = id; }
    ~Node() { Console.print(self.id); }
}
"""


class CycleCase(Case):
    def prints(self, expected, *lines, before="", corpus="Gallery", **modules):
        return super().prints(expected, *lines, before=before, corpus=corpus, **modules)


class Report(CycleCase):
    def test_two_nodes_one_and_three_and_the_same_with_a_weak_field(self):
        # `main` begins in line 9, so the first ring is made in line 10.
        self.leaves(["1 x Node.next -> Node.next -> Node", "made at Program.btrc:10; '@weak' on Node.next ends this",
                     "2 x Node.next -> Node", "made at Program.btrc:11; '@weak' on Node.next ends this",
                     "1 x Node.next -> Node.next -> Node.next -> Node",
                     "made at Program.btrc:12; '@weak' on Node.next ends this"],
                    "{ Node a = Node(1); Node b = Node(2); a.next = b; b.next = a; }",
                    "for (i64 i = 0; i < 2; i += 1) { Node s = Node(3); s.next = s; }",
                    "{ Node x = Node(10); Node y = Node(11); Node z = Node(12); x.next = y; y.next = z; z.next = x; }",
                    'Console.print("end");', printed=["end"], before=NODE)
        self.leaves([], "@weak Node? spy = null;",
                    "{ Node a = Node(1); Node b = Node(2); a.next = b; b.back = a; spy = b; Console.print(b.back != null); }",
                    "Console.print(spy == null);", printed=["true", "1", "2", "true"], before=NODE)

    def test_what_a_ring_has_beside_it_is_no_part_of_it(self):
        self.leaves(["1 x Node.next -> Node.next -> Node", "made at Program.btrc:11; '@weak' on Node.next ends this"],
                    "Node shared = Node(99);",
                    "{ Node a = Node(1); Node b = Node(2); a.next = b; b.next = a; b.child = shared; a.child = Node(3); }",
                    'Console.print(f"shared {shared.id}");', printed=["shared 99"], before=NODE)

    def test_through_what_a_field_can_have(self):
        """Only a field that has the object itself can be @weak. Out of anything else it has to be taken."""
        kinds = (("Node.all -> Vector<Node>", "n.all.push(n);", "taking it out of Node.all"),
                 ("Node.byId -> Map<i64, Node>", "n.byId[1] = n;", "taking it out of Node.byId"),
                 ("Node.two", "n.two = (n, 7);", "taking it out of Node.two"),
                 ("Node.link", "n.link = Link.Hold(n);", "taking it out of Node.link"),
                 ("Node.pair.node", "n.pair.node = n;", "'@weak' on Node.pair.node"),
                 ("Node.array", "n.array = [n];", "taking it out of Node.array"))
        self.leaves([line for at, (way, _, end) in enumerate(kinds) for line in (
            f"1 x {way} -> Node", f"made at Program.btrc:{13 + at}; {end} ends this")],
            *(f"{{ Node n = Node(); {code} }}" for _, code, _ in kinds), before="""enum Link { Empty, Hold(Node node) }
struct Pair { public i64 n = 0; public Node? node = null; }
class Node {
    public Vector<Node> all = [];
    public Map<i64, Node> byId = {};
    public (Node, i64)? two = null;
    public Link link = Link.Empty;
    public Pair pair = Pair();
    public Node[1]? array = null;

}
""")

    def test_through_functions_shared_variables_and_bound_methods(self):
        agent = """class Agent {
    public Function<void()>? cb = null;
    public i64 id = 0;
    public void ping() { self.id += 1; }
    // The compiler refuses `a.cb = ...` with a lambda that has `a`. It doesn't look into a call.
    public void keep(Function<void()> f) { self.cb = f; }
}
"""
        function = "Agent.cb -> the function at Program.btrc:{0} -> {1}Agent".format
        self.leaves([line for at, between in ((9, ""), (10, "a variable that a function takes -> "), (11, "")) for line in (
            f"1 x {function(at, between)}",
            f"made at Program.btrc:{at}; '@weak' in the function at Program.btrc:{at} ends this")],
            "{ Agent a = Agent(); a.keep(() => { a.id += 1; }); }",
            "{ Agent? b = Agent(); Agent? target = b; if (target != null) { target.cb = () => { b = null; }; } }",
            "{ Agent c = Agent(); c.keep(c.ping); }",
            "{ Agent d = Agent(); d.keep(() => { @weak(d)?.ping(); }); }", before=agent)

    def test_many_rings_are_one_line_for_each_kind(self):
        """The field that points back to the older object is the one to change, however many there are."""
        self.leaves(["2 x View.children -> Vector<View> -> View.parent -> View",
                     "made at Program.btrc:7; '@weak' on View.parent ends this",
                     "1 x More.me -> More", "made at Program.btrc:15; '@weak' on More.me ends this"],
                    "tree();", "tree();", "More more = More();", "more.attach(View());", "more.me = more;", before="""class View {
    public View? parent = null;
    public Vector<View> children = [];
    public void add(View child) { self.children.push(child); child.parent = self; }
}
void tree() {
    View root = View();
    for (i64 i = 0; i < 100; i += 1) { View one = View(); root.add(one); one.add(View()); }
}
class Secret { View? view = null; public void attach(View view) { self.view = view; } }
class More extends Secret { public More? me = null; }
""")

    def test_what_an_initial_value_makes_is_from_its_line(self):
        """The value of a field and of a parameter that a call leaves out stands outside of every statement."""
        rings = "".join(f"class Ring{i} {{ public Ring{i}? me = null; public Ring{i}() {{ self.me = self; }} }}\n" for i in range(5))
        self.leaves([line for ring, at in ((0, 7), (1, 8), (2, 9), (3, 12), (4, 14)) for line in (
            f"1 x Ring{ring}.me -> Ring{ring}", f"made at Program.btrc:{at}; '@weak' on Ring{ring}.me ends this")],
            "Child child = Child();", "Part part = Part();", "take();", before=rings + """class Parent {
    public Ring0 first = Ring0();
    @weak public Ring1? second = Ring1();
    public Vector<Ring2> all = [Ring2()];
}
class Child extends Parent { public i64 more = 0; }
struct Part { public Ring3 ring = Ring3(); }
void take(
    Ring4 given = Ring4()) {}
""")

    def test_places_in_and_after_statements_of_several_lines(self):
        self.leaves(["1 x Loop.work -> the function at Program.btrc:9 -> Loop",
                     "made at Program.btrc:6; '@weak' in the function at Program.btrc:9 ends this",
                     "1 x Loop.me -> Loop", "made at Program.btrc:12; '@weak' on Loop.me ends this"], """Loop two = Loop();
    two.keep(
        1,
        () => {
            two.n += 1;
        });
    Loop one = Loop();
    one.me = one;""", before="""class Loop {
    public Loop? me = null; public Function<void()>? work = null; public i64 n = 0;
    public void keep(i64 n, Function<void()> work) { self.n = n; self.work = work; }
}
""")

    def test_a_thread_has_nothing_of_the_program_once_its_task_is_over(self):
        """Each thread pauses where the program could go on without it: before it lets go of its closure, and after it has said
        that it is over. So a program that ends meanwhile finds what the thread still has, every time."""
        for name, printed, lines in (
                ("joined", ["5"], ("i64 n = 4;", "Task<i64> t = spawn(() => n + 1);", "Console.print(t.join());")),
                ("waited", ["1"], ("Vector<i64> n = [4];", "VoidTask t = spawn(() => { Console.print(n.length); });",
                                   "t.waitFor(5000000000);")),
                ("dropped", ["1", "true"], ("Vector<i64> n = [4];", "i64 from = Clock.monotonicNanos();",
                                            "spawn(() => { Console.print(n.length); });", "Clock.sleepMillis(200);",
                                            "Console.print(Clock.monotonicNanos() > from);")),
                ("detached", ["end"], ("Vector<i64> n = [4];", "spawn(() => { Clock.sleepMillis(20000 * n.length); }).detach();",
                                       "Clock.sleepMillis(100);", 'Console.print("end");'))):
            with self.subTest(name):
                workspace = self.program(lines, "import Library.Core.Time.Clock;\n", "Gallery", {})
                runtime = workspace.own_language() / "targets" / "c" / "runtime.btrd"
                text = runtime.read_text()
                pause = "(void)nanosleep(&(struct timespec){{ .tv_nsec = 400000000 }}, NULL);"
                for place in ("{helper.release}(thread__.entry__);", "{helper.wake}(thread__.over__, true);"):
                    self.assertEqual(text.count(place), 1)
                    text = text.replace(place, f"{pause} {place} {pause}")
                runtime.write_text(text)
                result = workspace.build(profile="debug")
                self.assertEqual(result.diagnostics, [])
                ran = run_program(result.executable, env={**os.environ, "BTRC_REPORT": "fail"})
                self.assertEqual((ran.stdout.splitlines(), ran.stderr, ran.returncode), (printed, "", 0))

    def test_no_other_build_lists_anything(self):
        workspace = self.program(("Node a = Node(1);", "a.next = a;"), NODE, "Gallery", {})
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        ran = run_program(result.executable, env={**os.environ, "BTRC_REPORT": "fail"})
        self.assertEqual((ran.stdout, ran.stderr, ran.returncode), ("", "", 0))


class Ends(CycleCase):
    def test_a_class_without_references_has_nothing_to_visit(self):
        before = """
class Point {
    public i64 x;
    public i64 y;
    public Point(i64 x, i64 y) { self.x = x; self.y = y; }
}

class Counter {
    public i64 count = 0;
    public Counter() {}
}

class Ring {
    public Counter counter;
    public Ring? next = null;
    public Ring(Counter counter) { self.counter = counter; }
    ~Ring() { self.counter.count += 1; }
}
"""
        workspace = self.prints(
            ["3 600"],
            "var c = Counter();",
            "var p = Point(1, 2);",
            "for (i64 i = 0; i < 300; i += 1) {",
            "    var a = Ring(c);",
            "    var b = Ring(c);",
            "    a.next = b;",
            "}",
            'Console.print(f"{p.x + p.y} {c.count}");',
            before=before,
        )
        # `Point` has NULL in slot 3, where `Ring` has its function `visit__`.
        c_code = workspace.c("Gallery.Program", instances=False)
        self.assertIn("btrc__once__(Gallery__Program__Point__class__)[] = {\n"
                      "\t{ .function = (void (*)(void))Gallery__Program__Point__finalize__ },\n"
                      "\t{ .function = (void (*)(void))Gallery__Program__Point__drop__ },\n"
                      "\t{ .data = Gallery__Program__Point__inherits__ },\n"
                      "\t{ .function = NULL },", c_code)
        self.assertIn("btrc__once__(Gallery__Program__Ring__class__)[] = {\n"
                      "\t{ .function = (void (*)(void))Gallery__Program__Ring__finalize__ },\n"
                      "\t{ .function = (void (*)(void))Gallery__Program__Ring__drop__ },\n"
                      "\t{ .data = Gallery__Program__Ring__inherits__ },\n"
                      "\t{ .function = (void (*)(void))Gallery__Program__Ring__visit__ },", c_code)

    def test_a_realtime_function_marks_where_it_begins_and_ends(self):
        before = """
class Ends { public static i64 count = 0; }
class Node {
    public i64 val;
    public Node? next = null;
    public i64 during = -1;
    public Node(i64 val) { self.val = val; }
    ~Node() { Ends.count += 1; }
}

@realtime i64 touchRt(Node a, bool early) {
    Node alias = a;
    alias.next = null;
    a.during = Ends.count;
    if (early) {
        return alias.val + 1;
    }
    return alias.val + 2;
}
"""
        workspace = self.prints(["11 0 1", "12 1 2"], "var n = Node(10);",
                                "n.next = Node(1);", "i64 first = touchRt(n, true);",
                                'Console.print(f"{first} {n.during} {Ends.count}");',
                                "n.next = Node(2);", "i64 second = touchRt(n, false);",
                                'Console.print(f"{second} {n.during} {Ends.count}");', before=before)
        c_code = workspace.c("Gallery.Program", instances=False)
        self.assertIn("btrc__rt_enter__();", c_code)
        self.assertIn("btrc__rt_leave__();", c_code)

    def test_private_fields_of_a_parent_what_realtime_code_drops_and_an_object_that_a_destructor_saves(self):
        # A @realtime function can't drop what prints when it ends, so main prints what a Node wrote down.
        before = """
class Log { public static i64 last = 0; }

class Node {
    public i64 id;
    public Node? next = null;
    public Node(i64 id) { self.id = id; }
    ~Node() { Log.last = self.id; }
}

class SecretBase {
    private Node? secret = null;
    public SecretBase() {}
    public void attach(Node n) { self.secret = n; }
}

class SecretSub extends SecretBase {
    public i64 tag;
    public SecretSub(i64 tag) { super(); self.tag = tag; }
}

class Holder {
    public Node? item = null;
    public Holder(Node? item) { self.item = item; }
}

/// Gives the last node that ended while it runs.
@realtime i64 dropInRt(Holder h) {
    h.item = null;
    return Log.last;
}

class Vault {
    public Revive? saved = null;
    public Vault() {}
}

class Revive {
    public i64 id;
    public Revive? next = null;
    public Vault vault;
    public Revive(i64 id, Vault vault) { self.id = id; self.vault = vault; }
    ~Revive() {
        Console.print(self.id);
        self.vault.saved = self.next;
    }
}
"""
        workspace = self.prints(
            ["0", "77", "10", "survived:20", "20", "vault_cleared", "5"],
            "{",
            "SecretSub sub = SecretSub(1);",
            "{ Node sn = Node(5); sub.attach(sn); }",
            # The node ends where the realtime function returns to code that isn't.
            "Holder h = Holder(null);",
            "{ Node rn = Node(77); h.item = rn; }",
            "Console.print(dropInRt(h));",
            "Console.print(Log.last);",
            # The destructor of the first one saves the second, which ends once, later.
            "Vault v = Vault();",
            "{ Revive r1 = Revive(10, v); r1.next = Revive(20, v); }",
            "Revive? sv = v.saved;",
            'if (sv != null) { Console.print(f"survived:{sv.id}"); }',
            "sv = null;",
            "v.saved = null;",
            'Console.print("vault_cleared");',
            "}",
            "Console.print(Log.last);",  # the end of `sub`, which has Node(5) in its private field
            before=before,
        )
        c_code = workspace.c("Gallery.Program", instances=False)
        self.assertIn("Gallery__Program__SecretSub__visit__", c_code)

    def test_a_chain_that_realtime_code_drops_ends_in_order(self):
        self.prints(["0 901 902"], "Holder h = Holder();",
                    "{ Node a = Node(901); a.next = Node(902); h.a = a; }",
                    "i64 inside = clearInRt(h);",
                    'Console.print(f"{inside} {Log.before} {Log.last}");', before="""
class Log { public static i64 before = 0; public static i64 last = 0; }
class Node {
    public i64 id;
    public Node? next = null;
    public Node(i64 id) { self.id = id; }
    ~Node() { Log.before = Log.last; Log.last = self.id; }
}
class Holder { public Node? a = null; }
@realtime i64 clearInRt(Holder h) { h.a = null; return Log.last; }
""")

    def test_an_object_that_prints_when_it_ends_does_so_after_the_realtime_code_that_drops_it(self):
        self.prints(["77", "1"], "dropInRt(Holder(Node(77)));", "Console.print(i64(1));", before="""
class Node {
    public i64 id;
    public Node(i64 id) { self.id = id; }
    ~Node() { Console.print(self.id); }
}
class Holder {
    public Node? item = null;
    public Holder(Node? item) { self.item = item; }
}
@realtime void dropInRt(Holder h) {
    h.item = null;
}
""")


if __name__ == "__main__":
    unittest.main()
