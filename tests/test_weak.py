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
