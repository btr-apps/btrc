"""Tests for `Library.Core` prelude foundation (`stdlib/Core/`): `string`, `StringBuilder`,
`Vector`, `Map` (O(1) hash + `IHashable` + insertion order), `Set`, `MemoryRange` (`asBytes`/
`reinterpret`), `Error` hierarchy, and pure-btrc IEEE-754 `Math`.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_stdlib_core.py
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402


def _run_prog(code: str) -> list[str]:
    with tempfile.TemporaryDirectory() as raw:
        td = Path(raw)
        pkg = td / "CoreTest"
        pkg.mkdir()
        (pkg / "package.btrd").write_text("package CoreTest;\ndependency Library.Core;\n")
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, td / "store", jobs=2)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        out = subprocess.run([res.executable], check=True, capture_output=True, text=True).stdout
        return out.splitlines()


class TestStdlibCorePrelude(unittest.TestCase):
    def test_string_and_builder_rich_ops(self):
        lines = _run_prog("""void main() {
	string s = "  Hello, World!  ";
	Console.print(s.trim());
	Console.print(s.trim().toLowerAscii());
	Console.print(s.trim().toUpperAscii());
	Console.print("alpha,beta,gamma".split(",").length);
	Console.print(string.join("a-b-c".split("-"), "::"));
	Console.print("foo bar foo".replace("foo", "baz"));
	Console.print("ab".repeat(3));
	Console.print("hello".startsWith("hel"));
	Console.print("hello".endsWith("llo"));
	Console.print("hello".contains("ell"));
	Console.print("ababa".indexOf("ba", 2));
	Console.print("ababa".lastIndexOf("ba"));
	Console.print("a" + "b" + "c");
	i64? p1 = "-9223372036854775808".parseI64();
	i64? p2 = "9223372036854775808".parseI64();
	u64? p3 = "18446744073709551615".parseU64();
	f64? p4 = "-1.25e2".parseF64();
	Console.print(p1 != null && p1 == -9223372036854775808);
	Console.print(p2 == null);
	Console.print(p3 != null && p3 == 18446744073709551615);
	Console.print(p4 != null && Math.absFloat(p4 + 125.0) < 1e-12);
	StringBuilder sb = StringBuilder();
	sb.append("hi ");
	sb.appendChar(0x1F600);
	sb.appendByte(33);
	Console.print(sb.toString().length);
}
""")
        self.assertEqual(lines, [
            "Hello, World!", "hello, world!", "HELLO, WORLD!", "3", "a::b::c",
            "baz bar baz", "ababab", "true", "true", "true", "3", "3", "abc",
            "true", "true", "true", "true", "8",
        ])

    def test_vector_mutations_and_stable_sort(self):
        lines = _run_prog("""class Item {
	public i64 key;
	public i64 order;
	public Item(i64 key, i64 order) {
		self.key = key;
		self.order = order;
	}
}

void main() {
	Vector<i64> v = [5, 1, 4, 2, 3];
	v.sort();
	Console.print(f"{v[0]},{v[1]},{v[2]},{v[3]},{v[4]}");
	v.reverse();
	Console.print(f"{v[0]},{v[4]}");
	v.insert(2, 99);
	Console.print(v[2]);
	Console.print(v.removeAt(2));
	Console.print(v.contains(4));
	Console.print(v.indexOf(2));
	i64? popped = v.pop();
	Console.print(popped != null ? popped : -1);
	// Stability test over >16 elements to exercise bottom-up merge pass.
	Vector<Item> items = Vector<Item>(40);
	for (i64 i = 0; i < 40; i += 1) {
		items.push(Item(i % 4, i));
	}
	items.sortBy((a, b) => a.key - b.key);
	bool stable = true;
	for (i64 i = 1; i < items.length; i += 1) {
		Item prev = items[i - 1];
		Item cur = items[i];
		if (prev.key > cur.key || (prev.key == cur.key && prev.order >= cur.order)) {
			stable = false;
		}
	}
	Console.print(stable);
}
""")
        self.assertEqual(lines, ["1,2,3,4,5", "5,1", "99", "99", "true", "3", "1", "true"])

    def test_map_o1_hash_ihashable_and_set(self):
        lines = _run_prog("""class Point implements IHashable {
	public i64 x;
	public i64 y;
	public Point(i64 x, i64 y) { self.x = x; self.y = y; }
	public u64 hashCode() { return u64(self.x) * 1315423911 ^ u64(self.y); }
	public bool operator ==(Point other) { return self.x == other.x && self.y == other.y; }
}

void main() {
	Map<string, i64> m = Map<string, i64>();
	for (i64 i = 0; i < 1000; i += 1) {
		m[f"k{i}"] = i * 3;
	}
	Console.print(m.length);
	Console.print(m.getOr("k500", -1));
	Console.print(m.has("k999"));
	// Delete 600 keys to trigger compaction, check insertion order preserved!
	for (i64 i = 0; i < 600; i += 1) {
		m.remove(f"k{i}");
	}
	Console.print(m.length);
	Console.print(m.keyAt(0));
	Console.print(m.valueAt(0));
	Map<Point, string> pm = Map<Point, string>();
	pm[Point(3, 4)] = "hit";
	Console.print(pm.getOr(Point(3, 4), "miss"));
	Set<i64> a = Set<i64>();
	a.add(1); a.add(2); a.add(3);
	Set<i64> b = Set<i64>();
	b.add(2); b.add(3); b.add(4);
	Console.print(a.unionWith(b).length);
	Console.print(a.intersectWith(b).length);
	Console.print(a.differenceWith(b).length);
}
""")
        self.assertEqual(lines, ["1000", "1500", "true", "400", "k600", "1800", "hit", "4", "2", "1"])

    def test_memory_range_as_bytes_reinterpret_and_pin(self):
        lines = _run_prog("""void main() {
	Vector<u32> v = [0x04030201, 0x08070605];
	bool pinned = false;
	{
		MemoryRange<u32> r = v.memoryRange();
		MemoryRange<u8> bytes = r.asBytes();
		Console.print(bytes.length);
		Console.print(bytes[0] + bytes[1] + bytes[2] + bytes[3]);
		MemoryRange<u32> back = bytes.reinterpret<u32>();
		Console.print(back.length);
		Console.print(back[1] == 0x08070605);
		try {
			v.push(9);
		} catch (RangeOpenError err) {
			pinned = true;
		}
		bool misalign = false;
		try {
			MemoryRange<u8> odd = bytes.slice(1, 5);
			odd.reinterpret<u32>();
		} catch (InvalidArgumentError err) {
			misalign = true;
		}
		Console.print(misalign);
	}
	Console.print(pinned);
	v.push(9);
	Console.print(v.length);
}
""")
        self.assertEqual(lines, ["8", "10", "2", "true", "true", "true", "3"])

    def test_pure_btrc_ieee754_math(self):
        lines = _run_prog("""void main() {
	Console.print(Math.absFloat(Math.sqrt(2.0) - 1.4142135623730951) < 1e-14);
	Console.print(Math.absFloat(Math.exp(1.0) - Math.e()) < 1e-14);
	Console.print(Math.absFloat(Math.log(Math.e()) - 1.0) < 1e-14);
	Console.print(Math.absFloat(Math.log2(1024.0) - 10.0) < 1e-13);
	Console.print(Math.absFloat(Math.log10(1000.0) - 3.0) < 1e-13);
	Console.print(Math.absFloat(Math.pow(2.0, 10.0) - 1024.0) < 1e-11);
	Console.print(Math.absFloat(Math.pow(-2.0, 3.0) + 8.0) < 1e-12);
	Console.print(Math.absFloat(Math.sin(Math.pi() / 6.0) - 0.5) < 1e-14);
	Console.print(Math.absFloat(Math.cos(Math.pi() / 3.0) - 0.5) < 1e-14);
	Console.print(Math.absFloat(Math.tan(Math.pi() / 4.0) - 1.0) < 1e-14);
	Console.print(Math.absFloat(Math.atan(1.0) - Math.pi() / 4.0) < 1e-14);
	Console.print(Math.absFloat(Math.atan2(-1.0, -1.0) + 3.0 * Math.pi() / 4.0) < 1e-14);
	Console.print(Math.absFloat(Math.asin(0.5) - Math.pi() / 6.0) < 1e-14);
	Console.print(Math.absFloat(Math.acos(0.5) - Math.pi() / 3.0) < 1e-14);
	Console.print(Math.absFloat(Math.hypot(3.0, 4.0) - 5.0) < 1e-14);
	Console.print(Math.floor(-1.2) == -2.0 && Math.ceil(-1.2) == -1.0 && Math.trunc(-1.8) == -1.0);
	Console.print(Math.round(2.5) == 3.0 && Math.round(-2.5) == -3.0);
	Console.print(Math.isNaN(Math.nan()) && Math.isInfinite(Math.inf()) && !Math.isFinite(Math.inf()));
}
""")
        self.assertEqual(lines, ["true"] * 18)


if __name__ == "__main__":
    unittest.main()
