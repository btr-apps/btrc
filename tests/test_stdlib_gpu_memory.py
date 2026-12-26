"""Memory of the GPU package: the rings to and from the GPU, and the tiles of large pictures.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_stdlib_gpu_memory.py
"""

from __future__ import annotations

import os
import sys
import unittest

from gpu_memory_cases import SLOW_GPU_SRC, TILE_SRC
from test_stdlib_gpu_xplat import run_gpu_app

UPLOAD_MODEL_SRC = SLOW_GPU_SRC + """
void main() {
	SlowGPU gpu = SlowGPU();
	GPUDevice dev = gpu.open(); try {
	GPUBuffer dst = dev.createBuffer(32768, BUFFER_USAGE_COPY_DST); try {
		UploadRing ring = UploadRing(dev, 65536, 24576);
		Random random = Random(7);
		// Two encoders record at the same time, so their bytes lie between each other's in the ring.
		Vector<GPUCommandEncoder> encoders = [dev.createCommandEncoder("uploads"), dev.createCommandEncoder("more uploads")];
		Vector<GPUCommandBuffer> buffers = [GPUCommandBuffer.empty(), GPUCommandBuffer.empty()];
		MemoryRange<u8> bytes = MemoryRange.allocate<u8>(24576);
		// The GPU reads the bytes of the ring between `from` and `to` until it has finished `until`.
		Vector<i64> from = Vector<i64>(100000);
		Vector<i64> to = Vector<i64>(100000);
		Vector<i64> until = Vector<i64>(100000);
		Vector<i64> encoder = Vector<i64>(100000);
		i64 handedOutEarly = 0;
		i64 misaligned = 0;
		i64 full = 0;
		i64 slices = 0;
		i64 dropped = 0;
		i64 refused = 0;
		i64 before = 0;
		for (i64 f = 0; f < 4000; f += 1) {
			if (f == 500) {
				before = Runtime.allocationCount() - gpu.refusalAllocations;
			}
			// The GPU is up to six submissions behind.
			gpu.follow(dev, random.nextRange(0, 7));
			encoders[0].reset();
			encoders[1].reset();
			i64 first = until.length;
			i64 count = random.nextRange(0, 6);
			for (i64 i = 0; i < count; i += 1) {
				i64 size = random.nextRange(1, 3000) * 4;
				i64 which = random.nextRange(0, 2);
				i64 alignment = i64(4) << random.nextRange(0, 8);
				UploadSlice? slice = ring.slice(encoders[which], size, alignment);
				if (slice == null) {
					full += 1;
					continue;
				}
				slices += 1;
				misaligned += (slice.offset & (alignment - 1)) == 0 ? 0 : 1;
				// The ring keeps bytes of 64 command buffers at most, and those have five slices or fewer.
				for (i64 b = Math.max(until.length - 400, 0); b < until.length; b += 1) {
					handedOutEarly += until[b] > gpu.done && slice.offset < to[b] && from[b] < slice.offset + size ? 1 : 0;
				}
				slice.write(0, bytes.sliceTo(size));
				slice.copyToBuffer(dst);
				from.push(slice.offset);
				to.push(slice.offset + size);
				until.push(I64_MAX);
				encoder.push(which);
			}
			// One of ten command buffers is dropped, and the GPU refuses another one: it never reads their bytes. The second
			// encoder goes first in half of the frames.
			i64 early = random.nextRange(0, 2);
			for (i64 turn = 0; turn < 2; turn += 1) {
				i64 which = (early + turn) & 1;
				i64 outcome = random.nextRange(0, 10);
				gpu.refuses = outcome == 1;
				i64 ticket = outcome == 0 ? 0 : gpu.submit(dev, encoders[which], buffers[which]);
				dropped += outcome == 0 ? 1 : 0;
				refused += outcome == 1 && ticket == 0 ? 1 : 0;
				for (i64 b = first; b < until.length; b += 1) {
					if (encoder[b] == which) { until[b] = ticket; }
				}
			}
			gpu.refuses = false;
		}
		i64 allocations = Runtime.allocationCount() - gpu.refusalAllocations - before;
		Console.print(f"{handedOutEarly} handed out early, {misaligned} misaligned, {allocations} allocations, {slices > 3000} {full > 100} {dropped > 200} {refused > 200}");
		// When the GPU has caught up, a whole frame fits.
		gpu.follow(dev, 0);
		encoders[0].reset();
		encoders[1].reset();
		Console.print(f"{ring.slice(encoders[0], 24576) != null}, {ring.usedBytes} in use");
	} finally { dst.close(); } } finally { dev.close(); }
}
"""

RING_CASES_SRC = "import Library.GPU.NativeDevice;\n" + SLOW_GPU_SRC + TILE_SRC + """
import Library.Core.Concurrency.JobQueue;
i64 submitEmpty(GPUDevice dev) {
	return dev.queue.submit(dev.createCommandEncoder().finish());
}

void uploads() {
	SlowGPU gpu = SlowGPU();
	GPUDevice dev = gpu.open(); try {
	GPUBuffer dst = dev.createBuffer(1024, BUFFER_USAGE_COPY_DST | BUFFER_USAGE_COPY_SRC); try {
		UploadRing ring = UploadRing(dev, 2048, 1024);
		MemoryRange<u8> half = filled(512, 1);
		GPUCommandEncoder enc = dev.createCommandEncoder();
		try { ring.uploadToBuffer(enc, dst, 0, filled(1028, 1)); Console.print("too much: accepted"); } catch (IError e) { Console.print(f"too much: {e.message()}"); }
		Console.print(f"{ring.uploadToBuffer(enc, dst, 0, half)} {ring.uploadToBuffer(enc, dst, 512, half)} {ring.uploadToBuffer(enc, dst, 0, half)}");
		submitEmpty(dev);
		GPUCommandBuffer once = enc.finish();
		i64 ticket = dev.queue.submit(once);
		Console.print(f"{ring.usedBytes} in use");
		// Its bytes are for the next one, so the same commands can't run again before they are recorded again.
		try { dev.queue.submit(once); Console.print("twice: accepted"); } catch (IError e) { Console.print(f"twice: {e.message()}"); }
		// The next frame takes the other half, and the one after it finds nothing until the GPU has read the first.
		GPUCommandEncoder second = dev.createCommandEncoder();
		bool fits = ring.uploadToBuffer(second, dst, 0, half) && ring.uploadToBuffer(second, dst, 512, half);
		dev.queue.submit(second.finish());
		GPUCommandEncoder third = dev.createCommandEncoder();
		bool early = ring.uploadToBuffer(third, dst, 0, half);
		gpu.done = ticket;
		Console.print(f"{fits} {early} {ring.uploadToBuffer(third, dst, 0, half)}, {ring.usedBytes} in use");
		// Commands that are dropped give their bytes back at once. So do those that the GPU refuses.
		UploadSlice? kept = ring.slice(third, 4);
		third.reset();
		Console.print(f"{ring.usedBytes} in use");
		if (kept != null) {
			try { kept.write(0, half.sliceTo(4)); Console.print("dropped: accepted"); } catch (IError e) { Console.print(f"dropped: {e.message()}"); }
		}
		ring.uploadToBuffer(third, dst, 0, half);
		gpu.refuses = true;
		try { dev.queue.submit(third.finish()); Console.print("accepted"); } catch (IError e) { Console.print(f"{e.message()}, {ring.usedBytes} in use"); }
		// A command buffer that isn't submitted keeps them until it is cleared, or goes.
		gpu.refuses = false;
		third.reset();
		ring.uploadToBuffer(third, dst, 0, half);
		GPUCommandBuffer unused = third.finish();
		i64 waiting = ring.usedBytes;
		unused.clear();
		Console.print(f"{waiting} and {ring.usedBytes} in use");
		// A slice can have the whole ring once the GPU has read what came before.
		UploadRing small = UploadRing(dev, 1024, 1024);
		GPUCommandEncoder fourth = dev.createCommandEncoder();
		UploadSlice? start = small.slice(fourth, 100, 256);
		UploadSlice? padded = small.slice(fourth, 300, 256);
		if (start == null || padded == null) { throw StateError("both aligned slices should fit"); }
		start.write(0, filled(100, 1));
		start.copyToBuffer(dst);
		padded.write(0, filled(300, 171));
		padded.copyToBuffer(dst, 100);
		dev.queue.submit(fourth.finish());
		GPUCommandEncoder fifth = dev.createCommandEncoder();
		bool tooEarly = small.slice(fifth, 1024) != null;
		gpu.follow(dev, 0);
		MemoryRange<u8> boundary = dst.readBytes(99, 2);
		Console.print(f"offsets {start.offset} {padded.offset}, boundary {boundary[0]} {boundary[1]}");
		UploadSlice? all = small.slice(fifth, 1024);
		if (all != null) {
			all.write(1020, filled(4, 7));
			all.copyToBuffer(dst);
		}
		i64 whole = small.usedBytes;
		dev.queue.submit(fifth.finish());
		gpu.follow(dev, 0);
		Console.print(f"{tooEarly} {all != null && all.offset == 0}, {whole} in use, {dst.readBytes(1020, 4)[3]}");
		// Keep one upload in flight so the next one has to wrap instead of starting with an empty ring.
		MemoryRange<u8> data = filled(768, 0);
		MemoryRange<u8> got = filled(data.length, 0);
		i64 previous = 0;
		i64 wraps = 0;
		i64 wrong = 0;
		for (i64 frame = 0; frame < 8; frame += 1) {
			gpu.follow(dev, 1);
			GPUCommandEncoder next = dev.createCommandEncoder();
			UploadSlice? part = ring.slice(next, data.length);
			if (part == null) { throw StateError("two uploads should fit"); }
			wraps += part.offset < previous ? 1 : 0;
			previous = part.offset;
			data[0] = u8(frame + 1);
			data[data.length - 1] = u8(255 - frame);
			part.write(0, data);
			part.copyToBuffer(dst, 256);
			dev.queue.submit(next.finish());
			dst.readInto(256, got);
			wrong += got[0] == data[0] && got[got.length - 1] == data[data.length - 1] ? 0 : 1;
		}
		gpu.follow(dev, 0);
		GPUCommandEncoder last = dev.createCommandEncoder();
		bool reclaimed = ring.slice(last, 256) != null && ring.usedBytes == 256;
		last.reset();
		Console.print(f"{wraps > 1} wrapped, {wrong} stale uploads, reclaimed {reclaimed}");
	} finally { dst.close(); } } finally { dev.close(); }
}

string polled(ReadbackRing ring, i64 ticket, MemoryRange<u8> into) {
	switch (ring.pollReadback(ticket, into)) {
		case ReadbackPollResult.Ready(n): return f"{n} ready";
		case ReadbackPollResult.Pending: return "pending";
		case ReadbackPollResult.Unknown: return "unknown";
	}
}

void readbacks() {
	SlowGPU gpu = SlowGPU();
	GPUDevice dev = gpu.open(); try {
	GPUBuffer src = dev.createBuffer(64, BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_MAP_WRITE); try {
		src.writeBytes(0, filled(64, 9));
		ReadbackRing ring = ReadbackRing(dev, 2, 64);
		MemoryRange<u8> got = MemoryRange.allocate<u8>(64);
		// A dropped encoder: the ticket never becomes ready, and its slot is free again.
		GPUCommandEncoder unused = dev.createCommandEncoder();
		i64 dropped = ring.requestCopy(unused, src, 0, 64) || 0;
		i64 waiting = ring.activeCount;
		unused.reset();
		submitEmpty(dev);
		Console.print(f"{ring.isReady(dropped)} {ring.cancel(dropped)}, {waiting} and {ring.activeCount} active");
		// Submitted, but cancelled: the GPU may write to the slot until it is done.
		gpu.follow(dev, 0);
		GPUCommandEncoder enc = dev.createCommandEncoder();
		i64 first = ring.requestCopy(enc, src, 0, 64) || 0;
		i64 second = ring.requestCopy(enc, src, 0, 32) || 0;
		dev.queue.submit(enc.finish());
		Console.print(f"{ring.isReady(first)} {ring.cancel(first)} {ring.cancel(first)} {ring.activeCount}");
		GPUCommandEncoder next = dev.createCommandEncoder();
		Console.print(f"{ring.requestCopy(next, src, 0, 4) == null} {ring.pollNextReady(got) == null}");
		gpu.follow(dev, 0);
		Console.print(f"{ring.isReady(first)} {ring.isReady(second)} {ring.requestCopy(next, src, 0, 4) != null}");
		var (which, _, length) = ring.pollNextReady(got) || (0, 0, 0);
		Console.print(f"{which == second} {length} {got[31]} {got[32]}");
		next.reset();
		// Two submitted copies from different offsets. Only the first fence passes.
		MemoryRange<u8> bytes = MemoryRange.allocate<u8>(16);
		for (i64 i = 0; i < 8; i += 1) {
			bytes[i] = u8(10 + i);
			bytes[8 + i] = u8(40 + i);
		}
		src.writeBytes(4, bytes);
		GPUCommandEncoder one = dev.createCommandEncoder();
		i64 asked = ring.requestCopy(one, src, 4, 8, 101) || 0;
		dev.queue.submit(one.finish());
		GPUCommandEncoder two = dev.createCommandEncoder();
		i64 later = ring.requestCopy(two, src, 12, 8, 102) || 0;
		dev.queue.submit(two.finish());
		got.fill(61);
		string early = polled(ring, asked, got);
		Console.print(f"{early}, {ring.activeCount} active, untouched {got == filled(64, 61)}");
		gpu.follow(dev, 1);
		string ready = polled(ring, asked, got);
		string consumed = polled(ring, asked, got);
		bool blocked = ring.pollNextReady(got) == null;
		Console.print(f"{ready}, {consumed}, {got[0]} {got[7]} {got[8]}, next pending {blocked}, {ring.activeCount} active");
		gpu.follow(dev, 0);
		var (arrived, tag, count) = ring.pollNextReady(got) || (0, 0, 0);
		Console.print(f"{arrived == later} {tag} {count}, {got[0]} {got[7]} {got[8]}, empty {ring.pollNextReady(got) == null}, {ring.activeCount} active");
		// Cancel both copies. The second was submitted first, and only its fence passes.
		one.reset();
		two.reset();
		i64 a = ring.requestCopy(one, src, 0, 4) || 0;
		i64 b = ring.requestCopy(two, src, 4, 4) || 0;
		i64 fence = dev.queue.submit(two.finish());
		dev.queue.submit(one.finish());
		bool cancelled = ring.cancel(a) && ring.cancel(b);
		i64 before = Runtime.allocationCount();
		bool busy = ring.requestCopy(next, src, 0, 4) == null;
		gpu.done = fence;
		// Nothing else polls the queue. The next request must find the finished slot on its own.
		i64 replacement = ring.requestCopy(next, src, 0, 4) || 0;
		bool reused = replacement != 0 && replacement != b && ring.requestCopy(next, src, 0, 4) == null;
		i64 allocations = Runtime.allocationCount() - before;
		Console.print(f"{cancelled} {busy} {reused}, {polled(ring, b, got)}, {ring.activeCount} active, {allocations} allocations");
		next.reset();
		gpu.follow(dev, 0);
		// Five turns around both slots. A copy is asked for while the one before it waits, and each brings its own bytes.
		i64 stale = 0;
		for (i64 turn = 0; turn <= 10; turn += 1) {
			if (turn < 10) {
				src.writeBytes(0, filled(64, u8(100 + turn)));
				GPUCommandEncoder around = dev.createCommandEncoder();
				ring.requestCopy(around, src, 0, 64, turn);
				dev.queue.submit(around.finish());
			}
			gpu.follow(dev, turn < 10 ? 1 : 0);
			if (turn > 0) {
				var (_, number, size) = ring.pollNextReady(got) || (0, -1, 0);
				stale += number == turn - 1 && size == 64 && got == filled(64, u8(99 + turn)) ? 0 : 1;
			}
		}
		Console.print(f"{stale} stale readbacks, {ring.activeCount} active");
	} finally { src.close(); } } finally { dev.close(); }
}

/// Rows of upload memory that are written one at a time arrive as a picture.
void rows(GPUDevice dev) {
	GPUTexture tex = dev.createTexture(70, 40, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_COPY_DST | TEXTURE_USAGE_COPY_SRC); try {
		UploadRing ring = UploadRing(dev, 65536, 32768);
		GPUCommandEncoder enc = dev.createCommandEncoder("rows");
		UploadSlice? to = ring.textureSlice(enc, GPUFormat.RGBA8Unorm, 64, 32);
		if (to != null) {
			MemoryRange<u8> row = MemoryRange.allocate<u8>(256);
			for (i64 y = 0; y < 32; y += 1) {
				row.fill(u8(100 + y));
				to.writeRow(y, row.sliceTo(128));
				row.fill(u8(200 + y));
				to.write(y * to.rowPitch + 128, row.sliceTo(128));
			}
			try { to.writeRow(32, row); Console.print("outside: accepted"); } catch (IError e) { Console.print(f"outside: {e.message()}"); }
			to.copyToTexture(tex, 0, 0, 6, 8);
			dev.queue.waitFor(dev.queue.submit(enc.finish()));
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
void picture(GPUDevice dev) {
	TileStore store = TileStore(dev, 16, 16, GPUFormat.R8Unorm, 26, 16384, JobGroup(2, 1)); try {
	Atomic<i64> made = Atomic<i64>(0);
	TilePyramid pic = TilePyramid(store, 99990, 99990, (TileKey tile, TileLODState stage, MemoryRange<u8> into, i64 rowPitch) => {
		made.add(tile.level == 0 ? 1 : 0);
		paint(tile, stage, into, rowPitch);
	}); try {
		i64 wrong = 0;
		i64 blurred = 0;
		i64 needed = 0;
		for (i64 place = 30; place >= 0; place -= 1) {
			f64 x = 99930.0 - f64(place) * 1000.0;
			Vector<bool> sharp = Vector<bool>();
			sharp.resize(24, false);
			for (i64 f = 0; f < 3000 && (f == 0 || !pic.isComplete); f += 1) {
				frame(dev, store, pic, x, 99950.0, 86.0, 60.0, 1.0);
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
	} finally { pic.close(); } } finally { store.close(); }
}

/// A worker that has the memory of a tile, and writes it only when it's told to.
class Writer {
	private BlockingQueue<i64> gate = BlockingQueue<i64>();
	private BlockingQueue<i64> started = BlockingQueue<i64>();
	private BlockingQueue<i64> written = BlockingQueue<i64>();
	private TilePyramid? picture = null;

	public Writer() {}

	/// Returns when the worker has the memory.
	public void start(GPUDevice dev, TileStore store) {
		BlockingQueue<i64> gate = self.gate;
		BlockingQueue<i64> started = self.started;
		BlockingQueue<i64> written = self.written;
		Atomic<i64> isFirst = Atomic<i64>(1);
		TilePyramid made = TilePyramid(store, 1000, 600, (TileKey tile, TileLODState stage, MemoryRange<u8> into, i64 rowPitch) => {
			if (isFirst.trySet(1, 0)) {
				started.push(1);
				gate.pop();
				into.fillRange(9, 0, into.length);
				i64 wrong = 0;
				for (i64 i = 0; i < into.length; i += 1) { wrong += into[i] == 9 ? 0 : 1; }
				written.push(wrong);
			}
		});
		self.picture = made;
		frame(dev, store, made, 0.0, 0.0, 120.0, 80.0, 1.0);
		started.pop();
	}

	/// Lets it write, and returns how many bytes it didn't find again.
	public i64 finish() {
		self.gate.push(1);
		return self.written.pop() || 1000000;
	}

	~Writer() {
		try { self.gate.push(1); } catch (IError ignored) {}
	}
}

/// A buffer that closes with it.
class Other {
	public GPUBuffer buffer;
	public Other(@closes GPUBuffer buffer) { self.buffer = buffer; }
	~Other() { self.buffer.close(); }
}

/// Closes the store, and the device too if `all`, while a worker still has the memory of a tile and writes it afterwards.
/// That memory stays its own: buffers made after the store has closed don't get it.
void closes(Function<GPUDevice()> open, bool all) {
	Writer writer = Writer();
	i64 wrong = 0;
	GPUDevice dev = open(); try {
		TileStore store = TileStore(dev, 16, 16, GPUFormat.R8Unorm, 80, 4096, JobGroup(1, 4), 2); try {
			writer.start(dev, store);
		} finally { store.close(); }
		if (!all) {
			MemoryRange<u8> sevens = MemoryRange.allocate<u8>(4096);
			sevens.fill(7);
			dev.queue.waitFor(submitEmpty(dev));
			Vector<Other> others = Vector<Other>();
			for (i64 i = 0; i < 64; i += 1) {
				others.push(Other(dev.createBuffer(sevens.length, BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_MAP_WRITE)));
				others[i].buffer.writeBytes(0, sevens);
			}
			wrong += writer.finish();
			for other in others {
				MemoryRange<u8> got = other.buffer.readBytes(0, sevens.length);
				for (i64 i = 0; i < got.length; i += 1) { wrong += got[i] == 7 ? 0 : 1; }
			}
		}
	} finally { dev.close(); }
	if (all) { wrong += writer.finish(); }
	Console.print(f"{wrong} wrong bytes after closing");
}

void main() {
	uploads();
	readbacks();
	GPUDevice cpu = GPUDevice.createSoftware(); try { rows(cpu); picture(cpu); } finally { cpu.close(); }
	closes(() => GPUDevice.createSoftware(), false);
	closes(() => GPUDevice.createSoftware(), true);
	if (isBackendAvailable(GPUBackendKind.Metal)) {
		GPUDevice native = openNativeDevice(); try { rows(native); picture(native); } finally { native.close(); }
		closes(() => openNativeDevice(), false);
		closes(() => openNativeDevice(), true);
	}
}
"""
GONE = "the commands of this UploadSlice were submitted or dropped, so the bytes aren't theirs any more"
RING_LINES = [
    "too much: one frame of this UploadRing can upload from 1 to 1024 bytes, not 1028",
    "true true false",
    "1024 in use",
    "twice: the commands '' use memory of a ring or a TileStore, which was theirs for one submission: record them again",
    "true false true, 1536 in use",
    "1024 in use",
    f"dropped: {GONE}",
    "the GPU refuses it, 1024 in use",
    "1536 and 1024 in use",
    "offsets 0 256, boundary 1 171",
    "false true, 1024 in use, 7",
    "true wrapped, 0 stale uploads, reclaimed true",
    "false false, 1 and 0 active",
    "false true false 1",
    "true true",
    "false true true",
    "true 32 9 0",
    "pending, 2 active, untouched true",
    "8 ready, unknown, 10 17 61, next pending true, 1 active",
    "true 102 8, 40 47 61, empty true, 0 active",
    "true true true, unknown, 1 active, 0 allocations",
    "0 stale readbacks, 0 active",
]
ROW_LINES = [
    "outside: index 8448 out of range for length 8192",
    f"ended: {GONE}",
    "0 wrong bytes",
    "0 wrong parts, complete true, 20 drawn, 0 blurred again, 0 made again",
    "0 wrong bytes after closing",
    "0 wrong bytes after closing",
]

STORE_SRC = SLOW_GPU_SRC + """
import Library.Core.Concurrency.JobQueue;
struct Held {
	i64 stage = 0;
	i64 used = 0;
}

/// The tile of `stage` that wasn't used for the longest time, looked for in the plainest way.
i64 oldest(Vector<Held> held, i64 stage) {
	i64 best = -1;
	for (i64 i = 0; i < held.length; i += 1) {
		if (held[i].stage == stage && (best < 0 || held[i].used < held[best].used)) {
			best = i;
		}
	}
	return best;
}

TileLODState stageOf(i64 rank) {
	return rank == 1 ? TileLODState.LowRes : (rank == 2 ? TileLODState.MidRes : TileLODState.FullRes);
}

/// A tile of one colour in `stage`.
MemoryRange<u8> made(TileStore store, i64 stage, i64 colour) {
	return filled(store.tileBytes(tileMipLevel(stageOf(stage))), u8(colour));
}

/// 30,000 random steps on a store, beside a plain list of what it should have.
void slotModel(JobGroup jobs) {
	i64 slots = 12;
	GPUDevice dev = GPUDevice.createSoftware(); try {
	TileStore store = TileStore(dev, 4, 4, GPUFormat.R8Unorm, i32(slots), 65536, jobs); try {
		Random random = Random(99);
		GPUCommandEncoder enc = dev.createCommandEncoder();
		GPUCommandBuffer cmd = GPUCommandBuffer.empty("tiles");
		Vector<Held> held = Vector<Held>();
		held.resize(100, Held());
		i64 different = 0;
		i64 evicted = 0;
		for (i64 step = 1; step <= 30000; step += 1) {
			store.beginView();
			i64 x = random.nextRange(0, 100);
			TileKey key = TileKey(1, i32(x), 0);
			Held now = held[x];
			now.used = step;
			if (random.nextRange(0, 3) == 0) {
				different += (store.tile(key) != null) == (now.stage > 0) ? 0 : 1;
				held[x] = now;
				continue;
			}
			i64 stage = random.nextRange(1, 4);
			enc.reset();
			bool done = store.put(enc, key, stageOf(stage), made(store, stage, x));
			different += done == (now.stage < stage) ? 0 : 1;
			if (done) {
				enc.finishInto(cmd);
				dev.queue.submit(cmd);
				held[x] = Held();
				i64 inPool = 0;
				for one in held {
					inPool += one.stage == stage ? 1 : 0;
				}
				if (inPool == slots) {
					held[oldest(held, stage)] = Held();
					evicted += 1;
				}
				now.stage = stage;
				held[x] = now;
			}
			i64 count = 0;
			for (i64 i = 0; i < 100; i += 1) {
				different += i64(tileLODRank(store.lodOf(TileKey(1, i32(i), 0)))) == held[i].stage ? 0 : 1;
				count += held[i].stage > 0 ? 1 : 0;
			}
			different += store.residentCount == count ? 0 : 1;
		}
		// Each slot has the pixels of its own tile.
		for (i64 i = 0; i < 100; i += 1) {
			TileEntry? one = store.tile(TileKey(1, i32(i), 0));
			different += one != null && i64(store.texture.readMipBytes(one.mipLevel, one.layer)[0]) != i ? 1 : 0;
		}
		different += store.evictedCount == evicted ? 0 : 1;
		// The tiles that a view shows stay, whatever else comes.
		i64 gone = 0;
		i64 refused = 0;
		for (i64 view = 0; view < 200; view += 1) {
			store.beginView();
			i64 first = random.nextRange(0, 90);
			i64 there = 0;
			for (i64 step = 0; step < 60; step += 1) {
				i64 still = 0;
				for (i64 i = first; i < first + 10; i += 1) {
					still += store.tile(TileKey(1, i32(i), 0)) != null ? 1 : 0;
				}
				gone += still < there ? 1 : 0;
				there = still;
				i64 stage = random.nextRange(1, 4);
				enc.reset();
				if (store.put(enc, TileKey(1, i32(random.nextRange(0, 100)), 0), stageOf(stage), made(store, stage, 0))) {
					enc.finishInto(cmd);
					dev.queue.submit(cmd);
				} else {
					refused += 1;
				}
			}
		}
		Console.print(f"{different} different, {gone} gone, {refused > 0} {evicted > 4000}");
	} finally { store.close(); } } finally { dev.close(); }
}

void storeCases(JobGroup jobs) {
	GPUDevice dev = GPUDevice.createSoftware(); try {
	TileStore store = TileStore(dev, 8, 8, GPUFormat.R8Unorm, 4, 16384, jobs, 1, 4, 2); try {
		// Each stage has slots of its own.
		GPUCommandEncoder enc = dev.createCommandEncoder();
		for (i64 i = 0; i < 12; i += 1) {
			store.put(enc, TileKey(0, i32(i), 0), stageOf(i / 4 + 1), made(store, i / 4 + 1, i));
		}
		dev.queue.submit(enc.finish());
		i64 right = 0;
		for (i64 i = 0; i < 12; i += 1) {
			TileEntry? one = store.tile(TileKey(0, i32(i), 0));
			right += one != null && i64(store.texture.readMipBytes(one.mipLevel, one.layer)[0]) == i ? 1 : 0;
		}
		Console.print(f"{store.residentCount} tiles in 4 layers, {right} right, {store.evictedCount} evicted");
		// The encoder is dropped: the tile isn't there, and the next frame can bring it. Until then no other one can add to it.
		TileKey late = TileKey(0, 0, 9);
		store.beginView();
		GPUCommandEncoder unused = dev.createCommandEncoder();
		store.put(unused, late, TileLODState.LowRes, made(store, 1, 77));
		try { store.put(enc, TileKey(0, 1, 9), TileLODState.LowRes, made(store, 1, 1)); Console.print("accepted"); } catch (StateError e) { Console.print("not with other commands"); }
		unused.reset();
		GPUCommandEncoder next = dev.createCommandEncoder();
		Console.print(f"{store.lodOf(late) == TileLODState.Empty} {store.put(next, late, TileLODState.LowRes, made(store, 1, 78))}");
		dev.queue.submit(next.finish());
		TileEntry? got = store.tile(late);
		Console.print(got == null ? 0 : i32(store.texture.readMipBytes(2, got.layer)[0]));
		// The wrong size is an error for the caller. What a worker can't make is remembered, and not asked for again.
		GPUCommandEncoder last = dev.createCommandEncoder();
		try { store.put(last, TileKey(1, 0, 0), TileLODState.FullRes, filled(5, 0)); } catch (InvalidArgumentError e) { Console.print(e.message()); }
		@send Function<void(TileKey, TileLODState, MemoryRange<u8>, i64)> fails = (TileKey key, TileLODState lod, MemoryRange<u8> into, i64 rowPitch) => { throw StateError("unreadable"); };
		store.request(TileKey(1, 1, 0), TileLODState.FullRes, fails);
		for (i64 i = 0; i < 2000 && store.failedCount == 0; i += 1) {
			store.upload(last);
			Clock.sleepMillis(1);
		}
		Console.print(f"{store.failedCount} failed: {store.lastFailure}, again {store.request(TileKey(1, 1, 0), TileLODState.FullRes, fails)}");
		// The more urgent ones get the four requests. A new view keeps the one that it repeats, and drops the others.
		BlockingQueue<i64> gate = BlockingQueue<i64>();
		BlockingQueue<i64> started = BlockingQueue<i64>();
		JobQueue<i64> other = JobQueue<i64>(jobs, 4, (i64 what, RunningJob job) => {
			started.push(what);
			if (what == 1) { gate.pop(); }
		});
		other.add(1, JobPriority.Critical, 0, 3);
		started.pop();
		@send Function<void(TileKey, TileLODState, MemoryRange<u8>, i64)> make = (TileKey key, TileLODState lod, MemoryRange<u8> into, i64 rowPitch) => { into.fillRange(u8(key.x), 0, into.length); };
		i64 taken = 0;
		for (i32 i = 0; i < 6; i += 1) {
			taken += store.request(TileKey(2, i, 0), TileLODState.LowRes, make, 10 - i64(i)) ? 1 : 0;
		}
		bool far = store.request(TileKey(2, 9, 0), TileLODState.LowRes, make, 100) || store.request(TileKey(2, 9, 0), TileLODState.LowRes, make, 0, false);
		i64 before = store.droppedCount;
		store.beginView();
		bool again = store.request(TileKey(2, 5, 0), TileLODState.LowRes, make, 1);
		store.upload(last);
		Console.print(f"{taken} taken, {far} {again}, {before} and {store.droppedCount - before} dropped");
		gate.push(1);
		for (i64 i = 0; i < 2000 && store.lodOf(TileKey(2, 5, 0)) == TileLODState.Empty; i += 1) {
			store.upload(last);
			Clock.sleepMillis(1);
		}
		dev.queue.submit(last.finish());
		TileEntry? asked = store.tile(TileKey(2, 5, 0));
		Console.print(asked == null ? 0 : i32(store.texture.readMipBytes(asked.mipLevel, asked.layer)[0]));
	} finally { store.close(); } } finally { dev.close(); }
}

void main() {
	JobGroup jobs = JobGroup(1, 4);
	slotModel(jobs);
	storeCases(jobs);
}
"""

PYRAMID_SRC = SLOW_GPU_SRC + TILE_SRC + """
import Library.Core.Concurrency.JobQueue;

/// Shows pictures of different sizes along the same path, and counts what a frame costs.
i64 costs(JobGroup jobs, i64 side) {
	SlowGPU gpu = SlowGPU();
	GPUDevice dev = gpu.open(); try {
	i64 start = Runtime.allocationCount();
	TileStore store = TileStore(dev, 16, 16, GPUFormat.R8Unorm, 96, 4096, jobs, 2); try {
	TilePyramid pic = TilePyramid(store, side, side, paint); try {
		i64 taken = Runtime.allocationCount() - start;
		i64 mostLookups = 0;
		i64 mostDrawn = 0;
		i64 blank = 0;
		for (i64 f = 0; f < 400; f += 1) {
			// Right and down, while the scale goes from 1 to 1/8 and back.
			f64 scale = 1.0 / (1.0 + 7.0 * f64(f < 200 ? f : 400 - f) / 200.0);
			frame(dev, store, pic, 700.0 + f64(f) * 5.0, 900.0 + f64(f) * 3.0, 128.0, 96.0, scale);
			gpu.follow(dev, 1);
			mostLookups = Math.max(mostLookups, pic.lookupCount);
			mostDrawn = Math.max(mostDrawn, pic.drawCount);
			blank += f > 50 && pic.drawCount == 0 ? 1 : 0;
		}
		// How many lookups a frame needs depends on what the workers have made. A tile in view takes at most 5, twice in a frame
		// with uploads, and one ahead takes 1. There are 94 of both at most, and 1 and up to 20 for coarser ones: 961.
		Console.print(f"{side} pixels, {pic.levelCount} levels: at most {mostDrawn} drawn, more than 961 looked for: {mostLookups > 961}, {blank} blank frames");
		return taken;
	} finally { pic.close(); } } finally { store.close(); } } finally { dev.close(); }
}

/// When a tile should be made for the last view of `order`, which starts at 5114, 7000 and moves to the right: lower numbers
/// first, and from 3000000 not at all.
@send i64 turnOf(TileKey tile, TileLODState stage) {
	if (tile.level == 13 || tile.level == 2) {
		return tile.level == 13 ? 0 : 1;
	}
	i64 left = i64(tile.x) * 16;
	i64 dx = left + 8 - 5162;
	i64 dy = i64(tile.y) * 16 + 8 - 7032;
	i64 far = (dx * dx + dy * dy) / 16;
	// In seven frames the view starts at 5156. What has left it by then is made in half resolution only, and what is still
	// to the right of it in a quarter.
	bool inView = left + 16 > 5114 && left < 5210 && stage == (left < 5152 ? TileLODState.MidRes : TileLODState.FullRes);
	return far + (inView ? 1000000 : (stage == TileLODState.LowRes && left >= 5210 ? 2000000 : 3000000));
}

/// Which tiles are made, and in which order, when the workers were busy while the view moved.
void order(JobGroup jobs) {
	GPUDevice dev = GPUDevice.createSoftware(); try {
	TileStore store = TileStore(dev, 16, 16, GPUFormat.R8Unorm, 96, 4096, jobs, 2, 128); try {
	BlockingQueue<i64> made = BlockingQueue<i64>();
	TilePyramid pic = TilePyramid(store, 100000, 100000, (TileKey tile, TileLODState stage, MemoryRange<u8> into, i64 rowPitch) => {
		made.push(turnOf(tile, stage));
	}); try {
		BlockingQueue<i64> gate = BlockingQueue<i64>();
		BlockingQueue<i64> started = BlockingQueue<i64>();
		JobQueue<i64> other = JobQueue<i64>(jobs, 4, (i64 what, RunningJob job) => {
			started.push(what);
			if (what == 1) { gate.pop(); }
		});
		other.add(1, JobPriority.Critical, 0, 3);
		started.pop();
		GPUCommandEncoder enc = dev.createCommandEncoder();
		for (i64 f = 0; f < 20; f += 1) {
			pic.show(enc, 5000.0 + 6.0 * f64(f), 7000.0, 96.0, 64.0, 1.0);
		}
		// This runs after all the others.
		other.add(2, JobPriority.Background, 0, 3);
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
		Console.print(f"{late} too late, {kinds[0]} coarse, {kinds[1]} in view, {kinds[2] > 0} ahead, {kinds[3]} for nothing, {store.droppedCount > 0} dropped");
	} finally { pic.close(); } } finally { store.close(); } } finally { dev.close(); }
}

/// A small picture with a tile that can't be made at first: it is asked for once. Standing still and moving allocate nothing.
void quiet(JobGroup jobs) {
	GPUDevice dev = GPUDevice.createSoftware(); try {
	TileStore store = TileStore(dev, 16, 16, GPUFormat.R8Unorm, 80, 4096, jobs, 2); try {
	Atomic<i64> tries = Atomic<i64>(0);
	TilePyramid pic = TilePyramid(store, 100, 60, (TileKey tile, TileLODState stage, MemoryRange<u8> into, i64 rowPitch) => {
		if (tile.level == 0 && tile.x == 1 && tile.y == 1 && tries.add(1) == 0) {
			throw StateError("unreadable");
		}
	}); try {
		for (i64 round = 0; round < 2; round += 1) {
			// All tiles arrive that can.
			for (i64 f = 0; f < 3000 && (f < 100 || pic.missingCount > 1 - round); f += 1) {
				frame(dev, store, pic, 0.0, 0.0, 120.0, 80.0, 1.0);
			}
			GPUCommandEncoder enc = dev.createCommandEncoder();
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
			Console.print(f"{pic.drawCount} drawn, {pic.missingCount} missing after {tries.get()} tries, {looked} looked for and {still} allocations standing still, {moving} moving, {store.failedCount} {store.lastFailure}, the last is {part.width} x {part.height} to {part.u1} {part.v1}");
			store.retryFailed();
		}
	} finally { pic.close(); } } finally { store.close(); } } finally { dev.close(); }
}

/// The left tile is closer to the centre. It finishes while the preview and the right tile are still being made.
void preview(JobGroup jobs, bool fails) {
	GPUDevice dev = GPUDevice.createSoftware(); try {
	TileStore store = TileStore(dev, 16, 16, GPUFormat.R8Unorm, 4, 4096, jobs); try {
	BlockingQueue<i64> held = BlockingQueue<i64>();
	BlockingQueue<i64> coarse = BlockingQueue<i64>();
	BlockingQueue<i64> right = BlockingQueue<i64>();
	TilePyramid pic = TilePyramid(store, 32, 16, (TileKey tile, TileLODState stage, MemoryRange<u8> into, i64 rowPitch) => {
		if (tile.level > 0) {
			held.push(1);
			coarse.pop();
			if (fails) { throw StateError("no preview"); }
		} else if (tile.x == 1) {
			held.push(1);
			right.pop();
		}
		paint(tile, stage, into, rowPitch);
	}); try {
		frame(dev, store, pic, 0.0, 0.0, 24.0, 16.0, 1.0);
		held.pop();
		held.pop();
		frame(dev, store, pic, 0.0, 0.0, 24.0, 16.0, 1.0);
		i64 early = pic.drawCount;
		i64 missing = pic.missingCount;
		coarse.push(1);
		for (i64 f = 0; f < 3000 && pic.drawCount == 0; f += 1) {
			frame(dev, store, pic, 0.0, 0.0, 24.0, 16.0, 1.0);
		}
		i64 shown = pic.drawCount;
		// If the preview failed, only the 16 pixels on the left are available until the right tile arrives.
		i64 wrong = wrongParts(pic, store, 0.0, 0.0, fails ? 16.0 : 24.0, 16.0, 1.0, 32.0);
		right.push(1);
		for (i64 f = 0; f < 3000 && !pic.isComplete; f += 1) {
			frame(dev, store, pic, 0.0, 0.0, 24.0, 16.0, 1.0);
		}
		wrong += wrongParts(pic, store, 0.0, 0.0, 24.0, 16.0, 1.0, 32.0);
		Console.print(f"{early} drawn with {missing} missing, then {shown}, then {pic.drawCount}, complete {pic.isComplete}, {wrong} wrong, {store.failedCount} failed");
	} finally { pic.close(); } } finally { store.close(); } } finally { dev.close(); }
}

/// A random walk over a picture whose every texel is known, on a GPU that is behind, with frames that are lost.
void walk(JobGroup jobs) {
	SlowGPU gpu = SlowGPU();
	GPUDevice dev = gpu.open(); try {
	TileStore store = TileStore(dev, 16, 16, GPUFormat.R8Unorm, 64, 8192, jobs, 2, 16); try {
	f64 side = 20000.0;
	TilePyramid pic = TilePyramid(store, 20000, 20000, paint); try {
		Random random = Random(5);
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
			GPUCommandEncoder enc = dev.createCommandEncoder();
			pic.show(enc, x, y, 100.0, 60.0, scale);
			// Some frames never get to the GPU, and it refuses others. Their tiles come again.
			i64 outcome = random.nextRange(0, 16);
			if (outcome == 0) {
				continue;
			}
			gpu.refuses = outcome == 1;
			try { dev.queue.submit(enc.finish()); } catch (StateError refused) {}
			gpu.refuses = false;
			if (outcome == 1) {
				continue;
			}
			gpu.follow(dev, random.nextRange(0, 5));
			if (f % 4 == 0) {
				wrong += wrongParts(pic, store, x, y, 100.0, 60.0, scale, side);
				Clock.sleepMillis(1);
			}
		}
		// Then the view stands still, and every tile comes.
		for (i64 rest = 0; rest < 3000 && (rest == 0 || !pic.isComplete); rest += 1) {
			frame(dev, store, pic, 9000.0, 9000.0, 100.0, 60.0, 1.0);
			gpu.follow(dev, 0);
		}
		wrong += wrongParts(pic, store, 9000.0, 9000.0, 100.0, 60.0, 1.0, side);
		bool complete = pic.isComplete;
		i64 outside = pic.show(dev.createCommandEncoder(), 1.0e12, -1.0e12, 100.0, 60.0, 1.0);
		outside += pic.show(dev.createCommandEncoder(), 20000.0, 5.0, 9.0, 9.0, 1.0);
		Console.print(f"{outside} drawn outside, {wrong} wrong, complete {complete}, {store.failedCount} failed, {store.droppedCount > 100}");
	} finally { pic.close(); } } finally { store.close(); } } finally { dev.close(); }
}

/// Someone makes the jobs of the lane stale while the view stands still: the tiles are asked for again.
void staleLane(JobGroup jobs) {
	BlockingQueue<i64> gate = BlockingQueue<i64>();
	BlockingQueue<i64> started = BlockingQueue<i64>();
	Atomic<i64> isFirst = Atomic<i64>(1);
	GPUDevice dev = GPUDevice.createSoftware(); try {
	TileStore store = TileStore(dev, 16, 16, GPUFormat.R8Unorm, 80, 4096, jobs, 2); try {
	TilePyramid pic = TilePyramid(store, 1000, 600, (TileKey tile, TileLODState stage, MemoryRange<u8> into, i64 rowPitch) => {
		if (isFirst.trySet(1, 0)) {
			started.push(1);
			gate.pop();
		}
		paint(tile, stage, into, rowPitch);
	}); try {
		frame(dev, store, pic, 0.0, 0.0, 120.0, 80.0, 1.0);
		started.pop();
		jobs.startGeneration(2);
		gate.push(1);
		for (i64 f = 0; f < 3000 && !pic.isComplete; f += 1) {
			frame(dev, store, pic, 0.0, 0.0, 120.0, 80.0, 1.0);
		}
		Console.print(f"complete {pic.isComplete}, {wrongParts(pic, store, 0.0, 0.0, 120.0, 80.0, 1.0, 600.0)} wrong");
	} finally { pic.close(); } } finally { store.close(); } } finally { dev.close(); }
}

/// A picture closes while a worker is still in its `fill`, which nobody waits for, and its store shows another one. The late
/// tile has the name of one that the second picture shows, but doesn't get there.
void another(JobGroup jobs) {
	BlockingQueue<i64> gate = BlockingQueue<i64>();
	BlockingQueue<i64> started = BlockingQueue<i64>();
	BlockingQueue<i64> ended = BlockingQueue<i64>();
	Atomic<i64> isFirst = Atomic<i64>(1);
	GPUDevice dev = GPUDevice.createSoftware(); try {
	TileStore store = TileStore(dev, 16, 16, GPUFormat.R8Unorm, 80, 4096, jobs, 2); try {
	TilePyramid first = TilePyramid(store, 1000, 600, (TileKey tile, TileLODState stage, MemoryRange<u8> into, i64 rowPitch) => {
		if (isFirst.trySet(1, 0)) {
			started.push(1);
			gate.pop();
			into.fillRange(1, 0, into.length);
			ended.push(1);
		}
	}); try {
		frame(dev, store, first, 0.0, 0.0, 120.0, 80.0, 1.0);
		started.pop();
	} finally { first.close(); }
	TilePyramid pic = TilePyramid(store, 1000, 600, paint); try {
		frame(dev, store, pic, 0.0, 0.0, 120.0, 80.0, 1.0);
		gate.push(1);
		ended.pop();
		for (i64 f = 0; f < 3000 && !pic.isComplete; f += 1) {
			frame(dev, store, pic, 0.0, 0.0, 120.0, 80.0, 1.0);
		}
		Console.print(f"another picture: complete {pic.isComplete}, {wrongParts(pic, store, 0.0, 0.0, 120.0, 80.0, 1.0, 600.0)} wrong");
	} finally { pic.close(); } } finally { store.close(); } } finally { dev.close(); }
}

void main() {
	order(JobGroup(1, 4));
	staleLane(JobGroup(1, 4));
	another(JobGroup(2, 4));
	JobGroup jobs = JobGroup(3, 4);
	Console.print(f"as much memory: {costs(jobs, 4096) == costs(jobs, 100000)}");
	quiet(jobs);
	preview(JobGroup(2, 1), false);
	preview(JobGroup(2, 1), true);
	walk(jobs);
}
"""


class GpuMemoryTests(unittest.TestCase):
    def test_the_gpu_never_reads_bytes_that_were_handed_out_again(self):
        self.assertEqual(run_gpu_app("UploadModel", UPLOAD_MODEL_SRC), [
            "0 handed out early, 0 misaligned, 0 allocations, true true true true", "true, 24576 in use",
        ])

    def test_full_rings_dropped_encoders_and_rows(self):
        # A worker keeps writing after close. Run it on a host with threads, on software and also Metal where available.
        native = sys.platform == "darwin" and os.path.isdir("/System/Library/Frameworks/Metal.framework")
        self.assertEqual(run_gpu_app("RingCases", RING_CASES_SRC), RING_LINES + ROW_LINES * (2 if native else 1))

    def test_a_store_agrees_with_a_plain_list_and_survives_lost_frames(self):
        self.assertEqual(run_gpu_app("TileStores", STORE_SRC), [
            "0 different, 0 gone, true true",
            "12 tiles in 4 layers, 12 right, 0 evicted",
            "not with other commands",
            "true true",
            "78",
            "tile has 5 bytes, but its TileStore needs 64 at this stage",
            "1 failed: unreadable, again false",
            "6 taken, false true, 2 and 3 dropped",
            "5",
        ])

    def test_a_frame_costs_the_same_for_a_picture_of_any_size(self):
        self.assertEqual(run_gpu_app("TilePictures", PYRAMID_SRC), [
            "0 too late, 7 coarse, 35 in view, true ahead, 0 for nothing, true dropped",
            "complete true, 0 wrong",
            "another picture: complete true, 0 wrong",
            "4096 pixels, 9 levels: at most 90 drawn, more than 961 looked for: false, 0 blank frames",
            "100000 pixels, 14 levels: at most 90 drawn, more than 961 looked for: false, 0 blank frames",
            "as much memory: true",
            "28 drawn, 1 missing after 1 tries, 0 looked for and 0 allocations standing still, 0 moving, 1 unreadable, the last is 4 x 12 to 0.25 0.75",
            "28 drawn, 0 missing after 2 tries, 0 looked for and 0 allocations standing still, 0 moving, 1 unreadable, the last is 4 x 12 to 0.25 0.75",
            "0 drawn with 1 missing, then 2, then 2, complete true, 0 wrong, 0 failed",
            "0 drawn with 1 missing, then 1, then 2, complete true, 0 wrong, 1 failed",
            "0 drawn outside, 0 wrong, complete true, 0 failed, true",
        ])


if __name__ == "__main__":
    unittest.main()
