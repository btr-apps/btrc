"""GPUDevice.prepareAsync and persistent binary pipeline cache tests (btrc#343)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.harness.native import ProviderSources
from tests.harness.toolchains import C_COMPILE_TIMEOUT, RUN_TIMEOUT
from tests.unit.python.gpu_library_fixtures import FRONTENDS, SKIP_STATUS, GpuLibraryProgram
from tests.unit.python.test_native_shm_ring import _plain_environment

ROOT = Path(__file__).resolve().parents[3]
GPU = ROOT / "src" / "runtime" / "gpu"
NATIVE = ROOT / "tests" / "native" / "gpu"
RECORDING = NATIVE / "recording"
STDLIB_GPU = ROOT / "src" / "stdlib" / "GPU"


@pytest.mark.skipif(sys.platform == "win32", reason="the recording GPU driver waits on POSIX threads")
@pytest.mark.parametrize("frontend", FRONTENDS)
def test_render_preparation_retires_without_waiting_for_the_compiler(frontend: str, tmp_path: Path, request) -> None:
    program = GpuLibraryProgram.create("RenderPreparation", tmp_path, fake=True)
    assert program.run(frontend, request).strip() == "render preparation passed"


def _run_with_cache(
    executable: Path,
    cache_dir: Path,
    *,
    cache_key: str | None = None,
    max_bytes: int | None = None,
) -> dict[str, str]:
    env = {
        **os.environ,
        "BTRC_GPU_PIPELINE_CACHE": "1",
        "BTRC_GPU_PIPELINE_CACHE_DIR": str(cache_dir),
    }
    if cache_key is not None:
        env["BTRC_GPU_PIPELINE_CACHE_KEY"] = cache_key
    else:
        env.pop("BTRC_GPU_PIPELINE_CACHE_KEY", None)
    if max_bytes is not None:
        env["BTRC_GPU_PIPELINE_CACHE_MAX_BYTES"] = str(max_bytes)
    else:
        env.pop("BTRC_GPU_PIPELINE_CACHE_MAX_BYTES", None)
    ran = subprocess.run([str(executable)], env=env, capture_output=True, text=True, check=False, timeout=RUN_TIMEOUT)
    if ran.returncode == SKIP_STATUS:
        reasons = [line[len("SKIP: ") :] for line in ran.stdout.splitlines() if line.startswith("SKIP: ")]
        pytest.skip(reasons[0] if reasons else "requires a GPU device")
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert "PASS: prepare async cache" in ran.stdout.splitlines(), ran.stdout
    return GpuLibraryProgram.values(ran.stdout)


def _cache_files(cache_dir: Path) -> list[Path]:
    return sorted(p for p in cache_dir.rglob("*") if p.is_file() and not p.name.endswith(".tmp"))


@pytest.mark.parametrize("frontend", FRONTENDS)
def test_prepare_async_and_persistent_binary_cache(
    frontend: str, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """prepareAsync returns non-blockingly (<1ms), warms cache, persists binary archive, and recovers from corruption."""
    program = GpuLibraryProgram.create("PrepareAsyncCache", tmp_path, fake=False)
    generated, plan = program.transpile(frontend, request)
    executable = program.root / f"PrepareAsyncCache-{frontend}"
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=executable, cc=os.environ.get("CC", "cc"))

    cache_dir = tmp_path / f"pipeline-cache-{frontend}"

    # 1. Cold run: prepareAsync must return quickly without blocking on compilation and persist a binary cache file.
    cold = _run_with_cache(executable, cache_dir)
    assert cold["prepared"] == "true"
    assert cold["values_ok"] == "true"
    # Allow generous CI margin on the first thread spawn while still catching any synchronous shader compile (>15ms).
    assert float(cold["async_ms"]) < 10.0, cold
    assert float(cold["warm_ms"]) < 1.0, cold

    cache_files = _cache_files(cache_dir)
    assert cache_files, f"expected persisted pipeline cache file under {cache_dir}"
    initial_sizes = {p: p.stat().st_size for p in cache_files}
    assert all(size > 0 for size in initial_sizes.values()), initial_sizes

    # 2. Warm run across a second GPUDevice open: reloads persisted binary cache cleanly.
    warm = _run_with_cache(executable, cache_dir)
    assert warm["prepared"] == "true"
    assert warm["values_ok"] == "true"
    assert float(warm["async_ms"]) < 10.0, warm
    assert float(warm["warm_ms"]) < 1.0, warm

    # 3. Corrupt cache recovery: invalid bytes on disk must be silently ignored and replaced with a valid cache.
    for path in cache_files:
        path.write_bytes(b"corrupt-btrc-pipeline-cache-bytes")
    recovered = _run_with_cache(executable, cache_dir)
    assert recovered["prepared"] == "true"
    assert recovered["values_ok"] == "true"
    rebuilt_files = _cache_files(cache_dir)
    assert rebuilt_files
    assert all(p.read_bytes() != b"corrupt-btrc-pipeline-cache-bytes" for p in rebuilt_files)

    # 4. Per-application cache key isolation: two distinct keys never share one archive file.
    isolated_dir = tmp_path / f"pipeline-cache-keys-{frontend}"
    alpha = _run_with_cache(executable, isolated_dir, cache_key="app-alpha")
    assert alpha["prepared"] == "true" and alpha["values_ok"] == "true"
    alpha_files = set(_cache_files(isolated_dir))
    assert len(alpha_files) >= 1

    beta = _run_with_cache(executable, isolated_dir, cache_key="app-beta")
    assert beta["prepared"] == "true" and beta["values_ok"] == "true"
    all_key_files = set(_cache_files(isolated_dir))
    beta_files = all_key_files - alpha_files
    assert beta_files, f"expected distinct cache files for app-alpha vs app-beta; got {sorted(all_key_files)}"

    # 5. Oversized archive cap: a stale file exceeding BTRC_GPU_PIPELINE_CACHE_MAX_BYTES is discarded
    #    and replaced cleanly rather than mapped into RSS, and a tiny cap prevents persisting oversized blobs.
    cap_bytes = max(max(initial_sizes.values()) * 2, 128 * 1024)
    oversized_bytes = cap_bytes + 65536
    target = next(iter(alpha_files))
    target.write_bytes(b"X" * oversized_bytes)
    assert target.stat().st_size == oversized_bytes

    replaced = _run_with_cache(executable, isolated_dir, cache_key="app-alpha", max_bytes=cap_bytes)
    assert replaced["prepared"] == "true" and replaced["values_ok"] == "true"
    assert target.is_file()
    assert 0 < target.stat().st_size <= cap_bytes

    tiny_dir = tmp_path / f"pipeline-cache-tiny-cap-{frontend}"
    tiny = _run_with_cache(executable, tiny_dir, cache_key="app-tiny", max_bytes=16)
    assert tiny["prepared"] == "true" and tiny["values_ok"] == "true"
    assert _cache_files(tiny_dir) == [], (
        f"expected oversized archive not to be written under 16B cap: {_cache_files(tiny_dir)}"
    )


@pytest.mark.skipif(sys.platform == "win32", reason="sanitizer concurrency probe requires POSIX threads")
@pytest.mark.parametrize("sanitizer", ["address,undefined", "thread"])
def test_prepare_async_sanitizer_concurrency(sanitizer: str, tmp_path: Path) -> None:
    """Stress concurrent prepare_async, prepare, is_prepared, dispatch, and close under ASan/UBSan and TSan."""
    clang = "/usr/bin/clang" if sys.platform == "darwin" else shutil.which("clang")
    if clang is None or not Path(clang).exists():
        pytest.skip("clang not available")

    probe = tmp_path / "prepare_async_stress.c"
    probe.write_text(
        """
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

#include "btrc_gpu_driver.h"
#include "fake_driver.h"

static const unsigned char kMsl[] = "kernel void k() {}";
static const BtrcGpuShaderPayload kPayload = {
    .format = BTRC_GPU_PAYLOAD_MSL_SOURCE,
    .data = kMsl,
    .size = sizeof kMsl,
    .entry = "k",
};
static BtrcGpuShaderDescriptor gShaders[12];

static void init_shader(BtrcGpuShaderDescriptor* s, const char* name) {
    memset(s, 0, sizeof *s);
    s->abi = BTRC_GPU_DRIVER_ABI;
    s->stage = BTRC_GPU_STAGE_COMPUTE;
    s->name = name;
    s->payloads = &kPayload;
    s->payloadCount = 1u;
    s->dispatchShape = BTRC_GPU_DISPATCH_GROUPS;
    s->workgroupSize[0] = 1u;
    s->workgroupSize[1] = 1u;
    s->workgroupSize[2] = 1u;
    s->uniformSize = 16u;
}

typedef struct WorkerArgs {
    BtrcGpuDevice* device;
    uint32_t offset;
} WorkerArgs;

static void* prep_thread(void* arg) {
    WorkerArgs* w = (WorkerArgs*)arg;
    BtrcGpuError err = {0};
    for (uint32_t i = 0u; i < 8u; i++) {
        uint32_t idx = (w->offset + i) % 8u;
        assert(btrc_gpu_device_prepare_async(w->device, &gShaders[idx], &err));
        (void)btrc_gpu_device_is_prepared(w->device, &gShaders[idx]);
    }
    for (uint32_t i = 0u; i < 8u; i++) {
        uint32_t idx = (w->offset + i) % 8u;
        assert(btrc_gpu_device_prepare(w->device, &gShaders[idx], &err));
        assert(btrc_gpu_device_is_prepared(w->device, &gShaders[idx]));
    }
    return NULL;
}

int main(void) {
    static const char* names[12] = {
        "s0", "s1", "s2", "s3", "s4", "s5", "s6", "s7", "q0", "q1", "q2", "q3"
    };
    for (uint32_t i = 0u; i < 12u; i++) { init_shader(&gShaders[i], names[i]); }

    btrc_gpu_fake_install();
    btrc_gpu_fake_set_pipeline_delay_ms(5u);

    BtrcGpuDeviceDescriptor dd;
    memset(&dd, 0, sizeof dd);
    dd.deviceIndex = -1;
    BtrcGpuError err = {0};
    BtrcGpuDevice* device = btrc_gpu_device_open(&dd, &err);
    assert(device != NULL);

    /* Concurrent prepare_async + is_prepared + prepare across 4 threads. */
    pthread_t threads[4];
    WorkerArgs args[4];
    for (uint32_t t = 0u; t < 4u; t++) {
        args[t].device = device;
        args[t].offset = t * 2u;
        assert(pthread_create(&threads[t], NULL, prep_thread, &args[t]) == 0);
    }
    for (uint32_t t = 0u; t < 4u; t++) { assert(pthread_join(threads[t], NULL) == 0); }

    /* Exactly 8 unique shaders compiled despite 4 threads racing on all 8. */
    assert(btrc_gpu_fake_call_count("compute_pipeline_create") == 8u);

    /* Enqueue 4 more slow shaders and close immediately to exercise shutdown teardown. */
    btrc_gpu_fake_set_pipeline_delay_ms(20u);
    for (uint32_t i = 8u; i < 12u; i++) {
        assert(btrc_gpu_device_prepare_async(device, &gShaders[i], &err));
    }
    btrc_gpu_device_close(device);
    assert(btrc_gpu_fake_call_count("pipeline_destroy") == btrc_gpu_fake_call_count("compute_pipeline_create"));
    printf("PASS sanitizer stress\\n");
    return 0;
}
""",
        encoding="utf-8",
    )

    fake_sources = ProviderSources.fixture(RECORDING, None, "Recording.btrc").sources
    front_sources = ProviderSources.of(None, "GPU/Driver.btrc").in_directory(STDLIB_GPU)
    binary = tmp_path / f"prepare_async_stress_{sanitizer.replace(',', '_')}"
    cmd = [
        clang,
        "-std=c11",
        "-pedantic-errors",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-g",
        "-O1",
        f"-fsanitize={sanitizer}",
        "-DBTRC_GPU_NO_PLATFORM_BACKENDS",
        f"-I{GPU}",
        f"-I{RECORDING}",
        str(probe),
        *map(str, fake_sources),
        *map(str, front_sources),
        "-pthread",
        "-o",
        str(binary),
    ]
    env = _plain_environment()
    built = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=C_COMPILE_TIMEOUT, env=env)
    assert built.returncode == 0, built.stderr
    ran = subprocess.run([str(binary)], capture_output=True, text=True, check=False, timeout=RUN_TIMEOUT, env=env)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert "PASS sanitizer stress" in ran.stdout


def test_pipeline_cache_default_dir_and_corpus_isolation(tmp_path: Path) -> None:
    """Windows default cache path lives under Cache\\btrc\\gpu-pipelines (never stateRoot) and corpus runs isolate cache."""
    from tests.harness.runner import TargetCorpusRunner

    header = (GPU / "btrc_gpu_cache.h").read_text(encoding="utf-8")
    assert r'"%s\\Cache\\btrc\\gpu-pipelines"' in header
    assert r'"%s\\btrc\\gpu-pipelines"' not in header

    request = TargetCorpusRunner.request_for("reference-gpu-GpuSmoke")
    assert request.env.get("BTRC_GPU_PIPELINE_CACHE") == "0"

    cc = "/usr/bin/clang" if sys.platform == "darwin" else (shutil.which("clang") or shutil.which("cc"))
    if cc is None or not Path(cc).exists():
        pytest.skip("C compiler not available")

    probe = tmp_path / "cache_dir_probe.c"
    probe.write_text(
        """
#if !defined(_WIN32)
#define _POSIX_C_SOURCE 200809L
#endif
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "btrc_gpu_cache.h"

int main(void) {
    char dir[1024];
    bool ok = btrc_gpu_cache_resolve_dir(dir, sizeof dir);
    printf("%d|%s\\n", ok ? 1 : 0, dir);
    return 0;
}
""",
        encoding="utf-8",
    )
    binary = tmp_path / ("cache_dir_probe.exe" if sys.platform == "win32" else "cache_dir_probe")
    built = subprocess.run(
        [cc, "-std=c11", "-pedantic-errors", "-Wall", "-Wextra", "-Werror", f"-I{GPU}", str(probe), "-o", str(binary)],
        capture_output=True,
        text=True,
        check=False,
        timeout=C_COMPILE_TIMEOUT,
        env=_plain_environment(),
    )
    assert built.returncode == 0, built.stderr

    fake_root = tmp_path / "fake-home"
    fake_root.mkdir()
    base_env = {**_plain_environment()}
    for var in ("BTRC_GPU_PIPELINE_CACHE", "BTRC_GPU_PIPELINE_CACHE_DIR", "XDG_CACHE_HOME"):
        base_env.pop(var, None)

    # 1. Default platform cache dir trims trailing separators and creates nested parents cleanly.
    if sys.platform == "win32":
        env_default = {**base_env, "LOCALAPPDATA": f"{fake_root}\\"}
        expected_dir = fake_root / "Cache" / "btrc" / "gpu-pipelines"
    elif sys.platform == "darwin":
        env_default = {**base_env, "HOME": f"{fake_root}/"}
        expected_dir = fake_root / "Library" / "Caches" / "btrc" / "gpu-pipelines"
    else:
        env_default = {**base_env, "HOME": f"{fake_root}/"}
        expected_dir = fake_root / ".cache" / "btrc" / "gpu-pipelines"

    ran = subprocess.run(
        [str(binary)], capture_output=True, text=True, check=False, timeout=RUN_TIMEOUT, env=env_default
    )
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout.strip() == f"1|{expected_dir}", ran.stdout
    assert expected_dir.is_dir()
    if sys.platform == "win32":
        assert not (fake_root / "btrc").exists(), "Windows pipeline cache must never create %LOCALAPPDATA%\\btrc"

    # 2. BTRC_GPU_PIPELINE_CACHE=0 and empty BTRC_GPU_PIPELINE_CACHE_DIR both disable persistence.
    for disabled_env in (
        {**env_default, "BTRC_GPU_PIPELINE_CACHE": "0"},
        {**env_default, "BTRC_GPU_PIPELINE_CACHE_DIR": ""},
    ):
        ran = subprocess.run(
            [str(binary)], capture_output=True, text=True, check=False, timeout=RUN_TIMEOUT, env=disabled_env
        )
        assert ran.returncode == 0, ran.stderr
        assert ran.stdout.strip() == "0|", ran.stdout
