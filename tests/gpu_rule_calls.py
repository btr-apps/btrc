"""More calls for test_stdlib_gpu_rules.py: what WebGPU refuses, and what a device does with descriptions that change."""

from __future__ import annotations

# Goes after `RULES_SRC` of gpu_rule_scenes.py, in the same program.
CALLS_SRC = """
void makeTexture(GPUDevice dev, GPUFormat format, u32 usage, GPUTextureDimension dimension, i32 layers = 1, i32 samples = 1) {
	i32 height = dimension == GPUTextureDimension.D1 ? 1 : 16;
	dev.createTextureWithDesc(GPUTextureDesc(16, height, format, usage, dimension, depthOrArrayLayers = layers, sampleCount = samples)).close();
}

void wrongDescriptions(GPUDevice dev) {
	wrong("depth in 3D", () => makeTexture(dev, GPUFormat.D32Float, TEXTURE_USAGE_RENDER_TARGET, GPUTextureDimension.D3, 4));
	wrong("depth in 1D", () => makeTexture(dev, GPUFormat.D32Float, TEXTURE_USAGE_SAMPLED, GPUTextureDimension.D1));
	wrong("depth in a cube", () => makeTexture(dev, GPUFormat.D32Float, TEXTURE_USAGE_RENDER_TARGET, GPUTextureDimension.Cube, 6));
	wrong("one dimension to draw into", () => makeTexture(dev, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, GPUTextureDimension.D1));
	wrong("samples that nothing draws", () => makeTexture(dev, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED, GPUTextureDimension.D2, 1, 4));
	wrong("texture without a usage", () => makeTexture(dev, GPUFormat.RGBA8Unorm, 0, GPUTextureDimension.D2));
	wrong("texture with an unknown usage", () => makeTexture(dev, GPUFormat.RGBA8Unorm, 32, GPUTextureDimension.D2));
	wrong("buffer without a usage", () => dev.createBuffer(16, 0).close());
	wrong("buffer with an unknown usage", () => dev.createBuffer(16, 256 | BUFFER_USAGE_COPY_SRC).close());
	wrong("anisotropy between nearest texels", () => dev.createSampler(SamplerDesc(GPUFilterMode.Nearest, GPUFilterMode.Nearest, GPUFilterMode.Nearest, maxAnisotropy = 4)).close());
	wrong("depth cleared to 2", () => {
		GPUTexture depth = dev.createTexture(N, N, GPUFormat.D32Float, TEXTURE_USAGE_RENDER_TARGET); try {
			emptyPass(dev, RenderPassDesc([], DepthStencilAttachmentDesc(depth.id, clearDepth = 2.0)));
		} finally { depth.close(); }
	});
}

void pipelineWith(GPUDevice dev, Kernels k, Vector<VertexBufferLayoutDesc> layouts, Vector<VertexAttributeDesc> attributes, Vector<ColorTargetState> targets, GPUTopology topology = GPUTopology.TriangleList, DepthStencilState? depth = null) {
	dev.createRenderPipeline(RenderPipelineDesc(k.pulled, k.shaded, colorTargets = targets, depthStencil = depth, vertexLayouts = layouts, vertexAttributes = attributes, topology = topology, label = "wrong")).close();
}

/// The vertex buffers and attributes that `pulled` reads.
Vector<VertexBufferLayoutDesc> pulledLayouts() {
	return [VertexBufferLayoutDesc(0, 8), VertexBufferLayoutDesc(1, 4, VertexStepMode.PerInstance), VertexBufferLayoutDesc(2, 4, VertexStepMode.PerInstance)];
}

Vector<VertexAttributeDesc> pulledAttributes(VertexFormat corner = VertexFormat.Float2, VertexFormat column = VertexFormat.Float) {
	return [attribute(0, corner), attribute(1, column), attribute(2, VertexFormat.Float)];
}

void wrongPipelines(GPUDevice dev, Kernels k) {
	Vector<ColorTargetState> plain = [ColorTargetState()];
	wrong("stride of 6", () => pipelineWith(dev, k, [VertexBufferLayoutDesc(0, 6)], [], plain));
	wrong("stride of 4096", () => pipelineWith(dev, k, [VertexBufferLayoutDesc(0, 4096)], [], plain));
	wrong("attribute at byte 2", () => pipelineWith(dev, k, pulledLayouts(), [VertexAttributeDesc(0, 0, 2, VertexFormat.Float)], plain));
	wrong("attribute past its stride", () => pipelineWith(dev, k, pulledLayouts(), pulledAttributes(VertexFormat.Float4), plain));
	wrong("one location twice", () => {
		Vector<VertexAttributeDesc> twice = pulledAttributes();
		twice.push(attribute(2, VertexFormat.Float));
		pipelineWith(dev, k, pulledLayouts(), twice, plain);
	});
	wrong("one buffer slot twice", () => {
		Vector<VertexBufferLayoutDesc> twice = pulledLayouts();
		twice.push(VertexBufferLayoutDesc(2, 4));
		pipelineWith(dev, k, twice, pulledAttributes(), plain);
	});
	wrong("attribute that isn't described", () => pipelineWith(dev, k, pulledLayouts(), [attribute(0, VertexFormat.Float2), attribute(1, VertexFormat.Float)], plain));
	wrong("integers for a float attribute", () => pipelineWith(dev, k, pulledLayouts(), pulledAttributes(VertexFormat.Float2, VertexFormat.Uint), plain));
	wrong("floats for an integer target", () => pipelineWith(dev, k, pulledLayouts(), pulledAttributes(), [ColorTargetState(GPUFormat.R32Uint)]));
	wrong("target without an output", () => pipelineWith(dev, k, pulledLayouts(), pulledAttributes(), [ColorTargetState(), ColorTargetState()]));
	ColorTargetState unwritten = ColorTargetState(writeMask = COLOR_WRITE_NONE);
	wrong("target that isn't written", () => pipelineWith(dev, k, pulledLayouts(), pulledAttributes(), [ColorTargetState(), unwritten]));
	wrong("depth bias on lines", () => pipelineWith(dev, k, pulledLayouts(), pulledAttributes(), plain, GPUTopology.LineList, DepthStencilState(GPUFormat.D32Float, depthWrite = true, depthBias = DepthBias(4.0))));
	wrong("stencil test without a stencil", () => pipelineWith(dev, k, pulledLayouts(), pulledAttributes(), plain, GPUTopology.TriangleList, DepthStencilState(GPUFormat.D32Float, depthWrite = true, stencilFront = StencilFaceState())));
}

/// A vertex buffer with a stride of 0: every instance has the shade of the first.
void strideOfNothing(Canvas c, Kernels k) {
	GPURenderPipeline pipe = c.dev.createRenderPipeline(RenderPipelineDesc(k.pulled, k.shaded, vertexLayouts = [VertexBufferLayoutDesc(0, 8), VertexBufferLayoutDesc(1, 4, VertexStepMode.PerInstance), VertexBufferLayoutDesc(2, 0, VertexStepMode.PerInstance)],
		vertexAttributes = pulledAttributes(),
		label = "still"
	)); try {
		drawWith(c, pipe, (GPUCommandEncoder enc) => {
			c.bind(enc);
			enc.draw(6, 8);
		});
		Console.print(f"stride of 0: {picture(c.color)}");
	} finally { pipe.close(); }
}

/// Three draws of one pass that start elsewhere. The last one takes vertexes 6 to 11 back to 0.
void drawStarts(Canvas c, GPURenderPipeline pipe, GPUBuffer indexes) {
	drawWith(c, pipe, (GPUCommandEncoder enc) => {
		enc.draw(6, 1, 0, 1);
		enc.draw(6, 1, 6, 4);
		enc.setIndexBuffer(indexes.id);
		enc.drawIndexed(6, 1, 0, -6, 6);
	});
	Console.print(f"three starts: {picture(c.color)}");
}

void startNumbers(Canvas c, ShaderModule numbered, ShaderModule shaded) {
	GPURenderPipeline pipe = c.dev.createRenderPipeline(RenderPipelineDesc(numbered, shaded, label = "starts")); try {
	GPUBuffer indexes = c.dev.createBuffer(24, BUFFER_USAGE_INDEX | BUFFER_USAGE_COPY_DST); try {
		MemoryRange<u8> list = MemoryRange.allocate<u8>(24);
		for (i64 i = 0; i < 6; i += 1) {
			Bytes.writeU32LE(list, i * 4, u32(i + 6));
		}
		indexes.writeBytes(0, list);
		drawStarts(c, pipe, indexes);
	} finally { indexes.close(); } } finally { pipe.close(); }
}

ColorAttachmentDesc cleared(GPUTexture to, f32 shade) {
	return ColorAttachmentDesc(to.id, clearColor = f64x4(shade, 0.0, 0.0, 1.0));
}

/// Two passes from one list, which is empty before they are submitted, and a command buffer whose encoder goes on.
void changedLists(GPUDevice dev) {
	GPUTexture a = dev.createTexture(N, N, GPUFormat.RGBA8Unorm, DRAWN); try {
	GPUTexture b = dev.createTexture(N, N, GPUFormat.RGBA8Unorm, DRAWN); try {
		GPUCommandEncoder enc = dev.createCommandEncoder();
		Vector<ColorAttachmentDesc> list = [cleared(a, 0.4)];
		enc.beginRenderPassWithDesc(RenderPassDesc(list));
		enc.endRenderPass();
		list[0] = cleared(b, 0.8);
		RenderPassDesc second = RenderPassDesc(list);
		enc.beginRenderPassWithDesc(second);
		enc.endRenderPass();
		list.clear();
		second.colorAttachments.clear();
		dev.queue.submit(enc.finish());
		Console.print(f"one list for two passes: {picture(a)} and {picture(b)}");
		wrong("pass without attachments", () => emptyPass(dev, second));

		enc.reset();
		enc.beginRenderPassWithDesc(RenderPassDesc([cleared(a, 0.2)]));
		enc.endRenderPass();
		GPUCommandBuffer first = enc.finish();
		enc.reset();
		enc.beginRenderPassWithDesc(RenderPassDesc([cleared(b, 0.6)]));
		enc.endRenderPass();
		GPUCommandBuffer later = enc.finish();
		dev.queue.submit(first);
		Console.print(f"after its encoder went on: {picture(a)} and {picture(b)}");
	} finally { b.close(); } } finally { a.close(); }
}

const i32 LARGEST = 2147483647;

void wrongRasterState(Canvas c, GPURenderPipeline pipe) {
	wrong("viewport far to the left", () => drawWith(c, pipe, (GPUCommandEncoder enc) => enc.setViewport(Rect(-1.0e30, 0.0, 8.0, 8.0))));
	wrong("viewport wider than a texture", () => drawWith(c, pipe, (GPUCommandEncoder enc) => enc.setViewport(Rect(0.0, 0.0, 1.0e9, 8.0))));
	wrong("viewport around the pass", () => drawWith(c, pipe, (GPUCommandEncoder enc) => enc.setViewport(Rect(-8.0, -8.0, 24.0, 24.0))));
	wrong("scissor past the edge", () => drawWith(c, pipe, (GPUCommandEncoder enc) => enc.setScissor(Rect(1.0, 0.0, f64(LARGEST), f64(LARGEST)))));
	wrong("scissor of the whole pass", () => drawWith(c, pipe, (GPUCommandEncoder enc) => enc.setScissor(Rect(0.0, 0.0, f64(N), f64(N)))));
	wrong("draw after the last vertex", () => drawWith(c, pipe, (GPUCommandEncoder enc) => {
		c.bind(enc);
		enc.draw(LARGEST, 1, LARGEST);
	}));
}

GPURenderPipeline mixedPipeline(GPUDevice dev, ShaderModule vertex, ShaderModule mixed) {
	return dev.createRenderPipeline(RenderPipelineDesc(vertex, mixed, label = "mixed"));
}

/// A block of two colors, which the shader adds: `second` has 16 bytes, or all 32.
void drawMixed(Canvas c, GPURenderPipeline pipe, Vector<f32> second) {
	drawWith(c, pipe, (GPUCommandEncoder enc) => {
		enc.setPushConstants(0, SHADER_STAGE_VERTEX, floats([2.0]));
		enc.setPushConstants(0, SHADER_STAGE_PIXEL, floats([0.2, 0.0, 0.0, 1.0, 0.4, 0.0, 0.0, 0.0]));
		enc.draw(6);
		enc.setPushConstants(0, SHADER_STAGE_VERTEX, floats([5.0]));
		enc.setPushConstants(0, SHADER_STAGE_PIXEL, floats(second));
		enc.draw(6);
	});
	Console.print(f"push constants of 32 bytes: {picture(c.color)}");
}

void drawTooFew(Canvas c, GPURenderPipeline pipe) {
	wrong("push constants of 16 bytes", () => drawMixed(c, pipe, [0.2, 0.0, 0.0, 1.0]));
}

void shortConstants(Canvas c, Kernels k) {
	GPURenderPipeline pipe = mixedPipeline(c.dev, k.placed, k.mixed); try {
		drawMixed(c, pipe, [0.4, 0.0, 0.0, 0.5, 0.4, 0.0, 0.0, 0.5]);
		drawTooFew(c, pipe);
	} finally { pipe.close(); }
}

/// Draws column 3 and column 5. Both stages have a uniform buffer in slot 0, each its own, and only the vertex shader gets
/// another one for the second draw.
void drawColumns(GPUCommandEncoder enc, GPUBuffer left, GPUBuffer right, GPUBuffer shade) {
	enc.bindBuffer(0, left.id, 0, SHADER_STAGE_VERTEX);
	enc.bindBuffer(0, shade.id, 0, SHADER_STAGE_PIXEL);
	enc.draw(6);
	enc.bindBuffer(0, right.id, 0, SHADER_STAGE_VERTEX);
	enc.draw(6);
}

void columns(Canvas c, GPURenderPipeline pipe, GPUBuffer left, GPUBuffer right, GPUBuffer shade) {
	left.writeBytes(0, floats([3.0]));
	right.writeBytes(0, floats([5.0]));
	shade.writeBytes(0, floats([0.6]));
	drawWith(c, pipe, (GPUCommandEncoder enc) => drawColumns(enc, left, right, shade));
	Console.print(f"buffers of each stage: {picture(c.color)}");
	// From 4 pixels left of the texture to the edge between its columns 3 and 4, and from its third row on.
	drawWith(c, pipe, (GPUCommandEncoder enc) => {
		enc.setScissor(Rect(-4.0, 1.6, 8.4, 1000.0));
		drawColumns(enc, left, right, shade);
	});
	Console.print(f"scissor over three edges: {picture(c.color)}");
}

void ownBuffers(Canvas c, ShaderModule placed, ShaderModule tinted, ShaderModule colors) {
	GPURenderPipeline own = c.dev.createRenderPipeline(RenderPipelineDesc(placed, tinted, label = "own")); try {
	GPURenderPipeline mixed = mixedPipeline(c.dev, placed, colors); try {
	GPUBuffer left = c.dev.createBuffer(256, BUFFER_USAGE_UNIFORM); try {
	GPUBuffer right = c.dev.createBuffer(256, BUFFER_USAGE_UNIFORM); try {
	GPUBuffer shade = c.dev.createBuffer(256, BUFFER_USAGE_UNIFORM); try {
		columns(c, own, left, right, shade);
		wrongStages(c, mixed, shade);
	} finally { shade.close(); } } finally { right.close(); } } finally { left.close(); } } finally { mixed.close(); } } finally { own.close(); }
}

void wrongStages(Canvas c, GPURenderPipeline pipe, GPUBuffer buffer) {
	wrong("buffer for the other stage", () => drawWith(c, pipe, (GPUCommandEncoder enc) => {
		enc.bindBuffer(0, buffer.id, 0, SHADER_STAGE_VERTEX);
		enc.draw(6);
	}));
	wrong("compute stage in a render pass", () => drawWith(c, pipe, (GPUCommandEncoder enc) => enc.bindBuffer(0, buffer.id, 0, SHADER_STAGE_COMPUTE)));
	wrong("buffer for no stage", () => drawWith(c, pipe, (GPUCommandEncoder enc) => enc.bindBuffer(0, buffer.id, 0, 0)));
	wrong("buffer for an unknown stage", () => drawWith(c, pipe, (GPUCommandEncoder enc) => enc.bindBuffer(0, buffer.id, 0, 9)));
}

void wrongCopySizes(GPUDevice dev, GPUBuffer a, GPUBuffer b, GPUTexture tex) {
	wrong("copy of 3 bytes", () => copyBytes(dev, a, 0, b, 0, 3));
	wrong("copy from byte 2", () => copyBytes(dev, a, 2, b, 0, 4));
	wrong("row pitch over 32 bits", () => {
		GPUCommandEncoder enc = dev.createCommandEncoder();
		enc.copyBufferToTexture(BufferRows(a.id, 0, 8589934592), TextureRegion(tex.id, 0, 0, N, 1));
		dev.queue.submit(enc.finish());
	});
}

void wrongSampleSizes(GPUDevice dev, GPUTexture wide, GPUTexture next) {
	wrong("16 bytes for a sample", () => emptyPass(dev, RenderPassDesc([cleared(wide, 0.0)])));
	wrong("32 bytes for a sample", () => emptyPass(dev, RenderPassDesc([cleared(wide, 0.0), cleared(next, 0.0)])));
}

void wrongSizes(GPUDevice dev, GPUDevice other) {
	GPUBuffer a = dev.createBuffer(256, COPIED); try {
	GPUBuffer b = dev.createBuffer(256, COPIED); try {
	GPUTexture tex = dev.createTexture(N, N, GPUFormat.RGBA8Unorm, DRAWN | TEXTURE_USAGE_COPY_DST); try {
		wrongCopySizes(dev, a, b, tex);
	} finally { tex.close(); } } finally { b.close(); } } finally { a.close(); }
	GPUTexture wide = other.createTexture(N, N, GPUFormat.RGBA32Float, TEXTURE_USAGE_RENDER_TARGET); try {
	GPUTexture next = other.createTexture(N, N, GPUFormat.RGBA32Float, TEXTURE_USAGE_RENDER_TARGET); try {
		wrongSampleSizes(other, wide, next);
	} finally { next.close(); } } finally { wide.close(); }
}

void paintFrom(GPUDevice dev, GPUComputePipeline paint, GPUTexture to, GPUTextureDesc from) {
	GPUTexture other = dev.createTextureWithDesc(from); try {
		paintTexture(dev, paint, to, other);
	} finally { other.close(); }
}

/// Textures that aren't what the shader takes them for: one of 2D, with one sample, of floats.
void wrongTextureShapes(GPUDevice dev, GPUComputePipeline paint, GPUTexture to, GPUTexture otherFormat) {
	wrong("plain texture", () => paintFrom(dev, paint, to, GPUTextureDesc(N, N, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED)));
	wrong("layers for a plain texture", () => paintFrom(dev, paint, to, GPUTextureDesc(N, N, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED, GPUTextureDimension.D2Array, depthOrArrayLayers = 2)));
	wrong("3D for a plain texture", () => paintFrom(dev, paint, to, GPUTextureDesc(N, N, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED, GPUTextureDimension.D3, depthOrArrayLayers = 2)));
	wrong("integers for a plain texture", () => paintFrom(dev, paint, to, GPUTextureDesc(N, N, GPUFormat.R32Uint, TEXTURE_USAGE_SAMPLED)));
	wrong("samples for a plain texture", () => paintFrom(dev, paint, to, GPUTextureDesc(N, N, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_RENDER_TARGET, sampleCount = 4)));
	wrong("storage of another format", () => paintFrom(dev, paint, otherFormat, GPUTextureDesc(N, N, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED)));
}

void wrongShapes(GPUDevice dev, Kernels k) {
	GPUComputePipeline paint = dev.createComputePipeline(k.paint); try {
	GPUTexture to = dev.createTexture(N, N, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_STORAGE); try {
	GPUTexture otherFormat = dev.createTexture(N, N, GPUFormat.R32Float, TEXTURE_USAGE_STORAGE); try {
		wrongTextureShapes(dev, paint, to, otherFormat);
	} finally { otherFormat.close(); } } finally { to.close(); } } finally { paint.close(); }
}

/// Compares what a device says that it can with what it does.
void promised(string name, bool can, Function<void()> run) {
	bool did = true;
	try {
		run();
	} catch (InvalidArgumentError e) {
		did = false;
	}
	if (did != can) {
		Console.print(f"{name}: {can} was promised, and {did} is true");
	}
}

void promisedFeatures(GPUDevice dev, Kernels k) {
	GPUFeatures can = dev.features;
	promised("mipmaps", true, () => {
		GPUTexture tex = dev.createTexture(N, N, GPUFormat.RGBA8Unorm, COPY_BOTH | TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_RENDER_TARGET, 2); try {
			GPUCommandEncoder enc = dev.createCommandEncoder();
			enc.generateMipmaps(tex.id);
			dev.queue.submit(enc.finish());
		} finally { tex.close(); }
	});
	promised("layers of several samples", can.multisampledArrays, () => makeTexture(dev, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, GPUTextureDimension.D2Array, 2, 4));
	promised("sampled layers of several samples", can.sampledMultisampledArrays, () => makeTexture(dev, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_RENDER_TARGET, GPUTextureDimension.D2Array, 2, 4));
	promised("border colors", can.borderColors, () => dev.createSampler(SamplerDesc(addressV = GPUAddressMode.ClampToBorder)).close());
	promised("specialization constants", can.specializationConstants, () => dev.createRenderPipeline(RenderPipelineDesc(k.pulled, k.shaded, vertexLayouts = pulledLayouts(), vertexAttributes = pulledAttributes(), specializationConstants = [ShaderSpecConstant.fromBool(7, true)],
		label = "special"
	)).close());
	promised("largest step rate", can.maxStepRate == LARGEST, () => pulledPipeline(dev, k, GPUTopology.TriangleList, LARGEST).close());
	Console.print("every promise was compared");
}

void needs(string what, bool can) {
	if (!can) {
		Console.print(f"every device was promised to have this, and this one hasn't: {what}");
	}
}

/// The software device refuses what some GPU can't do. So this device has to do at least what that one says.
void promisedEverywhere(GPUDevice dev) {
	GPUDevice other = GPUDevice.createSoftware(); try {
		for format in everyFormat() {
			GPUFormatSupport can = dev.formatSupport(format);
			GPUFormatSupport want = other.formatSupport(format);
			string name = webgpuFormatName(format);
			needs(f"{name} with the usages {want.usages & ~can.usages}", (want.usages & ~can.usages) == 0);
			needs(f"{name} with the sample counts {want.sampleCounts & ~can.sampleCounts}", (want.sampleCounts & ~can.sampleCounts) == 0);
			needs(f"filters for {name}", can.canFilter || !want.canFilter);
			needs(f"blending with {name}", can.canBlend || !want.canBlend);
			needs(f"resolving {name}", can.canResolve || !want.canResolve);
		}
		GPUFeatures has = dev.features;
		GPUFeatures wanted = other.features;
		needs("graphics", has.graphics || !wanted.graphics);
		needs("magFilter", has.magFilter || !wanted.magFilter);
		needs("comparisonSamplers", has.comparisonSamplers || !wanted.comparisonSamplers);
		needs("borderColors", has.borderColors || !wanted.borderColors);
		needs("stencilReferencePerFace", has.stencilReferencePerFace || !wanted.stencilReferencePerFace);
		needs("multisampledArrays", has.multisampledArrays || !wanted.multisampledArrays);
		needs("sampledMultisampledArrays", has.sampledMultisampledArrays || !wanted.sampledMultisampledArrays);
		needs("specializationConstants", has.specializationConstants || !wanted.specializationConstants);
		needs("depthBiasClamp", has.depthBiasClamp || !wanted.depthBiasClamp);
		needs("independentBlend", has.independentBlend || !wanted.independentBlend);
		needs("vertexStorageWrites", has.vertexStorageWrites || !wanted.vertexStorageWrites);
		needs("pixelStorageWrites", has.pixelStorageWrites || !wanted.pixelStorageWrites);
		needs("preservesNaN", has.preservesNaN || !wanted.preservesNaN);
		needs("maxStepRate", has.maxStepRate >= wanted.maxStepRate);
		GPULimits allows = dev.limits;
		GPULimits asked = other.limits;
		needs(f"maxBufferBytes {asked.maxBufferBytes}, not {allows.maxBufferBytes}", allows.maxBufferBytes >= asked.maxBufferBytes);
		needs(f"maxTextureDimension2D {asked.maxTextureDimension2D}, not {allows.maxTextureDimension2D}", allows.maxTextureDimension2D >= asked.maxTextureDimension2D);
		needs(f"maxTextureArrayLayers {asked.maxTextureArrayLayers}, not {allows.maxTextureArrayLayers}", allows.maxTextureArrayLayers >= asked.maxTextureArrayLayers);
		needs(f"maxBindGroups {asked.maxBindGroups}, not {allows.maxBindGroups}", allows.maxBindGroups >= asked.maxBindGroups);
		needs(f"maxVertexBuffers {asked.maxVertexBuffers}, not {allows.maxVertexBuffers}", allows.maxVertexBuffers >= asked.maxVertexBuffers);
		needs(f"maxComputeWorkgroupSizeX {asked.maxComputeWorkgroupSizeX}, not {allows.maxComputeWorkgroupSizeX}", allows.maxComputeWorkgroupSizeX >= asked.maxComputeWorkgroupSizeX);
		needs(f"maxComputeWorkgroupSizeY {asked.maxComputeWorkgroupSizeY}, not {allows.maxComputeWorkgroupSizeY}", allows.maxComputeWorkgroupSizeY >= asked.maxComputeWorkgroupSizeY);
		needs(f"maxComputeWorkgroupSizeZ {asked.maxComputeWorkgroupSizeZ}, not {allows.maxComputeWorkgroupSizeZ}", allows.maxComputeWorkgroupSizeZ >= asked.maxComputeWorkgroupSizeZ);
		needs(f"maxComputeInvocationsPerWorkgroup {asked.maxComputeInvocationsPerWorkgroup}, not {allows.maxComputeInvocationsPerWorkgroup}", allows.maxComputeInvocationsPerWorkgroup >= asked.maxComputeInvocationsPerWorkgroup);
		needs(f"maxComputeWorkgroupsPerDimension {asked.maxComputeWorkgroupsPerDimension}, not {allows.maxComputeWorkgroupsPerDimension}", allows.maxComputeWorkgroupsPerDimension >= asked.maxComputeWorkgroupsPerDimension);
		needs(f"maxColorAttachments {asked.maxColorAttachments}, not {allows.maxColorAttachments}", allows.maxColorAttachments >= asked.maxColorAttachments);
		needs(f"maxTextureDimension3D {asked.maxTextureDimension3D}, not {allows.maxTextureDimension3D}", allows.maxTextureDimension3D >= asked.maxTextureDimension3D);
		needs(f"maxStorageBuffersPerStage {asked.maxStorageBuffersPerStage}, not {allows.maxStorageBuffersPerStage}", allows.maxStorageBuffersPerStage >= asked.maxStorageBuffersPerStage);
		needs(f"maxStorageTexturesPerStage {asked.maxStorageTexturesPerStage}, not {allows.maxStorageTexturesPerStage}", allows.maxStorageTexturesPerStage >= asked.maxStorageTexturesPerStage);
		needs(f"maxUniformBufferBindingBytes {asked.maxUniformBufferBindingBytes}, not {allows.maxUniformBufferBindingBytes}", allows.maxUniformBufferBindingBytes >= asked.maxUniformBufferBindingBytes);
		needs(f"maxColorAttachmentBytesPerSample {asked.maxColorAttachmentBytesPerSample}, not {allows.maxColorAttachmentBytesPerSample}", allows.maxColorAttachmentBytesPerSample >= asked.maxColorAttachmentBytesPerSample);
		needs(f"maxStorageBufferBindingBytes {asked.maxStorageBufferBindingBytes}, not {allows.maxStorageBufferBindingBytes}", allows.maxStorageBufferBindingBytes >= asked.maxStorageBufferBindingBytes);
		needs(f"maxComputeWorkgroupStorageBytes {asked.maxComputeWorkgroupStorageBytes}, not {allows.maxComputeWorkgroupStorageBytes}", allows.maxComputeWorkgroupStorageBytes >= asked.maxComputeWorkgroupStorageBytes);
		needs(f"minUniformBufferOffsetAlignment {asked.minUniformBufferOffsetAlignment}, not {allows.minUniformBufferOffsetAlignment}", allows.minUniformBufferOffsetAlignment <= asked.minUniformBufferOffsetAlignment);
		needs(f"minStorageBufferOffsetAlignment {asked.minStorageBufferOffsetAlignment}, not {allows.minStorageBufferOffsetAlignment}", allows.minStorageBufferOffsetAlignment <= asked.minStorageBufferOffsetAlignment);
		needs(f"textureRowPitchAlignment {asked.textureRowPitchAlignment}, not {allows.textureRowPitchAlignment}", allows.textureRowPitchAlignment <= asked.textureRowPitchAlignment);
	} finally { other.close(); }
	Console.print("what every device can do was compared");
}

void promisedCommands(Canvas c, GPURenderPipeline pipe, GPUFeatures can) {
	promised("two stencil references", can.stencilReferencePerFace, () => drawWith(c, pipe, (GPUCommandEncoder enc) => enc.setStencilReference(1, 2)));
	promised("one stencil reference", true, () => drawWith(c, pipe, (GPUCommandEncoder enc) => enc.setStencilReference(1)));
	promised("clamp of the depth bias", can.depthBiasClamp, () => drawWith(c, pipe, (GPUCommandEncoder enc) => enc.setDepthBias(DepthBias(1.0, 0.0, 0.5))));
}

/// The commands of a frame that is only cleared.
GPUCommandBuffer clearFrame(GPUDevice dev, SwapchainFrame frame) {
	GPUCommandEncoder enc = dev.createCommandEncoder();
	enc.beginRenderPass(ColorAttachmentDesc(frame.textureId));
	enc.endRenderPass();
	return enc.finish();
}

/// Draws up to `count` frames, and returns how many were presented. The drawing of the first `failing` ones throws.
i32 drawFrames(GPUDevice dev, IGPUSwapchain chain, i32 count, i32 failing) {
	i32 shown = 0;
	i32 begun = 0;
	for (i32 n = 0; n < 1000 && shown < count; n += 1) {
		try {
			i64? ticket = dev.queue.drawFrame(chain, (GPUCommandEncoder enc, SwapchainFrame frame) => {
				begun += 1;
				enc.beginRenderPass(ColorAttachmentDesc(frame.textureId));
				if (begun <= failing) {
					throw StateError("the drawing failed");
				}
				enc.endRenderPass();
			});
			if (ticket == null) {
				dev.queue.waitIdle();
			} else {
				shown += 1;
			}
		} catch (StateError e) {}
	}
	return shown;
}

void wrongPresents(GPUDevice dev, IGPUSwapchain chain, SwapchainFrame held, IGPUSwapchain foreign, SwapchainFrame strange) {
	wrong("frame of another device", () => {
		dev.queue.submitAndPresent(clearFrame(dev, held), foreign, strange);
	});
	wrong("present for a ticket that nobody got", () => chain.present(held, 1000000));
	dev.queue.submitAndPresent(clearFrame(dev, held), chain, held);
}

void framesBeside(GPUDevice dev, IGPUSwapchain chain, GPUDevice other, IGPUSwapchain foreign) {
	Console.print(f"frames after 5 failed ones: {drawFrames(dev, chain, 6, 5)}");
	dev.queue.waitIdle();
	wrong("frame after work that isn't done", () => {
		chain.acquireNextDrawable(1000000);
	});
	SwapchainFrame? held = chain.acquireNextDrawable(dev.queue.poll());
	SwapchainFrame? strange = foreign.acquireNextDrawable(other.queue.poll());
	if (held == null || strange == null) {
		Console.print("no frame was free");
		return;
	}
	wrongPresents(dev, chain, held, foreign, strange);
	Console.print(f"frames after it: {drawFrames(dev, chain, 6, 0)} and {drawFrames(other, foreign, 6, 0)}");
}

/// Counts the frames that a swapchain gives out while the device has finished work that the queue hasn't heard of:
/// reading a texture waits for the device, and not through the queue.
void framesAfterReading(GPUDevice dev, IGPUSwapchain chain) {
	GPUTexture target = dev.createTexture(N, N, GPUFormat.RGBA8Unorm, DRAWN); try {
		i32 given = 0;
		for (i32 n = 0; n < 20; n += 1) {
			emptyPass(dev, RenderPassDesc([ColorAttachmentDesc(target.id)]));
			target.readMipBytes();
			SwapchainFrame? frame = chain.acquireNextDrawable();
			if (frame != null) {
				chain.cancel(frame);
				given += 1;
			}
		}
		Console.print(f"frames after reading a texture: {given}");
	} finally { target.close(); }
}

void wrongFrames(GPUDevice dev, GPUDevice other) {
	IGPUSwapchain chain = dev.createSwapchain(SwapchainDesc(N, N)); try {
	IGPUSwapchain foreign = other.createSwapchain(SwapchainDesc(N, N)); try {
		framesBeside(dev, chain, other, foreign);
		dev.queue.waitIdle();
		framesAfterReading(dev, chain);
	} finally { foreign.close(); } } finally { chain.close(); }
	wrong("wait for a ticket that nobody got", () => dev.queue.waitFor(1000000));
	wrong("wait with the fence for it", () => {
		dev.queue.fence.waitFor(1000000);
	});
}

/// In SPIR-V the shaders that take uniform buffers have different declarations from those that take push constants.
void runCalls(GPUDevice dev, GPUDevice other, Kernels k, ShaderModule? uniformPlaced = null, ShaderModule? uniformTinted = null) {
	Canvas c = Canvas(dev); try {
		wrongDescriptions(dev);
		wrongPipelines(dev, k);
		changedLists(dev);
		shortConstants(c, k);
		ownBuffers(c, uniformPlaced || k.placed, uniformTinted || k.tinted, k.mixed);
		GPURenderPipeline pipe = pulledPipeline(dev, k, GPUTopology.TriangleList, 1); try {
			wrongRasterState(c, pipe);
			promisedCommands(c, pipe, dev.features);
		} finally { pipe.close(); }
	} finally { c.close(); }
	wrongSizes(dev, other);
	wrongShapes(dev, k);
	promisedFeatures(dev, k);
	promisedEverywhere(dev);
	wrongFrames(dev, other);
}
"""

# What every device prints.
CALLS_EXPECTED = [
    "depth in 3D: InvalidArgumentError",
    "depth in 1D: InvalidArgumentError",
    "depth in a cube: no error",
    "one dimension to draw into: InvalidArgumentError",
    "samples that nothing draws: InvalidArgumentError",
    "texture without a usage: InvalidArgumentError",
    "texture with an unknown usage: InvalidArgumentError",
    "buffer without a usage: InvalidArgumentError",
    "buffer with an unknown usage: InvalidArgumentError",
    "anisotropy between nearest texels: InvalidArgumentError",
    "depth cleared to 2: InvalidArgumentError",
    "stride of 6: InvalidArgumentError",
    "stride of 4096: InvalidArgumentError",
    "attribute at byte 2: InvalidArgumentError",
    "attribute past its stride: InvalidArgumentError",
    "one location twice: InvalidArgumentError",
    "one buffer slot twice: InvalidArgumentError",
    "attribute that isn't described: InvalidArgumentError",
    "integers for a float attribute: InvalidArgumentError",
    "floats for an integer target: InvalidArgumentError",
    "target without an output: InvalidArgumentError",
    "target that isn't written: no error",
    "depth bias on lines: InvalidArgumentError",
    "stencil test without a stencil: InvalidArgumentError",
    f"one list for two passes: {'/'.join(['66666666'] * 8)} and {'/'.join(['cccccccc'] * 8)}",
    "pass without attachments: InvalidArgumentError",
    f"after its encoder went on: {'/'.join(['33333333'] * 8)} and {'/'.join(['cccccccc'] * 8)}",
    f"push constants of 32 bytes: {'/'.join(['00900c00'] * 8)}",
    "push constants of 16 bytes: InvalidArgumentError",
    f"buffers of each stage: {'/'.join(['00090900'] * 8)}",
    f"scissor over three edges: {'/'.join(['00000000'] * 2 + ['00090000'] * 6)}",
    "buffer for the other stage: StateError",
    "compute stage in a render pass: InvalidArgumentError",
    "buffer for no stage: InvalidArgumentError",
    "buffer for an unknown stage: InvalidArgumentError",
    "viewport far to the left: InvalidArgumentError",
    "viewport wider than a texture: InvalidArgumentError",
    "viewport around the pass: no error",
    "scissor past the edge: no error",
    "scissor of the whole pass: no error",
    "draw after the last vertex: IndexError",
    "copy of 3 bytes: InvalidArgumentError",
    "copy from byte 2: InvalidArgumentError",
    "row pitch over 32 bits: InvalidArgumentError",
    "16 bytes for a sample: no error",
    "32 bytes for a sample: InvalidArgumentError",
    "plain texture: no error",
    "layers for a plain texture: InvalidArgumentError",
    "3D for a plain texture: InvalidArgumentError",
    "integers for a plain texture: InvalidArgumentError",
    "samples for a plain texture: InvalidArgumentError",
    "storage of another format: InvalidArgumentError",
    "every promise was compared",
    "what every device can do was compared",
    "frames after 5 failed ones: 6",
    "frame after work that isn't done: InvalidArgumentError",
    "frame of another device: StateError",
    "present for a ticket that nobody got: InvalidArgumentError",
    "frames after it: 6 and 6",
    "frames after reading a texture: 20",
    "wait for a ticket that nobody got: InvalidArgumentError",
    "wait with the fence for it: InvalidArgumentError",
]

# Drawn on every device but Metal's, which can't make such a pipeline yet.
STRIDE_EXPECTED = f"stride of 0: {'/'.join(['33333333'] * 8)}"
STARTS_EXPECTED = f"three starts: {'/'.join(['0600c060'] * 8)}"
