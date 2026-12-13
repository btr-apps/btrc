"""BTRC-level runtime and cross-target build checks for Library.System.Power."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.python.abi.generated import TARGET_ROWS
from src.compiler.python.frontend.packages import PackageTarget
from src.runtime.link_plan.native_plan import NativePlanBuilder, TargetToolchain
from tests.harness.runner import TargetEnvironment

ROOT = Path(__file__).resolve().parents[3]
COMPILE_TIMEOUT = 240
RUN_TIMEOUT = 60

POWER_STDLIB_CHECK = """\
import Library.System.Power;

class CounterHandler implements IPowerEventHandler {
    public int seen = 0;
    public CounterHandler() {}
    public void onPowerEvent(PowerEvent event) { self.seen++; }
}

int main() {
    bool emptyRejected = false;
    try {
        WakeLock bad = WakeLock(WAKE_LOCK_SYSTEM, "");
        bad.close();
    } catch (string error) {
        emptyRejected = error.contains("reason");
    }
    if (!emptyRejected) { return 1; }

    if (WakeLock.isSupported(WAKE_LOCK_SYSTEM)) {
        WakeLock lock = WakeLock(WAKE_LOCK_SYSTEM, "btrc stdlib power check");
        if (!lock.isHeld() || lock.kind() != WAKE_LOCK_SYSTEM || lock.reason() != "btrc stdlib power check") { return 2; }
        lock.close();
        lock.close();
        if (lock.isHeld()) { return 3; }
    }

    var handler = CounterHandler();
    PowerSubscription sub = Power.onPowerEvent(handler);
    if (!sub.isOpen()) { return 4; }
    int count = sub.dispatch();
    if (count < 0) { return 5; }
    sub.close();
    sub.close();
    if (sub.isOpen()) { return 6; }

    int pct = Power.batteryPercent();
    if (pct < -1 || pct > 100) { return 7; }
    PowerSource src = Power.source();
    if (src != POWER_SOURCE_UNKNOWN && src != POWER_SOURCE_EXTERNAL && src != POWER_SOURCE_BATTERY) { return 8; }
    bool sleepReported = Power.reportsEvent(POWER_EVENT_SLEEP);
    bool wakeReported = Power.reportsEvent(POWER_EVENT_WAKE);
    if (sleepReported != wakeReported) { return 9; }

    print("PASS: stdlib System.Power");
    return 0;
}
"""


def _transpile(source: Path, output: Path, target_text: str) -> tuple[subprocess.CompletedProcess[str], Path]:
    plan = output.with_suffix(".json")
    env = {
        **os.environ,
        "BTRC_CACHE_DIR": str(output.parent / f"cache-{target_text}"),
        "BTRC_HOME": str(ROOT / "src"),
    }
    res = subprocess.run(
        [
            sys.executable,
            "-m",
            "src.compiler.python.main",
            str(source),
            "--strict-imports",
            "--target",
            target_text,
            "--emit-link-plan",
            str(plan),
            "--no-cache",
            "-o",
            str(output),
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=COMPILE_TIMEOUT,
    )
    return res, plan


def test_power_stdlib_runs_on_host(tmp_path: Path) -> None:
    source = tmp_path / "PowerCheck.btrc"
    source.write_text(POWER_STDLIB_CHECK, encoding="utf-8")
    target = PackageTarget.parse(None)
    target_text = f"{target.operating_system}-{target.architecture}"
    generated = tmp_path / "PowerCheck.c"
    res, plan_path = _transpile(source, generated, target_text)
    assert res.returncode == 0, res.stderr
    executable = tmp_path / "PowerCheck"
    cc = "/usr/bin/clang" if sys.platform == "darwin" else os.environ.get("CC", "cc")
    NativePlanBuilder().build(plan_path=plan_path, generated_c=generated, output=executable, cc=cc)
    ran = subprocess.run([str(executable)], capture_output=True, text=True, timeout=RUN_TIMEOUT)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert ran.stdout == "PASS: stdlib System.Power\n"


def test_power_cross_targets_build_cleanly(tmp_path: Path) -> None:
    source = tmp_path / "PowerCross.btrc"
    source.write_text(POWER_STDLIB_CHECK, encoding="utf-8")

    # Web provider transpiles cleanly when Emscripten is available.
    if shutil.which("emcc"):
        web_row = next(row for row in TARGET_ROWS if row.label == "web-wasm32")
        with TargetEnvironment(web_row, TargetToolchain(web_row), tmp_path / "web-target").applied():
            res, _plan = _transpile(source, tmp_path / "PowerWeb.c", "web-wasm32")
            assert res.returncode == 0, res.stderr

    # Linux D-Bus provider transpiles cleanly on Linux hosts.
    if sys.platform.startswith("linux"):
        linux_row = next(row for row in TARGET_ROWS if row.label == "linux-x86_64")
        with TargetEnvironment(linux_row, TargetToolchain(linux_row), tmp_path / "linux-target").applied():
            res, _plan = _transpile(source, tmp_path / "PowerLinux.c", "linux-x86_64")
            assert res.returncode == 0, res.stderr

    # Windows provider transpiles and links cleanly under strict C11.
    windows_row = next(row for row in TARGET_ROWS if row.label == "windows-x86_64")
    with TargetEnvironment(windows_row, TargetToolchain(windows_row), tmp_path / "win-target").applied():
        res, plan_path = _transpile(source, tmp_path / "PowerWin.c", "windows-x86_64")
        assert res.returncode == 0, res.stderr
        if not shutil.which("zig"):
            pytest.skip("zig unavailable for Windows build")
        output = tmp_path / "PowerWin.exe"
        NativePlanBuilder().build(
            plan_path=plan_path,
            generated_c=tmp_path / "PowerWin.c",
            output=output,
            cc=["zig", "cc", "-target", "x86_64-windows-gnu"],
        )
        assert output.is_file()
