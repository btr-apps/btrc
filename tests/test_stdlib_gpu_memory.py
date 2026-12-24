"""Memory of the GPU package: the allocator, the rings to and from the GPU, and the tiles of large pictures.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_stdlib_gpu_memory.py
"""

from __future__ import annotations

import unittest

from test_stdlib_gpu_xplat import run_gpu_app

# A device with `room` bytes, which notes every block that is open.
BLOCKS_SRC = """import Library.Core.Math.Random;
import Library.GPU.MemoryAllocator;

class Blocks implements IGpuBlockSource {
	i64 room;
	i64 opened = 0;
	i64 closed = 0;
	i64 mistakes = 0;
	Vector<i64> sizes = Vector<i64>();
	Vector<i32> kinds = Vector<i32>();

	Blocks(i64 maxBlocks, i64 room) {
		self.room = room;
		self.sizes.resize(maxBlocks, 0);
		self.kinds.resize(maxBlocks, -1);
	}

	public bool openBlock(i32 block, i32 kind, i64 bytes) {
		if (bytes > self.room) {
			return false;
		}
		self.mistakes += self.sizes[i64(block)] == 0 ? 0 : 1;
		self.room -= bytes;
		self.opened += 1;
		self.sizes[i64(block)] = bytes;
		self.kinds[i64(block)] = kind;
		return true;
	}

	@noThrow public void closeBlock(i32 block) {
		try {
			self.mistakes += self.sizes[i64(block)] == 0 ? 1 : 0;
			self.room += self.sizes[i64(block)];
			self.closed += 1;
			self.sizes[i64(block)] = 0;
			self.kinds[i64(block)] = -1;
		} catch (IError ignored) {}
	}

	i64 bytesOpen() {
		i64 sum = 0;
		for size in self.sizes {
			sum += size;
		}
		return sum;
	}
}
"""

ALLOCATOR_MODEL_SRC = BLOCKS_SRC + """
const i64 PAGE = 1024;
const i64 MOST = 64 << 20;
const i64 MAX_LIVE = 600;

/// The simple model: every resource that exists, in a list.
struct Live {
	GpuPlacement at;
	i32 kind;
	i64 size;
	GpuMemoryTiling tiling;

	Live(GpuPlacement at, i32 kind, i64 size, GpuMemoryTiling tiling) {
		self.at = at;
		self.kind = kind;
		self.size = size;
		self.tiling = tiling;
	}
}

/// The largest free stretch in the blocks of `kind`, looked for in the plainest way.
i64 largestGap(Blocks blocks, Vector<Live> live, i32 kind) {
	i64 best = 0;
	for (i64 b = 0; b < blocks.sizes.length; b += 1) {
		if (blocks.kinds[b] != kind) {
			continue;
		}
		i64 from = 0;
		while (from < blocks.sizes[b]) {
			// The next resource at or after `from`.
			i64 next = blocks.sizes[b];
			i64 end = blocks.sizes[b];
			for (i64 i = 0; i < live.length; i += 1) {
				Live one = live[i];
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

/// The sizes of buffers and textures: most are small, some large, and many are the same.
i64 anySize(RandomGenerator random) {
	i64 kind = random.nextRange(0, 10);
	if (kind < 4) {
		return random.nextRange(1, 5000);
	}
	if (kind < 7) {
		return i64(256) << random.nextRange(0, 14);
	}
	return kind < 9 ? random.nextRange(1, 3000000) : random.nextRange(1, 80 << 20);
}

void main() {
	Blocks blocks = Blocks(64, 1500 << 20);
	GpuMemoryAllocator memory = GpuMemoryAllocator(blocks, [MOST, 0, MOST / 4], PAGE, 64, MAX_LIVE);
	RandomGenerator random = SplitMix64(20261224);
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
	Vector<GpuPlacement> old = Vector<GpuPlacement>(16);
	for (i64 step = 0; step < 60000; step += 1) {
		// Fills up for a while, then empties for a while.
		i64 share = (step / 5000) % 2 == 0 ? 65 : 40;
		if (live.length < MAX_LIVE && (live.isEmpty || random.nextRange(0, 100) < share)) {
			i32 kind = random.nextBool() ? 0 : 2;
			i64 size = anySize(random);
			i64 alignment = i64(1) << random.nextRange(0, 17);
			GpuMemoryTiling tiling = random.nextBool() ? GpuMemoryTiling.Linear : GpuMemoryTiling.Optimal;
			bool wantsAlone = random.nextRange(0, 100) == 0;
			i64 opened = blocks.opened;
			i64 before = Runtime.allocationCount();
			GpuPlacement? found = memory.allocate(kind, size, alignment, tiling, wantsAlone);
			allocations += Runtime.allocationCount() - before;
			// A piece of this size must be found: the size with room to align it, rounded up to a size class.
			i64 enough = (size + 2 * Math.max(alignment, PAGE)) * 17 / 16 + 1;
			i64 most = kind == 0 ? MOST : MOST / 4;
			if ((found == null || blocks.opened > opened) && !wantsAlone && size <= most / 2 && largestGapBefore(blocks, live, kind, opened, found) >= enough) {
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
				for (i64 i = 0; i < live.length; i += 1) {
					Live one = live[i];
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
			live.push(Live(found, kind, size, tiling));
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
			for (i64 i = 0; i < live.length; i += 1) {
				used += live[i].size;
				own += live[i].at.isAlone ? live[i].size : 0;
			}
			GpuMemoryUse total = memory.total;
			bool right = total.usedBytes == used && total.aloneBytes == own && total.reservedBytes == blocks.bytesOpen() + own && total.resources == live.length;
			wrongSums += right && total.blocks == blocks.opened - blocks.closed + total.aloneBlocks ? 0 : 1;
		}
	}
	Console.print(f"{overlaps} overlap, {misaligned} misaligned, {sharedPages} share a page, {outside} outside, {wrongSums} wrong sums, {lost} lost, {freedTwice} freed twice, {blocks.mistakes} blocks mixed up");
	Console.print(f"{allocations} allocations, {placed > 25000} {alone > 100} {refused > 0} {blocks.opened > 10}");
	while (!live.isEmpty) {
		i64 i = random.nextRange(0, live.length);
		memory.free(live[i].at);
		live[i] = live[live.length - 1];
		live.pop();
	}
	GpuMemoryUse end = memory.total;
	Console.print(f"{end.resources} resources, {end.usedBytes} bytes, {end.freePieces} free pieces in {end.blocks} blocks");
	memory.trim();
	Console.print(f"{memory.total.reservedBytes} bytes from the device, {blocks.bytesOpen()} open");
}

/// The largest gap that was there before the last call, which may have opened a block.
i64 largestGapBefore(Blocks blocks, Vector<Live> live, i32 kind, i64 opened, GpuPlacement? found) {
	if (found == null || found.isAlone || blocks.opened == opened) {
		return largestGap(blocks, live, kind);
	}
	i64 b = i64(found.block);
	blocks.kinds[b] = -1;
	i64 gap = largestGap(blocks, live, kind);
	blocks.kinds[b] = kind;
	return gap;
}
"""

ALLOCATOR_CASES_SRC = BLOCKS_SRC + """
string shown(GpuPlacement? at) {
	return at == null ? "none" : (at.isAlone ? f"alone {at.size}" : f"{at.block}:{at.offset}");
}

void main() {
	i64 mb = 1 << 20;
	Console.print(f"{GpuMemoryAllocator.blockBytesFor(24 << 30) / mb} {GpuMemoryAllocator.blockBytesFor(256 * mb) / mb} {GpuMemoryAllocator.blockBytesFor(1000)}");

	// Each block is as large as all before it, up to the preferred size.
	Blocks blocks = Blocks(16, 1 << 40);
	GpuMemoryAllocator grows = GpuMemoryAllocator(blocks, [64 * mb]);
	for (i64 i = 0; i < 40; i += 1) {
		grows.allocate(0, 4 * mb);
	}
	Console.print(f"{blocks.sizes[0] / mb} {blocks.sizes[1] / mb} {blocks.sizes[2] / mb} {blocks.sizes[3] / mb} {blocks.sizes[4] / mb} {blocks.sizes[5] / mb} {blocks.sizes[6] / mb}");

	// A device that is short of memory gives a smaller block, then an empty one of another kind comes back first.
	Blocks few = Blocks(4, 12 * mb);
	GpuMemoryAllocator tight = GpuMemoryAllocator(few, [128 * mb, 128 * mb], 1, 4);
	GpuPlacement? first = tight.allocate(0, 3 * mb);
	GpuPlacement? second = tight.allocate(1, 3 * mb);
	GpuPlacement? none = tight.allocate(1, 6 * mb);
	Console.print(f"{shown(first)} of {few.sizes[0] / mb}, {shown(second)} of {few.sizes[1] / mb}, {shown(none)}");
	if (first != null) {
		tight.free(first);
	}
	Console.print(f"{tight.total.blocks} blocks, {shown(tight.allocate(1, 6 * mb))}, {tight.useOf(0).blocks} of kind 0");

	// Large ones and those that ask for it get their own memory, which counts as a block.
	GpuMemoryAllocator own = GpuMemoryAllocator(Blocks(3, 1 << 40), [mb], 1, 3, 4);
	GpuPlacement? big = own.allocate(0, 600000);
	GpuPlacement? asked = own.allocate(0, 100, 1, GpuMemoryTiling.Optimal, true);
	Console.print(f"{shown(big)}, {shown(asked)}, {shown(own.allocate(0, 100))}, {shown(own.allocate(0, 600000))}");
	GpuMemoryUse use = own.total;
	Console.print(f"{use.blocks} blocks, {use.aloneBlocks} alone, {use.wastedBytes} wasted, {use.largestFreeBytes} free in one piece");
	own.allocate(0, 100);
	try { own.allocate(0, 100); } catch (StateError e) { Console.print(e.message()); }

	try { own.allocate(1, 100); } catch (InvalidArgumentError e) { Console.print(e.message()); }
	try { own.allocate(0, 0); } catch (InvalidArgumentError e) { Console.print(e.message()); }
	try { own.allocate(0, 8, 24); } catch (InvalidArgumentError e) { Console.print(e.message()); }
	try { GpuMemoryAllocator(blocks, [100000]); } catch (InvalidArgumentError e) { Console.print(e.message()); }
}
"""


class MemoryAllocatorTests(unittest.TestCase):
    def test_blocks_grow_shrink_and_run_out(self):
        self.assertEqual(run_gpu_app("AllocatorCases", ALLOCATOR_CASES_SRC), [
            "256 32 65536",
            "4 4 8 16 32 64 64",
            "0:0 of 8, 1:0 of 4, none",
            "2 blocks, 2:0, 0 of kind 0",
            "alone 600000, alone 100, 0:0, none",
            "3 blocks, 2 alone, 65436 wasted, 65436 free in one piece",
            "GpuMemoryAllocator was made for 4 resources, and all of them exist",
            "there is no memory of kind 1",
            "can't place 0 bytes at a multiple of 1",
            "can't place 8 bytes at a multiple of 24",
            "a block of 100000 bytes isn't a power of two from 65536 to 70368744177664",
        ])

    def test_a_long_random_sequence_agrees_with_a_plain_list(self):
        self.assertEqual(run_gpu_app("AllocatorModel", ALLOCATOR_MODEL_SRC), [
            "0 overlap, 0 misaligned, 0 share a page, 0 outside, 0 wrong sums, 0 lost, 0 freed twice, 0 blocks mixed up",
            "0 allocations, true true true true",
            "0 resources, 0 bytes, 2 free pieces in 2 blocks",
            "0 bytes from the device, 0 open",
        ])


if __name__ == "__main__":
    unittest.main()
