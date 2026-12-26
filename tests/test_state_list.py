"""StateList, Selection and Filtered: keys that stay with their items, what is followed, and undo."""

import unittest

import test_stdlib_ui


# How much memory a list takes for each row: filled at once, and after many rows that came before the same one, the first of a block.
MEMORY = """
import Library.Core.Reactive.StateList;
import Library.System.ProcessMetrics;

void main() {
	Vector<i64> rows = [];
	for (i64 i = 0; i < ROWS; i += 1) { rows.push(i); }
	i64 before = ProcessMetrics.sample().rssBytes;
	StateList<i64> list = StateList<i64>();
	list.addAll(rows);
	i64 filled = ProcessMetrics.sample().rssBytes;
	for (i64 i = 0; i < ROWS / 4; i += 1) { list.insert(ROWS / 2 + i, i); }
	i64 more = ProcessMetrics.sample().rssBytes;
	Console.print((filled - before) / rows.length);
	Console.print((more - filled) / (list.length - rows.length));
}
"""


class ListMemory(test_stdlib_ui.UiProgram):
    packages = ("Library.Core", "Library.System")

    def test_a_list_takes_little_more_memory_than_its_items(self):
        # An item is a number of 8 bytes here. The rest is its key, its place and its last change, and spare room while the list grows.
        filled, more = map(int, self._run_ui_prog(MEMORY.replace("ROWS", str(2 ** 17))))
        self.assertLess(filled, 100)
        self.assertLess(more, 500)


class StateLists(test_stdlib_ui.UiProgram):
    packages = ("Library.Core", "Library.Commands")


if __name__ == "__main__":
    unittest.main()
