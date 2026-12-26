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

/// Asks while the caller's argument is still used.
string asked(Page page, Reusable<Page> kept) {
    bool isUnused = kept.isUnused;
    return f"{isUnused} {page.number}";
}
"""

# A field that never changes and one that does, whose file asks who else has the object.
ASKING = """
class Page {
    public i64 number = 0;
    public Page() {}
    public bool isFreeIn(Fixed<Page> kept) { bool free = kept.isUnused; self.number += 1; return free; }
    public bool isFreeAt(Changing kept) { bool free = kept.isUnused(); self.number += 1; return free; }
}

class Fixed<T : object> {
    public const T value;
    public Fixed(T value) { self.value = value; }
    public bool isUnused { get => @isUnique(self.value); }
    public T give() { return self.value; }
}

class Changing {
    public Page page = Page();
    public Changing() {}
    public bool isUnused() { return @isUnique(self.page); }
    public Page give() { return self.page; }
    public bool isFreeHere() {
        Page mine = self.page;
        bool free = @isUnique(self.page);
        mine.number += 1;
        return free;
    }
}

bool isFree(Page page, Fixed<Page> kept) { bool free = kept.isUnused; page.number += 1; return free; }
bool isFreeAt(Page page, Changing kept) { bool free = kept.isUnused(); page.number += 1; return free; }
bool isFreeLater(Page page, Changing kept) { return isFreeAt(kept.page, kept) || page.number < 0; }
"""


class ReusableObjects(Case):
    def program(self, lines: tuple, before: str, corpus: str, modules: dict):
        workspace = super().program(lines, before, corpus, modules)
        if before is ASKING:  # only a package with `native = true` can use @isUnique
            package = workspace.package / "btrc.toml"
            package.write_text(package.read_text().replace("[package]\n", "[package]\nnative = true\n"))
        return workspace

    def lines(self, expected: list[str], *lines: str) -> None:
        self.prints(expected, *lines, before=RECORDS, corpus="Gallery")

    def test_whoever_reads_the_field_while_other_code_can_ask_counts(self):
        self.prints(
            ["variable false", "argument false", "result false", "object false", "loop false", "after 4 true true"],
            "Fixed<Page> kept = Fixed(Page());",
            "Page page = kept.value;",
            "bool free = kept.isUnused;",
            "page.number += 1;",
            'Console.print(f"variable {free}");',
            "page = Page();",
            'Console.print(f"argument {isFree(kept.value, kept)}");',
            'Console.print(f"result {isFree(kept.give(), kept)}");',
            'Console.print(f"object {kept.value.isFreeIn(kept)}");',
            "Fixed<Vector<Page>> pages = Fixed([Page()]);",
            "for each in pages.value {",
            "    free = pages.isUnused;",
            "    each.number += 1;",
            "}",
            'Console.print(f"loop {free}");',
            'Console.print(f"after {kept.value.number} {kept.isUnused} {pages.isUnused}");',
            before=ASKING, corpus="Gallery")

    def test_a_field_that_can_change_counts_its_readers_too(self):
        self.prints(
            ["variable false", "argument false false", "result false", "object false", "here false", "after 6 true"],
            "Changing kept = Changing();",
            "Page page = kept.page;",
            "bool free = kept.isUnused();",
            "page.number += 1;",
            'Console.print(f"variable {free}");',
            "page = Page();",
            'Console.print(f"argument {isFreeAt(kept.page, kept)} {isFreeLater(Page(), kept)}");',
            'Console.print(f"result {isFreeAt(kept.give(), kept)}");',
            'Console.print(f"object {kept.page.isFreeAt(kept)}");',
            'Console.print(f"here {kept.isFreeHere()}");',
            'Console.print(f"after {kept.page.number} {kept.isUnused()}");',
            before=ASKING, corpus="Gallery")

    def test_a_question_about_what_is_not_counted_is_an_error(self):
        for line, text in (
                ("Page page = Page(); Console.print(@isUnique(page));",
                 "'@isUnique' is for a field of an object: a variable can have an object without being counted"),
                ("Console.print(@isUnique(Shelf().rows));",
                 "'rows' never changes, so only the file of 'Shelf' can use '@isUnique' on it")):
            with self.subTest(line):
                shelf = "public class Shelf {\n\tpublic const Vector<i64> rows = [1];\n\tpublic Shelf() {}\n}\n"
                workspace = self.program((line,), ASKING, "Gallery", {"Shelf": shelf})
                workspace.edit("Program.btrc", "\nclass Page", "import Gallery.Shelf;\nclass Page")
                result = workspace.build()
                self.assertEqual([each.partition("error ")[2] for each in result.diagnostics], [f"E0123: {text}"])


if __name__ == "__main__":
    unittest.main()
