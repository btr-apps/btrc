"""Shared software device and tile checks for the GPU memory programs."""

# A device that has finished nothing until the test says so, and on which waiting is an error.
SLOW_GPU_SRC = """import Library.Core.Concurrency.{Atomic, BlockingQueue};
import Library.Core.Math.Random;
import Library.Core.Memory.Runtime;
import Library.Core.Time.Clock;
import Library.GPU.{CommandEncoder, Device, Format, PipelineDesc, Settings, SoftwareBackend};
import Library.GPU.{ReadbackRing, Tile, TilePyramid, TileStore, UploadRing};

class SlowGPU extends SoftwareBackend {
	public i64 done = 0;
	public i64 submitAllocations = 0;
	public bool refuses = false;

	public SlowGPU() { super(); }
	public override void submitCommandBuffer(GPUCommandBuffer cmd, i64 ticket, SwapchainFrame? frame) {
		if (self.refuses) { throw StateError("the GPU refuses it"); }
		super.submitCommandBuffer(cmd, ticket, frame);
	}
	public override i64 pollCompletedFence() { return self.done; }
	public override void waitForFence(i64 ticket) { throw StateError("the frame waited for the GPU"); }

	/// Makes the GPU `behind` submissions late, but never undoes what it has finished.
	void follow(GPUDevice dev, i64 behind) {
		self.done = Math.max(self.done, dev.queue.fence.submittedValue - behind);
		dev.queue.poll();
	}

	/// Submits what `enc` has, and returns the ticket, or 0 if the GPU refuses it. The queue allocates for that, which is
	/// counted here.
	i64 submit(GPUDevice dev, GPUCommandEncoder enc, GPUCommandBuffer cmd) {
		enc.finishInto(cmd);
		i64 before = Runtime.allocationCount();
		i64 ticket = 0;
		try { ticket = dev.queue.submit(cmd); } catch (IError refused) {}
		self.submitAllocations += Runtime.allocationCount() - before;
		return ticket;
	}

	GPUDevice open() {
		return GPUDevice.create(self, GPULimits());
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
@send void paint(TileKey tile, TileLODState stage, MemoryRange<u8> into, i64 rowPitch) {
	i32 mip = tileMipLevel(stage);
	i64 side = i64(16) >> mip;
	i64 step = i64(1) << (tile.level + mip);
	for (i64 y = 0; y < side; y += 1) {
		for (i64 x = 0; x < side; x += 1) {
			into[y * rowPitch + x] = colourAt((i64(tile.x) * side + x) * step + step / 2, (i64(tile.y) * side + y) * step + step / 2);
		}
	}
}

/// One frame of a picture on `w` x `h` screen pixels.
void frame(GPUDevice dev, TileStore store, TilePyramid pic, f64 x, f64 y, f64 w, f64 h, f64 scale) {
	GPUCommandEncoder enc = dev.createCommandEncoder("picture");
	pic.show(enc, x, y, w, h, scale);
	dev.queue.submit(enc.finish());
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
