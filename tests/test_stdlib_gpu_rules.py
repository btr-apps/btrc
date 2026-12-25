"""The same scenes and the same wrong calls on every GPU device: equal pictures, and equal errors.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_stdlib_gpu_rules.py
"""

from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from gpu_debug_layer import without_layer
from gpu_rule_calls import CALLS_EXPECTED, CALLS_SRC, STARTS_EXPECTED, STRIDE_EXPECTED
from gpu_rule_compute import COMPUTE_EXPECTED, COMPUTE_IMPORTS, COMPUTE_SRC
from gpu_rule_scenes import HLSL, MSL, RULES_SRC, SOFTWARE_MAIN
from gpu_rule_values import VALUES_EXPECTED, VALUES_SRC
from test_stdlib_gpu_faults import find_lavapipe
from real_headers import REAL_WINDOWS
from test_stdlib_gpu_vk_d3d12 import HLSL_KERNEL_SRC, build_d3d12_program, find_wine, find_zig_bin, run_windows_program
from test_stdlib_gpu_xplat import LANGUAGE, build, cross_target_sdkroot, find_vulkan_loader, make_gpu_app, run_gpu_app

PROGRAM = COMPUTE_IMPORTS + RULES_SRC + CALLS_SRC + VALUES_SRC + COMPUTE_SRC

METAL_MAIN = f"""
string mslSource() {{
	return {json.dumps(MSL)};
}}

ShaderModule metal(string name, GPUShaderStage stage, Vector<ShaderBindingInfo> bindings = [], i32 x = 1, i32 y = 1, i32 z = 1, Vector<ShaderVariable>? inputs = null) {{
	Vector<ShaderVariable>? outputs = stage == GPUShaderStage.Pixel ? [ShaderVariable(0)] : null;
	return ShaderModule(ShaderFormat.MSL, ShaderReflection(name, stage, workgroupX = x, workgroupY = y, workgroupZ = z, bindings = bindings, inputs = inputs, outputs = outputs), mslSource());
}}

void main() {{
	GPUDevice dev = createForBackend(GPUBackendKind.Metal); try {{
	GPUDevice other = createForBackend(GPUBackendKind.Metal, smallLimits()); try {{
		Kernels k = Kernels(
			metal("pulled", GPUShaderStage.Vertex, inputs = pulledInputs()), metal("numbered", GPUShaderStage.Vertex), metal("shaded", GPUShaderStage.Pixel),
			metal("copyWords", GPUShaderStage.Compute, copyBindings()), metal("paint", GPUShaderStage.Compute, paintBindings()),
			metal("copyWords", GPUShaderStage.Compute, copyBindings(), WIDE_X, WIDE_Y, WIDE_Z),
			metal("placed", GPUShaderStage.Vertex), metal("tinted", GPUShaderStage.Pixel), metal("mixed", GPUShaderStage.Pixel, mixedBindings())
		);
		runRules(dev, other, k);
		runCalls(dev, other, k);
		runValues(dev, other, k);
		runCompute(dev);
		strideOfNothing(Canvas(dev), k);
		startNumbers(Canvas(dev), k.numbered, k.shaded);
	}} finally {{ other.close(); }} }} finally {{ dev.close(); }}
}}
"""

# What reads a shader's bindings refuses a damaged file before the driver gets it.
DAMAGED_CODE = """
void damagedCode(GPUDevice dev, MemoryRange<u8> code, Function<ShaderModule(MemoryRange<u8>)> moduleOf) {
	MemoryRange<u8> renamed = code.clone();
	renamed[0] = 0x41;
	wrong("a shader file of another format", () => dev.createComputePipeline(moduleOf(renamed)).close());
	wrong("a shader file without all of its header", () => dev.createComputePipeline(moduleOf(code.subrange(0, 16))).close());
	wrong("a shader file with little more than its header", () => dev.createComputePipeline(moduleOf(code.subrange(0, 40))).close());
}
"""
DAMAGED_EXPECTED = [f"a shader file {what}: InvalidArgumentError" for what in ("of another format", "without all of its header", "with little more than its header")]

VULKAN_MAIN = DAMAGED_CODE + """
ShaderModule spirv(string name, GPUShaderStage stage, i32 x = 1, i32 y = 1, i32 z = 1) {
	string folder = Env.get("RULES_SPIRV") || "";
	return ShaderModule.fromSPIRV("main", stage, File.readBytes(f"{folder}/{name}.spv"), x, y, z);
}

void main() {
	GPUDevice dev = createForBackend(GPUBackendKind.Vulkan); try {
	GPUDevice other = createForBackend(GPUBackendKind.Vulkan, smallLimits()); try {
		Kernels k = Kernels(
			spirv("pulled", GPUShaderStage.Vertex), spirv("numbered", GPUShaderStage.Vertex), spirv("shaded", GPUShaderStage.Pixel),
			spirv("copyWords", GPUShaderStage.Compute), spirv("paint", GPUShaderStage.Compute),
			spirv("copyWords", GPUShaderStage.Compute, WIDE_X, WIDE_Y, WIDE_Z),
			spirv("placed", GPUShaderStage.Vertex), spirv("tinted", GPUShaderStage.Pixel), spirv("mixed", GPUShaderStage.Pixel)
		);
		runRules(dev, other, k);
		runCalls(dev, other, k, spirv("placedUniform", GPUShaderStage.Vertex), spirv("tintedUniform", GPUShaderStage.Pixel));
		runValues(dev, other, k);
		runCompute(dev);
		strideOfNothing(Canvas(dev), k);
		startNumbers(Canvas(dev), k.numbered, k.shaded);
		damagedCode(dev, File.readBytes(f"{Env.get("RULES_SPIRV") || ""}/copyWords.spv"), (MemoryRange<u8> code) => ShaderModule.fromSPIRV("main", GPUShaderStage.Compute, code));
	} finally { other.close(); } } finally { dev.close(); }
}
"""


# Only the rules program needs these calls. The failing-driver test shares the kernel definitions.
D3D12_CHECKS = f"""
/// "numbered" as btrc compiles it: it adds the first vertex and the first instance, which are in b0 of space 1.
ShaderModule withStart(string register) {{
	string source = "cbuffer Start : register(" + register + ", space1) {{ uint firstVertex; uint firstInstance; }};" + {json.dumps(HLSL["numbered"][1].replace("uint corner", "id += firstVertex; copy += firstInstance; uint corner"))};
	return ShaderModule.fromDXIL("numbered", GPUShaderStage.Vertex, compileHlsl("numbered", "vs_5_1", source));
}}

void wrongStart(Canvas c, Kernels k) {{
	wrong("the start in another register", () => startNumbers(c, withStart("b3"), k.shaded));
}}

/// Without a declaration, a compiled shader of model 5 tells the size of a block in rows of 16 bytes. A draw that leaves
/// out a row is refused. One that fills the last row in part gets zeros for the rest, and nothing of an earlier draw.
void leftConstants(Canvas c, Kernels k) {{
	GPURenderPipeline pipe = mixedPipeline(c.dev, k.placed, dxil("mixed", GPUShaderStage.Pixel)); try {{
		drawTooFew(c, pipe);
		drawWith(c, pipe, (GPUCommandEncoder enc) => {{
			enc.setPushConstants(0, SHADER_STAGE_VERTEX, floats([2.0]));
			enc.setPushConstants(0, SHADER_STAGE_PIXEL, floats([0.2, 0.0, 0.0, 1.0, 0.0, 0.4, 0.0, 0.0]));
			enc.draw(6);
			enc.setPushConstants(0, SHADER_STAGE_VERTEX, floats([5.0]));
			enc.setPushConstants(0, SHADER_STAGE_PIXEL, floats([0.2, 0.0, 0.0, 1.0, 0.0]));
			enc.draw(6);
		}});
		Console.print(f"part of a row of push constants: {{picture(c.color, 1)}}");
	}} finally {{ pipe.close(); }}
}}
"""

D3D12_MAIN = HLSL_KERNEL_SRC + DAMAGED_CODE + f"""
ShaderModule dxil(string name, GPUShaderStage stage, Vector<ShaderBindingInfo> bindings = [], i32 x = 1, i32 y = 1, i32 z = 1) {{
	Map<string, string> sources = {{{", ".join(f"{json.dumps(name)}: {json.dumps(source)}" for name, (_, source) in HLSL.items())}}};
	string profile = stage == GPUShaderStage.Vertex ? "vs_5_0" : (stage == GPUShaderStage.Pixel ? "ps_5_0" : "cs_5_0");
	return ShaderModule.fromEmbedded(ShaderFormat.DXIL, ShaderReflection(name, stage, workgroupX = x, workgroupY = y, workgroupZ = z, bindings = bindings), compileHlsl(name, profile, sources[name] || ""));
}}

void main() {{
	DebugLayer layer = DebugLayer.start();
	GPUDevice dev = createForBackend(GPUBackendKind.D3D12); try {{
	GPUDevice other = createForBackend(GPUBackendKind.D3D12, smallLimits()); try {{
		Kernels k = Kernels(
			dxil("pulled", GPUShaderStage.Vertex), dxil("numbered", GPUShaderStage.Vertex), dxil("shaded", GPUShaderStage.Pixel),
			dxil("copyWords", GPUShaderStage.Compute), dxil("paint", GPUShaderStage.Compute, paintBindings()),
			dxil("copyWords", GPUShaderStage.Compute, x = WIDE_X, y = WIDE_Y, z = WIDE_Z),
			dxil("placed", GPUShaderStage.Vertex), dxil("tinted", GPUShaderStage.Pixel), dxil("mixed", GPUShaderStage.Pixel, mixedBindings())
		);
		runRules(dev, other, k);
		runCalls(dev, other, k);
		runValues(dev, other, k);
		runCompute(dev);
		strideOfNothing(Canvas(dev), k);
		startNumbers(Canvas(dev), withStart("b0"), k.shaded);
		wrongStart(Canvas(dev), k);
		leftConstants(Canvas(dev), k);
		damagedCode(dev, compileHlsl("copyWords", "cs_5_0", {json.dumps(HLSL["copyWords"][1])}), (MemoryRange<u8> code) => ShaderModule.fromDXIL("copyWords", GPUShaderStage.Compute, code));
	}} finally {{ other.close(); }} }} finally {{ dev.close(); }}
	layer.finish();
}}
"""


def find_glslang() -> str | None:
    """Khronos' reference compiler, which makes SPIR-V of HLSL."""
    return shutil.which("glslang") or next(iter(sorted(glob.glob("/nix/store/*-glslang-*-bin/bin/glslang"), reverse=True)), None)


def compile_hlsl(glslang: str, folder: Path) -> None:
    """Compiles every shader of `HLSL` to `<name>.spv`, with the binding numbers that `ShaderModule.fromSPIRV` names."""
    for name, (profile, source) in HLSL.items():
        (folder / f"{name}.hlsl").write_text(source)
        stage = {"vs": "vert", "ps": "frag", "cs": "comp"}[profile[:2]]
        shifts = [part for kind in ("texture", "image") for part in (f"--shift-{kind}-binding", "16")]
        for suffix in (("", "Uniform") if name in ("placed", "tinted") else ("",)):
            flags = ["-DUNIFORM_BUFFERS=1"] if suffix else []
            command = [glslang, "-D", "-V", "-S", stage, "-e", "main", *shifts, *flags, "-o", f"{name}{suffix}.spv", f"{name}.hlsl"]
            told = subprocess.run(command, cwd=folder, capture_output=True, text=True)
            if told.returncode or "WARNING" in told.stdout:
                raise AssertionError(told.stdout + told.stderr)


# A shader asks for a way of computing with floats, and a device that lacks it is told so. Without the first mode NVIDIA's
# driver takes `abs` for a number, and gives 2.
FLOAT_MODES = {"SignedZeroInfNanPreserve": (4466, 4461), "DenormPreserve": (4464, 4459)}
FLOAT_MODE_SHADER = """#version 450
#extension GL_EXT_spirv_intrinsics : require
spirv_execution_mode(extensions = ["SPV_KHR_float_controls"], capabilities = [%d], %d, 32);
layout(local_size_x = 4) in;
layout(std430, binding = 0) buffer Numbers { float a[]; };
void main() { uint i = gl_GlobalInvocationID.x; a[i] = isnan(abs(a[i])) ? 1.0 : 2.0; }
"""
FLOAT_MODES_SRC = """import Library.Core.Bytes.Bytes;
import Library.Core.Math;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.NativeDevice;
import Library.GPU.Settings;
import Library.GPU.ShaderModule;
import Library.System.Env;
import Library.System.File;

void run(GPUDevice dev, GPUBuffer numbers, string mode) {
	MemoryRange<u8> code = File.readBytes(f"{Env.get("RULES_SPIRV") || "."}/{mode}.spv");
	try {
		GPUComputePipeline pipe = dev.createComputePipeline(ShaderModule.fromSPIRV("main", GPUShaderStage.Compute, code, 4)); try {
			MemoryRange<u8> given = MemoryRange.allocate<u8>(16);
			Bytes.writeF32LE(given, 0, f32(Math.nan()));
			Bytes.writeF32LE(given, 4, -5.0);
			numbers.writeBytes(0, given);
			GPUCommandEncoder enc = dev.createCommandEncoder();
			enc.beginComputePass();
			enc.setComputePipeline(pipe.id);
			enc.bindBuffer(0, numbers.id);
			enc.dispatch(1);
			enc.endComputePass();
			dev.queue.submit(enc.finish());
			MemoryRange<u8> made = numbers.readBytes(0, 8);
			Console.print(f"{i32(Bytes.readF32LE(made, 0))} for NaN, {i32(Bytes.readF32LE(made, 4))} for -5");
		} finally { pipe.close(); }
	} catch (InvalidArgumentError e) {
		Console.print(e.message());
	}
}

void main() {
	GPUDevice dev = createForBackend(GPUBackendKind.Vulkan); try {
		GPUBuffer numbers = dev.createBuffer(16, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST); try {
			run(dev, numbers, "SignedZeroInfNanPreserve");
			run(dev, numbers, "DenormPreserve");
			Console.print(f"keeps NaN: {dev.features.preservesNaN}");
		} finally { numbers.close(); }
	} finally { dev.close(); }
}
"""


def eight(row: str) -> str:
    return "/".join([row] * 8)


# What every device prints.
EXPECTED = [
    f"step rate 3: {eight('33366699')}",
    f"strip restart, 32 bits false: {eight('33000330')}",
    f"strip restart, 32 bits true: {eight('33000330')}",
    f"first numbers: {eight('000cc000')}",
    "first numbers: no error",
    f"stencil of the back: {eight('00000000')}",
    f"alpha factors: {eight('5555ffff')}",
    "alpha factors: no error",
    f"copy to sRGB: {eight('66666666')}",
    "copy to sRGB: no error",
    f"nothing: {eight('00000000')}",
    "nothing: no error",
    f"push constants of each stage: {eight('00090900')}",
    f"depth bias: {eight('36ff0000')}",
    "depth read back: 0000803e",
    "depth read back: 0000803e07",
    "part of a texture: 00000000/00123450/006789a0/00bcdef0/00000000/00000000/00000000/00000000",
    "part of a buffer: 0 wrong bytes",
    "copy from half a pixel: InvalidArgumentError",
    "rows that overlap: InvalidArgumentError",
    "rows past the buffer: IndexError",
    "copy past the right edge: InvalidArgumentError",
    f"copies through layers: {eight('004488cc')}",
    "mipmaps: 0, 68, 34, 170",
    "mipmaps: no error",
    "resolve of integers: InvalidArgumentError",
    "blend with integers: InvalidArgumentError",
    "RGBA8 draws, stores, filters, blends and resolves: true, true, true, true",
    "frame without a pipeline: StateError",
    "frames after it: 6",
    "buffer over the program's limit: InvalidArgumentError",
    "buffer over the program's limit: no error",
    "limits of the device stay: true",
    "closed buffer: StateError",
    "another device's buffer: StateError",
    "copy past the end: IndexError",
    "overlapping copy: InvalidArgumentError",
    "storage without its usage: InvalidArgumentError",
    "read and written at once: InvalidArgumentError",
    "buffer not bound: StateError",
    "too many workgroups: InvalidArgumentError",
    "too many invocations: InvalidArgumentError",
    "refused after a copy: IndexError",
    "after it: 0",
    "sampled texture as storage: InvalidArgumentError",
    "storage texture as sampled: InvalidArgumentError",
    "texture sampled and stored: InvalidArgumentError",
    "texture not bound: StateError",
    "pass on a sampled texture: InvalidArgumentError",
    "attachments of two sizes: InvalidArgumentError",
    "one texture attached twice: InvalidArgumentError",
    "resolve to another size: InvalidArgumentError",
    "copy to another format: InvalidArgumentError",
    "depth and stencil to a buffer: InvalidArgumentError",
    "vertex buffer without its usage: InvalidArgumentError",
    "index buffer without its usage: InvalidArgumentError",
    "vertex buffer not bound: StateError",
    "draw past the vertices: IndexError",
    "draw past the instances: IndexError",
    "draw past the indexes: IndexError",
    "pipeline of another pass: StateError",
    f"step rate 3: {eight('33366699')}",
    *CALLS_EXPECTED,
    *VALUES_EXPECTED,
    *COMPUTE_EXPECTED,
]

# Direct3D 12 doesn't tell a shader from which vertex and instance a draw starts, so such a draw is an error for a shader
# that doesn't ask for the two numbers as the ones do that btrc compiles. It has no mipmaps of its own either.
D3D12_MISSING = {"first numbers": "first numbers: InvalidArgumentError", "mipmaps": "mipmaps: InvalidArgumentError"}
D3D12_EXPECTED = [
    D3D12_MISSING.get(line.partition(":")[0], line) for line in EXPECTED if not line.startswith((f"first numbers: {eight('000cc000')}", "mipmaps: 0"))
] + [STRIDE_EXPECTED, STARTS_EXPECTED, "the start in another register: InvalidArgumentError", "push constants of 16 bytes: InvalidArgumentError", f"part of a row of push constants: {eight('00600000')}", *DAMAGED_EXPECTED]
# Wine copies a texture's depth to a buffer, but leaves its stencil out. Direct3D 12 of Windows 11 copies both.
WINE_EXPECTED = [line.replace("0000803e07", "0000803e00") for line in D3D12_EXPECTED]


# Opens a device in the background and uses it there, while the program goes on.
BESIDE_SRC = """import Library.Core.Concurrency.Task;
import Library.GPU.Device;

i64 fill() {
	GPUDevice dev = GPUDevice.createSoftware(); try {
	GPUBuffer made = dev.createBuffer(4096, BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST); try {
		made.writeBytes(0, MemoryRange.allocate<u8>(4096));
		return made.readBytes(0, 4096).length;
	} finally { made.close(); } } finally { dev.close(); }
}

void main() {
	Task<i64> opened = spawn(() => fill());
	Console.print(f"{opened.join()} bytes on another thread");
}
"""


class GpuRuleTests(unittest.TestCase):
    maxDiff = None

    def check(self, lines: list[str], expected: list[str], details: str = "") -> str:
        """Compares what a device printed, and returns the device's name."""
        device, *rest = lines or [""]
        print(device, file=sys.stderr)
        self.assertEqual(rest, expected, f"{device}\n{details}")
        return device

    def test_software_device_keeps_the_rules(self):
        self.check(run_gpu_app("RulesSoftware", PROGRAM + SOFTWARE_MAIN), [*EXPECTED, STRIDE_EXPECTED, STARTS_EXPECTED])

    def test_a_device_opens_beside_the_first_frame(self):
        self.assertEqual(run_gpu_app("Beside", BESIDE_SRC), ["4096 bytes on another thread"])

    @unittest.skipUnless(sys.platform == "darwin", "needs macOS")
    def test_metal_keeps_the_rules(self):
        self.check(run_gpu_app("RulesMetal", "import Library.GPU.NativeDevice;\n" + PROGRAM + METAL_MAIN), [*EXPECTED, STRIDE_EXPECTED, STARTS_EXPECTED])

    @unittest.skipUnless(sys.platform.startswith("linux"), "needs Linux with a Vulkan driver")
    def test_vulkan_keeps_the_rules(self):
        loader, glslang = find_vulkan_loader(), find_glslang()
        if loader is None or glslang is None:
            self.skipTest("found no Vulkan loader or no glslang")
        drivers = [None, *filter(None, [find_lavapipe()])]
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            compile_hlsl(glslang, tmp)
            app = make_gpu_app(tmp, "RulesVulkan", "import Library.GPU.NativeDevice;\nimport Library.System.Env;\nimport Library.System.File;\n" + PROGRAM + VULKAN_MAIN)
            with cross_target_sdkroot("linux", tmp):
                res = build.build(app, tmp / "store", jobs=4, language=LANGUAGE)
            self.assertEqual(res.diagnostics, [])
            for driver in drivers:
                with self.subTest(driver=driver or "this computer's"):
                    env = {**os.environ, "RULES_SPIRV": str(tmp), "LD_LIBRARY_PATH": str(loader), **({"VK_DRIVER_FILES": driver} if driver else {})}
                    proc = subprocess.run([str(res.executable)], capture_output=True, text=True, timeout=300, env=env)
                    if "Vulkan found no GPU" in proc.stderr:
                        self.skipTest(proc.stderr.strip())
                    device = self.check(proc.stdout.splitlines(), [*EXPECTED, STRIDE_EXPECTED, STARTS_EXPECTED, *DAMAGED_EXPECTED], proc.stderr)
                    self.assertEqual((proc.stderr, proc.returncode), ("", 0))
                    self.assertEqual("llvmpipe" in device, driver is not None, "another driver ran than the one asked for")

    @unittest.skipUnless(sys.platform == "win32" or sys.platform.startswith("linux"), "needs Windows, or Linux with Wine")
    def test_d3d12_keeps_the_rules(self):
        if find_zig_bin() is None or (find_wine() is None and sys.platform != "win32"):
            self.skipTest("found no zig to link a Windows program with, or no Wine to run it")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            source = "import Library.GPU.NativeDevice;\nimport RulesD3d12.DebugLayer;\nimport RulesD3d12.RawHlsl;\n" + PROGRAM + D3D12_CHECKS + D3D12_MAIN
            proc = run_windows_program(build_d3d12_program(tmp, "RulesD3d12", source), tmp)
        if "Direct3D 12 found no GPU" in proc.stderr:
            self.skipTest(proc.stderr.strip())
        self.check(without_layer(proc.stdout), D3D12_EXPECTED if REAL_WINDOWS else WINE_EXPECTED, proc.stderr)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    @unittest.skipUnless(sys.platform.startswith("linux"), "needs Linux with a Vulkan driver")
    def test_vulkan_refuses_a_float_mode_that_the_device_lacks(self):
        loader, glslang = find_vulkan_loader(), find_glslang()
        if loader is None or glslang is None or find_lavapipe() is None:
            self.skipTest("found no Vulkan loader, no glslang or no lavapipe")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            for name, numbers in FLOAT_MODES.items():
                (tmp / f"{name}.comp").write_text(FLOAT_MODE_SHADER % numbers)
                subprocess.run([glslang, "-V", "-o", f"{name}.spv", f"{name}.comp"], cwd=tmp, check=True, capture_output=True)
            app = make_gpu_app(tmp, "FloatModes", FLOAT_MODES_SRC)
            with cross_target_sdkroot("linux", tmp):
                res = build.build(app, tmp / "store", jobs=4, language=LANGUAGE)
            self.assertEqual(res.diagnostics, [])
            env = {**os.environ, "RULES_SPIRV": str(tmp), "LD_LIBRARY_PATH": str(loader)}
            own, lavapipe = (subprocess.run([str(res.executable)], capture_output=True, text=True, timeout=300, env=env | driver)
                             for driver in ({}, {"VK_DRIVER_FILES": find_lavapipe()}))
        lines = [
            "1 for NaN, 2 for -5",
            "the shader 'main' needs shaderDenormPreserveFloat32, which this Vulkan device lacks",
            "keeps NaN: true",
        ]
        self.assertEqual(lavapipe.stdout.splitlines(), lines, lavapipe.stderr)
        if "Vulkan found no GPU" not in own.stderr:  # another device may have the second mode
            self.assertEqual(own.stdout.splitlines()[::2], lines[::2], own.stderr)


if __name__ == "__main__":
    unittest.main()
