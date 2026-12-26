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
		(FrameTiming, GPUCommandBuffer)? shown = stage.renderer.renderFrame(scene, cam, stage.dev, stage.target, stream, nowNs);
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
    def test_a_time_that_is_refused_leaves_the_view_free(self):
        lines = _run_game_prog(FRAMES + """
void check(Stage stage) {
	Scene scene = Scene();
	Handle<Entity> square = place(scene, stage, f32x3(0.0, 0.0, 0.0));
	Camera3D cam = front();
	FrameStream stream = FrameStream(60.0);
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
