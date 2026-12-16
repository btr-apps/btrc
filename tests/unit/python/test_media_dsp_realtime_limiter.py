"""Studio true peaks, rolling minima, pedal release and realtime safety."""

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
import Library.Media.DSP.RealtimeLimiter;

int controls() {
	var ceiling = RealtimeLimiter.studioControl(0);
	var rel = RealtimeLimiter.studioControl(1);
	var drive = RealtimeLimiter.studioControl(2);
	if (ceiling.id != "ceiling_db" || ceiling.defaultValue != -0.3f || ceiling.smoothingMs != 12.0f) { return 1; }
	if (rel.id != "release_ms" || rel.defaultValue != 80.0f || rel.smoothingMs != 0.0f) { return 2; }
	if (drive.id != "input_gain_db" || drive.minimum != -12.0f || drive.maximum != 24.0f) { return 3; }
	if (RealtimeLimiter.pedalControl(0).defaultValue != 950.0f || RealtimeLimiter.pedalControl(1).step != 1.0f) { return 4; }
	if (RealtimeLimiter.pedal(48000, 500, 0).releaseStep != RealtimeLimiter.pedal(48000, 500, 1).releaseStep) { return 5; }
	return 0;
}

@realtime int pedal(struct PedalLimiterParams p) {
	struct LimiterFollower l = {};
	struct LimiterFollower r = {};
	RealtimeLimiter.resetFollower(&l);
	RealtimeLimiter.resetFollower(&r);
	p.releaseStep = 0.1f;
	if (RealtimeLimiter.processChannel(&l, &p, 1.0f) != 0.5f) { return 1; }
	if (RealtimeLimiter.processChannel(&l, &p, -0.75f) != -0.375f) { return 2; }
	if (RealtimeLimiter.processChannel(&r, &p, -0.25f) != -0.25f) { return 3; }
	if (RealtimeLimiter.processChannel(&l, &p, 0.25f) != 0.1375f) { return 4; }
	RealtimeLimiter.resetFollower(&l);
	if (RealtimeLimiter.processChannel(&l, &p, -5.0f) != -0.5f || l.gain != 0.125f) { return 5; }
	p.ceiling = 0.0f;
	if (RealtimeLimiter.processChannel(&l, &p, 0.5f) != 0.0f || l.gain != 0.0f) { return 6; }
	return 0;
}

@realtime int rollingMinimum(struct RealtimeLimiterParams p) {
	struct RealtimeLimiterState s = {};
	if (!RealtimeLimiter.prepare(&s, p)) { return 1; }
	struct TruePeakHistory h = {};
	float window[LIMITER_LOOKAHEAD];
	for (int i = 0; i < LIMITER_LOOKAHEAD; i++) { window[i] = 1.0f; }
	bool full = false;
	// A declining overload fills every deque slot. Scan the actual last
	// 64 requests instead of relying on any queue ordering or indices.
	for (int i = 0; i < 384; i++) {
		float x = i < 3 * LIMITER_LOOKAHEAD ? 4.0f - (float)i * 0.01f : (i == 240 ? 5.0f : 0.25f);
		float peak = RealtimeLimiter.truePeak(&h, x);
		float required = 1.0f;
		if (peak > p.ceiling) { required = p.fast ? p.ceiling * (1.0f / peak) : p.ceiling / peak; }
		window[i & (LIMITER_LOOKAHEAD - 1)] = required;
		float expected = 1.0f;
		for (int j = 0; j < LIMITER_LOOKAHEAD; j++) {
			if (window[j] < expected) { expected = window[j]; }
		}
		struct EffectStereoFrame y = RealtimeLimiter.processFrame(&s, -0.25f * x, x);
		if (s.count < 1 || s.count > LIMITER_LOOKAHEAD || s.required[s.head] != expected) { return 2; }
		if (s.count == LIMITER_LOOKAHEAD) { full = true; }
		if (y.right > p.ceiling + 1.0e-6f || y.left != -0.25f * y.right) { return 3; }
	}
	if (!full || RealtimeLimiter.reductionDb(&s) < 10.0f) { return 4; }
	RealtimeLimiter.beginBlock(&s);
	if (RealtimeLimiter.reductionDb(&s) != 0.0f) { return 5; }
	// A quarter-rate wave peaking halfway between samples must engage
	// the limiter even though no individual input sample exceeds unity.
	RealtimeLimiter.reset(&s);
	struct TruePeakHistory limited = {};
	float maxPeak = 0.0f;
	for (int k = 0; k < 512; k++) {
		float sample = (k & 2) == 0 ? 1.0f : -1.0f;
		struct EffectStereoFrame pair = RealtimeLimiter.processFrame(&s, sample, 0.0f);
		float peak = RealtimeLimiter.truePeak(&limited, pair.left);
		if (peak > maxPeak) { maxPeak = peak; }
	}
	if (!(maxPeak > 0.95f && maxPeak <= 1.00001f)) { return 6; }
	return 0;
}

@realtime int latency(struct RealtimeLimiterParams p) {
	struct RealtimeLimiterState s = {};
	if (!RealtimeLimiter.prepare(&s, p)) { return 1; }
	struct TruePeakHistory meter = {};
	for (int i = 0; i < 7; i++) {
		float peak = RealtimeLimiter.truePeak(&meter, i < 2 ? 1.0f : 0.0f);
		if (i == 6 && peak != 2.0f * 0.6253289f) { return 2; }
	}
	for (int i = 0; i < 128; i++) {
		struct EffectStereoFrame y = RealtimeLimiter.processFrame(&s, i == 0 ? 0.25f : 0.0f, 0.0f);
		if (y.left != (i == 64 ? 0.25f : 0.0f) || y.right != 0.0f) { return 3; }
	}
	RealtimeLimiter.reset(&s);
	p.inputGain = 2.0f;
	if (!RealtimeLimiter.setParams(&s, p)) { return 4; }
	for (int n = 0; n < LIMITER_LOOKAHEAD; n++) {
		struct EffectStereoFrame silent = RealtimeLimiter.processFrame(&s, 0.125f, -0.125f);
		if (silent.left != 0.0f || silent.right != 0.0f) { return 5; }
	}
	RealtimeLimiter.setBypassed(&s, true, 4);
	for (int step = 1; step < 5; step++) {
		struct EffectStereoFrame fade = RealtimeLimiter.processFrame(&s, 0.0f, 0.0f);
		if (fade.left != 0.25f - (float)step * 0.03125f || fade.right != -fade.left) { return 6; }
	}
	RealtimeLimiter.reset(&s);
	struct EffectStereoFrame cleared = RealtimeLimiter.processFrame(&s, 0.0f, 0.0f);
	if (cleared.left != 0.0f || cleared.right != 0.0f || s.active.value != 0.0f || s.released != 1.0f) { return 7; }
	return 0;
}

// An independent peak-meter refresh may split a gain ramp between any
// two samples, including the one where a fast voice enters tolerance.
@realtime int meterSplit(struct RealtimeLimiterParams p) {
	struct RealtimeLimiterState whole = {};
	struct RealtimeLimiterState single = {};
	p.ceiling = 1.0f;
	p.inputGain = 1.0f;
	p.smoothingPole = 0.5f;
	if (!RealtimeLimiter.prepare(&whole, p) || !RealtimeLimiter.prepare(&single, p)) { return 1; }
	RealtimeLimiter.processFrame(&whole, 0.0f, 0.0f);
	RealtimeLimiter.processFrame(&single, 0.0f, 0.0f);
	p.inputGain = 1.125f;
	p.ceiling = 0.875f;
	if (!RealtimeLimiter.setParams(&whole, p) || !RealtimeLimiter.setParams(&single, p)) { return 2; }
	for (int n = 0; n < LIMITER_LOOKAHEAD + 32; n++) {
		RealtimeLimiter.beginBlock(&single);
		struct EffectStereoFrame a = RealtimeLimiter.processFrame(&whole, 0.25f, -0.125f);
		struct EffectStereoFrame b = RealtimeLimiter.processFrame(&single, 0.25f, -0.125f);
		if (a.left != b.left || a.right != b.right) { return 3; }
		if (whole.ceiling != single.ceiling || whole.inputGain != single.inputGain || whole.moving != single.moving) { return 4; }
	}
	if (whole.moving) { return 5; }
	// A fast voice stops one binary step below the 1e-6 tolerance. The
	// precise voice still reaches the requested value with this pole.
	float gap = p.fast ? 0.00000095367431640625f : 0.0f;
	if (whole.ceiling != p.ceiling + gap || whole.inputGain != p.inputGain - gap) { return 6; }
	// A stalled single-precision pole should become idle, then respond
	// immediately to a new target without a reset or a meter boundary.
	p.smoothingPole = uintBitsToFloat(0x3f7fffffu);
	p.inputGain = whole.inputGain + 0.01f;
	p.ceiling = whole.ceiling;
	if (!RealtimeLimiter.setParams(&whole, p)) { return 7; }
	RealtimeLimiter.processFrame(&whole, 0.0f, 0.0f);
	if (whole.moving || whole.inputGain != single.inputGain) { return 8; }
	p.smoothingPole = 0.5f;
	if (!RealtimeLimiter.setParams(&whole, p) || !whole.moving) { return 9; }
	RealtimeLimiter.processFrame(&whole, 0.0f, 0.0f);
	if (whole.inputGain <= single.inputGain) { return 10; }
	return 0;
}

@realtime int split(struct RealtimeLimiterParams p, struct RealtimeLimiterParams edit, int channels) {
	struct RealtimeLimiterState packed = {};
	struct RealtimeLimiterState direct = {};
	if (!RealtimeLimiter.prepare(&packed, p) || !RealtimeLimiter.prepare(&direct, p)) { return 1; }
	float work[130] = {};
	work[0] = 0.75f;
	if (RealtimeLimiter.processBlock(&packed, Span(work), 2, 66) || packed.primed || work[0] != 0.75f) { return 2; }
	struct RealtimeLimiterParams bad = {};
	if (RealtimeLimiter.setParams(&packed, bad) || packed.params.ceiling != p.ceiling) { return 3; }
	int pos = 0;
	for (int part = 0; part < 40; part++) {
		if (part == 8 && (!RealtimeLimiter.setParams(&direct, edit) || !RealtimeLimiter.setParams(&packed, edit))) { return 4; }
		int frames = 1 + ((part * 19) & 63);
		for (int i = 0; i < frames; i++) {
			int k = pos + i;
			float x = (float)(((k * k) & 511) - 256) * 0.01f;
			work[channels * i] = x;
			if (channels == 2) { work[channels * i + 1] = -0.25f * x; }
		}
		if (!RealtimeLimiter.processBlock(&packed, Span(work), channels, frames)) { return 5; }
		RealtimeLimiter.beginBlock(&direct);
		for (int i = 0; i < frames; i++) {
			int k = pos + i;
			float x = (float)(((k * k) & 511) - 256) * 0.01f;
			struct EffectStereoFrame y = RealtimeLimiter.processFrame(&direct, x, channels == 2 ? -0.25f * x : x);
			if (work[channels * i] != y.left || (channels == 2 && work[channels * i + 1] != y.right)) { return 6; }
			if (!(y.left <= direct.ceiling + 1.0e-6f && y.left >= -direct.ceiling - 1.0e-6f)) { return 7; }
		}
		if (packed.minimumGain != direct.minimumGain || packed.released != direct.released) { return 8; }
		pos += frames;
	}
	if (!(packed.ceiling < p.ceiling && packed.inputGain > p.inputGain)) { return 9; }
	return 0;
}

int main() {
	int status = controls();
	if (status != 0) { return status; }
	struct PedalLimiterParams linear = RealtimeLimiter.pedal(48000, 500);
	unsigned long long start = RuntimeCounters.allocations();
	status = pedal(linear);
	if (status != 0) { return 10 + status; }
	if (RuntimeCounters.allocationsSince(start) != 0ULL) { return 91; }
	for (int n = 0; n < 2; n++) {
		for rate in [8000, 44100, 96000, 768000] {
			struct RealtimeLimiterParams p = RealtimeLimiter.studio(rate, 0.0f, 80.0f, 0.0f, n == 1);
			struct RealtimeLimiterParams edit = RealtimeLimiter.studio(rate, -6.0f, 10.0f, 12.0f, n == 1);
			start = RuntimeCounters.allocations();
			status = rollingMinimum(p);
			if (status != 0) { return 20 + status; }
			status = latency(p);
			if (status != 0) { return 30 + status; }
			status = meterSplit(p);
			if (status != 0) { return 70 + status; }
			for (int channels = 1; channels <= 2; channels++) {
				status = split(p, edit, channels);
				if (status != 0) { return 40 + status; }
			}
			if (RuntimeCounters.allocationsSince(start) != 0ULL) { return 92; }
		}
	}
	return 0;
}
"""


def test_realtime_limiter(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    source = tmp_path / "LimiterCheck.btrc"
    source.write_text(SOURCE, encoding="utf-8")
    generated = tmp_path / f"limiter-{compiler}.c"
    executable = tmp_path / f"limiter-{compiler}"
    plan = _transpile(compiler, source, generated, request)
    if compiler == "btrc":
        reference = tmp_path / "limiter-reference.c"
        reference_plan = _transpile("python", source, reference, request)
        assert generated.read_bytes() == reference.read_bytes()
        assert plan.read_bytes() == reference_plan.read_bytes()

    cc = "/usr/bin/clang" if sys.platform == "darwin" and Path("/usr/bin/clang").is_file() else shutil.which("clang")
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=executable, cc=cc, compile_flags=["-O2"])
    result = subprocess.run([str(executable)], capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, f"stdout={result.stdout!r} stderr={result.stderr!r}"
