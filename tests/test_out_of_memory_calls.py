"""Draws of the software device, calls of a script and PNG files whose memory runs out: they throw OutOfMemory, and the next one works.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_out_of_memory_calls
"""

import sys
import tempfile
import unittest
from pathlib import Path

import test_out_of_memory
from test_stdlib_gpu_faults import copy_gpu

# A command buffer that uses 200 buffers. Its list of them has room for 64, and there is no memory for more.
SYNC_CHECK = """import Library.GPU.VulkanHelpers;
import Library.GPU.VulkanSync;

public i64 used(Function<void(i64)> failAt) {
	Vector<VkSyncTrack> all = [];
	for (i64 i = 0; i < 200; i += 1) { all.push(VkSyncTrack(1)); }
	VkSyncRecorder recorder = VkSyncRecorder();
	failAt(1);
	try {
		for each in all { recorder.useBuffer(each, VkUse.copyTarget()); }
	} catch (OutOfMemory error) {
		recorder.rollback();
	} finally { failAt(0); }
	for each in all { recorder.useBuffer(each, VkUse.copyTarget()); }
	recorder.commit(7);
	i64 noted = 0;
	for each in all { noted += each.lastSerial == 7 && !each.recording ? 1 : 0; }
	return noted;
}
"""


class OutOfMemoryCalls(test_out_of_memory.FailingMemory):
    def test_draws_that_have_no_room(self):
        """The lists of vertices, triangles and levels of detail of the software device grow together, or the next draw writes behind one."""
        self.prints(["failed true, wrong 0"], "GPU", """GPU.CommandEncoder GPU.Device GPU.Format GPU.PipelineDesc GPU.RenderPassDesc GPU.Settings
GPU.ShaderModule GPU.SoftwareBackend GPU.SoftwareRaster""", """
const i32 SIZE = 16;
/// A device that draws each triangle into a pixel of its own, for as many rows as there are.
class Drawing {
	public GPUDevice device;
	GPUTexture white;
	GPUSampler sampler;
	public Drawing() {
		SoftwareBackend software = SoftwareBackend();
		software.registerVertexShader("corner", (input, out) => {
			i32 pixel = input.vertexId / 3;
			i32 corner = input.vertexId % 3;
			f32 x = f32(pixel % SIZE) + (corner == 1 ? 1.5 : 0.0);
			f32 y = f32(pixel / SIZE) + (corner == 2 ? 1.5 : 0.0);
			out.position = f32x4(x / f32(SIZE) * 2.0 - 1.0, 1.0 - y / f32(SIZE) * 2.0, 0.5, 1.0);
			out.setVarying(0, f32x4(f32(pixel % 7 + 1) / 8.0, f32(pixel % 5 + 1) / 8.0, 1.0, 1.0));
		});
		software.registerPixelShader("shown", (input) => {
			f32x4 color = input.varying(0);
			input.emit(color * input.sampleTexture2D(0, 0, color.x, color.y));
		});
		GPUDevice device = GPUDevice.create(software, GPULimits());
		self.device = device;
		self.white = device.createTexture(4, 4, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_SAMPLED | TEXTURE_USAGE_RENDER_TARGET, 3);
		self.sampler = device.createSampler();
		GPUCommandEncoder encoder = device.createCommandEncoder();
		for (i32 level = 0; level < 3; level += 1) {
			encoder.beginRenderPassWithDesc(RenderPassDesc([ColorAttachmentDesc(self.white.id, clearColor = f64x4(1.0), mipLevel = level)]));
			encoder.endRenderPass();
		}
		device.queue.submit(encoder.finish());
	}
	public void close() {
		self.white.close();
		self.sampler.close();
		self.device.close();
	}
	/// The picture, or nothing if there was no memory for the storage `failing` of the draw.
	public MemoryRange<u8>? draw(i64 failing = 0, i64 again = 0) {
		ColorTargetState color = ColorTargetState();
		GPURenderPipeline pipeline = self.device.createRenderPipeline(RenderPipelineDesc(ShaderModule.fromSoftware("corner", GPUShaderStage.Vertex), ShaderModule.fromSoftware("shown", GPUShaderStage.Pixel), colorTargets = [color])); try {
		GPUTexture target = self.device.createTexture(SIZE, SIZE, color.format, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC); try {
			GPUCommandEncoder encoder = self.device.createCommandEncoder();
			encoder.beginRenderPassWithDesc(RenderPassDesc([ColorAttachmentDesc(target.id, clearColor = f64x4(0.0, 0.0, 0.0, 0.0))]));
			encoder.setRenderPipeline(pipeline.id);
			encoder.bindTexture(0, self.white.id);
			encoder.bindSampler(0, self.sampler.id);
			encoder.draw(SIZE * SIZE * 3);
			encoder.endRenderPass();
			GPUCommandBuffer commands = encoder.finish();
			failAt(failing, again);
			try {
				self.device.queue.submit(commands);
			} catch (OutOfMemory error) {
				return null;
			} finally { failAt(0); }
			return target.readMipBytes(0);
		} finally { target.close(); } } finally { pipeline.close(); }
	}
}
void main() {
	Drawing first = Drawing();
	MemoryRange<u8>? right = first.draw();
	first.close();
	// No byte of a pixel is 0, and those between two rows are.
	i64 shown = 0;
	if (right != null) { for value in right { shown += value != 0 ? 1 : 0; } }
	i64 failed = 0;
	i64 wrong = shown == i64(SIZE * SIZE * 4) ? 0 : 1;
	for (i64 again = 0; again < 3; again += 1) {
		bool hasFailed = true;
		for (i64 at = 1; hasFailed; at += 1) {
			Drawing next = Drawing();
			hasFailed = next.draw(at, again) == null;
			failed += hasFailed ? 1 : 0;
			wrong += next.draw() == right ? 0 : 1;
			next.close();
		}
	}
	Console.print(f"failed {failed > 10}, wrong {wrong}");
}
""")

    @unittest.skipUnless(sys.platform.startswith("linux"), "needs Linux, whose programs have the Vulkan backend")
    def test_a_use_of_a_buffer_that_has_no_room(self):
        """The next command buffer notes that it uses the buffer, or its memory could go to another one while the GPU works."""
        with tempfile.TemporaryDirectory() as folder:
            gpu = copy_gpu(Path(folder))
            (gpu / "CheckSync.btrc").write_text(SYNC_CHECK)
            self.prints(["200"], "", "GPU.CheckSync", "void main() { Console.print(used((number) => { failAt(number); })); }\n", {"Library.GPU": gpu})

    def test_new_textures_that_have_no_room_for_zeros(self):
        """A texture stays new until its zeros are there, so the same commands work once there is memory again."""
        self.prints(["failed true, wrong 0"], "GPU", "GPU.CommandEncoder GPU.Device GPU.Format", """
const i32 SIZE = 16;
/// Copies both layers of a new texture into a buffer. There is no memory for the storage `failing` of that. Then there is, and
/// the same texture is copied, or another one if there was none.
bool isFailing(GPUDevice device, i64 failing, i64 again) {
	GPUBuffer bytes = device.createBuffer(SIZE * SIZE * 4, BUFFER_USAGE_COPY_DST); try {
		failAt(failing, again);
		try {
			GPUTexture made = twoLayers(device); try {
				return failsToCopy(device, made, bytes);
			} finally { made.close(); }
		} catch (OutOfMemory error) {
			failAt(0);
			GPUTexture made = twoLayers(device); try {
				copyOut(device, made, bytes);
			} finally { made.close(); }
			return true;
		}
	} finally { bytes.close(); }
}
bool failsToCopy(GPUDevice device, GPUTexture from, GPUBuffer to) {
	try {
		copyOut(device, from, to);
		failAt(0);
		return false;
	} catch (OutOfMemory error) {
		failAt(0);
		copyOut(device, from, to);
		return true;
	}
}
GPUTexture twoLayers(GPUDevice device) {
	return device.createTexture(SIZE, SIZE, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_COPY_SRC, arrayLayers = 2);
}
void copyOut(GPUDevice device, GPUTexture from, GPUBuffer to) {
	GPUCommandEncoder encoder = device.createCommandEncoder();
	encoder.copyTextureToBuffer(TextureRegion(from.id, 0, 0, SIZE, SIZE), BufferRows(to.id, 0, SIZE * 4));
	encoder.copyTextureToBuffer(TextureRegion(from.id, 0, 0, SIZE, SIZE, layer = 1), BufferRows(to.id, 0, SIZE * 4));
	device.queue.submit(encoder.finish());
}
void main() {
	i64 failed = 0;
	i64 wrong = 0;
	for (i64 again = 0; again < 3; again += 1) {
		bool hasFailed = true;
		for (i64 at = 1; hasFailed; at += 1) {
			GPUDevice device = GPUDevice.createSoftware(); try {
				hasFailed = isFailing(device, at, again);
				failed += hasFailed ? 1 : 0;
				// Two copies of zeros, one for each layer, and the two of the program.
				wrong += device.added.copies == 2 && device.executed.copies == 2 ? 0 : 1;
				// Another texture beside it is new too.
				isFailing(device, 0, 0);
				wrong += device.added.copies == 4 && device.executed.copies == 4 ? 0 : 1;
			} finally { device.close(); }
		}
	}
	Console.print(f"failed {failed > 10}, wrong {wrong}");
}
""")

    def test_a_script_that_has_no_room_for_a_call(self):
        """A call that finds no memory for its frame says so, and the script and the engine go on as if there were no such call."""
        self.prints(["failed true, caught true, wrong 0"], "Scripting", "Scripting.Engine Scripting.Permissions Scripting.Value", """
const string FUNCTIONS = "fn dive(n) { let a = n; let b = a + 1; if (n == 0) { return 0; } return dive(n - 1) + b - a; } fn careful(n) { let before = n + 1; let r = guarded(n); return [r, dive(n), before]; }";
void main() {
	i64 failed = 0;
	i64 caught = 0;
	i64 wrong = 0;
	for careful in [false, true] {
		string name = careful ? "careful" : "dive";
		string expected = careful ? "[50, 50, 51]" : "50";
		for (i64 again = 0; again < 3; again += 1) {
			bool hasFailed = true;
			for (i64 at = 1; hasFailed; at += 1) {
				hasFailed = false;
				ScriptPermissions permissions = ScriptPermissions();
				permissions.grant("guarded");
				ScriptEngine engine = ScriptEngine(permissions);
				// The script around this call goes on, whatever happens in it.
				engine.registerHostFunction("guarded", (arguments) => {
					try { return engine.call("dive", arguments); } catch (OutOfMemory error) { return ScriptValue.ofInt(-2); }
				});
				engine.eval(FUNCTIONS);
				Vector<ScriptValue> depth = [ScriptValue.ofInt(50)];
				failAt(at, again);
				ScriptValue? value = null;
				try { value = engine.call(name, depth); } catch (OutOfMemory error) { hasFailed = true; }
				failAt(0);
				string got = value?.toString() || "";
				if (got == "[-2, 50, 51]") { hasFailed = true; caught += 1; }
				else if (!hasFailed && got != expected) { wrong += 1; Console.print(f"{name} {at} {again}: {got}"); }
				failed += hasFailed ? 1 : 0;
				// Both functions run right afterwards, on the frames that are there now.
				if (engine.call(name, depth).toString() != expected || engine.call("dive", depth).toString() != "50") { wrong += 1; }
			}
		}
	}
	Console.print(f"failed {failed > 10}, caught {caught > 0}, wrong {wrong}");
}
""")

    def test_a_png_that_has_no_room(self):
        """Each allocation of the calling thread fails in turn. Then a thread has no memory for its part, and the caller makes that one."""
        self.prints(["failed true, wrong 0", "failed true, wrong 0", "0123456789 1"], "Image", """Core.Concurrency.Atomic
Core.Concurrency.Parallel Core.Time.Clock Image.Image Image.PixelFormat Image.PNGCodec""", """
/// Whether several calls failed, one after the other, until one had memory for all, and how many wrong files there were then.
string failures(i64 height, bool onThreads) {
	Image image = Image.allocate(300, height, PixelFormat.RGBA8);
	for (i64 i = 0; i < image.bytes.length; i += 1) { image.bytes[i] = u8((i * i / 700) & 63); }
	MemoryRange<u8> right = PNGCodec.encode(image);
	i64 failed = 0;
	i64 wrong = 0;
	for (i64 at = 1; at <= failed + 1; at += 1) {
		failAt(at);
		try {
			MemoryRange<u8> file = onThreads ? PNGCodec.encodeOnThreads(image) : PNGCodec.encode(image);
			wrong += file == right ? 0 : 1;
		} catch (OutOfMemory error) {
			failed += 1;
		} finally { failAt(0); }
	}
	wrong += PNGCodec.encode(image) == right ? 0 : 1;
	return f"failed {failed > 10}, wrong {wrong}";
}

void main() {
	Console.print(failures(20, false));
	// Large enough for two parts.
	Console.print(failures(900, true));
	Atomic<i64> refused = Atomic<i64>(0);
	StringBuilder text = StringBuilder();
	while (text.toString() != "0123456789") {
		text = StringBuilder();
		try {
			Parallel.inOrder(10, (i64 number) => {
				if (number == 5 && refused.trySet(0, 1)) { failAt(1); }
				MemoryRange<i64> made = MemoryRange.allocate<i64>(5);
				made[0] = number;
				return made;
			}, (MemoryRange<i64> made) => {
				// So that another thread tries number 5 first, where there is one.
				for (i64 waited = 0; refused.get() == 0 && waited < 500; waited += 1) { Clock.sleepMillis(1); }
				text.append(f"{made[0]}");
			});
		} catch (OutOfMemory error) { Console.print("this thread had number 5"); }
	}
	Console.print(f"{text.toString()} {refused.get()}");
}
""")


if __name__ == "__main__":
    unittest.main()
