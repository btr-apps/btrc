"""The tree of a scene's entities, the values that a program keeps for them, and the boxes and cameras of `Library.Geometry`.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_game_scene
"""

from __future__ import annotations

import unittest

from test_stdlib_game import _run_game_prog

SCENE = """import Library.Core.Collections.Handle;
import Library.Game.ComponentStore;
import Library.Game.Scene;

/// What `work` throws, or nothing.
string failure(Function<void()> work) {
	try {
		work();
	} catch (IError e) {
		return e.message();
	}
	return "";
}
"""


class Components(unittest.TestCase):
    def test_a_value_that_ends_finds_the_store_in_order(self):
        lines = _run_game_prog(SCENE + """
class Notes {
	Vector<string> lines = [];
	ComponentStore<Item>? store = null;
}

/// Says when it ends what the store has at that moment.
class Item {
	string name;
	Notes notes;

	Item(string name, Notes notes) {
		self.name = name;
		self.notes = notes;
	}

	~Item() {
		try {
			ComponentStore<Item>? store = self.notes.store;
			if (store != null) {
				string names = "";
				for (i64 row = 0; row < store.length; row += 1) {
					Item? each = store.valueAt(row);
					bool isFound = each != null && store[store.entityAt(row)] === each;
					names += " " + (each == null ? "none" : each.name) + (isFound ? "" : " lost");
				}
				self.notes.lines.push(f"{self.name} ends:{names}");
			}
		} catch (IError e) {
			Console.print("failed");
		}
	}
}

void main() {
	Scene scene = Scene();
	ComponentStore<Item> store = ComponentStore<Item>(1);
	Notes notes = Notes();
	notes.store = store;
	Vector<Handle<Entity>> ids = [];
	for (i64 i = 0; i < 4; i += 1) {
		ids.push(scene.spawn());
		store.set(scene, ids[i], Item(f"a{i}", notes));
	}
	store.set(scene, ids[1], Item("b1", notes));
	store.remove(ids[0]);
	scene.destroy(ids[2]);
	Console.print(store.pruneDead(scene));
	Handle<Entity> again = scene.spawn();
	store.set(scene, again, Item("c2", notes));
	Console.print(!store.has(ids[2]) && store.has(again));

	Scene other = Scene();
	Handle<Entity> stranger = other.spawn();
	Console.print(failure(() => store.set(other, stranger, Item("d", notes))).contains("another scene"));
	Console.print(failure(() => store.set(scene, stranger, Item("e", notes))).contains("doesn't live"));
	store.clear();
	store.set(other, stranger, Item("f", notes));
	Console.print(store.length == 1 && store.has(stranger));
	notes.store = null;
	for line in notes.lines {
		Console.print(line);
	}
}
""")
        self.assertEqual(lines[:5], ["1", "true", "true", "true", "true"])
        self.assertEqual(lines[5:8], ["a1 ends: a0 b1 a2 a3", "a0 ends: a3 b1 a2", "a2 ends: a3 b1"])
        # The two values that the store refused, and then the three that it had when it was cleared.
        self.assertEqual(lines[8:10], ["d ends: a3 b1 c2", "e ends: a3 b1 c2"])
        self.assertEqual(sorted(lines[10:]), ["a3 ends:", "b1 ends:", "c2 ends:"])


if __name__ == "__main__":
    unittest.main()
