"""End-to-end tests for declarative `Library.Game` (Step 18 Wave 1B).

Covers declarative `GameTables` + `E0146` completeness, `FixedTimestepClock` & `GameLoop`,
SIMD `Quaternion` / `Transform` / 2D & 3D collision primitives / `SpatialHash2D`,
`Camera2D` & `Camera3D` projection + frustum culling, `Scene` generational SoA ECS,
chunked `Tilemap`, `InputMap` over `Library.Hardware.Gamepad`, `AudioBusMixer` over
`Library.Audio.DSP.SignalGraph`, `SceneRenderer` over `Library.GPU`, and `@realtime`/`@dsp`
effect enforcement (`E0136`).

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_limits.py tests/test_stdlib_game.py
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402

GAME_STDLIB = ROOT / "stdlib" / "Game"


def _build_game_prog(code: str, extra_deps: tuple[str, ...] = ()):
    td = tempfile.TemporaryDirectory(prefix="btrc-game-std-")
    root = Path(td.name)
    pkg = root / "GameTestApp"
    pkg.mkdir()
    deps = (
        "Library.Core",
        "Library.System",
        "Library.GPU",
        "Library.Audio",
        "Library.Hardware",
        "Library.Game",
        *extra_deps,
    )
    dep_lines = "\n".join(f"dependency {d};" for d in deps)
    (pkg / "package.btrd").write_text(f"package GameTestApp;\n{dep_lines}\n")
    (pkg / "Main.btrc").write_text(code)
    return td, build(pkg, root / "store", jobs=2)


def _run_game_prog(code: str, extra_deps: tuple[str, ...] = ()) -> list[str]:
    td, res = _build_game_prog(code, extra_deps)
    try:
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = subprocess.run([res.executable], capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            raise AssertionError(f"exit={proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        return proc.stdout.splitlines()
    finally:
        td.cleanup()


class TestStdlibGame(unittest.TestCase):
    def test_game_tables_and_e0146_completeness(self):
        lines = _run_game_prog("""import Library.Game.GameTables;

void main() {
	bool layersOk = collisionLayerCount() == 8
		&& collisionLayerBit(CollisionLayer.Default) == u32(1)
		&& collisionLayerBit(CollisionLayer.Player) == u32(4)
		&& collisionLayerDefaultMask(CollisionLayer.Ui) == u32(0x80)
		&& collisionLayerName(CollisionLayer.Hazard) == "Hazard"
		&& collisionLayerFromBit(2) == CollisionLayer.Player
		&& collisionLayerFromBit(99) == null;

	bool shapesOk = colliderShapeCount() == 6
		&& colliderShapeDimensions(ColliderShape.Aabb2D) == 2
		&& colliderShapeDimensions(ColliderShape.Sphere) == 3
		&& colliderShapeIsConvex(ColliderShape.Capsule3D)
		&& !colliderShapeIsConvex(ColliderShape.TileGrid)
		&& colliderShapeName(ColliderShape.Aabb3D) == "AABB 3D";

	bool actionsOk = inputActionCount() == 13
		&& inputActionIsAxis(InputAction.MoveX)
		&& !inputActionIsAxis(InputAction.Jump)
		&& inputActionDefaultBufferSec(InputAction.Jump) == 0.12
		&& inputActionFromIndex(inputActionIndex(InputAction.MenuConfirm)) == InputAction.MenuConfirm
		&& inputActionFromIndex(99) == null
		&& inputActionName(InputAction.PrimaryAction) == "Primary Action";

	bool presetsOk = cameraPresetCount() == 5
		&& !cameraPresetIsOrtho(CameraPreset.PerspectiveStandard)
		&& cameraPresetFovDegrees(CameraPreset.PerspectiveWide) == f32(90.0)
		&& cameraPresetIsOrtho(CameraPreset.Orthographic2D)
		&& cameraPresetOrthoSize(CameraPreset.OrthographicIsometric) == f32(12.0)
		&& cameraPresetName(CameraPreset.PerspectiveTelephoto) == "Perspective Telephoto";

	bool tilesOk = tileFlagCount() == 8
		&& tileFlagBit(TileFlag.Solid) == u32(1)
		&& tileFlagBit(TileFlag.Animated) == u32(16)
		&& tileFlagBlocksMovement(TileFlag.Solid)
		&& tileFlagBlocksMovement(TileFlag.OneWay)
		&& !tileFlagBlocksMovement(TileFlag.Water)
		&& tileFlagName(TileFlag.Trigger) == "Trigger";

	bool busesOk = audioBusCount() == 5
		&& audioBusParent(AudioBusId.Master) == null
		&& audioBusParent(AudioBusId.Music) == AudioBusId.Master
		&& audioBusParent(AudioBusId.Voice) == AudioBusId.Master
		&& audioBusDefaultGainDb(AudioBusId.Music) == f32(-3.0)
		&& audioBusDefaultGainDb(AudioBusId.Ui) == f32(-2.0)
		&& audioBusDuckPriority(AudioBusId.Voice) > audioBusDuckPriority(AudioBusId.Music)
		&& audioBusFromIndex(audioBusIndex(AudioBusId.Sfx)) == AudioBusId.Sfx
		&& audioBusFromIndex(99) == null
		&& audioBusName(AudioBusId.Ui) == "UI";

	Console.print(layersOk && shapesOk && actionsOk);
	Console.print(presetsOk && tilesOk && busesOk);
}
""")
        self.assertEqual(lines, ["true", "true"])

        with tempfile.TemporaryDirectory(prefix="btrc-game-e0146-") as raw:
            td = Path(raw)
            pkg = td / "BadGameTables"
            (pkg / "tables").mkdir(parents=True)
            shutil.copy2(GAME_STDLIB / "tables" / "game_tables.btrd", pkg / "tables" / "game_tables.btrd")
            shutil.copy2(GAME_STDLIB / "tables" / "game_tables_emit.btrd", pkg / "tables" / "game_tables_emit.btrd")
            (pkg / "package.btrd").write_text("package BadGameTables;\ndependency Library.Core;\n")
            (pkg / "btrc.toml").write_text(
                '[[generate]]\nmodule = "BadGameTables.GameTables"\n'
                'schema = ["tables/game_tables.btrd"]\ntemplate = "tables/game_tables_emit.btrd"\n'
            )
            txt = (pkg / "tables" / "game_tables.btrd").read_text()
            broken = "\n".join(
                ln for ln in txt.splitlines() if not ('@row("audio_bus_route"' in ln and "row Voice;" in ln)
            ) + "\n"
            (pkg / "tables" / "game_tables.btrd").write_text(broken)
            (pkg / "Main.btrc").write_text("import BadGameTables.GameTables;\nvoid main() {}\n")
            res = build(pkg, td / "store", jobs=2)
            self.assertTrue(any("E0146" in d and "audio_bus_route" in d for d in res.diagnostics), res.diagnostics)

    def test_game_loop_fixed_timestep_clamping_and_frame_stream(self):
        lines = _run_game_prog("""import Library.Core.Math;
import Library.GPU.FrameStream;
import Library.Game.Loop;

void main() {
	bool argErrs = true;
	try { FixedTimestepClock(0.0); argErrs = false; } catch (InvalidArgumentError e) {}
	try { FixedTimestepClock(Math.nan()); argErrs = false; } catch (InvalidArgumentError e) {}
	try { FixedTimestepClock(60.0, -0.1); argErrs = false; } catch (InvalidArgumentError e) {}
	try { FixedTimestepClock(60.0, 0.25, 0); argErrs = false; } catch (InvalidArgumentError e) {}

	// Determinism & interpolation alpha at 60 Hz (step = 1/60 s).
	FixedTimestepClock clk = FixedTimestepClock(60.0, 0.1, 4);
	i64 s1 = clk.advance(1.0 / 120.0); // half step
	bool halfOk = s1 == 0 && Math.absFloat(clk.alpha - 0.5) < 1e-6 && clk.totalSteps == 0 && clk.totalFrames == 1;
	i64 s2 = clk.advance(1.0 / 60.0); // 1.5 steps -> executes 1, alpha = 0.5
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

	// Spiral-of-death clamping (huge 5.0s spike clamped to maxDeltaSec=0.1 and maxSteps=4).
	i64 sSpike = clk.advance(5.0);
	bool clampOk = sSpike == 4 && clk.clampedFrames == 1 && clk.alpha >= 0.0 && clk.alpha <= 1.0 && clk.totalSteps == 5;

	// Pause/resume.
	clk.setPaused(true);
	i64 sPaused = clk.advance(0.05);
	clk.setPaused(false);
	bool pauseOk = sPaused == 0 && clk.totalSteps == 5;

	// GameLoop integrated with live FrameStream pacing & runtime refresh switch.
	GameLoop loop = GameLoop(120.0, 60, 3, 0.25, 8);
	loop.start();
	var (slot0, steps0) = loop.beginFrame(0, 1000000000);
	bool loopOk = false;
	if (slot0 != null && steps0 == 0 && loop.isRunning && loop.displayRefreshHz == 60) {
		FrameTiming t0 = loop.endFrame(slot0, 1, 1004000000);
		// Advance by 16.666667 ms (~2 fixed steps at 120 Hz).
		var (slot1, steps1) = loop.beginFrame(1, 1016666667);
		if (slot1 != null) {
			FrameTiming t1 = loop.endFrame(slot1, 2, 1020000000);
			// Backwards timestamp must be rejected cleanly.
			i64 backSteps = loop.tickAtNanos(1000000000);
			loop.setDisplayRefreshHz(120);
			loopOk = !t0.overBudget && !t1.overBudget && steps1 == 2 && backSteps == 0
				&& loop.clock.rejectedDeltas == 1 && loop.displayRefreshHz == 120
				&& loop.targetFrameBudgetNs == 8333333 && loop.frameStream.presentedCount == 2;
		}
	}

	Console.print(argErrs && halfOk && stepOk && rejectOk);
	Console.print(clampOk && pauseOk && loopOk);
}
""")
        self.assertEqual(lines, ["true", "true"])

    def test_math3d_quaternions_transforms_collisions_and_spatial_hash(self):
        lines = _run_game_prog("""import Library.Core.Math;
import Library.Core.MemoryRange;
import Library.Game.Math3D;

void main() {
	// 1. Quaternions: axis-angle, Euler, multiplication, conjugate, slerp, toMat4, NaN/zero-axis guards.
	f32 halfPi = f32(Math.pi() * 0.5);
	Quaternion qy = Quaternion.fromAxisAngle(f32x3(0.0, 1.0, 0.0), halfPi);
	f32x3 rotX = qy.rotateVec3(f32x3(1.0, 0.0, 0.0));
	f32x4x4 mRot = qy.toMat4();
	f32x4 rotMat = mRot * f32x4(1.0, 0.0, 0.0, 1.0);
	Quaternion qyEuler = Quaternion.fromEuler(0.0, halfPi, 0.0);
	f32x3 rotEuler = qyEuler.rotateVec3(f32x3(1.0, 0.0, 0.0));
	Quaternion qBack = (qy * qy.conjugate());
	f32x3 backV = qBack.rotateVec3(f32x3(3.0, -2.0, 5.0));
	Quaternion qMid = Quaternion.slerp(Quaternion.identity(), qy, 0.5);
	f32x3 midV = qMid.rotateVec3(f32x3(1.0, 0.0, 0.0));
	f32 s45 = f32(Math.sqrt2() * 0.5);
	Quaternion qZeroAxis = Quaternion.fromAxisAngle(f32x3(0.0, 0.0, 0.0), 1.2);
	Quaternion qNan = Quaternion(f32(Math.nan()), 0.0, 0.0, 1.0);
	bool quatOk = Math.absFloat(f64(rotX.x)) < 1e-5 && Math.absFloat(f64(rotX.z + 1.0)) < 1e-5
		&& Math.absFloat(f64(rotMat.x - rotX.x)) < 1e-5 && Math.absFloat(f64(rotMat.z - rotX.z)) < 1e-5
		&& Math.absFloat(f64(rotEuler.z + 1.0)) < 1e-5
		&& Math.absFloat(f64(backV.x - 3.0)) < 1e-4 && Math.absFloat(f64(backV.y + 2.0)) < 1e-4 && Math.absFloat(f64(backV.z - 5.0)) < 1e-4
		&& Math.absFloat(f64(midV.x - s45)) < 1e-4 && Math.absFloat(f64(midV.z + s45)) < 1e-4
		&& qZeroAxis == Quaternion.identity() && qNan == Quaternion.identity();

	// 2. Transform hierarchy, dirty-cache zero-recompute, ancestor isDirty, depth cap, cycle rejection.
	Transform parent = Transform();
	parent.setPosition(f32x3(10.0, 0.0, 0.0));
	parent.setRotation(qy);
	parent.setScale(f32x3(2.0, 2.0, 2.0));
	Transform child = Transform(parent);
	child.setPosition(f32x3(1.0, 0.0, 0.0)); // rotated +90Y -> (0,0,-1), scaled *2 -> (0,0,-2), + (10,0,0) = (10,0,-2)
	f32x3 wp = child.worldPosition();
	u64 revAfterFirst = child.revision;
	f32x4x4 wm2 = child.worldMatrix();
	bool cleanCacheOk = child.revision == revAfterFirst && !child.isDirty && wm2[3].x == wp.x;
	f32x3 ptWorld = child.transformPoint(f32x3(0.5, 1.0, 0.0));
	f32x3 ptBack = child.inverseTransformPoint(ptWorld);
	parent.setPosition(f32x3(12.0, 0.0, 0.0));
	bool ancestorDirtyOk = child.isDirty;
	parent.setPosition(f32x3(10.0, 0.0, 0.0));
	bool cycleRejected = false;
	try { parent.setParent(child); } catch (StateError e) { cycleRejected = true; }
	Transform deep = Transform();
	for (i64 d = 0; d < 256; d += 1) { deep = Transform(deep); }
	bool depthRejected = false;
	try { Transform(deep); } catch (StateError e) { depthRejected = true; }
	bool xformOk = cleanCacheOk && ancestorDirtyOk && cycleRejected && depthRejected
		&& Math.absFloat(f64(wp.x - 10.0)) < 1e-4 && Math.absFloat(f64(wp.z + 2.0)) < 1e-4
		&& Math.absFloat(f64(ptBack.x - 0.5)) < 1e-4 && Math.absFloat(f64(ptBack.y - 1.0)) < 1e-4 && Math.absFloat(f64(ptBack.z)) < 1e-4;

	// 3. Collision primitives & Ray3D (including parallel rays, inside-origin, NaN rejections).
	Aabb2D b2a = Aabb2D(f32x2(0.0, 0.0), f32x2(4.0, 4.0));
	Aabb2D b2b = Aabb2D(f32x2(3.0, 3.0), f32x2(6.0, 6.0));
	Circle c2 = Circle(f32x2(5.0, 2.0), 1.5);
	Aabb3D b3 = Aabb3D(f32x3(-1.0, -1.0, -1.0), f32x3(1.0, 1.0, 1.0));
	Sphere s3 = Sphere(f32x3(0.0, 0.0, 0.0), 2.0);
	Ray3D rHit = Ray3D(f32x3(0.0, 0.0, 5.0), f32x3(0.0, 0.0, -1.0));
	f32? boxHit = rHit.intersectAabb(b3);
	f32? sphHit = rHit.intersectSphere(s3);
	Ray3D rParMiss = Ray3D(f32x3(5.0, 0.0, 0.0), f32x3(0.0, 1.0, 0.0));
	Ray3D rParHit = Ray3D(f32x3(0.0, -5.0, 0.0), f32x3(0.0, 1.0, 0.0));
	Ray3D rInside = Ray3D(f32x3(0.0, 0.0, 0.0), f32x3(1.0, 0.0, 0.0));
	f32? parHitT = rParHit.intersectAabb(b3);
	f32? insideBoxT = rInside.intersectAabb(b3);
	f32? insideSphT = rInside.intersectSphere(s3);
	bool primErrs = true;
	try { Ray3D(f32x3(0.0, 0.0, 0.0), f32x3(0.0, 0.0, 0.0)); primErrs = false; } catch (InvalidArgumentError e) {}
	try { Aabb3D(f32x3(f32(Math.nan()), 0.0, 0.0), f32x3(1.0, 1.0, 1.0)); primErrs = false; } catch (InvalidArgumentError e) {}
	try { Sphere(f32x3(0.0, 0.0, 0.0), -1.0); primErrs = false; } catch (InvalidArgumentError e) {}
	Ray3D rHuge = Ray3D(f32x3(1.0e20, 1.0e20, 1.0e20), f32x3(0.0, 0.0, -1.0));
	f32? planeHugeHit = Ray3D(f32x3(0.0, 0.0, 1.0e20), f32x3(0.0, 0.0, -1.0)).intersectPlane(f32x3(0.0, 0.0, 1.0e20), 0.0);
	f32? planeOvHit = Ray3D(f32x3(0.0, 0.0, 3.0e38), f32x3(0.0, 0.0, -1.0)).intersectPlane(f32x3(0.0, 0.0, 1.0), 3.0e38);
	bool colOk = primErrs && b2a.intersects(b2b) && b2a.intersectsCircle(c2) && b3.intersectsSphere(s3)
		&& boxHit != null && Math.absFloat(f64(boxHit - 4.0)) < 1e-4
		&& sphHit != null && Math.absFloat(f64(sphHit - 3.0)) < 1e-4
		&& rParMiss.intersectAabb(b3) == null
		&& rHuge.intersectSphere(s3) == null
		&& planeHugeHit != null && Math.absFloat(f64(planeHugeHit) - 1.0e20) < 1.0e14
		&& planeOvHit == null
		&& parHitT != null && Math.absFloat(f64(parHitT - 4.0)) < 1e-4
		&& insideBoxT == f32(0.0)
		&& insideSphT == f32(0.0);

	// 4. SpatialHash2D broad phase, extreme query coordinates, subnormal cellSize, bucket cap validation.
	SpatialHash2D grid = SpatialHash2D(10.0, 64, 64, 512);
	grid.insert(101, Aabb2D(f32x2(-15.0, -5.0), f32x2(15.0, 5.0))); // spans 4 cells
	grid.insert(202, Aabb2D(f32x2(100.0, 100.0), f32x2(110.0, 110.0)));
	grid.insert(303, Aabb2D(f32x2(-2.0, -2.0), f32x2(2.0, 2.0)));
	MemoryRange<i64> out = MemoryRange.allocate<i64>(16);
	i64 nNear = grid.queryInto(-4.0, -4.0, 4.0, 4.0, out);
	bool found101 = false;
	bool found303 = false;
	bool found202 = false;
	for (i64 i = 0; i < nNear; i += 1) {
		if (out[i] == 101) { found101 = true; }
		if (out[i] == 303) { found303 = true; }
		if (out[i] == 202) { found202 = true; }
	}
	i64 nHuge = grid.queryInto(f32(-1.0e30), f32(-1.0e30), f32(1.0e30), f32(1.0e30), out);
	grid.clear();
	SpatialHash2D subGrid = SpatialHash2D(f32(1.0e-39), 16, 16, 64);
	bool subIns = subGrid.tryInsert(7, 0.0, 0.0, 0.0, 0.0);
	i64 nSub = subGrid.queryInto(0.0, 0.0, 0.0, 0.0, out);
	bool capErr = false;
	try { SpatialHash2D(10.0, 2000000000, 16, 64); } catch (InvalidArgumentError e) { capErr = true; }
	bool hashOk = nNear == 2 && found101 && found303 && !found202 && nHuge == 3
		&& grid.entryCount == 0 && subIns && nSub == 1 && out[0] == 7 && capErr;

	Console.print(quatOk && xformOk);
	Console.print(colOk && hashOk);
}
""")
        self.assertEqual(lines, ["true", "true"])

    def test_camera2d_and_camera3d_projection_and_frustum(self):
        lines = _run_game_prog("""import Library.Core.Math;
import Library.Game.Camera;
import Library.Game.GameTables;
import Library.Game.Math3D;

void main() {
	// 1. Camera2D pan, zoom, rotation, world bounds clamping, screen<->world round-trip.
	Camera2D c2 = Camera2D(800.0, 600.0, 2.0);
	c2.setWorldBounds(f32x2(0.0, 0.0), f32x2(1000.0, 1000.0));
	c2.setPosition(f32x2(-50.0, 1200.0)); // clamped to [200..800, 150..850]
	bool clampOk = Math.absFloat(f64(c2.position.x - 200.0)) < 1e-3 && Math.absFloat(f64(c2.position.y - 850.0)) < 1e-3;
	c2.clearWorldBounds();
	c2.setPosition(f32x2(120.0, -45.0));
	c2.setRotation(0.6);
	f32x2 sampleWorld = f32x2(240.0, 80.0);
	f32x2 scr = c2.worldToScreen(sampleWorld);
	f32x2 backWorld = c2.screenToWorld(scr);
	Camera2D ovCam = Camera2D(800.0, 600.0, 1.0);
	ovCam.setPosition(f32x2(3.0e38, 0.0));
	ovCam.pan(f32x2(3.0e38, 0.0));
	bool c2Ok = clampOk && isFiniteVec2(ovCam.position)
		&& Math.absFloat(f64(backWorld.x - sampleWorld.x)) < 1e-3
		&& Math.absFloat(f64(backWorld.y - sampleWorld.y)) < 1e-3;

	// 2. Camera3D perspective round-trip, behind/near guard, frustum culling, pinhole lens.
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

	// Frustum culling: origin inside, behind eye outside, far right outside, beyond far plane outside.
	Aabb3D inView = Aabb3D(f32x3(-1.0, -1.0, -1.0), f32x3(1.0, 1.0, 1.0));
	Aabb3D behindEye = Aabb3D(f32x3(-1.0, -1.0, 12.0), f32x3(1.0, 1.0, 14.0));
	Aabb3D farRight = Aabb3D(f32x3(100.0, -1.0, -1.0), f32x3(102.0, 1.0, 1.0));
	Aabb3D beyondFar = Aabb3D(f32x3(-1.0, -1.0, -1500.0), f32x3(1.0, 1.0, -1400.0));
	bool frustumOk = cam.aabbVisible(inView) && !cam.aabbVisible(behindEye)
		&& !cam.aabbVisible(farRight) && !cam.aabbVisible(beyondFar)
		&& cam.sphereVisible(Sphere(f32x3(0.0, 0.0, 0.0), 1.0))
		&& !cam.sphereVisible(Sphere(f32x3(0.0, 0.0, 20.0), 1.0));

	// Pinhole lens packing + matrix identity (VP * invVP == I) + orthographic round-trip.
	f32x4x4 idCheck = cam.viewProjectionMatrix * cam.inverseViewProjectionMatrix;
	bool matInvOk = Math.absFloat(f64(idCheck[0].x - 1.0)) < 1e-4 && Math.absFloat(f64(idCheck[3].w - 1.0)) < 1e-4
		&& Math.absFloat(f64(idCheck[0].y)) < 1e-4 && Math.absFloat(f64(idCheck[3].x)) < 1e-4
		&& Math.absFloat(f64(c2.viewProjectionMatrix[3].w - 1.0)) < 1e-4;
	f32x3? lensOpt = cam.lens(0.0);
	Camera3D farCam = Camera3D.fromPreset(CameraPreset.PerspectiveStandard, 1.0);
	farCam.lookAt(f32x3(0.0, 0.0, 1.0e20), f32x3(0.0, 0.0, 0.0));
	bool projGuardsOk = true;
	try { Camera3D(60.0, f32(1.0e-39), 0.1, 1000.0); projGuardsOk = false; } catch (InvalidArgumentError e) {}
	try { Camera3D(60.0, 1.0, f32(1.0e38), f32(2.0e38)); projGuardsOk = false; } catch (InvalidArgumentError e) {}
	try { Camera3D.orthographic(1.0, f32(1.0e-39), -10.0, 10.0); projGuardsOk = false; } catch (InvalidArgumentError e) {}
	try { Camera3D(1.0, f32(3.3674578733336707e-37), 0.1, 1000.0); projGuardsOk = false; } catch (InvalidArgumentError e) {}
	farCam.setPerspective(1.0, f32(3.3674578733336707e-37), 0.1, 1000.0);
	farCam.setAspect(f32(1.0e-39));
	bool lensOk = matInvOk && projGuardsOk && farCam.aspect == f32(1.0) && lensOpt != null && Math.absFloat(f64(lensOpt.z - 0.1)) < 1e-4
		&& cam.lens(10.0) == null && cam.lens(15.0) == null
		&& isFiniteVec4(farCam.viewProjectionMatrix[0]);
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
	Console.print(frustumOk && lensOk && orthoOk);
}
""")
        self.assertEqual(lines, ["true", "true"])

    def test_scene_ecs_generational_safety_hierarchy_and_revisions(self):
        lines = _run_game_prog("""import Library.Core.Math;
import Library.Core.MemoryRange;
import Library.Game.GameTables;
import Library.Game.Math3D;
import Library.Game.Scene;

void main() {
	Scene scene = Scene();
	EntityId root = scene.spawn("Root", CollisionLayer.World);
	EntityId child = scene.spawn("Hero", CollisionLayer.Player, root);
	EntityId ephemeral = scene.spawn("Temp", CollisionLayer.Enemy);

	// Generational ABA safety: destroy ephemeral, spawn replacement reusing slot -> old handle stays stale!
	u32 oldGen = ephemeral.generation;
	i64 oldSlot = ephemeral.slot;
	bool destroyed = scene.destroy(ephemeral);
	EntityId reused = scene.spawn("Reused", CollisionLayer.Enemy);
	bool staleErr = false;
	try { scene.setPosition(ephemeral, f32x3(1.0, 2.0, 3.0)); } catch (StateError e) { staleErr = true; }
	bool abaOk = destroyed && !scene.isAlive(ephemeral) && scene.isAlive(reused)
		&& reused.slot == oldSlot && reused.generation > oldGen && staleErr;

	// Hierarchy transform inheritance, detached snapshot encapsulation, cycle & depth detection.
	scene.setPosition(root, f32x3(5.0, 0.0, 0.0));
	scene.setPosition(child, f32x3(0.0, 3.0, 0.0));
	bool cycleErr = false;
	try { scene.setParent(root, child); } catch (StateError e) { cycleErr = true; }
	bool selfCycleErr = false;
	try { scene.setParent(root, root); } catch (StateError e) { selfCycleErr = true; }
	u64 xRevBefore = scene.transformRevision;
	Transform? snap = scene.localTransformSnapshotOf(child);
	snap?.setPosition(f32x3(999.0, 0.0, 0.0));
	f32x3 childWorld = scene.worldPositionOf(child) || f32x3(0.0, 0.0, 0.0);
	bool snapIsolated = snap != null && scene.transformRevision == xRevBefore && Math.absFloat(f64(childWorld.x - 5.0)) < 1e-4;
	Scene deepScene = Scene();
	EntityId cur = deepScene.spawn("D0");
	EntityId depth255 = cur;
	for (i64 d = 1; d <= 256; d += 1) {
		if (d == 256) { depth255 = cur; }
		cur = deepScene.spawn("Dn", CollisionLayer.Default, cur);
	}
	bool maxDepthVisOk = deepScene.isEffectiveVisible(cur);
	bool spawnDepthErr = false;
	try { deepScene.spawn("TooDeep", CollisionLayer.Default, cur); } catch (StateError e) { spawnDepthErr = true; }
	EntityId subRoot = deepScene.spawn("SubRoot");
	EntityId subChild = deepScene.spawn("SubChild", CollisionLayer.Default, subRoot);
	bool reparentDepthErr = false;
	try { deepScene.setParent(subRoot, depth255); } catch (StateError e) { reparentDepthErr = true; }
	bool hierOk = cycleErr && selfCycleErr && snapIsolated && maxDepthVisOk && spawnDepthErr && reparentDepthErr && deepScene.isAlive(subChild)
		&& Math.absFloat(f64(childWorld.y - 3.0)) < 1e-4;

	// Visibility revision & inherited hiding.
	u64 visBefore = scene.visibilityRevision;
	u64 compBefore = scene.componentRevision;
	scene.setVisible(root, false);
	bool visOk = !scene.isEffectiveVisible(child) && scene.visibilityRevision > visBefore
		&& scene.componentRevision == compBefore;
	scene.setVisible(root, true);
	visOk = visOk && scene.isEffectiveVisible(child);

	// SoA components, queries, bounds, and @realtime velocity integration.
	scene.setVelocity(child, f32x3(2.0, 0.0, -4.0));
	scene.setBounds(child, Aabb3D(f32x3(-1.0, -1.0, -1.0), f32x3(1.0, 1.0, 1.0)));
	scene.setCollider(child, ColliderComponent(ColliderShape.Aabb3D, CollisionLayer.Player));
	scene.integrateVelocities(0.5); // child local pos becomes (1.0, 3.0, -2.0), world (6.0, 3.0, -2.0)
	f32x3 afterVel = scene.worldPositionOf(child) || f32x3(0.0, 0.0, 0.0);
	MemoryRange<i64> outRows = MemoryRange.allocate<i64>(8);
	i64 nVel = scene.queryByMaskInto(COMP_VELOCITY | COMP_BOUNDS, outRows);
	i64 nPlayers = scene.queryByLayerInto(CollisionLayer.Player, outRows);
	i64? childRow = scene.denseIndexOf(child);
	bool boundsOk = false;
	if (childRow != null) {
		(f32x3, f32x3)? wb = scene.worldBoundsAt(childRow);
		if (wb != null) {
			var (bMin, bMax) = wb;
			boundsOk = Math.absFloat(f64(bMin.x - 5.0)) < 1e-4 && Math.absFloat(f64(bMax.x - 7.0)) < 1e-4;
		}
	}
	bool simOk = nVel == 1 && nPlayers == 1 && boundsOk
		&& Math.absFloat(f64(afterVel.x - 6.0)) < 1e-4 && Math.absFloat(f64(afterVel.z + 2.0)) < 1e-4;

	Console.print(abaOk && hierOk);
	Console.print(visOk && simOk);
}
""")
        self.assertEqual(lines, ["true", "true"])

    def test_tilemap_chunks_animations_frustum_culling_and_sweep(self):
        lines = _run_game_prog("""import Library.Core.Math;
import Library.Core.MemoryRange;
import Library.Game.Camera;
import Library.Game.GameTables;
import Library.Game.Math3D;
import Library.Game.Tilemap;

void main() {
	Tilemap map = Tilemap(16.0, 16.0);
	// Positive and negative coordinates spanning distinct chunks.
	map.setTile(1, 0, 10, tileFlagBit(TileFlag.Solid));
	map.setTile(2, 0, 10, tileFlagBit(TileFlag.Solid));
	map.setTile(-1, -1, 11, tileFlagBit(TileFlag.Solid)); // chunk (-1, -1), local (15, 15)
	map.setTile(40, 40, 12, tileFlagBit(TileFlag.Solid)); // chunk (2, 2), far away
	map.setTile(0, 2, 20, tileFlagBit(TileFlag.OneWay));  // one-way platform at y in [32, 48]
	map.setTile(3, 3, 50, tileFlagBit(TileFlag.Animated) | tileFlagBit(TileFlag.Water));

	TileChunk? negCh = map.findChunk(-1, -1);
	bool chunkOk = map.chunkCount == 3 && map.tileIdAt(-1, -1) == 11 && map.isSolidAt(-1, -1)
		&& negCh != null && negCh.tileIdAt(15, 15) == 11 && negCh.nonEmptyTileCount == 1;

	// Animated tile frame resolver.
	Vector<u16> frames = [50, 51, 52];
	map.registerAnimation(50, frames, 0.25);
	bool animOk = map.resolvedTileIdAt(3, 3, 0.0) == 50
		&& map.resolvedTileIdAt(3, 3, 0.30) == 51
		&& map.resolvedTileIdAt(3, 3, 0.60) == 52
		&& map.resolvedTileIdAt(3, 3, 0.80) == 50
		&& map.resolvedTileIdAt(3, 3, Math.nan()) == 50;

	// Zero-alloc camera frustum chunk culling: viewport near origin sees chunks (0,0) & (-1,-1), NOT (2,2).
	Camera2D cam = Camera2D(256.0, 256.0, 1.0);
	cam.setPosition(f32x2(0.0, 0.0));
	MemoryRange<i32> visIdx = MemoryRange.allocate<i32>(16);
	i64 visCount = map.queryVisibleChunksInto(cam, visIdx);
	bool sawFar = false;
	for (i64 i = 0; i < visCount; i += 1) {
		TileChunk? ch = map.chunkAtIndex(i64(visIdx[i]));
		if (ch != null && ch.chunkX == 2 && ch.chunkY == 2) {
			sawFar = true;
		}
	}
	bool cullOk = visCount == 2 && !sawFar;

	// Solid wall horizontal sweep + floor vertical sweep + OneWay pass-up / block-down.
	Aabb2D body = Aabb2D(f32x2(2.0, 2.0), f32x2(12.0, 12.0)); // tile (0,0), solid wall at x=16
	var (dxHit, hx, hy) = map.sweepAabb(body, f32x2(10.0, 0.0));
	bool wallOk = hx && !hy && Math.absFloat(f64(dxHit.x - 4.0)) < 1e-3;

	// Falling onto solid tile (1, 0) whose top is y=16.
	Aabb2D aboveFloor = Aabb2D(f32x2(18.0, 20.0), f32x2(28.0, 30.0));
	var (dyFloor, fhx, fhy) = map.sweepAabb(aboveFloor, f32x2(0.0, -10.0));
	bool floorOk = !fhx && fhy && Math.absFloat(f64(dyFloor.y + 4.0)) < 1e-3;

	// OneWay platform at tile (0, 2) => y in [32, 48]: jumping up passes through; falling stops at y=48.
	Aabb2D belowPlatform = Aabb2D(f32x2(2.0, 20.0), f32x2(12.0, 30.0));
	var (upDelta, _, upHitY) = map.sweepAabb(belowPlatform, f32x2(0.0, 25.0));
	Aabb2D abovePlatform = Aabb2D(f32x2(2.0, 52.0), f32x2(12.0, 62.0));
	var (downDelta, _, downHitY) = map.sweepAabb(abovePlatform, f32x2(0.0, -10.0));
	bool oneWayOk = !upHitY && Math.absFloat(f64(upDelta.y - 25.0)) < 1e-3
		&& downHitY && Math.absFloat(f64(downDelta.y + 4.0)) < 1e-3;

	// Thin AABB wall sweep (scaled skin prevents tunneling), huge overlapsSolid fallback, chunk rehash dedup.
	Aabb2D thinBody = Aabb2D(f32x2(15.0, 2.0), f32x2(15.0001, 2.0001));
	var (thinDx, thinHx, _) = map.sweepAabb(thinBody, f32x2(5.0, 0.0));
	bool thinOk = thinHx && Math.absFloat(f64(thinDx.x - 0.9999)) < 1e-3;
	bool hugeOverlapOk = map.overlapsSolid(Aabb2D(f32x2(-1.0e9, -1.0e9), f32x2(1.0e9, 1.0e9)));
	Tilemap bigMap = Tilemap(16.0, 16.0, 16);
	for (i32 ci = 0; ci < 45; ci += 1) { bigMap.setTile(ci * 16, 0, u16(ci + 1), tileFlagBit(TileFlag.Solid)); }
	bool rehashOk = bigMap.chunkCount == 45 && bigMap.tileIdAt(0, 0) == 1 && bigMap.tileIdAt(44 * 16, 0) == 45;
	bool bucketCapErr = false;
	try { Tilemap(16.0, 16.0, 2000000000); } catch (InvalidArgumentError e) { bucketCapErr = true; }

	Console.print(chunkOk && animOk && cullOk && rehashOk && bucketCapErr);
	Console.print(wallOk && floorOk && oneWayOk && thinOk && hugeOverlapOk);
}
""")
        self.assertEqual(lines, ["true", "true"])

    def test_input_map_gamepad_integration_chords_buffers_and_coyote(self):
        lines = _run_game_prog("""import Library.Core.Math;
import Library.Game.GameTables;
import Library.Game.InputMap;
import Library.Hardware.Gamepad;
import Library.Hardware.GamepadTables;

void main() {
	GamepadManager mgr = GamepadManager();
	i32 padId = mgr.connectVirtual("Xbox Controller", 0x045E, 0x0B12, GamepadBackend.Evdev);

	InputMap input = InputMap.withDefaults();
	input.bind(InputAction.SecondaryAction, InputBinding.GamepadChord(GamepadButton.L1, GamepadButton.X));
	input.bind(InputAction.Pause, InputBinding.KeyChord(KeyCode.LeftControl, KeyCode.P));

	// Frame 1: inject via GamepadManager backend code (Evdev BTN_SOUTH = 0x130 -> A -> Jump) + LeftX stick.
	bool mapped = mgr.injectBackendButton(padId, 0x130, true, 1000);
	mgr.injectAxis(padId, GamepadAxis.LeftX, 0.8, 1000);
	input.tickFromManager(0.016, mgr, padId, 0.15);
	bool f1Ok = mapped && input.isPressed(InputAction.Jump) && input.justPressed(InputAction.Jump)
		&& !input.justReleased(InputAction.Jump) && input.axisValue(InputAction.MoveX) > 0.5
		&& input.moveVector.x > 0.5;

	// Frame 2: hold Jump -> still pressed, not justPressed. Release on frame 3 -> justReleased.
	input.tickFromManager(0.016, mgr, padId, 0.15);
	bool f2Ok = input.isPressed(InputAction.Jump) && !input.justPressed(InputAction.Jump);
	mgr.injectButton(padId, GamepadButton.A, false, 3000);
	input.tickFromManager(0.016, mgr, padId, 0.15);
	bool f3Ok = !input.isPressed(InputAction.Jump) && input.justReleased(InputAction.Jump);

	// Jump buffer & coyote time: press Jump mid-air, wait 0.05s (< 0.12s window), consume once!
	input.setGrounded(true, 0.12);
	input.setGrounded(false, 0.12); // starts 0.12s coyote grace window
	input.setKey(KeyCode.Space, true);
	input.tick(0.016, null); // rising edge buffers Jump
	input.setKey(KeyCode.Space, false);
	input.tick(0.05, null);  // 0.05s elapsed, still inside 0.12s buffer and coyote window
	bool consumedFirst = input.consumeCoyoteJump();
	bool consumedSecond = input.consumeCoyoteJump(); // must fail: already consumed!
	// Let coyote time expire completely.
	input.setGrounded(true, 0.05);
	input.setGrounded(false, 0.05);
	input.tick(0.08, null);
	bool coyoteExpired = !input.canCoyoteJump;

	// Chords: X alone does NOT trigger L1+X chord, L1+X does; Ctrl+P triggers Pause.
	GamepadState chordPad = GamepadState();
	chordPad.setButton(GamepadButton.X, true);
	input.tick(0.016, chordPad);
	bool chordOff = !input.isPressed(InputAction.SecondaryAction);
	chordPad.setButton(GamepadButton.L1, true);
	input.tick(0.016, chordPad);
	bool chordOn = input.isPressed(InputAction.SecondaryAction);
	input.setKey(KeyCode.LeftControl, true);
	input.setKey(KeyCode.P, true);
	input.tick(0.016, null);
	bool keyChordOn = input.isPressed(InputAction.Pause);

	// Regression: single deadzone with withDefaults + tickFromManager, 0.0 coyote reset, negative/NaN buffer rejection.
	mgr.injectAxis(padId, GamepadAxis.LeftX, 0.20, 4000);
	input.tickFromManager(0.016, mgr, padId, 0.15);
	bool singleDzOk = input.axisValue(InputAction.MoveX) > 0.01;
	input.setGrounded(true, 0.12);
	input.setGrounded(false, 0.12);
	input.setGrounded(true, 0.0);
	input.setGrounded(false, 0.0);
	bool zeroCoyoteOk = !input.canCoyoteJump;
	input.setKey(KeyCode.Space, true);
	input.tick(0.016, null);
	input.setKey(KeyCode.Space, false);
	bool invalidWinRejected = !input.hasBuffered(InputAction.Jump, -0.5)
		&& !input.consumeBuffered(InputAction.Jump, Math.nan())
		&& input.hasBuffered(InputAction.Jump);

	Console.print(f1Ok && f2Ok && f3Ok && singleDzOk);
	Console.print(consumedFirst && !consumedSecond && coyoteExpired && chordOff && chordOn && keyChordOn && zeroCoyoteOk && invalidWinRejected);
}
""")
        self.assertEqual(lines, ["true", "true"])

    def test_audio_bus_mixer_signal_graph_ducking_and_spatial(self):
        lines = _run_game_prog("""import Library.Audio.DSP.Effects;
import Library.Audio.DspCatalog;
import Library.Core.Math;
import Library.Core.MemoryRange;
import Library.Game.AudioBus;
import Library.Game.GameTables;

void main() {
	AudioBusMixer mixer = AudioBusMixer(48000.0, 64, 120.0);
	u64 d0 = mixer.graphDigest();
	mixer.setBusGainDb(AudioBusId.Music, 0.0);
	mixer.setBusGainDb(AudioBusId.Sfx, 0.0);
	mixer.setBusGainDb(AudioBusId.Voice, 0.0);
	mixer.addDuckingRule(AudioBusId.Voice, AudioBusId.Music, -12.0, 0.05, 1.0, 20.0);

	MemoryRange<f32> ones = MemoryRange.allocate<f32>(64);
	ones.fill(0.5);
	MemoryRange<f32> outL = MemoryRange.allocate<f32>(64);
	MemoryRange<f32> outR = MemoryRange.allocate<f32>(64);

	// 1. Music alone at 0 dB produces ~0.5 on both channels and advances transport by 64 samples.
	mixer.mixVoiceStereo(AudioBusId.Music, ones, ones, 64, 1.0, 1.0);
	mixer.processBlock(outL, outR, 64);
	bool baseOk = d0 != u64(0) && Math.absFloat(f64(outL[0] - 0.5)) < 1e-4 && mixer.transport.samplePosition == 64;

	// 2. Mute & solo routing.
	mixer.setBusMuted(AudioBusId.Music, true);
	mixer.mixVoiceStereo(AudioBusId.Music, ones, ones, 64, 1.0, 1.0);
	mixer.processBlock(outL, outR, 64);
	bool muteOk = outL[0] == f32(0.0);
	mixer.setBusMuted(AudioBusId.Music, false);

	mixer.setBusSolo(AudioBusId.Sfx, true);
	mixer.mixVoiceStereo(AudioBusId.Music, ones, ones, 64, 1.0, 1.0);
	mixer.mixVoiceStereo(AudioBusId.Sfx, ones, ones, 64, 0.4, 0.4);
	mixer.processBlock(outL, outR, 64);
	bool soloOk = Math.absFloat(f64(outL[0] - 0.2)) < 1e-4;
	mixer.setBusSolo(AudioBusId.Sfx, false);

	// 3. Sidechain ducking: Voice active -> Music duck multiplier drops below 0.5; silence -> recovers.
	for (i64 b = 0; b < 8; b += 1) {
		mixer.mixVoiceStereo(AudioBusId.Voice, ones, ones, 64, 1.0, 1.0);
		mixer.mixVoiceStereo(AudioBusId.Music, ones, ones, 64, 1.0, 1.0);
		mixer.processBlock(outL, outR, 64);
	}
	f32 duckedMult = mixer.busDuckMultiplier(AudioBusId.Music);
	for (i64 b = 0; b < 30; b += 1) {
		mixer.processBlock(outL, outR, 64);
	}
	f32 recoveredMult = mixer.busDuckMultiplier(AudioBusId.Music);
	bool duckOk = duckedMult < 0.4 && recoveredMult > 0.7;

	// 4. Spatial attenuation, NaN/Inf guards, multi-rule ducking, solo-silenced trigger, staging tail, stateful StereoDelay.
	var (rL, rR) = spatialStereoGains3D(f32x3(0.0, 0.0, 0.0), f32x3(1.0, 0.0, 0.0), f32x3(4.0, 0.0, 0.0), 1.0, 20.0, 1.0);
	var (hrL, hrR) = spatialStereoGains3D(f32x3(0.0, 0.0, 0.0), f32x3(1.0e20, 0.0, 0.0), f32x3(4.0, 0.0, 0.0), 1.0, 20.0, 1.0);
	var (lL, lR) = spatialStereoGains2D(f32x2(0.0, 0.0), f32x2(-4.0, 0.0), 1.0, 20.0, 1.0);
	f32 farAtt = distanceAttenuation(100.0, 1.0, 50.0, 1.0, AttenuationModel.Linear);
	f32 hugeAtt = distanceAttenuation(1.0e38, 1.0e38, 1.0e38, 1.0, AttenuationModel.Linear);
	// Inf * 0.0 guard on muted bus.
	MemoryRange<f32> infBuf = MemoryRange.allocate<f32>(64);
	infBuf.fill(f32(Math.inf()));
	mixer.setBusMuted(AudioBusId.Ui, true);
	mixer.mixVoiceStereo(AudioBusId.Ui, infBuf, infBuf, 64, 1.0, 1.0);
	mixer.processBlock(outL, outR, 64);
	bool infSafeOk = Math.isFinite(f64(hugeAtt)) && Math.isFinite(f64(outL[0])) && outL[0] == f32(0.0);
	mixer.setBusMuted(AudioBusId.Ui, false);
	// Multi-rule ducking: Voice active + Sfx silent both targeting Music -> Music stays ducked!
	mixer.addDuckingRule(AudioBusId.Sfx, AudioBusId.Music, -12.0, 0.05, 1.0, 20.0);
	for (i64 b = 0; b < 8; b += 1) {
		mixer.mixVoiceStereo(AudioBusId.Voice, ones, ones, 64, 1.0, 1.0);
		mixer.processBlock(outL, outR, 64);
	}
	bool multiRuleOk = mixer.busDuckMultiplier(AudioBusId.Music) < 0.4;
	// Solo on Sfx silences Voice -> Voice must NOT keep Music ducked.
	mixer.setBusSolo(AudioBusId.Sfx, true);
	for (i64 b = 0; b < 40; b += 1) {
		mixer.mixVoiceStereo(AudioBusId.Voice, ones, ones, 64, 1.0, 1.0);
		mixer.processBlock(outL, outR, 64);
	}
	bool soloTriggerOk = mixer.busDuckMultiplier(AudioBusId.Music) > 0.7;
	mixer.setBusSolo(AudioBusId.Sfx, false);
	// Staging tail bleed: mix 64 frames, process 16, then process 64 silent -> tail [16..63] must be 0.
	mixer.mixVoiceStereo(AudioBusId.Sfx, ones, ones, 64, 1.0, 1.0);
	mixer.processBlock(outL, outR, 16);
	mixer.processBlock(outL, outR, 64);
	bool noTailBleedOk = outL[32] == f32(0.0) && outR[32] == f32(0.0);
	// Stateful DSP preservation across blocks: StereoDelay (2.0ms = 96 samples at 48kHz) echoes in block 2!
	EffectProcessor delay = EffectProcessor(EffectKind.StereoDelay, 48000.0);
	delay[SLOT_StereoDelay_time_l_ms] = 2.0;
	delay[SLOT_StereoDelay_time_r_ms] = 2.0;
	delay[SLOT_StereoDelay_feedback] = 0.4;
	delay[SLOT_StereoDelay_mix] = 1.0;
	mixer.addBusEffect(AudioBusId.Sfx, delay);
	MemoryRange<f32> imp = MemoryRange.allocate<f32>(64);
	imp.fill(0.0);
	imp[0] = 1.0;
	mixer.mixVoiceStereo(AudioBusId.Sfx, imp, imp, 64, 1.0, 1.0);
	mixer.processBlock(outL, outR, 64); // samples 0..63
	mixer.processBlock(outL, outR, 64); // samples 64..127 -> echo at sample 96 (index 32)!
	f32 echoPeak = 0.0;
	for (i64 i = 0; i < 64; i += 1) {
		f32 a = Math.abs(outL[i]);
		if (a > echoPeak) { echoPeak = a; }
	}
	bool delayTailOk = echoPeak > 0.25 && mixer.graphDigest() != d0;
	// Master bus DSP effect must process child bus (Sfx) audio!
	AudioBusMixer masterFxMix = AudioBusMixer(48000.0, 64, 120.0);
	masterFxMix.setBusGainDb(AudioBusId.Sfx, 0.0);
	EffectProcessor mGain = EffectProcessor(EffectKind.Gain, 48000.0);
	mGain[SLOT_Gain_gain_db] = -6.0206;
	masterFxMix.addBusEffect(AudioBusId.Master, mGain);
	masterFxMix.mixVoiceStereo(AudioBusId.Sfx, ones, ones, 64, 1.0, 1.0);
	masterFxMix.processBlock(outL, outR, 64);
	bool masterFxOk = Math.absFloat(f64(outL[0] - 0.25)) < 1e-3;
	bool spatialOk = rR > rL && rR > 0.0 && hrR > hrL && lL > lR && lL > 0.0 && farAtt == f32(0.0)
		&& infSafeOk && multiRuleOk && soloTriggerOk && noTailBleedOk && delayTailOk && masterFxOk;

	Console.print(baseOk && muteOk && soloOk);
	Console.print(duckOk && spatialOk);
}
""")
        self.assertEqual(lines, ["true", "true"])

    def test_scene_renderer_gpu_integration_batching_cache_and_e0136(self):
        lines = _run_game_prog("""import Library.Core.Math;
import Library.Core.MemoryRange;
import Library.GPU.CommandEncoder;
import Library.GPU.Device;
import Library.GPU.Formats;
import Library.GPU.FrameStream;
import Library.GPU.PipelineState;
import Library.Game.AudioBus;
import Library.Game.Camera;
import Library.Game.GameTables;
import Library.Game.InputMap;
import Library.Game.Loop;
import Library.Game.Math3D;
import Library.Game.Scene;
import Library.Game.SceneRenderer;
import Library.Game.Tilemap;

// Compile-time verification that hot game loop & DSP paths satisfy @realtime and @dsp.
@realtime i64 hotRealtimeFrame(FixedTimestepClock clk, Transform tr, Camera3D cam, Scene scene, Tilemap tilemap, Camera2D cam2, MemoryRange<i32> chunkOut, InputMap input, SceneRenderer renderer) {
	i64 steps = clk.advance(1.0 / 60.0);
	tr.refresh();
	scene.integrateVelocities(1.0 / 60.0);
	i64 chunks = tilemap.queryVisibleChunksInto(cam2, chunkOut);
	input.tick(1.0 / 60.0, null);
	i64 vis = renderer.cullVisibleSlots(cam);
	return steps + chunks + vis;
}

@dsp void hotAudioCallback(AudioBusMixer mixer, MemoryRange<f32> outL, MemoryRange<f32> outR) {
	mixer.processBlock(outL, outR, 32);
}

void main() {
	GpuDevice dev = GpuDevice.createSoftware();
	bool ok = false;
	try {
		GpuTexture rt = dev.createTexture(64, 64, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET | TEXTURE_USAGE_COPY_SRC);
		try {
			GpuBuffer vb = dev.createBuffer(256, BUFFER_USAGE_VERTEX);
			try {
				GpuBuffer ib = dev.createBuffer(128, BUFFER_USAGE_INDEX);
				try {
					GpuRenderPipeline pipe = dev.createRenderPipeline(GpuPipelineDesc("scene", GpuFormat.RGBA8Unorm));
					Scene scene = Scene();
					// Two visible entities sharing the same pipeline & buffers -> merged into 1 instanced draw!
					EntityId e1 = scene.spawn("BoxA");
					scene.setPosition(e1, f32x3(-1.0, 0.0, 0.0));
					scene.setBounds(e1, Aabb3D(f32x3(-0.5, -0.5, -0.5), f32x3(0.5, 0.5, 0.5)));
					scene.setRenderable(e1, Renderable(pipe.id, 36, vb.id, ib.id, 36, 0, 1));

					EntityId e2 = scene.spawn("BoxB");
					scene.setPosition(e2, f32x3(1.0, 0.0, 0.0));
					scene.setBounds(e2, Aabb3D(f32x3(-0.5, -0.5, -0.5), f32x3(0.5, 0.5, 0.5)));
					scene.setRenderable(e2, Renderable(pipe.id, 36, vb.id, ib.id, 36, 0, 1));

					// Third entity behind camera -> frustum culled!
					EntityId e3 = scene.spawn("BehindCam");
					scene.setPosition(e3, f32x3(0.0, 0.0, 25.0));
					scene.setBounds(e3, Aabb3D(f32x3(-0.5, -0.5, -0.5), f32x3(0.5, 0.5, 0.5)));
					scene.setRenderable(e3, Renderable(pipe.id, 36, vb.id, ib.id, 36, 0, 2));

					Camera3D cam = Camera3D.fromPreset(CameraPreset.PerspectiveStandard, 1.0);
					cam.lookAt(f32x3(0.0, 0.0, 8.0), f32x3(0.0, 0.0, 0.0));
					FrameStream stream = FrameStream(60, 3);
					SceneRenderer renderer = SceneRenderer();

					// Frame 1: builds slots, culls 1, merges 2 into 1 batched draw call, submits to software GPU.
					(FrameTiming, GpuCommandBuffer)? r1 = renderer.renderFrame(scene, cam, dev, rt, stream, 1000000);
					bool f1Ok = false;
					if (r1 != null) {
						var (_, cmd1) = r1;
						f1Ok = renderer.retainedSlotCount == 3
							&& renderer.visibleSlotCount == 2
							&& renderer.culledSlotCount == 1
							&& renderer.batchedDrawCount == 1
							&& cmd1.drawCount == 1
							&& renderer.slotRebuildCount == 1
							&& renderer.commandRebuildCount == 1
							&& renderer.cacheHitCount == 0
							&& dev.executedDrawCalls == 1;
					}

					// Frame 2: unchanged scene & camera -> 100% cache hit, ZERO command rebuild!
					(FrameTiming, GpuCommandBuffer)? r2 = renderer.renderFrame(scene, cam, dev, rt, stream, 17000000);
					bool f2Ok = r2 != null
						&& renderer.cacheHitCount == 1
						&& renderer.commandRebuildCount == 1
						&& renderer.slotRebuildCount == 1
						&& dev.executedDrawCalls == 2;

					// Frame 3: hide e2 -> visibility rebuilds WITHOUT slot rebuild, still 1 draw (1 visible)!
					scene.setVisible(e2, false);
					(FrameTiming, GpuCommandBuffer)? r3 = renderer.renderFrame(scene, cam, dev, rt, stream, 34000000);
					bool f3Ok = r3 != null
						&& renderer.slotRebuildCount == 1
						&& renderer.visibilityRebuildCount == 2
						&& renderer.commandRebuildCount == 2
						&& renderer.visibleSlotCount == 1
						&& renderer.culledSlotCount == 2;

					// Regressions: syncSlots invalidates cache, camera/target/device identity, cross-device ownsTexture, no FrameSlot leak.
					scene.setPosition(e1, f32x3(-1.5, 0.0, 0.0));
					renderer.syncSlots(scene);
					i64 hitsBeforeSyncBuild = renderer.cacheHitCount;
					renderer.buildCommandBuffer(scene, cam, dev, rt);
					bool syncInvalidatesOk = renderer.commandRebuildCount == 3 && renderer.cacheHitCount == hitsBeforeSyncBuild;
					Camera3D camAlt = Camera3D.fromPreset(CameraPreset.PerspectiveStandard, 1.0);
					camAlt.lookAt(f32x3(0.0, 0.0, 8.0), f32x3(0.0, 0.0, 0.0));
					renderer.buildCommandBuffer(scene, camAlt, dev, rt);
					bool camSwitchOk = renderer.commandRebuildCount == 4;
					GpuTexture rt2 = dev.createTexture(32, 32, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET);
					bool targetSwitchOk = false;
					bool closedTargetErr = false;
					try {
						renderer.buildCommandBuffer(scene, camAlt, dev, rt2);
						targetSwitchOk = renderer.commandRebuildCount == 5;
						Vector<GpuTexture> rt2Alias = [rt2];
						rt2Alias[0].close();
						try { renderer.renderFrame(scene, camAlt, dev, rt2, stream, 50000000); } catch (StateError e) { closedTargetErr = true; }
					} finally { rt2.close(); }
					// Two fresh GpuDevices whose first textures both have id == 1: cross-device rejected & device switch misses cache.
					bool crossDevOk = false;
					GpuDevice devA = GpuDevice.createSoftware();
					try {
						GpuDevice devB = GpuDevice.createSoftware();
						try {
							GpuTexture rtA = devA.createTexture(64, 64, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET);
							try {
								GpuTexture rtB = devB.createTexture(64, 64, GpuFormat.RGBA8Unorm, TEXTURE_USAGE_RENDER_TARGET);
								try {
									renderer.buildCommandBuffer(scene, camAlt, devA, rtA);
									i64 rebBeforeDevB = renderer.commandRebuildCount;
									i64 hitsBeforeDevB = renderer.cacheHitCount;
									bool wrongDevErr = false;
									try { renderer.buildCommandBuffer(scene, camAlt, devA, rtB); } catch (StateError e) { wrongDevErr = true; }
									renderer.buildCommandBuffer(scene, camAlt, devB, rtB);
									crossDevOk = rtA.id == 1 && rtB.id == 1 && wrongDevErr
										&& renderer.commandRebuildCount == rebBeforeDevB + 1 && renderer.cacheHitCount == hitsBeforeDevB;
								} finally { rtB.close(); }
							} finally { rtA.close(); }
						} finally { devB.close(); }
					} finally { devA.close(); }
					bool nanClearErr = false;
					try { renderer.renderFrame(scene, camAlt, dev, rt, stream, 66000000, GpuLoadOp.Clear, f32(Math.nan())); } catch (InvalidArgumentError e) { nanClearErr = true; }
					bool noSlotLeakOk = closedTargetErr && nanClearErr && stream.inFlightCount(dev.queue.completedFence) == 0;

					// Run hot @realtime & @dsp callbacks while slots are populated, then verify invalidate() clears state.
					FixedTimestepClock clk = FixedTimestepClock(60.0);
					Transform tr = Transform();
					Tilemap tm = Tilemap();
					Camera2D c2 = Camera2D();
					MemoryRange<i32> chOut = MemoryRange.allocate<i32>(4);
					InputMap inp = InputMap();
					i64 rtSum = hotRealtimeFrame(clk, tr, cam, scene, tm, c2, chOut, inp, renderer);
					renderer.invalidate();
					bool invOk = renderer.retainedSlotCount == 0 && renderer.visibleSlotCount == 0 && renderer.culledSlotCount == 0
						&& renderer.batchedDrawCount == 0 && renderer.cullVisibleSlots(cam) == 0;
					AudioBusMixer mix = AudioBusMixer(48000.0, 32);
					MemoryRange<f32> aL = MemoryRange.allocate<f32>(32);
					MemoryRange<f32> aR = MemoryRange.allocate<f32>(32);
					hotAudioCallback(mix, aL, aR);

					ok = f1Ok && f2Ok && f3Ok && syncInvalidatesOk && camSwitchOk && targetSwitchOk && crossDevOk && noSlotLeakOk && invOk
						&& rtSum >= 2 && mix.transport.samplePosition == 32;
				} finally { ib.close(); }
			} finally { vb.close(); }
		} finally { rt.close(); }
	} finally { dev.close(); }
	Console.print(ok);
}
""")
        self.assertEqual(lines, ["true"])

        # Static E0136 checks: allocating/throwing Game APIs forbidden inside @realtime and @dsp.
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
                "import Library.GPU.Device;\nimport Library.Game.Camera;\nimport Library.Game.Scene;\n"
                "import Library.Game.SceneRenderer;\n"
                "@realtime void bad(SceneRenderer r, Scene s, Camera3D c, GpuDevice d, GpuTexture t) {\n"
                "\tr.buildCommandBuffer(s, c, d, t);\n}\nvoid main() {}\n",
            ),
            (
                "AudioBusMixer.addDuckingRule in @dsp",
                "import Library.Game.AudioBus;\nimport Library.Game.GameTables;\n"
                "@dsp void bad(AudioBusMixer m) { m.addDuckingRule(AudioBusId.Voice, AudioBusId.Music); }\n"
                "void main() {}\n",
            ),
        )
        for label, src in bad_cases:
            with self.subTest(e0136=label):
                td, res = _build_game_prog(src)
                try:
                    self.assertTrue(any("E0136" in d for d in res.diagnostics), f"{label}: {res.diagnostics}")
                finally:
                    td.cleanup()


if __name__ == "__main__":
    unittest.main()
