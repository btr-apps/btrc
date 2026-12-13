"""The media cache under forced eviction, invalidation and concurrent reads."""

import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.python.frontend.packages import NativeLinkPlan, PackageTarget
from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.unit.python.test_network_runtime import _transpile

ROOT = Path(__file__).resolve().parents[3]
LIBRARY = ROOT / "src/stdlib"
PACKAGE = LIBRARY / "Media/Transport"
PROBE = ROOT / "tests/native/audio/StreamingCache.c"


@pytest.mark.parametrize("cc", ["gcc", "clang"])
def test_streaming_cache_native(tmp_path: Path, cc: str) -> None:
    plan = NativeLinkPlan.empty(PackageTarget.parse(None)).with_stdlib(
        str(LIBRARY), [str(PACKAGE / "StreamingCache.btrc")]
    )
    sources = [unit["path"] for unit in plan.as_dict()["units"]]
    executable = tmp_path / "stream"
    flags = ["-std=c11", "-pedantic-errors", "-O2", "-Wall", "-Wextra", "-Werror", "-pthread", "-I", PACKAGE / "Native"]
    subprocess.run([cc, *flags, PROBE, *sources, "-o", executable, "-lm"], check=True, timeout=90)
    run = subprocess.run([executable], cwd=tmp_path, check=True, capture_output=True, text=True, timeout=60)
    assert run.stdout == "PASS\n"


def test_streaming_pcm_on_scheduler(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    source = PROBE.with_name("StreamPlayback.btrc")
    generated = tmp_path / f"stream-{compiler}.c"
    plan = _transpile(compiler, source, generated, request)
    if compiler == "btrc":
        reference = tmp_path / "reference.c"
        reference_plan = _transpile("python", source, reference, request)
        assert generated.read_bytes() == reference.read_bytes()
        assert plan.read_bytes() == reference_plan.read_bytes()
    executable = tmp_path / "play"
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=executable)
    (tmp_path / "take.bin").write_bytes(b"PCM!" + bytes([0, 128, 192]) * 64)
    run = subprocess.run([executable], cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout == "PASS\n"


@pytest.mark.skipif(sys.platform != "linux", reason="uses the Linux linker's --wrap option")
def test_streaming_planner_join_failure(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    generated = tmp_path / f"close-{compiler}.c"
    source = PROBE.with_name("StreamClose.btrc")
    plan = _transpile(compiler, source, generated, request)
    if compiler == "btrc":
        reference = tmp_path / "reference.c"
        reference_plan = _transpile("python", source, reference, request)
        assert generated.read_bytes() == reference.read_bytes()
        assert plan.read_bytes() == reference_plan.read_bytes()
    hook = tmp_path / "join.o"
    strict = ["-std=c11", "-pedantic-errors", "-Wall", "-Wextra", "-Werror"]
    subprocess.run(
        ["cc", *strict, "-c", source.with_suffix(".c"), "-o", hook],
        check=True,
        timeout=60,
    )
    executable = tmp_path / "close"
    flags = ("-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-fno-omit-frame-pointer")
    NativePlanBuilder().build(
        plan_path=plan,
        generated_c=generated,
        output=executable,
        compile_flags=flags,
        link_flags=(*flags, str(hook), "-Wl,--wrap=pthread_join"),
    )
    ran = subprocess.run([executable], cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert ran.returncode == 0, (ran.returncode, ran.stdout, ran.stderr)
    assert ran.stdout == "PASS\n"
    assert ran.stderr == ""
