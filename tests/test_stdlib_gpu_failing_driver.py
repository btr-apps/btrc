"""What the GPU backends do when a call into the driver fails, once for every call that an operation makes.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_stdlib_gpu_failing_driver.py

The program is built as always. Then the test puts a line in front of the body of some functions in a copy of the
generated C, compiles those files again, and links them with the other objects. The functions are named one by one, and
each has to be there exactly once. `DRIVER_C` is C written by hand for this test only: it counts the calls.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import NamedTuple
from unittest import mock

import test_stdlib_gpu_xplat as gpu_apps
from gpu_rule_scenes import RULES_SRC
from test_stdlib_gpu_faults import library_with_headless_surfaces
from test_stdlib_gpu_rules import METAL_MAIN
from test_stdlib_gpu_xplat import LANGUAGE, build, make_gpu_app

OPEN_RESOURCES_SRC = """//! OpenResources: how many resources a device has open, for tests.

import Library.GPU.Device;
import Library.GPU.Handles;
import Library.GPU.Resources;

public i64 openResources(GpuDevice dev) {
\tGpuResourceTable table = dev.gpuImpl.resources;
\treturn openIds(table.bufferIds) + openIds(table.textureIds) + openIds(table.samplerIds) + openIds(table.renderIds) + openIds(table.computeIds);
}

i64 openIds(IdSlots ids) {
\ti64 count = 0;
\tfor id in ids.open {
\t\tif (id != 0) {
\t\t\tcount += 1;
\t\t}
\t}
\treturn count;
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

/// The objects that stay open while the operations run.
class Rig {
	Function<GpuDevice()> open;
	Function<Kernels()> kernels;
	GpuDevice dev;
	Canvas canvas;
	GpuRenderPipeline columns;
	GpuComputePipeline copy;
	IGpuSwapchain chain;
	GpuBuffer words;
	GpuBuffer pixels;
	GpuTexture smooth;
	GpuTexture mips;
	GpuTexture twin;
	GpuTexture depth;

	Rig(Function<GpuDevice()> open, Function<Kernels()> kernels, GpuDevice dev, GpuRenderPipeline columns, GpuComputePipeline copy, IGpuSwapchain chain) {
		self.open = open;
		self.kernels = kernels;
		self.dev = dev;
		self.canvas = Canvas(dev);
		self.columns = columns;
		self.copy = copy;
		self.chain = chain;
		self.words = dev.createBuffer(4096, BUFFER_USAGE_STORAGE | COPIED);
		self.pixels = dev.createBuffer(4096, BUFFER_USAGE_STORAGE | COPIED);
		self.smooth = dev.createTextureWithDesc(GpuTextureDesc(N, N, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, GpuTextureDimension.D2, 1, 1, 4));
		self.mips = dev.createTexture(N, N, GpuFormat.RGBA8Unorm, DRAWN | COPY_BOTH | TEXTURE_USAGE_SAMPLED, 3);
		self.twin = dev.createTexture(N, N, GpuFormat.RGBA8UnormSrgb, COPY_BOTH);
		self.depth = dev.createTexture(N, N, GpuFormat.D32FloatStencil8, DRAWN);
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
	GpuDevice dev = rig.open(); try {
		makeBuffer(dev);
	} finally { dev.close(); }
}

void makeBuffer(GpuDevice dev) {
	GpuBuffer made = dev.createBuffer(4096, BUFFER_USAGE_STORAGE); try {
		made.writeBytes(0, floats([1.0]));
	} finally { made.close(); }
}

void makeTextures(Rig rig) {
	GpuDevice dev = rig.dev;
	GpuTexture stored = dev.createTexture(N, N, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_STORAGE | TEXTURE_USAGE_SAMPLED, 2); try {
	GpuTexture smooth = dev.createTextureWithDesc(GpuTextureDesc(N, N, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET, GpuTextureDimension.D2, 1, 1, 4)); try {
	GpuTexture depth = dev.createTexture(N, N, GpuFormat.D32FloatStencil8, DRAWN); try {
	GpuSampler sampler = dev.createSampler(); try {
	} finally { sampler.close(); } } finally { depth.close(); } } finally { smooth.close(); } } finally { stored.close(); }
}

void makePipelines(GpuDevice dev, Kernels k) {
	GpuComputePipeline copy = dev.createComputePipelineFromShader(k.copy); try {
	GpuRenderPipeline plain = pulledPipeline(dev, k, GpuTopology.TriangleList, 1); try {
	GpuRenderPipeline deep = pulledPipeline(dev, k, GpuTopology.TriangleStrip, 2, null, DepthStencilState(GpuFormat.D32FloatStencil8, GpuCompareOp.Less, true, StencilFaceState(), StencilFaceState())); try {
	} finally { deep.close(); } } finally { plain.close(); } } finally { copy.close(); }
}

/// Compiles the shaders, which a device does once for each source.
void compileShaders(Rig rig) {
	GpuDevice dev = rig.open(); try {
		makePipelines(dev, rig.kernels());
	} finally { dev.close(); }
}

void makeSwapchain(Rig rig) {
	IGpuSwapchain chain = rig.dev.createSwapchain(SwapchainDesc(N, N, 60.0)); try {
		showFrame(rig, chain);
	} finally { chain.close(); }
}

/// Eight columns, each three with one shade, into `target`.
void drawColumns(GpuCommandEncoder enc, Rig rig) {
	enc.setRenderPipeline(rig.columns.id);
	rig.canvas.bind(enc);
	enc.draw(6, 8);
	enc.endRenderPass();
}

/// Draws a frame of `chain`, reads it back, and shows it. Says how it went.
string showFrame(Rig rig, IGpuSwapchain chain, bool apart = false) {
	SwapchainFrame? frame = chain.acquireNextDrawable(rig.dev.queue.poll());
	if (frame == null) {
		throw StateError("the swapchain has no frame");
	}
	rig.dev.queue.waitFor(submitFrame(rig, chain, frame, apart));
	MemoryRange<u8> first = rig.pixels.readBytes(0, 4);
	return f"{first[0]} {first[1]} {first[2]} {first[3]}";
}

i64 submitFrame(Rig rig, IGpuSwapchain chain, SwapchainFrame frame, bool apart) {
	try {
		GpuCommandEncoder enc = rig.dev.createCommandEncoder();
		enc.beginRenderPass(frame.textureId, GpuLoadOp.Clear, GpuStoreOp.Store, 0.2, 0.4, 0.6, 1.0);
		enc.endRenderPass();
		enc.copyTextureToBuffer(frame.textureId, 0, 0, 0, N, N, rig.pixels.id, 0, 256);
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
	SwapchainFrame? frame = rig.chain.acquireNextDrawable(rig.dev.queue.poll());
	try {
		if (frame == null) {
			throw StateError("the swapchain has no frame");
		}
		submitFrame(rig, rig.chain, frame, false);
	} finally {
		rig.chain.resize(rig.chain.width == N ? N * 2 : N, rig.chain.height);
	}
}

/// Every kind of work in one command buffer.
void submitAll(Rig rig) {
	GpuCommandEncoder enc = rig.dev.createCommandEncoder();
	enc.beginComputePass();
	enc.setComputePipeline(rig.copy.id);
	enc.bindBuffer(0, rig.words.id);
	enc.bindBuffer(1, rig.pixels.id);
	enc.dispatch(4);
	enc.endComputePass();
	enc.copyBufferToBuffer(rig.words.id, 0, rig.pixels.id, 512, 64);
	enc.copyBufferToBuffer(rig.words.id, 1, rig.pixels.id, 1030, 7);
	enc.copyBufferToTexture(rig.words.id, 0, 256, rig.mips.id, 0, 0, 0, N, N);
	enc.copyTextureToTexture(rig.mips.id, 0, 0, 0, 0, rig.twin.id, 0, 0, 0, 0, N, N);
	enc.generateMipmaps(rig.mips.id);
	enc.copyTextureToBuffer(rig.mips.id, 1, 0, 0, N / 2, N / 2, rig.pixels.id, 2048, 256);
	enc.beginRenderPassWithDesc(RenderPassDesc([ColorAttachmentDesc(rig.smooth.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.0, 0.0, 0.0, 1.0, 0, 0, rig.canvas.color.id)]));
	enc.endRenderPass();
	enc.beginRenderPass(rig.canvas.color.id, GpuLoadOp.Clear, GpuStoreOp.Store, 0.0, 0.0, 0.0, 1.0);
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
	GpuDevice dev = rig.open(); try {
	GpuBuffer a = dev.createBuffer(4096, COPIED); try {
	GpuBuffer b = dev.createBuffer(4096, COPIED); try {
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
	GpuCommandEncoder enc = rig.canvas.begin();
	drawColumns(enc, rig);
	rig.dev.queue.submit(enc.finish());
	string seen = picture(rig.canvas.color);
	return f"{seen} {showFrame(rig, rig.chain)}";
}

/// What a run may not change.
string held(Rig rig) {
	Runtime.collectCycles();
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

void failEverything(Function<GpuDevice()> open, Function<Kernels()> kernels) {
	Kernels k = kernels();
	GpuDevice dev = open(); try {
	GpuRenderPipeline columns = pulledPipeline(dev, k, GpuTopology.TriangleList, 3); try {
	GpuComputePipeline copy = dev.createComputePipelineFromShader(k.copy); try {
	IGpuSwapchain chain = dev.createSwapchain(SwapchainDesc(N, N, 60.0)); try {
		Rig rig = Rig(open, kernels, dev, columns, copy, chain); try {
			for (i64 kind = FAIL_ONE; kind <= FAIL_ALL; kind += 1) {
				failEach(rig, kind, "open a device", () => openDevice(rig));
				failEach(rig, kind, "make a buffer", () => makeBuffer(rig.dev));
				failEach(rig, kind, "make textures", () => makeTextures(rig));
				failEach(rig, kind, "make pipelines", () => makePipelines(rig.dev, rig.kernels()));
				failEach(rig, kind, "compile shaders", () => compileShaders(rig));
				failEach(rig, kind, "make a swapchain", () => makeSwapchain(rig));
				failEach(rig, kind, "show a frame", () => { showFrame(rig, rig.chain); });
				failEach(rig, kind, "submit, then present", () => { showFrame(rig, rig.chain, true); });
				failEach(rig, kind, "resize", () => resize(rig));
				failEach(rig, kind, "submit", () => submitAll(rig));
				failEach(rig, kind, "read back", () => readBack(rig));
				failEach(rig, kind, "close while busy", () => closeBusy(rig));
			}
		} finally { rig.close(); }
	} finally { chain.close(); } } finally { copy.close(); } } finally { columns.close(); } } finally { dev.close(); }
}

/// Runs everything, and prints how many native objects are left at the end.
void failAndCount(Function<GpuDevice()> open, Function<Kernels()> kernels) {
	failEverything(open, kernels);
	Runtime.collectCycles();
	Console.print(f"left\\t{driver(LIVE, 0)}");
}
"""

# Counts the calls, and says which one fails.
DRIVER_C = """#include <stdint.h>
enum { FAIL_ONE, FAIL_SILENTLY, FAIL_ALL, CALLS, FAILED, LIVE, BYTES };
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
		default: break;
	}
	kind = what;
	at = number;
	calls = 0;
	failed = -1;
	return 0;
}
"""
DRIVER_H = """#include <stdint.h>
int gpu_test_fails(int function);
int gpu_test_is_silent(void);
void gpu_test_live(int more);
int64_t gpu_test_driver(int64_t what, int64_t number);
"""


class Changed(NamedTuple):
    """The functions of one generated file that get a line in front of their body, by the name after the module's."""
    module: str
    lines: dict[str, str]
    declared: str = ""


def with_lines(text: str, change: Changed) -> str:
    """The generated C with the lines of `change`. Each function has to be there exactly once."""
    prefix = change.module.replace(".", "__") + "__"
    for function, line in change.lines.items():
        head = re.compile(rf"^[\w *]*\b{re.escape(prefix + function)}\([^;{{}}]*\) \{{\n", re.MULTILINE)
        text, count = head.subn(lambda found, line=line: f"{found[0]}\t{line}\n", text)
        if count != 1:
            raise AssertionError(f"the generated C has {count} functions {prefix}{function}, not one")
    return text


def rebuild(app: Path, extra_c: str, changes: list[Changed], cc: list[str], link: list[str]) -> Path:
    """Links the built program `app` again, with `extra_c` and with the changed files compiled anew."""
    folder = app / "changed"
    folder.mkdir()
    (folder / "driver.h").write_text(DRIVER_H)
    (folder / "driver.c").write_text(DRIVER_C + extra_c)
    objects = {str(path.relative_to(app / "build" / "objects")): path for path in (app / "build" / "objects").rglob("*.o")}
    for change in changes:
        (folder / f"{change.module}.c").write_text(f'#include "driver.h"\n{change.declared}\n' + with_lines((app / "build" / "c" / f"{change.module}.c").read_text(), change))
    for source in sorted(folder.glob("*.c")):
        objects[f"c/{source.stem}.o"] = source.with_suffix(".o")
        run_tool(cc + ["-std=c11", "-pedantic-errors", "-c", str(source), "-o", str(source.with_suffix(".o"))])
    program = folder / "program"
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


KINDS = ["fails", "fails silently", "and all later calls fail"]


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


# Metal. A function that makes an object returns null, and gives an error where it can.
NO_OBJECT = "return NULL;"
NO_OBJECT_WITH_REASON = "if (error != NULL && !gpu_test_is_silent()) { *error = gpu_test_error(); } return NULL;"
METAL_FAILURES = {
    "MTLDevice_newCommandQueue": NO_OBJECT,
    "MTLDevice_newBufferWithLength_options": NO_OBJECT,
    "MTLDevice_newTextureWithDescriptor": NO_OBJECT,
    "MTLDevice_newSamplerStateWithDescriptor": NO_OBJECT,
    "MTLDevice_newDepthStencilStateWithDescriptor": NO_OBJECT,
    "MTLDevice_newLibraryWithSource_options_error": NO_OBJECT_WITH_REASON,
    "MTLDevice_newComputePipelineStateWithFunction_options_reflection_error": NO_OBJECT_WITH_REASON,
    "MTLDevice_newRenderPipelineStateWithDescriptor_options_reflection_error": NO_OBJECT_WITH_REASON,
    "MTLLibrary_newFunctionWithName": NO_OBJECT,
    "MTLTexture_newTextureViewWithPixelFormat": NO_OBJECT,
    "MTLCommandQueue_commandBuffer": NO_OBJECT,
    "MTLCommandBuffer_computeCommandEncoder": NO_OBJECT,
    "MTLCommandBuffer_renderCommandEncoderWithDescriptor": NO_OBJECT,
    "MTLCommandBuffer_blitCommandEncoder": NO_OBJECT,
    # `new`, `nextDrawable`, and a drawable's `texture`.
    "NSObject_valueForKey": NO_OBJECT,
    # The commit itself can't fail. The GPU gives up the work, which the command buffer tells when it has ended.
    "MTLCommandBuffer_commit": "gpu_test_give_up(recv_obj);",
}
METAL_DRIVER_C = """
#include <objc/message.h>
#include <objc/runtime.h>
#include <pthread.h>
#include <stdio.h>
uint8_t *gpu_test_device;
/* The system tells of a missing pool with the number of the thread. */
__attribute__((constructor)) static void say_thread(void) {
	fprintf(stderr, "thread %p\\n", (void *)pthread_self());
}
static uint8_t *given_up[64];
/* The place of `buffer` among those whose work the GPU gave up, or a free place, or -1. */
static int place(uint8_t *buffer) {
	for (int i = 0; i < 64; i += 1) {
		if (given_up[i] == buffer) {
			return i;
		}
	}
	return -1;
}
void gpu_test_take(uint8_t *buffer) {
	int i = place(buffer);
	if (i >= 0) {
		given_up[i] = NULL;
	}
}
void gpu_test_give_up(uint8_t *buffer) {
	int i = place(NULL);
	if (i >= 0) {
		given_up[i] = buffer;
	}
}
int gpu_test_gave_up(uint8_t *buffer) {
	if (place(buffer) < 0) {
		return 0;
	}
	((void (*)(id, SEL))objc_msgSend)((id)buffer, sel_registerName("waitUntilCompleted"));
	return 1;
}
uint8_t *gpu_test_error(void) {
	id (*text)(Class, SEL, const char *) = (id (*)(Class, SEL, const char *))objc_msgSend;
	SEL make = sel_registerName("stringWithUTF8String:");
	Class string = objc_getClass("NSString");
	id info = ((id (*)(Class, SEL, id, id))objc_msgSend)(objc_getClass("NSDictionary"), sel_registerName("dictionaryWithObject:forKey:"), text(string, make, "the test's reason"), text(string, make, "NSLocalizedDescription"));
	return (uint8_t *)((id (*)(Class, SEL, id, long, id))objc_msgSend)(objc_getClass("NSError"), sel_registerName("errorWithDomain:code:userInfo:"), text(string, make, "test"), 1L, info);
}
int64_t gpu_test_bytes(void) {
	((void (*)(Class, SEL))objc_msgSend)(objc_getClass("CATransaction"), sel_registerName("flush"));
	return (int64_t)((unsigned long (*)(id, SEL))objc_msgSend)((id)gpu_test_device, sel_registerName("currentAllocatedSize"));
}
"""
METAL_DECLARED = "extern uint8_t *gpu_test_device; uint8_t *gpu_test_error(void); void gpu_test_take(uint8_t *); void gpu_test_give_up(uint8_t *); int gpu_test_gave_up(uint8_t *);"
# The program's objects that each hold one of Metal's.
METAL_HANDLES = ["MtlObject", "MTLTextureDescriptor", "NSError", "NSInvocation", "NSMethodSignature", "NSString"]

# What a program is told, by operation and by the function that failed.
METAL_ERRORS = {
    ("open a device", "MTLDevice_newCommandQueue"): "Metal gave no command queue",
    ("make a buffer", "MTLDevice_newBufferWithLength_options"): "out of memory",
    ("compile shaders", "MTLDevice_newLibraryWithSource_options_error"): "Metal shader compilation failed: the test's reason",
    ("make pipelines", "MTLDevice_newRenderPipelineStateWithDescriptor_options_reflection_error"): "Metal render pipeline creation failed: the test's reason",
    ("show a frame", "NSObject_valueForKey"): "the swapchain has no frame",
    ("show a frame", "MTLCommandQueue_commandBuffer"): "Metal gave no command buffer",
    ("show a frame", "MTLCommandBuffer_renderCommandEncoderWithDescriptor"): "Metal gave no encoder for a render pass",
    ("show a frame", "MTLCommandBuffer_commit"): "the GPU gave up a command buffer: the test's reason",
    ("read back", "MTLCommandBuffer_commit"): "the GPU gave up a command buffer: the test's reason",
}


def metal_changes() -> Changed:
    lines = {f"raw_{name}": f"if (gpu_test_fails({number})) {{ {line} }}" for number, (name, line) in enumerate(METAL_FAILURES.items())}
    lines["raw_MTLDevice_newCommandQueue"] = "gpu_test_device = recv_obj; " + lines["raw_MTLDevice_newCommandQueue"]
    lines["raw_MTLCommandBuffer_commit"] = "gpu_test_take(recv_obj); " + lines["raw_MTLCommandBuffer_commit"]
    lines["raw_MTLCommandBuffer_status"] = "if (gpu_test_gave_up(recv_obj)) { return 5; }"
    lines["raw_MTLCommandBuffer_error"] = "if (gpu_test_gave_up(recv_obj)) { return gpu_test_is_silent() ? NULL : gpu_test_error(); }"
    for handle in METAL_HANDLES:
        lines[f"{handle}__{handle}"] = "gpu_test_live(1);"
        lines[f"{handle}__destroy____body__"] = "gpu_test_live(-1);"
    return Changed("Library.GPU.RawMetal", lines, METAL_DECLARED)


METAL_CC = [build.executable_on_path("cc") or "cc", "-D_DARWIN_C_SOURCE"]
METAL_LINK = ["-lm", "-lpthread", "-framework", "Metal", "-framework", "Foundation", "-framework", "QuartzCore", "-framework", "CoreGraphics", "-lobjc"]


def failing_app(tmp: Path, name: str, rules_main: str, opened: str) -> Path:
    """Writes the program `name`, which gets its shaders like `rules_main` and its devices from the expression
    `opened`. Its copy of `Library.GPU` also tells how many resources are open."""
    gpu = library_with_headless_surfaces(tmp)
    (gpu / "OpenResources.btrc").write_text(OPEN_RESOURCES_SRC)
    shaders, _, rest = rules_main.partition("void main()")
    kernels = re.search(r"runRules\(dev, other, (Kernels\(.*?\n\t*\))\);", rest, re.DOTALL)[1]
    main = f"Kernels kernels() {{\n\treturn {kernels};\n}}\n\nvoid main() {{\n\tfailAndCount(() => {opened}, () => kernels());\n}}\n"
    source = "import Library.GPU.NativeDevice;\nimport Library.GPU.OpenResources;\n" + RULES_SRC + FAILING_SRC + shaders + main
    with mock.patch.object(gpu_apps, "STDLIB_GPU", gpu):
        return make_gpu_app(tmp, name, source)


@unittest.skipUnless(sys.platform == "darwin", "needs macOS")
class MetalFailureTests(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            app = failing_app(tmp, "FailingMetal", METAL_MAIN, "createForBackend(GpuBackendKind.Metal)")
            built = build.build(app, tmp / "store", jobs=4, language=LANGUAGE)
            if built.diagnostics:
                raise AssertionError("\n".join(map(str, built.diagnostics)))
            changed = metal_changes()
            own = Changed("FailingMetal.Main", {"driver": "return gpu_test_driver(what, number);"})
            program = rebuild(app, METAL_DRIVER_C, [changed, own], METAL_CC, METAL_LINK)
            checked = {**os.environ, "BTRC_GUI_BACKGROUND": "1", "MTL_DEBUG_LAYER": "1", "MTL_DEBUG_LAYER_WARNING_MODE": "ignore"}
            cls.output, _ = run_tool([str(program)], timeout=300, env={**checked, "MallocScribble": "1"})
            # Once more, and an object that's used after it ended stops the program. With these two switches some of the
            # GPU's memory stays allocated, so the first run counts the bytes.
            _, cls.said = run_tool([str(program)], timeout=300, env={**checked, "NSZombieEnabled": "YES", "OBJC_DEBUG_MISSING_POOLS": "YES"})
        cls.runs = runs_of(cls.output, list(METAL_FAILURES))

    def test_every_failing_call_is_an_error(self):
        # A device that closes says nothing about work that nobody waited for.
        quiet = [run for run in self.runs if not run.error and not run.later]
        self.assertEqual({(run.operation, run.function) for run in quiet}, {("close while busy", "MTLCommandBuffer_commit")})

    def test_errors_say_what_happened(self):
        found = {(run.operation, run.function): run.error or run.later for run in reversed(self.runs) if run.kind == "fails"}
        for (operation, function), error in METAL_ERRORS.items():
            with self.subTest(operation=operation, function=function):
                self.assertEqual(found[operation, function], error)

    def test_the_next_frames_are_right_and_nothing_leaks(self):
        self.assertEqual([run for run in self.runs if run.wrong], [])

    def test_everything_ends_with_the_device(self):
        self.assertIn("\nleft\t0\n", self.output)

    def test_no_object_is_let_go_without_a_pool(self):
        """Metal lets go of some objects through the pool of the thread. Without one they stay for good."""
        thread = re.search(r"^thread (\S+)$", self.said, re.MULTILINE)[1]
        leaked = re.findall(rf"MISSING POOLS: \({thread}\) Object \S+ of class (\S+)", self.said)
        self.assertEqual(sorted(set(leaked)), [])


# A frame of draws that differ only in where their part of a buffer starts, written the plain way: each draw sets all
# that it needs.
DRAWS_SRC = """import Library.Core.Bytes.CodecOps;
import Library.GPU.Backend;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.GPU.Handles;
import Library.GPU.NativeDevice;
import Library.GPU.PipelineDesc;
import Library.GPU.PipelineState;
import Library.GPU.RenderPassDesc;
import Library.GPU.ShaderModule;

const i32 SIDE = 64;

/// The test replaces the body: how many Metal calls there were.
i64 calls() {
	return 0;
}

string source() {
	return "#include <metal_stdlib>\\nusing namespace metal;\\nstruct V { float4 at [[position]]; float2 uv; };\\nstruct P { float2 at [[attribute(0)]]; };\\nstruct Place { float2 at; float2 size; };\\nvertex V place(P p [[stage_in]], constant Place &q [[buffer(0)]]) { V v; v.at = float4(q.at + p.at * q.size, 0, 1); v.uv = p.at; return v; }\\nfragment float4 shade(V v [[stage_in]], texture2d<float> t [[texture(1)]], sampler s [[sampler(2)]]) { return t.sample(s, v.uv); }";
}

void recordDraws(GpuCommandEncoder enc, GpuTextureId target, i32 draws, GpuRenderPipeline pipe, GpuBuffer corners, GpuBuffer order, GpuBuffer places, GpuTexture image, GpuSampler sampler) {
	enc.reset();
	enc.beginRenderPass(target, GpuLoadOp.Clear, GpuStoreOp.Store, 0.0, 0.0, 0.0, 1.0);
	for (i32 i = 0; i < draws; i += 1) {
		enc.setRenderPipeline(pipe.id);
		enc.setVertexBuffer(0, corners.id);
		enc.setIndexBuffer(order.id);
		enc.bindBuffer(0, places.id, i64(i) * 256);
		enc.bindTexture(1, image.id);
		enc.bindSampler(2, sampler.id);
		enc.drawIndexed(6);
	}
	enc.endRenderPass();
}

/// Metal calls and allocations of one frame, once the rings are full.
void countDraws(GpuDevice dev, IGpuSwapchain chain, i32 draws, GpuRenderPipeline pipe, GpuBuffer corners, GpuBuffer order, GpuBuffer places, GpuTexture image, GpuSampler sampler) {
	GpuCommandEncoder enc = dev.createCommandEncoder();
	GpuCommandBuffer cmd = GpuCommandBuffer.empty("draws");
	i64 called = 0;
	i64 allocated = 0;
	for (i32 f = 0; f < 20; f += 1) {
		i64 beforeCalls = calls();
		i64 before = Runtime.allocationCount();
		SwapchainFrame? frame = chain.acquireNextDrawable(dev.queue.poll());
		if (frame == null) {
			throw StateError("no frame");
		}
		recordDraws(enc, frame.textureId, draws, pipe, corners, order, places, image, sampler);
		enc.finishInto(cmd);
		i64 ticket = dev.queue.submitAndPresent(cmd, chain, frame);
		called = calls() - beforeCalls;
		allocated = Runtime.allocationCount() - before;
		dev.queue.waitFor(ticket);
	}
	Console.print(f"{draws} {called} {allocated}");
}

void main() {
	GpuDevice dev = createForBackend(GpuBackendKind.Metal); try {
	ShaderModule vert = ShaderModule(ShaderFormat.Msl, ShaderReflection("place", GpuShaderStage.Vertex), source());
	ShaderModule frag = ShaderModule(ShaderFormat.Msl, ShaderReflection("shade", GpuShaderStage.Pixel), source());
	GpuRenderPipeline pipe = dev.createRenderPipelineFromDesc(RenderPipelineDesc.create("draws", vert, frag, [VertexBufferLayoutDesc(0, 8)], [VertexAttributeDesc(0, 0, 0, VertexFormat.Float2)], [ColorTargetState(GpuFormat.BGRA8Unorm)])); try {
	GpuBuffer corners = dev.createBuffer(32, BUFFER_USAGE_VERTEX); try {
	GpuBuffer order = dev.createBuffer(24, BUFFER_USAGE_INDEX); try {
	GpuBuffer places = dev.createBuffer(1000 * 256, BUFFER_USAGE_UNIFORM); try {
	GpuTexture image = dev.createTexture(4, 4, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_COPY_DST); try {
	GpuSampler sampler = dev.createSampler(); try {
	IGpuSwapchain chain = dev.createSwapchain(SwapchainDesc(SIDE, SIDE, 60.0)); try {
		countDraws(dev, chain, 1, pipe, corners, order, places, image, sampler);
		countDraws(dev, chain, 1000, pipe, corners, order, places, image, sampler);
	} finally { chain.close(); } } finally { sampler.close(); } } finally { image.close(); } } finally { places.close(); }
	} finally { order.close(); } } finally { corners.close(); } } finally { pipe.close(); } } finally { dev.close(); }
}
"""


@unittest.skipUnless(sys.platform == "darwin", "needs macOS")
class MetalFrameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            app = make_gpu_app(tmp, "DrawsMetal", DRAWS_SRC)
            built = build.build(app, tmp / "store", jobs=4, language=LANGUAGE)
            if built.diagnostics:
                raise AssertionError("\n".join(map(str, built.diagnostics)))
            text = (app / "build" / "c" / "Library.GPU.RawMetal.c").read_text()
            raw = sorted(set(re.findall(r"^[\w *]*\bLibrary__GPU__RawMetal__(raw_\w+)\([^;{}]*\) \{$", text, re.MULTILINE)))
            counted = Changed("Library.GPU.RawMetal", {name: "gpu_test_fails(0);" for name in raw})
            own = Changed("DrawsMetal.Main", {"calls": "return gpu_test_driver(3, 0);"})
            program = rebuild(app, METAL_DRIVER_C, [counted, own], METAL_CC, METAL_LINK)
            output, _ = run_tool([str(program)], timeout=120, env={**os.environ, "BTRC_GUI_BACKGROUND": "1"})
        cls.frames = {int(draws): (int(calls), int(allocated)) for draws, calls, allocated in map(str.split, output.splitlines())}

    # Today: every draw sends all of its bindings again, to both functions, and its pipeline.
    @unittest.expectedFailure
    def test_a_draw_sends_only_what_changed(self):
        """One call for the place in the buffer, and one for the draw."""
        self.assertEqual((self.frames[1000][0] - self.frames[1][0]) / 999, 2)

    def test_draws_allocate_nothing(self):
        self.assertEqual(self.frames[1000][1], self.frames[1][1])


if __name__ == "__main__":
    unittest.main()
