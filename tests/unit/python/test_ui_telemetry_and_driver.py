"""E2E and unit verification for UITelemetry, UIAppDriver, Metal pacing hooks, and btrc-drive CLI/MCP."""

from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
import zlib
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder
from src.tools.driver.btrc_drive import (
    StdioMcpServer,
    assert_no_jump,
    assert_visual_change,
    compare_pngs,
    decode_png_rgba,
    evaluate_budgets,
    find_matching_view,
)
from tests.harness.skips import HOSTED_RUNNERS
from tests.unit.python.native_import_fixtures import apple_environment
from tests.unit.python.native_import_fixtures import native_compile as native_compile
from tests.unit.python.native_import_fixtures import native_project as native_project

REPO = Path(__file__).resolve().parents[3]
BTRC_DRIVE = [sys.executable, "-m", "src.tools.driver.btrc_drive"]


def _write_test_png(path: Path, width: int, height: int, rgba: bytes) -> None:
    """Write a minimal valid 8-bit RGBA PNG using Python stdlib only."""
    assert len(rgba) == width * height * 4

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    raw_rows = bytearray()
    stride = width * 4
    for y in range(height):
        raw_rows.append(0)  # Filter type 0 (None)
        raw_rows.extend(rgba[y * stride : (y + 1) * stride])

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw_rows)))
        + chunk(b"IEND", b"")
    )
    path.write_bytes(png)


def test_png_pixel_diff_and_visual_assertions(tmp_path: Path) -> None:
    """Verify pure-Python PNG decoder, ROI pixel-diff, assert_visual_change, and assert_no_jump."""
    w, h = 16, 16
    base = bytearray(bytes([20, 40, 60, 255]) * (w * h))
    same = bytearray(base)
    changed = bytearray(base)
    # Paint a 4x4 bright square in the top-left quadrant (16/256 = 6.25% of total, 100% of ROI).
    for y in range(4):
        for x in range(4):
            off = (y * w + x) * 4
            changed[off : off + 4] = bytes([240, 20, 20, 255])

    p_base = tmp_path / "base.png"
    p_same = tmp_path / "same.png"
    p_changed = tmp_path / "changed.png"
    _write_test_png(p_base, w, h, bytes(base))
    _write_test_png(p_same, w, h, bytes(same))
    _write_test_png(p_changed, w, h, bytes(changed))

    identical = compare_pngs(p_base, p_same)
    assert identical["size_match"] is True
    assert identical["changed_pixels"] == 0
    assert identical["changed_pct"] == 0.0
    assert identical["sha256_before"] == identical["sha256_after"]

    full_diff = assert_visual_change(p_base, p_changed, min_changed_pct=5.0)
    assert full_diff["passed"] is True
    assert full_diff["changed_pixels"] == 16
    assert abs(full_diff["changed_pct"] - 6.25) < 0.01

    roi_diff = assert_visual_change(p_base, p_changed, roi=[0, 0, 4, 4], min_changed_pct=99.0)
    assert roi_diff["passed"] is True
    assert roi_diff["changed_pct"] == 100.0

    untouched_roi = assert_no_jump(p_base, p_changed, roi=[8, 8, 8, 8], max_diff_pct=0.0)
    assert untouched_roi["passed"] is True
    assert untouched_roi["changed_pixels"] == 0

    failing_change = assert_visual_change(p_base, p_same, min_changed_pct=0.5)
    assert failing_change["passed"] is False

    failing_no_jump = assert_no_jump(p_base, p_changed, max_diff_pct=1.0)
    assert failing_no_jump["passed"] is False


def test_budget_evaluator_and_mcp_protocol(tmp_path: Path) -> None:
    """Verify hard telemetry budget checks and stdio MCP tool discovery / compare_screenshots."""
    healthy = {
        "max_hitch_ms": 4.2,
        "hitches_16ms": 0,
        "hitches_33ms": 0,
        "hitches_100ms": 0,
        "hitches_500ms": 0,
        "frame_count": 60,
        "present_p95_ms": 8.4,
        "fps_1pct_low": 110.0,
        "gpu_errors": 0,
        "phys_footprint_mb": 42.5,
        "coalesce_ratio": 4.5,
    }
    assert evaluate_budgets(healthy, 0, {"max_hitch_ms": 16.0, "present_p95_ms": 16.67, "fps_1pct_low": 55.0}) == []

    hitchy = dict(healthy, max_hitch_ms=135.0, hitches_33ms=1, hitches_100ms=1, gpu_errors=2)
    errs = evaluate_budgets(hitchy, 1, {"max_hitch_ms": 33.0})
    assert any("exit_code" in e for e in errs)
    assert any("max_hitch_ms" in e for e in errs)
    assert any("hitches_100ms" in e for e in errs)
    assert any("gpu_errors" in e for e in errs)

    server = StdioMcpServer()
    init_resp = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init_resp is not None and init_resp["result"]["serverInfo"]["name"] == "btrc-drive"

    list_resp = server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    assert list_resp is not None
    tools = {t["name"]: t for t in list_resp["result"]["tools"]}
    for required_tool in (
        "launch_app",
        "inspect",
        "click",
        "double_click",
        "drag",
        "mouse_burst",
        "trackpad_scroll",
        "trackpad_two_finger_swipe",
        "trackpad_pinch",
        "key",
        "focus",
        "resize_sweep",
        "screenshot",
        "compare_screenshots",
        "telemetry",
        "telemetry_reset",
        "quit",
    ):
        assert required_tool in tools, required_tool
    for hz_tool in ("drag", "mouse_burst", "trackpad_scroll", "trackpad_two_finger_swipe", "trackpad_pinch"):
        assert "inputHz" in tools[hz_tool]["inputSchema"]["properties"]

    p1 = tmp_path / "a.png"
    p2 = tmp_path / "b.png"
    _write_test_png(p1, 4, 4, bytes([0, 0, 0, 255]) * 16)
    _write_test_png(p2, 4, 4, bytes([255, 255, 255, 255]) * 16)
    cmp_resp = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "compare_screenshots",
                "arguments": {"beforePng": str(p1), "afterPng": str(p2), "minChangedPct": 50.0},
            },
        }
    )
    assert cmp_resp is not None and cmp_resp["result"]["isError"] is False
    payload = json.loads(cmp_resp["result"]["content"][0]["text"])
    assert payload["passed"] is True
    assert payload["changed_pct"] == 100.0


def _build_live_metal_app(native_project, native_compile) -> Path:
    source, _sdk, _triple = native_project
    root = source.parent.parent
    (root / "FreezeProbe.h").write_text(
        "#ifndef BTRC_TEST_FREEZE_PROBE_H\n"
        "#define BTRC_TEST_FREEZE_PROBE_H\n"
        "#include <unistd.h>\n"
        "static inline void btrcTestFreezeMs(int ms) {\n"
        "    if (ms > 0) { usleep((useconds_t)ms * 1000u); }\n"
        "}\n"
        "#endif\n",
        encoding="utf-8",
    )
    (root / "btrc.toml").write_text(
        "manifest-version = 1\n"
        "[package]\n"
        'name = "telemetryDriverLiveApp"\n'
        "[[native.bindings]]\n"
        'module = "Main"\n'
        'header = "FreezeProbe.h"\n'
        'language = "c"\n'
        'standard = "c11"\n'
        'symbols = ["btrcTestFreezeMs"]\n'
        'os = ["macos"]\n',
        encoding="utf-8",
    )
    program = r"""import Library.Core.Collections.Vector;
import Library.Core.Math;
import Library.GPU.GPUSurfaceRenderer;
import Library.Interop.Callback;
import Library.Media.Image;
import Library.System.Terminal.Console;
import Library.UI.Native;
import Library.UI.Native.App;
import Library.UI.Native.IApplication;
import Library.UI.Native.IButton;
import Library.UI.Native.IContainer;
import Library.UI.Native.IGPUView;
import Library.UI.Native.ILabel;
import Library.UI.Native.IPanel;
import Library.UI.Native.ISlider;
import Library.UI.Native.IView;
import Library.UI.Native.IWindow;
import Library.UI.Native.UIAppDriver;

class AppCounters {
	public int paintClicks = 0;
	public int pointerPresses = 0;
	public int pointerDoubleClicks = 0;
	public int pointerDrags = 0;
	public int pointerMoves = 0;
	public int scrollDirectEvents = 0;
	public int scrollMomentumEvents = 0;
	public int preciseScrollEvents = 0;
	public double scrollTotalDx = 0.0;
	public double scrollTotalDy = 0.0;
	public int touchTwoFingerFrames = 0;
	public int touchEndedFrames = 0;
	public int magnifyEvents = 0;
	public double magnifyTotal = 0.0;
	public int keyEvents = 0;
	public string scanCodes = "";
	public int metalFrames = 0;
	public int resizeEvents = 0;
	public bool painted = false;
	public AppCounters() {}
}

class PaintAction implements IButtonAction {
	private IPanel _swatch;
	private ILabel _status;
	private AppCounters _counters;
	public PaintAction(IPanel swatch, ILabel status, AppCounters counters) {
		self._swatch = swatch;
		self._status = status;
		self._counters = counters;
	}
	public void invoke() {
		self._counters.paintClicks = self._counters.paintClicks + 1;
		self._counters.painted = !self._counters.painted;
		if (self._counters.painted) {
			self._swatch.setFill(RGBA(30, 220, 70));
			self._status.setText("Painted");
		} else {
			self._swatch.setFill(RGBA(220, 40, 40));
			self._status.setText("Ready");
		}
	}
}

class FreezeAction implements IButtonAction {
	private ILabel _status;
	public FreezeAction(ILabel status) { self._status = status; }
	public void invoke() {
		btrcTestFreezeMs(135);
		self._status.setText("Froze");
	}
}

class CanvasInputHandler implements IViewPointerHandler, IViewScrollHandler, IViewMagnifyHandler, IViewTouchHandler {
	private AppCounters _counters;
	public CanvasInputHandler(AppCounters counters) { self._counters = counters; }

	public bool pointer(AppPointerEvent event) {
		if (event.action == APP_POINTER_PRESSED) {
			self._counters.pointerPresses = self._counters.pointerPresses + 1;
			if (event.clickCount >= 2) {
				self._counters.pointerDoubleClicks = self._counters.pointerDoubleClicks + 1;
			}
			return true;
		}
		if (event.action == APP_POINTER_DRAGGED) {
			self._counters.pointerDrags = self._counters.pointerDrags + 1;
			return true;
		}
		if (event.action == APP_POINTER_MOVED) {
			self._counters.pointerMoves = self._counters.pointerMoves + 1;
			return true;
		}
		if (event.action == APP_POINTER_RELEASED) { return true; }
		return false;
	}

	public bool scroll(AppScrollEvent event) {
		if (event.precise) {
			self._counters.preciseScrollEvents = self._counters.preciseScrollEvents + 1;
		}
		if (event.momentumPhase != APP_SCROLL_NONE) {
			self._counters.scrollMomentumEvents = self._counters.scrollMomentumEvents + 1;
		} else {
			self._counters.scrollDirectEvents = self._counters.scrollDirectEvents + 1;
		}
		self._counters.scrollTotalDx = self._counters.scrollTotalDx + event.deltaX;
		self._counters.scrollTotalDy = self._counters.scrollTotalDy + event.deltaY;
		return true;
	}

	public bool magnify(AppMagnifyEvent event) {
		self._counters.magnifyEvents = self._counters.magnifyEvents + 1;
		self._counters.magnifyTotal = self._counters.magnifyTotal + event.magnification;
		return true;
	}

	public bool touches(AppTouchEvent event) {
		if (event.touches.length >= 2) {
			self._counters.touchTwoFingerFrames = self._counters.touchTwoFingerFrames + 1;
		}
		if (event.activeCount() == 0 && event.touches.length >= 2) {
			self._counters.touchEndedFrames = self._counters.touchEndedFrames + 1;
		}
		return true;
	}
}

class KeyObserver implements IWindowKeyHandler {
	private AppCounters _counters;
	public KeyObserver(AppCounters counters) { self._counters = counters; }
	public bool key(AppKeyboardEvent event) {
		if (event.action == APP_KEY_PRESSED) {
			self._counters.keyEvents = self._counters.keyEvents + 1;
			var physical = event.scanCode;
			if (physical == null) {
				self._counters.scanCodes = f"{self._counters.scanCodes} none";
			} else {
				int setIndex = (int)physical.set;
				self._counters.scanCodes = f"{self._counters.scanCodes} {setIndex}:{physical.code}";
			}
			return true;
		}
		return false;
	}
}

class WindowStateObserver implements IWindowStateHandler {
	private AppCounters _counters;
	public WindowStateObserver(AppCounters counters) { self._counters = counters; }
	public void stateChanged(WindowState state) {
		self._counters.resizeEvents = self._counters.resizeEvents + 1;
	}
}

class MetalFrameTicker implements IApplicationWork {
	private IGPUView _gpu;
	private IWindow _window;
	private AppCounters _counters;
	private double _phase = 0.0;
	public MetalFrameTicker(IGPUView gpu, IWindow window, AppCounters counters) {
		self._gpu = gpu;
		self._window = window;
		self._counters = counters;
	}
	public void run() {
		if (!self._window.isOpen() || !self._gpu.isOpen()) { return; }
		if (self._gpu.poll()) {
			self._phase = self._phase + 0.08;
			double r = 0.25 + 0.20 * Math.sin(self._phase);
			double b = 0.45 + 0.20 * Math.cos(self._phase);
			var avail = self._gpu.beginFrame(r, 0.20, b, 1.0);
			if (avail == GPU_SURFACE_FRAME_READY) {
				var renderer = self._gpu.frameRenderer();
				renderer.present();
				self._counters.metalFrames = self._counters.metalFrames + 1;
			}
		}
		GUI.postAfter(0.016, self);
	}
}

/* The same provider as the socket driver, including its optional ID
 * contract. Emit one line per snapshot so control bytes cannot go unnoticed. */
int inspectSnapshots() {
	string inspect = "{\"method\":\"inspect\"}";
	print(UIAppDriver.executeJsonCommand(inspect));
	var window = GUI.createWindow("Inspection", 320.0, 200.0);
	var root = GUI.createContainer();
	var group = GUI.createContainer();
	var label = GUI.createLabel("One\n\"two\"\t\\ café");
	var slider = GUI.createSlider(0.0, 1.0);
	window.attachRoot(root);
	root.attach(group);
	group.attach(label);
	group.attach(slider);
	group.arrange(10.25, 12.5, 200.0, 80.0);
	label.arrange(3.5, 5.25, 124.75, 20.5);
	label.setAccessibilityLabel("First");
	slider.arrange(2.5, 42.0, 150.0, 24.0);
	slider.setValue(0.375);
	group.setVisible(false);
	window.show();
	print(UIAppDriver.executeJsonCommand("{\"id\":-3,\"method\":\"inspect\"}"));
	label.setAccessibilityLabel("Next \"label\"");
	label.setText("Updated");
	group.setVisible(true);
	print(UIAppDriver.executeJsonCommand(inspect));

	// Exceeding the depth limit must also discard siblings already serialized.
	IContainer branch = root;
	for (int level = 0; level <= 32; level++) {
		var next = GUI.createContainer();
		branch.attach(next);
		branch = next;
	}
	print(UIAppDriver.executeJsonCommand(inspect));
	window.close();
	GUI.close();
	return 0;
}

int main(Vector<string> args) {
	GUI.initialize();
	for arg in args { if (arg == "--inspect-snapshots") { return inspectSnapshots(); } }
	var scope = CallbackScope();
	var counters = AppCounters();

	var window = GUI.createWindow("Telemetry Driver Test App", 640.0, 440.0);
	var root = GUI.createContainer();
	var paintBtn = GUI.createButton("Paint Accent");
	var freezeBtn = GUI.createButton("Freeze 120ms");
	var status = GUI.createLabel("Ready");
	var swatch = GUI.createPanel(RGBA(220, 40, 40), 8.0);
	var canvas = GUI.createPanel(RGBA(28, 32, 42), 6.0);
	var gpuView = GUI.createGPUView(false);

	root.attach(paintBtn);
	root.attach(freezeBtn);
	root.attach(status);
	root.attach(swatch);
	root.attach(canvas);
	root.attach(gpuView);
	window.attachRoot(root);

	paintBtn.arrange(16.0, 14.0, 140.0, 32.0);
	freezeBtn.arrange(170.0, 14.0, 140.0, 32.0);
	status.arrange(330.0, 20.0, 260.0, 24.0);
	swatch.arrange(16.0, 60.0, 280.0, 150.0);
	gpuView.arrange(312.0, 60.0, 312.0, 150.0);
	canvas.arrange(16.0, 224.0, 608.0, 200.0);

	paintBtn.onAction(PaintAction(swatch, status, counters), scope);
	freezeBtn.onAction(FreezeAction(status), scope);

	var inputHandler = CanvasInputHandler(counters);
	canvas.onPointer(inputHandler, scope);
	canvas.onScroll(inputHandler, scope);
	canvas.onMagnify(inputHandler, scope);
	canvas.onTouch(inputHandler, scope);
	window.onKey(KeyObserver(counters), scope);
	window.onStateChanged(WindowStateObserver(counters), scope);

	window.show();
	GUI.post(MetalFrameTicker(gpuView, window, counters));
	GUI.run();
	scope.cancel();

	Console.log(f"SCANS{counters.scanCodes}");
	Console.log(f"COUNTS paint={counters.paintClicks} press={counters.pointerPresses} dbl={counters.pointerDoubleClicks} drag={counters.pointerDrags} move={counters.pointerMoves} sdir={counters.scrollDirectEvents} smom={counters.scrollMomentumEvents} sprec={counters.preciseScrollEvents} touch2={counters.touchTwoFingerFrames} touchend={counters.touchEndedFrames} mag={counters.magnifyEvents} keys={counters.keyEvents} metal={counters.metalFrames}");
	return 0;
}
"""
    source.write_text(program, encoding="utf-8")
    plan = root / "TelemetryDriverLiveApp.link.json"
    compiled = native_compile(source, plan_path=plan)
    assert compiled.successful, (compiled.failure, [str(d) for d in compiled.diagnostics])
    generated = root / "TelemetryDriverLiveApp.c"
    generated.write_text(compiled.c_source, encoding="utf-8")

    def runner(command, **kwargs):
        flags = ["-O2"] if Path(command[0]).name in {"clang", "clang++"} else []
        return subprocess.run([command[0], *flags, *command[1:]], env=apple_environment(), **kwargs)

    executable = root / "telemetry_driver_live_app"
    NativePlanBuilder(runner=runner).build(
        plan_path=plan,
        generated_c=generated,
        output=executable,
        cc="/usr/bin/clang",
        cxx="/usr/bin/clang++",
    )
    return executable


# GitHub's hosted macOS runners present through a paravirtualized display at
# 60 Hz, and every hosted run of the healthy CUJ has shown exactly two frames
# between 33 and 100 ms (max 92.96, 40.02 and 60.65 ms in macOS runs
# 48255999069, 48279206913 and 48734725166), with no GPU error and no frame
# over 100 ms. The acceptance Mac holds every frame under 33 ms (max about
# 22 ms at 120 Hz). Hosted runs keep the 100 ms and 500 ms budgets.
HOSTED_33MS_HITCHES = 2


def _assert_inspection_snapshots(app_bin: Path) -> None:
    env = apple_environment()
    env.pop("BTRC_DRIVER_SOCK", None)
    env.pop("BTRC_DRIVER_ADDR", None)
    env.update(BTRC_GUI_BACKGROUND="1", BTRC_UI_WATCHDOG_FAIL="1", MTL_DEBUG_LAYER="1")
    run = subprocess.run(
        [str(app_bin), "--inspect-snapshots"], env=env, text=True, capture_output=True, timeout=20, check=False
    )
    assert run.returncode == 0, run.stderr
    empty, before, after, too_deep = map(json.loads, run.stdout.strip().splitlines())
    assert empty == too_deep == {"ok": True, "windows": []}
    assert list(before) == ["id", "ok", "windows"] and before["id"] == -3 and before["ok"] is True
    assert list(after) == ["ok", "windows"] and after["ok"] is True
    hidden = find_matching_view(before, {"role": "label", "visible": False, "accessibilityLabel": "First"})
    assert hidden and hidden["localVisible"] is True
    assert hidden["text"] == hidden["value"] == 'One\n"two"\t\\ café'
    assert [hidden[k] for k in ("x", "y", "w", "h")] == [13.75, 17.75, 124.75, 20.5]
    slider = find_matching_view(before, {"role": "slider", "visible": False})
    assert slider and slider["numericValue"] == 0.375
    changed = find_matching_view(after, {"role": "label", "accessibilityLabel": 'Next "label"'})
    assert changed and changed["text"] == "Updated"


@pytest.mark.macos_gui
def test_live_appkit_metal_driver_healthy_freeze_and_mcp(native_project, native_compile, tmp_path: Path) -> None:
    """Prove healthy Metal+AppKit CUJ, 1000 Hz mouse burst, 120 ms hitch catch, and MCP server on btrcpy and btrcc."""
    app_bin = _build_live_metal_app(native_project, native_compile)
    _assert_inspection_snapshots(app_bin)

    # 1. Healthy Metal + AppKit CUJ scenario driven by `btrc-drive run`.
    artifacts_dir = tmp_path / "healthy_artifacts"
    healthy_report_path = tmp_path / "healthy_report.json"
    healthy_scenario = {
        "name": "Healthy AppKit + Metal CUJ",
        "timeout_sec": 60,
        "steps": [
            {"action": "wait", "ms": 220},
            {"action": "telemetry_reset"},
            {"action": "inspect"},
            {"action": "assert_view", "role": "button", "title": "Paint Accent"},
            {"action": "screenshot", "path": "before.png"},
            {"action": "click", "role": "button", "title": "Paint Accent"},
            {"action": "wait", "ms": 50},
            {"action": "assert_view", "role": "label", "text": "Painted"},
            {"action": "screenshot", "path": "after_click.png"},
            {
                "action": "assert_visual_change",
                "beforePng": "before.png",
                "afterPng": "after_click.png",
                "minChangedPct": 1.0,
            },
            {"action": "screenshot", "path": "after_click_stable.png"},
            {
                "action": "assert_no_jump",
                "beforePng": "after_click.png",
                "afterPng": "after_click_stable.png",
                "maxDiffPct": 1.0,
            },
            {"action": "double_click", "x": 200.0, "y": 310.0},
            {
                "action": "drag",
                "x1": 120.0,
                "y1": 300.0,
                "x2": 360.0,
                "y2": 340.0,
                "steps": 10,
                "durationMs": 90,
                "inputHz": 120,
            },
            {
                "action": "mouse_burst",
                "x1": 100.0,
                "y1": 280.0,
                "x2": 480.0,
                "y2": 360.0,
                "durationMs": 160,
                "inputHz": 1000,
            },
            {
                "action": "trackpad_scroll",
                "x": 300.0,
                "y": 320.0,
                "dx": 0.0,
                "dy": -160.0,
                "steps": 14,
                "durationMs": 116,
                "momentumSteps": 8,
                "inputHz": 120,
            },
            {
                "action": "trackpad_two_finger_swipe",
                "x": 300.0,
                "y": 320.0,
                "dx": -220.0,
                "dy": 0.0,
                "steps": 16,
                "durationMs": 133,
                "momentumSteps": 6,
                "inputHz": 120,
            },
            {
                "action": "trackpad_pinch",
                "x": 300.0,
                "y": 320.0,
                "magnification": 0.5,
                "steps": 12,
                "durationMs": 100,
                "inputHz": 120,
            },
            {"action": "key", "key": "right", "modifiers": []},
            {
                "action": "resize_sweep",
                "startW": 640.0,
                "startH": 440.0,
                "endW": 720.0,
                "endH": 480.0,
                "steps": 6,
                "durationMs": 80,
            },
            {"action": "wait", "ms": 80},
            {"action": "telemetry"},
        ],
        "budgets": {
            "hitches_33ms": HOSTED_33MS_HITCHES if os.environ.get("BTRC_TEST_RUNNER") in HOSTED_RUNNERS else 0,
            "hitches_100ms": 0,
            "hitches_500ms": 0,
            "gpu_errors": 0,
            "exit_code": 0,
        },
    }
    healthy_scenario_path = tmp_path / "healthy_scenario.json"
    healthy_scenario_path.write_text(json.dumps(healthy_scenario), encoding="utf-8")

    completed = subprocess.run(
        [
            *BTRC_DRIVE,
            "run",
            str(healthy_scenario_path),
            "--binary",
            str(app_bin),
            "--artifacts-dir",
            str(artifacts_dir),
            "--report",
            str(healthy_report_path),
        ],
        cwd=REPO,
        env=apple_environment(),
        capture_output=True,
        text=True,
        check=False,
        timeout=90,
    )
    assert completed.returncode == 0, completed.stdout + "\n" + completed.stderr
    report = json.loads(healthy_report_path.read_text(encoding="utf-8"))
    assert report["passed"] is True, report["failures"]
    assert report["exit_code"] == 0

    tel = report["telemetry"]
    assert tel["hitches_33ms"] == 0, tel
    assert tel["hitches_100ms"] == 0, tel
    assert tel["gpu_errors"] == 0, tel
    assert tel["phys_footprint_mb"] > 0.0, tel
    assert tel["display_refresh_hz"] >= 30.0, tel
    assert tel["frame_count"] >= 5, tel
    assert tel["input_events_received"] >= 150, tel
    assert tel["coalesce_ratio"] > 1.0, tel

    # Confirm the app actually received every injected gesture class through live AppKit handlers.
    stdout = report["stdout"]
    assert "COUNTS " in stdout, stdout
    counts = dict(part.split("=", 1) for part in stdout.strip().splitlines()[-1].split()[1:])
    assert int(counts["paint"]) >= 1, counts
    assert int(counts["dbl"]) >= 1, counts
    assert int(counts["drag"]) >= 8, counts
    assert int(counts["move"]) >= 140, counts
    assert int(counts["sdir"]) >= 28, counts
    assert int(counts["smom"]) >= 12, counts
    assert int(counts["sprec"]) >= 40, counts
    assert int(counts["touch2"]) >= 14, counts
    assert int(counts["touchend"]) >= 1, counts
    assert int(counts["mag"]) >= 10, counts
    assert int(counts["keys"]) >= 1, counts
    assert int(counts["metal"]) >= 5, counts
    # MetalDriver.m routes exclusively through the C11 bridge when active (zero double-counting).
    assert tel["frames_presented"] == tel["frame_count"], tel
    assert tel["frames_presented"] <= int(counts["metal"]) + 1, (tel["frames_presented"], counts["metal"])
    assert tel["gpu_allocated_mb"] > 0.0, tel

    # 2. Deliberate 135 ms main-thread freeze MUST be caught by the background 5 ms pthread watchdog.
    freeze_report_path = tmp_path / "freeze_report.json"
    freeze_scenario = {
        "name": "Deliberate 135ms UI Freeze",
        "timeout_sec": 45,
        "watchdog_fail": False,
        "steps": [
            {"action": "wait", "ms": 80},
            {"action": "telemetry_reset"},
            {"action": "click", "role": "button", "title": "Freeze 120ms"},
            {"action": "wait", "ms": 40},
            {"action": "telemetry"},
        ],
        "budgets": {
            "max_hitch_ms": 50.0,
            "hitches_33ms": 0,
            "hitches_100ms": 0,
            "gpu_errors": 0,
            "exit_code": 0,
        },
    }
    freeze_scenario_path = tmp_path / "freeze_scenario.json"
    freeze_scenario_path.write_text(json.dumps(freeze_scenario), encoding="utf-8")

    freeze_run = subprocess.run(
        [
            *BTRC_DRIVE,
            "run",
            str(freeze_scenario_path),
            "--binary",
            str(app_bin),
            "--report",
            str(freeze_report_path),
        ],
        cwd=REPO,
        env=apple_environment(),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert freeze_run.returncode != 0, "Expected btrc-drive run to fail loudly on 135ms UI freeze"
    freeze_report = json.loads(freeze_report_path.read_text(encoding="utf-8"))
    assert freeze_report["passed"] is False
    freeze_tel = freeze_report["telemetry"]
    assert freeze_tel["max_hitch_ms"] >= 100.0, freeze_tel
    assert freeze_tel["hitches_100ms"] >= 1, freeze_tel
    assert len(freeze_tel.get("hitch_samples", [])) >= 1, freeze_tel
    assert len(freeze_tel["hitch_samples"][0].get("stack", [])) >= 1, freeze_tel

    # 3. Live stdio MCP server E2E round-trip (`launch_app` -> `inspect` -> `telemetry` -> `quit`).
    mcp_requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "launch_app", "arguments": {"binary": str(app_bin)}},
        },
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "inspect", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "telemetry", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "quit", "arguments": {}}},
    ]
    mcp_stdin = "".join(json.dumps(req) + "\n" for req in mcp_requests)
    mcp_proc = subprocess.run(
        [*BTRC_DRIVE, "mcp"],
        cwd=REPO,
        input=mcp_stdin,
        env=apple_environment(),
        capture_output=True,
        text=True,
        check=False,
        timeout=45,
    )
    assert mcp_proc.returncode == 0, mcp_proc.stderr
    mcp_replies = [json.loads(line) for line in mcp_proc.stdout.strip().splitlines() if line.strip()]
    assert len(mcp_replies) == 5, mcp_replies
    assert all(not r.get("result", {}).get("isError", False) for r in mcp_replies[1:]), mcp_replies
    inspect_payload = json.loads(mcp_replies[2]["result"]["content"][0]["text"])
    assert inspect_payload["ok"] is True and len(inspect_payload["windows"]) >= 1
    quit_payload = json.loads(mcp_replies[4]["result"]["content"][0]["text"])
    assert quit_payload["ok"] is True and quit_payload["exit_code"] == 0

    # 4. The same app over tcp://127.0.0.1:<port>, the transport Windows uses. The
    # session sends a per-run BTRC_DRIVER_TOKEN with every request.
    tcp_scenario_path = tmp_path / "tcp_scenario.json"
    tcp_scenario_path.write_text(
        json.dumps(
            {
                "name": "Healthy AppKit CUJ over TCP",
                "timeout_sec": 45,
                "steps": [
                    {"action": "wait", "ms": 150},
                    {"action": "telemetry_reset"},
                    {
                        "action": "assert_view",
                        "role": "button",
                        "title": "Paint Accent",
                    },
                    {"action": "click", "role": "button", "title": "Paint Accent"},
                    {"action": "wait", "ms": 50},
                    {"action": "assert_view", "role": "label", "text": "Painted"},
                    {"action": "telemetry"},
                ],
            }
        ),
        encoding="utf-8",
    )
    tcp_run = subprocess.run(
        [
            *BTRC_DRIVE,
            "run",
            str(tcp_scenario_path),
            "--binary",
            str(app_bin),
            "--transport",
            "tcp",
        ],
        cwd=REPO,
        env=apple_environment(),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert tcp_run.returncode == 0, tcp_run.stdout + "\n" + tcp_run.stderr

    # 5. This app registers no commands, so a journey stops with a message that names
    # the missing UIAppDriver.attachCommands rather than a raw driver error.
    journey_path = tmp_path / "journey.toml"
    journey_path.write_text(
        '[[step]]\ncommand = "paint.accent"\ninput = [ { action = "click", role = "button", title = "Paint Accent" } ]\n',
        encoding="utf-8",
    )
    cuj_run = subprocess.run(
        [
            *BTRC_DRIVE,
            "cuj",
            str(journey_path),
            "--binary",
            str(app_bin),
            "--transport",
            "tcp",
        ],
        cwd=REPO,
        env=apple_environment(),
        capture_output=True,
        text=True,
        check=False,
        timeout=90,
    )
    assert cuj_run.returncode == 1, cuj_run.stdout + "\n" + cuj_run.stderr
    assert "has no command channel" in cuj_run.stderr and "UIAppDriver.attachCommands" in cuj_run.stderr

    # 6. Driver keys carry the physical key a real press would: the app reads the
    # macOS virtual key code (APP_SCAN_MAC_VIRTUAL, set 0) as its AppScanCode.
    expected_scans = {
        "a": 0x00,
        "Z": 0x06,
        "7": 0x1A,
        "0": 0x1D,
        "shift": 0x38,
        "rightcontrol": 0x3E,
        "option": 0x3A,
        "command": 0x37,
        "f1": 0x7A,
        "f5": 0x60,
        "f12": 0x6F,
        "left": 0x7B,
        "right": 0x7C,
        "up": 0x7E,
        "down": 0x7D,
    }
    keys_scenario_path = tmp_path / "keys_scenario.json"
    keys_report_path = tmp_path / "keys_report.json"
    keys_scenario_path.write_text(
        json.dumps(
            {
                "name": "Driver keys carry scan codes",
                "timeout_sec": 45,
                "steps": [
                    {"action": "wait", "ms": 150},
                    *({"action": "key", "key": name, "modifiers": []} for name in expected_scans),
                    {"action": "wait", "ms": 50},
                ],
            }
        ),
        encoding="utf-8",
    )
    keys_run = subprocess.run(
        [
            *BTRC_DRIVE,
            "run",
            str(keys_scenario_path),
            "--binary",
            str(app_bin),
            "--report",
            str(keys_report_path),
        ],
        cwd=REPO,
        env=apple_environment(),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert keys_run.returncode == 0, keys_run.stdout + "\n" + keys_run.stderr
    keys_stdout = json.loads(keys_report_path.read_text(encoding="utf-8"))["stdout"]
    scans_line = next(line for line in keys_stdout.splitlines() if line.startswith("SCANS"))
    assert scans_line.split()[1:] == [f"0:{code}" for code in expected_scans.values()], scans_line


@pytest.mark.macos_gui
def test_macos_application_dispatches_ui_destructor_to_main_thread(native_project, native_compile) -> None:
    """Verify @ui class dropped on a worker thread inside MacOSApplication runs __del__ on the AppKit main thread."""
    source_code = """import Library.Core.Time.Timer;
import Library.UI.Native;

static Atomic<int> gDestroyed;
static unsigned long long gDestroyThread = 0ULL;
static unsigned long long gWorkerThread = 0ULL;
static Atomic<int> gReady;
static Atomic<int> gGo;

@ui
class AppKitUiNode {
	public int id;

	public AppKitUiNode(int id) { self.id = id; }

	public void __del__() {
		gDestroyThread = (unsigned long long)btrc_current_thread_token();
		gDestroyed.store(1, MemoryOrder.RELEASE);
	}
}

class QuitPollWork implements IApplicationWork {
	private int _ticks = 0;

	public void run() {
		if (self._ticks == 0) {
			gGo.store(1, MemoryOrder.RELEASE);
		}
		self._ticks = self._ticks + 1;
		if (gDestroyed.load(MemoryOrder.ACQUIRE) != 0 || self._ticks > 200) {
			GUI.requestQuit();
			return;
		}
		GUI.postAfter(0.01, self);
	}
}

int main() {
	gDestroyed.init(0);
	gDestroyThread = 0ULL;
	gWorkerThread = 0ULL;
	gReady.init(0);
	gGo.init(0);
	GUI.initialize();
	unsigned long long mainTok = (unsigned long long)btrc_current_thread_token();
	var win = GUI.createWindow("UI Destructor Affinity Test", 240.0, 120.0);
	win.attachRoot(GUI.createLabel("Running"));
	win.show();

	AppKitUiNode? node = AppKitUiNode(7);
	Thread<int> worker = spawn(() => {
		AppKitUiNode? held = node;
		gWorkerThread = (unsigned long long)btrc_current_thread_token();
		gReady.store(1, MemoryOrder.RELEASE);
		while (gGo.load(MemoryOrder.ACQUIRE) == 0) { Timer.sleepMillis(1); }
		int id = held != null ? held.id : -1;
		held = null;
		return id;
	});
	while (gReady.load(MemoryOrder.ACQUIRE) == 0) { Timer.sleepMillis(1); }
	node = null;
	GUI.postAfter(0.01, QuitPollWork());
	GUI.run();
	int workerId = worker.join();
	if (workerId != 7) { return 9; }

	if (gDestroyed.load(MemoryOrder.ACQUIRE) != 1) { return 10; }
	unsigned long long delTok = gDestroyThread;
	unsigned long long workTok = gWorkerThread;
	if (workTok == 0ULL || workTok == mainTok) { return 11; }
	if (delTok != mainTok) { return 12; }
	print("MACOS_UI_DESTRUCTOR_AFFINITY_OK");
	return 0;
}
"""
    source, _sdk, _triple = native_project
    root = source.parent.parent
    source.write_text(source_code, encoding="utf-8")
    plan = root / "UiDestructorAffinity.link.json"
    compiled = native_compile(source, plan_path=plan)
    assert compiled.successful, (compiled.failure, [str(d) for d in compiled.diagnostics])
    generated = root / "UiDestructorAffinity.c"
    generated.write_text(compiled.c_source, encoding="utf-8")

    def runner(command, **kwargs):
        flags = ["-O2"] if Path(command[0]).name in {"clang", "clang++"} else []
        return subprocess.run([command[0], *flags, *command[1:]], env=apple_environment(), **kwargs)

    executable = root / "ui_destructor_affinity_app"
    NativePlanBuilder(runner=runner).build(
        plan_path=plan,
        generated_c=generated,
        output=executable,
        cc="/usr/bin/clang",
        cxx="/usr/bin/clang++",
    )
    env = apple_environment()
    env["BTRC_GUI_BACKGROUND"] = "1"
    proc = subprocess.run([str(executable)], env=env, capture_output=True, text=True, check=False, timeout=30)
    assert proc.returncode == 0, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
    assert "MACOS_UI_DESTRUCTOR_AFFINITY_OK" in proc.stdout


@pytest.mark.macos_gui
def test_telemetry_watchdog_pause_excludes_screenshot_capture_and_catches_real_hitch(
    native_project, native_compile, tmp_path: Path
) -> None:
    """Verify UIAppDriver screenshot pauses UITelemetry/UIWatchdog while real unpaused stalls still trigger (#354)."""
    shot_path = tmp_path / "paused_shot.png"
    sock_path = Path(f"/tmp/btrc-wp-{os.getpid()}.sock")
    if sock_path.exists():
        sock_path.unlink()
    source_code = f"""import Library.Core.Collections.Vector;
import Library.Core.Data.JSON;
import Library.Core.Time.Timer;
import Library.System.FileSystem;
import Library.Testing.Expect;
import Library.UI.Native;
import Library.UI.Native.GUICaptureLayer;
import Library.UI.Native.IApplication;
import Library.UI.Native.IWindow;
import Library.UI.Native.UIAppDriver;
import Library.UI.Native.UITelemetry;
import Library.UI.Native.UIWatchdog;

@ui void spinMillis(long long ms) {{
	long long until = MonotonicClock.nanoseconds() + ms * 1000000LL;
	while (MonotonicClock.nanoseconds() < until) {{}}
}}

class SlowCaptureProvider implements IUIAppDriverCaptureProvider {{
	public int calls = 0;

	public SlowCaptureProvider() {{}}

	@ui public Vector<GUICaptureLayer> captureLayersForWindow(IWindow window) {{
		(void)window;
		self.calls = self.calls + 1;
		/* Simulate slow synchronous harness capture work (65 ms) on @ui. */
		spinMillis(65LL);
		return [];
	}}
}}

class PauseVerificationWork implements IApplicationWork {{
	private int _step = 0;
	private string _shotPath;
	private SlowCaptureProvider _provider;
	public bool passed = false;

	public PauseVerificationWork(string shotPath, SlowCaptureProvider provider) {{
		self._shotPath = shotPath;
		self._provider = provider;
	}}

	public void run() {{
		if (self._step == 0) {{
			UITelemetry.reset();
			UIWatchdog.resetMetrics();
			self._step = 1;
			GUI.postAfter(0.02, self);
			return;
		}}
		if (self._step == 1) {{
			var reqObj = JSONValue.makeObject();
			reqObj.set("id", JSONValue.makeInt(1));
			reqObj.set("method", JSONValue.makeString("screenshot"));
			var paramsObj = JSONValue.makeObject();
			paramsObj.set("path", JSONValue.makeString(self._shotPath));
			reqObj.set("params", paramsObj);
			string reply = UIAppDriver.executeJsonCommand(reqObj.stringify());
			var doc = JSONValue.parse(reply);
			Expect.isTrue(!doc.isError() && doc.get("ok").asBool(), f"screenshot command succeeded: {{reply}}");
			Expect.isTrue(doc.get("width").asInt() > 0 && doc.get("height").asInt() > 0, f"screenshot captured window pixels: {{reply}}");
			Expect.isTrue(doc.get("path").asString() == self._shotPath && FileSystem.isFile(self._shotPath), "PNG exists when the in-process call returns");
			Expect.isTrue(self._provider.calls == 1, "capture provider ran once");
			print(reply);

			/* The first PNG is a regular file, so it cannot contain a second PNG. */
			reqObj.set("id", JSONValue.makeInt(2));
			paramsObj.set("path", JSONValue.makeString(f"{{self._shotPath}}/invalid.png"));
			var refused = JSONValue.parse(UIAppDriver.executeJsonCommand(reqObj.stringify()));
			Expect.isTrue(refused.get("id").asInt() == 2 && !refused.get("ok").asBool(), "invalid output path fails");
			Expect.isTrue(refused.get("error").asString().contains("failed to write screenshot PNG"), "report the failed write");
			self._step = 2;
			GUI.postAfter(0.04, self);
			return;
		}}
		if (self._step == 2) {{
			unsigned long long h33 = UITelemetry.hitches33ms();
			unsigned long long h100 = UITelemetry.hitches100ms();
			double maxMs = UITelemetry.maxHitchMillis();
			int stalls = UIWatchdog.stallCount();
			Expect.isTrue(h33 == 0ULL, f"screenshot capture must not add hitches_33ms (got {{h33}}, max={{maxMs}} ms)");
			Expect.isTrue(h100 == 0ULL, f"screenshot capture must not add hitches_100ms (got {{h100}}, max={{maxMs}} ms)");
			Expect.isTrue(maxMs < 25.0, f"screenshot capture must keep max_hitch_ms < 25 ms (got {{maxMs}} ms)");
			Expect.isTrue(stalls == 0, f"screenshot capture must not add UIWatchdog stalls (got {{stalls}})");
			/* A delayed watchdog thread must catch a stall on the first turn after reset. */
			UITelemetry.reset();
			UIWatchdog.resetMetrics();
			spinMillis(65LL);
			self._step = 3;
			GUI.postAfter(0.04, self);
			return;
		}}
		unsigned long long h33After = UITelemetry.hitches33ms();
		double maxAfter = UITelemetry.maxHitchMillis();
		int stallsAfter = UIWatchdog.stallCount();
		Expect.isTrue(h33After >= 1ULL, f"unpaused 65 ms stall must record hitches_33ms >= 1 (got {{h33After}}, max={{maxAfter}} ms)");
		Expect.isTrue(maxAfter >= 45.0, f"unpaused 65 ms stall must record max_hitch_ms >= 45 ms (got {{maxAfter}} ms)");
		Expect.isTrue(stallsAfter >= 1, f"unpaused 65 ms stall must record UIWatchdog stall >= 1 (got {{stallsAfter}})");
		self.passed = true;
		GUI.requestQuit();
	}}
}}

int main() {{
	GUI.initialize();
	var win = GUI.createWindow("Watchdog Pause Verification", 320.0, 200.0);
	var root = GUI.createContainer();
	var label = GUI.createLabel("Paused Capture");
	root.attach(label);
	win.attachRoot(root);
	label.arrange(16.0, 16.0, 200.0, 24.0);
	win.show();

	var provider = SlowCaptureProvider();
	UIAppDriver.setCaptureProvider(provider);
	Expect.isTrue(UITelemetry.start(), "telemetry watchdog started");
	UIWatchdog.setBudgetMillis(20.0, false);

	var work = PauseVerificationWork("{shot_path.as_posix()}", provider);
	GUI.postAfter(0.03, work);
	GUI.run();

	UIAppDriver.setCaptureProvider(null);
	UIWatchdog.setBudgetMillis(0.0, false);
	UITelemetry.stop();
	win.close();
	GUI.close();
	Expect.isTrue(work.passed, "watchdog pause verification completed");
	print("PASS_WATCHDOG_PAUSE_SCREENSHOT\\n");
	return 0;
}}
"""
    source, _sdk, _triple = native_project
    root = source.parent.parent
    source.write_text(source_code, encoding="utf-8")
    plan = root / "WatchdogPause.link.json"
    compiled = native_compile(source, plan_path=plan)
    assert compiled.successful, (compiled.failure, [str(d) for d in compiled.diagnostics])
    generated = root / "WatchdogPause.c"
    generated.write_text(compiled.c_source, encoding="utf-8")

    def runner(command, **kwargs):
        flags = ["-O2"] if Path(command[0]).name in {"clang", "clang++"} else []
        return subprocess.run([command[0], *flags, *command[1:]], env=apple_environment(), **kwargs)

    executable = root / "watchdog_pause_app"
    NativePlanBuilder(runner=runner).build(
        plan_path=plan,
        generated_c=generated,
        output=executable,
        cc="/usr/bin/clang",
        cxx="/usr/bin/clang++",
    )
    env = apple_environment()
    env["BTRC_GUI_BACKGROUND"] = "1"
    env["BTRC_DRIVER_SOCK"] = str(sock_path)
    try:
        proc = subprocess.run([str(executable)], env=env, capture_output=True, text=True, check=False, timeout=30)
    finally:
        if sock_path.exists():
            sock_path.unlink()
    assert proc.returncode == 0, f"stdout={proc.stdout!r} stderr={proc.stderr!r}"
    assert "PASS_WATCHDOG_PAUSE_SCREENSHOT" in proc.stdout
    reply = json.loads(next(line for line in proc.stdout.splitlines() if line.startswith("{")))
    width, height, rgba = decode_png_rgba(shot_path)
    assert (width, height) == (reply["width"], reply["height"])
    assert len(set(rgba[::4])) > 1, "the label should be visible against the window background"


@pytest.mark.macos_gui
def test_driver_quit_with_active_background_dispatch_and_controls_exits_cleanly(
    native_project, native_compile, tmp_path: Path
) -> None:
    """Prove UIAppDriver quit drains GUI.dispatchBackground workers before application teardown (#368)."""
    import socket
    import time

    source_code = """import Library.Core.Time.Timer;
import Library.Interop.Callback;
import Library.Testing.Expect;
import Library.UI.Native;
import Library.UI.Native.BackgroundDispatch;
import Library.UI.Native.IApplication;
import Library.UI.Native.IButton;
import Library.UI.Native.IGrid;
import Library.UI.Native.IPanel;
import Library.UI.Native.IScrollView;
import Library.UI.Native.ISegmentedControl;
import Library.UI.Native.ISwitch;
import Library.UI.Native.IWindow;

class WorkerChurnNode {
	public WorkerChurnNode? peer = null;
	public WorkerChurnNode() {}
}

class ChurnBackgroundWork implements IBackgroundWork {
	public ChurnBackgroundWork() {}

	public void run() {
		for (int round = 0; round < 40; round++) {
			for (int i = 0; i < 8; i++) {
				var a = WorkerChurnNode();
				var b = WorkerChurnNode();
				a.peer = b;
				b.peer = a;
			}
			Timer.sleepMillis(2);
		}
	}
}

class ChurnBackgroundDone implements IBackgroundCompletion {
	public ChurnBackgroundDone() {}
	@ui
	public void onComplete() {}
	@ui
	public void onError(string error) {}
}

class QuitTestHandlers implements IButtonAction, ISegmentedControlHandler, ISwitchHandler, IScrollControlEventHandler {
	public QuitTestHandlers() {}
	public void invoke() {}
	public void segmentSelected(int index) {}
	public void switchChanged(bool on) {}
	public void scrollEvent(ScrollControlEvent ev) {}
}

class KickBackgroundWork implements IApplicationWork {
	private CallbackScope _scope;
	public KickBackgroundWork(CallbackScope scope) { self._scope = scope; }

	public void run() {
		for (int i = 0; i < 6; i++) {
			GUI.dispatchBackground(ChurnBackgroundWork(), ChurnBackgroundDone(), self._scope);
		}
	}
}

int main() {
	GUI.initialize();
	var scope = CallbackScope();
	var handlers = QuitTestHandlers();
	var win = GUI.createWindow("Shutdown Lifecycle #368", 380.0, 260.0);
	var root = GUI.createPanel(RGBA(24, 24, 28, 255), 0.0);
	var grid = GUI.createGrid(2, 2, 4.0, 4.0);
	var scroll = GUI.createScrollView();
	var seg = GUI.createSegmentedControl(["Fit", "100%"], 0);
	var sw = GUI.createSwitch(false);
	var btn = GUI.createButton("Apply");

	seg.onCommit(handlers, scope);
	sw.onChange(handlers, scope);
	btn.onAction(handlers, scope);
	scroll.onOffsetChanged(handlers, scope);

	/* Exercise repeated create/close of segmented controls and switches. */
	for (int iter = 0; iter < 8; iter++) {
		var tmpSeg = GUI.createSegmentedControl(["A", "B"], 0);
		var tmpSw = GUI.createSwitch(true);
		var tmpReg1 = tmpSeg.onCommit(handlers, scope);
		var tmpReg2 = tmpSw.onChange(handlers, scope);
		Expect.isTrue(tmpReg1.cancel() == CALLBACK_CANCELLATION_COMPLETE);
		Expect.isTrue(tmpReg2.cancel() == CALLBACK_CANCELLATION_COMPLETE);
		Expect.isTrue(tmpSeg.close() == CALLBACK_CANCELLATION_COMPLETE);
		Expect.isTrue(tmpSeg.close() == CALLBACK_CANCELLATION_COMPLETE);
		Expect.isTrue(tmpSw.close() == CALLBACK_CANCELLATION_COMPLETE);
		Expect.isTrue(tmpSw.close() == CALLBACK_CANCELLATION_COMPLETE);
	}

	root.attach(grid);
	root.attach(scroll);
	root.attach(seg);
	root.attach(sw);
	root.attach(btn);
	win.attachRoot(root);
	win.show();

	GUI.post(KickBackgroundWork(scope));
	GUI.run();
	scope.cancel();
	scope.pollCompletion();
	GUI.close();
	print("PASS_DRIVER_QUIT_LIFECYCLE\\n");
	return 0;
}
"""
    source, _sdk, _triple = native_project
    root = source.parent.parent
    source.write_text(source_code, encoding="utf-8")
    plan = root / "DriverQuitLifecycle.link.json"
    compiled = native_compile(source, plan_path=plan)
    assert compiled.successful, (compiled.failure, [str(d) for d in compiled.diagnostics])
    generated = root / "DriverQuitLifecycle.c"
    generated.write_text(compiled.c_source, encoding="utf-8")

    def runner(command, **kwargs):
        flags = ["-O2"] if Path(command[0]).name in {"clang", "clang++"} else []
        return subprocess.run([command[0], *flags, *command[1:]], env=apple_environment(), **kwargs)

    executable = root / "driver_quit_lifecycle_app"
    NativePlanBuilder(runner=runner).build(
        plan_path=plan,
        generated_c=generated,
        output=executable,
        cc="/usr/bin/clang",
        cxx="/usr/bin/clang++",
    )

    for iteration in range(5):
        sock_path = Path(f"/tmp/btrc-q368-{os.getpid()}-{iteration}.sock")
        if sock_path.exists():
            sock_path.unlink()
        env = apple_environment()
        env["BTRC_GUI_BACKGROUND"] = "1"
        env["BTRC_DRIVER_SOCK"] = str(sock_path)
        proc = subprocess.Popen(
            [str(executable)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            deadline = time.monotonic() + 15.0
            while not sock_path.exists() and time.monotonic() < deadline:
                assert proc.poll() is None, f"iteration {iteration} exited early"
                time.sleep(0.01)
            assert sock_path.exists(), f"driver socket did not appear on iteration {iteration}"
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
                conn.settimeout(10.0)
                conn.connect(str(sock_path))
                conn.sendall(b'{"id":1,"method":"ping","params":{}}\n')
                ping_reply = conn.recv(4096).decode("utf-8", errors="replace")
                assert '"ok":true' in ping_reply, ping_reply
                time.sleep(0.02)
                conn.sendall(b'{"id":2,"method":"quit","params":{}}\n')
                quit_reply = conn.recv(4096).decode("utf-8", errors="replace")
                assert '"ok":true' in quit_reply, quit_reply
            stdout, stderr = proc.communicate(timeout=20)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            if sock_path.exists():
                sock_path.unlink()
        assert proc.returncode == 0, f"iter={iteration} rc={proc.returncode} stdout={stdout!r} stderr={stderr!r}"
        assert "PASS_DRIVER_QUIT_LIFECYCLE" in stdout
        assert "Callback scope" not in stderr
