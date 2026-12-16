"""Shared realtime drive and automation contracts through both BTRC frontends."""

import subprocess
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.unit.python.test_network_runtime import _transpile

SOURCE = r"""
import Library.Core.Math;
import Library.Core.Memory.RuntimeCounters;
import Library.Media.DSP.EffectControls;
import Library.Media.DSP.RealtimeDrive;

@realtime
bool block(struct RealtimeDriveState* state, Span<float> samples, int channels, int frames) {
	return RealtimeDrive.processBlock(state, samples, channels, frames);
}

int controls() {
	var model = RealtimeDrive.ampControl(0);
	if (model.id != "model" || model.defaultValue != 4.0f || model.mapped(0.80f) != 5.0f) { return 1; }
	if (RealtimeDrive.ampControl(3).id != "cab_select" || RealtimeDrive.ampControl(4).id != "output_db") { return 2; }
	if (model.smoothingMs != 12.0f || RealtimeDrive.ampControl(3).smoothingMs != 12.0f) { return 10; }
	var f = EffectControl("hz", "Frequency", "Hz", 20.0f, 20000.0f, 200.0f, 12.0f, true);
	if (f.mapped(-1.0f) != 20.0f || f.mapped(2.0f) != 20000.0f) { return 3; }
	if (fabsf(f.normalized(f.mapped(0.35f)) - 0.35f) > 1.0e-6f) { return 4; }
	struct EffectRamp ramp;
	EffectControls.reset(&ramp, 0.0f);
	EffectControls.setTarget(&ramp, 1.0f, 4);
	if (EffectControls.next(&ramp) != 0.25f) { return 5; }
	EffectControls.setTarget(&ramp, 1.0f, 4);
	if (EffectControls.next(&ramp) != 0.5f) { return 6; }
	EffectControls.setTarget(&ramp, 0.0f, 2);
	if (EffectControls.next(&ramp) != 0.25f || EffectControls.next(&ramp) != 0.0f || ramp.remaining != 0) { return 7; }
	EffectControls.setTarget(&ramp, 0.7f, 0);
	if (EffectControls.next(&ramp) != 0.7f) { return 8; }
	float a = EffectControls.smoothingPole(48000, 12.0f);
	float b = EffectControls.smoothingPole(96000, 12.0f);
	if (fabsf(a - b * b) > 1.0e-6f || EffectControls.smooth(0.0f, 1.0f, a) != 1.0f - a) { return 9; }
	return 0;
}

int curves() {
	for (int i = -64; i <= 64; i++) {
		float x = (float)i / 64.0f;
		float d = x * 2.0f;
		float od = tanhf(d >= 0.0f ? d * 1.4f : d * 1.4f * 0.85f);
		float clipped = Math.fclamp(d * 2.8f, -0.78f, 0.78f);
		float fuzz = tanhf(clipped * 1.6f + 0.18f * clipped * clipped);
		float tube = tanhf(d + 0.22f * d * d - 0.04f) + 0.03997868f;
		if (fabsf(RealtimeDrive.ampShape(x, 2.0f, 0) - od) > 1.0e-6f) { return 11; }
		if (fabsf(RealtimeDrive.ampShape(x, 2.0f, 1) - fuzz) > 1.0e-6f) { return 12; }
		if (fabsf(RealtimeDrive.ampShape(x, 2.0f, 2) - tube) > 1.0e-6f) { return 13; }
		if (fabsf(RealtimeDrive.ampShape(x, 2.0f, 0, true) - od) > 0.001f) { return 14; }
		float bounded = Math.fclamp(d, -1.0f, 1.0f);
		if (fabsf(dspDriveShape(x, 2.0f, 0) - (bounded - bounded * bounded * bounded / 3.0f)) > 1.0e-6f) { return 15; }
	}
	if (fabsf(dspDriveShape(-1.0f, 2.0f, 2) + 0.53333333f) > 1.0e-6f) { return 16; }
	if (fabsf(dspDriveShape(1.0f, 2.0f, 4) - 0.76666667f) > 1.0e-6f) { return 17; }
	return 0;
}

int split(struct RealtimeDriveParams p, int channels) {
	struct RealtimeDriveState single;
	struct RealtimeDriveState chunks;
	float samples[194];
	float input[97];
	int sizes[6] = {1, 13, 97, 2, 19, 53};
	float energy = 0.0f;
	int n = 0;
	unsigned long long before = RuntimeCounters.allocations();
	RealtimeDrive.prepare(&single, p);
	RealtimeDrive.prepare(&chunks, p);
	if (block(&chunks, Span(samples), 2, 98) || block(&chunks, Span(samples), 0, 1) || block(&chunks, Span(samples), 1, -1)) { return 21; }
	if (!block(&chunks, Span(samples), channels, 0)) { return 22; }
	for (int part = 0; part < 36; part++) {
		int count = sizes[part % 6];
		if (part == 2) {
			p.drive *= 1.25f;
			p.mix = 0.8f;
			p.toneG *= 0.75f;
			RealtimeDrive.setParams(&single, p);
			RealtimeDrive.setParams(&chunks, p);
		}
		if (!p.guitar && (part == 8 || part == 9)) {
			if (part == 8) { p.cab = (p.cab + 1) % 4; }
			RealtimeDrive.setParams(&single, p);
			RealtimeDrive.setParams(&chunks, p);
		}
		for (int i = 0; i < count; i++) {
			float time = (float)(n + i) / (float)p.sampleRate;
			float x = n + i == 0 ? 1.0f : 0.6f * sinf(6.2831853f * time * (200.0f + time * 100000.0f));
			input[i] = x;
			samples[i * channels] = x;
			if (channels == 2) { samples[i * 2 + 1] = 0.0f; }
		}
		if (!block(&chunks, Span(samples), channels, count)) { return 23; }
		for (int i = 0; i < count; i++) {
			float x = input[i];
			var frame = RealtimeDrive.processFrame(&single, x, channels == 2 ? 0.0f : x);
			if (samples[i * channels] != frame.left || !Math.isFinite(frame.left)) { return 24; }
			if (channels == 2 && (samples[i * 2 + 1] != frame.right || fabsf(frame.right) > 0.001f)) { return 25; }
			if (channels == 1 && frame.left != frame.right) { return 26; }
			energy += frame.left * frame.left;
		}
		n += count;
	}
	if (RuntimeCounters.allocationsSince(before) != 0ULL) { return 27; }
	if (!(energy > 0.1f)) { return 28; }
	return 0;
}

int transitions() {
	struct RealtimeDriveState state;
	struct RealtimeDriveState reference;
	struct RealtimeDriveParams p = RealtimeDrive.guitarParams(48000, 1);
	struct RealtimeDriveParams q = RealtimeDrive.ampParams(48000, 5);
	RealtimeDrive.prepare(&state, p);
	RealtimeDrive.prepare(&reference, p);
	float x = 0.25f;
	for (int i = 0; i < 200; i++) {
		RealtimeDrive.processFrame(&state, x, -x);
		RealtimeDrive.processFrame(&reference, x, -x);
	}
	RealtimeDrive.setBypassed(&state, true, 32);
	for (int i = 1; i <= 32; i++) {
		var frame = RealtimeDrive.processFrame(&state, x, -x);
		var wet = RealtimeDrive.processFrame(&reference, x, -x);
		float amount = (float)i / 32.0f;
		if (fabsf(frame.left - (amount * x + (1.0f - amount) * wet.left)) > 1.0e-6f) { return 31; }
	}
	if (RealtimeDrive.processFrame(&state, -x, x).left != -x) { return 32; }
	RealtimeDrive.setBypassed(&state, false, 4);
	for (int i = 0; i < 32; i++) {
		if (RealtimeDrive.processFrame(&state, 0.0f, 0.0f).left != 0.0f) { return 33; }
	}
	RealtimeDrive.setParams(&state, q, 30);
	RealtimeDrive.setParams(&state, p, 20);
	for (int i = 0; i < 50; i++) {
		var frame = RealtimeDrive.processFrame(&state, x, -x);
		if (!Math.isFinite(frame.left) || !Math.isFinite(frame.right)) { return 34; }
	}
	if (state.transition.remaining != 0 || !state.current.params.guitar) { return 35; }
	RealtimeDrive.reset(&state);
	RealtimeDrive.prepare(&reference, p);
	for (int i = 0; i < 128; i++) {
		var a = RealtimeDrive.processFrame(&state, x, x);
		var b = RealtimeDrive.processFrame(&reference, x, x);
		if (a.left != b.left || a.right != b.right) { return 36; }
	}
	RealtimeDrive.setBypassed(&state, true, 10);
	RealtimeDrive.processFrame(&state, -x, x);
	RealtimeDrive.processFrame(&reference, -x, x);
	float extra = RealtimeDrive.processExtraChannel(&state, -x);
	var expected = RealtimeDrive.processFrame(&reference, x, -x);
	if (state.active.remaining != 9 || fabsf(extra - (expected.right * 0.9f - x * 0.1f)) > 1.0e-6f) { return 37; }
	RealtimeDrive.setBypassed(&state, false, 2);
	RealtimeDrive.processFrame(&state, x, x);
	if (fabsf(state.active.value - 0.95f) > 1.0e-6f) { return 38; }
	RealtimeDrive.processFrame(&state, x, x);
	if (state.active.value != 1.0f) { return 39; }
	return 0;
}

int liveModelChanges(bool fast) {
	struct RealtimeDriveState live;
	struct RealtimeDriveState reference;
	struct RealtimeDriveState prepared;
	struct RealtimeDriveParams p = RealtimeDrive.ampParams(48000, 1, 2.0f, 0.35f, 2, -3.0f, 0.9f, fast);
	unsigned long long before = RuntimeCounters.allocations();
	RealtimeDrive.prepare(&live, p);
	for (int i = 0; i < 75; i++) {
		RealtimeDrive.processFrame(&live, 0.25f, -0.10f);
	}
	int models[4] = {5, 5, 3, 3};
	int cabinets[4] = {2, 1, 0, 3};
	for (int n = 0; n < 4; n++) {
		var next = RealtimeDrive.ampParams(48000, models[n], 4.0f, 0.75f, cabinets[n], -8.0f, 0.6f, fast);
		/* A compatible change replaces only parameters and coefficients. */
		reference = live;
		RealtimeDrive.prepare(&prepared, next);
		reference.current.params = next;
		reference.current.center = prepared.current.center;
		for (int stage = 0; stage < 5; stage++) {
			reference.current.cabinet[stage] = prepared.current.cabinet[stage];
		}
		RealtimeDrive.setParams(&live, next, 0);
		for (int i = 0; i < 64; i++) {
			float x = i == 0 ? 0.5f : -0.2f;
			var a = RealtimeDrive.processFrame(&live, x, -x);
			var b = RealtimeDrive.processFrame(&reference, x, -x);
			if (a.left != b.left || a.right != b.right) { return 41; }
		}
	}
	/* A pedal model change still starts with clean histories. */
	RealtimeDrive.prepare(&live, RealtimeDrive.guitarParams(48000, 2));
	RealtimeDrive.processFrame(&live, 0.5f, -0.5f);
	RealtimeDrive.setParams(&live, RealtimeDrive.guitarParams(48000, 3), 0);
	var silence = RealtimeDrive.processFrame(&live, 0.0f, 0.0f);
	if (silence.left != 0.0f || silence.right != 0.0f) { return 42; }
	if (RuntimeCounters.allocationsSince(before) != 0ULL) { return 43; }
	return 0;
}

@realtime
int ampAutomation(int rate, bool fast) {
	struct RealtimeDriveParams a = RealtimeDrive.ampParams(rate, 0, 3.0f, 0.40f, 1, -4.0f, 0.8f, fast);
	struct RealtimeDriveParams b = RealtimeDrive.ampParams(rate, 5, 3.0f, 0.40f, 3, -4.0f, 0.8f, fast);
	struct RealtimeDriveParams c = RealtimeDrive.ampParams(rate, 3, 3.0f, 0.40f, 2, -4.0f, 0.8f, fast);
	struct RealtimeDriveState voice = {};
	RealtimeDrive.prepare(&voice, c);
	RealtimeDrive.setParams(&voice, a);
	if (voice.transition.remaining != 0) { return 51; }
	for (int i = 0; i < 64; i++) { RealtimeDrive.processFrame(&voice, 0.2f, -0.3f); }
	struct RealtimeDriveState old = voice;
	struct RealtimeDriveState next = voice;
	RealtimeDrive.setParams(&next, b, 0);
	int frames = EffectControls.rampFrames(rate);
	RealtimeDrive.setParams(&voice, b);
	for (int i = 1; i <= frames; i++) {
		// Host banks can republish an unchanged control in the middle of a fade.
		if (i == 3) { RealtimeDrive.setParams(&voice, b); }
		var x = RealtimeDrive.processFrame(&old, 0.1f, -0.4f);
		var y = RealtimeDrive.processFrame(&next, 0.1f, -0.4f);
		var z = RealtimeDrive.processFrame(&voice, 0.1f, -0.4f);
		float t = (float)i / (float)frames;
		if (voice.transition.remaining != frames - i) { return 52; }
		if (fabsf(z.left - (x.left * (1.0f - t) + y.left * t)) > 0.000001f) { return 53; }
		if (fabsf(z.right - (x.right * (1.0f - t) + y.right * t)) > 0.000001f) { return 54; }
	}
	// A reversal after one rendered frame needs just one more frame.
	RealtimeDrive.setParams(&voice, a);
	RealtimeDrive.processFrame(&voice, 0.4f, -0.3f);
	RealtimeDrive.processFrame(&next, 0.4f, -0.3f);
	RealtimeDrive.setParams(&voice, b);
	var actual = RealtimeDrive.processFrame(&voice, 0.4f, -0.3f);
	var expected = RealtimeDrive.processFrame(&next, 0.4f, -0.3f);
	if (voice.transition.remaining != 0 || actual.left != expected.left || actual.right != expected.right) { return 55; }
	RealtimeDrive.setParams(&voice, a);
	RealtimeDrive.processFrame(&voice, 0.5f, -0.5f);
	RealtimeDrive.setParams(&voice, c);
	RealtimeDrive.reset(&voice);
	if (voice.transition.remaining != 0 || voice.current.params.model != c.model || voice.pendingFrames != 0) { return 56; }
	return 0;
}

int main() {
	int code = controls();
	if (code != 0) { return code; }
	code = curves();
	if (code != 0) { return code; }
	code = transitions();
	if (code != 0) { return code; }
	code = liveModelChanges(false);
	if (code != 0) { return code; }
	code = liveModelChanges(true);
	if (code != 0) { return code; }
	int rates[3] = {44100, 48000, 96000};
	for (int i = 0; i < 3; i++) {
		unsigned long long before = RuntimeCounters.allocations();
		code = ampAutomation(rates[i], i == 1);
		if (code != 0) { return code; }
		if (RuntimeCounters.allocationsSince(before) != 0ULL) { return 57; }
		for (int model = 0; model < 7; model++) {
			for (int channels = 1; channels <= 2; channels++) {
				struct RealtimeDriveParams amp = RealtimeDrive.ampParams(rates[i], model, 3.5f, 0.55f, model % 4, -2.0f, 1.0f, channels == 2);
				code = split(amp, channels);
				if (code != 0) { print(f"amp {model} rate {rates[i]} channels {channels}"); return code; }
				if (model < 5) {
					struct RealtimeDriveParams guitar = RealtimeDrive.guitarParams(rates[i], model, 2.8f, 0.25f, 1.0f, 1.0f, channels == 2);
					code = split(guitar, channels);
					if (code != 0) { print(f"pedal {model} rate {rates[i]} channels {channels}"); return code; }
				}
			}
		}
	}
	return 0;
}
"""


def test_realtime_drive(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    """Exercise impulse, sweep, held notes, automation and callback memory behavior."""
    source = tmp_path / "Drive.btrc"
    source.write_text(SOURCE, encoding="utf-8")
    generated = tmp_path / f"drive-{compiler}.c"
    plan = _transpile(compiler, source, generated, request)
    if compiler == "btrc":
        reference = tmp_path / "reference.c"
        reference_plan = _transpile("python", source, reference, request)
        assert generated.read_bytes() == reference.read_bytes()
        assert plan.read_bytes() == reference_plan.read_bytes()
    executable = tmp_path / f"drive-{compiler}"
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=executable, compile_flags=["-O2"])
    run = subprocess.run([str(executable)], text=True, capture_output=True, timeout=30)
    assert run.returncode == 0, (run.returncode, run.stdout, run.stderr)
    assert not run.stderr
