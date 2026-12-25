"""Memory that a workgroup shares, atomic numbers and the wait for a workgroup, on every target.

The CPU runs the threads of a workgroup in turn: what each thread keeps over a wait, a loop with a wait in it, and what
several workgroups add up on different cores have to be right there, compared with plain loops.

`OnDevices` runs the same functions on the GPUs of this machine and compares every word with what the CPU gives: Metal on
a Mac, Vulkan with this computer's driver and with lavapipe, CUDA, and Direct3D 12 on Windows or in Wine. With
BTRC_WINDOWS_LIVE and the `wine` of a Windows guest first on PATH, Direct3D 12 is that of Windows 11.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_gpu_shared.py
"""

import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import direct3d
import gpu_devices
from real_headers import REAL_WINDOWS
from test_gpu import build, verify_dxil, verify_metal_live, verify_spirv
from test_gpu_math import GpuCase
from test_stdlib_gpu_faults import find_lavapipe
from test_stdlib_gpu_vk_d3d12 import build_d3d12_program, find_cuda_driver, find_wine, find_zig_bin, run_windows_program
from test_stdlib_gpu_xplat import LANGUAGE, cross_target_sdkroot, find_vulkan_loader, make_gpu_app
from test_stdlib_gpu_xplat import build as program_builder

KERNELS = """
/// How often each number from 0 to 63 is there. `threads` is how many threads the call has in all.
@gpu(compute)
public void histogram(ReadBuffer<u32> values, ReadWriteBuffer<GPUAtomic<u32>> bins, u32 count, u32 threads) {
	@shared GPUAtomic<u32>[64] tally;
	for (u32 at = GPU.globalId().x; at < count; at += threads) {
		tally[values[at] & 63].add(1);
	}
	GPU.waitForWorkgroup();
	u32 bin = GPU.localId().x;
	bins[bin].add(tally[bin].get());
}

/// The sum of each number and those before it in its block of 64.
@gpu(compute)
public void blockSums(ReadBuffer<u32> input, WriteBuffer<u32> output, u32 count) {
	@shared u32[64] tile;
	u32 i = GPU.globalId().x;
	u32 me = GPU.localId().x;
	if (i < count) {
		tile[me] = input[i];
	}
	GPU.waitForWorkgroup();
	for (u32 step = 1; step < 64; step *= 2) {
		if ((me & step) != 0) {
			tile[me] += tile[(me & ~(step * 2 - 1)) + step - 1];
		}
		GPU.waitForWorkgroup();
	}
	if (i < count) {
		output[i] = tile[me];
	}
}

/// Each operation on a number that all threads change, and what the threads got back, added up.
@gpu(compute, workgroup = [4, 2, 2])
public void operations(ReadWriteBuffer<GPUAtomic<u32>> whole, ReadWriteBuffer<GPUAtomic<i32>> signed) {
	@shared GPUAtomic<i32>[4] mine;
	i32 me = i32(GPU.localId().x + GPU.localId().y * 4 + GPU.localId().z * 8);
	whole[0].add(u32(me));
	whole[1].sub(1);
	whole[2].min(u32(me) + 7);
	whole[3].max(u32(me) + 7);
	whole[4].and(~(u32(1) << u32(me)));
	whole[5].or(u32(1) << u32(me));
	whole[6].xor(u32(1) << u32(me));
	if (whole[7].trySet(0, u32(me) + 1)) {
		whole[8].add(1);
	}
	signed[0].min(-me);
	signed[1].max(me - 100);
	signed[2].add(mine[0].exchange(me + 1));
	mine[1].add(-me);
	mine[2].min(-me);
	mine[3].max(me);
	GPU.waitForWorkgroup();
	if (me == 5) {
		signed[2].add(mine[0].get());
		signed[3].add(mine[1].get());
		signed[4].min(mine[2].get());
		signed[5].set(mine[3].get());
	}
}

public struct Light {
	public f32x3 place;
	public f32 power;
}

/// Structures, vectors and matrices in shared memory, and loops of every kind around a wait.
@gpu(compute, workgroup = [8, 1, 1])
public void mixed(ReadBuffer<Light> lights, WriteBuffer<f32x4> output) {
	@shared Light[8] near;
	@shared f32x3x3[8] turns;
	const u32 me = GPU.localId().x;
	var sum = f32x3(0.0, 0.0, 0.0);
	near[me] = lights[GPU.globalId().x];
	f32 scale = near[me].power;
	turns[me] = f32x3x3(f32x3(scale, 0.0, 0.0), f32x3(0.0, scale, 0.0), f32x3(0.0, 0.0, scale));
	GPU.waitForWorkgroup();
	u32 round = 0;
	while (round < 3) {
		u32 other = (me + round + 1) % 8;
		sum += turns[other] * near[other].place;
		{
			u32 again = other;
			GPU.waitForWorkgroup();
			if (again == me) {
				sum = f32x3(0.0, 0.0, 0.0);
			}
		}
		near[me].power += 1.0;
		round += 1;
		GPU.waitForWorkgroup();
	}
	do {
		near[me].place = near[me].place + f32x3(1.0, 0.0, 0.0);
		round -= 1;
		GPU.waitForWorkgroup();
	} while (round > 0);
	output[GPU.globalId().x] = f32x4(sum.x, sum.y, near[(me + 1) % 8].place.x, near[(me + 1) % 8].power);
}
"""

# What a thread writes to a buffer and the others read there after a wait, and atomic numbers that some threads read while
# others set them.
HANDED = """
/// The sum of each block of 64 numbers, in all of its places. In each round, a thread adds what another one has.
@gpu(compute)
public void handed(ReadWriteBuffer<u32> numbers) {
	u32 first = GPU.workgroupId().x * 64;
	u32 me = GPU.localId().x;
	for (u32 far = 1; far < 64; far *= 2) {
		u32 other = numbers[first + ((me + far) & 63)];
		GPU.waitForWorkgroup();
		numbers[first + me] = numbers[first + me] + other;
		GPU.waitForWorkgroup();
	}
}

/// Each thread sets the number that the next one reads after a wait.
@gpu(compute)
public void told(ReadWriteBuffer<GPUAtomic<u32>> numbers, WriteBuffer<u32> output) {
	@shared GPUAtomic<u32>[64] near;
	u32 first = GPU.workgroupId().x * 64;
	u32 me = GPU.localId().x;
	numbers[first + me].set(first * 3 + me);
	near[me].set(me * me);
	GPU.waitForWorkgroup();
	u32 next = (me + 1) & 63;
	output[first + me] = numbers[first + next].get() * 10000 + near[next].get();
}
"""

# Shared numbers of the sizes that not every target has.
SIZES = """
/// 8 bits: neighbours are written at the same time, and what doesn't fit wraps.
@gpu(compute)
public void bytes(ReadBuffer<u8> text, ReadWriteBuffer<u8> turned, WriteBuffer<i32> sums) {
	@shared u8[64] near;
	@shared i8[64] signs;
	u32 first = GPU.workgroupId().x * 64;
	u32 me = GPU.localId().x;
	near[me] = text[first + me] + 200;
	signs[me] = i8(i32(text[first + me]) - 128);
	GPU.waitForWorkgroup();
	u32 other = 63 - me;
	turned[first + me] = near[other];
	sums[first + me] = i32(signs[other]) * 1000 + i32(near[other]);
}

@gpu(compute)
public void halves(ReadBuffer<u32> input, WriteBuffer<u32> output) {
	@shared u16[64] near;
	@shared i16[64] signs;
	u32 first = GPU.workgroupId().x * 64;
	u32 me = GPU.localId().x;
	near[me] = u16(input[first + me] & 65535);
	signs[me] = i16(i32(input[first + me] >> 16) - 32768);
	GPU.waitForWorkgroup();
	u32 other = 63 - me;
	output[first + me] = u32(i32(signs[other]) * 3) + u32(near[other]);
}

@gpu(compute)
public void smallFloats(ReadBuffer<u32> input, WriteBuffer<f32> output) {
	@shared f16[64] near;
	u32 first = GPU.workgroupId().x * 64;
	u32 me = GPU.localId().x;
	near[me] = f16(f32(input[first + me] & 1023) * 0.25);
	GPU.waitForWorkgroup();
	output[first + me] = f32(near[63 - me]) * 2.0;
}

@gpu(compute)
public void doubles(ReadBuffer<u32> input, WriteBuffer<u32> output) {
	@shared u64[64] near;
	u32 first = GPU.workgroupId().x * 64;
	u32 me = GPU.localId().x;
	near[me] = u64(input[first + me]) * 5000000011;
	GPU.waitForWorkgroup();
	u64 other = near[63 - me];
	output[first + me] = u32(other >> 32) ^ u32(other & 0xFFFFFFFF);
}
"""

WIDE = """
/// Only CUDA has these.
@gpu(compute)
public void wide(ReadWriteBuffer<GPUAtomic<u64>> whole, ReadWriteBuffer<GPUAtomic<i64>> signed, ReadWriteBuffer<GPUAtomic<f32>> sums) {
	@shared GPUAtomic<f32>[2] sum;
	u32 me = GPU.localId().x;
	whole[0].add(5000000000);
	whole[1].max(u64(me) << 33);
	signed[0].min(-(i64(me) << 33));
	sum[0].add(f32(me) * 0.5);
	GPU.waitForWorkgroup();
	if (sum[1].trySet(0.0, 1.0)) {
		sums[0].add(sum[0].get());
	}
}
"""

FAULTS = """
@gpu(compute) public void outside(ReadWriteBuffer<u32> output) {
	@shared u32[10] tile;
	tile[GPU.localId().x] = 1;
	output[0] = tile[0];
}

@gpu(compute) public void apart(ReadWriteBuffer<u32> output) {
	for (u32 n = 0; n < GPU.localId().x; n += 1) {
		GPU.waitForWorkgroup();
	}
	output[0] = 1;
}

@gpu(compute) public void between(ReadWriteBuffer<GPUAtomic<u32>> output) {
	output[0].add(1);
}
"""

HOST = """
import Host.Faults;
import Host.Kernels;
import Library.Core.Bytes.Bytes;
import Library.Core.Collections.Handle;
import Library.Core.Error;
import Library.Core.GPU.{CPUShader, GPUArguments};
import Library.Core.Math;
import Library.Core.MemoryRange;
import Library.Core.Vector;

public class Stored { public Stored() {} }

class NoTextures implements ICPUTextures {
	NoTextures() {}
	@send public u32x4 texel(i32 slot, CPUTexel kind, u32x3 at, u32 level) { return u32x4(0, 0, 0, 0); }
	@send public f32x4 filtered(i32 slot, i32 sampler, f32x3 at, i32 layer, f32 level) { return f32x4(0.0, 0.0, 0.0, 0.0); }
	@send public f32x4 sampled(i32 slot, i32 sampler, f32x3 at, i32 layer) { return f32x4(0.0, 0.0, 0.0, 0.0); }
	@send public void store(i32 slot, u32x2 at, f32x4 color) {}
	@send public u32x3 size(i32 slot, u32 level) { return u32x3(0, 0, 0); }
}

/// A buffer of whole numbers, and what each is at first.
MemoryRange<u8> numbers(i64 count, Function<u32(i64)> each) {
	MemoryRange<u8> made = MemoryRange.allocate<u8>(count * 4);
	for (i64 n = 0; n < count; n += 1) {
		Bytes.writeU32LE(made, n * 4, each(n));
	}
	return made;
}

u32 at(MemoryRange<u8> bytes, i64 index) {
	return Bytes.readU32LE(bytes, index * 4);
}

string signs(MemoryRange<u8> bytes, i64 count) {
	string made = "";
	for (i64 n = 0; n < count; n += 1) {
		made += f"{i32(at(bytes, n))} ";
	}
	return made;
}

void run(CPURun cpu, GPUCall call, i32 groups, Vector<MemoryRange<u8>> slots) {
	for (i64 n = 0; n < slots.length; n += 1) {
		cpu.setMemory(i32(n), slots[n]);
	}
	CPUShader? shader = GPUArguments.onCPU(call);
	if (shader != null) {
		cpu.dispatch(shader, groups, 1, 1);
	}
}

bool counts(CPURun cpu, i64 count, i32 groups) {
	MemoryRange<u8> values = numbers(count, (i64 n) => u32((n * n + n / 7) % 1000));
	MemoryRange<u8> bins = numbers(64, (i64 n) => 0);
	ReadBuffer<u32> input = GPUArguments.buffer(Handle<Stored>());
	ReadWriteBuffer<u32> output = GPUArguments.buffer(Handle<Stored>());
	u32 threads = u32(groups) * 64;
	run(cpu, GPU.call(histogram, input, output, u32(count), threads), groups,
		[values, bins, numbers(1, (i64 n) => u32(count)), numbers(1, (i64 n) => threads)]);
	MemoryRange<u8> wanted = numbers(64, (i64 n) => 0);
	for (i64 n = 0; n < count; n += 1) {
		i64 bin = i64(at(values, n) & 63);
		Bytes.writeU32LE(wanted, bin * 4, at(wanted, bin) + 1);
	}
	bool right = true;
	for (i64 n = 0; n < 64; n += 1) {
		right = right && at(bins, n) == at(wanted, n);
	}
	return right;
}

bool sums(CPURun cpu, i64 count) {
	MemoryRange<u8> values = numbers(count, (i64 n) => u32(n * 31 % 257));
	MemoryRange<u8> made = numbers(count, (i64 n) => 0);
	ReadWriteBuffer<u32> both = GPUArguments.buffer(Handle<Stored>());
	run(cpu, GPU.call(blockSums, both, both, u32(count)), i32((count + 63) / 64), [values, made, numbers(1, (i64 n) => u32(count))]);
	bool right = true;
	u32 sum = 0;
	for (i64 n = 0; n < count; n += 1) {
		sum = (n % 64 == 0 ? u32(0) : sum) + at(values, n);
		right = right && at(made, n) == sum;
	}
	return right;
}

string fault(CPURun cpu, GPUCall call, MemoryRange<u8> memory) {
	try {
		run(cpu, call, 1, [memory]);
	} catch (IError e) {
		return e.message();
	}
	return "none";
}

void main() {
	CPURun cpu = CPURun(NoTextures());
	Console.print(f"{counts(cpu, 100000, 40)} {counts(cpu, 63, 1)} {sums(cpu, 6400)} {sums(cpu, 1000)}");

	MemoryRange<u8> whole = numbers(9, (i64 n) => n == 1 || n == 2 || n == 4 ? U32_MAX : 0);
	MemoryRange<u8> signed = numbers(6, (i64 n) => n == 1 ? U32_MAX - 999 : 0);
	ReadWriteBuffer<u32> some = GPUArguments.buffer(Handle<Stored>());
	run(cpu, GPU.call(operations, GPUArguments.buffer(Handle<Stored>()), GPUArguments.buffer(Handle<Stored>())), 50, [whole, signed]);
	bool first = at(whole, 7) >= 1 && at(whole, 7) <= 16;
	Console.print(f"{at(whole, 0)} {at(whole, 1)} {at(whole, 2)} {at(whole, 3)} {at(whole, 4)} {at(whole, 5)} {at(whole, 6)} {first} {at(whole, 8)}");
	Console.print(signs(signed, 6));

	MemoryRange<u8> lights = MemoryRange.allocate<u8>(16 * 32);
	for (i64 n = 0; n < 16; n += 1) {
		Bytes.writeF32LE(lights, n * 32, f32(n));
		Bytes.writeF32LE(lights, n * 32 + 4, 1.0);
		Bytes.writeF32LE(lights, n * 32 + 16, f32(n % 8) + 1.0);
	}
	MemoryRange<u8> seen = MemoryRange.allocate<u8>(16 * 16);
	run(cpu, GPU.call(mixed, GPUArguments.buffer(Handle<Stored>()), GPUArguments.buffer(Handle<Stored>())), 2, [lights, seen]);
	for (i64 n = 0; n < 16; n += 5) {
		Console.print(f"{Bytes.readF32LE(seen, n * 16)} {Bytes.readF32LE(seen, n * 16 + 4)} {Bytes.readF32LE(seen, n * 16 + 8)} {Bytes.readF32LE(seen, n * 16 + 12)}");
	}

	MemoryRange<u8> large = MemoryRange.allocate<u8>(16);
	Console.print(fault(cpu, GPU.call(outside, some), large));
	Console.print(fault(cpu, GPU.call(apart, some), large));
	Console.print(fault(cpu, GPU.call(between, some), large.subrange(1, 9)));
}
"""


# Runs each function on a device and on the CPU, and prints how many words differ.
LIVE = """
import Library.Core.Bytes.Bytes;
import Library.Core.Collections.Handle;
import Library.Core.GPU.GPUArguments;
import Library.GPU.{CommandEncoder, Device, NativeDevice, Queue, Settings, ShaderCalls};
import SharedLive.{Handed, Kernels, Sizes};

/// A device and what runs functions on it.
class Runner {
	GPUDevice device;
	ShaderCalls shaders;

	Runner(GPUDevice device) {
		self.device = device;
		self.shaders = ShaderCalls(device);
	}

	/// Runs the function that `call` names for each place in `size`, and returns what the three buffers hold afterwards.
	Vector<MemoryRange<u8>> run(Vector<MemoryRange<u8>> given, i32x3 size, Function<GPUCall(GPUBuffer, GPUBuffer, GPUBuffer)> call) {
		MemoryRange<u8> unused = MemoryRange.allocate<u8>(16);
		MemoryRange<u8> second = given.length > 1 ? given[1] : unused;
		MemoryRange<u8> third = given.length > 2 ? given[2] : unused;
		u32 usage = BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST;
		GPUBuffer a = self.device.createBuffer(given[0].length, usage); try {
		GPUBuffer b = self.device.createBuffer(second.length, usage); try {
		GPUBuffer c = self.device.createBuffer(third.length, usage); try {
			a.writeBytes(0, given[0]);
			b.writeBytes(0, second);
			c.writeBytes(0, third);
			GPUCommandEncoder encoder = self.device.createCommandEncoder();
			encoder.beginComputePass();
			self.shaders.dispatch(encoder, call(a, b, c), size.x, size.y, size.z);
			encoder.endComputePass();
			self.device.queue.submit(encoder.finish());
			return [a.readBytes(0, given[0].length), b.readBytes(0, second.length), c.readBytes(0, third.length)];
		} finally { c.close(); } } finally { b.close(); } } finally { a.close(); }
	}
}

/// A buffer of whole numbers, and what each is at first.
MemoryRange<u8> numbers(i64 count, Function<u32(i64)> each) {
	MemoryRange<u8> made = MemoryRange.allocate<u8>(count * 4);
	for (i64 n = 0; n < count; n += 1) {
		Bytes.writeU32LE(made, n * 4, each(n));
	}
	return made;
}

/// `any` is the word of the second buffer or before it that any thread may win: only whether one did is compared.
void compare(Runner cpu, Runner gpu, string name, Vector<MemoryRange<u8>> given, i32x3 size, Function<GPUCall(GPUBuffer, GPUBuffer, GPUBuffer)> call, i64 any = -1) {
	Vector<MemoryRange<u8>> wanted = cpu.run(given, size, call);
	try {
		Vector<MemoryRange<u8>> made = gpu.run(given, size, call);
		i64 words = 0;
		i64 wrong = 0;
		string first = "";
		for (i64 n = 0; n < wanted.length; n += 1) {
			for (i64 at = 0; at < wanted[n].length / 4; at += 1) {
				u32 want = Bytes.readU32LE(wanted[n], at * 4);
				u32 got = Bytes.readU32LE(made[n], at * 4);
				words += 1;
				if (n == 0 && at == any ? (want == 0) != (got == 0) : want != got) {
					wrong += 1;
					first = first.isEmpty ? f", first word {at} of buffer {n}: {got}, not {want}" : first;
				}
			}
		}
		Console.print(f"{name}: {wrong} of {words} words are wrong{first}");
	} catch (IError e) {
		Console.print(f"{name}: {e.message()}");
	}
}

void runAll(Runner cpu, Runner gpu) {
	i64 count = 200000;
	i32 groups = 150;
	MemoryRange<u8> values = numbers(count, (i64 n) => u32((n * n + n / 7) % 1000));
	compare(cpu, gpu, "histogram", [values, numbers(64, (i64 n) => 0)], i32x3(groups * 64, 1, 1),
		(a, b, c) => GPU.call(histogram, a.argument(), b.argument(), u32(count), u32(groups) * 64));
	compare(cpu, gpu, "blockSums", [values, numbers(count, (i64 n) => 0)], i32x3(i32(count), 1, 1),
		(a, b, c) => GPU.call(blockSums, a.argument(), b.argument(), u32(count)));
	compare(cpu, gpu, "operations", [numbers(9, (i64 n) => n == 1 || n == 2 || n == 4 ? U32_MAX : 0), numbers(6, (i64 n) => n == 1 ? U32_MAX - 999 : 0)],
		i32x3(groups * 4, 2, 2), (a, b, c) => GPU.call(operations, a.argument(), b.argument()), 7);
	MemoryRange<u8> lights = MemoryRange.allocate<u8>(i64(groups) * 8 * 32);
	for (i64 n = 0; n < i64(groups) * 8; n += 1) {
		Bytes.writeF32LE(lights, n * 32, f32(n));
		Bytes.writeF32LE(lights, n * 32 + 4, 1.0);
		Bytes.writeF32LE(lights, n * 32 + 16, f32(n % 8) + 1.0);
	}
	compare(cpu, gpu, "mixed", [lights, numbers(i64(groups) * 32, (i64 n) => 0)], i32x3(groups * 8, 1, 1),
		(a, b, c) => GPU.call(mixed, a.argument(), b.argument()));
	i64 places = i64(groups) * 64;
	MemoryRange<u8> many = numbers(places, (i64 n) => u32(n % 65536) * 48271);
	MemoryRange<u8> none = numbers(places, (i64 n) => 0);
	i32x3 size = i32x3(i32(places), 1, 1);
	compare(cpu, gpu, "handed", [numbers(places, (i64 n) => u32(n * 31 % 257))], size, (a, b, c) => GPU.call(handed, a.argument()));
	compare(cpu, gpu, "told", [none, none], size, (a, b, c) => GPU.call(told, a.argument(), b.argument()));
	compare(cpu, gpu, "bytes", [many, many, none], size, (a, b, c) => GPU.call(bytes, a.argument(), b.argument(), c.argument()));
	compare(cpu, gpu, "halves", [many, none], size, (a, b, c) => GPU.call(halves, a.argument(), b.argument()));
	compare(cpu, gpu, "smallFloats", [many, none], size, (a, b, c) => GPU.call(smallFloats, a.argument(), b.argument()));
	compare(cpu, gpu, "doubles", [many, none], size, (a, b, c) => GPU.call(doubles, a.argument(), b.argument()));
}

void main() {
	GPUDevice cpu = GPUDevice.createSoftware(); try {
	GPUDevice gpu = OPENED; try {
		Console.print(f"on {gpu.adapterInfo.name}");
		runAll(Runner(cpu), Runner(gpu));
	} finally { gpu.close(); } } finally { cpu.close(); }
}
"""


def loop_of_lights() -> list[str]:
    """What `mixed` gives for the threads 0, 5, 10 and 15, worked out as each thread of a GPU does it."""
    lines = []
    for n in range(0, 16, 5):
        start, me = n // 8 * 8, n % 8
        others = [(me + each) % 8 for each in (1, 2, 3)]
        total = [sum((each + 1) * (start + each) for each in others), sum(each + 1 for each in others)]
        lines.append(f"{total[0]} {total[1]} {start + (me + 1) % 8 + 3} {(me + 1) % 8 + 1 + 3}")
    return lines


class SharedMemory(GpuCase):
    def outputs(self, target: str, **more: str) -> list[Path]:
        package = self.package("Shaders", {f"{name}.btrc": text for name, text in {"Kernels": KERNELS, "Handed": HANDED, **more}.items()})
        return [Path(each) for each in self.built(package, target).outputs]

    def test_every_target_accepts_the_shaders(self):
        kernels = {"Kernels": ["histogram", "blockSums", "operations", "mixed"], "Handed": ["handed", "told"],
                   "Sizes": ["bytes", "halves", "smallFloats", "doubles"]}
        for metal in self.outputs("metal", Sizes=SIZES):
            module = metal.name.split(".")[-2]
            verify_metal_live(str(metal), [f"Shaders_q{module}_q{name}" for name in kernels[module]])
        for wgsl in self.outputs("wgsl"):  # which has none of the sizes
            self.validate("wgsl", str(wgsl))
        for spirv in self.outputs("spirv", Sizes=SIZES):
            verify_spirv(spirv.read_bytes())
            self.validate("spirv", str(spirv))
        sizes = {"operations": (4, 2, 2), "mixed": (8, 1, 1)}
        for path in self.outputs("dxil", Sizes=SIZES):
            verify_dxil(path.read_bytes(), sizes.get(path.name.split(".")[-2], (64, 1, 1)))
        ptx = self.outputs("ptx", Sizes=SIZES, Wide=WIDE)
        self.assertEqual(len(ptx), 11)
        for path in ptx:
            self.validate("ptx", str(path))

    def test_microsofts_validator_accepts_the_shaders(self):
        script = os.environ.get("BTRC_WINDOWS_LIVE", "")
        if not script:
            self.skipTest("BTRC_WINDOWS_LIVE has no script that starts a Windows guest, where Microsoft's validator is")
        with tempfile.TemporaryDirectory(prefix="btrc-shared-") as root:
            folder = Path(root) / "shaders"
            folder.mkdir()
            for path in self.outputs("dxil", Sizes=SIZES):
                shutil.copy(path, folder / f"{path.name.split('.')[-2]}.dxil")
            printed = direct3d.run(script, folder, [f"check {path.name}" for path in sorted(folder.glob("*.dxil"))])
        self.assertEqual(printed, dict.fromkeys(printed, "valid"))
        self.assertEqual(len(printed), 10)

    def test_the_cpu_gives_what_plain_loops_give(self):
        files = {"Kernels.btrc": KERNELS, "Faults.btrc": FAULTS, "Main.btrc": HOST}
        lines = [each.strip() for each in self.printed(self.package("Host", files))]
        self.assertEqual(lines[0], "true true true true")
        ones = 2 ** 16 - 1
        self.assertEqual(lines[1], f"{50 * 120} {2 ** 32 - 1 - 50 * 16} 7 22 {2 ** 32 - 1 - ones} {ones} 0 true 1")
        self.assertEqual(lines[2], f"-15 -85 {50 * 136} {50 * -120} -15 15")
        self.assertEqual(lines[3:7], loop_of_lights())
        self.assertEqual(lines[7:], [
            "index 10 out of range for length 10",
            "some threads of a workgroup left a loop in which the others wait for them",
            "the memory of a GPUAtomic has to start at a multiple of its size"])

    def test_a_target_without_an_atomic_type_names_itself(self):
        for target in ("metal", "wgsl", "spirv", "dxil"):
            found = build(self.package("Shaders", {"Wide.btrc": WIDE}), self.store, target=target).diagnostics
            self.assertTrue(found and all("error E0143" in each and f"'{target}'" in each for each in found), found)

    def test_what_only_some_threads_reach_is_an_error(self):
        """The rules hold on every target, so a build for any of them says it."""
        share, wait = "@shared u32[4] tile;", "GPU.waitForWorkgroup();"
        wrong = {
            f"if (n > 0) {{ {wait} }}": "E0149: 'GPU.waitForWorkgroup' is for the body of a compute function or a loop there",
            f"for (u32 i = 0; i < 4; i += 1) {{ {share} }}": "E0149: '@shared' is for the body of a compute function,",
            f"{share} if (n > 0) {{ return; }}": "E0149: a whole workgroup runs this function together, so no thread can leave it early",
            f"for (u32 i = 0; i < 4; i += 1) {{ if (i > n) {{ break; }} {wait} }}": "E0149: threads wait for each other in this loop",
            f"{wait} n += 1;": "E0149: a whole workgroup has one 'n', so its threads can't assign to it",
            "@shared f32x3[1025] tile;": "E0103: a workgroup shares 16400 bytes here, and 16384 is the most",
            "@shared u32[4000] tile; @shared f32[97] other;": "E0103: a workgroup shares 16388 bytes here",
            "var one = bins[0];": "E0108",
            "bins[0] = bins[1];": "E0108",
            "bins[0].increase(1);": "E0101: 'GPUAtomic<u32>' has no member 'increase'",
            "bins[0].add(1.5);": "E0105",
        }
        for body, message in wrong.items():
            with self.subTest(body):
                text = f"@gpu(compute) void wrong(ReadWriteBuffer<GPUAtomic<u32>> bins, u32 n) {{\n\t{body}\n}}\n"
                found = build(self.package("Shaders", {"Kernels.btrc": text}), self.store, target="wgsl").diagnostics
                self.assertTrue(found and message in found[0], found)
        text = f"void helper() {{\n\t{wait}\n}}\n\n@gpu(compute) void calls(ReadWriteBuffer<u32> output) {{\n\thelper();\n}}\n"
        found = build(self.package("Shaders", {"Kernels.btrc": text}), self.store, target="wgsl").diagnostics
        self.assertTrue(found and "Kernels.btrc:2:2: error E0149" in found[0], found)


class OnDevices(GpuCase):
    """Every function on the GPUs of this machine, compared with the CPU. A device that isn't here is skipped by name."""
    maxDiff = None
    NAMES = ("histogram", "blockSums", "operations", "mixed", "handed", "told", "bytes", "halves", "smallFloats", "doubles")
    # A gap of Wine and not of ours: its compiler of shaders has no 64-bit numbers in shared memory and says E_NOTIMPL. To a
    # shader that is wrong it says E_FAIL, which fails here too. Windows 11 has to run every function.
    WINE_LACKS = {"doubles": r"^0 of \d+ words are wrong$|: system error \(code -2147467263\)$"}

    def main(self, kind: str) -> str:
        if kind == "CUDA":  # no system's own kind of device
            return "import Library.GPU.CUDABackend;" + LIVE.replace("OPENED", "GPUDevice.create(CUDABackend.open())")
        return LIVE.replace("OPENED", f"createForBackend(GPUBackendKind.{kind})")

    def program(self, tmp: Path, kind: str) -> Path:
        """The package of a program that runs everything on the device `kind`."""
        app = make_gpu_app(tmp, "SharedLive", self.main(kind))
        for name, text in {"Kernels": KERNELS, "Handed": HANDED, "Sizes": SIZES}.items():
            (app / f"{name}.btrc").write_text(text)
        return app

    def built_here(self, tmp: Path, kind: str) -> str:
        made = program_builder.build(self.program(tmp, kind), Path(self.store), jobs=4, language=LANGUAGE)
        self.assertEqual(made.diagnostics, [])
        return str(made.executable)

    def check(self, ran: subprocess.CompletedProcess, without: dict[str, str] | None = None) -> str:
        """Compares what the program printed and returns the device's name. `without` has what the device says about
        the functions that it can't run."""
        if "found no GPU" in ran.stderr:
            self.skipTest(ran.stderr.strip())
        self.assertEqual((ran.returncode, ran.stderr), (0, ""), ran.stdout)
        device, *lines = ran.stdout.splitlines()
        print(device, file=sys.stderr)
        found = dict(line.split(": ", 1) for line in lines)
        self.assertEqual(list(found), list(self.NAMES))
        for name, said in found.items():
            with self.subTest(name, device=device):
                self.assertRegex(said, (without or {}).get(name, r"^0 of \d+ words are wrong$"))
        return device

    def run_linux(self, executable: str, libraries: Path, **more: str) -> subprocess.CompletedProcess:
        return subprocess.run([executable], capture_output=True, text=True, timeout=300, env={**os.environ, "LD_LIBRARY_PATH": str(libraries), **more})

    @unittest.skipUnless(sys.platform == "darwin", "needs macOS")
    def test_metal(self):
        with tempfile.TemporaryDirectory() as folder:
            executable = self.built_here(Path(folder), "Metal")
            self.check(subprocess.run([executable], capture_output=True, text=True, timeout=300, env={**os.environ, "BTRC_GUI_BACKGROUND": "1"}))

    @unittest.skipUnless(sys.platform.startswith("linux"), "needs Linux with a Vulkan driver")
    def test_vulkan(self):
        loader = find_vulkan_loader()
        if loader is None:
            self.skipTest("found no Vulkan loader")
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            with cross_target_sdkroot("linux", tmp):
                executable = self.built_here(tmp, "Vulkan")
            for driver in (None, *filter(None, [find_lavapipe()])):
                with self.subTest(driver=driver or "this computer's"):
                    device = self.check(self.run_linux(executable, loader, **({"VK_DRIVER_FILES": driver} if driver else {})))
                    self.assertEqual("llvmpipe" in device, driver is not None, "another driver ran than the one asked for")

    @unittest.skipUnless(sys.platform.startswith("linux"), "needs Linux with an NVIDIA GPU")
    def test_cuda(self):
        driver = find_cuda_driver()
        if driver is None:
            self.skipTest("found no NVIDIA driver with CUDA")
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            with cross_target_sdkroot("linux", tmp):
                executable = self.built_here(tmp, "CUDA")
            self.check(self.run_linux(executable, driver))

    @unittest.skipUnless(sys.platform.startswith("linux"), "needs Linux with an NVIDIA GPU")
    def test_cuda_has_wider_atomic_numbers(self):
        """A Linux program needs each of its shaders for Vulkan too, which has no such numbers, so this one runs alone."""
        path, = self.built(self.package("Shaders", {"Wide.btrc": WIDE}), "ptx").outputs
        groups = 100
        made = gpu_devices.run("ptx", path, "Shaders_qWide_qwide", [bytes(16), bytes(8), bytes(4)], groups * 64)
        if made is None:
            self.skipTest("found no NVIDIA GPU with CUDA")
        whole, signed, sums = made
        self.assertEqual(struct.unpack("<2Q", whole), (5000000000 * 64 * groups, 63 << 33))
        self.assertEqual(struct.unpack("<q", signed), (-(63 << 33),))
        self.assertEqual(struct.unpack("<f", sums), (sum(range(64)) * 0.5 * groups,))

    @unittest.skipUnless(sys.platform == "win32" or sys.platform.startswith("linux"), "needs Windows, or Linux with Wine")
    def test_direct3d_12(self):
        if find_zig_bin() is None or (find_wine() is None and sys.platform != "win32"):
            self.skipTest("found no zig to link a Windows program with, or no Wine to run it")
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            self.program(tmp, "D3D12")
            ran = run_windows_program(build_d3d12_program(tmp, "SharedLive", self.main("D3D12")), tmp)
        self.check(ran, {} if REAL_WINDOWS else self.WINE_LACKS)


if __name__ == "__main__":
    unittest.main()
