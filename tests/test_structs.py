"""Value `struct`s, `@align(N)`, `@derives`, `MemoryRange`/lock-free rings, interface
devirtualization, Salsa invalidation, and by-value C/ObjC struct FFI.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_structs
"""

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_bindings import make_package
from test_build import ROOT

sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build as run_build  # noqa: E402
from manifests import here  # noqa: E402


GEO_H = (
    "#ifndef GEO_H\n#define GEO_H\n"
    "typedef double CGFloat;\n"
    "typedef struct { CGFloat x; CGFloat y; } CGPoint;\n"
    "typedef struct { CGFloat width; CGFloat height; } CGSize;\n"
    "typedef struct { CGPoint origin; CGSize size; } CGRect;\n"
    "typedef CGRect NSRect;\n"
    "struct Vec2i { int x; int y; };\n"
    "static inline CGRect rect_inset(NSRect r, double dx, double dy) {\n"
    "    r.origin.x += dx; r.origin.y += dy; r.size.width -= 2.0 * dx; r.size.height -= 2.0 * dy; return r;\n}\n"
    "static inline CGPoint rect_center(CGRect r) {\n"
    "    CGPoint p = { r.origin.x + r.size.width * 0.5, r.origin.y + r.size.height * 0.5 }; return p;\n}\n"
    "static inline struct Vec2i vec_add(struct Vec2i a, struct Vec2i b) {\n"
    "    struct Vec2i out = { a.x + b.x, a.y + b.y }; return out;\n}\n#endif\n"
)
GEO_MANIFEST = (
    '[[native.bindings]]\nmodule = "ValRec.Geo"\nconventions = "c"\n'
    'header = ["geo.h"]\nsymbols = ["rect_inset", "rect_center", "vec_add"]\n'
)


def _build_and_run(tmp: Path, name: str, files: dict[str, str], target: str = "", native: bool = False) -> tuple:
    pkg = make_package(tmp, name, files)
    if native:
        pb = pkg / "btrc.toml"
        pb.write_text(pb.read_text().replace("[package]\n", "[package]\nnative = true\n"))
    store = tmp / "store"
    kw = {"target": target} if target else {}
    res = run_build(pkg, store, jobs=1, **kw)
    if res.diagnostics:
        return res, ""
    out = subprocess.check_output([res.executable], text=True, timeout=20).strip()
    return res, out


def _check_error(tmp: Path, name: str, files: dict[str, str], code: str) -> list[str]:
    pkg = make_package(tmp, name, files)
    res = run_build(pkg, tmp / "store", jobs=1, check_only=True)
    assert any(code in d for d in res.diagnostics), f"expected {code}, got {res.diagnostics}"
    return res.diagnostics


class Structs(unittest.TestCase):
    def test_salsa_incremental_invalidation_on_struct_edits(self):
        with tempfile.TemporaryDirectory(prefix="btrc-struct-inc-") as td:
            tmp = Path(td)
            store = tmp / "store"
            pkg = make_package(tmp, "IncStruct", {
                "Types.btrc": (
                    "@align(16)\npublic struct Item {\n\tpublic i64 x = 0;\n\tprivate i64 priv = 0;\n"
                    "\tpublic Item() {}\n\tpublic i64 read() { return self.x; }\n}\n"
                ),
                "Main.btrc": (
                    "import IncStruct.Types;\n"
                    "i64 checkPlain<T : plain>(T v) { return @alignOf<T>(); }\n"
                    "void main() {\n\tconst Item it = Item();\n\tItem mutIt = Item();\n"
                    "\tConsole.print(f\"{checkPlain(mutIt)},{it.read()}\");\n}\n"
                ),
            })
            (pkg / "btrc.toml").write_text((pkg / "btrc.toml").read_text().replace("[package]\n", "[package]\nnative = true\n"))
            r1 = run_build(pkg, store, jobs=1)
            self.assertEqual(r1.diagnostics, [], r1.diagnostics)
            self.assertEqual(subprocess.check_output([r1.executable], text=True).strip(), "16,0")

            # 1. Edit @align(16) -> @align(64): dependent Main must recompute @alignOf<Item>() == 64.
            (pkg / "Types.btrc").write_text(
                "@align(64)\npublic struct Item {\n\tpublic i64 x = 0;\n\tprivate i64 priv = 0;\n"
                "\tpublic Item() {}\n\tpublic i64 read() { return self.x; }\n}\n"
            )
            r2 = run_build(pkg, store, jobs=1)
            self.assertEqual(r2.diagnostics, [], r2.diagnostics)
            self.assertEqual(subprocess.check_output([r2.executable], text=True).strip(), "64,0")

            # 2. Change private field from i64 -> string: Item is no longer `plain`, Main must fail E0103.
            (pkg / "Types.btrc").write_text(
                "@align(64)\npublic struct Item {\n\tpublic i64 x = 0;\n\tprivate string priv = \"\";\n"
                "\tpublic Item() {}\n\tpublic i64 read() { return self.x; }\n}\n"
            )
            r3 = run_build(pkg, store, jobs=1, check_only=True)
            self.assertTrue(any("E0103" in d for d in r3.diagnostics), r3.diagnostics)

            # 3. Restore POD private field and mark `read` as `@mut`: calling on `const Item` must fail E0108.
            (pkg / "Types.btrc").write_text(
                "@align(64)\npublic struct Item {\n\tpublic i64 x = 0;\n\tprivate i64 priv = 0;\n"
                "\tpublic Item() {}\n\t@mut public i64 read() { self.x += 1; return self.x; }\n}\n"
            )
            r4 = run_build(pkg, store, jobs=1, check_only=True)
            self.assertTrue(any("E0108" in d for d in r4.diagnostics), r4.diagnostics)

    def test_by_value_c_and_objc_struct_ffi(self):
        with tempfile.TemporaryDirectory(prefix="btrc-valrec-") as td:
            tmp = Path(td)
            main = (
                "import ValRec.Geo;\nvoid main() {\n"
                "\tCGRect r2 = rect_inset(CGRect(CGPoint(10.0, 20.0), CGSize(100.0, 60.0)), 5.0, 10.0);\n"
                "\tCGPoint c = rect_center(r2);\n\tVec2i v = vec_add(Vec2i(3, 4), Vec2i(7, 8));\n"
                "\tCGRect z = CGRect();\n"
                "\tConsole.print(f\"{r2.origin.x},{r2.origin.y},{r2.size.width},{r2.size.height}|{c.x},{c.y}|{v.x},{v.y}|{z.size.width}\");\n}\n"
            )
            res, out = _build_and_run(tmp, "ValRec", {"geo.h": GEO_H, "btrc.toml": GEO_MANIFEST, "Main.btrc": main})
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out, "15,30,90,40|60,50|10,12|0")
            geo_c = next(p for p in (tmp / "ValRec" / "build").rglob("*Geo*.c")).read_text()
            self.assertNotIn("btrc__rec_alloc__", geo_c)
            self.assertIn("btrc__to_c__", geo_c)
            self.assertIn("btrc__from_c__", geo_c)

            # The module names the fields of a value.
            module = tmp / "ValRec" / "build" / "bindings" / here() / "ValRec.Geo.btrc"
            def fields():
                vec = module.read_text().partition("struct Vec2i {")[2].partition("}")[0]
                return re.findall(r"i32 (\w+) = ", vec)

            self.assertEqual(fields(), ["x", "y"])
            (tmp / "ValRec" / "geo.h").write_text(GEO_H.replace("struct Vec2i { int x; int y; }", "struct Vec2i { int x; int y; int z; }"))
            run_build(tmp / "ValRec", tmp / "store_ValRec", jobs=1)
            self.assertEqual(fields(), ["x", "y", "z"])

            # The binder makes a struct from the header, so a table with its fields is an error.
            _check_error(tmp, "ByHand", {"geo.h": GEO_H, "Main.btrc": "void main() {}\n", "btrc.toml": (
                '[[native.bindings]]\nmodule = "ByHand.Geo"\nconventions = "c"\nheader = ["geo.h"]\nsymbols = []\n'
                '[[native.bindings.records]]\nname = "P"\nc-type = "CGPoint"\n')}, "E0144")

            # Live macOS Objective-C NSValue CGRect (32-byte struct arg & return via objc_msgSend).
            if sys.platform == "darwin":
                objc_files = {
                    "btrc.toml": (
                        '[[native.bindings]]\nmodule = "ObjcRec.RectVal"\nconventions = "apple"\n'
                        'sdk-header = ["CoreGraphics/CGGeometry.h", "Foundation/NSGeometry.h"]\n'
                        'symbols = ["NSValue.valueWithRect:", "NSValue.rectValue"]\n'
                    ),
                    "Main.btrc": (
                        "import ObjcRec.RectVal;\nvoid main() {\n"
                        "\tNSValue? v = NSValue_valueWithRect(CGRect(CGPoint(12.5, 25.0), CGSize(800.0, 600.0)));\n"
                        "\tif (v != null) {\n\t\tCGRect got = NSValue_rectValue(v);\n"
                        "\t\tConsole.print(f\"{got.origin.x},{got.origin.y},{got.size.width},{got.size.height}\");\n\t}\n}\n"
                    ),
                }
                res_o, out_o = _build_and_run(tmp, "ObjcRec", objc_files, target="macos")
                self.assertEqual(res_o.diagnostics, [], res_o.diagnostics)
                self.assertEqual(out_o, "12.5,25,800,600")
                objc_c = next(p for p in (tmp / "ObjcRec" / "build").rglob("*RectVal*.c")).read_text()
                self.assertNotIn("btrc__rec_alloc__", objc_c)
                self.assertNotIn("NSInvocation", objc_c)
                self.assertIn("objc_msgSend", objc_c)


if __name__ == "__main__":
    unittest.main()
