"""`UI.items`: what its cells show when items, scrolls and errors come while it shows others.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_ui_items.py
"""

import unittest

import test_stdlib_ui
from ui_views import VIEW_IMPORTS, VIEWS

HEAD = "".join(f"import Library.{name};\n" for name in VIEW_IMPORTS.split()) + VIEWS + """
class Count {
	public static i64 runs = 0;
	public static i64 wrong = 0;
}
void check(string name, string wrong) {
	Count.runs += 1;
	if (!wrong.isEmpty) {
		Count.wrong += 1;
		if (Count.wrong < 20) { Console.print(f"{name}: {wrong}"); }
	}
}
Shown made(i64 kind) {
	ControlHost host = ControlHost(GpuSdfBackend(200, 100, ThemeMode.Dark), 64);
	return makeView(host, host.createNode(ControlKind.Window, "root"), kind, () => {}, () => {});
}
"""

ENDS = HEAD + """
/// Gives a view 60 items after 40. The item at `place` gives it 50 when it ends, and one of a log adds an entry.
void run(i64 kind, i64 place) {
	Shown shown = made(kind);
	for (i64 again = 0; again < (kind == 4 ? LOG_ROOM : 1); again += 1) { shown.set(40); }
	shown.source.peek().get(place).end = shown.prepare(50);
	shown.set(60);
	shown.show();
	string name = f"view {kind}, item {place}";
	check(name, shown.incomplete());
	bool hasRun = kind != 4 || place == 0;
	check(name, shown.count == (kind == 4 ? LOG_ROOM : 50) ? "" : f"{shown.count} items");
	check(name, !hasRun || kind != 4 || shown.source.peek().get(LOG_ROOM - 1).text == "log 30" ? "" : "the entry of the destructor isn't there");
	shown.set(70);
	check(f"{name}, then", shown.incomplete());
}
void main() {
	for (i64 kind = 0; kind < VIEW_KINDS; kind += 1) {
		for (i64 place = 0; place < (kind == 4 ? LOG_ROOM : 40); place += 1) { run(kind, place); }
	}
	Console.print(f"{Count.runs} checks, {Count.wrong} wrong");
}
"""

INSIDE = HEAD + """
/// Shows 60 items after 40. While the text of item 2 is read, that fails, or the items change, or all of them go.
void change(i64 kind, i64 what) {
	Shown shown = made(kind);
	shown.set(40);
	shown.inside.item = 2;
	shown.inside.call = () => { throw StateError("no text"); };
	if (what == 1) { shown.inside.call = shown.prepare(50); }
	if (what == 2) { shown.inside.call = () => { shown.prepare(0)(); }; }
	bool hasFailed = false;
	try { shown.set(60); } catch (StateError error) { hasFailed = true; }
	string name = f"view {kind} change {what}";
	check(name, hasFailed == (what == 0) ? "" : "no error");
	shown.showAgain();
	check(name, what == 2 ? shown.wrong() : shown.incomplete());
	i64 expected = what == 0 ? 60 : 50;
	check(name, shown.count == (what == 2 ? 0 : expected) ? "" : f"{shown.count} items");
	shown.set(70);
	check(f"{name}, then", shown.incomplete());
}
/// A view is scrolled to item 20. While the text of item 22 is read, `more` items come in at the top, and then it fails if
/// `throws` is true. What was seen stays in its place.
void insert(i64 kind, i64 more, bool throws) {
	Shown shown = made(kind);
	shown.set(200);
	shown.scrollTo(20);
	shown.show();
	StateList<Entry>? list = shown.source.peek() as StateList<Entry>?;
	if (list == null) { return; }
	list.changeItem(list.keyAt(22), (_entry) => Entry(22, "other"));
	shown.inside.item = 22;
	shown.inside.call = () => {
		for (i64 i = 0; i < more; i += 1) { list.insert(0, Entry(300 + i, f"more {i}")); }
		if (throws) { throw StateError("no text"); }
	};
	bool hasFailed = false;
	try { shown.show(); } catch (StateError error) { hasFailed = true; }
	string name = f"view {kind}, {more} more, throws {throws}";
	check(name, hasFailed == throws ? "" : "no error");
	shown.showAgain();
	check(name, shown.incomplete());
	check(name, i64(shown.scrolled / shown.line) == (20 + more) / shown.columns ? "" : f"scrolled by {shown.scrolled}");
	list.removeItem(list.keyAt(0));
	shown.show();
	check(f"{name}, one less", shown.incomplete());
}
/// Takes the view away while the text of item 2 is read, or when an item ends.
void leave(i64 kind, bool atEnd) {
	Shown shown = made(kind);
	shown.set(40);
	Function<void()> gone = () => { shown.host.destroySubtree(shown.view); };
	if (atEnd) {
		shown.source.peek().get(2).end = gone;
	} else {
		shown.inside.item = 2;
		shown.inside.call = gone;
	}
	string error = "";
	try { shown.set(60); } catch (IError thrown) { error = thrown.message(); }
	check(f"view {kind} goes, atEnd {atEnd}", shown.host.tree.nodeCount == 1 && error.isEmpty ? "" : f"{shown.host.tree.nodeCount} nodes, {error}");
	shown.show();
}
void main() {
	for (i64 kind = 0; kind < 4; kind += 1) {
		for (i64 what = 0; what < 3; what += 1) { change(kind, what); }
		for more in [i64(0), 1, 2, 3, 100] {
			for throws in [false, true] { insert(kind, more, throws); }
		}
		for atEnd in [false, true] { leave(kind, atEnd); }
	}
	Console.print(f"{Count.runs} checks, {Count.wrong} wrong");
}
"""


class Items(test_stdlib_ui.UiProgram):
    def test_an_item_that_ends_gives_the_view_others(self):
        self.assertEqual(self._run_ui_prog(ENDS), ["760 checks, 0 wrong"])

    def test_items_that_change_while_they_are_shown(self):
        self.assertEqual(self._run_ui_prog(INSIDE), ["176 checks, 0 wrong"])


if __name__ == "__main__":
    unittest.main()
