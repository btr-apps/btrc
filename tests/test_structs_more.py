"""Round-1 soundness, language-ergonomics, GPU struct, and by-value FFI regression tests.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_structs_more
"""

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_bindings import main_source, make_package
from test_build import ROOT
from ptx_text import verify_ptx_files
from test_gpu import (
    find_oracle,
    in_sandbox,
    verify_dxil_files,
    verify_metal_live,
    verify_spirv,
)
from test_structs import _build_and_run

sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build as run_build  # noqa: E402
from manifests import manifest  # noqa: E402


def _gpu_pkg(tmp: Path, name: str, src: str) -> tuple[Path, Path]:
    pkg = tmp / name
    pkg.mkdir()
    (pkg / "btrc.toml").write_text(manifest(name))
    (pkg / "Kernels.btrc").write_text(src)
    return pkg, tmp / "store"


class StructsRound1(unittest.TestCase):
    def test_a_structure_whose_constructor_throws_is_all_zero_in_a_release_build(self):
        """The part of its layout that `{ 0 }` sets comes first, so the C compiler can't leave the texts as they were."""
        with tempfile.TemporaryDirectory(prefix="btrc-s-r1-") as td:
            package = make_package(Path(td), "RcO2", {"Main.btrc": """struct PairRc {
	public string a = "";
	public string b = "";
	public PairRc(bool boom) {
		self.a = "ok";
		if (boom) { throw Error("bad"); }
		self.b = "done";
	}
}
void main() {
	string msg = "none";
	try { PairRc p = PairRc(true); msg = p.a; } catch (Error e) { msg = e.message(); }
	PairRc ok = PairRc(false);
	Console.print(f"{msg}|{ok.a}:{ok.b}");
}
"""})
            result = run_build(package, Path(td) / "store", jobs=1, profile="release")
            self.assertEqual(result.diagnostics, [])
            self.assertEqual(subprocess.check_output([result.executable], text=True, timeout=20).strip(), "bad|ok:done")
            layout = main_source(package).split("struct RcO2__Main__PairRc {")[1].split("\n};")[0]
            self.assertLess(layout.index("struct {"), layout.index("_Alignas("))

    def test_an_aligned_object_has_its_own_functions_for_memory_on_windows(self):
        with tempfile.TemporaryDirectory(prefix="btrc-s-r1b-") as td:
            package = make_package(Path(td), "AlignWin", {"Main.btrc": """@align(64)
public struct Line { public i64 a = 1; }
class Wrap { public Line line = Line(10); }
void main() { Console.print(Wrap().line.a); }
"""})
            run_build(package, Path(td) / "store", jobs=1, target="windows")
            c = main_source(package)
            self.assertIn("_aligned_malloc", c)
            self.assertIn("_aligned_free", c)
            self.assertNotIn("aligned_alloc", c)
            self.assertNotIn("\tfree(object);", c)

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
                "\tu32 i = GPU.globalId().x;\n"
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
            for tgt in ("metal", "wgsl", "ptx", "spirv", "dxil"):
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
                    elif tgt == "ptx":
                        [info] = verify_ptx_files(res.outputs).values()
                        added = re.findall(r"add\.u32 [^;]*, 1;", info["text"])
                        self.assertEqual(len(added), 2)  # `nextIdx(i)`, written in place once, and `i + 1`
                        self.assertLessEqual({32, 64}, info["multiplied"])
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
                        # The layout is the one of the host: Particle has 32 bytes, with its pos in three lanes at 0,
                        # and its mass and its Inner in three at 16. Transform has 64, with its scale at 48.
                        [info] = verify_dxil_files(res.outputs).values()
                        self.assertLessEqual({(0, 7), (16, 7)}, info["stored"])
                        self.assertIn(48, info["added"])
                        self.assertLessEqual({32, 64}, info["multiplied"])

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
            # A value that has others in it: `const T`, `const T *`, and a `T *` that C fills.
            toml = (
                '[[native.bindings]]\nmodule = "ValPtr.Geo"\nconventions = "c"\nheader = ["geo.h"]\n'
                'symbols = ["rect_area_val", "rect_area_ptr", "rect_make_out"]\n'
            )
            main = (
                "import ValPtr.Geo;\nvoid main() {\n"
                "\tCGRect r = rect_make_out(2.0, 3.0, 4.0, 5.0);\n"
                "\tf64 a1 = rect_area_val(r);\n\tf64 a2 = rect_area_ptr(r);\n"
                "\tConsole.print(f\"{r.origin.x},{r.origin.y},{r.size.width},{r.size.height}|{a1}|{a2}\");\n}\n"
            )
            res, out = _build_and_run(tmp, "ValPtr", {"geo.h": geo_h, "btrc.toml": toml, "Main.btrc": main})
            self.assertEqual(res.diagnostics, [], res.diagnostics)
            self.assertEqual(out, "2,3,4,5|20|20")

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
                "\tu32 i = GPU.globalId().x;\n"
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
            for tgt in ("metal", "wgsl", "ptx", "spirv", "dxil"):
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
                    elif tgt == "ptx":
                        [info] = verify_ptx_files(res.outputs).values()
                        self.assertLessEqual({32, 64, 128}, info["multiplied"])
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
                        [info] = verify_dxil_files(res.outputs).values()
                        self.assertIn(64, info["added"])  # OuterAligned has 128 bytes, with its AlignedCell at 64
                        self.assertLessEqual({32, 64, 128}, info["multiplied"])

            # Compare #3: GPU `@sizeOf<T>()`, `@alignOf<T>()` and `@offsetOf<T>(field)` across Metal, PTX, SPIR-V, DXIL (E0143 on WGSL).
            sz_src = (
                "@align(64) public struct AlignedCell { public f32 a = 0.0; public f32 b = 0.0; }\n"
                "public struct OuterAligned { public f32 tag = 0.0; public AlignedCell cell = AlignedCell(0.0, 0.0); }\n"
                "@gpu(compute)\n"
                "public void sizes(ReadWriteBuffer<i64> out) {\n"
                "\tout[0] = @sizeOf<AlignedCell>();\n\tout[1] = @alignOf<AlignedCell>();\n"
                "\tout[2] = @sizeOf<OuterAligned>();\n\tout[3] = @alignOf<OuterAligned>();\n"
                "\tout[4] = @offsetOf<AlignedCell>(b);\n\tout[5] = @offsetOf<OuterAligned>(cell);\n}\n"
            )
            sz_pkg, sz_store = _gpu_pkg(tmp, "GpuSizes", sz_src)
            for tgt in ("metal", "ptx", "spirv", "dxil"):
                with self.subTest(gpu_sizes=tgt):
                    res = run_build(sz_pkg, sz_store, jobs=1, target=tgt)
                    self.assertEqual(res.diagnostics, [], f"{tgt}: {res.diagnostics}")
                    out = res.outputs[0]
                    if tgt == "metal":
                        verify_metal_live(out, ("GpuSizes_qKernels_qsizes",))
                    elif tgt == "ptx":
                        [info] = verify_ptx_files(res.outputs).values()
                        self.assertEqual(re.findall(r"st\.global\.b64 [^;]*, (\d+);", info["text"]), ["64", "64", "128", "64", "4", "64"])
                    elif tgt == "spirv":
                        verify_spirv(Path(out).read_bytes())
                        if spv_val and not in_sandbox():
                            p = subprocess.run([spv_val, "--target-env", "vulkan1.2", out],
                                               capture_output=True, text=True, timeout=20)
                            self.assertEqual(p.returncode, 0, p.stderr)
                    elif tgt == "dxil":
                        [info] = verify_dxil_files(res.outputs).values()
                        if info["ir"]:
                            self.assertIn("i64 64", info["ir"])
                            self.assertIn("i64 128", info["ir"])
                            self.assertIn("i64 4,", info["ir"])
            wgsl_sz = run_build(sz_pkg, sz_store, jobs=1, target="wgsl")
            self.assertTrue(any("E0143" in d for d in wgsl_sz.diagnostics), wgsl_sz.diagnostics)

    def test_gpu_functions_share_their_types_and_know_the_size_of_a_struct(self):
        with tempfile.TemporaryDirectory(prefix="btrc-gpu-types-") as td:
            tmp = Path(td)
            # A 0-arg struct method (`f32 P.getX()`) and 1-arg free fn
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
                "\tu32 i = GPU.globalId().x;\n"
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

            # GPU `static const i64 SZ = @sizeOf<P>();`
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
                        verify_dxil_files(res.outputs)
            wgsl_sc = run_build(sc_pkg, sc_store, jobs=1, target="wgsl")
            self.assertTrue(any("E0143" in d for d in wgsl_sc.diagnostics), wgsl_sc.diagnostics)
            self.assertFalse(any("E0118" in d for d in wgsl_sc.diagnostics), wgsl_sc.diagnostics)


if __name__ == "__main__":
    unittest.main()
