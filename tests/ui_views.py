"""The five kinds of items that `UI.items` shows in recycled cells, made and checked in one way for the tests of the UI library."""

VIEW_IMPORTS = """Core.Collections.Handle Core.Reactive.Outline Core.Reactive.Selection Core.Reactive.State Core.Reactive.StateList Core.Reactive.StateRing
    Geometry.Rect UI.Backends.DrawnUIBackend UI.ControlCatalog UI.Items.Item UI.Items.ItemLayout UI.ThemeCatalog UI.Tree.ControlHost UI.Tree.ViewTree
    UI.View.UI UI.View.View"""

VIEWS = """
/// An item. It can run something when nobody has it any more.
class Entry {
	public i64 number;
	public string text;
	public @ui Function<void()>? end = null;
	public Entry(i64 number, string text) {
		self.number = number;
		self.text = text;
	}
	~Entry() {
		@ui Function<void()>? call = self.end;
		if (call != null) {
			try { call(); } catch (IError error) {}
		}
	}
}
/// What runs once while a cell reads the text of an item.
class Inside {
	public i64 item = -1;
	public @ui Function<void()> call = () => {};
	public Inside() {}
	public string textOf(i64 item, string text) {
		if (item == self.item) {
			self.item = -1;
			@ui Function<void()> now = self.call;
			now();
		}
		return text;
	}
}
const i64 VIEW_KINDS = 5;
const i64 LOG_ROOM = 30;
/// A list, a strip, a grid with 5 columns, a tree or a log in a view of 200 by 100 points. With `n` items, item `i` has the
/// text "n i". A log only gets one more entry each time, and entry `i` has the text "log i".
class Shown {
	public ControlHost host;
	public i64 kind;
	public Inside inside = Inside();
	public State<IItems<Entry>> source;
	public Handle<View> view = Handle();
	State<i64> another = State(0);
	StateRing<Entry> log = StateRing<Entry>(LOG_ROOM);
	i64 logged = 0;
	StateList<Entry> nodes;
	Selection opened;
	public Outline<Entry> tree;
	public Shown(ControlHost host, i64 kind) {
		self.host = host;
		self.kind = kind;
		StateList<Entry> nodes = StateList<Entry>();
		Selection opened = Selection();
		// Every second node is the only child of the one before it.
		Outline<Entry> tree = nodes.outline((entry) => entry.number, (entry) => entry.number % 2 == 1 ? entry.number - 1 : -1, opened);
		self.nodes = nodes;
		self.opened = opened;
		self.tree = tree;
		IItems<Entry> first = nodes;
		if (kind == 3) { first = tree; }
		self.source = State<IItems<Entry>>(first);
	}
	i64 columns { get => self.kind == 2 ? 5 : 1; }
	f64 line { get => self.kind == 1 || self.kind == 2 ? 40.0 : 20.0; }
	f64 room { get => self.kind == 1 ? 200.0 : 100.0; }
	f64 scrolled { get => self.kind == 1 ? self.host.tree.viewportScrollXOf(self.view) : self.host.tree.viewportScrollYOf(self.view); }
	public i64 count { get => self.source.peek().length; }
	public void show() { self.host.syncFrame(200.0, 100.0); }
	/// Changes a state that nobody reads, and shows the next frame.
	public void showAgain() {
		self.another.value = 1;
		self.show();
	}
	/// Makes so many items, and returns the call that gives them to the view.
	public @ui Function<void()> prepare(i64 size) {
		if (self.kind == 4) {
			Entry next = Entry(self.logged, f"log {self.logged}");
			self.logged += 1;
			return () => {
				self.log.add(next);
				self.source.value = self.log;
			};
		}
		Vector<Entry> entries = Vector<Entry>(size);
		for (i64 index = 0; index < size; index += 1) { entries.push(Entry(index, f"{size} {index}")); }
		if (self.kind == 3) {
			return () => {
				self.nodes.setAll(entries);
				for (i64 index = 0; index < self.nodes.length; index += 1) { self.opened.add<Entry>(self.nodes.keyAt(index)); }
			};
		}
		StateList<Entry> list = StateList<Entry>(entries);
		return () => { self.source.value = list; };
	}
	public void set(i64 size) {
		@ui Function<void()> call = self.prepare(size);
		call();
		self.show();
	}
	/// Scrolls so that `item` is at the start of the view.
	public void scrollTo(i64 item) {
		f64 to = f64(item / self.columns) * self.line;
		self.host.tree.setViewportCamera(self.view, self.kind == 1 ? to : 0.0, self.kind == 1 ? 0.0 : to);
		self.host.dispatchScroll(self.view, 0.0, 0.0);
	}
	/// What is wrong with the view, or nothing. Each cell that can be seen has the text of the item that belongs there, no
	/// item is there twice, and with `isWhole` none is missing.
	public string wrong(bool isWhole = false) {
		ViewTree tree = self.host.tree;
		IItems<Entry> items = self.source.peek();
		i64 cells = tree.childCountOf(self.view);
		// A row of a list has its margin around a cell that is only a text. The strip and the grid have none.
		bool isText = self.kind == 0 || self.kind == 4;
		i64 nodes = 2 + cells * (self.kind == 3 ? 3 : isText ? 2 : 1);
		if (tree.nodeCount != nodes) { return f"{tree.nodeCount} nodes, not {nodes}"; }
		Set<i64> seen = Set<i64>();
		Handle<View> cell = tree.firstChildOf(self.view);
		while (!cell.isNone) {
			Rect? at = tree.isVisible(cell) ? self.host.layout.frame.rectOf(tree, cell) : null;
			if (at != null) {
				f64 along = (self.kind == 1 ? at.x : at.y) + self.scrolled;
				i64 item = i64(Math.round(along / self.line)) * self.columns + (self.kind == 2 ? i64(Math.round(at.x / 40.0)) : 0);
				string text = tree.textOf(self.kind == 3 ? tree.nextSiblingOf(tree.firstChildOf(cell)) : isText ? tree.firstChildOf(cell) : cell);
				if (item < 0 || item >= items.length) { return f"a cell for item {item} of {items.length}"; }
				if (text != items.get(item).text) { return f"item {item} of {items.length} shows {text}"; }
				if (!seen.add(item)) { return f"item {item} is there twice"; }
			}
			cell = tree.nextSiblingOf(cell);
		}
		if (!isWhole) { return ""; }
		i64 first = i64(self.scrolled / self.line) * self.columns;
		i64 end = Math.min(items.length, i64(Math.ceil((self.scrolled + self.room) / self.line)) * self.columns);
		for (i64 item = first; item < end; item += 1) {
			if (!seen.has(item)) { return f"item {item} can't be seen"; }
		}
		return end > first ? "" : "nothing can be seen";
	}
	/// What is wrong with a view that should show every item of its window.
	public string incomplete() { return self.wrong(true); }
}
/// Makes a view between `start` and `end`, which are for failures of the view alone.
Shown makeView(ControlHost host, Handle<View> root, i64 kind, Function<void()> start, Function<void()> end) {
	Shown shown = Shown(host, kind);
	Inside inside = shown.inside;
	State<IItems<Entry>> source = shown.source;
	Outline<Entry> tree = shown.tree;
	ItemLayout layout = ItemLayout.Rows(20.0);
	if (kind == 1) { layout = ItemLayout.Strip(40.0); }
	if (kind == 2) { layout = ItemLayout.Grid(40.0); }
	start();
	try {
		View view = UI.items<Entry>(source.value, (entry) => {
			View label = UI.label(inside.textOf(entry.index, entry.value.text));
			return kind == 3 ? UI.branch<Entry>(tree, entry, label) : label;
		}, layout, followsEnd = kind == 4);
		shown.view = view.mount(host, root);
	} finally {
		end();
	}
	return shown;
}
"""
