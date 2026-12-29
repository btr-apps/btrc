// W3C WebGPU Web IDL declarations for `Library.GPU.RawWebGPU` (https://www.w3.org/TR/webgpu/).

typedef unsigned long GPUFlagsConstant;
typedef unsigned long GPUBufferUsageFlags;
typedef unsigned long GPUTextureUsageFlags;
typedef unsigned long GPUShaderStageFlags;
typedef unsigned long GPUMapModeFlags;
typedef unsigned long GPUColorWriteFlags;
typedef unsigned long GPUIndex32;
typedef unsigned long GPUSize32;
typedef unsigned long long GPUSize64;
typedef unsigned long GPUIntegerCoordinate;
typedef long GPUSignedOffset32;
typedef double GPUPipelineConstantValue;
typedef unsigned long GPUSampleMask;
typedef unsigned long GPUStencilValue;
typedef long GPUDepthBias;

namespace GPUBufferUsage {
  const GPUFlagsConstant MAP_READ      = 0x0001;
  const GPUFlagsConstant MAP_WRITE     = 0x0002;
  const GPUFlagsConstant COPY_SRC      = 0x0004;
  const GPUFlagsConstant COPY_DST      = 0x0008;
  const GPUFlagsConstant INDEX         = 0x0010;
  const GPUFlagsConstant VERTEX        = 0x0020;
  const GPUFlagsConstant UNIFORM       = 0x0040;
  const GPUFlagsConstant STORAGE       = 0x0080;
  const GPUFlagsConstant INDIRECT      = 0x0100;
  const GPUFlagsConstant QUERY_RESOLVE = 0x0200;
};

namespace GPUTextureUsage {
  const GPUFlagsConstant COPY_SRC          = 0x01;
  const GPUFlagsConstant COPY_DST          = 0x02;
  const GPUFlagsConstant TEXTURE_BINDING   = 0x04;
  const GPUFlagsConstant STORAGE_BINDING   = 0x08;
  const GPUFlagsConstant RENDER_ATTACHMENT = 0x10;
};

namespace GPUShaderStage {
  const GPUFlagsConstant VERTEX   = 0x1;
  const GPUFlagsConstant FRAGMENT = 0x2;
  const GPUFlagsConstant COMPUTE  = 0x4;
};

namespace GPUMapMode {
  const GPUFlagsConstant READ  = 0x0001;
  const GPUFlagsConstant WRITE = 0x0002;
};

namespace GPUColorWrite {
  const GPUFlagsConstant RED   = 0x1;
  const GPUFlagsConstant GREEN = 0x2;
  const GPUFlagsConstant BLUE  = 0x4;
  const GPUFlagsConstant ALPHA = 0x8;
  const GPUFlagsConstant ALL   = 0xF;
};

dictionary GPUObjectDescriptorBase {
  USVString label = "";
};

dictionary GPUColorDict {
  required double r;
  required double g;
  required double b;
  required double a;
};

dictionary GPUOrigin3DDict {
  GPUIntegerCoordinate x = 0;
  GPUIntegerCoordinate y = 0;
  GPUIntegerCoordinate z = 0;
};

dictionary GPUExtent3DDict {
  required GPUIntegerCoordinate width;
  GPUIntegerCoordinate height = 1;
  GPUIntegerCoordinate depthOrArrayLayers = 1;
};

dictionary GPURequestAdapterOptions {
  DOMString powerPreference;
  boolean forceFallbackAdapter = false;
};

dictionary GPUDeviceDescriptor : GPUObjectDescriptorBase {
  sequence<DOMString> requiredFeatures = [];
  record<DOMString, GPUSize64> requiredLimits;
};

dictionary GPUBufferDescriptor : GPUObjectDescriptorBase {
  required GPUSize64 size;
  required GPUBufferUsageFlags usage;
  boolean mappedAtCreation = false;
};

dictionary GPUTextureDescriptor : GPUObjectDescriptorBase {
  required GPUExtent3DDict size;
  GPUIntegerCoordinate mipLevelCount = 1;
  GPUSize32 sampleCount = 1;
  DOMString dimension = "2d";
  required DOMString format;
  required GPUTextureUsageFlags usage;
  sequence<DOMString> viewFormats = [];
};

dictionary GPUTextureViewDescriptor : GPUObjectDescriptorBase {
  DOMString format;
  DOMString dimension;
  DOMString aspect = "all";
  GPUIntegerCoordinate baseMipLevel = 0;
  GPUIntegerCoordinate mipLevelCount;
  GPUIntegerCoordinate baseArrayLayer = 0;
  GPUIntegerCoordinate arrayLayerCount;
};

dictionary GPUSamplerDescriptor : GPUObjectDescriptorBase {
  DOMString addressModeU = "clamp-to-edge";
  DOMString addressModeV = "clamp-to-edge";
  DOMString addressModeW = "clamp-to-edge";
  DOMString magFilter = "nearest";
  DOMString minFilter = "nearest";
  DOMString mipmapFilter = "nearest";
  float lodMinClamp = 0;
  float lodMaxClamp = 32;
  DOMString compare;
  unsigned short maxAnisotropy = 1;
};

dictionary GPUBufferBindingLayout {
  DOMString type = "uniform";
  boolean hasDynamicOffset = false;
  GPUSize64 minBindingSize = 0;
};

dictionary GPUSamplerBindingLayout {
  DOMString type = "filtering";
};

dictionary GPUTextureBindingLayout {
  DOMString sampleType = "float";
  DOMString viewDimension = "2d";
  boolean multisampled = false;
};

dictionary GPUStorageTextureBindingLayout {
  DOMString access = "write-only";
  required DOMString format;
  DOMString viewDimension = "2d";
};

dictionary GPUBindGroupLayoutEntry {
  required GPUIndex32 binding;
  required GPUShaderStageFlags visibility;
  GPUBufferBindingLayout buffer;
  GPUSamplerBindingLayout sampler;
  GPUTextureBindingLayout texture;
  GPUStorageTextureBindingLayout storageTexture;
};

dictionary GPUBindGroupLayoutDescriptor : GPUObjectDescriptorBase {
  required sequence<GPUBindGroupLayoutEntry> entries;
};

dictionary GPUPipelineLayoutDescriptor : GPUObjectDescriptorBase {
  required sequence<GPUBindGroupLayout?> bindGroupLayouts;
};

dictionary GPUBufferBinding {
  required GPUBuffer buffer;
  GPUSize64 offset = 0;
  GPUSize64 size;
};

typedef (GPUSampler or GPUTextureView or GPUBufferBinding) GPUBindingResource;

dictionary GPUBindGroupEntry {
  required GPUIndex32 binding;
  required GPUBindingResource resource;
};

dictionary GPUBindGroupDescriptor : GPUObjectDescriptorBase {
  required GPUBindGroupLayout layout;
  required sequence<GPUBindGroupEntry> entries;
};

dictionary GPUShaderModuleDescriptor : GPUObjectDescriptorBase {
  required USVString code;
};

dictionary GPUPipelineDescriptorBase : GPUObjectDescriptorBase {
  required GPUPipelineLayout layout;
};

dictionary GPUProgrammableStage {
  required GPUShaderModule module;
  USVString entryPoint;
  record<USVString, GPUPipelineConstantValue> constants;
};

dictionary GPUComputePipelineDescriptor : GPUPipelineDescriptorBase {
  required GPUProgrammableStage compute;
};

dictionary GPUVertexAttribute {
  required DOMString format;
  required GPUSize64 offset;
  required GPUIndex32 shaderLocation;
};

dictionary GPUVertexBufferLayout {
  required GPUSize64 arrayStride;
  DOMString stepMode = "vertex";
  required sequence<GPUVertexAttribute> attributes;
};

dictionary GPUVertexState : GPUProgrammableStage {
  sequence<GPUVertexBufferLayout?> buffers = [];
};

dictionary GPUPrimitiveState {
  DOMString topology = "triangle-list";
  DOMString stripIndexFormat;
  DOMString frontFace = "ccw";
  DOMString cullMode = "none";
  boolean unclippedDepth = false;
};

dictionary GPUStencilFaceState {
  DOMString compare = "always";
  DOMString failOp = "keep";
  DOMString depthFailOp = "keep";
  DOMString passOp = "keep";
};

dictionary GPUDepthStencilState {
  required DOMString format;
  boolean depthWriteEnabled;
  DOMString depthCompare;
  GPUStencilFaceState stencilFront;
  GPUStencilFaceState stencilBack;
  GPUStencilValue stencilReadMask = 0xFFFFFFFF;
  GPUStencilValue stencilWriteMask = 0xFFFFFFFF;
  GPUDepthBias depthBias = 0;
  float depthBiasSlopeScale = 0;
  float depthBiasClamp = 0;
};

dictionary GPUMultisampleState {
  GPUSize32 count = 1;
  GPUSampleMask mask = 0xFFFFFFFF;
  boolean alphaToCoverageEnabled = false;
};

dictionary GPUBlendComponent {
  DOMString operation = "add";
  DOMString srcFactor = "one";
  DOMString dstFactor = "zero";
};

dictionary GPUBlendState {
  required GPUBlendComponent color;
  required GPUBlendComponent alpha;
};

dictionary GPUColorTargetState {
  required DOMString format;
  GPUBlendState blend;
  GPUColorWriteFlags writeMask = 0xF;
};

dictionary GPUFragmentState : GPUProgrammableStage {
  required sequence<GPUColorTargetState?> targets;
};

dictionary GPURenderPipelineDescriptor : GPUPipelineDescriptorBase {
  required GPUVertexState vertex;
  GPUPrimitiveState primitive;
  GPUDepthStencilState depthStencil;
  GPUMultisampleState multisample;
  GPUFragmentState fragment;
};

dictionary GPUQuerySetDescriptor : GPUObjectDescriptorBase {
  required DOMString type;
  required GPUSize32 count;
};

dictionary GPURenderPassTimestampWrites {
  required GPUQuerySet querySet;
  GPUSize32 beginningOfPassWriteIndex;
  GPUSize32 endOfPassWriteIndex;
};

dictionary GPUComputePassTimestampWrites {
  required GPUQuerySet querySet;
  GPUSize32 beginningOfPassWriteIndex;
  GPUSize32 endOfPassWriteIndex;
};

dictionary GPUCommandEncoderDescriptor : GPUObjectDescriptorBase {
};

dictionary GPUCommandBufferDescriptor : GPUObjectDescriptorBase {
};

dictionary GPUComputePassDescriptor : GPUObjectDescriptorBase {
  GPUComputePassTimestampWrites timestampWrites;
};

dictionary GPURenderPassColorAttachment {
  required GPUTextureView view;
  GPUTextureView resolveTarget;
  GPUColorDict clearValue;
  required DOMString loadOp;
  required DOMString storeOp;
};

dictionary GPURenderPassDepthStencilAttachment {
  required GPUTextureView view;
  float depthClearValue;
  DOMString depthLoadOp;
  DOMString depthStoreOp;
  boolean depthReadOnly = false;
  GPUStencilValue stencilClearValue = 0;
  DOMString stencilLoadOp;
  DOMString stencilStoreOp;
  boolean stencilReadOnly = false;
};

dictionary GPURenderPassDescriptor : GPUObjectDescriptorBase {
  required sequence<GPURenderPassColorAttachment?> colorAttachments;
  GPURenderPassDepthStencilAttachment depthStencilAttachment;
  GPURenderPassTimestampWrites timestampWrites;
};

dictionary GPUTexelCopyBufferLayout {
  GPUSize64 offset = 0;
  GPUSize32 bytesPerRow;
  GPUSize32 rowsPerImage;
};

dictionary GPUTexelCopyBufferInfo : GPUTexelCopyBufferLayout {
  required GPUBuffer buffer;
};

dictionary GPUTexelCopyTextureInfo {
  required GPUTexture texture;
  GPUIntegerCoordinate mipLevel = 0;
  GPUOrigin3DDict origin;
  DOMString aspect = "all";
};

dictionary GPUCanvasConfiguration {
  required GPUDevice device;
  required DOMString format;
  GPUTextureUsageFlags usage = 0x10;
  DOMString colorSpace = "srgb";
  DOMString alphaMode = "opaque";
};

namespace Navigator {
  readonly attribute GPU? gpu;
};

interface GPU {
  Promise<GPUAdapter?> requestAdapter(optional GPURequestAdapterOptions options);
  DOMString getPreferredCanvasFormat();
};

interface GPUAdapterInfo {
  readonly attribute DOMString vendor;
  readonly attribute DOMString architecture;
  readonly attribute DOMString device;
  readonly attribute DOMString description;
};

interface GPUSupportedFeatures {
  boolean has(DOMString feature);
};

interface GPUSupportedLimits {
  readonly attribute unsigned long maxTextureDimension1D;
  readonly attribute unsigned long maxTextureDimension2D;
  readonly attribute unsigned long maxTextureDimension3D;
  readonly attribute unsigned long maxTextureArrayLayers;
  readonly attribute unsigned long maxBindGroups;
  readonly attribute unsigned long maxBindingsPerBindGroup;
  readonly attribute unsigned long maxDynamicUniformBuffersPerPipelineLayout;
  readonly attribute unsigned long maxDynamicStorageBuffersPerPipelineLayout;
  readonly attribute unsigned long maxSampledTexturesPerShaderStage;
  readonly attribute unsigned long maxSamplersPerShaderStage;
  readonly attribute unsigned long maxStorageBuffersPerShaderStage;
  readonly attribute unsigned long maxStorageTexturesPerShaderStage;
  readonly attribute unsigned long maxUniformBuffersPerShaderStage;
  readonly attribute unsigned long long maxUniformBufferBindingSize;
  readonly attribute unsigned long long maxStorageBufferBindingSize;
  readonly attribute unsigned long minUniformBufferOffsetAlignment;
  readonly attribute unsigned long minStorageBufferOffsetAlignment;
  readonly attribute unsigned long maxVertexBuffers;
  readonly attribute unsigned long long maxBufferSize;
  readonly attribute unsigned long maxVertexAttributes;
  readonly attribute unsigned long maxVertexBufferArrayStride;
  readonly attribute unsigned long maxColorAttachments;
  readonly attribute unsigned long maxColorAttachmentBytesPerSample;
  readonly attribute unsigned long maxComputeWorkgroupStorageSize;
  readonly attribute unsigned long maxComputeInvocationsPerWorkgroup;
  readonly attribute unsigned long maxComputeWorkgroupSizeX;
  readonly attribute unsigned long maxComputeWorkgroupSizeY;
  readonly attribute unsigned long maxComputeWorkgroupSizeZ;
  readonly attribute unsigned long maxComputeWorkgroupsPerDimension;
};

interface GPUAdapter {
  readonly attribute GPUSupportedFeatures features;
  readonly attribute GPUSupportedLimits limits;
  readonly attribute GPUAdapterInfo? info;
  Promise<GPUDevice> requestDevice(optional GPUDeviceDescriptor descriptor);
};

interface GPUError {
  readonly attribute DOMString message;
};

interface GPUDevice {
  readonly attribute GPUSupportedFeatures features;
  readonly attribute GPUSupportedLimits limits;
  readonly attribute GPUQueue queue;
  undefined destroy();
  GPUBuffer createBuffer(GPUBufferDescriptor descriptor);
  GPUTexture createTexture(GPUTextureDescriptor descriptor);
  GPUSampler createSampler(optional GPUSamplerDescriptor descriptor);
  GPUBindGroupLayout createBindGroupLayout(GPUBindGroupLayoutDescriptor descriptor);
  GPUPipelineLayout createPipelineLayout(GPUPipelineLayoutDescriptor descriptor);
  GPUBindGroup createBindGroup(GPUBindGroupDescriptor descriptor);
  GPUShaderModule createShaderModule(GPUShaderModuleDescriptor descriptor);
  GPUComputePipeline createComputePipeline(GPUComputePipelineDescriptor descriptor);
  GPURenderPipeline createRenderPipeline(GPURenderPipelineDescriptor descriptor);
  GPUQuerySet createQuerySet(GPUQuerySetDescriptor descriptor);
  GPUCommandEncoder createCommandEncoder(optional GPUCommandEncoderDescriptor descriptor);
  undefined pushErrorScope(DOMString filter);
  Promise<GPUError?> popErrorScope();
};

interface GPUQueue {
  undefined submit(sequence<GPUCommandBuffer> commandBuffers);
  Promise<undefined> onSubmittedWorkDone();
  undefined writeBuffer(GPUBuffer buffer, GPUSize64 bufferOffset, Uint8Array data, optional GPUSize64 dataOffset, optional GPUSize64 size);
  undefined writeTexture(GPUTexelCopyTextureInfo destination, Uint8Array data, GPUTexelCopyBufferLayout dataLayout, GPUExtent3DDict size);
};

interface GPUBuffer {
  readonly attribute GPUSize64 size;
  readonly attribute GPUBufferUsageFlags usage;
  readonly attribute DOMString mapState;
  Promise<undefined> mapAsync(GPUMapModeFlags mode, optional GPUSize64 offset, optional GPUSize64 size);
  ArrayBuffer getMappedRange(optional GPUSize64 offset, optional GPUSize64 size);
  undefined unmap();
  undefined destroy();
};

interface GPUTexture {
  GPUTextureView createView(optional GPUTextureViewDescriptor descriptor);
  undefined destroy();
  readonly attribute GPUIntegerCoordinate width;
  readonly attribute GPUIntegerCoordinate height;
  readonly attribute GPUIntegerCoordinate depthOrArrayLayers;
  readonly attribute GPUIntegerCoordinate mipLevelCount;
  readonly attribute GPUSize32 sampleCount;
  readonly attribute DOMString dimension;
  readonly attribute DOMString format;
  readonly attribute GPUTextureUsageFlags usage;
};

interface GPUTextureView {
};

interface GPUSampler {
};

interface GPUShaderModule {
};

interface GPUBindGroupLayout {
};

interface GPUPipelineLayout {
};

interface GPUBindGroup {
};

interface GPUComputePipeline {
  GPUBindGroupLayout getBindGroupLayout(unsigned long index);
};

interface GPURenderPipeline {
  GPUBindGroupLayout getBindGroupLayout(unsigned long index);
};

interface GPUQuerySet {
  undefined destroy();
  readonly attribute DOMString type;
  readonly attribute GPUSize32 count;
};

interface GPUCommandBuffer {
};

interface GPUCommandEncoder {
  GPURenderPassEncoder beginRenderPass(GPURenderPassDescriptor descriptor);
  GPUComputePassEncoder beginComputePass(optional GPUComputePassDescriptor descriptor);
  undefined copyBufferToBuffer(GPUBuffer source, GPUSize64 sourceOffset, GPUBuffer destination, GPUSize64 destinationOffset, GPUSize64 size);
  undefined copyBufferToTexture(GPUTexelCopyBufferInfo source, GPUTexelCopyTextureInfo destination, GPUExtent3DDict copySize);
  undefined copyTextureToBuffer(GPUTexelCopyTextureInfo source, GPUTexelCopyBufferInfo destination, GPUExtent3DDict copySize);
  undefined copyTextureToTexture(GPUTexelCopyTextureInfo source, GPUTexelCopyTextureInfo destination, GPUExtent3DDict copySize);
  undefined clearBuffer(GPUBuffer buffer, optional GPUSize64 offset, optional GPUSize64 size);
  undefined resolveQuerySet(GPUQuerySet querySet, GPUSize32 firstQuery, GPUSize32 queryCount, GPUBuffer destination, GPUSize64 destinationOffset);
  GPUCommandBuffer finish(optional GPUCommandBufferDescriptor descriptor);
};

interface GPUComputePassEncoder {
  undefined setPipeline(GPUComputePipeline pipeline);
  undefined setBindGroup(GPUIndex32 index, GPUBindGroup? bindGroup, optional sequence<GPUSize32> dynamicOffsets);
  undefined dispatchWorkgroups(GPUSize32 workgroupCountX, optional GPUSize32 workgroupCountY, optional GPUSize32 workgroupCountZ);
  undefined dispatchWorkgroupsIndirect(GPUBuffer indirectBuffer, GPUSize64 indirectOffset);
  undefined end();
};

interface GPURenderPassEncoder {
  undefined setPipeline(GPURenderPipeline pipeline);
  undefined setBindGroup(GPUIndex32 index, GPUBindGroup? bindGroup, optional sequence<GPUSize32> dynamicOffsets);
  undefined setIndexBuffer(GPUBuffer buffer, DOMString indexFormat, optional GPUSize64 offset, optional GPUSize64 size);
  undefined setVertexBuffer(GPUIndex32 slot, GPUBuffer? buffer, optional GPUSize64 offset, optional GPUSize64 size);
  undefined draw(GPUSize32 vertexCount, optional GPUSize32 instanceCount, optional GPUSize32 firstVertex, optional GPUSize32 firstInstance);
  undefined drawIndexed(GPUSize32 indexCount, optional GPUSize32 instanceCount, optional GPUSize32 firstIndex, optional GPUSignedOffset32 baseVertex, optional GPUSize32 firstInstance);
  undefined drawIndirect(GPUBuffer indirectBuffer, GPUSize64 indirectOffset);
  undefined drawIndexedIndirect(GPUBuffer indirectBuffer, GPUSize64 indirectOffset);
  undefined setViewport(float x, float y, float width, float height, float minDepth, float maxDepth);
  undefined setScissorRect(GPUIntegerCoordinate x, GPUIntegerCoordinate y, GPUIntegerCoordinate width, GPUIntegerCoordinate height);
  undefined setBlendConstant(GPUColorDict color);
  undefined setStencilReference(GPUStencilValue reference);
  undefined end();
};

interface GPUCanvasContext {
  undefined configure(GPUCanvasConfiguration configuration);
  undefined unconfigure();
  GPUTexture getCurrentTexture();
};
