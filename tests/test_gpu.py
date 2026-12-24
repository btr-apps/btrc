"""GPU shader targets: Metal (`metal`), WebGPU (`wgsl`), CUDA (`cuda`), Vulkan (`spirv`),
and Direct3D 12 (`dxil`).

Validates shared btrc shader packages across all 5 GPU targets with structural verifiers,
incremental builds, determinism checks, `E0143` unsupported-feature checks, independent MD5
vectors, and live external oracles (macOS `Metal.framework`, `naga`, `clang++`, `spirv-val`,
`llvm-dis`, `opt -passes=verify`, `obj2yaml`) when present on the machine.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_gpu
"""

import glob
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_build import ROOT

sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import bitstream, encoder  # noqa: E402
from btrc.build import build  # noqa: E402


SHADER_ALL_STAGES = """
f32x4 shade(f32x4 pos, f32 gain) {
	f32x3 d = cross(pos.xyz, f32x3(0.0, 1.0, 0.0));
	f32 len = length(d);
	f32x4 res = pos * gain;
	if (len > 0.0) {
		res.x = res.x + dot(d, pos.xyz);
	}
	return res;
}

@gpu(compute)
public void saxpy(ReadBuffer<f32x4> src, ReadWriteBuffer<f32x4> dst, f32 scale) {
	u32 idx = Gpu.globalId().x;
	f32x4 v = src[idx];
	f32x4x4 m = f32x4x4(1.0);
	f32x4 t = matmul(transpose(m), v);
	f32x4 acc = shade(t, scale);
	for (u32 i = 0; i < 4; i += 1) {
		acc = acc + f32x4(0.25);
	}
	workgroupBarrier();
	dst[idx] = acc;
}

@gpu(vertex)
public f32x4 mainVert(ReadBuffer<f32x4> verts, f32x4x4 mvp) {
	u32 vid = Gpu.vertexIndex();
	f32x4 p = verts[vid];
	return matmul(mvp, p);
}

@gpu(pixel)
public f32x4 mainFrag(f32x4 tint) {
	f32x4 fp = Gpu.pixelPosition();
	if (fp.x < 0.0) {
		discardPixel();
	}
	return normalize(fp) * tint;
}
"""

SHADER_COMPUTE_ONLY = """
@gpu(compute)
public void scaleBuf(ReadBuffer<f32x4> src, ReadWriteBuffer<f32x4> dst, f32 k) {
	u32 i = Gpu.globalId().x;
	f32x4 v = src[i];
	f32x4x4 m = f32x4x4(k);
	f32x4 out = matmul(m, v);
	if (dot(out, out) > 0.0) {
		out = out + f32x4(1.0);
	}
	workgroupBarrier();
	dst[i] = out;
}
"""

SHADER_HELPERS = """
public const f32 GAIN = 2.0;

@inline
public f32x4 bump(f32x4 v, f32 k) {
	return v * (k + GAIN);
}

public T pick<T : number>(bool flag, T a, T b) {
	if (flag) {
		return a;
	}
	return b;
}
"""

SHADER_STRESS = """
import Shaders.Helpers;

f32 reuseA(f32 x) {
	f32 t = x + 1.0;
	if (t > 0.0) {
		f32 s = t * 2.0;
		t = s;
	} else {
		i32 s = 3;
		t = f32(s);
	}
	return t;
}

i32 reuseB(i32 x) {
	i32 t = x + 1;
	return t;
}

@gpu(compute)
public void stress(ReadBuffer<f32x4> src, ReadBuffer<f32x4x4> mats, ReadWriteBuffer<f32x4> dst, f32 k) {
	u32 idx = Gpu.globalId().x;
	f32x4 v = bump(src[idx], k);
	f32x4x4 m = mats[idx];
	f32x4x4 m2 = matmul(m, transpose(m));
	if (m == m2 && (v.x > 0.0 || v.y <= 1.0)) {
		v = m2[0];
	}
	u32 c = 0;
	while (c < 4 && v.x >= 0.0) {
		c += 1;
		if (c == 2) { continue; }
		v.x = c > 1 ? v.x + 1.0 : v.x - 1.0;
		if (c == 3) { break; }
	}
	do {
		c += 1;
	} while (c < 5 && v.y != 0.0);
	i32 si = reuseB(i32(idx));
	if (si < 10 && si <= 10 && si > -5 && si >= -5 && idx > 0 && idx >= 0 && idx <= 100 && idx < 100) {
		v.y = pick(si == 0, reuseA(v.y), 1.0);
	}
	u32 sh = (idx << 2) >> 1;
	i32 ssh = (si << 1) >> 1;
	v.z = f32(sh) + f32(ssh);
	workgroupBarrier();
	dst[idx] = v;
}
"""

SHADER_WIDE = """
@gpu(compute)
public void wide(ReadBuffer<i64> a64, ReadBuffer<i16> a16, ReadBuffer<f16> ah, ReadWriteBuffer<u64> out64, i16 s16) {
	u32 i = Gpu.globalId().x;
	i64 v = a64[i] + 100000000000;
	i32 w = i32(a16[i]) + i32(s16);
	f32 hf = ah[i];
	u8 b = u8(w);
	i16 w2 = b;
	out64[i] = u64(v + i64(w2) + i64(hf));
}
"""

SHADER_MULTI_STAGE = """
@gpu(vertex)
public f32x4 v1(ReadBuffer<f32x4> p) { return p[Gpu.vertexIndex()]; }

@gpu(vertex)
public f32x4 v2(ReadBuffer<f32x4> p) { return p[Gpu.instanceIndex()]; }

@gpu(pixel)
public f32x4 p1(f32x4 c) {
	if (Gpu.pixelPosition().x < 0.0) { discardPixel(); }
	return c;
}

@gpu(pixel)
public f32 p2(f32 c) { return c * 0.5; }
"""

CUDA_STUB_HEADER = """
#pragma once
#include <stdint.h>
#include <math.h>
#define __global__
#define __device__
#define __host__
#define __align__(n) alignas(n)
struct uint3 { unsigned x, y, z; };
extern uint3 blockIdx, blockDim, threadIdx;
inline void __syncthreads() {}
#define OPERATORS(T, p) inline T __##p##add_rn(T a, T b) { return a + b; } \\
    inline T __##p##sub_rn(T a, T b) { return a - b; } inline T __##p##mul_rn(T a, T b) { return a * b; }
OPERATORS(float, f) OPERATORS(double, d)
struct __half {
    unsigned short raw;
    __half() = default;
    __half(float v) : raw((unsigned short)v) {}
    operator float() const { return (float)raw; }
};
struct __nv_bfloat16 {
    unsigned short raw;
    __nv_bfloat16() = default;
    __nv_bfloat16(float v) : raw((unsigned short)v) {}
    operator float() const { return (float)raw; }
};
inline __half __float2half(float x) { return __half(x); }
inline float __half2float(__half x) { return (float)x; }
inline __half __double2half(double x) { return __half((float)x); }
inline __nv_bfloat16 __float2bfloat16(float x) { return __nv_bfloat16(x); }
inline float __bfloat162float(__nv_bfloat16 x) { return (float)x; }
inline __nv_bfloat16 __double2bfloat16(double x) { return __nv_bfloat16((float)x); }
inline __half operator+(__half a, __half b) { return __half((float)a + (float)b); }
inline __half operator-(__half a, __half b) { return __half((float)a - (float)b); }
inline __half operator*(__half a, __half b) { return __half((float)a * (float)b); }
inline __half operator/(__half a, __half b) { return __half((float)a / (float)b); }
inline __half operator-(__half a) { return __half(-(float)a); }
inline bool operator==(__half a, __half b) { return (float)a == (float)b; }
inline bool operator!=(__half a, __half b) { return (float)a != (float)b; }
inline bool operator<(__half a, __half b) { return (float)a < (float)b; }
inline bool operator<=(__half a, __half b) { return (float)a <= (float)b; }
inline bool operator>(__half a, __half b) { return (float)a > (float)b; }
inline bool operator>=(__half a, __half b) { return (float)a >= (float)b; }
inline __nv_bfloat16 operator+(__nv_bfloat16 a, __nv_bfloat16 b) { return __nv_bfloat16((float)a + (float)b); }
inline __nv_bfloat16 operator-(__nv_bfloat16 a, __nv_bfloat16 b) { return __nv_bfloat16((float)a - (float)b); }
inline __nv_bfloat16 operator*(__nv_bfloat16 a, __nv_bfloat16 b) { return __nv_bfloat16((float)a * (float)b); }
inline __nv_bfloat16 operator/(__nv_bfloat16 a, __nv_bfloat16 b) { return __nv_bfloat16((float)a / (float)b); }
inline __nv_bfloat16 operator-(__nv_bfloat16 a) { return __nv_bfloat16(-(float)a); }
inline bool operator==(__nv_bfloat16 a, __nv_bfloat16 b) { return (float)a == (float)b; }
inline bool operator!=(__nv_bfloat16 a, __nv_bfloat16 b) { return (float)a != (float)b; }
"""


def find_oracle(pattern: str) -> str | None:
    hits = sorted(glob.glob(pattern))
    return hits[-1] if hits else None


def in_sandbox() -> bool:
    """True only inside a hermetic Nix derivation build (`nix flake check`), not `nix develop`."""
    return bool(os.environ.get("NIX_BUILD_TOP")) and not os.environ.get("IN_NIX_SHELL")


def verify_metal_live(path: str, expect_fns: tuple[str, ...] = ()) -> None:
    if not (os.path.isfile("/usr/bin/swift") and not in_sandbox()):
        return
    swift_code = (
        "import Foundation\nimport Metal\n"
        "guard let dev = MTLCreateSystemDefaultDevice() else { exit(0) }\n"
        f"let src = try String(contentsOfFile: {json.dumps(str(path))}, encoding: .utf8)\n"
        "let lib = try dev.makeLibrary(source: src, options: nil)\n"
        'print(lib.functionNames.sorted().joined(separator: ","))\n'
    )
    proc = subprocess.run(
        ["/usr/bin/swift", "-e", swift_code], capture_output=True, text=True, timeout=30,
        env={"PATH": "/usr/bin:/bin", "HOME": os.environ.get("HOME", "")},
    )
    assert proc.returncode == 0, proc.stderr
    for fn in expect_fns:
        assert fn in proc.stdout, f"missing {fn} in {proc.stdout!r}"


def verify_cuda_syntax(path: str) -> None:
    cc = shutil.which("clang++") or shutil.which("cc")
    if not cc:
        return
    with tempfile.TemporaryDirectory(prefix="btrc-cuda-inc-") as inc:
        (Path(inc) / "cuda_fp16.h").write_text(CUDA_STUB_HEADER)
        (Path(inc) / "cuda_bf16.h").write_text("#pragma once\n")
        src = '#include "cuda_fp16.h"\n' + Path(path).read_text()
        proc = subprocess.run(
            [cc, "-x", "c++", "-std=c++17", f"-I{inc}", "-fsyntax-only", "-"],
            input=src, capture_output=True, text=True, timeout=20,
        )
        assert proc.returncode == 0, f"{proc.stderr}\n---\n{src}"


def verify_spirv(data: bytes) -> dict:
    """Pure-Python SPIR-V 1.5 binary structural verifier (always runs inside nix flake check)."""
    assert len(data) >= 20 and len(data) % 4 == 0, "invalid SPIR-V byte length"
    words = [int.from_bytes(data[i:i + 4], "little") for i in range(0, len(data), 4)]
    assert words[0] == 0x07230203 and words[1] == 0x00010500
    pos, ops, entries, fn_types = 5, [], [], set()
    while pos < len(words):
        wc, op = words[pos] >> 16, words[pos] & 0xFFFF
        assert wc >= 1 and pos + wc <= len(words), f"truncated instruction at word {pos}"
        operands = words[pos + 1:pos + wc]
        ops.append((op, operands))
        if op == 15:
            raw = b"".join(w.to_bytes(4, "little") for w in operands[2:])
            entries.append((operands[0], raw.split(b"\x00", 1)[0].decode("utf-8")))
        if op == 33:
            sig = tuple(operands[1:])
            assert sig not in fn_types, f"duplicate OpTypeFunction signature {sig}"
            fn_types.add(sig)
        pos += wc
    assert pos == len(words)
    return {"bound": words[3], "ops": ops, "entries": entries}


def verify_dxil(data: bytes) -> dict:
    """Pure-Python DXBC container, framed MD5 checksum, DXIL header, and LLVM 3.7 bitstream walker."""
    assert data[:4] == b"DXBC", "missing DXBC magic"
    assert data[4:20] == bitstream.md5_digest(data[20:], "framed"), "DXBC MD5 checksum mismatch"
    ver, total, part_count = (int.from_bytes(data[o:o + 4], "little") for o in (20, 24, 28))
    assert ver == 1 and total == len(data) and part_count == 4
    chunks = {}
    for i in range(part_count):
        off = int.from_bytes(data[32 + 4 * i:36 + 4 * i], "little")
        tag = data[off:off + 4].decode("ascii")
        size = int.from_bytes(data[off + 4:off + 8], "little")
        chunks[tag] = data[off + 8:off + 8 + size]
    assert set(chunks) == {"SFI0", "ISG1", "OSG1", "DXIL"}
    dxil = chunks["DXIL"]
    assert dxil[8:12] == b"DXIL"
    bc_size = int.from_bytes(dxil[20:24], "little")
    bc = dxil[24:]
    assert len(bc) == bc_size and bc[:4] == b"BC\xc0\xde"
    bitpos, abw_stack, blocks, records, end_stack = 32, [2], [], [], []

    def read_bits(w: int) -> int:
        nonlocal bitpos
        val = 0
        for b in range(w):
            val |= ((bc[(bitpos + b) >> 3] >> ((bitpos + b) & 7)) & 1) << b
        bitpos += w
        return val

    def read_vbr(w: int) -> int:
        val, shift, cont = 0, 0, 1 << (w - 1)
        while True:
            piece = read_bits(w)
            val |= (piece & (cont - 1)) << shift
            if not (piece & cont):
                return val
            shift += w - 1

    while bitpos < len(bc) * 8 and abw_stack:
        code = read_bits(abw_stack[-1])
        if code == 1:
            bid, nabw = read_vbr(8), read_vbr(4)
            bitpos = (bitpos + 31) & ~31
            dwords = read_bits(32)
            blocks.append(bid)
            end_stack.append(bitpos + dwords * 32)
            abw_stack.append(nabw)
        elif code == 0:
            bitpos = (bitpos + 31) & ~31
            assert bitpos == end_stack.pop(), "block end mismatch"
            abw_stack.pop()
            if len(abw_stack) == 1:
                break
        elif code == 3:
            rc, nops = read_vbr(6), read_vbr(6)
            records.append((blocks[-1], rc, [read_vbr(6) for _ in range(nops)]))
        else:
            raise AssertionError(f"unexpected abbrev id {code}")
    assert not end_stack, "unclosed LLVM bitcode subblock"
    return {"blocks": blocks, "records": records, "bc": bc, "stage": int.from_bytes(dxil[:4], "little")}


def verify_dxil_live(data: bytes, bc: bytes) -> str:
    obj2yaml = find_oracle("/nix/store/*llvm-22*/bin/obj2yaml")
    llvm_dis = find_oracle("/nix/store/*llvm-22*/bin/llvm-dis")
    llvm_opt = find_oracle("/nix/store/*llvm-22*/bin/opt")
    if in_sandbox() or not (obj2yaml and llvm_dis):
        return ""
    p1 = subprocess.run([obj2yaml], input=data, capture_output=True, timeout=20)
    assert p1.returncode == 0, p1.stderr.decode()
    p2 = subprocess.run([llvm_dis, "-o", "-"], input=bc, capture_output=True, timeout=20)
    assert p2.returncode == 0, p2.stderr.decode()
    if llvm_opt:
        p3 = subprocess.run([llvm_opt, "-passes=verify", "-disable-output"], input=p2.stdout,
                            capture_output=True, timeout=20)
        assert p3.returncode == 0, p3.stderr.decode()
    return p2.stdout.decode()


class GpuTargets(unittest.TestCase):
    def make_pkg(self, files: dict[str, str], name: str = "Shaders",
                 deps: tuple[tuple[str, str], ...] = ()) -> tuple[Path, Path]:
        tmp = tempfile.TemporaryDirectory(prefix="btrc-gpu-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        pkg, store = root / name, root / "store"
        pkg.mkdir()
        dep_txt = "".join(f'@path("{p}")\ndependency {dep};\n' for dep, p in deps)
        (pkg / "package.btrd").write_text(f"package {name};\n{dep_txt}")
        for fname, src in files.items():
            (pkg / fname).write_text(src)
        return pkg, store

    def test_metal_wgsl_cuda_all_stages_and_live_oracles(self):
        pkg, store = self.make_pkg({"Kernels.btrc": SHADER_ALL_STAGES})
        r_m = build(pkg, store, target="metal")
        self.assertEqual(r_m.diagnostics, [])
        self.assertIsNone(r_m.executable)
        msl = Path(r_m.outputs[0]).read_text()
        self.assertIn("#include <metal_stdlib>", msl)
        self.assertNotIn("__", msl)
        verify_metal_live(r_m.outputs[0], (
            "Shaders_qKernels_qsaxpy", "Shaders_qKernels_qmainVert", "Shaders_qKernels_qmainFrag"))

        r_w = build(pkg, store, target="wgsl")
        self.assertEqual(r_w.diagnostics, [])
        wgsl = Path(r_w.outputs[0]).read_text()
        self.assertIn("@compute @workgroup_size(64)", wgsl)
        self.assertNotIn("__", wgsl)
        naga = find_oracle("/nix/store/*naga*/bin/naga")
        if naga and not in_sandbox():
            p = subprocess.run([naga, r_w.outputs[0]], capture_output=True, text=True, timeout=20)
            self.assertEqual(p.returncode, 0, f"{p.stdout}\n{p.stderr}\n---\n{wgsl}")

        # CUDA compute + fp16/bf16/f64 + f16<->bf16 casts + const f16 + standalone mat4MulMat + live clang++ syntax check.
        cu_src = (
            SHADER_COMPUTE_ONLY
            + "\nconst f16 HALF_K = 1.5;\n"
            + "@gpu(compute)\npublic void wide(ReadBuffer<f16> a, ReadBuffer<bf16> b, ReadWriteBuffer<f64> out) {\n"
            "\tu32 i = Gpu.globalId().x;\n"
            "\tbf16 ab = bf16(a[i]);\n"
            "\tf16 ba = f16(b[i]) + HALF_K;\n"
            "\tf32x4x4 m = matmul(f32x4x4(1.0), f32x4x4(2.0));\n"
            "\tout[i] = f64(ab) + f64(ba) + f64(m[0].x);\n"
            "}\n"
        )
        cp, cs = self.make_pkg({"Kernels.btrc": cu_src})
        r_c = build(cp, cs, target="cuda")
        self.assertEqual(r_c.diagnostics, [])
        cu = Path(r_c.outputs[0]).read_text()
        self.assertIn("#include <cuda_fp16.h>", cu)
        self.assertIn("#include <cuda_bf16.h>", cu)
        self.assertIn('extern "C" __global__ void Shaders_qKernels_qscaleBuf(', cu)
        verify_cuda_syntax(r_c.outputs[0])

    def test_cross_module_generics_inline_loops_short_circuit_and_wide_types(self):
        pkg, store = self.make_pkg({"Helpers.btrc": SHADER_HELPERS, "Kernels.btrc": SHADER_STRESS})
        naga = find_oracle("/nix/store/*naga*/bin/naga")
        spv_val = find_oracle("/nix/store/*spirv-tools*/bin/spirv-val")
        for tgt in ("metal", "wgsl", "cuda", "spirv", "dxil"):
            with self.subTest(target=tgt):
                res = build(pkg, store, target=tgt)
                self.assertEqual(res.diagnostics, [])
                kernel_out = next(p for p in res.outputs if Path(p).stem.endswith("Kernels"))
                if tgt == "metal":
                    verify_metal_live(kernel_out, ("Shaders_qKernels_qstress",))
                elif tgt == "wgsl" and naga and not in_sandbox():
                    p = subprocess.run([naga, kernel_out], capture_output=True, text=True, timeout=20)
                    self.assertEqual(p.returncode, 0, p.stderr)
                elif tgt == "cuda":
                    verify_cuda_syntax(kernel_out)
                elif tgt == "spirv":
                    info = verify_spirv(Path(kernel_out).read_bytes())
                    opcodes = {op for op, _ in info["ops"]}
                    # Exact signed/unsigned/float comparison opcodes (<=, >, >=, !=).
                    for want in (172, 173, 174, 175, 179, 183):
                        self.assertIn(want, opcodes, f"missing SPIR-V opcode {want}")
                    if spv_val and not in_sandbox():
                        p = subprocess.run([spv_val, "--target-env", "vulkan1.2", kernel_out],
                                           capture_output=True, text=True, timeout=20)
                        self.assertEqual(p.returncode, 0, p.stderr)
                elif tgt == "dxil":
                    raw = Path(kernel_out).read_bytes()
                    info = verify_dxil(raw)
                    self.assertEqual(info["stage"], 0x00050060)  # compute-only cs_6_0
                    ir = verify_dxil_live(raw, info["bc"])
                    if ir:
                        self.assertIn("@Shaders_qKernels_qstress", ir)
                        self.assertIn("@Shaders_qHelpers_qbump", ir)

        # Wide integers + f16 + u8 -> i16 across Metal, CUDA, SPIR-V, and DXIL.
        wp, ws = self.make_pkg({"Kernels.btrc": SHADER_WIDE})
        for tgt in ("metal", "cuda", "spirv", "dxil"):
            with self.subTest(wide=tgt):
                res = build(wp, ws, target=tgt)
                self.assertEqual(res.diagnostics, [])
                out = res.outputs[0]
                if tgt == "metal":
                    verify_metal_live(out, ("Shaders_qKernels_qwide",))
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
                    info = verify_dxil(raw)
                    verify_dxil_live(raw, info["bc"])

        # Multiple vertex/pixel stages with different return types (`f32x4` and `f32`).
        mp, ms = self.make_pkg({"Kernels.btrc": SHADER_MULTI_STAGE})
        for tgt in ("metal", "wgsl", "spirv", "dxil"):
            with self.subTest(multi=tgt):
                res = build(mp, ms, target=tgt)
                self.assertEqual(res.diagnostics, [])
                out = res.outputs[0]
                if tgt == "metal":
                    verify_metal_live(out, ("Shaders_qKernels_qv1", "Shaders_qKernels_qv2",
                                            "Shaders_qKernels_qp1", "Shaders_qKernels_qp2"))
                elif tgt == "wgsl" and naga and not in_sandbox():
                    p = subprocess.run([naga, out], capture_output=True, text=True, timeout=20)
                    self.assertEqual(p.returncode, 0, p.stderr)
                elif tgt == "spirv":
                    verify_spirv(Path(out).read_bytes())
                    if spv_val and not in_sandbox():
                        p = subprocess.run([spv_val, "--target-env", "vulkan1.2", out],
                                           capture_output=True, text=True, timeout=20)
                        self.assertEqual(p.returncode, 0, p.stderr)
                elif tgt == "dxil":
                    raw = Path(out).read_bytes()
                    info = verify_dxil(raw)
                    self.assertEqual(info["stage"], 0x00060063)  # mixed stages -> lib_6_3
                    verify_dxil_live(raw, info["bc"])

    def test_prelude_package_and_unsupported_e0143_checks(self):
        # Shaders depending on Library.Core can use constant-divisor `/` and `%` on all 5 GPU targets
        # without unused prelude modules (`Atomic.btrc`) triggering E0143.
        core = ROOT / "stdlib" / "Core"
        src = (
            "@gpu(compute)\npublic void halfIdx(ReadBuffer<i32> src, ReadWriteBuffer<i32> dst) {\n"
            "\tu32 i = Gpu.globalId().x;\n"
            "\tdst[i] = src[i] / 2;\n"
            "}\n"
        )
        pkg, store = self.make_pkg({"Kernels.btrc": src}, deps=(("Library.Core", str(core)),))
        for tgt in ("metal", "wgsl", "cuda", "spirv", "dxil"):
            with self.subTest(prelude=tgt):
                res = build(pkg, store, target=tgt)
                self.assertEqual(res.diagnostics, [])
                # Unused prelude modules (e.g. Atomic, String, Map) must not be checked on GPU builds.
                checked_mods = [s for s in res.ran() if s.startswith("check Library.Core.")]
                self.assertFalse(any("Atomic" in s or "Map" in s or "Vector" in s for s in checked_mods), checked_mods)
        # Calling a forbidden-effect prelude function from a GPU shader still catches E0136.
        pre_dir = pkg.parent / "BadPre"
        pre_dir.mkdir()
        (pre_dir / "package.btrd").write_text("@prelude\npackage BadPre;\n")
        (pre_dir / "Io.btrc").write_text("@blocking(io) public f32 slowIo(f32 x) { return x; }\n")
        bp_e, bs_e = self.make_pkg(
            {"Kernels.btrc": "@gpu(compute) public void k(ReadWriteBuffer<f32> o) { o[0] = slowIo(1.0); }\n"},
            deps=(("BadPre", str(pre_dir)),),
        )
        r_e = build(bp_e, bs_e, target="metal")
        self.assertEqual(len(r_e.diagnostics), 1)
        self.assertIn("error E0136", r_e.diagnostics[0])
        # Per-target E0143 diagnostics (including WGSL refusing storage buffers in non-entry helpers).
        cases = (
            ("metal", "@gpu(compute) public void bad(f64 x) { f64 y = x + 1.0; }\n", "type 'f64'"),
            ("wgsl", "@gpu(compute) public void bad(i64 x) { i64 y = x + 1; }\n", "type 'i64'"),
            ("wgsl", "@gpu(compute) public void bad(f16 x) { f16 y = x + 1.0; }\n", "type 'f16'"),
            ("wgsl", "f32 bad(ReadBuffer<f32> b) { return b[0]; }\n", "type 'ReadBuffer<f32>'"),
            ("cuda", "@gpu(vertex) public f32x4 v() { return f32x4(1.0); }\n", "doesn't support '@gpu'"),
            ("cuda", "@gpu(pixel) public f32x4 p() { return f32x4(1.0); }\n", "doesn't support '@gpu'"),
            ("spirv", "@gpu(compute) public void bad(f64 x) { f64 y = x + 1.0; }\n", "type 'f64'"),
            ("dxil", "class Obj { public i32 x = 1; }\n", "doesn't support 'class'"),
        )
        for tgt, bad_src, want in cases:
            with self.subTest((tgt, want)):
                bp, bs = self.make_pkg({"Kernels.btrc": bad_src})
                br = build(bp, bs, target=tgt)
                self.assertGreaterEqual(len(br.diagnostics), 1)
                self.assertTrue(all(f"error E0143: target '{tgt}'" in d for d in br.diagnostics), br.diagnostics)
                self.assertTrue(any(want in d for d in br.diagnostics), br.diagnostics)

    def test_binary_all_stages_md5_vectors_incremental_and_determinism(self):
        # Independent MD5 verification + exact single-rounding pack_f16 (zero double rounding via f32).
        self.assertEqual(bitstream.pack_f16(1.0014648428186774), 0x3C01)
        self.assertEqual(bitstream.pack_f16(1.0004882803186774), 0x3C00)
        for length in (0, 1, 3, 55, 56, 63, 64, 127, 128):
            msg = bytes((i * 37 + 11) & 0xFF for i in range(length))
            self.assertEqual(bitstream.md5_digest(msg, "rfc"), hashlib.md5(msg).digest())
        self.assertEqual(bitstream.md5_digest(b"ABCD" * 8, "framed").hex(), "564576a696e03e8a0c488d732ecb769c")
        self.assertEqual(bitstream.md5_digest(b"ABCD" * 15, "framed").hex(), "2badd77399c8b60aeba7ae45cc157342")
        with self.assertRaises(ValueError):
            encoder.parse_sexp("(a (b)")
        with self.assertRaises(ValueError):
            encoder.parse_sexp("(a))")
        with self.assertRaises(ValueError):
            encoder.parse_sexp('(a b) "')

        # Full all-stages binary verification + multi-target coexistence + 0-file no-op + parallel determinism.
        pkg, store = self.make_pkg({"Kernels.btrc": SHADER_ALL_STAGES})
        r_spv = build(pkg, store, jobs=1, target="spirv")
        r_dxil = build(pkg, store, jobs=1, target="dxil")
        self.assertEqual(r_spv.diagnostics, [])
        self.assertEqual(r_dxil.diagnostics, [])
        spv_bytes = Path(r_spv.outputs[0]).read_bytes()
        dxil_bytes = Path(r_dxil.outputs[0]).read_bytes()
        info_s = verify_spirv(spv_bytes)
        self.assertEqual(sorted(info_s["entries"]), [
            (0, "Shaders_qKernels_qmainVert"),
            (4, "Shaders_qKernels_qmainFrag"),
            (5, "Shaders_qKernels_qsaxpy"),
        ])
        spv_val = find_oracle("/nix/store/*spirv-tools*/bin/spirv-val")
        if spv_val and not in_sandbox():
            p = subprocess.run([spv_val, "--target-env", "vulkan1.2", r_spv.outputs[0]],
                               capture_output=True, text=True, timeout=20)
            self.assertEqual(p.returncode, 0, p.stderr)
        info_d = verify_dxil(dxil_bytes)
        for bid in (8, 17, 11, 12, 14, 15):
            self.assertIn(bid, info_d["blocks"])
        ir = verify_dxil_live(dxil_bytes, info_d["bc"])
        if ir:
            for name in ("Shaders_qKernels_qsaxpy", "Shaders_qKernels_qmainVert", "Shaders_qKernels_qmainFrag"):
                self.assertIn(f"@{name}", ir)
            self.assertIn("!dx.entryPoints", ir)
        # Coexistence, 0-file no-op, and 4-job byte-identical determinism across all 5 targets.
        cp, cs = self.make_pkg({"Kernels.btrc": SHADER_COMPUTE_ONLY})
        outs1 = {t: Path(build(cp, cs, jobs=1, target=t).outputs[0]).read_bytes()
                 for t in ("metal", "wgsl", "cuda", "spirv", "dxil")}
        for t in ("metal", "wgsl", "cuda", "spirv", "dxil"):
            r = build(cp, cs, jobs=1, target=t)
            self.assertEqual((r.files_read, r.lookups, r.ran()), (0, 0, []))
        cp2, cs2 = self.make_pkg({"Kernels.btrc": SHADER_COMPUTE_ONLY})
        for t in ("metal", "wgsl", "cuda", "spirv", "dxil"):
            self.assertEqual(Path(build(cp2, cs2, jobs=4, target=t).outputs[0]).read_bytes(), outs1[t])

    def test_round2_edge_cases_early_return_forward_const_mut_params_buffers_and_clarify(self):
        # Forward module consts (vector/matrix/scalar), early void return, local buffer aliases,
        # mutable @gpu value params, bitwise/logical precedence, and passing buffers to helpers.
        edge_src = (
            "@gpu(compute)\n"
            "public void edge(ReadBuffer<f32x4> src, ReadWriteBuffer<f32x4> dst, f32 gain, f32x4 bias) {\n"
            "\tu32 idx = Gpu.globalId().x;\n"
            "\tvar ro = src;\n"
            "\tif (idx == 0) {\n"
            "\t\treturn;\n"
            "\t}\n"
            "\tgain = gain + LATER_F;\n"
            "\tbias.x = bias.x + 1.0;\n"
            "\tbool cond = ((idx & 3) | 1) != 0 && (idx < 8 || idx > 16);\n"
            "\tf32x4 v = cond ? matmul(CM, ro[idx]) + CS : -bias;\n"
            "\tdst[idx] = v * gain;\n"
            "}\n"
            "const f32 LATER_F = 2.0;\n"
            "const f32x4 CS = f32x4(1.0);\n"
            "const f32x4x4 CM = f32x4x4(1.0);\n"
        )
        pkg, store = self.make_pkg({"Kernels.btrc": edge_src})
        naga = find_oracle("/nix/store/*naga*/bin/naga")
        spv_val = find_oracle("/nix/store/*spirv-tools*/bin/spirv-val")
        for tgt in ("metal", "wgsl", "cuda", "spirv", "dxil"):
            with self.subTest(edge=tgt):
                res = build(pkg, store, target=tgt)
                self.assertEqual(res.diagnostics, [])
                out = res.outputs[0]
                if tgt == "metal":
                    verify_metal_live(out, ("Shaders_qKernels_qedge",))
                elif tgt == "wgsl":
                    wgsl = Path(out).read_text()
                    self.assertIn("(idx & 3u) | 1u", wgsl)
                    if naga and not in_sandbox():
                        p = subprocess.run([naga, out], capture_output=True, text=True, timeout=20)
                        self.assertEqual(p.returncode, 0, p.stderr)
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
                    info = verify_dxil(raw)
                    ir = verify_dxil_live(raw, info["bc"])
                    if ir:
                        # Early `return;` in void kernel must emit `ret void`, NOT `unreachable`!
                        self.assertNotIn("unreachable", ir)
                        self.assertIn("ret void", ir)

        # SPIR-V helper taking ReadBuffer + f16x4x4 uniform value param (std140 MatrixStride 16).
        spv_buf_src = (
            "f32x4 loadAt(ReadBuffer<f32x4> b, u32 i) { return b[i]; }\n"
            "@gpu(compute)\n"
            "public void k(ReadBuffer<f32x4> src, ReadWriteBuffer<f32x4> dst, f16x4x4 mh) {\n"
            "\tu32 i = Gpu.globalId().x;\n"
            "\tdst[i] = loadAt(src, i) + f32x4(f32(mh[0].x));\n"
            "}\n"
        )
        sp, ss = self.make_pkg({"Kernels.btrc": spv_buf_src})
        r_s = build(sp, ss, target="spirv")
        self.assertEqual(r_s.diagnostics, [])
        verify_spirv(Path(r_s.outputs[0]).read_bytes())
        if spv_val and not in_sandbox():
            p = subprocess.run([spv_val, "--target-env", "vulkan1.2", r_s.outputs[0]],
                               capture_output=True, text=True, timeout=20)
            self.assertEqual(p.returncode, 0, p.stderr)

        # Metal: bf16 dot/cross/sqrt work via float promotion; Mat4<bf16> reports truthful E0143;
        # mutable vertex/pixel value params compile cleanly.
        metal_bf16 = (
            "@gpu(compute)\n"
            "public void k(ReadBuffer<bf16x3> a, ReadBuffer<bf16x3> b, ReadWriteBuffer<bf16> out) {\n"
            "\tu32 i = Gpu.globalId().x;\n"
            "\tbf16x3 c = cross(a[i], b[i]);\n"
            "\tout[i] = sqrt(dot(c, c));\n"
            "}\n"
            "@gpu(vertex)\n"
            "public f32x4 v(f32x4 pos) { pos.x = pos.x + 1.0; return pos; }\n"
            "@gpu(pixel)\n"
            "public f32x4 p(f32x4 tint) { tint = tint * 0.5; return tint; }\n"
        )
        mp, ms = self.make_pkg({"Kernels.btrc": metal_bf16})
        r_m = build(mp, ms, target="metal")
        self.assertEqual(r_m.diagnostics, [])
        verify_metal_live(r_m.outputs[0], ("Shaders_qKernels_qk", "Shaders_qKernels_qv", "Shaders_qKernels_qp"))
        bad_m, bad_ms = self.make_pkg({"Kernels.btrc": "@gpu(compute) public void k(bf16x4x4 m) {}\n"})
        r_bm = build(bad_m, bad_ms, target="metal")
        self.assertEqual(len(r_bm.diagnostics), 1)
        self.assertIn("error E0143: target 'metal' doesn't support type 'bf16x4x4'", r_bm.diagnostics[0])

        # CUDA: const vector/matrix/f16x4 at module scope compile cleanly with clang++.
        cu_const = (
            "const f32x4 CS = f32x4(1.0);\n"
            "const f32x4x4 CM = f32x4x4(2.0);\n"
            "const f16x4 HV = f16x4(1.0, 2.0, 3.0, 4.0);\n"
            "@gpu(compute)\n"
            "public void k(ReadWriteBuffer<f32x4> out) {\n"
            "\tu32 i = Gpu.globalId().x;\n"
            "\tout[i] = matmul(CM, CS) + f32x4(f32(HV.x));\n"
            "}\n"
        )
        cp3, cs3 = self.make_pkg({"Kernels.btrc": cu_const})
        r_cu = build(cp3, cs3, target="cuda")
        self.assertEqual(r_cu.diagnostics, [])
        verify_cuda_syntax(r_cu.outputs[0])

    def test_round3_prelude_effects_buffer_partial_consts_and_helper_stage_intrinsics(self):
        # 1. Transitive 2-hop @prelude E0136 (direct + default-arg) & unrelated broken @prelude fn (no KeyError).
        root = Path(tempfile.mkdtemp(prefix="btrc-r3-"))
        self.addCleanup(shutil.rmtree, root)
        pre = root / "Pre"
        pre.mkdir()
        (pre / "package.btrd").write_text("@prelude\npackage Pre;\n")
        (pre / "Mid.btrc").write_text(
            "public f32 ok(f32 x) { return x + 1.0; }\n"
            "@blocking(io) public f32 rawIo(f32 x) { return x; }\n"
            "public f32 wrapIo(f32 x) { return rawIo(x); }\n"
            "public f32 usesGpu(f32 x) { return x + f32(Gpu.globalId().x); }\n"
            "@dsp public f32 unrelatedBadDsp(f32 x) { return usesGpu(x); }\n"
        )
        # Valid shader calling `ok(1.0)` succeeds despite `unrelatedBadDsp` in the loaded prelude module.
        p_ok, s_ok = self.make_pkg(
            {"Kernels.btrc": "@gpu(compute) public void k(ReadWriteBuffer<f32> o) { o[0] = ok(1.0); }\n"},
            deps=(("Pre", str(pre)),),
        )
        r_ok = build(p_ok, s_ok, target="metal")
        self.assertEqual(r_ok.diagnostics, [])
        verify_metal_live(r_ok.outputs[0], ("Shaders_qKernels_qk",))
        # 2-hop direct call into prelude @blocking(io) reports E0136.
        p_2h, s_2h = self.make_pkg(
            {"Kernels.btrc": "@gpu(compute) public void k(ReadWriteBuffer<f32> o) { o[0] = wrapIo(1.0); }\n"},
            deps=(("Pre", str(pre)),),
        )
        r_2h = build(p_2h, s_2h, target="metal")
        self.assertTrue(any("error E0136" in d for d in r_2h.diagnostics), r_2h.diagnostics)
        # 2-hop default-arg and inner-closure calls into prelude @blocking(io) report E0136 on non-C builds.
        non_c_lang = root / "lang_non_c"
        shutil.copytree(ROOT / "spec", non_c_lang)
        c_txt = (non_c_lang / "targets" / "c.btrd").read_text()
        (non_c_lang / "targets" / "c.btrd").write_text("\n".join(ln for ln in c_txt.splitlines() if not ln.startswith("@probe(")))
        p_def, s_def = self.make_pkg(
            {"Kernels.btrc": (
                "f32 helper(f32 x = wrapIo(1.0)) { return x; }\n"
                "@gpu(compute) public void k(ReadWriteBuffer<f32> o) { o[0] = helper(); }\n"
            )},
            deps=(("Pre", str(pre)),),
        )
        r_def = build(p_def, s_def, language=non_c_lang, target="c")
        self.assertTrue(any("error E0136" in d for d in r_def.diagnostics), r_def.diagnostics)
        p_inn, s_inn = self.make_pkg(
            {"Kernels.btrc": (
                "void checkInner() { @noThrow Function<f32(f32)> f = (f32 x) => { return wrapIo(x); }; }\n"
            )},
            deps=(("Pre", str(pre)),),
        )
        # Note: @noThrow doesn't forbid blocks:io; use @dsp-equivalent (@realtime) to catch prelude blocks:io via inner!
        (p_inn / "Kernels.btrc").write_text(
            "void checkInner() { @realtime Function<f32(f32)> f = (f32 x) => { return wrapIo(x); }; }\n"
        )
        r_inn = build(p_inn, s_inn, language=non_c_lang, target="c")
        self.assertTrue(any("error E0136" in d for d in r_inn.diagnostics), r_inn.diagnostics)

        # 2. gpuBuffer reassignment and `?:` ternary report truthful E0143 on wgsl/spirv/dxil,
        # while working natively as pointers on metal and cuda.
        buf_assign = (
            "@gpu(compute)\npublic void k(ReadBuffer<f32> s1, ReadBuffer<f32> s2, ReadWriteBuffer<f32> dst) {\n"
            "\tu32 i = Gpu.globalId().x;\n\tvar cur = s1;\n\tif (i > 0) { cur = s2; }\n\tdst[i] = cur[i];\n}\n"
        )
        buf_param_assign = (
            "@gpu(compute)\npublic void k(ReadBuffer<f32> s1, ReadBuffer<f32> s2, ReadWriteBuffer<f32> dst) {\n"
            "\tu32 i = Gpu.globalId().x;\n\tif (i > 0) { s1 = s2; }\n\tdst[i] = s1[i];\n}\n"
        )
        buf_tern = (
            "@gpu(compute)\npublic void k(ReadBuffer<f32> s1, ReadBuffer<f32> s2, ReadWriteBuffer<f32> dst) {\n"
            "\tu32 i = Gpu.globalId().x;\n\tvar cur = i > 0 ? s2 : s1;\n\tdst[i] = cur[i];\n}\n"
        )
        for src in (buf_assign, buf_param_assign, buf_tern):
            bp, bs = self.make_pkg({"Kernels.btrc": src})
            for tgt in ("wgsl", "spirv", "dxil"):
                with self.subTest(buf_e0143=tgt):
                    br = build(bp, bs, target=tgt)
                    self.assertGreaterEqual(len(br.diagnostics), 1)
                    self.assertTrue(all("error E0143" in d for d in br.diagnostics), br.diagnostics)
            for tgt in ("metal", "cuda"):
                with self.subTest(buf_ok=tgt):
                    br = build(bp, bs, target=tgt)
                    self.assertEqual(br.diagnostics, [])
                    if tgt == "metal":
                        verify_metal_live(br.outputs[0], ("Shaders_qKernels_qk",))
                    else:
                        verify_cuda_syntax(br.outputs[0])

        # 3. Forward-to-forward consts, shorthand splats/diags over const, vector-op const, matrix-eq const,
        # and helpers calling stage intrinsics across all 5 GPU targets + live oracles.
        full_src = (
            "const f32 B = A + 1.0;\n"
            "const f32 A = 2.0;\n"
            "const f32x4 V = f32x4(A + 1.0);\n"
            "const f32x4 V2 = V + f32x4(2.0);\n"
            "const f32x4x4 M = f32x4x4(A);\n"
            "const bool SAME = M == M;\n"
            "u32 leafId() { return Gpu.globalId().x; }\n"
            "f32x4 leafStep(f32x4 x) { return SAME ? matmul(M, x) + V2 * B : V; }\n"
            "@noThrow @gpu(compute)\n"
            "public void cs(ReadBuffer<f32x4> src, ReadWriteBuffer<f32x4> dst) {\n"
            "\tu32 i = leafId();\n"
            "\tdst[i] = leafStep(src[i]);\n"
            "}\n"
        )
        stage_helpers = (
            "u32 leafVid() { return Gpu.vertexIndex() + Gpu.instanceIndex(); }\n"
            "f32x4 leafPos() { return Gpu.pixelPosition(); }\n"
            "@gpu(vertex)\npublic f32x4 vs() { return f32x4(f32(leafVid())); }\n"
            "@gpu(pixel)\npublic f32x4 ps() { return leafPos(); }\n"
        )
        naga = find_oracle("/nix/store/*naga*/bin/naga")
        spv_val = find_oracle("/nix/store/*spirv-tools*/bin/spirv-val")
        fp, fs = self.make_pkg({"Kernels.btrc": full_src})
        fp_gfx, fs_gfx = self.make_pkg({"Kernels.btrc": full_src + stage_helpers})
        for tgt in ("metal", "wgsl", "cuda", "spirv", "dxil"):
            with self.subTest(r3_full=tgt):
                use_p, use_s = (fp, fs) if tgt == "cuda" else (fp_gfx, fs_gfx)
                res = build(use_p, use_s, target=tgt)
                self.assertEqual(res.diagnostics, [])
                out = res.outputs[0]
                if tgt == "metal":
                    verify_metal_live(out, ("Shaders_qKernels_qcs", "Shaders_qKernels_qvs", "Shaders_qKernels_qps"))
                elif tgt == "wgsl" and naga and not in_sandbox():
                    p = subprocess.run([naga, out], capture_output=True, text=True, timeout=20)
                    self.assertEqual(p.returncode, 0, p.stderr)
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
                    info = verify_dxil(raw)
                    verify_dxil_live(raw, info["bc"])

        # 4. Round-4/5 regressions: helpers returning scalar & matrix gpuBuffers on spirv/dxil,
        # hoisted `?:` in module const rejected truthfully on wgsl, and empty-code dependency/prelude errors.
        pass_buf = (
            "ReadBuffer<f32> passBuf(ReadBuffer<f32> b) { return b; }\n"
            "ReadBuffer<f32x4x4> passMat(ReadBuffer<f32x4x4> m) { return m; }\n"
            "ReadWriteBuffer<f16x4x4> passRwMat(ReadWriteBuffer<f16x4x4> m) { return m; }\n"
            "@gpu(compute)\npublic void k(ReadBuffer<f32> src, ReadBuffer<f32x4x4> ms, ReadWriteBuffer<f16x4x4> mrw, ReadWriteBuffer<f32> dst) {\n"
            "\tu32 i = Gpu.globalId().x;\n\tvar cur = passBuf(src);\n\tvar cm = passMat(ms);\n\tvar rm = passRwMat(mrw);\n"
            "\trm[i] = transpose(rm[i]);\n\tdst[i] = cur[i] + cm[i][0].x + f32(rm[i][0].x);\n}\n"
        )
        pb_p, pb_s = self.make_pkg({"Kernels.btrc": pass_buf})
        for tgt in ("spirv", "dxil"):
            with self.subTest(pass_buf=tgt):
                r_pb = build(pb_p, pb_s, target=tgt)
                self.assertEqual(r_pb.diagnostics, [])
                if tgt == "spirv":
                    verify_spirv(Path(r_pb.outputs[0]).read_bytes())
                    if spv_val and not in_sandbox():
                        p = subprocess.run([spv_val, "--target-env", "vulkan1.2", r_pb.outputs[0]],
                                           capture_output=True, text=True, timeout=20)
                        self.assertEqual(p.returncode, 0, p.stderr)
                else:
                    raw = Path(r_pb.outputs[0]).read_bytes()
                    verify_dxil_live(raw, verify_dxil(raw)["bc"])
        hoist_const = (
            "const f32 A = 1.0;\nconst f32 X = A > 0.0 ? 2.0 : 3.0;\n"
            "@gpu(compute) public void k(ReadWriteBuffer<f32> dst) { dst[Gpu.globalId().x] = X; }\n"
        )
        hc_p, hc_s = self.make_pkg({"Kernels.btrc": hoist_const})
        r_hc_wgsl = build(hc_p, hc_s, target="wgsl")
        self.assertEqual(len(r_hc_wgsl.diagnostics), 1)
        self.assertIn("error E0143: target 'wgsl'", r_hc_wgsl.diagnostics[0])
        for tgt in ("metal", "cuda", "spirv", "dxil"):
            with self.subTest(hoist_const=tgt):
                self.assertEqual(build(hc_p, hc_s, target=tgt).diagnostics, [])
        # Broken non-prelude dependency (empty-code signature propagation) reports E0102 on dxil, NOT E0900.
        bdep = root / "BadDep"
        bdep.mkdir()
        (bdep / "package.btrd").write_text("package BadDep;\n")
        (bdep / "A.btrc").write_text(
            "public MissingType bad(f32 x) { return x; }\n"
            "public f32 wrap(f32 x) { var y = bad(x); return x; }\n"
        )
        bd_p, bd_s = self.make_pkg(
            {"Kernels.btrc": "import BadDep.A;\n@gpu(compute) public void k(ReadWriteBuffer<f32> o) { o[0] = wrap(1.0); }\n"},
            deps=(("BadDep", str(bdep)),),
        )
        r_bd = build(bd_p, bd_s, target="dxil")
        self.assertTrue(any("error E0102" in d for d in r_bd.diagnostics), r_bd.diagnostics)
        self.assertFalse(any("E0900" in d for d in r_bd.diagnostics), r_bd.diagnostics)
        # Same broken signature in @prelude reports E0102 (both direct and via wrap), never silent empty outputs.
        bpre = root / "BadPreSig"
        bpre.mkdir()
        (bpre / "package.btrd").write_text("@prelude\npackage BadPreSig;\n")
        (bpre / "A.btrc").write_text(
            "public MissingType bad(f32 x) { return x; }\n"
            "public f32 wrap(f32 x) { var y = bad(x); return x; }\n"
        )
        for call_expr in ("bad(1.0)", "wrap(1.0)"):
            bp2, bs2 = self.make_pkg(
                {"Kernels.btrc": f"@gpu(compute) public void k(ReadWriteBuffer<f32> o) {{ o[0] = {call_expr}; }}\n"},
                deps=(("BadPreSig", str(bpre)),),
            )
            r_bp = build(bp2, bs2, target="metal")
            self.assertEqual(r_bp.outputs, ())
            self.assertTrue(any("error E0102" in d for d in r_bp.diagnostics), r_bp.diagnostics)

    def test_gpu_structs_zero_copy_layout_parity_and_write_buffer(self):
        src = (
            "public struct Inner { public f32 a = 1.0; public f32 b = 2.0; }\n"
            "public struct Particle {\n\tpublic f32x3 pos;\n\tpublic f32 mass = 1.0;\n\tpublic Inner extra;\n"
            "\t@mut public void scale(f32 f) { self.pos = self.pos * f; self.mass = self.mass * f; }\n"
            "\tpublic f32 energy() { return self.mass * self.extra.a; }\n}\n"
            "@align(64)\npublic struct AlignedCell { public u32 tag; public f32 val; }\n"
            "@gpu(compute)\npublic void step(ReadBuffer<Particle> src, ReadWriteBuffer<Particle> state, "
            "WriteBuffer<AlignedCell> out, Inner p0, f32 dt) {\n"
            "\tu32 i = Gpu.globalId().x;\n\tParticle p = src[i];\n\tp.scale(dt * p0.a);\n"
            "\tp.extra.a = p.energy();\n\tstate[i] = p;\n\tstate[i].scale(0.5);\n"
            "\tstate[i].extra = p0;\n\tstate[i].pos.y = p.pos.x;\n\tout[i] = AlignedCell(i, p.mass);\n}\n"
        )
        pkg, store = self.make_pkg({"Kernels.btrc": src})
        naga = find_oracle("/nix/store/*naga*/bin/naga")
        spv_val = find_oracle("/nix/store/*spirv-tools*/bin/spirv-val")
        for tgt in ("metal", "wgsl", "cuda", "spirv", "dxil"):
            with self.subTest(gpu_struct=tgt):
                res = build(pkg, store, target=tgt)
                self.assertEqual(res.diagnostics, [], f"{tgt}: {res.diagnostics}")
                out = res.outputs[0]
                if tgt == "metal":
                    msl = Path(out).read_text()
                    self.assertIn("alignas(64)", msl)
                    verify_metal_live(out, ("Shaders_qKernels_qstep",))
                elif tgt == "wgsl":
                    wgsl = Path(out).read_text()
                    self.assertIn("@align(16) @size(16) pos: vec3<f32>", wgsl)
                    self.assertIn("@align(64)", wgsl)
                    if naga and not in_sandbox():
                        p = subprocess.run([naga, out], capture_output=True, text=True, timeout=20)
                        self.assertEqual(p.returncode, 0, f"{p.stderr}\n---\n{wgsl}")
                elif tgt == "cuda":
                    self.assertIn("__align__(64)", Path(out).read_text())
                    verify_cuda_syntax(out)
                elif tgt == "spirv":
                    info = verify_spirv(Path(out).read_bytes())
                    offs = [ops[3] for op, ops in info["ops"] if op == 72 and len(ops) >= 4 and ops[2] == 35]
                    strides = {ops[2] for op, ops in info["ops"] if op == 71 and len(ops) >= 3 and ops[1] == 6}
                    non_read = [ops for op, ops in info["ops"] if op == 71 and len(ops) >= 2 and ops[1] == 25]
                    self.assertTrue({0, 16, 20}.issubset(set(offs)), offs)
                    self.assertTrue({32, 64}.issubset(strides), strides)
                    self.assertTrue(non_read, "expected SPIR-V NonReadable(25) decoration on WriteBuffer")
                    if spv_val and not in_sandbox():
                        p = subprocess.run([spv_val, "--target-env", "vulkan1.2", out], capture_output=True, text=True)
                        self.assertEqual(p.returncode, 0, p.stderr)
                else:
                    raw = Path(out).read_bytes()
                    verify_dxil_live(raw, verify_dxil(raw)["bc"])
        # WriteBuffer<S> rejects reads with E0108.
        bp, bs = self.make_pkg({"Kernels.btrc": "public struct S { public f32 x; }\n@gpu(compute) public void k(WriteBuffer<S> o) { S s = o[0]; }\n"})
        self.assertTrue(any("E0108" in d for d in build(bp, bs, target="wgsl").diagnostics))


if __name__ == "__main__":
    unittest.main()
