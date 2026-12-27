"""GPU shader targets: Metal (`metal`), WebGPU (`wgsl`), NVIDIA (`ptx`), Vulkan (`spirv`),
and Direct3D 12 (`dxil`).

Validates shared btrc shader packages across all 5 GPU targets with structural verifiers,
incremental builds, determinism checks, `E0143` unsupported-feature checks, independent MD5
vectors, and live external oracles (macOS `Metal.framework`, `naga`, `clang++`, `spirv-val`,
`llvm-dis`, `opt -passes=verify`, `obj2yaml`) when present on the machine.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_gpu
"""

import base64
import glob
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

from test_build import ROOT

sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc import tools  # noqa: E402
from btrc.build import build  # noqa: E402
from dxil_container import verify_dxil  # noqa: E402
from ptx_text import verify_ptx_files  # noqa: E402
from manifests import manifest  # noqa: E402
from shared_tools import own_store  # noqa: E402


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
	u32 idx = GPU.globalId().x;
	f32x4 v = src[idx];
	f32x4x4 m = f32x4x4(1.0);
	f32x4 t = matmul(transpose(m), v);
	f32x4 acc = shade(t, scale);
	for (u32 i = 0; i < 4; i += 1) {
		acc = acc + f32x4(0.25);
	}
	GPU.waitForWorkgroup();
	dst[idx] = acc;
}

@gpu(vertex)
public f32x4 mainVert(ReadBuffer<f32x4> verts, f32x4x4 mvp) {
	u32 vid = GPU.vertexIndex();
	f32x4 p = verts[vid];
	return matmul(mvp, p);
}

@gpu(pixel)
public f32x4 mainFrag(f32x4 tint) {
	f32x4 fp = GPU.pixelPosition();
	if (fp.x < 0.0) {
		discardPixel();
	}
	return normalize(fp) * tint;
}
"""

SHADER_COMPUTE_ONLY = """
@gpu(compute)
public void scaleBuf(ReadBuffer<f32x4> src, ReadWriteBuffer<f32x4> dst, f32 k) {
	u32 i = GPU.globalId().x;
	f32x4 v = src[i];
	f32x4x4 m = f32x4x4(k);
	f32x4 out = matmul(m, v);
	if (dot(out, out) > 0.0) {
		out = out + f32x4(1.0);
	}
	GPU.waitForWorkgroup();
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
	u32 idx = GPU.globalId().x;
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
	GPU.waitForWorkgroup();
	dst[idx] = v;
}
"""

SHADER_WIDE = """
@gpu(compute)
public void wide(ReadBuffer<i64> a64, ReadBuffer<i16> a16, ReadBuffer<f16> ah, ReadWriteBuffer<u64> out64, i16 s16) {
	u32 i = GPU.globalId().x;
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
public f32x4 v1(ReadBuffer<f32x4> p) { return p[GPU.vertexIndex()]; }

@gpu(vertex)
public f32x4 v2(ReadBuffer<f32x4> p) { return p[GPU.instanceIndex()]; }

@gpu(pixel)
public f32x4 p1(f32x4 c) {
	if (GPU.pixelPosition().x < 0.0) { discardPixel(); }
	return c;
}

@gpu(pixel)
public f32 p2(f32 c) { return c * 0.5; }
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


def verify_dxil_live(data: bytes, bc: bytes) -> str:
    obj2yaml = find_oracle("/nix/store/*llvm-22*/bin/obj2yaml")
    llvm_dis = find_oracle("/nix/store/*llvm-22*/bin/llvm-dis")
    llvm_opt = find_oracle("/nix/store/*llvm-22*/bin/opt")
    if in_sandbox() or not (obj2yaml and llvm_dis):
        return ""
    # LLVM's reader refuses a part that doesn't start at a multiple of 4, as after the names of a signature. Microsoft's
    # compiler makes such parts and its validator wants them: verify_dxil checks signatures itself.
    if not any(data[32 + 4 * part] % 4 for part in range(data[28])):
        p1 = subprocess.run([obj2yaml], input=data, capture_output=True, timeout=20)
        assert p1.returncode == 0, p1.stderr.decode()
    p2 = subprocess.run([llvm_dis, "-o", "-"], input=bc, capture_output=True, timeout=20)
    assert p2.returncode == 0, p2.stderr.decode()
    if llvm_opt:
        p3 = subprocess.run([llvm_opt, "-passes=verify", "-disable-output"], input=p2.stdout,
                            capture_output=True, timeout=20)
        assert p3.returncode == 0, p3.stderr.decode()
    return p2.stdout.decode()


def verify_dxil_files(paths, threads: tuple[int, int, int] = (64, 1, 1)) -> dict[str, dict]:
    """Checks every container of a build, whose compute shaders have workgroups of `threads`: what each says, by its entry point's own
    name, with its LLVM text as `ir`."""
    found = {}
    for path in map(Path, paths):
        raw, name = path.read_bytes(), path.stem.rpartition(".")[2]
        found[name] = verify_dxil(raw, threads)
        assert found[name]["entry"].endswith(f"_q{name}"), "a file is named after its entry point"
        found[name]["ir"] = verify_dxil_live(raw, found[name]["bc"])
    return found

# Two containers of Microsoft's own compiler (d3dcompiler_47.dll of Windows 11), packed by zlib. The last block of the first has room for
# all of the padding, and that of the second hasn't.
MICROSOFTS = (
    "eNpziXBy7nX+/zzm/SZWV6vt72zfafgxMjAwcDAxMLACaRMgPgHEN4D4BRDnACWDXFzdehgQAKTeBsRgDXYGcRIZQGoMDUFiEkCsAMQaQKwCxDxQPTEgO4CYDaof"
    "2SwQLi7NLWbwzUwuyi/OTytR0AjSVPDwCfZRCM5ITEktUnDOzy3IzAEyDA30DBlWr17tGezuxwE1A0T7o/GDPVwjaoB0ANBX8kA6i4OBcS4DAzPDA0GwmngGBiYh"
    "BiaGDCANsn82AwMLI5J7NBkYOI0YBMBq2YDqmByACtHcvoyBgV0Iah4XVK0UlLYDKg0OcQyZwgCyFKEPF01PALITAC+0Lzk=",
    "eNpziXBy5lfn4W8rE7osesXGpoPNzZqRgYGBh4mBgRVImwDxGSC+A8RvgLgAKBnk4uo2gQEBQOptQAzWYGcQJ50BpMbQECQmAcQKQKwBxCogc6F6YoCYA4jZoPqR"
    "zQLhxJyc/NKi4tLcYgbfzOSi/OL8tBIFjSBNBQ+fYB+F4IzElNQiBef83ILMHCDD0EDPkGG1Z7C7HwfUHBDtj8YP9nCNqAHSAUCfyQPpLA4GxrkMDMwMDwTBauIZ"
    "GJiEGJgYMoA0yA2zGRhYGJHcpMnAwGnEIABWywZUx+QAVIjm/mUMDOxCUPO4oGqloLQdUGlwiGPIFAaQpQh9uGh6ApCdANRALLU=",
)


def written(nodes: str) -> bytes:
    """The file that tools/shader-writer makes for an entry point with these nodes and nothing to do."""
    text = ("(cfg (bit_cfg 2 1 0 3 8 4 6) (tpl br (ins 11 $dst)) (tpl ret_void (ins 10)))"
            f" (entry main () (seq) {nodes})")
    return tools.ask(tempfile.gettempdir(), "shader-writer", b"bitstream", b"_q", text.encode())[1]


class GpuTargets(unittest.TestCase):
    def make_pkg(self, files: dict[str, str], name: str = "Shaders",
                 deps: tuple[tuple[str, str], ...] = ()) -> tuple[Path, Path]:
        tmp = tempfile.TemporaryDirectory(prefix="btrc-gpu-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        pkg, store = root / name, root / "store"
        pkg.mkdir()
        (pkg / "btrc.toml").write_text(manifest(name, folders=dict(deps)))
        for fname, src in files.items():
            (pkg / fname).write_text(src)
        return pkg, store

    def test_metal_wgsl_ptx_all_stages_and_live_oracles(self):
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
        self.assertIn("@compute @workgroup_size(64, 1, 1)", wgsl)
        self.assertNotIn("__", wgsl)
        naga = find_oracle("/nix/store/*naga*/bin/naga")
        if naga and not in_sandbox():
            p = subprocess.run([naga, r_w.outputs[0]], capture_output=True, text=True, timeout=20)
            self.assertEqual(p.returncode, 0, f"{p.stdout}\n{p.stderr}\n---\n{wgsl}")

        # PTX of f16, bf16 and f64, of their conversions, of an f16 constant and of a product of matrices.
        cu_src = (
            SHADER_COMPUTE_ONLY
            + "\nconst f16 HALF_K = 1.5;\n"
            + "@gpu(compute)\npublic void wide(ReadBuffer<f16> a, ReadBuffer<bf16> b, ReadWriteBuffer<f64> out) {\n"
            "\tu32 i = GPU.globalId().x;\n"
            "\tbf16 ab = bf16(a[i]);\n"
            "\tf16 ba = f16(b[i]) + HALF_K;\n"
            "\tf32x4x4 m = matmul(f32x4x4(1.0), f32x4x4(2.0));\n"
            "\tout[i] = f64(ab) + f64(ba) + f64(m[0].x);\n"
            "}\n"
        )
        cp, cs = self.make_pkg({"Kernels.btrc": cu_src})
        r_c = build(cp, cs, target="ptx")
        self.assertEqual(r_c.diagnostics, [])
        found = verify_ptx_files(r_c.outputs)
        self.assertEqual(set(found), {"scaleBuf", "wide"})
        self.assertEqual(found["wide"]["parameters"], [".param .u64 p0[2]", ".param .u64 p1[2]", ".param .u64 p2[2]"])
        self.assertLessEqual({"cvt.f32.f16", "cvt.rn.f16.f32", "add.rn.f64", "st.global.b64"}, found["wide"]["used"])
        self.assertLessEqual({2, 8}, found["wide"]["multiplied"])

    def test_cross_module_generics_inline_loops_short_circuit_and_wide_types(self):
        pkg, store = self.make_pkg({"Helpers.btrc": SHADER_HELPERS, "Kernels.btrc": SHADER_STRESS})
        naga = find_oracle("/nix/store/*naga*/bin/naga")
        spv_val = find_oracle("/nix/store/*spirv-tools*/bin/spirv-val")
        for tgt in ("metal", "wgsl", "ptx", "spirv", "dxil"):
            with self.subTest(target=tgt):
                res = build(pkg, store, target=tgt)
                self.assertEqual(res.diagnostics, [])
                kernel_out = next(p for p in res.outputs if ".Kernels" in Path(p).stem)
                if tgt == "metal":
                    verify_metal_live(kernel_out, ("Shaders_qKernels_qstress",))
                elif tgt == "wgsl" and naga and not in_sandbox():
                    p = subprocess.run([naga, kernel_out], capture_output=True, text=True, timeout=20)
                    self.assertEqual(p.returncode, 0, p.stderr)
                elif tgt == "ptx":
                    [info] = verify_ptx_files(res.outputs).values()
                    self.assertEqual(info["entry"], "Shaders_qKernels_qstress")  # `bump` is written in place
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
                    [info] = verify_dxil_files(res.outputs).values()
                    self.assertEqual(info["stage"], 0x00050060)  # cs_6_0
                    self.assertEqual(info["entry"], "Shaders_qKernels_qstress")  # `bump` is written in place
                    self.assertEqual(info["resources"], [(2, 0, 3, 3), (4, 0, 0, 0), (4, 0, 1, 1), (7, 0, 2, 2)])
                    self.assertLessEqual({16, 64}, info["multiplied"])  # the strides of f32x4 and f32x4x4
                    if info["ir"]:
                        self.assertIn("@Shaders_qKernels_qstress", info["ir"])

        # Wide integers + f16 + u8 -> i16 across Metal, PTX, SPIR-V, and DXIL.
        wp, ws = self.make_pkg({"Kernels.btrc": SHADER_WIDE})
        for tgt in ("metal", "ptx", "spirv", "dxil"):
            with self.subTest(wide=tgt):
                res = build(wp, ws, target=tgt)
                self.assertEqual(res.diagnostics, [])
                out = res.outputs[0]
                if tgt == "metal":
                    verify_metal_live(out, ("Shaders_qKernels_qwide",))
                elif tgt == "ptx":
                    verify_ptx_files(res.outputs)
                elif tgt == "spirv":
                    verify_spirv(Path(out).read_bytes())
                    if spv_val and not in_sandbox():
                        p = subprocess.run([spv_val, "--target-env", "vulkan1.2", out],
                                           capture_output=True, text=True, timeout=20)
                        self.assertEqual(p.returncode, 0, p.stderr)
                elif tgt == "dxil":
                    [info] = verify_dxil_files(res.outputs).values()
                    self.assertEqual((info["stage"], info["features"]), (0x00050063, 0x48000))  # 64 and 16 bits
                    self.assertLessEqual({2, 8}, info["multiplied"])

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
                    stages = {name: info["stage"] for name, info in verify_dxil_files(res.outputs).items()}
                    self.assertEqual(stages, {"v1": 0x00010060, "v2": 0x00010060, "p1": 0x00000060, "p2": 0x00000060})

    def test_prelude_package_and_unsupported_e0143_checks(self):
        # Shaders depending on Library.Core can use constant-divisor `/` and `%` on all 5 GPU targets
        # without unused prelude modules (`Atomic.btrc`) triggering E0143.
        own_store(self)  # what a build checks of Core is among the steps that ran
        core = ROOT / "stdlib" / "Core"
        src = (
            "@gpu(compute)\npublic void halfIdx(ReadBuffer<i32> src, ReadWriteBuffer<i32> dst) {\n"
            "\tu32 i = GPU.globalId().x;\n"
            "\tdst[i] = src[i] / 2;\n"
            "}\n"
        )
        pkg, store = self.make_pkg({"Kernels.btrc": src}, deps=(("Library.Core", str(core)),))
        for tgt in ("metal", "wgsl", "ptx", "spirv", "dxil"):
            with self.subTest(prelude=tgt):
                res = build(pkg, store, target=tgt)
                self.assertEqual(res.diagnostics, [])
                # Unused prelude modules (e.g. Atomic, String, Map) must not be checked on GPU builds.
                checked_mods = [s for s in res.ran() if s.startswith("check Library.Core.")]
                self.assertFalse(any("Atomic" in s or "Map" in s or "Vector" in s for s in checked_mods), checked_mods)
        # Calling a forbidden-effect prelude function from a GPU shader still catches E0136.
        pre_dir = pkg.parent / "BadPre"
        pre_dir.mkdir()
        (pre_dir / "btrc.toml").write_text(manifest("BadPre", prelude=True))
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
            ("ptx", "@gpu(vertex) public f32x4 v() { return f32x4(1.0); }\n", "doesn't support '@gpu'"),
            ("ptx", "@gpu(pixel) public f32x4 p() { return f32x4(1.0); }\n", "doesn't support '@gpu'"),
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
        def digest(mode: str, data: bytes) -> bytes:
            made = written(f"(digest {mode}) (bytes {' '.join(map(str, data))})")
            self.assertEqual(made[16:], data)
            return made[:16]

        # Independent MD5 verification, and an f16 that is rounded once and not first to an f32.
        self.assertEqual(written("fl16:1.0014648428186774 fl16:1.0004882803186774"), struct.pack("<2I", 0x3C01, 0x3C00))
        for length in (0, 1, 3, 55, 56, 63, 64, 127, 128):
            msg = bytes((i * 37 + 11) & 0xFF for i in range(length))
            self.assertEqual(digest("rfc", msg), hashlib.md5(msg).digest())
        self.assertEqual(digest("framed", b"ABCD" * 8).hex(), "564576a696e03e8a0c488d732ecb769c")
        self.assertEqual(digest("framed", b"ABCD" * 15).hex(), "2badd77399c8b60aeba7ae45cc157342")
        for container in map(zlib.decompress, map(base64.b64decode, MICROSOFTS)):
            self.assertEqual(digest("framed", container[20:]), container[4:20])
        for damaged, words in (("(a (b)", "unclosed '('"), ("(a))", "unmatched ')'"),
                               ("1) (macro one () 1) (macro one () 2", "the macro 'one' has two definitions"),
                               ('(a b) "', "unexpected token near ' \"'")):
            with self.assertRaises(tools.Refused) as refused:
                written(damaged)
            self.assertEqual(refused.exception.args, (words,))

        # Full all-stages binary verification + multi-target coexistence + 0-file no-op + parallel determinism.
        pkg, store = self.make_pkg({"Kernels.btrc": SHADER_ALL_STAGES})
        r_spv = build(pkg, store, jobs=1, target="spirv")
        r_dxil = build(pkg, store, jobs=1, target="dxil")
        self.assertEqual(r_spv.diagnostics, [])
        self.assertEqual(r_dxil.diagnostics, [])
        spv_bytes = Path(r_spv.outputs[0]).read_bytes()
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
        found = verify_dxil_files(r_dxil.outputs)
        self.assertEqual({name: info["stage"] for name, info in found.items()},
                         {"saxpy": 0x00050060, "mainVert": 0x00010060, "mainFrag": 0x00000060})
        for name, info in found.items():
            for bid in (8, 9, 10, 17, 11, 12, 14, 15):
                self.assertIn(bid, info["blocks"])
            if info["ir"]:
                self.assertIn(f"define void @Shaders_qKernels_q{name}()", info["ir"])
                self.assertIn("!dx.entryPoints", info["ir"])
        # Coexistence, 0-file no-op, and 4-job byte-identical determinism across all 5 targets.
        cp, cs = self.make_pkg({"Kernels.btrc": SHADER_COMPUTE_ONLY})
        outs1 = {t: [Path(out).read_bytes() for out in build(cp, cs, jobs=1, target=t).outputs]
                 for t in ("metal", "wgsl", "ptx", "spirv", "dxil")}
        for t in ("metal", "wgsl", "ptx", "spirv", "dxil"):
            r = build(cp, cs, jobs=1, target=t)
            self.assertEqual((r.files_read, r.lookups, r.ran()), (0, 0, []))
        cp2, cs2 = self.make_pkg({"Kernels.btrc": SHADER_COMPUTE_ONLY})
        for t in ("metal", "wgsl", "ptx", "spirv", "dxil"):
            self.assertEqual([Path(out).read_bytes() for out in build(cp2, cs2, jobs=4, target=t).outputs], outs1[t])

    def test_round2_edge_cases_early_return_forward_const_mut_params_buffers_and_clarify(self):
        # Forward module consts (vector/matrix/scalar), early void return, local buffer aliases,
        # mutable @gpu value params, bitwise/logical precedence, and passing buffers to helpers.
        edge_src = (
            "@gpu(compute)\n"
            "public void edge(ReadBuffer<f32x4> src, ReadWriteBuffer<f32x4> dst, f32 gain, f32x4 bias) {\n"
            "\tu32 idx = GPU.globalId().x;\n"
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
        for tgt in ("metal", "wgsl", "ptx", "spirv", "dxil"):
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
                elif tgt == "ptx":
                    verify_ptx_files(res.outputs)
                elif tgt == "spirv":
                    verify_spirv(Path(out).read_bytes())
                    if spv_val and not in_sandbox():
                        p = subprocess.run([spv_val, "--target-env", "vulkan1.2", out],
                                           capture_output=True, text=True, timeout=20)
                        self.assertEqual(p.returncode, 0, p.stderr)
                elif tgt == "dxil":
                    [info] = verify_dxil_files(res.outputs).values()
                    if ir := info["ir"]:
                        # Early `return;` in void kernel must emit `ret void`, NOT `unreachable`!
                        self.assertNotIn("unreachable", ir)
                        self.assertIn("ret void", ir)

        # SPIR-V helper taking ReadBuffer + f16x4x4 uniform value param (std140 MatrixStride 16).
        spv_buf_src = (
            "f32x4 loadAt(ReadBuffer<f32x4> b, u32 i) { return b[i]; }\n"
            "@gpu(compute)\n"
            "public void k(ReadBuffer<f32x4> src, ReadWriteBuffer<f32x4> dst, f16x4x4 mh) {\n"
            "\tu32 i = GPU.globalId().x;\n"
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
            "\tu32 i = GPU.globalId().x;\n"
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

        # PTX of constant vectors and matrices, f16x4 among them.
        cu_const = (
            "const f32x4 CS = f32x4(1.0);\n"
            "const f32x4x4 CM = f32x4x4(2.0);\n"
            "const f16x4 HV = f16x4(1.0, 2.0, 3.0, 4.0);\n"
            "@gpu(compute)\n"
            "public void k(ReadWriteBuffer<f32x4> out) {\n"
            "\tu32 i = GPU.globalId().x;\n"
            "\tout[i] = matmul(CM, CS) + f32x4(f32(HV.x));\n"
            "}\n"
        )
        cp3, cs3 = self.make_pkg({"Kernels.btrc": cu_const})
        r_cu = build(cp3, cs3, target="ptx")
        self.assertEqual(r_cu.diagnostics, [])
        self.assertEqual(set(verify_ptx_files(r_cu.outputs)), {"k"})

    def test_round3_prelude_effects_buffer_partial_consts_and_helper_stage_intrinsics(self):
        # 1. Transitive 2-hop @prelude E0136 (direct + default-arg) & unrelated broken @prelude fn (no KeyError).
        root = Path(tempfile.mkdtemp(prefix="btrc-r3-"))
        self.addCleanup(shutil.rmtree, root)
        pre = root / "Pre"
        pre.mkdir()
        (pre / "btrc.toml").write_text(manifest("Pre", prelude=True))
        (pre / "Mid.btrc").write_text(
            "public f32 ok(f32 x) { return x + 1.0; }\n"
            "@blocking(io) public f32 rawIo(f32 x) { return x; }\n"
            "public f32 wrapIo(f32 x) { return rawIo(x); }\n"
            "public f32 usesGpu(f32 x) { return x + f32(GPU.globalId().x); }\n"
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
        # while working natively as pointers on metal and ptx.
        buf_assign = (
            "@gpu(compute)\npublic void k(ReadBuffer<f32> s1, ReadBuffer<f32> s2, ReadWriteBuffer<f32> dst) {\n"
            "\tu32 i = GPU.globalId().x;\n\tvar cur = s1;\n\tif (i > 0) { cur = s2; }\n\tdst[i] = cur[i];\n}\n"
        )
        buf_param_assign = (
            "@gpu(compute)\npublic void k(ReadBuffer<f32> s1, ReadBuffer<f32> s2, ReadWriteBuffer<f32> dst) {\n"
            "\tu32 i = GPU.globalId().x;\n\tif (i > 0) { s1 = s2; }\n\tdst[i] = s1[i];\n}\n"
        )
        buf_tern = (
            "@gpu(compute)\npublic void k(ReadBuffer<f32> s1, ReadBuffer<f32> s2, ReadWriteBuffer<f32> dst) {\n"
            "\tu32 i = GPU.globalId().x;\n\tvar cur = i > 0 ? s2 : s1;\n\tdst[i] = cur[i];\n}\n"
        )
        # An array or a struct of buffers is a choice between them as well.
        buf_array = (
            "@gpu(compute)\npublic void k(ReadBuffer<f32> s1, ReadBuffer<f32> s2, ReadWriteBuffer<f32> dst) {\n"
            "\tu32 i = GPU.globalId().x;\n\tReadBuffer<f32>[2] both = [s1, s2];\n\tdst[i] = both[i & 1][i];\n}\n"
        )
        buf_struct = (
            "struct Two { ReadBuffer<f32> one; ReadBuffer<f32> two; }\n"
            "@gpu(compute)\npublic void k(ReadBuffer<f32> s1, ReadBuffer<f32> s2, ReadWriteBuffer<f32> dst) {\n"
            "\tu32 i = GPU.globalId().x;\n\tTwo both = Two(s1, s2);\n\tdst[i] = both.one[i] + both.two[i];\n}\n"
        )
        for src in (buf_assign, buf_param_assign, buf_tern, buf_array, buf_struct):
            bp, bs = self.make_pkg({"Kernels.btrc": src})
            for tgt in ("wgsl", "spirv", "dxil"):
                with self.subTest(buf_e0143=tgt):
                    br = build(bp, bs, target=tgt)
                    self.assertGreaterEqual(len(br.diagnostics), 1)
                    self.assertTrue(all("error E0143" in d for d in br.diagnostics), br.diagnostics)
            for tgt in ("metal", "ptx"):
                with self.subTest(buf_ok=tgt):
                    br = build(bp, bs, target=tgt)
                    self.assertEqual(br.diagnostics, [])
                    if tgt == "metal":
                        verify_metal_live(br.outputs[0], ("Shaders_qKernels_qk",))
                    else:
                        verify_ptx_files(br.outputs)

        # A texture can only be a parameter there and on CUDA, where it is sixteen objects. Metal takes one in any place.
        tex_head = "@gpu(compute)\npublic void k(Texture2D<f32> a, Texture2D<f32> b, WriteBuffer<f32> dst) {\n\tu32 i = GPU.globalId().x;\n"
        tex_load = "\tdst[i] = load(PICTURE, u32x2(i, 0), 0).x;\n}\n"
        for src in (
            tex_head + "\tTexture2D<f32>[2] both = [a, b];\n" + tex_load.replace("PICTURE", "both[i & 1]"),
            "struct Pair { Texture2D<f32> one; Texture2D<f32> two; }\n" + tex_head + "\tPair both = Pair(a, b);\n" + tex_load.replace("PICTURE", "both.two"),
            tex_head + tex_load.replace("PICTURE", "i > 3 ? a : b"),
            tex_head + "\tvar one = a;\n\tif (i > 3) { one = b; }\n" + tex_load.replace("PICTURE", "one"),
        ):
            tp, ts = self.make_pkg({"Kernels.btrc": src})
            for tgt in ("wgsl", "spirv", "dxil", "ptx"):
                with self.subTest(tex_e0143=tgt, src=src):
                    tr = build(tp, ts, target=tgt)
                    self.assertGreaterEqual(len(tr.diagnostics), 1)
                    self.assertTrue(all("error E0143" in d for d in tr.diagnostics), tr.diagnostics)
            with self.subTest(tex_ok="metal", src=src):
                tr = build(tp, ts, target="metal")
                self.assertEqual(tr.diagnostics, [])
                verify_metal_live(tr.outputs[0], ("Shaders_qKernels_qk",))

        # 3. Forward-to-forward consts, shorthand splats/diags over const, vector-op const, matrix-eq const,
        # and helpers calling stage intrinsics across all 5 GPU targets + live oracles.
        full_src = (
            "const f32 B = A + 1.0;\n"
            "const f32 A = 2.0;\n"
            "const f32x4 V = f32x4(A + 1.0);\n"
            "const f32x4 V2 = V + f32x4(2.0);\n"
            "const f32x4x4 M = f32x4x4(A);\n"
            "const bool SAME = M == M;\n"
            "u32 leafId() { return GPU.globalId().x; }\n"
            "f32x4 leafStep(f32x4 x) { return SAME ? matmul(M, x) + V2 * B : V; }\n"
            "@noThrow @gpu(compute)\n"
            "public void cs(ReadBuffer<f32x4> src, ReadWriteBuffer<f32x4> dst) {\n"
            "\tu32 i = leafId();\n"
            "\tdst[i] = leafStep(src[i]);\n"
            "}\n"
        )
        stage_helpers = (
            "u32 leafVid() { return GPU.vertexIndex() + GPU.instanceIndex(); }\n"
            "f32x4 leafPos() { return GPU.pixelPosition(); }\n"
            "@gpu(vertex)\npublic f32x4 vs() { return f32x4(f32(leafVid())); }\n"
            "@gpu(pixel)\npublic f32x4 ps() { return leafPos(); }\n"
        )
        naga = find_oracle("/nix/store/*naga*/bin/naga")
        spv_val = find_oracle("/nix/store/*spirv-tools*/bin/spirv-val")
        fp, fs = self.make_pkg({"Kernels.btrc": full_src})
        fp_gfx, fs_gfx = self.make_pkg({"Kernels.btrc": full_src + stage_helpers})
        for tgt in ("metal", "wgsl", "ptx", "spirv", "dxil"):
            with self.subTest(r3_full=tgt):
                use_p, use_s = (fp, fs) if tgt == "ptx" else (fp_gfx, fs_gfx)
                res = build(use_p, use_s, target=tgt)
                self.assertEqual(res.diagnostics, [])
                out = res.outputs[0]
                if tgt == "metal":
                    verify_metal_live(out, ("Shaders_qKernels_qcs", "Shaders_qKernels_qvs", "Shaders_qKernels_qps"))
                elif tgt == "wgsl" and naga and not in_sandbox():
                    p = subprocess.run([naga, out], capture_output=True, text=True, timeout=20)
                    self.assertEqual(p.returncode, 0, p.stderr)
                elif tgt == "ptx":
                    verify_ptx_files(res.outputs)
                elif tgt == "spirv":
                    verify_spirv(Path(out).read_bytes())
                    if spv_val and not in_sandbox():
                        p = subprocess.run([spv_val, "--target-env", "vulkan1.2", out],
                                           capture_output=True, text=True, timeout=20)
                        self.assertEqual(p.returncode, 0, p.stderr)
                elif tgt == "dxil":
                    found = verify_dxil_files(res.outputs)
                    self.assertEqual(set(found), {"cs", "vs", "ps"})
                    self.assertEqual([each.name for each in found["vs"]["inputs"]], ["SV_VertexID", "SV_InstanceID"])
                    self.assertEqual(found["vs"]["resources"], [(2, 1, 0, 0)])  # the draw's first vertex and instance
                    self.assertEqual([each.name for each in found["ps"]["inputs"]], ["SV_Position"])

        # Helpers return scalar and matrix buffers in SPIR-V and DXIL.
        pass_buf = (
            "ReadBuffer<f32> passBuf(ReadBuffer<f32> b) { return b; }\n"
            "ReadBuffer<f32x4x4> passMat(ReadBuffer<f32x4x4> m) { return m; }\n"
            "ReadWriteBuffer<f16x4x4> passRwMat(ReadWriteBuffer<f16x4x4> m) { return m; }\n"
            "@gpu(compute)\npublic void k(ReadBuffer<f32> src, ReadBuffer<f32x4x4> ms, ReadWriteBuffer<f16x4x4> mrw, ReadWriteBuffer<f32> dst) {\n"
            "\tu32 i = GPU.globalId().x;\n\tvar cur = passBuf(src);\n\tvar cm = passMat(ms);\n\tvar rm = passRwMat(mrw);\n"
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
                    [info] = verify_dxil_files(r_pb.outputs).values()
                    self.assertLessEqual({4, 32, 64}, info["multiplied"])
        # Broken non-prelude dependency (empty-code signature propagation) reports E0102 on dxil, NOT E0900.
        bdep = root / "BadDep"
        bdep.mkdir()
        (bdep / "btrc.toml").write_text(manifest("BadDep"))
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
        (bpre / "btrc.toml").write_text(manifest("BadPreSig", prelude=True))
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

    def test_a_constant_cannot_lose_the_statements_it_needs(self):
        source = ("const f32 A = 1.0;\nconst f32 X = A > 0.0 ? 2.0 : 3.0;\n"
                  "@gpu(compute) public void k(ReadWriteBuffer<f32> dst) { dst[GPU.globalId().x] = X; }\n")
        package, store = self.make_pkg({"Kernels.btrc": source})
        errors = build(package, store, target="wgsl").diagnostics
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("Kernels.btrc:2:", errors[0])
        self.assertIn("error E0143: target 'wgsl'", errors[0])
        for target in ("metal", "ptx", "spirv", "dxil"):
            with self.subTest(target=target):
                self.assertEqual(build(package, store, target=target).diagnostics, [])

    def test_gpu_structs_zero_copy_layout_parity_and_write_buffer(self):
        src = (
            "public struct Inner { public f32 a = 1.0; public f32 b = 2.0; }\n"
            "public struct Particle {\n\tpublic f32x3 pos;\n\tpublic f32 mass = 1.0;\n\tpublic Inner extra;\n"
            "\t@mut public void scale(f32 f) { self.pos = self.pos * f; self.mass = self.mass * f; }\n"
            "\tpublic f32 energy() { return self.mass * self.extra.a; }\n}\n"
            "@align(64)\npublic struct AlignedCell { public u32 tag; public f32 val; }\n"
            "@gpu(compute)\npublic void step(ReadBuffer<Particle> src, ReadWriteBuffer<Particle> state, "
            "WriteBuffer<AlignedCell> out, Inner p0, f32 dt) {\n"
            "\tu32 i = GPU.globalId().x;\n\tParticle p = src[i];\n\tp.scale(dt * p0.a);\n"
            "\tp.extra.a = p.energy();\n\tstate[i] = p;\n\tstate[i].scale(0.5);\n"
            "\tstate[i].extra = p0;\n\tstate[i].pos.y = p.pos.x;\n\tout[i] = AlignedCell(i, p.mass);\n}\n"
        )
        pkg, store = self.make_pkg({"Kernels.btrc": src})
        naga = find_oracle("/nix/store/*naga*/bin/naga")
        spv_val = find_oracle("/nix/store/*spirv-tools*/bin/spirv-val")
        for tgt in ("metal", "wgsl", "ptx", "spirv", "dxil"):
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
                elif tgt == "ptx":
                    [info] = verify_ptx_files(res.outputs).values()
                    self.assertLessEqual({32, 64}, info["multiplied"])  # the strides of Particle and AlignedCell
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
                    [info] = verify_dxil_files(res.outputs).values()
                    self.assertLessEqual({16, 20}, info["added"])  # the same offsets and strides as in SPIR-V
                    self.assertLessEqual({32, 64}, info["multiplied"])
        # WriteBuffer<S> rejects reads with E0108.
        bp, bs = self.make_pkg({"Kernels.btrc": "public struct S { public f32 x; }\n@gpu(compute) public void k(WriteBuffer<S> o) { S s = o[0]; }\n"})
        self.assertTrue(any("E0108" in d for d in build(bp, bs, target="wgsl").diagnostics))


if __name__ == "__main__":
    unittest.main()
