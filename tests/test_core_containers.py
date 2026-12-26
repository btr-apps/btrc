"""The containers of `Library.Core` when an element's destructor uses the container that is letting it go.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_core_containers
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import core_imports, manifest  # noqa: E402

# `end` runs when the last reference to the item goes, with the item's number. What a `@realtime` method lets go of ends
# where the method returns to code that isn't.
ITEM = """
class Item {
	public i64 id;
	Function<void(i64)>? end;
	public Item? other = null;
	public static i64 failed = 0;
	public Item(i64 id, Function<void(i64)>? end = null) {
		self.id = id;
		self.end = end;
	}
	public ~Item() {
		try {
			Function<void(i64)>? end = self.end;
			if (end != null) {
				end(self.id);
			}
		} catch (IError error) {
			Item.failed += 1;
		}
	}
}
string ids(IIterable<Item> items) {
	StringBuilder out = StringBuilder();
	for item in items {
		out.append(f"{item.id} ");
	}
	return out.toString();
}
i64 idOf(Item? item) {
	return item == null ? 0 : item.id;
}
void main() {
	run();
	Console.print(f"errors in destructors: {Item.failed}");
}
"""


class Containers(unittest.TestCase):
    def prints(self, expected: list[str], imports: str, code: str, compiler: str = "cc") -> None:
        """Compares the lines that `run` in `code` prints, with `Item`, `ids` and `idOf` at hand."""
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "compiler"
            script.write_text(f'#!/bin/sh\nexec {compiler} "$@"\n')
            script.chmod(0o755)
            package = Path(folder) / "Lists"
            package.mkdir()
            (package / "btrc.toml").write_text(manifest("Lists", "Library.Core"))
            names = "".join(f"import Library.Core.{name};\n" for name in imports.split())
            (package / "Main.btrc").write_text(f"{core_imports(names + ITEM + code)}{names}{ITEM}{code}")
            with mock.patch.dict(os.environ, {"BTRC_CC": str(script)}):
                result = build(package, Path(folder) / "store", jobs=2)
            self.assertEqual(result.diagnostics, [])
            done = subprocess.run([result.executable], capture_output=True, text=True, timeout=60)
        self.assertEqual((done.stdout.splitlines(), done.stderr, done.returncode), ([*expected, "errors in destructors: 0"], "", 0))


class WithNothingInIt(Containers):
    """An empty container has no memory, and C allows no copy from an address that is null, not even of no bytes. UBSan
    stops the program at such a copy, with a C library that says so in its headers, as glibc does."""

    def test_every_change_of_an_empty_container(self):
        self.prints(["done"], """Collections.Array Collections.Deque Collections.FlatIntMap Collections.Handle Collections.HandleMap Collections.HandleTable Collections.Heap
                    Collections.IntervalIndex Collections.PersistentMap Collections.WeightedCache Bytes.ByteWriter""", """
void check<T>(T value) {
	HandleTable<T> handles = HandleTable<T>();
	handles.clear();
	handles.remove(Handle<T>());
	handles.remove(handles.insert(value));
	handles.clear();
	for (i64 count = 0; count < 20; count += 1) { handles.insert(value); }

	HandleMap<T, T> beside = HandleMap<T, T>();
	beside.clear();
	beside.remove(handles.handleAt(0));
	beside.reserve(0);
	for (i64 slot = 0; slot < 20; slot += 1) { beside[handles.handleAt(slot)] = value; }
	beside.clear();

	Vector<T>().clear();
	Vector<T>().pop();
	Vector<T>().reverse();
	Vector<T>().reserve(0);
	Vector<T>().resize(0, value);
	Vector<T>().extend(Vector<T>());
	Vector<T>().clone().push(value);
	Vector<T>().slice(0, 0).insert(0, value);
	Vector<T>().sortBy((T a, T b) => 0);
	MemoryRange<T> nothing = Vector<T>().memoryRange();
	nothing.fill(value);
	nothing.copyFrom(nothing.subrange(0, 0));

	Array<T> none = Array<T>(0);
	none.fill(value);
	none.copyRange(0, none.clone(), 0, 0);
	none.slice(0, 0).memoryRange().fill(value);
	Array.fromIterable<T>(none);

	Deque<T> front = Deque<T>();
	front.clear();
	front.popFront();
	front.popBack();
	front.reserve(0);
	front.pushFront(value);
	Deque<T>().pushBack(value);

	Heap<T> heap = Heap<T>((T a, T b) => 0);
	heap.clear();
	heap.pop();
	heap.push(value);

	IntervalIndex<T> spans = IntervalIndex<T>();
	spans.clear();
	spans.queryPoint(0);
	spans.insert(0, 1, value);
	spans.queryPoint(0);

	Map<i64, T> map = Map<i64, T>();
	map.clear();
	map.remove(1);
	map.keys();
	map.values();
	map[1] = value;
	map.remove(1);
	map.clear();
	map[1] = value;

	Set<i64> set = Set<i64>();
	set.clear();
	set.remove(1);
	set.toVector();
	set.unionWith(set).intersectWith(set).differenceWith(set).add(1);

	WeightedCache<i64, T> cache = WeightedCache<i64, T>(4);
	cache.clear();
	cache.remove(1);
	for (i64 key = 0; key < 20; key += 1) { cache.put(key, value); }

	PersistentMap<i64, T> tree = PersistentMap<i64, T>();
	tree.remove(1).entries();
	tree.set(1, value).remove(1).set(2, value);
}
void run() {
	check<i64>(7);
	check<bool>(true);
	check<string>("seven");
	check<Item>(Item(7));
	check<Item?>(null);

	FlatIntMap numbers = FlatIntMap(0);
	numbers.clear();
	numbers.remove(1);
	numbers[1] = 2;

	ByteWriter bytes = ByteWriter();
	bytes.clear();
	bytes.writeBytes(bytes.toMemoryRange());
	bytes.writeString("");
	bytes.writeBytes(bytes.take());
	bytes.toString();
	bytes.writeU8(1);

	StringBuilder text = StringBuilder();
	text.appendBytes("".toBytes());
	text.append(text.toString() + "" + string.fromBytes("".toBytes()));
	text.append("done");
	Console.print(text.toString());
}
""", "cc -fsanitize=undefined -fno-sanitize-recover=undefined")
