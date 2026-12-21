"""Half-precision floats (`f16`, `bf16`), SIMD lane vectors, matrices, swizzles, `@dsp`,
and `@gpu` effect/stage checks on CPU.

From the repository root:
    nix develop -c env PYTHONPATH=tests:compiler/python python3 -B -m unittest test_vectors
"""

import unittest

from test_language import Case


class Vectors(Case):
    def test_f16_and_bf16_arithmetic_conversions_and_formatting(self):
        self.prints(
            ["1.5", "-2.25", "3.5", "0.5", "true", "true", "true", "2.5", "1.5", "h=1.5 b=3.5", "1", "true", "nan"],
            "f16 a = 1.5;",
            "f16 b = -2.25;",
            "f16 sum = a + 2.0;",
            "f16 prod = a * b;",
            "Console.print(a);",
            "Console.print(b);",
            "Console.print(sum);",
            "Console.print(f16(1.0) / f16(2.0));",
            "f16 nz = -0.0;",
            "f16 pz = 0.0;",
            "Console.print(nz == pz);",
            "f16 inf = f16(65504.0) * f16(2.0);",
            "Console.print(inf > f16(65504.0));",
            "f16 nanv = pz / pz;",
            "Console.print(nanv != nanv);",
            "f32 wide = a + 1.0;",
            "Console.print(wide);",
            "bf16 bf = bf16(a);",
            "Console.print(bf);",
            'bf16 bf2 = 3.5;',
            'Console.print(f"h={a} b={bf2}");',
            "Console.print(i32(a));",
            "u8 byte = 200;",
            "f16 fromByte = byte;",
            "Console.print(fromByte == 200.0);",
            "Console.print(nanv);",
            before="",
            corpus="Gallery",
        )
        # Out-of-range and inexact integer literals fail with E0105.
        self.reports("Program.btrc:4:10: error E0105: 70000.0 doesn't fit in f16", "f16 x = 70000.0;")
        self.reports("Program.btrc:4:10: error E0105: 2049 doesn't fit in f16", "f16 x = 2049;")
        self.reports("Program.btrc:4:11: error E0105: 257 doesn't fit in bf16", "bf16 x = 257;")

    def test_vectors_splats_broadcast_swizzles_and_single_eval(self):
        before = (
            "class Counter {\n"
            "\tpublic i32 calls = 0;\n"
            "\tpublic f32x4 next() {\n"
            "\t\tself.calls += 1;\n"
            "\t\treturn f32x4(1.0, 2.0, 3.0, 4.0);\n"
            "\t}\n"
            "}\n\n"
        )
        self.prints(
            ["1", "4", "6", "10", "true", "true", "true", "1", "4", "3", "2", "1", "true", "14", "1", "true", "true"],
            "f32x4 a = f32x4(1.0, 2.0, 3.0, 4.0);",
            "f32x4 b = f32x4(2.0);",
            "f32x4 c = a * 2.0 + b;",
            "Console.print(a.x);",
            "Console.print(c.x);",
            "Console.print(c.y);",
            "Console.print(c.w);",
            "Console.print(a == f32x4(1.0, 2.0, 3.0, 4.0));",
            "Console.print(a != b);",
            "f32x4 d = 2.0 * a - 1.0;",
            "Console.print(d == f32x4(1.0, 3.0, 5.0, 7.0));",
            "Counter ctr = Counter();",
            "f32x4 rev = ctr.next().abgr;",
            "Console.print(ctr.calls);",
            "Console.print(rev.x);",
            "Console.print(rev.y);",
            "Console.print(rev.z);",
            "Console.print(rev.w);",
            "a.r = 9.0;",
            "a.g += 3.0;",
            "Console.print(a.xy == f32x2(9.0, 5.0));",
            "Console.print(dot(f32x3(1.0, 2.0, 3.0), f32x3(1.0, 2.0, 3.0)));",
            "f32x3 cr = cross(f32x3(1.0, 0.0, 0.0), f32x3(0.0, 1.0, 0.0));",
            "Console.print(cr.z);",
            "f32x2 u = normalize(f32x2(3.0, 4.0));",
            "Console.print(length(f32x2(3.0, 4.0)) == 5.0);",
            "Console.print(u.x > 0.59 && u.x < 0.61 && u.y > 0.79 && u.y < 0.81);",
            before=before,
            corpus="Gallery",
        )
        # Integer vector wrapping + half-precision vector math + Optional<f32x4> + tuples.
        self.prints(
            ["-2147483648", "true", "true", "true", "3"],
            "i32x2 iv = i32x2(2147483647, -2147483648);",
            "i32x2 wrap = iv + i32x2(1, 0);",
            "Console.print(wrap.x);",
            "Console.print((-iv).y == -2147483648);",
            "f16x4 h = f16x4(1.0, 2.0, 3.0, 4.0) + f16x4(0.5);",
            "Console.print(h == f16x4(1.5, 2.5, 3.5, 4.5));",
            "bf16x2 bh = bf16x2(2.0, 4.0) / bf16x2(2.0);",
            "Console.print(bh == bf16x2(1.0, 2.0));",
            "f32x4? maybe = f32x4(1.0, 2.0, 3.0, 4.0);",
            "if (maybe != null) { Console.print(maybe.z); }",
        )

    def test_matrices_multiply_transpose_and_columns(self):
        self.prints(
            ["true", "11", "22", "33", "1", "true", "true"],
            "f32x4x4 id = f32x4x4(1.0);",
            "f32x4 v = f32x4(1.0, 2.0, 3.0, 1.0);",
            "Console.print(id * v == v);",
            "f32x4x4 tr = f32x4x4(f32x4(1.0, 0.0, 0.0, 0.0), f32x4(0.0, 1.0, 0.0, 0.0), "
            "f32x4(0.0, 0.0, 1.0, 0.0), f32x4(10.0, 20.0, 30.0, 1.0));",
            "f32x4 moved = matmul(tr, v);",
            "Console.print(moved.x);",
            "Console.print(moved.y);",
            "Console.print(moved.z);",
            "Console.print(moved.w);",
            "f32x4x4 tt = transpose(tr);",
            "Console.print(tt[0] == f32x4(1.0, 0.0, 0.0, 10.0));",
            "Console.print(matmul(tr, id) == tr);",
        )

    def test_vector_swizzle_arity_and_assignability_errors(self):
        self.reports("Program.btrc:5:14: error E0101: 'f32x2' has no component 'z'",
                     "f32x2 v = f32x2(1.0, 2.0);", "f32 bad = v.z;")
        self.reports("Program.btrc:5:16: error E0101: 'f32x4' has no component 'xr'",
                     "f32x4 v = f32x4(1.0);", "f32x2 bad = v.xr;")
        self.reports("Program.btrc:4:12: error E0106: no 'f32x4' takes (a number, a number)",
                     "f32x4 v = f32x4(1.0, 2.0);")
        self.reports("Program.btrc:5:5: error E0108: '=' needs an expression that can be assigned to",
                     "f32x4 a = f32x4(1.0);", "(a + a).x = 2.0;")
        self.reports("Program.btrc:5:2: error E0108: 'a' is a constant, so it can't be assigned",
                     "const f32x4 a = f32x4(1.0);", "a.x = 2.0;")
        self.reports("Program.btrc:5:3: error E0108: '=' needs an expression that can be assigned to",
                     "f32x4 a = f32x4(1.0);", "a.xy.x = 2.0;")
        self.reports("Program.btrc:4:2: error E0102: 'Mat4<i32>' is no type: it takes a floating, not i32",
                     "Mat4<i32> m = Mat4<i32>(1);")

    def test_dsp_and_gpu_effect_and_stage_checks(self):
        before = (
            "@dsp public f32x4 gain(f32x4 s, f32 g) {\n"
            "\treturn s * g;\n"
            "}\n\n"
            "@gpu(compute) public void saxpy(ReadBuffer<f32> a, ReadWriteBuffer<f32> out, f32 k) {\n"
            "\tu32 i = Gpu.globalId().x;\n"
            "\tout[i] = a[i] * k;\n"
            "\tworkgroupBarrier();\n"
            "}\n\n"
        )
        self.prints(["4", "6"], "f32x4 r = gain(f32x4(2.0, 3.0, 4.0, 5.0), 2.0);",
                    "Console.print(r.x);", "Console.print(r.y);", before=before)
        # @dsp forbids throws, allocations, blocking, and GPU intrinsics.
        bad_dsp = "@dsp void bad() {\n\tu32 i = Gpu.globalId().x;\n}\n\n"
        self.reports("Program.btrc:2:10: error E0136: 'Gpu.globalId' has effect 'gpuComputeOnly', "
                     "forbidden here (gpuComputeOnly)", "", before=bad_dsp)
        # Cross-stage GPU intrinsic misuse is caught at compile time with E0136.
        bad_pixel = "@gpu(pixel) f32x4 bad() {\n\tworkgroupBarrier();\n\treturn f32x4(1.0);\n}\n\n"
        self.reports("Program.btrc:2:2: error E0136: 'workgroupBarrier' has effect 'gpuComputeOnly', "
                     "forbidden here (gpuComputeOnly)", "", before=bad_pixel)
        bad_compute = "@gpu(compute) void bad() {\n\tdiscardPixel();\n}\n\n"
        self.reports("Program.btrc:2:2: error E0136: 'discardPixel' has effect 'gpuPixelOnly', "
                     "forbidden here (gpuPixelOnly)", "", before=bad_compute)
        # Writing to a ReadBuffer fails with E0108.
        bad_ro = "@gpu(compute) void bad(ReadBuffer<f32> ro) {\n\tro[0] = 1.0;\n}\n\n"
        self.reports("Program.btrc:2:4: error E0108: '=' needs an expression that can be assigned to", "", before=bad_ro)
        # @gpu on a class is rejected cleanly (entry-point syntax requires a return type).
        bad_cls = "@gpu(compute) class C {}\n\n"
        self.reports("Program.btrc:1:15: error E0001: expected a type, found 'class'", "", before=bad_cls)


if __name__ == "__main__":
    unittest.main()
