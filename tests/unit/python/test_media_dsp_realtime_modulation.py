"""Pedal and studio modulation controls, fractional taps and mode transitions."""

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
import Library.Media.DSP.EffectControls;
import Library.Media.DSP.RealtimeDelay;
import Library.Media.DSP.RealtimeModulation;

@realtime
bool near(float actual, float expected) {
	float delta = actual - expected;
	return delta > -0.000002f && delta < 0.000002f;
}

@realtime
int sweep(struct RealtimeModulationParams p) {
	int n = RealtimeModulation.requiredFrames(p);
	if (n != (p.pedal ? 28 : 53)) { return 1; }
	float l[55];
	float r[55];
	for (int i = 0; i < 55; i++) { l[i] = 49.0f; r[i] = -49.0f; }
	struct RealtimeModulationState s = {};
	if (!RealtimeModulation.bind(&s, &l[1], &r[1], n, p)) { return 2; }
	// Fill a ramp ending at sample zero. A tap d frames ago has value -d/32.
	for (int i = 0; i < n; i++) {
		float value = (float)(i - n) * 0.03125f;
		StereoDelayLines.write(&s.line, value, value);
	}
	if (RealtimeModulation.bind(&s, l, l, n, p) || RealtimeModulation.bind(&s, l, r, n - 1, p)) { return 3; }
	struct RealtimeModulationParams invalid = p;
	invalid.mix = -1.0f;
	if (RealtimeModulation.setParams(&s, invalid) || s.line.written != n) { return 4; }
	if (p.pedal) {
		s.sine = 1.0;
		s.cosine = 0.0;
	}
	// At the pedal peak, opposing taps read frames 25 and 9. The studio
	// starts in quadrature, reading 2.175 and 3.55 milliseconds at 8 kHz.
	struct EffectStereoFrame y = RealtimeModulation.processFrame(&s, 0.0f, 0.0f);
	float expectedL = (p.pedal ? -25.0f : -17.4f) * 0.03125f;
	float expectedR = (p.pedal ? -9.0f : -28.4f) * 0.03125f;
	if (!near(y.left, expectedL) || !near(y.right, expectedR)) { return 5; }
	if (!near(l[1], expectedL * p.feedback) || !near(r[1], expectedR * p.feedback)) { return 6; }
	if (l[0] != 49.0f || r[0] != -49.0f || l[n + 1] != 49.0f || r[n + 1] != -49.0f) { return 7; }
	RealtimeModulation.setBypassed(&s, true, 2);
	RealtimeModulation.processFrame(&s, 0.0f, 0.0f);
	if (s.active.value != 0.5f) { return 8; }
	y = RealtimeModulation.processFrame(&s, 0.125f, -0.25f);
	if (y.left != 0.125f || y.right != -0.25f || s.line.written != 0 || s.phase != 0.0f || s.sine != 0.0) { return 9; }
	RealtimeModulation.setBypassed(&s, false, 0);
	for (int i = 0; i < n; i++) {
		y = RealtimeModulation.processFrame(&s, 0.0f, 0.0f);
		if (y.left != 0.0f || y.right != 0.0f) { return 10; }
	}
	RealtimeModulation.reset(&s);
	RealtimeModulation.processFrame(&s, 1.0e-24f, -1.0e-24f);
	if (l[1] != (p.pedal ? 1.0e-24f : 0.0f) || r[1] != -l[1]) { return 11; }
	return 0;
}

@realtime
int pedalChorus(struct RealtimeModulationParams full, struct RealtimeModulationParams edit, struct RealtimeModulationParams flanger) {
	// At 8 kHz the triangle sweeps from 32 to 160 frames about 96.
	float l[162];
	float r[162];
	struct RealtimeModulationState s = {};
	if (RealtimeModulation.requiredFrames(full) != 162 || !RealtimeModulation.bind(&s, l, r, 162, full)) { return 1; }
	for (int i = 0; i < 162; i++) {
		float x = (float)(i - 162) * 0.015625f;
		StereoDelayLines.write(&s.line, x, x);
	}
	if (RealtimeModulation.bind(&s, l, r, 161, full) || RealtimeModulation.setParams(&s, flanger)) { return 2; }
	var y = RealtimeModulation.processFrame(&s, 1.0e-24f, -1.0e-24f);
	if (y.left != -0.5f || y.right != -2.5f || l[0] != 1.0e-24f || r[0] != -l[0]) { return 3; }
	// A 20 Hz sweep advances 0.01 per frame. Preserve fractional overshoot
	// at both endpoints, reading the taps before advancing.
	s.phase = 0.996f;
	y = RealtimeModulation.processFrame(&s, 0.0f, 0.0f);
	if (!near(y.left, (1.0f - 159.744f) / 64.0f) || !near(y.right, (1.0f - 32.256f) / 64.0f)) { return 4; }
	if (!s.descending || !near(s.phase, 0.994f)) { return 5; }
	s.phase = -0.997f;
	RealtimeModulation.processFrame(&s, 0.0f, 0.0f);
	if (s.descending || !near(s.phase, -0.993f)) { return 6; }
	float phase = s.phase;
	if (!RealtimeModulation.setParams(&s, edit) || s.phase != phase || s.line.written != 162) { return 7; }
	RealtimeModulation.processFrame(&s, 0.0f, 0.0f);
	if (s.depth != edit.smoothingPole || s.mix != edit.smoothingPole || s.phase != phase + edit.phaseStep) { return 8; }
	RealtimeModulation.setBypassed(&s, true, 2);
	RealtimeModulation.processFrame(&s, 1.0f, -1.0f);
	if (s.active.value != 0.5f) { return 9; }
	y = RealtimeModulation.processFrame(&s, -0.5f, 0.25f);
	if (y.left != -0.5f || y.right != 0.25f || s.phase != -1.0f || s.descending || s.line.written != 0) { return 10; }
	RealtimeModulation.setBypassed(&s, false, 0);
	if (!RealtimeModulation.setParams(&s, full)) { return 11; }
	for (int i = 0; i < 162; i++) {
		y = RealtimeModulation.processFrame(&s, 0.0f, 0.0f);
		if (y.left != 0.0f || y.right != 0.0f) { return 12; }
	}
	if (!RealtimeModulation.bind(&s, l, r, 98, edit) || RealtimeModulation.setParams(&s, full)) { return 13; }
	if (s.params.depth != 0.0f || s.line.capacity != 98) { return 14; }
	struct RealtimeModulationParams invalid = edit;
	invalid.phaseStep = 0.0f;
	if (RealtimeModulation.setParams(&s, invalid)) { return 15; }
	invalid = edit;
	invalid.depthFrames = invalid.baseFrames;
	if (RealtimeModulation.requiredFrames(invalid) != 0) { return 16; }
	return 0;
}

@realtime
int split(struct RealtimeModulationParams p, struct RealtimeModulationParams edit, int channels) {
	float a[162];
	float b[162];
	float x[162];
	float y[162];
	float work[62];
	struct RealtimeModulationState direct = {};
	struct RealtimeModulationState packed = {};
	if (!RealtimeModulation.bind(&direct, a, b, 162, p) || !RealtimeModulation.bind(&packed, x, y, 162, p)) { return 1; }
	if (RealtimeModulation.processBlock(&packed, Span(work), 2, 32) || RealtimeModulation.processBlock(&packed, Span(work), 3, 1)) { return 2; }
	if (packed.line.written != 0 || !RealtimeModulation.processBlock(&packed, Span(work), channels, 0)) { return 3; }
	int pos = 0;
	for (int part = 0; part < 97; part++) {
		if (part == 9) {
			if (!RealtimeModulation.setParams(&direct, edit) || !RealtimeModulation.setParams(&packed, edit)) { return 4; }
			if (direct.mix != (p.pedal && p.mode == 1 ? edit.mix : p.mix)) { return 5; }
		}
		int frames = (part * 11) & 31;
		for (int j = 0; j < frames; j++) {
			float value = (float)(((pos + j) & 31) - 15) * 0.03125f;
			work[channels * j] = value;
			if (channels == 2) { work[channels * j + 1] = -0.5f * value; }
		}
		if (!RealtimeModulation.processBlock(&packed, Span(work), channels, frames)) { return 6; }
		for (int j = 0; j < frames; j++) {
			float value = (float)(((pos + j) & 31) - 15) * 0.03125f;
			struct EffectStereoFrame frame = RealtimeModulation.processFrame(&direct, value, channels == 2 ? -0.5f * value : value);
			if (part == 9 && j == 0 && (!p.pedal || p.mode == 0)) {
				if (!near(direct.mix, p.mix * edit.smoothingPole + (1.0f - edit.smoothingPole) * edit.mix)) { return 7; }
			}
			if (work[channels * j] != frame.left || (channels == 2 && work[channels * j + 1] != frame.right)) { return 8; }
		}
		pos += frames;
	}
	// The new rate is 8 Hz at 8 kHz, so studio phase has wrapped. Pedal
	// normalization must stay independent of block and automation boundaries.
	if (p.pedal && p.mode == 0) {
		if (direct.phase != packed.phase || direct.descending != packed.descending || direct.line.cursor != packed.line.cursor) { return 12; }
	} else if (p.pedal) {
		if (direct.rotationFrames != (pos & 511) || packed.rotationFrames != direct.rotationFrames) { return 9; }
		if (!near((float)(direct.cosine * direct.cosine + direct.sine * direct.sine), 1.0f)) { return 10; }
	} else if (!(direct.phase > 0.0f && direct.phase < 6.283185307179586f && direct.phase == packed.phase)) { return 11; }
	return 0;
}

@realtime
int modes(struct RealtimeModulationParams chorus, struct RealtimeModulationParams flanger, struct RealtimeModulationParams phaser) {
	float l[211];
	float r[211];
	struct RealtimeModulationState s = {};
	if (!RealtimeModulation.bind(&s, l, r, 211, chorus)) { return 1; }
	// At zero depth the three voices read 7/11.5/16 and 7.4/12.1/16.8 ms.
	for (int i = 0; i < 211; i++) {
		float value = (float)(i - 211) * 0.015625f;
		StereoDelayLines.write(&s.line, value, value);
	}
	struct EffectStereoFrame y = RealtimeModulation.processFrame(&s, 0.0f, 0.0f);
	if (!near(y.left, -92.0f * 0.015625f) || !near(y.right, -96.8f * 0.015625f)) { return 2; }
	if (!near(l[0], y.left * chorus.feedback * 0.65f) || !near(r[0], y.right * chorus.feedback * 0.65f)) { return 3; }
	// Phaser advances the same phase and smoothers while pausing the ring.
	float phase = s.phase;
	if (!RealtimeModulation.setParams(&s, phaser) || s.phase != phase || s.depth != 0.0f) { return 4; }
	y = RealtimeModulation.processFrame(&s, 1.0f, -0.5f);
	if (s.line.cursor != 1 || s.phase <= phase || s.depth <= 0.0f || s.depth >= phaser.depth) { return 5; }
	if (y.left <= 0.0f || y.right >= 0.0f || s.phaserLeft != y.left || s.phaserRight != y.right) { return 6; }
	float history = s.allPassLeft[0];
	float feedback = s.phaserLeft;
	if (!RealtimeModulation.setParams(&s, flanger)) { return 7; }
	RealtimeModulation.processFrame(&s, 0.0f, 0.0f);
	if (s.line.cursor != 2 || history == 0.0f || history != s.allPassLeft[0] || feedback != s.phaserLeft) { return 8; }
	if (!RealtimeModulation.setParams(&s, phaser)) { return 9; }
	y = RealtimeModulation.processFrame(&s, 0.0f, 0.0f);
	if (y.left == 0.0f || y.right == 0.0f) { return 10; }
	RealtimeModulation.reset(&s);
	if (s.primed || s.phase != 0.0f || s.line.written != 0 || s.allPassLeft[0] != 0.0f || s.phaserRight != 0.0f) { return 11; }
	// A voice used only for phaser has a clean ring even with a full tail.
	RealtimeModulation.processFrame(&s, 0.5f, -0.25f);
	RealtimeModulation.setBypassed(&s, true, 1);
	RealtimeModulation.processFrame(&s, 0.0f, 0.0f);
	if (s.primed || s.phaserLeft != 0.0f || s.allPassRight[3] != 0.0f) { return 12; }
	if (!RealtimeModulation.setParams(&s, chorus) || s.depth != 0.0f) { return 13; }
	// The single-frame reversal above keeps its history. Once phaser
	// stays active across a full transition it owns the only audible tail.
	RealtimeModulation.setBypassed(&s, false, 0);
	RealtimeModulation.processFrame(&s, 1.0f, -1.0f);
	if (!RealtimeModulation.setParams(&s, phaser)) { return 14; }
	float work[24] = {};
	if (!RealtimeModulation.processBlock(&s, Span(work), 2, 3) || s.line.written != 1) { return 15; }
	if (!RealtimeModulation.setParams(&s, phaser)) { return 16; }
	if (!RealtimeModulation.processBlock(&s, Span(work), 2, 5) || s.line.written != 0) { return 17; }
	RealtimeModulation.processFrame(&s, 0.25f, -0.25f);
	if (s.phaserLeft == 0.0f || !RealtimeModulation.setParams(&s, flanger)) { return 18; }
	RealtimeModulation.processFrame(&s, 0.0f, 0.0f);
	if (!RealtimeModulation.setParams(&s, chorus)) { return 19; }
	for (int i = 0; i < 24; i++) { work[i] = 0.0f; }
	if (!RealtimeModulation.processBlock(&s, Span(work), 2, 7) || s.phaserLeft != 0.0f || s.allPassRight[2] != 0.0f) { return 20; }
	if (s.line.written != 8 || !RealtimeModulation.setParams(&s, phaser)) { return 21; }
	for (int i = 0; i < 24; i++) {
		y = RealtimeModulation.processFrame(&s, 0.0f, 0.0f);
		if (i >= 8 && (y.left != 0.0f || y.right != 0.0f)) { return 22; }
	}
	return 0;
}

int main() {
	var mode = RealtimeModulation.studioControl(0);
	var fb = RealtimeModulation.studioControl(3);
	if (mode.id != "mode" || mode.step != 1.0f || fb.id != "feedback" || fb.minimum != -0.85f || fb.smoothingMs != 12.0f) { return 1; }
	if (RealtimeModulation.requiredFrames(RealtimeModulation.studio(768000, 1, 0.05f, 0.0f, 0.0f, 0.0f, true, 1234)) != 1236) { return 2; }
	if (RealtimeModulation.requiredFrames(RealtimeModulation.pedalFlanger(44100, 10, 333, 0, 500)) != 106) { return 3; }
	struct RealtimeModulationParams pedal = RealtimeModulation.pedalFlanger(8000, 1375, 500, 600, 1000);
	struct RealtimeModulationParams edited = RealtimeModulation.pedalFlanger(8000, 20000, 875, 1000, 230);
	struct RealtimeModulationParams studio = RealtimeModulation.studio(8000, 1, 0.8f, 0.5f, -0.75f, 1.0f);
	struct RealtimeModulationParams live = RealtimeModulation.studio(8000, 1, 0.8f, 0.5f, -0.75f, 1.0f, true);
	struct RealtimeModulationParams slowEdit = RealtimeModulation.studio(8000, 1, 8.0f, 1.0f, 0.4f, 0.25f);
	struct RealtimeModulationParams fastEdit = RealtimeModulation.studio(8000, 1, 8.0f, 1.0f, 0.4f, 0.25f, true);
	struct RealtimeModulationParams chorus = RealtimeModulation.studio(8000, 0, 0.8f, 0.0f, 0.25f, 1.0f);
	struct RealtimeModulationParams phaser = RealtimeModulation.studio(8000, 2, 0.8f, 0.5f, 0.25f, 1.0f);
	struct RealtimeModulationParams fastChorus = RealtimeModulation.studio(8000, 0, 0.8f, 0.0f, 0.25f, 1.0f, true);
	struct RealtimeModulationParams fastPhaser = RealtimeModulation.studio(8000, 2, 0.8f, 0.5f, 0.25f, 1.0f, true);
	if (!near(pedal.feedback, 0.54f) || !near(edited.mix, 0.23f)) { return 4; }
	var rate = RealtimeModulation.pedalChorusControl(0);
	var depth = RealtimeModulation.pedalChorusControl(1);
	var mix = RealtimeModulation.pedalChorusControl(2);
	if (rate.unit != "mHz" || rate.defaultValue != 1500.0f || rate.step != 1.0f || depth.defaultValue != 200.0f || mix.defaultValue != 0.0f) { return 5; }
	if (RealtimeModulation.requiredFrames(RealtimeModulation.pedalChorus(44100, 10, 500, 350)) != 707) { return 6; }
	var triangle = RealtimeModulation.pedalChorus(8000, 20000, 1000, 1000);
	var dry = RealtimeModulation.pedalChorus(8000, 1317, 0, 0);
	unsigned long long start = RuntimeCounters.allocations();
	int status = pedalChorus(triangle, dry, pedal);
	if (status != 0) { return 180 + status; }
	status = sweep(pedal);
	if (status != 0) { return 10 + status; }
	status = sweep(studio);
	if (status != 0) { return 30 + status; }
	status = sweep(live);
	if (status != 0) { return 50 + status; }
	for (int channels = 1; channels <= 2; channels++) {
		status = split(dry, triangle, channels);
		if (status != 0) { return 200 + status; }
		status = split(pedal, edited, channels);
		if (status != 0) { return 70 + status; }
		status = split(studio, slowEdit, channels);
		if (status != 0) { return 90 + status; }
		status = split(live, fastEdit, channels);
		if (status != 0) { return 110 + status; }
	}
	status = modes(chorus, studio, phaser);
	if (status != 0) { return 140 + status; }
	status = modes(fastChorus, live, fastPhaser);
	if (status != 0) { return 160 + status; }
	if (RuntimeCounters.allocationsSince(start) != 0ULL) { return 130; }
	return 0;
}
"""


def test_realtime_modulation(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    source = tmp_path / "ModulationCheck.btrc"
    source.write_text(SOURCE, encoding="utf-8")
    generated = tmp_path / f"modulation-{compiler}.c"
    executable = tmp_path / f"modulation-{compiler}"
    plan = _transpile(compiler, source, generated, request)
    if compiler == "btrc":
        reference = tmp_path / "modulation-reference.c"
        reference_plan = _transpile("python", source, reference, request)
        assert generated.read_bytes() == reference.read_bytes()
        assert plan.read_bytes() == reference_plan.read_bytes()

    cc = "/usr/bin/clang" if sys.platform == "darwin" and Path("/usr/bin/clang").is_file() else shutil.which("clang")
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=executable, cc=cc, compile_flags=["-O2"])
    result = subprocess.run([str(executable)], capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, f"stdout={result.stdout!r} stderr={result.stderr!r}"
