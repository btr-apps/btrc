"""Tests for `@lazy` parameters: an argument that the function reads whenever it calls the parameter."""

from __future__ import annotations

import unittest

from test_language import Case

PHOTO = "Photo photo = Photo();"
LABEL = """
class Label {
    Function<string()> text;
    public Label(@lazy Function<string()> text) { self.text = text; }
    public void draw() { Console.print(self.text()); }
    public void set(@lazy Function<string()> text) { self.text = text; }
    public static Label of(@lazy Function<string()> text, i64 size = 3) { return Label(text); }
}
class Photo { public string name = "Lake"; public string? place = null; public Photo() {} }
class Counter {
    public i64 count = 0;
    public Counter() {}
    public i64 next() {
        self.count += 1;
        return self.count;
    }
}
string title() { return "Photos"; }
i64 number() { return 4; }
i64 twice(@lazy Function<i64()> read) { return read() + read(); }
f64 half(@lazy Function<f64()> read) { return read() / 2.0; }
T first<T>(@lazy Function<T()> read) { return read(); }
string maybe(@lazy Function<string()>? hint = null) { return hint == null ? "none" : hint(); }
"""

SHOWN = """
interface IShown<T> { T get(); }
class Shown<T> implements IShown<T> {
    private const T only;
    public Shown(T only) { self.only = only; }
    public T get() { return self.only; }
}
class Box<T> { public const T value; public Box(T value) { self.value = value; } }
void show<T>(@lazy Function<IShown<T>()> items, Function<string(Box<T>)> cell) { Console.print(cell(Box<T>(items().get()))); }
"""


class LazyParameters(Case):
    def workspace(self, corpus: str = "Gallery"):
        """A package that has the prelude, which text needs."""
        return super().workspace("Gallery")

    def test_an_argument_is_read_at_each_call(self):
        self.prints(
            ["Hill", "Hill!", "Hill", "3 2"],
            "Photo photo = Photo();",
            "Label name = Label(photo.name);",
            'Label both = Label(f"{photo.name}!");',
            "Label written = Label(() => photo.name);",
            'photo.name = "Hill";',
            "name.draw();",
            "both.draw();",
            "written.draw();",
            "Counter counter = Counter();",
            "i64 sum = twice(counter.next());",
            'Console.print(f"{sum} {counter.count}");',
            before=LABEL,
        )

    def test_a_function_and_a_missing_value_pass_as_they_are(self):
        self.prints(
            ["Photos", "none", "none", "Lake"],
            "Label(title).draw();",
            "Console.print(maybe());",
            "Console.print(maybe(null));",
            "Console.print(maybe(hint = Photo().name));",
            before=LABEL,
        )

    def test_a_default_value_is_read_at_each_call(self):
        self.prints(
            ["false true", "Lake Hill", "1 2", "none"],
            'Console.print(f"{on()} {on(true)}");',
            'Console.print(f"{named()} {named("Hill")}");',
            'Console.print(f"{count()} {count()}");',
            "Console.print(hinted());",
            before=LABEL + """
bool on(@lazy Function<bool()> isOn = false) { return isOn(); }
string named(@lazy Function<string()> name = Photo().name) { return name(); }
class Calls { public static i64 made = 0; public static i64 next() { Calls.made += 1; return Calls.made; } }
i64 count(@lazy Function<i64()> read = Calls.next()) { return read(); }
string hinted(@lazy Function<string()>? hint = "none") { return hint == null ? "null" : hint(); }
""",
        )

    def test_the_result_says_which_type_a_number_has(self):
        self.prints(
            ["1.5", "7", "Lake"],
            'Console.print(f"{half(3)}");',
            "i64 seven = first(7);",
            'Console.print(f"{seven}");',
            "Console.print(first(Photo().name));",
            before=LABEL,
        )

    def test_named_arguments_optional_calls_and_interfaces(self):
        self.prints(
            ["Hill", "Hill", "Hill"],
            "Photo photo = Photo();",
            "Label label = Label.of(size = 4, text = photo.name);",
            "Label? some = Label(title);",
            "some?.set(photo.name);",
            "IShown shown = Shown();",
            'photo.name = "Hill";',
            "label.draw();",
            "some?.draw();",
            "Console.print(shown.shown(photo.name));",
            before=LABEL + """
interface IShown { string shown(@lazy Function<string()> text); }
class Shown implements IShown {
    public Shown() {}
    public string shown(@lazy Function<string()> text) { return text(); }
}
""",
        )

    def test_an_argument_sees_a_later_value_of_a_variable_and_what_a_test_found(self):
        self.prints(
            ["b", "Lake"],
            'string word = "a";',
            "Label later = Label(word);",
            'word = "b";',
            "later.draw();",
            "Photo? photo = Photo();",
            "if (photo != null) { Label(photo.name).draw(); }",
            before=LABEL,
        )

    def test_weak_in_an_argument_lets_the_object_go(self):
        self.prints(
            ["Panel 2", "gone"],
            "{",
            "    Panel panel = Panel();",
            "    panel.build();",
            "    panel.draw();",
            "}",
            before=LABEL + """
class Panel {
    string title = "Panel";
    Label? label = null;
    public Panel() {}
    public void build() { self.label = Label(@weak(self).title || "none"); }
    public void draw() {
        self.title = "Panel 2";
        self.label?.draw();
    }
    ~Panel() { Console.print("gone"); }
}
""",
        )

    def error(self, line: str, argument: str, expected: str, before: str = LABEL) -> None:
        """Checks the one error of a `main` with this line after a photo's, and that it is at the argument, or at the
        dot before the member that an argument like `photo.place` reads."""
        result = self.program((PHOTO, line), before, "Hello", {}).build()
        self.assertIsNone(result.executable)
        self.assertEqual(len(result.diagnostics), 1, result.diagnostics)
        place, _, message = result.diagnostics[0].partition(": error ")
        self.assertIn(expected, message)
        self.assertEqual(int(place.rpartition(":")[2]), line.index(argument) + max(0, argument.find(".")) + 2, place)

    def test_an_error_is_at_the_argument(self):
        for argument, expected in (
            ("4", "expected string, found a number"),
            ("number()", "expected string, found i64"),
            ("photo.place", "expected string, found string?"),
            ("null", "expected string, found an optional"),
            ("number", "expected Function<string()>, found Function<i64()>"),
            ('(i64 n) => "a"', "expected Function<string()>, found a closure"),
        ):
            with self.subTest(argument=argument):
                self.error(f"Label({argument}).draw();", argument, expected)

    def test_a_result_gives_a_type_parameter_its_type_as_what_the_parameter_expects(self):
        """A `Shown<i64>` is an `IShown<i64>`, so T is an i64 before the closure that takes a `Box<T>` is looked at."""
        self.prints(
            ["7", "8", "9", "x!", "early!", "9", "5", "10"],
            'show(Shown<i64>(7), (each) => f"{each.value}");',
            'show(() => Shown<i64>(7), (each) => f"{each.value + 1}");',
            'show(() => { return Shown<i64>(8); }, (each) => f"{each.value + 1}");',
            'show(Named("x"), (each) => each.value + "!");',
            'show(() => { if (4 > number()) { return Shown<string>("late"); } return Named("early"); }, (each) => each.value + "!");',
            'showLast((each) => f"{each.value + 2}", Shown<i64>(7));',
            'i64 four = 4;',
            'some(() => four, (each) => f"{each + 1}");',
            'Console.print(Lines(Shown<i64>(5), (each) => f"{each.value * 2}").text);',
            before=LABEL + SHOWN + """
class Named extends Shown<string> { public Named(string name) { super(name); } }
void showLast<T>(Function<string(Box<T>)> cell, @lazy Function<IShown<T>()> items) { show(items, cell); }
void some<T>(Function<T?()> make, Function<string(T)> cell) {
    T? made = make();
    if (made != null) { Console.print(cell(made)); }
}
class Lines<T> {
    public const string text;
    public Lines(@lazy Function<IShown<T>()> items, Function<string(Box<T>)> cell) { self.text = cell(Box<T>(items().get())); }
}
""",
        )
        self.error('show(Box<i64>(7), (each) => f"{each.value}");', "Box<i64>(7)", "expected IShown<T>, found Box<i64>",
                   LABEL + SHOWN)

    def test_what_an_argument_does_counts_against_the_type(self):
        self.error("i64 n = quiet(risky());", "risky", "forbids 'throws'", LABEL + """
i64 risky() { throw StateError("no"); }
i64 quiet(@lazy @noThrow Function<i64()> read) { return read(); }
""")

    def test_only_a_function_that_reads_a_value_can_be_lazy(self):
        for type in ("i64", "Function<void()>", "Function<void(i64)>"):
            with self.subTest(type=type):
                result = self.program((), f"void take(@lazy {type} value) {{}}", "Hello", {}).build()
                self.assertEqual(len(result.diagnostics), 1, result.diagnostics)
                self.assertIn("error E0122: '@lazy' is for a parameter that is a function with a result",
                              result.diagnostics[0])

    def test_what_the_function_is_given_has_no_name_in_the_argument(self):
        self.prints(
            ["4 4", "7"],
            'Console.print(both(f"{number()}"));',
            'Console.print(both((n) => f"{n + 5}", ""));',
            before=LABEL + """
string both(@lazy Function<string(i64)> read, string between = " ") {
    return between == "" ? read(2) : read(1) + between + read(2);
}
""",
        )


if __name__ == "__main__":
    unittest.main()
