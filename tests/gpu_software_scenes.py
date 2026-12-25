"""The scenes of test_stdlib_gpu_software.py, written once and drawn by every device.

A scene is a function in btrc that draws or computes with a `Rig`, which holds a device and the scenes' shaders in that
device's language, and prints the 32-bit words of the result. The cases that it gets are made here, and what should come
out is worked out in the test file. `program(kind)` is all of it as one program, so that it's built once.
"""

from __future__ import annotations

import json
import math
import random
import struct
from fractions import Fraction

PRELUDE = """import Library.Core.Bytes.Bytes;
import Library.Core.Memory.Runtime;
import Library.GPU.Backend;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Format;
import Library.Core.Collections.Handle;
import Library.GPU.PipelineDesc;
import Library.GPU.Settings;
import Library.GPU.RenderPassDesc;
import Library.GPU.ShaderModule;
import Library.GPU.SoftwareBackend;
import Library.GPU.SoftwareCompute;
import Library.GPU.SoftwareRaster;
import Library.Geometry.Rect;

const u32 DRAWN = TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC;
const u32 PLAIN = TEXTURE_USAGE_COPY_SRC | TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_STORAGE;
const u32 WORDS = BUFFER_USAGE_STORAGE | BUFFER_USAGE_VERTEX | BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST;

/// Records one draw with `vertices` at buffer slot 0, and more bindings and state as `with` sets them, and submits it.
void drawOnce(Rig rig, RenderPassDesc pass, GPURenderPipeline pipe, MemoryRange<u8> vertices, Function<void(GPUCommandEncoder)>? with = null) {
	GPUBuffer from = rig.dev.createBuffer(vertices.length, WORDS); try {
		from.writeBytes(0, vertices);
		GPUCommandEncoder enc = rig.dev.createCommandEncoder();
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
ColorAttachmentDesc cleared(Handle<GPUTexture> id, Handle<GPUTexture> into = Handle<GPUTexture>()) {
	return ColorAttachmentDesc(id, clearColor = f32x4(0.0, 0.0, 0.0, 0.0), resolveTargetId = into);
}

/// The bytes of the 32-bit words in some texts, which have a space between any two numbers.
MemoryRange<u8> words(Vector<string> texts) {
	Vector<string> all = string.join(texts, " ").split(" ");
	MemoryRange<u8> bytes = MemoryRange.allocate<u8>(all.length * 4);
	for (i64 i = 0; i < all.length; i += 1) {
		Bytes.writeU32LE(bytes, i * 4, u32(all[i].parseI64() || 0));
	}
	return bytes;
}

/// Prints the 32-bit words of a mip level as numbers, one line for each row.
void printTexels(string name, GPUTexture tex, i32 mip = 0) {
	MemoryRange<u8> bytes = tex.readMipBytes(mip);
	i64 rowBytes = i64(Math.max(1, tex.width >> mip)) * bytesPerPixel(tex.format);
	i64 count = (rowBytes + 3) / 4;
	// A row can end within a word, and some devices have the next row right after it.
	MemoryRange<u8> row = MemoryRange.allocate<u8>(count * 4);
	for (i64 y = 0; y < i64(Math.max(1, tex.height >> mip)); y += 1) {
		row.copyRange(0, bytes, y * tex.mipRowPitch(mip), rowBytes);
		printWords(name, row, 0, count);
	}
}

void printWords(string name, MemoryRange<u8> bytes, i64 first, i64 count) {
	StringBuilder out = StringBuilder();
	for (i64 i = 0; i < count; i += 1) {
		out.append(f"{Bytes.readU32LE(bytes, first + i * 4)} ");
	}
	Console.print(f"{name}: {out.toString().trim()}");
}

/// Draws each `corners` vertices as one shape into a target of its own, and prints the pictures.
void shapes(
	Rig rig, string name, GPUTopology topology, i64 corners, MemoryRange<u8> all, i32 size, i32 samples = 1,
	ColorTargetState? target = null, string pixel = "shown", Vector<f32>? under = null, Function<void(GPUCommandEncoder)>? with = null
) {
	ColorTargetState state = target || ColorTargetState();
	Vector<f32> clear = under || [0.0, 0.0, 0.0, 0.0];
	MemoryRange<u8> some = MemoryRange.allocate<u8>(corners * 32);
	GPURenderPipeline pipe = rig.pipeline(pixel, topology, samples, state); try {
	GPUTexture tex = rig.dev.createTexture(size, size, state.format, DRAWN); try {
	GPUTexture many = rig.dev.createTextureWithDesc(GPUTextureDesc(size, size, state.format, TEXTURE_USAGE_RENDER_TARGET, sampleCount = samples)); try {
		for (i64 first = 0; first < all.length; first += some.length) {
			some.copyRange(0, all, first, some.length);
			ColorAttachmentDesc into = samples > 1 ? cleared(many.id, tex.id) : ColorAttachmentDesc(tex.id, clearColor = f32x4(clear[0], clear[1], clear[2], clear[3]));
			drawOnce(rig, RenderPassDesc([into]), pipe, some, with);
			printTexels(name, tex);
		}
	} finally { many.close(); } } finally { tex.close(); } } finally { pipe.close(); }
}
"""

SOFTWARE_RIG = """/// A software device with the shaders of the scenes. "plain" takes a position and varying 0 from buffer 0.
class Rig {
	SoftwareBackend sw;
	GPUDevice dev;

	Rig() {
		SoftwareBackend sw = SoftwareBackend();
		self.sw = sw;
		self.dev = GPUDevice.create(sw, GPULimits());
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
		sw.registerComputeShader("samples3D", (SoftwareComputeContext ctx) => {
			f32x4 at = ctx.readBufferF32x4(0, i64(ctx.globalIdX) * 16);
			ctx.writeBufferF32x4(3, i64(ctx.globalIdX) * 16, ctx.sampleTexture3D(1, 2, at.x, at.y, at.z, at.w));
		});
		sw.registerComputeShader("samplesCube", (SoftwareComputeContext ctx) => {
			f32x4 at = ctx.readBufferF32x4(0, i64(ctx.globalIdX) * 16);
			ctx.writeBufferF32x4(3, i64(ctx.globalIdX) * 16, ctx.sampleTextureCube(1, 2, at.x, at.y, at.z, at.w));
		});
		sw.registerComputeShader("compares", (SoftwareComputeContext ctx) => {
			f32x4 at = ctx.readBufferF32x4(0, i64(ctx.globalIdX) * 16);
			ctx.writeBufferF32x4(3, i64(ctx.globalIdX) * 16, f32x4(ctx.sampleTexture2DCompare(1, 2, at.x, at.y, at.z), 0.0, 0.0, 0.0));
		});
	}

	GPURenderPipeline pipeline(string pixel, GPUTopology topology, i32 samples = 1, ColorTargetState? target = null, DepthStencilState? depth = null) {
		return self.dev.createRenderPipeline(RenderPipelineDesc(ShaderModule.fromSoftware("plain", GPUShaderStage.Vertex), ShaderModule.fromSoftware(pixel, GPUShaderStage.Pixel), colorTargets = [target || ColorTargetState()], depthStencil = depth, topology = topology, sampleCount = samples,
			label = pixel
		));
	}

	GPUComputePipeline compute(string shader) {
		return self.dev.createComputePipeline(ShaderModule.fromSoftware(shader, GPUShaderStage.Compute, 1, 1, 1));
	}

	void close() {
		self.dev.close();
	}
}



"""

SHADERS = ("plain", "plainPoint", "shown", "picked", "textured", "chained", "loads", "samples", "samples3D", "samplesCube", "compares")

MSL = """#include <metal_stdlib>
using namespace metal;
struct Shaded { float4 at [[position]]; float4 value; };
struct Point { float4 at [[position]]; float4 value; float size [[point_size]]; };
vertex Shaded plain(const device float4 *from [[buffer(0)]], uint id [[vertex_id]]) { return { from[id * 2], from[id * 2 + 1] }; }
vertex Point plainPoint(const device float4 *from [[buffer(0)]], uint id [[vertex_id]]) { return { from[id * 2], from[id * 2 + 1], 1.0 }; }
fragment float4 shown(Shaded in [[stage_in]]) { return in.value; }
fragment float4 picked(Shaded in [[stage_in]], const device float4 *values [[buffer(3)]]) { return values[uint(in.at.x)]; }
fragment float4 textured(Shaded in [[stage_in]], texture2d<float> tex [[texture(1)]], sampler how [[sampler(2)]]) { return tex.sample(how, in.value.xy); }
fragment float4 chained(Shaded in [[stage_in]], texture2d<float> tex [[texture(1)]], sampler how [[sampler(2)]]) {
	float more = 1.0 + tex.sample(how, in.value.xy).x;
	return tex.sample(how, in.value.xy * more);
}
kernel void loads(device float4 *to [[buffer(3)]], texture2d<float, access::read> tex [[texture(1)]], uint id [[thread_position_in_grid]]) {
	to[id] = tex.read(uint2(id, 0));
}
kernel void samples(const device float4 *from [[buffer(0)]], device float4 *to [[buffer(3)]], texture2d<float> tex [[texture(1)]], sampler how [[sampler(2)]], uint id [[thread_position_in_grid]]) {
	to[id] = tex.sample(how, from[id].xy, level(from[id].w));
}
kernel void samples3D(const device float4 *from [[buffer(0)]], device float4 *to [[buffer(3)]], texture3d<float> tex [[texture(1)]], sampler how [[sampler(2)]], uint id [[thread_position_in_grid]]) {
	to[id] = tex.sample(how, from[id].xyz, level(from[id].w));
}
kernel void samplesCube(const device float4 *from [[buffer(0)]], device float4 *to [[buffer(3)]], texturecube<float> tex [[texture(1)]], sampler how [[sampler(2)]], uint id [[thread_position_in_grid]]) {
	to[id] = tex.sample(how, from[id].xyz, level(from[id].w));
}
kernel void compares(const device float4 *from [[buffer(0)]], device float4 *to [[buffer(3)]], depth2d<float> tex [[texture(1)]], sampler how [[sampler(2)]], uint id [[thread_position_in_grid]]) {
	to[id] = float4(tex.sample_compare(how, from[id].xy, from[id].z, level(0)), 0.0, 0.0, 0.0);
}
"""

SHADED = "struct Shaded { float4 value : COLOR; float4 at : SV_Position; };\n"
POINT = "struct Point { float4 value : COLOR; float4 at : SV_Position; float size : PSIZE; };\n"
EACH = "ByteAddressBuffer from : register(t0);\nRWByteAddressBuffer to : register(u3);\n"
RUN = "[numthreads(1, 1, 1)] void main(uint3 id : SV_DispatchThreadID) { float4 at = asfloat(from.Load4(id.x * 16)); "
# The stage of each shader for glslang, and its source.
HLSL = {
    "plain": ("vert", SHADED + "ByteAddressBuffer from : register(t0);\nShaded main(uint id : SV_VertexID) { Shaded o; o.at = asfloat(from.Load4(id * 32)); o.value = asfloat(from.Load4(id * 32 + 16)); return o; }"),
    "plainPoint": ("vert", POINT + "ByteAddressBuffer from : register(t0);\nPoint main(uint id : SV_VertexID) { Point o; o.at = asfloat(from.Load4(id * 32)); o.value = asfloat(from.Load4(id * 32 + 16)); o.size = 1.0; return o; }"),
    "shown": ("frag", "float4 main(float4 value : COLOR) : SV_Target { return value; }"),
    "picked": ("frag", SHADED + "ByteAddressBuffer values : register(t3);\nfloat4 main(Shaded i) : SV_Target { return asfloat(values.Load4(uint(i.at.x) * 16)); }"),
    "textured": ("frag", "Texture2D<float4> tex : register(t1);\nSamplerState how : register(s2);\nfloat4 main(float4 value : COLOR) : SV_Target { return tex.Sample(how, value.xy); }"),
    "chained": ("frag", "Texture2D<float4> tex : register(t1);\nSamplerState how : register(s2);\nfloat4 main(float4 value : COLOR) : SV_Target { float more = 1.0 + tex.Sample(how, value.xy).x; return tex.Sample(how, value.xy * more); }"),
    "loads": ("comp", "RWByteAddressBuffer to : register(u3);\nTexture2D<float4> tex : register(t1);\n[numthreads(1, 1, 1)] void main(uint3 id : SV_DispatchThreadID) { to.Store4(id.x * 16, asuint(tex.Load(int3(id.x, 0, 0)))); }"),
    "samples": ("comp", EACH + "Texture2D<float4> tex : register(t1);\nSamplerState how : register(s2);\n" + RUN + "to.Store4(id.x * 16, asuint(tex.SampleLevel(how, at.xy, at.w))); }"),
    "samples3D": ("comp", EACH + "Texture3D<float4> tex : register(t1);\nSamplerState how : register(s2);\n" + RUN + "to.Store4(id.x * 16, asuint(tex.SampleLevel(how, at.xyz, at.w))); }"),
    "samplesCube": ("comp", EACH + "TextureCube<float4> tex : register(t1);\nSamplerState how : register(s2);\n" + RUN + "to.Store4(id.x * 16, asuint(tex.SampleLevel(how, at.xyz, at.w))); }"),
    "compares": ("comp", EACH + "Texture2D<float> tex : register(t1);\nSamplerComparisonState how : register(s2);\n" + RUN + "to.Store4(id.x * 16, asuint(float4(tex.SampleCmpLevelZero(how, at.xy, at.z), 0.0, 0.0, 0.0))); }"),
}

DEVICE_RIG = """
/// What each shader reads and writes, for devices that ask for it.
Vector<ShaderBindingInfo> bindingsOf(string name) {
	ShaderBindingInfo from = ShaderBindingInfo(0, ShaderBindingKind.StorageBuffer, readOnly = true);
	ShaderBindingInfo tex = ShaderBindingInfo(1, ShaderBindingKind.SampledTexture, readOnly = true);
	ShaderBindingInfo how = ShaderBindingInfo(2, ShaderBindingKind.Sampler, readOnly = true);
	ShaderBindingInfo to = ShaderBindingInfo(3, ShaderBindingKind.StorageBuffer);
	if (name == "plain" || name == "plainPoint") {
		return [from];
	}
	if (name == "picked") {
		return [ShaderBindingInfo(3, ShaderBindingKind.StorageBuffer, readOnly = true)];
	}
	if (name == "textured" || name == "chained") {
		return [tex, how];
	}
	if (name == "loads") {
		return [tex, to];
	}
	return name == "shown" ? [] : [from, tex, how, to];
}

/// A device of this computer with the shaders of the scenes, which `module` makes in the device's language.
class Rig {
	GPUDevice dev;

	Rig() {
		self.dev = createForBackend(GPUBackendKind.BACKEND);
	}

	ShaderModule module(string name, GPUShaderStage stage) {
		SHADER_MODULE
	}

	GPURenderPipeline pipeline(string pixel, GPUTopology topology, i32 samples = 1, ColorTargetState? target = null, DepthStencilState? depth = null) {
		return self.dev.createRenderPipeline(RenderPipelineDesc(self.module(topology == GPUTopology.PointList ? "plainPoint" : "plain", GPUShaderStage.Vertex), self.module(pixel, GPUShaderStage.Pixel), colorTargets = [target || ColorTargetState()], depthStencil = depth, topology = topology, sampleCount = samples,
			label = pixel
		));
	}

	GPUComputePipeline compute(string shader) {
		return self.dev.createComputePipeline(self.module(shader, GPUShaderStage.Compute));
	}

	void close() {
		self.dev.close();
	}
}

"""

PAST_THE_END = """
/// Writes that go partly past the end of a buffer leave all of it as it was.
void pastTheEnd(Rig rig) {
	rig.sw.registerComputeShader("late", (SoftwareComputeContext ctx) => { ctx.writeBufferF32x4(0, 52, f32x4(9.0)); });
	GPUComputePipeline pipe = rig.dev.createComputePipeline(ShaderModule.fromSoftware("late", GPUShaderStage.Compute)); try {
	GPUBuffer words = rig.dev.createBuffer(64, WORDS); try {
		GPUCommandEncoder enc = rig.dev.createCommandEncoder();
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
	GPUComputePipeline copy = rig.dev.createComputePipeline(ShaderModule.fromSoftware("texels", GPUShaderStage.Compute)); try {
	GPURenderPipeline draw = rig.dev.createRenderPipeline(RenderPipelineDesc(ShaderModule.fromSoftware("numbers", GPUShaderStage.Vertex, flatVaryingMask = 3), ShaderModule.fromSoftware("numbers", GPUShaderStage.Pixel),
		colorTargets = [ColorTargetState(GPUFormat.RGBA32Uint), ColorTargetState(GPUFormat.R32Sint)],
		vertexLayouts = [VertexBufferLayoutDesc(0, 20)], vertexAttributes = [VertexAttributeDesc(0, 0, 0, VertexFormat.Uint4), VertexAttributeDesc(1, 0, 16, VertexFormat.Int)],
		label = "numbers"
	)); try {
	GPUBuffer numbers = rig.dev.createBuffer(60, WORDS); try {
	GPUTexture wide = rig.dev.createTexture(1, 1, GPUFormat.RGBA32Uint, PLAIN | TEXTURE_USAGE_RENDER_TARGET); try {
	GPUTexture wideCopy = rig.dev.createTexture(1, 1, GPUFormat.RGBA32Uint, PLAIN); try {
	GPUTexture low = rig.dev.createTexture(1, 1, GPUFormat.R32Sint, PLAIN | TEXTURE_USAGE_RENDER_TARGET); try {
	GPUTexture lowCopy = rig.dev.createTexture(1, 1, GPUFormat.R32Sint, PLAIN); try {
		numbers.writeBytes(0, EXACT);
		Handle<GPUBuffer> from = numbers.id;
		drawOnce(rig, RenderPassDesc([cleared(wide.id), cleared(low.id)]), draw, MemoryRange.allocate<u8>(96), (GPUCommandEncoder enc) => enc.setVertexBuffer(0, from));
		GPUCommandEncoder enc = rig.dev.createCommandEncoder();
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
MemoryRange<u8> eachItem(Rig rig, string shader, GPUTexture tex, SamplerDesc how, MemoryRange<u8> input) {
	GPUComputePipeline pipe = rig.compute(shader); try {
	GPUSampler sampler = rig.dev.createSampler(how); try {
	GPUBuffer given = rig.dev.createBuffer(input.length, WORDS); try {
	GPUBuffer made = rig.dev.createBuffer(input.length, WORDS); try {
		given.writeBytes(0, input);
		GPUCommandEncoder enc = rig.dev.createCommandEncoder();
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
void upload(Rig rig, GPUTexture tex, i32 mip, i32 layer, MemoryRange<u8> texels) {
	i32 width = Math.max(1, tex.width >> mip);
	i32 height = Math.max(1, tex.height >> mip);
	GPUBuffer from = rig.dev.createBuffer(texels.length, WORDS); try {
		from.writeBytes(0, texels);
		GPUCommandEncoder enc = rig.dev.createCommandEncoder();
		enc.copyBufferToTexture(BufferRows(from.id, 0, i64(width) * bytesPerPixel(tex.format)), TextureRegion(tex.id, 0, 0, width, height, mip, layer));
		rig.dev.queue.submit(enc.finish());
	} finally { from.close(); }
}

/// How the scenes use a texture. Only whole numbers are stored by a compute shader, and colors by a draw.
u32 usageOf(GPUFormat format) {
	return isInteger(format) ? PLAIN : DRAWN | TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_SAMPLED;
}

/// Stores four floats in each texel of a row.
void put(Rig rig, GPUTexture tex, MemoryRange<u8> values) {
	if (isInteger(tex.format)) {
		eachItem(rig, "stores", tex, SamplerDesc(), values);
		return;
	}
	GPURenderPipeline pipe = rig.pipeline("picked", GPUTopology.TriangleList, 1, ColorTargetState(tex.format)); try {
	GPUBuffer colors = rig.dev.createBuffer(values.length, WORDS); try {
		colors.writeBytes(0, values);
		Handle<GPUBuffer> from = colors.id;
		drawOnce(rig, RenderPassDesc([cleared(tex.id)]), pipe, EVERYWHERE, (GPUCommandEncoder enc) => enc.bindBuffer(3, from));
	} finally { colors.close(); } } finally { pipe.close(); }
}

/// Stores four floats in each texel, and prints what the texture holds.
void stores(Rig rig, string name, GPUFormat format, MemoryRange<u8> values) {
	GPUTexture tex = rig.dev.createTexture(i32(values.length / 16), 1, format, usageOf(format)); try {
		put(rig, tex, values);
		printTexels(f"store {name}", tex);
	} finally { tex.close(); }
}

/// Loads each texel of a row, prints the floats, stores them again, and prints the texels.
void loads(Rig rig, string name, GPUFormat format, MemoryRange<u8> raw) {
	i64 texel = bytesPerPixel(format);
	i64 count = raw.length / texel;
	GPUTexture tex = rig.dev.createTexture(i32(count), 1, format, usageOf(format)); try {
		upload(rig, tex, 0, 0, raw);
		MemoryRange<u8> got = eachItem(rig, "loads", tex, SamplerDesc(), MemoryRange.allocate<u8>(count * 16));
		printWords(f"load {name}", got, 0, count * 4);
		put(rig, tex, got);
		printTexels(f"load and store {name}", tex);
	} finally { tex.close(); }
}
"""

QUIET = """
/// What a submit allocates once it ran a few times.
i64 allocatedBy(Rig rig, GPUCommandBuffer frame) {
	i64 before = 0;
	for (i32 i = 0; i < 8; i += 1) {
		before = Runtime.allocationCount();
		rig.dev.queue.submit(frame);
	}
	return Runtime.allocationCount() - before;
}

/// Prints how much more a frame with draws allocates than an empty one, whose submit reads the clock.
void quiet(Rig rig, GPUTexture mips) {
	GPURenderPipeline drawn = rig.pipeline("textured", GPUTopology.TriangleStrip, 4); try {
	GPURenderPipeline lines = rig.pipeline("shown", GPUTopology.LineStrip, 4); try {
	GPUSampler sampler = rig.dev.createSampler(); try {
	GPUBuffer vertices = rig.dev.createBuffer(96, WORDS); try {
	GPUTexture many = rig.dev.createTextureWithDesc(GPUTextureDesc(64, 64, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, sampleCount = 4)); try {
	GPUTexture one = rig.dev.createTexture(64, 64, GPUFormat.RGBA8Unorm, DRAWN); try {
		vertices.writeBytes(0, EVERYWHERE);
		GPUCommandEncoder enc = rig.dev.createCommandEncoder();
		enc.beginRenderPassWithDesc(RenderPassDesc([cleared(many.id, one.id)]));
		enc.bindBuffer(0, vertices.id);
		enc.bindTexture(1, mips.id);
		enc.bindSampler(2, sampler.id);
		enc.setRenderPipeline(drawn.id);
		enc.draw(3);
		enc.setRenderPipeline(lines.id);
		enc.draw(3, 100);
		enc.endRenderPass();
		GPUCommandBuffer frame = enc.finish();
		i64 drawn = allocatedBy(rig, frame);
		Console.print(f"allocations: {drawn - allocatedBy(rig, rig.dev.createCommandEncoder().finish())}");
	} finally { one.close(); } } finally { many.close(); } } finally { vertices.close(); } } finally { sampler.close(); }
	} finally { lines.close(); } } finally { drawn.close(); }
}


/// Varyings of whole numbers that would be interpolated, and whole numbers for a target of floats, are errors.
void refused(Rig rig) {
	rig.sw.registerVertexShader("numbered", (SoftwareVertexInput inp, SoftwareVertexOutput out) => {
		out.position = inp.readBufferF32x4(0, i64(inp.vertexId) * 32);
		out.setVaryingU32(0, u32x4(7, 0, 0, 0));
	});
	rig.sw.registerPixelShader("numbered", (SoftwareFragmentInput inp) => { inp.emitU32(u32x4(7, 0, 0, 0)); });
	GPUTexture tex = rig.dev.createTexture(1, 1, GPUFormat.RGBA8Unorm, DRAWN); try {
		for pixel in ["shown", "numbered"] {
			GPURenderPipeline pipe = rig.dev.createRenderPipeline(RenderPipelineDesc(ShaderModule.fromSoftware(pixel == "shown" ? "numbered" : "plain", GPUShaderStage.Vertex), ShaderModule.fromSoftware(pixel, GPUShaderStage.Pixel),
				label = pixel
			)); try {
				drawOnce(rig, RenderPassDesc([cleared(tex.id)]), pipe, EVERYWHERE);
				Console.print("refused: no error");
			} catch (Error e) {
				Console.print(f"refused: {e.message()}");
			} finally { pipe.close(); }
		}
	} finally { tex.close(); }
}
"""

SAMPLING = """
/// Samples a texture at each of some coordinates, four words each, and prints what the shader gave.
void sampled(Rig rig, string name, string shader, SamplerDesc how, GPUTexture tex, MemoryRange<u8> at) {
	printWords(name, eachItem(rig, shader, tex, how, at), 0, at.length / 4);
}

/// The same for a texture of one level with several slices or faces, whose texels are `texels`, 4 bytes each.
void sampledSlices(Rig rig, string name, string shader, SamplerDesc how, GPUTextureDesc desc, MemoryRange<u8> texels, MemoryRange<u8> at) {
	GPUTexture tex = rig.dev.createTextureWithDesc(desc); try {
		MemoryRange<u8> slice = MemoryRange.allocate<u8>(i64(tex.width) * i64(tex.height) * 4);
		for (i32 n = 0; i64(n) * slice.length < texels.length; n += 1) {
			slice.copyRange(0, texels, i64(n) * slice.length, slice.length);
			upload(rig, tex, 0, n, slice);
		}
		sampled(rig, name, shader, how, tex, at);
	} finally { tex.close(); }
}

/// Fills the smaller levels of a texture, and prints them.
void mipmaps(Rig rig, string name, GPUTexture tex, MemoryRange<u8> texels) {
	upload(rig, tex, 0, 0, texels);
	GPUCommandEncoder enc = rig.dev.createCommandEncoder();
	enc.generateMipmaps(tex.id);
	rig.dev.queue.submit(enc.finish());
	for (i32 mip = 1; mip < tex.mipLevels; mip += 1) {
		printTexels(name, tex, mip);
	}
}
"""

DRAWING = """
/// Draws a triangle into a depth texture and prints it, and, with a sampler, what it gives for some coordinates.
void depths(Rig rig, string name, DepthStencilState state, f32 near, f32 far, MemoryRange<u8> vertices, SamplerDesc? how = null, MemoryRange<u8>? at = null) {
	GPURenderPipeline pipe = rig.pipeline("shown", GPUTopology.TriangleList, 1, ColorTargetState(), state); try {
	GPUTexture color = rig.dev.createTexture(4, 4, GPUFormat.RGBA8Unorm, DRAWN); try {
	GPUTexture depth = rig.dev.createTexture(4, 4, state.format, DRAWN | TEXTURE_USAGE_SAMPLED); try {
		drawOnce(rig, RenderPassDesc([cleared(color.id)], DepthStencilAttachmentDesc(depth.id)), pipe, vertices, (GPUCommandEncoder enc) => enc.setViewport(Rect(0.0, 0.0, 4.0, 4.0), near, far));
		printTexels(name, depth);
		if (how != null && at != null) {
			sampled(rig, f"{name}, compared", "compares", how, depth, at);
		}
	} finally { depth.close(); } } finally { color.close(); } } finally { pipe.close(); }
}

/// Draws triangles, each through a viewport and a scissor of its own, and prints the covered pixels of each row as
/// bits. A case is 32 words: the viewport, the scissor, and three vertices.
void views(Rig rig, MemoryRange<u8> cases) {
	GPURenderPipeline pipe = rig.pipeline("shown", GPUTopology.TriangleList); try {
	GPUTexture tex = rig.dev.createTexture(16, 16, GPUFormat.RGBA8Unorm, DRAWN); try {
		MemoryRange<u8> vertices = MemoryRange.allocate<u8>(96);
		for (i64 at = 0; at < cases.length; at += 128) {
			i64 here = at;
			vertices.copyRange(0, cases, here + 32, 96);
			drawOnce(rig, RenderPassDesc([cleared(tex.id)]), pipe, vertices, (GPUCommandEncoder enc) => {
				enc.setViewport(Rect(f64(Bytes.readF32LE(cases, here)), f64(Bytes.readF32LE(cases, here + 4)), f64(Bytes.readF32LE(cases, here + 8)), f64(Bytes.readF32LE(cases, here + 12))));
				enc.setScissor(Rect(f64(Bytes.readI32LE(cases, here + 16)), f64(Bytes.readI32LE(cases, here + 20)), f64(Bytes.readI32LE(cases, here + 24)), f64(Bytes.readI32LE(cases, here + 28))));
			});
			MemoryRange<u8> got = tex.readMipBytes();
			StringBuilder rows = StringBuilder();
			for (i64 y = 0; y < 16; y += 1) {
				u32 row = 0;
				for (i64 x = 0; x < 16; x += 1) {
					row |= got[y * tex.mipRowPitch(0) + x * 4] != 0 ? u32(1) << u32(x) : 0;
				}
				rows.append(f"{row} ");
			}
			Console.print(f"view: {rows.toString().trim()}");
		}
	} finally { tex.close(); } } finally { pipe.close(); }
}

/// Adds 1/255 to each of 64 x 64 pixels three times, with a small triangle for each: more vertices than the software
/// device keeps at once.
/// Draws large triangles over each other, whole and then in bands of 8 rows. Prints how many bytes differ, and how many
/// were drawn.
void inBands(Rig rig, MemoryRange<u8> vertices) {
	ColorTargetState state = ColorTargetState(blendEnabled = true);
	GPURenderPipeline pipe = rig.pipeline("shown", GPUTopology.TriangleList, 1, state); try {
	GPUTexture whole = rig.dev.createTexture(1024, 512, GPUFormat.RGBA8Unorm, DRAWN); try {
	GPUTexture parts = rig.dev.createTexture(1024, 512, GPUFormat.RGBA8Unorm, DRAWN); try {
		drawOnce(rig, RenderPassDesc([cleared(whole.id)]), pipe, vertices);
		drawOnce(rig, RenderPassDesc([cleared(parts.id)]), pipe, vertices, (GPUCommandEncoder enc) => {
			for (i32 y = 0; y < 504; y += 8) {
				enc.setScissor(Rect(0.0, f64(y), 1024.0, 8.0));
				enc.draw(i32(vertices.length / 32));
			}
			enc.setScissor(Rect(0.0, 504.0, 1024.0, 8.0));
		});
		MemoryRange<u8> a = whole.readMipBytes();
		MemoryRange<u8> b = parts.readMipBytes();
		i64 differ = 0;
		i64 drawn = 0;
		for (i64 at = 0; at < a.length; at += 1) {
			differ += a[at] != b[at] ? 1 : 0;
			drawn += a[at] != 0 ? 1 : 0;
		}
		Console.print(f"bands: {differ} {drawn}");
	} finally { parts.close(); } } finally { whole.close(); } } finally { pipe.close(); }
}
void manyTriangles(Rig rig) {
	MemoryRange<u8> vertices = MemoryRange.allocate<u8>(3 * 4096 * 96);
	for (i64 n = 0; n < 3 * 4096 * 3; n += 1) {
		i64 pixel = n / 3 & 4095;
		f32 x = f32(pixel & 63) + (n % 3 == 1 ? 1.0 : 0.25);
		f32 y = f32(pixel >> 6) + (n % 3 == 2 ? 1.0 : 0.25);
		Bytes.writeF32LE(vertices, n * 32, x / 32.0 - 1.0);
		Bytes.writeF32LE(vertices, n * 32 + 4, 1.0 - y / 32.0);
		Bytes.writeF32LE(vertices, n * 32 + 12, 1.0);
		Bytes.writeF32LE(vertices, n * 32 + 16, 1.0 / 255.0);
	}
	shapes(rig, "many", GPUTopology.TriangleList, 3 * 4096 * 3, vertices, 64, 1, ColorTargetState(blendEnabled = true, srcColorBlend = GPUBlendFactor.One, dstColorBlend = GPUBlendFactor.One));
}

"""

SIZE = 16
CELL = 256
# The largest side of a texture. A viewport starts within 2 times that, and its sides are at most that long.
LARGEST = 16384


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


def shapes_at(corners: int, count: int, seed: int) -> list[tuple[int, ...]]:
    """`count` shapes of `corners` points in 1/256 pixel: some anywhere, some on pixels' centers and corners."""
    rng = random.Random(seed)
    made = []
    for n in range(count):
        step = (1, 128, 64, 256)[n % 4]
        made.append(tuple(rng.randrange(-2 * CELL, (SIZE + 2) * CELL) // step * step for _ in range(corners * 2)))
    return made


# The formats that the scenes store colors in. Those of whole numbers have a compute shader only for the software device.
STORED = (
    "R8Unorm", "RG8Unorm", "RGBA8Unorm", "BGRA8Unorm", "RGBA8UnormSRGB", "BGRA8UnormSRGB", "R16Unorm", "RGBA16Unorm", "RGB10A2Unorm", "RG16Float",
    "RGBA32Float", "R16Uint", "RG32Uint", "R32Sint",
)  # fmt: skip
VALUES = [f32(v) for v in (0.0, 1.0, 0.5, -1.0, 2.0, 1 / 3, 0.9999, 0.18, 0.04, 0.0031308, 0.002, 1e-8, 0.73, 2.5, 100.7, -3.9, 65504.0, 65519.0, 65520.0, 65535.4, 65536.0, 3e9, 5e9, -5e9, 0.4995117, 127.5 / 255, 0.2, 0.6)]
SPECIAL = [math.nan, math.inf, -math.inf, 0.25]
# 0xFEDCBA98 and the three numbers above it, and one of the lowest signed numbers, for each of three vertices.
EXACT = [*range(0xFEDCBA98, 0xFEDCBA9C), 2**31 + 1] * 3

# The texels that the loads read: every code of 8 bits, and random ones of the others.
RAW = {
    "R8Unorm": bytes(range(256)),
    "RGBA8UnormSRGB": bytes(range(256)) + bytes(reversed(range(256))),
    "RGB10A2Unorm": random.Random(3).randbytes(1024),
    "RGBA16Unorm": random.Random(3).randbytes(1024),
    "RG16Float": b"".join(packed("<e", f32(math.ldexp(rng.uniform(-1, 1), rng.randrange(-26, 17)))) for rng in [random.Random(3)] for _ in range(512)),
}

BLEND_FACTORS = (
    "Zero", "One", "SrcColor", "OneMinusSrcColor", "SrcAlpha", "OneMinusSrcAlpha", "DstColor", "OneMinusDstColor", "DstAlpha", "OneMinusDstAlpha",
    "SrcAlphaSaturated", "ConstantColor", "OneMinusConstantColor",
)  # fmt: skip
BLEND_OPS = ("Add", "Subtract", "ReverseSubtract", "Min", "Max")


def blend_cases() -> list[tuple]:
    """Random states and colors, some of them outside of what the format holds."""
    rng = random.Random(4)
    cases = []
    for n in range(60):
        form = ("RGBA8Unorm", "RGBA32Float", "RGBA8UnormSRGB", "RGB10A2Unorm")[n % 4]
        pick = [rng.choice(BLEND_FACTORS) for _ in range(4)]
        ops = [rng.choice(BLEND_OPS) for _ in range(2)]
        source, constant = ([f32(rng.uniform(-0.5, 1.5)) for _ in range(4)] for _ in range(2))
        target = [f32(rng.randrange(256) / 255) for _ in range(4)]
        cases.append((form, pick, ops, rng.choice((15, 15, 15, 5, 8)), source, target, constant))
    return cases


BLENDS = blend_cases()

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


# Large triangles over each other, which let some of what is below them through.
LAYERS = [
    w
    for rng in [random.Random(12)]
    for _ in range(36)
    for w in vertex(*(Fraction(rng.randrange(-4096, 8192), 256) for _ in "xy"), 0.5, 1.0, (rng.random(), rng.random(), rng.random(), rng.uniform(0.2, 0.8)))
]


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


# Corner coordinates of a picture 16 pixels wide whose u and v grow by these many texels of 64 for each pixel.
STEPS = [(1.0, 1.0), (2.0, 2.0), (4.0, 1.0), (0.5, 0.25), (3.0, 1.0), (1.0, 5.5), (40.0, 90.0)]


def spread(right: float, down: float) -> list[int]:
    """A triangle over the whole picture whose varying is (u, v, 0, 1)."""
    return [w for x, y in ((0, 0), (32, 0), (0, 32)) for w in vertex(Fraction(x), Fraction(y), 0.5, 1.0, (x * right / 64, y * down / 64, 0.0, 1.0))]


MIPS = {"RGBA8Unorm": (12, 6), "RGBA8UnormSRGB": (4, 4), "R32Float": (5, 3)}
MIP_TEXELS = {name: random.Random(10).randbytes(w * h * 4) if name != "R32Float" else struct.pack(f"<{w * h}f", *texel_values(w * h, 11)) for name, (w, h) in MIPS.items()}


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


def volume_places() -> list[tuple[float, float, float, float]]:
    """Coordinates (u, v, w, level) in a 3D texture, inside and around it."""
    rng = random.Random(13)
    return [(f32(rng.uniform(-1.5, 2.5)), f32(rng.uniform(-1.5, 2.5)), f32(rng.uniform(-1.5, 2.5)), 0.0) for _ in range(80)]


def directions() -> list[tuple[float, float, float, float]]:
    """Directions (x, y, z, level) into a cube: any, near its edges, near its corners, and exactly between faces."""
    rng = random.Random(14)
    made = [tuple(f32(rng.uniform(-1, 1)) for _ in range(3)) for _ in range(80)]
    for near in (2, 3):
        for _ in range(60):
            at = [rng.choice((-1, 1)) * rng.uniform(0.9, 1) if n < near else rng.uniform(-1, 1) for n in range(3)]
            rng.shuffle(at)
            length = rng.uniform(0.1, 10)
            made.append(tuple(f32(c * length) for c in at))
    made += [(x, y, z) for x in (-1.0, 0.0, 1.0) for y in (-1.0, 0.0, 1.0) for z in (-1.0, 0.0, 1.0) if (x, y, z) != (0.0, 0.0, 0.0)]
    return [(*at, 0.0) for at in made]


VOLUME = (3, 2, 4)
VOLUME_TEXELS = texel_values(24, 15)
VOLUME_PLACES = volume_places()
CUBE = 4
CUBE_TEXELS = texel_values(6 * CUBE * CUBE, 16)
DIRECTIONS = directions()
# Where the depths of SLOPE are compared with others: (u, v, depth, unused).
COMPARED = [(f32(rng.uniform(-0.2, 1.2)), f32(rng.uniform(-0.2, 1.2)), f32(rng.uniform(0.2, 0.8)), 0.0) for rng in [random.Random(17)] for _ in range(80)]


def view_cases(count: int, seed: int) -> list[tuple[tuple[float, ...], tuple[int, ...], list[tuple[float, float, float]]]]:
    """Viewports up to the limits, scissors, and triangles (x, y, w) whose corners are near the target, elsewhere in the
    viewport, or far outside of it."""
    rng = random.Random(seed)
    cases = []
    for n in range(count):
        view = []
        for _ in range(2):
            size = rng.choice((LARGEST, rng.uniform(1, LARGEST), rng.randrange(1, 64)))
            on_target = rng.choice((rng.uniform(-size, 16), -size + rng.randrange(1, 16)))
            start = on_target if rng.random() < 0.9 else rng.uniform(-2 * LARGEST, 2 * LARGEST - 1 - size)
            view.append((f32(max(-2 * LARGEST, min(2 * LARGEST - 1 - size, start))), f32(size)))
        (x, width), (y, height) = view
        left, top = rng.randrange(8) if n % 3 == 0 else 0, rng.randrange(8) if n % 3 == 0 else 0
        scissor = (left, top, rng.randrange(1, 17 - left) if n % 3 == 0 else 16, rng.randrange(1, 17 - top) if n % 3 == 0 else 16)
        corners = []
        for _ in range(3):
            reach = rng.choice(("target", "target", "target", "view", "beyond"))
            w = rng.choice((1.0, 0.5, 4.0, f32(rng.uniform(0.01, 100))))
            across, down = (
                (((rng.uniform(-8, 24) - start) / size * 2 - 1) if reach == "target" else rng.uniform(-1, 1) * (1 if reach == "view" else 40)) * flip
                for start, size, flip in ((x, width, 1), (y, height, -1))
            )
            corners.append((f32(across * w), f32(down * w), w))
        cases.append(((x, y, width, height), scissor, corners))
    return cases


# The largest viewport over the target, from its first pixel to its last one, and at the lowest and the highest start that
# WebGPU allows, where it shows nothing. The two triangles share the diagonal, which goes through centers of pixels.
ENDS = [(float(at), float(at), float(LARGEST), float(LARGEST)) for at in (0, -LARGEST // 2, 8 - LARGEST, 16 - LARGEST, -2 * LARGEST, LARGEST - 1)]
HALVES = [[(-1.0, -1.0, 1.0), (1.0, -1.0, 1.0), (-1.0, 1.0, 1.0)], [(1.0, 1.0, 1.0), (-1.0, 1.0, 1.0), (1.0, -1.0, 1.0)]]


def visible_halves(view: tuple[float, ...]) -> list[list[tuple[float, float, float]]]:
    """The same two triangles trimmed to the target before drawing, through the same viewport.

    Each square starts at the same x and y. Its visible part is also a square, and both ends of its diagonal have
    exact clip coordinates because the side is a power of two.
    """
    left, _, side, _ = view
    first, last = max(0, left), min(SIZE, left + side)
    if first >= last:
        return []
    a, b = (2 * (edge - left) / side - 1 for edge in (first, last))
    return [[(a, -b, 1.0), (b, -b, 1.0), (a, -a, 1.0)], [(b, -a, 1.0), (a, -a, 1.0), (b, -b, 1.0)]]


VIEWS = view_cases(400, 18)
VIEW_PAIRS = {}
for view in ENDS:
    start = len(VIEWS)
    VIEWS.extend((view, (0, 0, SIZE, SIZE), corners) for corners in HALVES + visible_halves(view))
    VIEW_PAIRS[view] = slice(start, len(VIEWS))


# Positions (x, y, z, w) with a number that isn't finite, or so large that only an f64 holds what the viewport makes of it.
ODD = [math.inf, -math.inf, math.nan]
WILD = [[(odd if k == n else c) for k, c in enumerate((-1.0, -1.0, 0.5, 1.0))] for odd in ODD for n in range(4)]
HUGE = [(3e38, 3e38, 0.5, 1.0), (-3e38, 1.0, 5e-21, 1e-20), (0.0, 3e38, 0.5, 3e38), (1.0, 1.0, 5e-26, 1e-25)]


def view_words() -> list[int]:
    """The cases of `views`: those of VIEWS, and triangles with one corner of WILD or HUGE in the largest viewport."""
    made = []
    for view, scissor, corners in VIEWS:
        made += [bits(v) for v in view] + list(scissor) + [bits(v) for x, y, w in corners for v in (x, y, 0.5 * w, w, 1.0, 1.0, 1.0, 1.0)]
    for corner in WILD + HUGE:
        corners = [corner, (3.0, -1.0, 0.5, 1.0), (-1.0, 3.0, 0.5, 1.0)]
        made += [bits(v) for v in (-LARGEST / 2, -LARGEST / 2, LARGEST, LARGEST)] + [0, 0, 16, 16] + [bits(v) for at in corners for v in (*at, 1.0, 1.0, 1.0, 1.0)]
    return made


def text(values: list[int]) -> str:
    """Whole numbers as an argument: as texts, since a list this long is too deep for the compiler, and with 300 in each,
    since a C compiler takes texts of up to 4095 characters."""
    return "words([" + ", ".join('"' + " ".join(map(str, values[n : n + 300])) + '"' for n in range(0, len(values), 300)) + "])"


def numbers_text(values) -> str:
    """Floats, given alone or in groups, as an argument."""
    return text([bits(v) for each in values for v in (each if isinstance(each, tuple) else (each,))])


def listed(shapes: list[tuple[int, ...]]) -> str:
    """White vertices at the corners of some shapes, which are in 1/256 pixel."""
    return text([w for shape in shapes for x, y in zip(shape[::2], shape[1::2]) for w in vertex(Fraction(x, CELL), Fraction(y, CELL), 0.5, 1.0, (1.0,) * 4)])


def everywhere(color: tuple[float, ...]) -> list[int]:
    """A triangle over the whole target, of any size."""
    return [w for x, y in ((0, 0), (2, 0), (0, 2)) for w in vertex(Fraction(x), Fraction(y), 0.5, 1.0, tuple(color), 1)]


def floats_text(values: list[float]) -> str:
    return "[" + ", ".join(repr(float(v)) for v in values) + "]"


def sampler(mode: str, smaller: str, larger: str = "", mip: str = "", compare: str = "null") -> str:
    """A sampler with an address mode, the filters for textures that get smaller and larger, and that between levels."""
    filters = ", ".join(f"GPUFilterMode.{name}" for name in (smaller, larger or smaller, mip or smaller))
    modes = ", ".join([f"GPUAddressMode.{mode}"] * 3)
    return f"SamplerDesc({filters}, {modes}, compareOp = {compare}, lodMaxClamp = 1000.0, borderColor = GPUBorderColor.OpaqueWhite)"


def scene_calls(software: bool) -> list[str]:
    """The calls of the scenes with their cases. Some scenes are about shaders that only the software device has."""
    calls = ["pastTheEnd(rig);", "integers(rig);", "refused(rig);"] if software else []
    stored = [v for n in range(len(VALUES)) for v in (VALUES + VALUES)[n : n + 4]]
    for name in STORED if software else [name for name in STORED if not name.endswith("int")]:
        special = [] if "Float" in name else SPECIAL + SPECIAL[1:] + SPECIAL[:1]
        calls.append(f'stores(rig, "{name}", GPUFormat.{name}, {numbers_text(stored + special)});')
    for name, raw in RAW.items():
        calls.append(f'loads(rig, "{name}", GPUFormat.{name}, {text(list(struct.unpack(f"<{len(raw) // 4}I", raw)))});')
    for form, pick, ops, mask, source, target, constant in BLENDS:
        a, b, c, d = (f"GPUBlendFactor.{name}" for name in pick)
        state = f"ColorTargetState(GPUFormat.{form}, blendEnabled = true, srcColorBlend = {a}, dstColorBlend = {b}, colorBlendOp = GPUBlendOp.{ops[0]}, srcAlphaBlend = {c}, dstAlphaBlend = {d}, alphaBlendOp = GPUBlendOp.{ops[1]}, writeMask = {mask})"
        with_constant = f"(GPUCommandEncoder enc) => enc.setBlendColor(f32x4({floats_text(constant)[1:-1]}))"
        calls.append(f'shapes(rig, "blend {form}", GPUTopology.TriangleList, 3, {text(everywhere(source))}, 1, 1, {state}, "shown", {floats_text(target)}, {with_constant});')
    calls.append("GPUTexture tex = rig.dev.createTexture(5, 3, GPUFormat.R32Float, PLAIN, 2); try {")
    for mip, texels in enumerate(LEVEL_TEXELS):
        calls.append(f"upload(rig, tex, {mip}, 0, {numbers_text(texels)});")
    for mode in MODES:
        for how in ("Nearest", "Linear"):
            calls.append(f'sampled(rig, "sample {mode} {how}", "samples", {sampler(mode, how)}, tex, {numbers_text(COORDINATES)});')
    calls.append(f'sampled(rig, "sample by level", "samples", {sampler("Repeat", "Linear", "Nearest", "Nearest")}, tex, {numbers_text(COORDINATES)});')
    calls.append("} finally { tex.close(); }")
    wide, high, deep = VOLUME
    volume = f"GPUTextureDesc({wide}, {high}, GPUFormat.R32Float, TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_SAMPLED, GPUTextureDimension.D3, depthOrArrayLayers = {deep})"
    cube = f"GPUTextureDesc({CUBE}, {CUBE}, GPUFormat.R32Float, TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_SAMPLED, GPUTextureDimension.Cube, depthOrArrayLayers = 6)"
    for how in ("Nearest", "Linear"):
        for mode in ("Repeat", "ClampToBorder"):
            calls.append(f'sampledSlices(rig, "volume {mode} {how}", "samples3D", {sampler(mode, how)}, {volume}, {numbers_text(VOLUME_TEXELS)}, {numbers_text(VOLUME_PLACES)});')
        calls.append(f'sampledSlices(rig, "cube {how}", "samplesCube", {sampler("ClampToEdge", how)}, {cube}, {numbers_text(CUBE_TEXELS)}, {numbers_text(DIRECTIONS)});')
    calls.append("GPUTexture mips = rig.dev.createTexture(64, 64, GPUFormat.R32Float, PLAIN, 7); try {")
    calls.append("for (i32 mip = 0; mip < 7; mip += 1) { MemoryRange<u8> same = MemoryRange.allocate<u8>(i64((64 >> mip) * (64 >> mip)) * 4); for (i64 at = 0; at < same.length; at += 4) { Bytes.writeF32LE(same, at, f32(mip)); } upload(rig, mips, mip, 0, same); }")
    calls.append("GPUSampler sampler = rig.dev.createSampler(); try { Handle<GPUTexture> from = mips.id; Handle<GPUSampler> how = sampler.id;")
    bound = "(GPUCommandEncoder enc) => { enc.bindTexture(1, from); enc.bindSampler(2, how); }"
    for name, right, down in [("textured", *step) for step in STEPS] + [("chained", 2.0, 2.0)]:
        calls.append(f'shapes(rig, "levels {name}", GPUTopology.TriangleList, 3, {text(spread(right, down))}, 16, 1, ColorTargetState(GPUFormat.RGBA32Float), "{name}", null, {bound});')
    calls.append("} finally { sampler.close(); }")
    calls += ["quiet(rig, mips);"] if software else []
    calls.append("} finally { mips.close(); }")
    for name, (w, h) in MIPS.items():
        raw = text(list(struct.unpack(f"<{w * h}I", MIP_TEXELS[name])))
        calls.append(f"GPUTexture {name} = rig.dev.createTexture({w}, {h}, GPUFormat.{name}, DRAWN | TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_SAMPLED, {max(w, h).bit_length()}); try {{")
        calls.append(f'mipmaps(rig, "mips {name}", {name}, {raw});')
        calls.append(f"}} finally {{ {name}.close(); }}")
    slanted = [w for corners in PERSPECTIVE for x, y, w, value in corners for w in vertex(Fraction(x, 256), Fraction(y, 256), 0.5, w, (value, 1.0, 0.0, 0.0))]
    calls.append(f'shapes(rig, "perspective", GPUTopology.TriangleList, 3, {text(slanted)}, {SIZE}, 1, ColorTargetState(GPUFormat.RGBA32Float));')
    net = ground()
    calls.append(f'shapes(rig, "ground", GPUTopology.TriangleList, {len(net) // 8}, {text(net)}, 64, 1, ColorTargetState(blendEnabled = true, srcColorBlend = GPUBlendFactor.One, dstColorBlend = GPUBlendFactor.One));')
    calls += ["manyTriangles(rig);", f"inBands(rig, {text(LAYERS)});"]
    calls.append(f"views(rig, {text(view_words())});")
    for form, bias, near, far, shape in DEPTHS:
        state = f"DepthStencilState(GPUFormat.{form}, GPUCompareOp.Always, depthWrite = true, depthBias = DepthBias({bias[0]!r}, slopeScale = {bias[1]!r}, clamp = {bias[2]!r}))"
        calls.append(f'depths(rig, "depth {form}", {state}, {near}, {far}, {text(screen_triangle(shape))});')
    state = "DepthStencilState(GPUFormat.D32Float, GPUCompareOp.Always, depthWrite = true)"
    for how in ("Nearest", "Linear"):
        compares = sampler("ClampToEdge", how, compare="GPUCompareOp.LessEqual")
        calls.append(f'depths(rig, "slope {how}", {state}, 0.0, 1.0, {text(screen_triangle(SLOPE))}, {compares}, {numbers_text(COMPARED)});')
    calls.append(f'shapes(rig, "triangles", GPUTopology.TriangleList, 3, {listed(TRIANGLES)}, {SIZE}, 1);')
    calls += [f'shapes(rig, "triangles, {n} samples", GPUTopology.TriangleList, 3, {listed(TRIANGLES[:20])}, {SIZE}, {n});' for n in (2, 4, 8)]
    calls.append(f'shapes(rig, "triangles, sRGB", GPUTopology.TriangleList, 3, {listed(TRIANGLES[:20])}, {SIZE}, 4, ColorTargetState(GPUFormat.RGBA8UnormSRGB));')
    calls.append(f'shapes(rig, "points", GPUTopology.PointList, 1, {listed(POINTS)}, {SIZE}, 1);')
    calls.append(f'shapes(rig, "lines", GPUTopology.LineList, 2, {listed(LINES)}, {SIZE}, 1);')
    return calls


def screen_triangle(shape: tuple[tuple[int, int, float], ...]) -> list[int]:
    """The vertices of a triangle in a target of 4 x 4 pixels."""
    return [w for x, y, z in shape for w in vertex(Fraction(x), Fraction(y), z, 1.0, (1.0,) * 4, 4)]


def guarded(call: str) -> str:
    """A scene that a device can refuse without ending the others."""
    whole = call.startswith(("stores(", "loads(", "shapes(", "sampled(", "sampledSlices(", "mipmaps(", "manyTriangles(", "inBands(", "views(", "depths("))
    return f'try {{ {call} }} catch (Error e) {{ Console.print(f"refused: {{e.message()}}"); }}' if whole else call


def program(kind: str) -> str:
    """The program that draws the scenes on `Software`, `Metal` or `Vulkan`. The Vulkan one reads `<shader>.spv` files of
    HLSL from the folder that SCENES_SPIRV names."""
    software = kind == "Software"
    calls = scene_calls(software)
    if software:
        source = PRELUDE + SOFTWARE_RIG + PAST_THE_END + INTEGERS.replace("EXACT", text(EXACT)) + QUIET
    else:
        module = {
            "Metal": f"return ShaderModule(ShaderFormat.MSL, ShaderReflection(name, stage, bindings = bindingsOf(name)), {json.dumps(MSL)});",
            "Vulkan": 'string folder = Env.get("SCENES_SPIRV") || "";\n\t\treturn ShaderModule.fromSPIRV("main", stage, File.readBytes(f"{folder}/{name}.spv"), 1, 1, 1);',
        }[kind]
        source = "import Library.GPU.NativeDevice;\nimport Library.System.Env;\nimport Library.System.File;\n" + PRELUDE + DEVICE_RIG.replace("SHADER_MODULE", module).replace("BACKEND", kind)
        calls = [guarded(call) for call in calls]
    source = (source + COLORS + SAMPLING + DRAWING).replace("EVERYWHERE", text(everywhere((0.25, 0.5, 0.75, 1.0))))
    return source + "\nvoid main() {\n\tRig rig = Rig(); try {\n\t\t" + "\n\t\t".join(calls) + "\n\t} finally { rig.close(); }\n}\n"
