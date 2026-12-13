"""Measure the GPU frame path uncapped and prove it allocates nothing per frame.

Builds FramePath.btrc twice from its link plan: once plain, timed per scene
(empty, text, sprites, image), and once with the pools benchmark's allocation
counter. The counted build runs each scene for WARM and WARM + 1,000 frames;
the difference in allocations made by the program's own code is what 1,000
steady frames allocate, and the check asserts it is zero. Allocations system
libraries make for the program (Metal's command buffers and encoders, which
Apple's API creates per frame) are reported beside it, not asserted.

With --window it runs FrameWindow.btrc instead: each scene in a real window,
through UISurface, reporting UITelemetry's frame phases (input,
update, layout, record, submit, GPU, present wait). Hold the GUI lock around
that run and set BTRC_GUI_BACKGROUND=1 on macOS.

Usage: python3 tests/benchmarks/frame/run_frame_path.py [--frames N] [--scenes LIST] [--json PATH] [--cc CC] [--window SECONDS] [--paced]

Uncapped scenes require at least 500 fps. With --window --paced, the display
must report 120 Hz and no missed refreshes. Missing timings, incomplete draws
and program allocations in steady offscreen frames fail the run.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
FRAME_DIR = Path(__file__).resolve().parent
ALLOC_COUNTER = REPO / "tests" / "benchmarks" / "pools" / "alloc_counter.c"
WINDOW_SCENES = ("empty", "text", "sprites", "image")
SCENES = (*WINDOW_SCENES, "text-live", "sprites-live")
WARM = 200
COUNTED = 1000


def transpile(out_c: Path, plan: Path, program: str = "FramePath") -> None:
    env = {**os.environ, "BTRC_HOME": str(REPO / "src")}
    cmd = [
        sys.executable,
        "-m",
        "src.compiler.python.main",
        str(FRAME_DIR / f"{program}.btrc"),
        "-o",
        str(out_c),
        "--emit-link-plan",
        str(plan),
    ]
    subprocess.run(cmd, cwd=REPO, env=env, check=True, timeout=600)


def compile_program(source: Path, plan_path: Path, output: Path, cc: str, counted: bool) -> None:
    plan = json.loads(plan_path.read_text())
    objects: list[str] = []
    gpu_include = str(REPO / "src" / "runtime" / "gpu")
    common = ["-O2", "-DNDEBUG", f"-I{gpu_include}", *plan.get("toolchain", {}).get("target-arguments", [])]
    common = list(dict.fromkeys(common))
    for define in plan.get("defines", []):
        if isinstance(define, dict):
            common.append(f"-D{define['name']}={define.get('value', '1')}")
        else:
            common.append(f"-D{define}")
    for include in plan.get("include-directories", []):
        common.append(f"-I{include['path'] if isinstance(include, dict) else include}")
    build = output.parent
    for index, unit in enumerate(plan.get("units", [])):
        obj = build / f"{output.name}.unit{index}.o"
        if unit["language"] == "objective-c":
            flags = ["-x", "objective-c", "-fobjc-arc", "-fblocks"]
        else:
            flags = ["-std=c11"]
        subprocess.run([cc, *common, *flags, "-c", unit["path"], "-o", str(obj)], check=True, timeout=600)
        objects.append(str(obj))
    cmd = [cc, *common, "-std=c11", str(source), *objects]
    if counted:
        cmd.append(str(ALLOC_COUNTER))
        if platform.system() == "Linux":
            cmd.extend(["-Wl,--wrap=malloc", "-Wl,--wrap=calloc", "-Wl,--wrap=realloc", "-Wl,--wrap=free"])
    for framework in sorted({entry["name"] for entry in plan.get("frameworks", [])}):
        cmd.extend(["-framework", framework])
    for library in plan.get("libraries", []):
        cmd.append(f"-l{library['name'] if isinstance(library, dict) else library}")
    for package in plan.get("pkg-config", []):
        name = package["name"] if isinstance(package, dict) else package
        flags = subprocess.run(
            ["pkg-config", "--cflags", "--libs", name], capture_output=True, text=True, check=True, timeout=60
        ).stdout.split()
        cmd.extend(flags)
    cmd.extend(["-lm", "-lpthread", "-o", str(output)])
    if platform.system() == "Linux":
        cmd.append("-ldl")
    subprocess.run(cmd, check=True, timeout=600)


def parse(prefix: str, text: str) -> list[str]:
    for line in text.splitlines():
        if line.startswith(prefix):
            return line.split("|")[1:]
    raise RuntimeError(f"missing {prefix} in output: {text[-2000:]!r}")


def alloc_stats(stderr: str) -> dict[str, int]:
    return {key: int(value) for key, value in (item.split("=", 1) for item in parse("ALLOC_STATS|", stderr))}


def run(binary: Path, scene: str, frames: int) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(binary.resolve()), scene, str(frames)], cwd=REPO, capture_output=True, text=True, check=True, timeout=900
    )


def scene_issues(scene: str, draws: int, instances: int) -> list[str]:
    expected = {"empty": 0, "text": 10000, "sprites": 1000, "image": 1}[scene.removesuffix("-live")]
    if instances != expected or draws != int(expected != 0):
        return [
            f"rendered {instances} instances in {draws} draws, expected {expected} instances in {int(expected != 0)} draws"
        ]
    return []


def window_issues(scene: str, report: str, snapshot: dict, paced: bool) -> list[str]:
    """Check the negotiated mode and the workload on a real display."""
    phases = dict(field.split("=", 1) for field in report.split() if "=" in field)
    required = {"draws", "instances", "frames", "fps", "cpu_ns", "gpu_ns", "gpu_samples", "present", "elapsed"}
    counters = {
        "display_refresh_reported",
        "frames_presented",
        "display_refresh_hz",
        "dropped_vsyncs",
        "gpu_exec_samples",
        "gpu_errors",
    }
    missing = (required - phases.keys()) | (counters - snapshot.keys())
    if missing:
        return [f"missing metrics {', '.join(sorted(missing))}"]
    issues = scene_issues(scene, int(phases["draws"]), int(phases["instances"]))
    if not math.isfinite(float(phases["fps"])) or int(phases["cpu_ns"]) <= 0:
        issues.append("frame rate or CPU timing unavailable")
    if not math.isfinite(float(phases["elapsed"])) or float(phases["elapsed"]) <= 0:
        return [*issues, "missing elapsed duration"]
    if int(phases["frames"]) <= 1 or snapshot.get("frames_presented", 0) <= 1:
        issues.append("no presentation stream")
    if int(phases["gpu_samples"]) <= 0 or int(phases["gpu_ns"]) < 0 or snapshot["gpu_exec_samples"] <= 0:
        issues.append("GPU timing unavailable")
    if snapshot.get("gpu_errors", 0):
        issues.append("GPU errors")
    if paced:
        hz = snapshot.get("display_refresh_hz", 0)
        if not math.isfinite(hz):
            return [*issues, "missing refresh rate"]
        if not snapshot["display_refresh_reported"] or phases["present"] != "vsync" or abs(hz - 120.0) > 0.5:
            issues.append("requires a 120 Hz display with vsync")
        if snapshot.get("dropped_vsyncs") != 0:
            issues.append("dropped vsyncs")
        expected = math.floor(float(phases["elapsed"]) * hz)
        if min(int(phases["frames"]), snapshot["frames_presented"]) < expected - 1:
            issues.append("too few presentations for the measured interval")
    elif phases["present"] not in ("immediate", "mailbox") or float(phases["fps"]) < 500.0:
        issues.append("requires at least 500 fps with immediate or mailbox presentation")
    return issues


def run_windows(args: argparse.Namespace) -> int:
    cc = shutil.which(args.cc) or args.cc
    with tempfile.TemporaryDirectory() as scratch:
        build = Path(args.build) if args.build else Path(scratch)
        build.mkdir(parents=True, exist_ok=True)
        source = build / "FrameWindow.c"
        plan = build / "FrameWindow.plan.json"
        transpile(source, plan, "FrameWindow")
        binary = build / "FrameWindow"
        # A window links both manual-retain AppKit sources and generated
        # ARC adapters. The native plan owns each unit's memory policy.
        subprocess.run(
            [
                sys.executable,
                "-m",
                "src.runtime.link_plan.native_plan",
                "--plan",
                str(plan.resolve()),
                "--generated-c",
                str(source.resolve()),
                "--output",
                str(binary.resolve()),
                "--cc",
                cc,
                "--jobs",
                "2",
            ],
            cwd=REPO,
            check=True,
            timeout=600,
        )
        results = []
        failed = False
        for scene in [scene for scene in args.scenes.split(",") if scene]:
            command = [str(binary.resolve()), scene, str(args.window)]
            if args.paced:
                command.append("paced")
            done = subprocess.run(
                command,
                cwd=REPO,
                env={**os.environ, "BTRC_GUI_BACKGROUND": "1"},
                capture_output=True,
                text=True,
                timeout=args.window + 120,
                check=False,
            )
            if done.returncode != 0 or "FRAME_UNAVAILABLE|" in done.stdout:
                print(
                    f"{scene}: window measurement unavailable. {done.stdout[-1000:]} {done.stderr[-2000:]}",
                    file=sys.stderr,
                )
                return 1
            fields = parse("FRAME_WINDOW|", done.stdout)
            snapshot = json.loads("|".join(parse("FRAME_SNAPSHOT|", done.stdout)))
            issues = window_issues(scene, fields[1], snapshot, args.paced)
            print(
                f"{scene:8} {fields[1]} presented={snapshot.get('frames_presented')} drops={snapshot.get('dropped_vsyncs')}"
            )
            if issues:
                print(f"{scene} failed: {', '.join(issues)}", file=sys.stderr)
                failed = True
            results.append({"scene": scene, "report": fields[1], "telemetry": snapshot, "issues": issues})
        if args.json:
            Path(args.json).write_text(
                json.dumps({"host": platform.platform(), "paced": args.paced, "window": results}, indent=2) + "\n"
            )
    return int(failed)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--frames", type=int, default=5000)
    parser.add_argument("--scenes")
    parser.add_argument("--json")
    parser.add_argument("--cc", default=os.environ.get("CC", "cc"))
    parser.add_argument("--build", help="keep the binaries in this directory")
    parser.add_argument("--window", type=int, help="run each scene this many seconds in a window instead")
    parser.add_argument(
        "--paced", action="store_true", help="require native 120 Hz presentation with no missed refreshes"
    )
    args = parser.parse_args()
    allowed = WINDOW_SCENES if args.window else SCENES
    args.scenes = args.scenes or ",".join(allowed)
    if any(scene not in allowed for scene in args.scenes.split(",")):
        parser.error(f"choose from {', '.join(allowed)}")
    if args.paced and not args.window:
        parser.error("--paced requires --window")
    if args.frames <= 0 or (args.window is not None and args.window <= 0):
        parser.error("frame count and duration must be positive")
    if args.window:
        return run_windows(args)
    cc = shutil.which(args.cc) or args.cc
    scenes = [scene for scene in args.scenes.split(",") if scene]
    keep = Path(args.build) if args.build else None
    with tempfile.TemporaryDirectory() as scratch:
        build = keep or Path(scratch)
        build.mkdir(parents=True, exist_ok=True)
        source = build / "FramePath.c"
        plan = build / "FramePath.plan.json"
        transpile(source, plan)
        timed = build / "FramePath"
        counted = build / "FramePath.counted"
        compile_program(source, plan, timed, cc, counted=False)
        compile_program(source, plan, counted, cc, counted=True)
        results = []
        failed = False
        for scene in scenes:
            fields = parse("FRAME_PATH|", run(timed, scene, args.frames).stdout)
            short = alloc_stats(run(counted, scene, WARM).stderr)
            long = alloc_stats(run(counted, scene, WARM + COUNTED).stderr)
            program = long["program_allocs"] - short["program_allocs"]
            system = long["system_allocs"] - short["system_allocs"]
            result = {
                "scene": scene,
                "frames": int(fields[1]),
                "instances": int(fields[2]),
                "draws": int(fields[3]),
                "fps": float(fields[4]),
                "cpu_ns": int(fields[5]),
                "record_ns": int(fields[6]),
                "submit_ns": int(fields[7]),
                "present_wait_ns": int(fields[8]),
                "gpu_ns": int(fields[9]),
                "gpu_frames": int(fields[10]),
                "build_ns": int(fields[11]),
                "program_allocs_per_1000_frames": program,
                "system_allocs_per_1000_frames": system,
            }
            results.append(result)
            print(
                f"{scene:12} {result['fps']:10.1f} fps  cpu {result['cpu_ns']:8d} ns  record {result['record_ns']:8d}  submit {result['submit_ns']:7d}  "
                f"wait {result['present_wait_ns']:8d}  gpu {result['gpu_ns']:8d} ns  instances {result['instances']:6d}  draws {result['draws']:3d}  "
                f"build {result['build_ns']:8d} ns  gpu samples {result['gpu_frames']}  allocs/1000 frames: program {program}, system {system}"
            )
            issues = scene_issues(scene, result["draws"], result["instances"])
            if result["gpu_frames"] <= 0 or result["gpu_ns"] < 0:
                issues.append("GPU timing unavailable")
            if not math.isfinite(result["fps"]) or result["fps"] < 500.0:
                issues.append("uncapped frame rate under 500 fps")
            if program != 0:
                issues.append(f"program made {program} allocations over {COUNTED} frames")
            if issues:
                print(f"{scene} failed: {', '.join(issues)}", file=sys.stderr)
                failed = True
        if args.json:
            Path(args.json).write_text(json.dumps({"host": platform.platform(), "results": results}, indent=2) + "\n")
    if failed:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
