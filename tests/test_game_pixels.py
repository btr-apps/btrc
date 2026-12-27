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
"""


SCENE = IMPORTS + """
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


LATE_DEVICE = """
/// A software device that has finished only the work up to the ticket `done`.
class LateBackend extends SoftwareBackend {
	public i64 done = 0;

	public LateBackend() { super(); }
	public override i64 pollCompletedFence() { return self.done; }
	public override i64? finishedNs(i64 ticket) { return ticket <= self.done ? super.finishedNs(ticket) : null; }
}
"""


if __name__ == "__main__":
    unittest.main()
