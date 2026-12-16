"""Realtime noise gate envelope, hysteresis, sidechain and automation."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.unit.python.test_network_runtime import _transpile

SOURCE = r"""
import Library.Core.Memory.RuntimeCounters;
import Library.Media.DSP.DspKernelMath;
import Library.Media.DSP.EffectControls;
import Library.Media.DSP.RealtimeEffectMath;
import Library.Media.DSP.RealtimeGate;

@realtime
int sharedDynamics() {
	// Hysteresis continues to apply on the last held sample. Restoring
	// that state must neither drop the gate nor reopen a closed one.
	struct DspGateLatch gate = {0, 0};
	gate = dspGateStep(gate, -44.0f, -40.0f, -44.0f, 1);
	if (gate.isOpen != 0) { return 1; }
	gate = dspGateStep(gate, -40.0f, -40.0f, -44.0f, 1);
	gate = dspGateStep(gate, -60.0f, -40.0f, -44.0f, 1);
	if (gate.isOpen != 1 || gate.remaining != 0) { return 2; }
	gate = dspGateStep(gate, -44.0f, -40.0f, -44.0f, 2);
	if (gate.isOpen != 1 || gate.remaining != 2) { return 3; }
	for (int n = 0; n < 3; n++) {
		gate = dspGateStep(gate, -45.0f, -40.0f, -44.0f, 2);
		if (gate.isOpen != (n < 2 ? 1 : 0)) { return 4; }
	}
	gate = dspGateStep(gate, -39.0f, -40.0f, -44.0f, 0);
	gate = dspGateStep(gate, -45.0f, -40.0f, -44.0f, 0);
	if (gate.isOpen != 0 || gate.remaining != 0) { return 5; }
	if (dspDynamicsEnvelopeDb(-8.0f, 0.0f, 1, 0.25f, 0.75f) != -2.0f || dspDynamicsEnvelopeDb(-8.0f, 0.0f, 0, 0.25f, 0.75f) != -6.0f) { return 6; }
	if (dspDynamicsEnvelopeDb(0.0f, -8.0f, 1, 0.25f, 0.75f) != -2.0f || dspDynamicsEnvelopeDb(0.0f, -8.0f, 0, 0.25f, 0.75f) != -6.0f) { return 7; }
	var knee = dspPrepareCompressorCurve(4.0f, 8.0f);
	if (dspPreparedCompressorGainDb(knee, -4.0f) != 0.0f || dspPreparedCompressorGainDb(knee, 0.0f) != -0.75f || dspPreparedCompressorGainDb(knee, 4.0f) != -3.0f) { return 8; }
	var hard = dspPrepareCompressorCurve(2.0f, 0.0f);
	if (dspPreparedCompressorGainDb(hard, -2.0f) != 0.0f || dspPreparedCompressorGainDb(hard, 2.0f) != -1.0f) { return 9; }
	float limit = 1.0e-7f;
	if (EffectControls.smooth(0.0f, limit, 0.5f, true) != limit || EffectControls.smooth(0.0f, -limit, 0.5f) != -0.5f * limit) { return 10; }
	float inf = uintBitsToFloat(0x7f800000u);
	if (RealtimeEffectMath.studioSample(inf, false) != 0.0f || RealtimeEffectMath.studioSample(-inf, true) != -64.0f) { return 11; }
	if (RealtimeEffectMath.studioSample(uintBitsToFloat(0x7fc00000u), true) != 0.0f || RealtimeEffectMath.studioSample(-1.0e-21f, false) != 0.0f) { return 12; }
	return 0;
}

@realtime
bool near(float a, float b) {
	float d = a - b;
	return d > -0.000001f && d < 0.000001f;
}

@realtime
int independent(struct RealtimeGateParams p) {
	struct GateFollower left = {};
	struct GateFollower right = {};
	float attack = p.gainAttack;
	float first = RealtimeGate.processChannel(&left, &p, 1.0f);
	if (!left.open || left.holdRemaining != 480 || first != 1.0f - attack) { return 1; }
	if (RealtimeGate.processChannel(&right, &p, 0.001f) != 0.0f || right.open) { return 2; }
	// During the hold, a signal above only the lower threshold must
	// refresh the deadline without opening the other channel.
	p.detectorRelease = 0.0f;
	p.detectorAttack = 0.0f;
	RealtimeGate.processChannel(&left, &p, 0.0f);
	if (left.holdRemaining != 479) { return 3; }
	RealtimeGate.processChannel(&left, &p, -p.closeThreshold);
	RealtimeGate.processChannel(&right, &p, p.closeThreshold);
	if (left.holdRemaining != 480 || !left.open || right.open) { return 4; }
	for (int i = 0; i < 480; i++) { RealtimeGate.processChannel(&left, &p, 0.0f); }
	if (left.holdRemaining != 0 || !left.open) { return 5; }
	float previous = left.gain;
	RealtimeGate.processChannel(&left, &p, 0.0f);
	if (left.open || left.gain != previous * p.gainRelease) { return 6; }
	RealtimeGate.resetFollower(&left);
	if (left.open || left.envelope != 0.0f || left.gain != 0.0f) { return 7; }
	return 0;
}

@realtime
int keyed(struct RealtimeGateParams p, struct RealtimeGateParams edit) {
	struct RealtimeGateState s = {};
	if (!RealtimeGate.prepare(&s, p) || s.follower.open || s.follower.envelope != -120.0f) { return 1; }
	// Loud audio cannot open a gate keyed by external silence.
	struct EffectStereoFrame y = RealtimeGate.processFrame(&s, -0.5f, 1.0f, 0.0f);
	if (s.follower.open || !near(y.right, p.floorGain) || y.left != -0.5f * y.right) { return 2; }
	if (s.peakReductionDb < 59.9f || s.peakReductionDb > 60.1f) { return 3; }
	RealtimeGate.beginBlock(&s);
	float gain = RealtimeGate.nextGain(&s, 1.0f);
	if (!s.follower.open || s.follower.holdRemaining != p.holdFrames || gain <= p.floorGain || s.peakReductionDb >= 60.0f) { return 4; }
	if (!RealtimeGate.setParams(&s, edit) || s.follower.gain != gain || s.openThreshold != p.openThreshold) { return 5; }
	RealtimeGate.nextGain(&s, 0.0f);
	if (!(s.openThreshold > p.openThreshold && s.openThreshold < edit.openThreshold)) { return 6; }
	if (!(s.floorGain > p.floorGain && s.floorGain < edit.floorGain)) { return 7; }
	struct RealtimeGateParams bad = p;
	bad.closeThreshold = p.openThreshold + 1.0f;
	if (RealtimeGate.setParams(&s, bad) || RealtimeGate.prepare(&s, bad) || !s.follower.open) { return 8; }
	RealtimeGate.setBypassed(&s, true, 2);
	RealtimeGate.nextGain(&s, 1.0f);
	if (s.active.value != 0.5f) { return 9; }
	y = RealtimeGate.processFrame(&s, -0.25f, 0.125f);
	if (y.left != -0.25f || y.right != 0.125f || s.follower.open || s.follower.holdRemaining != 0) { return 10; }
	RealtimeGate.setBypassed(&s, false, 4);
	if (!RealtimeGate.setParams(&s, p) || s.active.remaining != 4) { return 11; }
	RealtimeGate.nextGain(&s, 0.0f);
	if (s.active.value != 0.25f || s.follower.open) { return 12; }
	RealtimeGate.reset(&s);
	if (s.peakReductionDb != 0.0f || s.follower.gain != p.floorGain || s.active.value != 1.0f) { return 13; }
	y = RealtimeGate.processFrame(&s, 0.0002f, -1.0f);
	if (!s.follower.open || y.left != 0.0002f * s.follower.gain || y.right != -s.follower.gain) { return 14; }
	return 0;
}

@realtime
int split(struct RealtimeGateParams p, struct RealtimeGateParams edit, int channels) {
	struct RealtimeGateState direct = {};
	struct RealtimeGateState packed = {};
	if (!RealtimeGate.prepare(&direct, p) || !RealtimeGate.prepare(&packed, p)) { return 1; }
	float work[62];
	if (RealtimeGate.processBlock(&packed, Span(work), 2, 32) || RealtimeGate.processBlock(&packed, Span(work), 3, 1) || packed.primed) { return 2; }
	int pos = 0;
	for (int part = 0; part < 101; part++) {
		if (part == 9) {
			if (!RealtimeGate.setParams(&direct, edit) || !RealtimeGate.setParams(&packed, edit)) { return 3; }
		}
		if (part == 24 || part == 36) {
			RealtimeGate.setBypassed(&direct, part == 24, 47);
			RealtimeGate.setBypassed(&packed, part == 24, 47);
		}
		int frames = (part * 11) & 31;
		for (int j = 0; j < frames; j++) {
			float x = ((pos + j) & 255) < 19 ? 0.125f : 0.0001f;
			work[channels * j] = x;
			if (channels == 2) { work[channels * j + 1] = -2.0f * x; }
		}
		if (!RealtimeGate.processBlock(&packed, Span(work), channels, frames)) { return 4; }
		RealtimeGate.beginBlock(&direct);
		for (int j = 0; j < frames; j++) {
			float x = ((pos + j) & 255) < 19 ? 0.125f : 0.0001f;
			struct EffectStereoFrame y = RealtimeGate.processFrame(&direct, x, channels == 2 ? -2.0f * x : x);
			if (work[channels * j] != y.left || (channels == 2 && work[channels * j + 1] != y.right)) { return 5; }
		}
		if (packed.follower.open != direct.follower.open || packed.follower.envelope != direct.follower.envelope || packed.peakReductionDb != direct.peakReductionDb) { return 6; }
		pos += frames;
	}
	return 0;
}

int main() {
	var threshold = RealtimeGate.studioControl(0);
	var range = RealtimeGate.studioControl(5);
	if (threshold.id != "threshold_db" || threshold.smoothingMs != 12.0f || range.id != "range_db" || range.defaultValue != -60.0f) { return 1; }
	struct RealtimeGateParams pedal = RealtimeGate.pedal(8000);
	struct RealtimeGateParams hard = RealtimeGate.pedal(44101, 200, 0, 0);
	if (pedal.openThreshold != 0.03f || hard.holdFrames != 2647 || hard.detectorAttack != hard.detectorRelease) { return 2; }
	struct RealtimeGateParams lowRate = RealtimeGate.studio(1, -40.0f, 4.0f, 2.0f, 40.0f, 120.0f, -60.0f);
	if (lowRate.holdFrames != 0 || !(lowRate.gainRelease >= 0.0f && lowRate.gainRelease < 1.0f)) { return 9; }
	struct RealtimeGateParams studio = RealtimeGate.studio(8000, -40.0f, 4.0f, 2.0f, 40.0f, 120.0f, -60.0f);
	struct RealtimeGateParams live = RealtimeGate.studio(8000, -40.0f, 4.0f, 2.0f, 40.0f, 120.0f, -60.0f, true);
	struct RealtimeGateParams edit = RealtimeGate.studio(8000, -20.0f, 6.0f, 0.1f, 0.0f, 5.0f, -30.0f);
	struct RealtimeGateParams fastEdit = RealtimeGate.studio(8000, -20.0f, 6.0f, 0.1f, 0.0f, 5.0f, -30.0f, true);
	if (studio.holdFrames != 320 || edit.holdFrames != 0 || studio.closeThreshold != -44.0f) { return 3; }
	unsigned long long start = RuntimeCounters.allocations();
	if (RealtimeGate.levelDb(1.0e-6f, true) != -120.0f || !near(RealtimeGate.levelDb(0.5f, true), -6.0205999f)) { return 4; }
	int status = sharedDynamics();
	if (status != 0) { return 100 + status; }
	status = independent(pedal);
	if (status != 0) { return 10 + status; }
	status = keyed(studio, edit);
	if (status != 0) { return 20 + status; }
	status = keyed(live, fastEdit);
	if (status != 0) { return 40 + status; }
	for (int channels = 1; channels <= 2; channels++) {
		status = split(studio, edit, channels);
		if (status != 0) { return 60 + status; }
		status = split(live, fastEdit, channels);
		if (status != 0) { return 70 + status; }
		status = split(pedal, hard, channels);
		if (status != 0) { return 80 + status; }
	}
	if (RuntimeCounters.allocationsSince(start) != 0ULL) { return 90; }
	return 0;
}
"""


def test_realtime_gate(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    source = tmp_path / "GateCheck.btrc"
    source.write_text(SOURCE, encoding="utf-8")
    generated = tmp_path / f"gate-{compiler}.c"
    executable = tmp_path / f"gate-{compiler}"
    plan = _transpile(compiler, source, generated, request)
    if compiler == "btrc":
        reference = tmp_path / "gate-reference.c"
        reference_plan = _transpile("python", source, reference, request)
        assert generated.read_bytes() == reference.read_bytes()
        assert plan.read_bytes() == reference_plan.read_bytes()

    cc = "/usr/bin/clang" if sys.platform == "darwin" and Path("/usr/bin/clang").is_file() else shutil.which("clang")
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=executable, cc=cc, compile_flags=["-O2"])
    result = subprocess.run([str(executable)], capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, f"stdout={result.stdout!r} stderr={result.stderr!r}"
