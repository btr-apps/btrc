"""Portable effect presets and callback edits through both compilers."""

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
import Library.Media.DSP.RealtimeCompressor;
import Library.Media.DSP.RealtimeDelay;
import Library.Media.DSP.RealtimeDrive;
import Library.Media.DSP.RealtimeEq;
import Library.Media.DSP.RealtimeGate;
import Library.Media.DSP.RealtimeLimiter;
import Library.Media.DSP.RealtimeModulation;
import Library.Media.DSP.RealtimeReverb;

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
	try {
		RealtimeReverb.fromPreset(48000, settings);
		return 13;
	} catch (string error) {}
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
		int left = blocks[i];
		while (left > 0) {
			var run = EffectAutomation.next(starts, cursor, base + (long long)position, left);
			if (run.frames <= 0 || run.frames > left || run.snapshot == 0) { return 24; }
			if (run.snapshot == 2) { RealtimeDrive.setParams(&packed, a); }
			else if (run.snapshot >= 0) { RealtimeDrive.setParams(&packed, b); }
			cursor = run.cursor;
			for (int j = 0; j < run.frames; j++) {
				samples[2 * j] = 0.75f;
				samples[2 * j + 1] = -0.125f;
			}
			if (!RealtimeDrive.processBlock(&packed, Span(samples), 2, run.frames)) { return 25; }
			for (int j = 0; j < run.frames; j++) {
				if (position == 7 || position == 28) { RealtimeDrive.setParams(&direct, b); }
				if (position == 9) { RealtimeDrive.setParams(&direct, a); }
				var y = RealtimeDrive.processFrame(&direct, 0.75f, -0.125f);
				if (samples[2 * j] != y.left || samples[2 * j + 1] != y.right) { return 26; }
				position++;
			}
			left -= run.frames;
		}
	}
	if (cursor != 4) { return 27; }
	return 0;
}

int main() {
	int result = recall();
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
	unsigned long long before = RuntimeCounters.allocations();
	result = edits(a, b, Span(starts), base);
	if (RuntimeCounters.allocationsSince(before) != 0ULL) { return 28; }
	return result;
}
"""


def test_effect_presets_and_automation(compiler: str, tmp_path: Path, request: pytest.FixtureRequest) -> None:
    source = tmp_path / "EffectPresetCheck.btrc"
    source.write_text(SOURCE, encoding="utf-8")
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
