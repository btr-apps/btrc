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
import Library.Geometry.Vectors;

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


class Tree(unittest.TestCase):
    def test_any_order_of_new_parents_and_ends_leaves_the_right_tree(self):
        lines = _run_game_prog(SCENE + """
/// A scene, and beside it what the scene should have: the parent of each entity by its number, or -1, and whether it lives.
class Pair {
	Scene scene = Scene(4);
	Vector<Handle<Entity>> ids = [];
	Vector<i64> above = [];
	Vector<bool> lives = [];
	i64 state;

	Pair(i64 seed) {
		self.state = seed;
	}

	i64 random(i64 below) {
		self.state = (self.state * 1103515245 + 12345) % 2147483648;
		return (self.state / 65536) % below;
	}

	/// The number of a living entity, or -1 if this finds none.
	i64 living() {
		for (i64 i = 0; i < 20 && !self.ids.isEmpty; i += 1) {
			i64 at = self.random(self.ids.length);
			if (self.lives[at]) {
				return at;
			}
		}
		return -1;
	}

	/// Whether `inner` is `outer` or inside of it.
	bool isInside(i64 inner, i64 outer) {
		i64 at = inner;
		while (at >= 0 && at != outer) {
			at = self.above[at];
		}
		return at == outer;
	}

	void spawn() {
		i64 parent = self.random(4) == 0 ? -1 : self.living();
		i64 number = self.ids.length;
		Handle<Entity> id = self.scene.spawn(f"{number}", 1, parent < 0 ? Handle<Entity>() : self.ids[parent]);
		self.scene.setPosition(id, f32x3(f32(number + 1), 0.0, 0.0));
		self.ids.push(id);
		self.above.push(parent);
		self.lives.push(true);
	}

	void end() {
		i64 at = self.living();
		if (at < 0) {
			return;
		}
		self.scene.destroy(self.ids[at]);
		self.lives[at] = false;
		self.above[at] = -1;
		for (i64 i = 0; i < self.above.length; i += 1) {
			if (self.above[i] == at) {
				self.above[i] = -1;
			}
		}
	}

	/// Gives an entity another parent, or none. Returns whether the scene refused it just when it had to.
	bool move() {
		i64 child = self.living();
		i64 parent = self.random(5) == 0 ? -1 : self.living();
		if (child < 0) {
			return true;
		}
		bool refused = false;
		try {
			self.scene.setParent(self.ids[child], parent < 0 ? Handle<Entity>() : self.ids[parent]);
		} catch (IError e) {
			refused = true;
		}
		if (refused != (parent >= 0 && self.isInside(parent, child))) {
			return false;
		}
		if (!refused) {
			self.above[child] = parent;
		}
		return true;
	}

	bool isRight() {
		i64 count = 0;
		for (i64 i = 0; i < self.ids.length; i += 1) {
			Handle<Entity> id = self.ids[i];
			i64 parent = self.above[i];
			if (self.scene.isAlive(id) != self.lives[i] || self.scene.parentOf(id) != (parent < 0 ? Handle<Entity>() : self.ids[parent])) {
				return false;
			}
			if (self.lives[i]) {
				count += 1;
				f32 x = 0.0;
				for (i64 at = i; at >= 0; at = self.above[at]) {
					x += f32(at + 1);
				}
				f32x3? there = self.scene.worldPositionOf(id);
				if (there == null || there.x != x || self.scene.tagOf(id) != f"{i}") {
					return false;
				}
			}
		}
		return self.scene.entityCount == count;
	}
}

void main() {
	i64 wrong = 0;
	for (i64 seed = 1; seed <= 40; seed += 1) {
		Pair pair = Pair(seed);
		for (i64 step = 0; step < 200 && wrong == 0; step += 1) {
			i64 what = pair.random(10);
			bool isRight = true;
			if (what < 3) {
				pair.spawn();
			} else if (what < 5) {
				pair.end();
			} else {
				isRight = pair.move();
			}
			if (!isRight || !pair.isRight()) {
				Console.print(f"seed {seed}, step {step}");
				wrong += 1;
			}
		}
	}
	Console.print(f"wrong {wrong}");
}
""")
        self.assertEqual(lines, ["wrong 0"])

    def test_a_group_counts_with_its_longest_branch(self):
        lines = _run_game_prog(SCENE + """
/// Entities inside each other, `count` of them, the outermost first.
Vector<Handle<Entity>> chain(Scene scene, i64 count, Handle<Entity> above = Handle<Entity>()) {
	Vector<Handle<Entity>> made = [];
	Handle<Entity> parent = above;
	for (i64 i = 0; i < count; i += 1) {
		parent = scene.spawn(parent = parent);
		made.push(parent);
	}
	return made;
}

void main() {
	Scene scene = Scene();
	Vector<Handle<Entity>> long = chain(scene, 200);
	Vector<Handle<Entity>> group = chain(scene, 20);
	chain(scene, 30, group[5]);
	Vector<Handle<Entity>> deepest = chain(scene, 51, group[5]);
	chain(scene, 10, group[5]);
	// Below the outermost of the group are 56 more: the first 5, and the 51 of the longest branch.
	Console.print(failure(() => scene.setParent(group[0], long[199])).isEmpty);
	scene.setParent(group[0], Handle<Entity>());
	Handle<Entity> more = scene.spawn(parent = deepest[50]);
	Console.print(failure(() => scene.setParent(group[0], long[199])).isEmpty);
	Console.print(scene.parentOf(group[0]).isNone);
	Console.print(failure(() => scene.setParent(group[0], long[198])).isEmpty);
	scene.setParent(group[0], Handle<Entity>());
	scene.destroy(more);
	Console.print(failure(() => scene.setParent(group[0], long[199])).isEmpty);
}
""")
        self.assertEqual(lines, ["true", "false", "true", "true", "true"])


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
					bool isFound = each != null && store.get(store.entityAt(row)) === each;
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


class Shapes(unittest.TestCase):
    def test_boxes_move_and_grow(self):
        lines = _run_game_prog("""import Library.Geometry.{Bounds, Quaternion, Transform, Vectors};

const f64 INFINITE = 1.0e300 * 1.0e300;

bool isNear(f32x3 a, f32x3 b) {
	f32x3 d = a - b;
	return dot(d, d) < 1.0e-8;
}

void main() {
	Bounds2D box = Bounds2D(f32x2(1.0, 2.0), f32x2(3.0, 5.0));
	Console.print(box.moved(f32x2(-1.0, 10.0)) == Bounds2D(f32x2(0.0, 12.0), f32x2(2.0, 15.0)));
	Console.print(box == Bounds2D(f32x2(1.0, 2.0), f32x2(3.0, 5.0)));
	box.cover(f32x2(2.0, 3.0));
	Console.print(box.toString());
	box.cover(f32x2(-1.0, 9.0));
	Console.print(box.toString());
	box.cover(f32x2(f32(INFINITE), 0.0));
	box.cover(f32x2(0.0, f32(INFINITE - INFINITE)));
	Console.print(box.toString());

	// The box around a turned one: its corners are where the corners of the first go.
	Bounds3D block = Bounds3D(f32x3(-1.0, 0.0, 2.0), f32x3(3.0, 1.0, 4.0));
	Transform place = Transform();
	place.position = f32x3(10.0, -2.0, 0.5);
	place.rotation = Quaternion.fromAxisAngle(f32x3(0.6, 0.0, 0.8), 0.7);
	place.scale = f32x3(2.0, 0.5, -3.0);
	Bounds3D around = block.transformed(place.worldMatrix);
	f32x3 low = f32x3(1.0e9, 1.0e9, 1.0e9);
	f32x3 high = f32x3(-1.0e9, -1.0e9, -1.0e9);
	for (i64 i = 0; i < 8; i += 1) {
		f32x3 corner = f32x3((i & 1) == 0 ? block.min.x : block.max.x, (i & 2) == 0 ? block.min.y : block.max.y, (i & 4) == 0 ? block.min.z : block.max.z);
		f32x3 there = (place.worldMatrix * f32x4(corner.x, corner.y, corner.z, 1.0)).xyz;
		low = f32x3(Math.min(low.x, there.x), Math.min(low.y, there.y), Math.min(low.z, there.z));
		high = f32x3(Math.max(high.x, there.x), Math.max(high.y, there.y), Math.max(high.z, there.z));
	}
	Console.print(isNear(around.min, low) && isNear(around.max, high));
}
""")
        self.assertEqual(lines, ["true", "true", "Bounds2D((1.0, 2.0)..(3.0, 5.0))", "Bounds2D((-1.0, 2.0)..(3.0, 9.0))",
                                 "Bounds2D((-1.0, 2.0)..(3.0, 9.0))", "true"])

    def test_two_cameras_are_the_same_with_the_same_view_and_limits(self):
        lines = _run_game_prog("""import Library.Geometry.{Bounds, Camera2D};

void main() {
	Camera2D first = Camera2D(800.0, 600.0);
	Camera2D second = Camera2D(800.0, 600.0);
	string same = f"{first == second}";
	second.position = f32x2(1.0, 0.0);
	same += f" {first == second}";
	first.pan(f32x2(1.0, 0.0));
	same += f" {first == second}";
	second.worldBounds = Bounds2D(f32x2(-5000.0, -5000.0), f32x2(5000.0, 5000.0));
	same += f" {first == second}";
	first.worldBounds = Bounds2D(f32x2(-5000.0, -5000.0), f32x2(5000.0, 5000.0));
	same += f" {first == second}";
	first.setZoomLimits(0.5, 2.0);
	same += f" {first == second}";
	Console.print(same);
}
""")
        self.assertEqual(lines, ["true false true false true false"])


if __name__ == "__main__":
    unittest.main()
