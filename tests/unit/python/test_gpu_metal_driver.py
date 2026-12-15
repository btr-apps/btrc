"""The Metal driver backend on a real device, member by member of ``BtrcGpuDriver``.

Each case is a function of a native program under ``tests/native/gpu/metal``.
It drives the backend through its table with the MSL the Python emitter
prints from the hand-built modules of ``msl_module_fixtures``, and compares
buffers with a CPU reference and render targets with expected pixels.
"""

from __future__ import annotations

import pytest

from tests.unit.python.metal_native_fixtures import CASES, CLANG, DRIVER_HEADERS, ROOT, STRICT
from tests.unit.python.metal_native_fixtures import metal_build as metal_build

COMPUTE_CASES = (
    "limits",
    "saxpy",
    "storage",
    "wrap_host",
    "mapped_file",
    "textures",
    "storage_mips",
    "shared_memory",
    "indirect_dispatch",
    "atomic_histogram",
    "half_types",
    "control_flow",
    "helpers",
    "contraction",
    "large_uniforms",
    "struct_layout",
    "fences",
    "rejected_shaders",
)

RENDER_CASES = (
    "instanced_draw",
    "indexed_draw",
    "indirect_draw",
    "multisample_resolve",
    "color_targets_and_depth",
    "stencil_and_blend",
    "viewport_and_scissor",
    "mipmaps",
    "texture_copies",
    "surface",
    "shared_texture",
    "general_blend_and_depth_only",
    "occlusion_queries",
    "non2d_and_ds_copy",
)


def test_driver_compiles_strictly_with_and_without_arc(metal_build, tmp_path):
    """One source serves the native plan (no ARC) and an ARC build; the table symbol is its only export."""

    plain = metal_build.compile_driver(output=tmp_path / "plain.o")
    metal_build.compile_driver("-fobjc-arc", output=tmp_path / "arc.o")
    metal_build.compile_driver("--target=arm64-apple-macosx14.0.0", output=tmp_path / "deployment.o")
    symbols = metal_build.run_tool(["/usr/bin/nm", "-g", "-U", str(plain)])
    assert symbols.returncode == 0, symbols.stderr
    functions = {line.split()[-1] for line in symbols.stdout.splitlines() if line.split()[1:2] == ["T"]}
    assert functions == {"_btrc_gpu_metal_driver"}


def test_case_lists_match_the_programs(metal_build):
    assert tuple(metal_build.cases("MetalComputeCases")) == COMPUTE_CASES
    assert tuple(metal_build.cases("MetalRenderCases")) == RENDER_CASES


def _front_program(metal_build, tmp_path, name: str, *flags: str):
    executable = tmp_path / name
    if not metal_build.driver_object.is_file():
        metal_build.compile_driver()
    built = metal_build.run_tool(
        [
            CLANG,
            *STRICT,
            "-DBTRC_GPU_NO_PLATFORM_BACKENDS",
            *flags,
            f"-I{DRIVER_HEADERS}",
            str(CASES.parent / f"{name}.c"),
            *map(str, metal_build.provider.in_directory(ROOT / "src/stdlib/GPU")),
            str(metal_build.driver_object),
            *metal_build.provider.framework_flags(),
            "-o",
            str(executable),
        ]
    )
    assert built.returncode == 0, built.stderr
    return executable


def test_texture_atomics_through_the_front(metal_build, tmp_path):
    executable = _front_program(metal_build, tmp_path, "TextureAtomics")
    ran = metal_build.run_tool([str(executable)])
    assert ran.returncode == 0 and "PASS texture-atomics" in ran.stdout, ran.stdout + ran.stderr
    assert "storeOne = 1 " in ran.stdout
    assert "addOne = 64 " in ran.stdout or "texture atomics unsupported" in ran.stdout


def test_mesh_pipeline_pixels_through_the_front(metal_build, tmp_path):
    executable = _front_program(metal_build, tmp_path, "RenderStages", "-DTEST_METAL_MESH")
    for arguments in ([], ["object"], ["indirect"], ["object", "indirect"]):
        ran = metal_build.run_tool([str(executable), *arguments])
        assert ran.returncode == 0 and "PASS render-stages" in ran.stdout, ran.stdout + ran.stderr


@pytest.mark.parametrize("case", COMPUTE_CASES)
def test_compute_case(metal_build, case):
    assert f"ok {case}" in metal_build.run_case("MetalComputeCases", case)


@pytest.mark.parametrize("case", RENDER_CASES)
def test_render_case(metal_build, case):
    assert f"ok {case}" in metal_build.run_case("MetalRenderCases", case)
