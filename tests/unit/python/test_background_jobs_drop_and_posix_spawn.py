"""Regression tests for btrc#298 (BackgroundJobExecutor.__del__ ARC crash) and btrc#296 (_DARWIN_C_SOURCE)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.python.frontend.packages import PackageTarget
from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.harness.native import ProviderSources

ROOT = Path(__file__).resolve().parents[3]
COMPILE_TIMEOUT = 180
RUN_TIMEOUT = 60

DROP_EXECUTOR_CHECK = """\
import Library.System.Concurrency;

class NoopWork extends BackgroundJobWork {
    public int value;
    public NoopWork(int value) { self.value = value; }
}

BackgroundJobCompletionKind runNoop(BackgroundJobWork work, BackgroundJobCancellation cancel) {
    if (cancel.requested()) { return BACKGROUND_JOB_CANCELLED; }
    NoopWork item = (NoopWork)work;
    item.value += 1;
    return BACKGROUND_JOB_COMPLETED;
}

bool dropIdleExecutor() {
    BackgroundJobsOpen opened = BackgroundJobExecutor.open(1, 4);
    if (opened.kind != BACKGROUND_JOBS_OPENED || opened.executor == null) { return false; }
    /* Deliberately drop without calling close(): __del__ must join workers without retaining onto self. */
    return true;
}

bool dropBusyExecutorWithUnclaimedWork() {
    BackgroundJobsOpen opened = BackgroundJobExecutor.open(1, 4);
    if (opened.kind != BACKGROUND_JOBS_OPENED || opened.executor == null) { return false; }
    BackgroundJobExecutor executor = opened.executor;
    BackgroundJobSubmit submitted = executor.submit(BackgroundJobGeneration(1ULL), NoopWork(41), runNoop);
    if (submitted.kind != BACKGROUND_JOB_SUBMITTED) { return false; }
    /* Deliberately drop without claiming completion or calling close(). */
    return true;
}

bool explicitCloseRetainsFinalClose() {
    BackgroundJobsOpen opened = BackgroundJobExecutor.open(1, 4);
    if (opened.kind != BACKGROUND_JOBS_OPENED || opened.executor == null) { return false; }
    BackgroundJobExecutor executor = opened.executor;
    BackgroundJobsClose closed = executor.close(BACKGROUND_JOBS_DRAIN);
    if (closed.kind != BACKGROUND_JOBS_CLOSED) { return false; }
    BackgroundJobsClose? polled = executor.pollClose(BACKGROUND_JOBS_DRAIN);
    if (polled == null || polled.kind != BACKGROUND_JOBS_CLOSED) { return false; }
    BackgroundJobsClose again = executor.close(BACKGROUND_JOBS_DRAIN);
    if (again.kind != BACKGROUND_JOBS_CLOSE_ALREADY_CLOSED) { return false; }
    return true;
}

int main() {
    if (!dropIdleExecutor()) { return 1; }
    if (!dropBusyExecutorWithUnclaimedWork()) { return 2; }
    if (!explicitCloseRetainsFinalClose()) { return 3; }
    print("PASS: BackgroundJobExecutor drop without close");
    return 0;
}
"""


def _transpile(source: Path, output: Path) -> Path:
    target = PackageTarget.parse(None)
    target_text = f"{target.operating_system}-{target.architecture}"
    plan = output.with_suffix(".json")
    env = {
        **os.environ,
        "BTRC_CACHE_DIR": str(output.parent / "cache"),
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
    assert res.returncode == 0, res.stderr
    return plan


def _plain_macos_env() -> dict[str, str]:
    env = dict(os.environ)
    if sys.platform == "darwin":
        env.pop("DEVELOPER_DIR", None)
        env.pop("SDKROOT", None)
    return env


@pytest.mark.parametrize("c_compiler,sanitized", [("gcc", False), ("clang", False), ("clang", True)])
def test_background_job_executor_drop_without_close(c_compiler: str, sanitized: bool, tmp_path: Path) -> None:
    source = tmp_path / "DropExecutorCheck.btrc"
    source.write_text(DROP_EXECUTOR_CHECK, encoding="utf-8")
    generated = tmp_path / "DropExecutorCheck.c"
    plan_path = _transpile(source, generated)
    executable = tmp_path / "DropExecutorCheck"

    cc = c_compiler
    compile_flags: tuple[str, ...] = ()
    link_flags: tuple[str, ...] = ()
    if sanitized and sys.platform == "darwin":
        cc = "/usr/bin/clang"
        compile_flags = ("-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-fno-omit-frame-pointer")
        link_flags = compile_flags
    elif sanitized:
        compile_flags = ("-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-fno-omit-frame-pointer")
        link_flags = compile_flags

    if sanitized and sys.platform == "darwin":
        saved_dev = os.environ.pop("DEVELOPER_DIR", None)
        saved_sdk = os.environ.pop("SDKROOT", None)
        try:
            NativePlanBuilder().build(
                plan_path=plan_path,
                generated_c=generated,
                output=executable,
                cc=cc,
                compile_flags=compile_flags,
                link_flags=link_flags,
            )
        finally:
            if saved_dev is not None:
                os.environ["DEVELOPER_DIR"] = saved_dev
            if saved_sdk is not None:
                os.environ["SDKROOT"] = saved_sdk
    else:
        NativePlanBuilder().build(
            plan_path=plan_path,
            generated_c=generated,
            output=executable,
            cc=cc,
            compile_flags=compile_flags,
            link_flags=link_flags,
        )

    ran = subprocess.run(
        [str(executable)],
        capture_output=True,
        text=True,
        timeout=RUN_TIMEOUT,
        env=_plain_macos_env(),
    )
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert ran.stdout == "PASS: BackgroundJobExecutor drop without close\n"
    assert ran.stderr == ""


@pytest.mark.skipif(sys.platform != "darwin", reason="tests macOS _DARWIN_C_SOURCE guard under -D_POSIX_C_SOURCE")
@pytest.mark.parametrize(
    "module",
    [
        "System/Process/DetachedProcess.btrc",
        "System/IPC/ShmRingBuffer.btrc",
        "Media/Realtime/RealtimeWorkerPool.btrc",
        "Net/IPC/LocalSession.btrc",
    ],
)
def test_apple_stdlib_c_units_compile_under_posix_c_source(module: str, tmp_path: Path) -> None:
    sources = [path for path in ProviderSources.of("macos-aarch64", module).sources if path.suffix == ".c"]
    assert sources, f"expected macOS C provider sources for {module}"
    for index, source in enumerate(sources):
        obj = tmp_path / f"unit-{index}.o"
        res = subprocess.run(
            [
                "clang",
                "-std=c11",
                "-pedantic-errors",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-D_POSIX_C_SOURCE=200809L",
                "-c",
                str(source),
                "-o",
                str(obj),
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert res.returncode == 0, f"{source}: {res.stderr}"
        assert obj.is_file()
