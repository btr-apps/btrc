// W3C WebGPU WebIDL surface for `Library.GPU.RawWebGpu` (target = "web").
// Exposed in both Window and DedicatedWorker contexts without forcing `@ui` on `IGpuBackend`.

namespace WebGPU {
	Promise<GPUAdapter?> requestAdapter(DOMString powerPreference);
	GPUCanvasContext? getCanvasContext(unsigned long long canvasHandle);
	GPURenderPipelineDesc newRenderPipelineDesc(DOMString label, GPUShaderModule vertexModule, DOMString vertexEntry, GPUShaderModule? fragmentModule, DOMString fragmentEntry, DOMString topology, DOMString cullMode, DOMString frontFace, unsigned long sampleCount);
	GPUComputePipelineDesc newComputePipelineDesc(DOMString label, GPUShaderModule module, DOMString entryPoint);
	GPURenderPassDesc newRenderPassDesc();
	GPUBindGroupBuilder newBindGroupBuilder(DOMString label);
};

interface GPUAdapter {
	readonly attribute DOMString name;
	readonly attribute DOMString vendor;
	readonly attribute boolean isUnifiedMemory;
	readonly attribute unsigned long long maxBufferSize;
	Promise<GPUDevice?> requestDevice(DOMString label);
};

interface GPUDevice {
	readonly attribute GPUQueue queue;
	GPUBuffer createBuffer(unsigned long long size, unsigned long usage, boolean mappedAtCreation, DOMString label);
	GPUTexture createTexture(unsigned long width, unsigned long height, unsigned long depthOrArrayLayers, unsigned long mipLevelCount, unsigned long sampleCount, DOMString dimension, DOMString format, unsigned long usage, DOMString label);
	GPUSampler createSampler(DOMString addressModeU, DOMString addressModeV, DOMString addressModeW, DOMString magFilter, DOMString minFilter, DOMString mipmapFilter, float lodMinClamp, float lodMaxClamp, DOMString compare, unsigned long maxAnisotropy, DOMString label);
	GPUShaderModule createShaderModule(DOMString code, DOMString label);
	GPURenderPipeline createRenderPipeline(GPURenderPipelineDesc desc);
	GPUComputePipeline createComputePipeline(GPUComputePipelineDesc desc);
	GPUBindGroup createBindGroup(GPUBindGroupBuilder builder);
	GPUCommandEncoder createCommandEncoder(DOMString label);
	undefined destroy();
};

interface GPUQueue {
	undefined writeBuffer(GPUBuffer buffer, unsigned long long bufferOffset, Uint8Array data, unsigned long long dataOffset, unsigned long long size);
	undefined writeTexture(GPUTexture texture, unsigned long mipLevel, unsigned long originX, unsigned long originY, unsigned long originZ, Uint8Array data, unsigned long bytesPerRow, unsigned long rowsPerImage, unsigned long width, unsigned long height, unsigned long depthOrArrayLayers);
	undefined submit(GPUCommandBuffer commandBuffer);
	Promise<undefined> onSubmittedWorkDone();
};

interface GPUBuffer {
	readonly attribute unsigned long long size;
	readonly attribute unsigned long usage;
	Promise<undefined> mapAsync(unsigned long mode, unsigned long long offset, unsigned long long size);
	undefined readMappedRange(unsigned long long offset, Uint8Array dst);
	undefined writeMappedRange(unsigned long long offset, Uint8Array src);
	undefined unmap();
	undefined destroy();
};

interface GPUTexture {
	readonly attribute unsigned long width;
	readonly attribute unsigned long height;
	readonly attribute unsigned long depthOrArrayLayers;
	readonly attribute unsigned long mipLevelCount;
	readonly attribute unsigned long sampleCount;
	GPUTextureView createView(DOMString format, DOMString dimension, unsigned long baseMipLevel, unsigned long mipLevelCount, unsigned long baseArrayLayer, unsigned long arrayLayerCount, DOMString aspect);
	undefined destroy();
};

interface GPUTextureView {
	readonly attribute DOMString label;
};

interface GPUSampler {
	readonly attribute DOMString label;
};

interface GPUShaderModule {
	readonly attribute DOMString label;
};

interface GPURenderPipelineDesc {
	undefined addVertexBuffer(unsigned long slot, unsigned long long arrayStride, DOMString stepMode);
	undefined addVertexAttribute(unsigned long slot, unsigned long shaderLocation, unsigned long long offset, DOMString format);
	undefined addColorTarget(DOMString format, boolean blendEnabled, DOMString srcColor, DOMString dstColor, DOMString colorOp, DOMString srcAlpha, DOMString dstAlpha, DOMString alphaOp, unsigned long writeMask);
	undefined setDepthStencil(DOMString format, boolean depthWriteEnabled, DOMString depthCompare, DOMString frontCompare, DOMString frontFailOp, DOMString frontDepthFailOp, DOMString frontPassOp, DOMString backCompare, DOMString backFailOp, DOMString backDepthFailOp, DOMString backPassOp, unsigned long stencilReadMask, unsigned long stencilWriteMask, long depthBias, float depthBiasSlopeScale, float depthBiasClamp);
	undefined setConstant(DOMString stage, DOMString key, double value);
};

interface GPURenderPipeline {
	readonly attribute DOMString label;
};

interface GPUComputePipelineDesc {
	undefined setConstant(DOMString key, double value);
};

interface GPUComputePipeline {
	readonly attribute DOMString label;
};

interface GPUBindGroupBuilder {
	undefined addBuffer(unsigned long binding, GPUBuffer buffer, unsigned long long offset, unsigned long long size);
	undefined addTextureView(unsigned long binding, GPUTextureView view);
	undefined addSampler(unsigned long binding, GPUSampler sampler);
};

interface GPUBindGroup {
	readonly attribute DOMString label;
};

interface GPURenderPassDesc {
	undefined addColorAttachment(GPUTextureView view, GPUTextureView? resolveTarget, DOMString loadOp, DOMString storeOp, double clearR, double clearG, double clearB, double clearA);
	undefined setDepthStencilAttachment(GPUTextureView view, DOMString depthLoadOp, DOMString depthStoreOp, float depthClearValue, DOMString stencilLoadOp, DOMString stencilStoreOp, unsigned long stencilClearValue, boolean hasStencil);
};

interface GPUCommandEncoder {
	GPURenderPassEncoder beginRenderPass(GPURenderPassDesc desc);
	GPUComputePassEncoder beginComputePass(DOMString label);
	undefined copyBufferToBuffer(GPUBuffer source, unsigned long long sourceOffset, GPUBuffer destination, unsigned long long destinationOffset, unsigned long long size);
	undefined copyBufferToTexture(GPUBuffer source, unsigned long long offset, unsigned long bytesPerRow, unsigned long rowsPerImage, GPUTexture destination, unsigned long mipLevel, unsigned long originX, unsigned long originY, unsigned long originZ, unsigned long width, unsigned long height, unsigned long depthOrArrayLayers);
	undefined copyTextureToBuffer(GPUTexture source, unsigned long mipLevel, unsigned long originX, unsigned long originY, unsigned long originZ, GPUBuffer destination, unsigned long long offset, unsigned long bytesPerRow, unsigned long rowsPerImage, unsigned long width, unsigned long height, unsigned long depthOrArrayLayers);
	undefined copyTextureToTexture(GPUTexture source, unsigned long srcMipLevel, unsigned long srcX, unsigned long srcY, unsigned long srcZ, GPUTexture destination, unsigned long dstMipLevel, unsigned long dstX, unsigned long dstY, unsigned long dstZ, unsigned long width, unsigned long height, unsigned long depthOrArrayLayers);
	GPUCommandBuffer finish(DOMString label);
};

interface GPURenderPassEncoder {
	undefined setPipeline(GPURenderPipeline pipeline);
	undefined setBindGroup(unsigned long index, GPUBindGroup bindGroup);
	undefined setVertexBuffer(unsigned long slot, GPUBuffer buffer, unsigned long long offset, unsigned long long size);
	undefined setIndexBuffer(GPUBuffer buffer, DOMString indexFormat, unsigned long long offset, unsigned long long size);
	undefined setViewport(float x, float y, float width, float height, float minDepth, float maxDepth);
	undefined setScissorRect(unsigned long x, unsigned long y, unsigned long width, unsigned long height);
	undefined setBlendConstant(double r, double g, double b, double a);
	undefined setStencilReference(unsigned long reference);
	undefined draw(unsigned long vertexCount, unsigned long instanceCount, unsigned long firstVertex, unsigned long firstInstance);
	undefined drawIndexed(unsigned long indexCount, unsigned long instanceCount, unsigned long firstIndex, long baseVertex, unsigned long firstInstance);
	undefined end();
};

interface GPUComputePassEncoder {
	undefined setPipeline(GPUComputePipeline pipeline);
	undefined setBindGroup(unsigned long index, GPUBindGroup bindGroup);
	undefined dispatchWorkgroups(unsigned long workgroupCountX, unsigned long workgroupCountY, unsigned long workgroupCountZ);
	undefined end();
};

interface GPUCommandBuffer {
	readonly attribute DOMString label;
};

interface GPUCanvasContext {
	undefined configure(GPUDevice device, DOMString format, unsigned long usage, DOMString colorSpace, DOMString alphaMode, unsigned long width, unsigned long height);
	GPUTexture? getCurrentTexture();
	undefined unconfigure();
};
