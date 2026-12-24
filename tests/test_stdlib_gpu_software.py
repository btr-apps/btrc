"""The software device's rules: which pixels a shape covers, and what is stored for them.

What a triangle, a line and a sample cover is compared with a model in exact fractions, written here from the rules'
own words and not from the device's code. All scenes are one program, so that it is built once.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests/test_stdlib_gpu_software.py
"""

from __future__ import annotations

import functools
import math
import random
import struct
import unittest
from fractions import Fraction

from test_stdlib_gpu_xplat import run_gpu_app

PRELUDE = """import Library.Core.Bytes.CodecOps;
import Library.GPU.Backend;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.GPU.Handles;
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
		sw.registerPixelShader("picked", (SoftwareFragmentInput inp) => { inp.emit(inp.readBufferF32x4(3, i64(inp.fragCoord.x) * 16)); });
		sw.registerPixelShader("textured", (SoftwareFragmentInput inp) => {
			f32x4 at = inp.varying(0);
			inp.emit(inp.sampleTexture2D(1, 2, at.x, at.y));
		});
		// The second sample's coordinates move as many times faster as the first one's color says.
		sw.registerPixelShader("chained", (SoftwareFragmentInput inp) => {
			f32x4 at = inp.varying(0);
			f32 more = 1.0 + inp.sampleTexture2D(1, 2, at.x, at.y).x;
			inp.emit(inp.sampleTexture2D(1, 2, at.x * more, at.y * more));
		});
		sw.registerComputeShader("stores", (SoftwareComputeContext ctx) => { ctx.storeTexel2D(1, ctx.globalIdX, 0, ctx.readBufferF32x4(0, i64(ctx.globalIdX) * 16)); });
		sw.registerComputeShader("loads", (SoftwareComputeContext ctx) => { ctx.writeBufferF32x4(3, i64(ctx.globalIdX) * 16, ctx.loadTexel2D(1, ctx.globalIdX, 0)); });
		sw.registerComputeShader("samples", (SoftwareComputeContext ctx) => {
			f32x4 at = ctx.readBufferF32x4(0, i64(ctx.globalIdX) * 16);
			ctx.writeBufferF32x4(3, i64(ctx.globalIdX) * 16, ctx.sampleTexture2DLevel(1, 2, at.x, at.y, at.w));
		});
	}

	GpuRenderPipeline pipeline(string pixel, GpuTopology topology, i32 samples = 1, ColorTargetState? target = null, DepthStencilState? depth = null) {
		return self.dev.createRenderPipelineFromDesc(RenderPipelineDesc.create(
			pixel, ShaderModule.fromSoftware("plain", GpuShaderStage.Vertex), ShaderModule.fromSoftware(pixel, GpuShaderStage.Pixel),
			null, null, [target || ColorTargetState(GpuFormat.RGBA8Unorm)], depth, topology, GpuCullMode.None, FrontFaceWinding.CounterClockwise, samples
		));
	}

	GpuComputePipeline compute(string shader) {
		return self.dev.createComputePipelineFromShader(ShaderModule.fromSoftware(shader, GpuShaderStage.Compute, 1, 1, 1));
	}

	void close() {
		self.dev.close();
	}
}

/// Records one draw with `vertices` at buffer slot 0, and more bindings and state as `with` sets them, and submits it.
void drawOnce(Rig rig, RenderPassDesc pass, GpuRenderPipeline pipe, MemoryRange<u8> vertices, Function<void(GpuCommandEncoder)>? with = null) {
	GpuBuffer from = rig.dev.createBuffer(vertices.length, WORDS); try {
		from.writeBytes(0, vertices);
		GpuCommandEncoder enc = rig.dev.createCommandEncoder();
		enc.beginRenderPassWithDesc(pass);
		enc.setRenderPipeline(pipe.id);
		enc.bindBuffer(0, from.id);
		if (with != null) {
			with(enc);
		}
		enc.draw(i32(vertices.length / 32));
		enc.endRenderPass();
		rig.dev.queue.submit(enc.finish());
	} finally { from.close(); }
}

/// A target that is cleared to transparent black, and resolved into another one if there is one.
ColorAttachmentDesc cleared(GpuTextureId id, GpuTextureId into = GpuTextureId()) {
	return ColorAttachmentDesc(id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.0, 0.0, 0.0, 0.0, 0, 0, into);
}

/// The bytes of the 32-bit words in some texts, which have a space between any two numbers.
MemoryRange<u8> words(Vector<string> texts) {
	Vector<string> all = string.join(texts, " ").split(" ");
	MemoryRange<u8> bytes = MemoryRange.allocate<u8>(all.length * 4);
	for (i64 i = 0; i < all.length; i += 1) {
		CodecOps.writeU32LE(bytes, i * 4, u32(all[i].parseI64() || 0));
	}
	return bytes;
}

/// Prints the 32-bit words of a mip level as numbers, one line for each row.
void printTexels(string name, GpuTexture tex, i32 mip = 0) {
	MemoryRange<u8> bytes = tex.readMipBytes(mip);
	i64 rowBytes = i64(Math.max(1, tex.width >> mip)) * bytesPerPixel(tex.format);
	for (i64 y = 0; y < i64(Math.max(1, tex.height >> mip)); y += 1) {
		printWords(name, bytes, y * tex.mipRowPitch(mip), (rowBytes + 3) / 4);
	}
}

void printWords(string name, MemoryRange<u8> bytes, i64 first, i64 count) {
	StringBuilder out = StringBuilder();
	for (i64 i = 0; i < count; i += 1) {
		out.append(f"{CodecOps.readU32LE(bytes, first + i * 4)} ");
	}
	Console.print(f"{name}: {out.toString().trim()}");
}

/// Draws each `corners` vertices as one shape into a target of its own, and prints the pictures.
void shapes(
	Rig rig, string name, GpuTopology topology, i64 corners, MemoryRange<u8> all, i32 size, i32 samples = 1,
	ColorTargetState? target = null, string pixel = "shown", Vector<f32>? under = null, Function<void(GpuCommandEncoder)>? with = null
) {
	ColorTargetState state = target || ColorTargetState();
	Vector<f32> clear = under || [0.0, 0.0, 0.0, 0.0];
	MemoryRange<u8> some = MemoryRange.allocate<u8>(corners * 32);
	GpuRenderPipeline pipe = rig.pipeline(pixel, topology, samples, state); try {
	GpuTexture tex = rig.dev.createTexture(size, size, state.format, DRAWN); try {
	GpuTexture many = rig.dev.createTextureWithDesc(GpuTextureDesc(size, size, state.format, TEXTURE_USAGE_RENDER_TARGET, GpuTextureDimension.D2, 1, 1, samples)); try {
		for (i64 first = 0; first < all.length; first += some.length) {
			some.copyRange(0, all, first, some.length);
			ColorAttachmentDesc into = samples > 1 ? cleared(many.id, tex.id) : ColorAttachmentDesc(tex.id, GpuLoadOp.Clear, GpuStoreOp.Store, clear[0], clear[1], clear[2], clear[3]);
			drawOnce(rig, RenderPassDesc([into]), pipe, some, with);
			printTexels(name, tex);
		}
	} finally { many.close(); } } finally { tex.close(); } } finally { pipe.close(); }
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
		printWords("past the end", words.readBytes(0, 64), 0, 16);
	} finally { words.close(); } } finally { pipe.close(); }
}
"""

INTEGERS = """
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
	GpuBuffer numbers = rig.dev.createBuffer(60, WORDS); try {
	GpuTexture wide = rig.dev.createTexture(1, 1, GpuFormat.RGBA32Uint, PLAIN | TEXTURE_USAGE_RENDER_TARGET); try {
	GpuTexture wideCopy = rig.dev.createTexture(1, 1, GpuFormat.RGBA32Uint, PLAIN); try {
	GpuTexture low = rig.dev.createTexture(1, 1, GpuFormat.R32Sint, PLAIN | TEXTURE_USAGE_RENDER_TARGET); try {
	GpuTexture lowCopy = rig.dev.createTexture(1, 1, GpuFormat.R32Sint, PLAIN); try {
		numbers.writeBytes(0, EXACT);
		GpuBufferId from = numbers.id;
		drawOnce(rig, RenderPassDesc([cleared(wide.id), cleared(low.id)]), draw, MemoryRange.allocate<u8>(96), (GpuCommandEncoder enc) => enc.setVertexBuffer(0, from));
		GpuCommandEncoder enc = rig.dev.createCommandEncoder();
		enc.beginComputePass();
		enc.setComputePipeline(copy.id);
		enc.bindTexture(0, wide.id);
		enc.bindTexture(1, wideCopy.id);
		enc.bindTexture(2, low.id);
		enc.bindTexture(3, lowCopy.id);
		enc.dispatch(1);
		enc.endComputePass();
		rig.dev.queue.submit(enc.finish());
		printTexels("integers", wide);
		printTexels("integers", wideCopy);
		printTexels("integers", low);
		printTexels("integers", lowCopy);
	} finally { lowCopy.close(); } } finally { low.close(); } } finally { wideCopy.close(); } } finally { wide.close(); } } finally { numbers.close(); }
	} finally { draw.close(); } } finally { copy.close(); }
}
"""

COLORS = """
/// Runs a compute shader once for each four words of `input`, which is at slot 0, with a texture at slot 1 and a
/// sampler at slot 2, and returns the buffer at slot 3.
MemoryRange<u8> eachItem(Rig rig, string shader, GpuTexture tex, SamplerDesc how, MemoryRange<u8> input) {
	GpuComputePipeline pipe = rig.compute(shader); try {
	GpuSampler sampler = rig.dev.createSamplerFromDesc(how); try {
	GpuBuffer given = rig.dev.createBuffer(input.length, WORDS); try {
	GpuBuffer made = rig.dev.createBuffer(input.length, WORDS); try {
		given.writeBytes(0, input);
		GpuCommandEncoder enc = rig.dev.createCommandEncoder();
		enc.beginComputePass();
		enc.setComputePipeline(pipe.id);
		enc.bindBuffer(0, given.id);
		enc.bindTexture(1, tex.id);
		enc.bindSampler(2, sampler.id);
		enc.bindBuffer(3, made.id);
		enc.dispatch(i32(input.length / 16));
		enc.endComputePass();
		rig.dev.queue.submit(enc.finish());
		return made.readBytes(0, input.length);
	} finally { made.close(); } } finally { given.close(); } } finally { sampler.close(); } } finally { pipe.close(); }
}

/// Copies rows of texels without gaps into a mip level.
void upload(Rig rig, GpuTexture tex, i32 mip, i32 layer, MemoryRange<u8> texels) {
	i32 width = Math.max(1, tex.width >> mip);
	i32 height = Math.max(1, tex.height >> mip);
	GpuBuffer from = rig.dev.createBuffer(texels.length, WORDS); try {
		from.writeBytes(0, texels);
		GpuCommandEncoder enc = rig.dev.createCommandEncoder();
		enc.copyBufferToTextureLayer(from.id, 0, i64(width) * bytesPerPixel(tex.format), tex.id, mip, layer, 0, 0, width, height);
		rig.dev.queue.submit(enc.finish());
	} finally { from.close(); }
}

/// How the scenes use a texture. Only whole numbers are stored by a compute shader, and colors by a draw.
u32 usageOf(GpuFormat format) {
	return isInteger(format) ? PLAIN : DRAWN | TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_SAMPLED;
}

/// Stores four floats in each texel of a row.
void put(Rig rig, GpuTexture tex, MemoryRange<u8> values) {
	if (isInteger(tex.format)) {
		eachItem(rig, "stores", tex, SamplerDesc(), values);
		return;
	}
	GpuRenderPipeline pipe = rig.pipeline("picked", GpuTopology.TriangleList, 1, ColorTargetState(tex.format)); try {
	GpuBuffer colors = rig.dev.createBuffer(values.length, WORDS); try {
		colors.writeBytes(0, values);
		GpuBufferId from = colors.id;
		drawOnce(rig, RenderPassDesc([cleared(tex.id)]), pipe, EVERYWHERE, (GpuCommandEncoder enc) => enc.bindBuffer(3, from));
	} finally { colors.close(); } } finally { pipe.close(); }
}

/// Stores four floats in each texel, and prints what the texture holds.
void stores(Rig rig, string name, GpuFormat format, MemoryRange<u8> values) {
	GpuTexture tex = rig.dev.createTexture(i32(values.length / 16), 1, format, usageOf(format)); try {
		put(rig, tex, values);
		printTexels(f"store {name}", tex);
	} finally { tex.close(); }
}

/// Loads each texel of a row, prints the floats, stores them again, and prints the texels.
void loads(Rig rig, string name, GpuFormat format, MemoryRange<u8> raw) {
	i64 texel = bytesPerPixel(format);
	i64 count = raw.length / texel;
	GpuTexture tex = rig.dev.createTexture(i32(count), 1, format, usageOf(format)); try {
		upload(rig, tex, 0, 0, raw);
		MemoryRange<u8> got = eachItem(rig, "loads", tex, SamplerDesc(), MemoryRange.allocate<u8>(count * 16));
		printWords(f"load {name}", got, 0, count * 4);
		put(rig, tex, got);
		printTexels(f"load and store {name}", tex);
	} finally { tex.close(); }
}
"""

SAMPLING = """
/// Samples a texture of 5 x 3 texels with two levels at each of the coordinates (u, v, layer, level).
void sampled(Rig rig, string name, string shader, SamplerDesc how, GpuTexture tex, MemoryRange<u8> at) {
	printWords(name, eachItem(rig, shader, tex, how, at), 0, at.length / 4);
}

/// Fills the smaller levels of a texture, and prints them.
void mipmaps(Rig rig, string name, GpuTexture tex, MemoryRange<u8> texels) {
	upload(rig, tex, 0, 0, texels);
	GpuCommandEncoder enc = rig.dev.createCommandEncoder();
	enc.generateMipmaps(tex.id);
	rig.dev.queue.submit(enc.finish());
	for (i32 mip = 1; mip < tex.mipLevels; mip += 1) {
		printTexels(name, tex, mip);
	}
}
"""

DRAWING = """
/// Draws a triangle into a depth texture, and prints it.
void depths(Rig rig, DepthStencilState state, f32 near, f32 far, MemoryRange<u8> vertices) {
	GpuRenderPipeline pipe = rig.pipeline("shown", GpuTopology.TriangleList, 1, ColorTargetState(GpuFormat.RGBA8Unorm), state); try {
	GpuTexture color = rig.dev.createTexture(4, 4, GpuFormat.RGBA8Unorm, DRAWN); try {
	GpuTexture depth = rig.dev.createTexture(4, 4, state.format, DRAWN); try {
		drawOnce(rig, RenderPassDesc([cleared(color.id)], DepthStencilAttachmentDesc(depth.id)), pipe, vertices, (GpuCommandEncoder enc) => enc.setViewport(0.0, 0.0, 4.0, 4.0, near, far));
		printTexels("depth", depth);
	} finally { depth.close(); } } finally { color.close(); } } finally { pipe.close(); }
}

/// What a submit allocates once it ran a few times.
i64 allocatedBy(Rig rig, GpuCommandBuffer frame) {
	i64 before = 0;
	for (i32 i = 0; i < 8; i += 1) {
		before = Runtime.allocationCount();
		rig.dev.queue.submit(frame);
	}
	return Runtime.allocationCount() - before;
}

/// Prints how much more a frame with draws allocates than an empty one, whose submit reads the clock.
void quiet(Rig rig, GpuTexture mips) {
	GpuRenderPipeline drawn = rig.pipeline("textured", GpuTopology.TriangleStrip, 4); try {
	GpuRenderPipeline lines = rig.pipeline("shown", GpuTopology.LineStrip, 4); try {
	GpuSampler sampler = rig.dev.createSampler(); try {
	GpuBuffer vertices = rig.dev.createBuffer(96, WORDS); try {
	GpuTexture many = rig.dev.createTextureWithDesc(GpuTextureDesc(64, 64, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, GpuTextureDimension.D2, 1, 1, 4)); try {
	GpuTexture one = rig.dev.createTexture(64, 64, GpuFormat.RGBA8Unorm, DRAWN); try {
		vertices.writeBytes(0, EVERYWHERE);
		GpuCommandEncoder enc = rig.dev.createCommandEncoder();
		enc.beginRenderPassWithDesc(RenderPassDesc([cleared(many.id, one.id)]));
		enc.bindBuffer(0, vertices.id);
		enc.bindTexture(1, mips.id);
		enc.bindSampler(2, sampler.id);
		enc.setRenderPipeline(drawn.id);
		enc.draw(3);
		enc.setRenderPipeline(lines.id);
		enc.draw(3, 100);
		enc.endRenderPass();
		GpuCommandBuffer frame = enc.finish();
		i64 drawn = allocatedBy(rig, frame);
		Console.print(f"allocations: {drawn - allocatedBy(rig, rig.dev.createCommandEncoder().finish())}");
	} finally { one.close(); } } finally { many.close(); } } finally { vertices.close(); } } finally { sampler.close(); }
	} finally { lines.close(); } } finally { drawn.close(); }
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


def on_point(shape: tuple[int, ...], x: int, y: int) -> bool:
    """Whether a point covers a center: the square around it does, with its top and left edges."""
    inside = all(0 <= v <= SIZE * CELL for v in shape)
    return inside and shape[0] - 128 <= x < shape[0] + 128 and shape[1] - 128 <= y < shape[1] + 128


def expected(covered, shape: tuple[int, ...], samples: int = 1) -> list[str]:
    """The picture of a white shape on black: the part of each pixel's samples that `covered` finds in the shape."""
    hits = lambda x, y: sum(covered(shape, x * CELL + sx, y * CELL + sy) for sx, sy in SAMPLES[samples])
    return ["".join(f"{unorm(hits(x, y) / samples, 255):02x}" for x in range(SIZE)) for y in range(SIZE)]


def picture(lines: list[str]) -> list[str]:
    """The first channel of 8-bit colors: two hexadecimal digits for each pixel."""
    return ["".join(f"{word & 255:02x}" for word in words(line)) for line in lines]


def packed(form: str, value) -> bytes:
    """The bytes of the nearest float of a form, which is infinity for what is too large."""
    try:
        return struct.pack(form, value)
    except OverflowError:
        return struct.pack(form, math.copysign(math.inf, value))


def f32(value) -> float:
    return struct.unpack("<f", packed("<f", value))[0]


def bits(value: float) -> int:
    return struct.unpack("<I", struct.pack("<f", value))[0]


def words(line: str) -> list[int]:
    return [int(word) for word in line.split(" ")]


def numbers_of(line: str) -> list[float]:
    return [struct.unpack("<f", struct.pack("<I", word))[0] for word in words(line)]


def unorm(value: float, most: int) -> int:
    """A color as a whole number from 0 to `most`: NaN is 0, and a half goes up."""
    if math.isnan(value) or value <= 0:
        return 0
    return most if value >= 1 else math.floor(Fraction(value) * most + Fraction(1, 2))


def to_linear(code: float) -> float:
    c = code / 255
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def to_srgb(value: float) -> int:
    if math.isnan(value) or value <= 0:
        return 0
    if value >= 1:
        return 255
    return math.floor((value * 12.92 if value <= 0.0031308 else 1.055 * value ** (1 / 2.4) - 0.055) * 255 + 0.5)


def whole(value: float, low: int, high: int) -> int:
    """The whole number towards zero from a float. NaN is 0, and what doesn't fit the nearest number that does."""
    if math.isnan(value):
        return 0
    return max(low, min(high, math.trunc(max(-1e30, min(1e30, value)))))


# How each format stores four floats.
STORES = {
    "R8Unorm": lambda v: bytes([unorm(v[0], 255)]),
    "RG8Unorm": lambda v: bytes(unorm(c, 255) for c in v[:2]),
    "RGBA8Unorm": lambda v: bytes(unorm(c, 255) for c in v),
    "BGRA8Unorm": lambda v: bytes(unorm(c, 255) for c in (v[2], v[1], v[0], v[3])),
    "RGBA8UnormSrgb": lambda v: bytes([to_srgb(v[0]), to_srgb(v[1]), to_srgb(v[2]), unorm(v[3], 255)]),
    "BGRA8UnormSrgb": lambda v: bytes([to_srgb(v[2]), to_srgb(v[1]), to_srgb(v[0]), unorm(v[3], 255)]),
    "R16Unorm": lambda v: struct.pack("<H", unorm(v[0], 65535)),
    "RGBA16Unorm": lambda v: struct.pack("<4H", *(unorm(c, 65535) for c in v)),
    "RGB10A2Unorm": lambda v: struct.pack("<I", sum(unorm(c, m) << at for c, m, at in zip(v, (1023, 1023, 1023, 3), (0, 10, 20, 30)))),
    "RG16Float": lambda v: packed("<e", v[0]) + packed("<e", v[1]),
    "RGBA32Float": lambda v: struct.pack("<4f", *v),
    "R16Uint": lambda v: struct.pack("<H", whole(v[0], 0, 65535)),
    "RG32Uint": lambda v: struct.pack("<2I", *(whole(c, 0, 2**32 - 1) for c in v[:2])),
    "R32Sint": lambda v: struct.pack("<i", whole(v[0], -(2**31), 2**31 - 1)),
}

LOADS = {
    "R8Unorm": lambda raw: [[f32(c / 255), 0.0, 0.0, 1.0] for c in raw],
    "RGBA8UnormSrgb": lambda raw: [[f32(to_linear(c)) for c in raw[i : i + 3]] + [f32(raw[i + 3] / 255)] for i in range(0, len(raw), 4)],
    "RGB10A2Unorm": lambda raw: [[f32((w >> at & m) / m) for at, m in ((0, 1023), (10, 1023), (20, 1023), (30, 3))] for (w,) in struct.iter_unpack("<I", raw)],
    "RGBA16Unorm": lambda raw: [[f32(c / 65535) for c in w] for w in struct.iter_unpack("<4H", raw)],
    "RG16Float": lambda raw: [[a, b, 0.0, 1.0] for a, b in struct.iter_unpack("<2e", raw)],
}

VALUES = [f32(v) for v in (0.0, 1.0, 0.5, -1.0, 2.0, 1 / 3, 0.9999, 0.18, 0.04, 0.0031308, 0.002, 1e-8, 0.73, 2.5, 100.7, -3.9, 65504.0, 65519.0, 65520.0, 65535.4, 65536.0, 3e9, 5e9, -5e9, 0.4995117, 127.5 / 255, 0.2, 0.6)]
SPECIAL = [math.nan, math.inf, -math.inf, 0.25]


# The texels that the loads read: every code of 8 bits, and random ones of the others.
RAW = {
    "R8Unorm": bytes(range(256)),
    "RGBA8UnormSrgb": bytes(range(256)) + bytes(reversed(range(256))),
    "RGB10A2Unorm": random.Random(3).randbytes(1024),
    "RGBA16Unorm": random.Random(3).randbytes(1024),
    "RG16Float": b"".join(packed("<e", f32(math.ldexp(rng.uniform(-1, 1), rng.randrange(-26, 17)))) for rng in [random.Random(3)] for _ in range(512)),
}

FACTORS = {
    "Zero": lambda s, d, k: [0.0] * 4,
    "One": lambda s, d, k: [1.0] * 4,
    "SrcColor": lambda s, d, k: s,
    "OneMinusSrcColor": lambda s, d, k: [1 - c for c in s],
    "SrcAlpha": lambda s, d, k: [s[3]] * 4,
    "OneMinusSrcAlpha": lambda s, d, k: [1 - s[3]] * 4,
    "DstColor": lambda s, d, k: d,
    "OneMinusDstColor": lambda s, d, k: [1 - c for c in d],
    "DstAlpha": lambda s, d, k: [d[3]] * 4,
    "OneMinusDstAlpha": lambda s, d, k: [1 - d[3]] * 4,
    "SrcAlphaSaturated": lambda s, d, k: [min(s[3], 1 - d[3])] * 3 + [1.0],
    "ConstantColor": lambda s, d, k: k,
    "OneMinusConstantColor": lambda s, d, k: [1 - c for c in k],
}
BLEND_OPS = {
    "Add": lambda s, d, sf, df: s * sf + d * df,
    "Subtract": lambda s, d, sf, df: s * sf - d * df,
    "ReverseSubtract": lambda s, d, sf, df: d * df - s * sf,
    "Min": lambda s, d, sf, df: min(s, d),
    "Max": lambda s, d, sf, df: max(s, d),
}


def blend_cases() -> list[tuple]:
    """Random states and colors, some of them outside of what the format holds."""
    rng = random.Random(4)
    cases = []
    for n in range(60):
        form = ("RGBA8Unorm", "RGBA32Float", "RGBA8UnormSrgb", "RGB10A2Unorm")[n % 4]
        pick = [rng.choice(list(FACTORS)) for _ in range(4)]
        ops = [rng.choice(list(BLEND_OPS)) for _ in range(2)]
        source, constant = ([f32(rng.uniform(-0.5, 1.5)) for _ in range(4)] for _ in range(2))
        target = [f32(rng.randrange(256) / 255) for _ in range(4)]
        cases.append((form, pick, ops, rng.choice((15, 15, 15, 5, 8)), source, target, constant))
    return cases


BLENDS = blend_cases()


def blended(case: tuple) -> list[float]:
    """The color that a blend gives, before it's stored."""
    form, pick, ops, mask, source, target, constant = case
    raw = STORES[form](target)
    held = list(target) if form == "RGBA32Float" else {
        "RGBA8Unorm": lambda: [c / 255 for c in raw],
        "RGBA8UnormSrgb": lambda: [to_linear(c) for c in raw[:3]] + [raw[3] / 255],
        "RGB10A2Unorm": lambda: LOADS["RGB10A2Unorm"](raw)[0],
    }[form]()
    if form != "RGBA32Float":
        source, constant = ([min(1.0, max(0.0, c)) for c in v] for v in (source, constant))
    factor = [FACTORS[name](source, held, constant) for name in pick]
    rgb = [BLEND_OPS[ops[0]](source[c], held[c], factor[0][c], factor[1][c]) for c in range(3)]
    alpha = BLEND_OPS[ops[1]](source[3], held[3], factor[2][3], factor[3][3])
    return [v if mask >> c & 1 else held[c] for c, v in enumerate(rgb + [alpha])]


TEXTURE = (5, 3)
MODES = ("ClampToEdge", "Repeat", "MirrorRepeat", "ClampToBorder")


def texel_values(count: int, seed: int) -> list[float]:
    """Colors whose filtered values fit in an f32 without rounding."""
    rng = random.Random(seed)
    return [rng.randrange(9) / 8 for _ in range(count)]


LEVEL_TEXELS = [texel_values(15, 5), texel_values(2, 6)]


def coordinates() -> list[tuple[float, float, float, float]]:
    """Coordinates (u, v, layer, level): random ones, edges and centers of texels, and special ones."""
    rng = random.Random(7)
    at = [(f32(rng.uniform(-2.5, 3.5)), f32(rng.uniform(-2.5, 3.5)), 0.0, 0.0) for _ in range(60)]
    at += [(f32(x / 10), f32(y / 6), 0.0, 0.0) for x in range(-3, 14) for y in (-1, 0, 2, 3, 6, 7)]
    at += [(f32(rng.uniform(0, 1)), f32(rng.uniform(0, 1)), 0.0, f32(rng.uniform(-1, 2))) for _ in range(30)]
    return at + [(math.nan, 0.5, 0.0, 0.0), (0.5, 0.5, 0.0, math.nan), (1e30, -1e30, 0.0, 0.0), (0.5, 0.5, 0.0, 0.5)]


COORDINATES = coordinates()


def wrapped(at: int, size: int, mode: str) -> int | None:
    """The texel for a number outside of a row, by the definitions in Vulkan's chapter on image operations."""
    if mode == "ClampToEdge":
        return max(0, min(size - 1, at))
    if mode == "Repeat":
        return at % size
    if mode == "MirrorRepeat":
        there = at % (2 * size) - size
        return size - 1 - (there if there >= 0 else -(1 + there))
    return at if 0 <= at < size else None


def filtered(coordinate: float, size: int, mode: str, linear: bool) -> list[tuple[int | None, Fraction]]:
    """The texels of a row that a coordinate takes, with their weights in 1/256."""
    scaled = Fraction(0 if math.isnan(coordinate) else max(-(2**40), min(2**40, Fraction(coordinate) * size)))
    if not linear:
        return [(wrapped(math.floor(scaled), size, mode), Fraction(1))]
    steps = math.floor((scaled - Fraction(1, 2)) * 256 + Fraction(1, 2))
    first, weight = steps // 256, Fraction(steps % 256, 256)
    return [(wrapped(first, size, mode), 1 - weight), (wrapped(first + 1, size, mode), weight)]


def sample(at: tuple[float, ...], mode: str, linear: bool, mip_linear: bool, border: float) -> Fraction:
    u, v, _, lod = at
    level = Fraction(0 if math.isnan(lod) else max(0.0, min(1000.0, lod)))
    steps = min(256, math.floor(level * 256 + Fraction(1, 2))) if mip_linear else 256 * min(1, math.floor(level + Fraction(1, 2)))
    total = Fraction(0)
    for mip, share in ((steps // 256, 1 - Fraction(steps % 256, 256)), (steps // 256 + 1, Fraction(steps % 256, 256))):
        if share == 0:
            continue
        width, height = max(1, TEXTURE[0] >> mip), max(1, TEXTURE[1] >> mip)
        for x, wx in filtered(u, width, mode, linear):
            for y, wy in filtered(v, height, mode, linear):
                texel = border if x is None or y is None else LEVEL_TEXELS[mip][y * width + x]
                total += share * wx * wy * Fraction(texel)
    return total


# Triangles with corners (x, y, w, value), x and y in 1/256 pixel. Every w is a power of 2, so that the device gets exactly
# these positions.
PERSPECTIVE = [
    [(rng.randrange(-256, 17 * 256), rng.randrange(-256, 17 * 256), rng.choice((0.25, 0.5, 1.0, 2.0, 4.0)), rng.randrange(-64, 65) / 16) for _ in range(3)]
    for rng in [random.Random(8)]
    for _ in range(12)
]


def vertex(x: Fraction, y: Fraction, z: float, w: float, color: tuple[float, ...], size: int = SIZE) -> list[int]:
    """A vertex of the "plain" shader at a place on the screen in pixels."""
    return [bits(v) for v in (float((2 * x / size - 1) * Fraction(w)), float((1 - 2 * y / size) * Fraction(w)), z * w, w, *color)]


def shares(corners: list[tuple[Fraction, Fraction]], x: Fraction, y: Fraction) -> list[Fraction]:
    """How much each corner of a triangle counts at a point of the screen."""
    (ax, ay), (bx, by), (cx, cy) = corners
    area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
    second = ((x - ax) * (cy - ay) - (y - ay) * (cx - ax)) / area
    third = ((bx - ax) * (y - ay) - (by - ay) * (x - ax)) / area
    return [1 - second - third, second, third]


def ground() -> list[int]:
    """A plane below the eye that goes from behind it to far away, as a net of triangles whose corners are moved by less
    than a quarter of the net's width, so that none folds over. Each pixel below the horizon should get it once."""
    rng = random.Random(9)
    columns, rows = 9, 9
    net = [[(f32((x - 4) * 16 + rng.uniform(-3.9, 3.9)), f32((y - 3) * 4 + rng.uniform(-0.9, 0.9))) for x in range(columns)] for y in range(rows)]

    def corner(x: float, z: float) -> list[int]:
        return [bits(v) for v in (x, -1.0, z - 0.0625, z, 1 / 255, 0.0, 0.0, 0.0)]

    made: list[int] = []
    for y in range(rows - 1):
        for x in range(columns - 1):
            a, b, c, d = net[y][x], net[y][x + 1], net[y + 1][x], net[y + 1][x + 1]
            for p in (a, b, c, c, b, d) if (x + y) % 2 else (a, b, d, a, d, c):
                made += corner(*p)
    return made


# Depth states, the range of the viewport, and a triangle over all 16 pixels with corners (x, y, z) in pixels.
FLAT = ((-4, -4, 0.3), (20, -4, 0.3), (-4, 20, 0.3))
SLOPE = ((0, 0, 0.25), (8, 0, 0.5), (0, 8, 0.75))
DEPTHS = [
    (form, bias, near, far, shape)
    for form in ("D32Float", "D24PlusStencil8")
    for bias, near, far, shape in (
        ((0.0, 0.0, 0.0), 0.0, 1.0, FLAT),
        ((0.0, 0.0, 0.0), 0.0, 1.0, SLOPE),
        ((0.0, 0.0, 0.0), 0.75, 0.25, SLOPE),
        ((3.0, 0.0, 0.0), 0.0, 1.0, FLAT),
        ((-5.0, 0.0, 0.0), 0.0, 1.0, SLOPE),
        ((0.0, 2.0, 0.0), 0.0, 1.0, SLOPE),
        ((0.0, 2.0, 0.03125), 0.0, 1.0, SLOPE),
        ((0.0, -2.0, -0.03125), 0.0, 1.0, SLOPE),
        ((1e9, 0.0, 0.0), 0.0, 0.5, FLAT),
    )
]


def depth_words(case: tuple) -> list[int]:
    """The 16 depths that a case leaves, as the format stores them."""
    form, (units, slope, clamp), near, far, shape = case
    # The corners' z is an f32 before the viewport's range is applied.
    corners = [(Fraction(x), Fraction(y)) for x, y, _ in shape]
    z = [Fraction(f32(near)) + Fraction(f32(c)) * (Fraction(f32(far)) - Fraction(f32(near))) for _, _, c in shape]
    at = lambda x, y: sum(s * v for s, v in zip(shares(corners, Fraction(x), Fraction(y)), z))
    across, down = abs(at(1, 0) - at(0, 0)), abs(at(0, 1) - at(0, 0))
    unit = Fraction(2) ** (math.frexp(max(abs(v) for v in z))[1] - 1 - 23 if form == "D32Float" else -24)
    offset = Fraction(units) * unit + Fraction(slope) * max(across, down)
    offset = min(offset, Fraction(clamp)) if clamp > 0 else max(offset, Fraction(clamp)) if clamp < 0 else offset
    made = []
    for y in range(4):
        for x in range(4):
            value = at(x + Fraction(1, 2), y + Fraction(1, 2)) + offset
            value = max(min(Fraction(near), Fraction(far)), min(max(Fraction(near), Fraction(far)), value))
            made.append(bits(float(value)) if form == "D32Float" else unorm(f32(float(value)), 2**24 - 1))
    return made


# Corner coordinates of a picture 16 pixels wide whose u and v grow by these many texels of 64 for each pixel.
STEPS = [(1.0, 1.0), (2.0, 2.0), (4.0, 1.0), (0.5, 0.25), (3.0, 1.0), (1.0, 5.5), (40.0, 90.0)]


def spread(right: float, down: float) -> list[int]:
    """A triangle over the whole picture whose varying is (u, v, 0, 1)."""
    return [w for x, y in ((0, 0), (32, 0), (0, 32)) for w in vertex(Fraction(x), Fraction(y), 0.5, 1.0, (x * right / 64, y * down / 64, 0.0, 1.0))]


MIPS = {"RGBA8Unorm": (8, 4), "RGBA8UnormSrgb": (4, 4), "R32Float": (5, 3)}
MIP_TEXELS = {name: random.Random(10).randbytes(w * h * 4) if name != "R32Float" else struct.pack(f"<{w * h}f", *texel_values(w * h, 11)) for name, (w, h) in MIPS.items()}


def smaller(name: str, width: int, height: int, raw: bytes) -> bytes:
    """The next level: a linear sample of this one at each new texel's center."""
    channels = 1 if name == "R32Float" else 4
    codes = struct.unpack(f"<{width * height}f", raw) if channels == 1 else raw
    load = {"R32Float": lambda c, k: c, "RGBA8Unorm": lambda c, k: Fraction(c, 255), "RGBA8UnormSrgb": lambda c, k: c / 255 if k == 3 else to_linear(c)}[name]
    made = b""
    for y in range(max(1, height // 2)):
        for x in range(max(1, width // 2)):
            color = [0.0] * 4
            for x0, wx in filtered(Fraction(2 * x + 1, 2 * max(1, width // 2)), width, "ClampToEdge", True):
                for y0, wy in filtered(Fraction(2 * y + 1, 2 * max(1, height // 2)), height, "ClampToEdge", True):
                    for k in range(channels):
                        color[k] += float(wx * wy) * float(load(codes[(y0 * width + x0) * channels + k], k))
            made += struct.pack("<f", color[0]) if channels == 1 else STORES[name](color)
    return made


TRIANGLES = shapes_at(3, 60, 1)
LINES = shapes_at(2, 80, 2)
POINTS = shapes_at(1, 24, 12)


def text(values: list[int]) -> str:
    """Whole numbers as an argument: as texts, since a list this long is too deep for the compiler, and with 300 in each,
    since a C compiler takes texts of up to 4095 characters."""
    return "words([" + ", ".join('"' + " ".join(map(str, values[n : n + 300])) + '"' for n in range(0, len(values), 300)) + "])"


def listed(shapes: list[tuple[int, ...]]) -> str:
    """White vertices at the corners of some shapes, which are in 1/256 pixel."""
    return text([w for shape in shapes for x, y in zip(shape[::2], shape[1::2]) for w in vertex(Fraction(x, CELL), Fraction(y, CELL), 0.5, 1.0, (1.0,) * 4)])


def everywhere(color: tuple[float, ...]) -> list[int]:
    return [w for x, y in ((0, 0), (2, 0), (0, 2)) for w in vertex(Fraction(x), Fraction(y), 0.5, 1.0, tuple(color), 1)]


def floats_text(values: list[float]) -> str:
    return "[" + ", ".join(repr(float(v)) for v in values) + "]"


def scene_calls() -> str:
    """The calls of the scenes, with the cases that the models above have made."""
    calls = ["pastTheEnd(rig);", "integers(rig);"]
    stored = [v for n in range(len(VALUES)) for v in (VALUES + VALUES)[n : n + 4]]
    for name in STORES:
        special = [] if "Float" in name else SPECIAL + SPECIAL[1:] + SPECIAL[:1]
        calls.append(f'stores(rig, "{name}", GpuFormat.{name}, {text([bits(v) for v in stored + special])});')
    for name, raw in RAW.items():
        calls.append(f'loads(rig, "{name}", GpuFormat.{name}, {text(list(struct.unpack(f"<{len(raw) // 4}I", raw)))});')
    for form, pick, ops, mask, source, target, constant in BLENDS:
        a, b, c, d = (f"GpuBlendFactor.{name}" for name in pick)
        state = f"ColorTargetState(GpuFormat.{form}, true, {a}, {b}, GpuBlendOp.{ops[0]}, {c}, {d}, GpuBlendOp.{ops[1]}, {mask})"
        with_constant = f"(GpuCommandEncoder enc) => enc.setBlendColor({floats_text(constant)[1:-1]})"
        calls.append(f'shapes(rig, "blend", GpuTopology.TriangleList, 3, {text(everywhere(source))}, 1, 1, {state}, "shown", {floats_text(target)}, {with_constant});')
    calls.append("GpuTexture tex = rig.dev.createTexture(5, 3, GpuFormat.R32Float, PLAIN, 2); try {")
    for mip, texels in enumerate(LEVEL_TEXELS):
        calls.append(f"upload(rig, tex, {mip}, 0, {text([bits(v) for v in texels])});")
    for mode in MODES:
        for how in ("Nearest", "Linear"):
            address = ", ".join([f"GpuAddressMode.{mode}"] * 3)
            sampler = f'SamplerDesc(GpuFilterMode.{how}, GpuFilterMode.{how}, GpuFilterMode.{how}, {address}, 1, null, "", 0.0, 1000.0, GpuBorderColor.OpaqueWhite)'
            calls.append(f'sampled(rig, "sample {mode} {how}", "samples", {sampler}, tex, {text([bits(v) for at in COORDINATES for v in at])});')
    calls.append("} finally { tex.close(); }")
    calls.append("GpuTexture mips = rig.dev.createTexture(64, 64, GpuFormat.R32Float, PLAIN, 7); try {")
    calls.append("for (i32 mip = 0; mip < 7; mip += 1) { MemoryRange<u8> same = MemoryRange.allocate<u8>(i64((64 >> mip) * (64 >> mip)) * 4); for (i64 at = 0; at < same.length; at += 4) { CodecOps.writeF32LE(same, at, f32(mip)); } upload(rig, mips, mip, 0, same); }")
    calls.append("GpuSampler sampler = rig.dev.createSampler(); try { GpuTextureId from = mips.id; GpuSamplerId how = sampler.id;")
    bound = "(GpuCommandEncoder enc) => { enc.bindTexture(1, from); enc.bindSampler(2, how); }"
    for name, right, down in [("textured", *step) for step in STEPS] + [("chained", 2.0, 2.0)]:
        calls.append(f'shapes(rig, "levels {name}", GpuTopology.TriangleList, 3, {text(spread(right, down))}, 16, 1, ColorTargetState(GpuFormat.RGBA32Float), "{name}", null, {bound});')
    calls.append("} finally { sampler.close(); }")
    calls.append("quiet(rig, mips);")
    calls.append("} finally { mips.close(); }")
    for name, (w, h) in MIPS.items():
        raw = text(list(struct.unpack(f"<{w * h}I", MIP_TEXELS[name])))
        calls.append(f"GpuTexture {name} = rig.dev.createTexture({w}, {h}, GpuFormat.{name}, DRAWN | TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_SAMPLED, 3); try {{")
        calls.append(f'mipmaps(rig, "mips {name}", {name}, {raw}); }} finally {{ {name}.close(); }}')
    slanted = [w for corners in PERSPECTIVE for x, y, w, value in corners for w in vertex(Fraction(x, 256), Fraction(y, 256), 0.5, w, (value, 1.0, 0.0, 0.0))]
    calls.append(f'shapes(rig, "perspective", GpuTopology.TriangleList, 3, {text(slanted)}, {SIZE}, 1, ColorTargetState(GpuFormat.RGBA32Float));')
    net = ground()
    calls.append(f'shapes(rig, "ground", GpuTopology.TriangleList, {len(net) // 8}, {text(net)}, 64, 1, ColorTargetState(GpuFormat.RGBA8Unorm, true, GpuBlendFactor.One, GpuBlendFactor.One));')
    for form, bias, near, far, shape in DEPTHS:
        corners = [w for x, y, z in shape for w in vertex(Fraction(x), Fraction(y), z, 1.0, (1.0,) * 4, 4)]
        state = f"DepthStencilState(GpuFormat.{form}, GpuCompareOp.Always, true, null, null, STENCIL_MASK_ALL, STENCIL_MASK_ALL, {bias[0]!r}, {bias[1]!r}, {bias[2]!r})"
        calls.append(f"depths(rig, {state}, {near}, {far}, {text(corners)});")
    calls.append(f'shapes(rig, "triangles", GpuTopology.TriangleList, 3, {listed(TRIANGLES)}, {SIZE}, 1);')
    calls += [f'shapes(rig, "triangles, {n} samples", GpuTopology.TriangleList, 3, {listed(TRIANGLES[:20])}, {SIZE}, {n});' for n in (2, 4, 8)]
    calls.append(f'shapes(rig, "points", GpuTopology.PointList, 1, {listed(POINTS)}, {SIZE}, 1);')
    calls.append(f'shapes(rig, "lines", GpuTopology.LineList, 2, {listed(LINES)}, {SIZE}, 1);')
    return "\n\t\t".join(calls)


# 0xFEDCBA98 and the three numbers above it, and one of the lowest signed numbers, for each of three vertices.
EXACT = [*range(0xFEDCBA98, 0xFEDCBA9C), 2**31 + 1] * 3
HELPERS = (COLORS + SAMPLING + DRAWING).replace("EVERYWHERE", text(everywhere((0.25, 0.5, 0.75, 1.0))))
SCENES = PAST_THE_END + INTEGERS.replace("EXACT", text(EXACT)) + HELPERS + "\nvoid main() {\n\tRig rig = Rig(); try {\n\t\t" + scene_calls() + "\n\t} finally { rig.close(); }\n}\n"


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
        rows = picture(printed()[name])
        self.assertEqual(len(rows), len(shapes) * SIZE)
        for n, shape in enumerate(shapes):
            with self.subTest(shape):
                self.assertEqual(rows[n * SIZE : (n + 1) * SIZE], expected(covered, shape, samples))

    def test_a_write_partly_past_the_end_changes_nothing(self):
        self.assertEqual(printed()["past the end"], ["IndexError", " ".join("0" * 16)])

    def test_integers_keep_their_bits(self):
        self.assertEqual(printed()["integers"], [" ".join(map(str, EXACT[:4]))] * 2 + [str(EXACT[4])] * 2)

    def test_each_format_stores_colors_by_its_rule(self):
        stored = [(VALUES + VALUES)[n : n + 4] for n in range(len(VALUES))]
        for name, store in STORES.items():
            cases = stored + ([] if "Float" in name else [SPECIAL, SPECIAL[1:] + SPECIAL[:1]])
            raw = b"".join(store(v) for v in cases)
            expected = list(struct.unpack(f"<{(len(raw) + 3) // 4}I", raw.ljust((len(raw) + 3) // 4 * 4, b"\0")))
            with self.subTest(name):
                self.assertEqual(words(printed()[f"store {name}"][0]), expected)

    def test_each_format_loads_what_a_store_gives_back(self):
        for name, raw in RAW.items():
            with self.subTest(name):
                self.assertEqual(numbers_of(printed()[f"load {name}"][0]), [c for texel in LOADS[name](raw) for c in texel])
                self.assertEqual(struct.pack(f"<{len(raw) // 4}I", *words(printed()[f"load and store {name}"][0])), raw)

    def test_blending_uses_the_factors_and_the_range_of_the_format(self):
        self.assertEqual(len(printed()["blend"]), len(BLENDS))
        for case, line in zip(BLENDS, printed()["blend"]):
            with self.subTest(case):
                if case[0] == "RGBA32Float":
                    # Two products and a sum of numbers up to 1.5 squared, each rounded to f32.
                    for got, want in zip(numbers_of(line), blended(case)):
                        self.assertAlmostEqual(got, want, delta=2**-20)
                else:
                    self.assertEqual(struct.pack("<I", words(line)[0]), STORES[case[0]](blended(case)))

    def test_a_sample_takes_the_texels_that_the_address_mode_names(self):
        for mode in MODES:
            for how in ("Nearest", "Linear"):
                got = numbers_of(printed()[f"sample {mode} {how}"][0])[::4]
                for at, value in zip(COORDINATES, got, strict=True):
                    with self.subTest((mode, how, at)):
                        want = float(sample(at, mode, how == "Linear", how == "Linear", 1.0))
                        # With one level every step is exact. Mixing two levels rounds to f32.
                        self.assertAlmostEqual(value, want, delta=2**-22 if at[3] > 0 else 0)

    def test_the_level_of_detail_follows_the_coordinates(self):
        lines = printed()["levels textured"]
        for n, (right, down) in enumerate(STEPS):
            level = min(6.0, max(0.0, math.log2(max(right, down))))
            with self.subTest((right, down)):
                got = {number for line in lines[n * 16 : n * 16 + 16] for number in numbers_of(line)[::4]}
                self.assertEqual(got, {math.floor(level * 256 + 0.5) / 256})
        # The first sample is of level 1, so the second one's coordinates move by 4 texels, which is level 2.
        self.assertEqual({number for line in printed()["levels chained"] for number in numbers_of(line)[::4]}, {2.0})

    def test_values_between_the_corners_are_right_in_perspective(self):
        lines = iter(printed()["perspective"])
        for corners in PERSPECTIVE:
            places = [(Fraction(x, 256), Fraction(y, 256)) for x, y, _, _ in corners]
            for y in range(SIZE):
                row = numbers_of(next(lines))
                for x in range(SIZE):
                    covered = in_triangle(tuple(v for corner in corners for v in corner[:2]), x * CELL + 128, y * CELL + 128)
                    self.assertEqual(row[x * 4 + 1], 1.0 if covered else 0.0)
                    if covered:
                        parts = [s / Fraction(w) for s, (_, _, w, _) in zip(shares(places, x + Fraction(1, 2), y + Fraction(1, 2)), corners)]
                        want = sum(p * Fraction(value) for p, (_, _, _, value) in zip(parts, corners)) / sum(parts)
                        # Two shares, two products and two sums, each rounded to f32, of values up to 8.
                        self.assertAlmostEqual(row[x * 4], float(want), delta=2**-18)

    def test_a_net_that_is_cut_by_the_near_plane_covers_each_pixel_once(self):
        rows = picture(printed()["ground"])
        self.assertEqual({row for row in rows[:32]}, {"00" * 64})
        self.assertEqual({row for row in rows[40:63]}, {"01" * 64})
        self.assertLessEqual({row[x : x + 2] for row in rows for x in range(0, 128, 2)}, {"00", "01"})

    def test_a_depth_is_biased_and_rounded_by_its_format(self):
        lines = printed()["depth"]
        self.assertEqual(len(lines), 4 * len(DEPTHS))
        for n, case in enumerate(DEPTHS):
            got = [w for line in lines[n * 4 : n * 4 + 4] for w in words(line)]
            with self.subTest(case):
                self.assertEqual([w & 0xFFFFFF for w in got] if case[0] != "D32Float" else got, depth_words(case))

    def test_a_smaller_level_is_a_linear_sample_of_the_one_above(self):
        for name, (width, height) in MIPS.items():
            raw = MIP_TEXELS[name]
            lines = iter(printed()[f"mips {name}"])
            while width > 1 or height > 1:
                raw = smaller(name, width, height, raw)
                width, height = max(1, width // 2), max(1, height // 2)
                got = b"".join(struct.pack(f"<{width}I", *words(next(lines))) for _ in range(height))
                with self.subTest((name, width)):
                    if name == "R32Float":
                        for a, b in zip(struct.iter_unpack("<f", got), struct.iter_unpack("<f", raw), strict=True):
                            self.assertAlmostEqual(a[0], b[0], delta=2**-22)
                    else:
                        self.assertEqual(got, raw)

    def test_a_point_covers_the_square_around_it(self):
        self.assert_pictures("points", on_point, POINTS)

    def test_a_draw_allocates_nothing_once_it_ran(self):
        self.assertEqual(printed()["allocations"], ["0"])

    def test_a_triangle_covers_the_centers_inside_and_on_top_and_left_edges(self):
        self.assert_pictures("triangles", in_triangle, TRIANGLES)

    def test_each_sample_is_covered_by_itself(self):
        for samples in (2, 4, 8):
            self.assert_pictures(f"triangles, {samples} samples", in_triangle, TRIANGLES[:20], samples)

    def test_a_line_covers_the_diamonds_that_it_leaves(self):
        self.assert_pictures("lines", on_line, LINES)


if __name__ == "__main__":
    unittest.main()
