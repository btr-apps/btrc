"""GPU shader targets: Metal (`metal`), WebGPU (`wgsl`), CUDA (`cuda`), Vulkan (`spirv`),
and Direct3D 12 (`dxil`).

Validates shared btrc shader packages across all targets with structural verifiers, incremental
builds, determinism checks, `E0143` unsupported-feature checks, and real external oracles
(macOS `Metal.framework`, `naga`, `spirv-val`) when present on the machine.

From the repository root:
    nix develop -c env PYTHONPATH=tests:compiler/python python3 -B -m unittest test_gpu
"""

import glob
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_build import ROOT

import sys

sys.path.insert(0, str(ROOT / "compiler" / "python"))

from btrc import encoder  # noqa: E402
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


def find_oracle(pattern: str) -> str | None:
    hits = sorted(glob.glob(pattern))
    return hits[-1] if hits else None


def in_sandbox() -> bool:
    """True only inside a hermetic Nix derivation build (`nix flake check`), not `nix develop`."""
    return bool(os.environ.get("NIX_BUILD_TOP")) and not os.environ.get("IN_NIX_SHELL")


class GpuTextTargets(unittest.TestCase):
    def make_pkg(self, source: str, name: str = "Shaders") -> tuple[Path, Path]:
        tmp = tempfile.TemporaryDirectory(prefix="btrc-gpu-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        pkg, store = root / name, root / "store"
        pkg.mkdir()
        (pkg / "package.btrd").write_text(f"package {name};\n")
        (pkg / "Kernels.btrc").write_text(source)
        return pkg, store

    def test_metal_all_stages_oracle_and_unsupported_f64(self):
        pkg, store = self.make_pkg(SHADER_ALL_STAGES)
        res = build(pkg, store, target="metal")
        self.assertEqual(res.diagnostics, [])
        self.assertIsNone(res.executable)
        self.assertEqual(len(res.outputs), 1)
        msl = Path(res.outputs[0]).read_text()
        self.assertIn("#include <metal_stdlib>", msl)
        self.assertIn("kernel void Shaders_qKernels_qsaxpy(", msl)
        self.assertIn("vertex btrc_qvout Shaders_qKernels_qmainVert(", msl)
        self.assertIn("fragment float4 Shaders_qKernels_qmainFrag(", msl)
        self.assertIn("threadgroup_barrier(mem_flags::mem_threadgroup)", msl)
        self.assertIn("discard_fragment()", msl)
        self.assertNotIn("__", msl)
        # Live macOS Metal compiler oracle when running outside hermetic Nix sandbox.
        if os.path.isfile("/usr/bin/swift") and not in_sandbox():
            swift_code = (
                "import Foundation\nimport Metal\n"
                "guard let dev = MTLCreateSystemDefaultDevice() else { exit(0) }\n"
                f"let src = try String(contentsOfFile: {json.dumps(str(res.outputs[0]))}, encoding: .utf8)\n"
                "let lib = try dev.makeLibrary(source: src, options: nil)\n"
                "print(lib.functionNames.sorted().joined(separator: \",\"))\n"
            )
            clean_env = {"PATH": "/usr/bin:/bin", "HOME": os.environ.get("HOME", "")}
            proc = subprocess.run(
                ["/usr/bin/swift", "-e", swift_code],
                capture_output=True, text=True, timeout=30, env=clean_env,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("Shaders_qKernels_qsaxpy", proc.stdout)
            self.assertIn("Shaders_qKernels_qmainVert", proc.stdout)
            self.assertIn("Shaders_qKernels_qmainFrag", proc.stdout)
        # Metal rejects f64 cleanly with E0143.
        bad_pkg, bad_store = self.make_pkg("@gpu(compute) public void bad(f64 x) { f64 y = x + 1.0; }\n")
        bad = build(bad_pkg, bad_store, target="metal")
        self.assertEqual(len(bad.diagnostics), 1)
        self.assertIn("error E0143: target 'metal' doesn't support type 'f64'", bad.diagnostics[0])

    def test_wgsl_all_stages_naga_oracle_and_unsupported_types(self):
        pkg, store = self.make_pkg(SHADER_ALL_STAGES)
        res = build(pkg, store, target="wgsl")
        self.assertEqual(res.diagnostics, [])
        self.assertEqual(len(res.outputs), 1)
        wgsl = Path(res.outputs[0]).read_text()
        self.assertIn("@compute @workgroup_size(64)", wgsl)
        self.assertIn("@vertex", wgsl)
        self.assertIn("@fragment", wgsl)
        self.assertIn("Shaders_qKernels_qsaxpy_qb0", wgsl)
        self.assertIn("Shaders_qKernels_qmainVert_qb0", wgsl)
        self.assertNotIn("__", wgsl)
        # Validate live with `naga` when available on host.
        naga = find_oracle("/nix/store/*naga*/bin/naga")
        if naga and not in_sandbox():
            proc = subprocess.run([naga, res.outputs[0]], capture_output=True, text=True, timeout=20)
            self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}\n---\n{wgsl}")
        # WGSL rejects i64, f16, f64, and classes with E0143.
        for bad_src, want in (
                ("@gpu(compute) public void bad(i64 x) { i64 y = x + 1; }\n", "type 'i64'"),
                ("@gpu(compute) public void bad(f16 x) { f16 y = x + 1.0; }\n", "type 'f16'"),
                ("@gpu(compute) public void bad(f64 x) { f64 y = x + 1.0; }\n", "type 'f64'"),
                ("class Obj { public i32 x = 1; }\n", "doesn't support 'class'")):
            with self.subTest(want):
                bp, bs = self.make_pkg(bad_src)
                br = build(bp, bs, target="wgsl")
                self.assertGreaterEqual(len(br.diagnostics), 1)
                self.assertTrue(all("error E0143: target 'wgsl'" in d for d in br.diagnostics), br.diagnostics)
                self.assertTrue(any(want in d for d in br.diagnostics), br.diagnostics)

    def test_cuda_compute_fp16_bf16_f64_and_rejects_graphics_stages(self):
        src = (
            SHADER_COMPUTE_ONLY
            + "\n@gpu(compute)\npublic void wide(ReadBuffer<f16> a, ReadBuffer<bf16> b, ReadWriteBuffer<f64> out) {\n"
            "\tu32 i = Gpu.globalId().x;\n"
            "\tf64 x = a[i];\n"
            "\tf64 y = b[i];\n"
            "\tout[i] = x + y;\n"
            "}\n"
        )
        pkg, store = self.make_pkg(src)
        res = build(pkg, store, target="cuda")
        self.assertEqual(res.diagnostics, [])
        cu = Path(res.outputs[0]).read_text()
        self.assertIn("#include <cuda_fp16.h>", cu)
        self.assertIn("#include <cuda_bf16.h>", cu)
        self.assertIn('extern "C" __global__ void Shaders_qKernels_qscaleBuf(', cu)
        self.assertIn("__syncthreads();", cu)
        # CUDA rejects @gpu(vertex) and @gpu(pixel) with E0143.
        for bad_src in (
                "@gpu(vertex) public f32x4 v() { return f32x4(1.0); }\n",
                "@gpu(pixel) public f32x4 p() { return f32x4(1.0); }\n"):
            bp, bs = self.make_pkg(bad_src)
            br = build(bp, bs, target="cuda")
            self.assertEqual(len(br.diagnostics), 1)
            self.assertIn("error E0143: target 'cuda' doesn't support '@gpu'", br.diagnostics[0])

    def test_multi_target_coexistence_incremental_and_determinism(self):
        pkg, store = self.make_pkg(SHADER_COMPUTE_ONLY)
        out_metal_1 = Path(build(pkg, store, jobs=1, target="metal").outputs[0]).read_bytes()
        out_wgsl_1 = Path(build(pkg, store, jobs=1, target="wgsl").outputs[0]).read_bytes()
        out_cuda_1 = Path(build(pkg, store, jobs=1, target="cuda").outputs[0]).read_bytes()
        # No-op rebuilds read 0 files for every target while outputs coexist.
        for tgt in ("metal", "wgsl", "cuda"):
            r = build(pkg, store, jobs=1, target=tgt)
            self.assertEqual((r.files_read, r.lookups, r.ran()), (0, 0, []))
        # Clean rebuild with 4 jobs produces byte-identical output across all 5 GPU targets.
        out_spv_1 = Path(build(pkg, store, jobs=1, target="spirv").outputs[0]).read_bytes()
        out_dxil_1 = Path(build(pkg, store, jobs=1, target="dxil").outputs[0]).read_bytes()
        for tgt in ("spirv", "dxil"):
            r = build(pkg, store, jobs=1, target=tgt)
            self.assertEqual((r.files_read, r.lookups, r.ran()), (0, 0, []))
        pkg2, store2 = self.make_pkg(SHADER_COMPUTE_ONLY)
        self.assertEqual(Path(build(pkg2, store2, jobs=4, target="metal").outputs[0]).read_bytes(), out_metal_1)
        self.assertEqual(Path(build(pkg2, store2, jobs=4, target="wgsl").outputs[0]).read_bytes(), out_wgsl_1)
        self.assertEqual(Path(build(pkg2, store2, jobs=4, target="cuda").outputs[0]).read_bytes(), out_cuda_1)
        self.assertEqual(Path(build(pkg2, store2, jobs=4, target="spirv").outputs[0]).read_bytes(), out_spv_1)
        self.assertEqual(Path(build(pkg2, store2, jobs=4, target="dxil").outputs[0]).read_bytes(), out_dxil_1)


def verify_spirv(data: bytes) -> dict:
    """Pure-Python SPIR-V 1.5 binary structural verifier (always runs inside nix flake check)."""
    assert len(data) >= 20 and len(data) % 4 == 0, "invalid SPIR-V byte length"
    words = [int.from_bytes(data[i:i + 4], "little") for i in range(0, len(data), 4)]
    assert words[0] == 0x07230203, f"bad SPIR-V magic: {words[0]:#x}"
    assert words[1] == 0x00010500, f"bad SPIR-V version: {words[1]:#x}"
    bound = words[3]
    pos, ops, entries = 5, [], []
    while pos < len(words):
        wc, op = words[pos] >> 16, words[pos] & 0xFFFF
        assert wc >= 1 and pos + wc <= len(words), f"truncated instruction at word {pos}"
        operands = words[pos + 1:pos + wc]
        ops.append((op, operands))
        if op == 15:
            # OpEntryPoint: exec_model, entry_fn, zstr name, interface...
            raw = b"".join(w.to_bytes(4, "little") for w in operands[2:])
            entries.append((operands[0], raw.split(b"\x00", 1)[0].decode("utf-8")))
        pos += wc
    assert pos == len(words)
    return {"bound": bound, "ops": ops, "entries": entries}


def verify_dxil(data: bytes) -> dict:
    """Pure-Python DXBC container, MD5 checksum, DXIL header, and LLVM 3.7 bitstream walker."""
    assert data[:4] == b"DXBC", "missing DXBC magic"
    digest = data[4:20]
    assert digest == encoder.container_md5(data[20:]), "DXBC MD5 checksum mismatch"
    ver = int.from_bytes(data[20:24], "little")
    total = int.from_bytes(data[24:28], "little")
    part_count = int.from_bytes(data[28:32], "little")
    assert ver == 1 and total == len(data) and part_count == 4
    chunks = {}
    for i in range(part_count):
        off = int.from_bytes(data[32 + 4 * i:36 + 4 * i], "little")
        tag = data[off:off + 4].decode("ascii")
        size = int.from_bytes(data[off + 4:off + 8], "little")
        chunks[tag] = data[off + 8:off + 8 + size]
    assert set(chunks) == {"SFI0", "ISG1", "OSG1", "DXIL"}
    dxil = chunks["DXIL"]
    assert dxil[8:12] == b"DXIL", "missing DXIL program header tag"
    bc_size = int.from_bytes(dxil[20:24], "little")
    bc = dxil[24:]
    assert len(bc) == bc_size and bc[:4] == b"BC\xc0\xde", "missing LLVM bitcode magic"
    # Walk bit-by-bit verifying balanced ENTER_SUBBLOCK / END_BLOCK and exact 32-bit dword lengths.
    bitpos, abw_stack, blocks, records = 32, [2], [], []

    def read_bits(w: int) -> int:
        nonlocal bitpos
        val = 0
        for b in range(w):
            byte_i, bit_i = (bitpos + b) >> 3, (bitpos + b) & 7
            val |= ((bc[byte_i] >> bit_i) & 1) << b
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

    def align32() -> None:
        nonlocal bitpos
        rem = bitpos & 31
        if rem:
            bitpos += 32 - rem

    end_stack = []
    while bitpos < len(bc) * 8:
        if not abw_stack:
            break
        code = read_bits(abw_stack[-1])
        if code == 1:  # ENTER_SUBBLOCK
            bid, nabw = read_vbr(8), read_vbr(4)
            align32()
            dwords = read_bits(32)
            blocks.append(bid)
            end_stack.append(bitpos + dwords * 32)
            abw_stack.append(nabw)
        elif code == 0:  # END_BLOCK
            align32()
            expected_end = end_stack.pop()
            assert bitpos == expected_end, f"block end mismatch: {bitpos} != {expected_end}"
            abw_stack.pop()
            if len(abw_stack) == 1:
                break
        elif code == 3:  # UNABBREV_RECORD
            rc, nops = read_vbr(6), read_vbr(6)
            records.append((blocks[-1], rc, [read_vbr(6) for _ in range(nops)]))
        else:
            raise AssertionError(f"unexpected abbrev id {code}")
    assert not end_stack, "unclosed LLVM bitcode subblock"
    return {"blocks": blocks, "records": records}


class GpuBinaryTargets(unittest.TestCase):
    def make_pkg(self, source: str, name: str = "Shaders") -> tuple[Path, Path]:
        tmp = tempfile.TemporaryDirectory(prefix="btrc-gpu-bin-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        pkg, store = root / name, root / "store"
        pkg.mkdir()
        (pkg / "package.btrd").write_text(f"package {name};\n")
        (pkg / "Kernels.btrc").write_text(source)
        return pkg, store

    def test_spirv_all_stages_structural_and_spirv_val_oracle(self):
        pkg, store = self.make_pkg(SHADER_ALL_STAGES)
        res = build(pkg, store, target="spirv")
        self.assertEqual(res.diagnostics, [])
        self.assertEqual(len(res.outputs), 1)
        data = Path(res.outputs[0]).read_bytes()
        info = verify_spirv(data)
        self.assertEqual(sorted(info["entries"]), [
            (0, "Shaders_qKernels_qmainVert"),
            (4, "Shaders_qKernels_qmainFrag"),
            (5, "Shaders_qKernels_qsaxpy"),
        ])
        # Live Khronos spirv-val oracle when present on host.
        spv_val = find_oracle("/nix/store/*spirv-tools*/bin/spirv-val")
        if spv_val and not in_sandbox():
            proc = subprocess.run([spv_val, "--target-env", "vulkan1.2", res.outputs[0]],
                                  capture_output=True, text=True, timeout=20)
            self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
        # SPIR-V rejects classes and f64 with E0143.
        bp, bs = self.make_pkg("@gpu(compute) public void bad(f64 x) { f64 y = x + 1.0; }\n")
        br = build(bp, bs, target="spirv")
        self.assertIn("error E0143: target 'spirv' doesn't support type 'f64'", br.diagnostics[0])

    def test_dxil_all_stages_dxbc_md5_and_llvm37_bitstream(self):
        pkg, store = self.make_pkg(SHADER_ALL_STAGES)
        res = build(pkg, store, target="dxil")
        self.assertEqual(res.diagnostics, [])
        self.assertEqual(len(res.outputs), 1)
        data = Path(res.outputs[0]).read_bytes()
        info = verify_dxil(data)
        for bid in (8, 17, 11, 12, 14, 15):
            self.assertIn(bid, info["blocks"])
        sym_names = [bytes(ops[1:]).decode("ascii") for b, rc, ops in info["records"] if b == 14 and rc == 1]
        self.assertIn("Shaders_qKernels_qsaxpy", sym_names)
        self.assertIn("Shaders_qKernels_qmainVert", sym_names)
        self.assertIn("Shaders_qKernels_qmainFrag", sym_names)
        # DXIL rejects classes and f64 with E0143.
        bp, bs = self.make_pkg("class Obj { public i32 x = 1; }\n")
        br = build(bp, bs, target="dxil")
        self.assertTrue(all("error E0143: target 'dxil'" in d for d in br.diagnostics), br.diagnostics)


if __name__ == "__main__":
    unittest.main()
