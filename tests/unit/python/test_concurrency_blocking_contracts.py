"""Regression tests for btrc#281 (BackgroundJobExecutor) and btrc#282 (ParallelWork)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from src.runtime.link_plan.native_plan import NativePlanBuilder

ROOT = Path(__file__).resolve().parents[3]


def _cc() -> str:
    return "/usr/bin/clang" if sys.platform == "darwin" else os.environ.get("CC", "cc")


def _compile_btrc(source: Path, output_c: Path, plan_path: Path | None = None) -> subprocess.CompletedProcess[str]:
    cmd = [
        sys.executable,
        "-m",
        "src.compiler.python.main",
        "--strict-imports",
        "--no-cache",
        str(source),
        "-o",
        str(output_c),
    ]
    if plan_path is not None:
        cmd.extend(["--emit-link-plan", str(plan_path)])
    env = {**os.environ, "BTRC_HOME": str(ROOT / "src")}
    return subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, timeout=180)


def test_background_jobs_open_invalid_and_blocking_finalizer(tmp_path: Path) -> None:
    """btrc#281: BackgroundJobsOpen.Invalid exists and IBackgroundJobFinalizer.finalizeWorker allows @blocking(io)."""
    source = tmp_path / "BackgroundFinalizerCheck.btrc"
    source.write_text(
        """
import Library.Core.Time.Timer;
import Library.System.Concurrency;
import Library.System.FileSystem;

class BlockingFinalizer implements IBackgroundJobFinalizer {
    public Atomic<int> finalized;

    public BlockingFinalizer() { self.finalized.init(0); }

    @blocking(io)
    public void finalizeWorker() {
        bool exists = FileSystem.exists("/nonexistent-btrc-281-probe");
        Timer.sleepMillis(1);
        self.finalized.store(exists ? 2 : 1, MemoryOrder.RELEASE);
    }
}

class IoFinalizer implements IBackgroundJobFinalizer {
    public Atomic<int> ran;

    public IoFinalizer() { self.ran.init(0); }

    public void finalizeWorker() {
        bool exists = FileSystem.exists("/nonexistent-btrc-281-io");
        self.ran.store(exists ? 2 : 1, MemoryOrder.RELEASE);
    }
}

int main() {
    BackgroundJobsOpen invalid = BackgroundJobsOpen.Invalid("missing finalizer");
    if (invalid.kind != BACKGROUND_JOBS_OPEN_INVALID) { return 1; }
    if ((int)invalid.kind != 1) { return 2; }
    if (invalid.executor != null) { return 3; }
    if (invalid.error != "missing finalizer") { return 4; }

    BlockingFinalizer fin = BlockingFinalizer();
    BackgroundJobsOpen opened = BackgroundJobExecutor.openSingleWorker(2, fin);
    if (opened.kind != BACKGROUND_JOBS_OPENED || opened.executor == null) { return 5; }
    BackgroundJobsClose closed = opened.executor.close(BACKGROUND_JOBS_DRAIN);
    if (closed.kind != BACKGROUND_JOBS_CLOSED) { return 6; }
    if (fin.finalized.load(MemoryOrder.ACQUIRE) != 1) { return 7; }

    IoFinalizer ioFin = IoFinalizer();
    BackgroundJobsOpen opened2 = BackgroundJobExecutor.openSingleWorker(2, ioFin);
    if (opened2.kind != BACKGROUND_JOBS_OPENED || opened2.executor == null) { return 8; }
    if (opened2.executor.close(BACKGROUND_JOBS_DRAIN).kind != BACKGROUND_JOBS_CLOSED) { return 9; }
    if (ioFin.ran.load(MemoryOrder.ACQUIRE) != 1) { return 10; }
    return 0;
}
""",
        encoding="utf-8",
    )
    out_c = tmp_path / "BackgroundFinalizerCheck.c"
    plan = tmp_path / "BackgroundFinalizerCheck.json"
    binary = tmp_path / "BackgroundFinalizerCheck"
    compiled = _compile_btrc(source, out_c, plan)
    assert compiled.returncode == 0, compiled.stderr
    NativePlanBuilder().build(plan_path=plan, generated_c=out_c, output=binary, cc=_cc())
    ran = subprocess.run([str(binary)], capture_output=True, text=True, timeout=60)
    assert ran.returncode == 0, ran.stdout + ran.stderr


def test_parallel_work_allows_blocking_compute_and_rejects_ui_root(tmp_path: Path) -> None:
    """btrc#282: IParallelWork.run declares @blocking(compute), allowing JPEG.decode and blocking @ui callers."""
    source = tmp_path / "ParallelComputeCheck.btrc"
    source.write_text(
        """
import Library.Core.Bytes;
import Library.Media.Image;
import Library.Media.Image.JPEG;
import Library.System.Concurrency.Parallel;

class ComputeDecodeWork implements IParallelWork {
    public int handled[8];

    public ComputeDecodeWork() {
        for (int i = 0; i < 8; i++) { self.handled[i] = 0; }
    }

    public void run(int index) {
        Bytes empty = Bytes();
        try {
            Image img = JPEG.decode(empty, 64);
            self.handled[index] = img.width + 1;
        } catch (string error) {
            self.handled[index] = error.length > 0 ? 1 : 0;
        }
    }
}

int main() {
    ComputeDecodeWork work = ComputeDecodeWork();
    Parallel.forRange(8, ParallelBudget.cores(2), work);
    for (int i = 0; i < 8; i++) {
        if (work.handled[i] != 1) { return i + 1; }
    }
    return 0;
}
""",
        encoding="utf-8",
    )
    out_c = tmp_path / "ParallelComputeCheck.c"
    plan = tmp_path / "ParallelComputeCheck.json"
    binary = tmp_path / "ParallelComputeCheck"
    compiled = _compile_btrc(source, out_c, plan)
    assert compiled.returncode == 0, compiled.stderr
    NativePlanBuilder().build(plan_path=plan, generated_c=out_c, output=binary, cc=_cc())
    ran = subprocess.run([str(binary)], capture_output=True, text=True, timeout=60)
    assert ran.returncode == 0, ran.stdout + ran.stderr

    ui_bad = tmp_path / "UiParallelBad.btrc"
    ui_bad.write_text(
        """
import Library.System.Concurrency.Parallel;

class TinyWork implements IParallelWork {
    public TinyWork() {}
    public void run(int index) {
        if (index < 0) { return; }
    }
}

@ui
void drawFrame() {
    Parallel.forRange(4, ParallelBudget.cores(2), TinyWork());
}

int main() {
    drawFrame();
    return 0;
}
""",
        encoding="utf-8",
    )
    ui_out = tmp_path / "UiParallelBad.c"
    rejected = _compile_btrc(ui_bad, ui_out)
    assert rejected.returncode != 0
    assert "heavy_compute" in rejected.stderr or "compute" in rejected.stderr, rejected.stderr
