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
from test_stdlib_gpu_faults import library_with_headless_surfaces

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
/// Like FAIL_ALL, with a new device for each run.
const i64 LOSE = 7;
/// Whether GPU_TEST_LOSES is set. A program for Windows can't ask `Env`.
const i64 WANTS_LOSE = 8;

/// A device, and the way to get a swapchain of it.
interface IStage {
	GpuDevice device();
	/// Runs `use` with a swapchain of the device, which ends afterwards.
	void withChain(Function<void(IGpuSwapchain)> use);
}

/// A stage whose swapchains need no window.
class OffscreenStage implements IStage {
	GpuDevice dev;

	OffscreenStage(GpuBackendKind kind) {
		self.dev = createForBackend(kind);
	}

	public GpuDevice device() {
		return self.dev;
	}

	public void withChain(Function<void(IGpuSwapchain)> use) {
		IGpuSwapchain chain = self.dev.createSwapchain(SwapchainDesc(N, N, 60.0)); try {
			use(chain);
		} finally { chain.close(); }
	}
}

/// The objects that stay open while the operations run.
class Rig {
	Function<IStage()> open;
	Function<Kernels()> kernels;
	IStage stage;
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

	Rig(Function<IStage()> open, Function<Kernels()> kernels, IStage stage, GpuRenderPipeline columns, GpuComputePipeline copy, IGpuSwapchain chain) {
		GpuDevice dev = stage.device();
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
	GpuDevice dev = rig.open().device(); try {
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
	GpuDevice dev = rig.open().device(); try {
		makePipelines(dev, rig.kernels());
	} finally { dev.close(); }
}

void makeSwapchain(Rig rig) {
	rig.stage.withChain((chain) => { showFrame(rig, chain); });
}

/// Eight columns, each three with one shade, into `target`.
void drawColumns(GpuCommandEncoder enc, Rig rig) {
	enc.setRenderPipeline(rig.columns.id);
	rig.canvas.bind(enc);
	enc.draw(6, 8);
	enc.endRenderPass();
}

/// The next frame of `chain`. A surface without a window can need a moment to give the last one back.
SwapchainFrame acquire(Rig rig, IGpuSwapchain chain) {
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
string showFrame(Rig rig, IGpuSwapchain chain, bool apart = false) {
	SwapchainFrame frame = acquire(rig, chain);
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
	try {
		submitFrame(rig, rig.chain, acquire(rig, rig.chain), false);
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
	GpuDevice dev = rig.open().device(); try {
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

void withSwapchain(Function<IStage()> open, Function<Kernels()> kernels, IStage stage, GpuRenderPipeline columns, GpuComputePipeline copy, Function<void(Rig)> use) {
	stage.withChain((chain) => {
		Rig rig = Rig(open, kernels, stage, columns, copy, chain); try {
			use(rig);
		} finally { rig.close(); }
	});
}

/// Runs `use` with a new device and the objects that the operations need.
void withRig(Function<IStage()> open, Function<Kernels()> kernels, Function<void(Rig)> use) {
	IStage stage = open();
	GpuDevice dev = stage.device(); try {
	Kernels k = kernels();
	GpuRenderPipeline columns = pulledPipeline(dev, k, GpuTopology.TriangleList, 3); try {
	GpuComputePipeline copy = dev.createComputePipelineFromShader(k.copy); try {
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
	Runtime.collectCycles();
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
		Runtime.collectCycles();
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
	GpuDevice dev = stage.device(); try {
		GpuQueue queue = dev.queue;
		GpuCommandEncoder enc = dev.createCommandEncoder();
		string error = failure(() => stage.withChain((chain) => {
			i32 drawn = 0;
			for (i32 tries = 0; tries < 5000 && drawn < 20; tries += 1) {
				SwapchainFrame? frame = chain.acquireNextDrawable();
				if (frame == null) {
					Clock.sleepMillis(1);
					continue;
				}
				enc.reset();
				enc.beginRenderPass(frame.textureId, GpuLoadOp.Clear, GpuStoreOp.Store, 0.0, 0.0, 0.0, 1.0);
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

/// Prints how many native objects are left at the end.
void countLeft() {
	Runtime.collectCycles();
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


def with_lines(text: str, change: Changed) -> str:
    """The generated C with the lines of `change`. Each function has to be there exactly once. In a line, LAST_BUT_ONE
    stands for the function's last parameter but one."""
    prefix = change.module.replace(".", "__") + "__"
    for function, line in change.lines.items():
        head = re.compile(rf"^[\w *]*\b{re.escape(prefix + function)}\([^;{{}}]*\) \{{\n", re.MULTILINE)
        text, count = head.subn(lambda found, line=line: found[0] + "\t" + line.replace("LAST_BUT_ONE", ([""] + re.findall(r"\w+(?=[,)])", found[0]))[-2]) + "\n", text)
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


def kernels_source(rules_main: str) -> str:
    """The function `kernels`, which gives the same shaders as `rules_main` uses."""
    shaders, _, rest = rules_main.partition("void main()")
    kernels = re.search(r"Kernels k = (Kernels\(.*?\n\t*\));", rest, re.DOTALL)[1]
    return f"{shaders}\nKernels kernels() {{\n\treturn {kernels};\n}}\n"


def failing_source(rules_main: str, stage: str, kinds: str, stage_src: str = "") -> str:
    """The program that gets its shaders like `rules_main`, and its devices from the expression `stage`, whose class can
    be in `stage_src`."""
    imports = "import Library.System.Clock;\nimport Library.GPU.NativeDevice;\nimport Library.GPU.OpenResources;\nimport Library.GPU.Queue;\n"
    main = f"\nvoid main() {{\n\tdrawUnasked({stage});\n\tfailEverything(() => {stage}, () => kernels(), [{kinds}]);\n\tcountLeft();\n}}\n"
    return imports + RULES_SRC + FAILING_SRC + stage_src + kernels_source(rules_main) + main


def library_for_tests(tmp: Path):
    """Makes the programs of this block use a copy of `Library.GPU` that also tells how many resources are open."""
    gpu = library_with_headless_surfaces(tmp)
    (gpu / "OpenResources.btrc").write_text(OPEN_RESOURCES_SRC)
    return mock.patch.object(gpu_apps, "STDLIB_GPU", gpu)
