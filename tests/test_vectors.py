"""Half-precision floats (`f16`, `bf16`), SIMD lane vectors, matrices, swizzles, `@dsp`,
and `@gpu` effect/stage checks on CPU.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_vectors
"""

import unittest

from test_build import run_program
from test_language import Case


class Vectors(Case):
    def test_dsp_and_gpu_effect_and_stage_checks(self):
        before = (
            "@dsp public f32x4 gain(f32x4 s, f32 g) {\n"
            "\treturn s * g;\n"
            "}\n\n"
            "@gpu(compute) public void saxpy(ReadBuffer<f32> a, ReadWriteBuffer<f32> out, f32 k) {\n"
            "\tu32 i = GPU.globalId().x;\n"
            "\tout[i] = a[i] * k;\n"
            "\tGPU.waitForWorkgroup();\n"
            "}\n\n"
        )
        self.prints(["4", "6"], "f32x4 r = gain(f32x4(2.0, 3.0, 4.0, 5.0), 2.0);",
                    "Console.print(r.x);", "Console.print(r.y);", before=before)
        # @dsp forbids throws, allocations, blocking, and GPU intrinsics.
        bad_dsp = "@dsp void bad() {\n\tu32 i = GPU.globalId().x;\n}\n\n"
        self.reports("Program.btrc:2:10: error E0136: 'GPU.globalId' has effect 'gpuComputeOnly', "
                     "forbidden here (gpuComputeOnly)", "", before=bad_dsp)
        # Cross-stage GPU intrinsic misuse is caught at compile time with E0136.
        bad_pixel = "@gpu(pixel) f32x4 bad() {\n\tGPU.waitForWorkgroup();\n\treturn f32x4(1.0);\n}\n\n"
        self.reports("Program.btrc:2:2: error E0149: 'GPU.waitForWorkgroup' is for the body of a compute function or a loop "
                     "there, where every thread of a workgroup comes", "", before=bad_pixel)
        bad_compute = "@gpu(compute) void bad() {\n\tdiscardPixel();\n}\n\n"
        self.reports("Program.btrc:2:2: error E0136: 'discardPixel' has effect 'gpuPixelOnly', "
                     "forbidden here (gpuPixelOnly)", "", before=bad_compute)
        # Writing to a ReadBuffer fails with E0108.
        bad_ro = "@gpu(compute) void bad(ReadBuffer<f32> ro) {\n\tro[0] = 1.0;\n}\n\n"
        self.reports("Program.btrc:2:4: error E0108: '=' needs an expression that can be assigned to", "", before=bad_ro)
        # @gpu on a class is rejected cleanly (entry-point syntax requires a return type).
        bad_cls = "@gpu(compute) class C {}\n\n"
        self.reports("Program.btrc:1:15: error E0001: expected a type, found 'class'", "", before=bad_cls)

    def test_single_rounding_half_casts_compound_broadcast_and_matrix_oob(self):
        # Single-rounding f64/i64/u64 -> f16/bf16 (no double rounding via f32!), subnormals,
        # scalar compound broadcast ops, and Atomic<f16>.
        self.prints(
            ["true", "true", "true", "true", "true", "true", "true", "true", "true", "true"],
            # Single-rounding f16/bf16 literals (zero double rounding via f32!).
            "f16 litF16 = 1.0014648428186774;",
            "Console.print(f32(litF16) == 1.0009765625);",
            "bf16 litBf16 = 1.0117187490686774;",
            "Console.print(f32(litBf16) == 1.0078125);",
            # 1.0 + 2^-11 - 2^-30 = 1.0004882803186774 -> exact f16 is 1.0 (double rounding via f32 would give 1.0009765625!)
            "f64 trapF16 = 1.0004882803186774;",
            "Console.print(f32(f16(trapF16)) == 1.0);",
            # 1.0 + 2^-8 - 2^-30 = 1.0039062490686774 -> exact bf16 is 1.0 (double rounding via f32 would give 1.0078125!)
            "f64 trapBf16 = 1.0039062490686774;",
            "Console.print(f32(bf16(trapBf16)) == 1.0);",
            # i64/u64 -> f16/bf16 exact rounding without intermediate f32 double rounding:
            # 2049 = 0x801 (ties to even 2048); 2049*16 = 32784; 2051 = 0x803 (ties to even 2052).
            "i64 bigI = 2049;",
            "Console.print(f32(f16(bigI)) == 2048.0);",
            "u64 bigU = 2051;",
            "Console.print(f32(f16(bigU)) == 2052.0);",
            # Subnormal f16 round-trip (2^-24 = 5.960464477539063e-8).
            "f16 sub = f16(5.960464477539063e-8);",
            "Console.print(f32(sub) > 0.0 && f32(sub) < 1.0e-7);",
            # Scalar compound broadcast assignments on Vec2/Vec3/Vec4.
            "f32x4 v = f32x4(2.0, 4.0, 6.0, 8.0);",
            "v += 2.0;",
            "v *= 0.5;",
            "v -= 1.0;",
            "Console.print(v == f32x4(1.0, 2.0, 3.0, 4.0));",
            # Atomic<f16> works because f16 has `scalar` category.
            "Atomic<f16> ah = Atomic<f16>(1.5);",
            "Console.print(ah.get() == 1.5);",
            "f32x3x3 m3 = f32x3x3(2.0);",
            "Console.print(m3[1] == f32x3(0.0, 2.0, 0.0));",
            before="",
            corpus="Gallery",
        )
        # Matrix column index out-of-bounds traps cleanly at runtime instead of reading past the struct.
        ws = self.program(("f32x3x3 m3 = f32x3x3(1.0);", "u32 idx = 3;", "f32x3 bad = m3[idx];",
                           "Console.print(bad.x);"), "", "Hello", {})
        res = ws.build()
        self.assertEqual(res.diagnostics, [])
        proc = run_program(res.executable)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("matrix column index out of bounds", proc.stderr)

    def test_main_cannot_read_a_compute_invocation_id(self):
        self.reports("Program.btrc:2:10: error E0136: 'GPU.globalId' has effect 'gpuComputeOnly', "
                     "forbidden here (gpuComputeOnly)", "u32 i = GPU.globalId().x;", before="")
        self.reports("Program.btrc:4:2: error E0136: 'discardPixel' has effect 'gpuPixelOnly', "
                     "forbidden here (gpuPixelOnly)", "discardPixel();")
        workspace = self.workspace()
        workspace.write("Program.btrc", "i32 main() {\n\tu32 i = GPU.vertexIndex();\n\treturn 0;\n}\n")
        result = workspace.build()
        self.assertIsNone(result.executable)
        self.assertEqual(result.diagnostics, ["Program.btrc:2:10: error E0136: 'GPU.vertexIndex' has effect "
                                             "'gpuVertexOnly', forbidden here (gpuVertexOnly)"])

    def test_main_cannot_read_a_compute_id_through_a_callback(self):
        self.reports("Program.btrc:4:31: error E0136: 'main' forbids 'gpuComputeOnly', reached 'gpuComputeOnly' "
                     "via main > place", "@noThrow Function<u32()> f = place;", "f();",
                     before="@noThrow u32 place() { return GPU.globalId().x; }\n\n")
        self.reports("Program.btrc:2:31: error E0136: 'main' forbids 'gpuComputeOnly', reached 'gpuComputeOnly' "
                     "via main", "@noThrow Function<u32()> f = () => GPU.globalId().x;", "f();", before="")

    def test_a_shader_can_call_a_helper_that_main_cannot(self):
        helper = "u32 place() { return GPU.globalId().x; }\n\n"
        self.reports("Program.btrc:4:2: error E0136: 'main' forbids 'gpuComputeOnly', reached 'gpuComputeOnly' "
                     "via main > place", "place();", before=helper)
        # Building a call runs no shader code. The host can still call its own function values.
        shader = "@gpu(compute) public void grid(u32 base) { u32 i = place() + base; }\n\n"
        self.prints(["7"], "GPUCall work = GPU.call(grid, 3);", "Function<i64()> seven = () => 7;",
                    "Console.print(seven());", before=helper + shader)
        self.reports("Program.btrc:6:32: error E0136: 'GPU.vertexIndex' has effect 'gpuVertexOnly', "
                     "forbidden here (gpuVertexOnly)", "GPUCall work = GPU.call(grid, GPU.vertexIndex());",
                     before=helper + shader)


if __name__ == "__main__":
    unittest.main()
