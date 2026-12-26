"""PTX (`ptx`): the text of each construct, and kernels on an NVIDIA GPU whose bytes are the CPU's.

`ptx_text` checks every text on any machine. Where NVIDIA's driver is, it compiles the text too and runs the kernels;
elsewhere those tests are skipped. test_gpu_math has the shared math, textures and arrays of every target.
"""

import re
import struct
import unittest

import gpu_devices
import test_gpu_math
from gpu_expected import no_gpu
from ptx_text import Text, verify_ptx_files
from test_gpu import build
from test_gpu_math import COUNT, GpuCase

HEAD = "@gpu(compute) public void k(ReadBuffer<f32> a, ReadWriteBuffer<f32> b, f32 t) { u32 i = GPU.globalId().x; "

# Bits of an i32, an i64, an f64 and the short floats, each made in the ways that round.
WIDE = test_gpu_math.INPUTS + """
u32 folded(u64 x) { return u32(x) ^ u32(x >> 32); }
u32 bitsOf(f64 x) { return x != x ? 1 : folded(Math.f64ToBits(x)); }
i64 long(u32 i) { return i64(u64(mixed(i)) << 32 | u64(mixed(i + 77))) >> i64(i & 63); }
f64 double(u32 i) { return i < 4096 ? f64(wide(i)) : f64(near(i)) * f64(near(i + 7)) + f64(near(i + 13)) * 1e-9; }
// Of an f32 just beside the middle of two f16 or two bf16.
f64 between(u32 i) { return f64(near(i & 0xFFF0)) * 1.00048828125 + f64(i32(i & 15) - 7) * 1e-13; }
f16 half(u32 i) { return f16(clamp(normal(i), -60000.0, 60000.0)); }
bf16 brain(u32 i) { return bf16(normal(i)); }
"""
CASES = {
    "i64 sum": "folded(u64(long(i) + long(i + 9)))",
    "i64 product": "folded(u64(long(i) * long(i + 9)))",
    "i64 quotient": "folded(u64(long(i) / ((long(i + 9) & 0xFFFFF) + 1)))",
    "u64 remainder": "folded(u64(long(i)) % ((u64(long(i + 9)) & 0xFFFFF) + 1))",
    "i64 shift": "folded(u64(long(i) >> i64(i & 63)))",
    "u64 shift": "folded(u64(long(i)) >> u64(i & 63))",
    "i64 order": "long(i) < long(i + 9) ? 1 : 0",
    "i8 wraps": "u32(i32(i8(mixed(i)) * i8(mixed(i + 9))))",
    "i16 wraps": "u32(i32(i16(mixed(i)) + i16(mixed(i + 9))))",
    "u8 wraps": "u32(u8(mixed(i)) - u8(mixed(i + 9)))",
    "i32 quotient": "u32(i32(mixed(i)) / (i32(mixed(i + 9) & 0xFFFF) + 1))",
    "i32 remainder": "u32(i32(mixed(i)) % (i32(mixed(i + 9) & 0xFFFF) + 1))",
    "f64 sum of a product": "bitsOf(double(i) * double(i + 7) + double(i + 13))",
    "f64 fma": "bitsOf(Math.fma(double(i), double(i + 7), double(i + 13)))",
    "f64 quotient": "bitsOf(double(i) / double(i + 7))",
    "f64 root": "bitsOf(sqrt(double(i)))",
    "f32 of an f64": "bits(f32(double(i)))",
    "f16 of an f64": "bits(f32(f16(between(i))))",
    "bf16 of an f64": "bits(f32(bf16(between(i))))",
    "f16 of an f32": "bits(f32(half(i)))",
    "bf16 of an f32": "bits(f32(brain(i)))",
    "f16 sum of a product": "bits(f32(half(i) * half(i + 7) + half(i + 13)))",
    "bf16 sum of a product": "bits(f32(brain(i) * brain(i + 7) + brain(i + 13)))",
    "bf16 of an i64": "bits(f32(bf16(long(i))))",
    "bf16 of a u32": "bits(f32(bf16(mixed(i))))",
    "f32 of an i64": "bits(f32(long(i)))",
    "f32 of a u64": "bits(f32(u64(long(i))))",
    "f64 of a u64": "bitsOf(f64(u64(long(i))))",
    "i32 of an f64": "u32(i32(f64(wide(i))))",
    "u32 of an f64": "u32(f64(wide(i)))",
    "i64 of an f64": "folded(u64(i64(f64(wide(i)))))",
    "u64 of an f64": "folded(u64(f64(wide(i))))",
}


class PtxText(GpuCase):
    def ptx(self, source: str) -> dict:
        """What the one kernel `k` of a program says."""
        [made] = verify_ptx_files(self.built(self.package("Shaders", {"Kernels.btrc": source}), "ptx").outputs).values()
        return made

    def test_a_file_starts_with_what_every_card_since_2014_takes(self):
        text = self.ptx(HEAD + "b[i] = a[i] * t; }")["text"].splitlines()
        self.assertEqual(text[:4], ["// Shaders_qKernels_qk, written by btrc. Don't edit.", ".version 6.0", ".target sm_50",
                                    ".address_size 64"])
        self.assertIn(".visible .entry Shaders_qKernels_qk(.param .u64 p0[2], .param .u64 p1[2], .param .align 4 .b8 p2[4])", text)
        self.assertIn(".reqntid 64, 1, 1", text)

    def test_a_product_and_a_sum_round_twice_and_fma_once(self):
        """Every operation on floats names its rounding, so the driver may fuse none, and no number is taken as zero."""
        made = self.ptx(HEAD + "b[i] = a[i] * t + a[i + 1]; }")
        self.assertLessEqual({"mul.rn.f32", "add.rn.f32"}, made["used"])
        self.assertFalse([name for name in made["used"] if name.startswith(("fma", "mad.rn"))])
        made = self.ptx(HEAD + "b[i] = Math.fma(a[i], t, a[i + 1]); }")
        self.assertIn("fma.rn.f32", made["used"])
        self.assertNotIn("mul.rn.f32", made["used"])
        for source in (HEAD + "b[i] = sqrt(a[i] / t) - round(a[i]); }", HEAD + "b[i] = max(a[i], min(t, -a[i])) + exp(t); }"):
            for name in self.ptx(source)["used"]:
                self.assertNotIn("ftz", name)
                self.assertFalse(re.match(r"(add|sub|mul|div|sqrt)\.f", name), name)

    def test_a_number_outside_a_whole_type_becomes_its_limit_and_nan_zero(self):
        made = self.ptx(HEAD + "b[i] = f32(i32(a[i])) + f32(i64(a[i + 1])) + f32(i8(a[i + 2])); }")
        self.assertIn("cvt.rzi.s32.f32", made["used"])
        self.assertRegex(made["text"], r"cvt\.rzi\.s64\.f32 %a, (%\w+); setp\.nan\.f32 %p, \1, \1; selp\.b64 %\w+, 0, %a, %p;")
        self.assertRegex(made["text"], r"min\.s32 (%\w+), %\w+, 127;\n.*max\.s32 %\w+, \1, -128;")

    def test_branches_and_loops_go_to_labels(self):
        made = self.ptx(HEAD + "f32 sum = 0; for (u32 n = 0; n < i; n += 1) { if (a[n] > t) { break; } sum += a[n]; } b[i] = sum; }")
        self.assertRegex(made["text"], r"\{ \.reg \.pred %c; mov\.pred %c, %\w+; @%c bra %\w+; \} bra %\w+;")
        self.assertIn("setp.gt.f32", made["used"])

    def test_an_array_is_local_memory_and_a_table_global(self):
        made = self.ptx("const f32[3] TABLE = [0.5, -1.0, 2.0];\n" + HEAD + "u32[4] kept = [i, 2, 3, 4]; kept[i & 3] += 1; b[i] = TABLE[i & 1] + f32(kept[i & 3]); }")
        self.assertRegex(made["text"], r"\n\.global \.align 4 \.b32 %\w+\[3\] = \{0f3F000000, 0fBF800000, 0f40000000\};\n")
        self.assertRegex(made["text"], r"\n\.local \.align 4 \.b32 %\w+\[4\];")

    def test_a_struct_has_the_cpus_places(self):
        source = """public struct Inner { public f32x3 at; public u8 kind; public i64 far; }
@gpu(compute) public void k(ReadWriteBuffer<Inner> b, Inner given) { u32 i = GPU.globalId().x; Inner one = b[i]; one.kind = given.kind; one.far += given.far; b[i] = one; }"""
        made = self.ptx(source)
        self.assertEqual(made["parameters"], [".param .u64 p0[2]", ".param .align 16 .b8 p1[32]"])
        self.assertEqual(made["multiplied"], {32})
        self.assertLessEqual({"ld.param.u8", "st.global.b8", "st.global.b64"}, made["used"])
        self.assertIn("[p1+24]", made["text"])

    def test_a_struct_can_have_both_constant_and_mutable_fields(self):
        source = """public struct Pair { public const f32 first; public f32 second; }
@gpu(compute) public void k(WriteBuffer<f32> out, Pair pair) {
	out[GPU.globalId().x] = pair.first + pair.second;
}
"""
        made = self.ptx(source)
        self.assertEqual(made["parameters"], [".param .u64 p0[2]", ".param .align 4 .b8 p1[8]"])
        self.assertIn("[p1+4]", made["text"])

    def test_a_kernel_can_choose_a_buffer_as_it_runs(self):
        made = self.ptx("@gpu(compute) public void k(ReadBuffer<f32> a, ReadBuffer<f32> c, WriteBuffer<f32> b) { u32 i = GPU.globalId().x; var from = (i & 1) == 0 ? a : c; b[i] = from[i]; }")
        self.assertRegex(made["text"], r"(selp|mov)\.b64 %\w+, ")

    def test_a_texture_is_sixteen_objects_and_an_alpha(self):
        """The one with the texture's own number gives texels as they are, and the one with a sampler's number filters.
        The number behind them is the alpha of a format without one."""
        made = self.ptx("""@gpu(compute) public void k(Texture2D<f32> picture, Sampler smooth, WriteBuffer<f32x4> b) {
	u32 i = GPU.globalId().x;
	b[i] = load(picture, u32x2(i, 0), 0) + sampleLevel(picture, smooth, f32x2(0.5, 0.25), 0.0) + f32(size(picture, 0).x);
}""")
        self.assertEqual(made["parameters"], [".param .u64 p0[17]", ".param .u64 p1", ".param .u64 p2[2]"])
        self.assertIn("[p0+8*0]", made["text"])
        self.assertIn("[p0+8*1]", made["text"])
        self.assertIn("[p0+128]", made["text"])
        self.assertIn("tex.level.2d.v4.f32.f32", made["used"])

    def test_a_layer_count_uses_a_query_the_cuda_driver_supports(self):
        made = self.ptx("""@gpu(compute) public void k(Texture2DArray<f32> pages, WriteBuffer<u32> out) {
    out[GPU.globalId().x] = layers(pages);
}
""")
        self.assertIn("txq.level.depth.b32", made["used"])
        self.assertNotIn("txq.array_size.b32", made["used"])

    def test_a_stage_that_draws_is_an_error_where_it_is(self):
        package = self.package("Shaders", {"Kernels.btrc": "\n@gpu(pixel) public f32x4 p() { return f32x4(1.0); }\n"})
        self.assertEqual([line.partition(" error ")[2] for line in build(package, self.store, target="ptx").diagnostics],
                         ["E0143: target 'ptx' doesn't support '@gpu'"])

    def test_the_checker_sees_what_the_driver_would_refuse(self):
        text = self.ptx(HEAD + "b[i] = i > 3 ? a[i] * 2.0 : t; }")["text"]
        first = re.search(r"\.reg \.b32 (%_r\d+);", text)
        for old, new, says in ((first[0], "", "isn't declared"), ("mul.rn.f32", "mul.rn.f64", "bits"), ("0f40000000", "2", "as its bits"),
                               ("%_start:", "", ""), (first[0], first[0] * 2, "declared twice"), ("[%a]", "[%a+%a]", "one register"), ("ret;\n}", "ret;\n", "no end")):
            broken = text.replace(old, new, 1)
            self.assertNotEqual(broken, text, old)
            if says:
                with self.assertRaisesRegex(AssertionError, says):
                    Text(broken)


class PtxRuns(GpuCase):
    def test_whole_numbers_doubles_and_short_floats_have_the_cpus_bits(self):
        """The types and conversions that no other GPU target has, beside the CPU."""
        names = dict.fromkeys(CASES)
        source = f"import Library.Core.Math;\n{WIDE}\npublic u32 result(u32 which, u32 i) {{\n" + "".join(
            f"\tif (which == {n}) {{\n\t\treturn {CASES[name]};\n\t}}\n" for n, name in enumerate(names)) + "\treturn 0;\n}\n"
        kernels = f"""import Shaders.Cases;

@gpu(compute)
public void table(WriteBuffer<u32> output) {{
	u32 n = GPU.globalId().x;
	output[n] = result(n / {COUNT}, n % {COUNT});
}}
"""
        [path] = self.built(self.package("Shaders", {"Cases.btrc": source, "Kernels.btrc": kernels}), "ptx").outputs
        verify_ptx_files([path])
        size = len(CASES) * COUNT
        made = gpu_devices.run("ptx", path, "Shaders_qKernels_qtable", [bytes(4 * size)], size)
        if made is None:
            no_gpu("cuda", "no NVIDIA driver here")
        host = self.package("Host", {"Cases.btrc": source, "Main.btrc": f"""import Host.Cases;

void main() {{
	for (u32 n = 0; n < {size}; n += 1) {{
		Console.print(result(n / {COUNT}, n % {COUNT}));
	}}
}}
"""})
        wanted, got = [int(line) for line in self.printed(host)], struct.unpack(f"<{size}I", made[0])
        wrong = {name: sum(a != b for a, b in zip(wanted[n * COUNT:(n + 1) * COUNT], got[n * COUNT:(n + 1) * COUNT]))
                 for n, name in enumerate(names)}
        self.assertEqual({name: n for name, n in wrong.items() if n}, {})


if __name__ == "__main__":
    unittest.main()
