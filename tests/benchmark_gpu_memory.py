"""What the upload ring, the readback ring and the memory allocator add to a frame on Vulkan. Counts, never times.

From the repository root, on Linux with a Vulkan driver:
    nix develop -c python3 tests/benchmark_gpu_memory.py --calls 256 --resources 4096

The frame is that of benchmark_gpu.py: draws that each take another offset of a buffer. The other loops add to it one
upload for each draw, or one readback for each draw. A fourth only closes and makes a resource, as often as the frame has
draws. Retains, calls into Vulkan and bytes are counted in a program whose generated C also counts. Instructions are those
that the frame's thread runs in a release program outside the kernel, where its driver counts too.
"""

from __future__ import annotations

import argparse
import ctypes
import os
import statistics
import struct
import tempfile
from pathlib import Path
from unittest import mock

import benchmark_gpu

LOOPS = ("draw", "upload and draw", "draw and read back", "place and free")
PROGRAM = """import Library.Core.Memory.Runtime;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.Core.Collections.Handle;
import Library.GPU.MemoryAllocator;
import Library.GPU.NativeDevice;
import Library.GPU.PipelineDesc;
import Library.GPU.PipelineState;
import Library.GPU.ReadbackRing;
import Library.GPU.RenderPassDesc;
import Library.GPU.ShaderModule;
import Library.GPU.UploadRing;
import Library.System.Env;
import Library.System.File;

// The bytes of one upload and of one readback: the place of a draw.
const i64 PLACE_BYTES = 16;

/// How often the counter `number` was reached. The counting build replaces this body in the generated C.
i64 counted(i64 number) {
	return number;
}

/// Blocks without a device, so that only the allocator's own work is counted.
class NoBlocks implements IGpuBlockSource {
	NoBlocks() {}
	public bool openBlock(i32 block, i32 kind, i64 bytes) { return true; }
	@noThrow public void closeBlock(i32 block) {}
}

/// What the loops use, open for the whole run.
class Rig {
	GpuDevice dev;
	i64 calls;
	i64 step;
	GpuTexture target;
	GpuTexture picture;
	GpuBuffer places;
	GpuRenderPipeline pipe;
	GpuCommandEncoder encoder;
	GpuCommandBuffer frame;
	UploadRing uploads;
	ReadbackRing readbacks;
	Vector<i64> tickets;
	MemoryRange<u8> place;
	GpuMemoryAllocator memory;
	Vector<GpuPlacement> placed;
	i64 oldest = 0;

	Rig(GpuDevice dev, i64 calls, i64 resources) {
		self.dev = dev;
		self.calls = calls;
		i64 step = dev.limits.minUniformBufferOffsetAlignment;
		self.step = step;
		self.target = dev.createTexture(16, 16, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET);
		self.picture = dev.createTexture(1, 1, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_COPY_DST);
		self.places = dev.createBuffer(step * calls, BUFFER_USAGE_UNIFORM | BUFFER_USAGE_COPY_DST | BUFFER_USAGE_COPY_SRC);
		self.pipe = dev.createRenderPipelineFromDesc(RenderPipelineDesc.create("placed", spirv("placed", GpuShaderStage.Vertex), spirv("shown", GpuShaderStage.Pixel), [], [], [ColorTargetState(GpuFormat.RGBA8Unorm)]));
		GpuCommandEncoder encoder = dev.createCommandEncoder();
		self.frame = encoder.finish();
		self.encoder = encoder;
		self.uploads = openUploads(dev, calls);
		self.readbacks = ReadbackRing.forDevice(dev, calls, PLACE_BYTES);
		Vector<i64> tickets = Vector<i64>(calls);
		for (i64 i = 0; i < calls; i += 1) {
			tickets.push(0);
		}
		self.tickets = tickets;
		self.place = MemoryRange.allocate<u8>(PLACE_BYTES);
		GpuMemoryAllocator memory = openMemory();
		Vector<GpuPlacement> placed = Vector<GpuPlacement>(resources);
		for (i64 i = 0; i < resources; i += 1) {
			placed.push(placeOne(memory, i));
		}
		self.memory = memory;
		self.placed = placed;
	}

	/// One frame of `loop`, from recording it until its readbacks are read.
	void run(string loop) {
		if (loop == "place and free") {
			self.replace();
			return;
		}
		if (loop == "open") {
			openUploads(self.dev, self.calls);
			openMemory();
			return;
		}
		bool uploading = loop == "upload and draw";
		bool reading = loop == "draw and read back";
		GpuCommandEncoder enc = self.encoder;
		enc.reset();
		if (uploading) {
			self.upload(enc);
		}
		self.draw(enc);
		if (reading) {
			for (i64 i = 0; i < self.calls; i += 1) {
				self.tickets[i] = self.readbacks.requestCopy(enc, self.places, i * self.step, PLACE_BYTES) || 0;
			}
		}
		enc.finishInto(self.frame);
		i64 ticket = self.dev.queue.submit(self.frame);
		if (uploading) {
			self.uploads.endFrame(ticket);
		}
		if (reading) {
			self.readbacks.submitted(ticket);
		}
		self.dev.queue.waitFor(ticket);
		if (reading) {
			for (i64 i = 0; i < self.calls; i += 1) {
				self.readbacks.pollReadback(self.tickets[i], ticket, self.place);
			}
			if (self.readbacks.activeCount != 0) {
				throw StateError(f"{self.readbacks.activeCount} readbacks didn't arrive");
			}
		}
	}

	private void upload(GpuCommandEncoder enc) {
		self.uploads.beginFrame();
		for (i64 i = 0; i < self.calls; i += 1) {
			UploadSlice? to = self.uploads.slice(PLACE_BYTES, PLACE_BYTES);
			if (to == null) {
				throw StateError("the upload ring is full");
			}
			to.write(0, self.place);
			to.copyToBuffer(enc, self.places, i * self.step);
		}
	}

	private void draw(GpuCommandEncoder enc) {
		enc.beginRenderPass(self.target.id);
		enc.setRenderPipeline(self.pipe.id);
		enc.bindTexture(1, self.picture.id);
		for (i64 i = 0; i < self.calls; i += 1) {
			enc.bindBuffer(0, self.places.id, i * self.step);
			enc.draw(3);
		}
		enc.endRenderPass();
	}

	private void replace() {
		for (i64 i = 0; i < self.calls; i += 1) {
			i64 at = self.oldest;
			if (!self.memory.free(self.placed[at])) {
				throw StateError("a resource was gone");
			}
			self.placed[at] = placeOne(self.memory, at + i);
			self.oldest = at + 1 == self.placed.length ? 0 : at + 1;
		}
	}

	/// Prints what each of the `counters` counted in one frame.
	void count(string loop, i64 counters) {
		Vector<i64> before = Vector<i64>(counters);
		for (i64 i = 0; i < counters; i += 1) {
			before.push(counted(i));
		}
		i64 allocated = Runtime.allocationCount();
		self.run(loop);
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
		self.pipe.close();
		self.places.close();
		self.picture.close();
		self.target.close();
	}
}

UploadRing openUploads(GpuDevice dev, i64 calls) {
	return UploadRing.forDevice(dev, calls * PLACE_BYTES * 3, calls * PLACE_BYTES, 3);
}

GpuMemoryAllocator openMemory() {
	return GpuMemoryAllocator(NoBlocks(), [i64(268435456)], 1024);
}

/// Places a resource of 256 bytes to 1 MB, in an order that has no pattern.
GpuPlacement placeOne(GpuMemoryAllocator memory, i64 number) {
	i64 mixed = (number * 40503) & 65535;
	GpuPlacement? place = memory.allocate(0, i64(256) << (mixed % 13), 256, (mixed & 64) == 0 ? GpuMemoryTiling.Linear : GpuMemoryTiling.Optimal);
	if (place == null) {
		throw StateError("no memory left");
	}
	return place;
}

ShaderModule spirv(string name, GpuShaderStage stage) {
	string folder = Env.get("BENCHMARK_SPIRV") || "";
	return ShaderModule.fromSpirv("main", stage, File.readBytes(f"{folder}/{name}.spv"));
}

/// Arguments: calls in a frame, resources that exist, frames, counters (0 to count nothing), and the loops.
void main() {
	Vector<string> args = Runtime.args();
	i64 frames = args[3].parseI64() || 1;
	i64 counters = args[4].parseI64() || 0;
	GpuDevice dev = createForBackend(GpuBackendKind.Vulkan); try {
	Console.print(dev.adapterInfo.name);
	Rig rig = Rig(dev, args[1].parseI64() || 1, args[2].parseI64() || 1); try {
		for (i64 at = 5; at < args.length; at += 1) {
			for (i64 frame = 0; frame < frames; frame += 1) {
				if (counters > 0) {
					rig.count(args[at], counters);
				} else {
					rig.run(args[at]);
				}
			}
		}
	} finally { rig.close(); } } finally { dev.close(); }
}
"""
BYTES = {r"static inline void \*btrc__allocate__\(int64_t slots__, size_t size__, size_t align__\)": "benchmark_count(4, slots__ * (int64_t)size__);"}
# From linux/perf_event.h: count the instructions of a process outside the kernel, from its next exec on.
PERF_EVENT_OPEN = {"x86_64": 298, "aarch64": 241}
COUNT_INSTRUCTIONS = struct.pack("<IIQQQQQ16x", 0, 64, 1, 0, 0, 0, 1 << 0 | 1 << 5 | 1 << 6 | 1 << 12)


def instructions(command: list[str], env: dict[str, str]) -> int:
    """How many instructions the first thread of a program runs outside the kernel."""
    ready, go = os.pipe()
    child = os.fork()
    if child == 0:
        os.close(go)
        os.read(ready, 1)
        os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
        os.execve(command[0], command, env)
    os.close(ready)
    counter = ctypes.CDLL(None, use_errno=True).syscall(PERF_EVENT_OPEN[os.uname().machine], COUNT_INSTRUCTIONS, child, -1, -1, 0)
    refused = ctypes.get_errno()
    os.close(go)
    if status := os.waitpid(child, 0)[1]:
        raise SystemExit(f"{command[0]} ended with {status}")
    if counter < 0:
        raise SystemExit(f"this system doesn't count instructions: {os.strerror(refused)}")
    with open(counter, "rb", buffering=0) as file:
        return int.from_bytes(file.read(8), "little")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--calls", type=int, required=True, choices=range(1, 257), metavar="1..256",
                        help="draws, uploads, readbacks or resources in a frame: a readback ring has no more slots")
    parser.add_argument("--resources", type=int, default=4096, help="resources that the allocator has placed")
    parser.add_argument("--frames", type=int, default=100, help="frames whose instructions are counted")
    parser.add_argument("--driver", help="the ICD file of another Vulkan driver")
    parser.add_argument("--jobs", type=int, default=4, help="compilers at once while building")
    options = parser.parse_args()
    options.textures, options.loops = options.resources, ("open", *LOOPS)
    with tempfile.TemporaryDirectory(prefix="btrc-gpu-bench-") as directory, mock.patch.multiple(
            benchmark_gpu, PROGRAM=PROGRAM, COUNTERS=[*benchmark_gpu.COUNTERS, "bytes"], BODIES=benchmark_gpu.BODIES | BYTES):
        found = benchmark_gpu.counts(benchmark_gpu.ROOT, Path(directory) / "counted", options)
        print(f"{next(iter(found.pop('')[0]))}, {options.calls} calls a frame, {options.resources} resources placed")
        opened = {name: round(value * options.calls) for name, value in found.pop("open")[1].items()}
        print(f"an upload ring and an allocator take {opened['allocations']} allocations and {opened['bytes']} bytes of the processor's memory")
        for loop, frames in found.items():
            print(f"  {loop}, third frame, for each call: " + ", ".join(f"{value:.3g} {what}" for what, value in frames[2].items() if value >= 0.0005))
        made = benchmark_gpu.built(benchmark_gpu.ROOT, Path(directory) / "release", "release", options.jobs)
        env = os.environ | {"BENCHMARK_SPIRV": made["folder"], "LD_LIBRARY_PATH": made["loader"]} | ({"VK_DRIVER_FILES": options.driver} if options.driver else {})
        for loop in LOOPS:
            few, many = (statistics.median(instructions([made["program"], str(options.calls), str(options.resources), str(frames), "0", loop], env) for _ in range(5))
                         for frames in (options.frames, 2 * options.frames))
            print(f"  {loop}: {(many - few) / options.frames / options.calls:.0f} instructions for each call")


if __name__ == "__main__":
    main()
