"""Nothing undefined reaches a program: new textures and frames read as zeros on every device, at no cost where a pass or a copy
writes them whole, and what a pass gave away with `GPUStoreOp.DontCare` is an error to read.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_gpu_contents
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from gpu_expected import needs_gpu, no_gpu
from gpu_failing_driver import NO_BYTES_C, Changed, rebuild
from test_gpu_math import GpuCase
from test_stdlib_gpu_faults import vulkan_drivers, vulkan_layer
from test_stdlib_gpu_vk_d3d12 import build_d3d12_program, find_wine, find_zig_bin, run_windows_program
from test_stdlib_gpu_xplat import LANGUAGE, cross_target_sdkroot, find_vulkan_loader, make_gpu_app
from test_stdlib_gpu_xplat import build as program_builder

# Every barrier waits for nothing, as if none had been recorded, and still changes the layouts. 1 is the top of the pipe.
NO_WAITS = Changed("Library.GPU.RawVulkan", {"raw_vkCmdPipelineBarrier": """
	srcStageMask = 1;
	for (int64_t i = 0; i < pMemoryBarriers_len; i += 1) { ((VkMemoryBarrier *)pMemoryBarriers)[i].srcAccessMask = 0; }
	for (int64_t i = 0; i < pImageMemoryBarriers_len; i += 1) { ((VkImageMemoryBarrier *)pImageMemoryBarriers)[i].srcAccessMask = 0; }"""})

GONE = "has no content at mip level 0 of layer 0: a render pass gave it away with GPUStoreOp.DontCare, so store it there"

KERNELS = """/// Writes ones into the first texel of each workgroup of 8 x 8, and leaves the others.
@gpu(compute, workgroup = [8, 8, 1]) public void corners(WriteTexture2D<rgba32float> output) {
	u32x2 at = GPU.globalId().xy;
	if (at.x % 8 == 0 && at.y % 8 == 0) {
		store(output, at, f32x4(1.0));
	}
}
"""

PROGRAM = """import Contents.Kernels;
import Library.Core.Bytes.Bytes;
import Library.Core.Collections.Handle;
import Library.Core.Math;
import Library.Core.MemoryRange;
import Library.GPU.{Backend, CommandEncoder, Device, Format, Kernels, NativeDevice, PipelineDesc, Queue, RenderPassDesc, Settings, ShaderCalls, ShaderModule, SoftwareBackend, SoftwareCompute};

const u32 COPIED = TEXTURE_USAGE_COPY_SRC | TEXTURE_USAGE_COPY_DST;
const u32 DRAWN = COPIED | TEXTURE_USAGE_RENDER_TARGET;

/// How many bytes aren't zero.
i64 nonzero(const MemoryRange<u8> bytes) {
	i64 count = 0;
	for (i64 i = 0; i < bytes.length; i += 1) {
		count += bytes[i] != 0 ? 1 : 0;
	}
	return count;
}

void giveAway(GPUCommandEncoder encoder, Handle<GPUTexture> id) {
	encoder.beginRenderPass(ColorAttachmentDesc(id, storeOp = GPUStoreOp.DontCare));
	encoder.endRenderPass();
}

class Scenes {
	GPUDevice dev;
	ShaderCalls shaders;
	GPUBuffer ones;

	Scenes(GPUDevice dev) {
		self.dev = dev;
		self.shaders = ShaderCalls(dev);
		MemoryRange<u8> bytes = MemoryRange.allocate<u8>(1024 * 64);
		bytes.fill(0xEE);
		self.ones = dev.createBuffer(bytes.length, BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST);
		self.ones.writeBytes(0, bytes);
	}

	i64 submit(Function<void(GPUCommandEncoder)> record) {
		GPUCommandEncoder encoder = self.dev.createCommandEncoder();
		record(encoder);
		return self.dev.queue.submit(encoder.finish());
	}

	/// Fills all parts of a texture of this kind and closes it, so that the next one can get memory that isn't zero.
	void leaveBytes(GPUTextureDesc desc) {
		GPUTexture old = self.dev.createTextureWithDesc(desc); try {
			self.submit((encoder) => {
				for (i32 mip = 0; mip < desc.mipLevels; mip += 1) {
					i32 layers = desc.dimension == GPUTextureDimension.D3 ? Math.max(1, desc.depthOrArrayLayers >> mip) : desc.depthOrArrayLayers;
					for (i32 layer = 0; layer < layers; layer += 1) {
						if (isDepth(desc.format)) {
							encoder.beginRenderPassWithDesc(RenderPassDesc([], DepthStencilAttachmentDesc(old.id, clearDepth = 0.7, stencilLoadOp = GPULoadOp.Clear, stencilStoreOp = GPUStoreOp.Store, clearStencil = 0x5A, mipLevel = mip, arrayLayer = layer)));
							encoder.endRenderPass();
						} else if ((desc.usage & TEXTURE_USAGE_RENDER_TARGET) != 0) {
							encoder.beginRenderPass(ColorAttachmentDesc(old.id, clearColor = f64x4(0.7), mipLevel = mip, arrayLayer = layer));
							encoder.endRenderPass();
						} else {
							encoder.copyBufferToTexture(BufferRows(self.ones.id, 0, 1024), TextureRegion(old.id, 0, 0, Math.max(1, desc.width >> mip), Math.max(1, desc.height >> mip), mip, layer));
						}
					}
				}
			});
			self.dev.queue.waitIdle();
		} finally { old.close(); }
		self.dev.queue.waitIdle();
	}

	/// What commands copy out of one mip level and layer.
	MemoryRange<u8> copied(GPUTexture from, i32 mip = 0, i32 layer = 0) {
		i32 width = Math.max(1, from.width >> mip);
		i32 height = Math.max(1, from.height >> mip);
		i64 row = i64(width) * i64(bytesPerPixel(from.format));
		GPUBuffer to = self.dev.createBuffer(row * i64(height), BUFFER_USAGE_COPY_DST); try {
			self.submit((encoder) => encoder.copyTextureToBuffer(TextureRegion(from.id, 0, 0, width, height, mip, layer), BufferRows(to.id, 0, row)));
			MemoryRange<u8> bytes = MemoryRange.allocate<u8>(row * i64(height));
			to.readInto(0, bytes);
			return bytes;
		} finally { to.close(); }
	}

	void copies() {
		for format in [GPUFormat.RGBA8Unorm, GPUFormat.R32Float, GPUFormat.RGBA16Float, GPUFormat.R8Unorm] {
			for usage in [COPIED, DRAWN] {
				GPUTextureDesc desc = GPUTextureDesc(60, 33, format, usage);
				self.leaveBytes(desc);
				GPUTexture made = self.dev.createTextureWithDesc(desc); try {
					Console.print(f"new {webgpuFormatName(format)}: {nonzero(self.copied(made))} from commands, {nonzero(made.readMipBytes())} read");
				} finally { made.close(); }
			}
		}
	}

	/// All mip levels and layers, of which one was written.
	void parts() {
		for dimension in [GPUTextureDimension.D2Array, GPUTextureDimension.D3, GPUTextureDimension.Cube] {
			for usage in [COPIED, DRAWN] {
				GPUTextureDesc desc = GPUTextureDesc(32, 32, GPUFormat.RGBA8Unorm, usage, dimension, 3, 6);
				self.leaveBytes(desc);
				GPUTexture made = self.dev.createTextureWithDesc(desc); try {
					self.submit((encoder) => encoder.copyBufferToTexture(BufferRows(self.ones.id, 0, 1024), TextureRegion(made.id, 0, 0, 16, 16, 1, 2)));
					string found = "";
					for (i32 mip = 0; mip < 3; mip += 1) {
						i32 layers = dimension == GPUTextureDimension.D3 ? 6 >> mip : 6;
						for (i32 layer = 0; layer < layers; layer += 1) {
							i64 bytes = nonzero(self.copied(made, mip, layer));
							found += bytes == 0 ? "" : f" {bytes} in level {mip} of layer {layer}";
						}
					}
					Console.print(f"parts of {i32(dimension)}:{found}");
				} finally { made.close(); }
			}
		}
	}

	/// A rectangle in the middle, and rows from the top. The rest is zeros.
	void regions() {
		GPUTextureDesc desc = GPUTextureDesc(64, 64, GPUFormat.RGBA8Unorm, COPIED);
		self.leaveBytes(desc);
		GPUTexture made = self.dev.createTextureWithDesc(desc); try {
			self.submit((encoder) => encoder.copyBufferToTexture(BufferRows(self.ones.id, 0, 1024), TextureRegion(made.id, 8, 8, 16, 4)));
			Console.print(f"a rectangle: {nonzero(self.copied(made))}");
		} finally { made.close(); }
		self.leaveBytes(desc);
		GPUTexture half = self.dev.createTextureWithDesc(desc); try {
			self.submit((encoder) => encoder.copyBufferToTexture(BufferRows(self.ones.id, 0, 1024), TextureRegion(half.id, 0, 0, 64, 16)));
			Console.print(f"rows read back: {nonzero(half.readMipBytes())}");
			self.submit((encoder) => encoder.copyBufferToTexture(BufferRows(self.ones.id, 0, 1024), TextureRegion(half.id, 0, 16, 64, 16)));
			Console.print(f"rows: {nonzero(self.copied(half))}");
		} finally { half.close(); }
	}

	/// Attachments that a pass loads, with one sample and with four, and depth and stencil.
	void loads() {
		GPUTextureDesc one = GPUTextureDesc(48, 48, GPUFormat.RGBA8Unorm, DRAWN);
		self.leaveBytes(one);
		GPUTexture color = self.dev.createTextureWithDesc(one); try {
			self.submit((encoder) => { encoder.beginRenderPass(ColorAttachmentDesc(color.id, GPULoadOp.Load)); encoder.endRenderPass(); });
			Console.print(f"a loaded attachment: {nonzero(color.readMipBytes())}");
		} finally { color.close(); }
		GPUTextureDesc four = GPUTextureDesc(48, 48, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, sampleCount = 4);
		self.leaveBytes(four);
		GPUTexture samples = self.dev.createTextureWithDesc(four); try {
		GPUTexture resolved = self.dev.createTextureWithDesc(one); try {
			self.submit((encoder) => { encoder.beginRenderPass(ColorAttachmentDesc(samples.id, GPULoadOp.Load, GPUStoreOp.DontCare, resolveTargetId = resolved.id)); encoder.endRenderPass(); });
			Console.print(f"loaded samples: {nonzero(resolved.readMipBytes())}");
		} finally { resolved.close(); } } finally { samples.close(); }
		for format in [GPUFormat.D32Float, GPUFormat.D32FloatStencil8] {
			GPUTextureDesc deep = GPUTextureDesc(48, 48, format, TEXTURE_USAGE_RENDER_TARGET);
			self.leaveBytes(deep);
			GPUTexture depth = self.dev.createTextureWithDesc(deep); try {
				self.submit((encoder) => { encoder.beginRenderPassWithDesc(RenderPassDesc([], DepthStencilAttachmentDesc(depth.id, GPULoadOp.Load, stencilLoadOp = GPULoadOp.Load, stencilStoreOp = GPUStoreOp.Store))); encoder.endRenderPass(); });
				Console.print(f"a loaded {webgpuFormatName(format)}: {nonzero(depth.readMipBytes())}");
				// The stencil values are given away, and read as zeros. The depth of 1 has two bytes that aren't zero.
				self.submit((encoder) => { encoder.beginRenderPassWithDesc(RenderPassDesc([], DepthStencilAttachmentDesc(depth.id, stencilLoadOp = GPULoadOp.Clear, clearStencil = 7))); encoder.endRenderPass(); });
				Console.print(f"only depth stored: {nonzero(depth.readMipBytes())}");
			} finally { depth.close(); }
		}
	}

	/// What a shader reads from new textures: a color, a depth that nothing can draw into, and a storage texture.
	void shaderReads() {
		GPUSampler smooth = self.dev.createSampler(SamplerDesc(GPUFilterMode.Nearest, GPUFilterMode.Nearest, GPUFilterMode.Nearest)); try {
		GPUTexture shown = self.dev.createTexture(32, 32, GPUFormat.RGBA32Float, DRAWN); try {
			for format in [GPUFormat.RGBA8Unorm, GPUFormat.D32Float] {
				bool deep = isDepth(format);
				self.leaveBytes(GPUTextureDesc(32, 32, format, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_SAMPLED));
				GPUTexture made = self.dev.createTexture(32, 32, format, TEXTURE_USAGE_SAMPLED, mipLevels = deep ? 1 : 3); try {
					self.submit((encoder) => {
						encoder.beginRenderPass(ColorAttachmentDesc(shown.id, clearColor = f64x4(0.5)));
						self.shaders.draw(encoder, GPU.call(pictureCorner, f32x4(0.0, 0.0, 1.0, 1.0)), GPU.call(pictureColor, made.argument(), smooth.argument()), 6);
						encoder.endRenderPass();
					});
					// A depth is red, and has an alpha of 1.
					MemoryRange<u8> texels = shown.readMipBytes();
					Console.print(f"a sampled {webgpuFormatName(format)}: {Bytes.readF32LE(texels, 16)}");
				} finally { made.close(); }
			}
		} finally { shown.close(); } } finally { smooth.close(); }
	}

STORAGE
	/// The tickets and the copies say what the device did beyond the program's own commands.
	void costs() {
		i64 before = self.dev.queue.fence.submittedValue;
		i64 copies = self.dev.executed.copies;
		i64 added = self.dev.added.copies;
		GPUTexture drawn = self.dev.createTexture(64, 64, GPUFormat.RGBA8Unorm, DRAWN); try {
		GPUTexture whole = self.dev.createTexture(64, 64, GPUFormat.RGBA8Unorm, COPIED); try {
		GPUTexture bands = self.dev.createTexture(64, 64, GPUFormat.RGBA8Unorm, COPIED); try {
			self.submit((encoder) => { encoder.beginRenderPass(ColorAttachmentDesc(drawn.id)); encoder.endRenderPass(); encoder.copyTextureToTexture(TextureRegion(drawn.id, 0, 0, 64, 64), TextureRegion(whole.id, 0, 0, 64, 64)); });
			for (i32 y = 0; y < 64; y += 16) {
				self.submit((encoder) => encoder.copyBufferToTexture(BufferRows(self.ones.id, 0, 1024), TextureRegion(bands.id, 0, y, 64, 16)));
			}
			added = self.dev.added.copies - added;
			self.copied(drawn);
			self.copied(whole);
			self.copied(bands);
			Console.print(f"textures that are written whole: {self.dev.queue.fence.submittedValue - before} submissions, {self.dev.executed.copies - copies} copies, {added} added");
			GPUTexture made = self.dev.createTexture(64, 64, GPUFormat.RGBA8Unorm, COPIED); try {
				before = self.dev.queue.fence.submittedValue;
				copies = self.dev.executed.copies;
				i64 first = self.dev.added.copies;
				self.copied(made);
				i64 second = self.dev.added.copies;
				self.copied(made);
				// Some devices add copies for the buffer that the texels go to, as many each time.
				added = second - first - (self.dev.added.copies - second);
				Console.print(f"a texture that is read twice: {self.dev.queue.fence.submittedValue - before} submissions, {self.dev.executed.copies - copies} copies, {added} added");
			} finally { made.close(); }
		} finally { bands.close(); } } finally { whole.close(); } } finally { drawn.close(); }
	}

	void wrong(string what, Function<void()> run) {
		try {
			run();
			Console.print(f"{what}: no error");
		} catch (IError err) {
			Console.print(f"{what}: {err.message()}");
		}
	}

	void givenAway() {
		GPUTexture color = self.dev.createTexture(16, 16, GPUFormat.RGBA8Unorm, DRAWN); try {
		GPUTexture other = self.dev.createTexture(16, 16, GPUFormat.RGBA8Unorm, DRAWN); try {
			TextureRegion all = TextureRegion(color.id, 0, 0, 16, 16);
			// A refused submission changes nothing: `color` is still new.
			self.wrong("in the same commands", () => { self.submit((encoder) => { giveAway(encoder, color.id); encoder.copyTextureToTexture(all, TextureRegion(other.id, 0, 0, 16, 16)); }); });
			Console.print(f"after it: {nonzero(self.copied(color))}");
			self.submit((encoder) => giveAway(encoder, color.id));
			self.wrong("loaded", () => { self.submit((encoder) => { encoder.beginRenderPass(ColorAttachmentDesc(color.id, GPULoadOp.Load)); encoder.endRenderPass(); }); });
			self.wrong("copied", () => { self.copied(color); });
			self.wrong("read", () => { color.readMipBytes(); });
			self.wrong("written in part", () => { self.submit((encoder) => encoder.copyBufferToTexture(BufferRows(self.ones.id, 0, 1024), TextureRegion(color.id, 0, 0, 8, 8))); });
			self.submit((encoder) => encoder.copyBufferToTexture(BufferRows(self.ones.id, 0, 1024), all));
			Console.print(f"written whole: {nonzero(self.copied(color))}");
		} finally { other.close(); } } finally { color.close(); }
	}

	void frames() {
		IGPUSwapchain chain = self.dev.createSwapchain(SwapchainDesc(40, 30)); try {
			GPUBuffer to = self.dev.createBuffer(40 * 30 * 4, BUFFER_USAGE_COPY_DST); try {
				MemoryRange<u8> bytes = MemoryRange.allocate<u8>(40 * 30 * 4);
				string found = "";
				// Two rounds over the frames of the swapchain: a pass fills each with ones after it was loaded and copied.
				for (i32 round = 0; round < 8; round += 1) {
					self.dev.queue.drawFrame(chain, (encoder, frame) => {
						encoder.beginRenderPass(ColorAttachmentDesc(frame.textureId, GPULoadOp.Load));
						encoder.endRenderPass();
						encoder.copyTextureToBuffer(TextureRegion(frame.textureId, 0, 0, 40, 30), BufferRows(to.id, 0, 160));
						encoder.beginRenderPass(ColorAttachmentDesc(frame.textureId, clearColor = f64x4(1.0)));
						encoder.endRenderPass();
					});
					self.dev.queue.waitIdle();
					to.readInto(0, bytes);
					found += f" {nonzero(bytes)}";
				}
				Console.print(f"frames:{found}");
			} finally { to.close(); }
			self.dev.queue.drawFrame(chain, (encoder, frame) => {});
			self.dev.queue.waitIdle();
			SwapchainFrame? frame = chain.acquireNextDrawable(self.dev.queue.poll());
			if (frame != null) {
				self.wrong("a frame without content", () => chain.present(frame, self.submit((encoder) => {})));
				self.wrong("a frame that was given away", () => { self.dev.queue.submitAndPresent(self.recorded((encoder) => giveAway(encoder, frame.textureId)), chain, frame); });
			}
		} finally { chain.close(); }
	}

	private GPUCommandBuffer recorded(Function<void(GPUCommandEncoder)> record) {
		GPUCommandEncoder encoder = self.dev.createCommandEncoder();
		record(encoder);
		return encoder.finish();
	}

	void runOver(GPUComputePipeline pipeline, GPUTexture texture, GPUBuffer sums) {
		self.submit((encoder) => {
			encoder.beginComputePass();
			encoder.setComputePipeline(pipeline.id);
			encoder.bindBuffer(0, sums.id);
			encoder.bindTexture(0, texture.id);
			encoder.dispatch(1);
			encoder.endComputePass();
		});
	}

	/// The software device puts a pattern where a pass doesn't care, so that a program that relies on it looks wrong there.
	void pattern() {
		GPUTexture color = self.dev.createTexture(4, 2, GPUFormat.RGBA8Unorm, DRAWN); try {
		GPUTexture depth = self.dev.createTexture(4, 2, GPUFormat.D32FloatStencil8, DRAWN); try {
			self.submit((encoder) => {
				encoder.beginRenderPassWithDesc(RenderPassDesc([ColorAttachmentDesc(color.id)], DepthStencilAttachmentDesc(depth.id, stencilLoadOp = GPULoadOp.Clear, stencilStoreOp = GPUStoreOp.Store)));
				encoder.endRenderPass();
				encoder.beginRenderPassWithDesc(RenderPassDesc([ColorAttachmentDesc(color.id, GPULoadOp.DontCare)], DepthStencilAttachmentDesc(depth.id, GPULoadOp.DontCare, stencilStoreOp = GPUStoreOp.Store)));
				encoder.endRenderPass();
			});
			MemoryRange<u8> colors = color.readMipBytes();
			MemoryRange<u8> depths = depth.readMipBytes();
			Console.print(f"pattern: {colors[0]} {colors[color.mipRowPitch(0)]} {Bytes.readF32LE(depths, 0)} {depths[4]}");
		} finally { depth.close(); } } finally { color.close(); }
	}
}

/// Functions that a program registered, which don't say what they read and write.
void registered() {
	SoftwareBackend software = SoftwareBackend();
	software.registerComputeShader("adds", (SoftwareComputeContext at) => {
		f32x4 texel = at.loadTexel2D(0, at.globalIdX, at.globalIdY);
		at.writeBufferF32(0, i64(at.globalIdY * 4 + at.globalIdX) * 4, texel.x + texel.y + texel.z + texel.w + 1.0);
	});
	software.registerComputeShader("paints", (SoftwareComputeContext at) => {
		if (at.globalIdY == 1) {
			at.storeTexel2D(0, at.globalIdX, at.globalIdY, f32x4(1.0));
		}
	});
	GPUDevice dev = GPUDevice.create(software, GPULimits()); try {
	GPUComputePipeline adds = dev.createComputePipeline(ShaderModule.fromSoftware("adds", GPUShaderStage.Compute, 4, 4)); try {
	GPUComputePipeline paints = dev.createComputePipeline(ShaderModule.fromSoftware("paints", GPUShaderStage.Compute, 4, 4)); try {
	GPUTexture picture = dev.createTexture(4, 4, GPUFormat.RGBA8Unorm, DRAWN | TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_STORAGE); try {
	GPUBuffer sums = dev.createBuffer(64, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_SRC); try {
		Scenes scenes = Scenes(dev);
		scenes.runOver(adds, picture, sums);
		MemoryRange<u8> read = sums.readBytes(0, 64);
		Console.print(f"a registered function reads {Bytes.readF32LE(read, 0) - 1.0} {Bytes.readF32LE(read, 60) - 1.0} in a new texture");
		GPUTexture painted = dev.createTexture(4, 4, GPUFormat.RGBA8Unorm, DRAWN | TEXTURE_USAGE_STORAGE); try {
			scenes.runOver(paints, painted, sums);
			Console.print(f"a registered function's row: {nonzero(painted.readMipBytes())}");
		} finally { painted.close(); }
		scenes.submit((encoder) => giveAway(encoder, picture.id));
		scenes.wrong("given to a registered function", () => scenes.runOver(adds, picture, sums));
	} finally { sums.close(); } } finally { picture.close(); } } finally { paints.close(); } } finally { adds.close(); } } finally { dev.close(); }
}

void main() {
	GPUDevice dev = OPENED; try {
		Console.print(f"on {dev.adapterInfo.name}");
		Scenes scenes = Scenes(dev);
		scenes.copies();
		scenes.parts();
		scenes.regions();
		scenes.loads();
		scenes.shaderReads();
		STORED
		scenes.costs();
		scenes.givenAway();
		scenes.frames();
		if (dev.adapterInfo.kind == GPUBackendKind.Software) {
			scenes.pattern();
			registered();
		}
	} finally { dev.close(); }
}
"""


# A shader that writes a few texels of a new texture. The DXIL target has no `store` for textures yet.
STORAGE = """	void shaderWrites() {
		GPUTextureDesc stored = GPUTextureDesc(32, 32, GPUFormat.RGBA32Float, COPIED | TEXTURE_USAGE_STORAGE);
		self.leaveBytes(stored);
		GPUTexture written = self.dev.createTextureWithDesc(stored); try {
			self.submit((encoder) => {
				encoder.beginComputePass();
				self.shaders.dispatch(encoder, GPU.call(corners, written.argument()), 32, 32);
				encoder.endComputePass();
			});
			Console.print(f"a shader's few texels: {nonzero(written.readMipBytes())}");
		} finally { written.close(); }
	}
"""

# What every device prints after its name.
WRITES = "a shader's few texels: 128"
EXPECTED = [
    *[f"new {name}: 0 from commands, 0 read" for name in ("rgba8unorm", "r32float", "rgba16float", "r8unorm") for _ in range(2)],
    *[f"parts of {n}: 1024 in level 1 of layer 2" for n in (2, 3, 4) for _ in range(2)],
    "a rectangle: 256", "rows read back: 4096", "rows: 8192",
    "a loaded attachment: 0", "loaded samples: 0",
    "a loaded depth32float: 0", "only depth stored: 4608", "a loaded depth32float-stencil8: 0", "only depth stored: 4608",
    "a sampled rgba8unorm: 0", "a sampled depth32float: 0", WRITES,
    "textures that are written whole: 8 submissions, 8 copies, 0 added", "a texture that is read twice: 2 submissions, 2 copies, 1 added",
    f"in the same commands: the copy's source {GONE} (command 2, copyTextureToTexture)", "after it: 0",
    f"loaded: the color attachment {GONE} (command 0, beginRenderPass)", f"copied: the copy's texture {GONE} (command 0, copyTextureToBuffer)",
    f"read: the texture {GONE}", f"written in part: the copy's texture {GONE} (command 0, copyBufferToTexture)", "written whole: 1024",
    "frames:" + " 0" * 8,
    "a frame without content: nothing was drawn into the frame to present: begin a render pass with it, or use GPUQueue.submitAndPresent, which fills it with zeros",
    f"a frame that was given away: the frame to present {GONE}",
]

# What functions that the program registered with the software device print.
REGISTERED = [
    "a registered function reads 0 0 in a new texture", "a registered function's row: 16",
    f"given to a registered function: the bound texture {GONE} (command 4, dispatch)",
]


class Contents(GpuCase):
    maxDiff = None

    def main(self, kind: str) -> str:
        opened = f"createForBackend(GPUBackendKind.{kind})"
        if kind == "Software":
            # WebGPU promises this format to nobody, so the test asks for it by name.
            opened = "GPUDevice.createSoftware(formats = [GPUFormat.D32FloatStencil8])"
        if kind == "D3D12":
            text = PROGRAM.replace("STORAGE\n", "").replace("\t\tSTORED\n", "").replace("import Contents.Kernels;\n", "")
        else:
            text = PROGRAM.replace("STORAGE\n", STORAGE + "\n").replace("STORED\n", "scenes.shaderWrites();\n")
        return text.replace("OPENED", opened)

    def program(self, tmp: Path, kind: str) -> Path:
        app = make_gpu_app(tmp, "Contents", self.main(kind))
        if kind != "D3D12":
            (app / "Kernels.btrc").write_text(KERNELS)
        return app

    def built_here(self, tmp: Path, kind: str) -> str:
        made = program_builder.build(self.program(tmp, kind), Path(self.store), jobs=4, language=LANGUAGE)
        self.assertEqual(made.diagnostics, [])
        return str(made.executable)

    def check(self, ran: subprocess.CompletedProcess, expected: list[str] = EXPECTED) -> str:
        needs_gpu(ran)
        self.assertEqual((ran.returncode, ran.stderr), (0, ""), ran.stdout)
        device, *lines = ran.stdout.splitlines()
        print(device, file=sys.stderr)
        self.assertEqual(lines, expected, device)
        return device

    def run_here(self, executable: str, **more: str) -> subprocess.CompletedProcess:
        return subprocess.run([executable], capture_output=True, text=True, timeout=300, env={**os.environ, "BTRC_GUI_BACKGROUND": "1", **more})

    def test_software(self):
        """The CPU's device has a pattern where a pass doesn't care, whose rows differ."""
        with tempfile.TemporaryDirectory() as folder:
            self.check(self.run_here(self.built_here(Path(folder), "Software")), [*EXPECTED, "pattern: 205 75 0.3 205", *REGISTERED])

    @unittest.skipUnless(sys.platform == "darwin", "needs macOS")
    def test_metal(self):
        with tempfile.TemporaryDirectory() as folder:
            self.check(self.run_here(self.built_here(Path(folder), "Metal")))

    @unittest.skipUnless(sys.platform.startswith("linux"), "needs Linux with a Vulkan driver")
    def test_vulkan(self):
        loader = find_vulkan_loader()
        if loader is None:
            no_gpu("vulkan", "found no Vulkan loader")
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            with cross_target_sdkroot("linux", tmp):
                executable = self.built_here(tmp, "Vulkan")
            for driver in vulkan_drivers():
                with self.subTest(driver=driver or "this computer's"):
                    more = {"LD_LIBRARY_PATH": str(loader), **({"VK_DRIVER_FILES": driver} if driver else {})}
                    device = self.check(self.run_here(executable, **more))
                    self.assertEqual("llvmpipe" in device, driver is not None, "another driver ran than the one asked for")
                    # The zeros and a texture's first use are in one submission, so a barrier has to stand between them.
                    self.run_here(executable, **more, **vulkan_layer(tmp))
                    said = tmp / "layer.txt"
                    self.assertEqual(said.read_text() if said.exists() else "", "")
            with self.subTest("the layer notices barriers that don't wait"):
                driver, layer = vulkan_drivers()[-1], vulkan_layer(tmp)
                if not driver or not layer:
                    self.skipTest("needs lavapipe and Khronos' validation layer")
                cc = [program_builder.executable_on_path("cc") or "cc", "-D_GNU_SOURCE"]
                self.run_here(str(rebuild(tmp / "Contents", NO_BYTES_C, [NO_WAITS], cc, ["-lm", "-lpthread"])), LD_LIBRARY_PATH=str(loader), VK_DRIVER_FILES=driver, **layer)
                self.assertIn("SYNC-HAZARD", said.read_text())

    @unittest.skipUnless(sys.platform == "win32" or sys.platform.startswith("linux"), "needs Windows, or Linux with Wine")
    def test_direct3d_12(self):
        if find_zig_bin() is None or (find_wine() is None and sys.platform != "win32"):
            no_gpu("d3d12", "found no zig to link a Windows program with, or no Wine to run it")
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            self.program(tmp, "D3D12")
            # The old textures are full of 0.7, and the new ones in their place get zeros because the test reads them.
            ran = run_windows_program(build_d3d12_program(tmp, "Contents", self.main("D3D12")), tmp, other_clears=130)
            self.check(ran, [line for line in EXPECTED if line != WRITES])


if __name__ == "__main__":
    unittest.main()
