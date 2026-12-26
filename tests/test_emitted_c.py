"""What the C of a program leaves out: a check, a counter, a copy or a function that the program doesn't need. No result of a program can show
that, so these tests read the C. What the programs do is tested in tests/packages/Language.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_emitted_c
"""

import re
import unittest
from types import SimpleNamespace

from test_build import Workspace

numbers = ", ".join(f"V{i} = {i}" for i in range(256))
MODULES = {
    "Enums": f"""
class Item {{ public i64 n = 1; }}
enum Quality {{ Draft, Full }}
enum Whole : u8 {{ {numbers} }}
enum Plain {{ Trim(f64 start, f64 end = 10.0), Reverse }}
enum Counted {{ Hold(Item item), Empty }}
Quality? noQuality() {{ return null; }}
Whole? noByte() {{ return null; }}
public i64 enums() {{
	var plain = Plain.Trim(1.0);
	var counted = Counted.Hold(Item());
	plain = Plain.Reverse;
	counted = Counted.Empty;
	return (noQuality() || Quality.Full) == Quality.Full && (noByte() || Whole.V7) == Whole.V7 ? 1 : 0;
}}
""",
    "Throwing": """
i64 half(i64 all, i64 by) { return all / by; }
u32 rest(u32 all, u32 by) { return all % by; }
@noThrow i64 fastAdd(i64 a, i64 b) { return a + b; }
@realtime i64 caller(i64 x) { return fastAdd(x, 1) + fastAdd(x, 2); }
@realtime i64 apply(@realtime Function<i64(i64)> f, i64 v) { return f(v); }
public i64 throwing() { return half(9, 2) + rest(9, 2) + caller(5) + apply((i64 v) => v * 2, 3); }
""",
    "Closures": """
public i64 closures() {
	i64 k = 40;
	var add = (i64 x) => x + k;
	return add(2);
}
""",
    "Generics": """
interface IStore<T> { T load(); void save(T value); }
class Box<T> implements IStore<T> {
	public T value;
	public Box(T value) { self.value = value; }
	public T load() { return self.value; }
	public void save(T value) { self.value = value; }
}
public i64 generics() {
	Box<i64> whole = Box(5);
	whole.save(7);
	IStore<bool> flag = Box(true);
	i32 small = 3;
	return flag.load() ? largest(whole.load(), 5, 4) + i64(larger(small, 7)) : 0;
}
public T larger<T : integer>(T lhs, T rhs) { return lhs > rhs ? lhs : rhs; }
T largest<T : integer>(T lhs, T rhs, T c) { return larger(larger(lhs, rhs), c); }
""",
    "Objects": """
class Counter { public i64 n = 1; }
public i64 objects() {
	Counter? one = Counter();
	Counter? two = null;
	two = one;
	one = null;
	return two != null ? two.n : 0;
}
""",
    "Tuples": """
(i64, bool) pair() { return (9, true); }
public i64 tuples() {
	var p = pair();
	var q = p;
	var (a, b) = q;
	return b ? a : 0;
}
""",
    "Keys": """
struct Key implements IHashable {
	public i64 id;
	public u64 hashCode() { return u64(self.id * 17 + 3); }
}
public i64 keys() {
	Map<Key, i64> found = Map<Key, i64>();
	found[Key(5)] = 6;
	return found[Key(5)] || 0;
}
""",
    "Stored": """
import Gallery.Generics;

const f16[2] HALVES = [1, 2.5];
const i64 THIRD = 9 / 3;
public i64 stored() { return HALVES[1] > 2 ? i64(larger(i32(4), 1)) + THIRD : 0; }
""",
    "Written": """
struct Label implements IFormattable {
	public i64 id = 0;
	public string toString() { return f"L:{self.id}"; }
}
i64 direct(Label label) { return f"{label}".length; }
public i64 written() { return direct(Label(7)); }
""",
    "Inlined": """
@inline public i64 square(i64 x) { return x * x; }
public class Gauge {
	i64 base = 2;
	@inline public i64 at(i64 index) { return self.base + index; }
}
public struct Point {
	public i64 x = 0;
	@inline public Point(i64 x) { self.x = x; }
}
public i64 second(Vector<i64> all) { return all.length > 1 ? all[1] : 0; }
""",
    "Lent": """
class Runner {
	public Runner() {}
	public i64 open(Function<i64(i64)> f) { return f(1); }
	public i64 alone(Function<i64(i64)> f) { return f(2); }
}
class Keeper extends Runner {
	public Function<i64(i64)>? last = null;
	public Keeper() { super(); }
	public override i64 open(Function<i64(i64)> f) { self.last = f; return f(3); }
}
public i64 lent() {
	i64 n = 10;
	Keeper keeper = Keeper();
	Runner runner = keeper;
	return runner.open((x) => x * n) + runner.alone((x) => x * n);
}
"""}


class EmittedC(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workspace = workspace = Workspace(SimpleNamespace(addCleanup=cls.addClassCleanup), "Gallery")
        for name, text in MODULES.items():
            workspace.write(f"{name}.btrc", f"//! For test_emitted_c.\n{text}")
        calls = ("enums()", "throwing()", "closures()", "generics()", "objects()", "tuples()", "keys()", "stored()", "written()", "square(3)", "Gauge().at(4)", "Point(8).x", "second([4, 5])", "lent()")
        workspace.main(*(f"Console.print({call});" for call in calls), before="".join(f"import Gallery.{name};\n" for name in MODULES) + "\n")
        result = workspace.build()
        assert not result.diagnostics, result.diagnostics
        assert (said := workspace.output(result)) == ["1", "24", "42", "14", "1", "9", "6", "7", "3", "9", "6", "8", "5", "50"], said

    def c(self, name: str) -> str:
        return self.workspace.c(f"Gallery.{name}")

    def body(self, module: str, name: str) -> str:
        """The code of a function."""
        return self.c(module).split(f"int64_t Gallery__{module}__{name}(")[-1].split("\n}\n")[0]

    def test_an_optional_enum_with_a_number_to_spare_is_no_structure(self):
        c = self.c("Enums")
        self.assertIn("#define Gallery__Enums__Quality__spare__", c)
        self.assertNotIn("typedef struct Optional__1__Gallery__Enums__Quality__0", c)
        self.assertNotIn("Whole__spare__", c)
        self.assertIn("typedef struct Optional__1__Gallery__Enums__Whole__0", c)

    def test_only_an_enum_with_objects_counts_them(self):
        c = self.c("Enums")
        for name in ("retain", "release"):
            self.assertNotIn(f"Plain__{name}__", c)
            self.assertIn(f"Counted__{name}__", c)

    def test_a_tuple_of_numbers_counts_nothing(self):
        c = self.c("Tuples")
        self.assertIn("typedef struct Tuple__2__i64__0__bool__0", c)
        for name in ("retain", "release"):
            self.assertNotIn(f"Tuple__2__i64__0__bool__0__{name}__", c)

    def test_a_checked_division_leaves_its_throw_out_of_the_function_that_uses_it(self):
        c = self.c("Throwing")
        self.assertIn("divisionByZero", c)
        self.assertIn("remainderByZero", c)
        self.assertNotIn("ArithmeticError__ArithmeticError", c)

    def test_an_error_is_a_variable_of_the_thread_and_no_jump(self):
        self.assertIn("_Thread_local void *btrc__error__", self.c("Program"))
        for module in ("Program", "Throwing"):
            self.assertNotIn("setjmp", self.c(module))
            self.assertNotIn("longjmp", self.c(module))

    def test_no_check_follows_a_call_that_cannot_throw(self):
        for name in ("caller", "apply"):
            self.assertIn("return", self.body("Throwing", name))
            self.assertNotIn("btrc__failed__", self.body("Throwing", name))

    def test_a_lambda_without_captures_is_data(self):
        self.assertIn("static const Closure__", self.c("Throwing"))
        self.assertIn(".references__ = -1", self.c("Throwing"))

    def test_a_captured_variable_that_nobody_changes_has_no_cell(self):
        self.assertNotIn("btrc__cell__", self.c("Closures"))

    def test_a_method_is_there_only_for_the_types_that_a_call_reaches(self):
        c = self.workspace.c("Gallery.Generics", instances=True)
        self.assertIn("Gallery__Generics__Box__save__1__i64__0__direct__(void *self__", c)
        self.assertIn("Gallery__Generics__Box__load__1__bool__0__direct__(void *self__", c)
        self.assertNotIn("Gallery__Generics__Box__save__1__bool__0__direct__(void *self__", c)
        self.assertIn("#define Gallery__Generics__Box__save__1__bool__0__direct__ btrc__abstract__\n", c)

    def test_a_generic_function_is_there_once_for_each_type(self):
        """Two modules call `larger` for an i32. An instance has its types in its name: how many there are, then each one."""
        instances = self.workspace.c("Gallery.Generics", instances=True)
        made = [line.split(" ", 1)[1].split("(")[0] for line in instances.splitlines() if re.match(r"int\d+_t Gallery__Generics__large.*\{$", line)]
        self.assertEqual(sorted(made), ["Gallery__Generics__larger__1__i32__0", "Gallery__Generics__larger__1__i64__0", "Gallery__Generics__largest__1__i64__0"])
        self.assertNotRegex(self.c("Generics"), r"(?m)^int\d+_t Gallery__Generics__large.*\{$")

    def test_a_stored_number_needs_no_conversion_when_the_program_runs(self):
        self.assertIn("0x4100", self.c("Stored"))  # 2.5 as an f16

    def test_a_division_of_constants_is_a_number(self):
        self.assertIn("#define Gallery__Stored__THIRD ((int64_t)3)\n", self.c("Stored"))
        self.assertNotIn("divide", self.c("Stored"))

    def test_a_structure_in_a_text_is_never_an_object(self):
        self.assertIn("Label", self.body("Written", "direct"))
        self.assertNotIn("Label__box__new__", self.body("Written", "direct"))

    def test_an_optional_object_is_the_reference_or_none(self):
        self.assertNotIn("Optional", self.c("Objects"))

    def test_a_map_makes_no_object_of_a_structure_that_is_its_key(self):
        """The lookup and the test for the same key call the structure's own functions."""
        files = [path for path in (self.workspace.package / "build").rglob("*.c") if path.stem.endswith((".Map", ".KeyTable"))]
        maps = "\n".join(path.read_text() for path in files)
        self.assertIn("Keys__Key__hash__(", maps)
        made = [line.strip() for line in maps.splitlines() if "Key__box__new__" in line]
        self.assertTrue(all(line.startswith("Gallery__Keys__Key__box__ *") and line.endswith(";") for line in made), made)
        self.assertNotIn("Key__box__new__", self.body("Keys", "keys"))

    def test_the_caller_has_the_code_of_an_inline_function(self):
        c = self.c("Program")
        self.assertIn("static inline int64_t Gallery__Inlined__square(int64_t x) {", c)
        self.assertIn("static inline int64_t Gallery__Inlined__Gauge__at__direct__(void *self__, int64_t index) {", c)
        self.assertIn("static inline Gallery__Inlined__Point Gallery__Inlined__Point__Point", c)

    def test_a_proven_place_of_a_list_is_read_without_a_call(self):
        c = self.c("Inlined")
        self.assertIn("static inline int64_t Library__Core__Vector__Vector__length__1__i64__0__direct__(void *self__)", c)
        self.assertIn("return self->storage->start[index];", c)
        self.assertNotIn("btrc__failed__", self.body("Inlined", "second"))

    def test_a_method_that_nobody_replaces_is_called_directly(self):
        c = self.c("Lent")
        for name, is_direct in (("alone", 1), ("open", 0)):
            self.assertIn(f"#if {is_direct}\n#define Gallery__Lent__Runner__{name} Gallery__Lent__Runner__{name}__direct__\n", c)

    def test_a_lambda_stays_with_the_caller_unless_the_method_can_keep_it(self):
        """Another class replaces `open` and keeps what it gets. Nobody replaces `alone`."""
        self.assertEqual(re.findall(r"\((\d) && \w+?__Runner__(open|alone)\w*?__lent__", self.c("Lent")), [("0", "open"), ("1", "alone")])


if __name__ == "__main__":
    unittest.main()
