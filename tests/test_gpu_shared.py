"""Memory that a workgroup shares, atomic numbers and the wait for a workgroup, on every target.

The CPU runs the threads of a workgroup in turn: what each thread keeps over a wait, a loop with a wait in it, and what
several workgroups add up on different cores have to be right there, compared with plain loops.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_gpu_shared.py
"""

import unittest
from pathlib import Path

from dxil_container import verify_dxil
from test_gpu import build, verify_metal_live, verify_spirv
from test_gpu_math import GpuCase

KERNELS = """
/// How often each number from 0 to 63 is there. `threads` is how many threads the call has in all.
@gpu(compute)
public void histogram(ReadBuffer<u32> values, ReadWriteBuffer<GpuAtomic<u32>> bins, u32 count, u32 threads) {
	@shared GpuAtomic<u32>[64] tally;
	for (u32 at = Gpu.globalId().x; at < count; at += threads) {
		tally[values[at] & 63].add(1);
	}
	Gpu.waitForWorkgroup();
	u32 bin = Gpu.localId().x;
	bins[bin].add(tally[bin].get());
}

/// The sum of each number and those before it in its block of 64.
@gpu(compute)
public void blockSums(ReadBuffer<u32> input, WriteBuffer<u32> output, u32 count) {
	@shared u32[64] tile;
	u32 i = Gpu.globalId().x;
	u32 me = Gpu.localId().x;
	if (i < count) {
		tile[me] = input[i];
	}
	Gpu.waitForWorkgroup();
	for (u32 step = 1; step < 64; step *= 2) {
		if ((me & step) != 0) {
			tile[me] += tile[(me & ~(step * 2 - 1)) + step - 1];
		}
		Gpu.waitForWorkgroup();
	}
	if (i < count) {
		output[i] = tile[me];
	}
}

/// Each operation on a number that all threads change, and what the threads got back, added up.
@gpu(compute, workgroup = [4, 2, 2])
public void operations(ReadWriteBuffer<GpuAtomic<u32>> whole, ReadWriteBuffer<GpuAtomic<i32>> signed) {
	@shared GpuAtomic<i32>[4] mine;
	i32 me = i32(Gpu.localId().x + Gpu.localId().y * 4 + Gpu.localId().z * 8);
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
	Gpu.waitForWorkgroup();
	if (me == 5) {
		signed[2].add(mine[0].get());
		signed[3].add(mine[1].get());
		signed[4].min(mine[2].get());
		signed[5].set(mine[3].get());
	}
}

struct Light {
	public f32x3 place;
	public f32 power;
}

/// Structures, vectors and matrices in shared memory, and loops of every kind around a wait.
@gpu(compute, workgroup = [8, 1, 1])
public void mixed(ReadBuffer<Light> lights, WriteBuffer<f32x4> output) {
	@shared Light[8] near;
	@shared f32x3x3[8] turns;
	const u32 me = Gpu.localId().x;
	var sum = f32x3(0.0, 0.0, 0.0);
	near[me] = lights[Gpu.globalId().x];
	f32 scale = near[me].power;
	turns[me] = f32x3x3(f32x3(scale, 0.0, 0.0), f32x3(0.0, scale, 0.0), f32x3(0.0, 0.0, scale));
	Gpu.waitForWorkgroup();
	u32 round = 0;
	while (round < 3) {
		u32 other = (me + round + 1) % 8;
		sum += turns[other] * near[other].place;
		{
			u32 again = other;
			Gpu.waitForWorkgroup();
			if (again == me) {
				sum = f32x3(0.0, 0.0, 0.0);
			}
		}
		near[me].power += 1.0;
		round += 1;
		Gpu.waitForWorkgroup();
	}
	do {
		near[me].place = near[me].place + f32x3(1.0, 0.0, 0.0);
		round -= 1;
		Gpu.waitForWorkgroup();
	} while (round > 0);
	output[Gpu.globalId().x] = f32x4(sum.x, sum.y, near[(me + 1) % 8].place.x, near[(me + 1) % 8].power);
}
"""

WIDE = """
/// Only the CPU and CUDA have these.
@gpu(compute)
public void wide(ReadWriteBuffer<GpuAtomic<u64>> whole, ReadWriteBuffer<GpuAtomic<i64>> signed, ReadWriteBuffer<GpuAtomic<f32>> sums) {
	@shared GpuAtomic<f32>[2] sum;
	u32 me = Gpu.localId().x;
	whole[0].add(5000000000);
	whole[1].max(u64(me) << 33);
	signed[0].min(-(i64(me) << 33));
	sum[0].add(f32(me) * 0.5);
	Gpu.waitForWorkgroup();
	if (sum[1].trySet(0.0, 1.0)) {
		sums[0].add(sum[0].get());
	}
}
"""

FAULTS = """
@gpu(compute) public void outside(ReadWriteBuffer<u32> output) {
	@shared u32[10] tile;
	tile[Gpu.localId().x] = 1;
	output[0] = tile[0];
}

@gpu(compute) public void apart(ReadWriteBuffer<u32> output) {
	for (u32 n = 0; n < Gpu.localId().x; n += 1) {
		Gpu.waitForWorkgroup();
	}
	output[0] = 1;
}

@gpu(compute) public void between(ReadWriteBuffer<GpuAtomic<u32>> output) {
	output[0].add(1);
}
"""

HOST = """
import Host.Faults;
import Host.Kernels;
import Host.Wide;
import Library.Core.Bytes.Bytes;
import Library.Core.Collections.Handle;
import Library.Core.Error;
import Library.Core.Gpu.{CpuShader, GpuArguments};
import Library.Core.MemoryRange;

public class Stored { public Stored() {} }

class NoTextures implements ICpuTextures {
	NoTextures() {}
	@send public u32x4 texel(i32 slot, CpuTexel kind, u32x3 at, u32 level) { return u32x4(0, 0, 0, 0); }
	@send public f32x4 filtered(i32 slot, i32 sampler, f32x3 at, i32 layer, f32 level) { return f32x4(0.0, 0.0, 0.0, 0.0); }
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
		made += f"{i32.wrap(at(bytes, n))} ";
	}
	return made;
}

void run(CpuRun cpu, GpuCall call, i32 groups, List<MemoryRange<u8>> slots) {
	for (i64 n = 0; n < slots.length; n += 1) {
		cpu.setMemory(i32(n), slots[n]);
	}
	if (let shader = GpuArguments.onCpu(call)) {
		cpu.dispatch(shader, groups, 1, 1);
	}
}

bool counts(CpuRun cpu, i64 count, i32 groups) {
	MemoryRange<u8> values = numbers(count, (i64 n) => u32((n * n + n / 7) % 1000));
	MemoryRange<u8> bins = numbers(64, (i64 n) => 0);
	ReadBuffer<u32> input = GpuArguments.buffer(Handle<Stored>());
	ReadWriteBuffer<u32> output = GpuArguments.buffer(Handle<Stored>());
	u32 threads = u32(groups) * 64;
	run(cpu, Gpu.call(histogram, input, output, u32(count), threads), groups,
		[values, bins, numbers(1, (i64 n) => u32(count)), numbers(1, (i64 n) => threads)]);
	List<u32> wanted = List.filled(64, 0);
	for (i64 n = 0; n < count; n += 1) {
		wanted[i64(at(values, n) & 63)] += 1;
	}
	bool right = true;
	for (i64 n = 0; n < 64; n += 1) {
		right = right && at(bins, n) == wanted[n];
	}
	return right;
}

bool sums(CpuRun cpu, i64 count) {
	MemoryRange<u8> values = numbers(count, (i64 n) => u32(n * 31 % 257));
	MemoryRange<u8> made = numbers(count, (i64 n) => 0);
	ReadWriteBuffer<u32> both = GpuArguments.buffer(Handle<Stored>());
	run(cpu, Gpu.call(blockSums, both, both, u32(count)), i32((count + 63) / 64), [values, made, numbers(1, (i64 n) => u32(count))]);
	bool right = true;
	u32 sum = 0;
	for (i64 n = 0; n < count; n += 1) {
		sum = (n % 64 == 0 ? u32(0) : sum) + at(values, n);
		right = right && at(made, n) == sum;
	}
	return right;
}

string fault(CpuRun cpu, GpuCall call, MemoryRange<u8> memory) {
	try {
		run(cpu, call, 1, [memory]);
	} catch (IError e) {
		return e.message();
	}
	return "none";
}

void main() {
	CpuRun cpu = CpuRun(NoTextures());
	Console.print(f"{counts(cpu, 100000, 40)} {counts(cpu, 63, 1)} {sums(cpu, 6400)} {sums(cpu, 1000)}");

	MemoryRange<u8> whole = numbers(9, (i64 n) => n == 1 || n == 2 || n == 4 ? U32_MAX : 0);
	MemoryRange<u8> signed = numbers(6, (i64 n) => n == 1 ? u32.wrap(-1000) : 0);
	ReadWriteBuffer<u32> some = GpuArguments.buffer(Handle<Stored>());
	run(cpu, Gpu.call(operations, GpuArguments.buffer(Handle<Stored>()), GpuArguments.buffer(Handle<Stored>())), 50, [whole, signed]);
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
	run(cpu, Gpu.call(mixed, GpuArguments.buffer(Handle<Stored>()), GpuArguments.buffer(Handle<Stored>())), 2, [lights, seen]);
	for (i64 n = 0; n < 16; n += 5) {
		Console.print(f"{Bytes.readF32LE(seen, n * 16)} {Bytes.readF32LE(seen, n * 16 + 4)} {Bytes.readF32LE(seen, n * 16 + 8)} {Bytes.readF32LE(seen, n * 16 + 12)}");
	}

	MemoryRange<u8> large = MemoryRange.allocate<u8>(16);
	MemoryRange<u8> low = MemoryRange.allocate<u8>(8);
	MemoryRange<u8> parts = MemoryRange.allocate<u8>(4);
	run(cpu, Gpu.call(wide, GpuArguments.buffer(Handle<Stored>()), GpuArguments.buffer(Handle<Stored>()), GpuArguments.buffer(Handle<Stored>())), 10, [large, low, parts]);
	Console.print(f"{Bytes.readU64LE(large, 0)} {Bytes.readU64LE(large, 8)} {i64.wrap(Bytes.readU64LE(low, 0))} {Bytes.readF32LE(parts, 0)}");

	Console.print(fault(cpu, Gpu.call(outside, some), large));
	Console.print(fault(cpu, Gpu.call(apart, some), large));
	Console.print(fault(cpu, Gpu.call(between, some), large.slice(1, 9)));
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
    def outputs(self, target: str, wide: bool = False) -> list[Path]:
        package = self.package("Shaders", {"Kernels.btrc": KERNELS, **({"Wide.btrc": WIDE} if wide else {})})
        return [Path(each) for each in self.built(package, target).outputs]

    def test_every_target_accepts_the_shaders(self):
        metal, = self.outputs("metal")
        verify_metal_live(str(metal), [f"Shaders_qKernels_q{name}" for name in ("histogram", "blockSums", "operations", "mixed")])
        wgsl, = self.outputs("wgsl")
        self.validate("wgsl", str(wgsl))
        spirv, = self.outputs("spirv")
        verify_spirv(spirv.read_bytes())
        self.validate("spirv", str(spirv))
        sizes = {"operations": (4, 2, 2), "mixed": (8, 1, 1)}
        for path in self.outputs("dxil"):
            verify_dxil(path.read_bytes(), sizes.get(path.name.split(".")[-2], (64, 1, 1)))
        ptx = self.outputs("ptx", wide=True)
        self.assertEqual(len(ptx), 5)
        for path in ptx:
            self.validate("ptx", str(path))

    def test_the_cpu_gives_what_plain_loops_give(self):
        files = {"Kernels.btrc": KERNELS, "Wide.btrc": WIDE, "Faults.btrc": FAULTS, "Main.btrc": HOST}
        lines = [each.strip() for each in self.printed(self.package("Host", files))]
        self.assertEqual(lines[0], "true true true true")
        ones = 2 ** 16 - 1
        self.assertEqual(lines[1], f"{50 * 120} {2 ** 32 - 1 - 50 * 16} 7 22 {2 ** 32 - 1 - ones} {ones} 0 true 1")
        self.assertEqual(lines[2], f"-15 -85 {50 * 136} {50 * -120} -15 15")
        self.assertEqual(lines[3:7], loop_of_lights())
        self.assertEqual(lines[7], f"{640 * 5000000000} {63 << 33} {-(63 << 33)} {10 * 1008}")
        self.assertEqual(lines[8:], [
            "index 10 out of range for length 10",
            "some threads of a workgroup left a loop in which the others wait for them",
            "the memory of a GpuAtomic has to start at a multiple of its size"])

    def test_a_target_without_an_atomic_type_names_itself(self):
        for target in ("metal", "wgsl", "spirv", "dxil"):
            found = build(self.package("Shaders", {"Wide.btrc": WIDE}), self.store, target=target).diagnostics
            self.assertTrue(found and all("error E0143" in each and f"'{target}'" in each for each in found), found)

    def test_what_only_some_threads_reach_is_an_error(self):
        """The rules hold on every target, so a build for any of them says it."""
        share, wait = "@shared u32[4] tile;", "Gpu.waitForWorkgroup();"
        wrong = {
            f"if (n > 0) {{ {wait} }}": "E0149: 'Gpu.waitForWorkgroup' is for the body of a compute function or a loop there",
            f"for (u32 i = 0; i < 4; i += 1) {{ {share} }}": "E0149: '@shared' is for the body of a compute function,",
            f"{share} if (n > 0) {{ return; }}": "E0149: a whole workgroup runs this function together, so no thread can return early",
            f"for (u32 i = 0; i < 4; i += 1) {{ if (i > n) {{ break; }} {wait} }}": "E0149: threads wait for each other in this loop",
            f"{wait} n += 1;": "E0149: a whole workgroup runs this function together, so it can't assign to its parameter 'n'",
            "@shared f32x3[1025] tile;": "E0103: a workgroup shares 16400 bytes here, and 16384 is the most",
            "@shared u32[4000] tile; @shared f32[97] other;": "E0103: a workgroup shares 16388 bytes here",
            "var one = bins[0];": "E0108",
            "bins[0] = bins[1];": "E0108",
            "bins[0].increase(1);": "E0101: 'GpuAtomic<u32>' has no member 'increase'",
            "bins[0].add(1.5);": "E0105",
        }
        for body, message in wrong.items():
            with self.subTest(body):
                text = f"@gpu(compute) void wrong(ReadWriteBuffer<GpuAtomic<u32>> bins, u32 n) {{\n\t{body}\n}}\n"
                found = build(self.package("Shaders", {"Kernels.btrc": text}), self.store, target="wgsl").diagnostics
                self.assertTrue(found and message in found[0], found)
        text = f"void helper() {{\n\t{wait}\n}}\n\n@gpu(compute) void calls(ReadWriteBuffer<u32> output) {{\n\thelper();\n}}\n"
        found = build(self.package("Shaders", {"Kernels.btrc": text}), self.store, target="wgsl").diagnostics
        self.assertTrue(found and "Kernels.btrc:2:2: error E0149" in found[0], found)


if __name__ == "__main__":
    unittest.main()
