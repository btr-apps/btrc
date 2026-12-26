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

from test_bindings import main_source, make_package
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
    store = tmp / f"store_{name}"
    kw = {"target": target} if target else {}
    res = run_build(pkg, store, jobs=1, **kw)
    if res.diagnostics:
        return res, ""
    out = subprocess.check_output([res.executable], text=True, timeout=20).strip()
    return res, out


def _check_error(tmp: Path, name: str, files: dict[str, str], code: str) -> list[str]:
    pkg = make_package(tmp, name, files)
    res = run_build(pkg, tmp / f"store_{name}", jobs=1, check_only=True)
    assert any(code in d for d in res.diagnostics), f"expected {code}, got {res.diagnostics}"
    return res.diagnostics


class Structs(unittest.TestCase):
    def test_generics_empty_cycles_optionals_containers_and_interfaces(self):
        with tempfile.TemporaryDirectory(prefix="btrc-struct-gen-") as td:
            tmp = Path(td)
            main = """
struct Unit {}

struct Pair<A, B> {
	public A first;
	public B second;
}

struct Key {
	public i64 id;
	public f64 score;
}

struct CustomHash implements IHashable {
	public i64 n;

	public bool operator ==(CustomHash o) {
		return self.n == o.n;
	}

	public u64 hashCode() {
		return u64(self.n * 31);
	}
}

struct Span implements IIterable<i64>, IFormattable {
	public i64 lo;
	public i64 hi;

	public i64 length {
		get { return self.hi - self.lo; }
	}

	public i64 get(i64 index) {
		return self.lo + index;
	}

	public string toString() {
		return f"Span({self.lo}..{self.hi})";
	}
}

struct Label implements IFormattable {
	public i64 n;

	public string toString() {
		return f"L{self.n}";
	}
}

Label? optLabel(bool present) {
	return present ? Label(8) : null;
}

Pair<f32, string>? optPair(bool present) {
	return present ? Pair<f32, string>(2.5, "ok") : null;
}

@realtime
i64 sumSpanDirect(Span s) {
	i64 total = 0;
	for v in s {
		total += v;
	}
	return total;
}

i64 plainCheck<T : plain>(T v) {
	return 1;
}

void main() {
	Unit u = Unit();
	i64 up = plainCheck(u);
	Pair<f32, u32> pod = Pair<f32, u32>(1.5, 4);
	i64 pp = plainCheck(pod);
	Pair<f32, string> rc = Pair<f32, string>(2.5, "ok");

	// Optional<S> (POD & RC), read-through, and fallback.
	Pair<f32, string>? maybe = optPair(true);
	string s1 = maybe.second || "no";
	Pair<f32, string>? none = optPair(false);
	string s2 = none.second || "none";

	// Vector<S>, Map<K, S>, Map<S, V> (including -0.0 == +0.0 field hash & IHashable).
	Vector<Pair<f32, string>> vec = Vector<Pair<f32, string>>();
	vec.push(rc);
	vec.push(Pair<f32, string>(3.0, "two"));
	Map<Key, i64> m1 = Map<Key, i64>();
	m1[Key(1, 0.0)] = 77;
	i64 negZeroHit = m1[Key(1, -0.0)] || -1;
	Map<CustomHash, string> m2 = Map<CustomHash, string>();
	m2[CustomHash(9)] = "nine";
	string chHit = m2[CustomHash(9)] || "miss";

	// Dynamic interface boxing + @realtime devirtualized `for ... in` + `f"{label}"`.
	Vector<IFormattable> boxed = Vector<IFormattable>();
	boxed.push(Label(3));
	boxed.push(Span(1, 4));
	IFormattable? optBox = optLabel(true);
	string fmtDirect = f"{Label(5)}";
	i64 rtSum = sumSpanDirect(Span(1, 5));

	Console.print(f"{up},{pp},{rc.second}|{s1},{s2}|{vec.length},{negZeroHit},{chHit}|{boxed[0].toString()},{boxed[1].toString()},{optBox?.toString() || \"\"},{fmtDirect},{rtSum}");
}
"""
            res, out = _build_and_run(tmp, "GenIfc", {"Main.btrc": main})
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out, "1,1,ok|ok,none|2,77,nine|L3,Span(1..4),L8,L5,10")

            # RC generic struct Pair<f32, string> does NOT satisfy `plain`; Unit does NOT satisfy `gpuElement`.
            _check_error(tmp, "RcNotPlain", {
                "Main.btrc": "struct P<A, B> { A a; B b; }\nvoid f<T : plain>(T x) {}\nvoid main() { f(P<i64, string>(1, \"a\")); }\n",
            }, "E0103")
            _check_error(tmp, "EmptyNotGpu", {
                "Main.btrc": "struct Unit {}\n@gpu(compute) public void k(ReadBuffer<Unit> b) {}\n",
            }, "E0102")

            # Value-cycle rejections (E0134): direct, mutual, generic, and cross-module private field.
            for tag, files in (
                ("direct", {"Main.btrc": "struct A { A next; }\nvoid main() {}\n"}),
                ("mutual", {"Main.btrc": "struct A { B b; }\nstruct B { A a; }\nvoid main() {}\n"}),
                ("generic", {"Main.btrc": "struct Node<T> { Node<T> next; }\nvoid main() { Node<i64>? n = null; }\n"}),
                ("cross_priv", {
                    "ModA.btrc": "import Cyc_cross_priv.ModB;\npublic struct A { private B b; }\n",
                    "ModB.btrc": "import Cyc_cross_priv.ModA;\npublic struct B { private A a; }\n",
                    "Main.btrc": "import Cyc_cross_priv.ModA;\nvoid main() {}\n",
                }),
            ):
                with self.subTest(cycle=tag):
                    _check_error(tmp, f"Cyc_{tag}", files, "E0134")

    def test_align_memory_range_rings_and_misuse_errors(self):
        with tempfile.TemporaryDirectory(prefix="btrc-struct-align-") as td:
            tmp = Path(td)
            main = """
import Library.Core.Concurrency.SPSCRing;
import Library.Core.Concurrency.MPSCRing;

@align(64)
struct CacheLine {
	public u64 a;
	public u64 b;
}

struct Sample {
	public i32 left;
	public i32 right;
}

void main() {
	i64 al = @alignOf<CacheLine>();
	i64 alS = @alignOf<Sample>();

	// @align(64) works in Vector and MemoryRange.
	Vector<CacheLine> v = Vector<CacheLine>();
	v.push(CacheLine(11, 22));
	v.push(CacheLine(33, 44));

	MemoryRange<CacheLine> mr = MemoryRange.allocate<CacheLine>(2);
	mr[0] = CacheLine(100, 200);
	mr[1] = CacheLine(300, 400);
	MemoryRange<u8> raw = mr.asBytes();
	MemoryRange<u64> asU64 = raw.reinterpret<u64>();

	// Lock-free SPSCRing & MPSCRing carry POD structs directly.
	SPSCRing<Sample> spsc = SPSCRing<Sample>(8);
	bool ok1 = spsc.takeWriter().tryPush(Sample(10, 20));
	Sample? pop1 = spsc.takeReader().tryPop();
	MPSCRing<Sample> mpsc = MPSCRing<Sample>(8);
	bool ok2 = mpsc.tryPush(Sample(30, 40));
	Sample? pop2 = mpsc.takeReader().tryPop();

	Console.print(f"{al},{alS}|{v[1].a},{v[1].b}|{raw.length},{asU64[0]},{asU64[1]}|{ok1},{pop1.left || 0},{ok2},{pop2.right || 0}");
}
"""
            res, out = _build_and_run(tmp, "AlignRings", {"Main.btrc": main}, native=True)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out, "64,4|33,44|128,100,200|true,10,true,40")

            # Verify @align(64) emits ISO C11 anonymous union + _Alignas(64) and aligned_alloc.
            main_c = main_source(tmp / "AlignRings")
            self.assertIn("_Alignas(64)", main_c)
            self.assertIn("aligned_alloc", main_c)

            # Zero-copy CPU/GPU byte-layout parity: C11 sizeof/offsetof on Particle & AlignedCell matches GPU targets.
            lay_pkg = make_package(tmp, "CpuGpuLayout", {"Main.btrc": (
                "public struct Inner { public f32 a = 1.0; public f32 b = 2.0; }\n"
                "public struct Particle { public f32x3 pos; public f32 mass = 1.0; public Inner extra; }\n"
                "@align(64)\npublic struct AlignedCell { public u32 tag; public f32 val; }\n"
                "void main() {\n\tParticle p = Particle(f32x3(1.0, 2.0, 3.0), 4.0, Inner());\n"
                "\tAlignedCell c = AlignedCell(1, 2.0);\n\tConsole.print(f\"{p.mass},{c.tag}\");\n}\n"
            )})
            lay_res = run_build(lay_pkg, tmp / "store_lay", jobs=1)
            self.assertEqual(lay_res.diagnostics, [], lay_res.diagnostics)
            lay_c = main_source(lay_pkg)
            probe = (
                lay_c + "\n#include <stddef.h>\n"
                "_Static_assert(sizeof(CpuGpuLayout__Main__Inner) == 8, \"Inner size\");\n"
                "_Static_assert(offsetof(CpuGpuLayout__Main__Particle, pos) == 0, \"pos off\");\n"
                "_Static_assert(offsetof(CpuGpuLayout__Main__Particle, mass) == 16, \"mass off\");\n"
                "_Static_assert(offsetof(CpuGpuLayout__Main__Particle, extra) == 20, \"extra off\");\n"
                "_Static_assert(sizeof(CpuGpuLayout__Main__Particle) == 32, \"Particle size\");\n"
                "_Static_assert(_Alignof(CpuGpuLayout__Main__Particle) == 16, \"Particle align\");\n"
                "_Static_assert(sizeof(CpuGpuLayout__Main__AlignedCell) == 64, \"AlignedCell size\");\n"
                "_Static_assert(_Alignof(CpuGpuLayout__Main__AlignedCell) == 64, \"AlignedCell align\");\n"
            )
            cc = subprocess.run(["cc", "-std=c11", "-pedantic-errors", "-fsyntax-only", "-x", "c", "-"],
                                input=probe, capture_output=True, text=True, timeout=20)
            self.assertEqual(cc.returncode, 0, cc.stderr)

            # Misuse rejections across struct rules.
            for tag, src, code in (
                ("extends", "class Base {}\nstruct S extends Base {}\nvoid main() {}\n", "E0001"),
                ("abstract", "abstract struct S {}\nvoid main() {}\n", "E0122"),
                ("dtor", "struct S { ~S() {} }\nvoid main() {}\n", "E0103"),
                ("weak_opt", "struct S { i64 x; }\nclass C { @weak S? s; C() { self.s = null; } }\nvoid main() {}\n", "E0140"),
                ("mut_class", "class C { i64 x = 0; @mut void f() { self.x = 1; } }\nvoid main() {}\n", "E0122"),
                ("mut_iface", "interface I { void f(); }\nstruct S implements I { i64 x = 0; @mut public void f() { self.x = 1; } }\nvoid main() {}\n", "E0131"),
                ("align_zero", "@align(0)\nstruct S { i64 x; }\nvoid main() {}\n", "E0122"),
                ("align_nonpow2", "@align(3)\nstruct S { i64 x; }\nvoid main() {}\n", "E0122"),
                ("align_huge", "@align(8192)\nstruct S { i64 x; }\nvoid main() {}\n", "E0122"),
                ("align_class", "@align(16)\nclass C {}\nvoid main() {}\n", "E0122"),
                ("same_ref", "struct S { i64 x; }\nvoid main() { S a = S(1); S b = S(1); bool z = (a === b); }\n", "E0106"),
                ("super_ctor", "struct S { i64 x; S() { super(); self.x = 1; } }\nvoid main() {}\n", "E0103"),
                ("too_few", "struct S { i64 x; i64 y; }\nvoid main() { S s = S(1); }\n", "E0103: 'S.S' takes 2 arguments, not 1"),
            ):
                with self.subTest(misuse=tag):
                    _check_error(tmp, f"Bad_{tag}", {"Main.btrc": src}, code)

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
