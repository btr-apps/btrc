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
from unittest import mock

from test_stdlib_gpu_faults import find_lavapipe
from test_stdlib_gpu_vk_d3d12 import HLSL_KERNEL_SRC, build_d3d12_program, find_wine, find_zig_bin, run_windows_program
from test_stdlib_gpu_xplat import LANGUAGE, build, cross_target_sdkroot, find_vulkan_loader, make_gpu_app, run_gpu_app

RULES_SRC = """import Library.Core.Bytes.CodecOps;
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

const i32 N = 8;
const u32 DRAWN = TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC;
const u32 COPIED = BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST;

/// The shaders of one device.
class Kernels {
	/// Attributes: 0 = corner, 1 = column, 2 = shade.
	ShaderModule pulled;
	/// No buffers: a column of width 1 for each instance, and the vertex number / 16 as shade.
	ShaderModule numbered;
	ShaderModule shaded;
	/// Copies the words of buffer 0 to buffer 1.
	ShaderModule copy;
	/// Writes texture 0 from texture 1.
	ShaderModule paint;
	/// A copy with 65536 x 4 invocations in a workgroup.
	ShaderModule wide;

	Kernels(ShaderModule pulled, ShaderModule numbered, ShaderModule shaded, ShaderModule copy, ShaderModule paint, ShaderModule wide) {
		self.pulled = pulled;
		self.numbered = numbered;
		self.shaded = shaded;
		self.copy = copy;
		self.paint = paint;
		self.wide = wide;
	}
}

const i32 WIDE_X = 256;
const i32 WIDE_Y = 256;
const i32 WIDE_Z = 64;

Vector<ShaderBindingInfo> copyBindings() {
	return [ShaderBindingInfo(0, ShaderBindingKind.StorageBuffer, "", true), ShaderBindingInfo(1, ShaderBindingKind.StorageBuffer)];
}

Vector<ShaderBindingInfo> paintBindings() {
	return [ShaderBindingInfo(0, ShaderBindingKind.StorageTexture), ShaderBindingInfo(1, ShaderBindingKind.SampledTexture, "", true)];
}

/// Prints the class of the error that `run` throws.
void wrong(string name, Function<void()> run) {
	try {
		run();
		Console.print(f"{name}: no error");
	} catch (IndexError e) {
		Console.print(f"{name}: IndexError");
	} catch (InvalidArgumentError e) {
		Console.print(f"{name}: InvalidArgumentError");
	} catch (StateError e) {
		Console.print(f"{name}: StateError");
	} catch (Error e) {
		Console.print(f"{name}: {e.message()}");
	}
}

MemoryRange<u8> floats(Vector<f32> values) {
	MemoryRange<u8> bytes = MemoryRange.allocate<u8>(values.length * 4);
	for (i64 i = 0; i < values.length; i += 1) {
		CodecOps.writeF32LE(bytes, i * 4, values[i]);
	}
	return bytes;
}

/// The N x N pixels of `tex`, as one hexadecimal digit for `channel` of each.
string picture(GpuTexture tex, i64 channel = 0) {
	MemoryRange<u8> raw = tex.readMipBytes(0, 0);
	i64 pitch = tex.mipRowPitch(0);
	string digits = "0123456789abcdef";
	StringBuilder out = StringBuilder();
	for (i64 y = 0; y < i64(N); y += 1) {
		if (y > 0) {
			out.append("/");
		}
		for (i64 x = 0; x < i64(N); x += 1) {
			i64 digit = i64(raw[y * pitch + x * 4 + channel]) * 15 / 255;
			out.append(digits.slice(digit, digit + 1));
		}
	}
	return out.toString();
}

VertexAttributeDesc attribute(i32 at, VertexFormat format) {
	return VertexAttributeDesc(at, at, 0, format);
}

GpuRenderPipeline pulledPipeline(GpuDevice dev, Kernels k, GpuTopology topology, i32 rate, ColorTargetState? target = null, DepthStencilState? depth = null) {
	return dev.createRenderPipelineFromDesc(RenderPipelineDesc.create(
		"pulled", k.pulled, k.shaded,
		[VertexBufferLayoutDesc(0, 8), VertexBufferLayoutDesc(1, 4, VertexStepMode.PerInstance), VertexBufferLayoutDesc(2, 4, VertexStepMode.PerInstance, rate)],
		[attribute(0, VertexFormat.Float2), attribute(1, VertexFormat.Float), attribute(2, VertexFormat.Float)],
		[target || ColorTargetState(GpuFormat.RGBA8Unorm)], depth, topology
	));
}

/// Two triangles over one column, x from 0 to 1.
Vector<f32> columnCorners() {
	return [0.0, -1.0, 1.0, -1.0, 0.0, 1.0, 0.0, 1.0, 1.0, -1.0, 1.0, 1.0];
}

/// What the scenes draw into, and a pass over it.
class Canvas {
	GpuDevice dev;
	GpuTexture color;
	GpuBuffer corners;
	GpuBuffer columns;
	GpuBuffer shades;

	Canvas(GpuDevice dev) {
		self.dev = dev;
		self.color = dev.createTexture(N, N, GpuFormat.RGBA8Unorm, DRAWN);
		self.corners = dev.createBuffer(256, BUFFER_USAGE_VERTEX | BUFFER_USAGE_COPY_DST);
		self.columns = dev.createBuffer(256, BUFFER_USAGE_VERTEX | BUFFER_USAGE_COPY_DST);
		self.shades = dev.createBuffer(256, BUFFER_USAGE_VERTEX | BUFFER_USAGE_COPY_DST);
		self.corners.writeBytes(0, floats(columnCorners()));
		self.columns.writeBytes(0, floats([0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0]));
		self.shades.writeBytes(0, floats([0.2, 0.4, 0.6, 0.8, 1.0, 1.0, 1.0, 1.0]));
	}

	GpuCommandEncoder begin() {
		GpuCommandEncoder enc = self.dev.createCommandEncoder();
		enc.beginRenderPass(self.color.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.0, 0.0, 0.0, 1.0);
		return enc;
	}

	void bind(GpuCommandEncoder enc) {
		enc.setVertexBuffer(0, self.corners.id);
		enc.setVertexBuffer(1, self.columns.id);
		enc.setVertexBuffer(2, self.shades.id);
	}

	void end(GpuCommandEncoder enc) {
		enc.endRenderPass();
		self.dev.queue.submit(enc.finish());
	}

	void close() {
		self.shades.close();
		self.columns.close();
		self.corners.close();
		self.color.close();
	}
}

/// Eight columns, each three with one shade.
void stepRate(Canvas c, Kernels k) {
	GpuRenderPipeline pipe = pulledPipeline(c.dev, k, GpuTopology.TriangleList, 3); try {
		GpuCommandEncoder enc = c.begin();
		enc.setRenderPipeline(pipe.id);
		c.bind(enc);
		enc.draw(6, 8);
		c.end(enc);
		Console.print(f"step rate 3: {picture(c.color)}");
	} finally { pipe.close(); }
}

/// Two quads in one strip, over the columns 0 to 1 and 5 to 6.
void stripRestart(Canvas c, Kernels k, bool index32) {
	GpuRenderPipeline pipe = pulledPipeline(c.dev, k, GpuTopology.TriangleStrip, 1); try {
	GpuBuffer corners = c.dev.createBuffer(64, BUFFER_USAGE_VERTEX); try {
	GpuBuffer indexes = c.dev.createBuffer(64, BUFFER_USAGE_INDEX); try {
		corners.writeBytes(0, floats([0.0, -1.0, 2.0, -1.0, 0.0, 1.0, 2.0, 1.0, 5.0, -1.0, 7.0, -1.0, 5.0, 1.0, 7.0, 1.0]));
		MemoryRange<u8> order = MemoryRange.allocate<u8>(36);
		Vector<i64> values = [0, 1, 2, 3, -1, 4, 5, 6, 7];
		for (i64 i = 0; i < values.length; i += 1) {
			if (index32) {
				CodecOps.writeU32LE(order, i * 4, u32(values[i] & 0xFFFFFFFF));
			} else {
				CodecOps.writeU16LE(order, i * 2, u16(values[i] & 0xFFFF));
			}
		}
		indexes.writeBytes(0, order);
		GpuCommandEncoder enc = c.begin();
		enc.setRenderPipeline(pipe.id);
		c.bind(enc);
		enc.setVertexBuffer(0, corners.id);
		enc.setIndexBuffer(indexes.id, 0, index32);
		enc.drawIndexed(9);
		c.end(enc);
		Console.print(f"strip restart, 32 bits {index32}: {picture(c.color)}");
	} finally { indexes.close(); } } finally { corners.close(); } } finally { pipe.close(); }
}

/// Instances 3 and 4 from vertex 6.
void firstNumbers(Canvas c, Kernels k) {
	GpuRenderPipeline pipe = c.dev.createRenderPipelineFromDesc(RenderPipelineDesc.create("numbered", k.numbered, k.shaded, [], [], [ColorTargetState(GpuFormat.RGBA8Unorm)])); try {
		drawNumbers(c, pipe);
	} finally { pipe.close(); }
}

void drawNumbers(Canvas c, GpuRenderPipeline pipe) {
	wrong("first numbers", () => {
		GpuCommandEncoder enc = c.begin();
		enc.setRenderPipeline(pipe.id);
		enc.draw(6, 2, 6, 3);
		c.end(enc);
		Console.print(f"first numbers: {picture(c.color)}");
	});
}

/// A stencil test that fails, given only for the front, and a triangle of each winding.
void stencilBack(Canvas c, Kernels k) {
	StencilFaceState never = StencilFaceState(GpuCompareOp.Never);
	GpuRenderPipeline pipe = pulledPipeline(c.dev, k, GpuTopology.TriangleList, 1, null, DepthStencilState(GpuFormat.D32FloatStencil8, GpuCompareOp.Always, false, never)); try {
	GpuTexture depth = c.dev.createTexture(N, N, GpuFormat.D32FloatStencil8, TEXTURE_USAGE_RENDER_TARGET); try {
		c.corners.writeBytes(0, floats([0.0, -1.0, 8.0, -1.0, 0.0, 1.0, 0.0, 1.0, 8.0, 1.0, 8.0, -1.0]));
		GpuCommandEncoder enc = c.dev.createCommandEncoder();
		enc.beginRenderPassWithDesc(RenderPassDesc([ColorAttachmentDesc(c.color.id)], DepthStencilAttachmentDesc(depth.id)));
		enc.setRenderPipeline(pipe.id);
		c.bind(enc);
		enc.draw(6);
		c.end(enc);
		Console.print(f"stencil of the back: {picture(c.color)}");
		c.corners.writeBytes(0, floats(columnCorners()));
	} finally { depth.close(); } } finally { pipe.close(); }
}

/// Color factors in the place of alpha factors: 0.6 * 0.6 over 1 * 0.6.
void alphaFactors(Canvas c, Kernels k) {
	ColorTargetState target = ColorTargetState(GpuFormat.RGBA8Unorm, true, GpuBlendFactor.One, GpuBlendFactor.Zero, GpuBlendOp.Add, GpuBlendFactor.SrcColor, GpuBlendFactor.Zero, GpuBlendOp.Add);
	wrong("alpha factors", () => {
		GpuRenderPipeline pipe = pulledPipeline(c.dev, k, GpuTopology.TriangleList, 1, target); try {
			GpuCommandEncoder enc = c.begin();
			enc.setRenderPipeline(pipe.id);
			c.bind(enc);
			enc.draw(6, 4);
			c.end(enc);
			Console.print(f"alpha factors: {picture(c.color, 3)}");
		} finally { pipe.close(); }
	});
}

/// Bytes copied to the sRGB form of their format, and back to a buffer.
void srgbCopy(GpuDevice dev) {
	GpuTexture plain = dev.createTexture(N, N, GpuFormat.RGBA8Unorm, DRAWN); try {
	GpuTexture twin = dev.createTexture(N, N, GpuFormat.RGBA8UnormSrgb, COPY_BOTH); try {
		copyToTwin(dev, plain, twin);
	} finally { twin.close(); } } finally { plain.close(); }
}

void copyToTwin(GpuDevice dev, GpuTexture plain, GpuTexture twin) {
	wrong("copy to sRGB", () => {
		GpuCommandEncoder enc = dev.createCommandEncoder();
		enc.beginRenderPass(plain.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.4, 0.0, 0.0, 1.0);
		enc.endRenderPass();
		enc.copyTextureToTexture(plain.id, 0, 0, 0, 0, twin.id, 0, 0, 0, 0, N, N);
		dev.queue.submit(enc.finish());
		Console.print(f"copy to sRGB: {picture(twin)}");
	});
}

const u32 COPY_BOTH = TEXTURE_USAGE_COPY_SRC | TEXTURE_USAGE_COPY_DST;

/// Draws and dispatches of nothing, which do nothing.
void nothing(Canvas c, Kernels k) {
	GpuRenderPipeline pipe = pulledPipeline(c.dev, k, GpuTopology.TriangleList, 1); try {
	GpuComputePipeline copy = c.dev.createComputePipelineFromShader(k.copy); try {
		drawNothing(c, pipe, copy);
	} finally { copy.close(); } } finally { pipe.close(); }
}

void drawNothing(Canvas c, GpuRenderPipeline pipe, GpuComputePipeline copy) {
	wrong("nothing", () => {
		GpuCommandEncoder enc = c.begin();
		enc.setRenderPipeline(pipe.id);
		c.bind(enc);
		enc.draw(0);
		enc.draw(6, 0);
		enc.endRenderPass();
		enc.beginComputePass();
		enc.setComputePipeline(copy.id);
		enc.dispatch(0);
		enc.endComputePass();
		c.dev.queue.submit(enc.finish());
		Console.print(f"nothing: {picture(c.color)}");
	});
}

void wrongBuffers(GpuDevice dev, GpuDevice other, Kernels k) {
	GpuBuffer a = dev.createBuffer(256, BUFFER_USAGE_STORAGE | COPIED); try {
	GpuBuffer b = dev.createBuffer(256, BUFFER_USAGE_STORAGE | COPIED); try {
	GpuBuffer plain = dev.createBuffer(256, COPIED); try {
	GpuBuffer foreign = other.createBuffer(256, COPIED); try {
	GpuComputePipeline copy = dev.createComputePipelineFromShader(k.copy); try {
		wrong("closed buffer", () => copyFromClosed(dev));
		wrongBufferCalls(dev, copy, k, a, b, plain, foreign);
	} finally { copy.close(); } } finally { foreign.close(); } } finally { plain.close(); } } finally { b.close(); } } finally { a.close(); }
}

/// Closes a buffer between recording a copy from it and submitting that.
void copyFromClosed(GpuDevice dev) {
	GpuBuffer to = dev.createBuffer(16, COPIED); try {
		dev.queue.submit(copyRecorded(dev, to));
	} finally { to.close(); }
}

GpuCommandBuffer copyRecorded(GpuDevice dev, GpuBuffer to) {
	GpuBuffer gone = dev.createBuffer(16, COPIED); try {
		GpuCommandEncoder enc = dev.createCommandEncoder();
		enc.copyBufferToBuffer(gone.id, 0, to.id, 0, 4);
		return enc.finish();
	} finally { gone.close(); }
}

void copyBytes(GpuDevice dev, GpuBuffer src, i64 from, GpuBuffer dst, i64 to, i64 count) {
	GpuCommandEncoder enc = dev.createCommandEncoder();
	enc.copyBufferToBuffer(src.id, from, dst.id, to, count);
	dev.queue.submit(enc.finish());
}

void copyWords(GpuDevice dev, GpuComputePipeline copy, GpuBuffer? src, GpuBuffer? dst, i32 groups) {
	GpuCommandEncoder enc = dev.createCommandEncoder();
	enc.beginComputePass();
	enc.setComputePipeline(copy.id);
	if (src != null) {
		enc.bindBuffer(0, src.id);
	}
	if (dst != null) {
		enc.bindBuffer(1, dst.id);
	}
	enc.dispatch(groups);
	enc.endComputePass();
	dev.queue.submit(enc.finish());
}

void wrongBufferCalls(GpuDevice dev, GpuComputePipeline copy, Kernels k, GpuBuffer a, GpuBuffer b, GpuBuffer plain, GpuBuffer foreign) {
	wrong("another device's buffer", () => copyBytes(dev, foreign, 0, a, 0, 4));
	wrong("copy past the end", () => copyBytes(dev, a, 128, b, 0, 256));
	wrong("overlapping copy", () => copyBytes(dev, a, 0, a, 4, 64));
	wrong("storage without its usage", () => copyWords(dev, copy, a, plain, 1));
	wrong("read and written at once", () => copyWords(dev, copy, a, a, 1));
	wrong("buffer not bound", () => copyWords(dev, copy, a, null, 1));
	wrong("too many workgroups", () => copyWords(dev, copy, a, b, 70000));
	wrong("too many invocations", () => dev.createComputePipelineFromShader(k.wide).close());
	wrong("wrong state before", () => {
		GpuCommandEncoder enc = dev.createCommandEncoder();
		enc.bufferBarrier(a.id, GpuResourceState.CopyDst, GpuResourceState.CopySrc);
		dev.queue.submit(enc.finish());
	});
	wrong("refused after a copy", () => {
		a.writeBytes(0, floats([1.0]));
		b.writeBytes(0, floats([0.0]));
		GpuCommandEncoder enc = dev.createCommandEncoder();
		enc.copyBufferToBuffer(a.id, 0, b.id, 0, 4);
		enc.bufferBarrier(a.id, GpuResourceState.Undefined, GpuResourceState.CopySrc);
		enc.copyBufferToBuffer(a.id, 128, b.id, 0, 256);
		dev.queue.submit(enc.finish());
	});
	Console.print(f"after it: {CodecOps.readF32LE(b.readBytes(0, 4), 0)}, {dev.bufferState(a.id) == GpuResourceState.Undefined}");
}

void wrongTextures(GpuDevice dev, Kernels k) {
	GpuTexture stored = dev.createTexture(N, N, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_STORAGE | TEXTURE_USAGE_SAMPLED); try {
	GpuTexture sampled = dev.createTexture(N, N, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED); try {
	GpuTexture onlyStored = dev.createTexture(N, N, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_STORAGE); try {
	GpuTexture small = dev.createTexture(N / 2, N / 2, GpuFormat.RGBA8Unorm, DRAWN); try {
	GpuTexture drawn = dev.createTexture(N, N, GpuFormat.RGBA8Unorm, DRAWN | TEXTURE_USAGE_COPY_DST); try {
	GpuTexture other = dev.createTexture(N, N, GpuFormat.R32Float, DRAWN | TEXTURE_USAGE_COPY_DST); try {
	GpuTexture depth = dev.createTexture(N, N, GpuFormat.D32FloatStencil8, DRAWN); try {
	GpuTexture smooth = dev.createTextureWithDesc(GpuTextureDesc(N, N, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, GpuTextureDimension.D2, 1, 1, 4)); try {
	GpuBuffer bytes = dev.createBuffer(4096, COPIED); try {
	GpuComputePipeline paint = dev.createComputePipelineFromShader(k.paint); try {
		wrongTextureCalls(dev, paint, stored, sampled, onlyStored);
		wrongPasses(dev, sampled, small, drawn, smooth);
		wrongTextureCopies(dev, drawn, other, depth, bytes);
	} finally { paint.close(); } } finally { bytes.close(); } } finally { smooth.close(); } } finally { depth.close(); } } finally { other.close(); } } finally { drawn.close(); } } finally { small.close(); } } finally { onlyStored.close(); } } finally { sampled.close(); } } finally { stored.close(); }
}

void paintTexture(GpuDevice dev, GpuComputePipeline paint, GpuTexture? to, GpuTexture? from) {
	GpuCommandEncoder enc = dev.createCommandEncoder();
	enc.beginComputePass();
	enc.setComputePipeline(paint.id);
	if (to != null) {
		enc.bindTexture(0, to.id);
	}
	if (from != null) {
		enc.bindTexture(1, from.id);
	}
	enc.dispatch(1);
	enc.endComputePass();
	dev.queue.submit(enc.finish());
}

void emptyPass(GpuDevice dev, RenderPassDesc desc) {
	GpuCommandEncoder enc = dev.createCommandEncoder();
	enc.beginRenderPassWithDesc(desc);
	enc.endRenderPass();
	dev.queue.submit(enc.finish());
}

void wrongTextureCalls(GpuDevice dev, GpuComputePipeline paint, GpuTexture stored, GpuTexture sampled, GpuTexture onlyStored) {
	wrong("sampled texture as storage", () => paintTexture(dev, paint, sampled, stored));
	wrong("storage texture as sampled", () => paintTexture(dev, paint, stored, onlyStored));
	wrong("texture sampled and stored", () => paintTexture(dev, paint, stored, stored));
	wrong("texture not bound", () => paintTexture(dev, paint, stored, null));
}

void wrongPasses(GpuDevice dev, GpuTexture sampled, GpuTexture small, GpuTexture drawn, GpuTexture smooth) {
	wrong("pass on a sampled texture", () => emptyPass(dev, RenderPassDesc([ColorAttachmentDesc(sampled.id)])));
	wrong("attachments of two sizes", () => emptyPass(dev, RenderPassDesc([ColorAttachmentDesc(drawn.id), ColorAttachmentDesc(small.id)])));
	wrong("one texture attached twice", () => emptyPass(dev, RenderPassDesc([ColorAttachmentDesc(drawn.id), ColorAttachmentDesc(drawn.id)])));
	wrong("resolve to another size", () => emptyPass(dev, RenderPassDesc([ColorAttachmentDesc(smooth.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.0, 0.0, 0.0, 1.0, 0, 0, small.id)])));
}

void wrongTextureCopies(GpuDevice dev, GpuTexture drawn, GpuTexture other, GpuTexture depth, GpuBuffer bytes) {
	wrong("copy to another format", () => {
		GpuCommandEncoder enc = dev.createCommandEncoder();
		enc.copyTextureToTexture(drawn.id, 0, 0, 0, 0, other.id, 0, 0, 0, 0, N, N);
		dev.queue.submit(enc.finish());
	});
	wrong("depth and stencil to a buffer", () => {
		GpuCommandEncoder enc = dev.createCommandEncoder();
		enc.copyTextureToBuffer(depth.id, 0, 0, 0, N, N, bytes.id, 0, 256);
		dev.queue.submit(enc.finish());
	});
}

void wrongDraws(Canvas c, Kernels k) {
	GpuDevice dev = c.dev;
	GpuRenderPipeline pipe = pulledPipeline(dev, k, GpuTopology.TriangleList, 1); try {
	GpuRenderPipeline deep = pulledPipeline(dev, k, GpuTopology.TriangleList, 1, null, DepthStencilState(GpuFormat.D32Float, GpuCompareOp.Less, true)); try {
	GpuBuffer indexes = dev.createBuffer(8, BUFFER_USAGE_INDEX | BUFFER_USAGE_COPY_DST); try {
	GpuBuffer plain = dev.createBuffer(256, COPIED); try {
		wrongDrawCalls(c, pipe, deep, indexes, plain);
	} finally { plain.close(); } } finally { indexes.close(); } } finally { deep.close(); } } finally { pipe.close(); }
}

void drawWith(Canvas c, GpuRenderPipeline pipe, Function<void(GpuCommandEncoder)> with) {
	GpuCommandEncoder enc = c.begin();
	enc.setRenderPipeline(pipe.id);
	with(enc);
	c.end(enc);
}

void wrongDrawCalls(Canvas c, GpuRenderPipeline pipe, GpuRenderPipeline deep, GpuBuffer indexes, GpuBuffer plain) {
	wrong("vertex buffer without its usage", () => drawWith(c, pipe, (GpuCommandEncoder enc) => enc.setVertexBuffer(0, plain.id)));
	wrong("index buffer without its usage", () => drawWith(c, pipe, (GpuCommandEncoder enc) => enc.setIndexBuffer(plain.id)));
	wrong("vertex buffer not bound", () => drawWith(c, pipe, (GpuCommandEncoder enc) => enc.draw(3)));
	wrong("draw past the vertices", () => drawWith(c, pipe, (GpuCommandEncoder enc) => {
		c.bind(enc);
		enc.draw(33);
	}));
	wrong("draw past the instances", () => drawWith(c, pipe, (GpuCommandEncoder enc) => {
		c.bind(enc);
		enc.draw(3, 1, 0, 64);
	}));
	wrong("draw past the indexes", () => drawWith(c, pipe, (GpuCommandEncoder enc) => {
		c.bind(enc);
		enc.setIndexBuffer(indexes.id, 0, false);
		enc.drawIndexed(300000000);
	}));
	wrong("pipeline of another pass", () => drawWith(c, pipe, (GpuCommandEncoder enc) => {
		enc.setRenderPipeline(deep.id);
		c.bind(enc);
		enc.draw(3);
	}));
}

/// Runs every scene and every wrong call on `dev`. `other` is another device, whose resources don't belong here.
void runRules(GpuDevice dev, GpuDevice other, Kernels k) {
	Canvas c = Canvas(dev); try {
		stepRate(c, k);
		stripRestart(c, k, false);
		stripRestart(c, k, true);
		firstNumbers(c, k);
		stencilBack(c, k);
		alphaFactors(c, k);
		srgbCopy(dev);
		nothing(c, k);
		wrongBuffers(dev, other, k);
		wrongTextures(dev, k);
		wrongDraws(c, k);
		stepRate(c, k);
	} finally { c.close(); }
}

/// The software device, and the shaders written for the CPU.
GpuDevice openSoftware() {
	SoftwareGpuBackend sw = SoftwareGpuBackend();
	sw.registerVertexShader("pulled", (SoftwareVertexInput inp, SoftwareVertexOutput out) => {
		f32x4 corner = inp.attribute(0);
		out.position = f32x4((corner.x + inp.attribute(1).x) / 4.0 - 1.0, corner.y, 0.5, 1.0);
		out.setVarying(0, inp.attribute(2));
	});
	sw.registerVertexShader("numbered", (SoftwareVertexInput inp, SoftwareVertexOutput out) => {
		i32 corner = inp.vertexId % 6;
		f32 x = corner == 1 || corner == 4 || corner == 5 ? 1.0 : 0.0;
		f32 y = corner == 2 || corner == 3 || corner == 5 ? 1.0 : -1.0;
		out.position = f32x4((x + f32(inp.instanceId)) / 4.0 - 1.0, y, 0.5, 1.0);
		f32 shade = f32(inp.vertexId / 6 + 1) * 0.4;
		out.setVarying(0, f32x4(shade, 0.0, 0.0, 0.0));
	});
	sw.registerPixelShader("shaded", (SoftwareFragmentInput inp) => {
		inp.emit(f32x4(inp.varying(0).x, 0.0, 0.0, 0.6));
	});
	sw.registerComputeShader("copyWords", (SoftwareComputeContext ctx) => {
		i64 at = i64(ctx.globalIdX) * 4;
		ctx.writeBufferU32(1, at, ctx.readBufferU32(0, at));
	});
	sw.registerComputeShader("paint", (SoftwareComputeContext ctx) => {
		i32 x = i32(ctx.globalIdX);
		ctx.storeTexel2D(0, x, 0, ctx.loadTexel2D(1, x, 0));
	});
	return GpuDevice.create(sw, GpuAdapterInfo("software", "btrc", GpuBackendKind.Software, true, true, GpuLimits()));
}

ShaderModule software(string name, GpuShaderStage stage, Vector<ShaderBindingInfo>? bindings = null, i32 x = 1, i32 y = 1, i32 z = 1) {
	return ShaderModule(ShaderFormat.Software, ShaderReflection(name, stage, x, y, z, bindings, null, 0, stage == GpuShaderStage.Compute ? 0 : 1));
}

Kernels softwareKernels() {
	return Kernels(
		software("pulled", GpuShaderStage.Vertex), software("numbered", GpuShaderStage.Vertex), software("shaded", GpuShaderStage.Pixel),
		software("copyWords", GpuShaderStage.Compute, copyBindings()), software("paint", GpuShaderStage.Compute, paintBindings()),
		software("copyWords", GpuShaderStage.Compute, copyBindings(), WIDE_X, WIDE_Y, WIDE_Z)
	);
}
"""

SOFTWARE_MAIN = """
void main() {
	GpuDevice dev = openSoftware(); try {
	GpuDevice other = openSoftware(); try {
		runRules(dev, other, softwareKernels());
	} finally { other.close(); } } finally { dev.close(); }
}
"""

MSL = """#include <metal_stdlib>
using namespace metal;
struct Corner { float2 at [[attribute(0)]]; float column [[attribute(1)]]; float shade [[attribute(2)]]; };
struct Shaded { float4 at [[position]]; float shade; };
vertex Shaded pulled(Corner c [[stage_in]]) {
    return { float4((c.at.x + c.column) / 4 - 1, c.at.y, 0.5, 1), c.shade };
}
vertex Shaded numbered(uint id [[vertex_id]], uint copy [[instance_id]]) {
    uint corner = id % 6;
    float x = corner == 1 || corner == 4 || corner == 5 ? 1 : 0;
    float y = corner == 2 || corner == 3 || corner == 5 ? 1 : -1;
    return { float4((x + float(copy)) / 4 - 1, y, 0.5, 1), float(id / 6 + 1) * 0.4f };
}
fragment float4 shaded(Shaded in [[stage_in]]) { return float4(in.shade, 0, 0, 0.6); }
kernel void copyWords(const device uint *src [[buffer(0)]], device uint *dst [[buffer(1)]], uint id [[thread_position_in_grid]]) { dst[id] = src[id]; }
kernel void paint(texture2d<float, access::write> to [[texture(0)]], texture2d<float, access::read> from [[texture(1)]], uint id [[thread_position_in_grid]]) {
    to.write(from.read(uint2(id, 0)), uint2(id, 0));
}
"""

METAL_MAIN = f"""
string mslSource() {{
	return {json.dumps(MSL)};
}}

ShaderModule metal(string name, GpuShaderStage stage, Vector<ShaderBindingInfo>? bindings = null, i32 x = 1, i32 y = 1, i32 z = 1) {{
	return ShaderModule(ShaderFormat.Msl, ShaderReflection(name, stage, x, y, z, bindings), mslSource());
}}

void main() {{
	GpuDevice dev = createForBackend(GpuBackendKind.Metal); try {{
	GpuDevice other = createForBackend(GpuBackendKind.Metal); try {{
		runRules(dev, other, Kernels(
			metal("pulled", GpuShaderStage.Vertex), metal("numbered", GpuShaderStage.Vertex), metal("shaded", GpuShaderStage.Pixel),
			metal("copyWords", GpuShaderStage.Compute, copyBindings()), metal("paint", GpuShaderStage.Compute, paintBindings()),
			metal("copyWords", GpuShaderStage.Compute, copyBindings(), WIDE_X, WIDE_Y, WIDE_Z)
		));
	}} finally {{ other.close(); }} }} finally {{ dev.close(); }}
}}
"""

# By file name: the profile, and the source. Register n is slot n.
HLSL = {
    "pulled": ("vs_5_0", """
struct Corner { float2 at : TEXCOORD0; float column : TEXCOORD1; float shade : TEXCOORD2; };
struct Shaded { float shade : SHADE; float4 at : SV_Position; };
Shaded main(Corner c) {
    Shaded o = { c.shade, float4((c.at.x + c.column) / 4 - 1, c.at.y, 0.5, 1) };
    return o;
}"""),
    "numbered": ("vs_5_0", """
struct Shaded { float shade : SHADE; float4 at : SV_Position; };
Shaded main(uint id : SV_VertexID, uint copy : SV_InstanceID) {
    uint corner = id % 6;
    float x = corner == 1 || corner == 4 || corner == 5 ? 1 : 0;
    float y = corner == 2 || corner == 3 || corner == 5 ? 1 : -1;
    Shaded o = { float(id / 6 + 1) * 0.4, float4((x + float(copy)) / 4 - 1, y, 0.5, 1) };
    return o;
}"""),
    "shaded": ("ps_5_0", "float4 main(float shade : SHADE) : SV_Target { return float4(shade, 0, 0, 0.6); }"),
    "copyWords": ("cs_5_0", """
ByteAddressBuffer src : register(t0);
RWByteAddressBuffer dst : register(u1);
[numthreads(1, 1, 1)] void main(uint3 id : SV_DispatchThreadID) { dst.Store(id.x * 4, src.Load(id.x * 4)); }"""),
    "paint": ("cs_5_0", """
#ifdef VULKAN
[[vk::image_format("rgba8")]]
#endif
RWTexture2D<float4> to : register(u0);
Texture2D<float4> from : register(t1);
[numthreads(1, 1, 1)] void main(uint3 id : SV_DispatchThreadID) { to[uint2(id.x, 0)] = from.Load(int3(id.x, 0, 0)); }"""),
}

VULKAN_MAIN = """
ShaderModule spirv(string name, GpuShaderStage stage, i32 x = 1, i32 y = 1, i32 z = 1) {
	string folder = Env.get("RULES_SPIRV") || "";
	return ShaderModule.fromSpirv("main", stage, File.readBytes(f"{folder}/{name}.spv"), x, y, z);
}

void main() {
	GpuDevice dev = createForBackend(GpuBackendKind.Vulkan); try {
	GpuDevice other = createForBackend(GpuBackendKind.Vulkan); try {
		runRules(dev, other, Kernels(
			spirv("pulled", GpuShaderStage.Vertex), spirv("numbered", GpuShaderStage.Vertex), spirv("shaded", GpuShaderStage.Pixel),
			spirv("copyWords", GpuShaderStage.Compute), spirv("paint", GpuShaderStage.Compute),
			spirv("copyWords", GpuShaderStage.Compute, WIDE_X, WIDE_Y, WIDE_Z)
		));
	} finally { other.close(); } } finally { dev.close(); }
}
"""


D3D12_MAIN = HLSL_KERNEL_SRC + f"""
ShaderModule dxil(string name, GpuShaderStage stage, i32 x = 1, i32 y = 1, i32 z = 1) {{
	Map<string, string> sources = {{{", ".join(f"{json.dumps(name)}: {json.dumps(source)}" for name, (_, source) in HLSL.items())}}};
	string profile = stage == GpuShaderStage.Vertex ? "vs_5_0" : (stage == GpuShaderStage.Pixel ? "ps_5_0" : "cs_5_0");
	return ShaderModule.fromDxil(name, stage, compileHlsl(name, profile, sources[name] || ""), x, y, z);
}}

void main() {{
	GpuDevice dev = createForBackend(GpuBackendKind.D3D12); try {{
	GpuDevice other = createForBackend(GpuBackendKind.D3D12); try {{
		runRules(dev, other, Kernels(
			dxil("pulled", GpuShaderStage.Vertex), dxil("numbered", GpuShaderStage.Vertex), dxil("shaded", GpuShaderStage.Pixel),
			dxil("copyWords", GpuShaderStage.Compute), dxil("paint", GpuShaderStage.Compute),
			dxil("copyWords", GpuShaderStage.Compute, WIDE_X, WIDE_Y, WIDE_Z)
		));
	}} finally {{ other.close(); }} }} finally {{ dev.close(); }}
}}
"""


def find_glslang() -> str | None:
    """Khronos' reference compiler, which makes SPIR-V of HLSL."""
    return shutil.which("glslang") or next(iter(sorted(glob.glob("/nix/store/*-glslang-*-bin/bin/glslang"), reverse=True)), None)


def compile_hlsl(glslang: str, folder: Path) -> None:
    """Compiles every shader of `HLSL` to `<name>.spv`, with the binding numbers that `ShaderModule.fromSpirv` names."""
    for name, (profile, source) in HLSL.items():
        (folder / f"{name}.hlsl").write_text(source)
        stage = {"vs": "vert", "ps": "frag", "cs": "comp"}[profile[:2]]
        shifts = [part for kind in ("texture", "image") for part in (f"--shift-{kind}-binding", "16")]
        subprocess.run([glslang, "-D", "-V", "-S", stage, "-e", "main", *shifts, "-o", f"{name}.spv", f"{name}.hlsl"], cwd=folder, check=True, stdout=subprocess.DEVNULL)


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
    "closed buffer: StateError",
    "another device's buffer: StateError",
    "copy past the end: IndexError",
    "overlapping copy: InvalidArgumentError",
    "storage without its usage: InvalidArgumentError",
    "read and written at once: InvalidArgumentError",
    "buffer not bound: StateError",
    "too many workgroups: InvalidArgumentError",
    "too many invocations: InvalidArgumentError",
    "wrong state before: StateError",
    "refused after a copy: IndexError",
    "after it: 0, true",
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
]

# Direct3D 12 doesn't tell a shader from which vertex and instance a draw starts, so such a draw is an error there
# until btrc compiles the shaders and passes the numbers itself.
D3D12_EXPECTED = [line for line in EXPECTED if line != "first numbers: no error"]
D3D12_EXPECTED[3] = "first numbers: InvalidArgumentError"


class GpuRuleTests(unittest.TestCase):
    maxDiff = None

    def test_software_device_keeps_the_rules(self):
        self.assertEqual(run_gpu_app("RulesSoftware", RULES_SRC + SOFTWARE_MAIN), EXPECTED)

    @unittest.skipUnless(sys.platform == "darwin", "needs macOS")
    def test_metal_keeps_the_rules(self):
        self.assertEqual(run_gpu_app("RulesMetal", "import Library.GPU.NativeDevice;\n" + RULES_SRC + METAL_MAIN), EXPECTED)

    @unittest.skipUnless(sys.platform.startswith("linux"), "needs Linux with a Vulkan driver")
    def test_vulkan_keeps_the_rules(self):
        loader, glslang = find_vulkan_loader(), find_glslang()
        if loader is None or glslang is None:
            self.skipTest("found no Vulkan loader or no glslang")
        drivers = [None, *filter(None, [find_lavapipe()])]
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            compile_hlsl(glslang, tmp)
            app = make_gpu_app(tmp, "RulesVulkan", "import Library.GPU.NativeDevice;\nimport Library.System.Env;\nimport Library.System.File;\n" + RULES_SRC + VULKAN_MAIN)
            with cross_target_sdkroot("linux", tmp) as inc, mock.patch.dict(os.environ, {"C_INCLUDE_PATH": str(inc), "LIBRARY_PATH": str(loader)}):
                res = build.build(app, tmp / "store", jobs=4, language=LANGUAGE)
            self.assertEqual(res.diagnostics, [])
            for driver in drivers:
                with self.subTest(driver=driver or "this computer's"):
                    env = {**os.environ, "RULES_SPIRV": str(tmp), "LD_LIBRARY_PATH": str(loader), **({"VK_DRIVER_FILES": driver} if driver else {})}
                    proc = subprocess.run([str(res.executable)], capture_output=True, text=True, timeout=300, env=env)
                    if "Vulkan found no GPU" in proc.stderr:
                        self.skipTest(proc.stderr.strip())
                    self.assertEqual((proc.stdout.splitlines(), proc.stderr, proc.returncode), (EXPECTED, "", 0))

    @unittest.skipUnless(sys.platform == "win32" or sys.platform.startswith("linux"), "needs Windows, or Linux with Wine")
    def test_d3d12_keeps_the_rules(self):
        if find_zig_bin() is None or (find_wine() is None and sys.platform != "win32"):
            self.skipTest("found no zig to link a Windows program with, or no Wine to run it")
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            source = "import Library.GPU.NativeDevice;\nimport RulesD3d12.RawHlsl;\n" + RULES_SRC + D3D12_MAIN
            proc = run_windows_program(build_d3d12_program(tmp, "RulesD3d12", source), tmp)
        if "Direct3D 12 found no GPU" in proc.stderr:
            self.skipTest(proc.stderr.strip())
        self.assertEqual((proc.stdout.splitlines(), proc.returncode), (D3D12_EXPECTED, 0), proc.stderr)


if __name__ == "__main__":
    unittest.main()
