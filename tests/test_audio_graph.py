"""Edits of a playing `SignalGraph`, `AudioBusMixer` and `EffectChain`: the sound goes on, tails stay, no data race.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_audio_graph.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402

IMPORTS = """import Library.Audio.DSP.Biquad;
import Library.Audio.DSP.BusMixer;
import Library.Audio.DSP.Effects;
import Library.Audio.DSP.SignalGraph;
import Library.Core.Atomic;
"""

# Counts how often it is prepared, and passes its input on.
PROBE = """
class PrepareProbe extends AudioProcessorBase {
	public i64 prepares = 0;

	public PrepareProbe() {
		super([ParamSpec(0, "unused", "norm", 0.0, 1.0, 0.0, ParamTaper.Linear)]);
	}

	public override void onPrepare(f64 sampleRate, i64 maxBlockSize) {
		self.prepares += 1;
	}

	@dsp public override void reset() {}
	@dsp public override void processBlock(MemoryRange<f32> left, MemoryRange<f32> right, i64 frames) {}
}
"""


def _run(code: str, environment: dict[str, str] | None = None) -> list[str]:
    with tempfile.TemporaryDirectory() as raw:
        td = Path(raw)
        pkg = td / "AudioGraph"
        pkg.mkdir()
        (pkg / "package.btrd").write_text("package AudioGraph;\ndependency Library.Core;\ndependency Library.Audio;\n")
        (pkg / "Main.btrc").write_text(IMPORTS + code)
        res = build(pkg, td / "store", jobs=2)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = subprocess.run([res.executable], capture_output=True, text=True, timeout=120,
                              env={**os.environ, **(environment or {})})
        if proc.returncode:
            raise AssertionError(f"exit {proc.returncode}\n{proc.stdout}\n{proc.stderr[:4000]}")
        return proc.stdout.splitlines()


def _thread_sanitizer(folder: Path) -> str | None:
    """A compiler that builds with ThreadSanitizer, or `None` when no compiler here makes a program that runs with it."""
    source = folder / "probe.c"
    source.write_text("int main(void) { return 0; }\n")
    # Apple's own compiler looks for its SDK in these variables, which the development shell points elsewhere.
    for number, compiler in enumerate(("clang", "cc", "env -u DEVELOPER_DIR -u SDKROOT /usr/bin/clang")):
        wrapper = folder / f"tsan-{number}"
        wrapper.write_text(f'#!/bin/sh\nexec {compiler} -fsanitize=thread -g "$@"\n')
        wrapper.chmod(0o755)
        try:
            subprocess.run([wrapper, source, "-o", folder / "probe"], check=True, capture_output=True)
            subprocess.run([folder / "probe"], check=True, capture_output=True)
        except (OSError, subprocess.CalledProcessError):
            continue
        return str(wrapper)
    return None


class PlayingGraphTests(unittest.TestCase):
    # Today an edit outputs silence until the next `prepare`.
    @unittest.expectedFailure
    def test_a_graph_plays_on_while_it_is_edited(self):
        lines = _run("""
bool same(MemoryRange<f32> a, MemoryRange<f32> b) {
	for (i64 i = 0; i < a.length; i += 1) {
		if (Math.f32ToBits(a[i]) != Math.f32ToBits(b[i])) {
			return false;
		}
	}
	return true;
}

void main() {
	SignalGraph graph = SignalGraph(48000.0);
	u64 sine = graph.addSineOsc(440.0, 0.5);
	u64 out = graph.addOutput();
	graph.connect(sine, out);
	var (wantLeft, _) = graph.renderOffline(256, 64);
	graph.reset();
	MemoryRange<f32> left = MemoryRange.allocate<f32>(64);
	MemoryRange<f32> right = MemoryRange.allocate<f32>(64);
	graph.processBlock(left, right, 64);
	Console.print(same(left, wantLeft.slice(0, 64)));

	// An unconnected node changes nothing, before or after the edit is prepared.
	u64 mixer = graph.addMixer(0.5);
	graph.processBlock(left, right, 64);
	Console.print(same(left, wantLeft.slice(64, 64)));
	graph.prepare(64);
	graph.processBlock(left, right, 64);
	Console.print(same(left, wantLeft.slice(128, 64)));

	// A new route is heard once it is prepared, and the oscillator keeps its phase.
	graph.disconnect(sine, out);
	graph.connect(sine, mixer);
	graph.connect(mixer, out);
	graph.prepare(64);
	graph.processBlock(left, right, 64);
	bool half = true;
	for (i64 i = 0; i < 64; i += 1) {
		half = half && Math.absFloat(f64(left[i]) - f64(wantLeft[192 + i]) * 0.5) < 1e-6;
	}
	Console.print(half);
}
""")
        self.assertEqual(lines, ["true"] * 4)

    # Today every edit prepares every processor again, which clears its delay lines.
    @unittest.expectedFailure
    def test_bus_edits_keep_every_tail_and_prepare_only_new_processors(self):
        lines = _run(PROBE + """
AudioBusMixer ringing(DelayProcessor delay, PrepareProbe probe) {
	AudioBusMixer mixer = AudioBusMixer(48000.0, 64);
	u64 master = mixer.createBus("Master");
	u64 wet = mixer.createBus("Wet", master);
	delay[DELAY_PARAM_TIME_L_MS] = 2.0;
	delay[DELAY_PARAM_TIME_R_MS] = 3.0;
	delay[DELAY_PARAM_FEEDBACK] = 0.7;
	ReverbProcessor reverb = ReverbProcessor();
	mixer.addBusProcessor(wet, delay);
	mixer.addBusProcessor(wet, reverb);
	mixer.addBusProcessor(wet, probe);
	MemoryRange<f32> impulse = MemoryRange.allocate<f32>(64);
	impulse[0] = 1.0;
	mixer.mixVoiceStereo(wet, impulse, impulse, 64);
	return mixer;
}

void main() {
	PrepareProbe probe = PrepareProbe();
	AudioBusMixer still = ringing(DelayProcessor(100.0), PrepareProbe());
	AudioBusMixer edited = ringing(DelayProcessor(100.0), probe);
	MemoryRange<f32> wantLeft = MemoryRange.allocate<f32>(64);
	MemoryRange<f32> wantRight = MemoryRange.allocate<f32>(64);
	MemoryRange<f32> left = MemoryRange.allocate<f32>(64);
	MemoryRange<f32> right = MemoryRange.allocate<f32>(64);
	bool exact = true;
	bool audible = false;
	u64 last = u64(0);
	for (i64 block = 0; block < 100; block += 1) {
		still.processBlock(wantLeft, wantRight, 64);
		edited.processBlock(left, right, 64);
		for (i64 i = 0; i < 64; i += 1) {
			exact = exact && Math.f32ToBits(left[i]) == Math.f32ToBits(wantLeft[i]) && Math.f32ToBits(right[i]) == Math.f32ToBits(wantRight[i]);
			audible = audible || block > 90 && left[i] != 0.0;
		}
		last = edited.createBus("Other", block % 2 == 1 ? last : null);
		edited.addBusProcessor(last, GainProcessor(-3.0));
		if (block % 3 == 0) {
			edited.removeBus(last);
			last = edited.createBus("Again");
		}
	}
	Console.print(f"{exact} {audible} {probe.prepares}");
}
""")
        self.assertEqual(lines, ["true true 1"])

    # Today a block longer than the prepared one leaves the rest of the caller's buffer as it was.
    @unittest.expectedFailure
    def test_a_block_longer_than_the_prepared_one_is_whole(self):
        lines = _run("""
void main() {
	SignalGraph graph = SignalGraph(48000.0);
	u64 sine = graph.addSineOsc(440.0, 0.5);
	u64 out = graph.addOutput();
	graph.connect(sine, out);
	var (want, _) = graph.renderOffline(200, 64);
	graph.reset();
	EffectChain chain = EffectChain();
	chain.add(DelayProcessor(100.0));
	chain.prepare(48000.0, 64);
	MemoryRange<f32> left = MemoryRange.allocate<f32>(200);
	MemoryRange<f32> right = MemoryRange.allocate<f32>(200);
	left.fill(9.0);
	graph.processBlock(left, right, 200);
	bool whole = true;
	for (i64 i = 0; i < 200; i += 1) {
		whole = whole && left[i] == want[i];
	}
	Console.print(whole);
}
""")
        self.assertEqual(lines, ["true"])

    # Today ThreadSanitizer stops the program: `mixVoiceStereo` reads the bus table while `createBus` writes it.
    @unittest.expectedFailure
    def test_edits_and_parameters_do_not_race_with_the_audio_thread(self):
        with tempfile.TemporaryDirectory() as raw:
            compiler = _thread_sanitizer(Path(raw))
            if compiler is None:
                self.skipTest("no compiler here links a program with ThreadSanitizer that runs")
            with mock.patch.dict(os.environ, {"BTRC_CC": compiler}):
                lines = _run("""
void main() {
	AudioBusMixer mixer = AudioBusMixer(48000.0, 64);
	u64 master = mixer.createBus("Master");
	u64 voice = mixer.createBus("Voice", master);
	BiquadProcessor filter = BiquadProcessor();
	LevelMeterProcessor meter = LevelMeterProcessor();
	DynamicsProcessor limiter = DynamicsProcessor();
	mixer.addBusProcessor(voice, filter);
	mixer.addBusProcessor(voice, limiter);
	mixer.addBusProcessor(voice, meter);
	EffectChain chain = EffectChain();
	chain.add(GainProcessor(-6.0));
	chain.prepare(48000.0, 64);
	Atomic<bool> stop = Atomic<bool>(false);
	Atomic<i64> blocks = Atomic<i64>(0);
	Atomic<bool> finite = Atomic<bool>(true);
	MemoryRange<f32> tone = MemoryRange.allocate<f32>(64);
	tone.fill(0.25);

	VoidTask audio = spawn(() => {
		MemoryRange<f32> left = MemoryRange.allocate<f32>(64);
		MemoryRange<f32> right = MemoryRange.allocate<f32>(64);
		while (!stop.get()) {
			mixer.mixVoiceStereo(voice, tone, tone, 64);
			mixer.processBlock(left, right, 64);
			chain.processBlock(left, right, 64);
			for (i64 i = 0; i < 64; i += 1) {
				if (!Math.isFinite(f64(left[i])) || Math.abs(left[i]) > 4.0) {
					finite.set(false);
				}
			}
			blocks.add(1);
		}
	});

	i64 edits = 0;
	f64 seen = 0.0;
	while (edits < 60 || blocks.get() < 200) {
		u64 bus = mixer.createBus("Extra", master);
		u64 stage = chain.add(DelayProcessor(5.0));
		mixer.addBusProcessor(bus, ReverbProcessor());
		filter[BIQUAD_PARAM_FREQ_HZ] = f32(200 + edits % 50 * 100);
		filter.kind = edits % 2 == 0 ? BiquadType.HighPass : BiquadType.LowPass;
		mixer.setBusGainDb(voice, f32(-(edits % 12)));
		mixer.setBusSolo(voice, edits % 3 == 0);
		mixer.addDuckingRule(voice, bus);
		chain.setBypassed(stage, edits % 2 == 0);
		seen += f64(meter.peakLeft + limiter.gainReductionDb + mixer.busDuckMultiplier(bus));
		meter.resetClip();
		mixer.removeBus(bus);
		chain.remove(stage);
		edits += 1;
	}
	stop.set(true);
	audio.join();
	Console.print(f"{finite.get()} {Math.isFinite(seen)} {chain.length} {mixer.busCount}");
}
""", {"TSAN_OPTIONS": "exitcode=66 halt_on_error=1"})
        self.assertEqual(lines, ["true true 1 2"])


if __name__ == "__main__":
    unittest.main()
