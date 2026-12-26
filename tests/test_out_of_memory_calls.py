"""Draws of the software device, calls of a script and PNG files whose memory runs out: they throw OutOfMemory, and the next one works.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_out_of_memory_calls
"""

import unittest

import test_out_of_memory


class OutOfMemoryCalls(test_out_of_memory.FailingMemory):
    def test_draws_that_have_no_room(self):
        """The lists of vertices and triangles of the software device grow together, or the next draw writes behind one of them."""
        self.prints(["failed true, wrong 0"], "GPU", """GPU.CommandEncoder GPU.Device GPU.Format GPU.PipelineDesc GPU.RenderPassDesc GPU.Settings
GPU.ShaderModule GPU.SoftwareBackend GPU.SoftwareRaster""", """
const i32 SIZE = 16;
/// A device that draws each triangle into a pixel of its own, for as many rows as there are.
class Drawing {
	public GPUDevice device;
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
		software.registerPixelShader("shown", (input) => { input.emit(input.varying(0)); });
		self.device = GPUDevice.create(software, GPULimits());
	}
	/// The picture, or nothing if there was no memory for the storage `failing` of the draw.
	public MemoryRange<u8>? draw(i64 failing = 0, i64 again = 0) {
		ColorTargetState color = ColorTargetState();
		GPURenderPipeline pipeline = self.device.createRenderPipeline(RenderPipelineDesc(ShaderModule.fromSoftware("corner", GPUShaderStage.Vertex), ShaderModule.fromSoftware("shown", GPUShaderStage.Pixel), colorTargets = [color])); try {
		GPUTexture target = self.device.createTexture(SIZE, SIZE, color.format, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC); try {
			GPUCommandEncoder encoder = self.device.createCommandEncoder();
			encoder.beginRenderPassWithDesc(RenderPassDesc([ColorAttachmentDesc(target.id, clearColor = f64x4(0.0, 0.0, 0.0, 0.0))]));
			encoder.setRenderPipeline(pipeline.id);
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
	first.device.close();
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
			next.device.close();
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
