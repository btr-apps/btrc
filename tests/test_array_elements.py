"""Changes to a part of an element of a fixed array or a Vector, where the element is stored.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_array_elements
"""

import shutil
import subprocess
import unittest

from test_build import ROOT
from test_changes import BINDINGS, HEADER, Changes
from test_fixed_arrays import Programs

from btrc import jobs, reader
from btrc.build import build


class Elements(Programs):
    """A change to a part of an element: a field of it, or a call of its @mut method."""

    def test_a_language_file_that_names_no_shorthand(self):
        for file, old, new, feature in (("operators", "part = elementPlace", "part = nope", "indexSet"),
                                        ("operators", "around = elementCall", "around = callCounted", "indexSet"),
                                        ("structs", "otherwise = checkedIndex", "otherwise = raised", "arrayElement")):
            name = new.split()[-1]
            with self.subTest(name):
                spec = self.folder / name
                shutil.copytree(ROOT / "spec", spec)
                changed = spec / "language" / f"{file}.btrd"
                changed.write_text(changed.read_text().replace(old, new))
                with self.assertRaisesRegex(reader.LanguageError, f"^language/{file}.btrd:[0-9]+: '{feature}': "
                                                                       f"'{name}' is no @reducible feature$"):
                    jobs.language({"language": str(spec), "identity": ""})


class Kept(Changes):
    def test_native_code_runs_a_closure_that_it_kept(self):
        """The closure replaces the list whose element changes, and the array that a loop reads."""
        self.assertEqual(self.whole("""import Inside.Raw;
struct Slot { public i32 n; public @mut void add(i32 by) { self.n += by; run_kept(0); self.n += by; } }
class Holder {
	public Vector<Slot> list = [Slot(1), Slot(2)];
	public Vector<Slot> less = [Slot(50)];
	public i32[3] taps = [1, 2, 3];
	public Holder() {}
	public void again() { self.list = [Slot(1), Slot(2)]; self.less = [Slot(50)]; self.taps = [1, 2, 3]; }
}
void tell(string what, IndexError error) { Console.print(f"{what} {error.index}"); }
void main() {
	Holder h = Holder();
	MathCb cb = MathCb((i32 x) => { h.list = h.less; h.taps = [100, 100, 100]; return 7; });
	try {
		keep(cb, 1);
		h.list[1].add(3);
		Console.print(f"add {h.list[0].n} {h.list.length}");
		h.again();
		Vector<Slot> before = h.list;
		h.list[1].n = run_kept(0);
		Console.print(f"value {before[1].n} {h.list.length}");
		h.again();
		try { for (i64 i = 0; i < h.list.length; i += 1) { h.list[i].add(1); } } catch (IndexError error) { tell("loop", error); }
		Console.print(f"loop {h.list[0].n}");
		h.again();
		try { if (h.list.length > 1) { h.list[1].add(1); h.list[1].n = 5; } } catch (IndexError error) { tell("next", error); }
		h.again();
		i32 sum = 0;
		for each in h.taps { sum += each; run_kept(0); }
		Console.print(f"taps {sum} {h.taps[0]}");
	} finally { cb.close(); }
}
""", **{"cb_probe.h": HEADER, "btrc.toml": BINDINGS.replace("CbApp", "Inside")}),
                         ["add 50 1", "value 7 1", "loop 50", "next 1", "taps 6 100"])


if __name__ == "__main__":
    unittest.main()


class Constants(Programs):
    def test_a_new_value_checks_the_functions_that_prove_something_with_it(self):
        """Also when the results for an earlier value are still saved: an index, a division, a branch, a range."""
        package = self.package({"Limits.btrc": "public const i64 STEP = 2;\n", "Main.btrc": """
import Arrays1.Limits;

const i64 LAST = STEP * 2 - 1;
i32 at(i32[4] values) { return values[LAST]; }
@realtime i64 share(i64 all) { return all / STEP; }
string size() { if (LAST > 2) { return "large"; } return "small"; }
i64 least(@range(min = 1) i64 count) { return count; }
i64 given() { return least(LAST); }
i64 shown() { return STEP; }

void main() { Console.print(f"{at([6, 7, 8, 9])} {share(12)} {size()} {given()} {shown()}"); }
"""})
        checked = ["at", "given", "share", "size"]
        for step, expected, functions in (
                (2, "9 6 large 3 2", None), (1, "7 12 small 1 1", checked), (2, "9 6 large 3 2", []),
                (3, "index 5 is out of range for length 4", checked), (1, "7 12 small 1 1", []),
                (0, "argument isn't proven >= 1", checked)):
            (package / "Limits.btrc").write_text(f"public const i64 STEP = {step};\n")
            result = build(package, self.folder / "store")
            with self.subTest(step):
                if functions is not None:
                    self.assertEqual(sorted(each.rpartition(".")[2] for each in result.ran()
                                            if each.startswith("check Arrays1.Main.")), functions)
                shown = result.diagnostics if step in (0, 3) else subprocess.run(
                    [result.executable], capture_output=True, text=True, timeout=30).stdout.splitlines()
                self.assertTrue(any(expected in each for each in shown), shown)
