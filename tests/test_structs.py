"""Value `struct`s, `@align(N)`, `@derives`, `MemoryRange`/lock-free rings, interface
devirtualization, Salsa invalidation, and by-value C/ObjC struct FFI.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_structs
"""

import hashlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_bindings import make_package
from test_build import ROOT

sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import build  # noqa: E402
from btrc.build import build as run_build  # noqa: E402
from manifests import here  # noqa: E402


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
    def test_pod_and_rc_structs_lifecycle_and_copy_semantics(self):
        with tempfile.TemporaryDirectory(prefix="btrc-struct-rc-") as td:
            tmp = Path(td)
            geom = """
public struct Vec2 {
	public f64 x = 0.0;
	public f64 y = 0.0;

	public f64 dot(Vec2 other) {
		return self.x * other.x + self.y * other.y;
	}
}

public struct Secret {
	public i64 pubVal;
	private i64 hidden;

	public static Secret make(i64 a, i64 b) {
		return Secret(a, b);
	}

	public i64 sum() {
		return self.pubVal + self.hidden;
	}
}

public struct Explicit {
	public i64 tag = 10;
	public i64 val;

	public Explicit(i64 v) {
		self.val = v;
	}
}
"""
            main = """
import PodRc.Geom;

class Tracker {
	public static i64 drops = 0;
	public string label;

	public Tracker(string label) {
		self.label = label;
	}

	~Tracker() {
		Tracker.drops += 1;
	}
}

class BoomError implements IError {
	public string text;
	public BoomError(string msg) { self.text = msg; }
	public string message() { return self.text; }
}

struct RcNode {
	public string name;
	public Tracker tr;
}

struct ThrowingRc {
	public Tracker first;
	public Tracker second;

	public ThrowingRc(bool boom) {
		self.first = Tracker("a");
		if (boom) {
			throw BoomError("boom");
		}
		self.second = Tracker("b");
	}
}

void main() {
	// Memberwise ctor: full, trailing defaults, named arguments, and value-copy independence.
	Vec2 a = Vec2(3.0, 4.0);
	Vec2 b = a;
	b.x = 10.0;
	Vec2 c = Vec2(y = 7.0, x = 2.0);
	Vec2 z = Vec2();
	Secret s = Secret.make(4, 5);
	Explicit ex = Explicit(99);

	// RC struct copy, reassignment, self-assignment, and partial-ctor cleanup on throw.
	{
		RcNode n1 = RcNode("hi", Tracker("t1"));
		RcNode n2 = n1;
		n1 = n1;
		n1.tr = n1.tr;
		n2 = RcNode("bye", Tracker("t2"));
		if (n1.name != "hi" || n2.name != "bye") {
			string.printLine("BAD");
		}
	}
	i64 dropsAfterScope = Tracker.drops;
	i64 caught = 0;
	try {
		ThrowingRc bad = ThrowingRc(true);
		string.printLine(bad.first.label);
	} catch (BoomError e) {
		caught = 1;
	}
	i64 dropsAfterThrow = Tracker.drops;
	string.printLine(f"{a.x},{b.x},{c.x},{c.y},{z.x},{a.dot(c)}|{s.sum()}|{ex.tag},{ex.val}|{dropsAfterScope},{caught},{dropsAfterThrow}");
}
"""
            res, out = _build_and_run(tmp, "PodRc", {"Geom.btrc": geom, "Main.btrc": main})
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out, "3,10,2,7,0,34|9|10,99|2,1,3")

            # Private field keeps synthesized memberwise constructor module-private (E0115).
            _check_error(tmp, "PrivCtor", {
                "Geom.btrc": geom,
                "Main.btrc": "import PrivCtor.Geom;\nvoid main() { Secret s = Secret(1, 2); }\n",
            }, "E0115")

            # Explicit constructor must initialize every field without a default (E0116).
            _check_error(tmp, "UnsetField", {
                "Main.btrc": "struct S { i64 a; i64 b; S(i64 x) { self.a = x; } }\nvoid main() { S s = S(1); }\n",
            }, "E0116")

    def test_mut_methods_properties_operators_statics_and_closures(self):
        with tempfile.TemporaryDirectory(prefix="btrc-struct-mut-") as td:
            tmp = Path(td)
            main = """
struct Inner {
	public i64 v;

	@mut public void bump(i64 d) {
		self.v += d;
	}
}

struct Rect {
	public static const i64 SCALE = 2;
	public static i64 created = 0;

	public Inner inner;
	public i64 w;
	public i64 h;

	public Rect(i64 v, i64 w, i64 h) {
		self.inner = Inner(v);
		self.w = w;
		self.h = h;
		Rect.created += 1;
	}

	@mut public void grow(i64 dw, i64 dh) {
		self.w += dw;
		self.h += dh;
	}

	public i64 area {
		get { return self.w * self.h; }
	}

	public i64 width {
		get { return self.w; }
		set { self.w = value; }
	}

	public i64 operator [](i64 i) {
		return i == 0 ? self.w : self.h;
	}

	@mut public void operator []=(i64 i, i64 val) {
		if (i == 0) {
			self.w = val;
		} else {
			self.h = val;
		}
	}

	public Rect operator +(Rect o) {
		return Rect(self.inner.v + o.inner.v, self.w + o.w, self.h + o.h);
	}

	public bool operator ==(Rect o) {
		return self.w == o.w && self.h == o.h;
	}

	public bool operator <(Rect o) {
		return self.area < o.area;
	}
}

void main() {
	Rect r = Rect(1, 3, 4);
	r.grow(2, 1);
	r.inner.bump(9);
	r.width = 6;
	r[1] = 7;
	Rect s = r + Rect(0, 1, 1);
	bool eq = (r == Rect(0, 6, 7));
	bool lt = (r < s);

	// Closure mutating outer struct local boxes it cleanly.
	Inner boxMe = Inner(5);
	var inc = () => {
		boxMe.v += 1;
		boxMe.bump(2);
	};
	inc();
	inc();

	string.printLine(f"{r.inner.v},{r.w},{r.h},{r.area},{s[0]},{s[1]}|{eq},{lt}|{Rect.SCALE},{Rect.created}|{boxMe.v}");
}
"""
            res, out = _build_and_run(tmp, "MutOps", {"Main.btrc": main})
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out, "10,6,7,42,7,8|true,true|2,4|11")

            # Rejection checks for mutability, rvalues, const, non-mut self, bound @mut, and by_ref capture.
            for tag, src, code in (
                ("rvalue_mut", "struct S { i64 x; @mut void inc() { self.x += 1; } }\nS mk() { return S(1); }\nvoid main() { mk().inc(); }\n", "E0108"),
                ("const_mut", "struct S { i64 x; @mut void inc() { self.x += 1; } }\nvoid main() { const S s = S(1); s.inc(); }\n", "E0108"),
                ("nonmut_self", "struct S { i64 x; void bad() { self.x = 2; } }\nvoid main() { S s = S(1); s.bad(); }\n", "E0108"),
                ("const_static", "struct S { static const i64 K = 1; }\nvoid main() { S.K = 2; }\n", "E0108"),
                ("bound_mut", "struct S { i64 x; @mut void inc() { self.x += 1; } }\nvoid main() { S s = S(1); var f = s.inc; }\n", "E0139"),
                ("cap_by_ref", "struct S { i64 x; @mut void bad() { var f = () => self.x; f(); } }\nvoid main() { S s = S(1); s.bad(); }\n", "E0108"),
                ("borrow_rc_param", "struct R { string s; @mut void set(string n) { self.s = n; } }\nvoid f(R r) { r.set(\"x\"); }\nvoid main() { f(R(\"a\")); }\n", "E0108"),
            ):
                with self.subTest(tag=tag):
                    _check_error(tmp, f"Err_{tag}", {"Main.btrc": src}, code)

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

	public bool operator ==(Key o) {
		return self.id == o.id && self.score == o.score;
	}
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

	string.printLine(f"{up},{pp},{rc.second}|{s1},{s2}|{vec.length},{negZeroHit},{chHit}|{boxed[0].toString()},{boxed[1].toString()},{optBox?.toString() || \"\"},{fmtDirect},{rtSum}");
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
import Library.Core.Concurrency.SpscRing;
import Library.Core.Concurrency.MpscRing;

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

	// Lock-free SpscRing & MpscRing carry POD structs directly.
	SpscRing<Sample> spsc = SpscRing<Sample>(8);
	bool ok1 = spsc.tryPush(Sample(10, 20));
	Sample? pop1 = spsc.tryPop();
	MpscRing<Sample> mpsc = MpscRing<Sample>(8);
	bool ok2 = mpsc.tryPush(Sample(30, 40));
	Sample? pop2 = mpsc.tryPop();

	string.printLine(f"{al},{alS}|{v[1].a},{v[1].b}|{raw.length},{asU64[0]},{asU64[1]}|{ok1},{pop1.left || 0},{ok2},{pop2.right || 0}");
}
"""
            res, out = _build_and_run(tmp, "AlignRings", {"Main.btrc": main}, native=True)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out, "64,4|33,44|128,100,200|true,10,true,40")

            # Verify @align(64) emits ISO C11 anonymous union + _Alignas(64) and aligned_alloc.
            main_c = next(p for p in (tmp / "AlignRings" / "build").rglob("*Main*.c")).read_text()
            self.assertIn("_Alignas(64)", main_c)
            self.assertIn("aligned_alloc", main_c)

            # Zero-copy CPU/GPU byte-layout parity: C11 sizeof/offsetof on Particle & AlignedCell matches GPU targets.
            lay_pkg = make_package(tmp, "CpuGpuLayout", {"Main.btrc": (
                "public struct Inner { public f32 a = 1.0; public f32 b = 2.0; }\n"
                "public struct Particle { public f32x3 pos; public f32 mass = 1.0; public Inner extra; }\n"
                "@align(64)\npublic struct AlignedCell { public u32 tag; public f32 val; }\n"
                "void main() {\n\tParticle p = Particle(f32x3(1.0, 2.0, 3.0), 4.0, Inner());\n"
                "\tAlignedCell c = AlignedCell(1, 2.0);\n\tstring.printLine(f\"{p.mass},{c.tag}\");\n}\n"
            )})
            lay_res = run_build(lay_pkg, tmp / "store_lay", jobs=1)
            self.assertEqual(lay_res.diagnostics, [], lay_res.diagnostics)
            lay_c = next(p for p in (lay_pkg / "build").rglob("*Main*.c")).read_text()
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
                ("weak_field", "class C {}\nstruct S { @weak C? c; }\nvoid main() {}\n", "E0140"),
                ("mut_class", "class C { i64 x = 0; @mut void f() { self.x = 1; } }\nvoid main() {}\n", "E0122"),
                ("mut_iface", "interface I { void f(); }\nstruct S implements I { i64 x = 0; @mut public void f() { self.x = 1; } }\nvoid main() {}\n", "E0131"),
                ("align_zero", "@align(0)\nstruct S { i64 x; }\nvoid main() {}\n", "E0122"),
                ("align_nonpow2", "@align(3)\nstruct S { i64 x; }\nvoid main() {}\n", "E0122"),
                ("align_huge", "@align(8192)\nstruct S { i64 x; }\nvoid main() {}\n", "E0122"),
                ("align_class", "@align(16)\nclass C {}\nvoid main() {}\n", "E0122"),
                ("same_ref", "struct S { i64 x; }\nvoid main() { S a = S(1); S b = S(1); bool z = (a === b); }\n", "E0106"),
                ("super_ctor", "struct S { i64 x; S() { super(); self.x = 1; } }\nvoid main() {}\n", "E0103"),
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
                    "\tstring.printLine(f\"{checkPlain(mutIt)},{it.read()}\");\n}\n"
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
            geo_h = (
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
            toml = (
                '[[native.bindings]]\nmodule = "ValRec.Geo"\nconventions = "c"\n'
                'header = ["geo.h"]\nsymbols = ["rect_inset", "rect_center", "vec_add"]\n'
                '[[native.bindings.records]]\nname = "CgPoint"\nc-type = "CGPoint"\nby-value = true\n'
                'fields = [{ name = "x", type = "f64", c-type = "CGFloat" }, { name = "y", type = "f64", c-type = "CGFloat" }]\n'
                '[[native.bindings.records]]\nname = "CgRect"\nc-type = "CGRect"\nby-value = true\n'
                'fields = [{ name = "origin", type = "CgPoint", c-type = "CGPoint" }, '
                '{ name = "size.width", btrc = "width", type = "f64", c-type = "CGFloat" }, '
                '{ name = "size.height", btrc = "height", type = "f64", c-type = "CGFloat" }]\n'
                '[[native.bindings.records]]\nname = "Vec2i"\nc-type = "struct Vec2i"\nby-value = true\n'
                'fields = [{ name = "x", type = "i32", c-type = "int" }, { name = "y", type = "i32", c-type = "int" }]\n'
            )
            main = (
                "import ValRec.Geo;\nvoid main() {\n"
                "\tCgRect r2 = rect_inset(CgRect(CgPoint(10.0, 20.0), 100.0, 60.0), 5.0, 10.0);\n"
                "\tCgPoint c = rect_center(r2);\n\tVec2i v = vec_add(Vec2i(3, 4), Vec2i(7, 8));\n"
                "\tCgRect z = CgRect();\n"
                "\tstring.printLine(f\"{r2.origin.x},{r2.origin.y},{r2.width},{r2.height}|{c.x},{c.y}|{v.x},{v.y}|{z.width}\");\n}\n"
            )
            res, out = _build_and_run(tmp, "ValRec", {"geo.h": geo_h, "btrc.toml": toml, "Main.btrc": main})
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out, "15,30,90,40|60,50|10,12|0")
            geo_c = next(p for p in (tmp / "ValRec" / "build").rglob("*Geo*.c")).read_text()
            self.assertNotIn("btrc__rec_alloc__", geo_c)
            self.assertIn("btrc__to_c__", geo_c)
            self.assertIn("btrc__from_c__", geo_c)

            # Lock digest hashes by-value fields (E0145 on edit).
            rep_path = tmp / "ValRec" / "build" / "bindings" / here() / "ValRec.Geo.report.json"
            dig = hashlib.sha256(rep_path.read_text().encode("utf-8")).hexdigest()
            (tmp / "ValRec" / "btrc.lock").write_text(f'[bindings]\n"ValRec.Geo" = "{dig}"\n')
            self.assertEqual(run_build(tmp / "ValRec", tmp / "store_ValRec", jobs=1).diagnostics, [])
            (tmp / "ValRec" / "btrc.toml").write_text(toml.replace('btrc = "width"', 'btrc = "w"'))
            r_lock = run_build(tmp / "ValRec", tmp / "store_ValRec", jobs=1)
            self.assertTrue(any("E0145" in d for d in r_lock.diagnostics), r_lock.diagnostics)

            # Misuse rejections on by-value records (E0144).
            for tag, bad_rec in (
                ("alloc", 'name = "P"\nc-type = "CGPoint"\nby-value = true\nalloc = true\nfields = [{ name = "x", type = "f64" }]\n'),
                ("cstr", 'name = "P"\nc-type = "CGPoint"\nby-value = true\nfields = [{ name = "x", kind = "cstr" }]\n'),
                ("empty", 'name = "P"\nc-type = "CGPoint"\nby-value = true\nfields = []\n'),
                ("nonbool", 'name = "P"\nc-type = "CGPoint"\nby-value = "yes"\nfields = [{ name = "x", type = "f64" }]\n'),
            ):
                with self.subTest(valrec_bad=tag):
                    bt = ('[[native.bindings]]\nmodule = "BadV.Geo"\nconventions = "c"\nheader = ["geo.h"]\n'
                          f'symbols = []\n[[native.bindings.records]]\n{bad_rec}')
                    _check_error(tmp, f"BadV_{tag}", {"geo.h": geo_h, "btrc.toml": bt, "Main.btrc": "void main() {}\n"}, "E0144")

            # Live macOS Objective-C NSValue CGRect (32-byte struct arg & return via objc_msgSend).
            if sys.platform == "darwin":
                objc_files = {
                    "my_rect.h": (
                        "typedef double CGFloat;\n"
                        "typedef struct { CGFloat x; CGFloat y; } CGPoint;\n"
                        "typedef struct { CGFloat width; CGFloat height; } CGSize;\n"
                        "typedef struct { CGPoint origin; CGSize size; } CGRect;\n"
                        "typedef CGRect NSRect;\n"
                    ),
                    "my_nsval.h": (
                        '#import <Foundation/Foundation.h>\n#include "my_rect.h"\n'
                        "@interface NSValue : NSObject\n+ (NSValue *)valueWithRect:(NSRect)rect;\n"
                        "- (NSRect)rectValue;\n@end\n"
                    ),
                    "btrc.toml": (
                        '[[native.bindings]]\nmodule = "ObjcRec.RectVal"\nconventions = "apple"\n'
                        'sdk-header = ["Foundation/NSObject.h"]\nheader = ["my_rect.h", "my_nsval.h"]\n'
                        'symbols = ["NSValue.valueWithRect:", "NSValue.rectValue"]\n'
                        '[[native.bindings.records]]\nname = "CgRect"\nc-type = "CGRect"\nby-value = true\n'
                        'fields = [{ name = "origin.x", btrc = "x", type = "f64", c-type = "CGFloat" }, '
                        '{ name = "origin.y", btrc = "y", type = "f64", c-type = "CGFloat" }, '
                        '{ name = "size.width", btrc = "width", type = "f64", c-type = "CGFloat" }, '
                        '{ name = "size.height", btrc = "height", type = "f64", c-type = "CGFloat" }]\n'
                    ),
                    "Main.btrc": (
                        "import ObjcRec.RectVal;\nvoid main() {\n"
                        "\tNSValue? v = NSValue_valueWithRect(CgRect(12.5, 25.0, 800.0, 600.0));\n"
                        "\tif (v != null) {\n\t\tCgRect got = NSValue_rectValue(v);\n"
                        "\t\tstring.printLine(f\"{got.x},{got.y},{got.width},{got.height}\");\n\t}\n}\n"
                    ),
                }
                res_o, out_o = _build_and_run(tmp, "ObjcRec", objc_files, target="macos")
                self.assertEqual(res_o.diagnostics, [], res_o.diagnostics)
                self.assertEqual(out_o, "12.5,25,800,600")
                objc_c = next(p for p in (tmp / "ObjcRec" / "build").rglob("*RectVal*.c")).read_text()
                self.assertNotIn("btrc__rec_alloc__", objc_c)
                self.assertNotIn("NSInvocation", objc_c)
                self.assertIn("objc_msgSend", objc_c)

    def test_migration_box_layout_order_dsp_bounds_and_plain_data_enum(self):
        with tempfile.TemporaryDirectory(prefix="btrc-struct-mig-") as td:
            tmp = Path(td)
            # Urgent Migration Bug #1: struct__box__ must live in `declarations` (after `btrc__object__`).
            res1, out1 = _build_and_run(tmp, "MigBox", {
                "A.btrc": "public struct S { public i64 x; }\n",
                "B.btrc": "import MigBox.A;\npublic class C { public i64 f(S? s = null) { if (s != null) { return s.x; } return 7; } }\n",
                "Main.btrc": (
                    "import MigBox.B;\n"
                    "i64 firstFn(C c) { return c.f(null); }\n"
                    "void main() { string.printLine(f\"{firstFn(C())}\"); }\n"
                ),
            })
            self.assertEqual(res1.diagnostics, [], res1.diagnostics)
            self.assertEqual(out1, "7")

            # Urgent Migration Bug #2: local value-struct field writes keep unrelated `Vector.length` bounds in `@dsp`.
            res2, out2 = _build_and_run(tmp, "MigDsp", {
                "Main.btrc": (
                    "struct V { public i64 x = 0; }\n"
                    "@dsp void updateOne(Vector<V> vs, i64 idx) {\n"
                    "\tif (idx >= 0 && idx < vs.length) {\n"
                    "\t\tV v = vs[idx];\n\t\tv.x = v.x + 1;\n\t\tvs[idx] = v;\n\t}\n}\n"
                    "@dsp void updateAll(Vector<V> vs) {\n"
                    "\tfor (i64 i = 0; i < vs.length; i += 1) {\n"
                    "\t\tV v = vs[i];\n\t\tv.x = v.x + 10;\n\t\tvs[i] = v;\n\t}\n}\n"
                    "void main() {\n"
                    "\tVector<V> vs = [V(1), V(2)];\n\tupdateOne(vs, 1);\n\tupdateAll(vs);\n"
                    "\tstring.printLine(f\"{vs[0].x},{vs[1].x}\");\n}\n"
                ),
            })
            self.assertEqual(res2.diagnostics, [], res2.diagnostics)
            self.assertEqual(out2, "11,13")

            # Soundness #2: sizedEnum with a 0 variant is `plain` and `structuralEq`, whereas
            # dataEnum (1-based tags) and non-zero sizedEnum are NOT `plain` (zero-init is invalid!).
            res3, out3 = _build_and_run(tmp, "PlainSizedEnum", {
                "Main.btrc": (
                    "import Library.Core.Collections.Array;\n"
                    "import Library.Core.MemoryRange;\nimport Library.Core.Concurrency.SpscRing;\n"
                    "enum Mode : u8 { Off = 0, On = 1 }\n"
                    "enum Code : i32 { A = 1, B = 2 }\n"
                    "struct Binding { public Mode mode = Mode.Off; public i32 slot = 0; }\n"
                    "struct Msg { public Code c = Code.A; }\n"
                    "void main() {\n"
                    "\tMemoryRange<Binding> mr = MemoryRange.allocate<Binding>(2);\n"
                    "\tmr[0] = Binding(Mode.On, 7);\n"
                    "\tSpscRing<Binding> ring = SpscRing<Binding>(4);\n"
                    "\tring.tryPush(mr[0]);\n\tBinding? popped = ring.tryPop();\n"
                    "\tArray<Binding> z = Array.zeroed<Binding>(2);\n"
                    "\tbool ok = popped != null && popped.mode == Mode.On && z[0].mode == Mode.Off;\n"
                    "\tbool eq = Msg(Code.A) == Msg(Code.A) && Msg(Code.A) != Msg(Code.B);\n"
                    "\tstring.printLine(f\"{ok},{eq},{popped != null ? popped.slot : -1}\");\n}\n"
                ),
            })
            self.assertEqual(res3.diagnostics, [], res3.diagnostics)
            self.assertEqual(out3, "true,true,7")
            # dataEnum (1-based tags) is NOT plain (zero-init would hit tag__ == 0 abort).
            _check_error(tmp, "DataEnumNotPlain", {
                "Main.btrc": (
                    "import Library.Core.Collections.Array;\n"
                    "enum Action { Key(i32 code), None }\n"
                    "void main() { Array<Action> z = Array.zeroed<Action>(1); }\n"
                ),
            }, "E010")
            # Struct holding a dataEnum is neither `plain` nor `plainStruct`.
            _check_error(tmp, "DataEnumStructNotPlain", {
                "Main.btrc": (
                    "import Library.Core.MemoryRange;\n"
                    "enum Action { Key(i32 code), None }\n"
                    "struct Binding { public Action act = Action.None; }\n"
                    "void main() { MemoryRange<Binding> mr = MemoryRange.allocate<Binding>(1); }\n"
                ),
            }, "E010")
            # sizedEnum without a 0 variant is NOT plain (zero-init would fabricate invalid variant 0).
            _check_error(tmp, "NonZeroSizedEnumNotPlain", {
                "Main.btrc": (
                    "import Library.Core.Collections.Array;\n"
                    "enum Code : i32 { A = 1, B = 2 }\n"
                    "void main() { Array<Code> z = Array.zeroed<Code>(1); }\n"
                ),
            }, "E010")
            # Struct holding a dataEnum does NOT derive structural `==`.
            _check_error(tmp, "EnumStructNotEq", {
                "Main.btrc": (
                    "enum Action { Key(i32 code), None }\n"
                    "struct Binding { public Action act = Action.None; }\n"
                    "void main() { bool same = Binding(Action.Key(1)) == Binding(Action.Key(2)); }\n"
                ),
            }, "E010")


if __name__ == "__main__":
    unittest.main()
