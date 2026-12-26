"""Arrays of Java, and classes for its objects that several bindings share, in packages that are built for Android."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "engine" / "python"), str(ROOT / "tests")]

from btrc import build  # noqa: E402
from manifests import nothing_newer  # noqa: E402
from tests.test_xplat_binder_round2 import LANGUAGE, _build_class, _make_pkg  # noqa: E402

SHOP = _build_class("shop/Shop", [
    (0x0001, "<init>", "()V", []),
    (0x0001, "words", "()[Ljava/lang/String;", ["LNonNull;"]),
    (0x0001, "items", "()[Lshop/Item;", []),
    (0x0009, "sort", "([I[Lshop/Item;)V", []),
    (0x0001, "changed", "([Lshop/Item;[I[B)V", []),
    (0x0001, "listen", "(Lshop/Shop$Listener;)V", []),
    (0x0001, "add", "(Ljava/lang/Object;)V", []),
    (0x0001, "rename", "(Ljava/lang/CharSequence;)V", []),
])
LISTENER = _build_class("shop/Shop$Listener", [(0x0401, "sold", "(Lshop/Item;)Z", [])])
ITEM = _build_class("shop/Item", [(0x0001, "<init>", "()V", []), (0x0001, "price", "()F", [])])
RAW = """[[native.bindings]]
module = "Arrays.Raw"
conventions = "android"
sdk-jar = ["shop.jar"]
symbols = ["Shop.new", "Shop.words", "Shop.items", "Shop.sort", "Item.new", "Item.price"]
"""
SHARED = """
[native.bindings.resources]
Shop = { types = ["Lshop/Shop;"], send = true }
Item = { types = ["Lshop/Item;"], send = true }
ItemArray = { types = ["[Lshop/Item;"], send = true }

[[native.bindings]]
module = "Arrays.Other"
conventions = "android"
sdk-jar = ["shop.jar"]
symbols = ["Shop.items"]

[native.bindings.resources]
Shop = { module = "Arrays.Raw" }
Item = { module = "Arrays.Raw" }
ItemArray = { module = "Arrays.Raw" }
"""
USE = """import Arrays.Raw;

void main() {
	Shop shop = Shop_new();
	StringArray words = Shop_words(shop);
	string first = words.length > 0 ? words[0] : "";
	for word in words { first = first + word; }
	Vector<string> all = words.toVector();
	Item item = Item_new();
	ItemArray items = ItemArray.of([item, item]);
	f32 price = Item_price(items[1]);
	for each in items { price += Item_price(each); }
	I32Array order = I32Array.make(2);
	order.write(MemoryRange.allocate<i32>(1), 1);
	Shop_sort(order, items);
	Vector<i32> sorted = order.toVector();
	Console.print(f"{first} {all.length} {price} {sorted.length} {StringArray.of(["a"]).length}");
}
"""


class JavaArrays(unittest.TestCase):
    def built(self, files: dict[str, str]) -> build.Result:
        with tempfile.TemporaryDirectory(prefix="btrc-arrays-") as folder:
            sdk = Path(folder, "sdk")
            sdk.mkdir()
            with zipfile.ZipFile(sdk / "shop.jar", "w") as jar:
                jar.writestr("shop/Shop.class", SHOP)
                jar.writestr("shop/Shop$Listener.class", LISTENER)
                jar.writestr("shop/Item.class", ITEM)
            nothing_newer(sdk / "shop.jar")
            package = _make_pkg(Path(folder), "Arrays", files)
            with mock.patch.dict(os.environ, SDKROOT=str(sdk)):
                return build.build(package, Path(folder, "store"), language=LANGUAGE, target="android")

    def test_an_array_is_a_class_with_its_elements(self):
        self.assertEqual(self.built({"btrc.toml": RAW, "Main.btrc": USE}).diagnostics, [])

    def test_two_bindings_share_classes_that_fit_for_all_threads(self):
        use = """import Arrays.{Other, Raw};
import Library.Core.Concurrency.Task;

@send f32 priceOf(ItemArray items) {
	f32 price = 0.0;
	for each in items { price += Item_price(each); }
	return price;
}

void main() {
	ItemArray? items = OTHER(Shop_new());
	if (items != null) {
		Task<f32> asked = spawn(() => priceOf(items));
		Console.print(asked.take());
	}
}
""".replace("OTHER", "Shop_items")
        found = self.built({"btrc.toml": RAW.replace('"Shop.items", ', "") + SHARED, "Main.btrc": use})
        self.assertEqual(found.diagnostics, [])

    def test_a_class_of_the_system_calls_with_arrays(self):
        delegate = """
[[native.bindings.delegates]]
name = "Events"
thread = "ui"
super = "shop/Shop"
methods = [{ name = "changed", selector = "changed" }]
"""
        use = """import Arrays.Raw;

void main() {
	i64 count = 0;
	Events events = Events((items, order, bytes) => {
		count += items != null && order != null && bytes != null ? 1 : 0;
	});
	events.close();
	Console.print(count);
}
"""
        self.assertEqual(self.built({"btrc.toml": RAW + delegate, "Main.btrc": use}).diagnostics, [])

    def test_a_method_takes_a_declared_class_for_its_interface(self):
        """An override can name another class, for an object that Java's type doesn't say, or say that there can be none."""
        raw = RAW.replace('"Shop.words"', '"Shop.words", "Shop.listen", "Shop.add", "Shop.rename"') + """
[native.bindings.overrides]
"Shop.add" = { parameters = { arg0 = "nullable_handle:Item" } }

[[native.bindings.delegates]]
name = "Sales"
thread = "ui"
protocols = ["shop/Shop$Listener"]
methods = [{ name = "sold", selector = "sold" }]
"""
        use = """import Arrays.Raw;

void main() {
	Shop shop = Shop_new();
	Sales sales = Sales((item) => item != null);
	try {
		Shop_listen(shop, sales);
		Shop_add(shop, Item_new());
		Shop_add(shop, null);
		Shop_rename(shop, "a text is a CharSequence");
	} finally {
		sales.close();
	}
}
"""
        self.assertEqual(self.built({"btrc.toml": raw, "Main.btrc": use}).diagnostics, [])


if __name__ == "__main__":
    unittest.main()
