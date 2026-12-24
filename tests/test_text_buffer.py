"""Tests for `TextBuffer`: an f-string that is written into memory that is there already, and `@isUnique`."""

from __future__ import annotations

import unittest

from test_language import Case

LABEL = """
import Library.Core.Text.TextBuffer;

class Counter { public i64 value = 1; public Counter() {} }

class Label {
    TextBuffer buffer = TextBuffer();
    Function<string(TextBuffer)> text;
    public string shown = "";
    public Label(@lazy Function<string(TextBuffer)> text) { self.text = text; }
    public string draw() {
        self.shown = self.buffer.write(self.text);
        return self.shown;
    }
}

i64 cost(Label label, Counter counter) {
    label.draw();
    label.draw();
    label.draw();
    i64 before = Runtime.allocationCount();
    for (i64 i = 0; i < 100; i += 1) {
        counter.value += 1;
        label.draw();
    }
    return Runtime.allocationCount() - before;
}

string checked(i64 value) {
    if (value == 3) { throw StateError("three"); }
    return "ok";
}
"""


class TextBuffers(Case):
    def lines(self, expected: list[str], *lines: str) -> None:
        self.prints(expected, "Counter counter = Counter();", *lines, before=LABEL, corpus="Gallery")

    def test_a_text_that_changes_allocates_nothing(self):
        self.lines(
            ["0 101 clips", "0 201", "0 fixed"],
            'Label clips = Label(f"{counter.value} clips");',
            'Console.print(f"{cost(clips, counter)} {clips.shown}");',
            'Label either = Label(counter.value > 999 ? "many" : f"{counter.value}");',
            'Console.print(f"{cost(either, counter)} {either.shown}");',
            'Label fixed = Label("fixed");',
            'Console.print(f"{cost(fixed, counter)} {fixed.shown}");',
        )

    def test_a_text_that_somebody_keeps_stays_as_it_was(self):
        self.lines(
            ["1, 2, 3, 4", "4"],
            'Label label = Label(f"{counter.value}");',
            "Vector<string> kept = [];",
            "for (i64 i = 1; i < 5; i += 1) {",
            "\tcounter.value = i;",
            "\tkept.push(label.draw());",
            "}",
            'Console.print(string.join(kept, ", "));',
            "Console.print(label.shown);",
        )

    def test_only_the_first_f_string_uses_the_memory(self):
        self.lines(
            ["a 1 b 1", "a 2 b 2", "a 3 b 3", "<3>[3]", "<4>[4]", "<5>[5]"],
            'Label inside = Label(f"a {f"{counter.value}"} b {counter.value}");',
            "for (i64 i = 1; i < 4; i += 1) { counter.value = i; Console.print(inside.draw()); }",
            'Label beside = Label(f"<{counter.value}>" + f"[{counter.value}]");',
            "for (i64 i = 3; i < 6; i += 1) { counter.value = i; Console.print(beside.draw()); }",
        )

    def test_a_lambda_in_the_text_has_its_own_f_strings(self):
        self.lines(
            ["<1><2> 1", "<1><2> 2", "<1><2> 3"],
            "Function<string(i64)> mark = (i64 value) => f\"<{value}>\";",
            'Label label = Label(f"{mark(1)}{((i64 value) => f"<{value}>")(2)} {counter.value}");',
            "for (i64 i = 1; i < 4; i += 1) { counter.value = i; Console.print(label.draw()); }",
        )

    def test_after_an_error_the_next_text_is_right(self):
        self.lines(
            ["1 ok 1", "2 ok 2", "three", "4 ok 4", "5 ok 5"],
            'Label label = Label(f"{counter.value} {checked(counter.value)} {counter.value}");',
            "for (i64 i = 1; i < 6; i += 1) {",
            "\tcounter.value = i;",
            "\ttry { Console.print(label.draw()); } catch (IError error) { Console.print(error.message()); }",
            "}",
        )

    def test_a_text_that_grows_gets_new_memory_and_an_empty_one_is_empty(self):
        self.lines(
            ["true", "0", "true"],
            'string piece = "0123456789";',
            'Label label = Label(f"{piece}{piece}{counter.value}");',
            "label.draw();",
            "for (i64 i = 0; i < 7; i += 1) { piece = piece + piece; label.draw(); }",
            "Console.print(label.shown == piece + piece + \"1\");",
            'Label empty = Label(f"{""}");',
            "empty.draw();",
            'Console.print(f"{empty.draw().length}");',
            'piece = "x";',
            'Console.print(label.draw() == "xx1");',
        )

    def test_the_buffer_can_be_named_and_written_to_directly(self):
        self.lines(
            ["7 bars", "take 1"],
            "Function<string(TextBuffer)> bars = (buffer) => f\"{counter.value} bars\";",
            "counter.value = 7;",
            "TextBuffer own = TextBuffer();",
            "Console.print(own.write(bars));",
            "counter.value = 1;",
            'Console.print(own.write(f"take {counter.value}"));',
        )

    def test_only_a_package_with_native_code_asks_whether_an_object_is_unique(self):
        self.reports("Program.btrc:3:19: error E0123: only a package with `native = true` can use '@isUnique'",
                     'string text = "a";', 'Console.print(f"{@isUnique(text)}");', before="", corpus="Gallery")


if __name__ == "__main__":
    unittest.main()
