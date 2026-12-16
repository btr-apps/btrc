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
import Library.Media.DSP.DspKernelMath;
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
	// The direct renderer honors an explicit fade length. A repeated
	// notification must not postpone the endpoint or clear the tank.
	struct RealtimeReverbPlan original = s->plan;
	struct RealtimeReverbPlan edit = original;
	edit.damping = 0.875f;
	edit.gain[0] = 0.25f;
	RealtimeReverb.processFrame(s, 1.0f, -1.0f);
	for (int j = 0; j < 4; j++) {
		if (!RealtimeReverb.setParams(s, edit, 4)) { return 10; }
		RealtimeReverb.processFrame(s, 0.0f, 0.0f);
		float t = (float)(j + 1) * 0.25f;
		if (Math.fabs(s->feedback.gain[0] - (original.gain[0] + (edit.gain[0] - original.gain[0]) * t)) > 0.000001f) { return 11; }
		if (s->feedback.decay.remaining != 3 - j || s->feedback.damping.remaining != 3 - j) { return 12; }
	}
	if (s->written != 5 || s->feedback.damping.value != edit.damping || s->feedback.gain[0] != edit.gain[0]) { return 13; }
	if (!RealtimeReverb.setParams(s, original, 0) || s->feedback.gain[0] != original.gain[0]) { return 14; }
	RealtimeReverb.reset(s);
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
	// A layout edit can complete during a bypass ramp without ending it.
	plate.preDelay = 0;
	RealtimeReverb.setBypassed(s, true, 4);
	if (!RealtimeReverb.setParams(s, plate, 2)) { return 9; }
	RealtimeReverb.processFrame(s, 1.0f, -1.0f);
	RealtimeReverb.processFrame(s, 1.0f, -1.0f);
	if (s->plan.preDelay != 0 || s->active.value != 0.5f || s->active.remaining != 2) { return 10; }
	RealtimeReverb.reset(s);
	if (s->active.value != 0.0f || s->active.remaining != 0 || s->written != 0) { return 11; }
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
int studioBypass(struct StudioReverbState* s, struct RealtimeReverbPlan plan) {
	StudioReverb.reset(s);
	plan.mix = 1.0f;
	plan.preDelay = 8;
	if (!StudioReverb.setParams(s, plan)) { return 1; }
	StudioReverb.setBypassed(s, true, 4);
	float pair[4] = {1.0f, -1.0f, 1.0f, -1.0f};
	if (StudioReverb.processBlock(s, Span(pair), 2, 3) || s->active.remaining != 4) { return 2; }
	if (!StudioReverb.processBlock(s, Span(pair), 2, 2)) { return 3; }
	if (pair[0] != 0.25f || pair[1] != -0.25f || pair[2] != 0.5f || pair[3] != -0.5f) { return 4; }
	// Reverse at half gain. Duplicate events must keep the original deadline.
	StudioReverb.setBypassed(s, false, 2);
	float mono[4] = {1.0f, 1.0f, 1.0f, 1.0f};
	if (!StudioReverb.processBlock(s, Span(mono), 1, 1) || mono[0] != 0.25f) { return 5; }
	StudioReverb.setBypassed(s, false, 8);
	StudioReverb.processWet(s, 1.0f, -1.0f);
	if (s->active.value != 1.0f || s->active.remaining != 0 || s->preWritten != 4) { return 6; }
	// The last samples of this block are already dry. Neither the pre-delay
	// nor the feedback lines may release old input on the next activation.
	StudioReverb.setBypassed(s, true, 2);
	mono[0] = 1.0f;
	if (!StudioReverb.processBlock(s, Span(mono), 1, 4)) { return 7; }
	if (mono[0] != 0.5f || mono[1] != 1.0f || mono[2] != 1.0f || mono[3] != 1.0f) { return 8; }
	var wet = StudioReverb.processWet(s, 1.0f, 1.0f);
	if (wet.left != 0.0f || wet.right != 0.0f || s->preWritten != 0 || s->written != 0 || s->primed) { return 9; }
	StudioReverb.setBypassed(s, false, 3);
	int frames = s->lineCapacity;
	for (int i = 0; i < frames; i++) {
		wet = StudioReverb.processWet(s, 0.0f, 0.0f);
		if (wet.left != 0.0f || wet.right != 0.0f) { return 10; }
	}
	StudioReverb.setBypassed(s, true, 0);
	if (s->active.value != 0.0f || s->written != 0 || s->preWritten != 0) { return 11; }
	StudioReverb.setBypassed(s, false, 4);
	StudioReverb.reset(s);
	if (s->active.value != 1.0f || s->active.remaining != 0) { return 12; }
	return 0;
}

@realtime
int dormantTank(struct RealtimeReverbPlan room, struct RealtimeReverbPlan impulse, StudioReverbMotion motion) {
	float storage[5632 + STUDIO_IR_SAMPLES] = {};
	struct StudioReverbState s = {};
	if (!StudioReverb.bind(&s, storage, 5632 + STUDIO_IR_SAMPLES, 256, 128, 512, motion)) { return 1; }
	s.impulseOffset = 5632;
	room.diffusion = 0.0f;
	room.depth = 0.0f;
	room.highPass = 0.0f;
	room.damping = 0.0f;
	for (int i = 0; i < 8; i++) {
		room.diffuser[i] = 4;
		room.delay[i] = 16.0f;
		room.gain[i] = 0.0f;
	}
	if (!StudioReverb.setParams(&s, room)) { return 2; }
	StudioReverb.processWet(&s, 0.5f, -0.25f);
	if (!StudioReverb.setParams(&s, impulse)) { return 3; }
	float pair[16] = {};
	if (!StudioReverb.processBlock(&s, Span(pair), 2, 1)) { return 4; }
	if (!StudioReverb.setParams(&s, room) || s.written != 1) { return 5; }
	if (!StudioReverb.setParams(&s, impulse)) { return 6; }
	if (!StudioReverb.processBlock(&s, Span(pair), 2, 3) || s.written != 1) { return 7; }
	if (!StudioReverb.setParams(&s, impulse)) { return 8; }
	if (!StudioReverb.processBlock(&s, Span(pair), 2, 5) || s.written != 0 || s.preWritten != 10) { return 9; }
	if (!StudioReverb.setParams(&s, room)) { return 10; }
	for (int i = 0; i < 64; i++) {
		var silent = StudioReverb.processWet(&s, 0.0f, 0.0f);
		if (silent.left != 0.0f || silent.right != 0.0f) { return 11; }
	}
	// Write an impulse to slot three, then shrink the active period to
	// one. Growing it later must not read the abandoned slot.
	for (int i = 0; i < 3; i++) { StudioReverb.processWet(&s, 0.0f, 0.0f); }
	StudioReverb.processWet(&s, 1.0f, -1.0f);
	for (int i = 0; i < 8; i++) { room.diffuser[i] = 1; }
	if (!StudioReverb.setParams(&s, room)) { return 12; }
	for (int i = 0; i < 32; i++) { StudioReverb.processWet(&s, 0.0f, 0.0f); }
	for (int i = 0; i < 8; i++) { room.diffuser[i] = 4; }
	if (!StudioReverb.setParams(&s, room)) { return 13; }
	for (int i = 0; i < 64; i++) {
		var silent = StudioReverb.processWet(&s, 0.0f, 0.0f);
		if (silent.left != 0.0f || silent.right != 0.0f) { return 14; }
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
	int bypass = studioBypass(&s, plan);
	if (bypass != 0) { return 22 + bypass; }
	if (pool[0] != -9.0f || pool[5633] != -9.0f) { return 19; }
	return 0;
}

// A single impulse reaches the feedback lines after four one-frame
// diffusers. Change both controls on the first audible reflection, then
// reverse damping independently while decay still heads to its endpoint.
@realtime
int feedbackEdits(struct RealtimeReverbPlan plan, StudioReverbMotion motion) {
	float memory[5632];
	struct StudioReverbState s = {};
	if (!StudioReverb.bind(&s, memory, 5632, 256, 128, 512, motion)) { return 1; }
	plan.damping = 0.0f;
	plan.highPass = 0.0f;
	plan.diffusion = 0.0f;
	plan.depth = 0.0f;
	for (int i = 0; i < 8; i++) {
		plan.diffuser[i] = 1;
		plan.delay[i] = 16.0f;
		plan.gain[i] = 0.25f;
	}
	if (!StudioReverb.setParams(&s, plan)) { return 2; }
	for (int i = 0; i < 20; i++) { StudioReverb.processWet(&s, i == 0 ? 1.0f : 0.0f, 0.0f); }
	int duration = EffectControls.rampFrames(plan.sampleRate);
	plan.damping = 0.75f;
	for (int i = 0; i < 8; i++) { plan.gain[i] = 0.75f; }
	for (int i = 0; i < duration; i++) {
		if (i == (duration >> 2)) { plan.damping = 0.125f; }
		if (!StudioReverb.setParams(&s, plan)) { return 3; }
		var y = StudioReverb.processWet(&s, 0.0f, 0.0f);
		if (i == 0 && Math.fabs(y.left - 0.2925f * (1.0f - 0.75f / (float)duration)) > 0.00001f) { return 4; }
		float expected = 0.25f + 0.5f * (float)(i + 1) / (float)duration;
		if (Math.fabs(s.feedback.gain[7] - expected) > 0.000001f || s.feedback.decay.remaining != duration - i - 1) { return 5; }
	}
	if (s.feedback.damping.remaining != (duration >> 2) || s.feedback.gain[0] != 0.75f) { return 6; }
	plan.gain[0] = 0.375f;
	if (!StudioReverb.setParams(&s, plan)) { return 7; }
	StudioReverb.processWet(&s, 0.0f, 0.0f);
	StudioReverb.reset(&s);
	if (s.feedback.damping.remaining != 0 || s.feedback.decay.remaining != 0) { return 8; }
	if (s.feedback.damping.value != plan.damping || s.feedback.gain[0] != plan.gain[0]) { return 9; }
	var silent = StudioReverb.processWet(&s, 0.0f, 0.0f);
	return silent.left == 0.0f && silent.right == 0.0f ? 0 : 10;
}

// Compare a continuous render with short, uneven callbacks while a room
// is ringing. The edit and the bypass reversal both interrupt oscillator
// interpolation. Repeating the current mix must leave its clock alone.
@realtime
int studioFragments(struct RealtimeReverbPlan plan, StudioReverbMotion motion) {
	float poolA[5632];
	float poolB[5632];
	struct StudioReverbState a = {};
	struct StudioReverbState b = {};
	if (!StudioReverb.bind(&a, &poolA[0], 5632, 256, 128, 512, motion)) { return 1; }
	if (!StudioReverb.bind(&b, &poolB[0], 5632, 256, 128, 512, motion)) { return 2; }
	if (!StudioReverb.setParams(&a, plan) || !StudioReverb.setParams(&b, plan)) { return 3; }
	float full[70];
	float pieces[70];
	Span<float> split = Span(pieces);
	bool audible = false;
	for (int part = 0; part < 67; part++) {
		if (part == 7 || part == 8 || part == 9 || part == 15) {
			if (part == 7) { plan.mix = 0.57f; }
			else if (part == 8) { plan.damping = 0.87f; plan.gain[2] = 0.34f; }
			else if (part == 9) { plan.damping = 0.1f; plan.gain[2] = 0.79f; }
			else { plan.depth *= 0.75f; }
			if (!StudioReverb.setParams(&a, plan) || !StudioReverb.setParams(&b, plan)) { return 4; }
		}
		if (part == 20 || part == 21) {
			StudioReverb.setBypassed(&a, part == 20, 83);
			StudioReverb.setBypassed(&b, part == 20, 83);
		}
		if (part == 48) { StudioReverb.reset(&a); StudioReverb.reset(&b); }
		for (int j = 0; j < 70; j++) {
			float x = part < 48 && j == 0 ? 0.4f : 0.0f;
			full[j] = x;
			pieces[j] = x;
		}
		if (!StudioReverb.processBlock(&a, Span(full), 2, 35)) { return 5; }
		if (!StudioReverb.processBlock(&b, split, 2, 1)) { return 6; }
		if (!StudioReverb.setParams(&b, plan)) { return 7; }
		if (!StudioReverb.processBlock(&b, split.sliceFrom((size_t)2), 2, 11)) { return 8; }
		if (!StudioReverb.processBlock(&b, split.sliceFrom((size_t)24), 2, 23)) { return 9; }
		for (int j = 0; j < 70; j++) {
			if (full[j] != pieces[j] || (part >= 48 && full[j] != 0.0f)) { return 10; }
			if (j > 1 && full[j] != 0.0f) { audible = true; }
		}
	}
	return audible ? 0 : 11;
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

// The first line has a positive sample at every short tap and a negative
// one at every long tap. All other lines start silent. The two reads must
// crossfade linearly, including when the direction changes mid-transition.
@realtime
int roomChanges(struct RealtimeReverbState* s, struct RealtimeReverbPlan small, struct RealtimeReverbPlan large, struct RealtimeReverbPlan middle) {
	int first = small.diffuser[0] + small.diffuser[1] + small.diffuser[2] + small.diffuser[3];
	int length = s->plan.line[0];
	if (length != large.line[0] || s->plan.delay[0] != small.delay[0]) { return 1; }
	float split = (small.delay[0] + large.delay[0]) * 0.5f;
	for (int i = 0; i < length; i++) { s->memory[first + i] = (float)(length - i) < split ? 1.0f : -1.0f; }
	s->written = small.sampleRate;
	if (!RealtimeReverb.setParams(s, large, 8)) { return 2; }
	if (!RealtimeReverb.setParams(s, large, 16) || s->room.blend.remaining != 8) { return 13; }
	for (int i = 0; i < 4; i++) {
		if (i == 2 && !RealtimeReverb.setParams(s, large, 8)) { return 3; }
		var pair = RealtimeReverb.processFrame(s, 0.0f, 0.0f);
		float expected = (1.0f - (float)(i + 1) * 0.25f) * DSP_INV_SQRT8;
		if (fabsf(pair.left - expected) > 0.000001f || pair.right != 0.0f) { return 4; }
	}
	if (s->room.blend.remaining != 4 || s->room.damping.remaining != 4) { return 5; }
	if (!RealtimeReverb.setParams(s, small, 4)) { return 6; }
	for (int i = 0; i < 4; i++) {
		var pair = RealtimeReverb.processFrame(s, 0.0f, 0.0f);
		float expected = (float)(i + 1) * 0.25f * DSP_INV_SQRT8;
		if (fabsf(pair.left - expected) > 0.000001f || pair.right != 0.0f) { return 7; }
	}
	if (s->room.damping.value != small.damping || s->room.blend.remaining != 0) { return 8; }
	RealtimeReverb.setParams(s, large, 4);
	RealtimeReverb.processFrame(s, 0.0f, 0.0f);
	RealtimeReverb.setParams(s, middle, 5);
	if (s->room.queuedFrames != 5) { return 9; }
	for (int i = 0; i < 8; i++) { RealtimeReverb.processFrame(s, 0.0f, 0.0f); }
	if (s->written != small.sampleRate || s->room.blend.remaining != 0 || s->room.current.delay[0] != middle.delay[0]) { return 10; }
	RealtimeReverb.setParams(s, large, 8);
	RealtimeReverb.processFrame(s, 0.0f, 0.0f);
	RealtimeReverb.setParams(s, small, 8);
	RealtimeReverb.reset(s);
	if (s->written != 0 || s->room.queuedFrames != 0 || s->room.current.delay[0] != small.delay[0]) { return 11; }
	if (s->room.damping.value != small.damping || s->room.blend.remaining != 0) { return 12; }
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
	var small = RealtimeReverb.pedal(48000, 0, 0, 1000);
	var large = RealtimeReverb.pedal(48000, 1000, 1000, 1000);
	var middle = RealtimeReverb.pedal(48000, 450, 500, 1000);
	var ambience = RealtimeReverbProcessor(small, RealtimeReverb.requiredSamples(large));
	var compact = ambience.view();
	unsigned long long start = RuntimeCounters.allocations();
	rc = roomChanges(compact, small, large, middle);
	if (rc != 0) { return 180 + rc; }
	if (RuntimeCounters.allocationsSince(start) != 0ULL) { return 194; }
	var fixed = RealtimeReverbProcessor(small);
	var limited = fixed.view();
	if (RealtimeReverb.setParams(limited, large, 32) || limited->plan.delay[0] != small.delay[0]) { return 195; }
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
	var impulse = RealtimeReverb.impulse(8000, 0, 0.0f, 1.0f);
	before = RuntimeCounters.allocations();
	rc = dormantTank(room, impulse, REVERB_BLOCK_MOTION);
	if (rc != 0) { return 200 + rc; }
	rc = dormantTank(room, impulse, REVERB_SAMPLE_MOTION);
	if (rc != 0) { return 220 + rc; }
	rc = feedbackEdits(room, REVERB_SAMPLE_MOTION);
	if (rc != 0) { return 230 + rc; }
	rc = feedbackEdits(room, REVERB_BLOCK_MOTION);
	if (rc != 0) { return 240 + rc; }
	rc = checkStudio(room, highRate, REVERB_SAMPLE_MOTION);
	if (rc != 0) { return 80 + rc; }
	rc = checkStudio(room, highRate, REVERB_BLOCK_MOTION);
	if (rc != 0) { return 110 + rc; }
	rc = studioFragments(room, REVERB_BLOCK_MOTION);
	if (rc != 0) { return 140 + rc; }
	rc = studioFragments(room, REVERB_SAMPLE_MOTION);
	if (rc != 0) { return 160 + rc; }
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
