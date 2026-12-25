"""Tests for `@weak(x)` in a lambda, which takes a variable's object without keeping it alive, and for the error of a
lambda that keeps the object for good which stores it."""

from __future__ import annotations

import unittest

from test_weak import WeakCase

BUTTON_CLASS = """
class Button {
	public Function<void()>? onClick = null;
	public Button() {}
	public void click() {
		Function<void()>? run = self.onClick;
		if (run != null) { run(); }
	}
	~Button() { Console.print("button ends"); }
}
"""
BUTTON = BUTTON_CLASS + """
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
        self.prints(["1", "view ends", "button ends", "inner ends with", "-1", "1", "2", "view ends", "button ends",
                     "-1"],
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
        view, twice = "View x = View();", "'@weak' does nothing here, since this lambda has 'x' without it too"
        lambda_with = "Function<void()> f = () => {{ {} }};".format
        for code, why, *lines in (
                ("E0140", "'@weak' only goes on a field, on a local variable, or in a lambda", view, "@weak(x)?.count();"),
                ("E0140", twice, lambda_with(f"{view} @weak(x)?.count();")),
                ("E0140", twice, view, lambda_with("@weak(x)?.count(); x.count();")),
                ("E0140", twice, view, lambda_with("@weak(x)?.count(); Function<void()> g = () => x.count(); g();")),
                ("E0140", "'x' is assigned again somewhere: copy the object that you mean into a variable first", view,
                 "x = View();", lambda_with("@weak(x)?.count();")),
                ("E0140", "'@weak' requires an object type, found i64", "i64 x = 1;",
                 "Function<i64()> f = () => @weak(x) || 1;"),
                ("E0121", "'@weak' takes a variable: copy the object into one before the lambda", view,
                 lambda_with("@weak(x.button)?.click();")),
                ("E0121", "'@weak' takes a variable", lambda_with("@weak(View())?.count();")),
                ("E0121", "read a field with `.`", view, "Function<i64()> f = () => @weak(x)?.clicks || 0;")):
            with self.subTest(lines=lines):
                self.reports_code(code, *lines, before=BUTTON + "}\n", contains=why)


INTERFACE = """
interface IShape { i64 area(); }
struct Square implements IShape {
	public i64 side;
	public i64 area() { return self.side * self.side; }
	public i64 inside() { IShape me = self; Function<i64()> f = () => @weak(me)?.area() || -1; return f(); }
}
"""
ENDS = """
class Last {
	public i64 way = 0;
	public Last(i64 way) { self.way = way; }
	~Last() {
		try {
			if (self.way == 0) { Last? same = self; Console.print(same != null); }
			else if (self.way == 1) { Vector<Last> both = [self, self]; Console.print(both.length); }
			else if (self.way == 2) { @weak Last? weak = self; Last? same = weak; Console.print(same != null); }
			else if (self.way == 3) { Function<i64()> f = () => self.way; Console.print(f()); }
			else { Function<i64()> f = () => @weak(self).way || -1; Console.print(f()); }
		} catch (IError e) {}
	}
}
void end(i64 way) { Last last = Last(way); Last same = last; }
"""
FILE = """
class File {
	public bool open = true;
	public File() {}
	@closes public void close() { Console.print(self.open); self.open = false; }
	public i64 size() { return 5; }
}
class Holder { public File? file = null; @weak public File? seen = null; public Holder() {} }
"""


class WeakObjects(WeakCase):
    def test_boxing_a_local_gives_the_interface_an_object_of_its_own(self):
        self.prints(["7"], "NumberValue n = NumberValue(7);", "IValue value = n;",
                    "@weak IValue? seen = value;", "Console.print(seen?.read() || -1);", before="""
interface IValue { i64 read(); }
struct NumberValue implements IValue {
	public i64 number;
	public i64 read() { return self.number; }
}
""")

    def test_a_struct_behind_an_interface(self):
        self.prints(["4", "9"], "IShape shape = Square(2);", "Function<i64()> f = () => @weak(shape)?.area() || -1;",
                    "Console.print(f());", "Console.print(Square(3).inside());", before=INTERFACE)

    def test_a_destructor_that_makes_references_to_its_object(self):
        # None of them keeps the object, and each is empty afterwards.
        self.prints(["true", "2", "true", "3", "4", "true", "2", "true", "3", "4"],
                    "for (i64 round = 0; round < 2; round += 1) {",
                    "\tfor (i64 way = 0; way < 5; way += 1) { end(way); }", "}", before=ENDS)

    def test_an_object_that_must_be_closed(self):
        for code, error in (
                ("Function<void()> f = () => @weak(file)?.close(); f(); file.close();",
                 "'file' must be closed here, not captured while open"),
                ("@weak File? weak = file; weak?.close(); file.close();", "only the code that has to close this object can"),
                ("@weak File? weak = file; File? same = weak; if (same != null) { same.close(); } file.close();",
                 "only the code that has to close this object can"),
                ("file.close(); @weak File? weak = file;", "'file' was already closed"),
                ("@weak File? weak = file; Console.print(weak?.size() || 0);", "'file' may not be closed")):
            with self.subTest(code=code):
                self.reports_code("E0141", "File file = File();", code, before=FILE, contains=error)
        self.prints(["5", "5", "true"], "File file = File();", "try {", "\t@weak File? weak = file;",
                    "\tConsole.print(weak?.size() || 0);", "\tFile? same = weak;",
                    "\tif (same != null) { Console.print(same.size()); }", "} finally { file.close(); }", before=FILE)
        self.reports_code("E0141", "Holder holder = Holder();", "File file = File();", "holder.seen = file;",
                          before=FILE, contains="'file' must be closed")
        self.prints(["5", "5", "true"], "Holder holder = Holder();", "File file = File();", "holder.file = file;",
                    "holder.seen = holder.file;", "@weak File? weak = holder.file;", "Console.print(weak?.size() || 0);",
                    "File? mine = holder.file;", "Function<i64()> f = () => @weak(mine)?.size() || 0;",
                    "Console.print(f());", "holder.seen?.close();", before=FILE)


KEEPS = ("this function keeps '{0}' for good, because nothing clears '{1}': use '@weak({0})' in a lambda, or clear it "
         "when the work is done").format


class KeptLambdas(WeakCase):
    """A lambda that is kept for good by an object that it keeps is an error where one assignment shows it."""

    def view(self, *lines: str, members: str = "") -> str:
        code = "\n".join(f"\t\t{line}" for line in lines)
        return (BUTTON + f"\tpublic Button? extra = null;\n\tpublic Function<void()>? own = null;\n{members}\n"
                f"\tpublic void more() {{\n{code}\n\t}}\n}}\n")

    def test_an_object_that_keeps_the_lambda_that_keeps_it(self):
        for lines in (["self.button.onClick = () => self.count();"],
                      ["Button button = self.button;", "button.onClick = () => self.count();"],
                      ["View me = self;", "me.button.onClick = () => self.count();"],
                      ["Function<void()> f = () => self.count();", "self.button.onClick = f;"],
                      ["if (self.clicks > 0) { self.button.onClick = () => { if (true) { self.count(); } }; }"],
                      ["self.button.onClick = () => { Function<void()> g = () => self.count(); g(); };"],
                      ["Function<void()> f = () => { self.button.onClick = () => self.count(); };", "f();"],
                      ["self.button.onClick = self.count;"],
                      ["self.own = () => self.count();", "self.button.onClick = () => self.count();"]):
            with self.subTest(lines=lines):
                self.reports_code("E0140", "View().more();", before=self.view(*lines), contains=KEEPS("self", "onClick"))

    def test_other_variables(self):
        self.reports_code("E0140", "Button button = Button();", "button.onClick = () => button.click();",
                          before=BUTTON + "}\n", contains=KEEPS("button", "onClick"))
        self.reports_code("E0140", "View view = View();", "Button button = view.button;",
                          "button.onClick = () => view.count();", before=BUTTON + "}\n",
                          contains=KEEPS("view", "onClick"))

    def test_a_field_that_something_clears(self):
        # Each view ends: the lambda, the function or another method lets go of the lambda or of the button that has it.
        for lines, members in (
                (["self.button.onClick = () => { self.count(); self.button.onClick = null; };",
                  "self.button.click();"], ""),
                (["try { self.button.onClick = () => self.count(); self.button.click(); }",
                  "finally { self.button.onClick = null; }"], ""),
                (["self.button.onClick = () => self.count();", "self.button.click();", "self.button = Button();"], ""),
                (["self.button.onClick = () => self.count();", "self.button.click();", "self.close();"],
                 "\tvoid close() { self.button.onClick = null; }"),
                (["Button made = Button();", "if (self.clicks == 0) { self.extra = made; }",
                  "else { made.onClick = () => self.count(); }", "self.count();"], "")):
            with self.subTest(lines=lines):
                workspace = self.program(("View().more();",), self.view(*lines, members=members), "Gallery", {})
                result = workspace.build()
                self.assertEqual(result.diagnostics, [])
                self.assertEqual([each for each in workspace.output(result) if each != "button ends"], ["1", "view ends"])

    def test_the_file_of_the_class_that_has_the_field(self):
        # A request that drops its callback at its end keeps a download until then, which is right without @weak.
        request = """public class Request {
	public Function<void(i64)>? onDone = null;
	public Request() {}
	public void finish(i64 n) {
		Function<void(i64)>? done = self.onDone;
%s		if (done != null) { done(n); }
	}
	~Request() { Console.print("request ends"); }
}
"""
        download = """
class Download {
	public Request request = Request();
	public Download() {}
	public Request start() { self.request.onDone = (i64 n) => self.finished(n); return self.request; }
	void finished(i64 n) { Console.print(f"finished {n}"); }
	~Download() { Console.print("download ends"); }
}
"""
        lines = "Request request = Download().start();", "request.finish(7);"
        self.prints(["finished 7", "download ends", "request ends"], *lines,
                    before="import Gallery.Requests;\n" + download, Requests=request % "\t\tself.onDone = null;\n")
        self.reports_code("E0140", *lines, before="import Gallery.Requests;\n" + download, Requests=request % "",
                          contains=KEEPS("self", "onDone"))
        # A third file can end the cycle too. One that gives the field another lambda says nothing about this object.
        lines = "View view = View();", "view.more();", "Done.end(view.button);"
        view = "import Gallery.Buttons;\nimport Gallery.Done;\n" + self.view(
            "self.button.onClick = () => self.count();", "self.count();").replace(BUTTON_CLASS, "")
        files = {"Buttons": f"public {BUTTON_CLASS.strip()}\n",
                 "Done": "import Gallery.Buttons;\npublic class Done { public static void end(Button button) "
                         "{ button.onClick = null; } }\n"}
        self.prints(["1", "view ends", "button ends"], *lines, before=view, **files)
        files["Done"] = files["Done"].replace("null", "() => {}")
        self.reports_code("E0140", *lines, before=view, contains=KEEPS("self", "onClick"), **files)

    def test_what_builds(self):
        # A lambda that nothing keeps, one that an object keeps that it doesn't name, one that a variable has only for a
        # while, one that is kept through a weak field, one that a call is given, whatever the call does with it, and one
        # that takes two assignments to keep the view: clearing `extra` ends that button, and then the view can end.
        self.prints(["1", "2", "3", "4", "button ends", "4", "button ends", "view ends", "button ends"],
                    "{", "\tView view = View();", "\tview.more(Button());", "\tConsole.print(view.clicks);",
                    "\tview.extra = null;", "}", before="""class Watcher {
	@weak public View? view = null;
}
""" + BUTTON + """	public Watcher watcher = Watcher();
	public Button? extra = null;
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
		Button made = Button();
		made.onClick = () => self.count();
		self.extra = made;
	}
}
""")


if __name__ == "__main__":
    unittest.main()
