"""What the Metal backend does when a call into the driver fails, once for every call that an operation makes.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_stdlib_gpu_failing_driver.py

`gpu_failing_driver.py` tells how. The C in `METAL_DRIVER_C` is written by hand for this test only.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import benchmark_gpu
from gpu_failing_driver import NO_BYTES_C, Changed, failing_source, kernels_source, library_for_tests, rebuild, run_tool, runs_of
from gpu_rule_scenes import RULES_SRC
from manifests import here
from test_stdlib_gpu_rules import METAL_MAIN
from test_stdlib_gpu_xplat import LANGUAGE, build, make_gpu_app

# Metal. A function that makes an object returns null, and gives an error where it can.
NO_OBJECT = "return NULL;"
NO_OBJECT_WITH_REASON = "if (error != NULL && !gpu_test_is_silent()) { *error = gpu_test_error(); } return NULL;"
METAL_FAILURES = {
    "MTLDevice_newCommandQueue": NO_OBJECT,
    "MTLDevice_newBufferWithLength_options": NO_OBJECT,
    "MTLDevice_newTextureWithDescriptor": NO_OBJECT,
    "MTLDevice_newSamplerStateWithDescriptor": NO_OBJECT,
    "MTLDevice_newDepthStencilStateWithDescriptor": NO_OBJECT,
    "MTLDevice_newLibraryWithSource_options_error": NO_OBJECT_WITH_REASON,
    "MTLDevice_newComputePipelineStateWithFunction_options_reflection_error": NO_OBJECT_WITH_REASON,
    "MTLDevice_newRenderPipelineStateWithDescriptor_options_reflection_error": NO_OBJECT_WITH_REASON,
    "MTLLibrary_newFunctionWithName": NO_OBJECT,
    "MTLTexture_newTextureViewWithPixelFormat": NO_OBJECT,
    "MTLCommandQueue_commandBuffer": NO_OBJECT,
    "MTLCommandBuffer_computeCommandEncoder": NO_OBJECT,
    "MTLCommandBuffer_renderCommandEncoderWithDescriptor": NO_OBJECT,
    "MTLCommandBuffer_blitCommandEncoder": NO_OBJECT,
    "CAMetalLayer_nextDrawable": NO_OBJECT,
    "CAMetalDrawable_texture": NO_OBJECT,
    # `new`, and what a function tells of its inputs.
    "NSObject_valueForKey": NO_OBJECT,
    # The commit itself can't fail. The GPU gives up the work, which the command buffer tells when it has ended.
    "MTLCommandBuffer_commit": "gpu_test_give_up(recv_obj);",
}
METAL_DRIVER_C = """
#include <objc/message.h>
#include <objc/runtime.h>
#include <pthread.h>
#include <stdio.h>
uint8_t *gpu_test_device;
/* The system tells of a missing pool with the number of the thread. */
__attribute__((constructor)) static void say_thread(void) {
	fprintf(stderr, "thread %p\\n", (void *)pthread_self());
}
static uint8_t *given_up[64];
/* The place of `buffer` among those whose work the GPU gave up, or a free place, or -1. */
static int place(uint8_t *buffer) {
	for (int i = 0; i < 64; i += 1) {
		if (given_up[i] == buffer) {
			return i;
		}
	}
	return -1;
}
void gpu_test_take(uint8_t *buffer) {
	int i = place(buffer);
	if (i >= 0) {
		given_up[i] = NULL;
	}
}
void gpu_test_give_up(uint8_t *buffer) {
	int i = place(NULL);
	if (i >= 0) {
		given_up[i] = buffer;
	}
}
int gpu_test_gave_up(uint8_t *buffer) {
	if (place(buffer) < 0) {
		return 0;
	}
	((void (*)(id, SEL))objc_msgSend)((id)buffer, sel_registerName("waitUntilCompleted"));
	return 1;
}
uint8_t *gpu_test_error(void) {
	id (*text)(Class, SEL, const char *) = (id (*)(Class, SEL, const char *))objc_msgSend;
	SEL make = sel_registerName("stringWithUTF8String:");
	Class string = objc_getClass("NSString");
	id info = ((id (*)(Class, SEL, id, id))objc_msgSend)(objc_getClass("NSDictionary"), sel_registerName("dictionaryWithObject:forKey:"), text(string, make, "the test's reason"), text(string, make, "NSLocalizedDescription"));
	return (uint8_t *)((id (*)(Class, SEL, id, long, id))objc_msgSend)(objc_getClass("NSError"), sel_registerName("errorWithDomain:code:userInfo:"), text(string, make, "test"), 1L, info);
}
int64_t gpu_test_bytes(void) {
	((void (*)(Class, SEL))objc_msgSend)(objc_getClass("CATransaction"), sel_registerName("flush"));
	return (int64_t)((unsigned long (*)(id, SEL))objc_msgSend)((id)gpu_test_device, sel_registerName("currentAllocatedSize"));
}
"""
METAL_DECLARED = "extern uint8_t *gpu_test_device; uint8_t *gpu_test_error(void); void gpu_test_take(uint8_t *); void gpu_test_give_up(uint8_t *); int gpu_test_gave_up(uint8_t *);"
# The program's objects that each hold one of Metal's.
METAL_HANDLES = ["MtlObject", "MTLTextureDescriptor", "NSError", "NSInvocation", "NSMethodSignature", "NSString"]

# What a program is told, by operation and by the function that failed.
METAL_ERRORS = {
    ("open a device", "MTLDevice_newCommandQueue"): "Metal gave no command queue",
    ("make a buffer", "MTLDevice_newBufferWithLength_options"): "out of memory",
    ("compile shaders", "MTLDevice_newLibraryWithSource_options_error"): "Metal shader compilation failed: the test's reason",
    ("make pipelines", "MTLDevice_newRenderPipelineStateWithDescriptor_options_reflection_error"): "Metal render pipeline creation failed: the test's reason",
    ("show a frame", "CAMetalLayer_nextDrawable"): "the swapchain has no frame",
    ("show a frame", "CAMetalDrawable_texture"): "the swapchain has no frame",
    ("show a frame", "MTLCommandQueue_commandBuffer"): "Metal gave no command buffer",
    ("show a frame", "MTLCommandBuffer_renderCommandEncoderWithDescriptor"): "Metal gave no encoder for a render pass",
    ("show a frame", "MTLCommandBuffer_commit"): "the GPU gave up a command buffer: the test's reason",
    ("read back", "MTLCommandBuffer_commit"): "the GPU gave up a command buffer: the test's reason",
}


def metal_changes() -> Changed:
    lines = {f"raw_{name}": f"if (gpu_test_fails({number})) {{ {line} }}" for number, (name, line) in enumerate(METAL_FAILURES.items())}
    lines["raw_MTLDevice_newCommandQueue"] = "gpu_test_device = recv_obj; " + lines["raw_MTLDevice_newCommandQueue"]
    lines["raw_MTLCommandBuffer_commit"] = "gpu_test_take(recv_obj); " + lines["raw_MTLCommandBuffer_commit"]
    lines["raw_MTLCommandBuffer_status"] = "if (gpu_test_gave_up(recv_obj)) { return 5; }"
    lines["raw_MTLCommandBuffer_error"] = "if (gpu_test_gave_up(recv_obj)) { return gpu_test_is_silent() ? NULL : gpu_test_error(); }"
    for handle in METAL_HANDLES:
        lines[f"{handle}__{handle}"] = "gpu_test_live(1);"
        lines[f"{handle}__destroy____body__"] = "gpu_test_live(-1);"
    return Changed("Library.GPU.RawMetal", lines, METAL_DECLARED)


METAL_CC = [build.executable_on_path("cc") or "cc", "-D_DARWIN_C_SOURCE"]
METAL_LINK = ["-lm", "-lpthread", "-framework", "Metal", "-framework", "Foundation", "-framework", "QuartzCore", "-framework", "CoreGraphics", "-lobjc"]


@unittest.skipUnless(sys.platform == "darwin", "needs macOS")
class MetalFailureTests(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            with library_for_tests(tmp):
                app = make_gpu_app(tmp, "FailingMetal", failing_source(METAL_MAIN, "OffscreenStage(GpuBackendKind.Metal)", "FAIL_ONE, FAIL_SILENTLY, FAIL_ALL"))
            built = build.build(app, tmp / "store", jobs=4, language=LANGUAGE)
            if built.diagnostics:
                raise AssertionError("\n".join(map(str, built.diagnostics)))
            changed = metal_changes()
            own = Changed("FailingMetal.Main", {"driver": "return gpu_test_driver(what, number);"})
            program = rebuild(app, METAL_DRIVER_C, [changed, own], METAL_CC, METAL_LINK)
            checked = {**os.environ, "BTRC_GUI_BACKGROUND": "1", "MTL_DEBUG_LAYER": "1", "MTL_DEBUG_LAYER_WARNING_MODE": "ignore"}
            cls.output, _ = run_tool([str(program)], timeout=300, env={**checked, "MallocScribble": "1"})
            # Once more, and an object that's used after it ended stops the program. With these two switches some of the
            # GPU's memory stays allocated, so the first run counts the bytes.
            _, cls.said = run_tool([str(program)], timeout=300, env={**checked, "NSZombieEnabled": "YES", "OBJC_DEBUG_MISSING_POOLS": "YES"})
        cls.runs = runs_of(cls.output, list(METAL_FAILURES))

    def test_every_failing_call_is_an_error(self):
        quiet = [run for run in self.runs if not run.error and not run.later]
        # Metal answers nil for a function without inputs. Both operations ask that for two render pipelines.
        asked = [run.operation for run in quiet if run.function == "NSObject_valueForKey" and run.kind == "fails"]
        self.assertEqual(asked, ["make pipelines"] * 2 + ["compile shaders"] * 2)
        # A device that closes says nothing about work that nobody waited for.
        rest = {(run.operation, run.function) for run in quiet if run.function != "NSObject_valueForKey"}
        self.assertEqual(rest, {("close while busy", "MTLCommandBuffer_commit")})

    def test_errors_say_what_happened(self):
        found = {(run.operation, run.function): run.error or run.later for run in reversed(self.runs) if run.kind == "fails"}
        for (operation, function), error in METAL_ERRORS.items():
            with self.subTest(operation=operation, function=function):
                self.assertEqual(found[operation, function], error)

    def test_the_next_frames_are_right_and_nothing_leaks(self):
        self.assertEqual([run for run in self.runs if run.wrong], [])

    def test_a_frame_is_free_when_the_device_is_done(self):
        self.assertIn("unasked: ok\n", self.output)

    def test_everything_ends_with_the_device(self):
        self.assertIn("\nleft\t0\n", self.output)

    def test_no_object_is_let_go_without_a_pool(self):
        """Metal lets go of some objects through the pool of the thread. Without one they stay for good."""
        thread = re.search(r"^thread (\S+)$", self.said, re.MULTILINE)[1]
        leaked = re.findall(rf"MISSING POOLS: \({thread}\) Object \S+ of class (\S+)", self.said)
        self.assertEqual(sorted(set(leaked)), [])


# What each format can do on a GPU of Apple's family 3 that can neither filter 32-bit floats nor sample 32 bits several
# times: its sample counts added up, whether it filters, and whether it resolves.
OLDER_SRC = """
void show(GpuDevice dev, string name, GpuFormat format) {
	var can = dev.formatSupport(format);
	Console.print(f"{name}: {can.sampleCounts}, {can.canFilter}, {can.canResolve}");
}

void refuse(Function<void()> run) {
	try {
		run();
		Console.print("no error");
	} catch (IError e) { Console.print(e.message()); }
}

/// A pipeline with three targets of 16 bytes.
void pipeline(GpuDevice dev, Kernels k) {
	ColorTargetState wide = ColorTargetState(GpuFormat.RGBA32Float);
	dev.createRenderPipelineFromDesc(RenderPipelineDesc.create("older", k.placed, k.shaded, null, null, [wide, wide, wide])).close();
}

void older(GpuDevice dev) {
	SHOWN
	refuse(() => dev.createTextureWithDesc(GpuTextureDesc(8, 8, GpuFormat.RG32Float, TEXTURE_USAGE_RENDER_TARGET, GpuTextureDimension.D2, 1, 1, 4)).close());
	refuse(() => pipeline(dev, kernels()));
	Console.print(f"shaders write when drawing: {dev.features.vertexStorageWrites}, {dev.features.pixelStorageWrites}");
}

void main() {
	GpuDevice dev = createForBackend(GpuBackendKind.Metal); try {
		older(dev);
	} finally { dev.close(); }
}
"""
OLDER_FORMATS = {
    "RGBA8Unorm": "7, true, true", "RGB10A2Unorm": "7, true, true", "RGBA16Float": "7, true, true", "R16Unorm": "7, true, false", "R16Uint": "7, false, false",
    "R32Float": "7, false, false", "RG32Float": "1, false, false", "RGBA32Float": "1, false, false", "R32Uint": "1, false, false", "R32Sint": "1, false, false",
}
OLDER_REFUSALS = [
    "the texture needs rg32float with 4 samples, which this device doesn't have",
    "the color attachments have 48 bytes for each sample, and the device allows 32",
    "shaders write when drawing: false, false",
]

# One triangle whose column and shade are the same for all three vertices, from buffers that hold more values.
ONE_VALUE_SRC = """
void oneValue(string name, GpuDevice dev, Kernels k) {
	Canvas c = Canvas(dev); try {
	GpuRenderPipeline pipe = dev.createRenderPipelineFromDesc(RenderPipelineDesc.create(
		"one value", k.pulled, k.shaded,
		[VertexBufferLayoutDesc(0, 8), VertexBufferLayoutDesc(1, 0, VertexStepMode.PerInstance), VertexBufferLayoutDesc(2, 0)],
		[attribute(0, VertexFormat.Float2), VertexAttributeDesc(1, 1, 8, VertexFormat.Float), VertexAttributeDesc(2, 2, 4, VertexFormat.Float)],
		[ColorTargetState(GpuFormat.RGBA8Unorm)]
	)); try {
		GpuCommandEncoder enc = c.begin();
		enc.setRenderPipeline(pipe.id);
		c.bind(enc);
		enc.draw(3, 2);
		c.end(enc);
		Console.print(f"{name} {picture(c.color)}");
	} finally { pipe.close(); } } finally { c.close(); }
}

void main() {
	GpuDevice metal = createForBackend(GpuBackendKind.Metal); try {
	GpuDevice software = openSoftware(); try {
		oneValue("software", software, softwareKernels());
		oneValue("metal", metal, kernels());
	} finally { software.close(); } } finally { metal.close(); }
}
"""

# Eight columns, each drawn alone, with bindings that change before a draw that reads them or one that doesn't.
BINDINGS_MSL = """#include <metal_stdlib>
using namespace metal;
vertex float4 column(uint id [[vertex_id]], constant float &at [[buffer(0)]]) {
    float2 corner = float2(id == 1 || id == 4 || id == 5, id == 2 || id == 3 || id == 5);
    return float4((at + corner.x) / 4 - 1, corner.y * 2 - 1, 0, 1);
}
fragment float4 white() { return float4(1); }
fragment float4 filled(constant float4 &color [[buffer(1)]]) { return color; }
fragment float4 sampled(texture2d<float> picture [[texture(1)]], sampler s [[sampler(2)]]) { return picture.sample(s, float2(0.5)); }
kernel void add(device float *to [[buffer(0)]], constant float &more [[buffer(1)]]) { to[0] += more; }
"""
BINDINGS_SRC = f"""
ShaderModule own(string name, GpuShaderStage stage) {{
	return ShaderModule(ShaderFormat.Msl, ShaderReflection(name, stage), {json.dumps(BINDINGS_MSL)});
}}

GpuRenderPipeline drawing(GpuDevice dev, string pixel) {{
	return dev.createRenderPipelineFromDesc(RenderPipelineDesc.create(pixel, own("column", GpuShaderStage.Vertex), own(pixel, GpuShaderStage.Pixel), [], [], [ColorTargetState(GpuFormat.RGBA8Unorm)]));
}}

MemoryRange<u8> shade(f32 digit) {{
	return floats([digit / 15.0, 0.0, 0.0, 1.0]);
}}

void drawAt(GpuCommandEncoder enc, f32 column) {{
	enc.setPushConstants(0, SHADER_STAGE_VERTEX, floats([column]));
	enc.draw(6);
}}

void drawAll(Canvas c, GpuRenderPipeline white, GpuRenderPipeline filled, GpuRenderPipeline sampled, GpuBuffer shades, GpuTexture four, GpuTexture six, GpuSampler sampler) {{
	GpuCommandEncoder enc = c.dev.createCommandEncoder();
	for (i32 i = 0; i < 3; i += 1) {{
		shades.writeBytes(i64(i) * 256, shade(f32(i + 1)));
	}}
	enc.beginRenderPass(four.id, GpuLoadOp.Clear, GpuStoreOp.Store, 4.0 / 15.0, 0.0, 0.0, 1.0);
	enc.endRenderPass();
	enc.beginRenderPass(six.id, GpuLoadOp.Clear, GpuStoreOp.Store, 6.0 / 15.0, 0.0, 0.0, 1.0);
	enc.endRenderPass();
	enc.beginRenderPass(c.color.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.0, 0.0, 0.0, 1.0);
	enc.setRenderPipeline(filled.id);
	enc.bindBuffer(1, shades.id);
	drawAt(enc, 0.0);
	enc.bindBuffer(1, shades.id, 256);
	drawAt(enc, 1.0);
	// This one doesn't read the new offset, and the next one does.
	enc.setRenderPipeline(white.id);
	enc.bindBuffer(1, shades.id, 512);
	drawAt(enc, 2.0);
	enc.setRenderPipeline(filled.id);
	drawAt(enc, 3.0);
	enc.setPushConstants(1, SHADER_STAGE_PIXEL, shade(5.0));
	drawAt(enc, 4.0);
	enc.bindBuffer(1, shades.id, 512);
	drawAt(enc, 5.0);
	enc.setRenderPipeline(sampled.id);
	enc.bindSampler(2, sampler.id);
	enc.bindTexture(1, four.id);
	drawAt(enc, 6.0);
	enc.bindTexture(1, six.id);
	enc.bindTexture(1, four.id);
	enc.bindTexture(1, six.id);
	drawAt(enc, 7.0);
	enc.endRenderPass();
	// A new pass has no bindings, also none that are equal to the last ones.
	enc.beginRenderPass(c.color.id, GpuLoadOp.Load, GpuStoreOp.Store, 0.0, 0.0, 0.0, 1.0);
	enc.setRenderPipeline(filled.id);
	enc.bindBuffer(1, shades.id, 512);
	drawAt(enc, 0.0);
	enc.setRenderPipeline(sampled.id);
	enc.bindSampler(2, sampler.id);
	enc.bindTexture(1, six.id);
	drawAt(enc, 1.0);
	c.end(enc);
	Console.print(picture(c.color).split("/")[0]);
}}

void addAll(GpuDevice dev, GpuComputePipeline add, GpuBuffer sums) {{
	sums.writeBytes(0, floats([0.0]));
	sums.writeBytes(256, floats([0.0]));
	GpuCommandEncoder enc = dev.createCommandEncoder();
	enc.beginComputePass();
	enc.setComputePipeline(add.id);
	enc.bindBuffer(0, sums.id);
	enc.setPushConstants(1, SHADER_STAGE_COMPUTE, floats([1.0]));
	enc.dispatch(1);
	enc.setPushConstants(1, SHADER_STAGE_COMPUTE, floats([2.0]));
	enc.dispatch(1);
	enc.dispatch(1);
	enc.bindBuffer(0, sums.id, 256);
	enc.dispatch(1);
	enc.endComputePass();
	enc.beginComputePass();
	enc.setComputePipeline(add.id);
	enc.bindBuffer(0, sums.id, 256);
	enc.setPushConstants(1, SHADER_STAGE_COMPUTE, floats([4.0]));
	enc.dispatch(1);
	enc.endComputePass();
	dev.queue.submit(enc.finish());
	MemoryRange<u8> read = sums.readBytes(0, 512);
	Console.print(f"{{Bytes.readF32LE(read, 0)}} {{Bytes.readF32LE(read, 256)}}");
}}

void main() {{
	GpuDevice dev = createForBackend(GpuBackendKind.Metal); try {{
	Canvas c = Canvas(dev); try {{
	GpuRenderPipeline white = drawing(dev, "white"); try {{
	GpuRenderPipeline filled = drawing(dev, "filled"); try {{
	GpuRenderPipeline sampled = drawing(dev, "sampled"); try {{
	GpuComputePipeline add = dev.createComputePipelineFromShader(own("add", GpuShaderStage.Compute)); try {{
	GpuBuffer shades = dev.createBuffer(768, BUFFER_USAGE_UNIFORM | BUFFER_USAGE_COPY_DST); try {{
	GpuBuffer sums = dev.createBuffer(512, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_DST); try {{
	GpuTexture four = dev.createTexture(1, 1, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_RENDER_TARGET); try {{
	GpuTexture six = dev.createTexture(1, 1, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_RENDER_TARGET); try {{
	GpuSampler sampler = dev.createSampler(); try {{
		drawAll(c, white, filled, sampled, shades, four, six, sampler);
		addAll(dev, add, sums);
	}} finally {{ sampler.close(); }} }} finally {{ six.close(); }} }} finally {{ four.close(); }} }} finally {{ sums.close(); }} }} finally {{ shades.close(); }}
	}} finally {{ add.close(); }} }} finally {{ sampled.close(); }} }} finally {{ filled.close(); }} }} finally {{ white.close(); }} }} finally {{ c.close(); }} }} finally {{ dev.close(); }}
}}
"""

# Functions that each read one kind of texture, and the textures that each may get. Nothing declares what they read, so
# btrc has it from Metal.
READERS = {
    "line": ("texture1d<float>", "uint(0)", "line"),
    "plain": ("texture2d<float>", "uint2(0)", "plain, wide, depth, depth and stencil"),
    "halves": ("texture2d<half>", "uint2(0)", "plain, wide, depth, depth and stencil"),
    "ints": ("texture2d<int>", "uint2(0)", "ints"),
    "uints": ("texture2d<uint>", "uint2(0)", "uints, short uints"),
    "depth": ("depth2d<float>", "uint2(0)", "depth, depth and stencil"),
    "layers": ("texture2d_array<float>", "uint2(0), 0", "layers"),
    "cube": ("texturecube<float>", "uint2(0), 0", "cube"),
    "volume": ("texture3d<float>", "uint3(0)", "volume"),
    "samples": ("texture2d_ms<float>", "uint2(0), 0", "samples, depth samples"),
    "layered samples": ("texture2d_ms_array<float>", "uint2(0), 0, 0", "layered samples"),
    "depth samples": ("depth2d_ms<float>", "uint2(0), 0", "depth samples"),
}
READERS_MSL = "#include <metal_stdlib>\nusing namespace metal;\n" + "".join(
    f"kernel void read_{name.replace(' ', '_')}({kind} from [[texture(0)]], device float4 &to [[buffer(0)]]) {{ to = float4(from.read({at})); }}\n"
    for name, (kind, at, _) in [*READERS.items(), ("shorts", ("texture2d<short>", "uint2(0)", ""))]
) + "kernel void read_two(array<texture2d<float>, 2> from [[texture(0)]], device float4 &to [[buffer(0)]]) { to = from[1].read(uint2(0)); }\n"
READERS_SRC = f"""
string readers() {{
	return {json.dumps(READERS_MSL)};
}}
""" + """
const u32 SHOWN = TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_RENDER_TARGET;

Vector<(string, GpuTextureDesc)> textures() {
	return [
		("line", GpuTextureDesc(8, 1, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED, GpuTextureDimension.D1)),
		("plain", GpuTextureDesc(8, 8, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED)),
		("wide", GpuTextureDesc(8, 8, GpuFormat.RGBA32Float, TEXTURE_USAGE_SAMPLED)),
		("ints", GpuTextureDesc(8, 8, GpuFormat.R32Sint, TEXTURE_USAGE_SAMPLED)),
		("uints", GpuTextureDesc(8, 8, GpuFormat.R32Uint, TEXTURE_USAGE_SAMPLED)),
		("short uints", GpuTextureDesc(8, 8, GpuFormat.R16Uint, TEXTURE_USAGE_SAMPLED)),
		("depth", GpuTextureDesc(8, 8, GpuFormat.D32Float, SHOWN)),
		("depth and stencil", GpuTextureDesc(8, 8, GpuFormat.D32FloatStencil8, SHOWN)),
		("layers", GpuTextureDesc(8, 8, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED, GpuTextureDimension.D2Array, 1, 2)),
		("cube", GpuTextureDesc(8, 8, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED, GpuTextureDimension.Cube, 1, 6)),
		("volume", GpuTextureDesc(8, 8, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED, GpuTextureDimension.D3, 1, 2)),
		("samples", GpuTextureDesc(8, 8, GpuFormat.RGBA8Unorm, SHOWN, GpuTextureDimension.D2, 1, 1, 4)),
		("layered samples", GpuTextureDesc(8, 8, GpuFormat.RGBA8Unorm, SHOWN, GpuTextureDimension.D2Array, 1, 2, 4)),
		("depth samples", GpuTextureDesc(8, 8, GpuFormat.D32Float, SHOWN, GpuTextureDimension.D2, 1, 1, 4))
	];
}

/// Whether the pipeline may read a texture like `from`.
bool reads(GpuDevice dev, GpuComputePipeline pipe, GpuBuffer to, GpuTextureDesc from) {
	GpuTexture texture = dev.createTextureWithDesc(from); try {
		GpuCommandEncoder enc = dev.createCommandEncoder();
		enc.beginComputePass();
		enc.setComputePipeline(pipe.id);
		enc.bindTexture(0, texture.id);
		enc.bindBuffer(0, to.id);
		enc.dispatch(1);
		enc.endComputePass();
		dev.queue.submit(enc.finish());
		return true;
	} catch (InvalidArgumentError e) {
		return false;
	} finally { texture.close(); }
}

void readWith(GpuDevice dev, GpuBuffer to, string name) {
	ShaderModule shader = ShaderModule(ShaderFormat.Msl, ShaderReflection("read_" + name.replace(" ", "_"), GpuShaderStage.Compute), readers());
	GpuComputePipeline pipe = dev.createComputePipelineFromShader(shader); try {
		Vector<string> read = Vector<string>();
		for each in textures() {
			var (kind, desc) = each;
			if (reads(dev, pipe, to, desc)) {
				read.push(kind);
			}
		}
		Console.print(f"{name}: {string.join(read, ", ")}");
	} finally { pipe.close(); }
}

/// Pipelines with the function `pulled`, which reads three attributes and declares none.
void pullWith(GpuDevice dev, string name, Vector<VertexAttributeDesc> attributes) {
	Kernels k = kernels();
	ShaderModule pulled = ShaderModule(ShaderFormat.Msl, ShaderReflection("pulled", GpuShaderStage.Vertex), mslSource());
	try {
		dev.createRenderPipelineFromDesc(RenderPipelineDesc.create("told", pulled, k.shaded, [VertexBufferLayoutDesc(0, 8), VertexBufferLayoutDesc(1, 4), VertexBufferLayoutDesc(2, 4)], attributes)).close();
		Console.print(f"{name}: ok");
	} catch (IError e) { Console.print(f"{name}: {e.message()}"); }
}

void main() {
	GpuDevice dev = createForBackend(GpuBackendKind.Metal); try {
		GpuBuffer to = dev.createBuffer(16, BUFFER_USAGE_STORAGE); try {
			for name in [NAMES] {
				readWith(dev, to, name);
			}
			for name in ["shorts", "two"] {
				try {
					readWith(dev, to, name);
				} catch (IError e) { Console.print(f"{name}: {e.message()}"); }
			}
		} finally { to.close(); }
		VertexAttributeDesc corner = attribute(0, VertexFormat.Float2);
		VertexAttributeDesc column = attribute(1, VertexFormat.Float);
		pullWith(dev, "all three", [corner, column, attribute(2, VertexFormat.Float)]);
		pullWith(dev, "two", [corner, column]);
		pullWith(dev, "whole numbers", [corner, column, attribute(2, VertexFormat.Uint)]);
	} finally { dev.close(); }
}
""".replace("NAMES", ", ".join(map(json.dumps, READERS)))
READERS_EXPECTED = [
    *(f"{name}: {allowed}" for name, (_, _, allowed) in READERS.items()),
    "shorts: texture 0 of the Metal function holds 16-bit integers, and Metal binds no 32-bit format to it: declare it with int or uint",
    "two: the shader's texture 1 isn't bound",
    "all three: ok",
    "two: the vertex shader reads attribute 2, which the pipeline doesn't describe",
    "whole numbers: vertex attribute 2 has another kind of number than the vertex shader reads",
]


@unittest.skipUnless(sys.platform == "darwin", "needs macOS")
class MetalDescriptionTests(unittest.TestCase):
    """What Metal can't do is an error before Metal sees it, as it ends the program for some of it."""

    def program(self, tmp: Path, name: str, main: str) -> Path:
        app = make_gpu_app(tmp, name, "import Library.GPU.NativeDevice;\n" + RULES_SRC + kernels_source(METAL_MAIN) + main)
        built = build.build(app, tmp / "store", jobs=4, language=LANGUAGE)
        self.assertEqual(built.diagnostics, [])
        return app

    def test_an_older_gpu_refuses_what_it_cannot_do(self):
        with tempfile.TemporaryDirectory() as td:
            shown = "\n\t".join(f'show(dev, "{name}", GpuFormat.{name});' for name in OLDER_FORMATS)
            app = self.program(Path(td), "OlderMetal", OLDER_SRC.replace("SHOWN", shown))
            older = Changed("Library.GPU.MetalBlit", {"MetalInvocationBridge__says__direct__": "return argument.present && argument.value <= 1003;"})
            output, _ = run_tool([str(rebuild(app, NO_BYTES_C, [older], METAL_CC, METAL_LINK))], timeout=120, env={**os.environ, "MTL_DEBUG_LAYER": "1"})
        self.assertEqual(output.splitlines(), [*(f"{name}: {can}" for name, can in OLDER_FORMATS.items()), *OLDER_REFUSALS])

    def test_a_vertex_buffer_with_stride_0_gives_every_vertex_the_same(self):
        with tempfile.TemporaryDirectory() as td:
            app = self.program(Path(td), "OneValue", ONE_VALUE_SRC)
            output, _ = run_tool([str(rebuild(app, NO_BYTES_C, [], METAL_CC, METAL_LINK))], timeout=120, env={**os.environ, "MTL_DEBUG_LAYER": "1"})
        software, metal = (line.partition(" ")[2] for line in output.splitlines())
        self.assertRegex(software, "6")
        self.assertEqual(metal, software)

    def test_metal_tells_what_a_function_reads(self):
        """Metal's validation ends the program if a function gets a texture of another kind."""
        with tempfile.TemporaryDirectory() as td:
            app = self.program(Path(td), "Readers", READERS_SRC)
            output, _ = run_tool([str(rebuild(app, NO_BYTES_C, [], METAL_CC, METAL_LINK))], timeout=120, env={**os.environ, "MTL_DEBUG_LAYER": "1"})
        self.assertEqual(output.splitlines(), READERS_EXPECTED)

    def test_a_draw_has_the_newest_bindings(self):
        """Also those that changed while other pipelines drew, and those of a second pass."""
        with tempfile.TemporaryDirectory() as td:
            app = self.program(Path(td), "Bindings", BINDINGS_SRC)
            output, _ = run_tool([str(rebuild(app, NO_BYTES_C, [], METAL_CC, METAL_LINK))], timeout=120, env={**os.environ, "MTL_DEBUG_LAYER": "1"})
        self.assertEqual(output.splitlines(), ["36f35346", "5 6"])


# A frame of draws that differ only in where their part of a buffer starts, written the plain way: each draw sets all
# that it needs.
DRAWS_SRC = """import Library.Core.Memory.Runtime;
import Library.Core.Bytes.Bytes;
import Library.GPU.Backend;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.Core.Collections.Handle;
import Library.GPU.NativeDevice;
import Library.GPU.PipelineDesc;
import Library.GPU.PipelineState;
import Library.GPU.RenderPassDesc;
import Library.GPU.ShaderModule;

const i32 SIDE = 64;

/// The test replaces the body: how many Metal calls there were.
i64 calls() {
	return 0;
}

string source() {
	return "#include <metal_stdlib>\\nusing namespace metal;\\nstruct V { float4 at [[position]]; float2 uv; };\\nstruct P { float2 at [[attribute(0)]]; };\\nstruct Place { float2 at; float2 size; };\\nvertex V place(P p [[stage_in]], constant Place &q [[buffer(0)]]) { V v; v.at = float4(q.at + p.at * q.size, 0, 1); v.uv = p.at; return v; }\\nfragment float4 shade(V v [[stage_in]], texture2d<float> t [[texture(1)]], sampler s [[sampler(2)]]) { return t.sample(s, v.uv); }";
}

void recordDraws(GpuCommandEncoder enc, Handle<GpuTexture> target, i32 draws, GpuRenderPipeline pipe, GpuBuffer corners, GpuBuffer order, GpuBuffer places, GpuTexture image, GpuSampler sampler) {
	enc.reset();
	enc.beginRenderPass(target, GpuLoadOp.Clear, GpuStoreOp.Store, 0.0, 0.0, 0.0, 1.0);
	for (i32 i = 0; i < draws; i += 1) {
		enc.setRenderPipeline(pipe.id);
		enc.setVertexBuffer(0, corners.id);
		enc.setIndexBuffer(order.id);
		enc.bindBuffer(0, places.id, i64(i) * 256);
		enc.bindTexture(1, image.id);
		enc.bindSampler(2, sampler.id);
		enc.drawIndexed(6);
	}
	enc.endRenderPass();
}

/// Metal calls and allocations of one frame, once the rings are full.
void countDraws(GpuDevice dev, IGpuSwapchain chain, i32 draws, GpuRenderPipeline pipe, GpuBuffer corners, GpuBuffer order, GpuBuffer places, GpuTexture image, GpuSampler sampler) {
	GpuCommandEncoder enc = dev.createCommandEncoder();
	GpuCommandBuffer cmd = GpuCommandBuffer.empty("draws");
	i64 called = 0;
	i64 allocated = 0;
	for (i32 f = 0; f < 20; f += 1) {
		i64 beforeCalls = calls();
		i64 before = Runtime.allocationCount();
		SwapchainFrame? frame = chain.acquireNextDrawable(dev.queue.poll());
		if (frame == null) {
			throw StateError("no frame");
		}
		recordDraws(enc, frame.textureId, draws, pipe, corners, order, places, image, sampler);
		enc.finishInto(cmd);
		i64 ticket = dev.queue.submitAndPresent(cmd, chain, frame);
		called = calls() - beforeCalls;
		allocated = Runtime.allocationCount() - before;
		dev.queue.waitFor(ticket);
	}
	Console.print(f"{draws} {called} {allocated}");
}

void main() {
	GpuDevice dev = createForBackend(GpuBackendKind.Metal); try {
	ShaderModule vert = ShaderModule(ShaderFormat.Msl, ShaderReflection("place", GpuShaderStage.Vertex), source());
	ShaderModule frag = ShaderModule(ShaderFormat.Msl, ShaderReflection("shade", GpuShaderStage.Pixel), source());
	GpuRenderPipeline pipe = dev.createRenderPipelineFromDesc(RenderPipelineDesc.create("draws", vert, frag, [VertexBufferLayoutDesc(0, 8)], [VertexAttributeDesc(0, 0, 0, VertexFormat.Float2)], [ColorTargetState(GpuFormat.BGRA8Unorm)])); try {
	GpuBuffer corners = dev.createBuffer(32, BUFFER_USAGE_VERTEX); try {
	GpuBuffer order = dev.createBuffer(24, BUFFER_USAGE_INDEX); try {
	GpuBuffer places = dev.createBuffer(1000 * 256, BUFFER_USAGE_UNIFORM); try {
	GpuTexture image = dev.createTexture(4, 4, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_COPY_DST); try {
	GpuSampler sampler = dev.createSampler(); try {
	IGpuSwapchain chain = dev.createSwapchain(SwapchainDesc(SIDE, SIDE, 60.0)); try {
		countDraws(dev, chain, 1, pipe, corners, order, places, image, sampler);
		countDraws(dev, chain, 1000, pipe, corners, order, places, image, sampler);
	} finally { chain.close(); } } finally { sampler.close(); } } finally { image.close(); } } finally { places.close(); }
	} finally { order.close(); } } finally { corners.close(); } } finally { pipe.close(); } } finally { dev.close(); }
}
"""


@unittest.skipUnless(sys.platform == "darwin", "needs macOS")
class MetalFrameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            app = make_gpu_app(tmp, "DrawsMetal", DRAWS_SRC)
            built = build.build(app, tmp / "store", jobs=4, language=LANGUAGE)
            if built.diagnostics:
                raise AssertionError("\n".join(map(str, built.diagnostics)))
            text = (app / "build" / here() / "Library.GPU.RawMetal.c").read_text()
            raw = sorted(set(re.findall(r"^[\w *]*\bLibrary__GPU__RawMetal__(raw_\w+)\([^;{}]*\) \{$", text, re.MULTILINE)))
            counted = Changed("Library.GPU.RawMetal", {name: "gpu_test_fails(0);" for name in raw})
            own = Changed("DrawsMetal.Main", {"calls": "return gpu_test_driver(3, 0);"})
            program = rebuild(app, METAL_DRIVER_C, [counted, own], METAL_CC, METAL_LINK)
            output, _ = run_tool([str(program)], timeout=120, env={**os.environ, "BTRC_GUI_BACKGROUND": "1"})
        cls.frames = {int(draws): (int(calls), int(allocated)) for draws, calls, allocated in map(str.split, output.splitlines())}

    def test_a_draw_sends_only_what_changed(self):
        """One call for the place in the buffer, and one for the draw."""
        self.assertEqual((self.frames[1000][0] - self.frames[1][0]) / 999, 2)

    def test_draws_allocate_nothing(self):
        self.assertEqual(self.frames[1000][1], self.frames[1][1])


# The shaders of the benchmark for other GPUs, for Metal.
BENCHMARK_MSL = """#include <metal_stdlib>
using namespace metal;
struct Place { float4 place; };
vertex float4 placed(uint id [[vertex_id]], constant Place &p [[buffer(0)]]) {
    return float4(p.place.xy + float2(id & 1, id >> 1) * 0.01, 0.5, 1);
}
fragment float4 shown(texture2d<float> picture [[texture(1)]]) { return picture.read(uint2(0)); }
kernel void fill(device uint *words [[buffer(0)]]) { words[0] += 1; }
"""


def metal_benchmark() -> str:
    """The program of `benchmark_gpu`, with these shaders and on Metal."""
    # Metal reads the clock once for each command buffer, when the GPU has finished it.
    program = benchmark_gpu.PROGRAM.replace("2 * clockAllocations()", "clockAllocations()").replace("GpuBackendKind.Vulkan", "GpuBackendKind.Metal")
    head, _, rest = program.partition("ShaderModule spirv(")
    main = rest.partition("\n}\n")[2]
    shader = f"ShaderModule(ShaderFormat.Msl, ShaderReflection(name, stage), {json.dumps(BENCHMARK_MSL)})"
    return f"{head}ShaderModule spirv(string name, GpuShaderStage stage) {{\n\treturn {shader};\n}}\n{main}"


def counted_loops(tmp: Path, sizes: list[int], textures: int) -> dict[int, dict[str, list[dict[str, int]]]]:
    """What three frames of each loop cost, for each number of calls in a frame: allocations, retains, releases, and
    the calls of each of Metal's functions."""
    app = make_gpu_app(tmp, "BenchmarkMetal", metal_benchmark())
    built = build.build(app, tmp / "store", jobs=4, language=LANGUAGE)
    if built.diagnostics:
        raise AssertionError("\n".join(map(str, built.diagnostics)))
    names = ["retain", "release"]

    def raw(found: re.Match[str]) -> str:
        names.append(found["name"])
        return f"{found[0]}\tbenchmark_count({len(names) - 1}, 1);\n"

    folder = tmp / "counting"
    folder.mkdir()
    (folder / "counting.h").write_text(benchmark_gpu.COUNTING_H)
    (folder / "counting.c").write_text(benchmark_gpu.COUNTING_C)
    sources = [folder / "counting.c"]
    for number, linked in enumerate(sorted((app / "build" / "objects").rglob("*.o"))):
        # An object is in objects/<target>/ or, for a module's generic instances, in objects/instances/<target>/.
        *kind, target = linked.parent.relative_to(app / "build" / "objects").parts
        text = (app / "build").joinpath(target, *kind, f"{linked.stem}.c").read_text()
        for head, line in benchmark_gpu.BODIES.items():
            text = re.sub(rf"^{head} \{{\n", lambda found, line=line: f"{found[0]}\t{line}\n", text, flags=re.MULTILINE)
        text = re.sub(r"^[\w *]*\bLibrary__GPU__Raw\w+__raw_(?P<name>\w+)\([^;{}]*\) \{\n", raw, text, flags=re.MULTILINE)
        sources.append(folder / f"{number}.c")
        sources[-1].write_text('#include "counting.h"\n' + text)
    program = folder / "program"
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda source: run_tool([*METAL_CC, "-w", "-std=c11", "-c", str(source), "-o", str(source.with_suffix(".o"))]), sources))
    run_tool([*METAL_CC, *(str(source.with_suffix(".o")) for source in sources), *METAL_LINK, "-o", str(program)])
    found = {}
    for calls in sizes:
        output, _ = run_tool([str(program), str(calls), str(textures), "3", str(len(names)), *benchmark_gpu.LOOPS], timeout=120, env={**os.environ, "BTRC_GUI_BACKGROUND": "1"})
        found[calls] = {loop: [] for loop in benchmark_gpu.LOOPS}
        for line in output.splitlines()[1:]:
            loop, *numbers = line.split("\t")
            found[calls][loop].append(dict(zip(["allocations", *names], map(int, numbers), strict=True)))
    return found


@unittest.skipUnless(sys.platform == "darwin", "needs macOS")
class MetalCommandTests(unittest.TestCase):
    """The loops that `test_stdlib_gpu_commands` counts on Vulkan."""

    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as td:
            few, many = counted_loops(Path(td), [50, 200], textures=24).values()
        cls.frames = many
        cls.each = {loop: {name: (many[loop][2][name] - few[loop][2][name]) / 150 for name in many[loop][2]} for loop in many}

    def sent(self, loop: str) -> dict[str, float]:
        """The calls of Metal's functions for each draw or dispatch."""
        return {name: count for name, count in self.each[loop].items() if count and name not in ("retain", "release")}

    def test_a_draw_sends_what_changed(self):
        draw = "MTLRenderCommandEncoder_drawPrimitives_vertexStart_vertexCount_instanceCount_baseInstance"
        self.assertEqual(self.sent("draw"), {draw: 1})
        self.assertEqual(self.sent("offset and draw"), {draw: 1, "MTLRenderCommandEncoder_setVertexBufferOffset_atIndex": 1})
        self.assertEqual(self.sent("texture and draw"), {draw: 1, "MTLRenderCommandEncoder_setFragmentTexture_atIndex": 1})

    def test_a_dispatch_sends_only_itself(self):
        self.assertEqual(self.sent("dispatch"), {"MTLComputeCommandEncoder_dispatchThreadgroups_threadsPerThreadgroup": 1})

    def test_an_equal_frame_only_makes_what_holds_metals_objects(self):
        """One object each for the autorelease pool, the command buffer and the encoder, which Metal makes anew."""
        for loop, (_, *equal) in self.frames.items():
            self.assertEqual([frame["allocations"] for frame in equal], [3, 3], loop)


if __name__ == "__main__":
    unittest.main()
