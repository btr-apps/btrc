"""What the compiler promises and must keep: a proven index stays in range, a restriction covers what a
release runs, and releasing an object of any size works. Each program here broke one of those.
"""

import re
import subprocess
import unittest

from test_language import Case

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
class Loud { @blocking(io) public ~Loud() { Console.print("drop"); } public void hello() {} }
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
                    self.assertIn("forbids 'throws'", self.reports_code(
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

    def test_every_kind_of_release_ends_what_is_proven(self):
        self.refuses_index("Killer? held = k;", "if (i < v.length) { held = null; return v[i]; }")
        self.refuses_index("if (i < v.length) { { Killer mine = Killer(v); } return v[i]; }")
        self.refuses_index("if (i < v.length) { Killer(v); return v[i]; }")
        self.refuses_index("if (i < v.length) { @weak Killer? seen = Killer(v); return v[i]; }")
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
                 "Kept kept = Kept.One(q);", "@weak Plain? seen = q;", "Plain p = q; @weak Plain? seen = p;")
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

    # What a release runs

    def test_a_restriction_covers_the_destructor_that_a_release_runs(self):
        holder = "class Holder { public Loud? item = null; @ui public void drop() { self.item = null; } }"
        found = self.reports_code("E0136", "Holder h = Holder();", "h.item = Loud();", "h.drop();", before=LOUD + holder)
        self.assertIn("forbids 'blocks'", found)
        self.assertIn("via Holder.drop > Loud > Loud.~", found)
        self.assertIn("this can drop the last reference to a 'Loud'", found)
        # A task can finish after its last owner drops it.
        self.prints(["true"], "Holder h = Holder();", "h.item = spawn(() => i64(7));", "h.drop();",
                    "Console.print(h.item == null);", before="""
        import Library.Core.Concurrency.Task;
        class Holder { public Task<i64>? item = null; @ui public void drop() { self.item = null; } }
        """)

    def test_a_closure_ends_nothing_that_it_takes_weakly(self):
        types = """
        class Shown { public Loud? loud = Loud(); public @ui Function<void()>? again = null; }
        class Rows { public Vector<@ui Function<void()>> all = []; @ui public void drop() { self.all.pop(); } }
        """
        rows = 'Shown shown = Shown();', 'Rows rows = Rows();'
        self.prints(["dropped", "drop"], *rows,
                    "rows.all.push(() => { Shown? one = @weak(shown); if (one != null) { one.again = null; } });",
                    "rows.drop();",
                    'Console.print("dropped");', "shown.loud = null;", before=LOUD + types)
        self.assertIn("via Rows.drop", self.reports_code(
            "E0136", *rows, "rows.all.push(() => { shown.again = null; });", "rows.drop();", before=LOUD + types))

    def test_a_reference_made_from_a_weak_one_can_be_the_last(self):
        """Only where another thread can have the object, and drop it while this code uses it."""
        sent = """
        class Sent { @blocking(io) public ~Sent() { Console.print("drop"); } @send public i64 hello() { return 1; } }
        class Seen { @weak public Sent? sent = null; @weak public Loud? loud = null; }
        """
        for use in ("seen.sent?.hello();", "Sent? one = seen.sent; one?.hello();"):
            with self.subTest(use):
                self.assertIn("via f > Sent > Sent.~", self.reports_code(
                    "E0136", before=f"{LOUD}{sent}@ui void f(Seen seen) {{ {use} }}"))
        self.prints(["drop"], "Loud loud = Loud();", "Seen seen = Seen();", "seen.loud = loud;", "f(seen);",
                    before=LOUD + sent + "@ui void f(Seen seen) { Loud? one = seen.loud; one?.hello(); }\n")

    def test_what_realtime_code_lets_go_of_ends_in_the_code_after_it(self):
        slot = LOUD + """
        class Slot { public Loud? loud = null; }
        @realtime void drop(Slot slot) { slot.loud = null; }
        void run(@realtime Function<void()> work) { work(); Console.print("ran"); }
        """
        self.prints(["drop", "returned", "drop", "ran"], "Slot slot = Slot();", "slot.loud = Loud();", "drop(slot);",
                    'Console.print("returned");', "slot.loud = Loud();", "run(() => { slot.loud = null; });", before=slot)
        for code in ("@ui void f(Slot slot) { drop(slot); }",
                     "@ui void f(@realtime Function<void()> work) { work(); }\n"
                     "void g(Slot slot) { f(() => { slot.loud = null; }); }"):
            self.assertIn("this can drop the last reference to a 'Loud'",
                          self.reports_code("E0136", before=f"{slot}\n{code}"))
        self.reports_code("E0103", before=slot + "@ui void f(@ui Function<void(Slot)> work) {}\nvoid g() { f(drop); }")

    def test_a_restriction_covers_what_each_kind_of_release_ends(self):
        def refused(function: str, via: str) -> None:
            self.assertIn(via, self.reports_code("E0136", before=f"import Library.Core.Vector;\n{LOUD}\n{function}"))

        refused("@ui void f(Vector<Loud> all) { all.clear(); }", "Storage.shorten > Memory.destroy > Memory.take > Loud > Loud.~")
        refused("@ui void f(Vector<Loud> all) { all.pop(); }", "Vector.pop > Memory.take > Loud > Loud.~")
        refused("@ui void f(Vector<Loud> all, Loud one) { all[0] = one; }",
                "Vector.operator []= > Memory.replace > Loud > Loud.~")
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

    def test_an_unused_generic_cast_contributes_no_destructor_to_an_interface(self):
        code = """
        interface IShape { void draw(); }
        @blocking(io) void write() {}
        class Box<T> implements IShape {
            public void draw() {}
            public ~Box() { write(); }
        }
        IShape asShape<T>(Box<T> item) { return item; }
        IShape asListShape<T>(Box<Vector<T>> item) { return item; }
        class Scene { public IShape? shape = null; @ui public void clear() { self.shape = null; } }
        """
        self.prints([], "Scene().clear();", before=code)
        found = self.reports_code("E0136", "Scene scene = Scene();", "scene.shape = asShape(Box<i64>());",
                                  "scene.clear();", before=code)
        self.assertIn("via Scene.clear > IShape > Box > Box.~", found)

    # An error on its way out while a release runs a destructor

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

    # A variable that a closure assigns

    AGENT = """
    class Agent {
        public i64 id;
        public Agent(i64 id) { self.id = id; }
        public void ping() { Console.print(self.id); }
    }
    """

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

    def test_a_contract_that_moves_names_its_new_line(self):
        workspace = self.program(("Console.print(Box<i64>(1).at(3));",), """
        class Box<T> {
            public i64 n;
            @requires(n > 0 && (n < 10 ||
                n == "a\\"b".length))
            public Box(i64 n) { self.n = n; }
            @ensures(result != 3)
            public i64 at(i64 k) { return k; }
        }
        """, "Gallery", {})
        self.assertIn("line 7)", self.ends(workspace.build()))
        workspace.edit("Program.btrc", "Box<i64>(1).at(3)", "Box<i64>(0).n")
        self.assertIn('Box.Box: n > 0 && (n < 10 || n == "a\\"b".length) (Gallery.Program, line 4)', self.ends(workspace.build()))
        workspace.edit("Program.btrc", "\n", "\n\n\n")
        workspace.edit("Program.btrc", "Box<i64>(0).n", "Box<i64>(2).at(3)")
        again = workspace.build()
        self.assertEqual(["check Gallery.Program.main"], [each for each in again.ran() if "check" in each])
        self.assertIn("line 9)", self.ends(again))

    def ends(self, built) -> str:
        """What a program says when it ends with an error."""
        return subprocess.run([built.executable], capture_output=True, text=True).stderr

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

    def test_a_main_that_no_program_can_start_with_says_which_ones_can(self):
        can = "a program starts with `void main()` or `i32 main()`, which can take `Vector<string> args`"
        for main, message in (
                ("i64 main() { return 1; }", f"E0121: {can}"), ("string main() { return 1; }", f"E0121: {can}"),
                ("i64 main(Vector<i64> args) { return 1; }", f"E0121: {can}"),
                ("string main(Vector<string> args) { return 1; }", f"E0121: {can}"),
                ("i32 main(i32 count) { return 1; }", "E0103: expected i32, found Vector<string>"),
                ("public string main() { return 1; }", "E0122: ")):
            with self.subTest(main):
                workspace = self.workspace("Gallery")
                workspace.write("Program.btrc", main + "\n")
                [found] = workspace.build().diagnostics
                self.assertRegex(found, rf"\AProgram\.btrc:1:\d+: error {re.escape(message)}")

    def test_a_main_with_the_arguments_returns_nothing_or_a_status(self):
        for main, status in (("void main(Vector<string> args) { if (args.length == 1) { return; } "
                              "throw IndexError(1, 0); }", 0),
                             ("i32 main(Vector<string> args) { return i32(args.length) + 6; }", 7)):
            with self.subTest(main):
                workspace = self.workspace("Gallery")
                workspace.write("Program.btrc", main + "\n")
                result = workspace.build()
                self.assertEqual(result.diagnostics, [])
                self.assertEqual(subprocess.run([result.executable], timeout=60).returncode, status)


if __name__ == "__main__":
    unittest.main()
