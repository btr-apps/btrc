"""Shader math that means the same on every target: see spec/language/gpu.btrd.

Each case is one btrc function of a number. This test runs it in a program on the CPU and in a
compute kernel on the GPU, and compares the bits: Metal on a Mac, PTX and Vulkan on a machine with
NVIDIA's driver. WGSL runs through naga on Metal, and is held to the bound that the language states.
"""

import os
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

import gpu_devices
from gpu_expected import no_gpu
from ptx_text import verify_ptx
from test_gpu import ROOT, build, find_oracle, in_sandbox, verify_spirv
from manifests import manifest

COUNT = 8192  # inputs of each case

# A number between 1/2 and 4 with a random fraction and sign: products of them fuse visibly.
INPUTS = """
u32 mixed(u32 seed) {
	u32 h = seed * 747796405 + 2891336453;
	h = ((h >> ((h >> 28) + 4)) ^ h) * 277803737;
	return (h >> 22) ^ h;
}

f32 near(u32 seed) {
	u32 h = mixed(seed);
	return Math.f32FromBits(1056964608 + (h & 16777215) + (h & 2147483648));
}

// The first 4096: every exponent with either sign and eight fractions, so zeros, subnormal numbers, infinities
// and NaN too. Then numbers between 2^-12 and 2^11, and whole numbers with halves.
f32 wide(u32 i) {
	u32 h = mixed(i);
	u32 kind = i & 7;
	u32 fraction = kind == 0 ? 0 : kind == 1 ? 1 : kind == 2 ? 0x7FFFFF : kind == 3 ? 0x400000 : h & 0x7FFFFF;
	if (i < 4096) {
		return Math.f32FromBits((i >> 3 << 23) | fraction);
	}
	return kind < 2 ? f32(h & 255) * 0.5 - 64.0 : Math.f32FromBits(0x39800000 + (h % 0x0B800000) + (h & 0x80000000));
}

// The same without subnormal numbers, which a GPU may take as zero.
f32 normal(u32 i) { return (Math.f32ToBits(wide(i)) & 0x7F800000) == 0 ? 0.0 : wide(i); }

f32 other(u32 i) { return normal(mixed(i) & 8191); }

f32x4 lanes(u32 seed) { return f32x4(near(seed), near(seed + 1000003), near(seed + 2000003), near(seed + 3000017)); }

f32x4x4 columns(u32 seed) {
	return f32x4x4(lanes(seed), lanes(seed + 11), lanes(seed + 101), lanes(seed + 1009));
}

f32 whole(f32 y) { return round(clamp(y, -9.0, 9.0)); }

u32 bits(f32 x) { return x != x ? 0x7FC00000 : Math.f32ToBits(x); }
"""

PRODUCTS = {
    "scalar": "near(i) * near(i + 7) + near(i + 13)",
    "difference": "near(i) * near(i + 7) - near(i + 5) * near(i + 13)",
    "fma": "Math.fma(near(i), near(i + 7), near(i + 13))",
    "vector": "(lanes(i) * lanes(i + 7) + lanes(i + 13)).y",
    "vector3": "(lanes(i).xyz * near(i) - lanes(i + 13).xyz).z",
    "dot2": "dot(lanes(i).xy, lanes(i + 7).zw)",
    "dot3": "dot(lanes(i).xyz, lanes(i + 7).xyz)",
    "dot4": "dot(lanes(i), lanes(i + 7))",
    "cross": "cross(lanes(i).xyz, lanes(i + 7).xyz).y",
    "reflect": "reflect(lanes(i).xyz, lanes(i + 7).xyz).x",
    "matrix by vector": "matmul(columns(i), lanes(i + 7)).x",
    "matrix by matrix": "(columns(i) * columns(i + 7))[2].w",
}
SMALL = {
    **{f"{name}": f"{name}(normal(i))" for name in ("abs", "floor", "ceil", "trunc", "round", "fract", "sign")},
    "min": "min(normal(i), other(i))",
    "max": "max(normal(i), other(i))",
    "clamp": "clamp(normal(i), -1.5, 2.0)",
    "step": "step(normal(i), other(i))",
    "mix": "mix(near(i), near(i + 7), abs(near(i + 13)) * 0.25)",
    "mix at 1": "mix(near(i), near(i + 7), 1.0)",
    "clamped lane": "clamp(lanes(i), 0.0, 1.0).z",
    "sqrt": "sqrt(normal(i))",
    "quotient": "near(i) / near(i + 7)",
    "length": "length(lanes(i))",
    "smoothstep": "smoothstep(-4.0, 4.0, near(i))",
    "unpacked unorm8": "unpackUnorm4x8(mixed(i)).y",
    "unpacked snorm8": "unpackSnorm4x8(mixed(i)).z",
    "unpacked unorm16": "unpackUnorm2x16(mixed(i)).y",
    "unpacked snorm16": "unpackSnorm2x16(mixed(i)).x",
}
# Vulkan lets a driver round a quotient and a square root less exactly. The most units in the last place there:
ROUNDED = {"sqrt": 3, "quotient": 3, "length": 3, "smoothstep": 8}
WHOLE = {
    "ones": "countOneBits(i * mixed(i))",
    "leading": "countLeadingZeros(mixed(i) >> (i & 31) >> (i >> 5 & 1))",
    "trailing": "countTrailingZeros(mixed(i) << (i & 31) << (i >> 5 & 1))",
    "reversed": "reverseBits(mixed(i))",
    "unorm8": "packUnorm4x8(f32x4(wide(i), near(i) * 0.5, normal(i), other(i)))",
    "snorm8": "packSnorm4x8(f32x4(wide(i), near(i) * 0.5, normal(i), other(i)))",
    "unorm16": "packUnorm2x16(f32x2(normal(i), near(i) * 0.5))",
    "snorm16": "packSnorm2x16(f32x2(near(i) * 0.5, normal(i)))",
}
# A number that a whole type doesn't have: `wide` gives every exponent, both infinities and NaN.
LIMITED = {
    "i32": "u32(i32(wide(i)))",
    "u32": "u32(wide(i))",
    "vector lane": "u32(i32(f32x2(wide(i), other(i)).y))",
}
LIMITED_HERE = {  # types that WGSL doesn't have
    "i8": "u32(i32(i8(wide(i))))",
    "u8": "u32(u8(wide(i)))",
    "i16": "u32(i32(i16(wide(i))))",
    "u16": "u32(u16(wide(i)))",
    # Check both words separately. XOR would give zero for both zero and U64_MAX.
    "i64": "u32(i64(wide(i)))",
    "i64 high": "u32(i64(wide(i)) >> 32)",
    "u64": "u32(u64(wide(i)))",  # 2^32 and the next f32 have low words 0 and 512.
    "u64 high": "u32(u64(wide(i)) >> 32)",
    "i8 from f16": "u32(i32(i8(f16(floor(clamp(normal(i), -1024.0, 1024.0))))))",
}
# For each function: what gives its exact value, and the most units in the last place that its result may be off.
FUNCTIONS = {
    "exp(x)": ("Math.exp(d)", 2),
    "exp2(x)": ("Math.pow(2.0, d)", 2),
    "log(x)": ("Math.log(d)", 2),
    "log2(x)": ("Math.log2(d)", 2),
    "sin(x)": ("Math.sin(d)", 2),
    "cos(x)": ("Math.cos(d)", 2),
    "tan(x)": ("Math.tan(d)", 5),
    "atan(x)": ("Math.atan(d)", 2),
    "tanh(x)": ("hyperbolicTangent(d)", 2),
    "pow(x, y)": ("Math.pow(d, f64(y))", 2),
    "pow(x, whole(y))": ("Math.pow(d, f64(whole(y)))", 2),
    "atan2(x, y)": ("Math.atan2(d, f64(y))", 3),
}
SHARED = {name: name.replace("x", "wide(i)", 1).replace("y", "wide(mixed(i) & 8191)", 1) if name.startswith(("pow", "atan2"))
          else name.replace("(x)", "(wide(i))") for name in FUNCTIONS}

WGSL_UNITS = {"tan(x)": 5, "pow(x, y)": 100, "pow(x, whole(y))": 100}  # from the CPU's result; 2 for the others


def place(bits: int) -> int:
    """The place of an f32 among all of them in order, so that neighbors differ by one."""
    return bits if bits < 0x80000000 else 0x80000000 - bits


# How far a result is from the exact value, in units in the last place of an f32. A wrong kind of result, such as
# a number for NaN, counts as a million.
DISTANCE = """
f64 distance(f32 made, f64 exact) {
	f64 size = Math.abs(exact);
	f64 result = f64(made);
	if (result != result || exact != exact) {
		return (result != result) == (exact != exact) ? 0.0 : 1000000.0;
	}
	if (size >= 340282356779733661637539395458142568448.0) {
		return Math.abs(result) == Math.inf() && (result > 0.0) == (exact > 0.0) ? 0.0 : 1000000.0;
	}
	if (size < 0.00000000000000000000000000000000000001175495) {  // a result that isn't above the subnormal ones may be zero
		return Math.abs(result) <= size * 1.000001 ? 0.0 : 1000000.0;
	}
	f64 unit = Math.f64FromBits((Math.f64ToBits(size) & 0x7FF0000000000000) - (u64(23) << 52));
	return Math.abs(result - exact) / unit;
}

f64 hyperbolicTangent(f64 x) {
	f64 a = Math.abs(x);
	f64 e = Math.exp(-2.0 * a);
	f64 y = a < 0.001 ? a - a * a * a / 3.0 : (1.0 - e) / (1.0 + e);
	return x < 0.0 ? -y : y;
}
"""

PRODUCT = """
@gpu(compute)
public void product(ReadBuffer<f32> a, ReadBuffer<f32> b, WriteBuffer<f32> output) {
	u32 i = GPU.globalId().x;
	output[i] = a[i] * b[i];
}
"""


class GpuCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        folder = tempfile.TemporaryDirectory(prefix="btrc-gpu-store-")
        cls.addClassCleanup(folder.cleanup)
        cls.store = folder.name  # one for all tests of the class, so that Library.Core is compiled once

    def setUp(self) -> None:
        self.addCleanup(self.leaves, dict(os.environ))

    def leaves(self, environment: dict[str, str]) -> None:
        """What a test sets for itself reaches the programs of every later test."""
        self.assertEqual(dict(os.environ), environment)

    def package(self, name: str, files: dict[str, str]) -> Path:
        folder = tempfile.TemporaryDirectory(prefix="btrc-gpu-math-")
        self.addCleanup(folder.cleanup)
        package = Path(folder.name) / name
        package.mkdir()
        (package / "btrc.toml").write_text(manifest(name, "Library.Core"))
        for file, text in files.items():
            (package / file).write_text(text)
        return package

    def built(self, package: Path, target: str = ""):
        result = build(package, self.store, **({"target": target} if target else {}))
        self.assertEqual(result.diagnostics, [])
        return result

    def printed(self, package: Path) -> list[str]:
        made = subprocess.run([self.built(package).executable], capture_output=True, text=True, timeout=120)
        self.assertEqual(made.returncode, 0, made.stderr)
        return made.stdout.splitlines()

    def cases(self, cases: dict[str, str], inputs: str) -> str:
        """`result(case, i)`: the bits of one case for one input."""
        lines = [f"\tif (which == {n}) {{\n\t\treturn {value if name in {**WHOLE, **LIMITED, **LIMITED_HERE} else f'bits({value})'};\n\t}}"
                 for n, (name, value) in enumerate(cases.items())]
        return f"import Library.Core.Math;\n{inputs}\npublic u32 result(u32 which, u32 i) {{\n" + "\n".join(lines) + "\n\treturn 0;\n}\n"

    def on_the_cpu(self, cases: dict[str, str], inputs: str) -> list[int]:
        text = self.cases(cases, inputs).replace("public u32 result", "@dsp public u32 result")  # audio code may call it
        package = self.package("Host", {"Cases.btrc": text, "Main.btrc": f"""import Host.Cases;

void main() {{
	for (u32 n = 0; n < {len(cases) * COUNT}; n += 1) {{
		Console.print(result(n / {COUNT}, n % {COUNT}));
	}}
}}
"""})
        return [int(line) for line in self.printed(package)]

    def validate(self, target: str, path: str) -> None:
        """Gives the shader to the validator of its format, where this machine has it."""
        if target == "ptx":
            verify_ptx(path)
        tool, options = {"spirv": ("/nix/store/*spirv-tools*/bin/spirv-val", ["--target-env", "vulkan1.2"]),
                         "wgsl": ("/nix/store/*naga*/bin/naga", [])}.get(target, ("", []))
        if tool and (validator := find_oracle(tool)) and not in_sandbox():
            checked = subprocess.run([validator, *options, path], capture_output=True, text=True, timeout=60)
            self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)

    def shader(self, target: str, cases: dict[str, str], inputs: str) -> str:
        """The compiled kernel that writes the bits of every case for every input."""
        package = self.package("Shaders", {"Cases.btrc": self.cases(cases, inputs), "Kernels.btrc": f"""import Shaders.Cases;

@gpu(compute)
public void table(WriteBuffer<u32> output) {{
	u32 n = GPU.globalId().x;
	output[n] = result(n / {COUNT}, n % {COUNT});
}}
"""})
        outputs = self.built(package, target).outputs
        path = next(path for path in outputs if "Kernels" in Path(path).name)
        self.validate(target, path)
        return path

    def on_the_gpu(self, target: str, cases: dict[str, str], inputs: str, fast: bool = False) -> list[int] | None:
        path, size = self.shader(target, cases, inputs), len(cases) * COUNT
        made = gpu_devices.run(target, path, "Shaders_qKernels_qtable", [bytes(4 * size)], size, fast)
        return None if made is None else list(memoryview(made[0]).cast("I"))

    def compare(self, cases: dict[str, str], inputs: str) -> None:
        wanted = self.on_the_cpu(cases, inputs)
        self.assertEqual(len(wanted), len(cases) * COUNT)
        for target, fast in (("metal", False), ("metal", True), ("ptx", False), ("spirv", False)):
            with self.subTest(target=target, fast=fast):
                got = self.on_the_gpu(target, cases, inputs, fast)
                if got is None:
                    no_gpu(gpu_devices.KINDS[target], f"no device for {target} here")
                wrong = {name: sum(abs(a - b) > (ROUNDED.get(name, 0) if target == "spirv" else 0)
                                   for a, b in zip(wanted[n * COUNT:(n + 1) * COUNT], got[n * COUNT:(n + 1) * COUNT]))
                         for n, name in enumerate(cases)}
                self.assertEqual({name: n for name, n in wrong.items() if n}, {})


class GpuMath(GpuCase):
    def test_products_have_the_cpus_bits(self):
        self.compare(PRODUCTS, INPUTS)

    def test_small_functions_have_the_cpus_bits(self):
        self.compare({**SMALL, **WHOLE}, INPUTS)

    def test_whole_types_stop_at_their_limits(self):
        self.compare({**LIMITED, **LIMITED_HERE}, INPUTS)

    def test_functions_have_the_cpus_bits(self):
        self.compare(SHARED, INPUTS)

    def test_wgsl_is_valid(self):
        self.shader("wgsl", {**PRODUCTS, **SMALL, **WHOLE, **LIMITED, **SHARED}, INPUTS)

    def test_wgsl_is_near_the_cpu(self):
        """WGSL lets a device regroup sums and fuse products, so the results have other bits, but not many units away."""
        naga = find_oracle("/nix/store/*naga*/bin/naga")
        if not naga or in_sandbox():
            self.skipTest("no naga here")
        wanted, size = self.on_the_cpu(SHARED, INPUTS), len(SHARED) * COUNT
        path = self.shader("wgsl", SHARED, INPUTS)
        subprocess.run([naga, path, f"{path}.spv"], check=True, timeout=60)
        made = gpu_devices.run("spirv", f"{path}.spv", "Shaders_qKernels_qtable", [bytes(4 * size)], size)
        if made is None:
            no_gpu("vulkan", "no Vulkan here")
        got = memoryview(made[0]).cast("I")
        far = dict.fromkeys(SHARED, 0)
        for n, (a, b) in enumerate(zip(wanted, got)):
            name = list(SHARED)[n // COUNT]
            if (a & 0x7FFFFFFF) <= 0x7F800000 or (b & 0x7FFFFFFF) <= 0x7F800000:  # two NaN are equal
                far[name] = max(far[name], abs(place(a) - place(b)))
        self.assertEqual({name: units for name, units in far.items() if units > WGSL_UNITS.get(name, 2)}, {})

    def test_functions_are_within_their_bounds(self):
        checks = "\n".join(f"""	f64 worst{n} = 0.0;
	for (u32 i = 0; i < 400000; i += 1) {{
		f32 x = normal(i);
		f32 y = other(i);
		f64 d = f64(x);
		worst{n} = Math.max(worst{n}, distance({name}, {exact}));
	}}
	Console.print(worst{n} <= {most}.0 ? "within" : f"{{worst{n}}}");
""" for n, (name, (exact, most)) in enumerate(FUNCTIONS.items()))
        package = self.package("Host", {"Main.btrc": f"import Library.Core.Math;\n{INPUTS}{DISTANCE}\nvoid main() {{\n{checks}}}\n"})
        made = subprocess.run([self.built(package).executable], capture_output=True, text=True, timeout=120)
        self.assertEqual(dict(zip(FUNCTIONS, made.stdout.splitlines())), dict.fromkeys(FUNCTIONS, "within"))

    def test_spirv_marks_a_product_no_contraction(self):
        """Without the mark a driver may fuse `a * b + c`, which then has other bits than on the CPU."""
        path = self.built(self.package("Shaders", {"Kernels.btrc": PRODUCT}), "spirv").outputs[0]
        ops = verify_spirv(Path(path).read_bytes())["ops"]
        products = [operands[1] for op, operands in ops if op == 133]
        self.assertEqual(len(products), 1)
        self.assertEqual([operands[0] for op, operands in ops if op == 71 and operands[1] == 42], products)
        self.validate("spirv", path)


# 16 results of each kind: texels as they are, two filtered places, sizes and a texture given to a function.
TEXTURES = """
f32x4 corner(Texture2D<f32> picture, u32 level) { return load(picture, size(picture, level) - u32x2(1, 1), level); }

@gpu(compute)
public void readAll(Texture2D<f32> picture, Texture2DArray<f32> pages, Texture3D<u32> block, Sampler smooth, WriteBuffer<f32x4> output) {
	u32 i = GPU.globalId().x;
	u32x2 at = u32x2(i & 3, i >> 2 & 3);
	f32x2 middle = f32x2(0.5, 0.5);
	u32 kind = i >> 4;
	f32x4 made = load(picture, at, 0);
	if (kind == 1) { made = load(pages, at, 1, 0); }
	if (kind == 2) {
		u32x4 b = load(block, u32x3(at.x, at.y, 1), 0);
		made = f32x4(f32(b.x), f32(b.y), f32(b.z), f32(b.w));
	}
	if (kind == 3) { made = sampleLevel(picture, smooth, middle, 0.0); }
	if (kind == 4) { made = sampleLevel(pages, smooth, f32x2(0.125, 0.375), 1, 0.0); }
	if (kind == 5) {
		u32x3 s = size(block, 0);
		made = f32x4(f32(s.x), f32(s.y), f32(s.z), f32(layers(pages)));
	}
	if (kind == 6) { made = corner(picture, 0); }
	if (kind < 7) { output[i] = made; }
}

@gpu(compute)
public void other(Texture2D<u32> picture, WriteBuffer<u32> output) { output[0] = load(picture, u32x2(0, 0), 0).x; }

@gpu(pixel)
public f32x4 shade(Texture2D<f32> picture, Texture2DArray<f32> pages, Texture3D<f32> block, Sampler smooth) {
	f32x2 at = GPU.pixelPosition().xy * 0.01;
	return sample(picture, smooth, at) + sample(pages, smooth, at, 1) + sample(block, smooth, f32x3(at.x, at.y, 0.5));
}
"""


class GpuTextures(GpuCase):
    def test_textures_are_read_and_filtered(self):
        def texels(first: int, count: int, code: str) -> bytes:
            return struct.pack(f"<{4 * count}{code}", *(first + n for n in range(4 * count)))

        given = [gpu_devices.Texture(2, (4, 4, 1), "f16", texels(0, 16, "e")), gpu_devices.Texture(5, (4, 4, 3), "f16", texels(100, 48, "e")),
                 gpu_devices.Texture(3, (4, 4, 2), "u32", texels(1000, 32, "I")), gpu_devices.SAMPLER, bytes(128 * 16)]
        texel = lambda first: [float(first + n) for n in range(4)]
        wanted = [*(texel(4 * n) for n in range(16)), *(texel(164 + 4 * n) for n in range(16)), *(texel(1064 + 4 * n) for n in range(16)),
                  *[texel(30)] * 16, *[texel(164 + 16)] * 16, *[[4.0, 4.0, 2.0, 3.0]] * 16, *[texel(60)] * 16]
        for target in ("metal", "ptx", "spirv"):
            with self.subTest(target=target):
                text = TEXTURES if target != "ptx" else TEXTURES[:TEXTURES.index("@gpu(pixel)")]
                outputs = self.built(self.package("Shaders", {"Kernels.btrc": text}), target).outputs
                path = next((path for path in outputs if ".readAll." in path), outputs[0])
                self.validate(target, path)
                made = gpu_devices.run(target, path, "Shaders_qKernels_qreadAll", given, 128)
                if made is None:
                    no_gpu(gpu_devices.KINDS[target], f"no device for {target} here")
                numbers = struct.unpack("<512f", made[-1])
                self.assertEqual([list(numbers[4 * n:4 * n + 4]) for n in range(112)], wanted)

    def test_wgsl_textures_are_valid(self):
        package = self.package("Shaders", {"Kernels.btrc": TEXTURES})
        self.validate("wgsl", self.built(package, "wgsl").outputs[0])


# Arrays in a buffer, in a value, in a constant and in a function's own variables, with indexes that only the GPU knows.
ARRAYS = """
public struct Light { public f32x3 at; public f32 power; }
public struct Mark { public bool on; public i32 count; }
public struct Scene { public f32[4] weights; public Light[2] lights; public Mat4<f32>[2] turns; public f32[2][3] rows; }
public const f32[16] CURVE = [0, 0.25, 0.5, 0.75, 1, 1.25, 1.5, 1.75, 2, 2.25, 2.5, 2.75, 3, 3.25, 3.5, 3.75];

f32[3] three(f32 first) { return [first, first * 2, first * 3]; }

f32 marked(u32 i) {
	Mark[2] marks = [Mark(true, 3), Mark(false, 4)];
	bool[4] flags = [false; 4];
	flags[(i >> 1) & 3] = marks[i & 1].on;
	marks[i & 1].count += 5;
	return (flags[1] ? 100.0 : 0.0) + f32(marks[1].count);
}

@gpu(compute)
public void step(ReadBuffer<Scene> scenes, ReadWriteBuffer<f32[4]> rows, WriteBuffer<f32> output, f32[4] gains, Mat4<f32> turn) {
	u32 i = GPU.globalId().x;
	f32 sum = scenes[i].weights[i & 3] + scenes[i].lights[i & 1].at.y + scenes[i].rows[i & 1][1] + three(gains[i & 3])[i & 1];
	for (u32 n = 0; n < 16; n += 1) { sum += CURVE[n] * CURVE[(n + i) & 15]; }
	rows[i][i & 3] += sum;
	Scene s = scenes[i];
	if (s.lights == scenes[i].lights && s.weights == scenes[i].weights) { sum += 1000.0; }
	s.turns[i & 1] = turn;
	s.lights[i & 1].at.x = 5.0;
	if (s.lights == scenes[i].lights) { sum += 2000.0; }
	output[i] = sum + matmul(s.turns[1], f32x4(1, 2, 3, 4)).x + marked(i) + s.lights[0].at.x;
}
"""


class GpuArrays(GpuCase):
    def test_arrays_are_read_and_written_by_index(self):
        scenes, rows, wanted, wanted_rows = b"", [], [], []
        curve, turn = [n / 4 for n in range(16)], [float(n * n) for n in range(16)]
        for i in range(64):
            weights, lights = [i + k / 4 for k in range(4)], [[i, i + 0.5, 0, 1], [i, i + 0.25, 0, 1]]
            turns, table = [[float(i + n + 16 * k) for n in range(16)] for k in range(2)], [i + n / 8 for n in range(6)]
            # A Light has 16 bytes for the vector, 4 for its power and 12 to align the next vector.
            scenes += struct.pack("<4f 3f4xf12x 3f4xf12x 32f 6f8x", *weights, *lights[0], *lights[1], *turns[0], *turns[1], *table)
            rows += [float(i)] * 4
            total = weights[i & 3] + lights[i & 1][1] + table[3 * (i & 1) + 1] + ((i & 3) + 1) * ((i & 1) + 1)
            total += sum(curve[n] * curve[(n + i) & 15] for n in range(16))
            wanted_rows += [i + (total if k == i & 3 else 0) for k in range(4)]
            total += 1000 + (2000 if i == 5 else 0)
            last = turn if i & 1 else turns[1]
            total += sum(last[4 * column] * (column + 1) for column in range(4))
            total += (100 if i & 7 == 2 else 0) + (9 if i & 1 else 4)
            wanted.append(total + (i if i & 1 else 5))
        given = [scenes, struct.pack("<256f", *rows), bytes(256), gpu_devices.StructValue(struct.pack("<4f", 1, 2, 3, 4)),
                 gpu_devices.Value(struct.pack("<16f", *turn))]
        for target in ("metal", "ptx", "spirv"):
            with self.subTest(target=target):
                path = self.built(self.package("Shaders", {"Kernels.btrc": ARRAYS}), target).outputs[0]
                self.validate(target, path)
                made = gpu_devices.run(target, path, "Shaders_qKernels_qstep", given, 64)
                if made is None:
                    no_gpu(gpu_devices.KINDS[target], f"no device for {target} here")
                self.assertEqual(list(struct.unpack("<64f", made[2])), wanted)
                self.assertEqual(list(struct.unpack("<256f", made[1])), wanted_rows)

    def test_wgsl_arrays_are_valid(self):
        self.validate("wgsl", self.built(self.package("Shaders", {"Kernels.btrc": ARRAYS}), "wgsl").outputs[0])


if __name__ == "__main__":
    unittest.main()
