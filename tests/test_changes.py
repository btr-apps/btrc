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


class Kept(Case):
    """An object that a call takes out of the field that it was read from lives until the call has ended."""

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
