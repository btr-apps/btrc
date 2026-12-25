"""Wrong values for test_stdlib_gpu_rules.py: sizes, offsets, slots and formats that WebGPU refuses too."""

from __future__ import annotations

# Goes after `CALLS_SRC` of gpu_rule_calls.py, in the same program.
VALUES_SRC = """
void makeWith(GpuDevice dev, GpuTextureDesc desc) {
	dev.createTextureWithDesc(desc).close();
}

void wrongTextureValues(GpuDevice dev, GpuDevice other) {
	wrong("texture without a width", () => makeWith(dev, GpuTextureDesc(0, 8, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED)));
	wrong("texture over the program's limit", () => makeWith(other, GpuTextureDesc(65, 8, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED)));
	wrong("samples over the program's limit", () => makeWith(other, GpuTextureDesc(32, 16, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, sampleCount = 4)));
	wrong("six mip levels of 16 pixels", () => makeWith(dev, GpuTextureDesc(16, 16, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED, mipLevels = 6)));
	wrong("mip levels with samples", () => makeWith(dev, GpuTextureDesc(16, 16, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, mipLevels = 2, sampleCount = 4)));
	wrong("samples that a shader stores", () => makeWith(dev, GpuTextureDesc(16, 16, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_STORAGE, sampleCount = 4)));
	wrong("cube with 5 faces", () => makeWith(dev, GpuTextureDesc(16, 16, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED, GpuTextureDimension.Cube, depthOrArrayLayers = 5)));
	wrong("texture without a mip level", () => makeWith(dev, GpuTextureDesc(16, 16, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED, mipLevels = 0)));
	wrong("texture without a layer", () => makeWith(dev, GpuTextureDesc(16, 16, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED, depthOrArrayLayers = 0)));
	wrong("one dimension with a height", () => makeWith(dev, GpuTextureDesc(16, 2, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED, GpuTextureDimension.D1)));
	wrong("sampler from level 4 to 2", () => dev.createSamplerFromDesc(SamplerDesc(lodMinClamp = 4.0, lodMaxClamp = 2.0)).close());
	wrong("swapchain without a width", () => dev.createSwapchain(SwapchainDesc(0, N, 60.0)).close());
	wrong("swapchain of integers", () => dev.createSwapchain(SwapchainDesc(N, N, 60.0, GpuFormat.R32Uint)).close());
}

void wrongStates(GpuDevice dev, Kernels k) {
	Vector<ColorTargetState> plain = [ColorTargetState()];
	wrong("color format as depth", () => pipelineWith(dev, k, pulledLayouts(), pulledAttributes(), plain, GpuTopology.TriangleList, DepthStencilState(GpuFormat.RGBA8Unorm)));
	wrong("depth format as color", () => pipelineWith(dev, k, pulledLayouts(), pulledAttributes(), [ColorTargetState(GpuFormat.D32Float)]));
	wrong("write mask of 16", () => pipelineWith(dev, k, pulledLayouts(), pulledAttributes(), [ColorTargetState(writeMask = 16)]));
	wrong("nine color targets", () => {
		Vector<ColorTargetState> nine = [];
		nine.resize(9, ColorTargetState(GpuFormat.R8Unorm));
		pipelineWith(dev, k, pulledLayouts(), pulledAttributes(), nine);
	});
	wrong("vertex layout in slot 99", () => pipelineWith(dev, k, [VertexBufferLayoutDesc(99, 8)], [], plain));
}

void copyAt(GpuDevice dev, GpuComputePipeline copy, i32 slot, GpuBuffer src, i64 offset, GpuBuffer dst) {
	GpuCommandEncoder enc = dev.createCommandEncoder();
	enc.beginComputePass();
	enc.setComputePipeline(copy.id);
	enc.bindBuffer(slot, src.id, offset);
	enc.bindBuffer(1, dst.id);
	enc.dispatch(1);
	enc.endComputePass();
	dev.queue.submit(enc.finish());
}

void wrongOffsets(GpuDevice dev, GpuComputePipeline copy, GpuBuffer a, GpuBuffer b) {
	wrong("buffer in slot 99", () => copyAt(dev, copy, 99, a, 0, b));
	wrong("buffer from byte 2", () => copyAt(dev, copy, 0, a, 2, b));
	wrong("buffer from its end", () => copyAt(dev, copy, 0, a, a.byteLength, b));
	wrong("write past the end", () => a.writeBytes(a.byteLength - 1, MemoryRange.allocate<u8>(2)));
	wrong("read past the end", () => {
		MemoryRange<u8> read = a.readBytes(a.byteLength - 1, 2);
	});
}

void wrongBindings(GpuDevice dev, Kernels k) {
	GpuComputePipeline copy = dev.createComputePipelineFromShader(k.copy); try {
	GpuBuffer a = dev.createBuffer(4096, BUFFER_USAGE_STORAGE | COPIED); try {
	GpuBuffer b = dev.createBuffer(4096, BUFFER_USAGE_STORAGE | COPIED); try {
		wrongOffsets(dev, copy, a, b);
	} finally { b.close(); } } finally { a.close(); } } finally { copy.close(); }
}

void wrongSizesBound(GpuDevice dev, GpuComputePipeline copy, GpuBuffer a, GpuBuffer b) {
	wrong("binding over the program's limit", () => copyAt(dev, copy, 0, a, 0, b));
	wrong("the end of the same buffer", () => copyAt(dev, copy, 0, a, 3072, b));
}

void wrongBindingSizes(GpuDevice other, Kernels k) {
	GpuComputePipeline copy = other.createComputePipelineFromShader(k.copy); try {
	GpuBuffer a = other.createBuffer(4096, BUFFER_USAGE_STORAGE); try {
	GpuBuffer b = other.createBuffer(1024, BUFFER_USAGE_STORAGE); try {
		wrongSizesBound(other, copy, a, b);
	} finally { b.close(); } } finally { a.close(); } } finally { copy.close(); }
}

void wrongFetches(Canvas c, GpuRenderPipeline pipe, GpuBuffer indexes) {
	wrong("vertex buffer in slot 99", () => drawWith(c, pipe, (GpuCommandEncoder enc) => enc.setVertexBuffer(99, c.corners.id)));
	wrong("vertex buffer from byte 2", () => drawWith(c, pipe, (GpuCommandEncoder enc) => enc.setVertexBuffer(0, c.corners.id, 2)));
	wrong("index buffer from byte 2", () => drawWith(c, pipe, (GpuCommandEncoder enc) => enc.setIndexBuffer(indexes.id, offset = 2)));
	wrong("viewport from depth 2", () => drawWith(c, pipe, (GpuCommandEncoder enc) => enc.setViewport(Rect(0.0, 0.0, 8.0, 8.0), 2.0)));
	wrong("indexed draw without indexes", () => drawWith(c, pipe, (GpuCommandEncoder enc) => {
		c.bind(enc);
		enc.drawIndexed(3);
	}));
}

void biasedLines(Canvas c, GpuRenderPipeline lines) {
	wrong("depth bias set for lines", () => drawWith(c, lines, (GpuCommandEncoder enc) => {
		c.bind(enc);
		enc.setDepthBias(DepthBias(4.0));
		enc.draw(2);
	}));
	wrong("lines without a depth bias", () => drawWith(c, lines, (GpuCommandEncoder enc) => {
		c.bind(enc);
		enc.setDepthBias(DepthBias(0.0));
		enc.draw(2);
	}));
}

void passWith(GpuDevice other, GpuTexture a, GpuTexture b) {
	wrong("pass of 16 bytes for a sample", () => emptyPass(other, RenderPassDesc([cleared(a, 0.0)])));
	wrong("pass of 32 bytes for a sample", () => emptyPass(other, RenderPassDesc([cleared(a, 0.0), cleared(b, 0.0)])));
}

void widePass(GpuDevice other) {
	GpuTexture a = square(other, GpuFormat.RGBA32Float); try {
	GpuTexture b = square(other, GpuFormat.RGBA32Float); try {
		passWith(other, a, b);
	} finally { b.close(); } } finally { a.close(); }
}

/// Calls in a state of the encoder that doesn't take them.
void wrongOrder(Canvas c, GpuRenderPipeline pipe) {
	wrong("draw outside a pass", () => c.dev.createCommandEncoder().draw(3));
	wrong("draw without a pipeline", () => {
		GpuCommandEncoder enc = c.begin();
		enc.draw(3);
		c.end(enc);
	});
	wrong("pass inside a pass", () => c.begin().beginComputePass());
	wrong("dispatch in a render pass", () => c.begin().dispatch(1));
	wrong("copy in a render pass", () => c.begin().copyBufferToBuffer(c.corners.id, 0, c.columns.id, 0, 4));
	wrong("commands of an open pass", () => {
		GpuCommandBuffer made = c.begin().finish();
	});
}

ColorAttachmentDesc resolved(GpuTexture from, GpuTexture to) {
	return ColorAttachmentDesc(from.id, resolveTargetId = to.id);
}

void wrongAttachments(GpuDevice dev, GpuTexture plain, GpuTexture next, GpuTexture samples, GpuTexture more) {
	wrong("mip level 1 of one", () => emptyPass(dev, RenderPassDesc([ColorAttachmentDesc(plain.id, mipLevel = 1)])));
	wrong("layer 1 of one", () => emptyPass(dev, RenderPassDesc([ColorAttachmentDesc(plain.id, arrayLayer = 1)])));
	wrong("clear color that is no number", () => emptyPass(dev, RenderPassDesc([ColorAttachmentDesc(plain.id, clearColor = f32x4(f32(Math.nan()), 0.0, 0.0, 1.0))])));
	wrong("the same for a simple pass", () => {
		GpuCommandEncoder enc = dev.createCommandEncoder();
		enc.beginRenderPass(ColorAttachmentDesc(plain.id, clearColor = f32x4(0.0, f32(Math.nan()), 0.0, 1.0)));
		enc.endRenderPass();
		dev.queue.submit(enc.finish());
	});
	wrong("one sample beside four", () => emptyPass(dev, RenderPassDesc([cleared(plain, 0.0), cleared(samples, 0.0)])));
	wrong("resolve of one sample", () => emptyPass(dev, RenderPassDesc([resolved(plain, next)])));
	wrong("resolve into four samples", () => emptyPass(dev, RenderPassDesc([resolved(samples, more)])));
}

void wrongCopyUses(GpuDevice dev, GpuBuffer from, GpuBuffer to, GpuTexture plain, GpuTexture samples, GpuTexture depth, GpuTexture depths) {
	wrong("copy without COPY_SRC", () => copyBytes(dev, to, 0, to, 128, 4));
	wrong("copy without COPY_DST", () => copyBytes(dev, from, 0, from, 128, 4));
	wrong("samples to a buffer", () => {
		GpuCommandEncoder enc = dev.createCommandEncoder();
		enc.copyTextureToBuffer(TextureRegion(samples.id, 0, 0, 1, 1), BufferRows(to.id, 0, 256));
		dev.queue.submit(enc.finish());
	});
	wrong("part of a depth texture", () => copyWidth(dev, depth, depths, 4));
	wrong("a whole depth texture", () => copyWidth(dev, depth, depths, N));
	wrong("samples to one sample", () => copyWidth(dev, samples, plain, N));
	wrong("texture onto itself", () => copyWidth(dev, plain, plain, N));
}

void copyWidth(GpuDevice dev, GpuTexture from, GpuTexture to, i32 width) {
	GpuCommandEncoder enc = dev.createCommandEncoder();
	enc.copyTextureToTexture(TextureRegion(from.id, 0, 0, width, N), TextureRegion(to.id, 0, 0, width, N));
	dev.queue.submit(enc.finish());
}

GpuTexture square(GpuDevice dev, GpuFormat format, i32 samples = 1) {
	return dev.createTextureWithDesc(GpuTextureDesc(N, N, format, TEXTURE_USAGE_RENDER_TARGET | COPY_BOTH, sampleCount = samples));
}

void wrongTargets(GpuDevice dev) {
	GpuTexture plain = square(dev, GpuFormat.RGBA8Unorm); try {
	GpuTexture next = square(dev, GpuFormat.RGBA8Unorm); try {
	GpuTexture samples = square(dev, GpuFormat.RGBA8Unorm, 4); try {
	GpuTexture more = square(dev, GpuFormat.RGBA8Unorm, 4); try {
	GpuTexture depth = square(dev, GpuFormat.D32Float); try {
	GpuTexture depths = square(dev, GpuFormat.D32Float); try {
	GpuBuffer from = dev.createBuffer(256, BUFFER_USAGE_COPY_SRC); try {
	GpuBuffer to = dev.createBuffer(256, BUFFER_USAGE_COPY_DST); try {
		wrongAttachments(dev, plain, next, samples, more);
		wrongCopyUses(dev, from, to, plain, samples, depth, depths);
	} finally { to.close(); } } finally { from.close(); } } finally { depths.close(); } } finally { depth.close(); }
	} finally { more.close(); } } finally { samples.close(); } } finally { next.close(); } } finally { plain.close(); }
}

void runValues(GpuDevice dev, GpuDevice other, Kernels k) {
	wrongTextureValues(dev, other);
	wrongStates(dev, k);
	wrongBindings(dev, k);
	wrongBindingSizes(other, k);
	Canvas c = Canvas(dev); try {
	GpuRenderPipeline pipe = pulledPipeline(dev, k, GpuTopology.TriangleList, 1); try {
	GpuRenderPipeline lines = pulledPipeline(dev, k, GpuTopology.LineList, 1); try {
	GpuBuffer indexes = dev.createBuffer(256, BUFFER_USAGE_INDEX); try {
		wrongFetches(c, pipe, indexes);
		biasedLines(c, lines);
		wrongOrder(c, pipe);
	} finally { indexes.close(); } } finally { lines.close(); } } finally { pipe.close(); } } finally { c.close(); }
	wrongTargets(dev);
	widePass(other);
}
"""

# What every device prints.
VALUES_EXPECTED = [
    "texture without a width: InvalidArgumentError",
    "texture over the program's limit: InvalidArgumentError",
    "samples over the program's limit: InvalidArgumentError",
    "six mip levels of 16 pixels: InvalidArgumentError",
    "mip levels with samples: InvalidArgumentError",
    "samples that a shader stores: InvalidArgumentError",
    "cube with 5 faces: InvalidArgumentError",
    "texture without a mip level: InvalidArgumentError",
    "texture without a layer: InvalidArgumentError",
    "one dimension with a height: InvalidArgumentError",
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
    "pass of 16 bytes for a sample: no error",
    "pass of 32 bytes for a sample: InvalidArgumentError",
]
