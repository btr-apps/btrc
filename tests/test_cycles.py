"""Tests for Bacon-Rajan cycle collection, acyclic fast-path, and `@realtime` GC exclusion."""

from __future__ import annotations

import unittest

from test_language import Case


class CycleCase(Case):
    def prints(self, expected, *lines, before="", corpus="Gallery", **modules):
        return super().prints(expected, *lines, before=before, corpus=corpus, **modules)

    def reports_code(self, code, *lines, before="", contains="", corpus="Gallery", **modules):
        result = self.program(lines, before, corpus, modules).build()
        self.assertIsNone(result.executable)
        self.assertTrue(any(f"error {code}:" in d for d in result.diagnostics),
                        f"expected {code}, got {result.diagnostics}")
        if contains:
            self.assertTrue(any(contains in d for d in result.diagnostics),
                            f"expected {contains!r} in {result.diagnostics}")


class CycleCollection(CycleCase):
    def test_two_node_self_and_three_node_cycles_with_weak_clearing(self):
        before = """
class Node {
    public i64 id;
    public Node? next = null;
    public Node(i64 id) { self.id = id; }
    ~Node() { Console.print(self.id); }
}
"""
        self.prints(
            ["before", "1", "2", "freed2:2", "weak_cleared", "3", "freed1:1", "10", "11", "12", "freed3:3"],
            "@weak Node? spy = null;",
            "{",
            "    var a = Node(1);",
            "    var b = Node(2);",
            "    a.next = b;",
            "    b.next = a;",
            "    spy = a;",
            "}",
            'Console.print("before");',
            "i64 f2 = Runtime.collectCycles();",
            'Console.print(f"freed2:{f2}");',
            'if (spy == null) { Console.print("weak_cleared"); }',
            "{",
            "    var s = Node(3);",
            "    s.next = s;",
            "}",
            "i64 f1 = Runtime.collectCycles();",
            'Console.print(f"freed1:{f1}");',
            "{",
            "    var x = Node(10);",
            "    var y = Node(11);",
            "    var z = Node(12);",
            "    x.next = y;",
            "    y.next = z;",
            "    z.next = x;",
            "}",
            "i64 f3 = Runtime.collectCycles();",
            'Console.print(f"freed3:{f3}");',
            before=before,
        )

    def test_live_external_reference_and_live_shared_child_survive(self):
        before = """
class Node {
    public i64 id;
    public Node? next = null;
    public Node? child = null;
    public Node(i64 id) { self.id = id; }
    ~Node() { Console.print(self.id); }
}
"""
        self.prints(
            ["alive0:0", "still_alive:1", "1", "2", "freed_after:2", "shared_ok:99", "99"],
            "var shared = Node(99);",
            "{",
            "    Node? keep = null;",
            "    {",
            "        var a = Node(1);",
            "        var b = Node(2);",
            "        a.next = b;",
            "        b.next = a;",
            "        b.child = shared;",
            "        keep = a;",
            "    }",
            "    i64 c0 = Runtime.collectCycles();",
            '    Console.print(f"alive0:{c0}");',
            '    if (keep != null) { Console.print(f"still_alive:{keep.id}"); }',
            "    keep = null;",
            "    i64 c1 = Runtime.collectCycles();",
            '    Console.print(f"freed_after:{c1}");',
            "}",
            'Console.print(f"shared_ok:{shared.id}");',
            before=before,
        )

    def test_cycles_through_vector_map_tuple_optional_and_data_enum(self):
        before = """
enum Link {
    Empty,
    Hold(Node n)
}

class Node {
    public i64 id;
    public Vector<Node> kids = Vector<Node>();
    public Map<i64, Node> byId = Map<i64, Node>();
    public (Node, i64)? pair = null;
    public Link link = Link.Empty;
    public Node(i64 id) { self.id = id; }
    ~Node() { Console.print(self.id); }
}
"""
        self.prints(
            ["vec_done", "1", "map_done", "2", "tup_done", "3", "enum_done", "4"],
            "{",
            "    var n = Node(1);",
            "    n.kids.push(n);",
            "}",
            'Console.print("vec_done");',
            "Runtime.collectCycles();",
            "{",
            "    var n = Node(2);",
            "    n.byId[i64(0)] = n;",
            "}",
            'Console.print("map_done");',
            "Runtime.collectCycles();",
            "{",
            "    var n = Node(3);",
            "    n.pair = (n, i64(7));",
            "}",
            'Console.print("tup_done");',
            "Runtime.collectCycles();",
            "{",
            "    var n = Node(4);",
            "    n.link = Link.Hold(n);",
            "}",
            'Console.print("enum_done");',
            "Runtime.collectCycles();",
            before=before,
        )

    def test_cycles_through_closures_boxed_captures_and_bound_methods(self):
        before = """
class Agent {
    public i64 id;
    public Function<void()>? cb = null;
    public Agent(i64 id) { self.id = id; }
    public void ping() { i64 x = self.id; }
    // The compiler refuses `a.cb = ...` with a lambda that has `a`. It doesn't look into a call.
    public void keep(Function<void()> f) { self.cb = f; }
    ~Agent() { Console.print(self.id); }
}
"""
        self.prints(
            ["imm", "1", "box", "2", "bound", "3"],
            "{",
            "    var a = Agent(1);",
            "    a.keep(() => { i64 x = a.id; });",
            "}",
            'Console.print("imm");',
            "Runtime.collectCycles();",
            "{",
            "    Agent? b = Agent(2);",
            "    var target = b;",
            "    if (target != null) {",
            "        target.cb = () => { b = null; };",
            "    }",
            "}",
            'Console.print("box");',
            "Runtime.collectCycles();",
            "{",
            "    var c = Agent(3);",
            "    c.keep(c.ping);",
            "}",
            'Console.print("bound");',
            "Runtime.collectCycles();",
            before=before,
        )

    def test_auto_threshold_collection_and_acyclic_fast_path(self):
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
            ["auto_collected:true", "all_freed:600"],
            "var c = Counter();",
            "var p = Point(1, 2);",
            "for (i64 i = 0; i < 300; i += 1) {",
            "    var a = Ring(c);",
            "    var b = Ring(c);",
            "    a.next = b;",
            "    b.next = a;",
            "}",
            'Console.print(f"auto_collected:{c.count > 0}");',
            "Runtime.collectCycles();",
            'Console.print(f"all_freed:{c.count}");',
            before=before,
        )
        # Acyclic classes (Point, Counter) get NULL in slot 3 (`visit__`).
        c_code = workspace.c("Gallery.Program", instances=False)
        self.assertIn("Gallery__Program__Point__class__[] = {\n"
                      "\t{ .function = (void (*)(void))Gallery__Program__Point__finalize__ },\n"
                      "\t{ .function = (void (*)(void))Gallery__Program__Point__drop__ },\n"
                      "\t{ .data = Gallery__Program__Point__inherits__ },\n"
                      "\t{ .function = NULL },", c_code)
        self.assertIn("Gallery__Program__Ring__class__[] = {\n"
                      "\t{ .function = (void (*)(void))Gallery__Program__Ring__finalize__ },\n"
                      "\t{ .function = (void (*)(void))Gallery__Program__Ring__drop__ },\n"
                      "\t{ .data = Gallery__Program__Ring__inherits__ },\n"
                      "\t{ .function = (void (*)(void))Gallery__Program__Ring__visit__ },", c_code)

    def test_realtime_exclusion_and_blocking_effect_on_collect_cycles(self):
        before = """
class Node {
    public i64 val;
    public Node? next = null;
    public Node(i64 val) { self.val = val; }
}

@realtime i64 touchRt(Node a, bool early) {
    Node alias = a;
    if (early) {
        return alias.val + 1;
    }
    return alias.val + 2;
}
"""
        workspace = self.prints(
            ["11", "12", "0"],
            "var n = Node(10);",
            "Console.print(touchRt(n, true));",
            "Console.print(touchRt(n, false));",
            "Console.print(Runtime.collectCycles());",
            before=before,
        )
        c_code = workspace.c("Gallery.Program", instances=False)
        self.assertIn("btrc__rt_enter__();", c_code)
        self.assertIn("btrc__rt_leave__();", c_code)
        # Runtime.collectCycles() has @blocking(compute) -> forbidden in @realtime and @ui.
        self.reports_code("E0136", "", before="@realtime void bad() { Runtime.collectCycles(); }\n",
                          contains="blocks:compute")
        self.reports_code("E0136", "", before="@ui void bad() { Runtime.collectCycles(); }\n",
                          contains="blocks:compute")

    def test_private_field_subclass_tracing_realtime_deferred_free_and_resurrection(self):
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

@realtime void dropInRt(Holder h) {
    h.item = null;
}

class Vault {
    public Revive? saved = null;
    public Vault() {}
}

class Revive {
    public i64 id;
    public Revive? next = null;
    public Vault vault;
    public bool savePartner;
    public Revive(i64 id, Vault vault, bool savePartner) {
        self.id = id;
        self.vault = vault;
        self.savePartner = savePartner;
    }
    ~Revive() {
        Console.print(self.id);
        Revive? nxt = self.next;
        if (self.savePartner && nxt != null) {
            self.vault.saved = nxt;
            self.next = null;
        }
    }
}
"""
        workspace = self.prints(
            ["sub_ok", "rt_before", "77", "rt_after", "10", "20", "survived:20", "vault_cleared", "5"],
            # Subclass inheriting private strong RC field gets visit__ (not NULL).
            "{",
            "var sub = SecretSub(1);",
            "var sn = Node(5);",
            "sub.attach(sn);",
            'Console.print("sub_ok");',
            # Registered cyclic root dropped inside @realtime defers free lock-free until collectCycles().
            "var h = Holder(null);",
            "{ var rn = Node(77); h.item = rn; }",
            'Console.print("rt_before");',
            "dropInRt(h);",
            'if (Log.last != 0) { Console.print("freed in dropInRt"); }',
            "Runtime.collectCycles();",
            "Console.print(Log.last);",
            'Console.print("rt_after");',
            # Partner resurrection during cyclic destructor survives without UAF or double-finalization.
            "var v = Vault();",
            "{ var r1 = Revive(10, v, true); var r2 = Revive(20, v, false); r1.next = r2; r2.next = r1; }",
            "Runtime.collectCycles();",
            "Revive? sv = v.saved;",
            'if (sv != null) { Console.print(f"survived:{sv.id}"); }',
            "v.saved = null;",
            "Runtime.collectCycles();",
            'Console.print("vault_cleared");',
            "}",
            "Console.print(Log.last);",  # the end of `sub`, which has Node(5) in its private field
            before=before,
        )
        c_code = workspace.c("Gallery.Program", instances=False)
        self.assertIn("Gallery__Program__SecretSub__visit__", c_code)

    def test_cascading_realtime_deferred_roots_and_threshold_256_self_cycle(self):
        before = """
class Log { public static i64 before = 0; public static i64 last = 0; }
class Node {
    public i64 id;
    public Node? next = null;
    public Node(i64 id) { self.id = id; }
    ~Node() { if (self.id >= 900) { Log.before = Log.last; Log.last = self.id; } }
}
class Holder {
    public Node? a = null;
    public Holder(Node? a) { self.a = a; }
}
@realtime void clearInRt(Holder h) { h.a = null; }
"""
        self.prints(
            ["901", "902", "cascade_ok", "999", "thresh_ok"],
            # Cascading deferred free: a (root 0, 16U) owns b (root 1, 8U) -> no UAF.
            "var h = Holder(null);",
            "{ var a = Node(901); h.a = a; }",
            "{ var b = Node(902); var r = h.a; if (r != null) { r.next = b; } }",
            "clearInRt(h);",
            'if (Log.last != 0) { Console.print("freed in clearInRt"); }',
            "Runtime.collectCycles();",
            "Console.print(Log.before);",
            "Console.print(Log.last);",
            'Console.print("cascade_ok");',
            # 255 live roots + self-cycle hitting threshold 256 collects self-cycle (never leaks).
            "Vector<Node> keep = Vector<Node>(260);",
            "for (i64 i = 0; i < 255; i += 1) { var n = Node(i); keep.push(n); }",
            "{ var s = Node(999); s.next = s; }",
            "Runtime.collectCycles();",
            "Console.print(Log.last);",
            'Console.print("thresh_ok");',
            before=before,
        )

    def test_a_realtime_function_cannot_drop_an_object_that_prints_when_it_ends(self):
        self.reports_code("E0136", "dropInRt(Holder(Node(77)));", before="""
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
""", contains="this can drop the last reference to a 'Node'")


if __name__ == "__main__":
    unittest.main()
