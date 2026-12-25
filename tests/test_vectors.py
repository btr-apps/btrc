"""Half-precision floats (`f16`, `bf16`), SIMD lane vectors, matrices, swizzles, `@dsp`,
and `@gpu` effect/stage checks on CPU.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest test_vectors
"""

import unittest

from test_build import run_program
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

    def test_main_can_prepare_a_call_with_an_instance_input(self):
        self.prints(["true"], "ReadBuffer<f32x4> points = GPUArguments.buffer(Handle<f32x4>());",
                    "Console.print(GPUArguments.isVertex(GPU.call(place, points)));", corpus="Gallery",
                    before="import Library.Core.Collections.Handle;\nimport Library.Core.GPU.GPUArguments;\n\n"
                           "@gpu(vertex) public f32x4 place(@vertexInput(instance) f32x4 point) { return point; }\n\n")

    def test_gpu_entry_validation_and_buffer_restrictions(self):
        self.reports("Program.btrc:4:2: error E0149: 'GPU.waitForWorkgroup' is for the body of a compute function or a loop "
                     "there, where every thread of a workgroup comes", "GPU.waitForWorkgroup();")
        # A boolean cannot be the element type of a shader buffer.
        self.reports("Program.btrc:1:22: error E0102: 'ReadBuffer<bool>' is no type: it takes a gpuelement, not bool",
                     "", before="@gpu(compute) void b(ReadBuffer<bool> x) {}\n\n")
        self.reports("Program.btrc:1:15: error E0103: expected void, found i32",
                     "", before="@gpu(compute) i32 b() { return 1; }\n\n")
        # A vertex shader returns a position or a struct with a field marked @position.
        self.reports("Program.btrc:1:14: error E0103: expected a gpuvertexoutput, found void",
                     "", before="@gpu(vertex) void b() {}\n\n")
        self.reports("Program.btrc:1:13: error E0103: expected a gpucolor, found void",
                     "", before="@gpu(pixel) void b() {}\n\n")
        # A pixel shader must return a color even when it returns a vector.
        self.reports("Program.btrc:1:13: error E0103: expected a gpucolor, found bf16x4",
                     "", before="@gpu(pixel) bf16x4 b() { return bf16x4(1.0); }\n\n")
        self.reports("Program.btrc:1:13: error E0103: expected a gpucolor, found i8x4",
                     "", before="@gpu(pixel) i8x4 b() { return i8x4(1); }\n\n")
        # Shader-to-shader, CPU-to-shader, helper-to-shader, and function-value references to @gpu entries are forbidden.
        self.reports("Program.btrc:2:26: error E0136: 'a' has effect 'gpuEntry', so it can't be called directly",
                     "", before="@gpu(compute) void a() {}\n@gpu(compute) void b() { a(); }\n\n")
        self.reports("Program.btrc:4:2: error E0136: 'a' has effect 'gpuEntry', so it can't be called directly",
                     "a();", before="@gpu(compute) void a() {}\n\n")
        self.reports("Program.btrc:2:12: error E0136: 'a' has effect 'gpuEntry', so it can't be called directly",
                     "", before="@gpu(compute) void a() {}\nvoid h() { a(); }\n\n")
        self.reports("Program.btrc:4:23: error E0136: 'a' has effect 'gpuEntry', so it can't be called directly",
                     "Function<void()> f = a;", before="@gpu(compute) void a() {}\n\n")
        # Bare alias used as a value reports a clear type-not-variable error.
        self.reports("Program.btrc:4:12: error E0101: 'f32x4' is a type, not a variable",
                     "f32x4 x = f32x4;")
        # Non-vector arguments to dot() report a clean type error instead of crashing.
        self.reports("Program.btrc:4:10: error E0106: no 'dot' takes (a number, a number)",
                     "f32 x = dot(1, 2);")
        # The host stores a matrix as data. Matrix equality runs when the program reads it.
        self.reports(
            "Program.btrc:2:21: error E0118: this constant is stored in the program, so its value is written out: "
            "numbers and other constants, or structs and arrays of them, in the body of '=='",
            "", before="const f32x4x4 M = f32x4x4(2.0);\nconst bool SAME = M == M;\n\n",
        )
        # Wrapped self-forbidding @gpu declarations (`public @gpu`, `@noThrow @gpu`) pass, while conflicting effects fail.
        self.prints(
            ["true", "true"],
            "Console.print(B == 3.0 && V.x == B && V.w == B);",
            "Console.print(M == f32x4x4(2.0));",
            before=(
                "const f32 B = A + 1.0;\nconst f32 A = 2.0;\nconst f32x4 V = f32x4(A + 1.0);\n"
                "const f32x4x4 M = f32x4x4(A);\n"
                "public @gpu(compute) void wrappedPub() {}\n"
                "@noThrow @gpu(compute) public void wrappedEff() {}\n\n"
            ),
        )
        self.reports(
            "Program.btrc:1:41: error E0136: effect 'blocks:io' conflicts with restriction 'blocks' on 'badEff'",
            "",
            before="@blocking(io) @gpu(compute) public void badEff() {}\n\n",
        )
        # Module const forbids @effect(...) intrinsics, and @inline rejects non-callable @gpu entries.
        self.reports(
            "Program.btrc:1:17: error E0118: the value of a module's constant is made of numbers, texts, operators and other constants",
            "",
            before="const f32x4 P = GPU.pixelPosition();\n\n",
        )
        self.reports(
            "Program.btrc:1:1: error E0122: '@inline' is for a function or property with a body",
            "",
            before="@inline @gpu(compute) public void badInl() {}\n\n",
        )


if __name__ == "__main__":
    unittest.main()
