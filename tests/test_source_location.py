"""Tests for `@sourceLocation()`: a place in a program, and as a default value the place of the call."""

from __future__ import annotations

import unittest

from test_language import Case

CHECKS = """
i64 line(SourceLocation at = @sourceLocation()) { return at.line; }
i64 named(i64 first = 1, SourceLocation at = @sourceLocation()) { return at.line * 10 + first; }
i64 shared<T>(T value, SourceLocation at = @sourceLocation()) { return at.line; }
string function(SourceLocation at = @sourceLocation()) { return at.function; }
@inline i64 quick(SourceLocation at = @sourceLocation()) { return at.line; }
@inline i64 inside() { return @sourceLocation().line; }
class Place {
    public SourceLocation made = @sourceLocation();
    public Place() {}
    public i64 method(SourceLocation at = @sourceLocation()) { return at.line; }
    public string where() { return function(); }
    public static i64 own(SourceLocation at = @sourceLocation()) { return at.line; }
}
"""


class SourceLocations(Case):
    def test_a_default_value_is_the_place_of_the_call(self):
        self.prints(
            ["0", "1", "2", "3", "4", "5", "41"],
            "i64 here = @sourceLocation().line;",
            "i64 value = 7;",
            'Console.print(f"{line() - here - 2}");',
            'Console.print(f"{shared(value) - here - 2}");',
            'Console.print(f"{shared<i64>(value) - here - 2}");',
            'Console.print(f"{Place.own() - here - 2}");',
            'Console.print(f"{Place().method() - here - 2}");',
            'Console.print(f"{quick() - here - 2}");',
            "Console.print(f\"{named() - named(first = 0) + 40}\");",
            before=CHECKS, corpus="Gallery",
        )

    def test_a_call_over_several_lines_and_in_a_lambda(self):
        self.prints(
            ["1", "4"],
            "i64 here = @sourceLocation().line;",
            "Function<i64()> later = () => line();",
            'Console.print(f"{later() - here}");',
            "i64 spread =",
            "\tline();",
            'Console.print(f"{spread - here}");',
            before=CHECKS, corpus="Gallery",
        )

    def test_a_place_that_is_given_stays(self):
        self.prints(
            ["0", "true"],
            "SourceLocation here = @sourceLocation();",
            'Console.print(f"{line(here) - here.line}");',
            'Console.print(f"{here}" == f"{here.module}:{here.line}");',
            before=CHECKS, corpus="Gallery",
        )

    def test_the_function_is_the_one_that_has_the_call(self):
        workspace = self.prints(
            ["main", "main", "Place.where", "outer"],
            "Console.print(function());",
            "Function<string()> later = () => function();",
            "Console.print(later());",
            "Console.print(Place().where());",
            "Console.print(outer(line()));",
            before=CHECKS + """
string outer<T : number>(T value) { return function(); }
""", corpus="Gallery",
        )
        # Tasks print the name from C, so its bytes are a text of C, which has a 0 at its end.
        self.assertIn('(uint8_t *)"Place.where", 11', workspace.c("Gallery.Program"))

    def test_a_field_and_an_inline_function_have_their_own_line(self):
        self.prints(
            ["2"],
            'Console.print(f"{Place().made.line - inside()}");',
            before=CHECKS, corpus="Gallery",
        )


if __name__ == "__main__":
    unittest.main()
