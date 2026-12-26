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
