"""Tests for `@weak(x)` in a lambda, which takes a variable's object without keeping it alive, and for the error of a
lambda that keeps the object alive which stores it."""

from __future__ import annotations

import unittest

from test_weak import WeakCase

BUTTON = """
class Button {
	public Function<void()>? onClick = null;
	public Button() {}
	public void click() {
		Function<void()>? run = self.onClick;
		if (run != null) { run(); }
	}
	~Button() { Console.print("button ends"); }
}

class View {
	public i64 clicks = 0;
	public Button button = Button();
	public View() {}
	public void count() { self.clicks += 1; Console.print(self.clicks); }
	~View() { Console.print("view ends"); }
"""


class WeakCaptures(WeakCase):
    def test_a_lambda_that_an_object_stores_reads_the_object_and_doesnt_keep_it(self):
        self.prints(["1", "view ends", "gone", "button ends"],
                    "Button? kept = null;", "{", "\tView view = View();", "\tview.listen();", "\tkept = view.button;",
                    "\tkept.click();", "}", "kept?.click();", before=BUTTON + """
	public void listen() {
		self.button.onClick = () => {
			View? me = @weak(self);
			if (me == null) { Console.print("gone"); return; }
			me.count();
		};
	}
}
""")

    def test_a_weak_read_in_an_expression_lambda_and_of_other_variables(self):
        self.prints(["1", "2", "0", "3", "view ends", "button ends", "none"],
                    "Function<i64()> read = () => 0;", "{", "\tView view = View();", "\tView? maybe = view;",
                    "\tview.button.onClick = () => @weak(view)?.count();", "\tview.button.click();",
                    "\tview.button.onClick = () => @weak(maybe)?.count();", "\tview.button.click();",
                    "\tConsole.print(read());",
                    "\tread = () => @weak(view).clicks || -1;", "\tview.count();", "}",
                    'if (read() == -1) { Console.print("none"); }', before=BUTTON + "}\n")

    def test_lambdas_in_lambdas(self):
        # The outer lambda has no reference of its own to `self` in the first, and one in the second.
        self.prints(["1", "view ends", "button ends", "inner ends with", "-1", "1", "2", "view ends", "button ends", "-1"],
                    "Vector<Function<i64()>> made = [];",
                    "{", "\tView view = View();", "\tFunction<Function<i64()>()> outer = view.weakOuter();",
                    "\tmade.push(outer());", "\tConsole.print(made[0]());", "}", 'Console.print("inner ends with");',
                    "Console.print(made[0]());",
                    "{", "\tFunction<Function<i64()>()> keeps = View().strongOuter();", "\tmade.push(keeps());",
                    "\tConsole.print(made[1]());", "\tConsole.print(made[1]());", "}", "Console.print(made[1]());",
                    before=BUTTON + """
	public i64 more() { self.clicks += 1; return self.clicks; }
	public Function<Function<i64()>()> weakOuter() {
		return () => {
			Function<i64()> inner = () => @weak(self)?.more() || -1;
			return inner;
		};
	}
	public Function<Function<i64()>()> strongOuter() {
		return () => {
			i64 before = self.clicks;
			return () => @weak(self)?.more() || -1 - before;
		};
	}
}
""")

    def test_an_object_that_ends_while_the_lambda_runs(self):
        # `me` keeps the view until the lambda has returned, although the lambda drops the last other reference to it.
        self.prints(["1", "still 1", "view ends", "button ends", "after", "button ends"],
                    "Vector<View> views = [View()];", "Button button = Button();",
                    "button.onClick = views[0].dropper(views);", "button.click();", "button.click();",
                    'Console.print("after");', before=BUTTON + """
	public Function<void()> dropper(Vector<View> views) {
		return () => {
			View? me = @weak(self);
			if (me == null) { return; }
			me.count();
			views.clear();
			Console.print(f"still {me.clicks}");
		};
	}
}
""")

    def test_what_isnt_a_weak_capture(self):
        name = "'x'"
        for code, why, *lines in (
                ("E0140", "'@weak' only goes on a field, on a local variable, or in a lambda", "View x = View();", "@weak(x)?.count();"),
                ("E0140", f"{name} is the lambda's own", "Function<void()> f = () => { View x = View(); @weak(x)?.count(); };"),
                ("E0140", f"this lambda also uses {name} without '@weak'", "View x = View();",
                 "Function<void()> f = () => { @weak(x)?.count(); x.count(); };"),
                ("E0140", f"this lambda also uses {name} without '@weak'", "View x = View();",
                 "Function<void()> f = () => { @weak(x)?.count(); Function<void()> g = () => x.count(); g(); };"),
                ("E0140", f"{name} is assigned again somewhere", "View x = View();", "x = View();",
                 "Function<void()> f = () => @weak(x)?.count();"),
                ("E0140", "requires an optional object type", "i64 x = 1;", "Function<i64()> f = () => @weak(x) || 1;")):
            with self.subTest(lines=lines):
                self.reports_code(code, *lines, before=BUTTON + "}\n", contains=why)


SELF = "'self' keeps this lambda, which keeps 'self', so neither ever ends: use '@weak(self)' in a lambda"


class KeptLambdas(WeakCase):
    """A lambda that is kept by an object that it keeps is an error where one function shows it."""

    def member(self, *lines: str) -> str:
        code = "\n".join(f"\t\t{line}" for line in lines)
        return BUTTON + f"\tpublic Button? extra = null;\n\tpublic void more() {{\n{code}\n\t}}\n}}\n"

    def test_an_object_that_keeps_the_lambda_that_keeps_it(self):
        for lines in (["self.button.onClick = () => self.count();"],
                      ["Button button = self.button;", "button.onClick = () => self.count();"],
                      ["View me = self;", "me.button.onClick = () => self.count();"],
                      ["Function<void()> f = () => self.count();", "self.button.onClick = f;"],
                      ["Button made = Button();", "made.onClick = () => self.count();", "self.extra = made;"],
                      ["Button made = Button();", "self.extra = made;", "made.onClick = () => { self.count(); };"],
                      ["if (self.clicks > 0) { self.button.onClick = () => { if (true) { self.count(); } }; }"],
                      ["self.button.onClick = () => { Function<void()> g = () => self.count(); g(); };"],
                      ["Function<void()> f = () => { self.button.onClick = () => self.count(); };", "f();"]):
            with self.subTest(lines=lines):
                self.reports_code("E0140", "View().more();", before=self.member(*lines), contains=SELF)

    def test_other_variables_and_methods(self):
        self.reports_code("E0140", "Button button = Button();", "button.onClick = () => button.click();",
                          before=BUTTON + "}\n", contains="use '@weak(button)' in a lambda")
        self.reports_code("E0140", "View view = View();", "Button button = view.button;",
                          "button.onClick = () => view.count();", before=BUTTON + "}\n", contains="use '@weak(view)' in a")
        self.reports_code("E0140", "View().more();", before=self.member("self.button.onClick = self.count;"),
                          contains="'self' keeps this method, which keeps 'self', so neither ever ends")

    def test_what_builds(self):
        # A lambda that nothing keeps, one that an object keeps that it doesn't name, one that a variable has only for a
        # while, one that is kept through a weak field, and one that a call is given, whatever the call does with it.
        self.prints(["1", "2", "3", "4", "button ends", "4", "view ends", "button ends"],
                    "{", "\tView view = View();", "\tview.more(Button());", "\tConsole.print(view.clicks);", "}",
                    before="""class Watcher {
	@weak public View? view = null;
}
""" + BUTTON + """	public Watcher watcher = Watcher();
	void run(Function<void()> f) { f(); }
	public void more(Button other) {
		Function<void()> once = () => self.count();
		once();
		other.onClick = () => self.count();
		other.click();
		other.onClick = null;
		self.run(() => self.count());
		self.watcher.view = self;
		self.button.onClick = () => Console.print("not this one");
		Button now = self.button;
		now = other;
		now.onClick = () => self.count();
		now.click();
		now.onClick = null;
	}
}
""")
