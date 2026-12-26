"""Tests for the text of any value: `f"{value}"` with a struct, an enum, a list, or whatever a generic function has."""

from __future__ import annotations

import unittest

from test_language import Case

TYPES = """
import Library.Core.Text.TextBuffer;

public struct Note { public string title; public bool done = false; }
public struct Point { public f64 x; public f64 y; }
public struct Nothing {}
public struct Tree { public string name; public Vector<Tree> children = []; }

public struct Account {
    public string name;
    private string key = "secret";
    i64 hint = 7;
    public static Account of(string name) { return Account(name); }
}

enum Status { Waiting, Failed = 7 }
enum Shape { Circle(f64 radius), Label(string text, Point at), Dot }
class Store { public Store() {} }
struct Row { public i32 n = 1; public Function<i32()> call = () => 2; }
class Mouse { public Point at = Point(0.0, 2.0); public Mouse() {} }

class Song implements IFormattable {
    public Song() {}
    public string toString() { return "Blue"; }
}

string shown<T>(T value) { return f"{value}"; }
"""


class ValueText(Case):
    def lines(self, expected: list[str], *lines: str) -> None:
        self.prints(expected, *lines, before=TYPES, corpus="Gallery")

    def test_a_struct_shows_its_public_fields(self):
        self.lines(
            ['Note(title = "Milk", done = false)', "Point(x = 1.5, y = 2)", "Nothing()", 'Account(name = "Ann", ...)'],
            'Console.print(f"{Note("Milk")}");',
            "Console.print(shown(Point(1.5, 2.0)));",
            "Console.print(shown(Nothing()));",
            'Console.print(shown(Account.of("Ann")));',
        )

    def test_an_enum_shows_its_case_and_a_class_its_name(self):
        self.lines(
            ["Status.Failed Status.Waiting", "Store", "Blue [Blue]"],
            'Console.print(f"{Status.Failed} {shown(Status.Waiting)}");',
            "Console.print(shown(Store()));",
            'Console.print(f"{Song()} {[Song()]}");',
        )

    def test_an_enum_shows_the_values_of_its_case(self):
        self.lines(
            ["Shape.Circle(radius = 2.5)", 'Shape.Label(text = "a", at = Point(x = 1, y = 2)) [Shape.Dot]'],
            "Console.print(shown(Shape.Circle(2.5)));",
            'Console.print(f"{Shape.Label("a", Point(1.0, 2.0))} {[Shape.Dot]}");',
        )

    def test_a_missing_value_is_null(self):
        self.lines(
            ["null 7", "null Blue"],
            "Map<string, i64> ages = {\"Ann\": 7};",
            'Console.print(f"{ages["Bob"]} {ages["Ann"]}");',
            "Map<string, Song> songs = {\"Ann\": Song()};",
            'Console.print(f"{songs["Bob"]} {shown(songs["Ann"])}");',
        )

    def test_collections_and_tuples_show_what_is_in_them(self):
        self.lines(
            ['[1, 2, 3] []', '{"b": 1, "a": 2}', '("a", 1) (1, true, "x")'],
            "Vector<i64> numbers = [1, 2, 3];",
            "Vector<i64> none = [];",
            'Console.print(f"{numbers} {none}");',
            'Map<string, i64> ages = {"b": 1, "a": 2};',
            "Console.print(shown(ages));",
            '(string, i64) pair = ("a", 1);',
            '(i64, bool, string) triple = (1, true, "x");',
            'Console.print(f"{pair} {triple}");',
        )

    def test_text_is_in_quotes_only_inside_another_value(self):
        self.lines(
            ['say "hi"', '["say \\"hi\\"\\n"]'],
            'Console.print(shown("say \\"hi\\""));',
            'Console.print(shown(["say \\"hi\\"\\n"]));',
        )

    def test_what_is_shown_has_a_limit(self):
        self.lines(
            ["18, 19, ... 980 more]", "300 407",
             'Tree(name = "a", children = [Tree(name = "b", children = [Tree(...)])])'],
            "Vector<i64> many = [];",
            "for (i64 i = 0; i < 1000; i += 1) { many.push(i); }",
            "string text = shown(many);",
            "Console.print(text.sliceFrom(text.length - 21));",
            'Console.print(f"{shown("x".repeat(300)).length} {shown(["é".repeat(300)]).length}");',
            'Console.print(shown(Tree("a", [Tree("b", [Tree("c")])])));',
        )

    def test_a_function_has_no_text(self):
        """The text of a call was meant. A type parameter can stand for a function, and a struct can have one: those are written."""
        head = 'class Mouse { public string where() { return "x"; } }\nvoid look(Mouse mouse, Function<i64(i64)> twice) { '
        for shown, at in (("now {mouse.where}", 5), ("{twice}", 1)):
            before = f'{head}Console.print(f"{shown}"); }}\n\n'
            at += len(before.split("\n")[1].partition('f"')[0]) + 2
            self.reports(f"Program.btrc:2:{at}: error E0121: a function has no text: call it, as in `title()`", before=before, corpus="Gallery")
        self.lines(
            ["Function<i32()> Row(n = 1, call = Function<i32()>) null"],
            "Function<i32()> one = () => 1;",
            "Function<i32()>? none = null;",
            'Console.print(f"{shown(one)} {Row()} {none}");',
        )

    def test_it_can_go_into_memory_that_is_there(self):
        self.lines(
            ["0 Point(x = 103, y = 2)"],
            "Mouse mouse = Mouse();",
            "TextBuffer buffer = TextBuffer();",
            'Function<string(TextBuffer)> label = (into) => f"{mouse.at}";',
            "i64 before = 0;",
            'string text = "";',
            "for (i64 i = 0; i < 104; i += 1) {",
            "    if (i == 4) { before = Runtime.allocationCount(); }",
            "    mouse.at.x = f64(i);",
            "    text = buffer.write(label);",
            "}",
            'Console.print(f"{Runtime.allocationCount() - before} {text}");',
        )


if __name__ == "__main__":
    unittest.main()
