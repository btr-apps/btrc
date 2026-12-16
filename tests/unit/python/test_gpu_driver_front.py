"""The GPU driver front, driven through a recording driver (docs/design/gpu-native.md, sections 5 and 9.2).

Each ``tests/native/gpu/front_*.c`` program links the planned GPU front
with ``fake_driver.c`` and no real backend, so none of this needs a GPU. The
programs assert the rules themselves and print one PASS line per section; this
module builds them as strict C11 and runs them.
"""

import itertools
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.python.backend.gpu_shaders import GpuShaderEmitters
from tests.harness.native import ProviderSources
from tests.harness.toolchains import C_COMPILE_TIMEOUT, RUN_TIMEOUT

ROOT = Path(__file__).resolve().parents[3]
GPU = ROOT / "src" / "runtime" / "gpu"
NATIVE = ROOT / "tests" / "native" / "gpu"
STDLIB_GPU = ROOT / "src" / "stdlib" / "GPU"
RECORDING = NATIVE / "recording"
FAKE = ProviderSources.fixture(RECORDING, None, "Recording.btrc").sources
FRONT = ProviderSources.of(None, "GPU/Driver.btrc").in_directory(STDLIB_GPU)
STRICT = ["-std=c11", "-pedantic-errors", "-Wall", "-Wextra", "-Werror"]
PROGRAMS = sorted(path.stem for path in NATIVE.glob("front_*.c"))
COMPILERS = [name for name in ("clang", "gcc") if shutil.which(name)] or ["cc"]

# The fake driver waits on a condition variable; the front maps files with mmap.
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the GPU driver front tests need POSIX threads")

# The translation unit each presence switch of btrc_gpu_backends.h stands for.
BACKEND_SOURCES = {
    "METAL": "Metal/MetalDriver.m",
    "VULKAN": "Vulkan/VulkanDriver.c",
    "CUDA": "Cuda/CudaDriver.c",
    "WEBGPU": "Web/WebGPUDriver.c",
    "D3D12": "D3D12/D3D12Driver.c",
}


def _build(compiler: str, sources: list[Path], output: Path) -> None:
    command = [
        compiler,
        *STRICT,
        # No platform backend: the programs install the fake at run time.
        "-DBTRC_GPU_NO_PLATFORM_BACKENDS",
        f"-I{GPU}",
        f"-I{NATIVE}",
        f"-I{RECORDING}",
        *map(str, sources),
        "-pthread",
        "-o",
        str(output),
    ]
    built = subprocess.run(command, capture_output=True, text=True, check=False, timeout=C_COMPILE_TIMEOUT)
    assert built.returncode == 0, built.stderr


def test_front_programs_are_discovered() -> None:
    assert PROGRAMS == [
        "front_copies",
        "front_dispatch",
        "front_render",
        "front_render_stages",
        "front_selection",
        "front_uploads",
        "front_validation",
        "front_waits",
    ]


@pytest.mark.parametrize("program", PROGRAMS)
def test_front_program(program: str, tmp_path: Path) -> None:
    executable = tmp_path / program
    _build(
        os.environ.get("CC", "cc"),
        [NATIVE / f"{program}.c", *FAKE, *FRONT],
        executable,
    )
    # front_copies writes the file it maps; the others ignore the argument.
    environment = {name: value for name, value in os.environ.items() if name != "BTRC_GPU_BACKEND"}
    ran = subprocess.run(
        [str(executable), str(tmp_path / "scratch.bin")],
        capture_output=True,
        text=True,
        check=False,
        env=environment,
        timeout=RUN_TIMEOUT,
    )
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert ran.stdout.rstrip().endswith(f"PASS {program}"), ran.stdout + ran.stderr
    assert "FAIL" not in ran.stderr, ran.stderr


@pytest.mark.parametrize("compiler", COMPILERS)
@pytest.mark.parametrize(
    "path",
    # Compile the included implementation alone too, to catch header ordering dependencies.
    [GPU / "btrc_gpu.c", *FAKE, *FRONT],
    ids=lambda path: path.name,
)
def test_front_and_fake_compile_as_strict_c11(compiler: str, path: Path, tmp_path: Path) -> None:
    built = subprocess.run(
        [
            compiler,
            *STRICT,
            f"-I{GPU}",
            f"-I{NATIVE}",
            "-c",
            str(path),
            "-o",
            str(tmp_path / "unit.o"),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=C_COMPILE_TIMEOUT,
    )
    assert built.returncode == 0, built.stderr


def _driver_source() -> str:
    front = (GPU / "btrc_gpu.c").read_text(encoding="utf-8")
    include = '#include "DriverPolicy.generated.h"'
    assert front.count(include) == 1
    return front.replace(include, (GPU / "DriverPolicy.generated.h").read_text(encoding="utf-8"))


def test_front_defines_every_declared_function() -> None:
    """Every ``btrc_gpu_*`` prototype of the two headers has a definition in the front."""
    front = _driver_source()
    backends = {
        "btrc_gpu_metal_driver",
        "btrc_gpu_vulkan_driver",
        "btrc_gpu_cuda_driver",
        "btrc_gpu_webgpu_driver",
        "btrc_gpu_d3d12_driver",
    }
    declared: set[str] = set()
    for header in ("btrc_gpu_driver.h", "btrc_gpu_backend_access.h"):
        text = (GPU / header).read_text(encoding="utf-8")
        declared.update(
            re.findall(r"^(?!static\s+inline\b)[A-Za-z][^\n(;]*?\b(btrc_gpu_[a-z0-9_]+)\(", text, re.MULTILINE)
        )
    declared -= backends
    assert len(declared) > 50
    defined = set(
        re.findall(
            r"^[A-Za-z][^\n(;]*?\b(btrc_gpu_[a-z0-9_]+)\([^;{\n]*\) \{",
            front,
            re.MULTILINE,
        )
    )
    assert declared - defined == set()


def test_front_never_polls_a_fixed_number_of_times() -> None:
    """Waiting is the backend's, bounded by time: the front holds no loop that sleeps or spins."""
    front = _driver_source()
    for forbidden in ("nanosleep", "usleep", "sleep(", "sched_yield", "thrd_sleep"):
        assert forbidden not in front, forbidden


def test_backend_switches_name_translation_units_that_exist() -> None:
    """A presence switch is 1 exactly when its backend's translation unit is in the tree."""
    table = (GPU / "btrc_gpu_backends.h").read_text(encoding="utf-8")
    switches = dict(re.findall(r"^#define BTRC_GPU_HAVE_([A-Z0-9]+) ([01])$", table, re.MULTILINE))
    assert set(switches) == set(BACKEND_SOURCES)
    for backend, source in BACKEND_SOURCES.items():
        assert (switches[backend] == "1") == (STDLIB_GPU / source).is_file(), backend
    # A slice changes one line, and no two switches share a hunk.
    lines = table.splitlines()
    positions = [index for index, line in enumerate(lines) if line.startswith("#define BTRC_GPU_HAVE_")]
    assert all(later - earlier >= 3 for earlier, later in itertools.pairwise(positions))


def test_auto_selection_reads_the_platform_default_from_the_gpu_spec() -> None:
    """The default backend is the generated gpu.toml table (amendment A2), not an order written in the front."""
    front = _driver_source()
    assert '#include "../core/btrc_gpu_backend_defaults.h"' in front
    assert "BTRC_GPU_DEFAULT_BACKEND" in front
    defaults = ROOT / "src" / "runtime" / "core" / "btrc_gpu_backend_defaults.h"
    assert "Generated from src/language/gpu.toml" in defaults.read_text(encoding="utf-8")


def test_auto_embeds_the_native_platform_payload_and_wgsl_is_explicit() -> None:
    for platform in ("macos", "ios"):
        assert GpuShaderEmitters.selection("auto", platform, False) == (("msl",), ())
    for platform in ("linux", "android"):
        assert GpuShaderEmitters.selection("auto", platform, False) == (("spirv",), ())
    # Windows runs Direct3D 12 by default and keeps SPIR-V for an explicit Vulkan choice.
    assert GpuShaderEmitters.selection("auto", "windows", False) == (("dxbc",), ("spirv",))
    for platform in ("linux", "windows", "android"):
        assert GpuShaderEmitters.selection("wgsl", platform, False) == (("wgsl",), ())
        assert GpuShaderEmitters.selection("spirv,ptx", platform, False) == (("spirv", "ptx"), ())


def test_only_the_front_includes_the_backend_table() -> None:
    including = [
        path.relative_to(ROOT).as_posix()
        for directory in (GPU, STDLIB_GPU)
        for path in directory.rglob("*")
        if path.suffix in {".c", ".h", ".m"} and '#include "btrc_gpu_backends.h"' in path.read_text(encoding="utf-8")
    ]
    assert including == ["src/runtime/gpu/btrc_gpu.c"]


@pytest.mark.parametrize(("backend", "relative"), sorted(BACKEND_SOURCES.items()))
def test_every_backend_driver_table_names_every_member(backend: str, relative: str) -> None:
    """Each production driver table explicitly initializes every BtrcGpuDriver function member."""
    header = (GPU / "btrc_gpu_driver.h").read_text(encoding="utf-8")
    table = header[header.index("struct BtrcGpuDriver {") :]
    table = table[: table.index("\n} BtrcGpuDriver;")]
    members = set(re.findall(r"\(\*(\w+)\)\(", table))
    source = (STDLIB_GPU / relative).read_text(encoding="utf-8")
    if backend in {"METAL", "VULKAN"}:
        wrapped = re.search(
            r"static const BtrcGpuRenderStageDriver \w+ = \{(.*?)\.base = \{(.*?)\n\s*\},", source, re.DOTALL
        )
        assert wrapped is not None, f"{backend} lacks a versioned render stage driver"
        assert set(re.findall(r"\.(\w+)\s*=", wrapped.group(1))) == {
            "version",
            "size",
            "create",
            "draw_mesh",
            "draw_mesh_indirect",
        }
        initializer = wrapped.group(2)
    else:
        match = re.search(r"static const BtrcGpuDriver \w+ = \{(.*?)\n\s*\};", source, re.DOTALL)
        assert match is not None, f"{backend} ({relative}) has no static const BtrcGpuDriver initializer"
        initializer = match.group(1)
    assigned = set(re.findall(r"\.(\w+)\s*=", initializer))
    assert members - assigned == set(), (backend, sorted(members - assigned))
    assert assigned - members - {"abi", "backend", "name"} == set(), (backend, sorted(assigned - members))
