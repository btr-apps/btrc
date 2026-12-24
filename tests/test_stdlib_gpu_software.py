"""The software device's rules: which pixels a shape covers, and what is stored for them.

What a triangle, a line and a sample cover is compared with a model in exact fractions, written here from the rules'
own words and not from the device's code. All scenes are one program, so that it is built once.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests/test_stdlib_gpu_software.py
"""

from __future__ import annotations

import functools
import random
import unittest
from fractions import Fraction

from test_stdlib_gpu_xplat import run_gpu_app

PRELUDE = """import Library.Core.Bytes.CodecOps;
import Library.GPU.Backend;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.GPU.PipelineDesc;
import Library.GPU.PipelineState;
import Library.GPU.RenderPassDesc;
import Library.GPU.ShaderModule;
import Library.GPU.SoftwareBackend;
import Library.GPU.SoftwareCompute;
import Library.GPU.SoftwareRaster;

const u32 DRAWN = TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC;
const u32 PLAIN = TEXTURE_USAGE_COPY_SRC | TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_STORAGE;
const u32 WORDS = BUFFER_USAGE_STORAGE | BUFFER_USAGE_VERTEX | BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST;

/// A software device with the shaders of the scenes. "plain" takes a position and varying 0 from buffer 0.
class Rig {
	SoftwareGpuBackend sw;
	GpuDevice dev;

	Rig() {
		SoftwareGpuBackend sw = SoftwareGpuBackend();
		self.sw = sw;
		self.dev = GpuDevice.create(sw, GpuAdapterInfo("software", "btrc", GpuBackendKind.Software, true, true, GpuLimits()));
		sw.registerVertexShader("plain", (SoftwareVertexInput inp, SoftwareVertexOutput out) => {
			out.position = inp.readBufferF32x4(0, i64(inp.vertexId) * 32);
			out.setVarying(0, inp.readBufferF32x4(0, i64(inp.vertexId) * 32 + 16));
		});
		sw.registerPixelShader("shown", (SoftwareFragmentInput inp) => { inp.emit(inp.varying(0)); });
	}

	GpuRenderPipeline pipeline(string pixel, GpuTopology topology, i32 samples = 1, ColorTargetState? target = null, DepthStencilState? depth = null, u32 flat = 0, string vertex = "plain") {
		return self.dev.createRenderPipelineFromDesc(RenderPipelineDesc.create(
			pixel, ShaderModule.fromSoftware(vertex, GpuShaderStage.Vertex), ShaderModule.fromSoftware(pixel, GpuShaderStage.Pixel),
			null, null, [target || ColorTargetState(GpuFormat.RGBA8Unorm)], depth, topology, GpuCullMode.None, FrontFaceWinding.CounterClockwise, samples, flat
		));
	}

	void close() {
		self.dev.close();
	}
}

MemoryRange<u8> floats(Vector<f32> values) {
	MemoryRange<u8> bytes = MemoryRange.allocate<u8>(values.length * 4);
	for (i64 i = 0; i < values.length; i += 1) {
		CodecOps.writeF32LE(bytes, i * 4, values[i]);
	}
	return bytes;
}

/// `at` holds an x and a y for each vertex, in 1/256 pixel of a target with `size` x `size` pixels. The varying is white.
MemoryRange<u8> corners(Vector<i32> at, i64 first, i64 count, i32 size) {
	Vector<f32> all = Vector<f32>();
	f32 half = f32(size) * 128.0;
	for (i64 i = first; i < first + count; i += 1) {
		all.push(f32(at[i * 2]) / half - 1.0);
		all.push(1.0 - f32(at[i * 2 + 1]) / half);
		all.push(0.5);
		for (i32 k = 0; k < 5; k += 1) {
			all.push(1.0);
		}
	}
	return floats(all);
}

/// The first channel of a target of 8-bit colors: two hexadecimal digits for each pixel, and a slash after each row.
string picture(GpuTexture tex) {
	MemoryRange<u8> raw = tex.readMipBytes(0, 0);
	string digits = "0123456789abcdef";
	StringBuilder out = StringBuilder();
	for (i64 y = 0; y < i64(tex.height); y += 1) {
		for (i64 x = 0; x < i64(tex.width); x += 1) {
			i64 v = i64(raw[y * tex.mipRowPitch(0) + x * 4]);
			out.append(digits.slice(v / 16, v / 16 + 1));
			out.append(digits.slice(v % 16, v % 16 + 1));
		}
		out.append("/");
	}
	return out.toString();
}

/// The numbers in a text with a space between any two.
Vector<i32> numbers(string text) {
	Vector<i32> all = Vector<i32>();
	for word in text.split(" ") {
		all.push(i32(word.parseI64() || 0));
	}
	return all;
}

/// Draws each `corners` of `at` as one shape into a target of its own, and prints the pictures.
void shapes(Rig rig, string name, GpuTopology topology, i64 corners, Vector<i32> at, i32 size, i32 samples) {
	GpuRenderPipeline pipe = rig.pipeline("shown", topology, samples); try {
	GpuBuffer vertices = rig.dev.createBuffer(corners * 32, WORDS); try {
	GpuTexture tex = rig.dev.createTexture(size, size, GpuFormat.RGBA8Unorm, DRAWN); try {
	GpuTexture many = rig.dev.createTextureWithDesc(GpuTextureDesc(size, size, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, GpuTextureDimension.D2, 1, 1, samples)); try {
		for (i64 first = 0; first < at.length / 2; first += corners) {
			vertices.writeBytes(0, corners(at, first, corners, size));
			GpuCommandEncoder enc = rig.dev.createCommandEncoder();
			enc.beginRenderPassWithDesc(RenderPassDesc([samples > 1 ? ColorAttachmentDesc(many.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.0, 0.0, 0.0, 0.0, 0, 0, tex.id) : ColorAttachmentDesc(tex.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.0, 0.0, 0.0, 0.0)]));
			enc.setRenderPipeline(pipe.id);
			enc.bindBuffer(0, vertices.id);
			enc.draw(i32(corners));
			enc.endRenderPass();
			rig.dev.queue.submit(enc.finish());
			Console.print(f"{name}: {picture(tex)}");
		}
	} finally { many.close(); } } finally { tex.close(); } } finally { vertices.close(); } } finally { pipe.close(); }
}
"""

PAST_THE_END = """
/// Writes that go partly past the end of a buffer leave all of it as it was.
void pastTheEnd(Rig rig) {
	rig.sw.registerComputeShader("late", (SoftwareComputeContext ctx) => { ctx.writeBufferF32x4(0, 52, f32x4(9.0)); });
	GpuComputePipeline pipe = rig.dev.createComputePipelineFromShader(ShaderModule.fromSoftware("late", GpuShaderStage.Compute)); try {
	GpuBuffer words = rig.dev.createBuffer(64, WORDS); try {
		GpuCommandEncoder enc = rig.dev.createCommandEncoder();
		enc.beginComputePass();
		enc.setComputePipeline(pipe.id);
		enc.bindBuffer(0, words.id);
		enc.dispatch(1);
		enc.endComputePass();
		try {
			rig.dev.queue.submit(enc.finish());
		} catch (IndexError e) {
			Console.print("past the end: IndexError");
		} catch (Error e) {
			Console.print(f"past the end: {e.message()}");
		}
		MemoryRange<u8> after = words.readBytes(0, 64);
		i64 changed = 0;
		for b in after {
			changed += b != 0 ? 1 : 0;
		}
		Console.print(f"past the end: {changed} bytes changed");
	} finally { words.close(); } } finally { pipe.close(); }
}
"""

INTEGERS = """
const u32 EXACT = 0xFEDCBA98;

/// Whole numbers that no f32 holds go through textures, attributes, varyings and targets as they are.
void integers(Rig rig) {
	rig.sw.registerComputeShader("texels", (SoftwareComputeContext ctx) => {
		ctx.storeTexelU32(1, 0, 0, ctx.loadTexelU32(0, 0, 0));
		ctx.storeTexelI32(3, 0, 0, ctx.loadTexelI32(2, 0, 0));
	});
	rig.sw.registerVertexShader("numbers", (SoftwareVertexInput inp, SoftwareVertexOutput out) => {
		out.position = f32x4(f32((inp.vertexId & 1) * 4 - 1), f32((inp.vertexId >> 1) * 4 - 1), 0.5, 1.0);
		out.setVaryingU32(0, inp.attributeU32(0));
		i32x4 low = inp.attributeI32(1);
		out.setVaryingU32(1, u32x4(u32(low.x), 0, 0, 0));
	});
	rig.sw.registerPixelShader("numbers", (SoftwareFragmentInput inp) => {
		inp.emitU32(inp.varyingU32(0));
		inp.emitU32At(1, inp.varyingU32(1));
	});
	GpuComputePipeline copy = rig.dev.createComputePipelineFromShader(ShaderModule.fromSoftware("texels", GpuShaderStage.Compute)); try {
	GpuRenderPipeline draw = rig.dev.createRenderPipelineFromDesc(RenderPipelineDesc.create(
		"numbers", ShaderModule.fromSoftware("numbers", GpuShaderStage.Vertex, 1, 1, 1, 3), ShaderModule.fromSoftware("numbers", GpuShaderStage.Pixel),
		[VertexBufferLayoutDesc(0, 20)], [VertexAttributeDesc(0, 0, 0, VertexFormat.Uint4), VertexAttributeDesc(1, 0, 16, VertexFormat.Int)],
		[ColorTargetState(GpuFormat.RGBA32Uint), ColorTargetState(GpuFormat.R32Sint)]
	)); try {
	GpuBuffer words = rig.dev.createBuffer(60, WORDS); try {
	GpuTexture wide = rig.dev.createTexture(1, 1, GpuFormat.RGBA32Uint, PLAIN | TEXTURE_USAGE_RENDER_TARGET); try {
	GpuTexture wideCopy = rig.dev.createTexture(1, 1, GpuFormat.RGBA32Uint, PLAIN); try {
	GpuTexture low = rig.dev.createTexture(1, 1, GpuFormat.R32Sint, PLAIN | TEXTURE_USAGE_RENDER_TARGET); try {
	GpuTexture lowCopy = rig.dev.createTexture(1, 1, GpuFormat.R32Sint, PLAIN); try {
		MemoryRange<u8> bytes = MemoryRange.allocate<u8>(60);
		for (i64 v = 0; v < 3; v += 1) {
			for (i64 k = 0; k < 4; k += 1) {
				CodecOps.writeU32LE(bytes, v * 20 + k * 4, EXACT + u32(k));
			}
			CodecOps.writeI32LE(bytes, v * 20 + 16, -2147483647);
		}
		words.writeBytes(0, bytes);
		GpuCommandEncoder enc = rig.dev.createCommandEncoder();
		enc.beginRenderPassWithDesc(RenderPassDesc([ColorAttachmentDesc(wide.id), ColorAttachmentDesc(low.id)]));
		enc.setRenderPipeline(draw.id);
		enc.setVertexBuffer(0, words.id);
		enc.draw(3);
		enc.endRenderPass();
		enc.beginComputePass();
		enc.setComputePipeline(copy.id);
		enc.bindTexture(0, wide.id);
		enc.bindTexture(1, wideCopy.id);
		enc.bindTexture(2, low.id);
		enc.bindTexture(3, lowCopy.id);
		enc.dispatch(1);
		enc.endComputePass();
		rig.dev.queue.submit(enc.finish());
		for tex in [wide, wideCopy] {
			MemoryRange<u8> got = tex.readMipBytes();
			Console.print(f"integers: {CodecOps.readU32LE(got, 0) - EXACT} {CodecOps.readU32LE(got, 4) - EXACT} {CodecOps.readU32LE(got, 8) - EXACT} {CodecOps.readU32LE(got, 12) - EXACT}");
		}
		Console.print(f"integers: {CodecOps.readI32LE(low.readMipBytes(), 0)} {CodecOps.readI32LE(lowCopy.readMipBytes(), 0)}");
	} finally { lowCopy.close(); } } finally { low.close(); } } finally { wideCopy.close(); } } finally { wide.close(); } } finally { words.close(); }
	} finally { draw.close(); } } finally { copy.close(); }
}
"""

SIZE = 16
CELL = 256

# Where a pixel's samples are, in 1/256 pixel from its upper left corner: the standard patterns of both APIs.
SAMPLES = {
    1: [(128, 128)],
    2: [(192, 192), (64, 64)],
    4: [(96, 32), (224, 96), (32, 160), (160, 224)],
    8: [(144, 80), (112, 176), (208, 144), (80, 48), (48, 208), (16, 112), (176, 240), (240, 16)],
}


def shapes_at(corners: int, count: int, seed: int) -> list[tuple[int, ...]]:
    """`count` shapes of `corners` points in 1/256 pixel: some anywhere, some on pixels' centers and corners."""
    rng = random.Random(seed)
    made = []
    for n in range(count):
        step = (1, 128, 64, 256)[n % 4]
        made.append(tuple(rng.randrange(-2 * CELL, (SIZE + 2) * CELL) // step * step for _ in range(corners * 2)))
    return made


def in_triangle(shape: tuple[int, ...], x: int, y: int) -> bool:
    """Whether a triangle covers the point: it's inside, or on a top or a left edge."""
    a, b, c = shape[0:2], shape[2:4], shape[4:6]
    area = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    if area == 0:
        return False
    if area < 0:
        b, c = c, b
    for p, q in ((a, b), (b, c), (c, a)):  # clockwise on a screen whose y grows downwards
        side = (q[0] - p[0]) * (y - p[1]) - (q[1] - p[1]) * (x - p[0])
        top = q[1] == p[1] and q[0] > p[0]
        left = q[1] < p[1]
        if side < 0 or (side == 0 and not (top or left)):
            return False
    return True


def in_diamond(px: Fraction, py: Fraction, cx: int, cy: int, steep: bool) -> bool:
    """Whether a point is in a pixel's diamond, with its lower edges and lower corner, and the right one for steep lines."""
    dx, dy = px - cx, py - cy
    reach = abs(dx) + abs(dy)
    return reach < 128 or (reach == 128 and (dy > 0 or (steep and dx == 128)))


def on_line(shape: tuple[int, ...], cx: int, cy: int) -> bool:
    """Whether the line from the first to the second point leaves the diamond of the pixel with this center."""
    x0, y0, x1, y1 = shape
    dx, dy = x1 - x0, y1 - y0
    steep = abs(dy) > abs(dx)
    if in_diamond(Fraction(x1), Fraction(y1), cx, cy, steep):
        return False
    first, last = Fraction(0), Fraction(1)
    for sx, sy in ((1, 1), (1, -1), (-1, 1), (-1, -1)):  # the diamond is where all four of these are at most 128
        at = sx * (x0 - cx) + sy * (y0 - cy)
        slope = sx * dx + sy * dy
        if slope == 0:
            if at > 128:
                return False
        elif slope > 0:
            last = min(last, Fraction(128 - at, slope))
        else:
            first = max(first, Fraction(128 - at, slope))
    if first > last:
        return False
    return any(in_diamond(x0 + dx * t, y0 + dy * t, cx, cy, steep) for t in (first, (first + last) / 2, last))


def expected(covered, shape: tuple[int, ...], samples: int = 1) -> str:
    """The picture of a white shape on black: the part of each pixel's samples that `covered` finds in the shape."""
    rows = []
    for y in range(SIZE):
        row = ""
        for x in range(SIZE):
            hits = sum(covered(shape, x * CELL + sx, y * CELL + sy) for sx, sy in SAMPLES[samples])
            row += f"{(255 * hits * 2 + samples) // (2 * samples):02x}"
        rows.append(row + "/")
    return "".join(rows)


TRIANGLES = shapes_at(3, 60, 1)
LINES = shapes_at(2, 80, 2)


def listed(shapes: list[tuple[int, ...]]) -> str:
    """The numbers of some shapes as an argument. One long text, since a list this long is too deep for the compiler."""
    return 'numbers("' + " ".join(str(v) for shape in shapes for v in shape) + '")'


SCENES = PAST_THE_END + f"""
void main() {{
	Rig rig = Rig(); try {{
		pastTheEnd(rig);
		shapes(rig, "triangles", GpuTopology.TriangleList, 3, {listed(TRIANGLES)}, {SIZE}, 1);
		shapes(rig, "triangles, 4 samples", GpuTopology.TriangleList, 3, {listed(TRIANGLES[:20])}, {SIZE}, 4);
		shapes(rig, "lines", GpuTopology.LineList, 2, {listed(LINES)}, {SIZE}, 1);
	}} finally {{ rig.close(); }}
}}
"""


@functools.cache
def printed() -> dict[str, list[str]]:
    """What the scenes print, by the name that each line begins with."""
    lines: dict[str, list[str]] = {}
    for line in run_gpu_app("SoftwareScenes", PRELUDE + SCENES):
        name, _, rest = line.partition(": ")
        lines.setdefault(name, []).append(rest)
    return lines


class SoftwareDeviceTests(unittest.TestCase):
    maxDiff = None

    def assert_pictures(self, name: str, covered, shapes: list[tuple[int, ...]], samples: int = 1) -> None:
        got = printed()[name]
        self.assertEqual(len(got), len(shapes))
        wrong = [f"{shape}\ngot      {a}\nexpected {b}" for shape, a in zip(shapes, got) if a != (b := expected(covered, shape, samples))]
        self.assertEqual(len(wrong), 0, "\n".join(wrong[:3]))

    # Today the first three floats are written before the fourth is refused.
    @unittest.expectedFailure
    def test_a_write_partly_past_the_end_changes_nothing(self):
        self.assertEqual(printed()["past the end"], ["IndexError", "0 bytes changed"])

    # Today a shader can only take and give floats, so a whole number of more than 24 bits is rounded.
    @unittest.expectedFailure
    def test_integers_keep_their_bits(self):
        main = "\nvoid main() {\n\tRig rig = Rig(); try {\n\t\tintegers(rig);\n\t} finally { rig.close(); }\n}\n"
        lines = [line.removeprefix("integers: ") for line in run_gpu_app("SoftwareIntegers", PRELUDE + INTEGERS + main)]
        self.assertEqual(lines, ["0 1 2 3", "0 1 2 3", "-2147483647 -2147483647"])

    # Today an edge's distance is rounded to f32, so a center near a long edge is on the wrong side of it.
    @unittest.expectedFailure
    def test_a_triangle_covers_the_centers_inside_and_on_top_and_left_edges(self):
        self.assert_pictures("triangles", in_triangle, TRIANGLES)

    # Today a texture has one sample for each texel, so an edge is as hard as without samples.
    @unittest.expectedFailure
    def test_each_sample_is_covered_by_itself(self):
        self.assert_pictures("triangles, 4 samples", in_triangle, TRIANGLES[:20], 4)

    # Today a line is a row of steps of equal length: it has gaps, and draws its last pixel or not by chance.
    @unittest.expectedFailure
    def test_a_line_covers_the_diamonds_that_it_leaves(self):
        self.assert_pictures("lines", on_line, LINES)


if __name__ == "__main__":
    unittest.main()
