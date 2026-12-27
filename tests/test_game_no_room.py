"""Game and ML objects that keep one thing in several lists: a call that finds no memory for one of them leaves all as they were.

The tests build with a copy of the runtime in which the program chooses the storage that there is no memory for: the
first that a call makes, then the second, until the call makes no more.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_game_no_room
"""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from btrc.build import build
from manifests import manifest
from test_build import run_program

ROOT = Path(__file__).resolve().parents[1]

# A picture of 64 by 64 pixels, and a scene that is drawn on it.
SCENE = """import Library.Core.Math;
import Library.Core.MemoryRange;
import Library.GPU.Backend;
import Library.GPU.CommandEncoder;
import Library.GPU.Command;
import Library.GPU.Device;
import Library.GPU.Format;
import Library.GPU.FrameStream;
import Library.GPU.PipelineDesc;
import Library.GPU.Settings;
import Library.GPU.RenderPassDesc;
import Library.GPU.ShaderModule;
import Library.GPU.SoftwareBackend;
import Library.GPU.SoftwareRaster;
import Library.Geometry.{Camera2D, Camera3D, Frustum};
import Library.Game.Collider;
import Library.Geometry.Camera3D;
import Library.Geometry.{Bounds, Quaternion, Transform};
import Library.Core.Collections.Handle;
import Library.Game.Scene;
import Library.Game.SceneRenderer;

const i32 SIZE = 64;

/// Red pixels of `t`: how many, and their center in pixels.
struct Red {
	public i64 count = 0;
	public f64 x = 0.0;
	public f64 y = 0.0;
}

Red redOf(GPUTexture t) {
	MemoryRange<u8> px = t.readMipBytes(0, 0);
	i64 pitch = t.mipRowPitch(0);
	Red r = Red();
	for (i64 y = 0; y < i64(t.height); y += 1) {
		for (i64 x = 0; x < i64(t.width); x += 1) {
			if (px[y * pitch + x * 4] > 127) {
				r.count += 1;
				r.x += f64(x) + 0.5;
				r.y += f64(y) + 0.5;
			}
		}
	}
	if (r.count > 0) {
		r.x /= f64(r.count);
		r.y /= f64(r.count);
	}
	return r;
}

bool isRed(GPUTexture t, f32x3? at) {
	if (at == null || at.x < 0.0 || at.y < 0.0 || at.x >= f32(t.width) || at.y >= f32(t.height)) {
		return false;
	}
	MemoryRange<u8> px = t.readMipBytes(0, 0);
	return px[i64(at.y) * t.mipRowPitch(0) + i64(at.x) * 4] > 127;
}

/// Corner `id` (0 to 5) of a square from -1 to 1, as two triangles.
f32x2 corner(i32 id) {
	return f32x2((id == 1 || id == 2 || id == 4) ? f32(1.0) : f32(-1.0), (id == 2 || id == 4 || id == 5) ? f32(1.0) : f32(-1.0));
}

/// Draws one red square through `matrix`: `center` plus or minus `half` in x and y.
Red drawSquare(f32x4x4 matrix, f32x3 center, f32 half) {
	SoftwareBackend sw = SoftwareBackend();
	GPUDevice dev = GPUDevice.create(sw, GPULimits());
	try {
		sw.registerVertexShader("v", (SoftwareVertexInput inp, SoftwareVertexOutput out) => {
			f32x2 c = corner(inp.vertexId) * half;
			out.position = matrix * f32x4(center.x + c.x, center.y + c.y, center.z, 1.0);
		});
		sw.registerPixelShader("p", (SoftwareFragmentInput inp) => { inp.emit(f32x4(1.0, 0.0, 0.0, 1.0)); });
		GPURenderPipeline pipe = dev.createRenderPipeline(RenderPipelineDesc(ShaderModule.fromSoftware("v", GPUShaderStage.Vertex), ShaderModule.fromSoftware("p", GPUShaderStage.Pixel), label = "p"));
		try {
			GPUTexture rt = dev.createTexture(SIZE, SIZE, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC);
			try {
				GPUCommandEncoder enc = dev.createCommandEncoder("square");
				enc.beginRenderPass(ColorAttachmentDesc(rt.id));
				enc.setRenderPipeline(pipe.id);
				enc.draw(6);
				enc.endRenderPass();
				dev.queue.submit(enc.finish());
				return redOf(rt);
			} finally { rt.close(); }
		} finally { pipe.close(); }
	} finally { dev.close(); }
}

/// A target to draw scenes on, and the pipeline that `place` gives every square.
class Stage {
	public GPUDevice dev;
	public GPURenderPipeline pipe;
	public GPUTexture target;
	public SceneRenderer renderer = SceneRenderer();

	public Stage(GPUDevice dev, GPURenderPipeline pipe, GPUTexture target) {
		self.dev = dev;
		self.pipe = pipe;
		self.target = target;
	}

	public GPUCommandBuffer draw(Scene scene, Camera3D cam) {
		GPUCommandBuffer cmd = self.renderer.buildCommandBuffer(scene, cam, self.dev, self.target);
		self.dev.queue.submit(cmd);
		return cmd;
	}

	public bool redAt(Camera3D cam, f32x3 world) {
		return isRed(self.target, cam.project(world, f32(SIZE), f32(SIZE)));
	}
}

/// Runs `body` with a software device whose vertex shader places a square with the entity's matrix and the camera's.
void onStage(Function<void(Stage)> body) {
	SoftwareBackend sw = SoftwareBackend();
	onDevice(sw, body);
}

void onDevice(SoftwareBackend sw, Function<void(Stage)> body) {
	GPUDevice dev = GPUDevice.create(sw, GPULimits());
	try {
		sw.registerVertexShader("v", (SoftwareVertexInput inp, SoftwareVertexOutput out) => {
			f32x4x4 world = f32x4x4(inp.attribute(0), inp.attribute(1), inp.attribute(2), inp.attribute(3));
			f32x4x4 camera = f32x4x4(inp.readBufferF32x4(1, 0), inp.readBufferF32x4(1, 16), inp.readBufferF32x4(1, 32), inp.readBufferF32x4(1, 48));
			f32x2 c = corner(inp.vertexId) * f32(0.5);
			out.position = camera * (world * f32x4(c.x, c.y, 0.0, 1.0));
		});
		sw.registerPixelShader("p", (SoftwareFragmentInput inp) => { inp.emit(f32x4(1.0, 0.0, 0.0, 1.0)); });
		Vector<VertexBufferLayoutDesc> layouts = [SceneRenderer.instanceLayout()];
		Vector<VertexAttributeDesc> attributes = SceneRenderer.instanceAttributes(0);
		GPURenderPipeline pipe = dev.createRenderPipeline(RenderPipelineDesc(ShaderModule.fromSoftware("v", GPUShaderStage.Vertex), ShaderModule.fromSoftware("p", GPUShaderStage.Pixel), vertexLayouts = layouts, vertexAttributes = attributes, label = "p"));
		try {
			GPUTexture target = dev.createTexture(SIZE, SIZE, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC);
			try {
				body(Stage(dev, pipe, target));
			} finally { target.close(); }
		} finally { pipe.close(); }
	} finally { dev.close(); }
}

Handle<Entity> place(Scene scene, Stage stage, f32x3 at, i32 vertices = 6, i32 sortKey = 0) {
	Handle<Entity> e = scene.spawn("square");
	scene.setPosition(e, at);
	scene.setBounds(e, Bounds3D(f32x3(-0.5, -0.5, -0.5), f32x3(0.5, 0.5, 0.5)));
	scene.setRenderable(e, Renderable(stage.pipe.id, vertices, sortKey = sortKey));
	return e;
}

Camera3D front() {
	Camera3D cam = Camera3D(60.0, 1.0);
	cam.lookAt(f32x3(0.0, 0.0, 8.0), f32x3(0.0, 0.0, 0.0));
	return cam;
}
"""

FAILING = """
const i64 FAIL_AT = i64(1) << 40;
/// From now on there is no memory for the storage with this number, counted from 1. With 0 there is memory for all. The
/// runtime of these tests takes the number from a request for more room than there can be.
void failAt(i64 number) {
	try {
		Vector<u8> asked = Vector<u8>(FAIL_AT + number);
	} catch (OutOfMemory error) {}
}
/// Calls `check` with 1, 2 and so on until it returns false, which says that the call it makes needed no more storage.
i64 atEachStorage(Function<bool(i64)> check) {
	i64 at = 1;
	while (check(at)) { at += 1; }
	return at - 1;
}
"""

COUNTER = "_Thread_local int64_t btrc__allocations__ = 0;"
CHOOSE = (
    "\\textern _Thread_local int64_t btrc__fail_at__;\\n"
    "\\tif (slots__ >= INT64_C(1) << 40) {{\\n\\t\\tbtrc__fail_at__ = slots__ & 0xFFFFF;\\n\\t\\treturn NULL;\\n\\t}}\\n"
    "\\tif (btrc__fail_at__ > 0) {{\\n\\t\\tbtrc__fail_at__ = btrc__fail_at__ - 1;\\n"
    "\\t\\tif (btrc__fail_at__ == 0) {{\\n\\t\\t\\treturn NULL;\\n\\t\\t}}\\n\\t}}\\n")
# Where the runtime takes memory for storage: in a function of its own, or in the one that makes an object with room.
TAKES = ("\\tsize_t room__ = (sizeof({O.symbol})",
         "\\tif (slots__ < 0 || (uint64_t)slots__ > SIZE_MAX) {{\\n\\t\\treturn NULL;\\n\\t}}\\n\\tsize_t count__")


class NoRoom(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(prefix="btrc-test-")
        cls.addClassCleanup(folder.cleanup)
        cls.root = Path(folder.name)
        shutil.copytree(ROOT / "spec", cls.root / "spec")
        runtime = cls.root / "spec" / "targets" / "c" / "runtime.btrd"
        text = runtime.read_text()
        takes = [each for each in TAKES if each in text]
        assert text.count(COUNTER) == 1 and len(takes) == 1 and text.count(takes[0]) == 1, takes
        text = text.replace(COUNTER, COUNTER + "\\n_Thread_local int64_t btrc__fail_at__ = 0;")
        runtime.write_text(text.replace(takes[0], CHOOSE + takes[0]))

    def prints(self, expected: list[str], packages: str, code: str) -> None:
        with tempfile.TemporaryDirectory(dir=self.root) as folder:
            program = Path(folder) / "Failing"
            program.mkdir()
            (program / "btrc.toml").write_text(manifest("Failing", *(f"Library.{name}" for name in ("Core", *packages.split()))))
            (program / "Main.btrc").write_text(code)
            result = build(program, self.root / "store", jobs=2, language=self.root / "spec")
            self.assertEqual(result.diagnostics, [])
            done = run_program(result.executable)
        self.assertEqual((done.stdout.splitlines(), done.stderr, done.returncode), (expected, "", 0))

    def test_an_entity_that_a_scene_has_no_room_for(self):
        self.prints(["failed true, wrong 0"], "Game", "import Library.Core.Collections.Handle;\nimport Library.Game.Scene;\n" + FAILING + """
/// Whether entity `index` has all that it was made with.
bool isWhole(Scene scene, Vector<Handle<Entity>> made, i64 index) {
	Handle<Entity> id = made[index];
	Handle<Entity> parent = scene.parentOf(id);
	Handle<Entity> there = scene.entityAt(index);
	bool isChild = !parent.isNone && index > 0 && parent == made[index - 1];
	return !there.isNone && there == id && scene.tagOf(id) == f"entity {index}" && scene.layerMaskOf(id) == u32(200 + index)
		&& isChild == (index > 0);
}
/// The next entity of `scene`, a child of the last one.
Handle<Entity> next(Scene scene, Vector<Handle<Entity>> made, string tag) {
	Handle<Entity> parent = made.isEmpty ? Handle<Entity>() : made[made.length - 1];
	return scene.spawn(tag, u32(200 + made.length), parent);
}
void main() {
	i64 failed = 0;
	i64 wrong = 0;
	for capacity in [i64(0), 1, 16] {
		for size in [i64(0), 1, 7, 8, 15, 16, 32] {
			failed += atEachStorage((at) => {
				Scene scene = Scene(capacity);
				Vector<Handle<Entity>> made = [];
				made.reserve(100);
				for (i64 i = 0; i < size; i += 1) { made.push(next(scene, made, f"entity {i}")); }
				string tag = f"entity {size}";
				bool hasFailed = false;
				failAt(at);
				try {
					made.push(next(scene, made, tag));
				} catch (OutOfMemory error) {
					hasFailed = true;
				}
				failAt(0);
				if (scene.entityCount != made.length) { wrong += 1; }
				while (made.length < 40) { made.push(next(scene, made, f"entity {made.length}")); }
				bool isRight = scene.entityCount == 40;
				for (i64 i = 0; i < 40; i += 1) { isRight = isRight && isWhole(scene, made, i); }
				if (!isRight) { wrong += 1; }
				return hasFailed;
			});
		}
	}
	Console.print(f"failed {failed > 50}, wrong {wrong}");
}
""")

    def test_a_component_that_a_store_has_no_room_for(self):
        self.prints(["failed true, wrong 0"], "Game", "import Library.Core.Collections.Handle;\nimport Library.Game.ComponentStore;\nimport Library.Game.Scene;\n" + FAILING + """
void main() {
	i64 failed = 0;
	i64 wrong = 0;
	Scene scene = Scene();
	Vector<Handle<Entity>> ids = [];
	for (i64 i = 0; i < 100; i += 1) { ids.push(scene.spawn()); }
	for capacity in [i64(0), 1, 16] {
		for size in [i64(0), 1, 8, 15, 16, 32, 33] {
			failed += atEachStorage((at) => {
				ComponentStore<i64> store = ComponentStore<i64>(capacity);
				for (i64 i = 0; i < size; i += 1) { store.set(scene, ids[i], i); }
				bool hasFailed = false;
				failAt(at);
				try {
					store.set(scene, ids[size], size);
				} catch (OutOfMemory error) {
					hasFailed = true;
				}
				failAt(0);
				bool isRight = store.length == (hasFailed ? size : size + 1) && store.has(ids[size]) != hasFailed;
				// The one that found no room stays out, so whatever comes after it shows whether its place is taken.
				for (i64 i = size + 1; i < 100; i += 1) { store.set(scene, ids[i], i); }
				for (i64 i = 0; i < 100; i += 1) {
					if (i != size || !hasFailed) { isRight = isRight && store[ids[i]] == i; }
				}
				for (i64 i = 0; i < store.length; i += 1) {
					Handle<Entity> owner = store.entityAt(i);
					i64? found = owner.isNone ? null : store[owner];
					i64? value = store.valueAt(i);
					if (found == null || value == null || found != value) { isRight = false; }
				}
				if (!isRight) { wrong += 1; }
				return hasFailed;
			});
		}
	}
	Console.print(f"failed {failed > 20}, wrong {wrong}");
}
""")

    def test_a_frame_that_a_renderer_has_no_room_for(self):
        self.prints(["failed true, wrong 0"], "GPU Game Geometry", SCENE + FAILING + """
void main() {
	onStage((Stage first) => {
		Camera3D cam = front();
		i64 wrong = 0;
		i64 failed = 0;
		for count in [i64(1), 20] {
			failed += atEachStorage((at) => {
				Stage stage = Stage(first.dev, first.pipe, first.target);
				Scene scene = Scene();
				for (i64 i = 0; i < count; i += 1) { place(scene, stage, f32x3(0.0, 0.0, 0.0)); }
				bool hasFailed = false;
				failAt(at);
				try {
					stage.draw(scene, cam);
				} catch (OutOfMemory error) {
					hasFailed = true;
				}
				failAt(0);
				try {
					stage.draw(scene, cam);
					if (stage.renderer.visibleSlotCount != count || !stage.redAt(cam, f32x3(0.0, 0.0, 0.0))) { wrong += 1; }
				} catch (IError error) {
					wrong += 1;
				}
				return hasFailed;
			});
		}
		Console.print(f"failed {failed > 20}, wrong {wrong}");
	});
}
""")

    def test_a_parameter_that_a_tape_has_no_room_for(self):
        self.prints(["failed true, wrong 0"], "ML", "import Library.ML.Autograd;\nimport Library.ML.Tensor;\n" + FAILING + """
void main() {
	i64 wrong = 0;
	i64 failed = 0;
	for size in [i64(0), 8, 16] {
		failed += atEachStorage((at) => {
			AutogradTape tape = AutogradTape();
			for (i64 i = 0; i < size; i += 1) { tape.param(Tensor.ones([1])); }
			Tensor data = Tensor.ones([1]);
			bool hasFailed = false;
			failAt(at);
			try {
				tape.param(data);
			} catch (OutOfMemory error) {
				hasFailed = true;
			}
			failAt(0);
			i64 there = hasFailed ? size : size + 1;
			if (tape.length != there || tape.paramNodes().length != there || (tape.paramNode(data) == null) != hasFailed) { wrong += 1; }
			return hasFailed;
		});
	}
	Console.print(f"failed {failed > 2}, wrong {wrong}");
}
""")
