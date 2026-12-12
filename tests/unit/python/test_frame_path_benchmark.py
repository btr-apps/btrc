"""A missing measurement or an empty frame must not pass the window gate."""

from __future__ import annotations

import pytest

from tests.benchmarks.frame.run_frame_path import scene_issues, window_issues

REPORT = (
    "draws=1 instances=10000 frames=600 fps=120.0 cpu_ns=43012 gpu_ns=19453 gpu_samples=597 present=vsync elapsed=5.0"
)
SNAPSHOT = {
    "frames_presented": 600,
    "display_refresh_hz": 120.0,
    "display_refresh_reported": True,
    "dropped_vsyncs": 0,
    "gpu_exec_samples": 600,
    "gpu_errors": 0,
}


def test_display_requires_live_samples_and_a_complete_scene() -> None:
    assert not window_issues("text", REPORT, SNAPSHOT, True)
    for key in SNAPSHOT:
        missing = SNAPSHOT.copy()
        del missing[key]
        assert window_issues("text", REPORT, missing, True)
    assert window_issues("text", REPORT.replace("instances=10000", "instances=0"), SNAPSHOT, True)
    assert window_issues("text", REPORT.replace("gpu_samples=597", "gpu_samples=0"), SNAPSHOT, True)
    assert window_issues("text", REPORT.replace("frames=600", "frames=540"), SNAPSHOT, True)
    assert window_issues("text", REPORT.replace("present=vsync", "present=unknown"), SNAPSHOT, True)
    assert window_issues("text", REPORT.replace("gpu_ns=19453", ""), SNAPSHOT, True)


@pytest.mark.parametrize(
    "bad_counter",
    [
        {"frames_presented": 0},
        {"frames_presented": 300},
        {"display_refresh_reported": False},
        {"display_refresh_hz": 90.0},
        {"dropped_vsyncs": 1},
        {"gpu_errors": 1},
        {"gpu_exec_samples": 0},
    ],
)
def test_paced_rejects_unqualified_display(bad_counter: dict) -> None:
    assert window_issues("text", REPORT, SNAPSHOT | bad_counter, True)


def test_uncapped_requires_negotiated_mode_and_rate() -> None:
    fast = REPORT.replace("fps=120.0", "fps=500.0").replace("frames=600", "frames=2500")
    assert window_issues("text", fast, SNAPSHOT, False)
    for mode in ("mailbox", "immediate"):
        active = fast.replace("vsync", mode)
        assert not window_issues("text", active, SNAPSHOT, False)
        assert window_issues("text", active.replace("fps=500.0", "fps=499.9"), SNAPSHOT, False)


def test_only_the_clear_scene_accepts_no_draws() -> None:
    assert not scene_issues("empty", 0, 0)
    for name in ("text", "text-live", "sprites", "sprites-live", "image"):
        assert scene_issues(name, 0, 0)
    assert not scene_issues("sprites-live", 1, 1000)
    assert not scene_issues("image", 1, 1)
