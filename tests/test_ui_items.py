"""`UI.items`: what its cells show when items, scrolls and errors come while it shows others.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_ui_items.py
"""

import unittest

import test_stdlib_ui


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


class Items(test_stdlib_ui.UiProgram):
    def test_tab_enters_a_tree_with_a_selection_once(self):
        """The arrow keys open its rows, so Tab goes on to what comes after it. Without a selection only the arrow of a row opens it."""
        self.assertEqual(self._run_ui_prog(TABS), [
            "with a selection: tree field field tree, back field field tree field", "without one: arrow arrow field field, back field arrow arrow field"])


if __name__ == "__main__":
    unittest.main()
