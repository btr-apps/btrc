"""Realtime studio and pedal EQ responses, automation and continuity."""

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
import Library.Media.DSP.RealtimeEq;
import Library.Media.DSP.Signal;

@realtime
bool near(float a, float b) {
	float d = a - b;
	return d > -0.000005f && d < 0.000005f;
}

// Three points of the impulse DFT: DC, a quarter of the sample rate,
// and Nyquist. Only the left channel receives the impulse.
@realtime
bool response(struct RealtimeEqParams p, float dc, float middle, float high) {
	struct RealtimeEqState s = {};
	if (!RealtimeEq.prepare(&s, p)) { return false; }
	float sum = 0.0f;
	float alt = 0.0f;
	float re = 0.0f;
	float im = 0.0f;
	for (int n = 0; n < 512; n++) {
		struct EffectStereoFrame y = RealtimeEq.processFrame(&s, n == 0 ? 1.0f : 0.0f, 0.0f);
		if (y.right != 0.0f) { return false; }
		sum += y.left;
		alt += (n & 1) == 0 ? y.left : -y.left;
		if ((n & 3) == 0) { re += y.left; }
		if ((n & 3) == 1) { im -= y.left; }
		if ((n & 3) == 2) { re -= y.left; }
		if ((n & 3) == 3) { im += y.left; }
	}
	return near(sum, dc) && near(alt, high) && near(re * re + im * im, middle * middle);
}

@realtime
int editBand(struct RealtimeEqParams p, struct RealtimeEqParams edited) {
	struct RealtimeEqState s = {};
	if (!RealtimeEq.prepare(&s, p)) { return 1; }
	// Q=1 low pass at f_s/4 has numerator [1, 2, 1]/3
	// and denominator [1, 0, 1/3].
	if (!near(RealtimeEq.processFrame(&s, 1.0f, 0.0f).left, 0.3333333333f)) { return 2; }
	if (!near(RealtimeEq.processFrame(&s, 0.0f, 0.0f).left, 0.6666666667f)) { return 3; }
	if (!near(RealtimeEq.processFrame(&s, 0.0f, 0.0f).left, 0.2222222222f)) { return 4; }
	float held = s.left.z1;
	if (!RealtimeEq.setParams(&s, edited) || held != s.left.z1 || s.current.g != p.g) { return 5; }
	RealtimeEq.processFrame(&s, 0.0f, 0.25f);
	if (!near(s.current.g, p.g * edited.smoothingPole + edited.g * (1.0f - edited.smoothingPole))) { return 6; }
	if (!(s.current.g < p.g && s.current.g > edited.g)) { return 7; }
	struct RealtimeEqParams bad = edited;
	bad.k = 0.0f;
	if (RealtimeEq.prepare(&s, bad) || RealtimeEq.setParams(&s, bad) || !s.primed) { return 8; }
	RealtimeEq.setBypassed(&s, true, 2);
	RealtimeEq.processFrame(&s, 0.25f, -0.5f);
	if (s.active.value != 0.5f) { return 9; }
	struct EffectStereoFrame dry = RealtimeEq.processFrame(&s, 0.25f, -0.5f);
	if (dry.left != 0.25f || dry.right != -0.5f || s.left.z1 != 0.0f || s.right.z2 != 0.0f || s.primed) { return 10; }
	RealtimeEq.setBypassed(&s, false, 2);
	struct EffectStereoFrame silent = RealtimeEq.processFrame(&s, 0.0f, 0.0f);
	if (silent.left != 0.0f || silent.right != 0.0f || s.active.value != 0.5f) { return 11; }
	RealtimeEq.processFrame(&s, 0.75f, -0.25f);
	RealtimeEq.reset(&s);
	if (s.left.z1 != 0.0f || s.left.z2 != 0.0f || s.right.z1 != 0.0f || s.right.z2 != 0.0f || s.active.value != 1.0f || s.current.g != edited.g) { return 12; }
	return 0;
}

@realtime
bool cascade(struct RealtimeEqParams lp, struct RealtimeEqParams off, bool live) {
	struct RealtimeEqState s = {};
	if (!RealtimeEq.prepare(&s, lp) || RealtimeEq.advance(&s) != 1.0f) { return false; }
	float y = RealtimeEq.filterChannel(&s, &s.left, 96.0f);
	if (!near(y, live ? 32.0f : 64.0f / 3.0f)) { return false; }
	RealtimeEq.filterChannel(&s, &s.right, 1e-24f, false);
	if ((s.right.z1 != 0.0f) != live) { return false; }
	RealtimeEq.advance(&s);
	RealtimeEq.filterChannel(&s, &s.right, 0.0f);
	if (s.right.z1 != 0.0f || s.right.z2 != 0.0f) { return false; }
	if (!RealtimeEq.setParams(&s, off)) { return false; }
	for (int i = 0; i < 16000; i++) {
		RealtimeEq.processFrame(&s, 0.25f, -0.5f);
	}
	struct EffectStereoFrame idle = RealtimeEq.processFrame(&s, 0.75f, -0.25f);
	if (s.moving || idle.left != 0.75f || idle.right != -0.25f) { return false; }
	if (s.left.z1 != 0.0f || s.left.z2 != 0.0f || s.right.z1 != 0.0f || s.right.z2 != 0.0f) { return false; }
	if (!RealtimeEq.setParams(&s, lp) || !s.moving) { return false; }
	struct EffectStereoFrame resumed = RealtimeEq.processFrame(&s, 0.0f, 0.0f);
	return resumed.left == 0.0f && resumed.right == 0.0f;
}

@realtime
bool split(struct RealtimeEqParams initial, struct RealtimeEqParams changed, int channels) {
	struct RealtimeEqState direct = {};
	struct RealtimeEqState packed = {};
	if (!RealtimeEq.prepare(&direct, initial) || !RealtimeEq.prepare(&packed, initial)) { return false; }
	float block[62];
	if (RealtimeEq.processBlock(&packed, Span(block), 2, 32) || RealtimeEq.processBlock(&packed, Span(block), 3, 0) || packed.primed) { return false; }
	int pos = 0;
	for (int part = 0; part < 47; part++) {
		if (part == 5 && (!RealtimeEq.setParams(&direct, changed) || !RealtimeEq.setParams(&packed, changed))) { return false; }
		if (part == 13 || part == 17) {
			RealtimeEq.setBypassed(&direct, part == 13, 29);
			RealtimeEq.setBypassed(&packed, part == 13, 29);
		}
		int frames = (part * 11) & 31;
		for (int i = 0; i < frames; i++) {
			block[i * channels] = (float)((pos + i) & 15) * 0.0625f;
			if (channels == 2) { block[i * channels + 1] = -0.25f; }
		}
		if (!RealtimeEq.processBlock(&packed, Span(block), channels, frames)) { return false; }
		for (int i = 0; i < frames; i++) {
			float x = (float)((pos + i) & 15) * 0.0625f;
			struct EffectStereoFrame y = RealtimeEq.processFrame(&direct, x, channels == 2 ? -0.25f : x);
			if (block[i * channels] != y.left || (channels == 2 && block[i * channels + 1] != y.right)) { return false; }
		}
		if (direct.left.z1 != packed.left.z1 || direct.right.z2 != packed.right.z2 || direct.current.m0 != packed.current.m0) { return false; }
		pos += frames;
	}
	return true;
}

int main() {
	var low = RealtimeEq.studioControl(0);
	var q = RealtimeEq.studioControl(3);
	var high = RealtimeEq.studioControl(25);
	var gain = RealtimeEq.pedalControl(1);
	if (low.id != "low_freq" || low.defaultValue != 120.0f || q.id != "mid_q" || q.unit != "Q" || high.id != "high_enabled") { return 1; }
	if (gain.unit != "mdB" || gain.maximum != 24000.0f || gain.step != 1.0f) { return 2; }
	struct RealtimeEqParams pedal = RealtimeEq.pedal(48000, 6021, 0, -6021);
	struct RealtimeEqParams step = RealtimeEq.pedal(48000, -6000, 4000, 13000, 12.0f);
	struct RealtimeEqParams limits = RealtimeEq.pedal(4000, -25000, 0, 25000);
	if (!near(limits.m0, 0.06309573f) || !near(limits.m2, 15.848932f) || !near(limits.k, 0.94083549f)) { return 3; }
	if (!near(pedal.g, 0.03219526f) || !near(pedal.k, 0.27909595f)) { return 4; }
	struct EqHistory history = {};
	unsigned long long start = RuntimeCounters.allocations();
	if (!near(RealtimeEq.pedalChannel(&history, &pedal, 1.0f), 0.671729597f)) { return 5; }
	if (!near(RealtimeEq.pedalChannel(&history, &pedal, 0.0f), 0.131766928f)) { return 6; }
	if (!split(pedal, step, 1) || !split(pedal, step, 2) || RuntimeCounters.allocationsSince(start) != 0ULL) { return 7; }
	for (int i = 0; i < 2; i++) {
		bool live = i != 0;
		int rate = live ? 48000 : 44100;
		float hz = (float)rate * 0.25f;
		struct RealtimeEqParams lp = RealtimeEq.studio(rate, DSP_SVF_LOWPASS, hz, 1.0f, fast=live);
		struct RealtimeEqParams hp = RealtimeEq.studio(rate, DSP_SVF_HIGHPASS, hz, 1.0f, fast=live);
		struct RealtimeEqParams bell = RealtimeEq.studio(rate, DSP_SVF_PEAK, hz, 1.0f, 12.04119983f, fast=live);
		struct RealtimeEqParams shelf = RealtimeEq.studio(rate, DSP_SVF_LOW_SHELF, hz, 0.70710678f, 12.04119983f, fast=live);
		struct RealtimeEqParams treble = RealtimeEq.studio(rate, DSP_SVF_HIGH_SHELF, hz, 0.70710678f, 12.04119983f, fast=live);
		struct RealtimeEqParams edit = RealtimeEq.studio(rate, DSP_SVF_PEAK, 900.0f, 1.2f, 3.0f, fast=live);
		struct RealtimeEqParams off = RealtimeEq.studio(rate, DSP_SVF_PEAK, hz, 1.0f, 0.005f, fast=live);
		start = RuntimeCounters.allocations();
		if (!response(lp, 1.0f, 1.0f, 0.0f) || !response(hp, 0.0f, 1.0f, 1.0f)) { return 8; }
		if (!near(bell.k, 0.78539816f) || !response(bell, 1.0f, 4.0f, 1.0f)) { return 9; }
		if (!response(shelf, 4.0f, 2.0f, 1.0f) || !response(treble, 1.0f, 2.0f, 4.0f)) { return 10; }
		if (!response(off, 1.0f, 1.0f, 1.0f)) { return 11; }
		int status = editBand(lp, edit);
		if (status != 0) { return 20 + status; }
		if (!split(treble, edit, 1) || !split(lp, shelf, 2)) { return 12; }
		if (!cascade(lp, off, live)) { return 13; }
		if (RuntimeCounters.allocationsSince(start) != 0ULL) { return 14; }
	}
	return 0;
}
"""


def test_realtime_eq(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    source = tmp_path / "EqCheck.btrc"
    source.write_text(SOURCE, encoding="utf-8")
    generated = tmp_path / f"eq-{compiler}.c"
    executable = tmp_path / f"eq-{compiler}"
    plan = _transpile(compiler, source, generated, request)
    if compiler == "btrc":
        reference = tmp_path / "eq-reference.c"
        reference_plan = _transpile("python", source, reference, request)
        assert generated.read_bytes() == reference.read_bytes()
        assert plan.read_bytes() == reference_plan.read_bytes()

    cc = "/usr/bin/clang" if sys.platform == "darwin" and Path("/usr/bin/clang").is_file() else shutil.which("clang")
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=executable, cc=cc, compile_flags=["-O2"])
    result = subprocess.run([str(executable)], capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, f"stdout={result.stdout!r} stderr={result.stderr!r}"
