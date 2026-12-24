"""Round-1 soundness, language-ergonomics, GPU struct, and by-value FFI regression tests.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_structs_more
"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_bindings import make_package
from test_build import ROOT
from test_gpu import (
    find_oracle,
    in_sandbox,
    verify_cuda_syntax,
    verify_dxil,
    verify_dxil_live,
    verify_metal_live,
    verify_spirv,
)
from test_structs import _build_and_run, _check_error

sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build as run_build  # noqa: E402
from manifests import manifest  # noqa: E402


def _gpu_pkg(tmp: Path, name: str, src: str) -> tuple[Path, Path]:
    pkg = tmp / name
    pkg.mkdir()
    (pkg / "btrc.toml").write_text(manifest(name))
    (pkg / "Kernels.btrc").write_text(src)
    return pkg, tmp / f"store_{name}"


class StructsRound1(unittest.TestCase):
    def test_soundness_union_order_o2_elision_boxed_rc_lvalues_const_and_single_eval(self):
        with tempfile.TemporaryDirectory(prefix="btrc-s-r1-") as td:
            tmp = Path(td)
            # A1: C11 anonymous union puts `struct {` before `_Alignas` so `{ 0 }` zeroes all RC fields at -O2.
            pkg_o2 = make_package(tmp, "RcO2", {
                "Main.btrc": (
                    "struct PairRc {\n\tpublic string a = \"\";\n\tpublic string b = \"\";\n"
                    "\tpublic PairRc(bool boom) {\n\t\tself.a = \"ok\";\n\t\tif (boom) { throw Error(\"bad\"); }\n"
                    "\t\tself.b = \"done\";\n\t}\n}\n"
                    "void main() {\n"
                    "\tstring msg = \"none\";\n"
                    "\ttry { PairRc p = PairRc(true); msg = p.a; } catch (Error e) { msg = e.message(); }\n"
                    "\tPairRc ok = PairRc(false);\n"
                    "\tstring.printLine(f\"{msg}|{ok.a}:{ok.b}\");\n}\n"
                ),
            })
            r_o2 = run_build(pkg_o2, tmp / "store_RcO2", jobs=1, profile="release")
            self.assertEqual(r_o2.diagnostics, [], r_o2.diagnostics)
            self.assertEqual(subprocess.check_output([r_o2.executable], text=True, timeout=20).strip(), "bad|ok:done")
            o2_c = next(p for p in (pkg_o2 / "build").rglob("*Main*.c")).read_text()
            pair_layout = o2_c.split("struct RcO2__Main__PairRc {")[1].split("\n};")[0]
            self.assertLess(pair_layout.index("struct {"), pair_layout.index("_Alignas("))

            # A2 + A3 + A10 + C1 + C2 + C3: list-escaping boxStruct, captured+mutated RC struct,
            # single-eval synthesized memberwise ctor, auto-properties, zero-alloc f"{s}", public @sizeOf/@alignOf.
            res, out = _build_and_run(tmp, "R1Core", {
                "Main.btrc": (
                    "public struct Label implements IFormattable {\n"
                    "\tpublic i64 id = 0;\n"
                    "\tpublic string toString() { return f\"L:{self.id}\"; }\n}\n"
                    "string takeFmt(IFormattable x) { return x.toString(); }\n"
                    "struct Inner {\n\tpublic i64 n = 0;\n\t@mut public void bump(i64 d) { self.n += d; }\n}\n"
                    "struct RcBox {\n\tpublic string s = \"a\";\n\tpublic Inner inner = Inner(5);\n}\n"
                    "class Counter { public static i64 calls = 0; }\n"
                    "i64 nextVal() { Counter.calls += 1; return Counter.calls * 10; }\n"
                    "struct Once { public i64 x = nextVal(); }\n"
                    "public struct AutoBox {\n"
                    "\tpublic f64 x { get; set; }\n"
                    "\tpublic f64 y { get; set; } = 3.0;\n}\n"
                    "@align(64)\npublic struct Aligned64 { public i64 a = 1; public i64 b = 2; }\n"
                    "string fmtDirect(Label lb) { return f\"{lb}\"; }\n"
                    "void main() {\n"
                    "\tIFormattable x = Label(5);\n"
                    "\tstring a = takeFmt(x);\n"
                    "\tVector<IFormattable> v = [x];\n"
                    "\tstring b = v[0].toString();\n"
                    "\tRcBox box = RcBox(\"init\", Inner(5));\n"
                    "\tvar mut = () => { box.s = \"next\"; box.inner.bump(3); };\n"
                    "\tmut();\n"
                    "\tOnce o1 = Once(42);\n\ti64 c1 = Counter.calls;\n"
                    "\tOnce o2 = Once();\n\ti64 c2 = Counter.calls;\n"
                    "\tAutoBox ab1 = AutoBox(1.5);\n\tAutoBox ab2 = AutoBox(2.0, 4.5);\n\tab1.y = 9.0;\n"
                    "\tstring direct = fmtDirect(Label(7));\n"
                    "\ti64 sz = @sizeOf<AutoBox>();\n\ti64 al = @alignOf<Aligned64>();\n"
                    "\tstring.printLine(f\"{a}|{b}|{box.s}:{box.inner.n}|{o1.x}:{c1}:{o2.x}:{c2}|"
                    "{ab1.x},{ab1.y},{ab2.y}|{direct}|{sz},{al}\");\n}\n"
                ),
            })
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out, "L:5|L:5|next:8|42:0:10:1|1.5,9,4.5|L:7|16,64")
            main_c = next(p for p in (tmp / "R1Core" / "build").rglob("*Main*.c")).read_text()
            fn_body = main_c.split("fmtDirect(")[1].split("\n}\n")[0]
            self.assertNotIn("Label__box__new__", fn_body)

            # A4 + C5: reject function-backed `@lvalue` receivers and mutating borrowed POD struct params (`E0108`).
            common = (
                "public struct Rect {\n\tpublic f64 width = 1.0;\n"
                "\t@mut public void scale(f64 k) { self.width = self.width * k; }\n}\n"
                "public class Holder {\n\tRect _r = Rect(2.0);\n"
                "\tpublic Rect rectProp {\n\t\tget { return self._r; }\n\t\tset { self._r = value; }\n\t}\n"
                "\tpublic Rect readonlyProp { get { return self._r; } }\n}\n"
            )
            for tag, body in (
                ("vec_mut", "void main() { Vector<Rect> v = [Rect(1.0)]; v[0].scale(2.0); }\n"),
                ("vec_field", "void main() { Vector<Rect> v = [Rect(1.0)]; v[0].width = 5.0; }\n"),
                ("prop_mut", "void main() { Holder h = Holder(); h.rectProp.scale(2.0); }\n"),
                ("ro_prop_mut", "void main() { Holder h = Holder(); h.readonlyProp.scale(2.0); }\n"),
                ("pod_param_field", "void bad(Rect r) { r.width = 9.0; }\nvoid main() {}\n"),
                ("pod_param_mut", "void bad(Rect r) { r.scale(2.0); }\nvoid main() {}\n"),
            ):
                with self.subTest(mut_reject=tag):
                    _check_error(tmp, f"MutBad_{tag}", {"Main.btrc": common + body}, "E0108")

            # A9: pure POD memberwise ctors in `const`/`static const` + mutable `static`; reject explicit/effectful ctors.
            res_c, out_c = _build_and_run(tmp, "ConstStruct", {
                "Main.btrc": (
                    "const f64 K = 2.0;\n"
                    "public struct Pt {\n\tpublic f64 x = 0.0;\n\tpublic f64 y = 0.0;\n"
                    "\tpublic static const Pt ZERO = Pt(0.0, 0.0);\n"
                    "\tpublic static const f64 N = 4.0;\n"
                    "\tpublic static const Pt SCALED = Pt(K, Pt.N);\n"
                    "\tpublic static Pt cur = Pt.ZERO;\n}\n"
                    "const Pt MOD = Pt(1.0, 3.0);\n"
                    "class Holder { public static Pt saved = MOD; }\n"
                    "void main() {\n"
                    "\tPt.cur = Pt(Pt.SCALED.x + Holder.saved.x, Pt.SCALED.y + Holder.saved.y);\n"
                    "\tstring.printLine(f\"{Pt.cur.x},{Pt.cur.y}\");\n}\n"
                ),
            })
            self.assertEqual(res_c.diagnostics, [], res_c.diagnostics)
            self.assertEqual(out_c, "3,7")
            _check_error(tmp, "BadExplicitConst", {
                "Main.btrc": (
                    "struct Impure {\n\tpublic i64 x = 0;\n"
                    "\tpublic Impure(i64 v) { self.x = v + 1; }\n}\n"
                    "const Impure BAD = Impure(1);\nvoid main() {}\n"
                ),
            }, "E0118")

    def test_aligned_heap_objects_windows_alloc_hashing_unboxing_and_structural_eq(self):
        with tempfile.TemporaryDirectory(prefix="btrc-s-r1b-") as td:
            tmp = Path(td)
            # A6: `@align(64)` struct inside class, closure capture, captureCell, interface box, and boundMethodValue.
            align_src = (
                "@align(64)\npublic struct Line implements IFormattable {\n"
                "\tpublic i64 a = 1;\n\tpublic i64 b = 2;\n"
                "\tpublic i64 sum(i64 k) { return self.a + self.b + k; }\n"
                "\tpublic string toString() { return f\"{self.a},{self.b}\"; }\n}\n"
                "class Wrap { public Line line = Line(10, 20); }\n"
                "void main() {\n"
                "\tWrap w = Wrap();\n"
                "\tLine byVal = Line(3, 4);\n"
                "\tLine byMut = Line(5, 6);\n"
                "\tvar f1 = () => byVal.sum(1);\n"
                "\tvar f2 = () => { byMut.a += 2; return byMut.a + byMut.b; };\n"
                "\tvar bm = byVal.sum;\n"
                "\tVector<IFormattable> boxed = Vector<IFormattable>();\n\tboxed.push(byVal);\n"
                "\tstring.printLine(f\"{w.line.sum(0)}|{f1()}|{f2()}|{bm(2)}|{boxed[0].toString()}\");\n}\n"
            )
            res_a, out_a = _build_and_run(tmp, "AlignHeap", {"Main.btrc": align_src})
            self.assertEqual(res_a.diagnostics, [], res_a.diagnostics)
            self.assertEqual(out_a, "30|8|13|9|3,4")
            win_pkg = make_package(tmp, "AlignWin", {"Main.btrc": align_src})
            run_build(win_pkg, tmp / "store_AlignWin", jobs=1, target="windows")
            win_c = next(p for p in (win_pkg / "build").rglob("*Main*.c")).read_text()
            self.assertIn("_aligned_malloc", win_c)
            self.assertIn("_aligned_free", win_c)
            self.assertNotIn("aligned_alloc", win_c)
            self.assertNotIn("\tfree(object);", win_c)

            # C4 + C6 + C8: complete struct hashing (string/Vec3/Mat3 + zero-box IHashable in Map),
            # `Array.zeroed<S>`, `as S?` struct unboxing (POD + RC + null), and structural `==` / `!=` / `IEquatable`.
            res_eq, out_eq = _build_and_run(tmp, "HashEqUnbox", {
                "Main.btrc": (
                    "import Library.Core.Collections.Array;\n"
                    "struct Pt { public f64 x = 0.0; public f64 y = 0.0; }\n"
                    "struct CustomEq {\n\tpublic i64 x = 0;\n"
                    "\tpublic bool operator ==(CustomEq o) { return (self.x / 10) == (o.x / 10); }\n}\n"
                    "struct RichKey {\n\tpublic string tag;\n\tpublic f32x3 pos;\n\tpublic f32x3x3 rot;\n"
                    "\tpublic bool operator ==(RichKey o) { return self.tag == o.tag && self.pos == o.pos && self.rot == o.rot; }\n}\n"
                    "struct FastKey implements IHashable {\n\tpublic i64 id;\n"
                    "\tpublic u64 hashCode() { return u64(self.id * 17 + 3); }\n}\n"
                    "struct Label implements IFormattable {\n\tpublic i64 n;\n\tpublic string toString() { return f\"{self.n}\"; }\n}\n"
                    "struct Other implements IFormattable {\n\tpublic i64 n;\n\tpublic string toString() { return f\"{self.n}\"; }\n}\n"
                    "struct RcLabel implements IFormattable {\n\tpublic string s;\n\tpublic string toString() { return self.s; }\n}\n"
                    "void main() {\n"
                    "\tf64 nan = 0.0 / 0.0;\n"
                    "\tbool eq1 = Pt(1.0, 2.0) == Pt(1.0, 2.0);\n"
                    "\tbool eq2 = Pt(1.0, 2.0) != Pt(1.0, 3.0);\n"
                    "\tbool eq3 = Pt(-0.0, 0.0) == Pt(0.0, -0.0);\n"
                    "\tbool eq4 = Pt(nan, 1.0) != Pt(nan, 1.0);\n"
                    "\tbool eq5 = CustomEq(11) == CustomEq(19);\n"
                    "\tVector<Pt> pts = [Pt(1.0, 2.0), Pt(3.0, 4.0)];\n"
                    "\tbool hasPt = pts.contains(Pt(3.0, 4.0));\n"
                    "\tMap<Pt, string> ptMap = Map<Pt, string>();\n\tptMap[Pt(1.0, 2.0)] = \"hit\";\n"
                    "\tMap<RichKey, i64> rm = Map<RichKey, i64>();\n"
                    "\tRichKey rk1 = RichKey(\"a\", f32x3(1.0, 2.0, 3.0), f32x3x3(1.0));\n"
                    "\tRichKey rk2 = RichKey(\"b\", f32x3(1.0, 2.0, 3.0), f32x3x3(1.0));\n"
                    "\trm[rk1] = 77; rm[rk2] = 88;\n"
                    "\tMap<FastKey, string> fm = Map<FastKey, string>();\n\tfm[FastKey(5)] = \"fast\";\n"
                    "\tArray<Pt> arr = Array.zeroed<Pt>(3);\n"
                    "\tIFormattable f = Label(9);\n"
                    "\tLabel? lb = f as Label?;\n\tOther? ot = f as Other?;\n"
                    "\tIFormattable? nilF = null;\n\tLabel? nilLb = nilF as Label?;\n"
                    "\tIFormattable rf = RcLabel(\"hi\");\n\tRcLabel? rlb = rf as RcLabel?;\n"
                    "\ti64 lbN = lb != null ? lb.n : -1;\n\tstring rlbS = rlb != null ? rlb.s : \"no\";\n"
                    "\tstring? ptOpt = ptMap.get(Pt(1.0, 2.0));\n\tstring ptv = ptOpt != null ? ptOpt : \"no\";\n"
                    "\ti64? r1 = rm.get(rk1);\n\ti64 rv1 = r1 != null ? r1 : 0;\n"
                    "\ti64? r2 = rm.get(rk2);\n\ti64 rv2 = r2 != null ? r2 : 0;\n"
                    "\tstring? fmOpt = fm.get(FastKey(5));\n\tstring fmv = fmOpt != null ? fmOpt : \"no\";\n"
                    "\tstring.printLine(f\"{eq1},{eq2},{eq3},{eq4},{eq5},{hasPt}|{ptv}|{rv1},{rv2}|{fmv}|"
                    "{arr[2].x}|{lbN},{ot == null},{nilLb == null},{rlbS}\");\n}\n"
                ),
            })
            self.assertEqual(res_eq.diagnostics, [], res_eq.diagnostics)
            self.assertEqual(out_eq, "true,true,true,true,true,true|hit|77,88|fast|0|9,true,true,hi")
            # Zero heap boxing for FastKey in Map<FastKey, string>!
            map_c = next(p for p in (tmp / "HashEqUnbox" / "build").rglob("*Map*.c")).read_text()
            box_lines = [ln.strip() for ln in map_c.splitlines() if "FastKey__box__new__" in ln]
            self.assertTrue(all(ln.startswith("HashEqUnbox__Main__FastKey__box__ *") and ln.endswith(";")
                                for ln in box_lines), box_lines)
            self.assertIn("FastKey__hash__(", map_c)
            main_eq_c = next(p for p in (tmp / "HashEqUnbox" / "build").rglob("*Main*.c")).read_text()
            self.assertNotIn("FastKey__box__new__", main_eq_c.split("static void main__(void)")[1])
            # Non-POD struct (holding an object) does NOT auto-derive IEquatable.
            _check_error(tmp, "ObjStructNoEq", {
                "Main.btrc": "class Obj {}\nstruct Wrap { public Obj o; }\nvoid main() { bool b = Wrap(Obj()) == Wrap(Obj()); }\n",
            }, "E010")

    def test_gpu_round1_dxil_layout_mut_calls_write_buffer_and_edge_cases(self):
        with tempfile.TemporaryDirectory(prefix="btrc-gpu-r1-") as td:
            tmp = Path(td)
            src = (
                "public struct Inner { public f32 a = 1.0; public f32 b = 2.0; }\n"
                "public struct Particle {\n\tpublic f32x3 pos;\n\tpublic f32 mass = 1.0;\n\tpublic Inner extra;\n"
                "\tpublic static const Particle ORIGIN = Particle(f32x3(0.0, 0.0, 0.0), 1.0, Inner(1.0, 2.0));\n"
                "\t@mut public f32 step(f32 dt = 0.5) {\n"
                "\t\tself.pos = self.pos + f32x3(dt, 0.0, 0.0);\n\t\tself.mass = self.mass + dt;\n\t\treturn self.mass;\n\t}\n"
                "\t@mut public void add(f32 d) { self.mass = self.mass + d; }\n}\n"
                "public struct Transform { public f32x3x3 basis; public f32 scale = 1.0; }\n"
                "public struct Flags { public bool hit = false; public f32 t = 0.0; }\n"
                "public struct Unit {}\n"
                "u32 nextIdx(u32 i) { return i + 1; }\n"
                "f32 mutScalarParam(f32 x, f32 k = 2.0) { x = x * k; return x; }\n"
                "@gpu(compute)\n"
                "public void advance(ReadBuffer<Transform> xforms, ReadWriteBuffer<Particle> state, "
                "WriteBuffer<Particle> out, Particle pParam, f32 dt) {\n"
                "\tu32 i = Gpu.globalId().x;\n"
                "\tFlags fl = Flags(true, dt);\n\tUnit u = Unit();\n"
                "\tTransform xf = xforms[i];\n"
                "\tParticle p = Particle.ORIGIN;\n"
                "\tif (p == pParam || !(p != pParam)) { p.pos = matmul(xf.basis, pParam.pos) * xf.scale; }\n"
                "\tif (state[i].step(dt) > 0.0) { p.add(mutScalarParam(fl.t)); }\n"
                "\tf32 both = state[i].step() + state[i].step(dt);\n"
                "\tstate[nextIdx(i)].add(both);\n"
                "\tstate[i].add(state[i + 1].step(dt));\n"
                "\tif (u == Unit()) { p.mass = p.mass + both; }\n"
                "\tout[i] = p;\n}\n"
            )
            pkg, store = _gpu_pkg(tmp, "GpuR1", src)
            naga = find_oracle("/nix/store/*naga*/bin/naga")
            spv_val = find_oracle("/nix/store/*spirv-tools*/bin/spirv-val")
            llvm_dis = find_oracle("/nix/store/*llvm*/bin/llvm-dis")
            for tgt in ("metal", "wgsl", "cuda", "spirv", "dxil"):
                with self.subTest(gpu_r1=tgt):
                    res = run_build(pkg, store, jobs=1, target=tgt)
                    self.assertEqual(res.diagnostics, [], f"{tgt}: {res.diagnostics}")
                    out = res.outputs[0]
                    if tgt == "metal":
                        msl = Path(out).read_text()
                        # Single-eval: `auto mptr_q` emits `nextIdx(btrc_q, i)` exactly once (zero `decltype`).
                        self.assertEqual(msl.count("nextIdx(btrc_q, i)"), 1)
                        self.assertNotIn("decltype", msl)
                        verify_metal_live(out, ("GpuR1_qKernels_qadvance",))
                    elif tgt == "wgsl":
                        wgsl = Path(out).read_text()
                        self.assertEqual(wgsl.count("nextIdx(i)"), 1)
                        self.assertIn("var<storage, read> GpuR1_qKernels_qadvance_qb3: GpuR1_qKernels_qParticle;", wgsl)
                        if naga and not in_sandbox():
                            p = subprocess.run([naga, out], capture_output=True, text=True, timeout=20)
                            self.assertEqual(p.returncode, 0, f"{p.stderr}\n---\n{wgsl}")
                    elif tgt == "cuda":
                        cu = Path(out).read_text()
                        self.assertEqual(cu.count("nextIdx(i)"), 1)
                        verify_cuda_syntax(out)
                    elif tgt == "spirv":
                        info = verify_spirv(Path(out).read_bytes())
                        offs = [ops[3] for op, ops in info["ops"] if op == 72 and len(ops) >= 4 and ops[2] == 35]
                        strides = {ops[2] for op, ops in info["ops"] if op == 71 and len(ops) >= 3 and ops[1] == 6}
                        self.assertTrue({0, 16, 20, 48}.issubset(set(offs)), offs)
                        self.assertTrue({32, 64}.issubset(strides), strides)
                        if spv_val and not in_sandbox():
                            p = subprocess.run([spv_val, "--target-env", "vulkan1.2", out], capture_output=True, text=True)
                            self.assertEqual(p.returncode, 0, p.stderr)
                    else:
                        raw = Path(out).read_bytes()
                        bc = verify_dxil(raw)["bc"]
                        verify_dxil_live(raw, bc)
                        if llvm_dis and not in_sandbox():
                            p = subprocess.run([llvm_dis, "-o", "-"], input=bc, capture_output=True, timeout=20)
                            self.assertEqual(p.returncode, 0, p.stderr)
                            ir = p.stdout.decode()
                            # Exact DXIL 0-copy layouts: Particle (<4 x float>, float, Inner, [4 x i8] = 32B)
                            # and Transform ([3 x <4 x float>], float, [12 x i8] = 64B).
                            self.assertIn("<{ <4 x float>, float, <{ float, float }>, [4 x i8] }>", ir)
                            self.assertIn("<{ [3 x <4 x float>], float, [12 x i8] }>", ir)

            # A8: WriteBuffer<S> rejects reads, field reads, partial field writes, and `@mut` calls (`E0108`).
            wb_head = (
                "public struct P {\n\tpublic f32 x = 0.0;\n\tpublic f32 y = 0.0;\n"
                "\t@mut public void bump() { self.x = self.x + 1.0; }\n}\n"
            )
            for tag, stmt in (
                ("read", "P p = o[0];"),
                ("field_read", "f32 a = o[0].x;"),
                ("field_write", "o[0].x = 1.0;"),
                ("mut_call", "o[0].bump();"),
            ):
                with self.subTest(wb_bad=tag):
                    bp, bs = _gpu_pkg(tmp, f"WbBad_{tag}",
                                      wb_head + f"@gpu(compute) public void k(WriteBuffer<P> o) {{ {stmt} }}\n")
                    r = run_build(bp, bs, jobs=1, target="spirv")
                    self.assertTrue(any("E0108" in d for d in r.diagnostics), r.diagnostics)

            # A11: GPU `staticField` fails truthfully with `E0143` (not silent drop or `E0900`).
            sf_pkg, sf_store = _gpu_pkg(
                tmp, "GpuStaticField",
                "public struct S { public static f32 g = 1.0; public f32 x = 0.0; }\n"
                "@gpu(compute) public void k(ReadWriteBuffer<f32> o) { o[0] = S.g; }\n",
            )
            for tgt in ("metal", "wgsl", "spirv", "dxil"):
                with self.subTest(gpu_static=tgt):
                    r_sf = run_build(sf_pkg, sf_store, jobs=1, target=tgt)
                    self.assertTrue(any("E0143" in d for d in r_sf.diagnostics), f"{tgt}: {r_sf.diagnostics}")

    def test_by_value_ffi_soundness_const_ptr_and_out_params(self):
        with tempfile.TemporaryDirectory(prefix="btrc-ffi-r1-") as td:
            tmp = Path(td)
            geo_h = (
                "typedef struct { double x; double y; } CGPoint;\n"
                "typedef struct { double width; double height; } CGSize;\n"
                "typedef struct { CGPoint origin; CGSize size; } CGRect;\n"
                "static inline double rect_area_val(const CGRect r) { return r.size.width * r.size.height; }\n"
                "static inline double rect_area_ptr(const CGRect *r) { return r->size.width * r->size.height; }\n"
                "static inline void rect_make_out(double x, double y, double w, double h, CGRect *out) {\n"
                "\tout->origin.x = x; out->origin.y = y; out->size.width = w; out->size.height = h;\n}\n"
            )
            # Out-of-order declaration (CgRect BEFORE CgPoint!) + `const T`, `const T *`, and `T *` out-param.
            toml = (
                '[[native.bindings]]\nmodule = "ValPtr.Geo"\nconventions = "c"\nheader = ["geo.h"]\n'
                'symbols = ["rect_area_val", "rect_area_ptr", "rect_make_out"]\n'
                '[[native.bindings.records]]\nname = "CgRect"\nc-type = "CGRect"\nby-value = true\n'
                'fields = [{ name = "origin", type = "CgPoint", c-type = "CGPoint" }, '
                '{ name = "size.width", btrc = "width", type = "f64", c-type = "double" }, '
                '{ name = "size.height", btrc = "height", type = "f64", c-type = "double" }]\n'
                '[[native.bindings.records]]\nname = "CgPoint"\nc-type = "CGPoint"\nby-value = true\n'
                'fields = [{ name = "x", type = "f64", c-type = "double" }, { name = "y", type = "f64", c-type = "double" }]\n'
            )
            main = (
                "import ValPtr.Geo;\nvoid main() {\n"
                "\tCgRect r = rect_make_out(2.0, 3.0, 4.0, 5.0);\n"
                "\tf64 a1 = rect_area_val(r);\n\tf64 a2 = rect_area_ptr(r);\n"
                "\tstring.printLine(f\"{r.origin.x},{r.origin.y},{r.width},{r.height}|{a1}|{a2}\");\n}\n"
            )
            res, out = _build_and_run(tmp, "ValPtr", {"geo.h": geo_h, "btrc.toml": toml, "Main.btrc": main})
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out, "2,3,4,5|20|20")

            # A12: reject non-C convention, handle name collision, and indirect mutual cycle `A -> B -> A` (`E0144`).
            cyc_h = "typedef struct B B;\ntypedef struct A { int x; } A;\nstruct B { int y; };\n"
            col_h = "typedef struct Foo { int x; } Foo;\nvoid use_foo(Foo *f);\n"
            for tag, files in (
                ("non_c_conv", {
                    "btrc.toml": (
                        '[[native.bindings]]\nmodule = "BadJ.J"\nconventions = "android"\n'
                        'class = ["java.lang.Object"]\nsymbols = []\n'
                        '[[native.bindings.records]]\nname = "P"\nc-type = "P"\nby-value = true\n'
                        'fields = [{ name = "x", type = "i32" }]\n'
                    ),
                    "Main.btrc": "void main() {}\n",
                }),
                ("handle_collision", {
                    "col.h": col_h,
                    "btrc.toml": (
                        '[[native.bindings]]\nmodule = "BadCol.C"\nconventions = "c"\nheader = ["col.h"]\n'
                        'symbols = ["use_foo"]\n'
                        '[[native.bindings.records]]\nname = "Foo"\nc-type = "Foo"\nby-value = true\n'
                        'fields = [{ name = "x", type = "i32", c-type = "int" }]\n'
                    ),
                    "Main.btrc": "void main() {}\n",
                }),
                ("mutual_cycle", {
                    "cyc.h": cyc_h,
                    "btrc.toml": (
                        '[[native.bindings]]\nmodule = "BadCyc.C"\nconventions = "c"\nheader = ["cyc.h"]\n'
                        'symbols = []\n'
                        '[[native.bindings.records]]\nname = "RecA"\nc-type = "A"\nby-value = true\n'
                        'fields = [{ name = "b", type = "RecB", c-type = "B" }]\n'
                        '[[native.bindings.records]]\nname = "RecB"\nc-type = "B"\nby-value = true\n'
                        'fields = [{ name = "a", type = "RecA", c-type = "A" }]\n'
                    ),
                    "Main.btrc": "void main() {}\n",
                }),
            ):
                with self.subTest(valrec_sound=tag):
                    _check_error(tmp, f"BadVR_{tag}", files, "E0144")

    def test_round2_structural_eq_static_init_inline_ctor_generic_iface_and_hashing(self):
        with tempfile.TemporaryDirectory(prefix="btrc-r2-core-") as td:
            tmp = Path(td)
            main = (
                "import Library.Core.IHashable;\n\n"
                "const f32x2 BASE_V = f32x2(1.5, 2.5);\n\n"
                "struct CustomId {\n"
                "\tpublic i64 id = 0;\n\tpublic i64 tag = 0;\n"
                "\tpublic bool operator ==(CustomId o) { return self.id == o.id; }\n"
                "}\n\n"
                "struct OuterCustom {\n"
                "\tpublic CustomId c = CustomId(0, 0);\n"
                "\tpublic bool operator ==(OuterCustom o) { return self.c == o.c; }\n"
                "}\n\n"
                "struct VecBox {\n"
                "\tpublic f32x2 v = f32x2(0.0, 0.0);\n"
                "\tpublic static const VecBox C = VecBox(BASE_V);\n"
                "\tpublic static VecBox cur = VecBox(BASE_V);\n"
                "}\n\n"
                "struct InlPt {\n"
                "\tpublic i64 x = 0;\n\tpublic i64 y = 0;\n"
                "\t@inline public InlPt(i64 x, i64 y = 10) {\n"
                "\t\tif (x < 0) { self.x = 0; self.y = y; return; }\n"
                "\t\tself.x = x; self.y = y;\n\t}\n"
                "}\n\n"
                "struct InlRc {\n"
                "\tpublic string label = \"\";\n"
                "\t@inline public InlRc(string label) { self.label = label; }\n"
                "}\n\n"
                "interface IBox<T> { T get(); }\n"
                "struct Holder<A> implements IBox<A> {\n"
                "\tpublic A val;\n\tpublic A get() { return self.val; }\n"
                "}\n"
                "interface IShow { i64 show(i64 x); }\n"
                "struct MyShow implements IShow {\n"
                "\tpublic T id<T>(T x) { return x; }\n"
                "\tpublic i64 show(i64 x) { return self.id<i64>(x) + 1; }\n"
                "}\n\n"
                "enum Edit { Insert(i64 pos, string text), Clear }\n"
                "enum Tag : u8 { A = 0, B = 1 }\n\n"
                "struct RichKey {\n"
                "\tpublic string? title = null;\n"
                "\tpublic i64? opt = null;\n"
                "\tpublic Tag? tag = null;\n"
                "\tpublic (i64, string) pair = (0, \"\");\n"
                "\tpublic Edit edit = Edit.Clear;\n"
                "\tpublic bool operator ==(RichKey o) {\n"
                "\t\tstring? t1 = self.title;\n\t\tstring? t2 = o.title;\n"
                "\t\tif ((t1 == null) != (t2 == null)) { return false; }\n"
                "\t\tif (t1 != null && t2 != null && t1 != t2) { return false; }\n"
                "\t\ti64? o1 = self.opt;\n\t\ti64? o2 = o.opt;\n"
                "\t\tif ((o1 == null) != (o2 == null)) { return false; }\n"
                "\t\tif (o1 != null && o2 != null && o1 != o2) { return false; }\n"
                "\t\tTag? g1 = self.tag;\n\t\tTag? g2 = o.tag;\n"
                "\t\tif ((g1 == null) != (g2 == null)) { return false; }\n"
                "\t\tif (g1 != null && g2 != null && g1 != g2) { return false; }\n"
                "\t\tvar (a0, a1) = self.pair;\n\t\tvar (b0, b1) = o.pair;\n"
                "\t\tif (a0 != b0 || a1 != b1) { return false; }\n"
                "\t\tswitch (self.edit) {\n"
                "\t\t\tcase Edit.Clear:\n"
                "\t\t\t\tswitch (o.edit) { case Edit.Clear: return true; default: return false; }\n"
                "\t\t\tcase Edit.Insert(p1, s1):\n"
                "\t\t\t\tswitch (o.edit) { case Edit.Insert(p2, s2): return p1 == p2 && s1 == s2; default: return false; }\n"
                "\t\t}\n"
                "\t}\n"
                "}\n\n"
                "void main() {\n"
                "\tbool oc = OuterCustom(CustomId(1, 10)) == OuterCustom(CustomId(1, 20));\n"
                "\tVecBox vb = VecBox.cur;\n"
                "\tInlPt p1 = InlPt(-5);\n\tInlPt p2 = InlPt(3, 4);\n"
                "\tInlRc rc = InlRc(\"ok\");\n"
                "\tIBox<i64> bx = Holder<i64>(41);\n\tIShow sh = MyShow();\n\ti64 cid = sh.show(bx.get());\n"
                "\tMap<RichKey, i64> m = Map<RichKey, i64>();\n"
                "\tRichKey k1 = RichKey(\"a\", 1, Tag.A, (7, \"x\"), Edit.Insert(2, \"hi\"));\n"
                "\tRichKey k2 = RichKey(\"a\", 1, Tag.A, (7, \"x\"), Edit.Insert(2, \"yo\"));\n"
                "\tRichKey k3 = RichKey(null, null, null, (7, \"x\"), Edit.Clear);\n"
                "\tm[k1] = 100;\n\tm[k2] = 200;\n\tm[k3] = 300;\n"
                "\tRichKey k1Copy = RichKey(\"a\" + \"\", 1, Tag.A, (7, \"x\" + \"\"), Edit.Insert(2, \"h\" + \"i\"));\n"
                "\tbool hdiff = @hashWith<IHashable>(k1) != @hashWith<IHashable>(k2)\n"
                "\t\t&& @hashWith<IHashable>(k1) != @hashWith<IHashable>(k3);\n"
                "\ti64 v1 = m[k1Copy] || -1;\n\ti64 v2 = m[k2] || -1;\n\ti64 v3 = m[k3] || -1;\n"
                "\tstring.printLine(f\"{oc}|{vb.v.x},{VecBox.C.v.y}|{p1.x},{p1.y},{p2.x},{p2.y},{rc.label}|{cid}|{v1},{v2},{v3},{hdiff}\");\n"
                "}\n"
            )
            res, out = _build_and_run(tmp, "R2Core", {"Main.btrc": main}, native=True)
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out, "true|1.5,2.5|0,10,3,4,ok|42|100,200,300,true")
            c_text = next((tmp / "R2Core" / "build").rglob("*Main*.c")).read_text()
            self.assertIn("static inline R2Core__Main__InlPt R2Core__Main__InlPt__InlPt", c_text)

            # Soundness #1: OuterAuto wrapping CustomId (custom `operator ==`) must NOT bypass it.
            _check_error(tmp, "R2NestedCustomEq", {
                "Main.btrc": (
                    "struct CustomId { public i64 id = 0; public i64 tag = 0;\n"
                    "\tpublic bool operator ==(CustomId o) { return self.id == o.id; } }\n"
                    "struct OuterAuto { public CustomId c = CustomId(0, 0); }\n"
                    "void main() { bool same = OuterAuto(CustomId(1, 10)) == OuterAuto(CustomId(1, 20)); }\n"
                ),
            }, "E010")
            # Soundness #6: f16/bf16 rejected in static fields (direct, nested, and subexpression).
            for tag, body in (
                ("static_f16", "struct S { public static f16 h = f16(1.0); } void main() {}"),
                ("static_f16_struct", "struct H { public f16 h = f16(1.0); public static H g = H(f16(1.0)); } void main() {}"),
                ("static_f16_cast", "struct S { public static f32 x = f32(f16(1.0)); } void main() {}"),
            ):
                with self.subTest(static_init=tag):
                    _check_error(tmp, f"R2_{tag}", {"Main.btrc": body + "\n"}, "E01")
            # Compare #1: `@inline` on heap class constructor rejected with E0122.
            _check_error(tmp, "R2InlineClassCtor", {
                "Main.btrc": "class C { @inline public C() {} } void main() { C c = C(); }\n",
            }, "E0122")

    def test_round2_bounds_soundness_and_regressions(self):
        with tempfile.TemporaryDirectory(prefix="btrc-r2-bounds-") as td:
            tmp = Path(td)
            # Soundness #5a: mutating a local value struct inside a short-circuit condition invalidates
            # its proven length bound (must NOT rewrite `r.get(i)` to `getUnchecked`).
            bad_src = (
                "struct LocalBuf {\n"
                "\tpublic i64 count = 2;\n"
                "\t@get public i64 length() { return self.count; }\n"
                "\t@proven(index < length => getUnchecked)\n"
                "\tpublic i64 get(i64 index) {\n"
                "\t\tif (index < 0 || index >= self.count) { throw IndexError(index, self.count); }\n"
                "\t\treturn index;\n\t}\n"
                "\t@dsp public i64 getUnchecked(i64 index) { return 999; }\n"
                "\t@mut public bool clear() { self.count = 0; return true; }\n"
                "}\n"
                "void main() {\n"
                "\tLocalBuf a = LocalBuf(2);\n\ti64 r1 = -1;\n\ti64 i = 1;\n"
                "\ttry {\n"
                "\t\tif (i >= 0 && i < a.length) {\n"
                "\t\t\tfor (i64 k = 0; k < 2; k = k + 1) {\n"
                "\t\t\t\tif (k == 1) { r1 = a.get(i); }\n"
                "\t\t\t\ta.count = 0;\n\t\t\t}\n\t\t}\n"
                "\t}\n\tcatch (IndexError e) { r1 = -7; }\n"
                "\tLocalBuf b = LocalBuf(2);\n\ti64 r2 = -1;\n"
                "\ttry { if (i >= 0 && i < b.length && b.clear()) { r2 = b.get(i); } }\n"
                "\tcatch (IndexError e) { r2 = -8; }\n"
                "\tstring.printLine(f\"{r1},{r2}\");\n}\n"
            )
            res, out = _build_and_run(tmp, "R2BoundsSound", {"Main.btrc": bad_src})
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out, "-7,-8")

            # Soundness #5b & #5c: `v[i]` fast path and non-`@mut` plain struct methods preserve `length` under `@dsp`/`@realtime`.
            good_src = (
                "struct Color {\n"
                "\tpublic f32 r = 0.0;\n\tpublic f32 g = 0.0;\n\tpublic f32 b = 0.0;\n"
                "\t@dsp public f32 luminance() { return self.r * 0.25 + self.g * 0.5 + self.b * 0.25; }\n"
                "}\n"
                "@dsp i64 patchZero(Vector<i64> v, i64 i) {\n"
                "\tif (i >= 0 && i < v.length && v[i] == 0) { v[i] = 7; return v[i]; }\n"
                "\treturn -1;\n}\n"
                "@realtime f32 totalLum(Vector<Color> cs) {\n"
                "\tf32 s = 0.0;\n"
                "\tfor (i64 i = 0; i < cs.length; i = i + 1) {\n"
                "\t\tf32 l = cs[i].luminance();\n\t\ts = s + l + cs[i].r;\n\t}\n"
                "\treturn s;\n}\n"
                "void main() {\n"
                "\tVector<i64> v = [1, 0, 3];\n"
                "\ti64 got = patchZero(v, 1);\n"
                "\tVector<Color> cs = [Color(2.0, 2.0, 2.0), Color(4.0, 4.0, 4.0)];\n"
                "\tstring.printLine(f\"{got},{v[1]},{totalLum(cs)}\");\n}\n"
            )
            res2, out2 = _build_and_run(tmp, "R2BoundsRt", {"Main.btrc": good_src})
            self.assertEqual(res2.diagnostics, [], res2.diagnostics)
            self.assertEqual(out2, "7,7,12")

    def test_round2_gpu_nested_mut_sizeof_alignof_nested_align64_and_generic_structs(self):
        with tempfile.TemporaryDirectory(prefix="btrc-r2-gpu-") as td:
            tmp = Path(td)
            src = (
                "public struct CustomId {\n"
                "\tpublic u32 id = 0;\n\tpublic u32 tag = 0;\n"
                "\tpublic bool operator ==(CustomId o) { return self.id == o.id; }\n"
                "}\n"
                "public struct OuterCustom {\n"
                "\tpublic CustomId c = CustomId(0, 0);\n"
                "\tpublic bool operator ==(OuterCustom o) { return self.c == o.c; }\n"
                "}\n"
                "@align(64) public struct AlignedCell {\n"
                "\tpublic f32 a = 0.0;\n\tpublic f32 b = 0.0;\n"
                "\t@mut public f32 step(f32 d) { self.a = self.a + d; return self.a; }\n"
                "}\n"
                "public struct OuterAligned {\n"
                "\tpublic f32 tag = 0.0;\n\tpublic AlignedCell cell = AlignedCell(1.0, 2.0);\n"
                "}\n"
                "public struct Pair<A, B> { public A first; public B second; }\n"
                "@gpu(compute)\n"
                "public void k(ReadWriteBuffer<AlignedCell> cells, ReadWriteBuffer<OuterAligned> outers,\n"
                "              ReadWriteBuffer<Pair<f32x3, f32>> pairs, AlignedCell cfg) {\n"
                "\tu32 i = Gpu.globalId().x;\n"
                "\t// Nested `@mut` on the same buffer element: inner `step` writes before outer loads.\n"
                "\tf32 v = cells[i].step(cells[i].step(cfg.a));\n"
                "\tOuterAligned oa = outers[i];\n"
                "\tif (OuterCustom(CustomId(i, 1)) == OuterCustom(CustomId(i, 2))) { oa.tag = v; }\n"
                "\touters[i] = oa;\n"
                "\tPair<f32x3, f32> pr = pairs[i];\n"
                "\tPair<f32x3, f32> upd = Pair<f32x3, f32>(pr.first + f32x3(v, 0.0, 0.0), pr.second + 1.0);\n"
                "\tpairs[i] = upd;\n}\n"
            )
            pkg, store = _gpu_pkg(tmp, "GpuR2", src)
            naga = find_oracle("/nix/store/*naga*/bin/naga")
            spv_val = find_oracle("/nix/store/*spirv-tools*/bin/spirv-val")
            llvm_dis = find_oracle("/nix/store/*llvm*/bin/llvm-dis")
            for tgt in ("metal", "wgsl", "cuda", "spirv", "dxil"):
                with self.subTest(gpu_r2=tgt):
                    res = run_build(pkg, store, jobs=1, target=tgt)
                    self.assertEqual(res.diagnostics, [], f"{tgt}: {res.diagnostics}")
                    out = res.outputs[0]
                    if tgt == "metal":
                        verify_metal_live(out, ("GpuR2_qKernels_qk",))
                    elif tgt == "wgsl":
                        wgsl = Path(out).read_text()
                        self.assertIn("@align(64) @size(64) cell:", wgsl)
                        if naga and not in_sandbox():
                            p = subprocess.run([naga, out], capture_output=True, text=True, timeout=20)
                            self.assertEqual(p.returncode, 0, f"{p.stderr}\n---\n{wgsl}")
                    elif tgt == "cuda":
                        verify_cuda_syntax(out)
                    elif tgt == "spirv":
                        info = verify_spirv(Path(out).read_bytes())
                        offs = {ops[3] for op, ops in info["ops"] if op == 72 and len(ops) >= 4 and ops[2] == 35}
                        strides = {ops[2] for op, ops in info["ops"] if op == 71 and len(ops) >= 3 and ops[1] == 6}
                        self.assertIn(64, offs)
                        self.assertIn(128, strides)
                        self.assertIn(32, strides)
                        if spv_val and not in_sandbox():
                            p = subprocess.run([spv_val, "--target-env", "vulkan1.2", out],
                                               capture_output=True, text=True, timeout=20)
                            self.assertEqual(p.returncode, 0, p.stderr)
                    elif tgt == "dxil":
                        raw = Path(out).read_bytes()
                        bc = verify_dxil(raw)["bc"]
                        verify_dxil_live(raw, bc)
                        if llvm_dis and not in_sandbox():
                            p = subprocess.run([llvm_dis, "-o", "-"], input=bc, capture_output=True, timeout=20)
                            self.assertEqual(p.returncode, 0, p.stderr)
                            ir = p.stdout.decode()
                            self.assertIn("<{ float, float, [56 x i8] }>", ir)
                            self.assertIn("<{ float, [60 x i8], <{ float, float, [56 x i8] }> }>", ir)

            # Compare #3: GPU `@sizeOf<T>()` and `@alignOf<T>()` across Metal, CUDA, SPIR-V, DXIL (E0143 on WGSL).
            sz_src = (
                "@align(64) public struct AlignedCell { public f32 a = 0.0; public f32 b = 0.0; }\n"
                "public struct OuterAligned { public f32 tag = 0.0; public AlignedCell cell = AlignedCell(0.0, 0.0); }\n"
                "@gpu(compute)\n"
                "public void sizes(ReadWriteBuffer<i64> out) {\n"
                "\tout[0] = @sizeOf<AlignedCell>();\n\tout[1] = @alignOf<AlignedCell>();\n"
                "\tout[2] = @sizeOf<OuterAligned>();\n\tout[3] = @alignOf<OuterAligned>();\n}\n"
            )
            sz_pkg, sz_store = _gpu_pkg(tmp, "GpuSizes", sz_src)
            for tgt in ("metal", "cuda", "spirv", "dxil"):
                with self.subTest(gpu_sizes=tgt):
                    res = run_build(sz_pkg, sz_store, jobs=1, target=tgt)
                    self.assertEqual(res.diagnostics, [], f"{tgt}: {res.diagnostics}")
                    out = res.outputs[0]
                    if tgt == "metal":
                        verify_metal_live(out, ("GpuSizes_qKernels_qsizes",))
                    elif tgt == "cuda":
                        verify_cuda_syntax(out)
                    elif tgt == "spirv":
                        verify_spirv(Path(out).read_bytes())
                        if spv_val and not in_sandbox():
                            p = subprocess.run([spv_val, "--target-env", "vulkan1.2", out],
                                               capture_output=True, text=True, timeout=20)
                            self.assertEqual(p.returncode, 0, p.stderr)
                    elif tgt == "dxil":
                        raw = Path(out).read_bytes()
                        bc = verify_dxil(raw)["bc"]
                        verify_dxil_live(raw, bc)
                        if llvm_dis and not in_sandbox():
                            p = subprocess.run([llvm_dis, "-o", "-"], input=bc, capture_output=True, timeout=20)
                            self.assertEqual(p.returncode, 0, p.stderr)
                            ir = p.stdout.decode()
                            self.assertIn("i64 64", ir)
                            self.assertIn("i64 128", ir)
            wgsl_sz = run_build(sz_pkg, sz_store, jobs=1, target="wgsl")
            self.assertTrue(any("E0143" in d for d in wgsl_sz.diagnostics), wgsl_sz.diagnostics)

    def test_round3_final_gate(self):
        with tempfile.TemporaryDirectory(prefix="btrc-r3-final-") as td:
            tmp = Path(td)
            # 1. Soundness #1 (`bounds.py` devirtualize_inline & apply_assigns): escaping boxed value
            # struct with `@inline` interface method must NOT devirtualize to a by-value struct call.
            inline_iface = (
                "interface IShow { i64 show(); }\n"
                "struct Val implements IShow {\n"
                "\tpublic i64 x;\n"
                "\t@inline public i64 show() { return self.x; }\n"
                "}\n"
                "interface IRead<T> { T read(); }\n"
                "struct Box<U> implements IRead<U> {\n"
                "\tpublic U v;\n"
                "\t@inline public U read() { return self.v; }\n"
                "}\n"
                "void takeShow(IShow s) {}\n"
                "void takeRead(IRead<i64> r) {}\n"
                "void main() {\n"
                "\tIShow s = Val(42); takeShow(s);\n"
                "\tIRead<i64> r = Box<i64>(99); takeRead(r);\n"
                "\tIShow loc = Val(7);\n"
                "\tstring.printLine(f\"{s.show()}|{r.read()}|{loc.show()}\");\n"
                "}\n"
            )
            res, out = _build_and_run(tmp, "R3EscInline", {"Main.btrc": inline_iface})
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out, "42|99|7")

            # 2. Soundness #2 (`intervals.constant` / `layout.static_node_ok`): valid C11 staticField
            # initializers compile & run under `-pedantic-errors`, while runtime helper calls and
            # `const` / `static const` aliases of them are rejected cleanly with `E0118`.
            valid_static = (
                "enum Color : i32 { Red = 0, Green = 1 }\n"
                "const f32x2 BASE_V = f32x2(1.5, 2.5);\n"
                "const i64 SCALAR_K = (1 + 2) * 3 - 4;\n"
                "const f32x4 MOD_V2 = f32x4(1.0) + f32x4(2.0);\n"
                "struct Pt { public i64 x; public i64 y; }\n"
                "const bool MOD_EQ = Pt(1, 2) == Pt(1, 2);\n"
                "struct GoodStatic {\n"
                "\tpublic static i64 a = SCALAR_K;\n"
                "\tpublic static bool b = true && !false;\n"
                "\tpublic static i32 n = i32(10);\n"
                "\tpublic static f64 f = f64(5);\n"
                "\tpublic static i64 t = true ? 7 : 8;\n"
                "\tpublic static i64 sz = @sizeOf<Pt>();\n"
                "\tpublic static i64 al = @alignOf<Pt>();\n"
                "\tpublic static Color col = Color.Green;\n"
                "\tpublic static f32x2 v = BASE_V;\n"
                "\tpublic static f32x4 v4 = f32x4(1.0);\n"
                "\tpublic static f32x4x4 m4 = f32x4x4(1.0);\n"
                "\tpublic static Pt pt = Pt(3, 4);\n"
                "}\n"
                "void main() {\n"
                "\tbool ok = GoodStatic.b && MOD_EQ && MOD_V2.x == 3.0 && GoodStatic.col == Color.Green;\n"
                "\tstring.printLine(f\"{GoodStatic.a}|{GoodStatic.n}|{GoodStatic.t}|{GoodStatic.sz}|{GoodStatic.al}|{GoodStatic.v.x}|{GoodStatic.pt.x}|{ok}\");\n"
                "}\n"
            )
            res, out = _build_and_run(tmp, "R3GoodStatic", {"Main.btrc": valid_static})
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out, "5|10|7|16|8|1.5|3|true")

            bad_statics = [
                ("vec_add", "struct S { public static f32x4 g = f32x4(1.0, 2.0, 3.0, 4.0) + f32x4(1.0, 2.0, 3.0, 4.0); }\n"),
                ("struct_eq", "struct P { public i64 x; }\nstruct S { public static bool eq = P(1) == P(1); }\n"),
                ("float_narrow", "struct S { public static i32 n = i32(f32(3.5)); }\n"),
                ("dot", "struct S { public static f32 d = dot(f32x2(1.0, 2.0), f32x2(3.0, 4.0)); }\n"),
                ("sqrt", "struct S { public static f32 s = sqrt(4.0); }\n"),
                ("ternary_struct", "struct P { public i64 x; }\nstruct S { public static P p = true ? P(1) : P(2); }\n"),
                ("default_arg", "struct P { public i64 x = 1; public i64 y = 2; }\nstruct S { public static P p = P(10); }\n"),
                ("const_vec_alias",
                 "const f32x4 V2 = f32x4(1.0) + f32x4(2.0);\nstruct S { public static f32x4 g = V2; }\n"),
                ("const_eq_alias",
                 "struct P { public i64 x; }\nconst bool EQ = P(1) == P(1);\nstruct S { public static bool b = EQ; }\n"),
                ("const_chained_narrow",
                 "const f32 F = 1.5;\nconst i32 N = i32(F);\nconst i32 N2 = N;\nstruct S { public static i32 n = N2; }\n"),
                ("static_const_eq",
                 "struct P { public i64 x; }\nstruct S { public static const bool EQ = P(1) == P(1); }\n"),
            ]
            for label, src in bad_statics:
                with self.subTest(bad_static=label):
                    _check_error(tmp, f"R3Bad_{label}", {"Main.btrc": src + "\nvoid main() {}\n"}, "E0118")

            # Cross-module non-C-constant `const` flowing into `staticField` must also fail with `E0118`.
            _check_error(tmp, "R3XMod", {
                "A.btrc": "public const f32 F = 1.5;\npublic const i32 BAD = i32(F);\n",
                "Main.btrc": "import R3XMod.A;\nstruct S { public static i32 n = BAD; }\nvoid main() {}\n",
            }, "E0118")

            # 3. Soundness #3 (`spirv.btrd`): 0-arg struct method (`f32 P.getX()`) and 1-arg free fn
            # (`f32 helper(P p)`) plus 0-arg `@mut void reset()` share deduplicated `OpTypeFunction` IDs.
            spv_src = (
                "public struct P {\n"
                "\tpublic f32 x = 0.0;\n"
                "\tpublic f32 getX() { return self.x; }\n"
                "\t@mut public void reset() { self.x = 0.0; }\n"
                "}\n"
                "f32 helper(P p) { return p.x + 1.0; }\n"
                "@gpu(compute)\n"
                "public void k(ReadWriteBuffer<P> buf) {\n"
                "\tu32 i = Gpu.globalId().x;\n"
                "\tP cur = buf[i];\n"
                "\tf32 v = cur.getX() + helper(cur);\n"
                "\tcur.reset();\n"
                "\tcur.x = v;\n"
                "\tbuf[i] = cur;\n"
                "}\n"
            )
            pkg, store = _gpu_pkg(tmp, "SpvFnDedup", spv_src)
            res = run_build(pkg, store, jobs=1, target="spirv")
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            out = res.outputs[0]
            info = verify_spirv(Path(out).read_bytes())
            ft_sigs = [tuple(ops[1:]) for op, ops in info["ops"] if op == 33]
            self.assertEqual(len(ft_sigs), len(set(ft_sigs)), f"duplicate OpTypeFunction: {ft_sigs}")
            spv_val = find_oracle("/nix/store/*spirv-tools*/bin/spirv-val")
            if spv_val and not in_sandbox():
                p = subprocess.run([spv_val, "--target-env", "vulkan1.2", out],
                                   capture_output=True, text=True, timeout=20)
                self.assertEqual(p.returncode, 0, p.stderr)

            # 4. Sign-off #1 (`Types.instance`): `add_protocols` runs before `resolve_rc` so a
            # generic RC struct holding `Box<Node<T>>?` where `Box<T : IEquatable>` resolves RC
            # properly (no UAF on drop / copy!).
            rec_rc = (
                "class Box<T : IEquatable> {\n"
                "\tpublic T item;\n"
                "\tpublic Box(T item) { self.item = item; }\n"
                "}\n"
                "struct Node<T> {\n"
                "\tpublic Box<Node<T>>? next = null;\n"
                "\tpublic i64 val = 0;\n"
                "\tpublic bool operator ==(Node<T> other) { return self.val == other.val; }\n"
                "}\n"
                "Node<i64> makeNode() {\n"
                "\tNode<i64> leaf = Node<i64>(null, 7);\n"
                "\tBox<Node<i64>> b = Box<Node<i64>>(leaf);\n"
                "\treturn Node<i64>(b, 42);\n"
                "}\n"
                "void main() {\n"
                "\tNode<i64> n = makeNode();\n"
                "\tNode<i64> copy = n;\n"
                "\tBox<Node<i64>>? nx = copy.next;\n"
                "\ti64 leafVal = nx != null ? nx.item.val : -1;\n"
                "\tstring.printLine(f\"{copy.val}|{leafVal}|{copy == n}\");\n"
                "}\n"
            )
            res, out = _build_and_run(tmp, "R3RecRc", {"Main.btrc": rec_rc})
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out, "42|7|true")
            c_rec = next((tmp / "R3RecRc" / "build").rglob("*Main*.c")).read_text()
            self.assertIn("Node__1__i64__0__retain__", c_rec)
            self.assertIn("Node__1__i64__0__release__", c_rec)

            # 5. Sign-off #2 (`static_init_cat` target gate): GPU `static const i64 SZ = @sizeOf<P>();`
            # compiles cleanly on SPIR-V / DXIL and reports truthful `E0143` (not `E0118`) on WGSL.
            sc_src = (
                "public struct P {\n"
                "\tpublic f32 x = 0.0;\n"
                "\tpublic static const i64 SZ = @sizeOf<P>();\n"
                "}\n"
                "@gpu(compute)\n"
                "public void k(ReadWriteBuffer<i64> out) { out[0] = P.SZ; }\n"
            )
            sc_pkg, sc_store = _gpu_pkg(tmp, "GpuStaticConstSz", sc_src)
            for tgt in ("spirv", "dxil"):
                with self.subTest(gpu_sc_sz=tgt):
                    res = run_build(sc_pkg, sc_store, jobs=1, target=tgt)
                    self.assertEqual(res.diagnostics, [], f"{tgt}: {res.diagnostics}")
                    if tgt == "spirv":
                        verify_spirv(Path(res.outputs[0]).read_bytes())
                        if spv_val and not in_sandbox():
                            p = subprocess.run([spv_val, "--target-env", "vulkan1.2", res.outputs[0]],
                                               capture_output=True, text=True, timeout=20)
                            self.assertEqual(p.returncode, 0, p.stderr)
                    else:
                        raw = Path(res.outputs[0]).read_bytes()
                        verify_dxil_live(raw, verify_dxil(raw)["bc"])
            wgsl_sc = run_build(sc_pkg, sc_store, jobs=1, target="wgsl")
            self.assertTrue(any("E0143" in d for d in wgsl_sc.diagnostics), wgsl_sc.diagnostics)
            self.assertFalse(any("E0118" in d for d in wgsl_sc.diagnostics), wgsl_sc.diagnostics)


if __name__ == "__main__":
    unittest.main()
