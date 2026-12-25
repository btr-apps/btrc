"""Code of the program's that runs at a place that doesn't name it, and changes there what a proof rests on.

Each program reads the length of a list, lets such code run, and then reads an index that was right for the
old list. The code gives the object a shorter list, so the index has to be checked again: the program prints
4 for the old list or `caught` for the new one, and never anything else. engine/python/btrc/changes.py has
the rules that decide this.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_changes
"""

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from btrc.build import build
from test_language import Case
from manifests import manifest
from test_elision import fn_body

HOLDER = """
class Holder {
    public Vector<i32> list = [1, 2, 3, 4];
    public Vector<i32> less = Vector<i32>(16);
    public Item? item = null;
    public i64 made = 0;
    public Holder() { self.less.push(9); }
    public i32 shorten() { self.list = self.less; return 0; }
    public i32 now { get { return self.shorten(); } }
}
class Plain { public i64 n = 0; public Plain? next = null; public i64 me() { return self.n; } }
class Item {
    public Holder holder;
    public Item(Holder holder) { self.holder = holder; }
    ~Item() { self.holder.list = self.holder.less; }
    public bool replaced(Slot slot, Holder other) { slot.item = Item(other); return true; }
}
class Slot { public Item item; public Slot(Holder h) { self.item = Item(h); } }
"""

# A C library that keeps a function value and calls it later.
HEADER = """#include <stdint.h>
typedef int32_t (*math_cb_t)(void *ctx, int32_t x);
static math_cb_t kept_fn;
static void *kept_ctx;
static inline int32_t keep(math_cb_t fn, void *ctx, int32_t x) { kept_fn = fn; kept_ctx = ctx; return x; }
static inline int32_t run_kept(int32_t x) { return kept_fn(kept_ctx, x); }
"""
BINDINGS = """[[native.bindings]]
module = "CbApp.Raw"
conventions = "c"
header = ["cb_probe.h"]
symbols = ["run_kept"]

[[native.bindings.callbacks]]
name = "MathCb"
c-result = "int32_t"
result = "i32"
closed-value = "-99"
params = [
    { name = "ctx", c-type = "void *", role = "context" },
    { name = "x", c-type = "int32_t", type = "i32" },
]
calls = [{ symbol = "keep", fn = "fn", ctx = "ctx", fn-c-type = "math_cb_t" }]
"""


class Changes(Case):
    def caught(self, code: str, expected: str = "caught"):
        """`code` is a function `i32 read(Holder h)` whose last index is one too many when it gets there."""
        return self.prints([expected], "Holder h = Holder();", "try { Console.print(read(h)); }",
                    'catch (IndexError e) { Console.print("caught"); }', before=HOLDER + code, corpus="Gallery")

    def between(self, code: str, before: str = "") -> None:
        """Whether an index is checked again after a statement."""
        self.caught(f"{before}\ni32 read(Holder h) {{\n    if (h.list.length < 4) {{ return -1; }}\n    {code}\n"
                    "    return h.list[3];\n}\n")

    def stays(self, *codes: str, before: str = "") -> None:
        """The list is the old one after each statement: where an object is made, or one ends that has no destructor, no other
        code runs."""
        reads = "".join(f"i32 read{n}(Holder h, Vector<Plain> old) {{\n    if (h.list.length < 4) {{ return -1; }}\n"
                        f"    {code}\n    return h.list[3];\n}}\n" for n, code in enumerate(codes))
        self.prints(["4 0"] * len(codes), "Vector<Plain> old = [Plain(), Plain()];",
                    *(f'{{ Holder h = Holder(); i32 found = read{n}(h, old); Console.print(f"{{found}} {{h.made}}"); }}'
                      for n in range(len(codes))), before=HOLDER + before + reads, corpus="Gallery")

    def whole(self, code: str, **files: str) -> list[str]:
        with tempfile.TemporaryDirectory() as folder:
            package = Path(folder) / "Inside"
            package.mkdir()
            core = os.path.relpath(Path(__file__).resolve().parents[1] / "stdlib" / "Core", package.resolve())
            files["btrc.toml"] = files.get("btrc.toml", "") + "\n" + manifest("Inside", folders={"Library.Core": core})
            for name, text in {"Main.btrc": code, **files}.items():
                (package / name).write_text(text)
            result = build(package, self.store, jobs=2)
            self.assertEqual(result.diagnostics, [])
            done = subprocess.run([result.executable], capture_output=True, text=True, timeout=60)
        self.assertEqual((done.stderr, done.returncode), ("", 0))
        return done.stdout.splitlines()


class Made(Changes):
    def test_where_an_object_is_made(self):
        self.stays("Plain one = Plain();", "Vector<i64> some = [1, 2];", "MemoryRange<u8> r = MemoryRange.allocate<u8>(2);",
                   "make();", before="void make() { Plain one = Plain(); }\n")

    def test_where_a_function_value_or_a_cell_is_made(self):
        self.stays("Function<i64()> f = () => h.made;", "i64 k = 1; Function<void()> f = () => { k += 1; };",
                   "Function<i32()> f = h.shorten;")

    def test_a_function_value_that_keeps_an_object(self):
        """Before a read, before a write, and in a loop. A write that gets through although the list became shorter is wrong
        too."""
        loop, codes = "for (i64 i = 3; i < {0}.length; i += 1)", []
        for list in ("h.list", "v"):
            start = "Plain q = old[1]; Vector<i32> v = h.list; if ({0}.length < 4) {{ return -1; }}"
            for keeps in ("Function<i64()> f = () => q.n;", "Function<i64()> f = q.me;"):
                codes += [each.format(list) for each in (
                    f"{start} {keeps} if (h.made == 0) {{{{ return {{0}}[3]; }}}}", f"{start} {keeps} {{0}}[3] = 4;",
                    f"{start} {loop} {{{{ {keeps} return {{0}}[i]; }}}}", f"{start} {loop} {{{{ {keeps} {{0}}[i] = 4; }}}}")]
        self.stays(*codes)

    def test_where_a_reference_ends(self):
        self.stays("if (h.made == 0) { Plain one = old[1]; }", "i64 n = old[1].n;",
                   "old[1].next = old[0]; old[1].next = null;", "{ Vector<i32> same = h.less; }", "string s = f\"{old[1].n}\";")


class Destructors(Changes):
    def test_a_variable_that_ends_with_its_block(self):
        self.between("if (h.made == 0) { Item one = Item(h); }")

    def test_an_object_that_nothing_keeps(self):
        self.between("Item(h);")

    def test_a_place_that_gets_another_value(self):
        self.between("Item? one = Item(h); one = null;")
        self.caught("""
i32 read(Holder h) {
    h.item = Item(h);
    if (h.list.length < 4) { return -1; }
    h.item = null;
    return h.list[3];
}
""")

    def test_an_object_in_a_condition(self):
        """What the right side of an operator makes ends with that side, so before the branch. What the condition
        itself makes ends after the whole statement."""
        read = """
i32 read(Holder h) {
    if (%s) { return h.list[3]; }
    return -1;
}
"""
        self.caught(read % "h.made == 0 && (Item(h).holder === h && h.list.length >= 4)")
        self.caught(read % "Item(h).holder === h && h.list.length >= 4", "4")

    def test_an_object_that_a_condition_keeps_for_a_call(self):
        """`replaced` gives the slot another item, so the condition has the last reference to the old one."""
        self.caught("""
i32 read(Holder h) {
    Slot slot = Slot(h);
    Holder other = Holder();
    if (h.made == 0 && (slot.item.replaced(slot, other) && h.list.length >= 4)) { return h.list[3]; }
    return -1;
}
""")

    def test_an_object_that_a_statement_keeps_for_a_call(self):
        self.caught("""
i32 read(Holder h) {
    Slot slot = Slot(h);
    Holder other = Holder();
    if (slot.item.replaced(slot, other)) {
        if (h.list.length < 4) { return -1; }
    } else {
        return -2;
    }
    return h.list[3];
}
""")

    def test_an_object_that_a_switch_reads(self):
        """It ends after the switch."""
        self.caught("""
enum Kind { One, Two }
class Kinds { Item item; public Kind kind = Kind.One; public Kinds(Holder h) { self.item = Item(h); } }
i32 read(Holder h) {
    i32 found = 0;
    switch (Kinds(h).kind) {
        case Kind.One: { if (h.list.length < 4) { return -1; } found = h.list[3]; }
        case Kind.Two: { return -2; }
    }
    return found == 4 ? h.list[3] : 0;
}
""")


class Calls(Changes):
    def test_a_function_value(self):
        self.between("Function<i32()> f = h.shorten; f();")
        self.between("run(() => h.shorten());", before="i32 run(Function<i32()> f) { return f(); }")

    def test_a_function_value_that_native_code_kept(self):
        """The function that runs it is given nothing."""
        for code in ("run_kept(0);", "later();", "i32 n = quiet();", "i32 n = Late().n;", "Numbers b = BASE; bool same = b == b;",
                     "Numbers b = BASE; bool same = b.same(b);", "Numbers b = BASE; bool same = b.base();",
                     "Numbers b = BASE; i32 n = b.direct();", "Numbers b = BASE; i32 n = b.through();",
                     "Numbers b = BASE; i32 n = b.getter;", "bool same = Numbers.based(1);",
                     "i64 n = named(1);", "i64 n = other(1);", "bool same = constant(1);"):
            with self.subTest(code=code):
                self.assertEqual(["caught"], self.whole("import Inside.Names;\nimport Inside.Raw;\n" + HOLDER + """
void later() { run_kept(0); }
@realtime @send i32 quiet() { return run_kept(0); }
struct Late { i32 n = run_kept(0); }
i64 u8(i64 a) { run_kept(0); return a; }
i64 named(i64 a) { return u8(a); }
i64 other(i64 a) { return u16(a); }
bool constant(i64 a) { Numbers b = BASE; return i8 == i8; }
const Numbers i8 = Numbers(1);
const Numbers BASE = Numbers(1);
struct Numbers {
    public i32 n = 0;
    @dsp public bool operator ==(Numbers other) { return run_kept(0) == other.n; }
    @dsp public bool same(Numbers other) { return self == other; }
    @dsp public bool base() { return BASE == BASE; }
    public static bool based(i64 a) { return BASE == BASE; }
    @dsp public i32 direct() { return self.n + run_kept(0); }
    @dsp public i32 getter { get => run_kept(0); }
    @dsp public i32 through() { return self.getter; }
}
i32 read(Holder h) { if (h.list.length < 4) { return -1; } """ + code + """ return h.list[3]; }
void main() {
    Holder h = Holder();
    MathCb cb = MathCb((i32 x) => { h.list = h.less; return 0; });
    try { keep(cb, 1); Console.print(read(h)); }
    catch (IndexError e) { Console.print("caught"); }
    finally { cb.close(); }
}
""", **{"cb_probe.h": HEADER, "btrc.toml": BINDINGS.replace("CbApp", "Inside"),
        "Names.btrc": "import Inside.Raw;\npublic i64 u16(i64 a) { run_kept(0); return a; }\n"}))

    def test_an_interface_an_operator_a_getter_and_an_iterator(self):
        before = """
interface IChange { i32 change(); i64 next(i64 a); }
class Change implements IChange, IFormattable, IHashable {
    Holder holder;
    public Change(Holder holder) { self.holder = holder; }
    public i32 change() { return self.holder.shorten(); }
    public i64 next(i64 a) { self.holder.shorten(); return a; }
    public i32 value { get => self.holder.shorten(); }
    public string toString() { self.holder.shorten(); return "x"; }
    public u64 hashCode() { self.holder.shorten(); return 1; }
    public bool operator ==(Change other) { self.holder.shorten(); return true; }
}
class Steps implements IIterable<i32> {
    Holder holder;
    public Steps(Holder holder) { self.holder = holder; }
    public i64 length { get { self.holder.shorten(); return 1; } }
    public i32 get(i64 index) { return self.holder.shorten(); }
}
i64 count(IIterable<i32> items) { return items.length; }
"""
        for code in ("IChange c = Change(h); c.change();", "IChange c = Change(h); i64 n = c.next(1);",
                     "Change c = Change(h); i32 n = c.value;", "i32 n = h.now;",
                     "Change c = Change(h); bool same = c == c;", "Change c = Change(h); string s = f\"{c}\";",
                     "Change c = Change(h); u64 n = c.hashCode();", "for each in Steps(h) { h.made += 1; }",
                     "Set<Change> s = Set<Change>(); s.add(Change(h));", "i64 n = count(Steps(h));"):
            with self.subTest(code=code):
                self.between(code, before)

    def test_an_atomic_number_that_another_thread_can_change(self):
        """Each read of it gives a new number, so a test of one read says nothing of the next."""
        result = self.program(("Holder h = Holder();",), HOLDER + """
@noThrow i32 read(Holder h, Atomic<i64> at) {
    if (at.get() >= 0 && at.get() < h.list.length) { return h.list[at.get()]; }
    return -1;
}
""", "Gallery", {}).build()
        self.assertEqual([each.split("error ")[1][:5] for each in result.diagnostics], ["E0136"])

    def test_the_number_of_a_ring_that_another_thread_fills(self):
        """It can be higher at each read, while the length of a list stays."""
        for ring, reader in ("SPSCRing", "SPSCReader"), ("MPSCRing", "MPSCReader"):
            for code in ("i64 n = 0; if (q.availableRead <= v.length) { while (n < q.availableRead) { i64 one = v[n]; n += 1; } }",
                         "if (q.availableRead < v.length) { i64 one = v[q.availableRead]; }",
                         "if (q.availableRead == 1 && v.length == 1) { i64 one = v[q.availableRead - 1]; }"):
                with self.subTest(ring=ring, code=code):
                    result = self.program(("",), f"import Library.Core.Concurrency.{ring};\n"
                                          f"@noThrow void read({reader}<i64> q, Vector<i64> v) {{ {code} }}\n", "Gallery", {}).build()
                    self.assertEqual([each.split("error ")[1][:5] for each in result.diagnostics], ["E0136"], result.diagnostics)

    def test_a_thread_can_not_be_given_an_object_that_can_change(self):
        lines = ("Holder h = Holder();", "Task<i32> task = spawn(h.shorten);")
        result = self.program(lines, HOLDER, "Gallery", {}).build()
        self.assertIn("no 'spawn' takes", " ".join(result.diagnostics))

    def test_a_part_of_a_case_that_a_closure_shares(self):
        """The closure is made in the arm, and the shared variable where the arm starts."""
        some = "enum Some { One, Two(Holder held) }"
        self.between("switch (Some.Two(h)) { case Some.Two(got): { Function<i32()> f = () => got.shorten(); f(); } "
                     "case Some.One: { return -2; } }", some)
        self.stays("i32 n = 0; switch (Some.Two(h)) { case Some.Two(got): { "
                   "Function<void()> f = () => { got = Holder(); }; n = h.list[3]; } "
                   "case Some.One: { return -1; } }", before=some + "\n")

    def test_a_struct_whose_method_has_the_object(self):
        self.between("Way(h).go();", before="struct Way { Holder h; public void go() { self.h.shorten(); } }")

    def test_a_function_of_numbers_that_calls_nothing(self):
        """It needs no restriction of its own. `read` is @noThrow, so it is an error if its index is checked."""
        self.prints(["4"], "Holder h = Holder();", "Console.print(read(h));", corpus="Gallery", before=HOLDER + """
i64 twice(i32 a) { return i64(a) * 2; }
bool small(i64 a) { i64 b = 0; for (i64 i = 0; i < a; i += 1) { b += i; } return b < 9; }
struct Numbers {
    public i64 n = 0;
    public static i64 half(i64 a) { return a >> 1; }
    @mut public void add(i64 a) { self.n += a; }
    public i64 plus(i64 a) { return self.n + a; }
}
class Bits { public static i64 low(i64 a) { return a & 7; } }
@noThrow i32 read(Holder h) {
    Numbers all = Numbers();
    if (h.list.length < 4) { return -1; }
    i64 n = twice(1);
    if (small(n)) { n = Numbers.half(Bits.low(n)); }
    all.add(n);
    n = all.plus(n);
    return h.list[3];
}
""")

    def test_a_function_that_calls_only_functions_of_numbers(self):
        """`Math` is of a @native package, and `clean` and `clamp` are given only numbers. A division is such a call
        too. All are @noThrow, so it is an error if an index is checked."""
        self.prints(["2 0 0.5 1 6"], "Vector<f64> all = [4.0, -1.0, 0.5];", "cleanAll(all);",
                    'Console.print(f"{all[0]} {all[1]} {all[2]} {limited([Limit()], [1.0], 0)} {half([12], 0)}");',
                    corpus="Gallery", before="""
import Library.Core.Math;
enum Way { Up, Down }
struct Limit {
    public f64 most = 2.0;
    public Way way = Way.Up;
    @noThrow public f64 clamp(f64 x) { return Math.min(x, self.most); }
}
f64 clean(f64 x) { return Math.isFinite(x) ? Math.clamp(x, 0.0, 2.0) : 0.0; }
@noThrow void cleanAll(Vector<f64> v) { for (i64 i = 0; i < v.length; i += 1) { v[i] = clean(v[i]); } }
@noThrow f64 limited(Vector<Limit> a, Vector<f64> b, i64 i) {
    if (i < 0 || i >= a.length || i >= b.length) { return 0.0; }
    f64 inside = a[i].clamp(9.0);
    return inside * 0.5 * b[i];
}
@noThrow i64 half(Vector<i64> v, i64 i) { return i >= 0 && i < v.length ? (v[i] & 255) / 2 : 0; }
""")

    def test_a_function_of_numbers_that_can_throw(self):
        """`a / b` calls a function that makes an error, which these can't. That is an error of the program."""
        workspace = self.program(("Console.print(zero() + half());",), """
@noThrow i64 divide(i64 a, i64 b) { return a / b; }
@alloc(none) i64 rest(i64 a, i64 b) { return a % b; }
@realtime i64 fine(i64 a, i64 b) { return b > 0 ? a / b : 0; }
@noThrow i64 other(i64 a = i64(10) / i64(0)) { return a; }
i64 zero(i64 a = 10 / 0) { return a; }
i64 half(i64 a = 10 / 2) { return a; }
""", "Gallery", {})
        self.assertEqual([(line.split(":")[1], line.split("'")[1::2][:2]) for line in workspace.build().diagnostics], [
            ("2", ["divide", "throws"]), ("3", ["rest", "allocates"]), ("5", ["other", "throws"])])

    def test_a_call_on_what_may_be_missing(self):
        """It runs after its object is read, and before its own arguments are."""
        self.prints(["1 1"], "Vector<Part> parts = [Part(), Part()];", "Part.addAll(parts);",
                    'Console.print(f"{parts[0].below()} {parts[1].below()}");', corpus="Gallery", before="""
class Part {
    public i64 n = 0;
    Part? next = null;
    public Part(bool more = true) { if (more) { self.next = Part(false); } }
    @noThrow public void add() { self.n += 1; }
    public i64 below() { Part? next = self.next; return next == null ? -1 : next.n; }
    @noThrow public static void addAll(Vector<Part> v) { for (i64 i = 0; i < v.length; i += 1) { v[i].next?.add(); } }
}
""")
        self.caught("Plain? cut(Holder h) { h.shorten(); return Plain(); }\ni32 read(Holder h) {\n"
                    "    if (h.list.length < 4) { return -1; }\n    cut(h)?.take(h.list[3]);\n    return 0;\n}\n")

    def test_the_default_value_of_a_parameter(self):
        """The caller works it out, so the function itself still runs no other code."""
        self.prints(["255", "26", "4"], "Console.print(pack());", "Console.print(other() + other(1));",
                    'Console.print(count() + count("a"));', before="""
const i64 WIDE = 9;
i64 seven() { return 7; }
i64 pack(i64 a = 255) { return a; }
i64 other(i64 a = seven(), i64 b = WIDE) { return a + b; }
@noThrow i64 count(string text = "abc") { return text.length; }
""")

    def test_a_function_of_numbers_that_makes_or_ends_an_object(self):
        """What they make and end has no destructor, so the list stays."""
        names = "list", "text", "closure", "shared", "named", "calls", "inside", "Maker.value"
        self.stays(*(f"i64 n = {each}(1);" for each in names), "Twice two = Twice(1);", before="""
struct Twice { public i64 n; public Twice(i64 a) { Vector<i64> v = [a, a]; self.n = v[1]; } }
i64 list(i64 a) { return [a, 1][0]; }
i64 text(i64 a) { return f"{a}".length; }
i64 closure(i64 a) { Function<i64()> f = () => a; return 1; }
i64 shared(i64 a) { i64 k = a; Function<void()> f = () => { k += 1; }; return k; }
void make() { Plain one = Plain(); }
i64 named(i64 a) { var f = make; f(); return a; }
i64 calls(i64 a) { make(); return a; }
i64 inside(i64 a) { return Maker.value(a); }
class Maker { public static i64 value(i64 a) { make(); return a; } }
""")

    def test_a_method_that_changes_only_its_own_structure(self):
        """It calls nothing and can't allocate. `last` is @realtime, so it is an error if its index is checked."""
        self.assertEqual(["4", "caught", "caught", "caught", "caught"], self.whole("""
struct Step { public i64 n = 3; @realtime @mut public void next() { self.n += 1; } }
class Bank {
    public Step step = Step();
    public Vector<i32> list = [1, 2, 3, 4];
    public Bank() {}
    @realtime public i32 last() { if (self.list.length < 4) { return -1; } self.step.next(); return self.list[3]; }
    public i32 own() {
        if (self.step.n < 0 || self.step.n >= self.list.length) { return -1; }
        self.step.next();
        return self.list[self.step.n];
    }
    public i32 other(Bank same) {
        if (self.step.n < 0 || self.step.n >= self.list.length) { return -1; }
        same.step.next();
        return self.list[self.step.n];
    }
    public i32 local(Step step) {
        Step mine = step;
        if (mine.n < 0 || mine.n >= self.list.length) { return -1; }
        mine.next();
        return self.list[mine.n];
    }
    public i32 loop() {
        for (self.step.n = 0; self.step.n < self.list.length; self.step.next()) { self.step.next(); i32 at = self.list[self.step.n]; }
        return 0;
    }
}
void tell(Function<i32()> code) {
    try { Console.print(code()); } catch (IndexError e) { Console.print("caught"); }
}
void main() {
    tell(() => Bank().last());
    tell(() => Bank().own());
    tell(() => { Bank b = Bank(); return b.other(b); });
    tell(() => Bank().local(Step()));
    tell(() => { Bank b = Bank(); b.list.push(5); return b.loop(); });
}
"""))

    def test_a_method_that_changes_a_private_field_of_another_file(self):
        """The file that calls it doesn't see the field."""
        self.assertEqual(["2", "caught", "caught", "caught"], self.whole("""
import Inside.At;
class Keeper { public At place = At(3); public Vector<i64> list = [1, 2, 3, 4]; }
i64 which(Keeper k) {
    i64 n = 0;
    if (k.place.pos < 5) { k.place.add(50); if (k.place.pos < 5) { n = 1; } else { n = 2; } }
    return n;
}
i64 read(Keeper k, Keeper same) {
    if (k.place.pos < 0 || k.place.pos >= k.list.length) { return -1; }
    same.place.add(50);
    return k.list[k.place.pos];
}
i64 local(Keeper k) {
    At at = k.place;
    if (at.pos < 0 || at.pos >= k.list.length) { return -1; }
    at.add(50);
    return k.list[at.pos];
}
i64 divided(Keeper k) {
    if (k.place.pos == 0) { return -1; }
    k.place.add(0 - k.place.pos);
    return 10 / k.place.pos;
}
void tell(Function<i64()> code) {
    try { Console.print(code()); } catch (IError e) { Console.print("caught"); }
}
void main() {
    tell(() => which(Keeper()));
    tell(() => { Keeper k = Keeper(); return read(k, k); });
    tell(() => local(Keeper()));
    tell(() => divided(Keeper()));
}
""", **{"At.btrc": """
public struct At {
    private i64 at;
    public At(i64 at) { self.at = at; }
    public i64 pos { get => self.at; }
    @mut public void add(i64 a) { self.at += a; }
}
"""}))

    def test_a_call_that_throws_and_is_caught(self):
        self.between("try { fail(h); } catch (StateError e) { h.made = 1; }",
                     before='void fail(Holder h) { h.shorten(); throw StateError("x"); }')

    def test_code_that_runs_whichever_way_a_block_is_left(self):
        for code in ("i32 n = 0; try { h.shorten(); } finally { n = h.list[3]; } return n;",
                     "try { h.made = 1; fail(h); } catch (StateError e) { return h.list[3]; } return 0;",
                     "while (true) { try { break; } finally { h.shorten(); } } return h.list[3];"):
            with self.subTest(code=code):
                self.caught(f"""
void fail(Holder h) {{ h.shorten(); throw StateError("x"); }}
i32 read(Holder h) {{
    if (h.list.length < 4) {{ return -1; }}
    {code}
}}
""")

    def test_a_call_in_the_expression_that_reads(self):
        for code in ("if (h.list.length >= 4 && h.shorten() == 0) { return h.list[3]; }",
                     "if (!(h.list.length < 4 || h.shorten() != 0)) { return h.list[3]; }",
                     "return h.list.length >= 4 ? (h.shorten() == 0 ? h.list[3] : 1) : -1;",
                     "while (h.list.length >= 4 && h.shorten() == 0) { return h.list[3]; }",
                     "if (h.list.length >= 4) { h.list[3] = emptied(h.list); }",
                     "if (h.list.length >= 4) { return h.shorten() + h.list[3]; }",
                     "if (h.list.length >= 4) { return add(h.shorten(), h.list[3]); }",
                     "for (i64 i = 0; i < h.list.length; i += i64(h.shorten())) { h.made += i64(h.list[i + 3]); }"):
            with self.subTest(code=code):
                self.caught("i32 add(i32 a, i32 b) { return a + b; }\ni32 emptied(Vector<i32> v) { v.clear(); return 0; }\n"
                            f"i32 read(Holder h) {{ {code} return -1; }}\n")
        # An assignment keeps the list that it started with, which still has its four items.
        self.caught("i32 read(Holder h) { if (h.list.length >= 4) { h.list[3] = h.shorten(); } return -1; }\n", "-1")

    def test_a_later_operand_that_changes_what_an_earlier_one_reads(self):
        """C can run what is written later first, so the index before it is checked where it runs."""
        forms = ("return h.list[3] + h.shorten();", "return add(h.list[3], h.shorten());",
                 "i32 sum = 0; sum += h.list[3] + h.shorten(); return sum;",
                 "var (a, _) = (h.list[3], h.shorten()); return a;",
                 "return Math.max(h.list[3], h.shorten());", "return h.list[3] + (h.made == 0 ? h.shorten() : 0);",
                 "return [h.list[3], h.shorten()][0];", "return Two(h.list[3], h.shorten()).a;",
                 "h.other[0] = h.list[3] + h.shorten(); return h.other[0];",
                 "for (i64 i = 3; h.list[i] + h.shorten() == 4; i += 1) { return 4; } return -1;",
                 "return h.list[3] + h.list[3] - h.list[3] + h.shorten();", "return h.list[3] + (h.shorten() + h.shorten());")
        code = "".join(f"i32 read{n}(Holder h) {{ if (h.list.length < 4) {{ return -1; }} {form} }}\n"
                       for n, form in enumerate(forms))
        calls = "".join(f"try {{ Console.print(read{n}(Holder())); }} catch (IndexError e) {{ Console.print(\"4\"); }}\n"
                        for n in range(len(forms)))
        found = self.whole(HOLDER.replace("less =", "other = [0];\n    public Vector<i32> less =") + "import Library.Core.Math;\n"
                           "struct Two { public i32 a; public i32 b; }\ni32 add(i32 a, i32 b) { return a + b; }\n"
                           f"{code}void main() {{\n{calls}}}\n")
        self.assertEqual({form: each for form, each in zip(forms, found, strict=True) if each != "4"}, {})

    def test_a_value_that_changes_the_place_it_goes_to(self):
        types = """
class Rows {
    public Vector<Plain> rows = [Plain(), Plain(), Plain(), Plain()];
    public Vector<Vector<i64>> lists = [[1], [2], [3], [4]];
    public i64 cut() { self.rows = [Plain()]; self.lists = [[1]]; return 5; }
}
"""
        for code in ("all.rows[3].n = all.cut();", "all.lists[3][0] = all.cut();"):
            with self.subTest(code=code):
                found = self.whole(f"{HOLDER}{types}void change(Rows all) {{\n    if (all.rows.length < 4 || all.lists.length < 4) "
                                   f"{{ return; }}\n    {code}\n}}\nvoid main() {{ Rows all = Rows(); try {{ change(all); }} "
                                   "catch (IndexError e) { } Console.print(all.rows.length); }\n")
                self.assertEqual(found, ["1"])

    def test_a_default_argument_and_a_default_value(self):
        before = """
i32 plus(i32 a, Holder h, i32 b = 1) { h.shorten(); return a + b; }
"""
        self.between("i32 n = plus(1, h);", before)

    def test_a_contract_that_calls(self):
        """The second condition shortens the list after the first has read its length."""
        self.caught("""
bool ends(Holder h) { h.shorten(); return true; }
@requires(h.list.length >= 4) @requires(ends(h)) i32 read(Holder h) { return h.list[3]; }
""")


class Aliases(Changes):
    def test_two_variables_with_one_object(self):
        self.between("Holder other = h; other.list = other.less;")
        self.between("Vector<i32> same = h.list; same.clear();")

    def test_a_range_in_a_place_that_other_code_can_write(self):
        """The length of a range never changes, but the place can get another range."""
        four, less = "MemoryRange<i32> r = MemoryRange.allocate<i32>(4);", "r = MemoryRange.allocate<i32>(1);"
        for before, open, change, place in (
                ("", four + " Function<i32()> f = () => { " + less + " return 0; };", "f();", "r"),
                ("struct Part { public MemoryRange<i32> r; @mut public void cut() { self." + less + " } }",
                 "Part p = Part(MemoryRange.allocate<i32>(4));", "p.cut();", "p.r"),
                ("class Part { public " + four + " public void cut() { self." + less + " } }",
                 "Part p = Part(); Part same = p;", "same.cut();", "p.r")):
            with self.subTest(change=change, place=place):
                self.caught(f"{before}\ni32 read(Holder h) {{ {open} if ({place}.length < 4) {{ return -1; }} {change} "
                            f"return {place}[3]; }}\n")

    def test_a_struct_in_an_object(self):
        self.caught("""
struct Part { public Vector<i32> list; }
class Whole { public Part part; public Whole(Part part) { self.part = part; } }
i32 read(Holder h) {
    Whole a = Whole(Part(h.list));
    Whole b = a;
    if (a.part.list.length < 4) { return -1; }
    b.part = Part(h.less);
    return a.part.list[3];
}
""")


class Ranges(Changes):
    def test_a_range_over_the_memory_of_a_list(self):
        """The list can't let go of the memory while the range is open, and the holder can get another list."""
        for code, expected in (("h.shorten();", "4"), ("h.list = Vector<i32>();", "4"), ("h.list.clear();", "closed"),
                               ("h.list.pop();", "closed"), ("h.list.push(5);", "closed")):
            with self.subTest(code=code):
                self.prints([expected], "Holder h = Holder();", "try { Console.print(read(h)); }",
                            'catch (RangeOpenError e) { Console.print("closed"); }', before=HOLDER + """
i32 read(Holder h) {
    MemoryRange<i32> range = h.list.memoryRange();
    if (range.length < 4) { return -1; }
    """ + code + """
    return range[3];
}
""", corpus="Gallery")


# Each object says 10 more than its number when its method runs, and its number below 0 when it ends.
LOUD = """
class Slot { public Loud loud = Loud(1); public Outer outer = Outer(2); }
class Loud {
    public i64 id;
    public Loud(i64 id) { self.id = id; }
    ~Loud() { Console.print(-self.id); }
    public i64 replace(Slot s) { s.loud = Loud(5); s.outer = Outer(6); Console.print(self.id + 10); return 0; }
    public i64 at(i64 index) { Console.print(self.id + 10); return index; }
    @inline public i64 near(i64 index) { Console.print(self.id + 10); return index; }
}
class Outer {
    private Loud loud;
    private Loud other;
    public Outer(i64 id) { self.loud = Loud(id); self.other = Loud(id + 1); }
    public i64 run(Slot s) { return self.loud.replace(s) + self.other.at(0) + self.loud.near(0); }
}
struct Pair { public Loud first; public i64 n; }
class Both { public Pair pair; public Both() { self.pair = Pair(Loud(1), 0); } }
i64 swap(Slot s) { s.loud = Loud(5); return 0; }
i64 other(Both b) { b.pair = Pair(Loud(5), 0); return 0; }
"""


class Kept(Case):
    """An object that a call takes out of the field that it was read from lives until the call has ended."""

    def ends_last(self, *lines: str, expected: str = "") -> None:
        """No object in these lines runs a method after its end, and every method runs. They say `expected`."""
        workspace = self.program((*lines, 'Console.print("");'), LOUD, "Gallery", {})
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        found = workspace.output(result)
        found = [int(each) for each in found[:found.index("")]]
        for place, each in enumerate(found):
            self.assertNotIn(10 - each, found[:place] if each > 10 else [], found)
        self.assertTrue([each for each in found if each > 10], found)
        if expected:
            self.assertEqual(" ".join(map(str, found)), expected)

    def test_a_method_that_replaces_its_own_object(self):
        self.ends_last("Slot s = Slot();", "s.loud.replace(s);", expected="-2 -3 11 -1")

    def test_an_argument_that_replaces_the_object(self):
        for method in ("at", "near"):
            with self.subTest(method=method):
                self.ends_last("Slot s = Slot();", f"s.loud.{method}(swap(s));")

    def test_an_object_whose_own_fields_never_change(self):
        """`run` keeps nothing for its calls, since its object has the fields, and the caller keeps the object."""
        self.ends_last("Slot s = Slot();", "s.outer.run(s);", expected="-1 12 13 12 -2 -3")

    def test_an_object_in_a_structure(self):
        self.ends_last("Both b = Both();", "b.pair.first.at(other(b));")

    def test_a_variable_that_a_closure_changes(self):
        self.ends_last("Loud one = Loud(1);", "Function<i64()> f = () => { one = Loud(5); return 0; };",
                       "one.at(f());")

    def test_what_nothing_can_replace_is_not_kept(self):
        workspace = self.prints(["3"], "Rows r = Rows();", "Console.print(r.sum());", before="""
class Row { public i64 n = 1; }
class Rows {
    public Vector<Row> rows = [Row(), Row(), Row()];
    public i64 sum() {
        i64 sum = 0;
        for (i64 i = 0; i < self.rows.length; i += 1) { sum += self.rows[i].n; }
        return sum;
    }
}
""", corpus="Gallery")
        body = re.search(r"Program__Rows__sum\([^)]*\) \{.*?\n\}\n", workspace.c("Gallery.Program"), re.S)[0]
        self.assertNotRegex(body, r"Vector__1__\w+__(retain|store)__")


class Lent(Changes):
    """A MemoryRange in a field that a call gets. The call needs no reference of its own if nothing in it can replace
    the field, and must have one otherwise: the object that the memory is in then ends after the call, not inside."""
    BEFORE = """
import Library.Core.Bytes.Bytes;
import Library.Core.Math;
class Room {
    f64[4] all = [1.0, 2.0, 3.0, 4.0];
    public Room() {}
    public MemoryRange<f64> range() { return @memoryRange(self.all); }
    ~Room() { Console.print("ended"); }
}
class Frame {
    public MemoryRange<f64> now;
    public MemoryRange<u8> data = MemoryRange.allocate<u8>(8);
    public Frame() { self.now = Room().range(); }
    public i64 swap() { self.now = MemoryRange.allocate<f64>(4); Console.print("swapped"); return 0; }
}
struct Pair {
    public Frame frame;
    public bool operator ==(Pair other) { self.frame.swap(); return true; }
    public void change() { self.frame.swap(); }
}
class World { public Frame fr = Frame(); public World() {} }
"""

    def test_a_function_that_only_reads_or_writes_the_elements(self):
        """Also one of another package, one that throws, and one that calls another."""
        functions = {
            "plain": ("differs(fr.now, fr.now, i)", "true"), "throwing": ("half(fr.now, i, 2)", "1.5"),
            "calling": ("far(fr.now, i)", "true"), "other": ("Bytes.readU32LE(fr.data, i)", "0"),
            "written": ("put(fr.now, i)", "7"), "swapped": ("Bytes.readU16BE(fr.data, i)", "0"),
            "getter": ("fr.now.isEmpty", "false")}
        types = "bool", "f64", "bool", "u32", "f64", "u16", "bool"
        workspace = self.prints(
            [text for _, text in functions.values()] + ["index 9", "ended"], "Frame fr = Frame();",
            *(f"Console.print({name}(fr, 2));" for name in functions),
            'try { Console.print(plain(fr, 9)); } catch (IndexError e) { Console.print(f"index {e.index}"); }',
            before=self.BEFORE + """
@inline bool differs(MemoryRange<f64> a, MemoryRange<f64> b, i64 at) { return Math.abs(a[at] - b[0]) > 0.5; }
f64 half(MemoryRange<f64> of, i64 at, i64 by) { return of[at] / f64(4 / by); }
bool far(MemoryRange<f64> of, i64 at) { return at < of.length && differs(of, of, at); }
f64 put(MemoryRange<f64> into, i64 at) { into[at] = 7.0; return into[at]; }
""" + "".join(f"{type} {name}(Frame fr, i64 i) {{ return {call}; }}\n"
                       for type, (name, (call, _)) in zip(types, functions.items())),
            corpus="Gallery")
        code = workspace.c("Gallery.Program")
        self.assertEqual([], [name for name in functions if "retain" in fn_body(code, name)])

    def test_the_order_of_two_calls_that_get_the_same_elements(self):
        """The first one writes what the other reads, so it runs first, as it is written."""
        self.prints(["107", "71", "8", "9", "ended"], "Frame fr = Frame();", "MemoryRange<f64> all = fr.now;",
                    "Console.print(i64(all[0]) * 100 + i64(put(all, 0, 7.0)));",
                    "Console.print(two(put(all, 1, 7.0), all[1] / 7.0));",
                    "Console.print(i64(put(fr.now, 2, 5.0)) + i64(fr.now[2]) - 2);",
                    "Console.print(take(all) + i64(all[3]));",
                    before=self.BEFORE + """
f64 put(MemoryRange<f64> into, i64 at, f64 value) { into[at] = value; return value; }
i64 take(MemoryRange<f64> from) { i64 had = i64(from[3]); from[3] = 5.0; return had; }
i64 two(f64 a, f64 b) { return i64(a) * 10 + i64(b); }
""", corpus="Gallery")

    def test_a_call_in_which_something_replaces_the_field(self):
        """The object ends after `read` has its result, so after "swapped" and the number."""
        functions = {
            "operand": ("i64 by", "", "fr.swap()"),
            "object": ("Frame by", "by.swap();", "fr"),
            "closure": ("Function<void()> by", "by();", "() => { fr.swap(); }"),
            "structure": ("Pair by", "by.change();", "Pair(fr)"),
            "operator": ("Pair by", "bool same = by == by;", "Pair(fr)"),
            "elements": ("MemoryRange<Pair> by", "bool same = by[0] == by[0];", "pairs(fr)"),
            "generic": ("Pair by", "bool same = alike(by, by);", "Pair(fr)"),
            "error": ("Frame by", "try { throw Changed(by); } catch (Changed e) { }", "fr"),
            "ended": ("i64 by", "", "0")}
        for name, (parameter, does, given) in functions.items():
            with self.subTest(name):
                self.prints(["swapped", "2", "ended", "1"] if does or "swap" in given else ["2", "1", "ended"],
                            "Frame fr = Frame();", f"f64 found = read(fr.now, {given});", "Console.print(found);",
                            corpus="Gallery", before=self.BEFORE + f"""
class Changed extends Error {{ public Changed(Frame by) {{ super(""); by.swap(); }} }}
bool alike<T : IEquatable>(T a, T b) {{ return a == b; }}
MemoryRange<Pair> pairs(Frame fr) {{ Vector<Pair> all = [Pair(fr)]; return all.memoryRange(); }}
f64 read(MemoryRange<f64> of, {parameter}) {{ {does} Console.print(of[1]); return of[0]; }}
""")

    def test_a_field_of_an_object_in_a_field(self):
        """The other operand replaces the object that has the field, so the caller has nothing else that keeps the range."""
        self.prints(["2", "ended", "ended"], "World w = World();", "Console.print(sum(w.fr.now, change(w)));",
                    before=self.BEFORE + """
f64 sum(MemoryRange<f64> of, i64 by) { return of[1]; }
i64 change(World w) { w.fr = Frame(); return 0; }
""", corpus="Gallery")

    def test_a_function_that_keeps_or_gives_the_range(self):
        """`keep` has it after the call, and `same` gives it back."""
        self.prints(["ended", "swapped", "1", "swapped", "2", "ended"], "Frame fr = Frame();",
                    "Frame kept = Frame();", "keep(fr.now, kept);", "fr.swap();", "Console.print(kept.now[0]);",
                    "MemoryRange<f64> one = same(kept.now);", "kept.swap();", "Console.print(one[1]);",
                    before=self.BEFORE + """
void keep(MemoryRange<f64> of, Frame into) { into.now = of; }
MemoryRange<f64> same(MemoryRange<f64> of) { return of; }
""", corpus="Gallery")


if __name__ == "__main__":
    unittest.main()
