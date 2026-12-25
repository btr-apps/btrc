"""Tests for `Reusable`: an object is free again when nobody else has it, however it was given away."""

from __future__ import annotations

import unittest

from test_language import Case

RECORDS = """
import Library.Core.Memory.Reusable;
import Library.Core.Memory.WeakRef;

class Page {
    public i64 number = 0;
    public Page() {}
}

class Reader {
    public Page? page = null;
    public Reader() {}
}

struct Mark { public Page page; public i64 line; }

/// Keeps pages and gives out one that nobody has, or a new one.
class Printer {
    public Vector<Reusable<Page>> pages = Vector<Reusable<Page>>();
    public Printer() {}

    public Page draw(i64 number) {
        for kept in self.pages {
            if (kept.isUnused) {
                kept.value.number = number;
                return kept.value;
            }
        }
        Reusable<Page> made = Reusable(Page());
        made.value.number = number;
        self.pages.push(made);
        return made.value;
    }
}

i64 numberOf(Page page) { return page.number; }

Function<i64()> readerOf(Page page) { return () => page.number; }

/// Asks while the caller's argument is still used.
string asked(Page page, Reusable<Page> kept) {
    bool isUnused = kept.isUnused;
    return f"{isUnused} {page.number}";
}
"""


class ReusableObjects(Case):
    def lines(self, expected: list[str], *lines: str) -> None:
        self.prints(expected, *lines, before=RECORDS, corpus="Gallery")

    def test_it_is_used_as_long_as_somebody_has_it(self):
        self.lines(
            ["new true", "variable false 8", "argument false 8", "after it true", "field false true", "list false true", "structure false true",
             "lambda false true", "call 8", "after the call true"],
            "Reusable<Page> kept = Reusable(Page());",
            'Console.print(f"new {kept.isUnused}");',
            "{",
            "    Page page = kept.value;",
            "    page.number = 7;",
            "    bool whileUsed = kept.isUnused;",
            "    page.number += 1;",
            '    Console.print(f"variable {whileUsed} {page.number}");',
            "}",
            'Console.print(f"argument {asked(kept.value, kept)}");',
            'Console.print(f"after it {kept.isUnused}");',
            "Reader reader = Reader();",
            "reader.page = kept.value;",
            "bool inField = kept.isUnused;",
            "reader.page = null;",
            'Console.print(f"field {inField} {kept.isUnused}");',
            "Vector<Page> pages = [kept.value, kept.value];",
            "pages.pop();",
            "bool inList = kept.isUnused;",
            "pages.clear();",
            'Console.print(f"list {inList} {kept.isUnused}");',
            "Mark? mark = Mark(kept.value, 3);",
            "bool inStructure = kept.isUnused;",
            "mark = null;",
            'Console.print(f"structure {inStructure} {kept.isUnused}");',
            "Function<i64()>? later = readerOf(kept.value);",
            "bool inLambda = kept.isUnused;",
            "later = null;",
            'Console.print(f"lambda {inLambda} {kept.isUnused}");',
            'Console.print(f"call {numberOf(kept.value)}");',
            'Console.print(f"after the call {kept.isUnused}");',
        )

    def test_a_loop_that_lets_go_of_each_one_makes_one(self):
        self.lines(
            ["1 page", "3 pages 100 101 102", "still 3, and 100 is kept"],
            "Printer printer = Printer();",
            "for (i64 i = 0; i < 100; i += 1) { printer.draw(i); }",
            'Console.print(f"{printer.pages.length} page");',
            "Vector<Page> kept = Vector<Page>();",
            "for (i64 i = 100; i < 103; i += 1) { kept.push(printer.draw(i)); }",
            'Console.print(f"{printer.pages.length} pages {kept[0].number} {kept[1].number} {kept[2].number}");',
            "kept.pop();",
            "printer.draw(200);",
            'Console.print(f"still {printer.pages.length}, and {kept[0].number} is kept");',
        )

    def test_an_object_with_a_weak_reference_counts_as_used(self):
        self.lines(
            ["false"],
            "Reusable<Page> kept = Reusable(Page());",
            "WeakRef<Page> seen = WeakRef(kept.value);",
            "Console.print(kept.isUnused);",
        )


if __name__ == "__main__":
    unittest.main()
