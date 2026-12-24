"""What `Library.Game` draws, read back as pixels from the software GPU device.

A camera's matrix, `project` and frustum have to agree with the clip range that every GPU here uses (depth 0 to w),
and the renderer has to give the shaders the camera and each entity's transform. Counters can't show either.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_game_pixels
"""

from __future__ import annotations

import unittest

from test_stdlib_game import _run_game_prog

SIZE = 64

IMPORTS = """import Library.Core.Math;
import Library.Core.MemoryRange;
import Library.GPU.Backend;
import Library.GPU.CommandEncoder;
import Library.GPU.Commands;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.GPU.FrameStream;
import Library.GPU.PipelineDesc;
import Library.GPU.PipelineState;
import Library.GPU.ShaderModule;
import Library.GPU.SoftwareBackend;
import Library.GPU.SoftwareRaster;
import Library.Geometry.{Camera2D, Camera3D, Frustum};
import Library.Game.Collider;
import Library.Geometry.Camera3D;
import Library.Geometry.{Bounds, Quaternion, Transform, Vectors};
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

Red redOf(GpuTexture t) {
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

bool isRed(GpuTexture t, f32x3? at) {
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
	SoftwareGpuBackend sw = SoftwareGpuBackend();
	GpuDevice dev = GpuDevice.create(sw, GpuAdapterInfo("sw", "btrc", GpuBackendKind.Software, true, true, GpuLimits()));
	try {
		sw.registerVertexShader("v", (SoftwareVertexInput inp, SoftwareVertexOutput out) => {
			f32x2 c = corner(inp.vertexId) * half;
			out.position = matrix * f32x4(center.x + c.x, center.y + c.y, center.z, 1.0);
		});
		sw.registerPixelShader("p", (SoftwareFragmentInput inp) => { inp.emit(f32x4(1.0, 0.0, 0.0, 1.0)); });
		GpuRenderPipeline pipe = dev.createRenderPipelineFromDesc(RenderPipelineDesc("p", ShaderModule.fromSoftware("v", GpuShaderStage.Vertex), ShaderModule.fromSoftware("p", GpuShaderStage.Pixel), "v", "p"));
		try {
			GpuTexture rt = dev.createTexture(SIZE, SIZE, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC);
			try {
				GpuCommandEncoder enc = dev.createCommandEncoder("square");
				enc.beginRenderPass(rt.id);
				enc.setRenderPipeline(pipe.id);
				enc.draw(6);
				enc.endRenderPass();
				dev.queue.submit(enc.finish());
				return redOf(rt);
			} finally { rt.close(); }
		} finally { pipe.close(); }
	} finally { dev.close(); }
}
"""


class CameraPixels(unittest.TestCase):
    def test_a_camera3d_draws_exactly_the_depths_it_calls_visible(self):
        lines = _run_game_prog(IMPORTS + """
void check(string name, Camera3D cam, f32 near, f32 far) {
	cam.lookAt(f32x3(0.0, 0.0, 0.0), f32x3(0.0, 0.0, -1.0));
	Vector<f32> depths = [near * f32(0.5), near * f32(1.01), near * f32(1.5), near * f32(4.0), far * f32(0.25), far * f32(0.49), far * f32(0.99), far * f32(1.01)];
	Vector<bool> expected = [false, true, true, true, true, true, true, false];
	bool ok = true;
	for (i64 i = 0; i < depths.length; i += 1) {
		f32 d = depths[i];
		f32x3 at = f32x3(0.0, 0.0, -d);
		bool drawn = drawSquare(cam.viewProjectionMatrix, at, cam.isOrthographic ? f32(2.0) : d * f32(0.2)).count > 0;
		f32x3? seen = cam.project(at, 64.0, 64.0);
		bool contained = cam.frustum.contains(at);
		if (drawn != expected[i] || (seen != null) != expected[i] || contained != expected[i]) {
			ok = false;
			Console.print(f"{name} depth {d}: drawn={drawn} project={seen != null} frustum={contained}");
		}
		if (seen != null) {
			f32x3? back = cam.unproject(seen, 64.0, 64.0);
			if (seen.z < 0.0 || seen.z > 1.0 || back == null || Math.absFloat(f64(back.z + d)) > f64(d) * 0.01) {
				ok = false;
				Console.print(f"{name} depth {d}: depth01={seen.z} does not come back");
			}
		}
	}
	Console.print(f"{name} {ok}");
}

void main() {
	Camera3D iso = Camera3D.fromPreset(CameraPreset.OrthographicIsometric, 1.0);
	check("isometric", iso, iso.nearPlane, iso.farPlane);
	check("perspective", Camera3D(60.0, 1.0, 0.5, 100.0), 0.5, 100.0);
	Camera3D switched = Camera3D(60.0, 1.0, 0.1, 10.0);
	switched.setOrthographic(5.0, 1.0, 2.0, 50.0);
	check("switched", switched, 2.0, 50.0);
}
""")
        self.assertEqual(lines, ["isometric true", "perspective true", "switched true"])

    def test_a_camera2d_draws_where_world_to_screen_says(self):
        lines = _run_game_prog(IMPORTS + """
void check(string name, Camera2D cam, f32x2 at, bool above) {
	Red red = drawSquare(cam.viewProjectionMatrix, f32x3(at.x, at.y, 0.5), 2.0);
	f32x2 picked = cam.worldToScreen(at);
	f32x2 back = cam.screenToWorld(picked);
	bool drawnThere = red.count > 0 && Math.absFloat(red.x - f64(picked.x)) < 1.0 && Math.absFloat(red.y - f64(picked.y)) < 1.0;
	bool roundTrip = Math.absFloat(f64(back.x - at.x)) < 1e-3 && Math.absFloat(f64(back.y - at.y)) < 1e-3;
	Console.print(f"{name} {drawnThere} {roundTrip} {(picked.y < f32(32.0)) == above}");
}

void main() {
	Camera2D plain = Camera2D(64.0, 64.0, 1.0);
	check("plain", plain, f32x2(12.0, 20.0), true);
	Camera2D moved = Camera2D(64.0, 64.0, 2.0);
	moved.position = f32x2(100.0, -40.0);
	check("moved", moved, f32x2(106.0, -48.0), false);
	Camera2D turned = Camera2D(64.0, 64.0, 1.5);
	turned.position = f32x2(5.0, 5.0);
	turned.rotation = 0.6;
	check("turned", turned, f32x2(7.0, 17.0), true);
}
""")
        self.assertEqual(lines, ["plain true true true", "moved true true true", "turned true true true"])

    def test_a_turned_camera2d_stays_inside_its_world_bounds(self):
        lines = _run_game_prog("""import Library.Core.Math;
import Library.Geometry.{Camera2D, Camera3D, Frustum};

void main() {
	Camera2D cam = Camera2D(800.0, 600.0, 1.0);
	cam.worldBounds = Bounds2D(f32x2(0.0, 0.0), f32x2(2000.0, 2000.0));
	cam.position = f32x2(0.0, 0.0);
	Vector<f32> turns = [0.0, 0.785398, 1.5707964, 2.5];
	for turn in turns {
		cam.rotation = turn;
		cam.position = f32x2(0.0, 5000.0);
		var (lo, hi) = cam.visibleWorldMinMax();
		Console.print(lo.x > -0.01 && lo.x < 0.01 && hi.y < 2000.01 && hi.y > 1999.99);
	}
	cam.rotation = 0.0;
	cam.position = f32x2(0.0, 0.0);
	cam.rotation = 0.785398;
	var (after, _) = cam.visibleWorldMinMax();
	Console.print(after.x > -0.01 && after.y > -0.01);
}
""")
        self.assertEqual(lines, ["true"] * 5)


SCENE = IMPORTS + """
/// A target to draw scenes on, and the pipeline that `place` gives every square.
class Stage {
	public GpuDevice dev;
	public GpuRenderPipeline pipe;
	public GpuTexture target;
	public SceneRenderer renderer = SceneRenderer();

	public Stage(GpuDevice dev, GpuRenderPipeline pipe, GpuTexture target) {
		self.dev = dev;
		self.pipe = pipe;
		self.target = target;
	}

	public GpuCommandBuffer draw(Scene scene, Camera3D cam) {
		GpuCommandBuffer cmd = self.renderer.buildCommandBuffer(scene, cam, self.dev, self.target);
		self.dev.queue.submit(cmd);
		return cmd;
	}

	public bool redAt(Camera3D cam, f32x3 world) {
		return isRed(self.target, cam.project(world, f32(SIZE), f32(SIZE)));
	}
}

/// Runs `body` with a software device whose vertex shader places a square with the entity's matrix and the camera's.
void onStage(Function<void(Stage)> body) {
	SoftwareGpuBackend sw = SoftwareGpuBackend();
	onDevice(sw, sw, body);
}

void onDevice(IGpuBackend backend, SoftwareGpuBackend sw, Function<void(Stage)> body) {
	GpuDevice dev = GpuDevice.create(backend, GpuAdapterInfo("sw", "btrc", GpuBackendKind.Software, true, true, GpuLimits()));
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
		GpuRenderPipeline pipe = dev.createRenderPipelineFromDesc(RenderPipelineDesc("p", ShaderModule.fromSoftware("v", GpuShaderStage.Vertex), ShaderModule.fromSoftware("p", GpuShaderStage.Pixel), "v", "p", layouts, attributes));
		try {
			GpuTexture target = dev.createTexture(SIZE, SIZE, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC);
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


TWO_VIEWS = """
Camera3D nearView() { return front(); }

/// Looks at the entity at x = 100 from 2 above, where the near view has its entity in the middle.
Camera3D farView() {
	Camera3D cam = Camera3D(60.0, 1.0);
	cam.lookAt(f32x3(100.0, 2.0, 8.0), f32x3(100.0, 2.0, 0.0));
	return cam;
}

bool showsNear(Stage stage, Camera3D near) { return stage.redAt(near, f32x3(0.0, 0.0, 0.0)) && !stage.redAt(near, f32x3(0.0, -2.0, 0.0)); }

bool showsFar(Stage stage, Camera3D far) { return stage.redAt(far, f32x3(100.0, 0.0, 0.0)) && !stage.redAt(far, f32x3(100.0, 2.0, 0.0)); }
"""

LATE_DEVICE = """
import Library.GPU.RenderPassDesc;

/// A software device that has finished only the work up to the ticket `done`.
class LateBackend implements IGpuBackend {
	public SoftwareGpuBackend software = SoftwareGpuBackend();
	public i64 done = 0;

	public LateBackend() {}

	public i64 pollCompletedFence() { return self.done; }
	public void waitForFence(i64 ticket) {}
	public void waitUntilIdle() {}
	@realtime public GpuBackendKind kind { get => self.software.kind; }
	@realtime public bool isClosed { get => self.software.isClosed; }
	@realtime public i64 executedDraws { get => self.software.executedDraws; }
	@realtime public i64 executedDispatches { get => self.software.executedDispatches; }
	@realtime public i64 executedCopies { get => self.software.executedCopies; }
	@realtime public i64 executedBarriers { get => self.software.executedBarriers; }
	public i64 createBuffer(i64 byteLength, i64 alignedByteLength, u32 usage, string label) { return self.software.createBuffer(byteLength, alignedByteLength, usage, label); }
	public void writeBufferBytes(i64 bufferId, i64 dstOffset, MemoryRange<u8> src) { self.software.writeBufferBytes(bufferId, dstOffset, src); }
	public void readBufferInto(i64 bufferId, i64 srcOffset, MemoryRange<u8> dst, i64 dstOffset, i64 byteCount) { self.software.readBufferInto(bufferId, srcOffset, dst, dstOffset, byteCount); }
	@noThrow public void destroyBuffer(i64 bufferId) { self.software.destroyBuffer(bufferId); }
	public GpuResourceState? bufferState(i64 bufferId) { return self.software.bufferState(bufferId); }
	public (i64, i64) createTexture(i32 width, i32 height, i32 arrayLayers, i32 mipLevels, GpuFormat format, u32 usage, i64 rowPitchAlignment, i64 maxMemoryBytes, string label) { return self.software.createTexture(width, height, arrayLayers, mipLevels, format, usage, rowPitchAlignment, maxMemoryBytes, label); }
	public (i64, i64) createTextureWithDesc(GpuTextureDesc desc, i64 rowPitchAlignment, i64 maxMemoryBytes) { return self.software.createTextureWithDesc(desc, rowPitchAlignment, maxMemoryBytes); }
	public i64 textureMipRowPitch(i64 textureId, i32 mipLevel) { return self.software.textureMipRowPitch(textureId, mipLevel); }
	public i64 textureMipByteSize(i64 textureId, i32 mipLevel) { return self.software.textureMipByteSize(textureId, mipLevel); }
	public MemoryRange<u8> readTextureMipBytes(i64 textureId, i32 mipLevel, i32 layer) { return self.software.readTextureMipBytes(textureId, mipLevel, layer); }
	@noThrow public void destroyTexture(i64 textureId) { self.software.destroyTexture(textureId); }
	public GpuResourceState? textureState(i64 textureId) { return self.software.textureState(textureId); }
	public i64 createSampler(SamplerDesc desc) { return self.software.createSampler(desc); }
	@noThrow public void destroySampler(i64 samplerId) { self.software.destroySampler(samplerId); }
	public i64 createRenderPipeline(RenderPipelineDesc desc) { return self.software.createRenderPipeline(desc); }
	@noThrow public void destroyRenderPipeline(i64 pipelineId) { self.software.destroyRenderPipeline(pipelineId); }
	public i64 createComputePipeline(string entryPoint, i32 workgroupX, i32 workgroupY, i32 workgroupZ, string label) { return self.software.createComputePipeline(entryPoint, workgroupX, workgroupY, workgroupZ, label); }
	public i64 createComputePipelineFromShader(ShaderModule shader, string label, Vector<ShaderSpecConstant>? specializationConstants = null) { return self.software.createComputePipelineFromShader(shader, label, specializationConstants); }
	@noThrow public void destroyComputePipeline(i64 pipelineId) { self.software.destroyComputePipeline(pipelineId); }
	public IGpuSwapchain createSwapchain(SwapchainDesc desc, u64 nativeSurfaceHandle) { return self.software.createSwapchain(desc, nativeSurfaceHandle); }
	public void submitCommandBuffer(GpuCommandBuffer cmdBuf, i32 maxBindGroups, i32 maxVertexBuffers, i64 fenceTicket = 0) { self.software.submitCommandBuffer(cmdBuf, maxBindGroups, maxVertexBuffers, fenceTicket); }
	public void submitAndPresent(GpuCommandBuffer cmdBuf, IGpuSwapchain swapchain, SwapchainFrame frame, i32 maxBindGroups, i32 maxVertexBuffers, i64 fenceTicket, i64? nowNs) { self.software.submitAndPresent(cmdBuf, swapchain, frame, maxBindGroups, maxVertexBuffers, fenceTicket, nowNs); }
	@noThrow public void closeBackend() { self.software.closeBackend(); }
}
"""


class ScenePixels(unittest.TestCase):
    def test_each_entity_is_drawn_at_its_own_transform_through_the_camera(self):
        lines = _run_game_prog(SCENE + """
void check(Stage stage) {
	Scene scene = Scene();
	Camera3D cam = front();
	Handle<Entity> left = place(scene, stage, f32x3(-2.0, 0.0, 0.0));
	Handle<Entity> middle = place(scene, stage, f32x3(0.0, 0.0, 0.0));
	Handle<Entity> right = place(scene, stage, f32x3(2.0, 0.0, 0.0));

	GpuCommandBuffer cmd = stage.draw(scene, cam);
	Console.print(f"three apart: {stage.redAt(cam, f32x3(-2.0, 0.0, 0.0))} {stage.redAt(cam, f32x3(0.0, 0.0, 0.0))} {stage.redAt(cam, f32x3(2.0, 0.0, 0.0))} gap {stage.redAt(cam, f32x3(1.0, 0.0, 0.0))} draws {cmd.drawCount}");

	scene.setVisible(middle, false);
	stage.draw(scene, cam);
	Console.print(f"middle hidden: {stage.redAt(cam, f32x3(-2.0, 0.0, 0.0))} {stage.redAt(cam, f32x3(0.0, 0.0, 0.0))} {stage.redAt(cam, f32x3(2.0, 0.0, 0.0))}");

	scene.setPosition(left, f32x3(-2.0, 2.0, 0.0));
	stage.draw(scene, cam);
	Console.print(f"left moved: {stage.redAt(cam, f32x3(-2.0, 2.0, 0.0))} old place {stage.redAt(cam, f32x3(-2.0, 0.0, 0.0))} right {stage.redAt(cam, f32x3(2.0, 0.0, 0.0))}");

	cam.lookAt(f32x3(3.0, 1.0, 6.0), f32x3(0.0, 1.0, 0.0));
	stage.draw(scene, cam);
	Console.print(f"camera moved: {stage.redAt(cam, f32x3(-2.0, 2.0, 0.0))} {stage.redAt(cam, f32x3(2.0, 0.0, 0.0))} gap {stage.redAt(cam, f32x3(0.0, 1.0, 0.0))}");
}

void main() { onStage(check); }
""")
        self.assertEqual(lines, [
            "three apart: true true true gap false draws 1",
            "middle hidden: true false true",
            "left moved: true old place false right true",
            "camera moved: true true gap false",
        ])

    def test_scale_rotation_parents_and_a_second_mesh_reach_the_pixels(self):
        lines = _run_game_prog(SCENE + """
void check(Stage stage) {
	Scene scene = Scene();
	Camera3D cam = front();
	Handle<Entity> bar = place(scene, stage, f32x3(-2.0, 0.0, 0.0));
	scene.setScale(bar, f32x3(3.0, 0.4, 1.0));
	scene.setRotation(bar, Quaternion.fromAxisAngle(f32x3(0.0, 0.0, 1.0), 1.5707964));
	Handle<Entity> parent = scene.spawn("parent");
	scene.setPosition(parent, f32x3(2.0, 1.0, 0.0));
	Handle<Entity> child = place(scene, stage, f32x3(0.0, 1.0, 0.0));
	scene.setParent(child, parent);
	place(scene, stage, f32x3(2.0, -2.0, 0.0), 3, 5);

	GpuCommandBuffer cmd = stage.draw(scene, cam);
	Console.print(f"bar stands up: {stage.redAt(cam, f32x3(-2.0, 1.3, 0.0))} {stage.redAt(cam, f32x3(-2.0, -1.3, 0.0))} not across {stage.redAt(cam, f32x3(-1.0, 0.0, 0.0))}");
	Console.print(f"child follows: {stage.redAt(cam, f32x3(2.0, 2.0, 0.0))} not at its own place {stage.redAt(cam, f32x3(0.0, 1.0, 0.0))}");
	Console.print(f"triangle: {stage.redAt(cam, f32x3(2.3, -2.3, 0.0))} its missing half {stage.redAt(cam, f32x3(1.7, -1.7, 0.0))} draws {cmd.drawCount}");
}

void main() { onStage(check); }
""")
        self.assertEqual(lines, [
            "bar stands up: true true not across false",
            "child follows: true not at its own place false",
            "triangle: true its missing half false draws 2",
        ])

    def test_views_built_together_keep_their_own_entities_until_they_are_submitted(self):
        lines = _run_game_prog(SCENE + """
void check(Stage stage) {
	Scene scene = Scene();
	place(scene, stage, f32x3(0.0, 0.0, 0.0));
	place(scene, stage, f32x3(100.0, 0.0, 0.0));
	Camera3D near = front();
	Camera3D far = front();
	far.lookAt(f32x3(100.0, 2.0, 8.0), f32x3(100.0, 2.0, 0.0));
	for (i64 frame = 0; frame < 6; frame += 1) {
		GpuCommandBuffer first = stage.renderer.buildCommandBuffer(scene, near, stage.dev, stage.target);
		GpuCommandBuffer second = stage.renderer.buildCommandBuffer(scene, far, stage.dev, stage.target);
		stage.dev.queue.submit(first);
		bool nearSquare = stage.redAt(near, f32x3(0.0, 0.0, 0.0)) && !stage.redAt(near, f32x3(0.0, -2.0, 0.0));
		stage.dev.queue.submit(second);
		bool farSquare = stage.redAt(far, f32x3(100.0, 0.0, 0.0)) && !stage.redAt(far, f32x3(100.0, 2.0, 0.0));
		if (!nearSquare || !farSquare) {
			Console.print(f"frame {frame}: near {nearSquare} far {farSquare}");
		}
	}
	Console.print(f"instance buffers {stage.renderer.instanceBufferCount}");
}

void main() { onStage(check); }
""")
        self.assertEqual(lines, ["instance buffers 2"])

    def test_a_moving_camera_writes_no_transforms_and_buffers_wait_for_the_gpu(self):
        lines = _run_game_prog(SCENE + """
void check(Stage stage) {
	Scene scene = Scene();
	for (i64 i = 0; i < 40; i += 1) {
		place(scene, stage, f32x3(f32(i % 8) - 3.5, f32(i / 8) - 2.0, 0.0));
	}
	Camera3D cam = front();
	stage.draw(scene, cam);
	for (i64 i = 0; i < 10; i += 1) {
		cam.lookAt(f32x3(f32(i) * 0.01, 0.0, 8.0), f32x3(0.0, 0.0, 0.0));
		stage.draw(scene, cam);
	}
	Console.print(f"camera moved 10 times: uploads {stage.renderer.instanceUploadCount}, commands {stage.renderer.commandRebuildCount}, draws {stage.renderer.batchedDrawCount}, visible {stage.renderer.visibleSlotCount}");

	Handle<Entity> moving = place(scene, stage, f32x3(0.0, 3.0, 0.0));
	for (i64 i = 0; i < 10; i += 1) {
		scene.setPosition(moving, f32x3(f32(i) * 0.1, 3.0, 0.0));
		stage.draw(scene, cam);
	}
	Console.print(f"finished frames share buffers: {stage.renderer.instanceBufferCount}");

	// Views that nobody has submitted yet keep their buffers, as those do that the GPU is still drawing.
	for (i64 i = 0; i < 3; i += 1) {
		scene.setPosition(moving, f32x3(f32(i) * 0.1, 3.0, 0.0));
		stage.renderer.buildCommandBuffer(scene, cam, stage.dev, stage.target);
	}
	Console.print(f"three views waiting: {stage.renderer.instanceBufferCount}");
	Console.print(f"last one drawn in place: {stage.redAt(cam, f32x3(0.9, 3.0, 0.0))}");
}

void main() { onStage(check); }
""")
        self.assertEqual(lines, [
            "camera moved 10 times: uploads 1, commands 11, draws 1, visible 40",
            "finished frames share buffers: 1",
            "three views waiting: 3",
            "last one drawn in place: true",
        ])

    def test_a_view_waits_for_its_own_submission_not_for_any(self):
        lines = _run_game_prog(SCENE + TWO_VIEWS + """
void check(Stage stage) {
	Scene scene = Scene();
	place(scene, stage, f32x3(0.0, 0.0, 0.0));
	place(scene, stage, f32x3(100.0, 0.0, 0.0));
	Camera3D near = nearView();
	Camera3D far = farView();
	GpuCommandBuffer other = stage.dev.createCommandEncoder("unrelated").finish();

	GpuCommandBuffer first = stage.renderer.buildCommandBuffer(scene, near, stage.dev, stage.target);
	stage.dev.queue.submit(other);
	GpuCommandBuffer second = stage.renderer.buildCommandBuffer(scene, far, stage.dev, stage.target);
	stage.dev.queue.submit(first);
	Console.print(f"something else submitted: {first !== second} {showsNear(stage, near)}");
	stage.dev.queue.submit(second);
	Console.print(f"then the second view: {showsFar(stage, far)}");

	// The same view again is the same command buffer, which has been submitted before.
	GpuCommandBuffer again = stage.renderer.buildCommandBuffer(scene, far, stage.dev, stage.target);
	GpuCommandBuffer twice = stage.renderer.buildCommandBuffer(scene, far, stage.dev, stage.target);
	stage.dev.queue.submit(again);
	stage.renderer.buildCommandBuffer(scene, near, stage.dev, stage.target);
	stage.dev.queue.submit(twice);
	Console.print(f"returned twice, submitted twice: {second === again && again === twice} {showsFar(stage, far)}");
}

void main() { onStage(check); }
""")
        self.assertEqual(lines, [
            "something else submitted: true true",
            "then the second view: true",
            "returned twice, submitted twice: true true",
        ])

    def test_a_command_buffer_submitted_twice_waits_for_the_gpu_to_finish_it_twice(self):
        lines = _run_game_prog(SCENE + LATE_DEVICE + """
void check(LateBackend late, Stage stage) {
	Scene scene = Scene();
	place(scene, stage, f32x3(0.0, 0.0, 0.0));
	Vector<Camera3D> views = Vector<Camera3D>();
	for (i64 i = 0; i < 4; i += 1) {
		Camera3D view = front();
		view.lookAt(f32x3(0.0, f32(i), 8.0), f32x3(0.0, f32(i), 0.0));
		views.push(view);
	}
	GpuCommandBuffer first = stage.renderer.buildCommandBuffer(scene, views[0], stage.dev, stage.target);
	GpuCommandBuffer second = stage.renderer.buildCommandBuffer(scene, views[0], stage.dev, stage.target);
	i64 one = stage.dev.queue.submit(first);
	i64 two = stage.dev.queue.submit(second);
	Console.print(f"an unchanged view is one command buffer {first === second}, with the tickets {one} and {two}");

	GpuCommandBuffer drawing = stage.renderer.buildCommandBuffer(scene, views[1], stage.dev, stage.target);
	late.done = one;
	GpuCommandBuffer half = stage.renderer.buildCommandBuffer(scene, views[2], stage.dev, stage.target);
	late.done = two;
	GpuCommandBuffer over = stage.renderer.buildCommandBuffer(scene, views[3], stage.dev, stage.target);
	Console.print(f"recorded again: none done {drawing === first}, one done {half === first}, both done {over === first}");
}

void main() {
	LateBackend late = LateBackend();
	onDevice(late, late.software, (stage) => { check(late, stage); });
}
""")
        self.assertEqual(lines, [
            "an unchanged view is one command buffer true, with the tickets 1 and 2",
            "recorded again: none done false, one done false, both done true",
        ])

    def test_any_number_of_views_can_wait_up_to_a_limit_that_says_so(self):
        lines = _run_game_prog(SCENE + """
void check(Stage stage) {
	Scene scene = Scene();
	Vector<Camera3D> views = Vector<Camera3D>();
	for (i64 i = 0; i < 40; i += 1) {
		f32 x = f32(i) * f32(100.0);
		place(scene, stage, f32x3(x, 0.0, 0.0));
		Camera3D view = Camera3D(60.0, 1.0);
		view.lookAt(f32x3(x, f32(i % 3), 8.0), f32x3(x, f32(i % 3), 0.0));
		views.push(view);
	}
	Vector<GpuCommandBuffer> built = Vector<GpuCommandBuffer>();
	for view in views {
		built.push(stage.renderer.buildCommandBuffer(scene, view, stage.dev, stage.target));
	}
	i64 right = 0;
	for (i64 i = 0; i < views.length; i += 1) {
		stage.dev.queue.submit(built[i]);
		f32 x = f32(i) * f32(100.0);
		if (stage.redAt(views[i], f32x3(x, 0.0, 0.0)) && !stage.redAt(views[i], f32x3(x, 2.0, 0.0))) {
			right += 1;
		}
	}
	Console.print(f"views {views.length} right {right}");

	Camera3D cam = views[0];
	i64 waiting = 0;
	try {
		while (true) {
			cam.lookAt(f32x3(0.0, 0.0, f32(8.0) + f32(waiting) * f32(0.01)), f32x3(0.0, 0.0, 0.0));
			stage.renderer.buildCommandBuffer(scene, cam, stage.dev, stage.target);
			waiting += 1;
		}
	} catch (StateError e) {
		Console.print(f"{waiting == SCENE_MAX_WAITING_VIEWS} {e.message()}");
	}
	stage.renderer.discardAll();
	stage.draw(scene, cam);
	Console.print(f"after discardAll: {stage.redAt(cam, f32x3(0.0, 0.0, 0.0))}");

	GpuCommandBuffer unused = stage.renderer.buildCommandBuffer(scene, views[1], stage.dev, stage.target);
	stage.renderer.discard(unused);
	Console.print(f"a discarded one is recorded again: {unused === stage.renderer.buildCommandBuffer(scene, views[2], stage.dev, stage.target)}");
}

void main() { onStage(check); }
""")
        self.assertEqual(lines, [
            "views 40 right 40",
            "true SceneRenderer: 256 views wait to be submitted; submit each command buffer that buildCommandBuffer returns, or give it to discard",
            "after discardAll: true",
            "a discarded one is recorded again: true",
        ])

    def test_a_view_for_one_device_waits_while_another_device_builds(self):
        lines = _run_game_prog(SCENE + """
void check(Stage stage) {
	Scene scene = Scene();
	place(scene, stage, f32x3(0.0, 0.0, 0.0));
	Camera3D cam = front();
	GpuCommandBuffer first = stage.renderer.buildCommandBuffer(scene, cam, stage.dev, stage.target);
	GpuDevice other = GpuDevice.createSoftware();
	try {
		GpuTexture target = other.createTexture(SIZE, SIZE, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET);
		try {
			stage.renderer.buildCommandBuffer(scene, cam, other, target);
		} finally { target.close(); }
	} finally { other.close(); }
	stage.dev.queue.submit(first);
	Console.print(f"{stage.redAt(cam, f32x3(0.0, 0.0, 0.0))}");
}

void main() { onStage(check); }
""")
        self.assertEqual(lines, ["true"])

    def test_a_frame_allocates_nothing_while_the_camera_and_the_entities_move(self):
        lines = _run_game_prog(SCENE + """
import Library.Core.Memory.Runtime;

i64 allocations(Stage stage, Scene scene, Camera3D cam, Handle<Entity> moving, i64 frames, bool submits) {
	i64 most = 0;
	for (i64 i = 0; i < frames; i += 1) {
		// The camera turns, so that entities come and go, and one entity moves.
		cam.lookAt(f32x3(0.0, 0.0, 8.0), f32x3(f32(i % 24) * f32(0.4) - f32(4.0), 0.0, 0.0));
		scene.setPosition(moving, f32x3(f32(i % 7), 3.0, 0.0));
		i64 before = Runtime.allocationCount();
		GpuCommandBuffer cmd = stage.renderer.buildCommandBuffer(scene, cam, stage.dev, stage.target);
		most = Math.max(most, Runtime.allocationCount() - before);
		if (submits) {
			stage.dev.queue.submit(cmd);
		} else {
			stage.renderer.discard(cmd);
		}
	}
	return most;
}

void check(Stage stage) {
	Scene scene = Scene();
	for (i64 i = 0; i < 400; i += 1) {
		place(scene, stage, f32x3(f32(i % 40) - f32(20.0), f32(i / 40) - f32(5.0), 0.0));
	}
	Handle<Entity> moving = place(scene, stage, f32x3(0.0, 3.0, 0.0));
	Camera3D cam = front();
	allocations(stage, scene, cam, moving, 24, true);
	i64 uploads = stage.renderer.instanceUploadCount;
	Console.print(f"submitted: {allocations(stage, scene, cam, moving, 48, true)}, uploads {stage.renderer.instanceUploadCount - uploads}");
	Console.print(f"discarded: {allocations(stage, scene, cam, moving, 48, false)}");
}

void main() { onStage(check); }
""")
        self.assertEqual(lines, ["submitted: 0, uploads 48", "discarded: 0"])

    def test_frames_that_find_no_slot_hold_no_buffers(self):
        lines = _run_game_prog(SCENE + """
void check(Stage stage) {
	Scene scene = Scene();
	Handle<Entity> moving = place(scene, stage, f32x3(0.0, 0.0, 0.0));
	Camera3D cam = front();
	FrameStream stream = FrameStream(60, 3);
	while (stream.acquireNextFrame(0, 1000000) != null) {
	}
	i64 dropped = 0;
	for (i64 i = 0; i < 300; i += 1) {
		scene.setPosition(moving, f32x3(f32(i) * f32(0.001), 0.0, 0.0));
		if (stage.renderer.renderFrame(scene, cam, stage.dev, stage.target, stream, 2000000 + i) == null) {
			dropped += 1;
		}
	}
	Console.print(f"dropped {dropped}, instance buffers {stage.renderer.instanceBufferCount}");
}

void main() { onStage(check); }
""")
        self.assertEqual(lines, ["dropped 300, instance buffers 1"])


if __name__ == "__main__":
    unittest.main()
