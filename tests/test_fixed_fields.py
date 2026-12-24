"""A private field that only its class's constructors assign never changes once the object is made, so a
proof about it holds across a call and a loop reads it once.

`Proven` has programs that need no check and no reference count in the loop because of that. `Changed` has a
field for each way in which one can still change: each program there has to keep its check, or to read the
new value.
"""

import re
import unittest

from test_bounds_proofs import CLASSES, Bounds

FIELDS = CLASSES + """
class Counter {
    public i64 n = 0;
    public void add() { self.n += 1; }
}
class Cells implements IIterable<i32> {
    private MemoryRange<i32> held;
    private i64 extent;
    public Cells(i64 extent) { self.held = range(extent); self.extent = extent; }
    @inline @realtime public i64 length { get => self.extent; }
    i32 getUnchecked(i64 index) { return index >= 0 && index < self.held.length ? self.held[index] : 0; }
    void setUnchecked(i64 index, i32 value) { self.held.tryFillRange(value, index, 1); }
    @proven(index < length => getUnchecked) @inline public i32 get(i64 index) { return self[index]; }
    @proven(index < length => getUnchecked) @inline public i32 operator [](i64 index) {
        if (index < 0 || index >= self.extent) { throw IndexError(index, self.extent); }
        return self.getUnchecked(index);
    }
    @proven(index < length => setUnchecked) @inline public void operator []=(i64 index, i32 value) {
        if (index < 0 || index >= self.extent) { throw IndexError(index, self.extent); }
        self.setUnchecked(index, value);
    }
}
class Table {
    private Cells cells;
    private Cells sums;
    private i64 width;
    public i64 reads = 0;
    public Table(i64 width) {
        self.width = width;
        self.cells = Cells(width * width);
        self.sums = Cells(width);
    }
    @inline @realtime public i64 size { get => self.width; }
    public i32 total(Counter c) {
        if (self.cells.length < 16 || self.sums.length < 4) { return -1; }
        c.add();
        for (i64 y = 0; y < 4; y += 1) {
            i32 sum = 0;
            for (i64 x = 0; x < 4; x += 1) { sum += self.cells[y * 4 + x]; c.add(); self.reads += 1; }
            self.sums[y] = sum;
        }
        c.add();
        return self.sums[3];
    }
}
"""


class Fields(Bounds):
    first = FIELDS
    check = re.compile(r"if \(failed__\d+\)")  # of an index, not the one that follows a call

    def body(self, workspace, name: str) -> str:
        return re.search(rf"Gallery__Program__{name}\([^)]*\) \{{.*?\n\}}\n", workspace.c("Gallery.Program"), re.S)[0]


class Proven(Fields):
    def test_a_length_after_a_call(self):
        self.proves(["2016", "3", "28"], ["afterCall(Cells(64), Counter())", "getter(Cells(8), Table(4), Counter())",
                                          "inTheLoop(Cells(8), Counter())"], """
i32 afterCall(Cells r, Counter counter) {
    if (r.length < 64) { return -1; }
    counter.add();
    i32 sum = 0;
    for (i64 i = 0; i < 64; i += 1) { sum += r[i]; }
    return sum;
}
i32 getter(Cells r, Table t, Counter counter) {
    if (t.size < 1 || t.size > r.length) { return -1; }
    counter.add();
    return r[t.size - 1];
}
i32 inTheLoop(Cells r, Counter counter) {
    i32 sum = 0;
    for (i64 i = 0; i < r.length; i += 1) { counter.add(); sum += r[i]; }
    return sum;
}
""")

    def test_a_loop_reads_a_fixed_field_once(self):
        workspace = self.prints(["54", "16", "0", "10", "6"], "Table t = Table(4);", "Console.print(t.total(Counter()));",
                                "Console.print(t.reads);", "Console.print(maybe(null));", "Console.print(maybe(Cells(5)));",
                                "Console.print(replaced(Cells(4), Cells(2)));", before=FIELDS + """
i32 maybe(Cells? r) {
    i32 sum = 0;
    for (i64 i = 0; r != null && i < r.length; i += 1) { sum += r[i]; }
    return sum;
}
i32 replaced(Cells r, Cells other) {
    Cells now = r;
    i32 sum = 0;
    for (i64 i = 0; i < 4 && i < now.length; i += 1) {
        sum += now[i];
        if (i == 3) { now = other; }
    }
    return sum;
}
""", corpus="Gallery")
        c = workspace.c("Gallery.Program")
        total = re.search(r"Table__total__direct__\([^)]*\) \{.*?\n\}\n", c, re.S)[0]
        self.assertNotRegex(total[total.index("for ("):total.rindex("Counter__add")], r"retain|store__|failed__\d")

    def test_a_loop_over_the_items_of_an_object(self):
        """It calls the object through the interface that a `for` needs."""
        workspace = self.prints(["28", "28"], "Console.print(items(Cells(8)));", "IIterable<i32> any = Cells(8);",
                                "i32 sum = 0;", "for each in any { sum += each; }", "Console.print(sum);",
                                before=FIELDS + """
i32 items(Cells r) {
    i32 sum = 0;
    for each in r { sum += each; }
    return sum;
}
""", corpus="Gallery")
        self.assertIn("(&fixed__", self.body(workspace, "items"))

    def test_a_loop_in_a_closure_and_one_that_is_left_early(self):
        self.prints(["28", "15", "caught", "cleaned", "6"], "Cells r = Cells(8);",
                    "Function<i32(i64)> f = (n) => upTo(r, n);", "Console.print(f(8));", "Console.print(inside(r)(6));",
                    'try { left(r, 9); } catch (IError e) { Console.print("caught"); }',
                    "Console.print(left(r, 4));", before=FIELDS + """
i32 upTo(Cells r, i64 n) {
    i32 sum = 0;
    for (i64 i = 0; i < n; i += 1) { sum += r[i]; }
    return sum;
}
Function<i32(i64)> inside(Cells r) {
    return (n) => {
        i32 sum = 0;
        for (i64 i = 0; i < n; i += 1) { sum += r[i]; }
        return sum;
    };
}
i32 left(Cells r, i64 n) {
    i32 sum = 0;
    try {
        for (i64 i = 0; i < n; i += 1) { sum += r[i]; }
    } finally {
        for (i64 i = 0; i < 1; i += 1) { if (n == 4) { Console.print("cleaned"); } sum += r[i]; }
    }
    return sum;
}
""", corpus="Gallery")


CHANGING = (FIELDS + """
class Window {
    private i64 size = 4;
    private i64 count = 4;
    private i64 steps = 4;
    private i64 taken = 4;
    private i64 late = 4;
    public i64 open = 4;
    private Cursor cursor = Cursor(4);
    public Function<void()> grow;
    public Window() {
        self.grow = () => {};
        self.grow = () => { self.late = 100; };
    }
    @inline @realtime public i64 width { get => self.size; }
    @inline @realtime public i64 length { get => self.count; }
    @inline @realtime public i64 stepped { get => self.steps; }
    @inline @realtime public i64 given { get => self.taken; }
    @inline @realtime public i64 closed { get => self.late; }
    @inline @realtime public i64 at { get => self.cursor.x; }
    public void assign() { self.size = 100; }
    public void add() { self.count += 96; }
    public void step() { for (i64 i = 0; i < 96; i += 1) { self.steps++; } }
    public void give(Window other) { other.taken = 100; }
    public void move(Holder h) { self.cursor.lead(h); }
}
class Early {
    private i64 size;
    public i32 seen = 0;
    public Early(MemoryRange<i32> r) {
        self.size = 4;
        if (self.size <= r.length) { self.size = 100; self.seen = r[self.size - 1]; }
    }
}
class Shown {
    private i64 size;
    public Shown(Function<void(Shown)> show) {
        self.size = 4;
        show(self);
        self.size = 100;
    }
    @inline @realtime public i64 width { get => self.size; }
}
class Drawing {
    private Cursor cursor = Cursor(1);
    private i64 unused = 0;
    @inline @realtime public i64 x { get => self.cursor.x; }
    @inline public i64 next() { return self.cursor.x + 1; }
    public void move() { self.cursor.go(); }
    public i64 moved() {
        i64 sum = 0;
        for (i64 i = 0; i < 3; i += 1) { sum += self.next(); self.move(); }
        return sum;
    }
}
""").replace("struct Cursor {", "struct Cursor {\n    @mut void go() { self.x += 10; }")


class Changed(Fields):
    first = CHANGING

    def test_a_field_that_code_assigns(self):
        """An assignment in a method, with an operator, through another object, in a closure and from outside."""
        self.keeps([f"{name}(range(8), Window())" for name in (
            "assigned", "added", "stepped", "given", "closure", "outside")], """
i32 assigned(MemoryRange<i32> r, Window w) {
    if (w.width > r.length) { return -1; }
    w.assign();
    return r[w.width - 1];
}
i32 added(MemoryRange<i32> r, Window w) {
    if (w.length > r.length) { return -1; }
    w.add();
    return r[w.length - 1];
}
i32 stepped(MemoryRange<i32> r, Window w) {
    if (w.stepped > r.length) { return -1; }
    w.step();
    return r[w.stepped - 1];
}
i32 given(MemoryRange<i32> r, Window w) {
    if (w.given > r.length) { return -1; }
    Window().give(w);
    return r[w.given - 1];
}
i32 closure(MemoryRange<i32> r, Window w) {
    if (w.closed > r.length) { return -1; }
    w.grow();
    return r[w.closed - 1];
}
i32 outside(MemoryRange<i32> r, Window w) {
    if (w.open > r.length) { return -1; }
    w.open = 100;
    return r[w.open - 1];
}
""")

    def test_a_field_that_the_constructor_assigns_again(self):
        self.prints(["caught"], "try { Early e = Early(range(8)); Console.print(e.seen); }",
                    'catch (IError e) { Console.print("caught"); }', before=CHANGING, corpus="Gallery")

    def test_an_object_that_its_constructor_shows_before_it_is_whole(self):
        found = self.checks(["3"], ["whole(range(8), Table(4), Counter())"], """
i32 whole(MemoryRange<i32> r, Table t, Counter counter) {
    if (t.size < 1 || t.size > r.length) { return -1; }
    counter.add();
    return r[t.size - 1];
}
i32 shown(MemoryRange<i32> r, Shown s, Counter counter) {
    if (s.width < 1 || s.width > r.length) { return -1; }
    counter.add();
    return r[s.width - 1];
}
""")
        self.assertEqual(found, {"whole": 0, "shown": 1})

    def test_a_structure_that_a_method_changes_in_place(self):
        self.prints(["36", "31", "2", "12", "22"], "Drawing d = Drawing();", "Console.print(d.moved());", "Console.print(d.x);",
                    "Drawing other = Drawing();",
                    "for (i64 i = 0; i < 3; i += 1) { Console.print(other.next()); other.move(); }",
                    before=CHANGING, corpus="Gallery")

    def test_a_private_structure_of_a_class_in_another_file(self):
        """A @mut method changes it in place, so the loop reads the object itself and not a copy."""
        part = """public struct Cursor { public i64 at = 0; @mut public void move() { self.at += 1; } }
public class Reader {
    private Cursor cursor = Cursor();
    @inline @realtime public i64 now { get => self.cursor.at; }
    public void step() { self.cursor.move(); }
}
"""
        workspace = self.program(("Reader r = Reader();", "i64 sum = 0;",
                                  "for (i64 i = 0; i < 4; i += 1) { r.step(); sum += r.now; }", "Console.print(sum);"),
                                 "import Gallery.Part;\n", "Gallery", {"Part": part})
        self.assertEqual(workspace.output(workspace.build()), ["10"])

    def test_a_variable_that_other_code_assigns_during_the_loop(self):
        """A closure that the loop calls can put another object in the variable, as the loop itself can."""
        self.prints(["14", "14"], "Console.print(captured(Cells(4)));", "Console.print(second(Cells(4)));",
                    before=CHANGING + """
i32 captured(Cells given) {
    Cells r = given;
    Function<void()> grow = () => { r = Cells(8); r[3] = 11; };
    i32 sum = 0;
    for (i64 i = 0; i < r.length && i < 4; i += 1) { if (i == 3) { grow(); } sum += r[i]; }
    return sum;
}
i32 second(Cells given) {
    Cells r = given;
    i32 sum = 0;
    for (i64 i = 0; i < 4; i += 1) { if (i == 3) { r = Cells(8); r[3] = 11; } sum += r[i]; }
    return sum;
}
""", corpus="Gallery")

    def test_a_field_that_starts_to_change(self):
        """Another module's proof is made again when the class assigns the field in a method."""
        part = """public class Part {{
    private i64 size = 4;
    @inline @realtime public i64 width {{ get => self.size; }}
    public void change() {{ {} }}
}}
"""
        lines = ("Part p = Part();", "MemoryRange<i32> r = MemoryRange.allocate<i32>(8);",
                 "try { Console.print(use(r, p)); } catch (IError e) { Console.print(\"caught\"); }")
        workspace = self.program(lines, """import Gallery.Part;

i32 use(MemoryRange<i32> r, Part p) {
    if (p.width < 1 || p.width > r.length) { return -1; }
    p.change();
    return r[p.width - 1];
}
""", "Gallery", {"Part": part.format("")})
        for body, expected in (("", "0"), ("self.size = 100;", "caught"), ("", "0")):
            workspace.write("Part.btrc", part.format(body))
            result = workspace.build()
            self.assertEqual(result.diagnostics, [])
            self.assertEqual(workspace.output(result), [expected])
            self.assertEqual("getUnchecked" in self.body(workspace, "use"), expected == "0")


# A name that anything in a file assigns counts for all its types, so the two structures name their fields differently.
SPANS = """
struct Span {
    private i64 size;
    public Span(i64 size) { self.size = size; }
    @inline @realtime public i64 length { get => self.size; }
    public i64 getUnchecked(i64 index) { return index; }
    @proven(index < length => getUnchecked) public i64 operator [](i64 index) {
        if (index < 0 || index >= self.size) { throw IndexError(index, self.size); }
        return index;
    }
    @mut public i64 field(Holder h) { if (self.size < 4) { return -1; } h.span = Span(1); return self[3]; }
    @mut public i64 getter(Holder h) { if (self.length < 4) { return -1; } h.span = Span(1); return self[3]; }
    @mut public i64 called(Holder h) { if (self.length < 4) { return -1; } h.cut(); return self[3]; }
    @mut public i64 whole() { if (self.length < 4) { return -1; } self = Span(1); return self[3]; }
}
struct Shrinks {
    private i64 left;
    public Shrinks(i64 left) { self.left = left; }
    @inline @realtime public i64 length { get => self.left; }
    @mut public void shrink() { self.left = 0; }
    public i64 getUnchecked(i64 index) { return index; }
    @proven(index < length => getUnchecked) public i64 operator [](i64 index) {
        if (index < 0 || index >= self.left) { throw IndexError(index, self.left); }
        return index;
    }
}
struct Pair { public Span a; public Span b; }
class Holder {
    public Span span;
    public Vector<Span> all = [Span(4)];
    public Holder(Span span) { self.span = span; }
    public void cut() { self.span = Span(1); self.all[0] = Span(1); }
}
void other() { }
"""
KEPT = ("if (s.length < 4) { return -1; } other(); return s[3];",
        "if (s.length < 4) { return -1; } Span t = less; t = s; return s[3];",
        "i64 n = 0; for (i64 i = 0; i < s.length; i += 1) { other(); n = s[i]; } return n;",
        "Span t = s; if (t.length < 4) { return -1; } h.cut(); return t[3];")
ENDED = ("return less[3];",
         "if (s.length < 4) { return -1; } return less[3];",
         "i64 n = less.length - 5; if (n < s.length) { return s[n]; } return -1;",
         "i64 n = less.length + 1; if (n < s.length) { n += 3; return s[n]; } return -1;",
         "if (s.length < 4) { return -1; } s = less; return s[3];",
         "if (s.length < 4) { return -1; } if (less.length == 1) { s = less; } return s[3];",
         "for (i64 i = 0; i < s.length; i += 1) { s = less; i64 n = s[i + 1]; } return -1;",
         "i64 most = s.length; for (i64 i = 0; i < most; i += 1) { i64 n = s[i]; s = less; } return -1;",
         "Span t = s; if (s.length < 4) { return -1; } t = less; return t[3];",
         "Span t = s; s = less; if (t.length < 4) { return -1; } return s[3];",
         "Pair p = Pair(s, less); if (p.a.length < 4) { return -1; } p.a = less; return p.a[3];",
         "Pair p = Pair(s, less); if (p.a.length < 4) { return -1; } p = Pair(less, less); return p.a[3];",
         "if (h.span.length < 4) { return -1; } h.span = less; return h.span[3];",
         "if (h.span.length < 4) { return -1; } h.cut(); return h.span[3];",
         "if (h.all[0].length < 4) { return -1; } h.cut(); return h.all[0][3];",
         "Shrinks t = Shrinks(4); if (t.length < 4) { return -1; } t.shrink(); return t[3];",
         "Shrinks t = Shrinks(4); if (t.length < 4) { return -1; } t.shrink(); other(); return t[3];",
         "var cut = () => { s = less; }; if (s.length < 4) { return -1; } cut(); return s[3];",
         "return h.span.field(h);", "return h.span.getter(h);", "return h.span.called(h);", "return s.whole();")


class Structures(Bounds):
    """A field that only a structure's constructor sets is as fixed as one of a class, until the variable or the
    place of the structure gets another value. `self` of a @mut method is such a place."""

    def built(self, code: str, calls: list[str], name: str) -> tuple[list[str], list[bool]]:
        """What each of the calls gives, and whether the C of the function that it calls reads an item without a check."""
        lines = [f'try {{ Console.print({call}); }} catch (IndexError e) {{ Console.print("caught"); }}' for call in calls]
        workspace = self.program(lines, code, "Gallery", {})
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        text = workspace.c("Gallery.Program")
        return workspace.output(result), ["getUnchecked" in re.search(
            rf"{name.format(n)} \{{.*?\n\}}\n", text, re.S)[0] for n in range(len(calls))]

    def results(self, bodies: tuple[str, ...]) -> tuple[list[str], list[bool]]:
        code = "".join(f"i64 read{n}(Span given, Span less, Holder h) {{ Span s = given; {body} }}\n"
                       for n, body in enumerate(bodies))
        return self.built(SPANS + code, [f"read{n}(Span(4), Span(1), Holder(Span(4)))" for n in range(len(bodies))],
                          r"Gallery__Program__read{}\([^)]*\)")

    def ended(self, bodies: tuple[str, ...]) -> None:
        found, _ = self.results(bodies)
        self.assertEqual({body: each for body, each in zip(bodies, found, strict=True) if each != "caught"}, {})

    def test_a_proof_lasts_while_nothing_can_change_the_structure(self):
        self.assertEqual(self.results(KEPT), (["3"] * len(KEPT), [True] * len(KEPT)))

    def test_a_proof_ends_where_the_structure_gets_another_value(self):
        self.ended(ENDED)


# A name that anything in a file assigns counts for all its types, so each field here has a name of its own.
OBJECTS = """
struct Span {
    private i64 size;
    public Span(i64 size) { self.size = size; }
    @inline @realtime public i64 length { get => self.size; }
    public i64 getUnchecked(i64 index) { return index; }
    @proven(index < length => getUnchecked) public i64 operator [](i64 index) {
        if (index < 0 || index >= self.size) { throw IndexError(index, self.size); }
        return index;
    }
}
struct Turning {
    private i64 now;
    public Turning(i64 now) { self.now = now; }
    @inline @realtime public i64 length { get => self.now; }
    public i64 getUnchecked(i64 index) { return index; }
    @proven(index < length => getUnchecked) public i64 operator [](i64 index) {
        if (index < 0 || index >= self.now) { throw IndexError(index, self.now); }
        return index;
    }
    @mut public void become(i64 now) { self = Turning(now); }
}
struct Pair { public Span a; public Span b; }
class Holder {
    public Keeps keeps;
    public Holder(Keeps keeps) { self.keeps = keeps; }
    public void cut() { self.keeps = Keeps(Span(1)); }
}
class Early {
    private Span early;
    public i64 seen = 0;
    public Early() {
        self.early = Span(4);
        if (self.early.length < 4) { return; }
        self.early = Span(1);
        self.seen = self.early[3];
    }
}
void other() { }
class Keeps {
    private Span held;
    private Span spare;
    private Span swapped;
    private Turning turned;
    private Pair parts;
    public Keeps(Span held) {
        self.held = held;
        self.spare = Span(1);
        self.swapped = held;
        self.turned = Turning(4);
        self.parts = Pair(held, held);
    }
    public void swap() { self.swapped = Span(1); }
    public void turn() { self.turned.become(1); }
    public void part() { self.parts.a = Span(1); }
"""
KEPT_IN_OBJECTS = ("if (self.held.length < 4) { return -1; } other(); return self.held[3];",
                   "if (from.held.length < 4) { return -1; } other(); return from.held[3];",
                   "if (self.held.length < 4) { return -1; } h.cut(); self.swap(); self.turn(); return self.held[3];",
                   "i64 n = 0; for (i64 i = 0; i < self.held.length; i += 1) { other(); n = self.held[i]; } return n;",
                   "i64 n = 0; for (i64 i = 0; i < self.held.length && i < from.held.length; i += 1) { other(); "
                   "n = self.held[i] + from.held[i]; } return n - 3;",
                   "Keeps k = from; if (k.held.length < 4) { return -1; } other(); return k.held[3];")
ENDED_IN_OBJECTS = ("return self.spare[3];",
                    "if (self.held.length < 4) { return -1; } return self.spare[3];",
                    "if (self.swapped.length < 4) { return -1; } self.swap(); return self.swapped[3];",
                    "Keeps same = self; if (self.swapped.length < 4) { return -1; } same.swap(); return self.swapped[3];",
                    "if (self.turned.length < 4) { return -1; } self.turn(); return self.turned[3];",
                    "if (self.turned.length < 4) { return -1; } self.turned.become(1); return self.turned[3];",
                    "if (self.parts.a.length < 4) { return -1; } self.part(); return self.parts.a[3];",
                    "Keeps k = from; if (k.held.length < 4) { return -1; } k = Keeps(Span(1)); return k.held[3];",
                    "Keeps k = from; var cut = () => { k = Keeps(Span(1)); }; if (k.held.length < 4) { return -1; } cut(); "
                    "return k.held[3];",
                    "Keeps k = from; for (i64 i = 0; i < k.held.length; i += 1) { i64 n = k.held[i]; k = Keeps(Span(1)); "
                    "n = k.held[i + 1]; } return -1;",
                    "if (h.keeps.held.length < 4) { return -1; } h.cut(); return h.keeps.held[3];",
                    "Keeps? k = from; if (k == null || k.held.length < 4) { return -1; } k = Keeps(Span(1)); return k.held[3];",
                    "Early e = Early(); return e.seen;")


class StructuresInObjects(Structures):
    """An object that holds an immutable structure in a fixed field. A @mut method can change one in place."""

    def results(self, bodies: tuple[str, ...]) -> tuple[list[str], list[bool]]:
        """What a method with each of the bodies gives, and whether its C reads an item without a check."""
        code = "".join(f"    public i64 read{n}(Keeps from, Holder h) {{ {body} }}\n" for n, body in enumerate(bodies))
        calls = [f"Keeps(Span(4)).read{n}(Keeps(Span(4)), Holder(Keeps(Span(4))))" for n in range(len(bodies))]
        return self.built(OBJECTS + code + "}\n", calls, r"Keeps__read{}__direct__\([^)]*\)")

    def test_a_proof_lasts_while_nothing_can_change_the_structure(self):
        self.assertEqual(self.results(KEPT_IN_OBJECTS), (["3"] * len(KEPT_IN_OBJECTS), [True] * len(KEPT_IN_OBJECTS)))

    def test_a_proof_ends_where_the_structure_gets_another_value(self):
        self.ended(ENDED_IN_OBJECTS)


if __name__ == "__main__":
    unittest.main()
