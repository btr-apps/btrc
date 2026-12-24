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
