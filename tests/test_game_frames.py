"""Frames of `SceneRenderer.renderFrame` that fail: what they held is free again.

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
    @unittest.expectedFailure  # The three slots stay taken, and every later frame is dropped.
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

    @unittest.expectedFailure  # Each of them keeps its view, until 256 views wait to be submitted.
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


if __name__ == "__main__":
    unittest.main()
