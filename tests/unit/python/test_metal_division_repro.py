"""Metal's integer division miscompile in vertex and fragment functions, and the form that avoids it.

``tests/native/gpu/metal/DivisionRepro.metal`` is the body btrc emitted for
``tests/corpus/gpu/GpuSignedDivision.btrc`` before the MSL emitter hid
constant numerators, as a vertex and a fragment function. On an M1 Max both
stages computed ``0xffffffffu / 5u`` as 858993471. The numerators wrapped in
``simd_broadcast_first``, as the emitter now writes them, are right in both
stages. The unwrapped file is run too, and only reported: whether it is wrong
depends on the Metal compiler.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.python.metal_native_fixtures import CLANG, NO_DEVICE, REQUIRES_METAL, STRICT, MetalNativeBuild

ROOT = Path(__file__).resolve().parents[3]
REPRO = ROOT / "tests/native/gpu/metal/DivisionRepro.m"
SHADERS = ROOT / "tests/native/gpu/metal/DivisionRepro.metal"
CONSTANT = "= 4294967295u;"


def test_hidden_numerators_divide_correctly_in_vertex_and_fragment_functions(tmp_path: Path) -> None:
    MetalNativeBuild.require_macos()
    binary = tmp_path / "DivisionRepro"
    built = MetalNativeBuild.run_tool(
        [CLANG, *STRICT, "-fobjc-arc", str(REPRO), "-framework", "Foundation", "-framework", "Metal", "-o", str(binary)]
    )
    assert built.returncode == 0, built.stderr
    source = SHADERS.read_text(encoding="utf-8")
    assert source.count(CONSTANT) == 4
    hidden = tmp_path / "hidden.metal"
    hidden.write_text(source.replace(CONSTANT, "= simd_broadcast_first(4294967295u);"), encoding="utf-8")
    ran = MetalNativeBuild.run_tool([str(binary), str(hidden)])
    if ran.returncode == NO_DEVICE:
        pytest.skip(REQUIRES_METAL)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert f"{hidden} vertex: 0 wrong" in ran.stdout and f"{hidden} fragment: 0 wrong" in ran.stdout
    plain = MetalNativeBuild.run_tool([str(binary), str(SHADERS)])
    print(plain.stdout)
