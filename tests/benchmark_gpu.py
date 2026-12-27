"""What recording GPU commands costs the processor on Vulkan: counts for each call, or nanoseconds.

From the repository root, on Linux with a Vulkan driver:
    nix develop -c python3 tests/benchmark_gpu.py --calls 1000 --count
    nix develop -c python3 tests/benchmark_gpu.py --calls 10000 --frames 120 [--against ../other-worktree]

--count runs two equal frames of each loop in a program whose generated C also counts: retains, releases, descriptor
sets written, barriers, and each call into Vulkan. Counts don't depend on the load. Without it, a release program
prints the median time of --frames frames, for which nothing else should run. --against also builds the program with
another tree's compiler and library. The sizes are inputs, never constants here.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
import tomllib
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOOPS = ("draw", "offset and draw", "texture and draw", "dispatch")
PROGRAM = """import Library.Core.Memory.Runtime;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Format;
import Library.Core.Collections.Handle;
import Library.GPU.NativeDevice;
import Library.GPU.PipelineDesc;
import Library.GPU.Settings;
import Library.GPU.RenderPassDesc;
import Library.GPU.ShaderModule;
import Library.Core.Time.Clock;
import Library.System.Env;
import Library.System.File;

const i32 SIZE = 16;

/// How often the counter `number` was reached. The counting build replaces this body in the generated C.
i64 counted(i64 number) {
	return number;
}

class Picture {
	GPUTexture texture;

	Picture(GPUDevice dev) {
		self.texture = dev.createTexture(1, 1, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_COPY_DST);
	}
}

/// What the loops draw with, open for the whole run.
class Rig {
	GPUDevice dev;
	i32 calls;
	i64 step;
	GPUTexture target;
	GPUBuffer places;
	GPUBuffer words;
	Vector<Picture> pictures;
	Vector<Handle<GPUTexture>> pictureIds;
	GPURenderPipeline pipe;
	GPUComputePipeline fill;
	// Every frame uses these again, as an app does.
	GPUCommandEncoder encoder;
	GPUCommandBuffer frame;

	Rig(GPUDevice dev, i32 calls, i32 pictures) {
		self.dev = dev;
		self.calls = calls;
		i64 step = dev.limits.minUniformBufferOffsetAlignment;
		self.step = step;
		self.target = dev.createTexture(SIZE, SIZE, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET);
		self.places = dev.createBuffer(step * i64(calls), BUFFER_USAGE_UNIFORM | BUFFER_USAGE_COPY_DST);
		self.words = dev.createBuffer(256, BUFFER_USAGE_STORAGE);
		Vector<Picture> made = Vector<Picture>(i64(pictures));
		Vector<Handle<GPUTexture>> ids = Vector<Handle<GPUTexture>>(i64(pictures));
		for (i32 i = 0; i < pictures; i += 1) {
			Picture picture = Picture(dev);
			ids.push(picture.texture.id);
			made.push(picture);
		}
		self.pictures = made;
		self.pictureIds = ids;
		self.pipe = dev.createRenderPipeline(RenderPipelineDesc(spirv("placed", GPUShaderStage.Vertex), spirv("shown", GPUShaderStage.Pixel), label = "placed"));
		self.fill = dev.createComputePipeline(spirv("fill", GPUShaderStage.Compute));
		GPUCommandEncoder encoder = dev.createCommandEncoder();
		self.frame = encoder.finish();
		self.encoder = encoder;
	}

	/// Records one frame of `loop` into `frame`.
	void record(string loop) {
		self.encoder.reset();
		self.commands(self.encoder, loop);
		self.encoder.finishInto(self.frame);
	}

	private void commands(GPUCommandEncoder enc, string loop) {
		if (loop == "dispatch") {
			enc.beginComputePass();
			enc.setComputePipeline(self.fill.id);
			enc.bindBuffer(0, self.words.id);
			for (i32 i = 0; i < self.calls; i += 1) {
				enc.dispatch(1);
			}
			enc.endComputePass();
			return;
		}
		bool moves = loop == "offset and draw";
		bool changes = loop == "texture and draw";
		enc.beginRenderPass(ColorAttachmentDesc(self.target.id));
		enc.setRenderPipeline(self.pipe.id);
		enc.bindBuffer(0, self.places.id);
		enc.bindTexture(1, self.pictureIds[0]);
		for (i32 i = 0; i < self.calls; i += 1) {
			if (moves) {
				enc.bindBuffer(0, self.places.id, i64(i) * self.step);
			}
			if (changes) {
				enc.bindTexture(1, self.pictureIds[i64(i) % self.pictureIds.length]);
			}
			enc.draw(3);
		}
		enc.endRenderPass();
	}

	/// Prints the nanoseconds of one frame: recording it, and submitting it. The device is idle before and after.
	void time(string loop) {
		i64 began = Clock.monotonicNanos();
		self.record(loop);
		i64 recorded = Clock.monotonicNanos();
		i64 ticket = self.dev.queue.submit(self.frame);
		i64 submitted = Clock.monotonicNanos();
		self.dev.queue.waitFor(ticket);
		Console.print(f"{loop}\\t{recorded - began}\\t{submitted - recorded}");
	}

	/// Prints what each of the `counters` counted in one frame, from recording it until the device finished it.
	void count(string loop, i64 counters) {
		Vector<i64> before = Vector<i64>(counters);
		for (i64 i = 0; i < counters; i += 1) {
			before.push(counted(i));
		}
		i64 allocated = Runtime.allocationCount();
		self.record(loop);
		self.dev.queue.waitFor(self.dev.queue.submit(self.frame));
		allocated = Runtime.allocationCount() - allocated;
		StringBuilder out = StringBuilder();
		out.append(f"{loop}\\t{allocated}");
		for (i64 i = 0; i < counters; i += 1) {
			i64 more = counted(i) - before[i];
			out.append(f"\\t{more}");
		}
		Console.print(out.toString());
	}

	void close() {
		self.fill.close();
		self.pipe.close();
		for picture in self.pictures {
			picture.texture.close();
		}
		self.words.close();
		self.places.close();
		self.target.close();
	}
}

ShaderModule spirv(string name, GPUShaderStage stage) {
	string folder = Env.get("BENCHMARK_SPIRV") || "";
	return ShaderModule.fromSPIRV("main", stage, File.readBytes(f"{folder}/{name}.spv"));
}

/// Arguments: calls in a frame, textures, frames, counters (0 for times), and the loops.
void main() {
	Vector<string> args = Runtime.args();
	i64 frames = args[3].parseI64() || 1;
	i64 counters = args[4].parseI64() || 0;
	GPUDevice dev = createForBackend(GPUBackendKind.Vulkan); try {
	Console.print(dev.adapterInfo.name);
	Rig rig = Rig(dev, i32(args[1].parseI64() || 1), i32(args[2].parseI64() || 1)); try {
		for (i64 at = 5; at < args.length; at += 1) {
			for (i64 frame = 0; frame < frames; frame += 1) {
				if (counters > 0) {
					rig.count(args[at], counters);
				} else {
					rig.time(args[at]);
				}
			}
		}
	} finally { rig.close(); } } finally { dev.close(); }
}
"""
HLSL = {
    "placed": ("vert", """cbuffer Place : register(b0) { float4 place; };
float4 main(uint id : SV_VertexID) : SV_Position { return float4(place.xy + float2(id & 1, id >> 1) * 0.01, 0.5, 1); }"""),
    "shown": ("frag", """Texture2D<float4> picture : register(t1);
float4 main() : SV_Target { return picture.Load(int3(0, 0, 0)); }"""),
    "fill": ("comp", """RWByteAddressBuffer words : register(u0);
[numthreads(1, 1, 1)] void main() { words.Store(0, words.Load(0) + 1); }"""),
}
# Runs with a tree's own compiler and test helpers. Prints the program, its C files, and the folders that it needs.
BUILD = """import json, os, sys
from pathlib import Path
from unittest import mock
from test_stdlib_gpu_rules import find_glslang
from test_stdlib_gpu_xplat import LANGUAGE, build, cross_target_sdkroot, find_vulkan_loader, make_gpu_app
folder, profile, jobs, store = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]), Path(sys.argv[4])
loader, glslang = find_vulkan_loader(), find_glslang()
if loader is None or glslang is None:
    sys.exit("found no Vulkan loader or no glslang")
app = make_gpu_app(folder, "GpuBenchmark", sys.stdin.read())
with cross_target_sdkroot("linux", folder) as inc, mock.patch.dict(os.environ, {"C_INCLUDE_PATH": str(inc), "LIBRARY_PATH": str(loader)}):
    made = build.build(app, store, jobs=jobs, language=LANGUAGE, profile=profile)
if made.diagnostics:
    sys.exit("\\n".join(map(str, made.diagnostics)))
print(json.dumps({"program": str(made.executable), "build": str(Path(made.executable).parents[2]), "include": str(inc), "loader": str(loader), "glslang": glslang}))
"""


def built(tree: Path, folder: Path, profile: str, jobs: int, store: Path | None = None) -> dict:
    """The benchmark program, built by a tree's own compiler with its own library, in a new store or in `store`."""
    folder.mkdir()
    ran = subprocess.run([sys.executable, "-B", "-c", BUILD, str(folder), profile, str(jobs), str(store or folder / "store")], input=PROGRAM,
                         capture_output=True, text=True, cwd=tree, env=os.environ | {"PYTHONPATH": "tests:engine/python"})
    if ran.returncode:
        sys.exit(ran.stderr)
    made = json.loads(ran.stdout.splitlines()[-1])
    for name, (stage, source) in HLSL.items():
        (folder / f"{name}.hlsl").write_text(source)
        subprocess.run([made["glslang"], "-D", "-V", "-S", stage, "-e", "main", "--shift-texture-binding", "16", "-o", f"{name}.spv", f"{name}.hlsl"],
                       cwd=folder, check=True, stdout=subprocess.DEVNULL)
    return made | {"folder": str(folder)}


# The first counters. Then comes one for each function of Vulkan.
COUNTERS = ["retain", "release", "sets written", "barriers"]
BODIES = {
    r"static inline void \*btrc__retain__\(void \*retained__\)": "if (retained__ != NULL) { benchmark_count(0, 1); }",
    r"static inline void btrc__release__\(void \*released\)": "if (released != NULL) { benchmark_count(1, 1); }",
    r"\w+ \w+__counted\(int64_t (?P<number>\w+)\)": r"return benchmark_counted(\g<number>);",
}
COUNTING_C = """#include <stdint.h>
static _Thread_local int64_t counts[1024];
void benchmark_count(int number, int64_t more) { counts[number] += more; }
int64_t benchmark_counted(int64_t number) { return counts[number]; }
"""
COUNTING_H = "#include <stdint.h>\nvoid benchmark_count(int number, int64_t more);\nint64_t benchmark_counted(int64_t number);\n"


def counting_bodies(text: str) -> str:
    """Generated C whose functions in `BODIES` also count."""
    for head, line in BODIES.items():
        text = re.sub(rf"^{head} \{{\n", rf"\g<0>\t{line}\n", text, flags=re.MULTILINE)
    return text


def counting(made: dict, jobs: int) -> tuple[str, list[str]]:
    """The same program from a copy of its C that also counts, and the names of its counters."""
    folder = Path(made["folder"]) / "counting"
    folder.mkdir()
    names = list(COUNTERS)
    sdk = tomllib.loads((ROOT / "stdlib" / "GPU" / "vulkan.toml").read_text())
    parameters = re.compile(r"(\w+)\s*(?=[,)])")

    def vulkan(found: re.Match[str]) -> str:
        name = found["name"]
        names.append(name)
        lines = f"\tbenchmark_count({len(names) - 1}, 1);\n"
        if name == "vkUpdateDescriptorSets":
            lines += "\tbenchmark_count(2, descriptorWriteCount == 0 ? 0 : 1);\n"
        elif name == "vkCmdPipelineBarrier":
            lines += "\tbenchmark_count(3, (int64_t)memoryBarrierCount + bufferMemoryBarrierCount + imageMemoryBarrierCount);\n"
        else:
            return found[0] + lines
        # A binding names a count after the buffer. Match by ABI position, allowing a leading function pointer.
        declared = parameters.findall(sdk[name])
        actual = parameters.findall(found[0])[-len(declared):]
        bound = dict(zip(declared, actual, strict=True))
        lines = re.sub(r"\b\w+Count\b", lambda count: bound[count[0]], lines)
        return found[0] + lines

    (folder / "counting.h").write_text(COUNTING_H)
    (folder / "counting.c").write_text(COUNTING_C)
    sources = [folder / "counting.c"]
    build = Path(made["build"])
    for number, linked in enumerate(sorted((build / "objects").rglob("*.o"))):
        # An object is in objects/<target>/ or, for a module's generic instances, in objects/instances/<target>/.
        *kind, target = linked.parent.relative_to(build / "objects").parts
        text = counting_bodies(build.joinpath(target, *kind, f"{linked.stem}.c").read_text())
        text = re.sub(r"^[\w *]*\bLibrary__GPU__RawVulkan__raw_(?P<name>vk\w+)\([^;{}]*\) \{\n", vulkan, text, flags=re.MULTILINE)
        changed = folder / f"{number}.c"
        changed.write_text('#include "counting.h"\n' + text)
        sources.append(changed)
    if len(names) == len(COUNTERS):
        sys.exit("found no functions of Vulkan in the generated C")
    objects = [source.with_suffix(".o") for source in sources]
    makefile = subprocess.run(["xargs", "-P", str(jobs), "-n", "1", "sh", "-c", 'exec cc -std=c11 -D_GNU_SOURCE -O1 -w -isystem "$0" -c "$1" -o "${1%.c}.o"', made["include"]],
                              input="\n".join(map(str, sources)), capture_output=True, text=True)
    if makefile.returncode:
        sys.exit(makefile.stderr[-4000:])
    program = folder / "program"
    subprocess.run(["cc", *map(str, objects), f"-L{made['loader']}", "-lvulkan", "-lm", "-lpthread", "-o", str(program)], check=True)
    return str(program), names


def output(made: dict, program: str, arguments: list[str], driver: str | None) -> list[str]:
    """What a run prints. The first line names the device."""
    env = os.environ | {"BENCHMARK_SPIRV": made["folder"], "LD_LIBRARY_PATH": made["loader"]} | ({"VK_DRIVER_FILES": driver} if driver else {})
    ran = subprocess.run([program, *arguments], capture_output=True, text=True, env=env)
    if ran.returncode:
        sys.exit(ran.stdout + ran.stderr)
    return ran.stdout.splitlines()


def counted(tree: Path, folder: Path, jobs: int, store: Path | None = None) -> dict:
    """The benchmark program with one beside it that counts, built in a new store or in `store`."""
    made = built(tree, folder, "", jobs, store)
    return made | {"counting": counting(made, jobs)}


def counts(made: dict, options: argparse.Namespace) -> dict[str, list[dict[str, float]]]:
    """For each loop, what each frame counted for one call. The device's name stands under the key ''."""
    program, names = made["counting"]
    device, *lines = output(made, program, [str(options.calls), str(options.textures), "3", str(len(names)), *options.loops], options.driver)
    found: dict[str, list[dict[str, float]]] = defaultdict(list)
    found[""] = [{device: 1}]
    for line in lines:
        loop, *numbers = line.split("\t")
        found[loop].append({name: int(number) / options.calls for name, number in zip(["allocations", *names], numbers)})
    return found


def times(made: dict, options: argparse.Namespace) -> tuple[str, dict[str, tuple[float, float]]]:
    """The device, and for each loop the median nanoseconds of a call: recording it, and submitting it."""
    device, *lines = output(made, made["program"], [str(options.calls), str(options.textures), str(options.frames), "0", *options.loops], options.driver)
    parts = [line.split("\t") for line in lines]
    return device, {loop: tuple(statistics.median(int(part[at]) for part in parts if part[0] == loop) / options.calls for at in (1, 2)) for loop in options.loops}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--calls", type=int, required=True, help="draws or dispatches in a frame")
    parser.add_argument("--textures", type=int, default=64, help="textures that take turns")
    parser.add_argument("--frames", type=int, default=120, help="frames of each loop, of which the median counts")
    parser.add_argument("--count", action="store_true", help="count instead of measuring time")
    parser.add_argument("--driver", help="the ICD file of another Vulkan driver")
    parser.add_argument("--jobs", type=int, default=4, help="compilers at once while building")
    parser.add_argument("--loops", nargs="+", default=LOOPS, choices=LOOPS)
    parser.add_argument("--against", type=Path, help="another tree to build the same program with")
    options = parser.parse_args()
    trees = [each.resolve() for each in (options.against, ROOT) if each]
    with tempfile.TemporaryDirectory(prefix="btrc-gpu-bench-") as directory:
        if options.count:
            for number, tree in enumerate(trees):
                found = counts(counted(tree, Path(directory) / str(number), options.jobs), options)
                print(f"{tree.name} on {next(iter(found.pop('')[0]))}, {options.calls} calls a frame, counted for each call")
                for loop, frames in found.items():
                    if not any(frame["retain"] for frame in frames):
                        sys.exit("the counting program counted nothing: the generated C has other names than `BODIES`")
                    for name, frame in (("first", frames[0]), ("second", frames[1]), ("third", frames[2])):
                        print(f"  {loop}, {name} frame: " + ", ".join(f"{value:.3g} {what}" for what, value in frame.items() if value >= 0.0005))
            return
        programs = [built(tree, Path(directory) / str(number), "release", options.jobs) for number, tree in enumerate(trees)]
        found = [times(program, options) for program in programs]
        print(f"{found[0][0]}, {options.calls} calls a frame, median of {options.frames} frames, load {os.getloadavg()[0]:.1f}")
        print(f"{'nanoseconds for each call':<28}" + "".join(f"{tree.name[:28]:>30}" for tree in trees))
        for loop in options.loops:
            print(f"{loop:<28}" + "".join(f"{f'{sum(each[1][loop]):.0f} ({each[1][loop][0]:.0f} + {each[1][loop][1]:.0f})':>30}" for each in found))
        print("in brackets: recording + submitting")


if __name__ == "__main__":
    main()
