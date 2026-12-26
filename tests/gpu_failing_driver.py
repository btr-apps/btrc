"""A program that runs each GPU operation once for every driver call that it makes, with that call failing.

The program is built as always. Then `rebuild` puts a line in front of the body of some functions in a copy of the
generated C, compiles those files again, and links them with the other objects. The functions are named one by one, and
each has to be there exactly once. `DRIVER_C` is C written by hand for these tests only: it counts the calls.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import NamedTuple
from unittest import mock

import test_stdlib_gpu_xplat as gpu_apps
from gpu_rule_scenes import RULES_SRC
from manifests import here
from test_stdlib_gpu_faults import copy_gpu, library_with_headless_surfaces

OPEN_RESOURCES_SRC = """//! OpenResources: how many resources a device has open, for tests.

import Library.GPU.Device;
import Library.Core.Collections.Handle;
import Library.GPU.ResourceTable;

public i64 openResources(GPUDevice dev) {
\tGPUResourceTable table = dev.gpuImpl.resources;
\treturn table.bufferIds.length + table.textureIds.length + table.samplerIds.length + table.renderIds.length + table.computeIds.length;
}
"""

# Runs each operation once for each driver call that it makes, with that call failing.
FAILING_SRC = """
/// Asks the driver's side of the test. The test replaces the body of this function in the generated C.
i64 driver(i64 what, i64 number) {
	return what + number;
}

/// Call `number` from now on fails, or none if it's 0.
const i64 FAIL_ONE = 0;
/// The same, and Metal gives no reason.
const i64 FAIL_SILENTLY = 1;
/// Call `number` fails and every later one: the device went away.
const i64 FAIL_ALL = 2;
/// How many calls there were since the last of these three.
const i64 CALLS = 3;
/// The number of the function that failed first.
const i64 FAILED = 4;
/// How many native objects the program holds, and how many bytes the device has allocated.
const i64 LIVE = 5;
const i64 BYTES = 6;
/// Like FAIL_ALL, with a new device for each run.
const i64 LOSE = 7;
/// Whether GPU_TEST_LOSES is set. A program for Windows can't ask `Env`.
const i64 WANTS_LOSE = 8;

/// A device, and the way to get a swapchain of it.
interface IStage {
	GPUDevice device();
	/// Runs `use` with a swapchain of the device, which ends afterwards.
	void withChain(Function<void(IGPUSwapchain)> use);
}

/// A stage whose swapchains need no window.
class OffscreenStage implements IStage {
	GPUDevice dev;

	OffscreenStage(GPUBackendKind kind) {
		self.dev = kind == GPUBackendKind.Software ? openSoftware() : createForBackend(kind);
	}

	public GPUDevice device() {
		return self.dev;
	}

	public void withChain(Function<void(IGPUSwapchain)> use) {
		IGPUSwapchain chain = self.dev.createSwapchain(SwapchainDesc(N, N)); try {
			use(chain);
		} finally { chain.close(); }
	}
}

/// The objects that stay open while the operations run.
class Rig {
	Function<IStage()> open;
	Function<Kernels()> kernels;
	IStage stage;
	GPUDevice dev;
	Canvas canvas;
	GPURenderPipeline columns;
	GPUComputePipeline copy;
	IGPUSwapchain chain;
	GPUBuffer words;
	GPUBuffer pixels;
	GPUTexture smooth;
	GPUTexture mips;
	GPUTexture twin;
	GPUTexture depth;

	Rig(Function<IStage()> open, Function<Kernels()> kernels, IStage stage, GPURenderPipeline columns, GPUComputePipeline copy, IGPUSwapchain chain) {
		GPUDevice dev = stage.device();
		self.open = open;
		self.kernels = kernels;
		self.stage = stage;
		self.dev = dev;
		self.canvas = Canvas(dev);
		self.columns = columns;
		self.copy = copy;
		self.chain = chain;
		self.words = dev.createBuffer(4096, BUFFER_USAGE_STORAGE | COPIED);
		self.pixels = dev.createBuffer(4096, BUFFER_USAGE_STORAGE | COPIED);
		self.smooth = dev.createTextureWithDesc(GPUTextureDesc(N, N, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, sampleCount = 4));
		self.mips = dev.createTexture(N, N, GPUFormat.RGBA8Unorm, DRAWN | COPY_BOTH | TEXTURE_USAGE_SAMPLED, 3);
		self.twin = dev.createTexture(N, N, GPUFormat.RGBA8UnormSRGB, COPY_BOTH);
		self.depth = dev.createTexture(N, N, GPUFormat.D32FloatStencil8, DRAWN);
	}

	void close() {
		self.depth.close();
		self.twin.close();
		self.mips.close();
		self.smooth.close();
		self.pixels.close();
		self.words.close();
		self.canvas.close();
	}
}

void openDevice(Rig rig) {
	GPUDevice dev = rig.open().device(); try {
		makeBuffer(dev);
	} finally { dev.close(); }
}

void makeBuffer(GPUDevice dev) {
	GPUBuffer made = dev.createBuffer(4096, BUFFER_USAGE_STORAGE); try {
		made.writeBytes(0, floats([1.0]));
	} finally { made.close(); }
}

/// Reads what is new, so that zeros come first, and writes to a buffer that is too large for the memory that the CPU can
/// reach on some cards.
void useNew(Rig rig) {
	GPUDevice dev = rig.dev;
	GPUTexture texture = dev.createTexture(N, N, GPUFormat.RGBA8Unorm, COPY_BOTH); try {
	GPUBuffer large = dev.createBuffer(131072, BUFFER_USAGE_STORAGE | COPIED); try {
		GPUCommandEncoder enc = dev.createCommandEncoder();
		enc.copyTextureToBuffer(TextureRegion(texture.id, 0, 0, N, N), BufferRows(rig.pixels.id, 0, 256));
		enc.copyBufferToBuffer(large.id, 0, rig.pixels.id, 2048, 64);
		large.writeBytes(16, floats([1.0]));
		dev.queue.submit(enc.finish());
		large.writeBytes(0, floats([2.0]));
		large.readBytes(0, 64);
	} finally { large.close(); } } finally { texture.close(); }
}

void makeTextures(Rig rig) {
	GPUDevice dev = rig.dev;
	GPUTexture stored = dev.createTexture(N, N, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_STORAGE | TEXTURE_USAGE_SAMPLED, 2); try {
	GPUTexture smooth = dev.createTextureWithDesc(GPUTextureDesc(N, N, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, sampleCount = 4)); try {
	GPUTexture depth = dev.createTexture(N, N, GPUFormat.D32FloatStencil8, DRAWN); try {
	GPUSampler sampler = dev.createSampler(); try {
	} finally { sampler.close(); } } finally { depth.close(); } } finally { smooth.close(); } } finally { stored.close(); }
}

void makePipelines(GPUDevice dev, Kernels k) {
	GPUComputePipeline copy = dev.createComputePipeline(k.copy); try {
	GPURenderPipeline plain = pulledPipeline(dev, k, GPUTopology.TriangleList, 1); try {
	GPURenderPipeline deep = pulledPipeline(dev, k, GPUTopology.TriangleStrip, 2, null, DepthStencilState(GPUFormat.D32FloatStencil8, depthWrite = true, stencilFront = StencilFaceState())); try {
	} finally { deep.close(); } } finally { plain.close(); } } finally { copy.close(); }
}

/// Compiles the shaders, which a device does once for each source.
void compileShaders(Rig rig) {
	GPUDevice dev = rig.open().device(); try {
		makePipelines(dev, rig.kernels());
	} finally { dev.close(); }
}

void makeSwapchain(Rig rig) {
	rig.stage.withChain((chain) => { showFrame(rig, chain); });
}

/// Eight columns, each three with one shade, into `target`.
void drawColumns(GPUCommandEncoder enc, Rig rig) {
	enc.setRenderPipeline(rig.columns.id);
	rig.canvas.bind(enc);
	enc.draw(6, 8);
	enc.endRenderPass();
}

/// The next frame of `chain`. A surface without a window can need a moment to give the last one back.
SwapchainFrame acquire(Rig rig, IGPUSwapchain chain) {
	for (i32 tries = 0; tries < 1000; tries += 1) {
		SwapchainFrame? frame = chain.acquireNextDrawable(rig.dev.queue.poll());
		if (frame != null) {
			return frame;
		}
		if (driver(FAILED, 0) >= 0) {
			break;
		}
		Clock.sleepMillis(1);
	}
	throw StateError("the swapchain has no frame");
}

/// Draws a frame of `chain`, reads it back, and shows it. Says how it went.
string showFrame(Rig rig, IGPUSwapchain chain, bool apart = false) {
	SwapchainFrame frame = acquire(rig, chain);
	rig.dev.queue.waitFor(submitFrame(rig, chain, frame, apart));
	MemoryRange<u8> first = rig.pixels.readBytes(0, 4);
	return f"{first[0]} {first[1]} {first[2]} {first[3]}";
}

i64 submitFrame(Rig rig, IGPUSwapchain chain, SwapchainFrame frame, bool apart) {
	try {
		GPUCommandEncoder enc = rig.dev.createCommandEncoder();
		enc.beginRenderPass(ColorAttachmentDesc(frame.textureId, clearColor = f64x4(0.2, 0.4, 0.6, 1.0)));
		enc.endRenderPass();
		enc.copyTextureToBuffer(TextureRegion(frame.textureId, 0, 0, N, N), BufferRows(rig.pixels.id, 0, 256));
		if (!apart) {
			return rig.dev.queue.submitAndPresent(enc.finish(), chain, frame);
		}
		i64 ticket = rig.dev.queue.submit(enc.finish());
		chain.present(frame, ticket);
		return ticket;
	} finally {
		// Nothing happens to a frame that was shown, or that came back by itself.
		chain.cancel(frame);
	}
}

/// Resizes while a frame is still on its way.
void resize(Rig rig) {
	try {
		submitFrame(rig, rig.chain, acquire(rig, rig.chain), false);
	} finally {
		rig.chain.resize(rig.chain.width == N ? N * 2 : N, rig.chain.height);
	}
}

/// Every kind of work in one command buffer.
void submitAll(Rig rig) {
	GPUCommandEncoder enc = rig.dev.createCommandEncoder();
	enc.beginComputePass();
	enc.setComputePipeline(rig.copy.id);
	enc.bindBuffer(0, rig.words.id);
	enc.bindBuffer(1, rig.pixels.id);
	enc.dispatch(4);
	enc.endComputePass();
	enc.copyBufferToBuffer(rig.words.id, 0, rig.pixels.id, 512, 64);
	enc.copyBufferToTexture(BufferRows(rig.words.id, 0, 256), TextureRegion(rig.mips.id, 0, 0, N, N));
	enc.copyTextureToTexture(TextureRegion(rig.mips.id, 0, 0, N, N), TextureRegion(rig.twin.id, 0, 0, N, N));
	enc.generateMipmaps(rig.mips.id);
	enc.copyTextureToBuffer(TextureRegion(rig.mips.id, 0, 0, N / 2, N / 2, 1), BufferRows(rig.pixels.id, 2048, 256));
	enc.beginRenderPassWithDesc(RenderPassDesc([ColorAttachmentDesc(rig.smooth.id, resolveTargetId = rig.canvas.color.id)]));
	enc.endRenderPass();
	enc.beginRenderPass(ColorAttachmentDesc(rig.canvas.color.id));
	drawColumns(enc, rig);
	rig.dev.queue.submit(enc.finish());
	// The submission may still read what this writes.
	rig.words.writeBytes(0, floats([2.0]));
	rig.dev.queue.poll();
}

void readBack(Rig rig) {
	rig.words.readBytes(0, 64);
	rig.canvas.color.readMipBytes(0, 0);
	rig.depth.readMipBytes(0, 0);
	rig.dev.queue.waitIdle();
}

/// Closes a device that still works.
void closeBusy(Rig rig) {
	GPUDevice dev = rig.open().device(); try {
	GPUBuffer a = dev.createBuffer(4096, COPIED); try {
	GPUBuffer b = dev.createBuffer(4096, COPIED); try {
		copyBytes(dev, a, 0, b, 0, 4096);
	} finally { b.close(); } } finally { a.close(); } } finally { dev.close(); }
}

/// The message of the error that `run` throws, or "".
string failure(Function<void()> run) {
	try {
		run();
		return "";
	} catch (IError e) {
		string text = e.message();
		return text.isEmpty ? "an error without a message" : text;
	}
}

/// One more frame, in the picture and on the swapchain.
string nextFrame(Rig rig) {
	GPUCommandEncoder enc = rig.canvas.begin();
	drawColumns(enc, rig);
	rig.dev.queue.submit(enc.finish());
	string seen = picture(rig.canvas.color);
	return f"{seen} {showFrame(rig, rig.chain)}";
}

/// What a run may not change.
string held(Rig rig) {
	return f"{openResources(rig.dev)} resources, {driver(LIVE, 0)} objects, {driver(BYTES, 0)} bytes";
}

/// Runs `op` once for each driver call that it makes, with that call failing in the way `kind`, and prints each run in a
/// line: the kind, the number of the call and of the function, the error, the error that came later, and what was wrong
/// afterwards.
void failEach(Rig rig, i64 kind, string name, Function<void()> op) {
	driver(FAIL_ONE, 0);
	op();
	string good = nextFrame(rig);
	op();
	nextFrame(rig);
	string before = held(rig);
	driver(FAIL_ONE, 0);
	op();
	i64 calls = driver(CALLS, 0);
	Console.print(f"{name}\\t{kind}\\t{calls}");
	for (i64 n = 1; n <= calls; n += 1) {
		driver(kind, n);
		string first = failure(op);
		i64 failed = driver(FAILED, 0);
		string later = failure(() => rig.dev.queue.waitIdle());
		driver(FAIL_ONE, 0);
		string wrong = "";
		for (i32 f = 0; f < 3; f += 1) {
			string frame = "";
			string thrown = failure(() => { frame = nextFrame(rig); });
			if (!thrown.isEmpty || frame != good) {
				wrong = f"frame {f + 1} of 3: {thrown.isEmpty ? frame : thrown}";
			}
		}
		string after = held(rig);
		if (after != before) {
			wrong = f"{wrong} {after}, not {before}";
		}
		Console.print(f"\\t{n}\\t{failed}\\t{first}\\t{later}\\t{wrong}");
	}
}

void withSwapchain(Function<IStage()> open, Function<Kernels()> kernels, IStage stage, GPURenderPipeline columns, GPUComputePipeline copy, Function<void(Rig)> use) {
	stage.withChain((chain) => {
		Rig rig = Rig(open, kernels, stage, columns, copy, chain); try {
			use(rig);
		} finally { rig.close(); }
	});
}

/// Runs `use` with a new device and the objects that the operations need.
void withRig(Function<IStage()> open, Function<Kernels()> kernels, Function<void(Rig)> use) {
	IStage stage = open();
	GPUDevice dev = stage.device(); try {
	Kernels k = kernels();
	GPURenderPipeline columns = pulledPipeline(dev, k, GPUTopology.TriangleList, 3); try {
	GPUComputePipeline copy = dev.createComputePipeline(k.copy); try {
		withSwapchain(open, kernels, stage, columns, copy, use);
	} finally { copy.close(); } } finally { columns.close(); } } finally { dev.close(); }
}

/// Runs `op` once for each driver call that it makes, with the device gone from that call on, and prints each run like
/// `failEach`. The device stays gone, so each run has its own, and everything closes without it.
void loseEach(Function<IStage()> open, Function<Kernels()> kernels, string name, Function<void(Rig)> op) {
	i64 calls = 0;
	withRig(open, kernels, (rig) => {
		op(rig);
		nextFrame(rig);
		driver(FAIL_ONE, 0);
		op(rig);
		calls = driver(CALLS, 0);
	});
	i64 before = driver(LIVE, 0);
	Console.print(f"{name}\\t{LOSE}\\t{calls}");
	for (i64 n = 1; n <= calls; n += 1) {
		string first = "";
		string later = "";
		i64 failed = -1;
		string closing = failure(() => withRig(open, kernels, (rig) => {
			op(rig);
			nextFrame(rig);
			driver(FAIL_ALL, n);
			first = failure(() => op(rig));
			later = failure(() => { nextFrame(rig); });
			failed = driver(FAILED, 0);
		}));
		driver(FAIL_ONE, 0);
		string wrong = closing.isEmpty ? "" : f"closing: {closing}";
		if (later.isEmpty) {
			wrong = f"{wrong} a frame went on without the device";
		}
		if (driver(LIVE, 0) != before) {
			wrong = f"{wrong} {driver(LIVE, 0)} objects, not {before}";
		}
		Console.print(f"\\t{n}\\t{failed}\\t{first}\\t{later}\\t{wrong}");
	}
}

struct Operation {
	string name;
	Function<void(Rig)> run;

	Operation(string name, Function<void(Rig)> run) {
		self.name = name;
		self.run = run;
	}
}

/// Runs every operation with every call failing, in each of `kinds`.
void failEverything(Function<IStage()> open, Function<Kernels()> kernels, Vector<i64> kinds) {
	Vector<Operation> operations = [
		Operation("open a device", (rig) => openDevice(rig)),
		Operation("make a buffer", (rig) => makeBuffer(rig.dev)),
		Operation("make textures", (rig) => makeTextures(rig)),
		Operation("use what is new", (rig) => useNew(rig)),
		Operation("make pipelines", (rig) => makePipelines(rig.dev, rig.kernels())),
		Operation("compile shaders", (rig) => compileShaders(rig)),
		Operation("make a swapchain", (rig) => makeSwapchain(rig)),
		Operation("show a frame", (rig) => { showFrame(rig, rig.chain); }),
		Operation("submit, then present", (rig) => { showFrame(rig, rig.chain, true); }),
		Operation("resize", (rig) => resize(rig)),
		Operation("submit", (rig) => submitAll(rig)),
		Operation("read back", (rig) => readBack(rig)),
		Operation("close while busy", (rig) => closeBusy(rig))
	];
	for kind in kinds {
		if (kind == LOSE) {
			for operation in operations {
				loseEach(open, kernels, operation.name, operation.run);
			}
		} else {
			withRig(open, kernels, (rig) => {
				for operation in operations {
					failEach(rig, kind, operation.name, () => operation.run(rig));
				}
			});
		}
	}
}

/// Draws 20 frames without asking the queue in between, so that only the swapchain can tell which ones are done.
void drawUnasked(IStage stage) {
	GPUDevice dev = stage.device(); try {
		GPUQueue queue = dev.queue;
		GPUCommandEncoder enc = dev.createCommandEncoder();
		string error = failure(() => stage.withChain((chain) => {
			i32 drawn = 0;
			for (i32 tries = 0; tries < 5000 && drawn < 20; tries += 1) {
				SwapchainFrame? frame = chain.acquireNextDrawable();
				if (frame == null) {
					Clock.sleepMillis(1);
					continue;
				}
				enc.reset();
				enc.beginRenderPass(ColorAttachmentDesc(frame.textureId));
				enc.endRenderPass();
				queue.submitAndPresent(enc.finish(), chain, frame);
				drawn += 1;
			}
			if (drawn < 20) {
				throw StateError(f"only {drawn} frames");
			}
		}));
		Console.print(error.isEmpty ? "unasked: ok" : f"unasked: {error}");
	} finally { dev.close(); }
}

/// The width and height of the textures that `closeLarge` closes.
const i32 LARGE = 1024;

/// A use of a large texture. The second one has four samples per pixel.
struct LargeUse {
	string name;
	Function<void(GPUCommandEncoder, GPUTexture, GPUTexture)> record;

	LargeUse(string name, Function<void(GPUCommandEncoder, GPUTexture, GPUTexture)> record) {
		self.name = name;
		self.record = record;
	}
}

GPUTexture largeTexture(GPUDevice dev) {
	return dev.createTexture(LARGE, LARGE, GPUFormat.RGBA8Unorm, DRAWN | COPY_BOTH | TEXTURE_USAGE_SAMPLED, 3);
}

GPUTexture smoothTexture(GPUDevice dev) {
	return dev.createTextureWithDesc(GPUTextureDesc(LARGE, LARGE, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, sampleCount = 4));
}

void useLarge(GPUDevice dev, LargeUse use, GPUTexture large, GPUTexture smooth) {
	GPUCommandEncoder enc = dev.createCommandEncoder();
	use.record(enc, large, smooth);
	dev.queue.submit(enc.finish());
}

/// What the program holds after the next frame.
string heldAfterFrame(Rig rig) {
	// Metal keeps the command buffer that has finished until the next one, so there are two.
	for (i32 i = 0; i < 2; i += 1) {
		GPUCommandEncoder enc = rig.dev.createCommandEncoder();
		enc.copyBufferToBuffer(rig.words.id, 0, rig.pixels.id, 0, 64);
		rig.dev.queue.submit(enc.finish());
		rig.dev.queue.waitIdle();
	}
	return held(rig);
}

/// Closes large textures right after each kind of use, and prints whether the driver has them all back after the next frame. The same use
/// with textures that stay open comes first, so that a backend's records hold no closed one when the counting begins, and no later use comes
/// in between that could push the closed ones out.
void closeLarge(Rig rig) {
	GPUDevice dev = rig.dev;
	TextureRegion small = TextureRegion(rig.mips.id, 0, 0, N, N);
	Vector<LargeUse> uses = [
		LargeUse("a pass", (enc, large, smooth) => { enc.beginRenderPass(ColorAttachmentDesc(large.id)); enc.endRenderPass(); }),
		LargeUse("a draw", (enc, large, smooth) => { enc.beginRenderPass(ColorAttachmentDesc(large.id)); drawColumns(enc, rig); }),
		LargeUse("a resolve", (enc, large, smooth) => { enc.beginRenderPassWithDesc(RenderPassDesc([ColorAttachmentDesc(smooth.id, resolveTargetId = large.id)])); enc.endRenderPass(); }),
		LargeUse("a copy from a buffer", (enc, large, smooth) => enc.copyBufferToTexture(BufferRows(rig.words.id, 0, 256), TextureRegion(large.id, 0, 0, N, N))),
		LargeUse("a copy to a buffer", (enc, large, smooth) => enc.copyTextureToBuffer(TextureRegion(large.id, 0, 0, N, N), BufferRows(rig.pixels.id, 0, 256))),
		LargeUse("a copy from a texture", (enc, large, smooth) => enc.copyTextureToTexture(small, TextureRegion(large.id, 0, 0, N, N))),
		LargeUse("a copy to a texture", (enc, large, smooth) => enc.copyTextureToTexture(TextureRegion(large.id, 0, 0, N, N), small)),
		LargeUse("mipmaps", (enc, large, smooth) => enc.generateMipmaps(large.id))
	];
	driver(FAIL_ONE, 0);
	GPUTexture open = largeTexture(dev); try {
	GPUTexture openSmooth = smoothTexture(dev); try {
		// In the first round the backend makes what it keeps for later.
		for (i32 round = 0; round < 2; round += 1) {
			for use in uses {
				useLarge(dev, use, open, openSmooth);
				string before = heldAfterFrame(rig);
				GPUTexture large = largeTexture(dev); try {
				GPUTexture smooth = smoothTexture(dev); try {
					useLarge(dev, use, large, smooth);
				} finally { smooth.close(); } } finally { large.close(); }
				string after = heldAfterFrame(rig);
				if (round > 0) {
					Console.print(after == before ? f"closed after {use.name}: ok" : f"closed after {use.name}: {after}, not {before}");
				}
			}
		}
	} finally { openSmooth.close(); } } finally { open.close(); }
}

/// Prints how many native objects are left at the end.
void countLeft() {
	Console.print(f"left\\t{driver(LIVE, 0)}");
}
"""

# Counts the calls, and says which one fails.
DRIVER_C = """#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
enum { FAIL_ONE, FAIL_SILENTLY, FAIL_ALL, CALLS, FAILED, LIVE, BYTES, LOSE, WANTS_LOSE };
static int64_t kind, at, calls, failed, live;
int gpu_test_fails(int function) {
	calls += 1;
	if (at == 0 || (kind == FAIL_ALL ? calls < at : calls != at)) {
		return 0;
	}
	if (failed < 0) {
		failed = function;
	}
	return 1;
}
int gpu_test_is_silent(void) {
	return kind == FAIL_SILENTLY;
}
int gpu_test_is_lost(void) {
	return kind == FAIL_ALL && failed >= 0;
}
void gpu_test_live(int more) {
	live += more;
}
int64_t gpu_test_bytes(void);
int64_t gpu_test_driver(int64_t what, int64_t number) {
	switch (what) {
		case CALLS: return calls;
		case FAILED: return failed;
		case LIVE: return live;
		case BYTES: return gpu_test_bytes();
		case WANTS_LOSE: return getenv("GPU_TEST_LOSES") != 0;
		default: break;
	}
	fflush(stdout);
	kind = what;
	at = number;
	calls = 0;
	failed = -1;
	return 0;
}
"""
NO_BYTES_C = "int64_t gpu_test_bytes(void) { return 0; }\n"
DRIVER_H = """#include <stdint.h>
int gpu_test_fails(int function);
int gpu_test_is_silent(void);
int gpu_test_is_lost(void);
void gpu_test_live(int more);
int64_t gpu_test_driver(int64_t what, int64_t number);
"""


class Changed(NamedTuple):
    """The functions of one generated file that get a line in front of their body, by the name after the module's."""
    module: str
    lines: dict[str, str]
    declared: str = ""
    # Whether each object of the module's classes counts as alive from its start to its end.
    counts_objects: bool = False


def object_lines(text: str, prefix: str) -> dict[str, str]:
    """The lines that count the objects of every class in a generated file, whichever classes that are. One that ends has to start."""
    classes = re.findall(rf"^[\w *]*\b{re.escape(prefix)}(\w+?)__destroy__\([^;{{}}]*\) \{{\n", text, re.MULTILINE)
    if not classes:
        raise AssertionError(f"the generated C has no class whose name begins with {prefix}")
    return {f"{name}__{when}__": f"gpu_test_live({more});" for name in classes for when, more in (("start", 1), ("destroy", -1))}


def with_lines(text: str, change: Changed) -> str:
    """Each hook names parameters as written in btrc. The compiler can add a numeric suffix to a reserved name.
    LAST_BUT_ONE stands for the function's penultimate parameter."""
    def insert(found):
        parameters = re.findall(r"\w+(?=[,)])", found[0])
        names = {re.sub(r"__(?:0n)?\d+$", "", name): name for name in parameters}
        if len(parameters) >= 2:
            names["LAST_BUT_ONE"] = parameters[-2]
        hook = re.sub(r"\b\w+\b", lambda word: names.get(word[0], word[0]), line)
        return found[0] + "\t" + hook + "\n"

    prefix = change.module.replace(".", "__") + "__"
    lines = (object_lines(text, prefix) if change.counts_objects else {}) | change.lines
    for function, line in lines.items():
        head = re.compile(rf"^[\w *]*\b{re.escape(prefix + function)}\([^;{{}}]*\) \{{\n", re.MULTILINE)
        text, count = head.subn(insert, text)
        if count != 1:
            raise AssertionError(f"the generated C has {count} functions {prefix}{function}, not one")
    return text


def changed_files(app: Path, generated: Path, extra_c: str, changes: list[Changed]) -> dict[str, Path]:
    """Writes the files of `changes` in the folder `generated` anew, by their name, and the test's own C with `extra_c`."""
    folder = app / "changed"
    folder.mkdir()
    (folder / "driver.h").write_text(DRIVER_H)
    (folder / "driver.c").write_text(DRIVER_C + extra_c)
    for change in changes:
        (folder / f"{change.module}.c").write_text(f'#include "driver.h"\n{change.declared}\n' + with_lines((generated / f"{change.module}.c").read_text(), change))
    return {path.stem: path for path in sorted(folder.glob("*.c"))}


def rebuild(app: Path, extra_c: str, changes: list[Changed], cc: list[str], link: list[str]) -> Path:
    """Links the built program `app` again, with `extra_c` and with the changed files compiled anew."""
    objects = {str(path.relative_to(app / "build" / "objects")): path for path in (app / "build" / "objects").rglob("*.o")}
    for name, source in changed_files(app, app / "build" / here(), extra_c, changes).items():
        objects[f"{here()}/{name}.o"] = source.with_suffix(".o")
        run_tool(cc + ["-std=c11", "-pedantic-errors", "-c", str(source), "-o", str(source.with_suffix(".o"))])
    program = app / "changed" / "program"
    run_tool(cc + [*map(str, objects.values()), *link, "-o", str(program)])
    return program


def run_tool(command: list[str], **options) -> tuple[str, str]:
    """What the command wrote to its output and to its error output."""
    done = subprocess.run(command, capture_output=True, text=True, **options)
    if done.returncode:
        raise AssertionError(f"{command[0]} ended with {done.returncode}:\n{done.stdout[-6000:]}{done.stderr[-6000:]}")
    return done.stdout, done.stderr


class Run(NamedTuple):
    """One operation with one failing call."""
    operation: str
    kind: str
    number: int
    function: str
    error: str
    later: str
    wrong: str


LOST = "the GPU device was lost: "
KINDS = {0: "fails", 1: "fails silently", 2: "and all later calls fail", 7: "and the device is gone"}


def runs_of(output: str, functions: list[str]) -> list[Run]:
    found, operation, kind = [], "", ""
    for line in output.splitlines():
        if line.startswith("\t"):
            _, number, function, error, later, wrong = line.split("\t")
            found.append(Run(operation, kind, int(number), functions[int(function)] if int(function) >= 0 else "none", error, later, wrong.strip()))
        elif line.count("\t") == 2:
            operation, number, _ = line.split("\t")
            kind = KINDS[int(number)]
    return found


def closed_late(output: str) -> list[str]:
    """What the program said about textures that the driver doesn't have back after the next frame."""
    said = [line for line in output.splitlines() if line.startswith("closed after ")]
    assert said
    return [line for line in said if not line.endswith(": ok")]


def not_told_of_the_loss(runs: list[Run]) -> list[Run]:
    """The runs whose device went away and whose errors aren't GPUDeviceLostError. A device that isn't open yet has none."""
    lost = [run for run in runs if run.kind == KINDS[7]]
    assert lost
    opens = ("open a device", "compile shaders", "close while busy")
    return [run for run in lost if not run.later.startswith(LOST) or run.error and run.operation not in opens and not run.error.startswith(LOST)]


def kernels_source(rules_main: str) -> str:
    """The function `kernels`, which gives the same shaders as `rules_main` uses."""
    shaders, _, rest = rules_main.partition("void main()")
    found = re.search(r"Kernels k = (Kernels\(.*?\n\t*\));", rest, re.DOTALL)
    kernels = found[1] if found else "softwareKernels()"
    return f"{shaders}\nKernels kernels() {{\n\treturn {kernels};\n}}\n"


def failing_source(rules_main: str, stage: str, kinds: str, stage_src: str = "") -> str:
    """The program that gets its shaders like `rules_main`, and its devices from the expression `stage`, whose class can
    be in `stage_src`."""
    imports = "import Library.Core.Time.Clock;\nimport Library.GPU.NativeDevice;\nimport Library.GPU.OpenResources;\nimport Library.GPU.Queue;\n"
    main = f"\nvoid main() {{\n\tdrawUnasked({stage});\n\twithRig(() => {stage}, () => kernels(), (rig) => closeLarge(rig));\n\tfailEverything(() => {stage}, () => kernels(), [{kinds}]);\n\tcountLeft();\n}}\n"
    return imports + RULES_SRC + FAILING_SRC + stage_src + kernels_source(rules_main) + main


def library_for_tests(tmp: Path, headless: bool = True):
    """Makes the programs of this block use a copy of `Library.GPU` that also tells how many resources are open."""
    gpu = library_with_headless_surfaces(tmp) if headless else copy_gpu(tmp)
    (gpu / "OpenResources.btrc").write_text(OPEN_RESOURCES_SRC)
    return mock.patch.object(gpu_apps, "STDLIB_GPU", gpu)
