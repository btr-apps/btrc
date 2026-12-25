"""The scenes and wrong calls of test_stdlib_gpu_rules.py, and their shaders for each device."""

from __future__ import annotations

RULES_SRC = """import Library.Core.Bytes.Bytes;
import Library.GPU.Backend;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Features;
import Library.GPU.FormatSupport;
import Library.GPU.Formats;
import Library.GPU.PipelineDesc;
import Library.GPU.PipelineState;
import Library.GPU.RenderPassDesc;
import Library.GPU.ShaderModule;
import Library.GPU.SoftwareBackend;
import Library.GPU.SoftwareCompute;
import Library.GPU.SoftwareRaster;
import Library.Geometry.Rect;

const i32 N = 8;
const u32 DRAWN = TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC;
const u32 COPIED = BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST;
const u32 COPY_BOTH = TEXTURE_USAGE_COPY_SRC | TEXTURE_USAGE_COPY_DST;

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
	/// One column, whose number is in the push constants of slot 0.
	ShaderModule placed;
	/// The shade in the push constants of slot 0.
	ShaderModule tinted;
	/// The sum of two colors in the push constants of slot 0.
	ShaderModule mixed;

	Kernels(ShaderModule pulled, ShaderModule numbered, ShaderModule shaded, ShaderModule copy, ShaderModule paint, ShaderModule wide, ShaderModule placed, ShaderModule tinted, ShaderModule mixed) {
		self.pulled = pulled;
		self.numbered = numbered;
		self.shaded = shaded;
		self.copy = copy;
		self.paint = paint;
		self.wide = wide;
		self.placed = placed;
		self.tinted = tinted;
		self.mixed = mixed;
	}
}

const i32 WIDE_X = 256;
const i32 WIDE_Y = 256;
const i32 WIDE_Z = 64;

Vector<ShaderBindingInfo> copyBindings() {
	return [ShaderBindingInfo(0, ShaderBindingKind.StorageBuffer, readOnly = true), ShaderBindingInfo(1, ShaderBindingKind.StorageBuffer)];
}

Vector<ShaderBindingInfo> paintBindings() {
	return [
		ShaderBindingInfo(0, ShaderBindingKind.StorageTexture, texture = ShaderTextureShape(GpuTextureDimension.D2, ShaderNumberKind.Float, false, GpuFormat.RGBA8Unorm)),
		ShaderBindingInfo(1, ShaderBindingKind.SampledTexture, readOnly = true, texture = ShaderTextureShape(GpuTextureDimension.D2))
	];
}

Vector<ShaderBindingInfo> mixedBindings() {
	return [ShaderBindingInfo(0, ShaderBindingKind.UniformBuffer, readOnly = true, byteSize = 32)];
}

/// The attributes that `pulled` reads.
Vector<ShaderVariable> pulledInputs() {
	return [ShaderVariable(0), ShaderVariable(1), ShaderVariable(2)];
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
		Bytes.writeF32LE(bytes, i * 4, values[i]);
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
	return dev.createRenderPipeline(RenderPipelineDesc(k.pulled, k.shaded,
		colorTargets = [target || ColorTargetState()], depthStencil = depth,
		vertexLayouts = [VertexBufferLayoutDesc(0, 8), VertexBufferLayoutDesc(1, 4, VertexStepMode.PerInstance), VertexBufferLayoutDesc(2, 4, VertexStepMode.PerInstance, stepRate = rate)],
		vertexAttributes = [attribute(0, VertexFormat.Float2), attribute(1, VertexFormat.Float), attribute(2, VertexFormat.Float)], topology = topology,
		label = "pulled"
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
		enc.beginRenderPass(ColorAttachmentDesc(self.color.id));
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
				Bytes.writeU32LE(order, i * 4, u32(values[i] & 0xFFFFFFFF));
			} else {
				Bytes.writeU16LE(order, i * 2, u16(values[i] & 0xFFFF));
			}
		}
		indexes.writeBytes(0, order);
		GpuCommandEncoder enc = c.begin();
		enc.setRenderPipeline(pipe.id);
		c.bind(enc);
		enc.setVertexBuffer(0, corners.id);
		enc.setIndexBuffer(indexes.id, index32 ? GpuIndexFormat.U32 : GpuIndexFormat.U16);
		enc.drawIndexed(9);
		c.end(enc);
		Console.print(f"strip restart, 32 bits {index32}: {picture(c.color)}");
	} finally { indexes.close(); } } finally { corners.close(); } } finally { pipe.close(); }
}

/// Instances 3 and 4 from vertex 6.
void firstNumbers(Canvas c, Kernels k) {
	GpuRenderPipeline pipe = c.dev.createRenderPipeline(RenderPipelineDesc(k.numbered, k.shaded, label = "numbered")); try {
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
	GpuRenderPipeline pipe = pulledPipeline(c.dev, k, GpuTopology.TriangleList, 1, null, DepthStencilState(GpuFormat.D32FloatStencil8, GpuCompareOp.Always, stencilFront = never)); try {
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
	ColorTargetState target = ColorTargetState(blendEnabled = true, srcColorBlend = GpuBlendFactor.One, dstColorBlend = GpuBlendFactor.Zero, srcAlphaBlend = GpuBlendFactor.SrcColor, dstAlphaBlend = GpuBlendFactor.Zero);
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
		enc.beginRenderPass(ColorAttachmentDesc(plain.id, clearColor = f32x4(0.4, 0.0, 0.0, 1.0)));
		enc.endRenderPass();
		enc.copyTextureToTexture(TextureRegion(plain.id, 0, 0, N, N), TextureRegion(twin.id, 0, 0, N, N));
		dev.queue.submit(enc.finish());
		Console.print(f"copy to sRGB: {picture(twin)}");
	});
}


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

/// Both stages have push constants in slot 0, each its own.
void ownConstants(Canvas c, Kernels k) {
	GpuRenderPipeline pipe = c.dev.createRenderPipeline(RenderPipelineDesc(k.placed, k.tinted, label = "own")); try {
		GpuCommandEncoder enc = c.begin();
		enc.setRenderPipeline(pipe.id);
		enc.setPushConstants(0, SHADER_STAGE_VERTEX, floats([3.0]));
		enc.setPushConstants(0, SHADER_STAGE_PIXEL, floats([0.6]));
		enc.draw(6);
		enc.setPushConstants(0, SHADER_STAGE_VERTEX, floats([5.0]));
		enc.draw(6);
		c.end(enc);
		Console.print(f"push constants of each stage: {picture(c.color)}");
	} finally { pipe.close(); }
}

/// Over four columns, two at the same depth but pushed back, and two pulled to the front.
void depthBias(Canvas c, Kernels k) {
	GpuRenderPipeline pipe = pulledPipeline(c.dev, k, GpuTopology.TriangleList, 1, null, DepthStencilState(GpuFormat.D32Float, depthWrite = true)); try {
	GpuTexture depth = c.dev.createTexture(N, N, GpuFormat.D32Float, TEXTURE_USAGE_RENDER_TARGET); try {
		GpuCommandEncoder enc = c.dev.createCommandEncoder();
		enc.beginRenderPassWithDesc(RenderPassDesc([ColorAttachmentDesc(c.color.id)], DepthStencilAttachmentDesc(depth.id)));
		enc.setRenderPipeline(pipe.id);
		c.bind(enc);
		enc.draw(6, 4);
		enc.setVertexBuffer(2, c.shades.id, 16);
		enc.setDepthBias(DepthBias(1000.0));
		enc.draw(6, 2);
		enc.setVertexBuffer(1, c.columns.id, 8);
		enc.setDepthBias(DepthBias(-1000.0));
		enc.draw(6, 2);
		c.end(enc);
		Console.print(f"depth bias: {picture(c.color)}");
	} finally { depth.close(); } } finally { pipe.close(); }
}

string hex(MemoryRange<u8> bytes) {
	string digits = "0123456789abcdef";
	StringBuilder out = StringBuilder();
	for value in bytes {
		out.append(digits.slice(i64(value >> 4), i64(value >> 4) + 1));
		out.append(digits.slice(i64(value & 15), i64(value & 15) + 1));
	}
	return out.toString();
}

/// The first texel of a cleared depth and stencil texture.
void depthReadback(GpuDevice dev) {
	for format in [GpuFormat.D32Float, GpuFormat.D32FloatStencil8] {
		GpuTexture depth = dev.createTexture(N, N, format, DRAWN); try {
			GpuCommandEncoder enc = dev.createCommandEncoder();
			enc.beginRenderPassWithDesc(RenderPassDesc([], DepthStencilAttachmentDesc(depth.id, clearDepth = 0.25, stencilLoadOp = GpuLoadOp.Clear, stencilStoreOp = GpuStoreOp.Store, clearStencil = 7)));
			enc.endRenderPass();
			dev.queue.submit(enc.finish());
			Console.print(f"depth read back: {hex(depth.readMipBytes().slice(0, hasStencil(format) ? 5 : 4))}");
		} finally { depth.close(); }
	}
}

const i32 PART_W = 5;
const i32 PART_H = 3;
const i32 PART_X = 2;
const i32 PART_Y = 1;

/// Pixels in and out of a texture, with offsets and row pitches that no device has as its own.
void oddCopies(GpuDevice dev) {
	GpuTexture tex = dev.createTexture(N, N, GpuFormat.RGBA8Unorm, DRAWN | TEXTURE_USAGE_COPY_DST); try {
	GpuBuffer from = dev.createBuffer(256, COPIED); try {
	GpuBuffer to = dev.createBuffer(256, COPIED); try {
		MemoryRange<u8> pixels = MemoryRange.allocate<u8>(256);
		for (i64 y = 0; y < i64(PART_H); y += 1) {
			for (i64 x = 0; x < i64(PART_W); x += 1) {
				pixels[12 + y * 36 + x * 4] = u8((y * i64(PART_W) + x + 1) * 17);
			}
		}
		from.writeBytes(0, pixels);
		to.writeBytes(0, MemoryRange.allocate<u8>(256));
		GpuCommandEncoder enc = dev.createCommandEncoder();
		enc.beginRenderPass(ColorAttachmentDesc(tex.id));
		enc.endRenderPass();
		enc.copyBufferToTexture(BufferRows(from.id, 12, 36), TextureRegion(tex.id, PART_X, PART_Y, PART_W, PART_H));
		enc.copyTextureToBuffer(TextureRegion(tex.id, PART_X, PART_Y, PART_W, PART_H), BufferRows(to.id, 20, 44));
		dev.queue.submit(enc.finish());
		Console.print(f"part of a texture: {picture(tex)}");
		MemoryRange<u8> back = to.readBytes(0, 256);
		i32 wrongBytes = 0;
		for (i64 i = 0; i < 256; i += 1) {
			i64 y = i < 20 ? -1 : (i - 20) / 44;
			i64 x = i < 20 ? -1 : (i - 20) % 44;
			bool copied = y >= 0 && y < i64(PART_H) && x < i64(PART_W) * 4;
			wrongBytes += back[i] == (copied ? pixels[12 + y * 36 + x] : 0) ? 0 : 1;
		}
		Console.print(f"part of a buffer: {wrongBytes} wrong bytes");
		wrongCopies(dev, from, tex);
	} finally { to.close(); } } finally { from.close(); } } finally { tex.close(); }
}

void copyPart(GpuDevice dev, GpuBuffer from, i64 offset, i64 pitch, GpuTexture tex, i32 x) {
	GpuCommandEncoder enc = dev.createCommandEncoder();
	enc.copyBufferToTexture(BufferRows(from.id, offset, pitch), TextureRegion(tex.id, x, 0, PART_W, PART_H));
	dev.queue.submit(enc.finish());
}

void wrongCopies(GpuDevice dev, GpuBuffer from, GpuTexture tex) {
	wrong("copy from half a pixel", () => copyPart(dev, from, 2, 36, tex, 0));
	wrong("rows that overlap", () => copyPart(dev, from, 0, 16, tex, 0));
	wrong("rows past the buffer", () => copyPart(dev, from, 0, 128, tex, 0));
	wrong("copy past the right edge", () => copyPart(dev, from, 0, 36, tex, 4));
}

const i32 LAYERS = 40;

/// Each layer copied from the one before, so that every copy waits for the last one, and then a level of mipmaps.
void layersAndMips(GpuDevice dev) {
	GpuTexture tex = dev.createTextureWithDesc(GpuTextureDesc(N, N, GpuFormat.RGBA8Unorm, COPY_BOTH | TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_RENDER_TARGET, GpuTextureDimension.D2Array, depthOrArrayLayers = LAYERS)); try {
	GpuTexture small = dev.createTextureWithDesc(GpuTextureDesc(N, N, GpuFormat.RGBA8Unorm, COPY_BOTH | TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_RENDER_TARGET, mipLevels = 3)); try {
	GpuBuffer from = dev.createBuffer(256, COPIED); try {
		MemoryRange<u8> pixels = MemoryRange.allocate<u8>(256);
		for (i64 i = 0; i < 256; i += 4) {
			pixels[i] = u8((i / 8 % 4) * 68);
		}
		from.writeBytes(0, pixels);
		GpuCommandEncoder enc = dev.createCommandEncoder();
		enc.copyBufferToTexture(BufferRows(from.id, 0, 32), TextureRegion(tex.id, 0, 0, N, N));
		for (i32 layer = 1; layer < LAYERS; layer += 1) {
			enc.copyTextureToTexture(TextureRegion(tex.id, 0, 0, N, N, 0, layer - 1), TextureRegion(tex.id, 0, 0, N, N, 0, layer));
		}
		enc.copyTextureToTexture(TextureRegion(tex.id, 0, 0, N, N, 0, LAYERS - 1), TextureRegion(small.id, 0, 0, N, N));
		dev.queue.submit(enc.finish());
		Console.print(f"copies through layers: {picture(small)}");
		mipmaps(dev, small);
	} finally { from.close(); } } finally { small.close(); } } finally { tex.close(); }
}

void mipmaps(GpuDevice dev, GpuTexture tex) {
	wrong("mipmaps", () => makeMips(dev, tex));
}

void makeMips(GpuDevice dev, GpuTexture tex) {
	GpuCommandEncoder enc = dev.createCommandEncoder();
	enc.generateMipmaps(tex.id);
	dev.queue.submit(enc.finish());
	Console.print(f"mipmaps: {tex.readMipBytes(1)[0]}, {tex.readMipBytes(1)[4]}, {tex.readMipBytes(2)[0]}, {tex.readMipBytes(2)[4]}");
}

void resolveIntegers(GpuDevice dev) {
	GpuTexture several = dev.createTextureWithDesc(GpuTextureDesc(N, N, GpuFormat.R32Uint, TEXTURE_USAGE_RENDER_TARGET, sampleCount = 4)); try {
	GpuTexture one = dev.createTexture(N, N, GpuFormat.R32Uint, DRAWN); try {
		emptyPass(dev, RenderPassDesc([ColorAttachmentDesc(several.id, resolveTargetId = one.id)]));
	} finally { one.close(); } } finally { several.close(); }
}

Vector<GpuFormat> everyFormat() {
	return [
		GpuFormat.R8Unorm, GpuFormat.RG8Unorm, GpuFormat.RGBA8Unorm, GpuFormat.RGBA8UnormSrgb, GpuFormat.BGRA8Unorm, GpuFormat.BGRA8UnormSrgb,
		GpuFormat.R16Float, GpuFormat.RG16Float, GpuFormat.RGBA16Float, GpuFormat.R32Float, GpuFormat.RG32Float, GpuFormat.RGBA32Float,
		GpuFormat.R32Uint, GpuFormat.RG32Uint, GpuFormat.RGBA32Uint, GpuFormat.RGB10A2Unorm, GpuFormat.D32Float, GpuFormat.D24PlusStencil8,
		GpuFormat.D32FloatStencil8, GpuFormat.R16Unorm, GpuFormat.RGBA16Unorm, GpuFormat.R16Uint, GpuFormat.R32Sint
	];
}

bool makes(GpuDevice dev, GpuFormat format, u32 usage, i32 samples) {
	try {
		dev.createTextureWithDesc(GpuTextureDesc(N, N, format, usage, sampleCount = samples)).close();
		return true;
	} catch (InvalidArgumentError e) {
		return false;
	}
}

/// Every format with every usage and sample count: the device makes what `formatSupport` says, and refuses the rest.
void promisedFormats(GpuDevice dev) {
	for format in everyFormat() {
		GpuFormatSupport can = dev.formatSupport(format);
		for (u32 usage = 1; usage <= TEXTURE_USAGE_RENDER_TARGET; usage *= 2) {
			if (makes(dev, format, usage, 1) != ((can.usages & usage) != 0)) {
				Console.print(f"{webgpuFormatName(format)} isn't as promised with the usage {usage}");
			}
		}
		for (i32 samples = 2; samples <= 8; samples += 1) {
			if (makes(dev, format, TEXTURE_USAGE_RENDER_TARGET, samples) != can.hasSamples(samples)) {
				Console.print(f"{webgpuFormatName(format)} isn't as promised with {samples} samples");
			}
		}
	}
	GpuFormatSupport plain = dev.formatSupport(GpuFormat.RGBA8Unorm);
	Console.print(f"RGBA8 draws, stores, filters, blends and resolves: {(plain.usages & (TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_STORAGE)) == 24}, {plain.canFilter}, {plain.canBlend}, {plain.canResolve && plain.hasSamples(4)}");
}

/// Clears each format that can be resolved in 4 samples, and compares its first texel with a pass of one sample.
void resolves(GpuDevice dev) {
	for format in everyFormat() {
		GpuFormatSupport can = dev.formatSupport(format);
		if (!can.canResolve || !can.hasSamples(4)) {
			continue;
		}
		GpuTexture several = dev.createTextureWithDesc(GpuTextureDesc(N, N, format, TEXTURE_USAGE_RENDER_TARGET, sampleCount = 4)); try {
		GpuTexture resolved = dev.createTexture(N, N, format, DRAWN); try {
		GpuTexture once = dev.createTexture(N, N, format, DRAWN); try {
			emptyPass(dev, RenderPassDesc([ColorAttachmentDesc(several.id, clearColor = f32x4(0.5, 0.25, 1.0, 1.0), resolveTargetId = resolved.id)]));
			emptyPass(dev, RenderPassDesc([ColorAttachmentDesc(once.id, clearColor = f32x4(0.5, 0.25, 1.0, 1.0))]));
			if (hex(resolved.readMipBytes().slice(0, bytesPerPixel(format))) != hex(once.readMipBytes().slice(0, bytesPerPixel(format)))) {
				Console.print(f"{webgpuFormatName(format)} resolves to another color");
			}
		} finally { once.close(); } } finally { resolved.close(); } } finally { several.close(); }
	}
}

/// A frame whose commands are refused, and frames after it.
void refusedFrame(GpuDevice dev) {
	IGpuSwapchain chain = dev.createSwapchain(SwapchainDesc(N, N, 60.0)); try {
		i32 shown = 0;
		for (i32 n = 0; n < 1000 && shown < 6; n += 1) {
			SwapchainFrame? frame = chain.acquireNextDrawable(dev.queue.poll());
			if (frame == null) {
				dev.queue.waitIdle();
				continue;
			}
			GpuCommandEncoder enc = dev.createCommandEncoder();
			enc.beginRenderPass(ColorAttachmentDesc(frame.textureId));
			if (n == 0) {
				enc.draw(3);
			}
			enc.endRenderPass();
			try {
				dev.queue.submitAndPresent(enc.finish(), chain, frame);
				shown += 1;
			} catch (StateError e) {
				Console.print("frame without a pipeline: StateError");
			}
		}
		Console.print(f"frames after it: {shown}");
	} finally { chain.close(); }
}

/// `other` was opened with limits of the program: a smaller buffer, and more attachments than any device has.
void ownLimits(GpuDevice dev, GpuDevice other) {
	wrong("buffer over the program's limit", () => other.createBuffer(8192, COPIED).close());
	wrong("buffer over the program's limit", () => dev.createBuffer(8192, COPIED).close());
	Console.print(f"limits of the device stay: {other.limits.maxColorAttachments == dev.limits.maxColorAttachments}");
}

GpuLimits smallLimits() {
	return GpuLimits(
		maxBufferBytes = 4096, maxTextureDimension2D = 64,
		maxColorAttachmentBytesPerSample = 16, maxStorageBufferBindingBytes = 1024
	);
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
	Console.print(f"after it: {Bytes.readF32LE(b.readBytes(0, 4), 0)}, {dev.bufferState(a.id) == GpuResourceState.Undefined}");
}

void wrongTextures(GpuDevice dev, Kernels k) {
	GpuTexture stored = dev.createTexture(N, N, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_STORAGE | TEXTURE_USAGE_SAMPLED); try {
	GpuTexture sampled = dev.createTexture(N, N, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED); try {
	GpuTexture onlyStored = dev.createTexture(N, N, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_STORAGE); try {
	GpuTexture small = dev.createTexture(N / 2, N / 2, GpuFormat.RGBA8Unorm, DRAWN); try {
	GpuTexture drawn = dev.createTexture(N, N, GpuFormat.RGBA8Unorm, DRAWN | TEXTURE_USAGE_COPY_DST); try {
	GpuTexture other = dev.createTexture(N, N, GpuFormat.R32Float, DRAWN | TEXTURE_USAGE_COPY_DST); try {
	GpuTexture depth = dev.createTexture(N, N, GpuFormat.D32FloatStencil8, DRAWN); try {
	GpuTexture smooth = dev.createTextureWithDesc(GpuTextureDesc(N, N, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, sampleCount = 4)); try {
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
	wrong("resolve to another size", () => emptyPass(dev, RenderPassDesc([ColorAttachmentDesc(smooth.id, resolveTargetId = small.id)])));
}

void wrongTextureCopies(GpuDevice dev, GpuTexture drawn, GpuTexture other, GpuTexture depth, GpuBuffer bytes) {
	wrong("copy to another format", () => {
		GpuCommandEncoder enc = dev.createCommandEncoder();
		enc.copyTextureToTexture(TextureRegion(drawn.id, 0, 0, N, N), TextureRegion(other.id, 0, 0, N, N));
		dev.queue.submit(enc.finish());
	});
	wrong("depth and stencil to a buffer", () => {
		GpuCommandEncoder enc = dev.createCommandEncoder();
		enc.copyTextureToBuffer(TextureRegion(depth.id, 0, 0, N, N), BufferRows(bytes.id, 0, 256));
		dev.queue.submit(enc.finish());
	});
}

void wrongDraws(Canvas c, Kernels k) {
	GpuDevice dev = c.dev;
	GpuRenderPipeline pipe = pulledPipeline(dev, k, GpuTopology.TriangleList, 1); try {
	GpuRenderPipeline deep = pulledPipeline(dev, k, GpuTopology.TriangleList, 1, null, DepthStencilState(GpuFormat.D32Float, depthWrite = true)); try {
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
		enc.setIndexBuffer(indexes.id, GpuIndexFormat.U16);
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
	Console.print(f"on {dev.adapterInfo.name}");
	Canvas c = Canvas(dev); try {
		stepRate(c, k);
		stripRestart(c, k, false);
		stripRestart(c, k, true);
		firstNumbers(c, k);
		stencilBack(c, k);
		alphaFactors(c, k);
		srgbCopy(dev);
		nothing(c, k);
		ownConstants(c, k);
		depthBias(c, k);
		depthReadback(dev);
		oddCopies(dev);
		layersAndMips(dev);
		wrong("resolve of integers", () => resolveIntegers(dev));
		wrong("blend with integers", () => pulledPipeline(dev, k, GpuTopology.TriangleList, 1, ColorTargetState(GpuFormat.R32Uint, blendEnabled = true)).close());
		promisedFormats(dev);
		resolves(dev);
		refusedFrame(dev);
		ownLimits(dev, other);
		wrongBuffers(dev, other, k);
		wrongTextures(dev, k);
		wrongDraws(c, k);
		stepRate(c, k);
	} finally { c.close(); }
}

/// The software device, and the shaders written for the CPU.
GpuDevice openSoftware(GpuLimits limits = GpuLimits()) {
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
	sw.registerVertexShader("placed", (SoftwareVertexInput inp, SoftwareVertexOutput out) => {
		i32 corner = inp.vertexId;
		f32 x = corner == 1 || corner == 4 || corner == 5 ? 1.0 : 0.0;
		f32 y = corner == 2 || corner == 3 || corner == 5 ? 1.0 : -1.0;
		out.position = f32x4((x + inp.readBufferF32(0, 0)) / 4.0 - 1.0, y, 0.5, 1.0);
	});
	sw.registerPixelShader("tinted", (SoftwareFragmentInput inp) => {
		inp.emit(f32x4(inp.readBufferF32(0, 0), 0.0, 0.0, 1.0));
	});
	sw.registerPixelShader("mixed", (SoftwareFragmentInput inp) => {
		inp.emit(f32x4(inp.readBufferF32(0, 0) + inp.readBufferF32(0, 16), 0.0, 0.0, 1.0));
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
	return GpuDevice.create(sw, GpuAdapterInfo("software", "btrc", GpuBackendKind.Software, true, true, limits));
}

ShaderModule software(string name, GpuShaderStage stage, Vector<ShaderBindingInfo> bindings = [], i32 x = 1, i32 y = 1, i32 z = 1, Vector<ShaderVariable>? inputs = null) {
	Vector<ShaderVariable>? outputs = stage == GpuShaderStage.Pixel ? [ShaderVariable(0)] : null;
	return ShaderModule(ShaderFormat.Software, ShaderReflection(name, stage, workgroupX = x, workgroupY = y, workgroupZ = z, bindings = bindings, inputs = inputs, outputs = outputs));
}

Kernels softwareKernels() {
	return Kernels(
		software("pulled", GpuShaderStage.Vertex, inputs = pulledInputs()), software("numbered", GpuShaderStage.Vertex), software("shaded", GpuShaderStage.Pixel),
		software("copyWords", GpuShaderStage.Compute, copyBindings()), software("paint", GpuShaderStage.Compute, paintBindings()),
		software("copyWords", GpuShaderStage.Compute, copyBindings(), WIDE_X, WIDE_Y, WIDE_Z),
		software("placed", GpuShaderStage.Vertex), software("tinted", GpuShaderStage.Pixel), software("mixed", GpuShaderStage.Pixel, mixedBindings())
	);
}
"""

SOFTWARE_MAIN = """
void main() {
	GpuDevice dev = openSoftware(); try {
	GpuDevice other = openSoftware(smallLimits()); try {
		runRules(dev, other, softwareKernels());
		runCalls(dev, other, softwareKernels());
		runValues(dev, other, softwareKernels());
		strideOfNothing(Canvas(dev), softwareKernels());
		startNumbers(Canvas(dev), software("numbered", GpuShaderStage.Vertex), software("shaded", GpuShaderStage.Pixel));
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
vertex float4 placed(uint id [[vertex_id]], constant float &column [[buffer(0)]]) {
    float x = id == 1 || id == 4 || id == 5 ? 1 : 0;
    return float4((x + column) / 4 - 1, id == 2 || id == 3 || id == 5 ? 1 : -1, 0.5, 1);
}
fragment float4 mixed(constant float4 *colors [[buffer(0)]]) { return colors[0] + colors[1]; }
fragment float4 tinted(constant float &shade [[buffer(0)]]) { return float4(shade, 0, 0, 1); }
kernel void copyWords(const device uint *src [[buffer(0)]], device uint *dst [[buffer(1)]], uint id [[thread_position_in_grid]]) { dst[id] = src[id]; }
kernel void paint(texture2d<float, access::write> to [[texture(0)]], texture2d<float, access::read> from [[texture(1)]], uint id [[thread_position_in_grid]]) {
    to.write(from.read(uint2(id, 0)), uint2(id, 0));
}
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
    "placed": ("vs_5_0", """
#ifdef VULKAN
[[vk::push_constant]] cbuffer Place { float column; };
#else
cbuffer Place : register(b0) { float column; };
#endif
float4 main(uint id : SV_VertexID) : SV_Position {
    float x = id == 1 || id == 4 || id == 5 ? 1 : 0;
    return float4((x + column) / 4 - 1, id == 2 || id == 3 || id == 5 ? 1 : -1, 0.5, 1);
}"""),
    "tinted": ("ps_5_0", """
#ifdef VULKAN
[[vk::push_constant]] cbuffer Tint { float shade; };
#else
cbuffer Tint : register(b0) { float shade; };
#endif
float4 main() : SV_Target { return float4(shade, 0, 0, 1); }"""),
    "mixed": ("ps_5_0", """
#ifdef VULKAN
[[vk::push_constant]] cbuffer Mix { float4 first; float4 second; };
#else
cbuffer Mix : register(b0) { float4 first; float4 second; };
#endif
float4 main() : SV_Target { return first + second; }"""),
    "copyWords": ("cs_5_0", """
ByteAddressBuffer src : register(t0);
RWByteAddressBuffer dst : register(u1);
[numthreads(1, 1, 1)] void main(uint3 id : SV_DispatchThreadID) { dst.Store(id.x * 4, src.Load(id.x * 4)); }"""),
    "paint": ("cs_5_0", """
#ifdef VULKAN
[[spv::format_rgba8]]
#endif
RWTexture2D<float4> to : register(u0);
Texture2D<float4> from : register(t1);
[numthreads(1, 1, 1)] void main(uint3 id : SV_DispatchThreadID) { to[uint2(id.x, 0)] = from.Load(int3(id.x, 0, 0)); }"""),
}
