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


CHANGES = SCENE + """
import Library.Core.Runtime;

const i64 SQUARES = 300;

/// The vertex counts of the draws in `commands`, which name the squares here.
string drawn(GpuCommandBuffer commands) {
	StringBuilder all = StringBuilder();
	for (i64 i = 0; i < commands.length; i += 1) {
		switch (commands[i]) {
			case GpuCommand.Draw(vertices, instances, _, first):
				all.append(f"{vertices}x{instances}@{first} ");
			default:
				break;
		}
	}
	return all.toString();
}

/// The most allocations that one frame made after `change`, over the later ones of 48 frames.
i64 allocations(Stage stage, Scene scene, Camera3D cam, Function<void(i64)> change) {
	i64 most = 0;
	for (i64 i = 0; i < 48; i += 1) {
		change(i);
		i64 before = Runtime.allocationCount();
		GpuCommandBuffer commands = stage.renderer.buildCommandBuffer(scene, cam, stage.dev, stage.target);
		if (i >= 8) {
			most = Math.max(most, Runtime.allocationCount() - before);
		}
		stage.renderer.discard(commands);
	}
	return most;
}
"""


class ChangedScenes(unittest.TestCase):
    @unittest.expectedFailure  # Every one of them builds all slots again, with 4 allocations.
    def test_changes_that_no_picture_shows_build_nothing(self):
        lines = _run_game_prog(CHANGES + """
void check(Stage stage) {
	Scene scene = Scene();
	Vector<EntityId> squares = [];
	for (i64 i = 0; i < SQUARES; i += 1) {
		squares.push(place(scene, stage, f32x3(f32(i % 20) - f32(10.0), f32(i / 20) - f32(7.0), 0.0)));
	}
	Camera3D cam = front();
	stage.draw(scene, cam);
	Function<void(string, Function<void(EntityId, i64)>)> after = (string name, Function<void(EntityId, i64)> change) => {
		i64 slots = stage.renderer.slotRebuildCount;
		i64 commands = stage.renderer.commandRebuildCount;
		i64 most = allocations(stage, scene, cam, (i64 i) => { for square in squares { change(square, i); } });
		Console.print(f"{name}: {most} allocations, slots {stage.renderer.slotRebuildCount - slots}, commands {stage.renderer.commandRebuildCount - commands}");
	};
	after("velocity", (EntityId e, i64 i) => { scene.setVelocity(e, f32x3(f32(i), 0.0, 0.0)); });
	after("flags", (EntityId e, i64 i) => { scene.setUserFlags(e, u32(i) << 5); });
	after("more flags", (EntityId e, i64 i) => { if (i % 2 == 0) { scene.addUserFlags(e, 1 << 9); } else { scene.removeUserFlags(e, 1 << 9); } });
	after("layers", (EntityId e, i64 i) => { scene.setLayerMask(e, u32(i)); });
	after("collider", (EntityId e, i64 i) => { scene.setCollider(e, i % 2 == 0 ? ColliderComponent(ColliderShape.Sphere) : null); });
}

void main() { onStage(check); }
""")
        self.assertEqual(lines, [f"{name}: 0 allocations, slots 0, commands 0" for name in ("velocity", "flags", "more flags", "layers", "collider")])

    @unittest.expectedFailure  # Sorting the slots allocates.
    def test_changes_that_a_picture_shows_allocate_nothing(self):
        lines = _run_game_prog(CHANGES + """
void check(Stage stage) {
	Scene scene = Scene();
	Vector<EntityId> squares = [];
	for (i64 i = 0; i < SQUARES; i += 1) {
		squares.push(place(scene, stage, f32x3(f32(i % 20) - f32(10.0), f32(i / 20) - f32(7.0), 0.0)));
	}
	Camera3D cam = front();
	i64 slots = stage.renderer.slotRebuildCount;
	i64 most = allocations(stage, scene, cam, (i64 i) => { scene.setRenderable(squares[i * 5], Renderable(stage.pipe.id, 6, 0, 0, 0, 0, i32(i % 3))); });
	Console.print(f"look: {most} allocations, slots {stage.renderer.slotRebuildCount - slots}");
	most = allocations(stage, scene, cam, (i64 i) => { scene.setBounds(squares[i], Aabb3D(f32x3(-0.5, -0.5, -0.5), f32x3(f32(i), 0.5, 0.5))); });
	Console.print(f"bounds: {most} allocations");
	most = allocations(stage, scene, cam, (i64 i) => { scene.destroy(squares[SQUARES - 1 - i]); });
	Console.print(f"fewer: {most} allocations, slots {stage.renderer.retainedSlotCount}");
}

void main() { onStage(check); }
""")
        self.assertEqual(lines, ["look: 0 allocations, slots 48", "bounds: 0 allocations", "fewer: 0 allocations, slots 252"])

    def test_draws_are_in_the_order_of_their_keys_and_then_of_the_entities(self):
        """200 squares with keys from 0 to 6. The vertex count names a square, and two in a row with the same one are one draw."""
        keys = [i * i % 7 for i in range(200)]
        order = sorted(range(200), key=lambda i: keys[i])
        lines = _run_game_prog(CHANGES + """
void check(Stage stage) {
	Scene scene = Scene();
	Vector<EntityId> squares = [];
	for (i64 i = 0; i < 200; i += 1) {
		squares.push(place(scene, stage, f32x3(0.0, 0.0, 0.0), i32(6 + i), i32(i * i % 7)));
	}
	Camera3D cam = front();
	Console.print(drawn(stage.draw(scene, cam)));
	// The last square takes the place of the first one, and gets the lowest key.
	scene.destroy(squares[0]);
	scene.setRenderable(squares[199], Renderable(stage.pipe.id, 205, 0, 0, 0, 0, -1));
	Console.print(drawn(stage.draw(scene, cam)));
	scene.setRenderable(squares[1], null);
	scene.setVisible(squares[7], false);
	Console.print(drawn(stage.draw(scene, cam)));
}

void main() { onStage(check); }
""")
        first = [6 + i for i in order]
        second = [205] + [6 + i for i in order if i not in (0, 199)]
        third = [n for n in second if n not in (7, 13)]
        self.assertEqual(lines, ["".join(f"{n}x1@{place} " for place, n in enumerate(names)) for names in (first, second, third)])


if __name__ == "__main__":
    unittest.main()
