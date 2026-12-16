/* The WebGPU backend of the btrc GPU driver.
 *
 * One translation unit. It exports `btrc_gpu_webgpu_driver`, the table of
 * src/runtime/gpu/btrc_gpu_driver.h, and consumes WGSL payloads. It binds the
 * browser's `navigator.gpu` with EM_JS, the way the Web providers of
 * Library.UI.Native and Library.Media.Audio bind their browser APIs, and
 * links nothing but Emscripten's own runtime: no WebGPU C header, no Dawn.
 *
 * Shape. Each btrc handle holds the index of a JavaScript record in
 * `Module.btrcGpu.objects`; the record holds the browser object. WebGPUPolicy.btrc
 * packs descriptors into 32-bit words and the JavaScript side reads them, so
 * no JavaScript depends on a C struct's layout except BtrcGpuError, whose
 * layout is asserted below.
 *
 * Layouts. Every bind group layout, vertex layout and pipeline is built from
 * the shader and pipeline descriptors; nothing is reflected from the WGSL.
 * The WGSL emitter puts a compute or vertex entry's bindings in group 0 and
 * a pixel entry's in group 1, each at its slot, and declares the uniform
 * block as a read-only storage buffer. `@specialize` values are WGSL
 * `override` constants keyed by their position.
 *
 * Storage modes (BtrcGpuStorageMode). A browser never shares memory with the
 * GPU, so this backend takes the header's discrete-GPU form for every mode
 * that has a host address:
 *
 *   DEVICE    a GPUBuffer; no host address.
 *   SHARED    a GPUBuffer and a host mirror in wasm memory.
 *   UPLOAD    `buffer_did_modify` records a dirty range of the mirror, which
 *   READBACK  `batch_submit` writes to the GPUBuffer of every buffer the
 *             batch names, before the batch's commands. The bytes a batch
 *             writes on the device are copied back to the mirror after its
 *             commands, so the host reads them once the fence signals.
 *
 * Batches. A batch records commands as closures and encodes them at
 * `batch_submit`, inside validation, out-of-memory and internal error
 * scopes, so an error the browser raises for the batch reaches that batch's
 * fence as FAILED with the browser's message and no other batch's. An error
 * raised outside a batch (creating an object) arrives at the device's
 * `uncapturederror` event and fails the next fence that completes.
 *
 * Uniform blocks are written, when a command is recorded, into chunks the
 * device recycles: a batch takes chunks from the device's free list and
 * returns them when its work completes.
 *
 * Waiting. `fence_wait`, `device_wait_idle`, `device_open`, `available` and
 * pipeline creation wait on the browser's promises through Asyncify
 * (EM_ASYNC_JS): the wasm stack is suspended and the page's event loop runs
 * until the promise settles or the time runs out. The link plan adds
 * `-sASYNCIFY` to every program that links this file. Emscripten suspends
 * one stack at a time, so a wait must not start from a browser event that
 * arrives while another wait is suspended.
 *
 * Surfaces. A surface is a `<canvas>` found by its CSS selector. A canvas
 * has no acquire step: the browser hands out the texture of the current
 * frame on request and presents it when the page's task ends. The frame a
 * surface lends is therefore resolved when the batch that draws to it is
 * encoded, and `batch_present` records nothing: draw and submit in the task
 * that acquired the frame. A frame that is acquired and never drawn leaves
 * the canvas as it was.
 *
 * Limits of the platform, each reported as an error and never worked around
 * silently:
 *
 *   - Textures have 1 or 4 samples.
 *   - A buffer binds at a multiple of the device's
 *     `minStorageBufferOffsetAlignment` (256 bytes on current browsers).
 *   - Buffer copies move whole 4-byte words.
 *   - A canvas presents with the compositor; there is no immediate mode.
 *   - A canvas has no Rec. 2020 color space.
 *   - WGSL has no 64-bit, 16-bit float or 8-bit storage types, so the device
 *     reports none of those features.
 *
 * Lifetime. A batch holds every buffer and texture it records. Destroying
 * one releases the browser object only when no batch that recorded it is
 * still open or running and the device's submitted work has completed, as
 * the Metal and Vulkan backends do. A mirrored buffer destroyed while a
 * batch holds it sends the host's last changes to the device first.
 *
 * Strict C11; compiles with -pedantic-errors -Wall -Wextra -Werror under
 * emcc. Two things follow from that. An EM_JS block expands to whole
 * declarations, so none is followed by a semicolon. A block's JavaScript is
 * one string literal, which C11 only promises up to 4095 characters, so the
 * JavaScript is installed by many small blocks and not by a few large ones.
 */
#ifndef __EMSCRIPTEN__
#error "WebGPUDriver.c is the browser backend of the GPU driver and builds only with Emscripten"
#endif

#include "../../../runtime/gpu/btrc_gpu_driver.h"

#include <emscripten.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* The JavaScript side reads pointers as 32-bit words and fills an error
 * record in place. */
_Static_assert(sizeof(void*) == 4, "the WebGPU backend packs pointers into 32-bit words");
_Static_assert(offsetof(BtrcGpuError, message) == 4 && sizeof(((BtrcGpuError*)0)->message) == 252, "JavaScript writes BtrcGpuError as a status word and 252 message bytes");

EM_JS_DEPS(btrc_webgpu_driver, "$UTF8ToString,$stringToUTF8")

/* ------------------------------------------------------------------ */
/* JavaScript: the object table, the device and its resources          */
/* ------------------------------------------------------------------ */

EM_JS(void, btrcWgInstallDevice, (void), {
	if (Module.btrcGpu) { return; }
	var G = { objects: [null], free: [] };
	Module.btrcGpu = G;
	G.formats = [null, "r8unorm", "rg8unorm", "rgba8unorm", "rgba8unorm-srgb", "bgra8unorm", "bgra8unorm-srgb", "rgb10a2unorm", "r16uint", "r16float", "rg16float", "rgba16float", "r32uint", "r32sint", "r32float", "rg32float", "rgba32float", "depth32float", "depth32float-stencil8"];
	G.viewDimensions = [null, "2d", "2d-array", "3d", "1d", "2d-array", "cube", "cube-array", "2d"];
	G.compares = [null, "never", "less", "equal", "less-equal", "greater", "not-equal", "greater-equal", "always"];
	G.stencilOperations = [null, "keep", "zero", "replace", "increment-clamp", "decrement-clamp", "invert", "increment-wrap", "decrement-wrap"];
	G.vertexFormats = [null, "float32", "float32x2", "float32x3", "float32x4", "sint32", "sint32x2", "sint32x3", "sint32x4", "uint32", "uint32x2", "uint32x3", "uint32x4"];
	G.topologies = [null, "triangle-list", "triangle-strip", "line-list", "point-list"];
	G.put = function(object) {
		var id = G.free.length > 0 ? G.free.pop() : G.objects.length;
		G.objects[id] = object;
		return id;
	};
	G.get = function(id) { return G.objects[id]; };
	G.drop = function(id) {
		G.objects[id] = null;
		G.free.push(id);
	};
	G.fail = function(errorPtr, status, message) {
		if (errorPtr) {
			HEAP32[errorPtr >> 2] = status;
			stringToUTF8(String(message), errorPtr + 4, 252);
		}
		return 0;
	};
	G.text = function(pointer) { return pointer ? UTF8ToString(pointer) : ""; };
	G.reason = function(error) { return error && error.message ? error.message : String(error); };
	G.failure = function(error) {
		var memory = typeof GPUOutOfMemoryError !== "undefined" && error instanceof GPUOutOfMemoryError;
		return { status: memory ? 4 : 10, message: "WebGPU: " + G.reason(error) };
	};
	G.format = function(dev, format) { return format === 18 ? dev.depthStencil : G.formats[format]; };
	G.hasApi = function() { return typeof navigator !== "undefined" && !!navigator.gpu; };
	G.adapterFor = async function(lowPower) {
		if (!G.hasApi()) { return null; }
		try { return await navigator.gpu.requestAdapter({ powerPreference: lowPower ? "low-power" : "high-performance" }); } catch (error) { return null; }
	};
	/* Whether a device opens, found by opening one and closing it. An
	 * adapter that exists can still refuse a device. Asked once. */
	G.probe = async function() {
		var adapter = await G.adapterFor(false);
		if (!adapter) { return 0; }
		try {
			(await adapter.requestDevice()).destroy();
			return 1;
		} catch (error) { return 0; }
	};
})

EM_JS(void, btrcWgInstallDeviceOpen, (void), {
	var G = Module.btrcGpu;
	G.deviceOpen = async function(lowPower, infoPtr, namePtr, errorPtr) {
		var adapter = await G.adapterFor(lowPower);
		if (!adapter) {
			return G.fail(errorPtr, 1, G.hasApi() ? "WebGPU: the browser offers no GPU adapter" : "WebGPU: this browser has no navigator.gpu");
		}
		var limits = {};
		for (var key in adapter.limits) {
			if (typeof adapter.limits[key] === "number") { limits[key] = adapter.limits[key]; }
		}
		var wanted = ["depth32float-stencil8", "float32-filterable", "float32-blendable", "bgra8unorm-storage", "indirect-first-instance", "texture-formats-tier1", "texture-formats-tier2"];
		var features = wanted.filter(function(name) { return adapter.features.has(name); });
		var device = null;
		try { device = await adapter.requestDevice({ requiredLimits: limits, requiredFeatures: features }); }
		catch (error) { return G.fail(errorPtr, 1, "WebGPU: the adapter refused a device: " + G.reason(error)); }
		var dev = {
			kind: "device", device: device, queue: device.queue, lost: null, closed: false, pending: null,
			inFlight: new Set(), uniformPool: [], stagingPool: new Map(), modules: new Map(), mipPipelines: {}, spaces: -1,
			depthStencil: device.features.has("depth32float-stencil8") ? "depth32float-stencil8" : "depth24plus-stencil8"
		};
		dev.linear = device.createSampler({ minFilter: "linear", magFilter: "linear", mipmapFilter: "linear" });
		dev.nearest = device.createSampler({});
		device.lost.then(function(info) {
			if (!dev.closed) { dev.lost = "WebGPU: the device was lost: " + (info && info.message ? info.message : "the browser gave no reason"); }
		});
		device.addEventListener("uncapturederror", function(event) {
			if (!dev.pending) { dev.pending = G.failure(event.error); }
		});
		var info = adapter.info || {};
		var name = info.description || info.device || ((info.vendor || "") + " " + (info.architecture || "")).trim() || "WebGPU adapter";
		stringToUTF8(name, namePtr, 128);
		var at = infoPtr >> 3;
		HEAPF64[at] = device.limits.maxBufferSize;
		HEAPF64[at + 1] = device.limits.maxStorageBufferBindingSize;
		HEAPF64[at + 2] = device.limits.maxTextureDimension2D;
		HEAPF64[at + 3] = device.limits.maxTextureDimension3D;
		HEAPF64[at + 4] = device.limits.maxTextureArrayLayers;
		HEAPF64[at + 5] = device.limits.maxComputeInvocationsPerWorkgroup;
		HEAPF64[at + 6] = device.limits.maxComputeWorkgroupsPerDimension;
		HEAPF64[at + 7] = device.limits.minStorageBufferOffsetAlignment;
		return G.put(dev);
	};
	G.deviceClose = function(id) {
		var dev = G.get(id);
		dev.closed = true;
		try { dev.device.destroy(); } catch (error) {}
		G.drop(id);
	};
	G.afterWork = function(dev, action) {
		if (dev.inFlight.size === 0) { action(); } else { Promise.all(Array.from(dev.inFlight)).then(action); }
	};
	G.waitIdle = async function(id, milliseconds) {
		var dev = G.get(id);
		var deadline = milliseconds < 0 ? Infinity : performance.now() + milliseconds;
		while (dev.inFlight.size > 0) {
			var left = deadline - performance.now();
			if (left <= 0) { return 0; }
			var all = Promise.all(Array.from(dev.inFlight));
			if (left === Infinity) { await all; continue; }
			var timer = 0;
			await Promise.race([all, new Promise(function(resolve) { timer = setTimeout(resolve, left); })]);
			clearTimeout(timer);
		}
		return 1;
	};
})

EM_JS(void, btrcWgInstallResources, (void), {
	var G = Module.btrcGpu;
	G.bufferCreate = function(devId, size, aligned, usage, mirror, dirtyPtr, labelPtr, errorPtr) {
		var dev = G.get(devId);
		if (dev.lost) { return G.fail(errorPtr, 6, dev.lost); }
		var flags = GPUBufferUsage.COPY_SRC | GPUBufferUsage.COPY_DST;
		if (usage & 1) { flags |= GPUBufferUsage.STORAGE; }
		if (usage & 2) { flags |= GPUBufferUsage.VERTEX; }
		if (usage & 4) { flags |= GPUBufferUsage.INDEX; }
		if (usage & 8) { flags |= GPUBufferUsage.INDIRECT; }
		var gpu = null;
		try { gpu = dev.device.createBuffer({ label: G.text(labelPtr), size: aligned, usage: flags }); }
		catch (error) { return G.fail(errorPtr, 4, "WebGPU: cannot create a buffer of " + size + " bytes: " + G.reason(error)); }
		return G.put({ kind: "buffer", dev: dev, gpu: gpu, size: size, aligned: aligned, mirror: mirror, dirtyPtr: dirtyPtr, alive: true, holds: 0, doomed: false });
	};
	/* Sends the host's changes to a mirrored buffer's bytes to the device. */
	G.flush = function(buffer) {
		if (!buffer.mirror) { return; }
		var words = buffer.dirtyPtr >> 2;
		var begin = HEAPU32[words];
		var end = HEAPU32[words + 1];
		HEAPU32[words] = 0;
		HEAPU32[words + 1] = 0;
		if (end > begin) { buffer.dev.queue.writeBuffer(buffer.gpu, begin, HEAPU8, buffer.mirror + begin, end - begin); }
	};
	/* Releases a destroyed buffer or texture once no batch that recorded it
	 * is still open or running and the device's submitted work is done. */
	G.doom = function(object) {
		if (object.holds > 0) { object.doomed = true; } else { G.afterWork(object.dev, function() { object.gpu.destroy(); if (object.resolveBuffer) { object.resolveBuffer.destroy(); } }); }
	};
	/* A batch that recorded the buffer still gets the host's last bytes;
	 * the mirror itself is freed by the caller. */
	G.bufferDestroy = function(id) {
		var buffer = G.get(id);
		G.drop(id);
		if (buffer.holds > 0) { G.flush(buffer); }
		buffer.alive = false;
		buffer.mirror = 0;
		G.doom(buffer);
	};
	G.textureCreate = function(devId, dimension, format, width, height, depth, mips, samples, usage, depthFormat, stencil, labelPtr, errorPtr) {
		var dev = G.get(devId);
		var flags = 0;
		if (usage & 1) { flags |= GPUTextureUsage.TEXTURE_BINDING; }
		if (usage & 2) { flags |= GPUTextureUsage.STORAGE_BINDING; }
		if (usage & 4) { flags |= GPUTextureUsage.RENDER_ATTACHMENT; }
		if (usage & 8) { flags |= GPUTextureUsage.COPY_SRC; }
		if (usage & 16) { flags |= GPUTextureUsage.COPY_DST; }
		var gpu = null;
		try {
			gpu = dev.device.createTexture({
				label: G.text(labelPtr), dimension: dimension === 3 ? "3d" : dimension === 4 ? "1d" : "2d", format: G.format(dev, format),
				size: { width: width, height: height, depthOrArrayLayers: depth }, mipLevelCount: mips, sampleCount: samples, usage: flags
			});
		} catch (error) { return G.fail(errorPtr, 2, "WebGPU: cannot create the texture: " + G.reason(error)); }
		return G.put({ kind: "texture", dev: dev, gpu: gpu, surface: null, format: format, dimension: dimension, width: width, height: height, layers: depth, mips: mips, depth: !!depthFormat, stencil: !!stencil, views: {}, holds: 0, doomed: false });
	};
	G.textureDestroy = function(id) {
		var texture = G.get(id);
		G.drop(id);
		G.doom(texture);
	};
})

EM_JS(void, btrcWgInstallViews, (void), {
	var G = Module.btrcGpu;
	G.gpuTexture = function(texture) { return texture.surface ? texture.surface.context.getCurrentTexture() : texture.gpu; };
	G.cachedView = function(texture, key, descriptor) {
		if (texture.surface) { return G.gpuTexture(texture).createView(descriptor); }
		if (!texture.views[key]) { texture.views[key] = texture.gpu.createView(descriptor); }
		return texture.views[key];
	};
	G.bindingView = function(texture, storage) {
		var descriptor = { dimension: G.viewDimensions[texture.dimension] };
		if (storage) {
			descriptor.baseMipLevel = 0;
			descriptor.mipLevelCount = 1;
		}
		if (texture.depth) { descriptor.aspect = "depth-only"; }
		return G.cachedView(texture, storage ? "storage" : "binding", descriptor);
	};
	G.attachmentView = function(texture, layer, mip) {
		if (texture.dimension === 3) { return G.cachedView(texture, "slice/" + mip, { dimension: "3d", baseMipLevel: mip, mipLevelCount: 1 }); }
		return G.cachedView(texture, "target/" + layer + "/" + mip, { dimension: "2d", baseMipLevel: mip, mipLevelCount: 1, baseArrayLayer: layer, arrayLayerCount: 1 });
	};
	G.samplerCreate = function(devId, minFilter, magFilter, mipFilter, addressU, addressV, addressW, anisotropy, errorPtr) {
		var dev = G.get(devId);
		if (dev.lost) { return G.fail(errorPtr, 6, dev.lost); }
		var filters = [null, "nearest", "linear"];
		var modes = [null, "clamp-to-edge", "repeat", "mirror-repeat"];
		var gpu = dev.device.createSampler({
			minFilter: filters[minFilter], magFilter: filters[magFilter], mipmapFilter: filters[mipFilter],
			addressModeU: modes[addressU], addressModeV: modes[addressV], addressModeW: modes[addressW],
			maxAnisotropy: anisotropy
		});
		return G.put({ kind: "sampler", dev: dev, gpu: gpu });
	};
})

/* ------------------------------------------------------------------ */
/* JavaScript: pipelines                                               */
/* ------------------------------------------------------------------ */

EM_JS(void, btrcWgInstallPipelines, (void), {
	var G = Module.btrcGpu;
	/* Shader words: code, entry, name, bindings, binding count, constants,
	 * constant count, uniform size. Binding words: slot, kind, access,
	 * dimension, sample type, format. Constants: one double per override. */
	G.shader = function(pointer) {
		var at = pointer >> 2;
		var shader = { codePtr: HEAPU32[at], entry: UTF8ToString(HEAPU32[at + 1]), name: G.text(HEAPU32[at + 2]), bindings: [], constants: {}, uniformSize: HEAPU32[at + 7] };
		var bindings = HEAPU32[at + 3] >> 2;
		for (var index = 0; index < HEAPU32[at + 4]; index++) {
			var b = bindings + index * 6;
			shader.bindings.push({ slot: HEAPU32[b], kind: HEAPU32[b + 1], access: HEAPU32[b + 2], dimension: HEAPU32[b + 3], sampleType: HEAPU32[b + 4], format: HEAPU32[b + 5] });
		}
		var constants = HEAPU32[at + 5] >>> 3;
		for (var slot = 0; slot < HEAPU32[at + 6]; slot++) {
			shader.constants[String(slot)] = HEAPF64[constants + slot];
		}
		return shader;
	};
	/* The bind group layout of one stage, built from its binding slots. */
	G.group = function(dev, shader, visibility) {
		var group = { layout: null, uniformSlot: -1, uniformSize: shader.uniformSize, entryCount: 0 };
		var entries = [];
		shader.bindings.forEach(function(binding) {
			var entry = { binding: binding.slot, visibility: visibility };
			if (binding.kind === 1) {
				group.uniformSlot = binding.slot;
				entry.buffer = { type: "read-only-storage" };
			} else if (binding.kind === 2 || binding.kind === 8) {
				entry.buffer = { type: binding.kind === 2 ? "read-only-storage" : "storage" };
			} else if (binding.kind === 6) {
				entry.sampler = { type: "filtering" };
			} else if (binding.kind === 4) {
				entry.storageTexture = { access: binding.access === 1 ? "read-only" : binding.access === 2 ? "write-only" : "read-write", format: G.formats[binding.format], viewDimension: G.viewDimensions[binding.dimension] };
			} else {
				var sampleType = binding.sampleType === 2 ? "sint" : binding.sampleType === 3 ? "uint" : binding.kind === 7 ? "float" : "unfilterable-float";
				entry.texture = { sampleType: sampleType, viewDimension: G.viewDimensions[binding.dimension], multisampled: binding.dimension === 8 };
				if (binding.kind === 5 || binding.kind === 7) { entries.push({ binding: binding.slot + 1, visibility: visibility, sampler: { type: binding.kind === 7 ? "filtering" : "non-filtering" } }); }
			}
			entries.push(entry);
		});
		group.entryCount = entries.length;
		group.layout = dev.device.createBindGroupLayout({ entries: entries });
		return group;
	};
	G.module = async function(dev, shader, errorPtr) {
		var cached = dev.modules.get(shader.codePtr);
		if (cached) { return cached; }
		dev.device.pushErrorScope("validation");
		var module = dev.device.createShaderModule({ label: shader.name, code: UTF8ToString(shader.codePtr) });
		var info = await module.getCompilationInfo();
		await dev.device.popErrorScope();
		var errors = info.messages.filter(function(message) { return message.type === "error"; });
		if (errors.length > 0) {
			G.fail(errorPtr, 5, "WebGPU: shader " + shader.name + " was rejected: " + errors.map(function(message) { return "line " + message.lineNum + ": " + message.message; }).join("; "));
			return null;
		}
		dev.modules.set(shader.codePtr, module);
		return module;
	};
})

EM_JS(void, btrcWgInstallCompute, (void), {
	var G = Module.btrcGpu;
	G.computePipeline = async function(devId, shaderPtr, errorPtr) {
		var dev = G.get(devId);
		if (dev.lost) { return G.fail(errorPtr, 6, dev.lost); }
		var shader = G.shader(shaderPtr);
		var module = await G.module(dev, shader, errorPtr);
		if (!module) { return 0; }
		dev.device.pushErrorScope("validation");
		var group = null;
		var gpu = null;
		var reason = null;
		try {
			group = G.group(dev, shader, GPUShaderStage.COMPUTE);
			gpu = await dev.device.createComputePipelineAsync({
				label: shader.name, layout: dev.device.createPipelineLayout({ bindGroupLayouts: [group.layout] }),
				compute: { module: module, entryPoint: shader.entry, constants: shader.constants }
			});
		} catch (error) { reason = G.reason(error); }
		var scoped = await dev.device.popErrorScope();
		if (!gpu || scoped) { return G.fail(errorPtr, dev.lost ? 6 : 5, "WebGPU: cannot build the pipeline of shader " + shader.name + ": " + (reason || scoped.message)); }
		return G.put({ kind: "pipeline", dev: dev, compute: gpu, groups: [group] });
	};
	G.blendFactors = [null, "zero", "one", "src", "one-minus-src", "dst", "one-minus-dst", "src-alpha", "one-minus-src-alpha", "dst-alpha", "one-minus-dst-alpha", "constant", "one-minus-constant", "constant", "one-minus-constant", "src-alpha-saturated"];
	G.blendOps = [null, "add", "subtract", "reverse-subtract", "min", "max"];
	G.blendComp = function(src, dst, op) {
		return { srcFactor: G.blendFactors[src], dstFactor: G.blendFactors[dst], operation: G.blendOps[op] };
	};
	G.stencilFace = function(at) {
		return { compare: G.compares[HEAPU32[at]], failOp: G.stencilOperations[HEAPU32[at + 1]], depthFailOp: G.stencilOperations[HEAPU32[at + 2]], passOp: G.stencilOperations[HEAPU32[at + 3]] };
	};
})

EM_JS(void, btrcWgInstallRenderParts, (void), {
	var G = Module.btrcGpu;
	/* Render words: vertex shader, pixel shader, attributes, attribute
	 * count, vertex buffers, vertex buffer count, color target count, color
	 * targets, depth format, depth compare, depth write,
	 * stencil enabled, front face words, back face words, read mask, write
	 * mask, topology, cull mode, front face, sample count, label. */
	G.renderParts = function(dev, at) {
		var parts = { buffers: [], targets: [], depthStencil: null, topology: HEAPU32[at + 22], samples: HEAPU32[at + 25] };
		parts.cull = HEAPU32[at + 23] === 2 ? "front" : HEAPU32[at + 23] === 3 ? "back" : "none";
		parts.frontFace = HEAPU32[at + 24] === 2 ? "cw" : "ccw";
		var layouts = HEAPU32[at + 4] >> 2;
		for (var index = 0; index < HEAPU32[at + 5]; index++) {
			parts.buffers.push({ arrayStride: HEAPU32[layouts + index * 2], stepMode: HEAPU32[layouts + index * 2 + 1] === 2 ? "instance" : "vertex", attributes: [] });
		}
		var attributes = HEAPU32[at + 2] >> 2;
		for (var attribute = 0; attribute < HEAPU32[at + 3]; attribute++) {
			var a = attributes + attribute * 4;
			parts.buffers[HEAPU32[a + 3]].attributes.push({ shaderLocation: HEAPU32[a], format: G.vertexFormats[HEAPU32[a + 1]], offset: HEAPU32[a + 2] });
		}
		var targets = HEAPU32[at + 7] >>> 2;
		for (var target = 0; target < HEAPU32[at + 6]; target++) {
			var b = targets + target * 9;
			var color = { format: G.format(dev, HEAPU32[b]), writeMask: HEAPU32[b + 1] };
			if (HEAPU32[b + 2]) {
				color.blend = {
					color: G.blendComp(HEAPU32[b + 3], HEAPU32[b + 4], HEAPU32[b + 5]),
					alpha: G.blendComp(HEAPU32[b + 6], HEAPU32[b + 7], HEAPU32[b + 8])
				};
			}
			parts.targets.push(color);
		}
		var depthFormat = HEAPU32[at + 8];
		if (depthFormat !== 0) {
			parts.depthStencil = { format: G.format(dev, depthFormat), depthWriteEnabled: HEAPU32[at + 10] !== 0, depthCompare: G.compares[HEAPU32[at + 9]] || "always" };
			if (HEAPU32[at + 11] !== 0) {
				parts.depthStencil.stencilFront = G.stencilFace(at + 12);
				parts.depthStencil.stencilBack = G.stencilFace(at + 16);
				parts.depthStencil.stencilReadMask = HEAPU32[at + 20];
				parts.depthStencil.stencilWriteMask = HEAPU32[at + 21];
			}
		}
		return parts;
	};
})

EM_JS(void, btrcWgInstallRender, (void), {
	var G = Module.btrcGpu;
	G.renderPipeline = async function(devId, wordsPtr, errorPtr) {
		var dev = G.get(devId);
		if (dev.lost) { return G.fail(errorPtr, 6, dev.lost); }
		var at = wordsPtr >> 2;
		var vertex = G.shader(HEAPU32[at]);
		var pixelPtr = HEAPU32[at + 1];
		var pixel = pixelPtr ? G.shader(pixelPtr) : null;
		var parts = G.renderParts(dev, at);
		var label = G.text(HEAPU32[at + 26]) || (vertex.name + (pixel ? " + " + pixel.name : ""));
		var vertexModule = await G.module(dev, vertex, errorPtr);
		if (!vertexModule) { return 0; }
		var pixelModule = pixel ? await G.module(dev, pixel, errorPtr) : null;
		if (pixel && !pixelModule) { return 0; }
		dev.device.pushErrorScope("validation");
		var pipeline = { kind: "pipeline", dev: dev, groups: null, empty: null, variants: {}, variant: null, strip: parts.topology === 2 };
		var gpu = null;
		var reason = null;
		try {
			pipeline.groups = pixel ? [G.group(dev, vertex, GPUShaderStage.VERTEX), G.group(dev, pixel, GPUShaderStage.FRAGMENT)] : [G.group(dev, vertex, GPUShaderStage.VERTEX)];
			var layout = dev.device.createPipelineLayout({ bindGroupLayouts: pipeline.groups.map(function(g) { return g.layout; }) });
			pipeline.empty = pipeline.groups.map(function(group) { return group.entryCount === 0 ? dev.device.createBindGroup({ layout: group.layout, entries: [] }) : null; });
			var describe = function(stripFormat) {
				var descriptor = {
					label: label, layout: layout,
					vertex: { module: vertexModule, entryPoint: vertex.entry, constants: vertex.constants, buffers: parts.buffers },
					primitive: { topology: G.topologies[parts.topology], cullMode: parts.cull, frontFace: parts.frontFace },
					multisample: { count: parts.samples }
				};
				if (pixel) { descriptor.fragment = { module: pixelModule, entryPoint: pixel.entry, constants: pixel.constants, targets: parts.targets }; }
				if (stripFormat) { descriptor.primitive.stripIndexFormat = stripFormat; }
				if (parts.depthStencil) { descriptor.depthStencil = parts.depthStencil; }
				return descriptor;
			};
			/* A strip drawn with indices names the index format in the
			 * pipeline, so a strip pipeline has one variant per format, the
			 * indexed ones built at their first draw. */
			pipeline.variant = function(stripFormat) {
				var key = stripFormat || "";
				if (!pipeline.variants[key]) { pipeline.variants[key] = dev.device.createRenderPipeline(describe(stripFormat)); }
				return pipeline.variants[key];
			};
			gpu = await dev.device.createRenderPipelineAsync(describe(null));
			pipeline.variants[""] = gpu;
		} catch (error) { reason = G.reason(error); }
		var scoped = await dev.device.popErrorScope();
		if (!gpu || scoped) { return G.fail(errorPtr, dev.lost ? 6 : 5, "WebGPU: cannot build the render pipeline " + label + ": " + (reason || scoped.message)); }
		return G.put(pipeline);
	};
})

EM_JS(void, btrcWgInstallMipmapPipeline, (void), {
	var G = Module.btrcGpu;
	/* Downsamples one level into the next with a box filter read through
	 * textureLoad, so it needs no filterable format. */
	G.mipPipeline = function(dev, format, volume) {
		var key = format + (volume ? "/3d" : "/2d");
		if (dev.mipPipelines[key]) { return dev.mipPipelines[key]; }
		var head = "struct Out { @builtin(position) position: vec4<f32>, @location(0) @interpolate(flat) slice: u32 } "
			+ "@vertex fn vs(@builtin(vertex_index) index: u32, @builtin(instance_index) instance: u32) -> Out { var out: Out; "
			+ "let x = f32((index << 1u) & 2u); let y = f32(index & 2u); out.position = vec4<f32>(x * 2.0 - 1.0, 1.0 - y * 2.0, 0.0, 1.0); out.slice = instance; return out; } ";
		var flat = "@group(0) @binding(0) var source: texture_2d<f32>; "
			+ "@fragment fn fs(in: Out) -> @location(0) vec4<f32> { let last = vec2<i32>(textureDimensions(source, 0)) - vec2<i32>(1, 1); let base = vec2<i32>(in.position.xy) * 2; "
			+ "return (textureLoad(source, min(base, last), 0) + textureLoad(source, min(base + vec2<i32>(1, 0), last), 0) + textureLoad(source, min(base + vec2<i32>(0, 1), last), 0) + textureLoad(source, min(base + vec2<i32>(1, 1), last), 0)) * 0.25; }";
		var solid = "@group(0) @binding(0) var source: texture_3d<f32>; "
			+ "@fragment fn fs(in: Out) -> @location(0) vec4<f32> { let last = vec3<i32>(textureDimensions(source, 0)) - vec3<i32>(1, 1, 1); let base = vec3<i32>(vec2<i32>(in.position.xy), i32(in.slice)) * 2; var sum = vec4<f32>(0.0); "
			+ "for (var corner = 0; corner < 8; corner++) { sum += textureLoad(source, min(base + vec3<i32>(corner & 1, (corner >> 1) & 1, (corner >> 2) & 1), last), 0); } return sum * 0.125; }";
		var module = dev.device.createShaderModule({ label: "btrc mipmap downsample", code: head + (volume ? solid : flat) });
		var layout = dev.device.createBindGroupLayout({ entries: [{ binding: 0, visibility: GPUShaderStage.FRAGMENT, texture: { sampleType: "unfilterable-float", viewDimension: volume ? "3d" : "2d" } }] });
		var gpu = dev.device.createRenderPipeline({
			label: "btrc mipmap downsample", layout: dev.device.createPipelineLayout({ bindGroupLayouts: [layout] }),
			vertex: { module: module, entryPoint: "vs" }, fragment: { module: module, entryPoint: "fs", targets: [{ format: format }] }, primitive: { topology: "triangle-list" }
		});
		dev.mipPipelines[key] = { gpu: gpu, layout: layout };
		return dev.mipPipelines[key];
	};
})

/* ------------------------------------------------------------------ */
/* JavaScript: batches and fences                                      */
/* ------------------------------------------------------------------ */

EM_JS(void, btrcWgInstallBatches, (void), {
	var G = Module.btrcGpu;
	G.batchBegin = function(devId, errorPtr) {
		var dev = G.get(devId);
		if (dev.lost) { return G.fail(errorPtr, 6, dev.lost); }
		return G.put({ kind: "batch", dev: dev, commands: [], uses: new Map(), occlusions: new Map(), held: new Set(), chunks: [], chunk: null, dedicated: [] });
	};
	/* Keeps a buffer or texture the batch records alive until the batch is
	 * discarded or its work is done, whenever the caller destroys it. */
	G.hold = function(batch, object) {
		if (batch.held.has(object)) { return; }
		batch.held.add(object);
		object.holds++;
	};
	G.recycle = function(batch) {
		var dev = batch.dev;
		batch.held.forEach(function(object) {
			object.holds--;
			if (object.holds === 0 && object.doomed) { G.doom(object); }
		});
		batch.held.clear();
		batch.chunks.forEach(function(chunk) {
			if (dev.uniformPool.length < 16 && !dev.closed) { dev.uniformPool.push(chunk); } else { chunk.destroy(); }
		});
		batch.dedicated.forEach(function(buffer) { buffer.destroy(); });
		batch.chunks = [];
		batch.dedicated = [];
	};
	G.batchDiscard = function(id) {
		var batch = G.get(id);
		G.drop(id);
		G.recycle(batch);
	};
	/* Notes that the batch names `buffer`, and that it writes [begin, end)
	 * on the device when the range is not empty. */
	G.use = function(batch, buffer, begin, end) {
		var use = batch.uses.get(buffer);
		if (!use) {
			use = { begin: 0, end: 0 };
			batch.uses.set(buffer, use);
			G.hold(batch, buffer);
		}
		if (end > begin) {
			if (use.end <= use.begin) {
				use.begin = begin;
				use.end = end;
			} else {
				use.begin = Math.min(use.begin, begin);
				use.end = Math.max(use.end, end);
			}
		}
	};
	/* The stage packet gives the byte range and allocation, if any.
	 * UINT32_MAX requests a dedicated buffer. */
	G.uniformEntry = function(batch, group, at) {
		var dev = batch.dev;
		var pointer = HEAPU32[at];
		var offset = HEAPU32[at + 1];
		var bytes = HEAPU32[at + 2];
		var allocation = HEAPU32[at + 3];
		var usage = GPUBufferUsage.STORAGE | GPUBufferUsage.COPY_DST;
		var buffer = batch.chunk;
		if (allocation === 4294967295) {
			buffer = dev.device.createBuffer({ label: "btrc uniform block", size: bytes, usage: usage });
			batch.dedicated.push(buffer);
		} else if (allocation) {
			buffer = dev.uniformPool.pop() || dev.device.createBuffer({ label: "btrc uniform chunk", size: allocation, usage: usage });
			batch.chunk = buffer;
			batch.chunks.push(buffer);
		}
		if (bytes === group.uniformSize) {
			dev.queue.writeBuffer(buffer, offset, HEAPU8, pointer, bytes);
		} else {
			if (!group.padded) { group.padded = new Uint8Array(bytes); }
			group.padded.set(HEAPU8.subarray(pointer, pointer + group.uniformSize));
			dev.queue.writeBuffer(buffer, offset, group.padded);
		}
		return { binding: group.uniformSlot, resource: { buffer: buffer, offset: offset, size: bytes } };
	};
})

EM_JS(void, btrcWgInstallBindings, (void), {
	var G = Module.btrcGpu;
	/* Each six-word record already belongs to this group. Keep views
	 * deferred until encode, when a canvas has its current texture. */
	G.bind = function(batch, group, pointer) {
		var dev = batch.dev;
		var header = pointer >>> 2;
		var count = HEAPU32[header + 4];
		var entries = [];
		var views = null;
		if (group.uniformSlot >= 0) { entries.push(G.uniformEntry(batch, group, header)); }
		for (var index = 0; index < count; index++) {
			var at = header + 5 + index * 6;
			var slot = HEAPU32[at];
			var kind = HEAPU32[at + 1];
			var object = G.get(HEAPU32[at + 2]);
			if (kind === 2 || kind === 8) {
				var offset = HEAPU32[at + 3];
				G.use(batch, object, offset, kind === 8 ? offset + HEAPU32[at + 4] : offset);
				entries.push({ binding: slot, resource: { buffer: object.gpu, offset: offset, size: HEAPU32[at + 5] * 4 } });
			} else if (kind === 6) {
				entries.push({ binding: slot, resource: object.gpu });
			} else {
				G.hold(batch, object);
				if (!views) { views = []; }
				views.push({ entry: entries.length, texture: object, storage: kind === 4 });
				entries.push({ binding: slot, resource: null });
				if (kind === 5 || kind === 7) {
					var sampler = HEAPU32[at + 3];
					entries.push({ binding: slot + 1, resource: sampler ? G.get(sampler).gpu : kind === 7 ? dev.linear : dev.nearest });
				}
			}
		}
		return function() {
			if (views) {
				for (var i = 0; i < views.length; i++) {
					var view = views[i];
					entries[view.entry].resource = G.bindingView(view.texture, view.storage);
				}
			}
			return dev.device.createBindGroup({ layout: group.layout, entries: entries });
		};
	};
	/* A browser refuses a dispatch whose indirect arguments live in a buffer
	 * the kernel also writes. The arguments are read before the kernel
	 * runs, so such a dispatch takes them from a copy made just before it. */
	G.dispatch = function(batchId, pipelineId, words, x, y, z, indirectId, indirectOffset, aliased) {
		var batch = G.get(batchId);
		var pipeline = G.get(pipelineId);
		var bind = G.bind(batch, pipeline.groups[0], words);
		var indirect = indirectId ? G.get(indirectId) : null;
		if (indirect) { G.use(batch, indirect, 0, 0); }
		batch.commands.push(function(E) {
			var source = indirect ? indirect.gpu : null;
			var offset = indirectOffset;
			if (aliased) {
				E.endCompute();
				if (!E.scratch) { E.scratch = batch.dev.device.createBuffer({ label: "btrc indirect arguments", size: 12, usage: GPUBufferUsage.INDIRECT | GPUBufferUsage.COPY_DST }); }
				source = E.scratch;
				E.commands().copyBufferToBuffer(indirect.gpu, indirectOffset, source, 0, 12);
				offset = 0;
			}
			var pass = E.computePass();
			pass.setPipeline(pipeline.compute);
			pass.setBindGroup(0, bind());
			if (indirect) { pass.dispatchWorkgroupsIndirect(source, offset); } else { pass.dispatchWorkgroups(x, y, z); }
		});
	};
})

EM_JS(void, btrcWgInstallCopies, (void), {
	var G = Module.btrcGpu;
	G.copyBuffer = function(batchId, sourceId, sourceOffset, destinationId, destinationOffset, size, whole) {
		var batch = G.get(batchId);
		var source = G.get(sourceId);
		var destination = G.get(destinationId);
		G.use(batch, source, 0, 0);
		G.use(batch, destination, destinationOffset, destinationOffset + size);
		batch.commands.push(function(E) {
			E.endCompute();
			E.commands().copyBufferToBuffer(source.gpu, sourceOffset, destination.gpu, destinationOffset, whole);
		});
	};
	/* Region words: texture, mip level, x, y, z, width, height, depth, aspect. */
	G.region = function(batch, pointer) {
		var at = pointer >> 2;
		G.hold(batch, G.get(HEAPU32[at]));
		return { texture: G.get(HEAPU32[at]), mip: HEAPU32[at + 1], x: HEAPU32[at + 2], y: HEAPU32[at + 3], z: HEAPU32[at + 4], width: HEAPU32[at + 5], height: HEAPU32[at + 6], depth: HEAPU32[at + 7], aspect: HEAPU32[at + 8] };
	};
	G.copyTarget = function(region, row, slice) {
		var target = { texture: G.gpuTexture(region.texture), mipLevel: region.mip, origin: { x: region.x, y: region.y + row, z: region.z + slice } };
		if (region.texture.stencil && region.aspect === 2) { target.aspect = "stencil-only"; }
		else if (region.texture.depth) { target.aspect = "depth-only"; }
		return target;
	};
	G.copyTexture = function(batchId, sourcePtr, destinationPtr) {
		var batch = G.get(batchId);
		var source = G.region(batch, sourcePtr);
		var destination = G.region(batch, destinationPtr);
		batch.commands.push(function(E) {
			E.endCompute();
			E.commands().copyTextureToTexture(G.copyTarget(source, 0, 0), G.copyTarget(destination, 0, 0), { width: source.width, height: source.height, depthOrArrayLayers: source.depth });
		});
	};
	/* A browser copies between a buffer and a texture in one command only
	 * when rows are 256 bytes apart or the copy is one row. Any other layout
	 * is copied a row at a time, which has no alignment rule. */
	G.copyTexels = function(batchId, bufferId, regionPtr, offset, bytesPerRow, rowsPerImage, end, rows, toTexture) {
		var batch = G.get(batchId);
		var buffer = G.get(bufferId);
		var region = G.region(batch, regionPtr);
		G.use(batch, buffer, toTexture ? 0 : offset, toTexture ? 0 : end);
		batch.commands.push(function(E) {
			E.endCompute();
			var encoder = E.commands();
			var copy = function(layout, target, extent) {
				if (toTexture) { encoder.copyBufferToTexture(layout, target, extent); } else { encoder.copyTextureToBuffer(target, layout, extent); }
			};
			if (!rows) {
				var layout = { buffer: buffer.gpu, offset: offset };
				if (bytesPerRow) {
					layout.bytesPerRow = bytesPerRow;
					layout.rowsPerImage = rowsPerImage;
				}
				copy(layout, G.copyTarget(region, 0, 0), { width: region.width, height: region.height, depthOrArrayLayers: region.depth });
				return;
			}
			for (var slice = 0; slice < region.depth; slice++) {
				for (var row = 0; row < region.height; row++) {
					copy({ buffer: buffer.gpu, offset: offset + (slice * rowsPerImage + row) * bytesPerRow }, G.copyTarget(region, row, slice), { width: region.width, height: 1, depthOrArrayLayers: 1 });
				}
			}
		});
	};
})

EM_JS(void, btrcWgInstallPasses, (void), {
	var G = Module.btrcGpu;
	G.generateMipmaps = function(batchId, textureId) {
		var batch = G.get(batchId);
		var texture = G.get(textureId);
		var dev = batch.dev;
		G.hold(batch, texture);
		batch.commands.push(function(E) {
			E.endCompute();
			var volume = texture.dimension === 3;
			var mip = G.mipPipeline(dev, G.format(dev, texture.format), volume);
			for (var level = 1; level < texture.mips; level++) {
				var slices = volume ? Math.max(1, texture.layers >> level) : texture.layers;
				for (var slice = 0; slice < slices; slice++) {
					var source = volume
						? texture.gpu.createView({ dimension: "3d", baseMipLevel: level - 1, mipLevelCount: 1 })
						: texture.gpu.createView({ dimension: "2d", baseMipLevel: level - 1, mipLevelCount: 1, baseArrayLayer: slice, arrayLayerCount: 1 });
					var attachment = { view: G.attachmentView(texture, slice, level), loadOp: "clear", storeOp: "store", clearValue: { r: 0, g: 0, b: 0, a: 0 } };
					if (volume) { attachment.depthSlice = slice; }
					var pass = E.commands().beginRenderPass({ colorAttachments: [attachment] });
					pass.setPipeline(mip.gpu);
					pass.setBindGroup(0, dev.device.createBindGroup({ layout: mip.layout, entries: [{ binding: 0, resource: source }] }));
					pass.draw(3, 1, 0, slice);
					pass.end();
				}
			}
		});
	};
	/* Pass words: color count, then per color: texture, resolve, layer, mip
	 * level, load, store; then depth texture, depth load, depth store,
	 * stencil load, stencil store, stencil clear. `clears` holds four floats
	 * per color. */
	G.renderBegin = function(batchId, wordsPtr, clearsPtr, clearDepth) {
		var batch = G.get(batchId);
		var at = wordsPtr >> 2;
		var colors = [];
		var count = HEAPU32[at];
		for (var index = 0; index < count; index++) {
			var c = at + 1 + index * 6;
			var f = (clearsPtr >> 2) + index * 4;
			colors.push({
				texture: G.get(HEAPU32[c]), resolve: HEAPU32[c + 1] ? G.get(HEAPU32[c + 1]) : null, layer: HEAPU32[c + 2], mip: HEAPU32[c + 3], load: HEAPU32[c + 4], store: HEAPU32[c + 5],
				clear: { r: HEAPF32[f], g: HEAPF32[f + 1], b: HEAPF32[f + 2], a: HEAPF32[f + 3] }
			});
		}
		var d = at + 1 + count * 6;
		colors.forEach(function(color) {
			G.hold(batch, color.texture);
			if (color.resolve) { G.hold(batch, color.resolve); }
		});
		if (HEAPU32[d]) { G.hold(batch, G.get(HEAPU32[d])); }
		var depth = HEAPU32[d] ? { texture: G.get(HEAPU32[d]), depthLoad: HEAPU32[d + 1], depthStore: HEAPU32[d + 2], stencilLoad: HEAPU32[d + 3], stencilStore: HEAPU32[d + 4], stencilClear: HEAPU32[d + 5] } : null;
		var occlusion = HEAPU32[d + 6] ? G.get(HEAPU32[d + 6]) : null;
		if (occlusion) { G.hold(batch, occlusion); }
		batch.commands.push(function(E) {
			E.endCompute();
			var descriptor = { colorAttachments: colors.map(function(color) {
				var attachment = { view: G.attachmentView(color.texture, color.layer, color.mip), loadOp: color.load === 2 ? "load" : "clear", storeOp: color.store === 2 ? "discard" : "store", clearValue: color.clear };
				if (color.texture.dimension === 3) { attachment.depthSlice = color.layer; }
				if (color.resolve) { attachment.resolveTarget = G.attachmentView(color.resolve, 0, 0); }
				return attachment;
			}) };
			if (depth) {
				descriptor.depthStencilAttachment = { view: G.cachedView(depth.texture, "depth", {}), depthLoadOp: depth.depthLoad === 2 ? "load" : "clear", depthStoreOp: depth.depthStore === 2 ? "discard" : "store", depthClearValue: clearDepth };
				if (depth.texture.stencil) {
					descriptor.depthStencilAttachment.stencilLoadOp = depth.stencilLoad === 2 ? "load" : "clear";
					descriptor.depthStencilAttachment.stencilStoreOp = depth.stencilStore === 2 ? "discard" : "store";
					descriptor.depthStencilAttachment.stencilClearValue = depth.stencilClear;
				}
			}
			if (occlusion) { descriptor.occlusionQuerySet = occlusion.gpu; }
			E.render = E.commands().beginRenderPass(descriptor);
			E.indexFormat = null;
		});
	};
	G.renderEnd = function(batchId) {
		G.get(batchId).commands.push(function(E) {
			if (E.render) { E.render.end(); }
			E.render = null;
		});
	};
})

EM_JS(void, btrcWgInstallDraws, (void), {
	var G = Module.btrcGpu;
	G.setViewport = function(batchId, x, y, width, height, minDepth, maxDepth) {
		G.get(batchId).commands.push(function(E) { E.render.setViewport(x, y, width, height, minDepth, maxDepth); });
	};
	G.setScissor = function(batchId, x, y, width, height) {
		G.get(batchId).commands.push(function(E) { E.render.setScissorRect(x, y, width, height); });
	};
	G.setStencilReference = function(batchId, reference) {
		G.get(batchId).commands.push(function(E) { E.render.setStencilReference(reference); });
	};
	G.setBlendConstant = function(batchId, r, g, b, a) {
		G.get(batchId).commands.push(function(E) { E.render.setBlendConstant({ r: r, g: g, b: b, a: a }); });
	};
	G.setVertexBuffer = function(batchId, index, bufferId, offset) {
		var batch = G.get(batchId);
		var buffer = G.get(bufferId);
		G.use(batch, buffer, 0, 0);
		batch.commands.push(function(E) { E.render.setVertexBuffer(index, buffer.gpu, offset); });
	};
	G.setIndexBuffer = function(batchId, bufferId, format, offset) {
		var batch = G.get(batchId);
		var buffer = G.get(bufferId);
		G.use(batch, buffer, 0, 0);
		batch.commands.push(function(E) {
			E.indexFormat = format === 1 ? "uint16" : "uint32";
			E.render.setIndexBuffer(buffer.gpu, E.indexFormat, offset);
		});
	};
	/* Draw words: mode (0 draw, 1 indexed, 2 indirect, 3 indexed indirect),
	 * then the direct call's five arguments, or the indirect buffer, its
	 * offset, the draw count and the stride. */
	G.draw = function(batchId, pipelineId, vertex, pixel, drawPtr) {
		var batch = G.get(batchId);
		var pipeline = G.get(pipelineId);
		var first = pipeline.empty[0] ? null : G.bind(batch, pipeline.groups[0], vertex);
		var second = pipeline.groups.length === 2 && !pipeline.empty[1] ? G.bind(batch, pipeline.groups[1], pixel) : null;
		var at = drawPtr >> 2;
		var mode = HEAPU32[at];
		var a = HEAPU32[at + 1];
		var b = HEAPU32[at + 2];
		var c = HEAPU32[at + 3];
		var d = HEAPU32[at + 4];
		var e = HEAPU32[at + 5];
		var indirect = mode >= 2 ? G.get(a) : null;
		if (indirect) { G.use(batch, indirect, 0, 0); }
		batch.commands.push(function(E) {
			var pass = E.render;
			var indexed = mode === 1 || mode === 3;
			pass.setPipeline(pipeline.variant(pipeline.strip && indexed ? E.indexFormat : null));
			pass.setBindGroup(0, first ? first() : pipeline.empty[0]);
			if (pipeline.groups.length === 2) { pass.setBindGroup(1, second ? second() : pipeline.empty[1]); }
			if (mode === 0) { pass.draw(a, b, c, d); }
			else if (mode === 1) { pass.drawIndexed(a, b, c, d | 0, e); }
			else {
				for (var index = 0; index < c; index++) {
					if (indexed) { pass.drawIndexedIndirect(indirect.gpu, b + index * d); } else { pass.drawIndirect(indirect.gpu, b + index * d); }
				}
			}
		});
	};
})

EM_JS(void, btrcWgInstallEncode, (void), {
	var G = Module.btrcGpu;
	G.staging = function(dev, size) {
		var bucket = 4096;
		while (bucket < size) { bucket *= 2; }
		var pool = dev.stagingPool.get(bucket);
		if (pool && pool.length > 0) { return pool.pop(); }
		var buffer = dev.device.createBuffer({ label: "btrc readback staging", size: bucket, usage: GPUBufferUsage.MAP_READ | GPUBufferUsage.COPY_DST });
		buffer.btrcBucket = bucket;
		return buffer;
	};
	G.releaseStaging = function(dev, buffer) {
		var pool = dev.stagingPool.get(buffer.btrcBucket);
		if (!pool) {
			pool = [];
			dev.stagingPool.set(buffer.btrcBucket, pool);
		}
		if (pool.length < 4 && !dev.closed) { pool.push(buffer); } else { buffer.destroy(); }
	};
	/* Encodes and submits the batch. Returns the mirror readbacks to map. */
	G.encode = function(batch) {
		var dev = batch.dev;
		var E = { dev: dev, encoder: null, compute: null, render: null, indexFormat: null, scratch: null };
		E.commands = function() {
			if (!E.encoder) { E.encoder = dev.device.createCommandEncoder(); }
			return E.encoder;
		};
		E.computePass = function() {
			if (!E.compute) { E.compute = E.commands().beginComputePass(); }
			return E.compute;
		};
		E.endCompute = function() {
			if (E.compute) { E.compute.end(); }
			E.compute = null;
		};
		var downloads = [];
		/* The host's changes reach the device before the commands. */
		batch.uses.forEach(function(use, buffer) { G.flush(buffer); });
		batch.commands.forEach(function(command) { command(E); });
		E.endCompute();
		G.resolveOcclusions(E, batch, downloads);
		/* What the commands wrote goes back to the mirrors after them. */
		var hinted = new Set();
		if (batch.readbackHints) {
			batch.readbackHints.forEach(function(h) {
				var buffer = h.buffer;
				if (!buffer || !buffer.mirror) { return; }
				hinted.add(buffer);
				if (!h.length) { return; }
				var staging = G.staging(dev, h.length);
				E.commands().copyBufferToBuffer(buffer.gpu, h.begin, staging, 0, h.length);
				downloads.push({ buffer: buffer, staging: staging, begin: h.begin, end: h.end, length: h.length, mapped: false });
			});
		}
		batch.uses.forEach(function(use, buffer) {
			if (!buffer.mirror || hinted.has(buffer)) { return; }
			var limit = buffer.readbackLimit !== undefined ? buffer.readbackLimit : buffer.size;
			var capped = Math.min(use.end, limit);
			if (capped <= use.begin) { return; }
			var begin = Math.floor(use.begin / 4) * 4;
			var end = Math.min(buffer.aligned, Math.ceil(capped / 4) * 4);
			if (end <= begin) { return; }
			var staging = G.staging(dev, end - begin);
			E.commands().copyBufferToBuffer(buffer.gpu, begin, staging, 0, end - begin);
			downloads.push({ buffer: buffer, staging: staging, begin: begin, end: Math.min(buffer.size, capped), length: end - begin, mapped: false });
		});
		if (E.encoder) { dev.queue.submit([E.encoder.finish()]); }
		if (E.scratch) { E.scratch.destroy(); }
		return downloads;
	};
})

EM_JS(void, btrcWgInstallSubmit, (void), {
	var G = Module.btrcGpu;
	/* Runs when the batch's work, error scopes and readback maps have all
	 * settled: copies the readbacks into the mirrors and sets the fence. */
	G.settle = function(batch, fence, thrown, downloads, results) {
		var dev = batch.dev;
		var failure = thrown ? { status: 10, message: "WebGPU: " + G.reason(thrown) } : null;
		for (var index = 0; index < 3; index++) {
			if (results[index] && !failure) { failure = G.failure(results[index]); }
		}
		if (!failure && dev.pending) {
			failure = dev.pending;
			dev.pending = null;
		}
		if (dev.lost) { failure = { status: 6, message: dev.lost }; }
		downloads.forEach(function(download) {
			if (!download.mapped) {
				download.staging.destroy();
				if (!failure) { failure = { status: 10, message: "WebGPU: the browser could not map a readback buffer" }; }
				return;
			}
			if (!failure && download.buffer.alive) {
				var bytes = new Uint8Array(download.staging.getMappedRange(0, download.length), 0, download.end - download.begin);
				HEAPU8.set(bytes, download.buffer.mirror + download.begin);
			}
			download.staging.unmap();
			G.releaseStaging(dev, download.staging);
		});
		G.recycle(batch);
		if (failure) {
			fence.status = failure.status;
			fence.message = failure.status === 6 ? failure.message : "WebGPU: the batch failed: " + failure.message.replace("WebGPU: ", "");
		}
		fence.state = failure ? 2 : 1;
	};
	G.submit = function(batchId, errorPtr) {
		var batch = G.get(batchId);
		var dev = batch.dev;
		G.drop(batchId);
		if (dev.lost) {
			G.recycle(batch);
			return G.fail(errorPtr, 6, dev.lost);
		}
		var fence = { kind: "fence", state: 0, status: 0, message: "", promise: null };
		var downloads = [];
		var thrown = null;
		dev.device.pushErrorScope("validation");
		dev.device.pushErrorScope("out-of-memory");
		dev.device.pushErrorScope("internal");
		try { downloads = G.encode(batch); } catch (error) { thrown = error; }
		var quiet = function(promise) { return promise.then(function(value) { return value; }, function(error) { return error; }); };
		var waits = [quiet(dev.device.popErrorScope()), quiet(dev.device.popErrorScope()), quiet(dev.device.popErrorScope()), quiet(dev.queue.onSubmittedWorkDone())];
		downloads.forEach(function(download) {
			waits.push(download.staging.mapAsync(GPUMapMode.READ, 0, download.length).then(function() { download.mapped = true; }, function() {}));
		});
		var done = Promise.all(waits).then(function(results) {
			G.settle(batch, fence, thrown, downloads, results);
			dev.inFlight.delete(done);
		});
		dev.inFlight.add(done);
		fence.promise = done;
		return G.put(fence);
	};
})

EM_JS(void, btrcWgInstallFences, (void), {
	var G = Module.btrcGpu;
	G.fenceWait = async function(id, milliseconds) {
		var fence = G.get(id);
		if (fence.state !== 0) { return fence.state; }
		if (milliseconds < 0) {
			await fence.promise;
			return fence.state;
		}
		var timer = 0;
		await Promise.race([fence.promise, new Promise(function(resolve) { timer = setTimeout(resolve, milliseconds); })]);
		clearTimeout(timer);
		return fence.state;
	};
	G.fenceError = function(id, errorPtr) {
		var fence = G.get(id);
		G.fail(errorPtr, fence.status, fence.message);
	};
})

/* ------------------------------------------------------------------ */
/* JavaScript: canvas surfaces                                         */
/* ------------------------------------------------------------------ */

EM_JS(void, btrcWgInstallSurfaces, (void), {
	var G = Module.btrcGpu;
	/* The color spaces this browser's canvases take, as a mask of
	 * (1 << BtrcGpuColorSpace). Each is tried on a canvas of its own, and
	 * the configuration is read back where the browser allows that, so a
	 * setting the browser ignores does not count as supported. */
	G.canvasSpaces = function(dev) {
		if (dev.spaces >= 0) { return dev.spaces; }
		var accepts = function(configuration) {
			try {
				var context = document.createElement("canvas").getContext("webgpu");
				if (!context) { return false; }
				configuration.device = dev.device;
				context.configure(configuration);
				var applied = typeof context.getConfiguration === "function" ? context.getConfiguration() : null;
				context.unconfigure();
				if (!applied) { return !configuration.toneMapping; }
				return applied.colorSpace === configuration.colorSpace && (!configuration.toneMapping || (!!applied.toneMapping && applied.toneMapping.mode === configuration.toneMapping.mode));
			} catch (error) { return false; }
		};
		var mask = 3;
		if (accepts({ format: navigator.gpu.getPreferredCanvasFormat(), colorSpace: "display-p3" })) { mask |= 4; }
		if (accepts({ format: "rgba16float", colorSpace: "srgb-linear", toneMapping: { mode: "extended" } })) { mask |= 16; }
		dev.spaces = mask;
		return mask;
	};
	G.surfaceCreate = function(devId, selectorPtr, properties, errorPtr) {
		var dev = G.get(devId);
		if (dev.lost) { return G.fail(errorPtr, 6, dev.lost); }
		var selector = UTF8ToString(selectorPtr);
		var canvas = null;
		try { canvas = document.querySelector(selector); } catch (error) { canvas = null; }
		if (!canvas || typeof canvas.getContext !== "function") { return G.fail(errorPtr, 3, "WebGPU: no canvas matches the selector " + selector); }
		var context = canvas.getContext("webgpu");
		if (!context) { return G.fail(errorPtr, 2, "WebGPU: the canvas " + selector + " already draws with another context"); }
		var surface = { kind: "surface", dev: dev, canvas: canvas, context: context, frameId: 0 };
		surface.frameId = G.put({ kind: "texture", dev: dev, gpu: null, surface: surface, format: 0, dimension: 1, width: 0, height: 0, layers: 1, mips: 1, depth: false, stencil: false, views: {}, holds: 0, doomed: false });
		var at = properties >>> 2;
		HEAPU32[at] = surface.frameId;
		HEAPU32[at + 1] = G.canvasSpaces(dev);
		HEAPU32[at + 2] = G.formats.indexOf(navigator.gpu.getPreferredCanvasFormat());
		return G.put(surface);
	};
})

EM_JS(void, btrcWgInstallSurfaceConfigure, (void), {
	var G = Module.btrcGpu;
	G.surfaceConfigure = function(id, width, height, format, extended, readable, transparent, colorSpace, errorPtr) {
		var surface = G.get(id);
		var dev = surface.dev;
		if (dev.lost) { return G.fail(errorPtr, 6, dev.lost); }
		if (surface.canvas.width !== width) { surface.canvas.width = width; }
		if (surface.canvas.height !== height) { surface.canvas.height = height; }
		/* Extended range is linear sRGB in 16-bit float: 1.0 is SDR white
		 * and the browser maps values above it to the display's headroom. */
		var configuration = {
			/* A transparent canvas lets the page beneath it show through: its
			 * pixels are premultiplied, as the frames drawn into it are. */
			device: dev.device, format: G.formats[format], alphaMode: transparent ? "premultiplied" : "opaque",
			usage: GPUTextureUsage.RENDER_ATTACHMENT | (readable ? GPUTextureUsage.COPY_SRC : 0),
			colorSpace: extended ? "srgb-linear" : colorSpace === 2 ? "display-p3" : "srgb"
		};
		if (extended) { configuration.toneMapping = { mode: "extended" }; }
		try { surface.context.configure(configuration); }
		catch (error) {
			return G.fail(errorPtr, 2, "WebGPU: the canvas refused the configuration: " + G.reason(error));
		}
		var frame = G.get(surface.frameId);
		frame.format = format;
		frame.width = width;
		frame.height = height;
		return 1;
	};
	G.surfaceAcquire = function(id, size, errorPtr) {
		var surface = G.get(id);
		if (surface.dev.lost) { return G.fail(errorPtr, 8, surface.dev.lost); }
		var at = size >>> 2;
		HEAPU32[at] = surface.canvas.width;
		HEAPU32[at + 1] = surface.canvas.height;
		return 1;
	};
	G.surfaceDestroy = function(id) {
		var surface = G.get(id);
		try { surface.context.unconfigure(); } catch (error) {}
		G.drop(surface.frameId);
		G.drop(id);
	};
})

EM_JS(void, btrcWgInstallOcclusion, (void), {
	var G = Module.btrcGpu;
	G.occlusionPoolCreate = function(devId, count, mirrorPtr, errorPtr) {
		var dev = G.get(devId);
		if (dev.lost) { return G.fail(errorPtr, 6, dev.lost); }
		var querySet = null;
		var resolveBuffer = null;
		try {
			querySet = dev.device.createQuerySet({ type: "occlusion", count: count });
			resolveBuffer = dev.device.createBuffer({ label: "btrc occlusion resolve", size: count * 8, usage: GPUBufferUsage.QUERY_RESOLVE | GPUBufferUsage.COPY_SRC });
		} catch (error) {
			if (querySet) { querySet.destroy(); }
			if (resolveBuffer) { resolveBuffer.destroy(); }
			return G.fail(errorPtr, 4, "WebGPU: cannot create an occlusion query pool: " + G.reason(error));
		}
		return G.put({ kind: "occlusionPool", dev: dev, gpu: querySet, resolveBuffer: resolveBuffer, count: count, mirror: mirrorPtr, alive: true, holds: 0, doomed: false });
	};
	G.occlusionPoolDestroy = function(id) {
		var pool = G.get(id);
		G.drop(id);
		pool.alive = false;
		pool.mirror = 0;
		G.doom(pool);
	};
	G.batchOcclusionReset = function(batchId, poolId, first, count) {
		var batch = G.get(batchId);
		var pool = G.get(poolId);
		G.hold(batch, pool);
		batch.commands.push(function() {
			if (pool.alive && pool.mirror) { HEAPU8.fill(0, pool.mirror + first * 8, pool.mirror + (first + count) * 8); }
		});
	};
	G.batchOcclusionBegin = function(batchId, poolId, slot) {
		var batch = G.get(batchId);
		var pool = G.get(poolId);
		G.hold(batch, pool);
		var set = batch.occlusions.get(pool);
		if (!set) {
			set = new Set();
			batch.occlusions.set(pool, set);
		}
		set.add(slot);
		batch.commands.push(function(E) { E.render.beginOcclusionQuery(slot); });
	};
	G.batchOcclusionEnd = function(batchId) {
		G.get(batchId).commands.push(function(E) { E.render.endOcclusionQuery(); });
	};
	G.resolveOcclusions = function(E, batch, downloads) {
		batch.occlusions.forEach(function(slotSet, pool) {
			var slots = Array.from(slotSet).sort(function(a, b) { return a - b; });
			var i = 0;
			while (i < slots.length) {
				var start = slots[i];
				var end = start + 1;
				i++;
				while (i < slots.length && slots[i] === end) { end++; i++; }
				var begin = start * 8;
				var length = (end - start) * 8;
				E.commands().resolveQuerySet(pool.gpu, start, end - start, pool.resolveBuffer, begin);
				var staging = G.staging(batch.dev, length);
				E.commands().copyBufferToBuffer(pool.resolveBuffer, begin, staging, 0, length);
				downloads.push({ buffer: pool, staging: staging, begin: begin, end: begin + length, length: length, mapped: false });
			}
		});
	};
})

/* ------------------------------------------------------------------ */
/* The C to JavaScript calls                                           */
/* ------------------------------------------------------------------ */

EM_JS(int, btrcWgHasApi, (void), { return Module.btrcGpu.hasApi() ? 1 : 0; })
EM_ASYNC_JS(int, btrcWgProbe, (void), { return await Module.btrcGpu.probe(); })
EM_ASYNC_JS(int, btrcWgDeviceOpen, (int lowPower, double* info, char* name, BtrcGpuError* error), { return await Module.btrcGpu.deviceOpen(lowPower, info, name, error); })
EM_JS(void, btrcWgDeviceClose, (int device), { Module.btrcGpu.deviceClose(device); })
EM_ASYNC_JS(int, btrcWgWaitIdle, (int device, double milliseconds), { return await Module.btrcGpu.waitIdle(device, milliseconds); })
EM_JS(int, btrcWgDeviceLost, (int device, BtrcGpuError* error), {
	var dev = Module.btrcGpu.get(device);
	if (!dev.lost) { return 0; }
	Module.btrcGpu.fail(error, 6, dev.lost);
	return 1;
})
EM_JS(int, btrcWgBufferCreate, (int device, double size, double aligned, int usage, unsigned char* mirror, uint32_t* dirty, const char* label, BtrcGpuError* error), { return Module.btrcGpu.bufferCreate(device, size, aligned, usage, mirror, dirty, label, error); })
EM_JS(void, btrcWgBufferDestroy, (int buffer), { Module.btrcGpu.bufferDestroy(buffer); })
EM_JS(int, btrcWgTextureCreate, (int device, int dimension, int format, int width, int height, int depth, int mips, int samples, int usage, int depthFormat, int stencil, const char* label, BtrcGpuError* error), { return Module.btrcGpu.textureCreate(device, dimension, format, width, height, depth, mips, samples, usage, depthFormat, stencil, label, error); })
EM_JS(void, btrcWgTextureDestroy, (int texture), { Module.btrcGpu.textureDestroy(texture); })
EM_JS(int, btrcWgSamplerCreate, (int device, int minFilter, int magFilter, int mipFilter, int addressU, int addressV, int addressW, int anisotropy, BtrcGpuError* error), { return Module.btrcGpu.samplerCreate(device, minFilter, magFilter, mipFilter, addressU, addressV, addressW, anisotropy, error); })
EM_JS(void, btrcWgDrop, (int object), { Module.btrcGpu.drop(object); })
EM_ASYNC_JS(int, btrcWgComputePipeline, (int device, const uint32_t* shader, BtrcGpuError* error), { return await Module.btrcGpu.computePipeline(device, shader, error); })
EM_ASYNC_JS(int, btrcWgRenderPipeline, (int device, const uint32_t* words, BtrcGpuError* error), { return await Module.btrcGpu.renderPipeline(device, words, error); })
EM_JS(int, btrcWgBatchBegin, (int device, BtrcGpuError* error), { return Module.btrcGpu.batchBegin(device, error); })
EM_JS(void, btrcWgBatchDiscard, (int batch), { Module.btrcGpu.batchDiscard(batch); })
EM_JS(int, btrcWgSubmit, (int batch, BtrcGpuError* error), { return Module.btrcGpu.submit(batch, error); })
EM_JS(void, btrcWgDispatch, (int batch, int pipeline, const uint32_t* words, double x, double y, double z, int indirect, double indirectOffset, int aliased), { Module.btrcGpu.dispatch(batch, pipeline, words, x, y, z, indirect, indirectOffset, aliased); })
EM_JS(void, btrcWgCopyBuffer, (int batch, int source, double sourceOffset, int destination, double destinationOffset, double size, double whole), { Module.btrcGpu.copyBuffer(batch, source, sourceOffset, destination, destinationOffset, size, whole); })
EM_JS(void, btrcWgCopyTexture, (int batch, const uint32_t* source, const uint32_t* destination), { Module.btrcGpu.copyTexture(batch, source, destination); })
EM_JS(void, btrcWgCopyTexels, (int batch, int buffer, const uint32_t* region, double offset, double bytesPerRow, double rowsPerImage, double end, int rows, int toTexture), { Module.btrcGpu.copyTexels(batch, buffer, region, offset, bytesPerRow, rowsPerImage, end, rows, toTexture); })
EM_JS(void, btrcWgGenerateMipmaps, (int batch, int texture), { Module.btrcGpu.generateMipmaps(batch, texture); })
EM_JS(void, btrcWgRenderBegin, (int batch, const uint32_t* words, const float* clears, double clearDepth), { Module.btrcGpu.renderBegin(batch, words, clears, clearDepth); })
EM_JS(void, btrcWgRenderEnd, (int batch), { Module.btrcGpu.renderEnd(batch); })
EM_JS(void, btrcWgSetViewport, (int batch, double x, double y, double width, double height, double minDepth, double maxDepth), { Module.btrcGpu.setViewport(batch, x, y, width, height, minDepth, maxDepth); })
EM_JS(void, btrcWgSetScissor, (int batch, double x, double y, double width, double height), { Module.btrcGpu.setScissor(batch, x, y, width, height); })
EM_JS(void, btrcWgSetStencilReference, (int batch, double reference), { Module.btrcGpu.setStencilReference(batch, reference); })
EM_JS(void, btrcWgSetBlendConstants, (int batch, double r, double g, double b, double a), { Module.btrcGpu.setBlendConstant(batch, r, g, b, a); })
EM_JS(void, btrcWgSetVertexBuffer, (int batch, int index, int buffer, double offset), { Module.btrcGpu.setVertexBuffer(batch, index, buffer, offset); })
EM_JS(void, btrcWgSetIndexBuffer, (int batch, int buffer, int format, double offset), { Module.btrcGpu.setIndexBuffer(batch, buffer, format, offset); })
EM_JS(void, btrcWgDraw, (int batch, int pipeline, const uint32_t* vertex, const uint32_t* pixel, const uint32_t* draw), { Module.btrcGpu.draw(batch, pipeline, vertex, pixel, draw); })
EM_JS(int, btrcWgFenceState, (int fence), { return Module.btrcGpu.get(fence).state; })
EM_ASYNC_JS(int, btrcWgFenceWait, (int fence, double milliseconds), { return await Module.btrcGpu.fenceWait(fence, milliseconds); })
EM_JS(void, btrcWgFenceError, (int fence, BtrcGpuError* error), { Module.btrcGpu.fenceError(fence, error); })
EM_JS(int, btrcWgSurfaceCreate, (int device, const char* selector, uint32_t* properties, BtrcGpuError* error), { return Module.btrcGpu.surfaceCreate(device, selector, properties, error); })
EM_JS(int, btrcWgSurfaceConfigure, (int surface, int width, int height, int format, int extended, int readable, int transparent, int colorSpace, BtrcGpuError* error), { return Module.btrcGpu.surfaceConfigure(surface, width, height, format, extended, readable, transparent, colorSpace, error); })
EM_JS(int, btrcWgSurfaceAcquire, (int surface, uint32_t* size, BtrcGpuError* error), { return Module.btrcGpu.surfaceAcquire(surface, size, error); })
EM_JS(void, btrcWgSurfaceDestroy, (int surface), { Module.btrcGpu.surfaceDestroy(surface); })
EM_JS(int, btrcWgOcclusionPoolCreate, (int device, int count, uint64_t* mirror, BtrcGpuError* error), { return Module.btrcGpu.occlusionPoolCreate(device, count, mirror, error); })
EM_JS(void, btrcWgOcclusionPoolDestroy, (int pool), { Module.btrcGpu.occlusionPoolDestroy(pool); })
EM_JS(void, btrcWgBatchOcclusionReset, (int batch, int pool, int first, int count), { Module.btrcGpu.batchOcclusionReset(batch, pool, first, count); })
EM_JS(void, btrcWgBatchOcclusionBegin, (int batch, int pool, int slot), { Module.btrcGpu.batchOcclusionBegin(batch, pool, slot); })
EM_JS(void, btrcWgBatchOcclusionEnd, (int batch), { Module.btrcGpu.batchOcclusionEnd(batch); })

EM_JS(void, btrcWgBufferSetReadbackLimit, (int bufferId, double limitBytes), {
	var buffer = Module.btrcGpu.get(bufferId);
	if (buffer) { buffer.readbackLimit = limitBytes; }
})

EM_JS(void, btrcWgBatchNoteReadbackRange, (int batchId, int bufferId, double begin, double end, double length), {
	var G = Module.btrcGpu;
	var batch = G.get(batchId);
	var buffer = G.get(bufferId);
	if (!batch || !buffer || !buffer.mirror) { return; }
	G.hold(batch, buffer);
	if (!batch.readbackHints) { batch.readbackHints = []; }
	batch.readbackHints.push({ buffer: buffer, begin: begin, end: end, length: length });
})

/* ------------------------------------------------------------------ */
/* Helpers                                                             */
/* ------------------------------------------------------------------ */

#if defined(__GNUC__) || defined(__clang__)
static bool wg_fail(BtrcGpuError* error, BtrcGpuStatus status, const char* format, ...) __attribute__((format(printf, 3, 4)));
#endif

static bool wg_fail(BtrcGpuError* error, BtrcGpuStatus status, const char* format, ...) {
    if (error != NULL) {
        va_list arguments;
        error->status = status;
        va_start(arguments, format);
        vsnprintf(error->message, sizeof error->message, format, arguments);
        va_end(arguments);
    }
    return false;
}

static void wg_install(void) {
    static bool installed = false;
    if (installed) { return; }
    btrcWgInstallDevice();
    btrcWgInstallDeviceOpen();
    btrcWgInstallResources();
    btrcWgInstallViews();
    btrcWgInstallPipelines();
    btrcWgInstallCompute();
    btrcWgInstallRenderParts();
    btrcWgInstallRender();
    btrcWgInstallMipmapPipeline();
    btrcWgInstallBatches();
    btrcWgInstallBindings();
    btrcWgInstallCopies();
    btrcWgInstallPasses();
    btrcWgInstallDraws();
    btrcWgInstallEncode();
    btrcWgInstallSubmit();
    btrcWgInstallFences();
    btrcWgInstallSurfaces();
    btrcWgInstallSurfaceConfigure();
    btrcWgInstallOcclusion();
    installed = true;
}

/* Every variadic call in the policy has a fixed, checked signature. */
#define wg_format_texel_size btrc_gpu_format_texel_size
#define wg_fail_d wg_fail
#define wg_fail_lll wg_fail
#define wg_fail_l wg_fail
#define wg_fail_s wg_fail
#define wg_fail_ss wg_fail
#define wg_fail_su wg_fail
#define wg_fail_suu wg_fail
#define wg_fail_u wg_fail
#define wg_fail_uuu wg_fail
#define wg_fail_uu wg_fail
#include "WebGPUPolicy.generated.h"
#undef wg_fail_d
#undef wg_fail_l
#undef wg_fail_lll
#undef wg_fail_s
#undef wg_fail_ss
#undef wg_fail_su
#undef wg_fail_suu
#undef wg_fail_u
#undef wg_fail_uu
#undef wg_fail_uuu
#undef wg_format_texel_size

static bool wg_available(void) {
    static int known = -1;
    return wg_probe(&known);
}

static BtrcGpuBuffer* wg_buffer_wrap_host(BtrcGpuDevice* device, const BtrcGpuBufferDescriptor* descriptor, void* bytes, BtrcGpuHostRelease release, void* context, BtrcGpuError* error) {
    (void)device;
    (void)descriptor;
    (void)bytes;
    (void)release;
    (void)context;
    wg_fail(error, BTRC_GPU_UNSUPPORTED, "WebGPU: a browser cannot share host memory with the GPU without a copy");
    return NULL;
}

static BtrcGpuFenceState wg_fence_state(BtrcGpuFence* fence) { return (BtrcGpuFenceState)wg_observe_fence(fence, 0, NULL); }

static BtrcGpuFenceState wg_fence_wait(BtrcGpuFence* fence, uint64_t timeoutNanoseconds, BtrcGpuError* error) {
    return (BtrcGpuFenceState)wg_observe_fence(fence, timeoutNanoseconds, error);
}

/* The table                                                           */
/* ------------------------------------------------------------------ */

static const BtrcGpuDriver wg_driver = {
    .abi = BTRC_GPU_DRIVER_ABI,
    .backend = BTRC_GPU_BACKEND_WEBGPU,
    .name = "webgpu",
    .available = wg_available,
    .device_open = wg_device_open,
    .device_close = wg_device_close,
    .device_info = wg_device_info,
    .device_wait_idle = wg_device_wait_idle,
    .buffer_create = wg_buffer_create,
    .buffer_wrap_host = wg_buffer_wrap_host,
    .buffer_destroy = wg_buffer_destroy,
    .buffer_contents = wg_buffer_contents,
    .buffer_did_modify = wg_buffer_did_modify,
    .texture_create = wg_texture_create,
    .texture_destroy = wg_texture_destroy,
    .sampler_create = wg_sampler_create,
    .sampler_destroy = wg_sampler_destroy,
    .compute_pipeline_create = wg_compute_pipeline_create,
    .render_pipeline_create = wg_render_pipeline_create,
    .pipeline_destroy = wg_pipeline_destroy,
    .batch_begin = wg_batch_begin,
    .batch_discard = wg_batch_discard,
    .batch_submit = wg_batch_submit,
    .batch_dispatch = wg_batch_dispatch,
    .batch_dispatch_indirect = wg_batch_dispatch_indirect,
    .batch_copy_buffer = wg_batch_copy_buffer,
    .batch_copy_texture = wg_batch_copy_texture,
    .batch_copy_buffer_to_texture = wg_batch_copy_buffer_to_texture,
    .batch_copy_texture_to_buffer = wg_batch_copy_texture_to_buffer,
    .batch_generate_mipmaps = wg_batch_generate_mipmaps,
    .batch_render_begin = wg_batch_render_begin,
    .batch_render_end = wg_batch_render_end,
    .batch_set_viewport = wg_batch_set_viewport,
    .batch_set_scissor = wg_batch_set_scissor,
    .batch_set_stencil_reference = wg_batch_set_stencil_reference,
    .batch_set_vertex_buffer = wg_batch_set_vertex_buffer,
    .batch_set_index_buffer = wg_batch_set_index_buffer,
    .batch_draw = wg_batch_draw,
    .batch_draw_indexed = wg_batch_draw_indexed,
    .batch_draw_indirect = wg_batch_draw_indirect,
    .batch_present = wg_batch_present,
    .fence_state = wg_fence_state,
    .fence_wait = wg_fence_wait,
    .fence_destroy = wg_fence_destroy,
    .surface_create = wg_surface_create,
    .surface_configure = wg_surface_configure,
    .surface_acquire = wg_surface_acquire,
    .surface_discard = wg_surface_discard,
    .surface_destroy = wg_surface_destroy,
    /* No vendor GEMM: Library.GPU.Blas runs its portable kernel. */
    .blas_gemm = NULL,
    /* No stage fusion: the front dispatches the stages one by one. */
    .fused_pipeline_create = NULL,
    .surface_capabilities = wg_surface_capabilities,
    /* No GPU timestamps: the browser's timestamp-query feature is optional
     * and quantized, so the front reports none. */
    .fence_gpu_time = NULL,
    /* DMA-BUF import is Linux-only. */
    .texture_import_dmabuf = NULL,
    .batch_present_damaged = NULL,
    .texture_create_shared = NULL,
    .batch_texture_share = NULL,
    .batch_set_blend_constants = wg_batch_set_blend_constants,
    .batch_set_stencil_reference_separate = wg_batch_set_stencil_reference_separate,
    .occlusion_pool_create = wg_occlusion_pool_create,
    .occlusion_pool_destroy = wg_occlusion_pool_destroy,
    .occlusion_pool_reset = wg_occlusion_pool_reset,
    .batch_occlusion_reset = wg_batch_occlusion_reset,
    .batch_occlusion_begin = wg_batch_occlusion_begin,
    .batch_occlusion_end = wg_batch_occlusion_end,
    .occlusion_pool_read = wg_occlusion_pool_read,
    .buffer_set_readback_limit = wg_buffer_set_readback_limit,
    .batch_note_readback_range = wg_batch_note_readback_range,
};

const BtrcGpuDriver* btrc_gpu_webgpu_driver(void) { return &wg_driver; }
