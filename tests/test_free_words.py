"""The words of patterns such as `mix(a, b, t)` stay free as a program's own names (@contextual).

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_free_words
"""

import unittest

from test_language import Case

OWN = """
f64 mix(f64 a, f64 b, f64 t) { return a + b + t; }

i64 floor(i64 a) { return a * 1000; }

i64 length(bool text) { return 43; }

class Tool {
	public i64 clamp(i64 value) { return value + 1; }
	public static i64 abs(i64 value) { return value * 100; }
}
"""


class FreeWords(Case):
    def test_a_programs_own_function_is_called(self):
        self.prints(
            ["6", "7000", "43", "5", "-300", "1.25", "3", "2", "11"],
            "Console.print(mix(1.0, 2.0, 3.0));",
            "Console.print(floor(7));",
            "Console.print(length(true));",
            "Console.print(Tool().clamp(4));",
            "Console.print(Tool.abs(-3));",
            "var fract = (f64 x) => x + 0.25;",
            "Console.print(fract(1.0));",
            "i64 min = 3;",
            "Console.print(min(min, 9));",
            "Console.print(round(2.5));",
            "Console.print(dot(f32x2(1.0, 2.0), f32x2(3.0, 4.0)));",
            before=OWN)

    def test_a_call_that_does_not_fit_it_is_an_error(self):
        self.reports("Program.btrc:13:16: error E0103: 'floor' takes 1 argument, not 2",
                     "Console.print(floor(1, 2));", before=OWN)


if __name__ == "__main__":
    unittest.main()
