"""Wrong values for test_stdlib_gpu_rules.py: sizes, offsets, slots and formats that WebGPU refuses too."""

from __future__ import annotations

# Goes after `CALLS_SRC` of gpu_rule_calls.py, in the same program.
VALUES_SRC = """
void makeWith(GPUDevice dev, GPUTextureDesc desc) {
	dev.createTextureWithDesc(desc).close();
}

void wrongTextureValues(GPUDevice dev, GPUDevice other) {
	wrong("texture without a width", () => makeWith(dev, GPUTextureDesc(0, 8, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED)));
	wrong("texture over the program's limit", () => makeWith(other, GPUTextureDesc(65, 8, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED)));
	GPUTextureDesc samples = GPUTextureDesc(32, 16, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, sampleCount = 4);
	GPUTexture texture = dev.createTextureWithDesc(samples); try {
		Console.print(f"size includes all samples: {texture.totalBytes == texture.mipByteSize(0) * 4}");
	} finally { texture.close(); }
	wrong("samples over the program's limit", () => makeWith(other, samples));
	wrong("six mip levels of 16 pixels", () => makeWith(dev, GPUTextureDesc(16, 16, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED, mipLevels = 6)));
	wrong("mip levels with samples", () => makeWith(dev, GPUTextureDesc(16, 16, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, mipLevels = 2, sampleCount = 4)));
	wrong("samples that a shader stores", () => makeWith(dev, GPUTextureDesc(16, 16, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_STORAGE, sampleCount = 4)));
	wrong("cube with 5 faces", () => makeWith(dev, GPUTextureDesc(16, 16, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED, GPUTextureDimension.Cube, depthOrArrayLayers = 5)));
	wrong("texture without a mip level", () => makeWith(dev, GPUTextureDesc(16, 16, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED, mipLevels = 0)));
	wrong("texture without a layer", () => makeWith(dev, GPUTextureDesc(16, 16, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED, depthOrArrayLayers = 0)));
	wrong("one dimension with a height", () => makeWith(dev, GPUTextureDesc(16, 2, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED, GPUTextureDimension.D1)));
	wrong("texture to clear to a depth of 2", () => makeWith(dev, GPUTextureDesc(16, 16, GPUFormat.D32Float, TEXTURE_USAGE_RENDER_TARGET, clearDepth = 2.0)));
	wrong("texture to clear to a color that is no number", () => makeWith(dev, GPUTextureDesc(16, 16, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, clearColor = f64x4(Math.nan()))));
	wrong("sampler from level 4 to 2", () => dev.createSampler(SamplerDesc(lodMinClamp = 4.0, lodMaxClamp = 2.0)).close());
	wrong("swapchain without a width", () => dev.createSwapchain(SwapchainDesc(0, N)).close());
	wrong("swapchain of integers", () => dev.createSwapchain(SwapchainDesc(N, N, GPUFormat.R32Uint)).close());
}

void wrongStates(GPUDevice dev, Kernels k) {
	Vector<ColorTargetState> plain = [ColorTargetState()];
	wrong("color format as depth", () => pipelineWith(dev, k, pulledLayouts(), pulledAttributes(), plain, GPUTopology.TriangleList, DepthStencilState(GPUFormat.RGBA8Unorm)));
	wrong("depth format as color", () => pipelineWith(dev, k, pulledLayouts(), pulledAttributes(), [ColorTargetState(GPUFormat.D32Float)]));
	wrong("write mask of 16", () => pipelineWith(dev, k, pulledLayouts(), pulledAttributes(), [ColorTargetState(writeMask = 16)]));
	wrong("nine color targets", () => {
		Vector<ColorTargetState> nine = [];
		nine.resize(9, ColorTargetState(GPUFormat.R8Unorm));
		pipelineWith(dev, k, pulledLayouts(), pulledAttributes(), nine);
	});
	wrong("vertex layout in slot 99", () => pipelineWith(dev, k, [VertexBufferLayoutDesc(99, 8)], [], plain));
}

void copyAt(GPUDevice dev, GPUComputePipeline copy, i32 slot, GPUBuffer src, i64 offset, GPUBuffer dst) {
	GPUCommandEncoder enc = dev.createCommandEncoder();
	enc.beginComputePass();
	enc.setComputePipeline(copy.id);
	enc.bindBuffer(slot, src.id, offset);
	enc.bindBuffer(1, dst.id);
	enc.dispatch(1);
	enc.endComputePass();
	dev.queue.submit(enc.finish());
}

void wrongOffsets(GPUDevice dev, GPUComputePipeline copy, GPUBuffer a, GPUBuffer b) {
	wrong("buffer in slot 99", () => copyAt(dev, copy, 99, a, 0, b));
	wrong("buffer from byte 2", () => copyAt(dev, copy, 0, a, 2, b));
	wrong("buffer from its end", () => copyAt(dev, copy, 0, a, a.byteLength, b));
	wrong("write past the end", () => a.writeBytes(a.byteLength - 1, MemoryRange.allocate<u8>(2)));
	wrong("read past the end", () => {
		MemoryRange<u8> read = a.readBytes(a.byteLength - 1, 2);
	});
}

void wrongBindings(GPUDevice dev, Kernels k) {
	GPUComputePipeline copy = dev.createComputePipeline(k.copy); try {
	GPUBuffer a = dev.createBuffer(4096, BUFFER_USAGE_STORAGE | COPIED); try {
	GPUBuffer b = dev.createBuffer(4096, BUFFER_USAGE_STORAGE | COPIED); try {
		wrongOffsets(dev, copy, a, b);
	} finally { b.close(); } } finally { a.close(); } } finally { copy.close(); }
}

void wrongSizesBound(GPUDevice dev, GPUComputePipeline copy, GPUBuffer a, GPUBuffer b) {
	wrong("binding over the program's limit", () => copyAt(dev, copy, 0, a, 0, b));
	wrong("the end of the same buffer", () => copyAt(dev, copy, 0, a, 3072, b));
}

void wrongBindingSizes(GPUDevice other, Kernels k) {
	GPUComputePipeline copy = other.createComputePipeline(k.copy); try {
	GPUBuffer a = other.createBuffer(4096, BUFFER_USAGE_STORAGE); try {
	GPUBuffer b = other.createBuffer(1024, BUFFER_USAGE_STORAGE); try {
		wrongSizesBound(other, copy, a, b);
	} finally { b.close(); } } finally { a.close(); } } finally { copy.close(); }
}

void wrongFetches(Canvas c, GPURenderPipeline pipe, GPUBuffer indexes) {
	wrong("vertex buffer in slot 99", () => drawWith(c, pipe, (GPUCommandEncoder enc) => enc.setVertexBuffer(99, c.corners.id)));
	wrong("vertex buffer from byte 2", () => drawWith(c, pipe, (GPUCommandEncoder enc) => enc.setVertexBuffer(0, c.corners.id, 2)));
	wrong("index buffer from byte 2", () => drawWith(c, pipe, (GPUCommandEncoder enc) => enc.setIndexBuffer(indexes.id, offset = 2)));
	wrong("viewport from depth 2", () => drawWith(c, pipe, (GPUCommandEncoder enc) => enc.setViewport(Rect(0.0, 0.0, 8.0, 8.0), 2.0)));
	wrong("indexed draw without indexes", () => drawWith(c, pipe, (GPUCommandEncoder enc) => {
		c.bind(enc);
		enc.drawIndexed(3);
	}));
}

void biasedLines(Canvas c, GPURenderPipeline lines) {
	wrong("depth bias set for lines", () => drawWith(c, lines, (GPUCommandEncoder enc) => {
		c.bind(enc);
		enc.setDepthBias(DepthBias(4.0));
		enc.draw(2);
	}));
	wrong("lines without a depth bias", () => drawWith(c, lines, (GPUCommandEncoder enc) => {
		c.bind(enc);
		enc.setDepthBias(DepthBias(0.0));
		enc.draw(2);
	}));
}

void passWith(GPUDevice other, GPUTexture a, GPUTexture b) {
	wrong("pass of 16 bytes for a sample", () => emptyPass(other, RenderPassDesc([cleared(a, 0.0)])));
	wrong("pass of 32 bytes for a sample", () => emptyPass(other, RenderPassDesc([cleared(a, 0.0), cleared(b, 0.0)])));
}

void widePass(GPUDevice other) {
	GPUTexture a = square(other, GPUFormat.RGBA32Float); try {
	GPUTexture b = square(other, GPUFormat.RGBA32Float); try {
		passWith(other, a, b);
	} finally { b.close(); } } finally { a.close(); }
}

/// Calls in a state of the encoder that doesn't take them.
void wrongOrder(Canvas c, GPURenderPipeline pipe) {
	wrong("draw outside a pass", () => c.dev.createCommandEncoder().draw(3));
	wrong("draw without a pipeline", () => {
		GPUCommandEncoder enc = c.begin();
		enc.draw(3);
		c.end(enc);
	});
	wrong("pass inside a pass", () => c.begin().beginComputePass());
	wrong("dispatch in a render pass", () => c.begin().dispatch(1));
	wrong("copy in a render pass", () => c.begin().copyBufferToBuffer(c.corners.id, 0, c.columns.id, 0, 4));
	wrong("commands of an open pass", () => {
		GPUCommandBuffer made = c.begin().finish();
	});
}

ColorAttachmentDesc resolved(GPUTexture from, GPUTexture to) {
	return ColorAttachmentDesc(from.id, resolveTargetId = to.id);
}

void wrongAttachments(GPUDevice dev, GPUTexture plain, GPUTexture next, GPUTexture samples, GPUTexture more) {
	wrong("mip level 1 of one", () => emptyPass(dev, RenderPassDesc([ColorAttachmentDesc(plain.id, mipLevel = 1)])));
	wrong("layer 1 of one", () => emptyPass(dev, RenderPassDesc([ColorAttachmentDesc(plain.id, arrayLayer = 1)])));
	wrong("clear color that is no number", () => emptyPass(dev, RenderPassDesc([ColorAttachmentDesc(plain.id, clearColor = f64x4(Math.nan(), 0.0, 0.0, 1.0))])));
	wrong("the same for a simple pass", () => {
		GPUCommandEncoder enc = dev.createCommandEncoder();
		enc.beginRenderPass(ColorAttachmentDesc(plain.id, clearColor = f64x4(0.0, Math.nan(), 0.0, 1.0)));
		enc.endRenderPass();
		dev.queue.submit(enc.finish());
	});
	wrong("one sample beside four", () => emptyPass(dev, RenderPassDesc([cleared(plain, 0.0), cleared(samples, 0.0)])));
	wrong("resolve of one sample", () => emptyPass(dev, RenderPassDesc([resolved(plain, next)])));
	wrong("resolve into four samples", () => emptyPass(dev, RenderPassDesc([resolved(samples, more)])));
}

void wrongCopyUses(GPUDevice dev, GPUBuffer from, GPUBuffer to, GPUTexture plain, GPUTexture samples, GPUTexture depth, GPUTexture depths) {
	wrong("copy without COPY_SRC", () => copyBytes(dev, to, 0, to, 128, 4));
	wrong("copy without COPY_DST", () => copyBytes(dev, from, 0, from, 128, 4));
	wrong("samples to a buffer", () => {
		GPUCommandEncoder enc = dev.createCommandEncoder();
		enc.copyTextureToBuffer(TextureRegion(samples.id, 0, 0, 1, 1), BufferRows(to.id, 0, 256));
		dev.queue.submit(enc.finish());
	});
	wrong("part of a depth texture", () => copyWidth(dev, depth, depths, 4));
	wrong("a whole depth texture", () => copyWidth(dev, depth, depths, N));
	wrong("samples to one sample", () => copyWidth(dev, samples, plain, N));
	wrong("texture onto itself", () => copyWidth(dev, plain, plain, N));
}

void copyWidth(GPUDevice dev, GPUTexture from, GPUTexture to, i32 width) {
	GPUCommandEncoder enc = dev.createCommandEncoder();
	enc.copyTextureToTexture(TextureRegion(from.id, 0, 0, width, N), TextureRegion(to.id, 0, 0, width, N));
	dev.queue.submit(enc.finish());
}

/// The channels of the first and the last pixel after a pass that only clears the second mip level of the second layer, to the color that the
/// texture names.
void clearedTo(GPUDevice dev, GPUFormat format, f64x4 color) {
	GPUTexture tex = dev.createTextureWithDesc(GPUTextureDesc(300, 40, format, DRAWN, GPUTextureDimension.D2Array, 2, 2, clearColor = color)); try {
		emptyPass(dev, RenderPassDesc([ColorAttachmentDesc(tex.id, clearColor = color, mipLevel = 1, arrayLayer = 1)]));
		MemoryRange<u8> texels = tex.readMipBytes(1, 1);
		i64 last = 19 * tex.mipRowPitch(1) + 149 * bytesPerPixel(format);
		Vector<string> channels = [];
		for (i64 at = 0; at < bytesPerPixel(format); at += 4) {
			u32 value = Bytes.readU32LE(texels, at);
			channels.push(format == GPUFormat.R32Sint ? f"{i32(value)}" : f"{value}");
			if (Bytes.readU32LE(texels, last + at) != value) {
				channels.push("and another at the end");
			}
		}
		Console.print(f"{webgpuFormatName(format)} cleared to {string.join(channels, ", ")}");
	} finally { tex.close(); }
}

/// A clear color has each whole number of a 32-bit format, also those that no `f32` holds.
void exactClears(GPUDevice dev) {
	clearedTo(dev, GPUFormat.R32Uint, f64x4(4294967295.0, 0.0, 0.0, 0.0));
	clearedTo(dev, GPUFormat.R32Uint, f64x4(16777217.0, 0.5, 0.0, 0.0));
	clearedTo(dev, GPUFormat.R32Uint, f64x4(5000000000.0, 0.0, 0.0, 0.0));
	clearedTo(dev, GPUFormat.R32Uint, f64x4(-1.0, 0.0, 0.0, 0.0));
	clearedTo(dev, GPUFormat.RG32Uint, f64x4(7.9, 3000000001.0, 0.0, 0.0));
	clearedTo(dev, GPUFormat.RGBA32Uint, f64x4(1.0, 2147483649.0, 3.0, 4294967294.0));
	clearedTo(dev, GPUFormat.R32Sint, f64x4(-16777217.0, 0.0, 0.0, 0.0));
	clearedTo(dev, GPUFormat.R32Sint, f64x4(2147483647.0, 0.0, 0.0, 0.0));
	clearedTo(dev, GPUFormat.R32Sint, f64x4(-3000000000.0, 0.0, 0.0, 0.0));
	// Not every phone draws whole numbers with several samples.
	bool has = dev.formatSupport(GPUFormat.R32Uint).hasSamples(4);
	promised("samples cleared to 2^24", has, () => clearSamples(dev, 16777216.0));
	promised("samples cleared to 2^24 + 1", false, () => clearSamples(dev, 16777217.0));
}

void clearSamples(GPUDevice dev, f64 value) {
	GPUTexture samples = square(dev, GPUFormat.R32Uint, 4); try {
		emptyPass(dev, RenderPassDesc([ColorAttachmentDesc(samples.id, clearColor = f64x4(value, 0.0, 0.0, 0.0))]));
	} finally { samples.close(); }
}

GPUTexture square(GPUDevice dev, GPUFormat format, i32 samples = 1) {
	return dev.createTextureWithDesc(GPUTextureDesc(N, N, format, TEXTURE_USAGE_RENDER_TARGET | COPY_BOTH, sampleCount = samples));
}

void wrongTargets(GPUDevice dev) {
	GPUTexture plain = square(dev, GPUFormat.RGBA8Unorm); try {
	GPUTexture next = square(dev, GPUFormat.RGBA8Unorm); try {
	GPUTexture samples = square(dev, GPUFormat.RGBA8Unorm, 4); try {
	GPUTexture more = square(dev, GPUFormat.RGBA8Unorm, 4); try {
	GPUTexture depth = square(dev, GPUFormat.D32Float); try {
	GPUTexture depths = square(dev, GPUFormat.D32Float); try {
	GPUBuffer from = dev.createBuffer(256, BUFFER_USAGE_COPY_SRC); try {
	GPUBuffer to = dev.createBuffer(256, BUFFER_USAGE_COPY_DST); try {
		wrongAttachments(dev, plain, next, samples, more);
		wrongCopyUses(dev, from, to, plain, samples, depth, depths);
	} finally { to.close(); } } finally { from.close(); } } finally { depths.close(); } } finally { depth.close(); }
	} finally { more.close(); } } finally { samples.close(); } } finally { next.close(); } } finally { plain.close(); }
}

void runValues(GPUDevice dev, GPUDevice other, Kernels k) {
	wrongTextureValues(dev, other);
	wrongStates(dev, k);
	wrongBindings(dev, k);
	wrongBindingSizes(other, k);
	Canvas c = Canvas(dev); try {
	GPURenderPipeline pipe = pulledPipeline(dev, k, GPUTopology.TriangleList, 1); try {
	GPURenderPipeline lines = pulledPipeline(dev, k, GPUTopology.LineList, 1); try {
	GPUBuffer indexes = dev.createBuffer(256, BUFFER_USAGE_INDEX); try {
		wrongFetches(c, pipe, indexes);
		biasedLines(c, lines);
		wrongOrder(c, pipe);
	} finally { indexes.close(); } } finally { lines.close(); } } finally { pipe.close(); } } finally { c.close(); }
	wrongTargets(dev);
	exactClears(dev);
	widePass(other);
}
"""

# What every device prints.
VALUES_EXPECTED = [
    "texture without a width: InvalidArgumentError",
    "texture over the program's limit: InvalidArgumentError",
    "size includes all samples: true",
    "samples over the program's limit: InvalidArgumentError",
    "six mip levels of 16 pixels: InvalidArgumentError",
    "mip levels with samples: InvalidArgumentError",
    "samples that a shader stores: InvalidArgumentError",
    "cube with 5 faces: InvalidArgumentError",
    "texture without a mip level: InvalidArgumentError",
    "texture without a layer: InvalidArgumentError",
    "one dimension with a height: InvalidArgumentError",
    "texture to clear to a depth of 2: InvalidArgumentError",
    "texture to clear to a color that is no number: InvalidArgumentError",
    "sampler from level 4 to 2: InvalidArgumentError",
    "swapchain without a width: InvalidArgumentError",
    "swapchain of integers: InvalidArgumentError",
    "color format as depth: InvalidArgumentError",
    "depth format as color: InvalidArgumentError",
    "write mask of 16: InvalidArgumentError",
    "nine color targets: InvalidArgumentError",
    "vertex layout in slot 99: InvalidArgumentError",
    "buffer in slot 99: IndexError",
    "buffer from byte 2: InvalidArgumentError",
    "buffer from its end: IndexError",
    "write past the end: IndexError",
    "read past the end: IndexError",
    "binding over the program's limit: InvalidArgumentError",
    "the end of the same buffer: no error",
    "vertex buffer in slot 99: IndexError",
    "vertex buffer from byte 2: InvalidArgumentError",
    "index buffer from byte 2: InvalidArgumentError",
    "viewport from depth 2: InvalidArgumentError",
    "indexed draw without indexes: StateError",
    "depth bias set for lines: InvalidArgumentError",
    "lines without a depth bias: no error",
    "draw outside a pass: StateError",
    "draw without a pipeline: StateError",
    "pass inside a pass: StateError",
    "dispatch in a render pass: StateError",
    "copy in a render pass: StateError",
    "commands of an open pass: StateError",
    "mip level 1 of one: IndexError",
    "layer 1 of one: IndexError",
    "clear color that is no number: InvalidArgumentError",
    "the same for a simple pass: InvalidArgumentError",
    "one sample beside four: InvalidArgumentError",
    "resolve of one sample: InvalidArgumentError",
    "resolve into four samples: InvalidArgumentError",
    "copy without COPY_SRC: InvalidArgumentError",
    "copy without COPY_DST: InvalidArgumentError",
    "samples to a buffer: InvalidArgumentError",
    "part of a depth texture: InvalidArgumentError",
    "a whole depth texture: no error",
    "samples to one sample: InvalidArgumentError",
    "texture onto itself: InvalidArgumentError",
    "r32uint cleared to 4294967295",
    "r32uint cleared to 16777217",
    "r32uint cleared to 4294967295",
    "r32uint cleared to 0",
    "rg32uint cleared to 7, 3000000001",
    "rgba32uint cleared to 1, 2147483649, 3, 4294967294",
    "r32sint cleared to -16777217",
    "r32sint cleared to 2147483647",
    "r32sint cleared to -2147483648",
    "pass of 16 bytes for a sample: no error",
    "pass of 32 bytes for a sample: InvalidArgumentError",
]
