"""Check the Windows and Vulkan log comparison without requiring either device."""

from pathlib import Path

import pytest

from tests.harness.gpu import ELEMENTS, SIDE, BackendComparison, Kernel
from tests.unit.python import gpu_d3d12_parity as parity
from tests.unit.python.gpu_spirv_fixtures import elementwise_module, texture_module


@pytest.mark.parametrize("vulkan,d3d12", [(0x7FFFFFFF, 0xFFC00000), (0, 0x80000000), (0x3F800000, 0x3F800001)])
def test_exact_preserves_bits_and_labels_backends(vulkan, d3d12, tmp_path: Path, monkeypatch, capsys):
    module = elementwise_module().module
    kernel = Kernel.of(module, module.entries[0])
    monkeypatch.setattr(parity, "collect", lambda _: ("", [kernel]))
    for name, word, encoding in (("vk", vulkan, "utf-8"), ("dx", d3d12, "utf-16")):
        data = word.to_bytes(4, "little") + bytes(4 * (ELEMENTS - 1))
        text = f"KERNEL {kernel.entry.c_name}\r\nOUT 2 {data.hex()}\r\nDONE\r\n"
        (tmp_path / name).write_bytes(text.encode(encoding))
    args = ["compare", str(tmp_path), str(tmp_path / "vk"), str(tmp_path / "dx")]
    assert parity.main(args) == 0
    assert parity.main([*args, "--exact"]) == 1
    report = capsys.readouterr().out
    assert f"Vulkan 0x{vulkan:x}, D3D12 0x{d3d12:x}" in report
    assert "Compared 1 kernel. Found 1 difference." in report


def test_exact_rejects_one_changed_texel_channel():
    module = texture_module().module
    kernel = Kernel.of(module, module.entries[0])
    pixels = bytes(4 * SIDE * SIDE)
    nudged = b"\x01" + pixels[1:]
    assert BackendComparison.problems(kernel, {2: pixels}, {2: nudged}) == []
    (problem,) = BackendComparison.problems(kernel, {2: pixels}, {2: nudged}, exact=True)
    assert "target: texel 0" in problem


@pytest.mark.parametrize("fixture", [elementwise_module, texture_module])
def test_two_short_outputs_cannot_agree(fixture):
    module = fixture().module
    kernel = Kernel.of(module, module.entries[0])
    with pytest.raises(AssertionError, match="expected"):
        BackendComparison.problems(kernel, {2: bytes(4)}, {2: bytes(4)}, exact=True)


def test_runner_rejects_truncation_and_stale_kernel_order(tmp_path: Path):
    kernels = []
    for module in (elementwise_module().module, texture_module().module):
        kernels.append(Kernel.of(module, module.entries[0]))
    run = tmp_path / "run"
    rows = "".join(f"KERNEL {kernel.entry.c_name}\nSKIPPED features\n" for kernel in kernels)
    run.write_text(rows)
    with pytest.raises(ValueError, match="incomplete"):
        parity._read_run(run, kernels)
    run.write_text(rows + "DONE\n")
    with pytest.raises(ValueError, match="order"):
        parity._read_run(run, kernels[::-1])
    assert parity._read_run(run, kernels) == {}
