"""The five views that show items in recycled rows, made and checked in one way for the tests of the UI library."""

VIEW_IMPORTS = """Core.Collections.Handle Core.Reactive.State UI.Backends.GpuSdfBackend UI.ControlCatalog UI.ThemeCatalog
    UI.Tree.ControlHost UI.Tree.ElementPool UI.View.View UI.Virtual.Viewport UI.Widgets.GridView UI.Widgets.ListView UI.Widgets.LogView UI.Widgets.StripView UI.Widgets.TreeView"""

VIEWS = """
/// What runs once while the text of an item is made, in the views that take a function for it.
class Inside {
	public i64 item = -1;
	public Function<void()> call = () => {};
	public Inside() {}
	public string textOf(i64 item, string text) {
		if (item == self.item) {
			self.item = -1;
			Function<void()> now = self.call;
			now();
		}
		return text;
	}
}
const i64 VIEW_KINDS = 5;
/// One of the views, as a test sees it. With `n` items, item `i` has the text "n i". The log only gets one more entry each
/// time, and entry `i` has the text "log i".
class Shown {
	public ControlHost host;
	public i64 kind;
	public Inside inside;
	public Viewport view;
	public i64 textPart;
	public i64 rowNodes;
	public i64 otherNodes;
	public i64 columns;
	public Function<i64()> count;
	/// Makes what the view needs for so many items, and returns the call that gives them to it.
	public Function<Function<void()>(i64)> prepare;
	public Shown(ControlHost host, i64 kind, Inside inside, Viewport view, i64 textPart, i64 rowNodes, i64 otherNodes, i64 columns, Function<i64()> count, Function<Function<void()>(i64)> prepare) {
		self.host = host;
		self.kind = kind;
		self.inside = inside;
		self.view = view;
		self.textPart = textPart;
		self.rowNodes = rowNodes;
		self.otherNodes = otherNodes;
		self.columns = columns;
		self.count = count;
		self.prepare = prepare;
	}
	public void set(i64 size) {
		Function<void()> call = self.prepare(size);
		call();
	}
	public string textOf(PoolSlot slot) { return self.host.tree.textOf(slot.partHandle(self.textPart)); }
	/// What is wrong with the view, or nothing. A row that can be seen has its own item's text.
	public string wrong() {
		i64 count = self.count();
		if (self.view.index.itemCount != (count + self.columns - 1) / self.columns) { return f"{count} items, {self.view.index.itemCount} rows"; }
		i64 nodes = 1 + self.otherNodes + self.view.pool.totalSlotCount * self.rowNodes;
		if (self.host.tree.nodeCount != nodes) { return f"{self.host.tree.nodeCount} nodes, not {nodes}"; }
		if (self.view.pool.freeSlotCount + self.view.pool.activeSlotCount != self.view.pool.totalSlotCount) { return "lost slots"; }
		string name = self.kind == 4 ? "log" : f"{count}";
		for slot in self.view.pool.activeSlots() {
			if (self.host.tree.isVisible(slot.rootHandle) && self.textOf(slot) != f"{name} {slot.boundItemKey}") { return f"item {slot.boundItemKey} of {count} shows {self.textOf(slot)}"; }
		}
		for cell in self.view.visibleCells() {
			if (cell.slot.boundItemKey != cell.itemIndex) { return f"cell {cell.itemIndex} has item {cell.slot.boundItemKey}"; }
		}
		return "";
	}
	/// What is wrong with a view that should show every item of its window.
	public string incomplete() {
		string wrong = self.wrong();
		if (!wrong.isEmpty) { return wrong; }
		i64 next = self.view.visibleFirst * self.columns;
		for cell in self.view.visibleCells() {
			if (cell.itemIndex != next || !self.host.tree.isVisible(cell.slot.rootHandle)) { return f"item {next} can't be seen"; }
			next += 1;
		}
		return next == Math.min(self.count(), self.view.visibleEnd * self.columns) && next > 0 ? "" : f"shown to {next}";
	}
}
Vector<string> itemsOf(i64 size) {
	Vector<string> items = Vector<string>(size);
	for (i64 index = 0; index < size; index += 1) { items.push(f"{size} {index}"); }
	return items;
}
/// Every second node is the only child of the one before it.
Vector<TreeNodeItem<i64>> nodesOf(i64 size) {
	Vector<TreeNodeItem<i64>> nodes = Vector<TreeNodeItem<i64>>(size);
	for (i64 index = 0; index < size; index += 1) {
		nodes.push(TreeNodeItem<i64>(index, index % 2 == 1 ? index - 1 : -1, f"{size} {index}", 0, expanded = true));
	}
	return nodes;
}
/// Makes a view between `start` and `end`, which are for failures of the view alone.
Shown makeView(ControlHost host, Handle<View> root, i64 kind, Function<void()> start, Function<void()> end) {
	Inside inside = Inside();
	start();
	try {
		if (kind == 0) {
			ListView<string> list = ListView<string>(host, root, "list", 20.0, 1, (i64 at, string item) => inside.textOf(at, item));
			end();
			return Shown(host, kind, inside, list.view, 0, 3, 1, 1, () => list.itemCount, (i64 size) => {
				Vector<string> items = itemsOf(size);
				return () => list.setItems(host, items, 300.0, 100.0);
			});
		}
		if (kind == 1) {
			StripView<string> strip = StripView<string>(host, root, "strip", 40.0, 80.0, 1, (i64 at, string item) => inside.textOf(at, item));
			end();
			return Shown(host, kind, inside, strip.view, 1, 3, 1, 1, () => strip.itemCount, (i64 size) => {
				Vector<string> items = itemsOf(size);
				return () => strip.setItems(host, items, 200.0);
			});
		}
		if (kind == 2) {
			i64 size = 0;
			GridView<i64> grid = GridView<i64>(host, root, "grid", 4, 40.0, 40.0, 0.0, 1, (i64 at) => inside.textOf(at, f"{size} {at}"));
			end();
			return Shown(host, kind, inside, grid.view, 1, 3, 1, 4, () => grid.itemCount, (i64 next) => {
				return () => {
					size = next;
					grid.setItemCount(host, next, 200.0, 80.0);
				};
			});
		}
		if (kind == 3) {
			TreeView<i64> tree = TreeView<i64>(host, root, "tree", 20.0, 10.0, 1);
			end();
			return Shown(host, kind, inside, tree.view, 1, 4, 1, 1, () => tree.visibleRowCount, (i64 size) => {
				Vector<TreeNodeItem<i64>> nodes = nodesOf(size);
				return () => tree.setNodes(host, nodes, 300.0, 100.0);
			});
		}
		LogView log = LogView(host, root, "log", 1000, 20.0, 1);
		end();
		return Shown(host, kind, inside, log.view, 1, 3, 6, 1, () => log.visibleEntryCount, (i64 _size) => {
			return () => log.append(host, LogLevel.Info, f"log {log.storedEntryCount}", 0, 300.0, 100.0);
		});
	} finally {
		end();
	}
}
"""
