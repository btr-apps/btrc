"""Memory of the GPU package: the allocator, the rings to and from the GPU, and the tiles of large pictures.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_stdlib_gpu_memory.py
"""

from __future__ import annotations

import os
import sys
import unittest

from test_stdlib_gpu_xplat import run_gpu_app

# A device with `room` bytes, which notes every block that is open.
BLOCKS_SRC = """import Library.Core.Math.Random;
import Library.GPU.MemoryAllocator;

class Blocks implements IGpuBlockSource {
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
const i64 PAGE = 1024;
const i64 MOST = 64 << 20;
const i64 MAX_LIVE = 600;

/// The simple model: every resource that exists, in a list.
struct Live {
	GpuPlacement at;
	i64 size;
	GpuMemoryTiling tiling;

	Live(GpuPlacement at, i64 size, GpuMemoryTiling tiling) {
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
i64 anySize(RandomGenerator random) {
	i64 most = i64(1) << random.nextRange(8, 28);
	return random.nextBool() ? most / 2 : random.nextRange(1, most);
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
			GpuMemoryUse total = memory.total;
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
string shown(GpuPlacement? at) {
	return at == null ? "none" : (at.isAlone ? f"alone {at.size}" : f"{at.block}:{at.offset}");
}

void main() {
	i64 mb = 1 << 20;
	Console.print(f"{GpuMemoryAllocator.blockBytesFor(24 << 30) / mb} {GpuMemoryAllocator.blockBytesFor(256 * mb) / mb} {GpuMemoryAllocator.blockBytesFor(1000)}");

	// Each block is as large as all before it, up to the preferred size.
	Blocks blocks = Blocks(16, 1 << 40);
	GpuMemoryAllocator grows = GpuMemoryAllocator(blocks, [64 * mb]);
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
	try { own.allocate(0, 8, 24); } catch (InvalidArgumentError e) { Console.print(e.message()); }
	try { GpuMemoryAllocator(blocks, [100000]); } catch (InvalidArgumentError e) { Console.print(e.message()); }
}
"""

# A device that has finished nothing until the test says so, and on which waiting is an error.
SLOW_GPU_SRC = """import Library.Core.Atomic;
import Library.Core.Math.Random;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.GPU.PipelineState;
import Library.GPU.ReadbackRing;
import Library.GPU.SoftwareBackend;
import Library.GPU.TilePyramid;
import Library.GPU.TileStore;
import Library.GPU.UploadRing;
import Library.System.Clock;
import Library.System.Sync;
import Library.System.WorkScheduler;

class SlowGpu extends SoftwareGpuBackend {
	public i64 done = 0;
	public i64 submitAllocations = 0;

	public SlowGpu() { super(); }
	public override i64 pollCompletedFence() { return self.done; }
	public override void waitForFence(i64 ticket) { throw StateError("the frame waited for the GPU"); }

	/// Makes the GPU `behind` submissions late, but never undoes what it has finished.
	void follow(GpuDevice dev, i64 behind) {
		self.done = Math.max(self.done, dev.queue.fence.submittedValue - behind);
		dev.queue.poll();
	}

	/// Submits what `enc` has. The queue allocates for that, which is counted here.
	i64 submit(GpuDevice dev, GpuCommandEncoder enc, GpuCommandBuffer cmd) {
		enc.finishInto(cmd);
		i64 before = Runtime.allocationCount();
		i64 ticket = dev.queue.submit(cmd);
		self.submitAllocations += Runtime.allocationCount() - before;
		return ticket;
	}

	GpuDevice open() {
		return GpuDevice.create(self, GpuAdapterInfo("slow", "test", GpuBackendKind.Software, true, true, GpuLimits()));
	}
}

MemoryRange<u8> filled(i64 length, u8 value) {
	MemoryRange<u8> out = MemoryRange.allocate<u8>(length);
	out.fill(value);
	return out;
}
"""

TILE_SRC = """
/// The colour of the picture at a point, from which each stage of each tile is made.
@send u8 colourAt(i64 x, i64 y) {
	return u8(((x >> 3) * 7 + (y >> 3) * 13 + ((x >> 9) ^ (y >> 9)) * 31) & 255);
}

/// Texels of 16 x 16 tiles: each has the colour of the picture at the middle of the area that it stands for.
@send void paint(TileKey tile, TileLodState stage, MemoryRange<u8> into) {
	i32 mip = tileMipLevel(stage);
	i64 side = i64(16) >> mip;
	i64 step = i64(1) << (tile.level + mip);
	for (i64 y = 0; y < side; y += 1) {
		for (i64 x = 0; x < side; x += 1) {
			into[y * side + x] = colourAt((i64(tile.x) * side + x) * step + step / 2, (i64(tile.y) * side + y) * step + step / 2);
		}
	}
}

/// One frame of a picture on `w` x `h` screen pixels.
void frame(GpuDevice dev, TilePyramid pic, f64 x, f64 y, f64 w, f64 h, f64 scale) {
	GpuCommandEncoder enc = dev.createCommandEncoder("picture");
	pic.show(enc, x, y, w, h, scale);
	pic.endFrame(dev.queue.submit(enc.finish()));
	Clock.sleepMillis(1);
}

/// How many parts show wrong texels, or leave a gap, for a view of `w` x `h` screen pixels.
i64 wrongParts(TilePyramid pic, TileStore store, f64 x, f64 y, f64 w, f64 h, f64 scale, f64 pictureSide) {
	i64 wrong = 0;
	f64 area = 0.0;
	Vector<f64> points = [0.09, 0.53, 0.91];
	for (i64 i = 0; i < pic.drawCount; i += 1) {
		TileDraw part = pic.drawAt(i);
		area += Math.max(Math.min(f64(part.x + part.width), w) - Math.max(f64(part.x), 0.0), 0.0) * Math.max(Math.min(f64(part.y + part.height), h) - Math.max(f64(part.y), 0.0), 0.0);
		MemoryRange<u8> texels = store.texture.readMipBytes(part.mipLevel, part.layer);
		i64 side = i64(16) >> part.mipLevel;
		i64 pitch = texels.length / side;
		for along in points {
			// A point of the part that isn't on the edge of a texel, in the texture and in the picture.
			i64 tx = i64((f64(part.u0) + f64(part.u1 - part.u0) * along) * f64(side));
			i64 ty = i64((f64(part.v0) + f64(part.v1 - part.v0) * along) * f64(side));
			// The picture's pixels in a texel, and the middle of this one.
			f64 step = f64(part.width) / scale / (f64(part.u1 - part.u0) * f64(side));
			f64 px = x + (f64(part.x) + f64(part.width) * along) / scale;
			f64 py = y + (f64(part.y) + f64(part.height) * along) / scale;
			i64 unit = Math.max(i64(step + 0.5), 1);
			i64 mx = i64(px) / unit * unit + unit / 2;
			i64 my = i64(py) / unit * unit + unit / 2;
			wrong += texels[ty * pitch + tx] == colourAt(mx, my) ? 0 : 1;
		}
	}
	f64 seenW = Math.max(Math.min(x + w / scale, pictureSide) - Math.max(x, 0.0), 0.0) * scale;
	f64 seenH = Math.max(Math.min(y + h / scale, pictureSide) - Math.max(y, 0.0), 0.0) * scale;
	return pic.drawCount == 0 ? 0 : wrong + (Math.abs(area - seenW * seenH) > 0.01 * w * h ? 1 : 0);
}
"""

UPLOAD_MODEL_SRC = SLOW_GPU_SRC + """
void main() {
	SlowGpu gpu = SlowGpu();
	GpuDevice dev = gpu.open(); try {
	GpuBuffer dst = dev.createBuffer(32768, BUFFER_USAGE_COPY_DST); try {
		UploadRing ring = UploadRing.forDevice(dev, 65536, 24576, 4, 8);
		RandomGenerator random = SplitMix64(7);
		GpuCommandEncoder enc = dev.createCommandEncoder("uploads");
		GpuCommandBuffer cmd = GpuCommandBuffer.empty("uploads");
		MemoryRange<u8> bytes = MemoryRange.allocate<u8>(24576);
		// The GPU reads the bytes of the ring between `from` and `to` until it has finished `until`.
		Vector<i64> from = Vector<i64>(100000);
		Vector<i64> to = Vector<i64>(100000);
		Vector<i64> until = Vector<i64>(100000);
		i64 oldest = 0;
		i64 handedOutEarly = 0;
		i64 full = 0;
		i64 noFrame = 0;
		i64 slices = 0;
		i64 cancelled = 0;
		i64 before = 0;
		for (i64 f = 0; f < 4000; f += 1) {
			if (f == 500) {
				before = Runtime.allocationCount() - gpu.submitAllocations;
			}
			// The GPU is up to six submissions behind.
			gpu.follow(dev, random.nextRange(0, 7));
			while (oldest < until.length && until[oldest] <= gpu.done) {
				oldest += 1;
			}
			enc.reset();
			if (!ring.tryBeginFrame()) {
				noFrame += 1;
				gpu.submit(dev, enc, cmd);
				continue;
			}
			i64 first = until.length;
			i64 count = random.nextRange(0, 6);
			for (i64 i = 0; i < count; i += 1) {
				i64 size = random.nextRange(1, 3000) * 4;
				UploadSlice? slice = ring.slice(size, i64(4) << random.nextRange(0, 8));
				if (slice == null) {
					full += 1;
					continue;
				}
				slices += 1;
				for (i64 b = oldest; b < until.length; b += 1) {
					handedOutEarly += until[b] > gpu.done && slice.offset < to[b] && from[b] < slice.offset + size ? 1 : 0;
				}
				slice.write(0, bytes, 0, size);
				slice.copyToBuffer(enc, dst);
				from.push(slice.offset);
				to.push(slice.offset + size);
				until.push(I64_MAX);
			}
			// One encoder in ten is dropped, so the GPU never reads its bytes. For another, presenting fails after the work was
			// submitted, so the program has no ticket.
			i64 outcome = random.nextRange(0, 10);
			i64 ticket = outcome == 0 ? 0 : gpu.submit(dev, enc, cmd);
			if (outcome < 2) {
				ring.cancelFrame();
				cancelled += 1;
			} else {
				ring.endFrame(ticket);
			}
			for (i64 b = first; b < until.length; b += 1) {
				until[b] = ticket;
			}
		}
		i64 allocations = Runtime.allocationCount() - gpu.submitAllocations - before;
		Console.print(f"{handedOutEarly} handed out early, {allocations} allocations, {slices > 3000} {full > 100} {noFrame > 10} {cancelled > 200}");
		// When the GPU has caught up, a whole frame fits.
		gpu.follow(dev, 0);
		ring.beginFrame();
		Console.print(f"{ring.usedBytes} in use, {ring.slice(24576) != null}");
	} finally { dst.close(); } } finally { dev.close(); }
}
"""

RING_CASES_SRC = "import Library.GPU.NativeDevice;\n" + SLOW_GPU_SRC + TILE_SRC + """
i64 submitEmpty(GpuDevice dev) {
	return dev.queue.submit(dev.createCommandEncoder().finish());
}

void uploads() {
	SlowGpu gpu = SlowGpu();
	GpuDevice dev = gpu.open(); try {
	GpuBuffer dst = dev.createBuffer(1024, BUFFER_USAGE_COPY_DST | BUFFER_USAGE_COPY_SRC); try {
		UploadRing ring = UploadRing.forDevice(dev, 2048, 1024, 2);
		MemoryRange<u8> half = filled(512, 1);
		GpuCommandEncoder enc = dev.createCommandEncoder();
		try { ring.uploadToBuffer(enc, dst, 0, half); Console.print("no frame: accepted"); } catch (IError e) { Console.print(f"no frame: {e.message()}"); }
		ring.beginFrame();
		try { ring.uploadToBuffer(enc, dst, 0, filled(1028, 1)); Console.print("too much: accepted"); } catch (IError e) { Console.print(f"too much: {e.message()}"); }
		Console.print(f"{ring.uploadToBuffer(enc, dst, 0, half)} {ring.uploadToBuffer(enc, dst, 512, half)} {ring.uploadToBuffer(enc, dst, 0, half)}");
		i64 other = submitEmpty(dev);
		try { ring.endFrame(other); Console.print("not submitted: accepted"); } catch (IError e) { Console.print(f"not submitted: {e.message()}"); }
		i64 ticket = dev.queue.submit(enc.finish());
		// Claiming that the GPU is further than it is frees nothing.
		ring.endFrame(ticket);
		Console.print(f"{ring.retireFrame(I64_MAX)} freed, {ring.usedBytes} in use");
		GpuCommandEncoder second = dev.createCommandEncoder();
		ring.beginFrame();
		ring.uploadToBuffer(second, dst, 0, half);
		ring.endFrame(dev.queue.submit(second.finish()));
		Console.print(f"{ring.tryBeginFrame()} with {ring.inFlightFrames} frames waiting");
		gpu.done = ticket;
		// There is a place again, and a frame without uploads takes none.
		ring.endFrame(ring.tryBeginFrame() ? submitEmpty(dev) : 0);
		Console.print(f"{ring.inFlightFrames} frames waiting");
	} finally { dst.close(); } } finally { dev.close(); }
}

void readbacks() {
	SlowGpu gpu = SlowGpu();
	GpuDevice dev = gpu.open(); try {
	GpuBuffer src = dev.createBuffer(64, BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_MAP_WRITE); try {
		src.writeBytes(0, filled(64, 9));
		ReadbackRing ring = ReadbackRing.forDevice(dev, 2, 64);
		MemoryRange<u8> got = MemoryRange.allocate<u8>(64);
		// A dropped encoder: the ticket never becomes ready, and its slot is free again.
		i64 dropped = ring.requestCopy(dev.createCommandEncoder(), src, 0, 64) || 0;
		i64 other = submitEmpty(dev);
		try { ring.submitted(other); Console.print("dropped copy: accepted"); } catch (IError e) { Console.print(f"dropped copy: {e.message()}"); }
		ring.cancelRecorded();
		Console.print(f"{ring.isReady(dropped, I64_MAX)} {ring.cancel(dropped)}, {ring.activeCount} active");
		// Submitted, but cancelled: the GPU may write to the slot until it is done.
		gpu.follow(dev, 0);
		GpuCommandEncoder enc = dev.createCommandEncoder();
		i64 first = ring.requestCopy(enc, src, 0, 64) || 0;
		i64 second = ring.requestCopy(enc, src, 0, 32) || 0;
		i64 ticket = dev.queue.submit(enc.finish());
		ring.submitted(ticket);
		Console.print(f"{ring.isReady(first, I64_MAX)} {ring.cancel(first)} {ring.cancel(first)} {ring.activeCount}");
		GpuCommandEncoder next = dev.createCommandEncoder();
		Console.print(ring.requestCopy(next, src, 0, 4) == null);
		gpu.follow(dev, 0);
		Console.print(f"{ring.isReady(first, ticket)} {ring.isReady(second, ticket)} {ring.requestCopy(next, src, 0, 4) != null}");
		var (which, _, length) = ring.pollNextReady(ticket, got) || (0, 0, 0);
		Console.print(f"{which == second} {length} {got[31]} {got[32]}");
		try { ReadbackRing(1, 4).requestCopy(next, src, 0, 4); Console.print("cpu ring: accepted"); } catch (IError e) { Console.print(f"cpu ring: {e.message()}"); }
	} finally { src.close(); } } finally { dev.close(); }
}

/// Rows of upload memory that are written one at a time arrive as a picture.
void rows(GpuDevice dev) {
	GpuTexture tex = dev.createTexture(70, 40, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_COPY_SRC); try {
		UploadRing ring = UploadRing.forDevice(dev, 65536, 32768, 2);
		ring.beginFrame();
		GpuCommandEncoder enc = dev.createCommandEncoder("rows");
		UploadSlice? to = ring.textureSlice(GpuFormat.RGBA8Unorm, 64, 32);
		if (to != null) {
			MemoryRange<u8> row = MemoryRange.allocate<u8>(256);
			for (i64 y = 0; y < 32; y += 1) {
				row.fill(u8(100 + y));
				to.writeRow(y, row, 0, 128);
				row.fill(u8(200 + y));
				to.write(y * to.rowPitch + 128, row, 0, 128);
			}
			try { to.writeRow(32, row); Console.print("outside: accepted"); } catch (IError e) { Console.print(f"outside: {e.message()}"); }
			to.copyToTexture(enc, tex, 0, 0, 6, 8);
			dev.queue.waitFor(dev.queue.submit(enc.finish()));
			ring.endFrame(dev.queue.fence.submittedValue);
			ring.beginFrame();
			try { to.writeRow(0, row); Console.print("ended: accepted"); } catch (IError e) { Console.print(f"ended: {e.message()}"); }
		}
		MemoryRange<u8> got = tex.readMipBytes(0, 0);
		i64 pitch = got.length / 40;
		i64 wrong = 0;
		for (i64 y = 0; y < 32; y += 1) {
			i64 at = (y + 8) * pitch + 24;
			wrong += i64(got[at]) == 100 + y && i64(got[at + 127]) == 100 + y && i64(got[at + 128]) == 200 + y && i64(got[at + 255]) == 200 + y ? 0 : 1;
		}
		Console.print(f"{wrong} wrong bytes");
	} finally { tex.close(); }
}

/// Jumps from place to place in a large picture, the last time to its corner, with two slots more than the view needs. A
/// tile that is sharp stays so while it is in view, and no tile is made twice.
void picture(GpuDevice dev) {
	WorkScheduler sched = WorkScheduler(2, 1); try {
	TileStore store = TileStore(dev, 16, 16, GpuFormat.R8Unorm, 26, 16384); try {
	Atomic<i64> made = Atomic<i64>(0);
	TilePyramid pic = TilePyramid(store, 99990, 99990, sched, (TileKey tile, TileLodState stage, MemoryRange<u8> into) => {
		made.add(tile.level == 0 ? 1 : 0);
		paint(tile, stage, into);
	}); try {
		i64 wrong = 0;
		i64 blurred = 0;
		i64 needed = 0;
		for (i64 place = 30; place >= 0; place -= 1) {
			f64 x = 99930.0 - f64(place) * 1000.0;
			Vector<bool> sharp = Vector<bool>();
			sharp.resize(24, false);
			for (i64 f = 0; f < 3000 && (f == 0 || !pic.isComplete); f += 1) {
				frame(dev, pic, x, 99950.0, 86.0, 60.0, 1.0);
				wrong += place == 0 ? wrongParts(pic, store, x, 99950.0, 86.0, 60.0, 1.0, 99990.0) : 0;
				for (i64 i = 0; i < pic.drawCount; i += 1) {
					TileDraw part = pic.drawAt(i);
					bool now = part.mipLevel == 0 && Math.abs(part.width - (part.u1 - part.u0) * 16.0) < 0.01;
					blurred += sharp[i] && !now ? 1 : 0;
					sharp[i] = now;
				}
			}
			needed += pic.drawCount;
		}
		Console.print(f"{wrong} wrong parts, complete {pic.isComplete}, {pic.drawCount} drawn, {blurred} blurred again, {made.get() - needed} made again");
	} finally { pic.close(); } } finally { store.close(); } } finally { sched.close(); }
}

void main() {
	uploads();
	readbacks();
	GpuDevice cpu = GpuDevice.createSoftware(); try { rows(cpu); picture(cpu); } finally { cpu.close(); }
	if (isBackendAvailable(nativeBackendKind())) {
		GpuDevice native = openNativeDevice(); try { rows(native); picture(native); } finally { native.close(); }
	}
}
"""
RING_LINES = [
    "no frame: open a frame of the UploadRing before uploading",
    "too much: 1028 bytes are more than one frame of the UploadRing can upload, which is 1024",
    "true true false",
    "not submitted: UploadRing endFrame takes the ticket of the submission that has the frame's uploads: call cancelFrame if they weren't submitted",
    "0 freed, 1024 in use",
    "false with 2 frames waiting",
    "1 frames waiting",
    "dropped copy: ReadbackRing submitted takes the ticket of the submission that has the copies: call cancelRecorded if they weren't submitted",
    "false false, 0 active",
    "false true false 1",
    "true",
    "false true true",
    "true 32 9 0",
    "cpu ring: this ReadbackRing is CPU memory: create it with forDevice to copy from the GPU",
]
ROW_LINES = [
    "outside: index 8448 out of range for length 8192",
    "ended: the frame of this UploadSlice has ended, and the GPU may be reading it",
    "0 wrong bytes",
    "0 wrong parts, complete true, 20 drawn, 0 blurred again, 0 made again",
]

CACHE_SRC = SLOW_GPU_SRC + """
struct Held {
	i64 stage = 0;
	i64 bytes = 0;
	i64 used = 0;
}

/// The tile of `stage`, or of any if that is 0, that wasn't used for the longest time, looked for in the plainest way.
i64 oldest(Vector<Held> held, i64 stage, i64 except) {
	i64 best = -1;
	for (i64 i = 0; i < held.length; i += 1) {
		Held one = held[i];
		if (one.stage > 0 && i != except && (stage == 0 || one.stage == stage) && (best < 0 || one.used < held[best].used)) {
			best = i;
		}
	}
	return best;
}

TileLodState stageOf(i64 rank) {
	return rank == 1 ? TileLodState.LowRes : (rank == 2 ? TileLodState.MidRes : TileLodState.FullRes);
}

/// 30,000 random steps on a cache without a GPU, beside a plain list of what it should have.
void slotModel(WorkScheduler sched) {
	i64 slots = 12;
	i64 most = 6000;
	TilePyramidCache cache = TilePyramidCache(slots, most, 1 << 40, sched); try {
		RandomGenerator random = SplitMix64(99);
		Vector<Held> held = Vector<Held>();
		held.resize(100, Held());
		i64 different = 0;
		for (i64 step = 1; step <= 30000; step += 1) {
			i64 x = random.nextRange(0, 100);
			TileKey key = TileKey(1, i32(x), 0);
			Held now = held[x];
			if (random.nextRange(0, 3) == 0) {
				different += (cache.tile(key) != null) == (now.stage > 0) ? 0 : 1;
				now.used = step;
				held[x] = now;
				continue;
			}
			i64 stage = random.nextRange(1, 4);
			i64 bytes = random.nextRange(1, 500);
			bool done = cache.refineTileSync(key, stageOf(stage), MemoryRange.allocate<u8>(bytes));
			different += done == (now.stage < stage) ? 0 : 1;
			if (now.stage < stage) {
				held[x] = Held();
				while (true) {
					i64 inPool = 0;
					i64 total = 0;
					for one in held {
						inPool += one.stage == stage ? 1 : 0;
						total += one.bytes;
					}
					if (inPool < slots && total + bytes <= most) {
						break;
					}
					held[oldest(held, inPool >= slots ? stage : 0, x)] = Held();
				}
				now.stage = stage;
				now.bytes = bytes;
				now.used = step;
				held[x] = now;
			}
			i64 count = 0;
			i64 sum = 0;
			for (i64 i = 0; i < 100; i += 1) {
				different += i64(tileLodRank(cache.lodOf(TileKey(1, i32(i), 0)))) == held[i].stage ? 0 : 1;
				count += held[i].stage > 0 ? 1 : 0;
				sum += held[i].bytes;
			}
			different += cache.residentCount == count && cache.residentBytes == sum ? 0 : 1;
		}
		// The tiles of a view stay, whatever else comes.
		i64 gone = 0;
		i64 refused = 0;
		for (i64 view = 0; view < 200; view += 1) {
			i64 first = random.nextRange(0, 90);
			cache.beginViewport(TileKey(1, i32(first), 0).packedKey, TileKey(1, i32(first), 0).packedKey + 10);
			i64 there = 0;
			for (i64 step = 0; step < 60; step += 1) {
				refused += cache.refineTileSync(TileKey(1, i32(random.nextRange(0, 100)), 0), TileLodState.MidRes, MemoryRange.allocate<u8>(900)) ? 0 : 1;
				i64 still = 0;
				for (i64 i = first; i < first + 10; i += 1) {
					still += cache.lodOf(TileKey(1, i32(i), 0)) != TileLodState.Empty ? 1 : 0;
				}
				gone += still < there || cache.residentBytes > most ? 1 : 0;
				there = still;
			}
		}
		Console.print(f"{different} different, {gone} gone, {refused > 0} {cache.weightedEvictions > 4000}");
	} finally { cache.close(); }
}

void cacheCases(WorkScheduler sched) {
	GpuDevice dev = GpuDevice.createSoftware(); try {
	TileStore store = TileStore(dev, 8, 8, GpuFormat.R8Unorm, 4, 16384, 2); try {
	TilePyramidCache cache = TilePyramidCache.inStore(store, 65536, 65536, sched, 1, 4); try {
		// Each stage has slots of its own.
		GpuCommandEncoder enc = dev.createCommandEncoder();
		cache.beginFrame();
		for (i32 i = 0; i < 12; i += 1) {
			TileLodState stage = stageOf(i64(i / 4) + 1);
			cache.refineTileSync(TileKey(0, i, 0), stage, filled(store.tileBytes(tileMipLevel(stage)), u8(i)), enc);
		}
		store.endFrame(dev.queue.submit(enc.finish()));
		i64 right = 0;
		for (i32 i = 0; i < 12; i += 1) {
			TileEntry? one = cache.tile(TileKey(0, i, 0));
			if (one != null) {
				right += store.texture.readMipBytes(one.mipLevel, i32(one.slotIndex))[0] == u8(i) ? 1 : 0;
			}
		}
		Console.print(f"{cache.residentCount} tiles in 4 layers, {right} right, {cache.weightedEvictions} evicted");
		// The frame's encoder is dropped: the tile isn't there, and the next frame can bring it.
		TileKey late = TileKey(0, 0, 9);
		cache.refineTileSync(late, TileLodState.LowRes, filled(4, 77), dev.createCommandEncoder());
		cache.cancelFrame();
		GpuCommandEncoder next = dev.createCommandEncoder();
		Console.print(f"{cache.lodOf(late) == TileLodState.Empty} {cache.refineTileSync(late, TileLodState.LowRes, filled(4, 78), next)}");
		store.endFrame(dev.queue.submit(next.finish()));
		TileEntry? got = cache.tile(late);
		Console.print(got == null ? 0 : i32(store.texture.readMipBytes(2, i32(got.slotIndex))[0]));
		// The wrong size: an error for the caller, or for a worker's tile, a failure that is remembered.
		try { cache.refineTileSync(TileKey(1, 0, 0), TileLodState.FullRes, filled(5, 0), next); } catch (InvalidArgumentError e) { Console.print(e.message()); }
		cache.requestTileAsync(TileKey(1, 1, 0), TileLodState.FullRes, (TileKey key, TileLodState stage) => { return filled(5, 0); });
		for (i64 i = 0; i < 2000 && cache.failedCount == 0; i += 1) {
			cache.pumpUploads(next);
			Clock.sleepMillis(1);
		}
		Console.print(f"{cache.failedCount} failed: {cache.lastFailure}");
		// All requests are taken, and a new view drops those that no worker has started.
		BlockingQueue<i64> gate = BlockingQueue<i64>();
		BlockingQueue<i64> started = BlockingQueue<i64>();
		sched.submit(WorkPriority.Critical, () => { started.push(1); gate.pop(); }, 3);
		started.pop();
		@send Function<MemoryRange<u8>(TileKey, TileLodState)> make = (TileKey key, TileLodState stage) => { return filled(4, u8(key.x)); };
		i64 taken = 0;
		for (i32 i = 0; i < 6; i += 1) {
			taken += cache.requestTileAsync(TileKey(2, i, 0), TileLodState.LowRes, make, 10 - i64(i)) ? 1 : 0;
		}
		bool again = cache.requestTileAsync(TileKey(2, 0, 0), TileLodState.LowRes, make, 1);
		cache.beginViewport();
		Console.print(f"{taken} taken, {again}, {cache.totalDroppedStale} dropped");
		gate.push(1);
	} finally { cache.close(); } } finally { store.close(); } } finally { dev.close(); }
}

void main() {
	WorkScheduler sched = WorkScheduler(1, 4); try {
		slotModel(sched);
		cacheCases(sched);
	} finally { sched.close(); }
}
"""

PYRAMID_SRC = SLOW_GPU_SRC + TILE_SRC + """
/// Shows pictures of different sizes along the same path, and counts what a frame costs.
i64 costs(WorkScheduler sched, i64 side) {
	SlowGpu gpu = SlowGpu();
	GpuDevice dev = gpu.open(); try {
	TileStore store = TileStore(dev, 16, 16, GpuFormat.R8Unorm, 96, 4096, 3); try {
	i64 start = Runtime.allocationCount();
	TilePyramid pic = TilePyramid(store, side, side, sched, paint, 2); try {
		i64 taken = Runtime.allocationCount() - start;
		i64 mostLookups = 0;
		i64 mostDrawn = 0;
		i64 blank = 0;
		for (i64 f = 0; f < 400; f += 1) {
			// Right and down, while the scale goes from 1 to 1/8 and back.
			f64 scale = 1.0 / (1.0 + 7.0 * f64(f < 200 ? f : 400 - f) / 200.0);
			frame(dev, pic, 700.0 + f64(f) * 5.0, 900.0 + f64(f) * 3.0, 128.0, 96.0, scale);
			gpu.follow(dev, 1);
			mostLookups = Math.max(mostLookups, pic.lookupCount);
			mostDrawn = Math.max(mostDrawn, pic.drawCount);
			blank += f > 50 && pic.drawCount == 0 ? 1 : 0;
		}
		// Which tiles have arrived in a frame depends on the workers, and with it a few of the 611 lookups.
		Console.print(f"{side} pixels, {pic.levelCount} levels: at most {mostDrawn} drawn, fewer than 700 looked for: {mostLookups < 700}, {blank} blank frames");
		return taken;
	} finally { pic.close(); } } finally { store.close(); } } finally { dev.close(); }
}

/// When a tile should be made for the last view of `order`, which starts at 5114, 7000 and moves to the right: lower numbers
/// first, and from 3000000 not at all.
@send i64 turnOf(TileKey tile, TileLodState stage) {
	if (tile.level == 13 || tile.level == 2) {
		return tile.level == 13 ? 0 : 1;
	}
	i64 left = i64(tile.x) * 16;
	i64 dx = left + 8 - 5162;
	i64 dy = i64(tile.y) * 16 + 8 - 7032;
	i64 far = (dx * dx + dy * dy) / 16;
	// In seven frames the view starts at 5156. What has left it by then is made in half resolution only, and what is still
	// to the right of it in a quarter.
	bool inView = left + 16 > 5114 && left < 5210 && stage == (left < 5152 ? TileLodState.MidRes : TileLodState.FullRes);
	return far + (inView ? 1000000 : (stage == TileLodState.LowRes && left >= 5210 ? 2000000 : 3000000));
}

/// Which tiles are made, and in which order, when the workers were busy while the view moved.
void order(WorkScheduler sched) {
	GpuDevice dev = GpuDevice.createSoftware(); try {
	TileStore store = TileStore(dev, 16, 16, GpuFormat.R8Unorm, 96, 4096, 3); try {
	BlockingQueue<i64> made = BlockingQueue<i64>();
	TilePyramid pic = TilePyramid(store, 100000, 100000, sched, (TileKey tile, TileLodState stage, MemoryRange<u8> into) => {
		made.push(turnOf(tile, stage));
	}, 2, 128); try {
		BlockingQueue<i64> gate = BlockingQueue<i64>();
		BlockingQueue<i64> started = BlockingQueue<i64>();
		sched.submit(WorkPriority.Critical, () => { started.push(1); gate.pop(); }, 3);
		started.pop();
		GpuCommandEncoder enc = dev.createCommandEncoder();
		for (i64 f = 0; f < 20; f += 1) {
			pic.show(enc, 5000.0 + 6.0 * f64(f), 7000.0, 96.0, 64.0, 1.0);
		}
		// This runs after all the others.
		sched.submit(WorkPriority.Background, () => { started.push(2); }, 3);
		gate.push(1);
		started.pop();
		i64 before = 0;
		i64 late = 0;
		Vector<i64> kinds = [0, 0, 0, 0];
		for (i64? turn = made.tryPop(); turn != null; turn = made.tryPop()) {
			late += turn < before ? 1 : 0;
			before = turn;
			i64 kind = turn / 1000000;
			kinds[kind] += 1;
		}
		Console.print(f"{late} too late, {kinds[0]} coarse, {kinds[1]} in view, {kinds[2] > 0} ahead, {kinds[3]} for nothing, {pic.droppedCount > 0} dropped");
	} finally { pic.close(); } } finally { store.close(); } } finally { dev.close(); }
}

/// A small picture with a tile that can't be made at first: it is asked for once. Standing still and moving allocate nothing.
void quiet(WorkScheduler sched) {
	GpuDevice dev = GpuDevice.createSoftware(); try {
	TileStore store = TileStore(dev, 16, 16, GpuFormat.R8Unorm, 80, 4096, 3); try {
	Atomic<i64> tries = Atomic<i64>(0);
	TilePyramid pic = TilePyramid(store, 100, 60, sched, (TileKey tile, TileLodState stage, MemoryRange<u8> into) => {
		if (tile.level == 0 && tile.x == 1 && tile.y == 1 && tries.add(1) == 0) {
			throw StateError("unreadable");
		}
	}, 2); try {
		for (i64 round = 0; round < 2; round += 1) {
			// All tiles arrive that can.
			for (i64 f = 0; f < 3000 && (f < 100 || pic.missingCount > 1 - round); f += 1) {
				frame(dev, pic, 0.0, 0.0, 120.0, 80.0, 1.0);
			}
			GpuCommandEncoder enc = dev.createCommandEncoder();
			i64 looked = 0;
			i64 before = Runtime.allocationCount();
			for (i64 f = 0; f < 100; f += 1) {
				pic.show(enc, 0.0, 0.0, 120.0, 80.0, 1.0);
				looked += pic.lookupCount;
			}
			i64 still = Runtime.allocationCount() - before;
			before = Runtime.allocationCount();
			for (i64 f = 0; f < 100; f += 1) {
				pic.show(enc, f64(f % 10), 0.0, 120.0, 80.0, 1.0);
			}
			i64 moving = Runtime.allocationCount() - before;
			TileDraw part = pic.drawAt(pic.drawCount - 1);
			Console.print(f"{pic.drawCount} drawn, {pic.missingCount} missing after {tries.get()} tries, {looked} looked for and {still} allocations standing still, {moving} moving, {pic.failedCount} {pic.lastFailure}, the last is {part.width} x {part.height} to {part.u1} {part.v1}");
			pic.retryFailed();
		}
	} finally { pic.close(); } } finally { store.close(); } } finally { dev.close(); }
}

/// A random walk over a picture whose every texel is known, on a GPU that is behind, with frames that are lost.
void walk(WorkScheduler sched) {
	SlowGpu gpu = SlowGpu();
	GpuDevice dev = gpu.open(); try {
	TileStore store = TileStore(dev, 16, 16, GpuFormat.R8Unorm, 64, 8192, 3); try {
	f64 side = 20000.0;
	TilePyramid pic = TilePyramid(store, 20000, 20000, sched, paint, 2, 16); try {
		RandomGenerator random = SplitMix64(5);
		f64 x = 9000.0;
		f64 y = 9000.0;
		f64 scale = 1.0;
		f64 dx = 0.0;
		f64 dy = 0.0;
		f64 zoom = 1.0;
		i64 wrong = 0;
		for (i64 f = 0; f < 1500; f += 1) {
			if (random.nextRange(0, 30) == 0) {
				dx = f64(random.nextRange(-12, 13)) / scale;
				dy = f64(random.nextRange(-12, 13)) / scale;
				zoom = f64(random.nextRange(96, 105)) / 100.0;
			}
			if (random.nextRange(0, 200) == 0) {
				x = f64(random.nextRange(-50, 20000));
				y = f64(random.nextRange(-50, 20000));
			}
			x = Math.clamp(x + dx, -50.0, 20050.0);
			y = Math.clamp(y + dy, -50.0, 20050.0);
			scale = Math.clamp(scale * zoom, 0.002, 4.0);
			GpuCommandEncoder enc = dev.createCommandEncoder();
			pic.show(enc, x, y, 100.0, 60.0, scale);
			if (random.nextRange(0, 12) == 0) {
				pic.cancelFrame();
				continue;
			}
			pic.endFrame(dev.queue.submit(enc.finish()));
			gpu.follow(dev, random.nextRange(0, 5));
			if (f % 4 == 0) {
				wrong += wrongParts(pic, store, x, y, 100.0, 60.0, scale, side);
				Clock.sleepMillis(1);
			}
		}
		// Then the view stands still, and every tile comes.
		for (i64 rest = 0; rest < 3000 && (rest == 0 || !pic.isComplete); rest += 1) {
			frame(dev, pic, 9000.0, 9000.0, 100.0, 60.0, 1.0);
			gpu.follow(dev, 0);
		}
		wrong += wrongParts(pic, store, 9000.0, 9000.0, 100.0, 60.0, 1.0, side);
		bool complete = pic.isComplete;
		i64 outside = pic.show(dev.createCommandEncoder(), 1.0e12, -1.0e12, 100.0, 60.0, 1.0) + pic.show(dev.createCommandEncoder(), 20000.0, 5.0, 9.0, 9.0, 1.0);
		Console.print(f"{outside} drawn outside, {wrong} wrong, complete {complete}, {pic.failedCount} failed, {pic.droppedCount > 100}");
	} finally { pic.close(); } } finally { store.close(); } } finally { dev.close(); }
}

void main() {
	WorkScheduler one = WorkScheduler(1, 4); try { order(one); } finally { one.close(); }
	WorkScheduler sched = WorkScheduler(3, 4); try {
		Console.print(f"as much memory: {costs(sched, 4096) == costs(sched, 100000)}");
		quiet(sched);
		walk(sched);
	} finally { sched.close(); }
}
"""


class GpuMemoryTests(unittest.TestCase):
    def test_the_gpu_never_reads_bytes_that_were_handed_out_again(self):
        self.assertEqual(run_gpu_app("UploadModel", UPLOAD_MODEL_SRC), [
            "0 handed out early, 0 allocations, true true true true", "0 in use, true",
        ])

    def test_full_rings_dropped_encoders_and_rows(self):
        # Elsewhere the C of the web program runs, whose own device is the software one.
        native = sys.platform == "darwin" and os.path.isdir("/System/Library/Frameworks/Metal.framework")
        self.assertEqual(run_gpu_app("RingCases", RING_CASES_SRC, None if native else "web"), RING_LINES + ROW_LINES * (2 if native else 1))

    def test_a_cache_agrees_with_a_plain_list_and_survives_lost_frames(self):
        self.assertEqual(run_gpu_app("TileCache", CACHE_SRC), [
            "0 different, 0 gone, true true",
            "12 tiles in 4 layers, 12 right, 0 evicted",
            "true true",
            "78",
            "tile has 5 bytes, but its TileStore needs 64 at this stage",
            "1 failed: tile has 5 bytes, but its TileStore needs 64 at this stage",
            "4 taken, true, 4 dropped",
        ])

    def test_a_frame_costs_the_same_for_a_picture_of_any_size(self):
        self.assertEqual(run_gpu_app("TilePictures", PYRAMID_SRC), [
            "0 too late, 7 coarse, 35 in view, true ahead, 0 for nothing, true dropped",
            "4096 pixels, 9 levels: at most 90 drawn, fewer than 700 looked for: true, 0 blank frames",
            "100000 pixels, 14 levels: at most 90 drawn, fewer than 700 looked for: true, 0 blank frames",
            "as much memory: true",
            "28 drawn, 1 missing after 1 tries, 0 looked for and 0 allocations standing still, 0 moving, 1 unreadable, the last is 4 x 12 to 0.25 0.75",
            "28 drawn, 0 missing after 2 tries, 0 looked for and 0 allocations standing still, 0 moving, 1 unreadable, the last is 4 x 12 to 0.25 0.75",
            "0 drawn outside, 0 wrong, complete true, 0 failed, true",
        ])

    def test_blocks_grow_shrink_and_run_out(self):
        self.assertEqual(run_gpu_app("AllocatorCases", ALLOCATOR_CASES_SRC), [
            "256 32 65536",
            "4 4 8 16 32 64 64",
            "the device was lost, 48 in 7 blocks", "7:0",
            "0:0 of 8, 1:0 of 4, none", "2 blocks, 2:0, 0 of kind 0",
            "alone 600000, alone 100, 0:0, none",
            "3 blocks, 2 alone, 65436 wasted, 65436 free in one piece",
            "GpuMemoryAllocator was made for 4 resources, and all of them exist",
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
