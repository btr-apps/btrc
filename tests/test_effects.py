"""Checked effect annotations, override subtyping, runtime contracts, and cache isolation.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_effects.py
"""

import re
import unittest

from test_build import run_program
from test_language import Case


UI_ADVICE = "let another thread do it, with 'Background<T>.run' of Library.Core, which returns at once"


class Effects(Case):
    """@noThrow, @realtime, @dsp, @alloc, @ui, @blocking, @allocates, @arenaAllocates, @requires, @ensures."""

    def run_program(self, *lines: str, before: str = "", corpus: str = "Gallery", **modules: str):
        workspace = self.program(lines, before, corpus, modules)
        result = workspace.build()
        self.assertEqual(result.diagnostics, [])
        proc = run_program(result.executable)
        return workspace, proc

    def test_valid_effects_and_contextual_words(self):
        before = (
            "@noThrow\n"
            "i64 safeDiv(i64 a, i64 b) {\n"
            "\ttry {\n"
            "\t\treturn a / b;\n"
            "\t} catch (IError e) {\n"
            "\t\treturn 0;\n"
            "\t}\n"
            "}\n\n"
            "@realtime\n"
            "i64 mix(Vector<i64> xs, string s, i64 a, i64 b) {\n"
            "\ti64 io = 1;\n"
            "\ti64 gpuWait = 2;\n"
            "\ti64 threadWait = 3;\n"
            "\ti64 compute = 4;\n"
            "\ti64 spawn = 5;\n"
            "\ti64 none = 6;\n"
            "\ti64 arena = 7;\n"
            "\treturn Math.max(a, b) + xs.length + s.length + io + gpuWait + threadWait + compute + spawn + none + arena;\n"
            "}\n\n"
            "@arenaAllocates\n"
            "i64 scratch(i64 x) { return x + 1; }\n\n"
            "@alloc(arena)\n"
            "i64 arenaOk(i64 x) { return scratch(x); }\n\n"
            "@ui\n"
            "i64 uiOk() {\n"
            "\tVector<i64> xs = [1, 2];\n"
            "\treturn xs.length;\n"
            "}\n\n"
            "@blocking(io, gpuWait, threadWait, compute, spawn)\n"
            "void heavy() { Console.print(i64(8)); }\n\n"
        )
        self.prints(
            ["5", "0", "39", "10", "2", "8"],
            "Console.print(safeDiv(10, 2));",
            "Console.print(safeDiv(10, 0));",
            "Vector<i64> xs = [1, 2];",
            'Console.print(mix(xs, "abc", 4, 6));',
            "Console.print(arenaOk(9));",
            "Console.print(uiOk());",
            "heavy();",
            before=before, corpus="Gallery")

    def test_direct_and_transitive_effect_violations(self):
        # @noThrow: direct throw, checked /, narrower catch, throwing field init, destructor throwing.
        self.reports(
            "Program.btrc:3:2: error E0136: '@raise' has effect 'throws', forbidden here (throws)",
            "bad();",
            before='@noThrow\nvoid bad() {\n\tthrow Error("x");\n}\n\n', corpus="Gallery")
        self.reports(
            "Program.btrc:3:11: error E0136: 'bad' forbids 'throws', reached 'throws' via bad > ArithmeticError.divideSigned > divisionByZero",
            "Console.print(bad(4, 2));",
            before="@noThrow\ni64 bad(i64 a, i64 b) {\n\treturn a / b;\n}\n\n", corpus="Gallery")
        self.reports(
            "Program.btrc:4:3: error E0136: '@raise' has effect 'throws', forbidden here (throws)",
            "bad();",
            before='@noThrow\nvoid bad() {\n\ttry {\n\t\tthrow Error("x");\n\t} catch (ArithmeticError e) {\n\t}\n}\n\n',
            corpus="Gallery")
        self.reports(
            "Program.btrc:7:10: error E0136: 'bad' forbids 'throws', reached 'throws' via bad > Bad.Bad > Bad > ArithmeticError.divideSigned > divisionByZero",
            "bad();",
            before="class Bad {\n\tpublic i64 x = i64(1) / i64(0);\n}\n\n@noThrow\nvoid bad() {\n\tBad b = Bad();\n}\n\n",
            corpus="Gallery")
        self.reports(
            "Program.btrc:3:3: error E0136: '@raise' has effect 'throws', forbidden here (throws)",
            "D d = D();",
            before='class D {\n\t~D() {\n\t\tthrow Error("dtor");\n\t}\n}\n\n', corpus="Gallery")
        # @realtime: constructor (allocates), @arenaAllocates, Console.print (allocates), try/catch allocating Error.
        self.reports(
            "Program.btrc:6:10: error E0136: 'Box.Box' has effect 'allocates', forbidden here (allocates)",
            "bad();",
            before="class Box {\n\tpublic i64 x = 1;\n}\n@realtime\nvoid bad() {\n\tBox b = Box();\n}\n\n",
            corpus="Gallery")
        self.reports(
            "Program.btrc:5:2: error E0136: 'scratch' has effect 'arena', forbidden here (arena)",
            "bad();",
            before="@arenaAllocates\nvoid scratch() {}\n@realtime\nvoid bad() {\n\tscratch();\n}\n\n",
            corpus="Gallery")
        self.reports(
            "Program.btrc:3:2: error E0136: 'Console.print' has effect 'allocates', forbidden here (allocates)",
            "bad();",
            before="@realtime\nvoid bad() {\n\tConsole.print(i64(1));\n}\n\n", corpus="Gallery")
        # @dsp: direct throw, constructor (allocates).
        self.reports(
            "Program.btrc:3:2: error E0136: '@raise' has effect 'throws', forbidden here (throws)",
            "bad();",
            before='@dsp\nvoid bad() {\n\tthrow Error("x");\n}\n\n', corpus="Gallery")
        self.reports(
            "Program.btrc:6:10: error E0136: 'Box.Box' has effect 'allocates', forbidden here (allocates)",
            "bad();",
            before="class Box {\n\tpublic i64 x = 1;\n}\n@dsp\nvoid bad() {\n\tBox b = Box();\n}\n\n",
            corpus="Gallery")
        # @alloc(none) vs @alloc(arena).
        self.reports(
            "Program.btrc:5:2: error E0136: 'scratch' has effect 'arena', forbidden here (arena)",
            "bad();",
            before="@arenaAllocates\nvoid scratch() {}\n@alloc(none)\nvoid bad() {\n\tscratch();\n}\n\n",
            corpus="Gallery")
        self.reports(
            "Program.btrc:6:10: error E0136: 'Box.Box' has effect 'allocates', forbidden here (allocates)",
            "bad();",
            before="class Box {\n\tpublic i64 x = 1;\n}\n@alloc(arena)\nvoid bad() {\n\tBox b = Box();\n}\n\n",
            corpus="Gallery")
        # @ui forbids @blocking(...), also through what it calls. Console.print allocates, and a thread writes its lines.
        self.reports(
            f"Program.btrc:5:2: error E0136: 'ioWork' has effect 'blocks:io', forbidden here (blocks): {UI_ADVICE}",
            "bad();",
            before="@blocking(io)\nvoid ioWork() {}\n@ui\nvoid bad() {\n\tioWork();\n}\n\n", corpus="Gallery")
        self.reports(
            f"Program.btrc:6:2: error E0136: 'bad' forbids 'blocks', reached 'blocks:io' via bad > passOn: {UI_ADVICE}",
            "bad();",
            before='@blocking(io)\nvoid ioWork() {}\nvoid passOn() { ioWork(); }\n@ui\nvoid bad() {\n\tpassOn();\n}\n\n', corpus="Gallery")
        self.prints(["hi", "3", "true"], "good();", corpus="Gallery",
                    before='@ui\nvoid good() {\n\tConsole.print("hi");\n\ti64 three = 3;\n\tConsole.print(three);\n\tConsole.print(true);\n}\n\n')
        self.reports(
            "Program.btrc:3:2: error E0136: 'bad' forbids 'allocates', reached 'allocates' via bad > ConsoleOutput.writeLine",
            "bad();",
            before='@realtime\nvoid bad() {\n\tConsole.print("hi");\n}\n\n', corpus="Gallery")
        # Self-contradictory annotations.
        self.reports(
            "Program.btrc:3:6: error E0136: effect 'blocks:io' conflicts with restriction 'blocks' on 'bad'",
            "bad();",
            before="@ui\n@blocking(io)\nvoid bad() {}\n\n", corpus="Gallery")
        # Cross-module transitive BFS and virtual/interface dispatch checks.
        leaf = "@blocking(gpuWait)\npublic void waitGpu() {}\n"
        mid = "import Gallery.Leaf;\n\npublic void step() {\n\twaitGpu();\n}\n"
        self.reports(
            f"Program.btrc:5:2: error E0136: 'tick' forbids 'blocks', reached 'blocks:gpuWait' via tick > step: {UI_ADVICE}",
            "tick();",
            before="import Gallery.Mid;\n\n@ui\nvoid tick() {\n\tstep();\n}\n\n",
            corpus="Gallery", Leaf=leaf, Mid=mid)
        self.reports(
            "Program.btrc:7:9: error E0136: 'run' forbids 'throws', reached 'throws' via run > IRun.go > Bad.go",
            "Console.print(run(Good()));",
            before="interface IRun { i64 go(); }\nclass Good implements IRun { public i64 go() { return 7; } }\n"
                   'class Bad implements IRun { public i64 go() { throw StateError("no"); } }\n\n'
                   "@noThrow\ni64 run(IRun r) {\n\treturn r.go();\n}\n\n",
            corpus="Gallery")
        # Nothing that implements it throws.
        self.prints(["7"], "Console.print(run(Good()));",
                    before="interface IRun { i64 go(); }\nclass Good implements IRun { public i64 go() { return 7; } }\n"
                           "@noThrow\ni64 run(IRun r) { return r.go(); }\n\n")
        # Calling a @realtime interface method from @noThrow succeeds.
        self.prints(
            ["7"],
            "IRun r = Fast();",
            "Console.print(run(r));",
            before="interface IRun { @realtime i64 go(); }\nclass Fast implements IRun { @realtime public i64 go() { return 7; } }\n"
                   "@noThrow\ni64 run(IRun r) { return r.go(); }\n\n",
            corpus="Gallery")

    def test_a_closure_counts_where_it_is_given_to_what_runs_it(self):
        before = """import Library.Core.Time.Clock;
import Library.Core.IHashable;

void click(@ui Function<void()> work) { work(); }
void slowly() { Clock.waitMillis(1); }
void run(Function<void()> work) { work(); }
void again(Function<void(i64)> each, i64 count) { if (count > 0) { each(count); again(each, count - 1); } }
void twice(Function<void(i64)> each) { again((i64 n) => each(n * 2), 3); }
void quietly(Function<void()> work) { try { work(); } catch (IError failed) {} }
void with(Function<void(Function<void()>)> give) { give(() => slowly()); }
class Later {
	public Function<void()> last = () => {};
	public void add(Function<void()> work) { self.last = work; }
}
void through(Later later, Function<void()> work) { later.add(() => work()); }
class Name implements IHashable {
	public string text;
	public Name(string text) { self.text = text; }
	public u64 hashCode() { return self.text.hashCode(); }
	public bool operator ==(Name other) { return self.text == other.text; }
}

"""
        self.prints(
            ["3", "123", "5", "12"],
            "Vector<i64> numbers = [3, 1, 2]; Later later = Later();",
            "Map<string, i64> names = Map<string, i64>(); Map<Name, i64> others = Map<Name, i64>();",
            "click(() => {",
            "    Console.print(numbers.map((each) => each * 2).length);",
            "    numbers.sortBy((a, b) => a - b);",
            '    Console.print(f"{numbers[0]}{numbers[1]}{numbers[2]}");',
            '    names["a"] = 5; others[Name("b")] = names["a"] || 0; Console.print(others[Name("b")] || 0);',
            "    i64 sum = 0; twice((n) => { sum += n; }); Console.print(sum);",
            "    later.add(() => slowly()); through(later, () => slowly());",  # only kept
            "});",
            "click(slowlyNot);",
            "calm();",
            before=before + "void slowlyNot() {}\n" + '@noThrow void calm() { quietly(() => { throw StateError("no"); }); }\n\n', corpus="Gallery")
        reached = "reached 'blocks:threadWait' via"
        for code, expected in (
                ("@ui void f() { run(() => slowly()); }", f"'f' forbids 'blocks', {reached} f > slowly > Clock.waitMillis: {UI_ADVICE}"),
                ("void f() { click(slowly); }", f"closure in 'f' forbids 'blocks', {reached} f > slowly > Clock.waitMillis: {UI_ADVICE}"),
                ("void f(IRun one) { click(one.go); }\ninterface IRun { void go(); }\n"
                 "class Slow implements IRun { public Slow() {} public void go() { slowly(); } }",
                 f"closure in 'f' forbids 'blocks', {reached} f > IRun.go > Slow.go > slowly > Clock.waitMillis: {UI_ADVICE}"),
                ("@ui void f() { run(slowly); }", f"'f' forbids 'blocks', {reached} f > slowly > Clock.waitMillis: {UI_ADVICE}"),
                ("@ui void f() { twice((n) => slowly()); }",
                 f"'f' forbids 'blocks', {reached} f > slowly > Clock.waitMillis: {UI_ADVICE}"),
                ("@ui void f() { run(() => { run(() => { run(slowly); }); }); }",
                 f"'f' forbids 'blocks', {reached} f > slowly > Clock.waitMillis: {UI_ADVICE}"),
                ("@ui void f() { with(run); }",
                 f"'f' forbids 'blocks', {reached} f > with > slowly > Clock.waitMillis: {UI_ADVICE}"),
                ("@ui void f() { with((give) => give()); }", "'f' forbids 'blocks', reached unguaranteed call via f > ("),
                ("@ui void f(Later later) { run(later.last); }",
                 "'f' forbids 'blocks', reached unguaranteed call via f > last"),
                ("@ui void f(Function<void()> work) { run(work); }",
                 "'f' forbids 'blocks', reached unguaranteed call via f > work"),
                ("@ui void f(Function<void()> work) { work(); }", "call to '(' can't guarantee avoiding 'blocks'"),
                ('@noThrow void f() { run(() => { throw StateError("no"); }); }',
                 "'f' forbids 'throws', reached 'throws' via f")):
            with self.subTest(code):
                workspace = self.workspace("Gallery")
                workspace.write("Program.btrc", f"{before}{code}\nvoid main() {{}}\n")
                # How the library waits is its own affair, so the path counts up to the function that the program calls.
                said = [re.sub(r"(?<=Clock\.waitMillis)( > [\w.]+)+", "", each) for each in workspace.build().diagnostics]
                self.assertEqual([each.partition(" error E0136: ")[2] for each in said], [expected])

    def test_a_call_counts_the_overrides_of_the_class_that_its_object_can_have(self):
        items = """
        class Box {}
        class Item {
            public Function<void()>? end = null;
            ~Item() {
                try { Function<void()>? end = self.end; if (end != null) { end(); } } catch (IError error) {}
            }
        }
        class Named<V> extends Map<string, V> { public Named() { super(); } }
        @ui void fill(Map<i64, {0}> all, {0} one) {{ all[1] = one; }}
        @ui void empty(Map<i64, {0}> all) {{ all.clear(); }}
        @ui void emptyNamed(Named<{0}> all) {{ all.clear(); }}
        """
        widgets = """
        import Library.Core.Time.Clock;
        abstract class Widget {
            public Widget() {}
            abstract void draw();
            public void refresh() { self.draw(); }
            public void refreshTwice() { self.refresh(); self.refresh(); }
        }
        class Label extends Widget {
            public i64 drawn = 0;
            public Label() { super(); }
            override void draw() { self.drawn += 1; }
            @ui public void set() { self.refresh(); super.refreshTwice(); }
        }
        class Title extends Label { public Title() { super(); } }
        class Slow extends Widget {
            public Slow() { super(); }
            override void draw() { Clock.waitMillis(1); }
        }
        class Slower extends Slow { public Slower() { super(); } }
        @ui void show(Label label, %s other) { label.refreshTwice(); label.set(); other.refresh(); }
        """

        def fill(name: str) -> str:
            return items.replace("{0}", name).replace("{{", "{").replace("}}", "}")
        lines = ("Map<i64, Item> all = {}; all[1] = Item(); Named<Item> named = Named<Item>(); named[\"a\"] = Item();",
                 "fill({}, %s()); empty({}); emptyNamed(Named<%s>()); Console.print(all.length + named.length);")
        self.prints(["2"], lines[0], lines[1] % ("Box", "Box"), before=fill("Box"), corpus="Gallery")
        found = self.program((lines[0], lines[1] % ("Item", "Item")), fill("Item"), "Gallery", {}).build().diagnostics
        clear = "KeyTable.clear > KeyTable.endValues > Map.endValues"
        for name, way, each in zip(("fill", "empty", "emptyNamed"), ("Map.operator []=", clear, clear), found, strict=True):
            self.assertIn(f"'{name}' forbids 'blocks', reached unguaranteed call via {name} > {way} > ", each)
        lines = "Label label = Label(); show(label, %s()); Slow().refresh(); Console.print(label.drawn);"
        self.prints(["5"], lines % "Title", before=widgets % "Title", corpus="Gallery")
        for name in ("Slow", "Slower", "Widget"):
            [found] = self.program((lines % name.replace("Widget", "Slow"),), widgets % name,
                                   "Gallery", {}).build().diagnostics
            self.assertIn("via show > Widget.refresh > Widget.draw > Slow.draw > Clock.waitMillis", found)

    def test_a_generic_function_that_nothing_uses_can_use_a_list_or_a_set(self):
        self.prints(["1"], "Console.print(i64(1));", before="""
            class Chosen {
                private Set<u64> keys = Set<u64>();
                public Chosen() {}
                public bool has<T>(T _key, u64 number) { return self.keys.has(number); }
            }
            @ui Function<bool()> asks<T>(Chosen chosen, T key) { return () => chosen.has(key, 3); }
            """, corpus="Gallery")

    def test_override_and_interface_effect_subtyping(self):
        # Valid covariant overrides: adding @noThrow, strengthening @alloc(arena) -> @alloc(none), dropping @blocking.
        before = (
            "class Base {\n"
            "\tpublic i64 a() { return 1; }\n"
            "\t@alloc(arena) public i64 b() { return 2; }\n"
            "\t@blocking(io) public i64 c() { return 3; }\n"
            "}\n\n"
            "class Sub extends Base {\n"
            "\t@noThrow public override i64 a() { return 10; }\n"
            "\t@alloc(none) public override i64 b() { return 20; }\n"
            "\tpublic override i64 c() { return 30; }\n"
            "}\n\n"
        )
        self.prints(["10", "20", "30"], "Base b = Sub();", "Console.print(b.a());", "Console.print(b.b());",
                    "Console.print(b.c());", before=before, corpus="Gallery")
        # E0137: dropping @noThrow on override.
        self.reports(
            "Program.btrc:2:46: error E0137: 'f' must keep effect restriction 'throws' from 'Base'",
            "Console.print(i64(1));",
            before="class Base { @noThrow public i64 f() { return 1; } }\n"
                   "class Sub extends Base { public override i64 f() { return 2; } }\n\n",
            corpus="Gallery")
        # E0137: adding @blocking(compute) when base only allows @blocking(io).
        self.reports(
            "Program.btrc:2:66: error E0137: 'f' adds effect 'blocks:compute', which 'Base' doesn't allow",
            "Console.print(i64(1));",
            before="class Base { @blocking(io) public void f() {} }\n"
                   "class Sub extends Base { @blocking(compute) public override void f() {} }\n\n",
            corpus="Gallery")
        # E0137: class missing interface's @realtime, including via inherited method.
        self.reports(
            "Program.btrc:2:7: error E0137: 'f' must keep effect restriction 'throws' from 'IFast'",
            "Console.print(i64(1));",
            before="interface IFast { @realtime i64 f(); }\n"
                   "class Slow implements IFast { public i64 f() { return 1; } }\n\n",
            corpus="Gallery")
        # These three restrictions still allow unbounded loops.
        self.reports(
            "Program.btrc:2:7: error E0137: 'f' must keep effect restriction 'unboundedLoop' from 'IFast'",
            "Console.print(i64(1));",
            before="interface IFast { @realtime i64 f(); }\n"
                   "class Slow implements IFast { @noThrow @alloc(none) @ui public i64 f() { return 1; } }\n\n",
            corpus="Gallery")
        self.reports(
            "Program.btrc:3:7: error E0137: 'f' must keep effect restriction 'throws' from 'IFast'",
            "Console.print(i64(1));",
            before="interface IFast { @realtime i64 f(); }\n"
                   "class Base { public i64 f() { return 1; } }\n"
                   "class Sub extends Base implements IFast {}\n\n",
            corpus="Gallery")

    def test_requires_and_ensures_contracts(self):
        before = (
            "class Box {\n"
            "\tpublic i64 n;\n"
            "\t@requires(n >= 0)\n"
            "\t@ensures(self.n >= 0)\n"
            "\tpublic Box(i64 n) { self.n = n; }\n"
            "\t~Box() { Console.print(-self.n); }\n"
            "}\n\n"
            "@requires(x != null)\n"
            "@ensures(result > 0)\n"
            "@realtime\n"
            "i64 bump(i64? x) {\n"
            "\treturn x + 1;\n"
            "}\n\n"
            "@requires(n > 0)\n"
            "@ensures(result.n == n)\n"
            "Box makeBox(i64 n) {\n"
            "\ttry {\n"
            "\t\treturn Box(n);\n"
            "\t} finally {\n"
            "\t\tConsole.print(i64(50));\n"
            "\t}\n"
            "}\n\n"
            "@inline\n"
            "@requires(x >= 0)\n"
            "@ensures(result == x * 2)\n"
            "i64 dbl(i64 x) { return x * 2; }\n\n"
        )
        self.prints(
            ["6", "50", "4", "-4", "14"],
            "i64? v = 5;",
            "Console.print(bump(v));",
            "{",
            "\tBox b = makeBox(4);",
            "\tConsole.print(b.n);",
            "}",
            "Console.print(dbl(7));",
            before=before, corpus="Gallery")
        # Invalid placements and types.
        self.reports("Program.btrc:1:11: error E0103: expected bool, found i64",
                     "f(1);", before="@requires(x)\nvoid f(i64 x) {}\n\n", corpus="Gallery")
        self.reports("Program.btrc:1:10: error E0101: unknown name 'result'",
                     "f();", before="@ensures(result > 0)\nvoid f() {}\n\n", corpus="Gallery")
        self.reports("Program.btrc:1:1: error E0122: '@noThrow' is for a function or property",
                     "Console.print(i64(1));", before="@noThrow\nclass Bad {}\n\n", corpus="Gallery")
        self.reports("Program.btrc:1:1: error E0122: '@requires' is for a function or constructor with a body",
                     "Console.print(i64(1));", before="@requires(true)\nclass Bad {}\n\n", corpus="Gallery")
        self.reports("Program.btrc:1:16: error E0001: expected a signature, found '@requires'",
                     "Console.print(i64(1));", before="interface IB { @requires(true) void f(); }\n\n", corpus="Gallery")
        self.reports("Program.btrc:1:21: error E0122: '@requires' is for a function or constructor with a body",
                     "Console.print(i64(1));",
                     before="abstract class AB { @requires(true) public abstract void f(); }\n\n", corpus="Gallery")

    def test_a_broken_condition_ends_the_program(self):
        # Runtime precondition & postcondition failure exit code 1 + stderr.
        _, pre_proc = self.run_program(
            "Console.print(pos(-1));",
            before="@requires(x > 0)\ni64 pos(i64 x) { return x; }\n\n")
        self.assertEqual(pre_proc.returncode, 1)
        self.assertEqual(pre_proc.stderr.splitlines(), ["precondition failed in pos: x > 0 (Gallery.Program, line 1)"])
        _, post_proc = self.run_program(
            "Console.print(broken(5));",
            before="@ensures(result > 10)\ni64 broken(i64 x) { return x; }\n\n")
        self.assertEqual(post_proc.returncode, 1)
        self.assertEqual(post_proc.stderr.splitlines(), ["postcondition failed in broken: result > 10 (Gallery.Program, line 1)"])
        _, pre_super = self.run_program(
            "Sub s = Sub(0);",
            before="class Base { public i64 v; public Base(i64 v) { self.v = v; } }\n"
                   "class Sub extends Base {\n\t@requires(n > 0)\n\tpublic Sub(i64 n) { super(i64(10) / n); }\n}\n\n")
        self.assertEqual(pre_super.returncode, 1)
        self.assertEqual(pre_super.stderr.splitlines(),
                         ["precondition failed in Sub.Sub: n > 0 (Gallery.Program, line 3)"])

    # Containers whose size the program itself chooses: a size, what makes one, and the condition that it breaks.
    WRONG_SIZES = (("Collections.RangeMaximum", "RangeMaximum(size)", "length >= 0"),
                   ("Collections.Deque", "Deque<i64>(size)", "capacity >= 0"),
                   ("Collections.RingWindow", "RingWindow<i64>(size)", "capacity > 0"))

    def test_a_wrong_size_from_the_caller_ends_the_program(self):
        for module, made, condition in self.WRONG_SIZES:
            with self.subTest(module):
                name = module.rpartition(".")[2]
                _, proc = self.run_program("i64 size = i64(3) - 4;", f"var made = {made};", "Console.print(made.length);",
                                           before=f"import Library.Core.{module};\n\n")
                self.assertEqual((proc.returncode, proc.stdout), (1, ""))
                self.assertIn(f"precondition failed in {name}.{name}: {condition} (", proc.stderr)

    def test_incremental_invalidation_and_parallel_determinism(self):
        helper = "public i64 calc(i64 x) {\n\treturn x + 1;\n}\n"
        main_before = (
            "import Gallery.Helper;\n\n"
            "@noThrow\n"
            "i64 useCalc(i64 x) {\n"
            "\treturn calc(x);\n"
            "}\n\n"
        )
        ws = self.program(("Console.print(useCalc(4));",), main_before, "Gallery", {"Helper": helper})
        first = ws.build()
        self.assertEqual(first.diagnostics, [])
        self.assertEqual(ws.output(first), ["5"])
        # Editing Helper.calc to throw invalidates cross-module effect check on Program.useCalc.
        ws.edit("Helper.btrc", "return x + 1;", 'throw Error("boom");')
        bad = ws.build()
        self.assertEqual(bad.diagnostics, [
            "Program.btrc:5:9: error E0136: 'useCalc' forbids 'throws', reached 'throws' via useCalc > calc"])
        # Reverting Helper.calc makes it pass again cleanly.
        ws.edit("Helper.btrc", 'throw Error("boom");', "return x + 2;")
        fixed = ws.build()
        self.assertEqual(fixed.diagnostics, [])
        self.assertEqual(ws.output(fixed), ["6"])
        # Toggling @noThrow on Helper.calc updates caller C to drop btrc__failed__().
        self.assertIn("btrc__failed__", ws.c("Gallery.Program"))
        ws.edit("Helper.btrc", "public i64 calc", "@noThrow\npublic i64 calc")
        fast = ws.build()
        self.assertEqual(fast.diagnostics, [])
        use_body = ws.c("Gallery.Program").split("int64_t Gallery__Program__useCalc(int64_t x) {")[1].split("\n}\n")[0]
        self.assertNotIn("btrc__failed__", use_body)
        # Parallel build (jobs=4) produces byte-identical C to jobs=1.
        ws1 = self.program(("Console.print(useCalc(4));",), main_before, "Gallery", {"Helper": "@noThrow\n" + helper})
        ws4 = self.program(("Console.print(useCalc(4));",), main_before, "Gallery", {"Helper": "@noThrow\n" + helper})
        self.assertEqual(ws1.build(jobs=1).diagnostics, [])
        self.assertEqual(ws4.build(jobs=4).diagnostics, [])
        for mod in ("Gallery.Program", "Gallery.Helper"):
            self.assertEqual(ws1.c(mod), ws4.c(mod))

    def test_step9_effect_and_contract_regressions(self):
        # 1. @ensures throw from return inside try/catch must escape function (not caught by own catch).
        before_post = (
            "bool badPost(i64 v) { throw Error(\"post-boom\"); }\n\n"
            "@ensures(badPost(result))\n"
            "i64 sneaky() {\n"
            "\ttry {\n"
            "\t\treturn 5;\n"
            "\t} catch (IError e) {\n"
            "\t\treturn 99;\n"
            "\t}\n"
            "}\n\n"
        )
        self.prints(["outer:post-boom"],
                    "try { Console.print(sneaky()); } catch (IError e) { Console.print(f\"outer:{e.message()}\"); }",
                    before=before_post, corpus="Gallery")
        # 2. Generic protocol operators (IEquatable): rejected on @noThrow generic, caught via instance BFS on callers,
        #    and allowed when instantiated with pure primitive types like i64.
        self.reports(
            "Program.btrc:2:48: error E0136: call to '==' can't guarantee avoiding 'throws'",
            "Console.print(same(i64(1), i64(1)));",
            before="@noThrow\nbool same<T : IEquatable>(T a, T b) { return a == b; }\n\n", corpus="Gallery")
        self.reports(
            "Program.btrc:6:45: error E0136: 'test' forbids 'throws', reached 'throws' via test > same > Bomb.operator ==",
            "Console.print(test(Bomb(), Bomb()));",
            before="class Bomb { public bool operator ==(Bomb o) { throw Error(\"eq\"); } }\n"
                   "bool same<T : IEquatable>(T a, T b) { return a == b; }\n\n\n\n"
                   "@noThrow bool test(Bomb a, Bomb b) { return same(a, b); }\n\n", corpus="Gallery")
        self.reports(
            "Program.btrc:7:45: error E0136: 'test' forbids 'throws', reached 'throws' via test > same > Bomb.operator == > sneaky",
            "Console.print(test(Bomb(), Bomb()));",
            before="void sneaky() { throw Error(\"eq\"); }\n"
                   "class Bomb { @inline public bool operator ==(Bomb o) { sneaky(); return true; } }\n"
                   "bool same<T : IEquatable>(T a, T b) { return a == b; }\n\n\n\n"
                   "@noThrow bool test(Bomb a, Bomb b) { return same(a, b); }\n\n", corpus="Gallery")
        self.prints(["true"], "Console.print(fast(i64(3), i64(3)));",
                    before="bool same<T : IEquatable>(T a, T b) { return a == b; }\n"
                           "@realtime bool fast(i64 a, i64 b) { return same(a, b); }\n\n", corpus="Gallery")
        # 3. Data enum payload variant defaults checked per-variant.
        self.reports(
            "Program.btrc:3:27: error E0136: 'bad' forbids 'throws', reached 'throws' via bad > E.Bad > ArithmeticError.divideSigned > divisionByZero",
            "E e = bad();",
            before="enum E { Bad(i64 x = i64(10) / i64(0)), Good(i64 y = 1) }\n\n"
                   "@noThrow E bad() { return E.Bad(); }\n\n", corpus="Gallery")
        self.prints(["1"], "E e = good(); switch (e) { case E.Bad(x): Console.print(x); case E.Good(y): Console.print(y); }",
                    before="enum E { Bad(i64 x = i64(10) / i64(0)), Good(i64 y = 1) }\n"
                           "@realtime E good() { return E.Good(); }\n\n", corpus="Gallery")
        # 4. Constructor @requires forbids `self`, and @ensures drops mutated narrowing.
        self.reports("Program.btrc:3:12: error E0116: 'self' can't be used in a constructor's precondition",
                     'Person p = Person("a");',
                     before="class Person {\n\tpublic string name;\n\t@requires(self.name.length > 0)\n"
                            "\tpublic Person(string name) { self.name = name; }\n}\n\n", corpus="Gallery")
        self.reports(
            "Program.btrc:2:10: error E0119: this may have no value: check it with `!= null` first",
            "bad(i64(1));",
            before="@requires(x != null)\n@ensures(x + 1 > 0)\nvoid bad(i64? x) { x = null; }\n\n", corpus="Gallery")
        # 5. Shorthand (`for x in xs`) at EOF unwinds to source token (no IndexError, both local and transitive).
        ws_eof = self.workspace("Gallery")
        ws_eof.write("Program.btrc", 'class Bad implements IIterable<i64> { public i64 length { get { throw StateError("no"); } '
                     "} public i64 get(i64 at) { return at; } } void main() {}\n"
                     "@noThrow\nvoid bad(IIterable<i64> xs) {\n\tfor x in xs {}\n}\n")
        self.assertEqual(ws_eof.build().diagnostics, [
            "Program.btrc:4:2: error E0136: 'bad' forbids 'throws', reached 'throws' via bad > IIterable.length > "
            "Bad.length"])
        ws_tr = self.workspace("Gallery")
        ws_tr.write("Program.btrc", "void main() {}\n@noThrow\nvoid bad(i64 d) {\n\ti64 x = i64(1) / d;\n}\n")
        self.assertEqual(ws_tr.build().diagnostics, [
            "Program.btrc:4:17: error E0136: 'bad' forbids 'throws', reached 'throws' via "
            "bad > ArithmeticError.divideSigned > divisionByZero"])
        # 6. Entry point self-conflict names 'main', not ''.
        ws_main = self.workspace("Gallery")
        ws_main.write("Program.btrc", "@ui\n@blocking(io)\nvoid main() {}\n")
        self.assertEqual(ws_main.build().diagnostics, [
            "Program.btrc:1:1: error E0136: effect 'blocks:io' conflicts with restriction 'blocks' on 'main'"])
        # 7. Transitive effects in default arguments of @forbids declarations are caught.
        self.reports(
            "Program.btrc:2:25: error E0136: 'bad' forbids 'throws', reached 'throws' via bad > ArithmeticError.divideSigned > divisionByZero",
            "Console.print(bad());",
            before="@noThrow\ni64 bad(i64 x = i64(10) / i64(0)) { return x; }\n\n", corpus="Gallery")
        self.reports(
            f"Program.btrc:3:19: error E0136: 'badUi' forbids 'blocks', reached 'blocks:io' via badUi > doIo: {UI_ADVICE}",
            "Console.print(badUi());",
            before='i64 doIo() { ioWork(); return 1; } @blocking(io) void ioWork() {}\n@ui\ni64 badUi(i64 x = doIo()) { return x; }\n\n',
            corpus="Gallery")

    def test_an_object_read_from_a_structure_keeps_its_type(self):
        """What a structure has beside it doesn't end where the object does: here a closure with a `Loud`."""
        for get in ("return self.last.named;", 'return self.all["a"].named;', "return self.list[0].named;",
                    "var (item, n) = self.pair; return item.named;",
                    "switch (self.kind) { case Kind.One(item): return item.named; default: return null; }",
                    "Registered? last = self.last; return last == null ? null : last.named;"):
            with self.subTest(get=get):
                _, ran = self.run_program(
                    "Loud loud = Loud();", "Function<void()> keep = () => { Loud kept = loud; };", "draw(Registry());",
                    'Console.print("drawn");', before="""class Loud { ~Loud() { Console.print("end"); } }
class Named { public string name = "n"; }
struct Registered { public Named named = Named(); public Function<void()>? handler = null; }
enum Kind { None, One(Registered item) }
class Registry {
	public Registered? last = Registered();
	public Map<string, Registered> all = Map<string, Registered>();
	public Vector<Registered> list = [Registered()];
	public (Registered, i64) pair = (Registered(), 1);
	public Kind kind = Kind.One(Registered());
	public Named? get() { GET }
}
@ui void draw(Registry all) { Named other = Named(); Named? mine = all.get(); }

""".replace("GET", get))
                self.assertEqual(["drawn", "end"], ran.stdout.splitlines())


if __name__ == "__main__":
    unittest.main()
