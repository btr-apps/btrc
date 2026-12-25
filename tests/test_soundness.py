"""What the compiler promises and must keep: a proven index stays in range, a restriction covers what a
release runs, and releasing an object of any size works. Each program here broke one of those.
"""

import os
import re
import shutil
import subprocess
import sys
import unittest
from unittest import mock

from test_build import HELLO, ROOT, Workspace
from test_language import Case

from btrc import effect_graph
from manifests import manifest
from shared_tools import own_store

COUNTER = """
interface ICounts { void add(); }
class Counter implements ICounts {
    i64 n = 0;
    public void add() { self.n += 1; }
    public i64 value { get => self.n; }
}
class Slot<T> {
    private T held;
    public Slot(T held) { self.held = held; }
    @send public T get() { return self.held; }
    @send public void set(T held) { self.held = held; }
}
class Holder { public Counter counter; public Holder(Counter counter) { self.counter = counter; } }
"""
# Its destructor empties the vector it was given, so a release can shorten a vector that was measured.
KILLER = """
class Killer {
    Vector<i64> v;
    public Killer(Vector<i64> v) { self.v = v; }
    public ~Killer() { try { while (self.v.length > 1) { self.v.pop(); } } catch (IError e) { } }
}
"""
LOUD = """
class Loud { @noThrow public ~Loud() { Console.print("drop"); } public void hello() {} }
"""
KEYS = """
class Key implements IHashable {
    public i64 id;
    public Key(i64 id) { self.id = id; }
    public u64 hashCode() {
        Vector<i64> made = [self.id];
        if (made[0] < 0) { throw StateError("no"); }
        return u64(self.id);
    }
}
class Base { }
class Child extends Base implements IHashable { public Child() { super(); } public u64 hashCode() { return Key(-3).hashCode(); } }
struct Own implements IHashable { public i64 id = -1; public u64 hashCode() { return Key(self.id).hashCode(); } }
struct Plain { public i64 id = 1; }
"""
# A task's destructor waits for its thread, and `Loud`'s prints.
TASK = """
i64 slow() { return 7; }
class Loud { public ~Loud() { Console.print("printed"); } }
"""


class Programs(Case):
    """Builds and runs programs of the package `Gallery`."""

    def prints(self, expected: list[str], *lines: str, before: str = "", corpus: str = "Gallery", **modules: str):
        return super().prints(expected, *lines, before=before, corpus=corpus, **modules)

    def program(self, lines: tuple, before: str, corpus: str, modules: dict):
        workspace = super().program(lines, before, corpus, modules)
        if "@hashWith" in before:  # only a package with `native = true` can use it
            package = workspace.package / "btrc.toml"
            package.write_text(package.read_text().replace("[package]\n", "[package]\nnative = true\n"))
        return workspace

    def reports_code(self, code: str, *lines: str, before: str = "", corpus: str = "Gallery", **modules: str) -> str:
        result = self.program(lines, before, corpus, modules).build()
        self.assertIsNone(result.executable)
        self.assertEqual({code}, {each.partition("error ")[2][:5] for each in result.diagnostics}, result.diagnostics)
        return "\n".join(result.diagnostics)


class Soundness(Programs):
    def refuses_index(self, *lines: str, before: str = "") -> None:
        """`third` has these lines and is @noThrow, so it compiles only if its `v[i]` is proven."""
        body = "\n".join(lines)
        third = f"@noThrow i64 third(Vector<i64> v, Killer? k) {{\ni64 i = 2;\n{body}\nreturn -1;\n}}\n"
        self.assertIn("throws", self.reports_code("E0136", "Vector<i64> v = [11, 22, 33];",
                                                  "Console.print(third(v, Killer(v)));",
                                                  before=before + KILLER + third))

    # Members of a base class

    def test_an_optional_object_has_the_members_of_its_base_classes(self):
        members = {"n": "3", "isEmpty": "false", "count": "4", "size()": "3", "far": "2", "isFar": "true"}
        for given, names in (("Derived? next = derived();", members), ("Derived? next = Holder().next;", members),
                             ("Generic<i64, string>? next = generic();", members), ("ICounts? next = derived();", ["count"]),
                             ("Spot? next = Holder().spot;", ["n", "count", "isEmpty"])):
            with self.subTest(given):
                self.prints([value for name in names for value in [members[name]] * 4], given, *(line for name in names for line in (
                    f"if (next != null) {{ Console.print(next.{name}); }}",
                    f"if (next != null && next.{name} == {members[name]}) {{ Console.print(next.{name}); }}",
                    f"if (next == null || next.{name} != {members[name]}) {{ }} else {{ Console.print(next.{name}); }}",
                    f"if (next{'?' * name.endswith(')')}.{name} == {members[name]}) {{ Console.print(\"{members[name]}\"); }}")),
                    before="""
        interface ICounts { i64 count { get; } }
        abstract class Farther { public i64 far = 2; public bool isFar { get => self.far == 2; } }
        abstract class Base extends Farther implements ICounts {
            public i64 n = 3;
            public bool isEmpty { get => self.n == 0; }
            public i64 count { get => self.n + 1; }
            public i64 size() { return self.n; }
        }
        class Derived extends Base { public i64 m = 0; }
        abstract class GenericBase<K> extends Base { public K? key = null; }
        class Generic<K, V> extends GenericBase<K> { public V? value = null; }
        struct Spot implements ICounts {
            public i64 n = 3;
            public bool isEmpty { get => self.n == 0; }
            public i64 count { get => self.n + 1; }
        }
        class Holder { public Derived? next = Derived(); public Spot? spot = Spot(); }
        Derived? derived() { return Derived(); }
        Generic<i64, string>? generic() { return Generic<i64, string>(); }
        """)

    # Methods that a feature runs

    def test_a_hash_code_that_throws_stops_the_code_that_asked_for_it(self):
        self.prints(["class", "base", "own", "field", "optional", "tuple", "enum", "good", "plain", "text", "number"],
                    'Key bad = Key(-1);', 'Key? some = bad;', "Base base = Child();", "(i64, Key) pair = (1, bad);",
                    "i64 one = 1;", 'hash("class", bad, true);', 'hash("base", base, true);', 'hash("own", Own(), true);',
                    'hash("field", Holds(bad), true);', 'hash("optional", some, true);', 'hash("tuple", pair, true);',
                    'hash("enum", Pick.One(bad), true);', 'hash("good", Key(1), false);', 'hash("plain", Plain(), false);',
                    'hash("text", "a", false);', 'hash("number", one, false);', before=KEYS + """
        class Never implements IHashable { public u64 hashCode() { Console.print("after the error"); return 0; } }
        struct Holds { public Key key; public Never never = Never(); }
        enum Pick { None, One(Key key) }
        class Seen { public static i64 count = 0; }
        void hash<K>(string name, K key, bool fails) {
            Seen.count = 0;
            try { u64 hash = @hashWith<IHashable>(key); Seen.count += 1; } catch (StateError error) { Seen.count += 2; }
            if (Seen.count == (fails ? 2 : 1)) { Console.print(name); }
        }
        """)

    def test_a_restriction_covers_the_hash_codes_that_a_function_runs(self):
        for value, declared in (("Key(1)", "Key"), ("Child()", "Base"), ("Own()", "Own"), ("Holds()", "Holds")):
            for call in ("@hashWith<IHashable>(key)", "any(key)"):
                with self.subTest(value + call):
                    self.assertIn("forbids 'allocates'", self.reports_code(
                        "E0136", f"Console.print(hash({value}));", before=KEYS + f"""
        struct Holds {{ public Key key = Key(1); }}
        u64 any<K>(K key) {{ return @hashWith<IHashable>(key); }}
        @realtime u64 hash({declared} key) {{ return {call}; }}
        """))

    def test_a_hash_code_can_shorten_the_list_that_was_measured(self):
        self.assertIn("throws", self.reports_code("E0136", "Vector<i64> v = [11, 22, 33];", "third(v, Emptier(v));", before="""
        class Emptier implements IHashable {
            Vector<i64> v;
            public Emptier(Vector<i64> v) { self.v = v; }
            @noThrow public u64 hashCode() { try { self.v.clear(); } catch (IError error) { } return 1; }
        }
        @noThrow i64 third(Vector<i64> v, Emptier key) {
            i64 i = 2;
            if (i < v.length) { u64 hash = @hashWith<IHashable>(key); return v[i]; }
            return -1;
        }
        """))

    # A proven index

    def test_a_release_ends_what_is_proven_about_a_length(self):
        self.prints(["1", "caught"], "Vector<i64> v = [11, 22, 33];", "Killer? k = Killer(v);", "i64 i = 2;",
                    "if (i < v.length) {", "k = null;", "Console.print(v.length);",
                    'try { Console.print(v[i]); } catch (IError e) { Console.print("caught"); }', "}", before=KILLER)

    def test_every_kind_of_release_ends_what_is_proven(self):
        self.refuses_index("Killer? held = k;", "if (i < v.length) { held = null; return v[i]; }")
        self.refuses_index("if (i < v.length) { { Killer mine = Killer(v); } return v[i]; }")
        self.refuses_index("if (i < v.length) { Killer(v); return v[i]; }")
        self.refuses_index("if (i < v.length) { i64 n = Killer(v).v.length; return v[i]; }")
        self.refuses_index("if (Killer(v).v.length > 0 && i < v.length) { return v[i]; }")
        self.refuses_index("while (Killer(v).v.length > 0 && i < v.length) { return v[i]; }")
        self.refuses_index("if (i < v.length) { bool b = i > 0 && Killer(v).v.length > 0; return v[i]; }")
        self.refuses_index("Holder h = Holder();", "h.item = k;", "if (i < v.length) { h.item = null; return v[i]; }",
                           before="class Holder { public Killer? item = null; }")
        self.refuses_index("Slot s = Slot(k);", "if (i < v.length) { s.item = null; return v[i]; }",
                           before="struct Slot { public Killer? item; }")
        self.refuses_index("if (i < v.length) {", "for (i64 j = 0; j < 2; j += 1) {",
                           "if (j == 1) { return v[i]; }", "Killer mine = Killer(v);", "}", "}")

    def test_a_call_that_drops_an_object_ends_what_is_proven(self):
        last = """
        class Last {
            Vector<i64> v;
            public Last(Vector<i64> v) { self.v = v; }
            ~Last() { try { self.v.clear(); self.v.push(7); } catch (IError e) { } }
        }
        class Plain { public i64 n = 0; public i64 get() { return self.n; } }
        struct Pair { public i64 n = 0; public i64 made() { return make(); } }
        i64 empty(Vector<i64> v) { Last last = Last(v); return v.length; }
        i64 make() { return empty([1]); }
        i64 given(i64 n = make()) { return n; }
        """
        self.prints(["checked 1"], "Vector<i64> v = [11, 22, 33];",
                    'try { Console.print(third(v)); } catch (IndexError e) { Console.print(f"checked {v.length}"); }',
                    before=last + "i64 third(Vector<i64> v) { i64 i = 2; if (i < v.length) { empty(v); return v[i]; } return -1; }")
        for code in ("i64 n = make();", "make();", "i64 n = pair.made();", "i64 n = given();", "i64 n = i > 1 ? make() : 0;",
                     "if (make() == 0) { }", "while (make() == 1) { }", "i64 n = 0; n += make();", "Last([1]);",
                     "for (i64 k = 0; k < 2; k += 1) { Function<i64()> f = () => q.n; }", "(i64, i64) two = (make(), 1);"):
            for use in ("return v[i];", "v[i] = 5; return 0;"):
                with self.subTest(code, use=use):
                    self.assertIn("throws", self.reports_code(
                        "E0136", "Console.print(third([11, 22, 33], Plain(), Pair()));", before=last + (
                            "@noThrow i64 third(Vector<i64> v, Plain q, Pair pair) {\ni64 i = 2;\n"
                            f"if (i < v.length) {{ {code} {use} }}\nreturn -1;\n}}\n")))
        # What only needs memory runs no other code.
        makes = ("Function<i64()> f = () => q.n;", "Function<i64()> f = q.get;", "i64 n = 0; Function<void()> f = () => { n += 1; };",
                 "Kept kept = Kept.One(q);", "@weak Plain? seen = q;")
        self.prints(["33"] * len(makes), *(f"Console.print(third{n}([11, 22, 33], Plain()));" for n in range(len(makes))),
                    before=last + "enum Kept { Nothing, One(Plain plain) }\n" + "".join(
                        f"@noThrow i64 third{n}(Vector<i64> v, Plain q) {{ i64 i = 2; if (i < v.length) {{ {code} return v[i]; }} "
                        "return -1; }\n" for n, code in enumerate(makes)))
        self.prints(["33"], "Console.print(third([11, 22, 33], [1, 2, 3]));", before="""
        @realtime i64 third(Vector<i64> v, Vector<i64> w) {
            i64 i = 2;
            i64 n = 0;
            if (i < v.length && i < w.length) {
                n = Math.max(v[i], w[i]);
                w[i] = n + 1;
                if (v.length > 1) { n += v[i] - v[i]; }
                return v[i] + n - n;
            }
            return -1;
        }
        """)

    def test_a_later_operand_ends_what_an_earlier_one_relies_on(self):
        types = """
        class P { public i64 id; public P(i64 id) { self.id = id; } }
        class Last {
            Vector<P> v;
            public Last(Vector<P> v) { self.v = v; }
            ~Last() { try { cut(self.v); } catch (IError e) { } }
        }
        i64 cut(Vector<P> v) { v[2].id = 44; v[2] = P(55); v.clear(); v.push(P(7)); return 0; }
        i64 made() { Last last = Last([P(1)]); return 0; }
        """
        for before, after in (("return ", " + {};"), ("i64 s = 0; s += ", " + {}; return s;"), ("return Math.max(", ", {});"),
                              ("var (a, b) = (", ", {}); return a + b;"), ("return ", " + (i > 1 ? {} : 0);")):
            with self.subTest(before + "v[i].id" + after):  # it is read first, so nothing is left to rely on
                self.prints(["3"], "Vector<P> v = [P(1), P(2), P(3)];", "Console.print(last(v, 2));", before=types + (
                    "i64 last(Vector<P> v, i64 i) { if (i >= 0 && i < v.length) { "
                    f"{before}v[i].id{after.format('cut(v)')} }} return -1; }}\n"))
        for use in ("return made() + v[i].id;", "i64 s = 0; s += made() + v[i].id; return s;", "return Math.max(made(), v[i].id);",
                    "(i64, i64) two = (made(), v[i].id); return 0;", "return (i > 1 ? made() : 0) + v[i].id;",
                    "return v[i].id + made() + v[i].id;"):
            with self.subTest(use):
                self.assertIn("throws", self.reports_code("E0136", "Console.print(f([P(1), P(2), P(3)]));", before=types + (
                    f"@noThrow i64 f(Vector<P> v) {{ i64 i = 2; if (i < v.length) {{ {use} }} return -1; }}\n")))

    def test_a_release_that_runs_no_code_keeps_what_is_proven(self):
        self.prints(["33"], "Vector<i64> v = [11, 22, 33];", "Console.print(third(v));", before="""
        @noThrow i64 third(Vector<i64> v) {
            string? label = "x";
            i64 i = 2;
            if (i < v.length) { label = null; return v[i]; }
            return -1;
        }
        """)

    # What a release runs

    def test_a_restriction_covers_the_destructor_that_a_release_runs(self):
        for effect, type, made in (("@ui", "Loud", "Loud()"), ("@ui", "Task<i64>", "spawn(slow)")):
            holder = (f"class Holder {{ public {type}? item = null;\n"
                      f"{effect} public void drop() {{ self.item = null; }} }}")
            found = self.reports_code("E0136", "Holder h = Holder();", f"h.item = {made};", "h.drop();",
                                      before=TASK + holder)
            self.assertIn("forbids 'blocks'", found)
            self.assertIn(f"via Holder.drop > {type.partition('<')[0]}", found)
            self.assertIn(f"this can drop the last reference to a '{type.partition('<')[0]}'", found)

    def test_what_realtime_code_lets_go_of_ends_in_the_code_after_it(self):
        slot = LOUD + """
        class Slot { public Loud? loud = null; }
        @realtime void drop(Slot slot) { slot.loud = null; }
        void run(@realtime Function<void()> work) { work(); Console.print("ran"); }
        """
        self.prints(["drop", "1", "drop", "ran"], "Slot slot = Slot();", "slot.loud = Loud();", "drop(slot);",
                    "Console.print(1);", "slot.loud = Loud();", "run(() => { slot.loud = null; });", before=slot)
        for code in ("@ui void f(Slot slot) { drop(slot); }",
                     "@ui void f(@realtime Function<void()> work) { work(); }\n"
                     "void g(Slot slot) { f(() => { slot.loud = null; }); }"):
            self.assertIn("this can drop the last reference to a 'Loud'",
                          self.reports_code("E0136", before=f"{slot}\n{code}"))
        self.reports_code("E0103", before=slot + "@ui void f(@ui Function<void(Slot)> work) {}\nvoid g() { f(drop); }")

    def test_a_restriction_covers_what_each_kind_of_release_ends(self):
        def refused(function: str, via: str) -> None:
            self.assertIn(via, self.reports_code("E0136", before=f"import Library.Core.Vector;\n{LOUD}\n{function}"))

        refused("@ui void f(Vector<Loud> all) { all.clear(); }", "Storage.shorten > Loud > Loud.~")
        refused("@ui void f(Vector<Loud> all) { all.pop(); }", "Vector.pop > Memory.take > Loud > Loud.~")
        refused("@ui void f(Vector<Loud> all, Loud one) { all[0] = one; }",
                "Vector.operator []= > Memory.write > Loud > Loud.~")
        refused("@ui void f() { Loud mine = Loud(); }", "via f > Loud > Loud.~")
        refused("@ui void f() { Loud(); }", "via f > Loud > Loud.~")
        refused("Loud make() { return Loud(); }\n@ui void f() { Loud mine = make(); }", "via f > make > Loud > Loud.~")
        refused("class Outer { public Loud held = Loud(); }\nclass Top { public Outer? outer = null; }\n"
                "@ui void f(Top top) { top.outer = null; }", "via f > Outer > Loud > Loud.~")
        refused("struct Pair { public Loud? a; }\nclass Top { public Pair pair = Pair(null); }\n"
                "@ui void f(Top top) { top.pair = Pair(null); }", "via f > Loud > Loud.~")
        refused("class Louder extends Loud {}\nclass Quiet { public ~Quiet() {} }\nclass More extends Quiet {\n"
                "Loud held = Loud(); public void hello() {} }\nclass Top { public Quiet? quiet = null; }\n"
                "@ui void f(Top top) { top.quiet = null; }", "via f > Quiet > More > Loud > Loud.~")
        refused("class Two {\nLoud? a;\n@ui public Two(Loud x, Loud y) { self.a = x; self.a = y; }\n}",
                "via Two.Two > Loud > Loud.~")
        refused("class Top { public Function<void()>? work = null; }\n@ui void f(Top top) { top.work = null; }\n"
                "void g(Top top) { Loud held = Loud(); top.work = () => { held.hello(); }; }",
                "via f > Function<void()> > Loud > Loud.~")

    def test_an_interface_ends_only_what_the_program_gives_as_one(self):
        shapes = LOUD + """
        interface IShape { @ui void draw(); }
        class Box<T> implements IShape {
            T held;
            public Box(T held) { self.held = held; }
            @ui public void draw() {}
        }
        class Scene { public IShape? shape = null; @ui public void clear() { self.shape = null; } }
        """
        self.prints(["clear", "drop"], "Scene scene = Scene();", "scene.shape = Box<i64>(1);", "scene.clear();",
                    "Box<Loud> box = Box<Loud>(Loud());", "box.draw();", 'Console.print("clear");', before=shapes)
        found = self.reports_code("E0136", "Scene scene = Scene();", "scene.shape = Box<Loud>(Loud());",
                                  "scene.clear();", before=shapes)
        self.assertIn("via Scene.clear > IShape > Box > Loud > Loud.~", found)

    def test_a_release_that_ends_nothing_breaks_no_restriction(self):
        self.prints(["1", "drop"], "Loud mine = Loud();", "Top top = Top(mine);", "keep(top, mine);",
                    'Console.print("1");', before=LOUD + """
        class Top { public Loud held; @ui public Top(Loud held) { self.held = held; } }
        class Plain { public i64 n = 0; }
        class Slot { public Plain? plain = null; }
        @realtime Loud same(Loud given) { Loud again = given; return again; }
        @realtime void keep(Top top, Loud given) { Loud mine = top.held; Loud other = same(given); }
        @realtime void quiet(Slot slot) { slot.plain = null; }
        """)

    # An error on its way out while a release runs a destructor

    def test_a_destructor_leaves_the_error_that_is_on_its_way_out_alone(self):
        before = """
        void mayThrow(bool really) { if (really) { throw StateError("inner"); } }
        @noThrow void quietly() { try { mayThrow(false); } catch (IError e) { Console.print("wrong catch"); } }
        class Held {
            public string how;
            public Held(string how) { self.how = how; }
            public ~Held() {
                if (self.how == "call") { quietly(); return; }
                try {
                    mayThrow(false);
                    if (self.how == "return") { return; }
                    mayThrow(self.how == "throw");
                } catch (IError e) {
                    Console.print(self.how == "throw" ? "its own" : "wrong catch");
                } finally { Console.print(self.how); }
            }
            public i64 size() { return 1; }
        }
        class Outer {
            public Held held;
            public Outer(Held held) { self.held = held; }
            public ~Outer() { try { mayThrow(true); } catch (IError e) { Console.print("outer's own"); } }
        }
        void fail() { throw StateError("outer"); }
        i64 failing(i64 n) { throw StateError("outer"); }
        void local(string how) { Held held = Held(how); fail(); }
        void owner() { Outer outer = Outer(Held("field")); fail(); }
        void list() { Vector<Held> all = [Held("a"), Held("b")]; fail(); }
        void closure() { Held held = Held("captured"); Function<i64()> size = () => held.size(); fail(); }
        void temporary() { i64 n = failing(Held("temporary").size()); }
        void task() { Task<Held> made = spawn(() => Held("result")); fail(); }
        void handler() { try { fail(); } catch (IError e) { Held held = Held("handler"); throw e; } }
        i64 returns() { try { Held held = Held("body"); return failing(1); } finally { Held held = Held("after"); } }
        void tried(Function<void()> work) {
            try { work(); Console.print("returned"); } catch (IError e) { Console.print(e.message()); }
        }
        """
        self.prints(["x", "outer", "return", "outer", "its own", "throw", "outer", "outer"],
                    'tried(() => { local("x"); });', 'tried(() => { local("return"); });',
                    'tried(() => { local("throw"); });', 'tried(() => { local("call"); });', before=before)
        self.prints(["outer's own", "field", "outer", "a", "b", "outer", "captured", "outer",
                     "temporary", "outer", "result", "outer", "handler", "outer",
                     "body", "after", "outer"],
                    "tried(owner);", "tried(list);", "tried(closure);", "tried(temporary);", "tried(task);",
                    "tried(handler);", "tried(() => { returns(); });", before=before)

    def test_a_destructor_cannot_let_an_error_out(self):
        found = self.reports_code("E0136", "Loose();", before="""
        class Loose { public ~Loose() { throw StateError("out"); } }
        """)
        self.assertIn("forbidden here (throws)", found)

    def test_a_destructor_that_calls_nothing_pays_nothing_for_errors(self):
        workspace = self.prints(["1"], "Count();", "Console.print(Count.ended);", before="""
        class Count { public static i64 ended = 0; public Count() {} public ~Count() { Count.ended += 1; } }
        """)
        self.assertNotIn("Count__destroy____body__", workspace.c("Gallery.Program"))

    # The depth of what is released

    def test_releasing_a_long_chain_uses_no_stack(self):
        self.prints(["list", "closures"], """
        Node? head = null;
        for (i64 i = 0; i < 1000000; i += 1) { Node n = Node(); n.next = head; head = n; }
        head = null;
        Console.print("list");
        Link? last = null;
        for (i64 i = 0; i < 300000; i += 1) {
            Link made = Link();
            Link? was = last;
            made.next = () => was != null;
            last = made;
        }
        last = null;
        Console.print("closures");
        """, before="""
        class Node { public Node? next = null; }
        class Link { public Function<bool()>? next = null; }
        """)

    def test_releasing_a_deep_tree_uses_no_stack(self):
        self.prints(["done"], """
        Tree? top = null;
        for (i64 i = 0; i < 300000; i += 1) { Tree t = Tree(); if (top != null) { t.kids.push(top); } top = t; }
        top = null;
        Console.print("done");
        """, before="class Tree { public Vector<Tree> kids = Vector<Tree>(); }")

    def test_a_release_in_a_destructor_ends_its_object_before_the_next_line(self):
        self.prints(["first", "closed", "second", "after", "third", "done"], """
        Whole? whole = Whole();
        whole = null;
        Console.print("done");
        """, before="""
        class Part {
            string name;
            public Part(string name) { self.name = name; }
            @noThrow public ~Part() { Console.print(self.name); }
        }
        class Whole {
            Part? first = Part("first");
            Part? second = Part("second");
            Part? third = Part("third");
            public Whole() {}
            @noThrow void close() { self.first = null; Console.print("closed"); }
            @noThrow public ~Whole() { self.close(); self.second = null; Console.print("after"); }
        }
        """)

    def test_a_string_literal_allocates_nothing(self):
        self.prints(["0", "0", "true", "short", "last"], """
        Named named = Named();
        string text = "first";
        i64 before = Runtime.allocationCount();
        i64 total = 0;
        for (i64 i = 0; i < 3; i += 1) {
            total += measure("some text") + measure(Kinds.of(i));
            if (text == "first" || text == "") { text = "second"; }
            named.name = "a name";
            named.name = text;
        }
        Console.print(Runtime.allocationCount() - before);
        before = Runtime.allocationCount();
        { string made = f"{total}"; }
        i64 plain = Runtime.allocationCount() - before;
        before = Runtime.allocationCount();
        { string made = f"in all {total} bytes"; }
        Console.print(Runtime.allocationCount() - before - plain);
        named.last = "last";
        Console.print(named.last != null);
        { string made = f"{total}"; named.last = made; }
        Console.print(named.last || label(1));
        named.last = "last";
        Console.print(named.last || "none");
        """, before="""
        import Gallery.Kinds;
        class Named { public string name = "none"; @weak public string? last = null; }
        @realtime string label(i64 size) { return size > 9 ? "long" : "short"; }
        i64 measure(string text) { return text.length; }
        """, Kinds="""
        public class Kinds { @inline public static string of(i64 n) { return n == 0 ? "none" : "some text"; } }
        """)

    def test_a_container_or_text_takes_one_allocation_until_it_has_values(self):
        """The object of a container is one allocation, and the memory for its values another. A text is one."""
        counts = {
            "Vector<i64> list = Vector<i64>();": 1,
            "Vector<string> list = [];": 1,
            "Map<string, i64> map = {};": 1,
            "Vector<i64> list = [1, 2, 3];": 2,
            "Vector<i64> list = []; list.push(1); list.push(2);": 2,
            "Vector<i64> list = []; list.clear(); list.reserve(0); list.reverse(); list.pop();": 1,
            'Map<string, i64> map = {}; map["a"] = 1; map["b"] = 2; map["a"] = 3; map.remove("b");': 3,
            'Map<string, i64> map = {"a": 1, "b": 2};': 3,
            "Atomic<i64> count = Atomic<i64>(1); count.add(1);": 1,
            "Bag bag = Bag();": 2,
            'string made = text + "x";': 1,
            "string made = text.slice(1, 3);": 1,
            'string made = f"{number}";': 1,
            'string made = f"n={number} is {number > 1} and {text}, {half} of it";': 1,
            'string made = f"at {place}";': 2,
            'StringBuilder out = StringBuilder(40); out.append(text); out.append("x"); string made = out.toString();': 2,
        }
        lines = ['string text = "some";', "i64 number = 12;", "Place place = Place();", *(
            f"{{ i64 before = Runtime.allocationCount(); {{ {code} }} report(before); }}" for code in counts)]
        self.prints([str(count) for count in counts.values()], *lines, before="""
        class Bag { public Vector<i64> items = Vector<i64>(); }
        class Place implements IFormattable { i64 no = 7; public string toString() { return f"no. {self.no}"; } }
        void report(i64 before) { i64 made = Runtime.allocationCount() - before; Console.print(made); }
        const f64 half = 0.5;
        """)

    def test_a_text_never_changes(self):
        self.prints(["one", "one, two", "three", "one", "ne", "5000 0 5"], """
        StringBuilder out = StringBuilder();
        out.append("one");
        string first = out.toString();
        out.append(", two");
        string second = out.toString();
        out.clear();
        out.append("three");
        Console.print(first);
        Console.print(second);
        Console.print(out.toString());
        Console.print(first);
        string part = "";
        { string whole = f"{first}"; part = whole.slice(0, 3).slice(1, 3); }
        Console.print(part);
        StringBuilder long = StringBuilder(10000);
        for (i64 i = 0; i < 1000; i += 1) { long.append("12345"); }
        string all = long.toString();
        long.clear();
        i64 empty = long.toString().length;
        long.append("67890");
        Console.print(f"{all.length} {empty} {long.length}");
        """)

    def test_an_open_range_of_a_list_keeps_it_from_growing(self):
        # A range of a list without room has nothing to keep in place, so that list can grow.
        self.prints(["open", "open", "1 0", "2"], """
        Vector<i64> list = [1];
        Vector<i64> room = Vector<i64>(4);
        Vector<i64> empty = [];
        {
            MemoryRange<i64> range = list.memoryRange();
            MemoryRange<i64> again = empty.memoryRange();
            MemoryRange<i64> none = room.memoryRange();
            try { list.push(1); } catch (RangeOpenError error) { Console.print("open"); }
            try { room.push(1); } catch (RangeOpenError error) { Console.print("open"); }
            empty.push(1);
            Console.print(f"{range.length} {again.length + none.length}");
        }
        list.push(1);
        Console.print(list.length);
        """)

    def test_what_is_empty_shares_a_constant_that_nothing_writes_to(self):
        self.prints(["0", "0", "0 1", "0", "0", "0", "0 0", "none", "none", "0 0"], """
        string none = "";
        string made = none + none;
        Console.print(made.length + none.toLowerASCII().length + none.toUpperASCII().length + none.repeat(3).length);
        Console.print("ab".slice(1, 1).length + none.trim().length + none.replace("a", "b").length + f"{none}{made}".length);
        StringBuilder builder = StringBuilder();
        Console.print(f"{builder.toString().length} {none.split(",").length}");
        builder.append(none);
        Console.print(builder.toString().length);
        Vector<i64> list = [];
        list.clear();
        list.reserve(0);
        list.sort();
        list.reverse();
        list.resize(0, 1);
        list.extend(list.clone());
        Console.print(list.length + list.slice(0, 0).length);
        Map<string, i64> map = {};
        map.clear();
        Console.print(map.keys().length + map.values().length);
        Console.print(f"{map.remove("a") || 0} {Vector<i64>(0).length}");
        Console.print(list.pop() == null ? "none" : "some");
        try { list.removeAt(0); } catch (IndexError error) { Console.print("none"); }
        Console.print(f"{ByteWriter().take().length} {MemoryRange.allocate<i64>(0).length}");
        """, before="import Library.Core.Bytes.ByteWriter;")

    def test_values_with_a_wide_alignment_are_aligned_in_each_container(self):
        # reinterpret throws where the memory isn't aligned as the type asks.
        self.prints(["20", "39 39 39 39", "8 true", "6"], """
        f32x4 lanes = f32x4(1.0, 2.0, 3.0, 4.0);
        Console.print(list(f32x4x4(2.0)) + list(lanes) + list(Wide(f32x4x4(3.0), 4)) + list(Line(lanes, 5)) + list(u8(1)));
        Map<string, Wide> map = {};
        Map<i64, Line> lines = {};
        for (i64 i = 0; i < 40; i += 1) {
            map[f"{i}"] = Wide(f32x4x4(f32(i)), i);
            lines[i] = Line(f32x4(f32(i), 0.0, 0.0, 0.0), i);
        }
        Wide? wide = map["39"];
        Line? line = lines[39];
        if (wide != null && line != null) { Console.print(f"{wide.matrix[0].x} {wide.tag} {line.lanes.x} {line.tag}"); }
        Task<Wide> task = spawn(() => Wide(f32x4x4(7.0), 8));
        Task<f32x4x4> other = spawn(() => f32x4x4(9.0));
        Wide made = task.join();
        Console.print(f"{made.tag} {other.join() == f32x4x4(9.0)}");
        Wide? held = Wide(f32x4x4(1.0), 6);
        Function<i64()> closure = () => held != null ? held.tag : 0;
        Console.print(closure());
        """, before="""
        @align(32) struct Wide { public f32x4x4 matrix; public i64 tag; }
        @align(64) struct Line { public f32x4 lanes; public i64 tag; }

        i64 list<T : bitwise>(T value) {
            i64 right = 0;
            for (i64 size = 1; size <= 40; size += 13) {
                Vector<T> values = Vector<T>(size);
                for (i64 i = 0; i < size; i += 1) { values.push(value); }
                right += values.memoryRange().asBytes().reinterpret<T>().length == size ? 1 : 0;
            }
            return right;
        }
        """)

    def test_a_destructor_can_use_a_map_of_the_object_that_had_its_own(self):
        # The cells end one after another, while the table that they refer to is there.
        self.prints(["0", "1", "2", "3"], "use();", before="""
        class Node { public i64 id; public Node(i64 id) { self.id = id; } }
        class Table { public Map<i64, Node> nodes = {}; public Vector<Cell> cells = []; }
        class Cell {
            Table table;
            i64 id;
            public Cell(Table table, i64 id) { self.table = table; self.id = id; table.nodes[id] = Node(id); }
            ~Cell() {
                try {
                    Node? node = self.table.nodes.remove(self.id);
                    Node? other = self.table.nodes[self.id + 1];
                    bool wrong = (node != null && node.id != self.id) || (other != null && other.id != self.id + 1);
                    self.table.nodes[self.id] = Node(self.id);
                    Console.print(wrong ? "wrong" : f"{self.id}");
                } catch (IError error) {
                    Console.print("error");
                }
            }
        }
        void use() {
            Table table = Table();
            for (i64 id = 0; id < 4; id += 1) { table.cells.push(Cell(table, id)); }
            table.cells.clear();
        }
        """)

    def test_what_a_function_returns_moves_to_where_it_is_stored(self):
        workspace = self.prints(["1 ends, 2 is stored", "2 ends, 3 is stored", "3 ends, 4 is stored", "4"], """
        Box box = Box();
        box.part = make(1, box);
        replace(box);
        box.part = again(3, box);
        box.part = Part(4, box);
        Part? last = box.part;
        box.part = null;
        if (last != null) { Console.print(last.id); }
        """, before="""
        class Box { public Part? part = null; }
        class Part {
            public i64 id;
            Box box;
            public Part(i64 id, Box box) { self.id = id; self.box = box; }
            ~Part() {
                try {
                    Part? now = self.box.part;
                    if (now != null) { Console.print(f"{self.id} ends, {now.id} is stored"); }
                } catch (IError error) {}
            }
        }
        Part make(i64 id, Box box) {
            Part made = Part(id, box);
            made.id = id;
            return made;
        }
        Part again(i64 id, Box box) { return make(id, box); }
        void replace(Box box) { box.part = make(2, box); }
        """)
        text = workspace.c("Gallery.Program")
        for name in ("make", "again"):
            body = text[text.index(f"Gallery__Program__{name}(int64_t id__1, Gallery__Program__Box * box) {{"):]
            with self.subTest(name):
                self.assertNotIn("retain", body[:body.index("\n}\n")])
        self.assertNotIn("release", text[text.index("Gallery__Program__replace(Gallery__Program__Box * box) {"):]
                         .partition("\n}\n")[0])

    def test_a_key_that_changes_the_map_while_it_is_compared(self):
        self.prints(["true", "100 false", "7", "0"], """
        Map<Key, i64> map = Map<Key, i64>();
        map[Key(1)] = 1;
        Console.print(map.has(Key(1, () => { for (i64 i = 2; i <= 100; i += 1) { map[Key(i)] = i; } })));
        Console.print(f"{map.length} {map.has(Key(1, () => { map.clear(); }))}");
        map[Key(1)] = 1;
        map[Key(1, () => { map.clear(); })] = 7;
        Console.print(map.valueAt(0));
        map.remove(Key(1, () => { map.clear(); }));
        Console.print(map.length);
        """, before="""
        class Key implements IHashable {
            i64 id;
            Function<void()>? changes;
            public Key(i64 id, Function<void()>? changes = null) { self.id = id; self.changes = changes; }
            public u64 hashCode() { return u64(self.id); }
            public bool operator ==(Key other) {
                Function<void()>? run = self.changes || other.changes;
                self.changes = null;
                other.changes = null;
                if (run != null) { run(); }
                return self.id == other.id;
            }
        }
        """)

    def test_objects_end_in_the_order_of_their_fields(self):
        named = """
        class Named {
            string name;
            public Named? first = null;
            public Named? second = null;
            public Vector<Named> rest = Vector<Named>();
            public Named(string name) { self.name = name; }
            @noThrow public ~Named() { Console.print(self.name); }
        }
        class Watcher {
            @weak Named? seen = null;
            public void see(Named named) { self.seen = named; }
            public bool gone() { return self.seen == null; }
        }
        """
        self.prints(["root", "a", "a1", "a2", "a3", "b", "c", "d", "true"], """
        Watcher watcher = Watcher();
        {
            Named root = Named("root");
            Named a = Named("a");
            Named inner = Named("a1");
            watcher.see(inner);
            a.first = inner;
            a.second = Named("a2");
            a.rest.push(Named("a3"));
            root.first = a;
            root.second = Named("b");
            root.rest.push(Named("c"));
            root.rest.push(Named("d"));
        }
        Console.print(watcher.gone());
        """, before=named)

    # A variable that a closure assigns

    AGENT = """
    class Agent {
        public i64 id;
        public Agent(i64 id) { self.id = id; }
        public void ping() { Console.print(self.id); }
    }
    """

    def test_code_before_a_closure_knows_that_it_assigns_a_variable(self):
        end = "Function<void()> f = () => { b = null; }; f(); Console.print(b == null);"
        for lines, printed in (
                ("var t = b; if (t != null) { t.ping(); } " + end, ["1", "true"]),
                ("var t = b; if (t != null) { " + end + " t.ping(); }", ["true", "1"]),
                ("for (i64 i = 0; i < 3; i += 1) { var t = b; if (t != null) { t.id += i; t.ping(); } "
                 "Function<void()> f = () => { if (i == 1) { b = null; } }; f(); }", ["1", "2"]),
                ("Agent? c = Agent(5); var t = b; if (t != null && c != null) { c.id = 6; Function<void()> f = () => { "
                 "Function<void()> g = () => { b = null; c.id += 1; }; g(); }; f(); c.ping(); t.ping(); }", ["7", "1"]),
                ("var t = b; Function<void()>? g = null; if (t != null) { g = t.ping; } " + end + " if (g != null) { g(); }",
                 ["true", "1"]),
                ("{ Agent? c = Agent(3); if (c != null) { c.ping(); } } Agent? c = Agent(4); var t = c; if (t != null) { t.ping(); } "
                 "Function<void()> f = () => { c = null; Agent? d = Agent(5); if (d != null) { d.ping(); d = null; } }; f(); "
                 "Console.print(c == null);", ["3", "4", "5", "true"]),
                ("@weak Agent? w = b; var t = w; if (t != null) { t.ping(); } Function<void()> f = () => { w = null; }; f(); "
                 "var u = w; Console.print(u == null);", ["1", "true"]),
                ("i64? n = 3; var m = n; if (m != null) { Console.print(m + 1); } Function<void()> f = () => { n = null; }; f(); "
                 "Console.print(n || 9);", ["4", "9"])):
            with self.subTest(lines):
                self.prints(printed, "Agent? b = Agent(1);", lines, before=self.AGENT)

    def test_a_test_of_a_variable_that_a_closure_assigns_tells_nothing(self):
        for lines in ("Function<void()> f = () => { b = null; }; if (b != null) { f(); b.ping(); }",
                      "if (b != null) { b.ping(); } Function<void()> f = () => { b = null; };",
                      "for (i64 i = 0; i < 2; i += 1) { b.ping(); Function<void()> f = () => { b = null; }; f(); }",
                      "var t = b; if (t != null) { b.ping(); } Function<void()> f = () => { Function<void()> g = () => { b = null; }; };"):
            with self.subTest(lines):
                self.reports_code("E0121", "Agent? b = Agent(1);", lines, before=self.AGENT)

    def test_a_closure_that_assigns_its_own_variable_says_nothing_of_another(self):
        self.reports_code("E0102", "Agent? b = Agent(1);", "if (b != null) { b.ping(); Function<void()> f = () => { "
                          "Agent? b = null; b = Agent(2); }; f(); b.ping(); } Missing m = null;", before=self.AGENT)

    def test_a_closure_that_changes_a_field_leaves_what_is_known_about_its_variable(self):
        self.prints(["6"], "Agent? b = Agent(1);", "if (b != null) { Function<void()> f = () => { b.id = 6; }; f(); b.ping(); }",
                    before=self.AGENT)

    def test_an_override_keeps_the_restrictions_of_its_callers(self):
        base = "public class Base { public Base() {} public i64 size() { return 1; } }"
        use = """
        import Gallery.Base;
        import Gallery.Loud;
        @realtime i64 tick(Base base) { return base.size(); }
        @ui i64 draw(Base base) { return base.size(); }
        """
        loud = "import Gallery.Base;\npublic class Loud extends Base {{ public Loud() {{ super(); }} {} }}"
        lines = ("Console.print(tick(Loud()) + draw(Loud()));",
                 "Console.print(spawn(() => { Base mine = Loud(); return mine.size(); }).join());")
        self.prints(["4", "2"], *lines, before=use, Base=base,
                    Loud=loud.format("public override i64 size() { return 2; }"))
        workspace = self.program(lines, use, "Gallery", {"Base": base, "Loud": loud.format(
            'static i64 calls = 0; '
            'public override i64 size() { Loud.calls += 1; Base made = Base(); Console.print("size"); return 2; }')})
        found = workspace.build().diagnostics
        self.assertEqual(4, len(found), found)  # one for each restriction that it breaks
        for who, effect in (("'tick'", "allocates"), ("'tick'", "blocks"), ("'draw'", "blocks"),
                            ("closure in 'main'", "sharedMut")):
            self.assertTrue(any(f"{who} forbids '{effect}'" in each and "Base.size > Loud.size" in each
                                for each in found), found)

    def test_an_override_in_another_package_keeps_the_restrictions_of_its_callers(self):
        workspace = self.program(("Task<f64> area = spawn(() => { Base mine = Loud(); return mine.size(); });",
                                  "Console.print(area.join() + draw(Loud()));"), """
        import Bases.Base;
        import Bases.User;
        class Loud extends Base {
            static i64 calls = 0;
            public Loud() { super(); }
            public override f64 size() { Loud.calls += 1; Console.print("size"); return 2.0; }
        }
        """, "Gallery", {})
        workspace.add("Bases", manifest("Bases", folders={"Library.Core": "../Core"}),
                      Base="public class Base { public Base() {} public f64 size() { return 1.0; } }",
                      User="import Bases.Base;\n@ui public f64 draw(Base base) { return base.size(); }")
        declared = workspace.package / "btrc.toml"
        declared.write_text(declared.read_text() + 'Bases = { path = "../Bases" }\n')
        found = workspace.build().diagnostics
        self.assertEqual(2, len(found), found)
        self.assertTrue(any("'draw' forbids 'blocks'" in each for each in found), found)
        self.assertTrue(any("closure in 'main' forbids 'sharedMut'" in each for each in found), found)

    def test_an_implementation_in_another_package_keeps_the_restrictions_of_its_callers(self):
        workspace = self.program(("Console.print(spawn(() => asked(Loud())).join());",), """
        import Bases.IAsked;
        import Bases.User;
        class Loud implements IAsked {
            static i64 calls = 0;
            public Loud() {}
            public i64 ask() { Loud.calls += 1; return 2; }
        }
        """, "Gallery", {})
        workspace.add("Bases", manifest("Bases", folders={"Library.Core": "../Core"}),
                      IAsked="public interface IAsked { i64 ask(); }",
                      User="import Bases.IAsked;\npublic i64 asked(IAsked each) { return each.ask(); }")
        declared = workspace.package / "btrc.toml"
        declared.write_text(declared.read_text() + 'Bases = { path = "../Bases" }\n')
        found = workspace.build().diagnostics
        self.assertEqual(1, len(found), found)
        self.assertIn("reached 'sharedMut' via main > asked > IAsked.ask > Loud.ask", found[0])

    def test_an_override_checks_nothing_again_but_the_restrictions(self):
        base = "public class Base { public Base() {} public i64 size() { return 1; } }"
        user = "import Gallery.Base;\n@ui public i64 draw(Base base) { return base.size(); }"
        workspace = self.prints(["1"], "Base base = Base();", "Console.print(draw(base));",
                                before="import Gallery.Base;\nimport Gallery.User;\nimport Gallery.Other;\n",
                                Base=base, User=user, Other="public class Other { public Other() {} }")

        def rebuilt(text: str, errors: int = 0) -> list[str]:
            workspace.write("Other.btrc", text)
            result = workspace.build()
            self.assertEqual(errors, len(result.diagnostics), result.diagnostics)
            return [each for each in result.ran() if each.startswith("check") and " Gallery.Other" not in each]

        other = "import Gallery.Base;\npublic class Other extends Base {{ public Other() {{ super(); }} {} }}"
        self.assertEqual([], rebuilt(other.format("")))
        self.assertEqual([], rebuilt(other.format("public override i64 size() { return 2; }")))
        self.assertEqual([], rebuilt(other.format("public override i64 size() { return 3; }")))
        self.assertEqual([], rebuilt(other.format(
            'public override i64 size() { Console.print("size"); return 3; }'), errors=1))
        self.assertEqual([], rebuilt(other.format("public override i64 size() { return 3; }")))

    def test_the_restrictions_are_searched_again_only_when_what_code_does_changes(self):
        workspace = self.prints(["3"], "Console.print(draw(1));",
                                before="i64 less(i64 n) { return n - 1; }\ni64 more(i64 n) { return n + 2; }\n"
                                       "@ui i64 draw(i64 n) { return more(n); }\n")
        for old, new, searches in (("n + 2", "n + 5", 0), ("return n + 5", "return less(n + 5)", 1),
                                   ("n - 1", "n - 2", 0)):
            workspace.edit("Program.btrc", old, new)
            with mock.patch.object(effect_graph, "verify", wraps=effect_graph.verify) as search:
                self.assertEqual([], workspace.build().diagnostics)
            self.assertEqual(searches, search.call_count, new)

    def test_what_a_task_captures_is_checked_again_when_its_type_changes(self):
        workspace = self.prints(["3"], "Fixed three = Fixed();", "Console.print(spawn(() => three.size()).join());",
                                before="import Gallery.Fixed;\n",
                                Fixed="public class Fixed { public i64 n = 0; @send public i64 size() { return 3; } }")
        workspace.write("Fixed.btrc", "public class Fixed { public i64 n = 0; public i64 size() { self.n += 1; return 3; } }")
        self.assertIn("sharedMut", str(workspace.build().diagnostics))

    # Contracts

    def test_a_failed_contract_says_where_it_is(self):
        before = """
        class Box<T> {
            public i64 n;
            @requires(n > 0 && (n < 10 ||
                n == "a\\"b".length))
            public Box(i64 n) { self.n = n; }
            @ensures(result != 3) @requires(k != 7)
            public i64 at(i64 k) { return k; }
        }
        @inline @requires(n > 0) i64 half(i64 n) { return n / 2; }
        """
        for call, failed in (
                ("Box<i64>(0).n", 'precondition failed in Box.Box: n > 0 && (n < 10 || n == "a\\"b".length) '
                                  "(Gallery.Program, line 4)"),
                ("Box<i64>(1).at(3)", "postcondition failed in Box.at: result != 3 (Gallery.Program, line 7)"),
                ("Box<i64>(1).at(7)", "precondition failed in Box.at: k != 7 (Gallery.Program, line 7)"),
                ("half(-1)", "precondition failed in half: n > 0")):  # its code is in other modules' files too
            with self.subTest(call):
                workspace = self.program((f"Console.print({call});",), before, "Gallery", {})
                ran = subprocess.run([workspace.build().executable], capture_output=True, text=True)
                self.assertEqual((1, failed), (ran.returncode, ran.stderr.strip()))
        workspace.edit("Program.btrc", "\n", "\n\n\n")
        workspace.edit("Program.btrc", "half(-1)", "Box<i64>(2).at(3)")
        again = workspace.build()
        self.assertEqual(["check Gallery.Program.main"], [each for each in again.ran() if "check" in each])
        self.assertIn("line 9)", subprocess.run([again.executable], capture_output=True, text=True).stderr)

    # Text

    def test_an_escape_that_means_nothing_is_an_error(self):
        for line in ('string s = "a\\d";', 'string s = f"a\\d{1}";', "u8 c = u8('\\d');", 'string s = "\\u{41}";'):
            with self.subTest(line):
                self.assertIn("isn't an escape: a backslash is written '\\\\'", self.reports_code("E0001", line))
        self.prints(["\"'\\{}\t.", "'{1}"], r'''Console.print("\"\'\\\{\}\t.");''', "i64 one = 1;",
                    r'''Console.print(f"\'\{{one}\}");''')

    # Programs that crashed the compiler or gave C that doesn't compile

    def test_a_type_without_members_says_so(self):
        for line, type, name in (('Console.print(i64.parse("5"));', "i64", "parse"), ("Console.print(i64.top);", "i64", "top"),
                                 ("Console.print(f64.top());", "f64", "top"), ("bool.top = 1;", "bool", "top")):
            with self.subTest(line):
                self.assertIn(f"'{type}' has no member '{name}'", self.reports_code("E0101", line))
        generic = """
        class Has { public static bool ready() { return true; } }
        class Asks<R> { public static bool ask() { return %s; } }
        class Kept extends Asks<Has> {}
        """
        for asked, name in (("R.ready()", "ready"), ("R.count > 0", "count")):
            with self.subTest(asked):
                self.assertIn(f"'R' has no member '{name}'", self.reports_code("E0101", before=generic % asked))

    def test_a_closure_can_be_a_call_that_returns_nothing(self):
        self.prints(["hello", "3", "42"], "Counter counter = Counter();", "run(() => hello());",
                    "run(() => counter.add());", "each((n) => counter.add());", "each((n) => Console.print(n));",
                    "Function<void()> add = () => counter.add();", "add();", "run(() => counter.value = 40);",
                    "run(() => counter.value += 2);", "Console.print(counter.value);", before="""
        class Counter { public i64 value = 0; public void add() { self.value += 1; } }
        void hello() { Console.print("hello"); }
        void run(Function<void()> work) { work(); }
        void each(Function<void(i64)> work) { work(3); }
        """)

    @unittest.expectedFailure  # E0900: maximum recursion depth exceeded
    def test_a_list_can_have_more_items_than_python_can_nest(self):
        items = ", ".join(map(str, range(1200)))
        self.prints(["1200", "1199"], f"Vector<i64> numbers = [{items}];", "Console.print(numbers.length);", "Console.print(numbers[1199]);")

    @unittest.expectedFailure  # the whole text is one C literal, and gcc refuses one over 4,095 bytes
    def test_a_long_text_is_written_in_pieces_that_c_guarantees(self):
        workspace = self.prints(["5000"], f'string text = "{"abcdefghij" * 500}";', "Console.print(text.length);")
        self.assertLessEqual(max(map(len, re.findall(r'"((?:[^"\\\\]|\\\\.)*)"', workspace.c("Gallery.Program")))), 4095)

    def test_a_loop_keeps_a_null_check_of_what_it_only_reads(self):
        self.prints(["2"], "Console.print(count([\"a\", \"b\"]));", before="""
        i64 count(Vector<string>? keys) {
            if (keys == null) { return 0; }
            Map<string, i64> entries = Map<string, i64>(keys.length);
            for (i64 i = 0; i < keys.length; i += 1) { entries[keys[i]] = i; }
            return entries.length;
        }
        """)

    @unittest.expectedFailure  # E0103: expected a staticinit, found string
    def test_a_text_can_be_a_constant_of_a_module(self):
        self.prints(["a", "1"], "Console.print(NAME);", "Console.print(NAME.length);", before='const string NAME = "a";')

    def test_a_constant_of_a_struct_is_read_where_its_type_has_no_name(self):
        self.prints(["true", "2"], "Console.print(one());", "Console.print(BASE.next().n);", before="""
        struct Numbers { public i32 n = 0; public Numbers next() { return Numbers(self.n + 1); } }
        const Numbers BASE = Numbers(1);
        bool one() { return BASE.n == 1; }
        """)

    # Today it only says that no '==' takes them, or that an IEquatable is needed.
    @unittest.expectedFailure
    def test_a_struct_without_an_equality_says_which_field_is_why(self):
        for field, value, name, type in (
                ("Bare? made;", "null", "made", "Bare?"), ("Bare made;", "Bare()", "made", "Bare"),
                ("i64 id; Vector<i64> list;", "1, []", "list", "Vector<i64>"),
                ("i64 id; Inner inner;", "1, Inner(null)", "inner.link", "Bare?")):
            why = (f": Sample has no 'operator ==' because of its field '{name}' ({type}), so it has to declare one")
            before = f"class Bare {{}} struct Inner {{ Bare? link; }} struct Sample {{ {field} }}\n"
            for code, message, lines in (
                    ("E0106", "no '==' takes (Sample, Sample)", ["Console.print(one == one);"]),
                    ("E0106", "no '!=' takes (Sample, Sample)", ["Console.print(one != one);"]),
                    ("E0103", "'contains' requires an IEquatable, not Sample",
                     ["Vector<Sample> list = [one];", "Console.print(list.contains(one));"]),
                    ("E0102", "'Map<Sample, i64>' is no type: it takes an IKey, not Sample",
                     ["Map<Sample, i64> map = {};"])):
                with self.subTest(field, message=message):
                    self.assertIn(message + why, self.reports_code(code, f"Sample one = Sample({value});", *lines,
                                                                   before=before))

    # Today a parameter list or a result that `main` can't have is an error about a type in the shorthand's body.
    @unittest.expectedFailure
    def test_a_main_that_no_program_can_start_with_says_which_ones_can(self):
        for main in ("void main(Vector<string> args) {}", "i64 main() { return 1; }", "public string main() { return 1; }",
                     "i32 main(i32 count) { return 1; }", "i64 main(Vector<i64> args) { return 1; }"):
            with self.subTest(main):
                workspace = self.workspace("Gallery")
                workspace.write("Program.btrc", main + "\n")
                [message] = workspace.build().diagnostics
                self.assertTrue(message.startswith("Program.btrc:1:"), message)
                self.assertIn("error E0113: a program starts with one of `void main()`, `i32 main()` and "
                              "`i32 main(Vector<string> args)`", message)


class AStore(unittest.TestCase):
    """What the compiler keeps from the last build is used where it fits and is otherwise as if it weren't there."""

    def setUp(self):
        own_store(self)

    def test_two_checkouts_of_the_compiler_build_the_same_package(self):
        workspace = Workspace(self)
        (workspace.package / "btrc.toml").write_text(manifest("Hello", "Library.Core"))
        for name in ("one", "two", "one"):
            checkout = workspace.root / name
            if not checkout.exists():
                shutil.copytree(ROOT / "engine", checkout / "engine", ignore=shutil.ignore_patterns("__pycache__"))
                shutil.copytree(ROOT / "spec", checkout / "spec")
                shutil.copytree(ROOT / "tools", checkout / "tools", ignore=shutil.ignore_patterns("build"))
                shutil.copytree(ROOT / "stdlib" / "Core", checkout / "stdlib" / "Core",
                                ignore=shutil.ignore_patterns("build"))
            ran = subprocess.run([sys.executable, "-B", "-c", "import sys; from btrc.build import build; "
                                  "print(*build(*sys.argv[1:]).diagnostics)", workspace.package, workspace.store],
                                 env={**os.environ, "PYTHONPATH": str(checkout / "engine" / "python")},
                                 capture_output=True, text=True)
            self.assertEqual((ran.stdout, ran.stderr), ("\n", ""), name)

    def test_a_link_to_a_package_that_names_another_one_is_followed_again(self):
        workspace = Workspace(self)
        for name, number in (("first", 1), ("second", 2)):
            workspace.add(name, manifest("Library.Number"), Number=f"public i64 number() {{ return {number}; }}\n")
        (workspace.package / "btrc.toml").write_text(
            manifest("Hello", folders={"Library.Core": "../Core", "Library.Number": "../link"}))
        workspace.core()
        workspace.main("Console.print(number());", before="import Library.Number.Number;\n\n")
        for name, number in (("first", "1"), ("second", "2")):
            (workspace.root / "link").unlink(missing_ok=True)
            (workspace.root / "link").symlink_to(workspace.root / name)
            result = workspace.build()
            self.assertEqual((result.diagnostics, workspace.output(result)), ([], [number]))

    def test_a_damaged_store_is_read_as_if_it_were_empty(self):
        workspace = Workspace(self)
        first = workspace.build()
        self.assertEqual(first.diagnostics, [])
        kept = {path: path.read_bytes() for folder in ("actions", "blobs", "lang")
                for path in (workspace.store / folder).rglob("*") if path.is_file()}
        self.assertGreater(len(kept), 5)
        for name, damage in (("empty", lambda data: b""), ("cut short", lambda data: data[:len(data) // 2]),
                             ("zeros", lambda data: bytes(len(data)))):
            with self.subTest(name):
                shutil.rmtree(workspace.package / "build")
                for path, data in kept.items():
                    path.write_bytes(damage(data))
                result = workspace.build()
                self.assertEqual((result.diagnostics, workspace.output(result)), ([], HELLO))
                shutil.rmtree(workspace.package / "build")
                self.assertEqual(workspace.build().ran(), [])


if __name__ == "__main__":
    unittest.main()
