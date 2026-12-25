"""How `Tilemap.sweepAABB` moves a box against the tiles in its way.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_game_tiles
"""

from __future__ import annotations

import unittest

from test_stdlib_game import _run_game_prog


class SweptBoxes(unittest.TestCase):
    def test_a_long_move_ends_at_the_first_wall(self):
        lines = _run_game_prog("""import Library.Geometry.{Bounds, Quaternion, Transform, Vectors};
import Library.Game.Tilemap;

string moved(Tilemap map, Bounds2D box, f32x2 by) {
	var (delta, hitX, hitY) = map.sweepAABB(box, by);
	return f"{delta.x} {delta.y} {hitX} {hitY}";
}

void main() {
	Tilemap map = Tilemap(1.0, 1.0);
	// A downward move ignores this platform unless the caller supplies a one-way mask.
	map.setTile(0, -1, 1, TILE_MASK_ONE_WAY);
	for (i32 i = -40; i < 40; i += 1) {
		map.setTile(5000, i, 1, TILE_MASK_SOLID);
		map.setTile(9000, i, 1, TILE_MASK_SOLID);
		map.setTile(-5000, i, 1, TILE_MASK_SOLID);
		map.setTile(i, 5000, 1, TILE_MASK_SOLID);
		map.setTile(i, -5000, 1, TILE_MASK_SOLID);
	}
	Bounds2D box = Bounds2D(f32x2(0.25, 0.25), f32x2(0.75, 0.75));
	Console.print(moved(map, box, f32x2(10000.0, 0.0)));
	Console.print(moved(map, box, f32x2(-10000.0, 0.0)));
	Console.print(moved(map, box, f32x2(0.0, 10000.0)));
	Console.print(moved(map, box, f32x2(0.0, -10000.0)));
	Bounds2D below = Bounds2D(f32x2(0.25, -1.75), f32x2(0.75, -1.25));
	var (fall, _, landed) = map.sweepAABB(box, f32x2(0.0, -10000.0), TILE_MASK_SOLID, TILE_MASK_ONE_WAY);
	var (rise, _, blocked) = map.sweepAABB(below, f32x2(0.0, 4000.0), TILE_MASK_SOLID, TILE_MASK_ONE_WAY);
	Console.print(f"{fall.y} {landed} {rise.y} {blocked}");
	Console.print(moved(map, box, f32x2(4000.0, 100000000.0)));
	Tilemap posts = Tilemap(1.0, 1.0);
	posts.setTile(5000, 8000, 1, TILE_MASK_SOLID);
	posts.setTile(-8000, -5000, 1, TILE_MASK_SOLID);
	Console.print(moved(posts, Bounds2D(f32x2(0.0, -9000.0), f32x2(1.0, 9000.0)), f32x2(10000.0, 0.0)));
	Console.print(moved(posts, Bounds2D(f32x2(-9000.0, 0.0), f32x2(9000.0, 1.0)), f32x2(0.0, -8000.0)));
}
""")
        self.assertEqual(lines, ["4999.25 0 true false", "-4999.25 0 true false", "0 4999.25 false true", "0 -4999.25 false true",
                                 "-0.25 true 4000 false", "4000 1e+08 false false", "4999 0 true false", "0 -4999 false true"])

    def test_a_move_ends_where_a_search_of_every_tile_ends_it(self):
        """The same moves as a search that looks at every tile between the box and its goal, on 40 small maps."""
        lines = _run_game_prog("""import Library.Core.Math.Random;
import Library.Geometry.{Bounds, Quaternion, Transform, Vectors};
import Library.Game.Tilemap;

/// Where the side `edge` of a box ends that moves by `by` on one axis past the tiles that `stops` names.
(f32, bool) along(f32 low, f32 high, f32 by, f32 size, f32 skin, Function<bool(i32)> stops) {
	f32 left = by;
	bool hit = false;
	for (i32 tile = -60; tile < 60; tile += 1) {
		if (!stops(tile)) {
			continue;
		}
		f32 near = f32(tile) * size;
		f32 far = near + size;
		if (by > 0.0 && high <= near + skin && high + left > near && near - high < left) {
			left = Math.max(near - high, f32(0.0));
			hit = true;
		}
		if (by < 0.0 && low >= far - skin && low + left < far && far - low > left) {
			left = Math.min(far - low, f32(0.0));
			hit = true;
		}
	}
	return (left, hit);
}

i32 tileOf(f32 at, f32 size) { return i32(Math.floor(f64(at) / f64(size))); }

void main() {
	Random random = Random(7);
	i64 hits = 0;
	for (i64 round = 0; round < 40; round += 1) {
		f32 w = f32(1 + round % 3) * f32(0.5);
		f32 h = f32(1 + round % 4) * f32(0.75);
		Tilemap map = Tilemap(w, h);
		for (i64 i = 0; i < 10 + round * 8; i += 1) {
			i32 column = i32(random.nextU64() % 70) - 35;
			i32 row = i32(random.nextU64() % 70) - 35;
			map.setTile(column, row, 1, u16(1 + random.nextU64() % 2));
		}
		for (i64 i = 0; i < 100; i += 1) {
			f32x2 low = f32x2(f32(random.nextF64() * 20.0 - 10.0), f32(random.nextF64() * 20.0 - 10.0));
			f32x2 size = f32x2(f32(0.1 + random.nextF64() * 3.0), f32(0.1 + random.nextF64() * 3.0));
			f32x2 by = f32x2(f32(random.nextF64() * 16.0 - 8.0), f32(random.nextF64() * 16.0 - 8.0));
			if (i % 5 == 0) {
				// Beside a tile exactly, and along one axis only.
				low = f32x2(f32(i % 7) * w, f32(i % 11) * h);
				size = f32x2(w, h);
				by = i % 2 == 0 ? f32x2(by.x, 0.0) : f32x2(0.0, by.y);
			}
			f32 skinX = Math.min(f32(0.0005), Math.min(size.x * f32(0.25), w * f32(0.01)));
			f32 skinY = Math.min(f32(0.0005), Math.min(size.y * f32(0.25), h * f32(0.01)));
			Bounds2D box = Bounds2D(low, low + size);
			i32 row0 = tileOf(box.min.y + skinY, h);
			i32 row1 = tileOf(box.max.y - skinY, h);
			var (x, hitX) = along(box.min.x, box.max.x, by.x, w, skinX, (i32 tile) => {
				for (i32 row = row0; row <= row1; row += 1) {
					if (map.hasMaskAt(tile, row, TILE_MASK_SOLID)) { return true; }
				}
				return false;
			});
			i32 column0 = tileOf(box.min.x + x + skinX, w);
			i32 column1 = tileOf(box.max.x + x - skinX, w);
			u16 mask = by.y > 0.0 ? TILE_MASK_SOLID : TILE_MASK_SOLID | TILE_MASK_ONE_WAY;
			var (y, hitY) = along(box.min.y, box.max.y, by.y, h, skinY, (i32 tile) => {
				for (i32 column = column0; column <= column1; column += 1) {
					if (map.hasMaskAt(column, tile, mask)) { return true; }
				}
				return false;
			});
			var (delta, gotX, gotY) = map.sweepAABB(box, by, TILE_MASK_SOLID, TILE_MASK_ONE_WAY);
			if (delta.x != x || delta.y != y || gotX != hitX || gotY != hitY) {
				Console.print(f"map {round}, move {i}: {delta.x} {delta.y} {gotX} {gotY}, and not {x} {y} {hitX} {hitY}");
			}
			hits += (hitX ? 1 : 0) + (hitY ? 1 : 0);
		}
	}
	Console.print(hits > 800);
}
""")
        self.assertEqual(lines, ["true"])


if __name__ == "__main__":
    unittest.main()
