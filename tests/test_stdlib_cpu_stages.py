"""Vertex and pixel functions on the software device: the CPU runs the bodies that a GPU runs, and draws the same picture.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_stdlib_cpu_stages.py
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from test_stdlib_gpu_xplat import LANGUAGE, build, make_gpu_app, run_shader_app

SHADERS = """
public struct Point {
	public f32x2 place;
	public f32x2 uv;
}

public struct Sprite {
	public f32x2 move;
	public f32 size;
	public u32 layer;
	public f32x4 tint;
}

public struct Vertex {
	@position public f32x4 position;
	public f32x2 uv;
	public u32 layer;
	@flat public f32x4 tint;
	public f32 depth;
}

/// A corner of a sprite. With a `lean`, its right side is farther away.
@gpu(vertex) public Vertex spread(@vertexInput Point point, @vertexInput(instance) Sprite sprite, f32 lean) {
	f32x2 at = point.place * sprite.size + sprite.move;
	f32 w = 1.0 + point.uv.x * lean;
	return Vertex(f32x4(at.x * w, at.y * w, 0.5 * w, w), point.uv, sprite.layer, sprite.tint * (GPU.vertexIndex() % 3 == 0 ? f32(1.0) : f32(0.5)), w);
}

f32x4 faded(f32x4 color, Vertex at) {
	return f32x4(color.x, color.y, color.z / at.depth, 1.0);
}

/// A layer of a texture, tinted. The upper left quarter of a sprite isn't drawn.
@gpu(pixel) public f32x4 paint(Vertex at, Texture2DArray<f32> pages, Sampler smooth) {
	// Every row has the same ramp. Its projected horizontal spacing selects the mip level.
	// Sample before discarding so that all four pixels contribute to the derivatives.
	f32x4 texel = sample(pages, smooth, f32x2(at.uv.x, 0.5), at.layer);
	if (at.uv.x < 0.5 && at.uv.y < 0.5) {
		discardPixel();
	}
	return faded(texel * at.tint, at);
}

/// Integers: the pixel's place as the position and as the function has it, and the layer.
@gpu(pixel) public u32x4 number(Vertex at, u32 add) {
	return u32x4(u32(at.position.x), u32(GPU.pixelPosition().y), at.layer, add + GPU.instances());
}

/// A triangle over the whole picture, with nothing but the number of the vertex.
@gpu(vertex) public f32x4 cover() {
	u32 n = GPU.vertexIndex();
	return f32x4(n == 1 ? f32(3.0) : f32(-1.0), n == 2 ? f32(3.0) : f32(-1.0), 0.0, 1.0);
}

@gpu(pixel) public f32x4 plain(f32x4 color) {
	return color;
}

/// The instances are the elements of the buffer.
@gpu(vertex) public f32x4 each(@vertexInput(instance) f32x4 point) {
	return point;
}
""".replace(" + GPU.instances()", "")

MAIN = """
@NATIVE@import Library.GPU.{CommandEncoder, Device, PipelineDesc, Queue, RenderPassDesc, ShaderCalls, SoftwareBackend};
import Library.GPU.{Format, ResourceTable, Settings, ShaderModule};
import Library.Core.Bytes.Bytes;
import Library.Core.MemoryRange;
import Stages.Shaders;

const i32 SIDE = 64;
const u32 TARGET = TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC;

/// What the draws read: a square as a strip, two sprites, and a texture with two layers of four levels. The first sprite
/// shows it as large as it is, and the second one smaller, between two levels.
class Scene {
	GPUDevice device;
	ShaderCalls shaders;
	GPUBuffer points;
	GPUBuffer sprites;
	GPUTexture pages;
	GPUSampler smooth;

	Scene(GPUDevice device) {
		self.device = device;
		self.shaders = ShaderCalls(device);
		self.points = device.createBuffer(64, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_DST);
		self.sprites = device.createBuffer(64, BUFFER_USAGE_STORAGE | BUFFER_USAGE_COPY_DST);
		self.pages = device.createTexture(32, 32, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_COPY_DST, 4, 2);
		self.smooth = device.createSampler();
		self.fill();
	}

	private void floats(GPUBuffer buffer, Vector<f32> all) {
		MemoryRange<u8> given = MemoryRange.allocate<u8>(all.length * 4);
		for (i64 n = 0; n < all.length; n += 1) {
			Bytes.writeF32LE(given, n * 4, all[n]);
		}
		// The layers of the two sprites are integers.
		if (all.length == 16 && all[3] == 9.0) {
			Bytes.writeU32LE(given, 12, 1);
			Bytes.writeU32LE(given, 44, 0);
		}
		buffer.writeBytes(0, given);
	}

	private void fill() {
		self.floats(self.points, [-1.0, 1.0, 0.0, 0.0, -1.0, -1.0, 0.0, 1.0, 1.0, 1.0, 1.0, 0.0, 1.0, -1.0, 1.0, 1.0]);
		self.floats(self.sprites, [-0.5, 0.0, 0.5, 9.0, 1.0, 1.0, 1.0, 1.0, 0.5, 0.25, 0.375, 9.0, 1.0, 0.5, 0.25, 1.0]);
		GPUBuffer rows = self.device.createBuffer(8192, BUFFER_USAGE_COPY_SRC | BUFFER_USAGE_COPY_DST);
		try {
			for (i32 layer = 0; layer < 2; layer += 1) {
				for (i32 mip = 0; mip < 4; mip += 1) {
					self.fillLevel(rows, layer, mip, 32 >> mip);
				}
			}
		} finally {
			rows.close();
		}
	}

	/// Red grows to the right and by one step per level. At half tint this keeps the filtered
	/// red away from the midpoint between two bytes. Green is the level and blue the layer.
	private void fillLevel(GPUBuffer rows, i32 layer, i32 mip, i32 side) {
		MemoryRange<u8> texels = MemoryRange.allocate<u8>(8192);
		for (i64 y = 0; y < i64(side); y += 1) {
			for (i64 x = 0; x < i64(side); x += 1) {
				texels[y * 256 + x * 4] = u8((x * 2 + 1) * 127 / i64(side) + i64(mip));
				texels[y * 256 + x * 4 + 1] = u8(mip * 80);
				texels[y * 256 + x * 4 + 2] = u8(255 - layer * 100);
				texels[y * 256 + x * 4 + 3] = 255;
			}
		}
		rows.writeBytes(0, texels);
		GPUCommandEncoder encoder = self.device.createCommandEncoder();
		encoder.copyBufferToTexture(BufferRows(rows.id, 0, 256), TextureRegion(self.pages.id, 0, 0, side, side, mip, layer));
		self.device.queue.submit(encoder.finish());
		self.device.queue.waitIdle();
	}

	@noThrow void close() {
		self.shaders.clear();
		self.points.close();
		self.sprites.close();
		self.pages.close();
		self.smooth.close();
	}

	/// The rows of a picture without what is between them, after a draw of `count` vertices for each instance.
	MemoryRange<u8> drawn(GPUCall corner, GPUCall color, GPUFormat format, i32 count, i32 instances) {
		GPUTexture target = self.device.createTexture(SIDE, SIDE, format, TARGET);
		try {
			GPURenderPipeline pipeline = self.device.createRenderPipeline(RenderPipelineDesc(self.shaders.module(corner), self.shaders.module(color), [ColorTargetState(format)], topology = GPUTopology.TriangleStrip));
			try {
				GPUCommandEncoder encoder = self.device.createCommandEncoder();
				encoder.beginRenderPass(ColorAttachmentDesc(target.id));
				encoder.setRenderPipeline(pipeline.id);
				self.shaders.bind(encoder, corner);
				self.shaders.bind(encoder, color);
				encoder.draw(count, instances);
				encoder.endRenderPass();
				self.device.queue.submit(encoder.finish());
				self.device.queue.waitIdle();
				return target.readMipBytes(0, 0);
			} finally {
				pipeline.close();
			}
		} finally {
			target.close();
		}
	}

	GPUCall sprite(f32 lean) {
		return GPU.call(spread, self.points.argument(), self.sprites.argument(), lean);
	}

	MemoryRange<u8> painted(f32 lean) {
		return self.drawn(self.sprite(lean), GPU.call(paint, self.pages.argument(), self.smooth.argument()), GPUFormat.RGBA8Unorm, 4, 2);
	}

	MemoryRange<u8> numbered() {
		return self.drawn(self.sprite(0.0), GPU.call(number, 5), GPUFormat.RGBA32Uint, 4, 2);
	}
}

string pixel(MemoryRange<u8> picture, i64 x, i64 y) {
	i64 at = (y * i64(SIDE) + x) * 4;
	return f"{picture[at]} {picture[at + 1]} {picture[at + 2]} {picture[at + 3]}";
}

string numbers(MemoryRange<u8> picture, i64 x, i64 y) {
	i64 at = (y * i64(SIDE) + x) * 16;
	return f"{Bytes.readU32LE(picture, at)} {Bytes.readU32LE(picture, at + 4)} {Bytes.readU32LE(picture, at + 8)} {Bytes.readU32LE(picture, at + 12)}";
}

void show(Scene scene) {
	MemoryRange<u8> flat = scene.painted(0.0);
	// The first sprite covers the columns 0 to 31 and the rows 16 to 47.
	Console.print(f"{pixel(flat, 4, 20)}, {pixel(flat, 24, 20)}, {pixel(flat, 4, 40)}, {pixel(flat, 40, 60)}");
	Console.print(f"{pixel(flat, 58, 34)}, {pixel(flat, 40, 34)}");
	MemoryRange<u8> places = scene.numbered();
	Console.print(f"{numbers(places, 4, 20)}, {numbers(places, 48, 24)}, {numbers(places, 40, 60)}");
	MemoryRange<u8> whole = scene.drawn(GPU.call(cover), GPU.call(plain, f32x4(1.0, 0.0, 0.2, 1.0)), GPUFormat.RGBA8Unorm, 3, 1);
	Console.print(f"{pixel(whole, 0, 0)}, {pixel(whole, 63, 63)}");
}

/// How many bytes of two pictures are more than `most` apart.
i64 apart(MemoryRange<u8> a, MemoryRange<u8> b, i64 most) {
	i64 found = a.length == b.length ? 0 : 1;
	for (i64 n = 0; n < Math.min(a.length, b.length); n += 1) {
		found += Math.abs(i64(a[n]) - i64(b[n])) > most ? 1 : 0;
	}
	return found;
}

void main() {
	GPUDevice cpu = GPUDevice.createSoftware();
	try {
		Scene scene = Scene(cpu);
		try {
			show(scene);
			try {
				scene.drawn(GPU.call(each, scene.points.argument()), GPU.call(plain, f32x4(1.0)), GPUFormat.RGBA8Unorm, 3, 5);
			} catch (IError e) {
				Console.print(e.message());
			}
@GPU@		} finally {
			scene.close();
		}
	} finally {
		cpu.close();
	}
}
"""

GPU = """			GPUDevice gpu = openNativeDevice();
			try {
				Scene other = Scene(gpu);
				try {
					show(other);
					Console.print(f"{apart(scene.painted(0.0), other.painted(0.0), 1)} {apart(scene.painted(3.0), other.painted(3.0), 2)} {apart(scene.numbered(), other.numbered(), 0)}");
				} finally {
					other.close();
				}
			} finally {
				gpu.close();
			}
"""


# Red goes from 3 to 251 over the width of a sprite. The second triangle of a sprite has half the tint, from its first vertex.
PICTURES = ["0 0 0 255, 194 0 155 255, 35 0 155 255, 0 0 0 255", "119 8 32 255, 24 8 32 255",
            "4 20 1 5, 48 24 0 5, 0 0 0 1", "255 0 51 255, 255 0 51 255"]


class CpuStages(unittest.TestCase):

    def lines(self, native: bool) -> list[str]:
        with tempfile.TemporaryDirectory() as folder:
            main = MAIN.replace("@GPU@", GPU if native else "").replace(
                "@NATIVE@", "import Library.GPU.NativeDevice;\n" if native else "")
            package = make_gpu_app(Path(folder), "Stages", main)
            (package / "Shaders.btrc").write_text(SHADERS)
            made = build.build(package, Path(folder) / "store", jobs=4, language=LANGUAGE)
            self.assertEqual(made.diagnostics, [])
            return run_shader_app(made.executable, native)

    def test_the_cpu_draws(self):
        """Fields, discarded pixels, layers, a mip level between two, integers, and a buffer that is too short."""
        self.assertEqual(self.lines(False), [*PICTURES, "index 64 out of range for length 64"])

    @unittest.skipUnless(sys.platform in ("darwin", "linux"), "needs a GPU of this system")
    def test_the_gpu_draws_the_same(self):
        lines = self.lines(True)
        self.assertEqual(lines[5:9], PICTURES)
        self.assertEqual(lines[9:], ["0 0 0"])


if __name__ == "__main__":
    unittest.main()
