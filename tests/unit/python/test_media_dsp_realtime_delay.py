"""Stereo delay-line and feedback echo conformance on deterministic signals."""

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

@realtime
int delayLine() {
	// A non-power-of-two ring containing stale data and guard samples.
	float l[9];
	float r[9];
	for (int i = 0; i < 9; i++) { l[i] = 47.0f; r[i] = -47.0f; }
	struct StereoDelayLine line = {};
	if (!StereoDelayLines.bind(&line, &l[1], &r[1], 7)) { return 1; }
	if (StereoDelayLines.bind(&line, l, l, 7) || StereoDelayLines.bind(&line, l, r, 1)) { return 2; }
	StereoDelayLines.write(&line, 1.0f, -1.0f);
	struct EffectStereoFrame linear = StereoDelayLines.linear(&line, 1.25f, 1.75f);
	if (linear.left != 0.75f || linear.right != -0.25f) { return 3; }
	struct EffectStereoFrame cubic = StereoDelayLines.cubic(&line, 2.5f, 2.5f);
	if (cubic.left != -0.0625f || cubic.right != 0.0625f) { return 4; }
	for (int i = 0; i < 17; i++) {
		float x = (float)(i + 2);
		StereoDelayLines.write(&line, x, -x);
	}
	if (StereoDelayLines.read(&line, 7).left != 12.0f || StereoDelayLines.read(&line, 8).left != 0.0f) { return 5; }
	linear = StereoDelayLines.linear(&line, 1.25f, 6.5f);
	if (linear.left != 17.75f || linear.right != -12.5f) { return 6; }
	cubic = StereoDelayLines.cubic(&line, 2.25f, 4.5f);
	if (cubic.left != 16.75f || cubic.right != -14.5f) { return 7; }
	if (StereoDelayLines.cubic(&line, 1.5f, 6.0f).left != 0.0f || line.cursor != 4 || line.written != 7) { return 8; }
	StereoDelayLines.reset(&line);
	if (StereoDelayLines.read(&line, 1).left != 0.0f || StereoDelayLines.cubic(&line, 2.5f, 3.5f).right != 0.0f) { return 9; }
	// The wrapped float position can round up to the ring length.
	StereoDelayLines.write(&line, 1.0f, -1.0f);
	StereoDelayLines.write(&line, 0.0f, 0.0f);
	cubic = StereoDelayLines.cubic(&line, 2.000000238418579f, 2.000000238418579f);
	if (cubic.left != 1.0f || cubic.right != -1.0f) { return 11; }
	if (l[0] != 47.0f || l[8] != 47.0f || r[0] != -47.0f || r[8] != -47.0f) { return 10; }
	return 0;
}

@realtime
int impulse() {
	float l[8];
	float r[8];
	struct RealtimeDelayState s = {};
	struct RealtimeDelayParams echo = {3, 0.5f, 1.0f, true};
	if (!RealtimeDelay.bind(&s, l, r, 8, echo)) { return 1; }
	for (int i = 0; i < 12; i++) {
		struct EffectStereoFrame y = RealtimeDelay.processFrame(&s, i == 0 ? 1.0f : 0.0f, 0.0f);
		float left = i == 3 ? 0.5f : (i == 9 ? 0.125f : 0.0f);
		if (y.left != left || y.right != (i == 6 ? 0.25f : 0.0f)) { return 2; }
	}
	struct RealtimeDelayParams invalid = {8, 0.5f, 1.0f, false};
	if (RealtimeDelay.setParams(&s, invalid, 4) || RealtimeDelay.bind(&s, l, r, 8, invalid)) { return 3; }
	invalid.frames = 3;
	invalid.feedback = 1.0f;
	if (RealtimeDelay.setParams(&s, invalid, 0) || s.params.frames != 3 || s.line.written != 8) { return 4; }
	RealtimeDelay.reset(&s);
	for (int i = 0; i < 8; i++) {
		struct EffectStereoFrame y = RealtimeDelay.processFrame(&s, 0.0f, 0.0f);
		if (y.left != 0.0f || y.right != 0.0f) { return 5; }
	}
	RealtimeDelay.setBypassed(&s, true, 2);
	if (RealtimeDelay.processFrame(&s, 1.0f, -1.0f).left != 0.5f) { return 6; }
	if (RealtimeDelay.processFrame(&s, 1.0f, -1.0f).right != -1.0f || s.line.written != 0) { return 7; }
	RealtimeDelay.setBypassed(&s, false, 0);
	struct RealtimeDelayParams stereo = {5, 0.0f, 1.0f, false};
	if (!RealtimeDelay.setParams(&s, stereo, 4)) { return 8; }
	for (int i = 0; i < 4; i++) {
		struct EffectStereoFrame y = RealtimeDelay.processFrame(&s, 0.0f, 0.0f);
		if (y.left != 0.0f || y.right != 0.0f || s.time.value != 3.5f + 0.5f * (float)i) { return 9; }
	}
	if (s.feedback.value != 0.0f || s.cross.value != 0.0f) { return 10; }
	RealtimeDelay.processFrame(&s, 8.0f, -8.0f);
	for (int i = 0; i < 4; i++) { RealtimeDelay.processFrame(&s, 0.0f, 0.0f); }
	struct EffectStereoFrame saturated = RealtimeDelay.processFrame(&s, 0.0f, 0.0f);
	if (saturated.left != 4.0f || saturated.right != -4.0f) { return 11; }
	// A bypass edit must not truncate an in-flight parameter ramp. Replaying
	// the original target must not extend its deadline.
	stereo.mix = 0.0f;
	if (!RealtimeDelay.setParams(&s, stereo, 4)) { return 12; }
	RealtimeDelay.processFrame(&s, 0.0f, 0.0f);
	RealtimeDelay.setBypassed(&s, true, 4);
	RealtimeDelay.processFrame(&s, 0.0f, 0.0f);
	RealtimeDelay.setBypassed(&s, false, 0);
	if (!RealtimeDelay.setParams(&s, stereo, 4)) { return 13; }
	RealtimeDelay.processFrame(&s, 0.0f, 0.0f);
	if (s.mix.value != 0.25f) { return 14; }
	RealtimeDelay.processFrame(&s, 0.0f, 0.0f);
	if (s.mix.value != 0.0f || s.mix.remaining != 0) { return 15; }
	struct EffectStereoFrame dry = RealtimeDelay.processFrame(&s, 0.25f, -0.5f);
	if (dry.left != 0.25f || dry.right != -0.5f) { return 16; }
	return 0;
}

@realtime
int split(int channels) {
	float a[67];
	float b[67];
	float x[67];
	float y[67];
	float work[62];
	Span<float> block = Span(work);
	struct RealtimeDelayState direct = {};
	struct RealtimeDelayState packed = {};
	struct RealtimeDelayParams params = {41, 0.75f, 0.25f, false};
	if (!RealtimeDelay.bind(&direct, a, b, 67, params) || !RealtimeDelay.bind(&packed, x, y, 67, params)) { return 1; }
	if (RealtimeDelay.processBlock(&packed, block, 2, 32) || RealtimeDelay.processBlock(&packed, block, 3, 1)) { return 2; }
	if (packed.line.written != 0 || !RealtimeDelay.processBlock(&packed, block, channels, 0)) { return 3; }
	int pos = 0;
	for (int part = 0; part < 97; part++) {
		if (part == 9 || part == 31) {
			params.frames = part == 9 ? 7 : 65;
			params.mix = part == 9 ? 1.0f : 0.5f;
			params.pingPong = part == 9;
			if (!RealtimeDelay.setParams(&direct, params, 43) || !RealtimeDelay.setParams(&packed, params, 43)) { return 4; }
		}
		int frames = (part * 11) & 31;
		for (int j = 0; j < frames; j++) {
			float value = (float)(((pos + j) & 31) - 15) * 0.03125f;
			work[channels * j] = value;
			if (channels == 2) { work[channels * j + 1] = -0.5f * value; }
		}
		if (!RealtimeDelay.processBlock(&packed, block, channels, frames)) { return 5; }
		for (int j = 0; j < frames; j++) {
			float value = (float)(((pos + j) & 31) - 15) * 0.03125f;
			struct EffectStereoFrame frame = RealtimeDelay.processFrame(&direct, value, channels == 2 ? -0.5f * value : value);
			if (work[channels * j] != frame.left || (channels == 2 && work[channels * j + 1] != frame.right)) { return 6; }
		}
		pos += frames;
	}
	return 0;
}

@realtime
int studio(struct StudioDelayParams p, int channels) {
	float a[17];
	float b[17];
	float c[17];
	float d[17];
	float work[22];
	struct StudioDelayState s = {};
	struct StudioDelayState t = {};
	if (!StudioDelay.bind(&s, a, b, 17, p) || !StudioDelay.bind(&t, c, d, 17, p)) { return 1; }
	if (StudioDelay.processBlock(&s, Span(work), 2, 12) || StudioDelay.processBlock(&s, Span(work), 0, 0)) { return 2; }
	if (s.line.written != 0) { return 3; }
	struct StudioDelayParams bad = p;
	bad.frames = 16.0f;
	if (StudioDelay.setParams(&s, bad) || StudioDelay.bind(&s, c, d, 17, bad) || s.line.left != &a[0]) { return 4; }
	// Fractional impulse before the first wrap. The ping-pong input is
	// half the left impulse and only the first side can sound this soon.
	for (int i = 0; i < 4; i++) {
		struct EffectStereoFrame y = StudioDelay.processFrame(&s, i == 0 ? 1.0f : 0.0f, 0.0f);
		float expected = i < 2 ? 0.0f : (i == 2 ? -0.03125f : 0.28125f);
		if (y.left != expected || y.right != 0.0f) { return 5; }
	}
	bool crossed = false;
	for (int i = 0; i < 10; i++) {
		if (StudioDelay.processFrame(&s, 0.0f, 0.0f).right != 0.0f) { crossed = true; }
	}
	if (!crossed) { return 6; }
	StudioDelay.reset(&s);
	p.ducking = 1.0f;
	if (!StudioDelay.setParams(&s, p) || !StudioDelay.setParams(&t, p)) { return 7; }
	// A silent external detector leaves the original return unattenuated.
	for (int i = 0; i < 4; i++) {
		float x = i == 0 ? 1.0f : 0.0f;
		struct EffectStereoFrame wet = StudioDelay.processFrame(&s, x, 0.0f, 0.0f);
		struct EffectStereoFrame ducked = StudioDelay.processFrame(&t, x, 0.0f, 1.0f);
		if (i == 3 && !(wet.left == 0.28125f && ducked.left > 0.0f && ducked.left < wet.left)) { return 8; }
	}
	StudioDelay.setBypassed(&s, true, 2);
	StudioDelay.processFrame(&s, 0.0f, 0.0f);
	if (StudioDelay.processFrame(&s, -0.5f, 0.5f).left != -0.5f || s.line.written != 0) { return 9; }
	StudioDelay.setBypassed(&s, false, 0);
	StudioDelay.reset(&t);
	if (StudioDelay.processFrame(&s, 0.0f, 0.0f).left != 0.0f) { return 10; }
	StudioDelay.reset(&s);
	int pos = 0;
	for (int part = 0; part < 53; part++) {
		if (part == 8 || part == 21) {
			p.frames = part == 8 ? 13.25f : 7.75f;
			p.feedback = part == 8 ? 0.85f : 0.3f;
			p.pingPong = part != 8;
			p.lowPass = part == 8 ? 0.1f : 0.8f;
			p.highPass = part == 8 ? 0.01f : 0.05f;
			p.mix = part == 8 ? 0.25f : 0.5f;
			if (!StudioDelay.setParams(&s, p) || !StudioDelay.setParams(&t, p)) { return 11; }
		}
		int frames = 1 + ((part * 3) & 7);
		for (int i = 0; i < frames; i++) {
			float x = (float)(((pos + i) & 15) - 8) * 0.0625f;
			work[channels * i] = x;
			if (channels == 2) { work[channels * i + 1] = -0.25f * x; }
		}
		if (!StudioDelay.processBlock(&s, Span(work), channels, frames)) { return 12; }
		for (int i = 0; i < frames; i++) {
			float x = (float)(((pos + i) & 15) - 8) * 0.0625f;
			var frame = StudioDelay.processFrame(&t, x, channels == 2 ? -0.25f * x : x);
			if (frame.left != work[channels * i] || (channels == 2 && frame.right != work[channels * i + 1])) { return 13; }
		}
		pos += frames;
	}
	return 0;
}

@realtime
int studioEdits() {
	float left[16];
	float right[16];
	struct StudioDelayState state = {};
	var a = StudioDelay.prepareRealtime(8000, 8.0f, false, 0.2f, 1000.0f, 80.0f, 0.0f, 1.0f, 0.0f, 0.0005f);
	var b = StudioDelay.prepareRealtime(8000, 8.0f, true, 0.2f, 3000.0f, 300.0f, 0.0f, 1.0f, 0.0f, 0.0005f);
	if (b.transitionFrames != 4 || !StudioDelay.bind(&state, left, right, 16, a)) { return 1; }
	StudioDelay.processFrame(&state, 0.0f, 0.0f);
	for (int i = 1; i <= 4; i++) {
		// Repeated bank publication cannot move the deadline.
		if (!StudioDelay.setParams(&state, b)) { return 2; }
		StudioDelay.processFrame(&state, 1.0f, 0.0f);
		if (left[i] != 1.0f - (float)i * 0.125f || right[i] != 0.0f) { return 3; }
		if (i == 1 && !(state.lowPass.value > a.lowPass && state.lowPass.value < b.lowPass && state.highPass.value > a.highPass && state.highPass.value < b.highPass)) { return 4; }
	}
	if (state.lowPass.value != b.lowPass || state.highPass.value != b.highPass || state.cross.remaining != 0) { return 5; }
	if (!StudioDelay.setParams(&state, a)) { return 6; }
	StudioDelay.processFrame(&state, 0.0f, 1.0f);
	if (left[5] != 0.375f || right[5] != 0.25f) { return 7; }
	StudioDelay.reset(&state);
	if (state.cross.value != 0.0f || state.highPass.value != a.highPass || state.lowPass.remaining != 0) { return 8; }
	if (!StudioDelay.setParams(&state, b) || state.cross.value != 1.0f) { return 9; }
	StudioDelay.processFrame(&state, 0.0f, 0.0f);
	var immediate = StudioDelay.prepareRealtime(8000, 8.0f, false, 0.2f, 1000.0f, 80.0f, 0.0f, 1.0f, 0.0f, 0.0f);
	if (!StudioDelay.setParams(&state, immediate) || state.cross.value != 0.0f || state.lowPass.value != a.lowPass) { return 10; }
	return 0;
}

int main() {
	if (StudioDelay.control(1).id != "sync_division" || StudioDelay.control(7).defaultValue != 0.3f) { return 101; }
	struct StudioDelayParams prepared = StudioDelay.prepare(48000, 3.5f, true, 0.5f, 6500.0f, 120.0f, 0.0f, 1.0f);
	if (RealtimeDelay.echo(44100, 1, 0.0f, 1.0f).frames != 45) { return 1; }
	if (RealtimeDelay.echo(48000, 0, 0.0f, 1.0f).frames != 1) { return 2; }
	if (RealtimeDelay.requiredFrames(RealtimeDelay.echo(768000, 5000, 0.95f, 0.0f)) != 3840001) { return 3; }
	unsigned long long start = RuntimeCounters.allocations();
	int status = delayLine();
	if (status != 0) { return 10 + status; }
	status = impulse();
	if (status != 0) { return 30 + status; }
	status = split(1);
	if (status != 0) { return 50 + status; }
	status = split(2);
	if (status != 0) { return 60 + status; }
	status = studio(prepared, 1);
	if (status != 0) { return 110 + status; }
	prepared.separateMix = true;
	status = studio(prepared, 2);
	if (status != 0) { return 130 + status; }
	status = studioEdits();
	if (status != 0) { return 150 + status; }
	if (RuntimeCounters.allocationsSince(start) != 0ULL) { return 70; }
	return 0;
}
"""


def test_realtime_delay(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    source = tmp_path / "DelayCheck.btrc"
    source.write_text(SOURCE, encoding="utf-8")
    generated = tmp_path / f"delay-{compiler}.c"
    executable = tmp_path / f"delay-{compiler}"
    plan = _transpile(compiler, source, generated, request)
    if compiler == "btrc":
        reference = tmp_path / "delay-reference.c"
        reference_plan = _transpile("python", source, reference, request)
        assert generated.read_bytes() == reference.read_bytes()
        assert plan.read_bytes() == reference_plan.read_bytes()

    cc = "/usr/bin/clang" if sys.platform == "darwin" and Path("/usr/bin/clang").is_file() else shutil.which("clang")
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=executable, cc=cc, compile_flags=["-O2"])
    result = subprocess.run([str(executable)], capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, f"stdout={result.stdout!r} stderr={result.stderr!r}"
