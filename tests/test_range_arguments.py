"""An argument has to be proven to be in the range of its parameter wherever a program can write a call, because
the function that takes it uses it without a check."""

import unittest

from test_language import Case

BEFORE = """
i64 item(Vector<i64> v, @range(min = 0) i64 i) { return i < v.length ? v[i] : -1; }
i64 twice(@range(min = 0) i64 i) { return i * 2; }
bool small(@range(min = 0) i64 i) { return i < 100; }
class First {
    public i64 seen;
    public First(Vector<i64> v, @range(min = 0) i64 i) { self.seen = item(v, i); }
}
"""
# Each place of a call, with "{}" for an argument that is too low or in the range.
PLACES = {
    "the condition of do": "i64 f(Vector<i64> v) { i64 n = 0; do { n += 1; } while (n < 3 && item(v, {}) > 0); return n; }",
    "the condition of while": "i64 f(Vector<i64> v) { i64 n = 0; while (n < 3 && item(v, {}) > 0) { n += 1; } return n; }",
    "the step of a loop": "i64 f(Vector<i64> v) { i64 n = 0; for (n = 0; n < 9; n += twice({}) + 9) { } return n; }",
    "a parent's constructor": "class F extends First { public F(Vector<i64> v) { super(v, {}); } }\n"
                              "i64 f(Vector<i64> v) { return F(v).seen; }",
    "@requires": "@requires(small({})) i64 f(Vector<i64> v) { return v.length; }",
    "@ensures": "@ensures(small({}) && result > 0) i64 f(Vector<i64> v) { return v.length; }",
    "@requires of a constructor": "class F { public i64 a = 1; @requires(small({})) public F() { } }\n"
                                  "i64 f(Vector<i64> v) { return F().a; }",
    "a field's value": "class F { public i64 a = twice({}); public F() { } }\ni64 f(Vector<i64> v) { return F().a; }",
    "a structure's field": "struct F { public i64 a = twice({}); public F() { } }\ni64 f(Vector<i64> v) { return F().a; }",
    "a property's value": "class F { public i64 a { get; private set; } = twice({}); public F() { } }\ni64 f(Vector<i64> v) { return F().a; }",
    "a default argument": "i64 g(i64 a = twice({})) { return a; }\ni64 f(Vector<i64> v) { return g(); }",
    "a method's default argument": "class F { public F() { } public i64 g(i64 a = twice({})) { return a; } }\n"
                                   "i64 f(Vector<i64> v) { return F().g(); }",
    "an argument": "i64 f(Vector<i64> v) { return twice(small({}) ? 1 : 2); }",
    "a function in a field": "class F { public Function<i64()> a = () => twice({}); public F() { } }\n"
                             "i64 f(Vector<i64> v) { return F().a(); }",
    "a part of a string": "i64 f(Vector<i64> v) { return f\"{twice({})}\".length; }",
    "an item of a list": "i64 f(Vector<i64> v) { Vector<i64> w = [twice({}), 2]; return w[0]; }",
}


class RangeArguments(Case):
    maxDiff = None

    def test_an_argument_that_can_be_too_low(self):
        accepted = {}
        for place, code in PLACES.items():
            for argument in ("-5", "0 - v.length") if "(Vector<i64> v) {" in code.partition("{}")[0] else ("-5",):
                result = self.program(("Console.print(f([1, 2, 3]));",), BEFORE + code.replace("{}", argument), "Gallery",
                                      {}).build()
                if not any("E0142" in each for each in result.diagnostics) or len(result.diagnostics) != 1:
                    accepted[place, argument] = result.diagnostics
        self.assertEqual({}, accepted)


if __name__ == "__main__":
    unittest.main()
