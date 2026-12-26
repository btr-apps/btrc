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
class Plain { public i64 n = 0; public void take(i32 more) { self.n += more; } }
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
thread = "caller"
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


class Calls(Changes):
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

    def test_a_function_that_calls_one_that_the_target_supplies(self):
        """The module of a @native function finds that a call of it runs no other code, and so does the check of the
        caller, with or without parameters. Then what is proven of a list outlasts the call: `at` is @noThrow."""
        workspace = self.workspace("Hello")
        with (workspace.own_language() / "targets" / "c.btrd").open("a") as file:
            file.write('\n@emit("true")\nnative Hello.Gauge.Gauge.raw;\n'
                       '\n@emit("({n} > 1)")\nnative Hello.Gauge.Gauge.wide;\n')
        workspace.write("btrc.toml", manifest("Hello", "Library.Core", native=True))
        workspace.write("Gauge.btrc", """//! What the target knows.

public class Gauge {
	@realtime @native static bool raw();
	@realtime @native static bool wide(i64 n);
	@realtime static bool both() { return Gauge.raw() && Gauge.wide(2); }
}
@noThrow bool beside() { return Gauge.raw(); }
""")
        workspace.write("Program.btrc", """import Hello.Gauge;

@noThrow bool raw() { return Gauge.raw(); }
@noThrow bool wide() { return Gauge.wide(2); }
@noThrow bool both() { return Gauge.both(); }
@noThrow i64 at(Vector<i64> list, i64 n) {
	return n >= 0 && n < list.length && raw() && wide() && both() && Gauge.raw() ? list[n] : -1;
}
void main() { Console.print(f"{at([5, 6], 1)} {at([5, 6], 2)} {beside()}"); }
""")
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(workspace.output(result), ["6 -1 true"])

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


if __name__ == "__main__":
    unittest.main()
