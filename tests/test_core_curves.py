"""`Curve` and `ParameterRange` of `Library.Core.Math`.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_core_curves.py
"""

from __future__ import annotations

import unittest

from tests.test_stdlib_core import _run_prog

IMPORTS = "import Library.Core.Math.Curve;\nimport Library.Core.Math.ParameterRange;\n"


class TestCurves(unittest.TestCase):
    def run_lines(self, body: str) -> list[str]:
        return _run_prog(IMPORTS + body)

    def test_bezier_is_css_cubic_bezier(self):
        # `ease` of CSS is 0.8024 in the middle, and a curve with equal control points is the diagonal.
        lines = self.run_lines("""void main() {
	Curve ease = Curve.bezier(0.25, 0.1, 0.25, 1.0);
	Console.print(Math.absFloat(ease.at(0.5) - 0.8024033877) < 1.0e-8);
	Console.print(f"{ease.at(0.0)} {ease.at(-1.0)} {ease.at(1.0)} {ease.at(2.0)} {ease.at(Math.nan())} {ease.length}");
	// Flat at both ends, where Newton's method has no slope to follow.
	Curve steep = Curve.bezier(1.0, 0.0, 0.0, 1.0);
	bool rises = true;
	f64 before = 0.0;
	for (i64 i = 1; i <= 1000; i += 1) {
		f64 y = steep.at(f64(i) / 1000.0);
		rises = rises && y >= before;
		before = y;
	}
	Console.print(f"{rises} {steep.at(0.5)}");
	try { Curve.bezier(-0.1, 0.0, 1.0, 1.0); } catch (InvalidArgumentError e) { Console.print(e.message()); }
}
""")
        self.assertEqual(lines, ["true", "0 0 1 1 0 2", "true 0.5",
                                 "the control points of a Bezier curve have an x from 0 to 1"])

    def test_smooth_curve_never_leaves_the_values_beside_it(self):
        lines = self.run_lines("""void main() {
	Curve tone = Curve.through([(0.0, 0.0), (0.1, 0.02), (0.15, 0.9), (0.6, 0.9), (0.8, 0.4), (1.0, 1.0)]);
	Vector<CurvePoint> points = tone.points;
	bool inside = true;
	for (i64 i = 0; i + 1 < points.length; i += 1) {
		f64 low = Math.min(points[i].y, points[i + 1].y);
		f64 high = Math.max(points[i].y, points[i + 1].y);
		for (i64 k = 0; k <= 100; k += 1) {
			f64 y = tone.at(points[i].x + (points[i + 1].x - points[i].x) * f64(k) / 100.0);
			inside = inside && y >= low - 1.0e-12 && y <= high + 1.0e-12;
		}
	}
	Console.print(f"{inside} {tone.at(0.15)} {tone.at(0.3)} {tone.at(0.8)} {tone.at(-1.0)} {tone.at(7.0)}");
}
""")
        self.assertEqual(lines, ["true 0.9 0.9 0.4 0 1"])

    def test_shapes_and_blocks_of_any_size_and_direction(self):
        lines = self.run_lines("""void main() {
	Curve lane = Curve.of([CurvePoint(0.0, 0.1), CurvePoint(128.0, 0.9, CurveShape.Exponential), CurvePoint(256.0, 0.2, CurveShape.Eased),
		CurvePoint(384.0, 0.8, CurveShape.Step), CurvePoint(448.0, 0.5)]);
	MemoryRange<f64> whole = MemoryRange.allocate<f64>(512);
	lane.fill<f64>(0.0, 1.0, whole);
	MemoryRange<f64> parts = MemoryRange.allocate<f64>(512);
	for (i64 i = 0; i < 8; i += 1) {
		lane.fill<f64>(f64(i * 64), 1.0, parts.subrange(i * 64, 64));
	}
	MemoryRange<f64> back = MemoryRange.allocate<f64>(512);
	lane.fill<f64>(511.0, -1.0, back);
	bool same = true;
	for (i64 i = 0; i < 512; i += 1) {
		same = same && whole[i] == back[511 - i] && whole[i] == lane.at(f64(i));
	}
	Console.print(f"{whole.asBytes() == parts.asBytes()} {same}");
	Console.print(f"{whole[64]} {Math.absFloat(whole[192] - Math.sqrt(0.18)) < 1.0e-15} {whole[320]} {whole[447]} {whole[448]} {whole[511]}");
	Curve falls = Curve.of([CurvePoint(0.0, 1.0, CurveShape.Exponential), CurvePoint(2.0, 0.0)]);
	Console.print(f"{falls.at(1.0)} {falls.at(2.0)}");
}
""")
        self.assertEqual(lines, ["true true", "0.5 true 0.5 0.8 0.5 0.5", "0.75 0"])

    def test_even_curves_and_edits(self):
        lines = self.run_lines("""void main() {
	Vector<f64> values = [];
	for (i64 i = 0; i <= 1000; i += 1) {
		values.push(f64(i * i));
	}
	Curve even = Curve.evenly(values, 0.0, 0.7);
	bool exact = true;
	Vector<CurvePoint> points = even.points;
	for (i64 i = 0; i <= 1000; i += 1) {
		exact = exact && even.at(points[i].x) == values[i];
	}
	Console.print(f"{exact} {even.at(-1.0)} {even.at(9.0)} {even.length}");
	Curve two = Curve.of([CurvePoint(0.0, 1.0), CurvePoint(10.0, 2.0)]);
	Curve four = two.with(CurvePoint(5.0, 9.0)).with(CurvePoint(-1.0, 7.0)).with(CurvePoint(10.0, 3.0));
	Console.print(f"{four.length} {four.at(-1.0)} {four.at(5.0)} {four.at(10.0)} {four.without(2).at(5.0)} {two.length} {Curve.flat(4.0).at(99.0)}");
	try { two.with(CurvePoint(Math.nan(), 0.0)); } catch (InvalidArgumentError e) { Console.print(e.message()); }
	try { Curve.of([CurvePoint(1.0, 0.0), CurvePoint(1.0, 1.0)]); } catch (InvalidArgumentError e) { Console.print(e.message()); }
	try { Curve.flat(0.0).without(0); } catch (InvalidArgumentError e) { Console.print(e.message()); }
	try { two.without(2); } catch (IndexError e) { Console.print("no such point"); }
}
""")
        self.assertEqual(lines, ["true 0 1000000 1001", "4 7 9 3 2 2 4", "point 0 of the Curve isn't a number",
                                 "x of point 1 of the Curve isn't above the one before", "a Curve needs a point",
                                 "no such point"])

    def test_parameter_ranges(self):
        lines = self.run_lines("""void refused(Function<ParameterRange()> make) {
	try { make(); Console.print("made"); } catch (InvalidArgumentError e) { Console.print(e.message()); }
}

void main() {
	ParameterRange cutoff = ParameterRange(20.0, 20000.0, 1000.0, Taper.Logarithmic);
	Console.print(f"{Math.round(cutoff.valueAt(0.5) * 1000.0)} {cutoff.valueAt(0.0)} {cutoff.valueAt(1.0)} {cutoff.valueAt(-3.0)} {cutoff.valueAt(Math.nan())}");
	Console.print(f"{cutoff.positionOf(20.0)} {cutoff.positionOf(20000.0)} {cutoff.positionOf(1.0)} {cutoff.clamp(5.0)} {cutoff.clamp(Math.inf())}");
	ParameterRange attack = ParameterRange(0.0, 500.0, 5.0, Taper.Power, exponent = 3.0);
	Console.print(f"{attack.valueAt(0.5)} {attack.positionOf(62.5)}");
	ParameterRange semitones = ParameterRange(-12.0, 12.0, 0.0, step = 0.5);
	Console.print(f"{semitones.clamp(0.3)} {semitones.clamp(-11.9)} {semitones.valueAt(0.51)} {ParameterRange.toggle().clamp(0.7)} {ParameterRange.choice(4, 2).clamp(9.0)}");
	refused(() => ParameterRange(1.0, 1.0, 1.0));
	refused(() => ParameterRange(0.0, 1.0, 2.0));
	refused(() => ParameterRange(0.0, 1.0, 0.5, Taper.Logarithmic));
	refused(() => ParameterRange(0.0, 1.0, 0.5, step = 2.0));
	refused(() => ParameterRange(0.0, 1.0, 0.5, exponent = 0.0));
	refused(() => ParameterRange(0.0, Math.nan(), 0.5));
}
""")
        self.assertEqual(lines, ["632456 20 20000 20 1000", "0 1 0 20 1000", "62.5 0.5", "0.5 -12 0 1 3",
                                 "a ParameterRange needs a minimum below its maximum", "a ParameterRange starts with a value inside it",
                                 "a logarithmic ParameterRange needs a minimum above 0",
                                 "a ParameterRange's step can't be larger than the range",
                                 "a ParameterRange's exponent has to be above 0",
                                 "a ParameterRange needs a minimum below its maximum"])


if __name__ == "__main__":
    unittest.main()
