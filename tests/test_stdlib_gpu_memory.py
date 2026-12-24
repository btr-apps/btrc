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

# A device that has finished nothing until the test says so, and on which waiting is an error.
SLOW_GPU_SRC = """import Library.Core.Math.Random;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.GPU.NativeDevice;
import Library.GPU.PipelineState;
import Library.GPU.ReadbackRing;
import Library.GPU.SoftwareBackend;
import Library.GPU.TilePyramid;
import Library.GPU.TileStore;
import Library.GPU.UploadRing;
import Library.System.WorkScheduler;

class SlowGpu extends SoftwareGpuBackend {
	public i64 done = 0;

	public SlowGpu() {
		super();
	}

	public override i64 pollCompletedFence() {
		return self.done;
	}

	public override void waitForFence(i64 ticket) {
		throw StateError("the frame waited for the GPU");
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

UPLOAD_MODEL_SRC = SLOW_GPU_SRC + """
/// Bytes of the ring that the GPU reads until it has finished `ticket`.
struct Busy {
	i64 from = 0;
	i64 to = 0;
	i64 ticket = 0;
}

void main() {
	SlowGpu gpu = SlowGpu();
	GpuDevice dev = gpu.open(); try {
	GpuBuffer dst = dev.createBuffer(32768, BUFFER_USAGE_COPY_DST); try {
		UploadRing ring = UploadRing.forDevice(dev, 65536, 24576, 4, 8);
		RandomGenerator random = SplitMix64(7);
		GpuCommandEncoder enc = dev.createCommandEncoder("uploads");
		GpuCommandBuffer cmd = GpuCommandBuffer.empty("uploads");
		MemoryRange<u8> bytes = MemoryRange.allocate<u8>(24576);
		Vector<Busy> busy = Vector<Busy>(100000);
		i64 oldest = 0;
		i64 handedOutEarly = 0;
		i64 full = 0;
		i64 noFrame = 0;
		i64 slices = 0;
		i64 cancelled = 0;
		i64 failedLater = 0;
		i64 tooEarlyTickets = 0;
		i64 before = 0;
		// What the queue allocates isn't the ring's.
		i64 submitting = 0;
		for (i64 f = 0; f < 4000; f += 1) {
			if (f == 500) {
				before = Runtime.allocationCount();
				submitting = 0;
			}
			// The GPU is up to six submissions behind.
			gpu.done = Math.max(gpu.done, dev.queue.fence.submittedValue - random.nextRange(0, 7));
			dev.queue.poll();
			while (oldest < busy.length && busy[oldest].ticket <= gpu.done) {
				oldest += 1;
			}
			if (!ring.tryBeginFrame()) {
				noFrame += 1;
				enc.reset();
				enc.finishInto(cmd);
				i64 start = Runtime.allocationCount();
				dev.queue.submit(cmd);
				submitting += Runtime.allocationCount() - start;
				continue;
			}
			i64 first = busy.length;
			enc.reset();
			i64 count = random.nextRange(0, 6);
			for (i64 i = 0; i < count; i += 1) {
				i64 size = random.nextRange(1, 3000) * 4;
				UploadSlice? to = ring.slice(size, i64(4) << random.nextRange(0, 8));
				if (to == null) {
					full += 1;
					continue;
				}
				slices += 1;
				for (i64 b = oldest; b < busy.length; b += 1) {
					handedOutEarly += busy[b].ticket > gpu.done && to.offset < busy[b].to && busy[b].from < to.offset + size ? 1 : 0;
				}
				to.write(0, bytes, 0, size);
				to.copyToBuffer(enc, dst);
				Busy now = Busy();
				now.from = to.offset;
				now.to = to.offset + size;
				now.ticket = I64_MAX;
				busy.push(now);
			}
			enc.finishInto(cmd);
			i64 outcome = random.nextRange(0, 10);
			i64 ticket = 0;
			if (outcome == 0) {
				// The encoder was dropped, so the GPU never reads these.
				ring.cancelFrame();
				cancelled += 1;
			} else {
				i64 start = Runtime.allocationCount();
				ticket = dev.queue.submit(cmd);
				submitting += Runtime.allocationCount() - start;
				if (outcome == 1) {
					// The work was submitted, but presenting it failed: the program has no ticket.
					ring.cancelFrame();
					failedLater += 1;
				} else {
					ring.endFrame(ticket);
				}
			}
			for (i64 b = first; b < busy.length; b += 1) {
				Busy one = busy[b];
				one.ticket = ticket;
				busy[b] = one;
			}
		}
		i64 allocations = Runtime.allocationCount() - before - submitting;
		Console.print(f"{handedOutEarly} handed out early, {allocations} allocations");
		Console.print(f"{slices > 3000} {full > 100} {noFrame > 10} {cancelled > 100} {failedLater > 100}");
		// When the GPU has caught up, a whole frame fits.
		gpu.done = dev.queue.fence.submittedValue;
		dev.queue.poll();
		ring.beginFrame();
		Console.print(f"{ring.usedBytes} in use, {ring.slice(24576) != null}");
	} finally { dst.close(); } } finally { dev.close(); }
}
"""

RING_CASES_SRC = SLOW_GPU_SRC + """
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
		GpuCommandBuffer cmd = enc.finish();
		try { ring.endFrame(other + 1); Console.print("wrong ticket: accepted"); } catch (IError e) { Console.print(f"wrong ticket: {e.message()}"); }
		i64 ticket = dev.queue.submit(cmd);
		// Claiming that the GPU is further than it is frees nothing.
		ring.endFrame(ticket);
		Console.print(f"{ring.retireFrame(I64_MAX)} freed, {ring.usedBytes} in use");
		GpuCommandEncoder second = dev.createCommandEncoder();
		ring.beginFrame();
		ring.uploadToBuffer(second, dst, 0, half);
		ring.endFrame(dev.queue.submit(second.finish()));
		Console.print(f"{ring.tryBeginFrame()} with {ring.inFlightFrames} frames waiting");
		try { ring.beginFrame(); Console.print("no slot: accepted"); } catch (IError e) { Console.print(f"no slot: {e.message()}"); }
		gpu.done = ticket;
		Console.print(f"{ring.tryBeginFrame()} with {ring.inFlightFrames} frames waiting");
		// A frame without uploads takes none of the places.
		ring.endFrame(submitEmpty(dev));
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
		string polled = "known";
		switch (ring.pollReadback(dropped, I64_MAX, got)) {
			case ReadbackPollResult.Unknown:
				polled = "unknown";
			default:
				break;
		}
		Console.print(f"{polled}, {ring.activeCount} active, {got[0]}");
		// Submitted, but cancelled: the GPU may write to the slot until it is done.
		gpu.done = other;
		dev.queue.poll();
		GpuCommandEncoder enc = dev.createCommandEncoder();
		i64 first = ring.requestCopy(enc, src, 0, 64) || 0;
		i64 second = ring.requestCopy(enc, src, 0, 32) || 0;
		i64 ticket = dev.queue.submit(enc.finish());
		ring.submitted(ticket);
		Console.print(f"{ring.isReady(first, I64_MAX)} {ring.cancel(first)} {ring.cancel(first)} {ring.activeCount}");
		GpuCommandEncoder next = dev.createCommandEncoder();
		Console.print(ring.requestCopy(next, src, 0, 4) == null);
		gpu.done = ticket;
		dev.queue.poll();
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
			try { to.writeRow(0, row); Console.print("ended: accepted"); } catch (IError e) { Console.print(f"ended: {e.message()}"); }
		}
		MemoryRange<u8> got = tex.readMipBytes(0, 0);
		i64 pitch = got.length / 40;
		i64 wrong = 0;
		for (i64 y = 0; y < 32; y += 1) {
			for (i64 x = 0; x < 256; x += 1) {
				wrong += i64(got[(y + 8) * pitch + 24 + x]) == (x < 128 ? 100 : 200) + y ? 0 : 1;
			}
		}
		Console.print(f"{wrong} wrong bytes");
	} finally { tex.close(); }
}

void main() {
	uploads();
	readbacks();
	GpuDevice cpu = GpuDevice.createSoftware(); try { rows(cpu); } finally { cpu.close(); }
	if (isBackendAvailable(nativeBackendKind())) {
		GpuDevice native = openNativeDevice(); try { rows(native); } finally { native.close(); }
	}
}
"""
RING_LINES = [
    "no frame: open a frame of the UploadRing before uploading",
    "too much: 1028 bytes are more than one frame of the UploadRing can upload, which is 1024",
    "true true false",
    "not submitted: UploadRing endFrame takes the ticket of the submission that has the frame's uploads: call cancelFrame if they weren't submitted",
    "wrong ticket: UploadRing endFrame takes the ticket of the submission that has the frame's uploads: call cancelFrame if they weren't submitted",
    "0 freed, 1024 in use",
    "false with 2 frames waiting",
    "no slot: UploadRing has no free frame-in-flight slots; retire completed fences first",
    "true with 1 frames waiting",
    "1 frames waiting",
    "dropped copy: ReadbackRing submitted takes the ticket of the submission that has the copies: call cancelRecorded if they weren't submitted",
    "unknown, 0 active, 0",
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
]


class RingTests(unittest.TestCase):
    def test_the_gpu_never_reads_bytes_that_were_handed_out_again(self):
        self.assertEqual(run_gpu_app("UploadModel", UPLOAD_MODEL_SRC), [
            "0 handed out early, 0 allocations", "true true true true true", "0 in use, true",
        ])

    def test_full_rings_dropped_encoders_and_rows(self):
        lines = run_gpu_app("RingCases", RING_CASES_SRC)
        self.assertEqual(lines[:len(RING_LINES)], RING_LINES)
        rows = lines[len(RING_LINES):]
        self.assertIn(rows, [ROW_LINES, ROW_LINES * 2])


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
