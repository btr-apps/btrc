"""Realtime reverb behavior, callback allocation checks and frontend parity."""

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
import Library.Media.DSP.CPUDSP;
import Library.Media.DSP.EffectControls;
import Library.Media.DSP.RealtimeReverb;
import Library.Media.DSP.Signal;

@realtime
int compareCallbacks(struct RealtimeReverbState* a, struct RealtimeReverbState* b, int channels) {
	float work[254];
	Span<float> block = Span(work);
	if (RealtimeReverb.processBlock(a, block, 3, 1) || RealtimeReverb.processBlock(a, block, 2, 128)) { return 1; }
	if (a->written != 0 || !RealtimeReverb.processBlock(a, block, channels, 0)) { return 2; }
	int first = -1;
	float tail = 0.0f;
	float rightTail = 0.0f;
	int count = 1;
	int pos = 0;
	int frames = a->plan.sampleRate >> 1;
	for (int k = 0; k < frames; k++) {
		if (pos >= frames) { break; }
		count = (count + 53) & 127;
		if (count == 0) { count = 1; }
		int width = channels * count;
		for (int j = 0; j < width; j++) { work[j] = 0.0f; }
		if (pos == 0) {
			work[0] = 1.0f;
			if (channels == 2) { work[1] = -0.25f; }
		}
		if (!RealtimeReverb.processBlock(a, block, channels, count)) { return 3; }
		for (int j = 0; j < count; j++) {
			float sample = pos + j == 0 ? 1.0f : 0.0f;
			struct EffectStereoFrame y = RealtimeReverb.processFrame(b, sample, channels == 1 ? sample : -0.25f * sample);
			if (work[j * channels] != y.left || (channels == 2 && work[j * channels + 1] != y.right)) { return 4; }
			if (!(y.left < 2.0f && y.left > -2.0f && y.right < 2.0f && y.right > -2.0f)) { return 5; }
			if (first < 0 && y.left != 0.0f) { first = pos + j; }
			if (pos + j > (a->plan.sampleRate >> 3)) {
				tail += y.left * y.left;
				rightTail += y.right * y.right;
			}
		}
		pos += count;
	}
	if (first <= a->plan.preDelay || tail <= 0.0f || rightTail <= 0.0f) { return 6; }
	// A discontinuous reset must not expose the old contents of the rings.
	RealtimeReverb.reset(a);
	int silence = a->plan.sampleRate >> 2;
	for (int i = 0; i < silence; i++) {
		struct EffectStereoFrame y = RealtimeReverb.processFrame(a, 0.0f, 0.0f);
		if (y.left != 0.0f || y.right != 0.0f) { return 7; }
	}
	return 0;
}

// Hold one tone, then sweep the band while automating wet level and bypass.
int sweep(struct RealtimeReverbState* s) {
	int frames = s->plan.sampleRate / 2;
	float phase = 0.0f;
	float dryEnergy = 0.0f;
	float wetEnergy = 0.0f;
	for (int i = 0; i < frames; i++) {
		float progress = Math.fmax(0.0f, 2.0f * (float)i / (float)frames - 1.0f);
		float hz = 220.0f + progress * 16000.0f;
		phase += Math.TAU() * hz / (float)s->plan.sampleRate;
		if (phase > Math.TAU()) { phase -= Math.TAU(); }
		float x = 0.1f * Math.sin(phase);
		if (i == frames / 2) { RealtimeReverb.setMix(s, 0.4f, frames / 8); }
		if (i == frames * 3 / 4) { RealtimeReverb.setBypassed(s, true, frames / 8); }
		struct EffectStereoFrame y = RealtimeReverb.processFrame(s, x, -0.5f * x);
		if (!Math.isFinite(y.left) || !Math.isFinite(y.right)) { return 1; }
		if (i >= frames * 7 / 8 && (y.left != x || y.right != -0.5f * x)) { return 2; }
		dryEnergy += x * x;
		wetEnergy += s->wetLeft * s->wetLeft + s->wetRight * s->wetRight;
	}
	if (!(dryEnergy > 0.0f && wetEnergy > 0.0f && s->written == 0)) { return 3; }
	return 0;
}

int exercise(struct RealtimeReverbPlan plan, int channels) {
	var a = RealtimeReverbProcessor(plan);
	var b = RealtimeReverbProcessor(plan);
	unsigned long long before = RuntimeCounters.allocations();
	int rc = compareCallbacks(a.view(), b.view(), channels);
	if (rc == 0 && sweep(a.view()) != 0) { return 9; }
	if (RuntimeCounters.allocationsSince(before) != 0ULL) { return 8; }
	return rc;
}

@realtime
int automation(struct RealtimeReverbState* s, struct RealtimeReverbPlan plate) {
	if (RealtimeReverb.bind(s, s->memory, RealtimeReverb.requiredSamples(plate) - 1, plate)) { return 1; }
	if (s->plan.model != REVERB_HALL) { return 2; }
	RealtimeReverb.setMix(s, 0.0f, 4);
	for (int k = 0; k < 4; k++) {
		int i = k + 1;
		struct EffectStereoFrame y = RealtimeReverb.processFrame(s, 1.0f, -1.0f);
		if (y.left != 0.25f * (float)i || y.right != -y.left) { return 3; }
	}
	RealtimeReverb.setMix(s, 1.0f, 0);
	RealtimeReverb.setBypassed(s, true, 4);
	for (int k = 0; k < 4; k++) {
		int i = k + 1;
		struct EffectStereoFrame y = RealtimeReverb.processFrame(s, 1.0f, -1.0f);
		if (y.left != 0.25f * (float)i || y.right != -y.left) { return 4; }
	}
	if (s->written != 0) { return 5; }
	RealtimeReverb.setBypassed(s, false, 0);
	RealtimeReverb.processFrame(s, 1.0f, 0.25f);
	if (!RealtimeReverb.setParams(s, plate, 4)) { return 6; }
	for (int k = 0; k < 8; k++) {
		int i = k + 1;
		struct EffectStereoFrame y = RealtimeReverb.processFrame(s, 1.0f, -1.0f);
		float expected = 0.25f * (float)(i <= 4 ? i : 8 - i);
		if (y.left != expected || y.right != -y.left) { return 7; }
	}
	if (s->plan.model != REVERB_PLATE || s->pendingFade != 0) { return 8; }
	return 0;
}

// Isolate the first studio line. Before any reflection, its response is
// the cubic interpolation basis followed by the damping and DC filters.
int firstReflection(struct RealtimeReverbPlan plan, int lineFrames, float depth, float diffusion) {
	var owner = RealtimeReverbProcessor(plan);
	struct RealtimeReverbState* s = owner.view();
	float angle = 0.0f;
	float inc = Math.TAU() * 0.43f / (float)plan.sampleRate;
	float pole = Math.exp(-Math.TAU() * 16000.0f * Math.exp(-2.6f * 0.35f) / (float)plan.sampleRate);
	float dc = (float)Math.expDouble(-Math.TAUDouble() * 15.0 / (double)plan.sampleRate);
	float low = 0.0f;
	float hp = 0.0f;
	int arrival = (int)(0.014f * (float)plan.sampleRate) + lineFrames;
	for (int i = 0; i < arrival + 16; i++) {
		struct EffectStereoFrame y = RealtimeReverb.processFrame(s, i == 0 ? 1.0f : 0.0f, 0.0f);
		angle += inc;
		float x = Math.fabs((float)(i - arrival) - depth * Math.sin(angle));
		float kernel = x < 1.0f ? 1.0f + x * x * (1.5f * x - 2.5f) : (x < 2.0f ? 2.0f + x * (-4.0f + x * (2.5f - 0.5f * x)) : 0.0f);
		float previous = low;
		low = pole * low + (1.0f - pole) * kernel * 0.35f * diffusion * diffusion * diffusion * diffusion;
		hp = low - previous + dc * hp;
		if (Math.fabs(y.left - 0.45f * hp) > 0.00002f || y.right != 0.0f) { return 1; }
	}
	return 0;
}

@realtime
int checkStudio(struct RealtimeReverbPlan plan, struct RealtimeReverbPlan edit, StudioReverbMotion motion) {
	// Two pre-delay planes of 256 frames, eight diffusers of 128,
	// and eight feedback lines of 512, between guard samples.
	float pool[5634];
	for (int i = 0; i < 5634; i++) { pool[i] = -9.0f; }
	struct StudioReverbState s = {};
	if (!StudioReverb.bind(&s, &pool[1], 5632, 256, 128, 512, motion)) { return 1; }
	if (StudioReverb.bind(&s, &pool[1], 5631, 256, 128, 512, motion)) { return 2; }
	if (StudioReverb.bind(&s, &pool[1], 5632, 255, 128, 512, motion)) { return 3; }
	float work[70] = {};
	if (StudioReverb.processBlock(&s, Span(work), 2, 1)) { return 4; }
	// A convolution-only pre-delay tick must carry into the tank without
	// advancing any oscillator, diffuser or feedback position.
	struct EffectStereoFrame direct = StudioReverb.preDelay(&s, 1.0f, 0.0f, 0);
	if (direct.left != 1.0f || s.cursor != 0 || s.phase[0] != 0.0f) { return 5; }
	struct RealtimeReverbPlan isolated = plan;
	isolated.diffusion = 0.0f;
	isolated.preDelay = 3;
	isolated.depth = 0.0f;
	isolated.damping = 0.0f;
	isolated.highPass = 0.0f;
	for (int i = 0; i < 8; i++) {
		isolated.diffuser[i] = 1;
		isolated.delay[i] = 16.0f;
		isolated.gain[i] = 0.0f;
	}
	if (!StudioReverb.setParams(&s, isolated)) { return 6; }
	if (StudioReverb.processBlock(&s, Span(work), 2, 36) || s.primed) { return 7; }
	// Three pre-delay frames, four allpasses and sixteen feedback frames.
	// One pre-delay frame already elapsed before the tank resumed.
	for (int i = 0; i < 23; i++) {
		struct EffectStereoFrame wet = StudioReverb.processWet(&s, 0.0f, 0.0f);
		if (wet.right != 0.0f || (i < 22 && wet.left != 0.0f)) { return 8; }
		if (i == 22 && !(wet.left > 0.29249f && wet.left < 0.29251f)) { return 9; }
	}
	// The original one-sample diffusers have drained, but the rest
	// of each ring still holds a previous voice's guard samples. The
	// age of the tank alone must not make those samples audible.
	StudioReverb.processWet(&s, 0.0f, 0.0f);
	for (int i = 0; i < 8; i++) { isolated.diffuser[i] = 8; }
	if (!StudioReverb.setParams(&s, isolated)) { return 20; }
	if (!StudioReverb.processBlock(&s, Span(work), 2, 35)) { return 21; }
	for (int i = 0; i < 70; i++) {
		if (work[i] != 0.0f) { return 22; }
	}
	StudioReverb.reset(&s);
	if (!StudioReverb.setParams(&s, plan)) { return 10; }
	float energy = 0.0f;
	for (int part = 0; part < 96; part++) {
		int n = (part & 1) == 0 ? 17 : 35;
		int width = n * 2;
		for (int i = 0; i < width; i++) { work[i] = 0.0f; }
		if (part == 0) { work[0] = 1.0f; work[1] = -0.5f; }
		if (part == 32) {
			float phase = s.phase[2];
			int written = s.written;
			if (!StudioReverb.setParams(&s, edit) || s.phase[2] != phase || s.written != written) { return 11; }
			edit.diffuser[0] = 129;
			if (StudioReverb.setParams(&s, edit) || s.plan.diffuser[0] > 128) { return 12; }
		}
		if (!StudioReverb.processBlock(&s, Span(work), 2, n)) { return 13; }
		for (int i = 0; i < width; i++) {
			if (!(work[i] > -2.0f && work[i] < 2.0f)) { return 14; }
			if (part > 32) { energy += work[i] * work[i]; }
		}
	}
	if (!(energy > 0.0f)) { return 15; }
	StudioReverb.reset(&s);
	if (s.primed || s.plan.model != edit.model) { return 16; }
	for (int i = 0; i < 70; i++) { work[i] = 0.0f; }
	for (int part = 0; part < 20; part++) {
		if (!StudioReverb.processBlock(&s, Span(work), 1, 70)) { return 17; }
		for (int i = 0; i < 70; i++) {
			if (work[i] != 0.0f) { return 18; }
		}
	}
	if (pool[0] != -9.0f || pool[5633] != -9.0f) { return 19; }
	return 0;
}

int compareBatch() {
	var params = DspReverbParams.room(1.25f, 1.0f);
	var spec = SignalSpec(1, 2, 8192, 48000);
	var input = SignalBuffer(spec);
	var cpu = CPUDSP(1);
	var batch = cpu.createSignal(spec);
	for (int i = 0; i < 128; i++) {
		float x = Math.sin((float)i * 0.123f);
		input.set(0, 0, i, x);
		input.set(0, 1, i, x * 0.75f);
	}
	cpu.fdnReverbBatch(input, batch, params);
	var owner = RealtimeReverbProcessor(RealtimeReverb.fromParams(spec.sampleRate, params));
	struct RealtimeReverbState* s = owner.view();
	float peak = 0.0f;
	float energy = 0.0f;
	for (int i = 0; i < spec.frames; i++) {
		struct EffectStereoFrame y = RealtimeReverb.processFrame(s, input.at(0, 0, i), input.at(0, 1, i));
		peak = Math.fmax(peak, Math.fabs(y.left - batch.at(0, 0, i)));
		peak = Math.fmax(peak, Math.fabs(y.right - batch.at(0, 1, i)));
		energy += y.left * y.left + y.right * y.right;
	}
	if (!(energy > 0.0f && peak < 0.0001f)) { throw f"Batch reverb mismatch {peak}, energy {energy}"; }
	return 0;
}

// Seed one nonzero branch while the delay taps still read silence. These
// operands distinguish rounded products from fused multiply-adds at both sums.
int ambienceFeedback() {
	struct RealtimeReverbPlan plan = RealtimeReverb.ambience(48000, 1.0f, 0.5f, 1.0f);
	plan.damping = 0.8f;
	plan.gain[0] = 0.9f;
	var owner = RealtimeReverbProcessor(plan);
	struct RealtimeReverbState* s = owner.view();
	s->low[0] = 0.4f;
	RealtimeReverb.processFrame(s, 0.25f, 0.25f);
	// low = 0.4 + round(0.8 * -0.4). The two allpasses inject 0.048828125.
	if (floatBitsToUint(s->low[0]) != 0x3DA3D708u) { return 1; }
	int first = plan.diffuser[0] + plan.diffuser[1] + plan.diffuser[2] + plan.diffuser[3];
	if (floatBitsToUint(s->memory[first]) != 0x3D982230u) { return 2; }
	return 0;
}

int main() {
	if (RealtimeReverb.studioControl(0).maximum != 3.0f || RealtimeReverb.studioControl(4).id != "ir_preset") { return 1; }
	if (RealtimeReverb.studioControl(5).defaultValue != 0.3f) { return 2; }
	struct RealtimeReverbPlan hall = RealtimeReverb.studio(48000, REVERB_HALL, 2.2f, 14.0f, 0.35f, 1.0f);
	struct RealtimeReverbPlan plate = RealtimeReverb.studio(48000, REVERB_PLATE, 2.2f, 14.0f, 0.35f, 1.0f);
	if (firstReflection(hall, 1187, 6.5f, 0.65f) != 0 || firstReflection(plate, 823, 4.5f, 0.70f) != 0) { return 3; }
	if (RealtimeReverb.ambienceControl(0).defaultValue != 0.3f) { return 4; }
	struct RealtimeReverbPlan bounded = RealtimeReverb.studio(768000, REVERB_HALL, 2.2f, 14.0f, 0.35f, 1.0f, hall.diffuser[6], (int)hall.delay[7], hall.preDelay);
	if (bounded.preDelay != hall.preDelay || bounded.diffuser[6] != hall.diffuser[6] || bounded.delay[7] != hall.delay[7]) { return 5; }
	if (RealtimeReverb.requiredSamples(bounded) == 0 || !(bounded.gain[7] > hall.gain[7])) { return 6; }
	int rc = ambienceFeedback();
	if (rc != 0) { return 6 + rc; }
	rc = exercise(hall, 2);
	if (rc != 0) { return 10 + rc; }
	rc = exercise(plate, 1);
	if (rc != 0) { return 20 + rc; }
	rc = exercise(RealtimeReverb.studio(96000, REVERB_ROOM, 0.75f, 0.0f, 0.4f, 1.0f), 2);
	if (rc != 0) { return 30 + rc; }
	rc = exercise(RealtimeReverb.ambience(44100, 0.6f, 0.4f, 1.0f), 2);
	if (rc != 0) { return 40 + rc; }
	rc = exercise(RealtimeReverb.fromParams(48000, DspReverbParams.hall(2.2f, 1.0f)), 2);
	if (rc != 0) { return 50 + rc; }
	rc = exercise(RealtimeReverb.studio(192000, REVERB_HALL, 2.2f, 120.0f, 0.5f, 1.0f), 2);
	if (rc != 0) { return 60 + rc; }
	var owner = RealtimeReverbProcessor(hall);
	unsigned long long before = RuntimeCounters.allocations();
	rc = automation(owner.view(), plate);
	if (RuntimeCounters.allocationsSince(before) != 0ULL) { return 79; }
	if (rc != 0) { return 70 + rc; }
	struct RealtimeReverbPlan room = RealtimeReverb.studio(8000, REVERB_ROOM, 0.75f, 0.0f, 0.4f, 1.0f);
	struct RealtimeReverbPlan highRate = RealtimeReverb.studio(768000, REVERB_HALL, 2.2f, 14.0f, 0.35f, 0.5f, 124, 480, 254);
	before = RuntimeCounters.allocations();
	rc = checkStudio(room, highRate, REVERB_SAMPLE_MOTION);
	if (rc != 0) { return 80 + rc; }
	rc = checkStudio(room, highRate, REVERB_BLOCK_MOTION);
	if (rc != 0) { return 110 + rc; }
	if (RuntimeCounters.allocationsSince(before) != 0ULL) { return 140; }
	return compareBatch();
}
"""


def test_realtime_reverb(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    source = tmp_path / "ReverbCheck.btrc"
    source.write_text(SOURCE, encoding="utf-8")
    generated = tmp_path / f"reverb-{compiler}.c"
    executable = tmp_path / f"reverb-{compiler}"
    plan = _transpile(compiler, source, generated, request)
    if compiler == "btrc":
        reference = tmp_path / "reverb-reference.c"
        reference_plan = _transpile("python", source, reference, request)
        assert generated.read_bytes() == reference.read_bytes()
        assert plan.read_bytes() == reference_plan.read_bytes()

    cc = "/usr/bin/clang" if sys.platform == "darwin" and Path("/usr/bin/clang").is_file() else shutil.which("clang")
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=executable, cc=cc, compile_flags=["-O2"])
    result = subprocess.run([str(executable)], capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, f"stdout={result.stdout!r} stderr={result.stderr!r}"
