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
	ControlHost host = ControlHost(DrawnUIBackend(200, 100, ThemeMode.Dark), 64);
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
	for (i64 at = 0; at < shown.source.peek().length; at += 1) { shown.source.peek().get(at).end = null; } // one that stays has what is shown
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
	shown.inside.call = () => {}; // its function has what is shown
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
	@ui Function<void()> gone = () => { shown.host.destroySubtree(shown.view); };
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
	shown.inside.call = () => {}; // its function has what is shown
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


HEIGHTS = """import Library.UI.Virtual.VirtualIndex;

/// Whether `index` answers as the sums of `heights` do.
bool isRight(VirtualIndex index, Vector<f64> heights) {
	f64 top = 0.0;
	bool isRight = index.itemCount == heights.length;
	for (i64 i = 0; i < heights.length; i += 1) {
		isRight = isRight && index.heightOf(i) == heights[i] && index.offsetOf(i) == top;
		isRight = isRight && index.itemAtOffset(top) == i && index.itemAtOffset(top + heights[i] - 0.5) == i;
		top += heights[i];
	}
	return isRight && index.totalHeight == top && index.offsetOf(heights.length) == top;
}

void main() {
	for (i64 count = 1; count < 70; count += 1) {
		VirtualIndex index = VirtualIndex.variable(count, 8.0);
		Vector<f64> heights = [];
		for (i64 i = 0; i < count; i += 1) {
			heights.push(8.0);
		}
		bool whole = isRight(index, heights);
		for (i64 i = 0; i < count; i += 1) {
			heights[i] = f64(1 + i * 7 % 13);
			index.updateHeight(i, heights[i]);
			whole = whole && isRight(index, heights);
		}
		MemoryRange<f64> all = MemoryRange.allocate<f64>(count);
		for (i64 i = 0; i < count; i += 1) {
			all[i] = heights[i];
		}
		if (!whole || !isRight(VirtualIndex.fromHeights(all), heights)) { Console.print(f"{count} items: wrong"); }
	}
	VirtualIndex index = VirtualIndex.variable(1000, 32.0);
	Vector<f64> places = [6400.0, 0.0, 1000000.0];
	for place in places {
		var (first, end) = index.visibleRange(place, 160.0, 1);
		Console.print(f"{first} to {end}");
	}
}
"""


# A field, a tree and another field, with and without a selection in the tree, whose row 0 and row 2 can be opened.
TABS = """import Library.Core.Collections.Handle;
import Library.Core.Reactive.{Outline, Selection, State, StateList};
import Library.UI.ControlCatalog;
import Library.UI.Inspection;
import Library.UI.Items.ItemLayout;
import Library.UI.Tree.Session;
import Library.UI.View.UI;
import Library.UI.View.View;

string nameOf(ControlKind kind) {
	return kind == ControlKind.TextField ? "field" : kind == ControlKind.Viewport ? "tree" : kind == ControlKind.Disclosure ? "arrow" : "other";
}

void show(string name, Selection? selection) {
	StateList<i64> folders = StateList<i64>([0, 1, 2, 3]);
	Outline<i64> tree = folders.outline((folder) => folder, (folder) => folder == 1 ? 0 : folder == 3 ? 2 : -1, Selection());
	State<string> text = State("");
	UISession session = UISession.headless(200, 200, 120.0);
	try {
		View list = UI.items<i64>(tree, (folder) => UI.branch<i64>(tree, folder, UI.label(f"{folder.value}")), ItemLayout.Rows(20.0), selection).height(100.0);
		View first = UI.textField(text, "First");
		UI.window("Folders", 200, 200).body(UI.column([first, list, UI.textField(text, "Last")])).mount(session.host);
		session.sync();
		session.host.setFocus(first.handle);
		string told = "";
		for (i64 i = 0; i < 4; i += 1) {
			told = f"{told} {nameOf(session.tree.kindOf(session.host.focusNext()))}";
		}
		string back = "";
		for (i64 i = 0; i < 4; i += 1) {
			back = f"{back} {nameOf(session.tree.kindOf(session.host.focusPrev()))}";
		}
		Console.print(f"{name}:{told}, back{back}");
	} finally { session.close(); }
}

void main() {
	show("with a selection", Selection());
	show("without one", null);
}
"""


PLACES = """import Library.Core.Collections.Handle;
import Library.Core.Reactive.{Outline, Selection, StateList};
import Library.UI.Inspection;
import Library.UI.Items.{ItemLayout, ShownItem};
import Library.UI.Tree.Session;
import Library.UI.View.UI;
import Library.UI.View.View;

/// What a screen reader says of the visible rows of `list`.
string rowsOf(UISession session, View list) {
	string said = "";
	Handle<View> row = session.tree.firstChildOf(list.handle);
	while (session.tree.isValid(row)) {
		ShownItem? item = shownItemOf(session.host, row);
		if (item != null && session.tree.isVisible(row)) {
			string level = item.level == null ? "" : f" level {item.level}";
			string open = item.isOpen == null ? "" : item.isOpen == true ? " open" : " closed";
			said = f"{said}{said.isEmpty ? "" : ", "}{item.index + 1} of {item.count}{item.isSelected == true ? " selected" : ""}{level}{open}";
		}
		row = session.tree.nextSiblingOf(row);
	}
	return said;
}

void main() {
	StateList<i64> numbers = StateList<i64>();
	for (i64 i = 0; i < 100000; i += 1) { numbers.add(i); }
	Selection selection = Selection();
	// Folder 1 is in folder 0.
	StateList<i64> folders = StateList<i64>([0, 1, 2]);
	Outline<i64> tree = folders.outline((folder) => folder, (folder) => folder == 1 ? 0 : -1, Selection());
	UISession session = UISession.headless(200, 200, 120.0);
	try {
		View list = UI.items<i64>(numbers, (number) => UI.label(f"{number.value}"), ItemLayout.Rows(50.0), selection).height(100.0);
		View branches = UI.items<i64>(tree, (folder) => UI.branch<i64>(tree, folder, UI.label(f"{folder.value}")), ItemLayout.Rows(20.0)).height(100.0);
		UI.window("Lists", 200, 200).body(UI.column([list, branches], 0.0)).mount(session.host);
		session.sync();
		Console.print(rowsOf(session, list));
		selection.set<i64>(numbers.keyAt(1));
		numbers.removeItem(numbers.keyAt(99999));
		session.sync();
		Console.print(rowsOf(session, list));
		Console.print(rowsOf(session, branches));
		Handle<View> opener = openerOf(session.tree, session.tree.firstChildOf(branches.handle));
		string before = openerNameOf(session.tree, opener, "Open", "Close");
		tree.toggle(folders.keyAt(0));
		session.sync();
		Console.print(rowsOf(session, branches));
		Console.print(f"{before}, {openerNameOf(session.tree, opener, "Open", "Close")}, none in a list {openerOf(session.tree, session.tree.firstChildOf(list.handle)).isNone}");
		Console.print(shownItemOf(session.host, list.handle) == null);
		// The first cell shows other items after a scroll, and each has the key of its item. The first item has its own again later.
		Handle<View> cell = session.tree.firstChildOf(list.handle);
		u64 first = shownItemOf(session.host, cell).key || 0;
		Vector<f64> ways = [5000.0, -5000.0];
		for down in ways {
			session.dispatchEvent(UISyntheticEvent.Scroll(list.handle, 0.0, down));
			session.sync();
			i64 right = 0;
			i64 shown = 0;
			Handle<View> row = session.tree.firstChildOf(list.handle);
			while (session.tree.isValid(row)) {
				ShownItem? item = shownItemOf(session.host, row);
				if (item != null && session.tree.isVisible(row)) {
					shown += 1;
					right += item.key == numbers.keyAt(item.index).bits && (item.key == first) == (item.index == 0) ? 1 : 0;
				}
				row = session.tree.nextSiblingOf(row);
			}
			Console.print(f"{shown > 0} {right == shown}");
		}
	} finally {
		session.close();
	}
}
"""

MENU = """import Library.Commands.{Command, Commands};
import Library.Core.Collections.Handle;
import Library.Core.Reactive.{Selection, StateList};
import Library.UI.ControlCatalog;
import Library.UI.Items.ItemLayout;
import Library.UI.Theme;
import Library.UI.ThemeCatalog;
import Library.Geometry.Point;
import Library.Image.Color;
import Library.UI.Backends.UIBackend;
import Library.UI.Layout.{FormLook, TextMeasurer, ViewLook};
import Library.UI.Tree.{ControlHost, Session, ViewTree};
import Library.UI.View.UI;
import Library.UI.View.View;

/// Shows nothing, and keeps the function of each menu.
class Menus implements IUIBackend {
	public Vector<@ui Function<Vector<Command>(Point?)>> shown = [];
	public i64 updates = 0;
	public Menus() {}
	public UIBackendKind backendKind { get => UIBackendKind.Drawn; }
	public ITextMeasurer texts { get => DrawnTextMeasurer(); }
	public void attachSession(UISession? _session) {}
	@noThrow public void askForFrame() {}
	public void showWindow() {}
	public void closeWindow() {}
	public void createNativeNode(Handle<View> _handle, ControlKind _kind) {}
	public void destroyNativeNode(Handle<View> _handle) {}
	public void attachChild(Handle<View> _parent, Handle<View> _child) {}
	public void detachChild(Handle<View> _parent, Handle<View> _child) {}
	public void setMenu(Handle<View> _handle, @ui Function<Vector<Command>(Point?)>? shown, Commands _commands) {
		if (shown != null) { self.shown.push(shown); }
	}
	public void updateProps(ViewTree _tree, Handle<View> _handle, u64 _dirtyMask) { self.updates += 1; }
	public void beginBatchArrange() {}
	public void arrangeNode(Handle<View> _handle, f64 _x, f64 _y, f64 _width, f64 _height) {}
	public void endBatchArrange() {}
	public void shiftNode(Handle<View> _handle, f64 _x, f64 _y) {}
	public void setThemeMode(ThemeMode _mode) {}
	public Color colorOf(Ink ink) { return themeColor(ThemeMode.Dark, ink); }
	public FormLook formLook { get => desktopFormLook(); }
	public ViewLook viewLook { get => ViewLook(); }
	public bool reducesMotion { get => false; }
	public bool hasHighContrast { get => false; }
	public void useTheme(Theme? _theme) {}
	public void resizeSurface(f64 _width, f64 _height) {}
	public void setBackingScale(f64 _scale) {}
}

/// Says what is selected when a menu asks for its commands.
Vector<Command> asked(StateList<string> list, Selection selection, Command trash) {
	string names = "";
	for (i64 i = 0; i < list.length; i += 1) {
		if (selection.has<string>(list.keyAt(i))) { names = f"{names}{list.get(i)}"; }
	}
	Console.print(f"asked with '{names}'");
	return [trash];
}

void use(Menus menus) {
	ControlHost host = ControlHost(menus);
	Handle<View> root = host.createNode(ControlKind.Window, "root");
	host.root = root;
	Commands commands = Commands();
	host.commands = commands;
	StateList<string> list = StateList<string>(["a", "b", "c"]);
	Selection selection = Selection();
	Command trash = commands.action("item.trash", "Trash", () => { list.remove(selection); });
	UI.items<string>(list, (item) => UI.label(item.value).menu(asked(list, selection, trash)), ItemLayout.Rows(20.0), selection).mount(host, root);
	host.syncFrame(200.0, 100.0);
	host.syncFrame(200.0, 100.0);
	i64 before = menus.updates;
	Console.print(f"{menus.shown.length} menus, {menus.shown[1](null).length} command, drawn {menus.updates > before}");
	selection.setAll<string>([list.keyAt(0), list.keyAt(2)]);
	host.syncFrame(200.0, 100.0);
	menus.shown[2](null);
	menus.shown[1](null);
	host.tree.setEnabled(root, false);
	Console.print(f"disabled: {menus.shown[0](null).length}");
	host.tree.setEnabled(root, true);
	commands.execute("item.trash");
	host.syncFrame(200.0, 100.0);
	i64 left = 0;
	for each in menus.shown { left += each(null).length; }
	Console.print(f"{list.length} items, {left} menus");
	host.clearAllHandlers();
}

void main() {
	Menus menus = Menus();
	use(menus);
	i64 left = 0;
	for each in menus.shown { left += each(null).length; }
	Console.print(f"without a window: {left}");
}
"""

PIXELS = HEAD + """
import Library.Core.Math;
import Library.UI.Inspection;
import Library.Core.Reactive.StateList;
import Library.UI.Items.{Item, ItemLayout};
import Library.UI.Tree.Session;
import Library.UI.View.{UI, View};

/// All heights that the rows have while the list is scrolled, in pixels, and whether these are whole ones.
void show(string name, f64 scale, ItemLayout layout, f64 gap) {
	Vector<string> names = [];
	for (i64 i = 0; i < 100000; i += 1) { names.push(f"Song {i}"); }
	StateList<string> songs = StateList<string>(names);
	Vector<View> cells = [];
	Vector<i64> heights = [];
	bool isWhole = true;
	UISession session = UISession.headless(400, 600, 120.0, backingScale = scale);
	try {
		View list = UI.items<string>(songs, (song) => {
			View cell = UI.label(song.value);
			cells.push(cell);
			return cell;
		}, layout, gap = gap);
		UI.window("Songs", 400, 600).body(list).mount(session.host);
		session.sync();
		for (i64 i = 0; i < 40; i += 1) {
			for cell in cells {
				Rect at = session.host.layout.frame.rectOf(session.tree, cell.handle) || Rect();
				f64 pixels = at.height * scale;
				isWhole = isWhole && Math.abs(pixels - Math.round(pixels)) < 0.001;
				i64 height = i64(Math.round(pixels));
				// A cell that no row uses now has no place.
				if (height > 0 && !heights.contains(height)) { heights.push(height); }
			}
			session.dispatchEvent(UISyntheticEvent.Scroll(list.handle, 0.0, 777.7));
			session.sync();
		}
		Console.print(f"{name}, {scale}: {heights} {isWhole}");
	} finally { session.close(); }
}

void main() {
	Vector<f64> scales = [1.0, 1.25, 2.0, 2.625];
	for scale in scales {
		show("rows", scale, ItemLayout.Rows(44.0), 3.0);
		show("grid", scale, ItemLayout.Grid(90.0), 3.0);
	}
	show("less than a pixel", 1.0, ItemLayout.Rows(0.2), 0.0);
}
"""


class Items(test_stdlib_ui.UiProgram):
    def test_all_rows_are_equally_high_on_every_display(self):
        """A display whose pixels don't fit the points would give a cell another height with each row that it shows, and lay it out again."""
        self.assertEqual(self._run_ui_prog(PIXELS), [
            "rows, 1: [44] true", "grid, 1: [98] true", "rows, 1.25: [55] true", "grid, 1.25: [122] true", "rows, 2: [88] true", "grid, 2: [196] true",
            "rows, 2.625: [116] true", "grid, 2.625: [257] true", "less than a pixel, 1: [1] true"])

    def test_items_of_different_heights_are_found(self):
        self.assertEqual(self._run_ui_prog(HEIGHTS), ["199 to 206", "0 to 6", "998 to 1000"])

    def test_an_item_that_ends_gives_the_view_others(self):
        self.assertEqual(self._run_ui_prog(ENDS), ["760 checks, 0 wrong"])

    def test_items_that_change_while_they_are_shown(self):
        self.assertEqual(self._run_ui_prog(INSIDE), ["176 checks, 0 wrong"])

    def test_a_screen_reader_hears_which_row_it_is_of_how_many(self):
        self.assertEqual(self._run_ui_prog(PLACES), [
            "1 of 100000, 2 of 100000, 3 of 100000, 4 of 100000", "1 of 99999, 2 of 99999 selected, 3 of 99999, 4 of 99999",
            "1 of 2 level 0 closed, 2 of 2 level 0", "1 of 3 level 0 open, 3 of 3 level 0, 2 of 3 level 1",
            "Open 0, Close 0, none in a list true", "true",
            "true true", "true true"])

    def test_tab_enters_a_tree_with_a_selection_once(self):
        """The arrow keys open its rows, so Tab goes on to what comes after it. Without a selection only the arrow of a row opens it."""
        self.assertEqual(self._run_ui_prog(TABS), [
            "with a selection: tree field field tree, back field field tree field", "without one: arrow arrow field field, back field arrow arrow field"])

    def test_a_menu_selects_the_item_under_it_first(self):
        """An item that is selected already leaves the others selected too. A disabled view and one without an item have no menu."""
        self.assertEqual(self._run_ui_prog(MENU), [
            "asked with 'b'", "3 menus, 1 command, drawn true",
            "asked with 'ac'", "asked with 'b'", "disabled: 0",
            "asked with 'a'", "asked with 'c'", "2 items, 2 menus",
            "without a window: 0",
        ])


if __name__ == "__main__":
    unittest.main()
