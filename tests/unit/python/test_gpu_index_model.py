"""Offline checks for the optional precise-math trace of KernelRunner output."""

import math
import struct
from pathlib import Path

import pytest

from tests.unit.python import gpu_index_model as model


def test_replay_exp_matches_the_precise_math_corpus_budget():
    assert model.replay_exp(0.0) == model.replay_exp(-0.0) == 1.0
    assert model.replay_exp(-math.inf) == 0.0
    assert model.replay_exp(math.inf) == math.inf
    assert math.isnan(model.replay_exp(math.nan))
    for step in range(-3360, 3361):
        x = step / 32
        assert model.ulps(model.replay_exp(x), model.exponential(x)) <= 1, x


def test_loss_reports_a_possible_log_offset_and_out_of_row_targets():
    launch = model.Launch(1, [2, 1, 0.0], {1: [0.0, 0.0], 2: [0], 3: [0.0], 4: [0.0, 0.0]}, {3, 4})
    reference = model.cross_entropy_forward(launch)[3]
    replay = model.REPLAYS["crossEntropyForward"](launch)[3]
    rounded = model.f32(math.log(2))
    assert reference.values == replay.values == [rounded]
    # log(2) is in [1/2, 1). With both logits zero, its next f32 reaches the loss unchanged.
    next_value = rounded + 2.0**-24
    name = "p123_crossEntropyForward__gpu"
    summary, sample, detail = model._trace_slot(name, 3, launch, [next_value], reference, replay)
    assert "max_host_ulp=1 max_replay_ulp=1" in summary
    assert f"gpu={next_value}" in sample
    assert "valid_row=True" in detail
    assert "matching_log_offsets_within_4_ulp=[1]" in detail
    launch.buffers[2][0] = -1
    assert "valid_row=False" in model._loss_detail(launch, 0, next_value)


def test_replay_excludes_unwritten_and_multiply_written_elements():
    result = model.Results([0.0] * 4)
    result.store(1, 1.0)
    result.store(2, 2.0)
    result.store(2, 3.0)
    result.store(3, math.inf)
    launch = model.Launch(4, [], {}, set())
    summary, sample = model._trace_slot("p1_geluForward__gpu", 2, launch, [9.0, 1.0, 4.0, math.inf], result, result)
    assert "written=2 nonfinite=1 max_host_ulp=0 max_replay_ulp=0" in summary
    assert "[1]" in sample


def test_trace_does_not_change_a_gated_failure(monkeypatch):
    launch = model.Launch(1, [1, 1, 1, 0, 0, 1.0], {1: [1.0], 2: [0.0]}, {2})
    name = "p1_reduceSum__gpu"
    table = model.RunnerTable(HEADER.replace("p1_geluForward__gpu", name))
    monkeypatch.setattr(table, "launch", lambda _: launch)
    outputs = {name: {2: struct.pack("<f", 2.0)}}
    independent = model.check(table, outputs)
    assert independent[0].startswith("DIFF")
    assert model.check(table, outputs, trace_precise=True) == independent


HEADER = """static const RunnerLeaf scalars[] = {{0u, RUNNER_F32, 1u}};
static const RunnerBinding buffers[] = {
    {1u, 1u, false, 4u, 1u, scalars, 1u},
    {2u, 1u, true, 4u, 1u, scalars, 1u},
};
static const RunnerKernel runner_kernels[] = {
    {"p1_geluForward__gpu", &shader, {1u, 1u, 1u}, NULL, 0u, buffers, 2u},
    {"p2_skip__gpu", &other, {1u, 1u, 1u}, NULL, 0u, NULL, 0u},
};
"""


@pytest.mark.parametrize(
    "kernel,launch,expected,slot",
    [
        (
            "rmsNormForward",
            model.Launch(1, [1, 1, 1.0], {1: [-0.0], 2: [1.0], 3: [0.0], 4: [0.0]}, {3, 4}),
            {3: [0x80000000], 4: [0x3F800000]},
            3,
        ),
        (
            "rmsNormForward",
            model.Launch(1, [1, 1, -2.0], {1: [1.0], 2: [1.0], 3: [0.0], 4: [0.0]}, {3, 4}),
            {3: [0x7FC00000], 4: [0x7FC00000]},
            4,
        ),
        (
            "layerNormForward",
            model.Launch(1, [1, 1, 1.0], {1: [1.0], 2: [1.0], 3: [0.0], 4: [0.0], 5: [0.0, 0.0]}, {4, 5}),
            {4: [0], 5: [0x3F800000, 0x3F800000]},
            5,
        ),
        (
            "adamStep",
            model.Launch(1, [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 1.0], {1: [1.0], 2: [1.0], 3: [0.0], 4: [0.0]}, {2, 3, 4}),
            {2: [0], 3: [0x3F800000], 4: [0x3F800000]},
            3,
        ),
    ],
)
def test_precise_kernels_reject_a_single_wrong_bit(monkeypatch, kernel, launch, expected, slot):
    name = f"p1_{kernel}__gpu"
    table = model.RunnerTable(HEADER.replace("p1_geluForward__gpu", name))
    monkeypatch.setattr(table, "launch", lambda _: launch)
    buffers = {key: struct.pack(f"<{len(words)}I", *words) for key, words in expected.items()}
    good = model.check(table, {name: buffers})
    assert len(good) == len(expected) and all(line.startswith("OK  ") for line in good)
    word = expected[slot][0]
    changed = word ^ (0x80000000 if word == 0x80000000 else 1)
    buffers[slot] = struct.pack("<I", changed) + buffers[slot][4:]
    bad = model.check(table, {name: buffers}, trace_precise=True)
    assert any(line.startswith(f"DIFF {name} slot {slot}") and f"0x{changed:08x}" in line for line in bad)
    buffers[slot] = buffers[slot][:-1]
    assert any("bytes, expected" in line for line in model.check(table, {name: buffers}))


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_runner_trace_preserves_the_independent_report_and_checks_seeds(tmp_path: Path, capsys, encoding: str):
    header, log = tmp_path / "RunnerKernels.h", tmp_path / "run.txt"
    header.write_text(HEADER)
    launch = model.RunnerTable(HEADER).launch(0)
    value = model.REPLAYS["geluForward"](launch)[2].values[0]
    first = f"KERNEL p1_geluForward__gpu\nOUT 2 {struct.pack('<f', value).hex()}\n"
    second = "KERNEL p2_skip__gpu\nSKIPPED features\n"
    log.write_text(first + second + "DONE\n", encoding=encoding)
    args = [str(header), str(log)]
    assert model.main(args) == 0
    independent = capsys.readouterr().out
    assert "ULP " in independent and "TRACE " not in independent
    assert model.main(["--trace-precise", *args]) == 0
    traced = capsys.readouterr().out
    assert traced.startswith(independent)
    assert "max_replay_ulp=0" in traced
    for partial in (second + first + "DONE\n", first + second):
        log.write_text(partial, encoding=encoding)
        with pytest.raises(ValueError, match="header order"):
            model.main(["--trace-precise", *args])
