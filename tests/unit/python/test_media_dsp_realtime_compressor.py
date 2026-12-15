"""Compressor voicings, keying, automation, bypass and callback safety."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.unit.python.test_network_runtime import _transpile

SOURCE = r"""
import Library.Core.Math;
import Library.Core.Memory.RuntimeCounters;
import Library.Media.DSP.EffectControls;
import Library.Media.DSP.RealtimeCompressor;

int controls() {
	var ratio = RealtimeCompressor.studioControl(1);
	var circuit = RealtimeCompressor.studioControl(7);
	if (ratio.id != "ratio" || ratio.defaultValue != 4.0f || ratio.smoothingMs != 12.0f || RealtimeCompressor.studioControl(1, true).smoothingMs != 0.0f) { return 1; }
	if (circuit.id != "mode" || circuit.mapped(0.48f) != 1.0f || circuit.mapped(1.0f) != 2.0f) { return 2; }
	for (int i = 0; i < 9; i++) {
		var control = RealtimeCompressor.studioControl(i);
		if (control.mapped(0.0f) != control.minimum || control.mapped(1.0f) != control.maximum) { return 3; }
	}
	for (int i = 0; i < 5; i++) {
		var control = RealtimeCompressor.pedalControl(i);
		if (control.step != 1.0f || control.bounded(control.defaultValue) != control.defaultValue) { return 4; }
	}
	return 0;
}

@realtime
int pedal(struct PedalCompressorParams p) {
	struct CompressorFollower left = {};
	struct CompressorFollower right = {};
	p.attackPole = 0.0f;
	p.releasePole = 0.5f;
	if (RealtimeCompressor.processChannel(&left, &p, -0.75f) != -0.5f) { return 1; }
	if (RealtimeCompressor.processChannel(&right, &p, 0.125f) != 0.125f) { return 2; }
	if (left.envelope != 0.75f || right.envelope != 0.125f) { return 3; }
	if (RealtimeCompressor.processChannel(&left, &p, 0.0f) != 0.0f || left.envelope != 0.375f) { return 4; }
	p.threshold = 0.0f;
	if (RealtimeCompressor.processChannel(&right, &p, 4.0f) != 2.0f) { return 5; }
	p.threshold = 0.001f;
	RealtimeCompressor.resetFollower(&left);
	for (int n = 0; n < 2048; n++) {
		float x = (float)(n + 1) * 0.001953125f;
		float expected = x - (x - p.threshold) * p.slope;
		float actual = RealtimeCompressor.processChannel(&left, &p, x);
		if (!(actual > expected - 1.0e-6f && actual < expected + 1.0e-6f)) { return 6; }
	}
	RealtimeCompressor.resetFollower(&left);
	if (left.envelope != 0.0f) { return 7; }
	return 0;
}

@realtime
int linked(struct RealtimeCompressorParams p, struct RealtimeCompressorParams highPass) {
	struct RealtimeCompressorState s = {};
	if (!RealtimeCompressor.prepare(&s, p)) { return 1; }
	// The sidechain key must duck both lanes without leaking into either.
	for (int i = 0; i < 1600; i++) {
		struct CompressorKey key = {};
		RealtimeCompressor.addKey(&s, &key, 1.0f);
		RealtimeCompressor.advance(&s, key);
		if (RealtimeCompressor.applyChannel(&s, 0, 0.0f) != 0.0f) { return 2; }
	}
	if (!(s.peakReductionDb > 8.9f && s.peakReductionDb < 9.1f && s.peakInputDb > -0.1f && s.peakInputDb < 0.1f)) { return 3; }
	float l = RealtimeCompressor.applyChannel(&s, 0, 0.5f);
	float r = RealtimeCompressor.applyChannel(&s, 1, -0.25f);
	if (!(l > 0.17f && l < 0.19f) || l != -2.0f * r) { return 4; }
	struct CompressorKey missing = {};
	for (int i = 0; i < 2000; i++) { RealtimeCompressor.advance(&s, missing); }
	if (s.gain != 1.0f) { return 5; }
	RealtimeCompressor.reset(&s);
	if (s.envelopeDb != -120.0f || s.peakReductionDb != 0.0f || s.peakInputDb != -96.0f || s.rmsSquare != 0.0f) { return 6; }
	if (!RealtimeCompressor.setParams(&s, highPass)) { return 7; }
	for (int i = 0; i < 2000; i++) { RealtimeCompressor.processFrame(&s, 1.0f, 0.0f); }
	if (s.gain != 1.0f || s.right.ic2 != 0.0f || s.left.ic2 < 0.99f) { return 8; }
	highPass.ratio = 0.0f;
	if (RealtimeCompressor.setParams(&s, highPass) || s.params.ratio != p.ratio || s.left.ic2 < 0.99f) { return 9; }
	return 0;
}

// Match the original transfer expressions on targets that can fuse a multiply-add.
// A one-bit detector change is enough to move subsequent gain and meter samples.
int detectorRounding(struct RealtimeCompressorParams p) {
	struct RealtimeCompressorState s = {};
	p.rmsPole = 0.0f;
	if (!RealtimeCompressor.prepare(&s, p)) { return 1; }
	for (int i = 0; i < 512; i++) {
		float a = (float)((i * 73) % 257 - 128) * 0.00390625f;
		float b = (float)((i * 43) % 251 - 125) * 0.00390625f;
		float filtered[2];
		for (int ch = 0; ch < 2; ch++) {
			float x = ch == 0 ? a : b;
			float first = ch == 0 ? s.left.ic1 : s.right.ic1;
			float second = ch == 0 ? s.left.ic2 : s.right.ic2;
			float v3 = x - second;
			float v1 = p.filter.a1 * first + p.filter.a2 * v3;
			float v2 = second + p.filter.a2 * first + p.filter.a3 * v3;
			filtered[ch] = p.fast ? x - 1.41421356f * v1 - v2 : p.filter.m0 * x + p.filter.m1 * v1 + p.filter.m2 * v2;
		}
		struct CompressorKey key = {};
		RealtimeCompressor.addKey(&s, &key, a);
		RealtimeCompressor.addKey(&s, &key, b);
		float peak = Math.fmax(Math.fabs(filtered[0]), Math.fabs(filtered[1]));
		if (key.peak != peak) { return 2; }
		RealtimeCompressor.beginBlock(&s);
		RealtimeCompressor.advance(&s, key);
		if (p.fast) {
			float mean = 0.5f * (filtered[0] * filtered[0] + filtered[1] * filtered[1]);
			if (s.rmsSquare != mean) { return 3; }
		} else {
			float peakPart = peak * 0.7f;
			float rmsPart = Math.sqrt(s.rmsSquare) * 0.3f;
			if (s.peakInputDb != 20.0f * Math.log10(peakPart + rmsPart)) { return 4; }
		}
	}
	return 0;
}

@realtime
int split(struct RealtimeCompressorParams p, struct RealtimeCompressorParams edit, int channels) {
	struct RealtimeCompressorState direct = {};
	struct RealtimeCompressorState packed = {};
	if (!RealtimeCompressor.prepare(&direct, p) || !RealtimeCompressor.prepare(&packed, p)) { return 1; }
	float work[62];
	if (RealtimeCompressor.processBlock(&packed, Span(work), 2, 32) || RealtimeCompressor.processBlock(&packed, Span(work), 3, 1) || packed.primed) { return 2; }
	int pos = 0;
	for (int part = 0; part < 101; part++) {
		if (part == 19) {
			if (!RealtimeCompressor.setParams(&direct, edit) || !RealtimeCompressor.setParams(&packed, edit)) { return 3; }
			if (direct.thresholdDb != p.thresholdDb || direct.ratio != (p.fast ? edit.ratio : p.ratio)) { return 4; }
		}
		if (part == 55 || part == 67) {
			RealtimeCompressor.setBypassed(&direct, part == 55, 47);
			RealtimeCompressor.setBypassed(&packed, part == 55, 47);
		}
		int frames = (part * 11) & 31;
		for (int j = 0; j < frames; j++) {
			int n = pos + j;
			float x = n == 0 ? 1.0f : (n < 200 ? 0.0f : ((float)((n * n) & 255) - 128.0f) * 0.005f);
			work[channels * j] = x;
			if (channels == 2) { work[channels * j + 1] = -0.25f * x; }
		}
		if (!RealtimeCompressor.processBlock(&packed, Span(work), channels, frames)) { return 5; }
		RealtimeCompressor.beginBlock(&direct);
		for (int j = 0; j < frames; j++) {
			int n = pos + j;
			float x = n == 0 ? 1.0f : (n < 200 ? 0.0f : ((float)((n * n) & 255) - 128.0f) * 0.005f);
			struct EffectStereoFrame y = RealtimeCompressor.processFrame(&direct, x, channels == 2 ? -0.25f * x : x);
			if (work[channels * j] != y.left || (channels == 2 && work[channels * j + 1] != y.right)) { return 6; }
			if (part == 60 && (y.left != x || direct.primed || direct.envelopeDb != -120.0f || direct.left.previousOutput != 0.0f || direct.left.ic2 != 0.0f)) { return 7; }
		}
		if (packed.envelopeDb != direct.envelopeDb || packed.peakReductionDb != direct.peakReductionDb || packed.peakInputDb != direct.peakInputDb) { return 8; }
		pos += frames;
	}
	if (p.mode == (int)COMPRESSOR_FET && packed.left.previousInput == 0.0f) { return 9; }
	if (p.mode == (int)COMPRESSOR_OPTO && packed.optoTailDb < packed.envelopeDb) { return 10; }
	return 0;
}

int main() {
	int status = controls();
	if (status != 0) { return status; }
	struct PedalCompressorParams linear = RealtimeCompressor.pedal(48000, 250, 2000);
	unsigned long long start = RuntimeCounters.allocations();
	status = pedal(linear);
	if (status != 0) { return 10 + status; }
	if (RuntimeCounters.allocationsSince(start) != 0ULL) { return 90; }
	for (int n = 0; n < 2; n++) {
		bool fast = n == 1;
		struct RealtimeCompressorParams std = RealtimeCompressor.studio(8000, -12.0f, 4.0f, 1.0f, 10.0f, 0.0f, 0.0f, 1.0f, 0, 0.0f, fast);
		struct RealtimeCompressorParams hp = RealtimeCompressor.studio(8000, -12.0f, 4.0f, 1.0f, 10.0f, 0.0f, 0.0f, 1.0f, 0, 150.0f, fast);
		start = RuntimeCounters.allocations();
		status = detectorRounding(hp);
		if (status != 0) { return 50 + status; }
		status = linked(std, hp);
		if (status != 0) { return 20 + status; }
		if (RuntimeCounters.allocationsSince(start) != 0ULL) { return 91; }
		for rate in [8000, 44100, 96000, 768000] {
			for (int mode = 0; mode < 3; mode++) {
				struct RealtimeCompressorParams p = RealtimeCompressor.studio(rate, -20.0f, 4.0f, 0.2f, 40.0f, 0.0f, 0.0f, 1.0f, mode, 130.0f, fast);
				struct RealtimeCompressorParams edit = RealtimeCompressor.studio(rate, -34.0f, 12.0f, 0.8f, 1200.0f, 5.0f, 7.0f, 0.75f, mode, 80.0f, fast);
				for (int channels = 1; channels <= 2; channels++) {
					start = RuntimeCounters.allocations();
					status = split(p, edit, channels);
					if (status != 0) { print(f"split {rate} {mode} {channels} {n}"); return 30 + status; }
					if (RuntimeCounters.allocationsSince(start) != 0ULL) { return 92; }
				}
			}
		}
	}
	return 0;
}
"""


def test_realtime_compressor(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    source = tmp_path / "CompressorCheck.btrc"
    source.write_text(SOURCE, encoding="utf-8")
    generated = tmp_path / f"compressor-{compiler}.c"
    executable = tmp_path / f"compressor-{compiler}"
    plan = _transpile(compiler, source, generated, request)
    if compiler == "btrc":
        reference = tmp_path / "compressor-reference.c"
        reference_plan = _transpile("python", source, reference, request)
        assert generated.read_bytes() == reference.read_bytes()
        assert plan.read_bytes() == reference_plan.read_bytes()

    cc = "/usr/bin/clang" if sys.platform == "darwin" and Path("/usr/bin/clang").is_file() else shutil.which("clang")
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=executable, cc=cc, compile_flags=["-O2"])
    result = subprocess.run([str(executable)], capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, f"stdout={result.stdout!r} stderr={result.stderr!r}"
