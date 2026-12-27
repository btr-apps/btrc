"""What a compute function reads from a texture is the same on every device: texels, samples, sizes, and what is outside.

The software device's numbers are the measure. The formats are those that every device has, and the ones that a device lacks are left
out by asking it, as a program does. Direct3D 12 is Wine's here, or that of Windows 11 with BTRC_WINDOWS_LIVE and the `wine` of a
Windows guest first on PATH. For CUDA there is more: its mistakes, its memory and the driver's words about a kernel.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_gpu_textures
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from gpu_expected import needs_gpu, no_gpu
from gpu_failing_driver import NO_BYTES_C, Changed, rebuild
from test_gpu_math import GpuCase
from test_stdlib_gpu_faults import vulkan_drivers
from test_stdlib_gpu_vk_d3d12 import build_d3d12_program, find_cuda_driver, find_wine, find_zig_bin, run_windows_program
from test_stdlib_gpu_xplat import LANGUAGE, cross_target_sdkroot, find_vulkan_loader, make_gpu_app
from test_stdlib_gpu_xplat import build as program_builder

HEAD = """import Library.Core.Bytes.{Bits, Bytes};
import Library.Core.Math;
import Library.Core.MemoryRange;
import Library.GPU.{Backend, CommandEncoder, Device, Format, FormatSupport, NativeDevice, PipelineDesc, Queue, RenderPassDesc, Settings, ShaderCalls, ShaderModule, SoftwareBackend};
"""

PROGRAM = HEAD + """
const i64 COUNT = 256;
/// How far a sample can be off: filters count in steps of 1/256 between two texels, in each direction.
const f32 CLOSE = 0.0125;

/// Places from -1 to 2 along a line that goes over all of a texture, none of them on an edge between two texels.
f32x2 placeOf(u32 me) {
	return f32x2(f32(me) / 85.0 - 0.9971, f32((me * 37) & 255) / 85.0 - 0.9937);
}

/// `n` counted around `length` places.
u32 wrap(u32 n, u32 length) {
	if (length == 0) {
		return 0;
	}
	return n % length;
}

/// The texel `n` of a picture, counted along its rows.
u32x2 inside(u32 n, u32x2 all) {
	u32 wide = all.x;
	if (wide == 0) {
		return u32x2(0);
	}
	return u32x2(n % wide, wrap(n / wide, all.y));
}

@gpu(compute) void texels(Texture2D<f32> from, WriteBuffer<f32x4> to, u32 level) {
	u32 me = GPU.globalId().x;
	u32x2 all = size(from, level);
	// The last places are outside.
	to[me] = me < 250 ? load(from, inside(me, all), level) : load(from, u32x2(all.x + me, me), level);
}

@gpu(compute) void numbers(Texture2D<u32> from, WriteBuffer<f32x4> to, u32 level) {
	u32 me = GPU.globalId().x;
	u32x2 all = size(from, level);
	u32x4 found = me < 250 ? load(from, inside(me, all), level) : load(from, u32x2(me, all.y), level);
	to[me] = f32x4(f32(found.x), f32(found.y), f32(found.z), f32(found.w) + f32(all.x * 100 + all.y));
}

@gpu(compute) void samples(Texture2D<f32> from, Sampler how, WriteBuffer<f32x4> to, f32 levels) {
	u32 me = GPU.globalId().x;
	to[me] = sampleLevel(from, how, placeOf(me), f32(me % 7) / 6.0 * levels);
}

@gpu(compute) void layered(Texture2DArray<f32> from, Sampler how, WriteBuffer<f32x4> to) {
	u32 me = GPU.globalId().x;
	u32 layer = wrap(me, layers(from));
	u32x2 all = size(from, 0);
	to[me] = sampleLevel(from, how, placeOf(me), layer, 0.0) + load(from, inside(me, all), layer, 0) * 2.0;
}

@gpu(compute) void deep(Texture3D<f32> from, Sampler how, WriteBuffer<f32x4> to) {
	u32 me = GPU.globalId().x;
	f32x2 at = placeOf(me);
	u32x3 all = size(from, 0);
	u32x2 flat = inside(me, u32x2(all.x, all.y));
	to[me] = sampleLevel(from, how, f32x3(at.x, at.y, at.x * 0.5 + 0.3), 0.0) + load(from, u32x3(flat.x, flat.y, wrap(me, all.z)), 0) * 2.0;
}

/// Two textures and two samplers, each with the other one, in an order that isn't that of the parameters.
@gpu(compute) void crossed(Sampler near, Texture2D<f32> one, WriteBuffer<f32x4> to, Texture2D<f32> two, Sampler smooth) {
	u32 me = GPU.globalId().x;
	f32x2 at = placeOf(me);
	to[me] = sampleLevel(one, smooth, at, 0.0) * 4.0 + sampleLevel(two, near, at, 0.0) + sampleLevel(one, near, at, 0.0) * 2.0;
}

u8 valueAt(i64 x, i64 y, i64 layer, i64 channel) {
	return u8((x * 37 + y * 91 + layer * 53 + channel * 17 + x * y * 13) & 255);
}

GPUTexture filled(GPUDevice dev, GPUTextureDesc desc) {
	i64 texel = bytesPerPixel(desc.format);
	i64 channels = i64(channelCount(desc.format));
	i64 row = Math.alignUp(i64(desc.width) * texel, 256);
	i64 layerBytes = row * i64(desc.height);
	MemoryRange<u8> bytes = MemoryRange.allocate<u8>(layerBytes * i64(desc.depthOrArrayLayers));
	for (i64 layer = 0; layer < i64(desc.depthOrArrayLayers); layer += 1) {
		for (i64 y = 0; y < i64(desc.height); y += 1) {
			for (i64 x = 0; x < i64(desc.width); x += 1) {
				for (i64 c = 0; c < channels; c += 1) {
					u8 value = valueAt(x, y, layer, c);
					i64 at = layer * layerBytes + y * row + x * texel + c * (texel / channels);
					switch (texel / channels) {
						case 1:
							bytes[at] = value;
						case 2:
							Bytes.writeU16LE(bytes, at, isFloat(desc.format) ? Bits.f32ToF16Bits(f32(value) / 255.0) : u16(value) * 257);
						default:
							Bytes.writeU32LE(bytes, at, isFloat(desc.format) ? Math.f32ToBits(f32(value) / 255.0) : u32(value) * 1000);
					}
				}
			}
		}
	}
	GPUTexture made = dev.createTextureWithDesc(desc);
	try {
		GPUBuffer from = dev.createBuffer(bytes.length, BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST); try {
			from.writeBytes(0, bytes);
			GPUCommandEncoder encoder = dev.createCommandEncoder();
			for (i32 layer = 0; layer < desc.depthOrArrayLayers; layer += 1) {
				encoder.copyBufferToTexture(BufferRows(from.id, i64(layer) * layerBytes, row), TextureRegion(made.id, 0, 0, desc.width, desc.height, 0, layer));
			}
			if (desc.mipLevels > 1) {
				encoder.generateMipmaps(made.id);
			}
			dev.queue.submit(encoder.finish());
		} finally { from.close(); }
	} catch (IError e) {
		made.close();
		throw e;
	}
	return made;
}

/// One device with what every run needs.
class Rig {
	GPUDevice dev;
	ShaderCalls shaders;
	GPUBuffer out;

	Rig(GPUDevice dev) {
		self.dev = dev;
		self.shaders = ShaderCalls(dev);
		self.out = dev.createBuffer(COUNT * 16, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_SRC);
	}

	WriteBuffer<f32x4> to() {
		return self.out.argument();
	}

	Vector<f32> run(GPUCall call) {
		GPUCommandEncoder encoder = self.dev.createCommandEncoder();
		encoder.beginComputePass();
		self.shaders.dispatch(encoder, call, i32(COUNT));
		encoder.endComputePass();
		self.dev.queue.submit(encoder.finish());
		MemoryRange<u8> bytes = self.out.readBytes(0, COUNT * 16);
		Vector<f32> found = [];
		for (i64 i = 0; i < COUNT * 4; i += 1) {
			found.push(Math.f32FromBits(Bytes.readU32LE(bytes, i * 4)));
		}
		return found;
	}

	void close() {
		self.shaders.clear();
		self.out.close();
	}
}

void compare(string what, Rig own, Rig right, f32 close, Function<Vector<f32>(Rig)> run) {
	Vector<f32> found = run(own);
	Vector<f32> wanted = run(right);
	i64 wrong = 0;
	string first = "";
	for (i64 i = 0; i < wanted.length; i += 1) {
		if (!(Math.abs(found[i] - wanted[i]) <= close)) {
			wrong += 1;
			first = wrong == 1 ? f", number {i} is {found[i]} and not {wanted[i]}" : first;
		}
	}
	Console.print(f"{what}: {wrong} of {wanted.length} are wrong{first}");
}

const u32 USAGE = TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_COPY_SRC;

void formats(Rig own, Rig right) {
	for format in [GPUFormat.R8Unorm, GPUFormat.RG8Unorm, GPUFormat.RGBA8Unorm, GPUFormat.RGBA8UnormSRGB, GPUFormat.R16Float, GPUFormat.RG16Float, GPUFormat.RGBA16Float, GPUFormat.R32Float, GPUFormat.RG32Float, GPUFormat.RGBA32Float, GPUFormat.R16Unorm, GPUFormat.RGBA16Unorm] {
		GPUFormatSupport can = own.dev.formatSupport(format);
		bool isHere = (can.usages & USAGE) == USAGE && can.canFilter;
		if (!isHere) {
			Console.print(f"{webgpuFormatName(format)}: this device doesn't have it");
			continue;
		}
		compare(webgpuFormatName(format), own, right, isSRGB(format) ? CLOSE : f32(0.0001), (rig) => {
			GPUTexture from = filled(rig.dev, GPUTextureDesc(16, 9, format, USAGE)); try {
				return rig.run(GPU.call(texels, from.argument(), rig.to(), 0));
			} finally { from.close(); }
		});
	}
	for format in [GPUFormat.R16Uint, GPUFormat.R32Uint, GPUFormat.RG32Uint, GPUFormat.RGBA32Uint] {
		compare(webgpuFormatName(format), own, right, 0.0, (rig) => {
			GPUTexture from = filled(rig.dev, GPUTextureDesc(16, 9, format, USAGE)); try {
				return rig.run(GPU.call(numbers, from.argument(), rig.to(), 0));
			} finally { from.close(); }
		});
	}
}

void filters(Rig own, Rig right) {
	for mode in [GPUAddressMode.ClampToEdge, GPUAddressMode.Repeat, GPUAddressMode.MirrorRepeat, GPUAddressMode.ClampToBorder] {
		for filter in [GPUFilterMode.Nearest, GPUFilterMode.Linear] {
			if (mode == GPUAddressMode.ClampToBorder && !own.dev.features.borderColors) {
				Console.print(f"address {i32(mode)}, filter {i32(filter)}: this device doesn't have it");
				continue;
			}
			SamplerDesc how = SamplerDesc(filter, filter, filter, mode, mode, mode, borderColor = GPUBorderColor.OpaqueWhite);
			compare(f"address {i32(mode)}, filter {i32(filter)}", own, right, CLOSE, (rig) => {
				GPUTexture from = filled(rig.dev, GPUTextureDesc(16, 8, GPUFormat.RGBA8Unorm, USAGE)); try {
				GPUSampler sampler = rig.dev.createSampler(how); try {
					return rig.run(GPU.call(samples, from.argument(), sampler.argument(), rig.to(), 0.0));
				} finally { sampler.close(); } } finally { from.close(); }
			});
		}
	}
	for mip in [GPUFilterMode.Nearest, GPUFilterMode.Linear] {
		// No level lies halfway between two, where a device may take either.
		SamplerDesc how = SamplerDesc(mipFilter = mip, lodMinClamp = 0.6, lodMaxClamp = 2.4);
		compare(f"levels, filter {i32(mip)}", own, right, CLOSE * 2.0, (rig) => {
			GPUTexture from = filled(rig.dev, GPUTextureDesc(32, 16, GPUFormat.RGBA8Unorm, USAGE, mipLevels = 5)); try {
			GPUSampler sampler = rig.dev.createSampler(how); try {
				return rig.run(GPU.call(samples, from.argument(), sampler.argument(), rig.to(), 4.0));
			} finally { sampler.close(); } } finally { from.close(); }
		});
	}
}

void shapes(Rig own, Rig right) {
	compare("layers", own, right, CLOSE * 3.0, (rig) => {
		GPUTexture from = filled(rig.dev, GPUTextureDesc(16, 8, GPUFormat.RGBA8Unorm, USAGE, GPUTextureDimension.D2Array, 1, 5)); try {
		GPUSampler sampler = rig.dev.createSampler(); try {
			return rig.run(GPU.call(layered, from.argument(), sampler.argument(), rig.to()));
		} finally { sampler.close(); } } finally { from.close(); }
	});
	compare("slices", own, right, CLOSE * 3.0, (rig) => {
		GPUTexture from = filled(rig.dev, GPUTextureDesc(16, 8, GPUFormat.RGBA8Unorm, USAGE, GPUTextureDimension.D3, 1, 6)); try {
		GPUSampler sampler = rig.dev.createSampler(SamplerDesc(addressU = GPUAddressMode.Repeat, addressW = GPUAddressMode.MirrorRepeat)); try {
			return rig.run(GPU.call(deep, from.argument(), sampler.argument(), rig.to()));
		} finally { sampler.close(); } } finally { from.close(); }
	});
	compare("two textures and two samplers", own, right, CLOSE * 5.0, (rig) => {
		GPUTexture one = filled(rig.dev, GPUTextureDesc(16, 8, GPUFormat.RGBA8Unorm, USAGE)); try {
		GPUTexture two = filled(rig.dev, GPUTextureDesc(5, 7, GPUFormat.R8Unorm, USAGE)); try {
		GPUSampler near = rig.dev.createSampler(SamplerDesc(GPUFilterMode.Nearest, GPUFilterMode.Nearest, GPUFilterMode.Nearest)); try {
		GPUSampler smooth = rig.dev.createSampler(); try {
			return rig.run(GPU.call(crossed, near.argument(), one.argument(), rig.to(), two.argument(), smooth.argument()));
		} finally { smooth.close(); } } finally { near.close(); } } finally { two.close(); } } finally { one.close(); }
	});
}

/// Copies between textures and from one to a buffer, and a new texture, which has zeros.
void copies(Rig own, Rig right) {
	compare("a part of a copy in a new texture", own, right, 0.0001, (rig) => {
		GPUTexture from = filled(rig.dev, GPUTextureDesc(16, 9, GPUFormat.RGBA8Unorm, USAGE, GPUTextureDimension.D2Array, 1, 3)); try {
		GPUTexture to = rig.dev.createTexture(20, 13, GPUFormat.RGBA8Unorm, USAGE); try {
			GPUCommandEncoder encoder = rig.dev.createCommandEncoder();
			encoder.copyTextureToTexture(TextureRegion(from.id, 3, 2, 7, 5, 0, 2), TextureRegion(to.id, 9, 6, 7, 5));
			rig.dev.queue.submit(encoder.finish());
			return rig.run(GPU.call(texels, to.argument(), rig.to(), 0));
		} finally { to.close(); } } finally { from.close(); }
	});
	compare("bytes that are read back", own, right, 0.0, (rig) => {
		GPUTexture from = filled(rig.dev, GPUTextureDesc(13, 9, GPUFormat.RG8Unorm, USAGE, GPUTextureDimension.D3, 1, 4)); try {
		GPUBuffer rows = rig.dev.createBuffer(256 * 5, BUFFER_USAGE_COPY_DST | BUFFER_USAGE_COPY_SRC); try {
			GPUCommandEncoder encoder = rig.dev.createCommandEncoder();
			encoder.copyTextureToBuffer(TextureRegion(from.id, 2, 3, 9, 5, 0, 3), BufferRows(rows.id, 0, 256));
			rig.dev.queue.submit(encoder.finish());
			Vector<f32> found = [];
			MemoryRange<u8> copied = rows.readBytes(0, rows.byteLength);
			MemoryRange<u8> read = from.readMipBytes(0, 2);
			for (i64 i = 0; i < copied.length; i += 1) {
				found.push(i % 256 < 18 ? f32(copied[i]) : f32(0.0));
			}
			for (i64 i = 0; i < 9 * 26; i += 1) {
				found.push(f32(read[i / 26 * from.mipRowPitch(0) + i % 26]));
			}
			return found;
		} finally { rows.close(); } } finally { from.close(); }
	});
}

/// What every device refuses with the same words.
void mistakes(Rig rig) {
	GPUTexture from = filled(rig.dev, GPUTextureDesc(16, 9, GPUFormat.RGBA32Uint, USAGE)); try {
		rig.run(GPU.call(texels, from.argument(), rig.to(), 0));
		Console.print("whole numbers read as floats: fine");
	} catch (IError e) {
		Console.print(f"whole numbers read as floats: {e.message()}");
	} finally { from.close(); }
}

void main() {
	GPUDevice dev = OPENED; try {
	// It has to have every format and feature that the other device may have.
	GPUDevice software = GPUDevice.create(SoftwareBackend()); try {
	Rig own = Rig(dev); try {
	Rig right = Rig(software); try {
		Console.print(f"on {dev.adapterInfo.name}");
		formats(own, right);
		filters(own, right);
		shapes(own, right);
		copies(own, right);
		mistakes(own);
	} finally { right.close(); } } finally { own.close(); } } finally { software.close(); } } finally { dev.close(); }
}
"""

FORMATS = ("r8unorm", "rg8unorm", "rgba8unorm", "rgba8unorm-srgb", "r16float", "rg16float", "rgba16float", "r32float", "rg32float", "rgba32float", "r16unorm", "rgba16unorm")
EXPECTED = [*(f"{name}: 0 of 1024 are wrong" for name in (
    *FORMATS, "r16uint", "r32uint", "rg32uint", "rgba32uint", *(f"address {mode}, filter {n}" for mode in range(4) for n in range(2)), "levels, filter 0",
    "levels, filter 1", "layers", "slices", "two textures and two samplers", "a part of a copy in a new texture")),
    f"bytes that are read back: 0 of {256 * 5 + 9 * 26} are wrong",
    "whole numbers read as floats: the shader's texture 0 is rgba32uint, and the shader reads another kind of number"]

CUDA = HEAD + """import Library.GPU.CUDABackend;

@gpu(compute) void flat(Texture2D<f32> from, Sampler how, WriteBuffer<f32x4> to) {
	to[GPU.globalId().x] = sampleLevel(from, how, f32x2(0.5, 0.5), 0.0);
}

void told(string what, Function<void()> run) {
	try {
		run();
		Console.print(f"{what}: fine");
	} catch (IError e) {
		Console.print(f"{what}: {e.message()}");
	}
}

const u32 USAGE = TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_COPY_DST;

void use(GPUDevice dev, ShaderCalls shaders, GPUTexture from, GPUSampler how, GPUBuffer to, i32 times = 1) {
	GPUCommandEncoder encoder = dev.createCommandEncoder();
	encoder.beginComputePass();
	for (i32 i = 0; i < times; i += 1) {
		shaders.dispatch(encoder, GPU.call(flat, from.argument(), how.argument(), to.argument()), 64);
	}
	encoder.endComputePass();
	dev.queue.submit(encoder.finish());
}

void main() {
	GPUDevice dev = GPUDevice.create(CUDABackend.open()); try {
	GPUBuffer to = dev.createBuffer(1024, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_SRC); try {
	GPUTexture good = dev.createTexture(8, 8, GPUFormat.RGBA8Unorm, USAGE); try {
	GPUTexture layered = dev.createTexture(8, 8, GPUFormat.RGBA8Unorm, USAGE, arrayLayers = 2); try {
	GPUTexture whole = dev.createTexture(8, 8, GPUFormat.RGBA32Uint, USAGE); try {
	GPUSampler how = dev.createSampler(); try {
		Console.print(f"on {dev.adapterInfo.name}, textures up to {dev.limits.maxTextureDimension2D}, {dev.limits.maxTextureDimension3D} and {dev.limits.maxTextureArrayLayers} layers");
		ShaderCalls shaders = ShaderCalls(dev);
		told("a picture", () => use(dev, shaders, good, how, to));
		told("layers", () => use(dev, shaders, layered, how, to));
		told("whole numbers", () => use(dev, shaders, whole, how, to));
		told("a format it lacks", () => dev.createTexture(8, 8, GPUFormat.BGRA8Unorm, USAGE).close());
		told("a texture to draw on", () => dev.createTexture(8, 8, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET).close());
		told("two filters", () => dev.createSampler(SamplerDesc(minFilter = GPUFilterMode.Nearest)).close());
		told("a compareOp", () => dev.createSampler(SamplerDesc(compareOp = GPUCompareOp.Less)).close());
		told("PTX that is wrong", () => dev.createComputePipeline(ShaderModule.fromEmbedded(ShaderFormat.CUDA, ShaderReflection("wrong", GPUShaderStage.Compute), WRONG.toBytes())).close());
		// Textures and samplers that are closed right after the work that uses them, and samplers that outlive it.
		for (i32 i = 0; i < 300; i += 1) {
			GPUTexture brief = dev.createTexture(256, 256, GPUFormat.RGBA8Unorm, USAGE); try {
			GPUSampler alone = dev.createSampler(); try {
				use(dev, shaders, brief, alone, to, 20);
				use(dev, shaders, good, alone, to, 20);
			} finally { alone.close(); } } finally { brief.close(); }
		}
		dev.queue.waitIdle();
		use(dev, shaders, good, how, to);
		Console.print(f"after 300 rounds: {Bytes.readU32LE(to.readBytes(0, 16), 0)}");
	} finally { how.close(); } } finally { whole.close(); } } finally { layered.close(); } } finally { good.close(); } } finally { to.close(); } } finally { dev.close(); }
}
"""

# Vulkan reads the image view or the sampler of a write, as its type says: 0 is a sampler, and 2 and 3 are images. This also
# refuses a write that has both.
ONE_OBJECT = Changed("Library.GPU.RawVulkan", {"raw_vkUpdateDescriptorSets": """
	for (int64_t i = 0; i < pDescriptorWrites_len; i += 1) {
		const VkWriteDescriptorSet *one = (const VkWriteDescriptorSet *)pDescriptorWrites + i;
		int type = (int)one->descriptorType;
		if ((type == 0 || type == 2 || type == 3) && one->pImageInfo->sampler && one->pImageInfo->imageView) {
			fprintf(stderr, "a descriptor has an image view and a sampler\\n");
			exit(9);
		}
	}"""}, "#include <stdio.h>\n#include <stdlib.h>")

WRONG = """.version 6.0
.target sm_50
.address_size 64
.visible .entry wrong() {
	mov.b32 %nowhere, 1;
	ret;
}
"""


class Textures(GpuCase):
    maxDiff = None
    # The driver's words about a kernel can have several lines.
    SAID = ("a ", "layers", "whole numbers", "two filters", "after")

    def built_here(self, tmp: Path, opened: str, source: str = PROGRAM) -> str:
        app = make_gpu_app(tmp, "Textures", source.replace("OPENED", opened))
        with cross_target_sdkroot("macos" if sys.platform == "darwin" else "linux", tmp):
            made = program_builder.build(app, Path(self.store), jobs=4, language=LANGUAGE)
        self.assertEqual(made.diagnostics, [])
        return str(made.executable)

    def lines(self, ran: subprocess.CompletedProcess) -> list[str]:
        needs_gpu(ran)
        self.assertEqual((ran.returncode, ran.stderr), (0, ""), ran.stdout)
        device, *found = ran.stdout.splitlines()
        print(device, file=sys.stderr)
        return found

    def check(self, ran: subprocess.CompletedProcess, *may_lack: str) -> None:
        found = [re.sub(r" \(command \d+, \w+\)$", "", line) for line in self.lines(ran)]
        lacks = {f"{name}: this device doesn't have it" for name in may_lack}
        self.assertEqual([line for line in found if line not in lacks], [each for each in EXPECTED if f"{each.split(':')[0]}: this device doesn't have it" not in found])

    def run_here(self, executable: str, **more: str) -> subprocess.CompletedProcess:
        return subprocess.run([executable], capture_output=True, text=True, timeout=300, env={**os.environ, "BTRC_GUI_BACKGROUND": "1", **more})

    @unittest.skipUnless(sys.platform == "darwin", "needs macOS")
    def test_metal(self):
        with tempfile.TemporaryDirectory() as folder:
            self.check(self.run_here(self.built_here(Path(folder), "createForBackend(GPUBackendKind.Metal)")), "r32float", "rg32float", "rgba32float",
                       "address 3, filter 0", "address 3, filter 1")

    @unittest.skipUnless(sys.platform.startswith("linux"), "needs Linux with a Vulkan driver")
    def test_vulkan(self):
        loader = find_vulkan_loader()
        if loader is None:
            no_gpu("vulkan", "found no Vulkan loader")
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            executable = self.built_here(tmp, "createForBackend(GPUBackendKind.Vulkan)")
            for driver in vulkan_drivers():
                with self.subTest(driver=driver or "this computer's"):
                    self.check(self.run_here(executable, LD_LIBRARY_PATH=str(loader), **({"VK_DRIVER_FILES": driver} if driver else {})))
            with self.subTest("a write of a descriptor names one object"):
                cc = [program_builder.executable_on_path("cc") or "cc", "-D_GNU_SOURCE"]
                looked_at = rebuild(tmp / "Textures", NO_BYTES_C, [ONE_OBJECT], cc, ["-lm", "-lpthread"])
                self.check(self.run_here(str(looked_at), LD_LIBRARY_PATH=str(loader)))

    @unittest.skipUnless(sys.platform == "win32" or sys.platform.startswith("linux"), "needs Windows, or Linux with Wine")
    def test_direct3d_12(self):
        if find_zig_bin() is None or (find_wine() is None and sys.platform != "win32"):
            no_gpu("d3d12", "found no zig to link a Windows program with, or no Wine to run it")
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            self.check(run_windows_program(build_d3d12_program(tmp, "Textures", PROGRAM.replace("OPENED", "createForBackend(GPUBackendKind.D3D12)")), tmp))

    @unittest.skipUnless(sys.platform.startswith("linux"), "needs Linux with an NVIDIA GPU")
    def test_cuda(self):
        driver = find_cuda_driver()
        if driver is None:
            no_gpu("cuda", "found no NVIDIA driver with CUDA")
        with tempfile.TemporaryDirectory() as folder:
            source = PROGRAM.replace("Library.GPU.{", "Library.GPU.CUDABackend;\nimport Library.GPU.{", 1)
            self.check(self.run_here(self.built_here(Path(folder), "GPUDevice.create(CUDABackend.open())", source), LD_LIBRARY_PATH=str(driver)))

    @unittest.skipUnless(sys.platform.startswith("linux"), "needs Linux with an NVIDIA GPU")
    def test_cuda_says_what_is_wrong(self):
        driver = find_cuda_driver()
        if driver is None:
            no_gpu("cuda", "found no NVIDIA driver with CUDA")
        with tempfile.TemporaryDirectory() as folder:
            found = self.lines(self.run_here(self.built_here(Path(folder), "", CUDA.replace("WRONG", json.dumps(WRONG))), LD_LIBRARY_PATH=str(driver)))
        wrong = next(line for line in found if line.startswith("PTX that is wrong"))
        self.assertRegex(wrong, r"^PTX that is wrong: CUDA can't compile wrong: .*line 5")
        found = [re.sub(r" \(command \d+, \w+\)$", "", line) for line in found if re.match("|".join(self.SAID), line)]
        self.assertEqual(found, [
            "a picture: fine",
            "layers: the shader reads texture 0 as one of another dimension",
            "whole numbers: the shader's texture 0 is rgba32uint, and the shader reads another kind of number",
            "a format it lacks: the texture needs bgra8unorm with the usage SAMPLED, which this device doesn't have",
            "a texture to draw on: the texture needs rgba8unorm with the usage RENDER_TARGET, which this device doesn't have",
            "two filters: this device has one filter for textures that are shown larger and smaller: give the sampler's minFilter and magFilter the same",
            "a compareOp: this device has no samplers with a compareOp",
            "after 300 rounds: 0"])


if __name__ == "__main__":
    unittest.main()
