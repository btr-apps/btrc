"""What the UI library is made of: btrc alone, and no binding that nothing uses."""

from __future__ import annotations

import re
import tomllib
import unittest
from pathlib import Path

from manifests import manifest  # noqa: F401  for the tests that take it from here with UI_DEPS

ROOT = Path(__file__).resolve().parents[1]
UI_STDLIB = ROOT / "stdlib" / "UI"
UI_DEPS = ("Library.Core", "Library.Commands", "Library.Geometry", "Library.System", "Library.Image", "Library.UI")


class TestStdlibUiNative(unittest.TestCase):
    def test_no_code_in_c_and_no_binding_that_nothing_uses(self):
        # Zero native C/ObjC shim files under stdlib/UI.
        shims = [p for p in UI_STDLIB.rglob("*") if p.is_file() and p.suffix in (".c", ".h", ".m", ".mm")]
        self.assertEqual(shims, [], f"Native C/ObjC shims forbidden in stdlib/UI: {shims}")

        # Zero unused bound symbols in stdlib/UI/btrc.toml.
        manifest = tomllib.loads((UI_STDLIB / "btrc.toml").read_text())
        all_src = "\n".join(p.read_text() for p in UI_STDLIB.rglob("*.btrc"))
        unused: list[tuple[str, str]] = []
        for nb in manifest.get("native", {}).get("bindings", []):
            mod = nb["module"]
            for sym in nb.get("symbols", []):
                if "." in sym:
                    cls, sel = sym.lstrip("+-").split(".", 1)
                    fn = f"{cls}_{sel.rstrip(':').replace(':', '_')}"
                    fn_is = f"{cls}_is{sel[0].upper()}{sel[1:]}" if ":" not in sel else ""
                    used = bool(re.search(rf"\b{re.escape(fn)}\b", all_src)) or (
                        bool(fn_is) and bool(re.search(rf"\b{re.escape(fn_is)}\b", all_src))
                    )
                else:
                    used = bool(re.search(rf"\b{re.escape(sym)}\b", all_src))
                if not used:
                    unused.append((mod, sym))
        self.assertEqual(unused, [], f"Unused bound symbols in stdlib/UI/btrc.toml: {unused}")


if __name__ == "__main__":
    unittest.main()
