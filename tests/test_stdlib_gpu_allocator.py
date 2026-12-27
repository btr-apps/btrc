"""The allocator that places GPU resources in blocks of device memory, without a device and with more of them than 65,536 on real ones.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_stdlib_gpu_allocator.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from gpu_expected import needs_gpu, no_gpu
from test_stdlib_gpu_vk_d3d12 import build_d3d12_program, find_wine, find_zig_bin, run_windows_program
from test_stdlib_gpu_xplat import LANGUAGE, build, cross_target_sdkroot, find_vulkan_loader, gpu_app_store, make_gpu_app, run_gpu_app

# A device with `room` bytes, which notes every block that is open.
BLOCKS_SRC = """import Library.Core.Math.Random;
import Library.GPU.MemoryAllocator;

class Blocks implements IGPUBlockSource {
	i64 room;
	i64 bytesOpen = 0;
	i64 opened = 0;
	i64 closed = 0;
	i64 mistakes = 0;
	bool lost = false;
	Vector<i64> sizes = Vector<i64>();
	Vector<i32> kinds = Vector<i32>();

	Blocks(i64 maxBlocks, i64 room) {
		self.room = room;
		self.sizes.resize(maxBlocks, 0);
		self.kinds.resize(maxBlocks, -1);
	}

	public bool openBlock(i32 block, i32 kind, i64 bytes) {
		if (self.lost) {
			throw StateError("the device was lost");
		}
		if (bytes > self.room) {
			return false;
		}
		self.mistakes += self.sizes[i64(block)] == 0 ? 0 : 1;
		self.room -= bytes;
		self.bytesOpen += bytes;
		self.opened += 1;
		self.sizes[i64(block)] = bytes;
		self.kinds[i64(block)] = kind;
		return true;
	}

	@noThrow public void closeBlock(i32 block) {
		try {
			self.mistakes += self.sizes[i64(block)] == 0 ? 1 : 0;
			self.room += self.sizes[i64(block)];
			self.bytesOpen -= self.sizes[i64(block)];
			self.closed += 1;
			self.sizes[i64(block)] = 0;
		} catch (IError ignored) {}
	}
}
"""

ALLOCATOR_MODEL_SRC = BLOCKS_SRC + """
import Library.Core.Memory.Runtime;
const i64 PAGE = 1024;
const i64 MOST = 64 << 20;
const i64 MAX_LIVE = 600;

/// The simple model: every resource that exists, in a list.
struct Live {
	GPUPlacement at;
	i64 size;
	GPUMemoryTiling tiling;

	Live(GPUPlacement at, i64 size, GPUMemoryTiling tiling) {
		self.at = at;
		self.size = size;
		self.tiling = tiling;
	}
}

/// The largest free stretch in the blocks of `kind` but `except`, looked for in the plainest way.
i64 largestGap(Blocks blocks, Vector<Live> live, i32 kind, i64 except) {
	i64 best = 0;
	for (i64 b = 0; b < blocks.sizes.length; b += 1) {
		i64 size = blocks.kinds[b] == kind && b != except ? blocks.sizes[b] : 0;
		i64 from = 0;
		while (from < size) {
			// The next resource at or after `from`.
			i64 next = size;
			i64 end = size;
			for one in live {
				if (i64(one.at.block) == b && one.at.offset >= from && one.at.offset < next) {
					next = one.at.offset;
					end = one.at.offset + one.size;
				}
			}
			best = Math.max(best, next - from);
			from = end;
		}
	}
	return best;
}

/// The sizes of buffers and textures: as many small ones as large ones, and half of them the same as others.
i64 anySize(Random random) {
	i64 most = i64(1) << random.nextRange(8, 28);
	return random.nextBool() ? most / 2 : random.nextRange(1, most);
}

void main() {
	Blocks blocks = Blocks(64, 1500 << 20);
	GPUMemoryAllocator memory = GPUMemoryAllocator(blocks, [MOST, 0, MOST / 4], PAGE, 64);
	Random random = Random(20261224);
	Vector<Live> live = Vector<Live>(MAX_LIVE);
	i64 overlaps = 0;
	i64 misaligned = 0;
	i64 sharedPages = 0;
	i64 outside = 0;
	i64 wrongSums = 0;
	i64 lost = 0;
	i64 refused = 0;
	i64 alone = 0;
	i64 placed = 0;
	i64 allocations = 0;
	i64 freedTwice = 0;
	Vector<GPUPlacement> old = Vector<GPUPlacement>(16);
	for (i64 step = 0; step < 60000; step += 1) {
		// Fills up for a while, then empties for a while.
		i64 share = (step / 5000) % 2 == 0 ? 65 : 40;
		if (live.length < MAX_LIVE && (live.isEmpty || random.nextRange(0, 100) < share)) {
			i32 kind = random.nextBool() ? 0 : 2;
			i64 size = anySize(random);
			i64 alignment = i64(1) << random.nextRange(0, 17);
			GPUMemoryTiling tiling = random.nextBool() ? GPUMemoryTiling.Linear : GPUMemoryTiling.Optimal;
			bool wantsAlone = random.nextRange(0, 100) == 0;
			i64 opened = blocks.opened;
			i64 before = Runtime.allocationCount();
			GPUPlacement? found = memory.allocate(kind, size, alignment, tiling, wantsAlone);
			allocations += Runtime.allocationCount() - before;
			// A piece of this size must be found: the size with room to align it, rounded up to a size class.
			i64 enough = (size + 2 * Math.max(alignment, PAGE)) * 17 / 16 + 1;
			i64 most = kind == 0 ? MOST : MOST / 4;
			if ((found == null || blocks.opened > opened) && !wantsAlone && size <= most / 2 && largestGap(blocks, live, kind, found == null ? -1 : i64(found.block)) >= enough) {
				lost += 1;
			}
			if (found == null) {
				refused += 1;
				continue;
			}
			placed += 1;
			if (found.isAlone) {
				alone += 1;
				outside += wantsAlone || size > most / 2 ? 0 : 1;
			} else {
				i64 b = i64(found.block);
				outside += found.offset >= 0 && found.offset + size <= blocks.sizes[b] && blocks.kinds[b] == kind ? 0 : 1;
				misaligned += found.offset % alignment == 0 ? 0 : 1;
				for one in live {
					if (one.at.block != found.block) {
						continue;
					}
					bool above = found.offset >= one.at.offset + one.size;
					overlaps += above || found.offset + size <= one.at.offset ? 0 : 1;
					if (one.tiling != tiling) {
						i64 low = above ? one.at.offset + one.size - 1 : found.offset + size - 1;
						i64 high = above ? found.offset : one.at.offset;
						sharedPages += low / PAGE == high / PAGE ? 1 : 0;
					}
				}
			}
			live.push(Live(found, size, tiling));
		} else {
			i64 i = random.nextRange(0, live.length);
			Live one = live[i];
			live[i] = live[live.length - 1];
			live.pop();
			i64 before = Runtime.allocationCount();
			outside += memory.free(one.at) ? 0 : 1;
			allocations += Runtime.allocationCount() - before;
			// Something else may be there by the time an old placement is freed again.
			if (old.length < 16) {
				old.push(one.at);
			} else {
				i64 at = random.nextRange(0, 16);
				freedTwice += memory.free(one.at) || memory.free(old[at]) ? 1 : 0;
				old[at] = one.at;
			}
		}
		if (step % 50 == 0) {
			i64 used = 0;
			i64 own = 0;
			for one in live {
				used += one.size;
				own += one.at.isAlone ? one.size : 0;
			}
			GPUMemoryUse total = memory.total;
			bool right = total.usedBytes == used && total.aloneBytes == own && total.reservedBytes == blocks.bytesOpen + own && total.resources == live.length;
			wrongSums += right && total.blocks == blocks.opened - blocks.closed + total.aloneBlocks ? 0 : 1;
		}
	}
	Console.print(f"{overlaps} overlap, {misaligned} misaligned, {sharedPages} share a page, {outside} outside, {wrongSums} wrong sums, {lost} lost, {freedTwice} freed twice, {blocks.mistakes} blocks mixed up, {allocations} allocations, {placed > 25000} {alone > 100} {refused > 0} {blocks.opened > 10}");
	for one in live {
		memory.free(one.at);
	}
	Console.print(f"{memory.total.resources} resources, {memory.total.usedBytes} bytes, {memory.total.freePieces} free pieces in {memory.total.blocks} blocks");
	memory.trim();
	Console.print(f"{memory.total.reservedBytes} bytes from the device, {blocks.bytesOpen} open");
}
"""

ALLOCATOR_CASES_SRC = BLOCKS_SRC + """
string shown(GPUPlacement? at) {
	return at == null ? "none" : (at.isAlone ? f"alone {at.size}" : f"{at.block}:{at.offset}");
}

void main() {
	i64 mb = 1 << 20;
	Console.print(f"{GPUMemoryAllocator.blockBytesFor(24 << 30) / mb} {GPUMemoryAllocator.blockBytesFor(256 * mb) / mb} {GPUMemoryAllocator.blockBytesFor(1000)}");

	// Each block is as large as all before it, up to the preferred size.
	Blocks blocks = Blocks(16, 1 << 40);
	GPUMemoryAllocator grows = GPUMemoryAllocator(blocks, [64 * mb]);
	for (i64 i = 0; i < 48; i += 1) {
		grows.allocate(0, 4 * mb);
	}
	Console.print(f"{blocks.sizes[0] / mb} {blocks.sizes[1] / mb} {blocks.sizes[2] / mb} {blocks.sizes[3] / mb} {blocks.sizes[4] / mb} {blocks.sizes[5] / mb} {blocks.sizes[6] / mb}");

	// The seven blocks are full. A failure of the device goes to the caller, and the number of the block is used again.
	blocks.lost = true;
	try { grows.allocate(0, 4 * mb); } catch (StateError e) { Console.print(f"{e.message()}, {grows.total.resources} in {grows.total.blocks} blocks"); }
	blocks.lost = false;
	Console.print(shown(grows.allocate(0, 4 * mb)));

	// A device that is short of memory gives a smaller block, then an empty one of another kind comes back first.
	Blocks few = Blocks(4, 12 * mb);
	GPUMemoryAllocator tight = GPUMemoryAllocator(few, [128 * mb, 128 * mb], 1, 4);
	GPUPlacement? first = tight.allocate(0, 3 * mb);
	GPUPlacement? second = tight.allocate(1, 3 * mb);
	GPUPlacement? none = tight.allocate(1, 6 * mb);
	Console.print(f"{shown(first)} of {few.sizes[0] / mb}, {shown(second)} of {few.sizes[1] / mb}, {shown(none)}");
	if (first != null) {
		tight.free(first);
	}
	Console.print(f"{tight.total.blocks} blocks, {shown(tight.allocate(1, 6 * mb))}, {tight.useOf(0).blocks} of kind 0");

	// Large ones and those that ask for it get their own memory, which counts as a block.
	GPUMemoryAllocator own = GPUMemoryAllocator(Blocks(3, 1 << 40), [mb], 1, 3);
	GPUPlacement? big = own.allocate(0, 600000);
	GPUPlacement? asked = own.allocate(0, 100, 1, GPUMemoryTiling.Optimal, true);
	Console.print(f"{shown(big)}, {shown(asked)}, {shown(own.allocate(0, 100))}, {shown(own.allocate(0, 600000))}");
	GPUMemoryUse use = own.total;
	Console.print(f"{use.blocks} blocks, {use.aloneBlocks} alone, {use.wastedBytes} wasted, {use.largestFreeBytes} free in one piece");

	// Any number of resources: each gets a place of its own, and all of them come back.
	Blocks many = Blocks(64, 1 << 40);
	GPUMemoryAllocator crowd = GPUMemoryAllocator(many, [256 * mb]);
	Vector<GPUPlacement> places = [];
	i64 wrong = 0;
	for (i64 i = 0; i < 200000; i += 1) {
		GPUPlacement? at = crowd.allocate(0, 4096, 4096);
		if (at != null) {
			GPUPlacement? last = places.last();
			wrong += last != null && last.block == at.block && last.offset + 4096 > at.offset ? 1 : 0;
			places.push(at);
		}
	}
	Console.print(f"{crowd.total.resources} resources in {crowd.total.blocks} blocks, {wrong} over the one before");
	// Every other one first, so that the pieces are as many as they can be.
	for (i64 i = 0; i < places.length; i += 2) {
		crowd.free(places[i]);
	}
	Console.print(f"{crowd.total.resources} resources, {crowd.total.freePieces} free pieces");
	for (i64 i = 1; i < places.length; i += 2) {
		crowd.free(places[i]);
	}
	crowd.trim();
	Console.print(f"{crowd.total.resources} resources, {crowd.total.reservedBytes} bytes from the device");

	try { own.allocate(1, 100); } catch (InvalidArgumentError e) { Console.print(e.message()); }
	try { own.allocate(0, 8, 24); } catch (InvalidArgumentError e) { Console.print(e.message()); }
	try { GPUMemoryAllocator(blocks, [100000]); } catch (InvalidArgumentError e) { Console.print(e.message()); }
}
"""

MANY_SRC = """import Library.Core.MemoryRange;
import Library.GPU.{CommandEncoder, Device, Format, NativeDevice, Settings};

const i64 COUNT = 70000;

class Small {
	GPUBuffer buffer;
	GPUTexture texture;

	Small(GPUDevice dev) {
		self.buffer = dev.createBuffer(16, BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST);
		self.texture = dev.createTexture(2, 2, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_COPY_SRC | TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_SAMPLED);
	}
}

/// Many small buffers and textures at once. The last ones have to work like the first.
void main() {
	GPUDevice dev = openNativeDevice(); try {
		Console.print(f"on {dev.adapterInfo.name}");
		Vector<Small> all = Vector<Small>(COUNT);
		try {
			Vector<u8> four = [1, 2, 3, 4];
			MemoryRange<u8> some = four.memoryRange();
			for (i64 i = 0; i < COUNT; i += 1) {
				all.push(Small(dev));
			}
			i64 wrong = 0;
			for i in [i64(0), 65535, 65536, COUNT - 1] {
				Small one = all[i];
				one.buffer.writeBytes(4, some);
				GPUCommandEncoder encoder = dev.createCommandEncoder();
				encoder.copyBufferToTexture(BufferRows(one.buffer.id, 4, 256), TextureRegion(one.texture.id, 1, 1, 1, 1));
				dev.queue.submit(encoder.finish());
				MemoryRange<u8> read = one.texture.readMipBytes();
				i64 at = one.texture.mipRowPitch(0) + 4;
				wrong += read[at] == 1 && read[at + 3] == 4 && read[0] == 0 ? 0 : 1;
			}
			Console.print(f"{all.length} buffers and textures, {wrong} wrong");
		} finally {
			for each in all {
				each.buffer.close();
				each.texture.close();
			}
		}
	} finally { dev.close(); }
}
"""


class ManyResources(unittest.TestCase):
    """70,000 buffers and as many textures at a time on a real device."""

    def check(self, ran: subprocess.CompletedProcess) -> None:
        needs_gpu(ran)
        self.assertEqual((ran.returncode, ran.stderr), (0, ""), ran.stdout)
        device, *lines = ran.stdout.splitlines()
        print(device, file=sys.stderr)
        self.assertEqual(lines, ["70000 buffers and textures, 0 wrong"], device)

    @unittest.skipUnless(sys.platform.startswith("linux"), "needs Linux with a Vulkan driver")
    def test_vulkan(self):
        if (loader := find_vulkan_loader()) is None:
            no_gpu("vulkan", "found no Vulkan loader")
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            with cross_target_sdkroot("linux", tmp):
                made = build.build(make_gpu_app(tmp, "Many", MANY_SRC), gpu_app_store(), jobs=4, language=LANGUAGE)
            self.assertEqual(made.diagnostics, [])
            self.check(subprocess.run([str(made.executable)], capture_output=True, text=True, timeout=300, env={**os.environ, "LD_LIBRARY_PATH": str(loader)}))

    @unittest.skipUnless(sys.platform == "win32" or sys.platform.startswith("linux"), "needs Windows, or Linux with Wine")
    def test_direct3d_12(self):
        if find_zig_bin() is None or (find_wine() is None and sys.platform != "win32"):
            no_gpu("d3d12", "found no zig to link a Windows program with, or no Wine to run it")
        with tempfile.TemporaryDirectory() as folder:
            tmp = Path(folder)
            self.check(run_windows_program(build_d3d12_program(tmp, "Many", MANY_SRC), tmp))


class GpuAllocatorTests(unittest.TestCase):
    def test_blocks_grow_shrink_and_run_out(self):
        self.assertEqual(run_gpu_app("AllocatorCases", ALLOCATOR_CASES_SRC), [
            "256 32 65536",
            "4 4 8 16 32 64 64",
            "the device was lost, 48 in 7 blocks", "7:0",
            "0:0 of 8, 1:0 of 4, none", "2 blocks, 2:0, 0 of kind 0",
            "alone 600000, alone 100, 0:0, none",
            "3 blocks, 2 alone, 65436 wasted, 65436 free in one piece",
            "200000 resources in 8 blocks, 0 over the one before", "100000 resources, 100001 free pieces",
            "0 resources, 0 bytes from the device",
            "there is no memory of kind 1",
            "can't place 8 bytes at a multiple of 24",
            "a block of 100000 bytes isn't a power of two from 65536 to 70368744177664",
        ])

    def test_a_long_random_sequence_agrees_with_a_plain_list(self):
        self.assertEqual(run_gpu_app("AllocatorModel", ALLOCATOR_MODEL_SRC), [
            "0 overlap, 0 misaligned, 0 share a page, 0 outside, 0 wrong sums, 0 lost, 0 freed twice, 0 blocks mixed up, 0 allocations, true true true true",
            "0 resources, 0 bytes, 2 free pieces in 2 blocks",
            "0 bytes from the device, 0 open",
        ])


if __name__ == "__main__":
    unittest.main()
