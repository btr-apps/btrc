"""End-to-end tests for foundation-only `Library.Game`.

Covers `GameTables` (`ColliderShape`, `CameraPreset`) and a `switch` that forgets a preset,
`FixedTimestepClock` & `GameLoop`, SIMD `Quaternion` / `Transform` / 2D & 3D collision primitives /
`SpatialHash2D`, `Camera2D` & `Camera3D` projection + frustum culling, `Scene` generational SoA ECS
with user bitmasks & generic `ComponentStore<T>`, chunked `Tilemap` over user masks, genre-agnostic
`InputMap` over user `u32` action IDs, `SceneRenderer` over `Library.GPU` with `===`, and `@realtime`
effect enforcement (`E0136`).

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_limits.py tests/test_stdlib_game.py
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from test_stdlib_gpu_xplat import cross_target_sdkroot  # noqa: E402
from manifests import manifest  # noqa: E402
from test_build import run_program  # noqa: E402



def _build_game_prog(code: str, extra_deps: tuple[str, ...] = ()):
    td = tempfile.TemporaryDirectory(prefix="btrc-game-std-")
    root = Path(td.name)
    pkg = root / "GameTestApp"
    pkg.mkdir()
    deps = (
        "Library.Core",
        "Library.System",
        "Library.Geometry",
        "Library.GPU",
        "Library.Hardware",
        "Library.Game",
        *extra_deps,
    )
    (pkg / "btrc.toml").write_text(manifest("GameTestApp", *deps))
    (pkg / "Main.btrc").write_text(code)
    return td, build(pkg, root / "store", jobs=2)


def _run_game_prog(code: str, extra_deps: tuple[str, ...] = ()) -> list[str]:
    td, res = _build_game_prog(code, extra_deps)
    try:
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = run_program(res.executable)
        if proc.returncode != 0:
            raise AssertionError(f"exit={proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        return proc.stdout.splitlines()
    finally:
        td.cleanup()


class TestStdlibGame(unittest.TestCase):
    def test_game_tables_and_completeness(self):
        lines = _run_game_prog("""import Library.Game.Collider;
import Library.Geometry.Camera3D;

void main() {
	// Two solids that see each other's layer collide in every pair of shapes, and with one that looks away nothing does.
	i64 pairs = 0;
	for (u8 a = 0; ColliderShape.of(a) != null; a += 1) {
		for (u8 b = 0; ColliderShape.of(b) != null; b += 1) {
			ColliderComponent mine = ColliderComponent(ColliderShape.of(a) || ColliderShape.Circle);
			ColliderComponent other = ColliderComponent(ColliderShape.of(b) || ColliderShape.Circle);
			ColliderComponent away = ColliderComponent(other.shape, collisionMask = 2);
			pairs += u8(mine.shape) == a && u8(other.shape) == b && mine.canCollideWith(other) && !mine.canCollideWith(away) ? 1 : 0;
		}
	}
	bool shapesOk = pairs == 36;

	bool presetsOk = cameraPresetCount() == 5
		&& !CameraLens.of(CameraPreset.PerspectiveStandard).isOrthographic
		&& CameraLens.of(CameraPreset.PerspectiveWide).fovDegrees == f32(90.0)
		&& CameraLens.of(CameraPreset.Orthographic2D).isOrthographic
		&& CameraLens.of(CameraPreset.OrthographicIsometric).orthoSize == f32(12.0)
		&& cameraPresetName(CameraPreset.PerspectiveTelephoto) == "Perspective Telephoto";

	Console.print(shapesOk);
	Console.print(presetsOk);
}
""")
        self.assertEqual(lines, ["true", "true"])

        # A program that gives each preset something of its own is told about the preset it forgot.
        td, res = _build_game_prog("""import Library.Game.Collider;
import Library.Geometry.Camera3D;

string lensOf(CameraPreset preset) {
	switch (preset) {
		case CameraPreset.PerspectiveStandard: return "50mm";
		case CameraPreset.PerspectiveWide: return "24mm";
		case CameraPreset.PerspectiveTelephoto: return "85mm";
		case CameraPreset.OrthographicIsometric: return "none";
	}
}

void main() { Console.print(lensOf(CameraPreset.Orthographic2D)); }
""")
        td.cleanup()
        self.assertTrue(any("Orthographic2D" in each for each in res.diagnostics), res.diagnostics)

    def test_game_loop_fixed_timestep_clamping_and_frame_stream(self):
        lines = _run_game_prog("""import Library.Core.Error;
import Library.Core.Math;
import Library.GPU.FrameStream;
import Library.Game.Loop;

void main() {
	bool argErrs = true;
	try { FixedTimestepClock(0.0); argErrs = false; } catch (InvalidArgumentError e) {}
	try { FixedTimestepClock(Math.nan()); argErrs = false; } catch (InvalidArgumentError e) {}
	try { FixedTimestepClock(60.0, -0.1); argErrs = false; } catch (InvalidArgumentError e) {}
	try { FixedTimestepClock(60.0, 0.25, 0); argErrs = false; } catch (InvalidArgumentError e) {}

	// Determinism, paused, setter validation, and interpolation alpha at 60 Hz.
	FixedTimestepClock clk = FixedTimestepClock(60.0, 0.1, 4);
	bool setHzErr = false;
	try { clk.fixedHz = 0.0; } catch (InvalidArgumentError e) { setHzErr = true; }
	bool setHzNanErr = false;
	try { clk.fixedHz = Math.nan(); } catch (InvalidArgumentError e) { setHzNanErr = true; }
	i64 s1 = clk.advance(1.0 / 120.0);
	bool halfOk = setHzErr && setHzNanErr && !clk.paused && s1 == 0 && Math.absFloat(clk.alpha - 0.5) < 1e-6 && clk.totalSteps == 0 && clk.totalFrames == 1;
	i64 s2 = clk.advance(1.0 / 60.0);
	bool stepOk = s2 == 1 && Math.absFloat(clk.alpha - 0.5) < 1e-6 && clk.totalSteps == 1;

	// Reject NaN, +Inf, -Inf, negative dt without changing state.
	f64 alphaBefore = clk.alpha;
	i64 sNan = clk.advance(Math.nan());
	i64 sInf = clk.advance(Math.inf());
	i64 sNegInf = clk.advance(-Math.inf());
	i64 sNeg = clk.advance(-0.05);
	i64 sNegNs = clk.advanceNanos(-500);
	bool rejectOk = sNan == 0 && sInf == 0 && sNegInf == 0 && sNeg == 0 && sNegNs == 0
		&& clk.rejectedDeltas == 5 && clk.alpha == alphaBefore && clk.totalSteps == 1;

	// Spiral-of-death clamping.
	i64 sSpike = clk.advance(5.0);
	bool clampOk = sSpike == 4 && clk.clampedFrames == 1 && clk.alpha >= 0.0 && clk.alpha <= 1.0 && clk.totalSteps == 5;

	// Pause/resume via paused.
	clk.paused = true;
	bool pausedState = clk.paused;
	i64 sPaused = clk.advance(0.05);
	clk.paused = false;
	bool pauseOk = pausedState && !clk.paused && sPaused == 0 && clk.totalSteps == 5;

	// GameLoop integrated with caller/display-supplied refresh rate (e.g. 144 Hz -> 240 Hz, no hardcoded 60/120 Hz).
	GameLoop loop = GameLoop(120.0, 144, 3, 0.25, 8);
	loop.start();
	FrameStream frames = loop.frameStream;
	FrameSlot? slot0 = frames.acquireNextFrame(0, 1000000000);
	i64 steps0 = loop.tickAtNanos(1000000000);
	bool loopOk = false;
	if (slot0 != null && steps0 == 0 && loop.isRunning && loop.displayRefreshHz == 144) {
		frames.present(slot0, 1, 1004000000);
		bool over0 = loop.frameStream.lastFrameOverBudget;
		FrameSlot? slot1 = frames.acquireNextFrame(1, 1016666667);
		i64 steps1 = loop.tickAtNanos(1016666667);
		if (slot1 != null) {
			frames.present(slot1, 2, 1020000000);
			FrameTiming? t1 = loop.frameStream.latestTiming();
			i64 backSteps = loop.tickAtNanos(1000000000);
			i64 prevPresented = loop.frameStream.presentedCount;
			loop.reconfigureDisplayRefreshRateHz(240);
			FrameStream rebound = loop.frameStream;
			loop.frameStream = rebound;
			loopOk = !over0 && t1 != null && !t1.overBudget && steps1 == 2 && backSteps == 0
				&& loop.clock.rejectedDeltas == 1 && prevPresented == 2
				&& loop.displayRefreshHz == 240 && loop.targetFrameBudgetNs == 4166666;
		}
	}

	Console.print(argErrs && halfOk && stepOk && rejectOk);
	Console.print(clampOk && pauseOk && loopOk);
}
""")
        self.assertEqual(lines, ["true", "true"])

    def test_math3d_quaternions_transforms_collisions_and_spatial_hash(self):
        lines = _run_game_prog("""import Library.Core.Error;
import Library.Core.Math;
import Library.Core.MemoryRange;
import Library.Geometry.{Bounds, Quaternion, Transform, Vectors};
import Library.Game.SpatialHash2D;

@realtime Quaternion rtComposeQuat(f32x3 axis, f32 angle) {
	Quaternion q = Quaternion.fromAxisAngle(axis, angle);
	return q * q.conjugate();
}

void main() {
	// 1. Quaternions: @realtime value struct, axis-angle, Euler, multiplication, conjugate, slerp, toMat4, plain MemoryRange.
	f32 halfPi = f32(Math.pi() * 0.5);
	Quaternion qy = Quaternion.fromAxisAngle(f32x3(0.0, 1.0, 0.0), halfPi);
	MemoryRange<Quaternion> qBuf = MemoryRange.allocate<Quaternion>(2);
	qBuf[0] = qy;
	qBuf[1] = rtComposeQuat(f32x3(0.0, 1.0, 0.0), halfPi);
	f32x3 rotX = qBuf[0].rotate(f32x3(1.0, 0.0, 0.0));
	f32x4x4 mRot = qy.toMat4();
	f32x4 rotMat = mRot * f32x4(1.0, 0.0, 0.0, 1.0);
	Quaternion qyEuler = Quaternion.fromEuler(0.0, halfPi, 0.0);
	f32x3 rotEuler = qyEuler.rotate(f32x3(1.0, 0.0, 0.0));
	Quaternion qBack = (qy * qy.conjugate());
	f32x3 backV = qBack.rotate(f32x3(3.0, -2.0, 5.0));
	Quaternion qMid = Quaternion.slerp(Quaternion.identity(), qy, 0.5);
	f32x3 midV = qMid.rotate(f32x3(1.0, 0.0, 0.0));
	f32 s45 = f32(Math.sqrt2() * 0.5);
	Quaternion qZeroAxis = Quaternion.fromAxisAngle(f32x3(0.0, 0.0, 0.0), 1.2);
	Quaternion qNan = Quaternion(f32(Math.nan()), 0.0, 0.0, 1.0);
	bool quatOk = Math.absFloat(f64(rotX.x)) < 1e-5 && Math.absFloat(f64(rotX.z + 1.0)) < 1e-5
		&& Math.absFloat(f64(rotMat.x - rotX.x)) < 1e-5 && Math.absFloat(f64(rotMat.z - rotX.z)) < 1e-5
		&& Math.absFloat(f64(rotEuler.z + 1.0)) < 1e-5
		&& Math.absFloat(f64(backV.x - 3.0)) < 1e-4 && Math.absFloat(f64(backV.y + 2.0)) < 1e-4 && Math.absFloat(f64(backV.z - 5.0)) < 1e-4
		&& Math.absFloat(f64(midV.x - s45)) < 1e-4 && Math.absFloat(f64(midV.z + s45)) < 1e-4
		&& qZeroAxis == Quaternion.identity() && qNan == Quaternion.identity();

	// 2. Transform properties (position, rotation, scale, parent, localMatrix, worldMatrix, worldPosition) + `===` cycle rejection.
	Transform parent = Transform();
	parent.position = f32x3(10.0, 0.0, 0.0);
	parent.rotation = qy;
	parent.scale = f32x3(2.0, 2.0, 2.0);
	Transform child = Transform(parent);
	child.position = f32x3(1.0, 0.0, 0.0);
	f32x3 wp = child.worldPosition;
	u64 revAfterFirst = child.revision;
	f32x4x4 lm = child.localMatrix;
	f32x4x4 wm2 = child.worldMatrix;
	Quaternion pRot = parent.rotation;
	bool cleanCacheOk = child.revision == revAfterFirst && !child.isDirty && wm2[3].x == wp.x && lm[3].x == 1.0 && pRot == qy;
	f32x3 ptWorld = child.transformPoint(f32x3(0.5, 1.0, 0.0));
	f32x3 ptBack = child.inverseTransformPoint(ptWorld);
	parent.position = f32x3(12.0, 0.0, 0.0);
	bool ancestorDirtyOk = child.isDirty;
	parent.position = f32x3(10.0, 0.0, 0.0);
	bool cycleRejected = false;
	try { parent.parent = child; } catch (StateError e) { cycleRejected = true; }
	bool selfCycleRejected = false;
	try { parent.parent = parent; } catch (StateError e) { selfCycleRejected = true; }
	Transform deep = Transform();
	for (i64 d = 0; d < 256; d += 1) { deep = Transform(deep); }
	bool depthRejected = false;
	try { Transform(deep); } catch (StateError e) { depthRejected = true; }
	bool xformOk = cleanCacheOk && ancestorDirtyOk && cycleRejected && selfCycleRejected && depthRejected
		&& Math.absFloat(f64(wp.x - 10.0)) < 1e-4 && Math.absFloat(f64(wp.z + 2.0)) < 1e-4
		&& Math.absFloat(f64(ptBack.x - 0.5)) < 1e-4 && Math.absFloat(f64(ptBack.y - 1.0)) < 1e-4 && Math.absFloat(f64(ptBack.z)) < 1e-4;

	// 3. Collision primitives & Ray3D.
	Bounds2D b2a = Bounds2D(f32x2(0.0, 0.0), f32x2(4.0, 4.0));
	Bounds2D b2b = Bounds2D(f32x2(3.0, 3.0), f32x2(6.0, 6.0));
	Circle c2 = Circle(f32x2(5.0, 2.0), 1.5);
	Bounds3D b3 = Bounds3D(f32x3(-1.0, -1.0, -1.0), f32x3(1.0, 1.0, 1.0));
	Sphere s3 = Sphere(f32x3(0.0, 0.0, 0.0), 2.0);
	Ray3D rHit = Ray3D(f32x3(0.0, 0.0, 5.0), f32x3(0.0, 0.0, -1.0));
	f32? boxHit = rHit.intersectBounds(b3);
	f32? sphHit = rHit.intersectSphere(s3);
	Ray3D rParMiss = Ray3D(f32x3(5.0, 0.0, 0.0), f32x3(0.0, 1.0, 0.0));
	Ray3D rInside = Ray3D(f32x3(0.0, 0.0, 0.0), f32x3(1.0, 0.0, 0.0));
	bool primErrs = true;
	try { Ray3D(f32x3(0.0, 0.0, 0.0), f32x3(0.0, 0.0, 0.0)); primErrs = false; } catch (InvalidArgumentError e) {}
	try { Bounds3D(f32x3(f32(Math.nan()), 0.0, 0.0), f32x3(1.0, 1.0, 1.0)); primErrs = false; } catch (InvalidArgumentError e) {}
	try { Sphere(f32x3(0.0, 0.0, 0.0), -1.0); primErrs = false; } catch (InvalidArgumentError e) {}
	bool colOk = primErrs && b2a.intersects(b2b) && b2a.intersectsCircle(c2) && b3.intersectsSphere(s3)
		&& boxHit != null && Math.absFloat(f64(boxHit - 4.0)) < 1e-4
		&& sphHit != null && Math.absFloat(f64(sphHit - 3.0)) < 1e-4
		&& rParMiss.intersectBounds(b3) == null
		&& rInside.intersectBounds(b3) == f32(0.0) && rInside.intersectSphere(s3) == f32(0.0);

	// 4. SpatialHash2D broad phase.
	SpatialHash2D grid = SpatialHash2D(10.0, 64, 64, 512);
	grid.insert(101, Bounds2D(f32x2(-15.0, -5.0), f32x2(15.0, 5.0)));
	grid.insert(202, Bounds2D(f32x2(100.0, 100.0), f32x2(110.0, 110.0)));
	grid.insert(303, Bounds2D(f32x2(-2.0, -2.0), f32x2(2.0, 2.0)));
	MemoryRange<i64> out = MemoryRange.allocate<i64>(16);
	i64 nNear = grid.queryInto(-4.0, -4.0, 4.0, 4.0, out);
	bool found101 = false; bool found303 = false; bool found202 = false;
	for (i64 i = 0; i < nNear; i += 1) {
		if (out[i] == 101) { found101 = true; }
		if (out[i] == 303) { found303 = true; }
		if (out[i] == 202) { found202 = true; }
	}
	i64 nHuge = grid.queryInto(f32(-1.0e30), f32(-1.0e30), f32(1.0e30), f32(1.0e30), out);
	grid.clear();
	bool hashOk = nNear == 2 && found101 && found303 && !found202 && nHuge == 3 && grid.entryCount == 0;

	Console.print(quatOk && xformOk);
	Console.print(colOk && hashOk);
}
""")
        self.assertEqual(lines, ["true", "true"])

    def test_camera2d_and_camera3d_projection_and_frustum(self):
        lines = _run_game_prog("""import Library.Core.Error;
import Library.Core.Math;
import Library.Geometry.{Camera2D, Camera3D, Frustum};
import Library.Game.Collider;
import Library.Geometry.Camera3D;
import Library.Geometry.{Bounds, Quaternion, Transform, Vectors};

void main() {
	// 1. Camera2D pan, zoom, rotation, world bounds clamping, screen<->world round-trip, throwing setter validation.
	Camera2D c2 = Camera2D(800.0, 600.0, 2.0);
	c2.worldBounds = Bounds2D(f32x2(0.0, 0.0), f32x2(1000.0, 1000.0));
	c2.position = f32x2(-50.0, 1200.0);
	bool clampOk = Math.absFloat(f64(c2.position.x - 200.0)) < 1e-3 && Math.absFloat(f64(c2.position.y - 850.0)) < 1e-3;
	c2.worldBounds = null;
	c2.position = f32x2(120.0, -45.0);
	c2.rotation = 0.6;
	f32x2 sampleWorld = f32x2(240.0, 80.0);
	f32x2 scr = c2.worldToScreen(sampleWorld);
	f32x2 backWorld = c2.screenToWorld(scr);
	bool c2SetterErrs = true;
	try { c2.zoom = 0.0; c2SetterErrs = false; } catch (InvalidArgumentError e) {}
	try { c2.setViewport(-1.0, 100.0); c2SetterErrs = false; } catch (InvalidArgumentError e) {}
	try { c2.position = f32x2(f32(Math.nan()), 0.0); c2SetterErrs = false; } catch (InvalidArgumentError e) {}
	Camera2D ovCam = Camera2D(800.0, 600.0, 1.0);
	ovCam.position = f32x2(3.0e38, 0.0);
	bool panOvErr = false;
	try { ovCam.pan(f32x2(3.0e38, 0.0)); } catch (InvalidArgumentError e) { panOvErr = true; }
	bool c2Ok = clampOk && c2SetterErrs && panOvErr && isFiniteVec2(ovCam.position)
		&& Math.absFloat(f64(backWorld.x - sampleWorld.x)) < 1e-3
		&& Math.absFloat(f64(backWorld.y - sampleWorld.y)) < 1e-3;

	// 2. Camera3D perspective round-trip, frustum culling, matrix inverse, orthographic, throwing setters.
	Camera3D cam = Camera3D.fromPreset(CameraPreset.PerspectiveStandard, 16.0 / 9.0);
	cam.lookAt(f32x3(0.0, 2.0, 10.0), f32x3(0.0, 0.0, 0.0));
	f32x3 targetPt = f32x3(1.5, -0.5, 0.0);
	f32x3? projOpt = cam.project(targetPt, 1280.0, 720.0);
	bool perspRtOk = false;
	if (projOpt != null) {
		f32x3? unpOpt = cam.unproject(projOpt, 1280.0, 720.0);
		if (unpOpt != null) {
			perspRtOk = Math.absFloat(f64(unpOpt.x - targetPt.x)) < 1e-3
				&& Math.absFloat(f64(unpOpt.y - targetPt.y)) < 1e-3
				&& Math.absFloat(f64(unpOpt.z - targetPt.z)) < 1e-3;
		}
	}
	bool guardOk = cam.project(f32x3(0.0, 2.0, 15.0), 1280.0, 720.0) == null
		&& cam.project(f32x3(f32(Math.nan()), 0.0, 0.0), 1280.0, 720.0) == null;

	Bounds3D inView = Bounds3D(f32x3(-1.0, -1.0, -1.0), f32x3(1.0, 1.0, 1.0));
	Bounds3D behindEye = Bounds3D(f32x3(-1.0, -1.0, 12.0), f32x3(1.0, 1.0, 14.0));
	Bounds3D farRight = Bounds3D(f32x3(100.0, -1.0, -1.0), f32x3(102.0, 1.0, 1.0));
	Bounds3D beyondFar = Bounds3D(f32x3(-1.0, -1.0, -1500.0), f32x3(1.0, 1.0, -1400.0));
	bool frustumOk = cam.frustum.intersects(inView) && !cam.frustum.intersects(behindEye)
		&& !cam.frustum.intersects(farRight) && !cam.frustum.intersects(beyondFar)
		&& cam.frustum.intersectsSphere(Sphere(f32x3(0.0, 0.0, 0.0), 1.0))
		&& !cam.frustum.intersectsSphere(Sphere(f32x3(0.0, 0.0, 20.0), 1.0));

	f32x4x4 idCheck = cam.viewProjectionMatrix * cam.inverseViewProjectionMatrix;
	bool matInvOk = Math.absFloat(f64(idCheck[0].x - 1.0)) < 1e-4 && Math.absFloat(f64(idCheck[3].w - 1.0)) < 1e-4
		&& Math.absFloat(f64(idCheck[0].y)) < 1e-4 && Math.absFloat(f64(idCheck[3].x)) < 1e-4;
	Camera3D farCam = Camera3D.fromPreset(CameraPreset.PerspectiveStandard, 1.0);
	farCam.lookAt(f32x3(0.0, 0.0, 1.0e20), f32x3(0.0, 0.0, 0.0));
	bool projGuardsOk = true;
	try { Camera3D(60.0, f32(1.0e-39), 0.1, 1000.0); projGuardsOk = false; } catch (InvalidArgumentError e) {}
	try { Camera3D(60.0, 1.0, f32(1.0e38), f32(2.0e38)); projGuardsOk = false; } catch (InvalidArgumentError e) {}
	try { Camera3D.orthographic(1.0, f32(1.0e-39), -10.0, 10.0); projGuardsOk = false; } catch (InvalidArgumentError e) {}
	try { farCam.setPerspective(1.0, f32(3.3674578733336707e-37), 0.1, 1000.0); projGuardsOk = false; } catch (InvalidArgumentError e) {}
	try { farCam.aspect = f32(1.0e-39); projGuardsOk = false; } catch (InvalidArgumentError e) {}
	try { farCam.lookAt(f32x3(1.0, 1.0, 1.0), f32x3(1.0, 1.0, 1.0)); projGuardsOk = false; } catch (InvalidArgumentError e) {}

	Camera3D ortho = Camera3D.fromPreset(CameraPreset.Orthographic2D, 1.0);
	ortho.lookAt(f32x3(0.0, 0.0, 10.0), f32x3(0.0, 0.0, 0.0));
	f32x3 oPt = f32x3(3.0, -4.0, 0.0);
	f32x3? oProj = ortho.project(oPt, 800.0, 800.0);
	bool orthoOk = false;
	if (oProj != null) {
		f32x3? oBack = ortho.unproject(oProj, 800.0, 800.0);
		if (oBack != null) {
			orthoOk = Math.absFloat(f64(oBack.x - oPt.x)) < 1e-3 && Math.absFloat(f64(oBack.y - oPt.y)) < 1e-3;
		}
	}

	Console.print(c2Ok && perspRtOk && guardOk);
	Console.print(frustumOk && matInvOk && projGuardsOk && farCam.aspect == f32(1.0) && orthoOk);
}
""")
        self.assertEqual(lines, ["true", "true"])

    def test_scene_ecs_generational_safety_user_masks_and_component_store(self):
        lines = _run_game_prog("""import Library.Core.Error;
import Library.Core.Math;
import Library.Core.MemoryRange;
import Library.Game.ComponentStore;
import Library.Game.Collider;
import Library.Geometry.Camera3D;
import Library.Geometry.{Bounds, Quaternion, Transform, Vectors};
import Library.Core.Collections.Handle;
import Library.Game.Scene;

class Health {
	public i32 hp;
	public i32 maxHp;
	public Health(i32 hp, i32 maxHp) { self.hp = hp; self.maxHp = maxHp; }
}

@realtime bool realtimeStoreProbe(Scene scene, ComponentStore<Health> store, Handle<Entity> liveId, Handle<Entity> deadId) {
	Health? viaIndex = store[liveId];
	Health? viaLive = store.getLive(scene, liveId);
	Health? deadLive = store.getLive(scene, deadId);
	return store.has(liveId) && !store.has(deadId) && viaIndex != null && viaLive != null
		&& viaIndex.hp == 85 && viaLive.hp == 85 && deadLive == null;
}

void main() {
	const u32 LAYER_WORLD = u32(1) << 1;
	const u32 LAYER_HERO = u32(1) << 2;
	const u32 LAYER_FOE = u32(1) << 3;
	const u32 FLAG_DAMAGEABLE = u32(1) << 6;

	Scene scene = Scene();
	Handle<Entity> root = scene.spawn("Root", LAYER_WORLD);
	Handle<Entity> child = scene.spawn("Hero", LAYER_HERO, root);
	Handle<Entity> ephemeral = scene.spawn("Temp", LAYER_FOE);

	// Generational ABA safety + O(1) @realtime ComponentStore<Health> (has, get, [], getLive, clear, ABA slot reuse).
	ComponentStore<Health> healths = ComponentStore<Health>();
	healths.set(scene, child, Health(85, 100));
	healths.set(scene, ephemeral, Health(20, 20));
	i64 oldGen = ephemeral.generation;
	i64 oldSlot = ephemeral.slot;
	bool destroyed = scene.destroy(ephemeral);
	bool deadHiddenByGetLive = healths.getLive(scene, ephemeral) == null;
	i64 pruned = healths.pruneDead(scene);
	Handle<Entity> reused = scene.spawn("Reused", LAYER_FOE);
	bool staleErr = false;
	try { scene.setPosition(ephemeral, f32x3(1.0, 2.0, 3.0)); } catch (StateError e) { staleErr = true; }
	bool staleStoreErr = false;
	try { healths.set(scene, ephemeral, Health(1, 1)); } catch (StateError e) { staleStoreErr = true; }
	bool rtStoreOk = realtimeStoreProbe(scene, healths, child, ephemeral);
	// Verify ABA slot reuse before pruneDead evicts dead occupant cleanly without leaking dense rows.
	Handle<Entity> transient = scene.spawn("Transient", LAYER_FOE);
	healths.set(scene, transient, Health(5, 5));
	scene.destroy(transient);
	Handle<Entity> replacement = scene.spawn("Replacement", LAYER_FOE);
	healths.set(scene, replacement, Health(77, 77));
	Health? repHp = healths[replacement];
	bool abaEvictOk = healths.length == 2 && !healths.has(transient) && repHp != null && repHp.hp == 77;
	healths.clear();
	bool clearOk = healths.isEmpty && !healths.has(child) && healths[replacement] == null;
	bool abaOk = destroyed && deadHiddenByGetLive && pruned == 1 && rtStoreOk && abaEvictOk && clearOk
		&& !scene.isAlive(ephemeral) && scene.isAlive(reused)
		&& reused.slot == oldSlot && reused.generation > oldGen && staleErr && staleStoreErr;

	// Hierarchy transform inheritance, cycle rejection, detached snapshot isolation.
	scene.setPosition(root, f32x3(5.0, 0.0, 0.0));
	scene.setPosition(child, f32x3(0.0, 3.0, 0.0));
	bool cycleErr = false;
	try { scene.setParent(root, child); } catch (StateError e) { cycleErr = true; }
	bool selfCycleErr = false;
	try { scene.setParent(root, root); } catch (StateError e) { selfCycleErr = true; }
	u64 xRevBefore = scene.transformRevision;
	Transform? snap = scene.localTransformSnapshotOf(child);
	if (snap != null) {
		snap.position = f32x3(999.0, 0.0, 0.0);
	}
	f32x3 childWorld = scene.worldPositionOf(child) || f32x3(0.0, 0.0, 0.0);
	bool hierOk = cycleErr && selfCycleErr && snap != null && scene.transformRevision == xRevBefore
		&& Math.absFloat(f64(childWorld.x - 5.0)) < 1e-4 && Math.absFloat(f64(childWorld.y - 3.0)) < 1e-4;

	// Visibility revision & inherited hiding.
	u64 visBefore = scene.visibilityRevision;
	u64 compBefore = scene.componentRevision;
	scene.setVisible(root, false);
	bool visOk = !scene.isEffectiveVisible(child) && scene.visibilityRevision > visBefore && scene.componentRevision == compBefore;
	scene.setVisible(root, true);
	visOk = visOk && scene.isEffectiveVisible(child);

	// User bitmasks, ColliderComponent mask interaction, user component flags, velocity integration.
	scene.setVelocity(child, f32x3(2.0, 0.0, -4.0));
	scene.setBounds(child, Bounds3D(f32x3(-1.0, -1.0, -1.0), f32x3(1.0, 1.0, 1.0)));
	ColliderComponent heroCol = ColliderComponent(ColliderShape.Bounds3D, LAYER_HERO, f32x3(0.5, 0.5, 0.5), 0.5, LAYER_WORLD | LAYER_FOE);
	ColliderComponent foeCol = ColliderComponent(ColliderShape.Bounds3D, LAYER_FOE, f32x3(0.5, 0.5, 0.5), 0.5, LAYER_HERO);
	scene.setCollider(child, heroCol);
	scene.addUserFlags(child, FLAG_DAMAGEABLE);
	scene.integrateVelocities(0.5);
	f32x3 afterVel = scene.worldPositionOf(child) || f32x3(0.0, 0.0, 0.0);
	MemoryRange<i64> outRows = MemoryRange.allocate<i64>(8);
	i64 nVelUser = scene.queryByMaskInto(COMP_VELOCITY | COMP_BOUNDS | FLAG_DAMAGEABLE, outRows);
	i64 nHeroes = scene.queryByLayerMaskInto(LAYER_HERO, outRows);
	i64? childRow = scene.denseIndexOf(child);
	bool boundsOk = false;
	if (childRow != null) {
		Bounds3D? wb = scene.worldBoundsAt(childRow);
		if (wb != null) {
			boundsOk = Math.absFloat(f64(wb.min.x - 5.0)) < 1e-4 && Math.absFloat(f64(wb.max.x - 7.0)) < 1e-4;
		}
	}
	bool simOk = heroCol.canCollideWith(foeCol) && nVelUser == 1 && nHeroes == 1 && boundsOk
		&& scene.layerMaskOf(child) == LAYER_HERO && scene.userFlagsOf(child) == FLAG_DAMAGEABLE
		&& Math.absFloat(f64(afterVel.x - 6.0)) < 1e-4 && Math.absFloat(f64(afterVel.z + 2.0)) < 1e-4;

	Console.print(abaOk && hierOk);
	Console.print(visOk && simOk);
}
""")
        self.assertEqual(lines, ["true", "true"])

    def test_tilemap_chunks_user_masks_frustum_culling_and_sweep(self):
        lines = _run_game_prog("""import Library.Core.Math;
import Library.Core.MemoryRange;
import Library.Geometry.{Camera2D, Camera3D, Frustum};
import Library.Geometry.{Bounds, Quaternion, Transform, Vectors};
import Library.Game.Tilemap;

void main() {
	const u32 CUSTOM_WATER = u32(1) << 8;
	Tilemap map = Tilemap(16.0, 16.0);
	map.setTile(1, 0, 10, TILE_MASK_SOLID);
	map.setTile(2, 0, 10, TILE_MASK_SOLID);
	map.setTile(-1, -1, 11, TILE_MASK_SOLID);
	map.setTile(40, 40, 12, TILE_MASK_SOLID);
	map.setTile(0, 2, 20, TILE_MASK_ONE_WAY);
	map.setTile(3, 3, 50, TILE_MASK_ANIMATED | CUSTOM_WATER);
	// High-bit-only flags (> 16 bits) pack to 0 and must NOT allocate an empty chunk.
	map.setTile(500, 500, 0, u32(0x00010000));

	TileChunk? negCh = map.findChunk(-1, -1);
	bool chunkOk = map.chunkCount == 3 && map.tileIdAt(-1, -1) == 11 && map.hasMaskAt(-1, -1, TILE_MASK_SOLID)
		&& map.hasMaskAt(3, 3, CUSTOM_WATER) && map.hasAllMaskAt(3, 3, TILE_MASK_ANIMATED | CUSTOM_WATER)
		&& negCh != null && negCh.tileIdAt(15, 15) == 11 && negCh.nonEmptyTileCount == 1;

	Vector<u16> frames = [50, 51, 52];
	map.registerAnimation(50, frames, 0.25);
	bool animOk = map.resolvedTileIdAt(3, 3, 0.0) == 50
		&& map.resolvedTileIdAt(3, 3, 0.30) == 51
		&& map.resolvedTileIdAt(3, 3, 0.60) == 52
		&& map.resolvedTileIdAt(3, 3, 0.80) == 50
		&& map.resolvedTileIdAt(3, 3, Math.nan()) == 50;

	Camera2D cam = Camera2D(256.0, 256.0, 1.0);
	cam.position = f32x2(0.0, 0.0);
	MemoryRange<i32> visIdx = MemoryRange.allocate<i32>(16);
	i64 visCount = map.queryVisibleChunksInto(cam, visIdx);
	bool sawFar = false;
	for (i64 i = 0; i < visCount; i += 1) {
		TileChunk? ch = map.chunkAtIndex(i64(visIdx[i]));
		if (ch != null && ch.chunkX == 2 && ch.chunkY == 2) { sawFar = true; }
	}
	bool cullOk = visCount == 2 && !sawFar;

	// Solid wall & floor sweep + opt-in oneWayMask vs default isotropic sweep.
	Bounds2D body = Bounds2D(f32x2(2.0, 2.0), f32x2(12.0, 12.0));
	var (dxHit, hx, hy) = map.sweepAABB(body, f32x2(10.0, 0.0));
	bool wallOk = hx && !hy && Math.absFloat(f64(dxHit.x - 4.0)) < 1e-3;

	Bounds2D aboveFloor = Bounds2D(f32x2(18.0, 20.0), f32x2(28.0, 30.0));
	var (dyFloor, fhx, fhy) = map.sweepAABB(aboveFloor, f32x2(0.0, -10.0));
	bool floorOk = !fhx && fhy && Math.absFloat(f64(dyFloor.y + 4.0)) < 1e-3;

	Bounds2D belowPlatform = Bounds2D(f32x2(2.0, 20.0), f32x2(12.0, 30.0));
	var (upDelta, _, upHitY) = map.sweepAABB(belowPlatform, f32x2(0.0, 25.0), TILE_MASK_SOLID, TILE_MASK_ONE_WAY);
	Bounds2D abovePlatform = Bounds2D(f32x2(2.0, 52.0), f32x2(12.0, 62.0));
	var (downDelta, _, downHitY) = map.sweepAABB(abovePlatform, f32x2(0.0, -10.0), TILE_MASK_SOLID, TILE_MASK_ONE_WAY);
	var (isoDelta, _, isoHitY) = map.sweepAABB(abovePlatform, f32x2(0.0, -10.0)); // oneWayMask = 0 by default!
	bool oneWayOk = !upHitY && Math.absFloat(f64(upDelta.y - 25.0)) < 1e-3
		&& downHitY && Math.absFloat(f64(downDelta.y + 4.0)) < 1e-3
		&& !isoHitY && Math.absFloat(f64(isoDelta.y + 10.0)) < 1e-3;

	bool hugeOverlapOk = map.overlapsMask(Bounds2D(f32x2(-1.0e9, -1.0e9), f32x2(1.0e9, 1.0e9)), TILE_MASK_SOLID)
		&& map.overlapsMask(Bounds2D(f32x2(48.0, 48.0), f32x2(64.0, 64.0)), CUSTOM_WATER);

	Console.print(chunkOk && animOk && cullOk);
	Console.print(wallOk && floorOk && oneWayOk && hugeOverlapOk);
}
""")
        self.assertEqual(lines, ["true", "true"])

    def test_input_map_user_actions_chords_and_buffers(self):
        lines = _run_game_prog("""import Library.Core.Error;
import Library.Core.Math;
import Library.Game.InputMap;
import Library.Hardware.Gamepad;
import Library.Hardware.GamepadTables;

void main() {
	// Arbitrary user-defined u32 action IDs (e.g. for an RTS / racing / fighting / puzzle game).
	const u32 ACT_STEER_X = 100;
	const u32 ACT_THROTTLE_Y = 101;
	const u32 ACT_BOOST = 200;
	const u32 ACT_DRIFT_CHORD = 201;
	const u32 ACT_PAUSE = 999;

	InputMap input = InputMap();
	input.registerAction(ACT_STEER_X, 0.0);
	input.registerAction(ACT_THROTTLE_Y, 0.0);
	input.registerAction(ACT_BOOST, 0.12);
	input.registerAction(ACT_DRIFT_CHORD, 0.05);
	input.registerAction(ACT_PAUSE, 0.0);
	bool badBufErr = false;
	try { input.registerAction(555, -0.1); } catch (InvalidArgumentError e) { badBufErr = true; }
	bool badCapErr = false;
	try { InputMap(524289); } catch (InvalidArgumentError e) { badCapErr = true; }
	badBufErr = badBufErr && badCapErr;

	input.bindGamepadAxis(ACT_STEER_X, GamepadAxis.LeftX, 1.0, 0.15);
	input.bindKeyAxis(ACT_STEER_X, KeyCode.A, KeyCode.D);
	input.bindGamepadAxis(ACT_THROTTLE_Y, GamepadAxis.LeftY, 1.0, 0.15);
	input.bindGamepadButton(ACT_BOOST, GamepadButton.A);
	input.bindKey(ACT_BOOST, KeyCode.Space);
	input.bindGamepadChord(ACT_DRIFT_CHORD, GamepadButton.L1, GamepadButton.X);
	input.bindKeyChord(ACT_PAUSE, KeyCode.LeftControl, KeyCode.P);

	// Frame 1: GamepadState button + stick radial deadzone in @realtime tick.
	GamepadState gp = GamepadState();
	gp.setButton(GamepadButton.A, true);
	gp[GamepadAxis.LeftX] = 0.8;
	gp[GamepadAxis.LeftY] = 0.6;
	input.tick(0.016, gp, 0.15, DeadzoneMode.Radial);
	f32x2 stick = input.axisVector2D(ACT_STEER_X, ACT_THROTTLE_Y);
	bool f1Ok = badBufErr && input.actionCount == 5 && input.hasAction(ACT_BOOST) && !input.hasAction(777)
		&& input.isPressed(ACT_BOOST) && input.justPressed(ACT_BOOST) && !input.justReleased(ACT_BOOST)
		&& input.axisValue(ACT_STEER_X) > 0.5 && stick.x > 0.5 && dot(stick, stick) <= 1.001;

	// Frame 2: hold -> still pressed, not justPressed. Frame 3: release -> justReleased.
	input.tick(0.016, gp, 0.15, DeadzoneMode.Radial);
	bool f2Ok = input.isPressed(ACT_BOOST) && !input.justPressed(ACT_BOOST);
	gp.setButton(GamepadButton.A, false);
	input.tick(0.016, gp, 0.15, DeadzoneMode.Radial);
	bool f3Ok = !input.isPressed(ACT_BOOST) && input.justReleased(ACT_BOOST);

	// Per-action buffer window (0.12s registered on ACT_BOOST).
	input.setKey(KeyCode.Space, true);
	input.tick(0.016, null);
	input.setKey(KeyCode.Space, false);
	input.tick(0.05, null);
	bool invalidWinRej = !input.hasBuffered(ACT_BOOST, -0.5) && !input.consumeBuffered(ACT_BOOST, Math.nan());
	bool consumedFirst = input.hasBuffered(ACT_BOOST) && input.consumeBuffered(ACT_BOOST);
	bool consumedSecond = input.consumeBuffered(ACT_BOOST);

	// Chords (gamepad & keyboard).
	GamepadState chordPad = GamepadState();
	chordPad.setButton(GamepadButton.X, true);
	input.tick(0.016, chordPad);
	bool chordOff = !input.isPressed(ACT_DRIFT_CHORD);
	chordPad.setButton(GamepadButton.L1, true);
	input.tick(0.016, chordPad);
	bool chordOn = input.isPressed(ACT_DRIFT_CHORD);
	input.setKey(KeyCode.LeftControl, true);
	input.setKey(KeyCode.P, true);
	input.pointerPosition = f32x2(12.0, 34.0);
	input.tick(0.016, null);
	bool keyChordOn = input.isPressed(ACT_PAUSE) && input.pointerPosition.x == f32(12.0) && input.pointerPosition.y == f32(34.0);

	Console.print(f1Ok && f2Ok && f3Ok && invalidWinRej);
	Console.print(consumedFirst && !consumedSecond && chordOff && chordOn && keyChordOn);
}
""")
        self.assertEqual(lines, ["true", "true"])

    def test_scene_renderer_gpu_integration_batching_cache_and_e0136(self):
        lines = _run_game_prog("""import Library.Core.Error;
import Library.Core.Math;
import Library.Core.MemoryRange;
import Library.GPU.Backend;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Format;
import Library.GPU.FrameStream;
import Library.GPU.PipelineDesc;
import Library.GPU.Settings;
import Library.GPU.ShaderModule;
import Library.GPU.SoftwareBackend;
import Library.GPU.SoftwareRaster;
import Library.Geometry.{Camera2D, Camera3D, Frustum};
import Library.Game.Collider;
import Library.Geometry.Camera3D;
import Library.Game.InputMap;
import Library.Game.Loop;
import Library.Geometry.{Bounds, Quaternion, Transform, Vectors};
import Library.Core.Collections.Handle;
import Library.Game.Scene;
import Library.Game.SceneRenderer;
import Library.Game.Tilemap;

// Compile-time verification that hot game loop paths satisfy @realtime.
@realtime i64 hotRealtimeFrame(GameLoop loop, Transform tr, Camera3D cam, Scene scene, Tilemap tilemap, Camera2D cam2, MemoryRange<i32> chunkOut, InputMap input, SceneRenderer renderer) {
	i64 steps = loop.tickDelta(1.0 / 60.0);
	tr.refresh();
	scene.integrateVelocities(1.0 / 60.0);
	i64 chunks = tilemap.queryVisibleChunksInto(cam2, chunkOut);
	input.tick(1.0 / 60.0, null);
	i64 vis = renderer.cullVisibleSlots(cam);
	return steps + chunks + vis;
}

void main() {
	SoftwareBackend cpu = SoftwareBackend();
	cpu.registerVertexShader("sceneVert", (SoftwareVertexInput inp, SoftwareVertexOutput out) => { out.position = f32x4(2.0, 2.0, 0.0, 1.0); });
	cpu.registerPixelShader("sceneFrag", (SoftwareFragmentInput inp) => { inp.emit(f32x4(1.0, 1.0, 1.0, 1.0)); });
	GPUDevice dev = GPUDevice.create(cpu, GPULimits());
	bool ok = false;
	try {
		GPUTexture rt = dev.createTexture(64, 64, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC);
		try {
			GPUBuffer vb = dev.createBuffer(256, BUFFER_USAGE_VERTEX);
			try {
				GPUBuffer ib = dev.createBuffer(144, BUFFER_USAGE_INDEX);
				try {
					GPURenderPipeline pipe = dev.createRenderPipeline(RenderPipelineDesc(ShaderModule.fromSoftware("sceneVert", GPUShaderStage.Vertex), ShaderModule.fromSoftware("sceneFrag", GPUShaderStage.Pixel), label = "scene"));
					try {
					Scene scene = Scene();
					Handle<Entity> e1 = scene.spawn("BoxA");
					scene.setPosition(e1, f32x3(-1.0, 0.0, 0.0));
					scene.setBounds(e1, Bounds3D(f32x3(-0.5, -0.5, -0.5), f32x3(0.5, 0.5, 0.5)));
					scene.setRenderable(e1, Renderable(pipe.id, 36, vb.id, ib.id, 36, Handle<GPUBuffer>(), 1));

					Handle<Entity> e2 = scene.spawn("BoxB");
					scene.setPosition(e2, f32x3(1.0, 0.0, 0.0));
					scene.setBounds(e2, Bounds3D(f32x3(-0.5, -0.5, -0.5), f32x3(0.5, 0.5, 0.5)));
					scene.setRenderable(e2, Renderable(pipe.id, 36, vb.id, ib.id, 36, Handle<GPUBuffer>(), 1));

					Handle<Entity> e3 = scene.spawn("BehindCam");
					scene.setPosition(e3, f32x3(0.0, 0.0, 25.0));
					scene.setBounds(e3, Bounds3D(f32x3(-0.5, -0.5, -0.5), f32x3(0.5, 0.5, 0.5)));
					scene.setRenderable(e3, Renderable(pipe.id, 36, vb.id, ib.id, 36, Handle<GPUBuffer>(), 2));

					Camera3D cam = Camera3D.fromPreset(CameraPreset.PerspectiveStandard, 1.0);
					cam.lookAt(f32x3(0.0, 0.0, 8.0), f32x3(0.0, 0.0, 0.0));
					FrameStream stream = FrameStream(60, 3);
					SceneRenderer renderer = SceneRenderer();

					// Frame 1: builds slots, culls 1, merges 2 into 1 batched draw call.
					(FrameTiming, GPUCommandBuffer)? r1 = renderer.renderFrame(scene, cam, dev, rt, stream, 1000000);
					bool f1Ok = false;
					if (r1 != null) {
						var (_, cmd1) = r1;
						f1Ok = renderer.retainedSlotCount == 3
							&& renderer.visibleSlotCount == 2
							&& renderer.culledSlotCount == 1
							&& renderer.batchedDrawCount == 1
							&& cmd1.counts.draws == 1
							&& renderer.slotRebuildCount == 1
							&& renderer.commandRebuildCount == 1
							&& renderer.cacheHitCount == 0
							&& dev.queue.completedFence == 1;
					}

					// Frame 2: unchanged scene & camera -> 100% cache hit, ZERO command rebuild!
					(FrameTiming, GPUCommandBuffer)? r2 = renderer.renderFrame(scene, cam, dev, rt, stream, 17000000);
					bool f2Ok = r2 != null
						&& renderer.cacheHitCount == 1
						&& renderer.commandRebuildCount == 1
						&& renderer.slotRebuildCount == 1
						&& dev.queue.completedFence == 2;

					// Frame 3: hide e2 -> visibility rebuilds WITHOUT slot rebuild.
					scene.setVisible(e2, false);
					(FrameTiming, GPUCommandBuffer)? r3 = renderer.renderFrame(scene, cam, dev, rt, stream, 34000000);
					bool f3Ok = r3 != null
						&& renderer.slotRebuildCount == 1
						&& renderer.visibilityRebuildCount == 2
						&& renderer.commandRebuildCount == 2
						&& renderer.visibleSlotCount == 1
						&& renderer.culledSlotCount == 2;

					// Regressions: `===` instance identity on camera/target/device, Camera3D mode-aware `==`, Frustum struct, no FrameSlot leak.
					scene.setPosition(e1, f32x3(-1.5, 0.0, 0.0));
					renderer.syncSlots(scene);
					i64 hitsBeforeSyncBuild = renderer.cacheHitCount;
					renderer.buildCommandBuffer(scene, cam, dev, rt);
					bool syncInvalidatesOk = renderer.commandRebuildCount == 3 && renderer.cacheHitCount == hitsBeforeSyncBuild;
					Camera3D camAlt = Camera3D.fromPreset(CameraPreset.PerspectiveStandard, 1.0);
					camAlt.lookAt(f32x3(0.0, 0.0, 8.0), f32x3(0.0, 0.0, 0.0));
					renderer.buildCommandBuffer(scene, camAlt, dev, rt);
					MemoryRange<Frustum> frBuf = MemoryRange.allocate<Frustum>(1);
					frBuf[0] = cam.frustum;
					Camera3D camOrthoA = Camera3D.orthographic(5.0, 1.0, -10.0, 10.0);
					Camera3D camOrthoB = Camera3D(90.0, 1.0, 0.1, 100.0);
					camOrthoB.setOrthographic(5.0, 1.0, -10.0, 10.0);
					Frustum fr = cam.frustum;
					f32 nanF = f32(Math.nan());
					Frustum nanFr = Frustum(fr.left, f32x4(nanF, nanF, nanF, nanF), fr.bottom, fr.top, fr.near, fr.far);
					Sphere sph0 = Sphere(f32x3(0.0, 0.0, 0.0), 1.0);
					bool frustumOk = fr.intersects(Bounds3D(f32x3(-1.0, -1.0, -1.0), f32x3(1.0, 1.0, 1.0)))
						&& fr.contains(f32x3(0.0, 0.0, 0.0)) && !fr.contains(f32x3(0.0, 0.0, 100.0))
						&& !nanFr.intersectsSphere(sph0) && !nanFr.contains(f32x3(0.0, 0.0, 0.0))
						&& sph0.packed.w == f32(1.0);
					bool fmt3dOk = f"{Bounds2D(f32x2(0.0, 0.0), f32x2(2.0, 4.0))}".startsWith("Bounds2D(")
						&& f"{Circle(f32x2(1.0, 2.0), 3.0)}".startsWith("Circle(")
						&& f"{Bounds3D(f32x3(0.0, 0.0, 0.0), f32x3(1.0, 2.0, 3.0))}".startsWith("Bounds3D(")
						&& f"{sph0}".startsWith("Sphere(")
						&& f"{Ray3D(f32x3(0.0, 0.0, 0.0), f32x3(0.0, 0.0, -1.0))}".startsWith("Ray3D(")
						&& f"{fr}".startsWith("Frustum(");
					Camera2D c2Bounds = Camera2D();
					c2Bounds.worldBounds = Bounds2D(f32x2(-10.0, -10.0), f32x2(10.0, 10.0));
					c2Bounds.worldBounds = null;
					bool cam2ResetOk = c2Bounds == Camera2D();
					Scene maskScene = Scene();
					Handle<Entity> maskEnt = maskScene.spawn("maskTest");
					i64? maskRowOpt = maskScene.denseIndexOf(maskEnt);
					i64 maskRow = maskRowOpt != null ? maskRowOpt : -1;
					bool maskEmptyOk = maskRow == 0 && maskScene.renderableAt(maskRow) == null && maskScene.colliderAt(maskRow) == null;
					maskScene.setRenderable(maskEnt, Renderable(pipe.id, 12));
					maskScene.setCollider(maskEnt, ColliderComponent(ColliderShape.Sphere, 1, f32x3(0.5, 0.5, 0.5), 2.5));
					Renderable? mr = maskScene.renderableAt(maskRow);
					ColliderComponent? mc = maskScene.colliderAt(maskRow);
					bool maskSetOk = mr != null && mr.pipelineId == pipe.id && mc != null && mc.radius == f32(2.5);
					maskScene.setRenderable(maskEnt, null);
					maskScene.setCollider(maskEnt, null);
					bool maskClearOk = maskScene.renderableAt(maskRow) == null && maskScene.colliderAt(maskRow) == null && maskScene.destroy(maskEnt);
					bool camSwitchOk = cam == camAlt && frBuf[0] == camAlt.frustum && camOrthoA == camOrthoB
						&& frustumOk && fmt3dOk && cam2ResetOk && maskEmptyOk && maskSetOk && maskClearOk
						&& renderer.commandRebuildCount == 4;
					GPUTexture rt2 = dev.createTexture(32, 32, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET);
					bool targetSwitchOk = false;
					bool closedTargetErr = false;
					try {
						renderer.buildCommandBuffer(scene, camAlt, dev, rt2);
						targetSwitchOk = renderer.commandRebuildCount == 5;
						Vector<GPUTexture> rt2Alias = [rt2];
						rt2Alias[0].close();
						try { renderer.renderFrame(scene, camAlt, dev, rt2, stream, 50000000); } catch (StateError e) { closedTargetErr = true; }
					} finally { rt2.close(); }

					bool crossDevOk = false;
					GPUDevice devA = GPUDevice.createSoftware();
					try {
						GPUDevice devB = GPUDevice.createSoftware();
						try {
							GPUTexture rtA = devA.createTexture(64, 64, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET);
							try {
								GPUTexture rtB = devB.createTexture(64, 64, GPUFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET);
								try {
									renderer.buildCommandBuffer(scene, camAlt, devA, rtA);
									i64 rebBeforeDevB = renderer.commandRebuildCount;
									i64 hitsBeforeDevB = renderer.cacheHitCount;
									bool wrongDevErr = false;
									try { renderer.buildCommandBuffer(scene, camAlt, devA, rtB); } catch (StateError e) { wrongDevErr = true; }
									renderer.buildCommandBuffer(scene, camAlt, devB, rtB);
									crossDevOk = wrongDevErr && renderer.commandRebuildCount == rebBeforeDevB + 1 && renderer.cacheHitCount == hitsBeforeDevB;
								} finally { rtB.close(); }
							} finally { rtA.close(); }
						} finally { devB.close(); }
					} finally { devA.close(); }

					bool nanClearErr = false;
					try { renderer.renderFrame(scene, camAlt, dev, rt, stream, 66000000, GPULoadOp.Clear, f32x4(f32(Math.nan()))); } catch (InvalidArgumentError e) { nanClearErr = true; }
					// Verify all 3 FrameSlots remain acquirable (no leak on error).
					FrameSlot? s0 = stream.acquireNextFrame(dev.queue.completedFence, 70000000);
					FrameSlot? s1 = stream.acquireNextFrame(dev.queue.completedFence, 70000001);
					FrameSlot? s2 = stream.acquireNextFrame(dev.queue.completedFence, 70000002);
					bool noSlotLeakOk = closedTargetErr && nanClearErr && s0 != null && s1 != null && s2 != null;

					FixedTimestepClock clk = FixedTimestepClock(60.0);
					FixedTimestepClock clkCopy = clk;
					clkCopy.advance(1.0 / 30.0);
					GameLoop rtLoop = GameLoop(60.0, 60);
					rtLoop.paused = true;
					i64 pausedSteps = rtLoop.tickDelta(1.0 / 30.0);
					rtLoop.paused = false;
					rtLoop.fixedHz = 60.0;
					rtLoop.resetClock();
					MemoryRange<Handle<Entity>> eidBuf = MemoryRange.allocate<Handle<Entity>>(1);
					eidBuf[0] = e1;
					MemoryRange<Renderable> renBuf = MemoryRange.allocate<Renderable>(1);
					renBuf[0] = Renderable(pipe.id, 36, vb.id, ib.id, 36, Handle<GPUBuffer>(), 1);
					Map<Handle<Entity>, i64> eidMap = Map<Handle<Entity>, i64>();
					eidMap[e1] = 77;
					bool valStructOk = clk.totalSteps == 0 && clkCopy.totalSteps == 2 && pausedSteps == 0 && eidBuf[0] == e1 && eidMap[e1] == 77 && f"{e1}" == f"{e1.table}:{e1.slot}:{e1.generation}" && f"{Quaternion.identity()}".startsWith("Quaternion(") && renBuf[0] == Renderable(pipe.id, 36, vb.id, ib.id, 36, Handle<GPUBuffer>(), 1);
					Transform tr = Transform();
					Tilemap tm = Tilemap();
					Camera2D c2 = Camera2D();
					MemoryRange<i32> chOut = MemoryRange.allocate<i32>(4);
					InputMap inp = InputMap();
					i64 rtSum = hotRealtimeFrame(rtLoop, tr, cam, scene, tm, c2, chOut, inp, renderer);
					valStructOk = valStructOk && rtLoop.totalSteps == 1;
					renderer.invalidate();
					bool invOk = renderer.retainedSlotCount == 0 && renderer.visibleSlotCount == 0 && renderer.culledSlotCount == 0
						&& renderer.batchedDrawCount == 0 && renderer.cullVisibleSlots(cam) == 0;

					ok = f1Ok && f2Ok && f3Ok && syncInvalidatesOk && camSwitchOk && targetSwitchOk && crossDevOk && noSlotLeakOk && invOk && valStructOk && rtSum >= 2;
					} finally { pipe.close(); }
				} finally { ib.close(); }
			} finally { vb.close(); }
		} finally { rt.close(); }
	} finally { dev.close(); }
	Console.print(ok);
}
""")
        self.assertEqual(lines, ["true"])

        bad_cases = (
            (
                "Scene.spawn in @realtime",
                "import Library.Game.Scene;\n@realtime void bad(Scene s) { s.spawn(\"x\"); }\nvoid main() {}\n",
            ),
            (
                "Tilemap.setTile in @realtime",
                "import Library.Game.Tilemap;\n@realtime void bad(Tilemap m) { m.setTile(1, 2, 3); }\nvoid main() {}\n",
            ),
            (
                "SceneRenderer.buildCommandBuffer in @realtime",
                "import Library.GPU.Device;\nimport Library.Geometry.{Camera2D, Camera3D, Frustum};\nimport Library.Game.Scene;\n"
                "import Library.Game.SceneRenderer;\n"
                "@realtime void bad(SceneRenderer r, Scene s, Camera3D c, GPUDevice d, GPUTexture t) {\n"
                "\tr.buildCommandBuffer(s, c, d, t);\n}\nvoid main() {}\n",
            ),
        )
        for label, src in bad_cases:
            with self.subTest(e0136=label):
                td, res = _build_game_prog(src)
                try:
                    self.assertTrue(any("E0136" in d for d in res.diagnostics), f"{label}: {res.diagnostics}")
                finally:
                    td.cleanup()

    def test_game_cross_target_windows_web_and_apple_check_only(self):
        """Library.Game compiles with 0 diagnostics on every target whose system headers this computer has. Only a Mac has Apple's."""
        import shutil
        with tempfile.TemporaryDirectory(prefix="btrc-game-xtarget-") as raw:
            td = Path(raw)
            game_copy = td / "GameCopy"
            shutil.copytree(ROOT / "stdlib" / "Game", game_copy)
            for tgt in (("macos", "ios", "ipados") if sys.platform == "darwin" else ()) + ("linux", "android", "windows", "web"):
                with self.subTest(target=tgt), cross_target_sdkroot(tgt, td):
                    res = build(game_copy, td / f"store_{tgt}", target=tgt, jobs=2, check_only=True)
                    self.assertEqual(res.diagnostics, [], f"Library.Game check_only failed on target={tgt}: {res.diagnostics}")
            self.assertFalse((ROOT / "stdlib" / "Game" / "build").exists())


if __name__ == "__main__":
    unittest.main()
