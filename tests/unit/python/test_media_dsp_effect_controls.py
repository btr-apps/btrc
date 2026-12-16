"""Effect discovery, storage, metering and callback edits through both compilers."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.unit.python.test_network_runtime import _transpile

SOURCE = r"""
import Library.Core.Collections.Map;
import Library.Core.Collections.Vector;
import Library.Core.Data.JSON;
import Library.Core.Math;
import Library.Core.Memory.Arena;
import Library.Core.Memory.RuntimeCounters;
import Library.Media.DSP.EffectCatalog;
import Library.Media.DSP.EffectControls;
import Library.Media.DSP.PedalCabinet;
import Library.Media.DSP.RealtimeCompressor;
import Library.Media.DSP.RealtimeDelay;
import Library.Media.DSP.RealtimeDrive;
import Library.Media.DSP.RealtimeEq;
import Library.Media.DSP.RealtimeGate;
import Library.Media.DSP.RealtimeLimiter;
import Library.Media.DSP.RealtimeModulation;
import Library.Media.DSP.RealtimeReverb;
import Library.Media.MIDI.MidiNotes;

int catalog() {
	var keys = EffectCatalog.models();
	Map<string, bool> seen = {};
	for key in keys {
		if (seen.has(key)) { return 31; }
		seen.put(key, true);
		string label = EffectCatalog.displayName(key);
		if (label.isEmpty() || label == key) { return 81; }
		var editor = EffectCatalog.preset(key);
		var info = EffectCatalog.describe(editor, 48000);
		if (editor.model() != key || info.model != key || info.stateBytes <= 0 || info.latencyFrames < 0) { return 32; }
		if ((info.sampleFloats < 0) != (key == "studio.delay")) { return 33; }
		editor.bypassed = true;
		var saved = EffectCatalog.toJson(editor);
		var copy = EffectCatalog.fromJson(JSONValue.parse(saved.stringify()), key);
		if (!copy.bypassed || copy.model() != key || saved.get("params").length != editor.controlCount()) { return 59; }
		for (int i = 0; i < editor.controlCount(); i++) {
			var control = editor.controlAt(i);
			if (copy.getParameter(control.id) != control.defaultValue) { return 34; }
		}
	}
	Vector<string> studio = ["studio.drive", "studio.eq", "studio.reverb", "studio.delay", "studio.modulation",
		"studio.gate", "studio.compressor", "studio.limiter", "studio.gain_pan", "studio.neural_amp", "studio.tape", "studio.de_esser"];
	for key in studio { if (!seen.has(key)) { return 35; } }
	for key in EffectCatalog.pedalModels() { if (!seen.has(key)) { return 35; } }
	if (EffectCatalog.displayName(EffectModels.pedalEq()) != "EQ" || EffectCatalog.displayName(EffectModels.studioEq()) != "Parametric EQ") { return 82; }
	if (EffectCatalog.displayName(EffectModels.pedalGate()) != "Noise Gate") { return 83; }
	try { EffectCatalog.displayName("unknown"); return 84; } catch (string error) {}
	try {
		EffectCatalog.preset("unknown");
		return 36;
	} catch (string error) {}
	var limiter = EffectCatalog.describe(EffectCatalog.preset("studio.limiter"), 48000);
	if (limiter.latencyFrames != LIMITER_LOOKAHEAD || limiter.tailFrames != LIMITER_LOOKAHEAD || limiter.sampleFloats != 0) { return 37; }
	var safety = EffectCatalog.describe(EffectCatalog.preset("pedal.limiter"), 48000);
	if (safety.latencyFrames != 0 || safety.tailFrames != 0 || safety.stateBytes != 2 * (int)sizeof(struct LimiterFollower)) { return 38; }
	var amp = EffectCatalog.describe(EffectCatalog.preset("studio.drive"), 48000);
	if (amp.latencyFrames != DRIVE_AMP_LATENCY || amp.tailFrames != -1) { return 39; }
	var neural = EffectCatalog.describe(EffectCatalog.preset(EffectModels.studioNeuralAmp()), 48000);
	var tape = EffectCatalog.describe(EffectCatalog.preset(EffectModels.studioTape()), 48000);
	var gain = EffectCatalog.describe(EffectCatalog.preset(EffectModels.studioGainPan()), 48000);
	if (neural.latencyFrames != amp.latencyFrames || tape.latencyFrames != amp.latencyFrames || neural.tailFrames != -1 || tape.tailFrames != -1) { return 85; }
	if (gain.latencyFrames != 0 || gain.tailFrames != 0 || gain.sampleFloats != 0) { return 86; }
	var eq = EffectCatalog.describe(EffectCatalog.preset("studio.eq"), 48000);
	if (eq.stateBytes != STUDIO_EQ_BANDS * (int)sizeof(struct RealtimeEqState)) { return 40; }
	var live = EffectCatalog.preset("studio.compressor", true);
	if (live.controlAt(live.indexOf("ratio")).smoothingMs != 0.0f) { return 41; }
	live.setParameter("mode", (float)COMPRESSOR_FET);
	if (EffectCatalog.describe(live, 48000).tailFrames != -1) { return 42; }
	return 0;
}

bool rejects(JSONValue record, string expected = "") {
	try { EffectCatalog.fromJson(record, expected); }
	catch (string reason) { return true; }
	return false;
}

int portable() {
	var drive = EffectCatalog.preset("studio.drive");
	var legacy = JSONValue.makeObject();
	legacy.set("params", JSONValue.makeObject());
	if (!rejects(legacy, drive.model())) { return 77; }
	legacy.set("effectModel", JSONValue.makeString(drive.model()));
	if (!rejects(legacy)) { return 78; }
	legacy.set("effectVersion", JSONValue.makeInt(EFFECT_PRESET_VERSION));
	if (EffectCatalog.fromJson(legacy).bypassed) { return 79; }
	drive.setParameter("model", 2.75f);
	drive.setParameter("mix", 0.375f);
	var record = EffectCatalog.toJson(drive);
	record.set("name", JSONValue.makeString("Lead"));
	var recalled = EffectCatalog.fromJson(record);
	if (recalled.getParameter("model") != 2.75f || recalled.integer("model") != 3 || recalled.getParameter("mix") != 0.375f) { return 60; }
	if (!rejects(record, "pedal.drive")) { return 61; }
	record.set("effectVersion", JSONValue.makeInt(EFFECT_PRESET_VERSION + 1));
	if (!rejects(record)) { return 62; }
	record.set("effectVersion", JSONValue.makeFloat(1.25));
	if (!rejects(record)) { return 63; }
	record.set("effectVersion", JSONValue.makeInt(EFFECT_PRESET_VERSION));
	record.set("bypassed", JSONValue.makeString("false"));
	if (!rejects(record)) { return 64; }
	record.set("bypassed", JSONValue.makeBool(false));
	record.set("params", JSONValue.makeArray());
	if (!rejects(record)) { return 65; }
	var params = JSONValue.makeObject();
	record.set("params", params);
	params.set("mix", JSONValue.makeString("0.25"));
	if (!rejects(record)) { return 66; }
	params.set("mix", JSONValue.makeFloat(1.0e100));
	if (!rejects(record)) { return 67; }
	params.set("mix", JSONValue.makeFloat(-0.25));
	if (!rejects(record)) { return 68; }
	params.set("mix", JSONValue.makeFloat(0.25));
	var sparse = EffectCatalog.fromJson(record);
	if (sparse.bypassed || sparse.getParameter("mix") != 0.25f || sparse.integer("model") != 4) { return 69; }
	params.set("mix_permille", JSONValue.makeInt(250));
	if (!rejects(record)) { return 70; }
	// A custom editor cannot write a pedal value under a studio identity.
	var pedal = EffectCatalog.preset("pedal.drive");
	try {
		EffectCatalog.toJson(EffectPreset(drive.model(), [pedal.controlAt(0)]));
		return 80;
	} catch (string reason) {}
	try {
		drive.recall(drive.model(), {"model": 1.0f, "mix": uintBitsToFloat(0x7fc00000u)}, true);
		return 71;
	} catch (string reason) {}
	if (drive.getParameter("model") != 2.75f || drive.getParameter("mix") != 0.375f) { return 72; }
	return 0;
}

int powerFade() {
	float incoming[7] = {};
	float outgoing[7] = {};
	float single[1] = {2.0f};
	if (EffectControls.preparePowerFade(Span(single), Span(outgoing)) || single[0] != 2.0f) { return 73; }
	if (!EffectControls.preparePowerFade(Span(incoming), Span(outgoing))) { return 74; }
	for (int i = 0; i < 7; i++) {
		float mix = (float)i / 6.0f;
		if (incoming[i] != Math.sqrt(mix) || outgoing[i] != Math.sqrt(1.0f - mix)) { return 75; }
		if (Math.fabs(incoming[i] * incoming[i] + outgoing[i] * outgoing[i] - 1.0f) > 0.000001f) { return 76; }
	}
	return 0;
}

int storage() {
	var studio = EffectCatalog.preset("studio.reverb");
	var plan = RealtimeReverb.fromPreset(48000, studio);
	var rings = StudioReverb.layout(plan);
	var info = EffectCatalog.describe(studio, 48000);
	int n = info.sampleFloats;
	if (n <= 0 || info.stateBytes != (int)sizeof(struct StudioReverbState) || info.tailFrames != -1) { return 43; }
	var arena = Arena(n * (int)sizeof(float));
	ArenaBytes block = arena.allocBytes(n * (int)sizeof(float), 16);
	struct StudioReverbState voice = {};
	if (StudioReverb.bind(&voice, (float*)block.data, n - 1, rings.preCapacity, rings.diffuserCapacity, rings.lineCapacity)) { return 44; }
	if (!StudioReverb.bind(&voice, (float*)block.data, n, rings.preCapacity, rings.diffuserCapacity, rings.lineCapacity) || !StudioReverb.setParams(&voice, plan)) { return 45; }
	studio.setParameter("mode", 3.0f);
	var impulse = EffectCatalog.describe(studio, 48000);
	var response = RealtimeReverb.fromPreset(48000, studio);
	var layout = StudioReverb.layout(response);
	int required = StudioReverb.requiredSamples(layout.preCapacity, layout.diffuserCapacity, layout.lineCapacity) + STUDIO_IR_SAMPLES;
	if (impulse.latencyFrames != 0 || impulse.stateBytes != (int)sizeof(struct StudioReverbState) || impulse.sampleFloats != required || impulse.tailFrames != response.preDelay + 511) { return 46; }
	var room = EffectCatalog.preset("pedal.reverb");
	if (EffectCatalog.describe(room, 44100).sampleFloats != RealtimeReverb.requiredSamples(RealtimeReverb.fromPreset(44100, room))) { return 47; }
	var delay = EffectCatalog.preset("studio.delay");
	var tap = EffectCatalog.describe(delay, 48000, 256.5f);
	if (tap.sampleFloats != 2 * (257 + 2) || tap.tailFrames != -1 || tap.latencyFrames != 0) { return 48; }
	delay.setParameter("sync_division", 0.0f);
	delay.setParameter("delay_ms", 125.0f);
	if (EffectCatalog.describe(delay, 48000).sampleFloats != 2 * (6000 + 2)) { return 49; }
	var echo = EffectCatalog.preset("pedal.delay");
	echo.setParameter("feedback_permille", 0.0f);
	var repeat = EffectCatalog.describe(echo, 44100);
	if (repeat.tailFrames != 13230 || repeat.sampleFloats != 2 * (repeat.tailFrames + 1)) { return 50; }
	var chorus = EffectCatalog.preset("pedal.chorus");
	var shortTap = EffectCatalog.describe(chorus, 48000);
	chorus.setPosition("depth_permille", 1.0f);
	var longTap = EffectCatalog.describe(chorus, 48000);
	if (longTap.sampleFloats <= shortTap.sampleFloats || longTap.tailFrames <= 0 || longTap.latencyFrames != 0) { return 51; }
	return 0;
}

int editorChoices() {
	var cab = PedalCabinet.preset();
	var items = cab.controlAt(cab.indexOf("model")).choices();
	if (items.length != 6 || items.get(CABINET_2X12).label != "2x12" || items.get(CABINET_FULL_RANGE).label != "Full range") { return 106; }
	if (cab.controlAt(cab.indexOf("cutoff_hz")).choices().length != 0) { return 107; }
	var eq = RealtimeEq.studioPreset();
	var enabled = eq.controlAt(eq.indexOf("low_enabled")).choices();
	if (enabled.length != 2 || enabled.get(0).label != "Off" || enabled.get(1).label != "On") { return 108; }
	var delay = EffectCatalog.preset("studio.delay");
	var divisions = delay.controlAt(delay.indexOf("sync_division")).choices();
	if (divisions.length != 6 || divisions.get(3).label != "1/8D") { return 109; }
	var keys = EffectControls.choices(MidiNotes.chromaticKeys(), 0.0f, 11.0f);
	if (keys.length != 12) { return 110; }
	for (int pc = 0; pc < keys.length; pc++) {
		if (keys.get(pc).value != pc || keys.get(pc).label != MidiNotes.pitchClassName(pc)) { return 111; }
	}
	if (!EffectControls.choices("0:A 2:B", 0.0f, 1.0f).isEmpty() || !EffectControls.choices("0:A 1:", 0.0f, 1.0f).isEmpty()) { return 112; }
	if (!EffectControls.choices("0:A 1:B", 0.0f, 2.0f).isEmpty() || !EffectControls.choices("bool", -1.0f, 1.0f).isEmpty()) { return 113; }
	var generic = PedalCabinet.voicing(CABINET_GENERIC, 250.5f, 780);
	if (generic.cutoffHz != 4881.75f || generic.resonancePermille != 100) { return 114; }
	var speaker = PedalCabinet.voicing(CABINET_4X12, 500.0f, 780);
	if (speaker.cutoffHz != 3354.0f || speaker.resonancePermille != 350 || speaker.lowCutHz != 70) { return 115; }
	if (PedalCabinet.voicing(CABINET_BASS, 0.0f, 100).cutoffHz != 1200.0f) { return 116; }
	if (cab.integer("model") != CABINET_GENERIC || cab.integer("cutoff_hz") != 5200 || cab.integer("resonance_permille") != 250) { return 117; }
	cab.setParameter("model", (float)CABINET_SMALL);
	cab.setParameter("cutoff_hz", 6234.25f);
	var saved = EffectCatalog.fromJson(EffectCatalog.toJson(cab), cab.model());
	if (saved.getParameter("cutoff_hz") != 6234.25f || saved.integer("model") != CABINET_SMALL) { return 118; }
	try { PedalCabinet.voicing(-1); return 119; } catch (string reason) {}
	return 0;
}

int calibration() {
	var early = EffectMeters.calibration(0.1f, 44LL, 44100, -12.0f, -42.0f, 1, 12.0f);
	var ready = EffectMeters.calibration(0.1f, 45LL, 44100, -12.0f, -42.0f, 1, 12.0f);
	if (early.enoughTime || early.gain != 1.0f || !ready.enoughTime || !ready.signal || ready.clipped) { return 101; }
	if (Math.fabs(ready.gainDb - 8.0f) > 0.0001f || Math.fabs(ready.gain - 2.5118864f) > 0.0001f) { return 102; }
	var quiet = EffectMeters.calibration(0.001f, 48000LL, 48000, -12.0f, -42.0f, 1000, 12.0f);
	var clipped = EffectMeters.calibration(1.0f, 48000LL, 48000, -12.0f, -42.0f, 1000, 12.0f);
	if (quiet.signal || quiet.gainDb != 0.0f || !clipped.clipped || clipped.gain != 1.0f) { return 103; }
	var limited = EffectMeters.calibration(0.01f, 48000LL, 48000, -12.0f, -42.0f, 1000, 12.0f);
	var hot = EffectMeters.calibration(0.5f, 4294967296LL, 48000, -12.0f, -42.0f, 1000, 12.0f);
	if (limited.gainDb != 12.0f || Math.fabs(hot.gain - 0.5023773f) > 0.0001f) { return 104; }
	var invalid = EffectMeters.calibration(uintBitsToFloat(2143289344u), 48000LL, 48000, -12.0f, -42.0f, 1000, 12.0f);
	if (invalid.signal || invalid.gain != 1.0f || invalid.peakDbfs != -144.0f) { return 105; }
	return 0;
}

@realtime
int peakTiming(struct EffectPeakHold a, struct EffectPeakHold b, struct EffectPeakHold immediate) {
	a = EffectMeters.advance(a, 1.5f, 1);
	b = EffectMeters.advance(b, 1.5f, 1);
	var split = a;
	// At 48 and 96 kHz the same elapsed time must give the same reading.
	a = EffectMeters.advance(a, 0.0f, 5760);
	if (a.peak != 1.5f || EffectMeters.advance(a, 2.0f, 0).peak != 1.5f) { return 94; }
	a = EffectMeters.advance(a, uintBitsToFloat(2143289344u), 12000);
	b = EffectMeters.advance(b, uintBitsToFloat(2139095040u), 35520);
	for (int i = 0; i < 555; i++) { split = EffectMeters.advance(split, 0.0f, 32); }
	if (a.peak != 0.75f || a.peak != b.peak || a.peak != split.peak) { return 95; }
	if (EffectMeters.advance(split, 0.0f, 12000).peak != 0.0f) { return 96; }
	a = EffectMeters.advance(a, 0.875f, 1);
	if (EffectMeters.advance(a, 0.25f, 5760).peak != 0.875f) { return 97; }
	immediate = EffectMeters.advance(immediate, 1.0f, 32);
	if (immediate.peak != 1.0f || EffectMeters.advance(immediate, 0.0f, 1).peak != 0.0f) { return 98; }
	return 0;
}

@realtime
int metering(float nanSample, float infiniteSample) {
	struct EffectMeter meter = {};
	EffectMeters.observe(&meter, -1.5f, nanSample);
	EffectMeters.observe(&meter, infiniteSample, -0.25f);
	EffectMeters.reduction(&meter, 7.0f);
	EffectMeters.reduction(&meter, 2.0f);
	EffectMeters.reduction(&meter, infiniteSample);
	float stereo[4] = {0.5f, -0.75f, -0.5f, 0.125f};
	if (EffectMeters.observeBlock(&meter, Span(stereo), 2, 3) || meter.rightPeak != 0.25f) { return 52; }
	if (!EffectMeters.observeBlock(&meter, Span(stereo), 2, 2)) { return 53; }
	if (meter.leftPeak != 1.5f || meter.rightPeak != 0.75f || meter.reductionDb != 7.0f || stereo[1] != -0.75f) { return 54; }
	EffectMeters.reset(&meter);
	if (meter.leftPeak != 0.0f || meter.rightPeak != 0.0f || meter.reductionDb != 0.0f) { return 55; }
	if (!EffectMeters.observeBlock(&meter, Span(stereo), 1, 2) || meter.leftPeak != 0.75f || meter.rightPeak != meter.leftPeak) { return 56; }
	return 0;
}

int recall() {
	var amp = RealtimeDrive.ampPreset();
	amp.setParameter("model", 0.49999997f);
	if (amp.integer("model") != 0) { return 30; }
	amp.setParameter("model", 2.75f);
	amp.setPosition("mix", 0.375f);
	var undo = amp.values();
	amp.setParameter("model", 6.0f);
	amp.recall(amp.model(), undo);
	if (amp.getParameter("model") != 2.75f || amp.integer("model") != 3 || amp.getParameter("mix") != 0.375f) { return 1; }
	var selected = RealtimeDrive.fromPreset(48000, amp);
	if (selected.guitar || selected.model != 3 || selected.mix != 0.375f) { return 2; }
	var pedal = RealtimeDrive.pedalPreset();
	try {
		amp.recall(pedal.model(), pedal.values());
		return 3;
	} catch (string error) {}
	try {
		amp.recall(amp.model(), {"drive": 1.0f, "missing": 0.0f});
		return 4;
	} catch (string error) {}
	if (amp.getParameter("drive") != 3.5f || amp.getParameter("model") != 2.75f) { return 5; }
	amp.recall(amp.model(), {"mix": -1.0f});
	if (amp.getParameter("model") != 4.0f || amp.getParameter("mix") != 0.0f) { return 6; }
	// Preset identity follows the key even when a host changes editor order.
	var reordered = EffectPreset(amp.model(), [amp.controlAt(5), amp.controlAt(0)]);
	reordered.recall(amp.model(), {"model": 2.75f, "mix": 0.5f});
	if (reordered.indexOf("model") != 1 || reordered.getParameter("mix") != 0.5f) { return 7; }
	var field = reordered.controlAt(0);
	field.id = "changed";
	if (reordered.controlAt(0).id != "mix") { return 8; }
	pedal.setParameter("drive_permille", 350.0f);
	pedal.setParameter("level_permille", 1777.0f);
	var voice = RealtimeDrive.fromPreset(48000, pedal);
	var direct = RealtimeDrive.guitarParams(48000, 0, 1.0f + 350.0f / 2000.0f * 18.0f, 0.25f, 1777.0f * 0.001f);
	if (!voice.guitar || voice.drive != direct.drive || voice.outputGain != direct.outputGain || voice.toneG != direct.toneG) { return 9; }
	return 0;
}

int models() {
	var chorus = RealtimeModulation.fromPreset(44100, RealtimeModulation.pedalChorusPreset());
	var flanger = RealtimeModulation.fromPreset(44100, RealtimeModulation.pedalFlangerPreset());
	var studio = RealtimeModulation.fromPreset(44100, RealtimeModulation.studioPreset(), true, 3800);
	if (!chorus.pedal || chorus.mode != 0 || chorus.mix != 0.0f || !flanger.pedal || flanger.mode != 1 || flanger.mix != 0.5f || studio.pedal || !studio.fast) { return 10; }
	var echo = RealtimeDelay.fromPreset(48000, RealtimeDelay.pedalPreset());
	var delay = StudioDelay.fromPreset(48000, StudioDelay.preset(), 256.5f);
	if (echo.frames != 14400 || echo.feedback != 0.25f * 0.95f || delay.frames != 256.5f || !delay.separateMix) { return 11; }
	var room = RealtimeReverb.fromPreset(48000, RealtimeReverb.pedalPreset());
	var settings = RealtimeReverb.studioPreset();
	var hall = RealtimeReverb.fromPreset(48000, settings);
	if (room.model != REVERB_AMBIENCE || hall.model != REVERB_HALL) { return 12; }
	settings.setParameter("mode", 3.0f);
	settings.setParameter("ir_preset", 1.0f);
	var response = RealtimeReverb.fromPreset(48000, settings);
	if (response.model != REVERB_IMPULSE || response.impulsePreset != 1 || response.preDelay != hall.preDelay) { return 13; }
	var eq = RealtimeEq.studioPreset();
	eq.setParameter("mid_gain_db", 6.0f);
	for (int i = 0; i < 8; i++) {
		var band = RealtimeEq.fromPreset(48000, eq, i);
		if ((band.m1 != 0.0f) != (i == 3)) { return 14; }
	}
	var crossover = RealtimeEq.fromPreset(48000, RealtimeEq.pedalPreset());
	if (crossover.model != EQ_PEDAL || crossover.m1 != 1.0f) { return 15; }
	var gate = RealtimeGate.fromPreset(48000, RealtimeGate.pedalPreset());
	var link = RealtimeGate.fromPreset(48000, RealtimeGate.studioPreset());
	if (gate.scale != GATE_LINEAR || gate.openThreshold != 0.03f || link.scale != GATE_DB || link.openThreshold != -40.0f) { return 16; }
	var compressor = RealtimeCompressor.studioPreset();
	compressor.setPosition("attack_ms", 0.5f);
	var attack = compressor.getParameter("attack_ms");
	if (attack < 4.89f || attack > 4.90f) { return 17; }
	var bus = RealtimeCompressor.fromPreset(48000, compressor);
	var single = RealtimeCompressor.pedalFromPreset(48000, RealtimeCompressor.pedalPreset());
	if (bus.thresholdDb != -14.0f || single.threshold != 0.65f) { return 18; }
	var safety = RealtimeLimiter.pedalFromPreset(48000, RealtimeLimiter.pedalPreset());
	var limiter = RealtimeLimiter.fromPreset(48000, RealtimeLimiter.studioPreset(), true);
	if (safety.ceiling != 0.95f || !limiter.fast || limiter.inputGain != 1.0f) { return 19; }
	return 0;
}

@realtime
int edits(struct RealtimeDriveParams a, struct RealtimeDriveParams b, Span<long long> starts, long long base) {
	// A block ends at the first edit. Simultaneous snapshots are cumulative.
	var empty = EffectAutomation.next(starts, 0, base + 7LL, 0);
	if (empty.cursor != 0 || empty.snapshot != -1 || empty.frames != 0) { return 22; }
	var seek = EffectAutomation.next(starts, 0, base + 23LL, 10);
	if (seek.snapshot != 2 || seek.cursor != 3 || seek.frames != 5) { return 23; }
	struct RealtimeDriveState direct = {};
	struct RealtimeDriveState packed = {};
	RealtimeDrive.prepare(&direct, a);
	RealtimeDrive.prepare(&packed, a);
	int cursor = 0;
	int position = 0;
	int blocks[4] = {7, 1, 17, 11};
	float samples[34];
	for (int i = 0; i < 4; i++) {
		int frames = blocks[i];
		int left = frames;
		for (int slice = 0; slice < frames; slice++) {
			if (left == 0) { break; }
			var run = EffectAutomation.next(starts, cursor, base + (long long)position, left);
			int count = run.frames;
			if (count <= 0 || count > left || run.snapshot == 0) { return 24; }
			if (run.snapshot == 2) { RealtimeDrive.setParams(&packed, a); }
			else if (run.snapshot >= 0) { RealtimeDrive.setParams(&packed, b); }
			cursor = run.cursor;
			for (int j = 0; j < count; j++) {
				samples[2 * j] = 0.75f;
				samples[2 * j + 1] = -0.125f;
			}
			if (!RealtimeDrive.processBlock(&packed, Span(samples), 2, count)) { return 25; }
			for (int j = 0; j < count; j++) {
				if (position == 7 || position == 28) { RealtimeDrive.setParams(&direct, b); }
				if (position == 9) { RealtimeDrive.setParams(&direct, a); }
				var y = RealtimeDrive.processFrame(&direct, 0.75f, -0.125f);
				if (samples[2 * j] != y.left || samples[2 * j + 1] != y.right) { return 26; }
				position++;
			}
			left -= count;
		}
	}
	if (cursor != 4) { return 27; }
	return 0;
}

int main() {
	int result = catalog();
	if (result != 0) { return result; }
	result = calibration();
	if (result != 0) { return result; }
	result = editorChoices();
	if (result != 0) { return result; }
	result = portable();
	if (result != 0) { return result; }
	result = powerFade();
	if (result != 0) { return result; }
	result = storage();
	if (result != 0) { return result; }
	if (EffectMeters.dbfs(0.0f, -96.0f) != -96.0f || EffectMeters.dbfs(1.0f, -96.0f) != 0.0f) { return 57; }
	if (EffectMeters.dbfs(0.001f, -48.0f) != -48.0f || Math.fabs(EffectMeters.dbfs(2.0f, -96.0f) - 6.0206f) > 0.0001f) { return 58; }
	result = recall();
	if (result != 0) { return result; }
	result = models();
	if (result != 0) { return result; }
	var preset = RealtimeDrive.pedalPreset();
	var a = RealtimeDrive.fromPreset(48000, preset);
	preset.setParameter("mix_permille", 0.0f);
	var b = RealtimeDrive.fromPreset(48000, preset);
	long long base = 4294967296LL;
	long long starts[4] = {base + 7LL, base + 7LL, base + 9LL, base + 28LL};
	long long unordered[2] = {9LL, 8LL};
	if (EffectAutomation.valid(Span(unordered), 2) || EffectAutomation.valid(Span(starts), 3)) { return 20; }
	if (!EffectAutomation.valid(Span(starts), 4)) { return 21; }
	var slow = EffectMeters.peakHold(48000, 120, 500);
	var fast = EffectMeters.peakHold(96000, 120, 500);
	var immediate = EffectMeters.peakHold(48000, 0, 0);
	unsigned long long before = RuntimeCounters.allocations();
	result = peakTiming(slow, fast, immediate);
	if (result != 0) { return result; }
	result = metering(uintBitsToFloat(2143289344u), uintBitsToFloat(2139095040u));
	if (result != 0) { return result; }
	result = edits(a, b, Span(starts), base);
	if (RuntimeCounters.allocationsSince(before) != 0ULL) { return 28; }
	return result;
}
"""


def test_effect_presets_and_automation(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    source = tmp_path / "EffectPresetCheck.btrc"
    source.write_text(SOURCE, encoding="utf-8")
    _check_effect_program(compiler, source, tmp_path, request)


def test_pedal_chain(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    source = Path(__file__).resolve().parents[1] / "btrc" / "fixtures" / "PedalChainContract.btrc"
    _check_effect_program(compiler, source, tmp_path, request)


def test_effect_curve_and_numeric_controls(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    source = Path(__file__).resolve().parents[1] / "btrc" / "fixtures" / "EffectCurveContract.btrc"
    _check_effect_program(compiler, source, tmp_path, request)


def test_mix_window(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    source = Path(__file__).resolve().parents[1] / "btrc" / "fixtures" / "MixWindowContract.btrc"
    _check_effect_program(compiler, source, tmp_path, request)


def test_audio_packets(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    source = Path(__file__).resolve().parents[1] / "btrc" / "fixtures" / "AudioEncoderContract.btrc"
    _check_effect_program(compiler, source, tmp_path, request)


@pytest.mark.parametrize("fixture", [
    "RealtimeVoiceContract", "InstrumentTunerContract", "StudioBatchContract", "LoudnessMeterContract",
    "StereoDispatchContract",
])
def test_realtime_voice_graph_growth(compiler: str, tmp_path: Path, request: pytest.FixtureRequest, fixture: str) -> None:
    source = Path(__file__).resolve().parents[1] / "btrc" / "fixtures" / f"{fixture}.btrc"
    _check_effect_program(compiler, source, tmp_path, request)


@pytest.mark.parametrize("fixture", ["AudioExchangePeerContract", "HostedPipelineContract"])
def test_hosted_audio(compiler: str, tmp_path: Path, request: pytest.FixtureRequest, fixture: str) -> None:
    source = Path(__file__).resolve().parents[1] / "btrc" / "fixtures" / f"{fixture}.btrc"
    _check_effect_program(compiler, source, tmp_path, request)


@pytest.mark.parametrize("fixture", ["PcmPageCacheContract", "WaveformStoreContract", "RecordingSpoolContract"])
def test_pcm_page_cache(compiler: str, tmp_path: Path, request: pytest.FixtureRequest, fixture: str) -> None:
    source = Path(__file__).resolve().parents[1] / "btrc" / "fixtures" / f"{fixture}.btrc"
    _check_effect_program(compiler, source, tmp_path, request)


def test_custom_impulse_and_sidechain_slices(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    source = Path(__file__).resolve().parents[1] / "btrc" / "fixtures" / "ImpulseVoiceContract.btrc"
    _check_effect_program(compiler, source, tmp_path, request)


def _check_effect_program(compiler: str, source: Path, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    generated = tmp_path / f"effects-{compiler}.c"
    executable = tmp_path / f"effects-{compiler}"
    plan = _transpile(compiler, source, generated, request)
    if compiler == "btrc":
        reference = tmp_path / "effects-reference.c"
        reference_plan = _transpile("python", source, reference, request)
        assert generated.read_bytes() == reference.read_bytes()
        assert plan.read_bytes() == reference_plan.read_bytes()

    cc = "/usr/bin/clang" if sys.platform == "darwin" and Path("/usr/bin/clang").is_file() else shutil.which("clang")
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=executable, cc=cc, compile_flags=["-O2"])
    result = subprocess.run([str(executable)], capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, f"stdout={result.stdout!r} stderr={result.stderr!r}"
