"""What frames hold, and that it is free again: frames of `SceneRenderer.renderFrame` that fail, and frames shown in a window.

From the repository root:
    nix develop -c env PYTHONPATH=.:tests:engine/python python3 -B -m unittest tests.test_game_frames
"""

from __future__ import annotations

import unittest

from test_game_pixels import LATE_DEVICE, SCENE
from test_stdlib_game import _run_game_prog

FRAMES = SCENE + LATE_DEVICE + """
/// Renders one frame and says how it ended.
string frame(Stage stage, Scene scene, Camera3D cam, FrameStream stream, i64? nowNs) {
	try {
		(FrameTiming, GpuCommandBuffer)? shown = stage.renderer.renderFrame(scene, cam, stage.dev, stage.target, stream, nowNs);
		if (shown == null) {
			return "dropped";
		}
		var (timing, _) = shown;
		return f"frame {timing.frameIndex}";
	} catch (InvalidArgumentError e) {
		return "refused";
	} catch (IError e) {
		return "failed";
	}
}

void counts(FrameStream stream) {
	Console.print(f"in flight {stream.inFlightCount}, shown {stream.presentedCount}, dropped {stream.droppedFrameCount}");
}
"""


class FailingFrames(unittest.TestCase):
    def test_a_submission_that_fails_leaves_the_slot_and_the_view_free(self):
        lines = _run_game_prog(FRAMES + """
void check(LateBackend late, Stage stage) {
	Scene scene = Scene();
	EntityId good = place(scene, stage, f32x3(0.0, 0.0, 0.0));
	Camera3D cam = front();
	FrameStream stream = FrameStream(60, 3);
	EntityId bad = scene.spawn("no such pipeline");
	scene.setRenderable(bad, Renderable(987654, 6, 0, 0, 0, 0, 1));
	i64 failed = 0;
	for (i64 i = 0; i < 300; i += 1) {
		scene.setPosition(good, f32x3(f32(i) * f32(0.001), 0.0, 0.0));
		if (frame(stage, scene, cam, stream, 1000000 + i) == "failed") {
			failed += 1;
		}
	}
	Console.print(f"failed {failed}, instance buffers {stage.renderer.instanceBufferCount}");
	counts(stream);
	scene.destroy(bad);
	// The GPU finishes nothing, so three frames can be in flight and the fourth finds no slot.
	for (i64 i = 0; i < 4; i += 1) {
		Console.print(frame(stage, scene, cam, stream, 2000000 + i));
	}
	counts(stream);
	late.done = 1;
	Console.print(frame(stage, scene, cam, stream, 3000000));
	Console.print(stage.redAt(cam, f32x3(0.299, 0.0, 0.0)));
}

void main() {
	LateBackend late = LateBackend();
	onDevice(late, late.software, (Stage stage) => { check(late, stage); });
}
""")
        self.assertEqual(lines, ["failed 300, instance buffers 1", "in flight 0, shown 0, dropped 0", "frame 1", "frame 2", "frame 3", "dropped",
                                 "in flight 3, shown 3, dropped 1", "frame 4", "true"])

    def test_a_time_that_is_refused_leaves_the_view_free(self):
        lines = _run_game_prog(FRAMES + """
void check(Stage stage) {
	Scene scene = Scene();
	EntityId square = place(scene, stage, f32x3(0.0, 0.0, 0.0));
	Camera3D cam = front();
	FrameStream stream = FrameStream(60, 3);
	i64 refused = 0;
	for (i64 i = 0; i < 300; i += 1) {
		scene.setPosition(square, f32x3(f32(i) * f32(0.001), 0.0, 0.0));
		if (frame(stage, scene, cam, stream, -1) == "refused") {
			refused += 1;
		}
	}
	Console.print(f"refused {refused}, instance buffers {stage.renderer.instanceBufferCount}");
	counts(stream);
	Console.print(frame(stage, scene, cam, stream, null));
}

void main() { onStage(check); }
""")
        self.assertEqual(lines[1:], ["in flight 0, shown 0, dropped 0", "frame 1"])
        self.assertIn(lines[0], ("refused 300, instance buffers 0", "refused 300, instance buffers 1"))


class ShownFrames(unittest.TestCase):
    def test_views_shown_through_a_swapchain_are_used_again(self):
        """A window shows its frames with `submitAndPresent`. A view that isn't marked as submitted there waits for ever."""
        lines = _run_game_prog(FRAMES + """
void check(Stage stage) {
	Scene scene = Scene();
	EntityId square = place(scene, stage, f32x3(0.0, 0.0, 0.0));
	Camera3D cam = front();
	IGpuSwapchain window = stage.dev.createSwapchain(SwapchainDesc(64, 64, 60));
	try {
		for (i64 i = 0; i < 300; i += 1) {
			scene.setPosition(square, f32x3(f32(i) * f32(0.001), 0.0, 0.0));
			SwapchainFrame? shown = window.acquireNextDrawable(stage.dev.queue.completedFence, i * 2 + 1);
			if (shown == null) {
				Console.print(f"no drawable for frame {i}");
				return;
			}
			GpuCommandBuffer commands = stage.renderer.buildCommandBuffer(scene, cam, stage.dev, stage.target);
			i64 ticket = stage.dev.queue.submitAndPresent(commands, window, shown, i * 2 + 2);
			if (commands.submittedTicket != ticket || commands.submissionCount != 1) {
				Console.print(f"frame {i}: ticket {commands.submittedTicket} and not {ticket}, submitted {commands.submissionCount} times");
				return;
			}
		}
		Console.print(f"instance buffers {stage.renderer.instanceBufferCount}");
	} finally { window.close(); }
}

void main() { onStage(check); }
""")
        self.assertEqual(lines, ["instance buffers 1"])

    def test_commands_that_are_recorded_again_have_not_been_submitted(self):
        lines = _run_game_prog(FRAMES + """
void check(Stage stage) {
	GpuCommandBuffer commands = GpuCommandBuffer.empty("twice");
	GpuCommandEncoder encoder = stage.dev.createCommandEncoder("twice");
	for (i64 i = 0; i < 2; i += 1) {
		encoder.reset();
		encoder.beginRenderPass(stage.target.id);
		encoder.endRenderPass();
		encoder.finishInto(commands);
		Console.print(f"recorded: ticket {commands.submittedTicket}, submitted {commands.submissionCount} times");
		i64 ticket = stage.dev.queue.submit(commands);
		stage.dev.queue.submit(commands);
		Console.print(f"submitted: {commands.submittedTicket == ticket + 1}, {commands.submissionCount} times");
	}
}

void main() { onStage(check); }
""")
        self.assertEqual(lines, ["recorded: ticket 0, submitted 0 times", "submitted: true, 2 times"] * 2)


if __name__ == "__main__":
    unittest.main()
