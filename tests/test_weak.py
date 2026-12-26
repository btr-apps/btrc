"""Tests for atomic ARC and `@weak` optional heap-object fields and locals."""

from __future__ import annotations

import unittest

from test_language import Case


class WeakCase(Case):
    def prints(self, expected, *lines, before="", corpus="Gallery", **modules):
        return super().prints(expected, *lines, before=before, corpus=corpus, **modules)

    def reports_code(self, code, *lines, before="", contains="", corpus="Gallery", **modules):
        result = self.program(lines, before, corpus, modules).build()
        self.assertIsNone(result.executable)
        self.assertTrue(result.diagnostics, f"expected {code}, got clean build")
        self.assertTrue(any(f"error {code}:" in d for d in result.diagnostics),
                        f"expected {code}, got {result.diagnostics}")
        if contains:
            self.assertTrue(any(contains in d for d in result.diagnostics),
                            f"expected {contains!r} in {result.diagnostics}")


class WeakReferences(WeakCase):
    def test_back_pointer_breaks_cycle_and_expires_on_drop(self):
        before = """
class Album {
    public string title;
    public Track? first = null;
    public Album(string title) { self.title = title; }
    ~Album() { Console.print(self.title); }
}

class Track {
    public string name;
    @weak public Album? album = null;
    public @weak Album? backup = null;
    public Track(string name) { self.name = name; }
    ~Track() { Console.print(self.name); }
}
"""
        self.prints(
            ["live:Kind of Blue", "backup:Kind of Blue", "Kind of Blue", "expired", "So What"],
            'var track = Track("So What");',
            "{",
            '    var album = Album("Kind of Blue");',
            "    album.first = track;",
            "    track.album = album;",
            "    track.backup = album;",
            "    var a = track.album;",
            '    if (a != null) { Console.print(f"live:{a.title}"); }',
            '    string bt = track.backup.title || "none";',
            '    Console.print(f"backup:{bt}");',
            "}",
            'if (track.album == null && track.backup == null) { Console.print("expired"); }',
            before=before,
        )

    def test_whether_two_fields_have_the_same_object(self):
        # A weak field reads as null once its object is gone, and a call beside an operand can take that operand's object
        # away and make another one, which can get the same address.
        self.prints(
            ["true true false", "true true false", "ends 2", "false false true", "true true", "ends 1", "false 3",
             "ends 3", "false 4", "ends 4", "ends 5"], """Holder all = Holder();
	Item one = Item(1);
	all.kept = one;
	{
		Item two = Item(2);
		all.last = two;
		Console.print(f"{all.last === two} {two === all.last} {all.last === one}");
		Console.print(f"{all.last === all.last} {all.last !== all.kept} {all.last === all.none}");
	}
	Console.print(f"{all.last === one} {all.kept === all.last} {all.last === all.none}");
	Console.print(f"{all.none === all.last} {all.kept === one}");
	one = Item(5);
	bool same = all.kept === all.replace(3);
	Console.print(f"{same} {all.kept.n || 0}");
	same = all.replace(4) !== all.kept;
	Console.print(f"{same} {all.kept.n || 0}");
	all.kept = null;""", before="""class Item {
	public i64 n;
	private string end;
	public Item(i64 n) { self.n = n; self.end = f"ends {n}"; }
	~Item() { Console.print(self.end); }
}

class Holder {
	public Item? kept = null;
	public Item? none = null;
	@weak public Item? last = null;
	public Holder() {}
	public Item? replace(i64 n) {
		self.kept = null;
		self.kept = Item(n);
		return self.kept;
	}
}
""")

    def test_a_structure_with_a_weak_field_keeps_nothing_alive(self):
        # In a list, a map, a field, an array, a closure and on other threads, copied and replaced.
        self.prints(
            ["ends 2", "alive 3 of 5", "true 1", "1 51", "ends 4", "true", "ends 5", "1 1 1 1", "6", "ends 6", "true",
             "1000", "ends 1"], """Owner own = Owner(1);
	Vector<Weak> all = [Weak(own), Weak(Owner(2)), Weak(null)];
	all.push(given(own));
	all.push(all[0]);
	i64 alive = 0;
	for each in all { if (each.value != null) { alive += 1; } }
	Console.print(f"alive {alive} of {all.length}");
	all[1] = Weak(own);
	all[0].value = null;
	Console.print(f"{all[0].value == null} {all[1].value.n || -1}");
	Vector<Private> many = [];
	for (i64 i = 0; i < 100; i += 1) { many.push(Private(own, i)); }
	many.removeAt(3);
	Console.print(f"{many[50].get().n || -1} {many[50].at}");
	Map<i64, Generic<Owner>> byNumber = {1: Generic<Owner>(own)};
	Both both = Both(own);
	both.take(Owner(4));
	Console.print(f"{both.weak == null}");
	both.take(own);
	Both copy = both;
	Holder holder = Holder(own);
	holder.both[0].take(Owner(5));
	holder.both[0].take(own);
	Function<i64()> read = () => copy.weak.n || -1;
	Console.print(f"{read()} {holder.weak.value.n || -1} {holder.both[0].weak.n || -1} {byNumber[1].value.n || -1}");
	Weak last = Weak(null);
	{ Owner short = Owner(6); last = Weak(short); Console.print(last.value.n || -1); }
	Console.print(last.value == null);
	Atomic<i64> sum = Atomic<i64>(0);
	Vector<i64> numbers = [];
	for (i64 i = 0; i < 1000; i += 1) { numbers.push(i); }
	parallel for i in numbers { Weak mine = Weak(own); Weak other = mine; if (other.value != null) { sum.add(1); } }
	Console.print(sum.get());""", before="""import Library.Core.Concurrency.Atomic;
class Owner { public i64 n = 3; public Owner(i64 n) { self.n = n; } ~Owner() { try { Console.print(f"ends {self.n}"); } catch (IError e) {} } }
struct Weak { @weak public Owner? value; }
struct Private { @weak private const Owner? value; public i64 at; public Private(Owner? value, i64 at) { self.value = value; self.at = at; } public Owner? get() { return self.value; } }
struct Both { public Owner strong; @weak public Owner? weak = null; @mut public void take(Owner? other) { self.weak = other; } }
struct Generic<T : object> { @weak public const T? value; }
class Holder { public Weak weak; public Both[2] both; public Holder(Owner a) { self.weak = Weak(a); self.both = [Both(a), Both(a, a)]; } }
Weak given(Owner one) { Weak made = Weak(one); Weak same = made; return same; }
""")

    def test_weak_local_promotion_optional_chain_and_temporary_expiry(self):
        before = """
class Node {
    public string label;
    public Node(string label) { self.label = label; }
    public string describe() { return f"node:{self.label}"; }
    ~Node() { Console.print(self.label); }
}
"""
        self.prints(
            ["node:A", "A", "A", "A", "none", "fallback", "temp", "temp_expired", "fallback", "end"],
            "@weak Node? ref = null;",
            "{",
            '    var n = Node("A");',
            "    ref = n;",
            '    Console.print(ref?.describe() || "none");',
            '    Console.print(ref.label || "none");',
            "    var strong = ref;",
            "    if (strong != null) { Console.print(strong.label); }",
            "}",
            'Console.print(ref?.describe() || "none");',
            'var fb = ref || Node("fallback");',
            "Console.print(fb.label);",
            '@weak Node? ephemeral = Node("temp");',
            'if (ephemeral == null) { Console.print("temp_expired"); }',
            'fb = Node("end");',
            before=before,
        )

    def test_weak_cleared_before_destructor_runs(self):
        before = """
class Spy {
    @weak public Box? selfRef = null;
    public Spy() {}
}

class Box {
    public string tag;
    public Spy spy;
    public Box(string tag, Spy spy) { self.tag = tag; self.spy = spy; }
    ~Box() {
        Console.print(self.tag);
        Console.print(self.spy.selfRef == null ? "dtor_sees_null" : "dtor_sees_live");
    }
}
"""
        self.prints(
            ["live", "x", "dtor_sees_null"],
            "var spy = Spy();",
            "{",
            '    var b = Box("x", spy);',
            "    spy.selfRef = b;",
            '    Console.print(spy.selfRef != null ? "live" : "null");',
            "}",
            before=before,
        )

    def test_weak_cross_module_throwing_init_and_generic_method(self):
        lib = """
public class Target {
    public string name;
    public Target(string name) { self.name = name; }
    ~Target() { Console.print(self.name); }
}

public class Holder {
    @weak public Target? ref = null;
    public Holder() {}
}

public class WeakBox<T : object> {
    @weak public T? item = null;
    public WeakBox(T? v) { self.item = v; }
    public T? get() { return self.item; }
}
"""
        before = """
import Gallery.Lib;

Target? maybeMake(bool fail) {
    if (fail) { throw Error("boom"); }
    return Target("ok");
}
"""
        self.prints(
            ["t1", "t1", "t1", "gone", "caught:boom", "ok", "ok_expired"],
            "var h = Holder();",
            "var wb = WeakBox<Target>(null);",
            "{",
            '    var t = Target("t1");',
            "    h.ref = t;",
            "    wb.item = t;",
            '    Console.print(h.ref.name || "gone");',
            '    Console.print(wb.get().name || "gone");',
            "}",
            'Console.print(h.ref.name || "gone");',
            "try {",
            "    @weak Target? bad = maybeMake(true);",
            '    Console.print(bad.name || "unreachable");',
            "} catch (Error e) {",
            '    Console.print(f"caught:{e.message()}");',
            "}",
            "@weak Target? eph = maybeMake(false);",
            'if (eph == null) { Console.print("ok_expired"); }',
            before=before,
            Lib=lib,
        )

    def test_weak_interface_inheritance_uninitialized_and_generic(self):
        before = """
interface ILabeled {
    string label();
}

class Item implements ILabeled {
    public string text;
    public Item(string text) { self.text = text; }
    public string label() { return self.text; }
    ~Item() { Console.print(self.text); }
}

class BaseRef {
    @weak public ILabeled? target;
    public BaseRef(ILabeled? target) { self.target = target; }
}

class SubRef extends BaseRef {
    public SubRef(ILabeled? target) { super(target); }
}

class WeakBox<T : object> {
    @weak public T? value = null;
    public WeakBox(T? v) { self.value = v; }
}
"""
        self.prints(
            ["hello", "hello", "hello", "gone", "gone"],
            "var sub = SubRef(null);",
            "var box = WeakBox<Item>(null);",
            "{",
            '    var item = Item("hello");',
            "    sub.target = item;",
            "    box.value = item;",
            '    Console.print(sub.target?.label() || "gone");',
            '    Console.print(box.value?.label() || "gone");',
            "}",
            'Console.print(sub.target?.label() || "gone");',
            'Console.print(box.value?.label() || "gone");',
            before=before,
        )

    def test_weak_closures_immutable_and_mutable_captures(self):
        before = """
class Tag {
    public string name;
    public Tag(string name) { self.name = name; }
    ~Tag() { Console.print(self.name); }
}
"""
        self.prints(
            ["live:one", "one", "dead", "live:two", "cleared", "two"],
            "@weak Tag? imm = null;",
            "@weak Tag? mut = null;",
            'var readImm = () => imm.name || "dead";',
            "var clearMut = () => { mut = null; };",
            'var readMut = () => mut.name || "cleared";',
            "{",
            '    var t1 = Tag("one");',
            "    @weak Tag? w1 = t1;",
            '    var peek = () => w1.name || "dead";',
            '    Console.print(f"live:{peek()}");',
            "    imm = t1;",
            "}",
            "Console.print(readImm());",
            "{",
            '    var t2 = Tag("two");',
            "    mut = t2;",
            '    Console.print(f"live:{readMut()}");',
            "    clearMut();",
            "    Console.print(readMut());",
            "}",
            before=before,
        )

    def test_weak_field_initializer_conditional_and_self_overwrite(self):
        before = """
class Thing {
    public i64 id;
    public Thing(i64 id) { self.id = id; }
    ~Thing() { Console.print(self.id); }
}

class Wrapper {
    @weak public Thing? item = Thing(99);
    public Wrapper() {}
}
"""
        self.prints(
            ["99", "init_expired", "1", "2", "2", "1"],
            "var w = Wrapper();",
            'if (w.item == null) { Console.print("init_expired"); }',
            "var a = Thing(1);",
            "var b = Thing(2);",
            "w.item = true ? a : b;",
            "Console.print(w.item.id || i64(0));",
            "w.item = w.item;",
            "w.item = false ? a : b;",
            "Console.print(w.item.id || i64(0));",
            before=before,
        )

    def test_weak_never_narrows_to_prevent_toctou(self):
        before = """
class Album {
    public string title;
    public Album(string title) { self.title = title; }
}

void take(Album a) { Console.print(a.title); }
"""
        self.reports_code(
            "E0119",
            'var a = Album("x");',
            "@weak Album? w = a;",
            "if (w != null) { take(w); }",
            before=before,
            contains="put it in a variable",
        )
        self.reports_code(
            "E0119",
            'var a = Album("x");',
            "@weak Album? w = null;",
            "w = a;",
            "take(w);",
            before=before,
            contains="put it in a variable",
        )

    def test_weak_effects_ui_allowed_realtime_and_alloc_none_forbidden(self):
        before = """
class Node {
    @weak public Node? parent = null;
    public Node() {}
}

@ui void linkUI(Node child, Node parent) {
    child.parent = parent;
    @weak Node? tmp = parent;
    var p = tmp;
    if (p != null) { return; }
}
"""
        self.prints(["ok"], "var a = Node();", "var b = Node();", "linkUI(a, b);", 'Console.print("ok");', before=before)
        # The first weak reference to an object can allocate a control block, even for a local.
        self.reports_code(
            "E0136",
            "var a = Node();",
            before="class Node { @weak public Node? parent = null; public Node() {} }\n"
                   "@realtime void bad(Node c, Node p) { c.parent = p; }\n",
            contains="allocates",
        )
        self.reports("Program.btrc:3:2: error E0136: '@weak' has effect 'allocates', forbidden here (allocates)",
                     before="class Node {}\n@alloc(none) void bad(Node p) {\n\t@weak Node? w = p;\n}\n")
        self.reports_code("E0136", before="class Node {}\nvoid remember(Node p) { @weak Node? w = p; }\n"
                          "@alloc(none) void bad(Node p) { remember(p); }\n",
                          contains="reached 'allocates' via bad > remember")

    def test_weak_rejects_invalid_types_and_members(self):
        # Non-optional class field / local
        self.reports_code("E0140", "var a = A();",
                          before="class A { public A() {} }\nclass B { @weak public A a; public B(A a) { self.a = a; } }\n")
        self.reports_code("E0140", "var a = A();", "@weak A w = a;", before="class A { public A() {} }\n")
        # Optional value types: integer, data enum, tuple, closure
        self.reports_code("E0140", "@weak i64? x = null;")
        self.reports_code("E0140", "@weak (i64, i64)? p = null;")
        self.reports_code("E0140", "@weak Edit? e = null;", before="enum Edit { None, Add(i64 n) }\n")
        self.reports_code("E0140", "@weak Function<void()>? f = null;")
        self.reports_code("E0140", "var c = C();", before="class C { @weak public i64? n = null; public C() {} }\n")
        # Unconstrained generic type parameter
        self.reports_code("E0140", "var b = Bad<i64>();",
                          before="class Bad<T> { @weak public T? x = null; public Bad() {} }\n")
        # Non-field members and duplicate @weak
        self.reports_code("E0140", "var c = C();", before="class C { public C() {} @weak public void f() {} }\n")
        self.reports_code("E0140", "var c = C();", before="class C { public C() {} public @weak void f() {} }\n")
        self.reports_code("E0140", "var c = C();", before="class C { @weak public C() {} }\n")
        self.reports_code("E0140", "var c = C();", before="class C { public C() {} @weak ~C() {} }\n")
        self.reports("Program.btrc:1:17: error E0122: '@weak' is already on this declaration",
                     before="class C { @weak @weak public C? p = null; }\n")
        self.reports_code("E0140", "var c = C();",
                          before="class C { @weak public C? p { get; set; } public C() { self.p = null; } }\n")


if __name__ == "__main__":
    unittest.main()
