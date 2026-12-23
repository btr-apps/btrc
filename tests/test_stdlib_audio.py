"""End-to-end build, execution, concurrency, DSP parity, and adversarial regression tests for `Library.Audio`.

From the repository root:
    nix develop -c env PYTHONPATH=tests python3 -B -m unittest tests/test_stdlib_audio.py
"""

from __future__ import annotations

import shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))
from btrc.build import build  # noqa: E402

ALL_26_EFFECTS_BTRC = (
    "EffectKind.Gain, EffectKind.ParametricEQ3, EffectKind.HighPass, EffectKind.LowPass, "
    "EffectKind.Compressor, EffectKind.Limiter, EffectKind.NoiseGate, EffectKind.DeEsser, "
    "EffectKind.Chorus, EffectKind.Flanger, EffectKind.Phaser, EffectKind.Tremolo, "
    "EffectKind.Vibrato, EffectKind.StereoDelay, EffectKind.TapeDelay, EffectKind.PingPongDelay, "
    "EffectKind.PlateReverb, EffectKind.HallReverb, EffectKind.SpringReverb, EffectKind.Overdrive, "
    "EffectKind.Distortion, EffectKind.Fuzz, EffectKind.TubeAmp, EffectKind.CabinetSim, "
    "EffectKind.PitchShifter, EffectKind.StereoWidener"
)


def _run_audio(code: str) -> list[str]:
    with tempfile.TemporaryDirectory() as raw:
        td = Path(raw)
        pkg = td / "AudioTest"
        pkg.mkdir()
        (pkg / "package.btrd").write_text(
            "package AudioTest;\ndependency Library.Core;\ndependency Library.Audio;\n"
        )
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, td / "store", jobs=2)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = subprocess.run([res.executable], check=True, capture_output=True, text=True, timeout=60)
        return proc.stdout.splitlines()


class TestLibraryAudio(unittest.TestCase):
    def test_dsp_catalog_and_formats_parity(self):
        lines = _run_audio(f"""import Library.Audio.DspCatalog;
import Library.Audio.Formats;
import Library.Core.Data.JSON;
import Library.Core.Map;
import Library.Core.Math;
import Library.Core.Vector;

void main() {{
	// 1. All 26 effects, metadata, bounds, clamping, slot constants, inspector JSON, and preset JSON.
	Console.print(EffectCatalog.effectCount() == 26);
	Vector<EffectKind> allEffects = [{ALL_26_EFFECTS_BTRC}];
	bool catalogOk = allEffects.length == 26 && SLOT_Compressor_threshold_db == 0 && SLOT_ParametricEQ3_high_gain_db == 6;
	for k in allEffects {{
		EffectKind? back = EffectCatalog.effectByName(EffectCatalog.effectName(k));
		i64 pc = EffectCatalog.paramCount(k);
		if (back == null || back != k || EffectCatalog.effectDisplayName(k).isEmpty || pc < 2) {{ catalogOk = false; }}
		if (EffectCatalog.paramIndexByName(k, "__no_such_param__") != null) {{ catalogOk = false; }}
		for (i64 p = 0; p < pc; p += 1) {{
			ParamMeta m = EffectCatalog.paramMeta(k, p);
			i64? idx = EffectCatalog.paramIndexByName(k, m.name);
			bool badRange = m.minValue >= m.maxValue || m.defaultValue < m.minValue || m.defaultValue > m.maxValue;
			bool badClamp = EffectCatalog.clampParam(k, p, m.minValue - 999.0) != m.minValue
				|| EffectCatalog.clampParam(k, p, m.maxValue + 999.0) != m.maxValue
				|| EffectCatalog.clampParam(k, p, f32(Math.nan())) != m.defaultValue;
			if (badRange || badClamp || idx == null || idx != p || m.unit.isEmpty) {{ catalogOk = false; }}
		}}
	}}
	Console.print(catalogOk && EffectCatalog.effectDelaySeconds(EffectKind.StereoDelay) == 2.05
		&& EffectCatalog.effectReverbScale(EffectKind.HallReverb) == 1.15 && EffectCatalog.effectDelaySeconds(EffectKind.Gain) == 0.0);

	// Inspector JSON validity & exact param count for ParametricEQ3 (7 params).
	string eqSchema = EffectCatalog.inspectorSchemaJson(EffectKind.ParametricEQ3);
	Map<string, JSONValue>? obj = JSON.asObject(JSON.parse(eqSchema));
	bool schemaOk = false;
	if (obj != null) {{
		JSONValue? pArr = obj["params"];
		if (pArr != null) {{
			Vector<JSONValue>? items = JSON.asArray(pArr);
			schemaOk = items != null && items.length == 7 && eqSchema.contains("3-Band Parametric EQ") && eqSchema.contains("mid_gain_db");
		}}
	}}
	Console.print(schemaOk);

	// Preset JSON round-trip using operator [] / []=, out-of-range clamping, and omitted-param defaults.
	EffectPreset comp = EffectPreset(EffectKind.Compressor, true);
	comp[SLOT_Compressor_threshold_db] = -24.5;
	comp[SLOT_Compressor_ratio] = 8.0;
	EffectPreset restored = EffectCatalog.deserializePresetJson(EffectCatalog.serializePresetJson(comp));
	Console.print(restored.kind == EffectKind.Compressor && restored.bypassed
		&& restored[SLOT_Compressor_threshold_db] == -24.5 && restored[SLOT_Compressor_ratio] == 8.0 && restored[SLOT_Compressor_attack_ms] == 10.0);
	EffectPreset partial = EffectCatalog.deserializePresetJson("{{\\"effect\\": \\"Overdrive\\", \\"params\\": {{\\"drive\\": 5.0}}}}");
	Console.print(partial.kind == EffectKind.Overdrive && !partial.bypassed && partial[SLOT_Overdrive_drive] == 1.0 && partial[SLOT_Overdrive_tone_hz] == 3500.0);

	// 2. SampleFormat & AudioStatus complete 6-backend parity.
	Console.print(sampleFormatCount() == 6 && audioStatusCount() == 10);
	Console.print(sampleFormatBytes(SampleFormat.F32) == 4 && sampleFormatIsFloat(SampleFormat.F32) && sampleFormatBitDepth(SampleFormat.F32) == 32);
	Console.print(sampleFormatBytes(SampleFormat.I24) == 3 && !sampleFormatIsFloat(SampleFormat.I24) && sampleFormatIsSigned(SampleFormat.I24));
	Console.print(sampleFormatBytes(SampleFormat.U8) == 1 && !sampleFormatIsSigned(SampleFormat.U8));
	Console.print(sampleFormatBackendName(SampleFormat.F32, AudioBackend.CoreAudio) == "kAudioFormatLinearPCM_F32"
		&& sampleFormatBackendName(SampleFormat.I24, AudioBackend.Alsa) == "SND_PCM_FORMAT_S24_3LE"
		&& sampleFormatBackendName(SampleFormat.F32, AudioBackend.PipeWire) == "SPA_AUDIO_FORMAT_F32_LE");
	Console.print(sampleFormatBackendName(SampleFormat.I16, AudioBackend.Wasapi) == "WAVE_FORMAT_PCM_16"
		&& sampleFormatBackendName(SampleFormat.I16, AudioBackend.AAudio) == "AAUDIO_FORMAT_PCM_I16"
		&& sampleFormatBackendName(SampleFormat.F32, AudioBackend.WebAudio) == "f32-planar");
	Console.print(audioStatusIsRetryable(AudioStatus.BufferUnderrun) && !audioStatusIsRetryable(AudioStatus.DeviceDisconnected)
		&& audioStatusBackendSymbol(AudioStatus.BufferUnderrun, AudioBackend.PipeWire) == "PW_XRUN_UNDERRUN"
		&& audioStatusBackendCode(AudioStatus.DeviceDisconnected, AudioBackend.AAudio) == -899);
}}
""")
        self.assertEqual(lines, ["true"] * 12)

    def test_formats_complete_join_rejects_missing_and_extra_e0146(self):
        with tempfile.TemporaryDirectory() as raw:
            td = Path(raw)
            pkg = td / "BadFormats"
            (pkg / "tables").mkdir(parents=True)
            core = ROOT / "stdlib" / "Core"
            (pkg / "package.btrd").write_text(f'package BadFormats;\n@path("{core}") dependency Library.Core;\n')
            (pkg / "btrc.toml").write_text(
                '[[generate]]\nmodule = "BadFormats.Fmt"\n'
                'schema = ["tables/audio_formats.btrd"]\ntemplate = "tables/audio_formats_emit.btrd"\n'
            )
            (pkg / "Main.btrc").write_text("import BadFormats.Fmt;\nvoid main() { Console.print(sampleFormatCount()); }\n")
            shutil.copy2(ROOT / "stdlib/Audio/tables/audio_formats_emit.btrd", pkg / "tables/audio_formats_emit.btrd")
            orig = (ROOT / "stdlib/Audio/tables/audio_formats.btrd").read_text()

            missing = orig.replace('@row("webaudio_format", native_name = "s24-packed", native_code = 4) row I24;\n', "")
            (pkg / "tables/audio_formats.btrd").write_text(missing)
            res_miss = build(pkg, td / "store1")
            self.assertTrue(any("E0146" in d and "missing row" in d for d in res_miss.diagnostics), res_miss.diagnostics)

            extra = orig + '@row("coreaudio_status", native_symbol = "kBogus", native_code = 999) row Bogus;\n'
            (pkg / "tables/audio_formats.btrd").write_text(extra)
            res_extra = build(pkg, td / "store2")
            self.assertTrue(any("E0146" in d and "extra row" in d for d in res_extra.diagnostics), res_extra.diagnostics)

    def test_realtime_spsc_mpsc_blockpool_bankswitch(self):
        lines = _run_audio("""import Library.Audio.Realtime.BankSwitch;
import Library.Audio.Realtime.BlockPool;
import Library.Audio.Realtime.MpscRing;
import Library.Audio.Realtime.SpscRing;
import Library.Core.Atomic;
import Library.Core.MemoryRange;
import Library.Core.Vector;

class ParamSnap {
	public i64 rev;
	public i64 mirror;
	public ParamSnap(i64 rev, i64 mirror) { self.rev = rev; self.mirror = mirror; }
}

void pushRange(MpscRing<i64> q, i64 start, i64 count) {
	for (i64 i = 0; i < count; i += 1) { while (!q.tryPush(start + i)) {} }
}

void main() {
	// 1. SpscRing multi-threaded FIFO stress test (properties + exact sequence/sum).
	SpscRing<i64> spsc = SpscRing<i64>(64);
	Console.print(spsc.capacity == 64 && spsc.isEmpty && spsc.availableRead == 0 && spsc.availableWrite == 64 && !spsc.isFull);
	i64 spscCount = 8000;
	var prod = spawn(() => { for (i64 i = 1; i <= spscCount; i += 1) { while (!spsc.tryPush(i)) {} } });
	var cons = spawn(() => {
		i64 expected = 1; i64 sum = 0; bool ordered = true;
		while (expected <= spscCount) {
			i64? got = spsc.tryPop();
			if (got != null) {
				if (got != expected) { ordered = false; }
				sum += got; expected += 1;
			}
		}
		return ordered && sum == (spscCount * (spscCount + 1)) / 2;
	});
	prod.join();
	Console.print(cons.join() && spsc.isEmpty);

	// 2. MpscRing 4-producer stress test.
	MpscRing<i64> mpsc = MpscRing<i64>(128);
	i64 perProd = 1500;
	var p1 = spawn(() => { pushRange(mpsc, 1, perProd); });
	var p2 = spawn(() => { pushRange(mpsc, perProd + 1, perProd); });
	var p3 = spawn(() => { pushRange(mpsc, 2 * perProd + 1, perProd); });
	var p4 = spawn(() => { pushRange(mpsc, 3 * perProd + 1, perProd); });
	i64 totalItems = 4 * perProd; i64 received = 0; i64 mpscSum = 0;
	while (received < totalItems) {
		i64? v = mpsc.tryPop();
		if (v != null) { mpscSum += v; received += 1; }
	}
	p1.join(); p2.join(); p3.join(); p4.join();
	Console.print(received == totalItems && mpscSum == (totalItems * (totalItems + 1)) / 2 && mpsc.isEmpty && mpsc.availableRead == 0);

	// 3. AudioBlockPool O(1) reuse, null exhaustion, double-release protection, and zeroBlock.
	AudioBlockPool pool = AudioBlockPool(4, 2, 32);
	i64? b0 = pool.tryAcquire(); i64? b1 = pool.tryAcquire();
	i64? b2 = pool.tryAcquire(); i64? b3 = pool.tryAcquire();
	Console.print(b0 != null && b1 != null && b2 != null && b3 != null && pool.tryAcquire() == null && pool.availableBlocks == 0);
	bool reuseOk = false;
	if (b0 != null && b1 != null && b2 != null && b3 != null) {
		MemoryRange<f32>? c0 = pool.channel(b0, 0);
		MemoryRange<f32>? c1 = pool.channel(b0, 1);
		bool chOk = false;
		if (c0 != null && c1 != null) { c0[0] = 0.75; c1[31] = -0.25; pool.zeroBlock(b0); chOk = c0[0] == 0.0 && c1[31] == 0.0; }
		bool relOk = pool.tryRelease(b0) && !pool.tryRelease(b0);
		i64? reAcq = pool.tryAcquire();
		reuseOk = chOk && relOk && reAcq != null && reAcq == b0;
		if (reAcq != null) { pool.tryRelease(reAcq); }
		pool.tryRelease(b1); pool.tryRelease(b2); pool.tryRelease(b3);
	}
	Console.print(reuseOk && pool.availableBlocks == 4);

	// 4. MAJOR 6 regression: unpublished BankSwitch state & spurious leave() never underflows/deadlocks.
	BankSwitch<i64> unpub = BankSwitch<i64>([10, 20, 30], false);
	i64? firstStage = unpub.tryStage();
	unpub.leave(0); unpub.leave(0); unpub.leave(1);
	bool maj6Ok = unpub.publishedBank == null && unpub.enter() == null && firstStage != null && firstStage == 0
		&& unpub.activeReaders(0) == 0 && unpub.isIdle(0);
	if (firstStage != null) {
		unpub.publish(firstStage);
		i64? rd = unpub.enter();
		maj6Ok = maj6Ok && unpub.publishedBank == 0 && rd != null && rd == 0;
		if (rd != null) { unpub.leave(rd); unpub.leave(rd); maj6Ok = maj6Ok && unpub.activeReaders(rd) == 0; }
	}
	Console.print(maj6Ok);

	// 5. BankSwitch triple-buffered wait-free snapshot handoff under concurrent writer & reader.
	BankSwitch<ParamSnap> sw = BankSwitch<ParamSnap>([ParamSnap(0, 0), ParamSnap(0, 0), ParamSnap(0, 0)], true);
	i64? pinned = sw.enter();
	i64? st1 = sw.tryStage();
	bool handoffOk = false;
	if (pinned != null && st1 != null) {
		ParamSnap? stObj = sw.bank(st1);
		if (stObj != null) { stObj.rev = 42; stObj.mirror = 42; }
		sw.publish(st1);
		bool pinOk = pinned != st1 && !sw.isIdle(pinned) && sw.activeReaders(pinned) == 1;
		sw.leave(pinned);
		i64? rdNew = sw.enter();
		if (rdNew != null) {
			ParamSnap? gotNew = sw.bank(rdNew);
			handoffOk = pinOk && sw.isIdle(pinned) && rdNew == st1 && gotNew != null && gotNew.rev == 42;
			sw.leave(rdNew);
		}
	}
	Console.print(handoffOk);

	// Fresh triple-buffered BankSwitch for concurrent stress (no stale snapshot, final read after done, and never spurious null).
	BankSwitch<ParamSnap> swStress = BankSwitch<ParamSnap>([ParamSnap(0, 0), ParamSnap(0, 0), ParamSnap(0, 0)], true);
	Atomic<bool> done = Atomic<bool>(false);
	var writer = spawn(() => {
		for (i64 r = 1; r <= 4000; r += 1) {
			i64? slot = swStress.tryStage();
			while (slot == null) { slot = swStress.tryStage(); }
			if (slot != null) {
				ParamSnap? target = swStress.bank(slot);
				if (target != null) { target.rev = r; target.mirror = r * 3; }
				swStress.publish(slot);
			}
		}
		done.set(true, MemoryOrder.Release);
	});
	var reader = spawn(() => {
		bool consistent = true; i64 lastRev = -1;
		while (!done.get(MemoryOrder.Acquire)) {
			i64? b = swStress.enter();
			if (b == null) {
				consistent = false;
			} else {
				ParamSnap? snap = swStress.bank(b);
				if (snap != null) {
					if ((snap.rev > 0 && snap.mirror != snap.rev * 3) || snap.rev < lastRev) { consistent = false; }
					lastRev = snap.rev;
				}
				swStress.leave(b);
			}
		}
		i64? fin = swStress.enter();
		if (fin != null) {
			ParamSnap? finSnap = swStress.bank(fin);
			if (finSnap == null || finSnap.rev != 4000 || finSnap.mirror != 12000 || finSnap.rev < lastRev) { consistent = false; }
			swStress.leave(fin);
			return consistent;
		}
		return false;
	});
	writer.join();
	Console.print(reader.join());
}
""")
        self.assertEqual(lines, ["true"] * 8)

    def test_biquad_smoothing_and_automation_parity(self):
        lines = _run_audio("""import Library.Audio.DSP.Biquad;
import Library.Audio.DSP.Smoothing;
import Library.Core.Bytes.Ascii;
import Library.Core.Error;
import Library.Core.Math;
import Library.Core.MemoryRange;

void main() {
	// 1. Biquad LowPass, HighPass, Peak, Notch response & 4-lane f32x4 SIMD exact parity.
	BiquadFilter lpf = BiquadFilter();
	lpf.configure(BiquadType.LowPass, 1000.0, 0.70710678, 0.0, 48000.0);
	Console.print(lpf.magnitudeAt(1.0, 48000.0) > 0.999 && lpf.magnitudeAt(23500.0, 48000.0) < 0.01);
	f32 lpDc = 0.0;
	for (i64 i = 0; i < 400; i += 1) { lpDc = lpf.processSample(1.0); }
	lpf.reset();
	f32 lpNyq = 0.0;
	for (i64 i = 0; i < 400; i += 1) { lpNyq = lpf.processSample((i & 1) == 0 ? 1.0 : -1.0); }
	Console.print(Math.absFloat(f64(lpDc) - 1.0) < 0.002 && Math.absFloat(f64(lpNyq)) < 0.002);

	BiquadFilter hpf = BiquadFilter();
	hpf.configure(BiquadType.HighPass, 2000.0, 0.70710678, 0.0, 48000.0);
	Console.print(hpf.magnitudeAt(1.0, 48000.0) < 0.001 && hpf.magnitudeAt(23500.0, 48000.0) > 0.99);

	BiquadFilter peak = BiquadFilter(); peak.configure(BiquadType.Peak, 1000.0, 1.5, 6.0206, 48000.0);
	BiquadFilter notch = BiquadFilter(); notch.configure(BiquadType.Notch, 1000.0, 4.0, 0.0, 48000.0);
	Console.print(peak.magnitudeAt(1000.0, 48000.0) > 1.95 && peak.magnitudeAt(10.0, 48000.0) < 1.05 && notch.magnitudeAt(1000.0, 48000.0) < 0.01);

	BiquadFilter simdF = BiquadFilter(); simdF.configure(BiquadType.LowPass, 1500.0, 0.9, 0.0, 48000.0);
	BiquadFilter s0 = BiquadFilter(); BiquadFilter s1 = BiquadFilter();
	BiquadFilter s2 = BiquadFilter(); BiquadFilter s3 = BiquadFilter();
	s0.configure(BiquadType.LowPass, 1500.0, 0.9, 0.0, 48000.0); s1.configure(BiquadType.LowPass, 1500.0, 0.9, 0.0, 48000.0);
	s2.configure(BiquadType.LowPass, 1500.0, 0.9, 0.0, 48000.0); s3.configure(BiquadType.LowPass, 1500.0, 0.9, 0.0, 48000.0);
	MemoryRange<f32> quad = MemoryRange.allocate<f32>(64);
	MemoryRange<f32> ref = MemoryRange.allocate<f32>(64);
	for (i64 i = 0; i < 16; i += 1) {
		f32 t = f32(i) * 0.1;
		quad[i * 4] = t; quad[i * 4 + 1] = -t; quad[i * 4 + 2] = t * 0.5; quad[i * 4 + 3] = 1.0 - t * 0.25;
		ref[i * 4] = s0.processSample(quad[i * 4]); ref[i * 4 + 1] = s1.processSample(quad[i * 4 + 1]);
		ref[i * 4 + 2] = s2.processSample(quad[i * 4 + 2]); ref[i * 4 + 3] = s3.processSample(quad[i * 4 + 3]);
	}
	simdF.processInterleaved4(quad, 16);
	bool simdExact = true;
	for (i64 i = 0; i < 64; i += 1) { if (Math.f32ToBits(quad[i]) != Math.f32ToBits(ref[i])) { simdExact = false; } }
	Console.print(simdExact);

	// 2. MAJOR 7 regression: Biquad extreme gainDb / NaN config & NaN/Inf input do not poison filter state.
	BiquadFilter safeBq = BiquadFilter();
	safeBq.configure(BiquadType.LowShelf, 200.0, 0.707, 20000.0, 48000.0);
	f64 magExtreme = safeBq.magnitudeAt(100.0, 48000.0);
	safeBq.configure(BiquadType.LowPass, Math.nan(), Math.inf(), 0.0, 48000.0);
	f32 unityPass = safeBq.processSample(0.5);
	safeBq.configure(BiquadType.LowPass, 1000.0, 0.707, 0.0, 48000.0);
	safeBq.processSample(f32(Math.nan()));
	safeBq.processSample(f32(Math.inf()));
	f32 recovered = safeBq.processSample(0.5);
	f32x4 vPoison = safeBq.processSimd4(f32x4(f32(Math.nan()), f32(Math.inf()), f32(-Math.inf()), 0.5));
	f32x4 vRec = safeBq.processSimd4(f32x4(0.25));
	Console.print(Math.isFinite(magExtreme) && unityPass == 0.5 && Math.isFinite(f64(recovered))
		&& Math.isFinite(f64(vPoison.x)) && Math.isFinite(f64(vRec.x)) && Math.isFinite(f64(vRec.y))
		&& safeBq.magnitudeAt(Math.nan(), 48000.0) == 0.0);

	// 3. SmoothParam convergence + MAJOR 8 regression (NaN/Inf target & huge smoothMs clamped safely).
	SmoothParam expS = SmoothParam(0.0, 2.0, 48000.0, SmoothingMode.Exponential);
	expS.setTarget(1.0);
	f32 prev = -1.0; bool mono = true;
	for (i64 i = 0; i < 1000; i += 1) { f32 cur = expS.nextSample(); if (cur < prev) { mono = false; } prev = cur; }
	SmoothParam linS = SmoothParam(0.0, 1.0, 48000.0, SmoothingMode.Linear);
	linS.setTarget(1.0);
	MemoryRange<f32> ramp = MemoryRange.allocate<f32>(64);
	linS.processBlock(ramp, 64);
	SmoothParam guardS = SmoothParam(f32(Math.nan()), 1.0e12, 48000.0, SmoothingMode.Linear);
	guardS.setTarget(f32(Math.inf())); guardS.setTarget(0.5);
	f32 gStep = guardS.nextSample();
	SmoothParam wideS = SmoothParam(-3.0e38, 1.0, 48000.0, SmoothingMode.Linear);
	wideS.setTarget(3.0e38);
	f32 wideStep = wideS.nextSample();
	Console.print(mono && prev > 0.9999 && ramp[0] > 0.0 && ramp[47] == 1.0 && !linS.isSmoothing && Math.isFinite(f64(gStep)) && Math.isFinite(f64(wideStep)));

	// 4. ParamAutomation 1x512 vs 8x64 parity + NaN/Inf rejection + I64_MAX renderBlock saturation.
	ParamAutomation lane = ParamAutomation(0.0);
	bool rejNan = false; try { lane.addPoint(0, f32(Math.nan())); } catch (InvalidArgumentError e) { rejNan = true; }
	bool rejInf = false; try { lane.addPoint(1, f32(Math.inf())); } catch (InvalidArgumentError e) { rejInf = true; }
	lane.addPoint(0, 0.1, AutomationCurve.Linear);
	lane.addPoint(128, 0.9, AutomationCurve.Exponential);
	lane.addPoint(256, 0.2, AutomationCurve.SCurve);
	lane.addPoint(384, 0.8, AutomationCurve.Step);
	lane.addPoint(448, 0.5, AutomationCurve.Linear);
	MemoryRange<f32> oneShot = MemoryRange.allocate<f32>(512);
	lane.renderBlock(0, oneShot, 512);
	MemoryRange<f32> chunked = MemoryRange.allocate<f32>(512);
	MemoryRange<f32> tmp = MemoryRange.allocate<f32>(64);
	for (i64 blk = 0; blk < 8; blk += 1) { lane.renderBlock(blk * 64, tmp, 64); chunked.copyRange(blk * 64, tmp, 0, 64); }
	MemoryRange<f32> satOut = MemoryRange.allocate<f32>(4);
	lane.renderBlock(I64_MAX - 1, satOut, 4);
	bool autoExact = satOut[0] == 0.5 && satOut[3] == 0.5;
	for (i64 i = 0; i < 512; i += 1) { if (Math.f32ToBits(oneShot[i]) != Math.f32ToBits(chunked[i])) { autoExact = false; } }
	Console.print(rejNan && rejInf && autoExact && oneShot[400] == 0.8 && Math.absFloat(f64(oneShot[64]) - 0.5) < 0.001);
}
""")
        self.assertEqual(lines, ["true"] * 8)

    def test_effects_reverb_and_signal_graph_parity(self):
        lines = _run_audio(f"""import Library.Audio.DspCatalog;
import Library.Audio.DSP.Effects;
import Library.Audio.DSP.ReverbDelay;
import Library.Audio.DSP.SignalGraph;
import Library.Core.Error;
import Library.Core.Math;
import Library.Core.MemoryRange;
import Library.Core.Vector;

void fillTestSignal(MemoryRange<f32> l, MemoryRange<f32> r) {{
	for (i64 i = 0; i < l.length; i += 1) {{
		f64 t = f64(i) / 48000.0;
		l[i] = f32(0.5 * Math.sin(Math.tau() * 330.0 * t) + 0.25 * Math.sin(Math.tau() * 1760.0 * t));
		r[i] = f32(0.45 * Math.cos(Math.tau() * 440.0 * t) + 0.2 * Math.sin(Math.tau() * 2200.0 * t));
	}}
}}

void main() {{
	// 1. Multi-stage EffectChain (Gain, EQ, Comp, Delay, Overdrive, Reverb) 1x512 vs 8x64 parity using [] & SLOT_*.
	EffectChain chain = EffectChain();
	EffectProcessor gain = EffectProcessor(EffectKind.Gain, 48000.0); gain[SLOT_Gain_gain_db] = 3.0;
	EffectProcessor eq = EffectProcessor(EffectKind.ParametricEQ3, 48000.0);
	eq[SLOT_ParametricEQ3_low_gain_db] = 4.0; eq[SLOT_ParametricEQ3_mid_gain_db] = -3.0; eq[SLOT_ParametricEQ3_high_gain_db] = 2.5;
	EffectProcessor comp = EffectProcessor(EffectKind.Compressor, 48000.0); comp[SLOT_Compressor_threshold_db] = -12.0; comp[SLOT_Compressor_ratio] = 4.0;
	EffectProcessor delay = EffectProcessor(EffectKind.StereoDelay, 48000.0);
	delay[SLOT_StereoDelay_time_l_ms] = 2.0; delay[SLOT_StereoDelay_time_r_ms] = 3.0; delay[SLOT_StereoDelay_mix] = 0.4;
	EffectProcessor drive = EffectProcessor(EffectKind.Overdrive, 48000.0); drive[SLOT_Overdrive_drive] = 0.5; drive[SLOT_Overdrive_oversample_2x] = 1.0;
	EffectProcessor verb = EffectProcessor(EffectKind.PlateReverb, 48000.0); verb[SLOT_PlateReverb_pre_delay_ms] = 1.0; verb[SLOT_PlateReverb_mix] = 0.35;
	chain.add(gain); chain.add(eq); chain.add(comp); chain.add(delay); chain.add(drive); chain.add(verb);

	MemoryRange<f32> aL = MemoryRange.allocate<f32>(512); MemoryRange<f32> aR = MemoryRange.allocate<f32>(512);
	fillTestSignal(aL, aR); chain.processStereo(aL, aR, 512); chain.reset();
	MemoryRange<f32> bL = MemoryRange.allocate<f32>(512); MemoryRange<f32> bR = MemoryRange.allocate<f32>(512);
	fillTestSignal(bL, bR);
	for (i64 blk = 0; blk < 8; blk += 1) {{ chain.processStereo(bL.slice(blk * 64, 64), bR.slice(blk * 64, 64), 64); }}
	bool chainOk = chain[0] != null && chain[99] == null; bool nonZero = false;
	for (i64 i = 0; i < 512; i += 1) {{
		if (Math.f32ToBits(aL[i]) != Math.f32ToBits(bL[i]) || Math.f32ToBits(aR[i]) != Math.f32ToBits(bR[i]) || !Math.isFinite(f64(aL[i]))) {{ chainOk = false; }}
		if (Math.absFloat(f64(aL[i])) > 0.05) {{ nonZero = true; }}
	}}
	Console.print(chainOk && nonZero);

	// 2. All 26 EffectKinds finite & chunk-invariant + BLOCKER 4 (softClip) & MAJOR 9 (NaN/Inf recovery).
	Vector<EffectKind> kinds = [{ALL_26_EFFECTS_BTRC}];
	bool all26Ok = EffectProcessor.softClip(100.0) == 1.0 && EffectProcessor.softClip(-100.0) == -1.0
		&& EffectProcessor.softClip(f32(Math.nan())) == 0.0 && EffectProcessor.softClip(f32(Math.inf())) == 0.0;
	for k in kinds {{
		EffectProcessor fx = EffectProcessor(k, 48000.0);
		MemoryRange<f32> xL = MemoryRange.allocate<f32>(128); MemoryRange<f32> xR = MemoryRange.allocate<f32>(128);
		fillTestSignal(xL, xR); fx.processStereo(xL, xR, 128); fx.reset();
		MemoryRange<f32> yL = MemoryRange.allocate<f32>(128); MemoryRange<f32> yR = MemoryRange.allocate<f32>(128);
		fillTestSignal(yL, yR);
		fx.processStereo(yL.slice(0, 64), yR.slice(0, 64), 64);
		fx.processStereo(yL.slice(64, 64), yR.slice(64, 64), 64);
		for (i64 i = 0; i < 128; i += 1) {{
			if (!Math.isFinite(f64(xL[i])) || Math.f32ToBits(xL[i]) != Math.f32ToBits(yL[i]) || Math.f32ToBits(xR[i]) != Math.f32ToBits(yR[i])) {{ all26Ok = false; }}
		}}
		// Feed NaN/Inf burst and extreme +/-2e38 samples, then verify finite recovery across all 26 effects.
		MemoryRange<f32> pL = MemoryRange.allocate<f32>(8); MemoryRange<f32> pR = MemoryRange.allocate<f32>(8);
		pL[0] = f32(Math.nan()); pR[0] = f32(Math.inf()); pL[1] = 1.0e10; pR[1] = -1.0e10;
		pL[2] = 2.0e38; pR[2] = -2.0e38; pL[3] = 2.0e38; pR[3] = 2.0e38;
		for (i64 i = 4; i < 8; i += 1) {{ pL[i] = 0.25; pR[i] = -0.25; }}
		fx.processStereo(pL, pR, 8);
		for (i64 i = 0; i < 8; i += 1) {{ if (!Math.isFinite(f64(pL[i])) || !Math.isFinite(f64(pR[i]))) {{ all26Ok = false; }} }}
	}}
	Console.print(all26Ok);

	// 3. MAJOR 10 regression: DelayLine, CombFilter, ReverbTank survive NaN/Inf & extreme params.
	DelayLine dl = DelayLine(64);
	dl.write(f32(Math.inf()));
	f32 dlOut = dl.readInterpolated(f32(Math.nan()));
	CombFilter cf = CombFilter(32);
	f32 cf1 = cf.process(f32(Math.inf()), 10.0, -5.0);
	f32 cf2 = cf.process(0.5, 0.5, 0.2);
	ReverbTank rt = ReverbTank(1.0e9, 100.0);
	var (rvL, rvR) = rt.processSample(f32(Math.nan()), f32(Math.inf()), 5.0, -1.0, f32(Math.nan()), 2.0);
	Console.print(dl.capacity >= 64 && cf.length == 32 && Math.isFinite(f64(dlOut))
		&& Math.isFinite(f64(cf1)) && Math.isFinite(f64(cf2)) && Math.isFinite(f64(rvL)) && Math.isFinite(f64(rvR)));

	// 4. Domain physics: Limiter ceiling (including extreme 1e38 input overflow protection) & StereoDelay exact tap.
	EffectProcessor lim = EffectProcessor(EffectKind.Limiter, 48000.0);
	lim[SLOT_Limiter_ceiling_db] = -6.0206; lim[SLOT_Limiter_input_gain_db] = 12.0;
	MemoryRange<f32> hotL = MemoryRange.allocate<f32>(64); MemoryRange<f32> hotR = MemoryRange.allocate<f32>(64);
	hotL.fill(0.9); hotR.fill(0.9);
	lim.processStereo(hotL, hotR, 64);
	MemoryRange<f32> hugeL = MemoryRange.allocate<f32>(4); MemoryRange<f32> hugeR = MemoryRange.allocate<f32>(4);
	hugeL.fill(1.0e38); hugeR.fill(-1.0e38);
	lim.processStereo(hugeL, hugeR, 4);
	EffectProcessor gMax = EffectProcessor(EffectKind.Gain, 48000.0); gMax[SLOT_Gain_gain_db] = 24.0;
	MemoryRange<f32> gmL = MemoryRange.allocate<f32>(2); MemoryRange<f32> gmR = MemoryRange.allocate<f32>(2);
	gmL.fill(1.0e38); gmR.fill(-1.0e38);
	gMax.processStereo(gmL, gmR, 2);
	EffectProcessor dly = EffectProcessor(EffectKind.StereoDelay, 48000.0);
	dly[SLOT_StereoDelay_time_l_ms] = 1.0; dly[SLOT_StereoDelay_time_r_ms] = 1.0; dly[SLOT_StereoDelay_feedback] = 0.0; dly[SLOT_StereoDelay_mix] = 1.0;
	MemoryRange<f32> impL = MemoryRange.allocate<f32>(96); MemoryRange<f32> impR = MemoryRange.allocate<f32>(96);
	impL[0] = 1.0; impR[0] = 1.0;
	dly.processStereo(impL, impR, 96);
	Console.print(hotL[32] <= 0.51 && hotL[32] > 0.48 && Math.isFinite(f64(hugeL[0])) && Math.absFloat(f64(hugeL[0])) <= 0.51
		&& Math.isFinite(f64(gmL[0])) && impL[0] == 0.0 && Math.absFloat(f64(impL[48]) - 1.0) < 0.001);

	// 5. SignalGraph: cycles, topo, digest, offline-vs-live parity, BLOCKER 3 (re-prepare after add), MAJOR 11 (NaN guards).
	SignalGraph g = SignalGraph(48000.0);
	g.prepare(64); // BLOCKER 3: prepare BEFORE adding nodes, then re-prepare at same size!
	i64 nOsc1 = g.addSineOsc(220.0, 0.4); i64 nOsc2 = g.addSineOsc(330.0, 0.3);
	i64 nMix = g.addMixer(0.8);
	EffectProcessor gDrive = EffectProcessor(EffectKind.Overdrive, 48000.0); gDrive[SLOT_Overdrive_drive] = 0.6;
	i64 nFx = g.addEffect(gDrive);
	i64 nVerb = g.addEffect(EffectProcessor(EffectKind.HallReverb, 48000.0));
	i64 nOut = g.addOutput();
	g.connect(nOsc1, nMix); g.connect(nOsc2, nMix); g.connect(nMix, nFx); g.connect(nFx, nVerb); g.connect(nVerb, nOut);
	g.prepare(64);
	MemoryRange<f32> b3L = MemoryRange.allocate<f32>(64); MemoryRange<f32> b3R = MemoryRange.allocate<f32>(64);
	g.processBlock(b3L, b3R, 64);
	bool b3Audible = false;
	for (i64 i = 0; i < 64; i += 1) {{ if (Math.absFloat(f64(b3L[i])) > 0.05) {{ b3Audible = true; }} }}

	bool maj11Ok = true;
	try {{ SignalGraph(Math.nan()); maj11Ok = false; }} catch (InvalidArgumentError e) {{}}
	try {{ g.addSineOsc(Math.nan(), 0.5); maj11Ok = false; }} catch (InvalidArgumentError e) {{}}
	try {{ g.addMixer(f32(Math.inf())); maj11Ok = false; }} catch (InvalidArgumentError e) {{}}
	try {{ g.connect(nOsc1, nMix, f32(Math.nan())); maj11Ok = false; }} catch (InvalidArgumentError e) {{}}
	bool selfRej = false; try {{ g.connect(nFx, nFx); }} catch (StateError e) {{ selfRej = true; }}
	bool cycRej = false; try {{ g.connect(nOut, nMix); }} catch (StateError e) {{ cycRej = true; }}
	// Unprepared newly-added Output node zero-fills caller buffer instead of leaving stale data.
	SignalGraph gUnprep = SignalGraph(48000.0); gUnprep.prepare(4); gUnprep.addOutput();
	MemoryRange<f32> stL = MemoryRange.allocate<f32>(4); MemoryRange<f32> stR = MemoryRange.allocate<f32>(4);
	stL.fill(0.75); stR.fill(-0.75);
	gUnprep.processBlock(stL, stR, 4);
	Console.print(b3Audible && maj11Ok && selfRej && cycRej && stL[0] == 0.0 && stR[3] == 0.0);

	Vector<i64> topo = g.topologicalOrder();
	u64 d1 = g.digest(); u64 d2 = g.digest(); gDrive[SLOT_Overdrive_drive] = 0.75; u64 d3 = g.digest();
	Console.print(topo.length == 6 && topo.indexOf(nOsc1) < topo.indexOf(nMix) && topo.indexOf(nMix) < topo.indexOf(nFx)
		&& topo.indexOf(nFx) < topo.indexOf(nVerb) && topo.indexOf(nVerb) < topo.indexOf(nOut) && d1 == d2 && d1 != d3);

	var (off512L, off512R) = g.renderOffline(512, 512);
	var (off64L, off64R) = g.renderOffline(512, 64);
	g.prepare(32); g.reset();
	MemoryRange<f32> rtL = MemoryRange.allocate<f32>(512); MemoryRange<f32> rtR = MemoryRange.allocate<f32>(512);
	for (i64 blk = 0; blk < 16; blk += 1) {{ g.processBlock(rtL.slice(blk * 32, 32), rtR.slice(blk * 32, 32), 32); }}
	bool gExact = true; bool gAudible = false;
	for (i64 i = 0; i < 512; i += 1) {{
		if (Math.f32ToBits(off512L[i]) != Math.f32ToBits(off64L[i]) || Math.f32ToBits(off512R[i]) != Math.f32ToBits(off64R[i])
			|| Math.f32ToBits(off512L[i]) != Math.f32ToBits(rtL[i]) || Math.f32ToBits(off512R[i]) != Math.f32ToBits(rtR[i])) {{ gExact = false; }}
		if (Math.absFloat(f64(off512L[i])) > 0.05) {{ gAudible = true; }}
	}}
	Console.print(gExact && gAudible);

	// 6. rewindBufferInputs preserves stateful DSP tails & oscillator phase while rewinding BufferInput cursors.
	SignalGraph gRew = SignalGraph(48000.0);
	MemoryRange<f32> rwInL = MemoryRange.allocate<f32>(32); MemoryRange<f32> rwInR = MemoryRange.allocate<f32>(32);
	i64 rwBuf = gRew.addBufferInput(rwInL, rwInR);
	EffectProcessor rwDly = EffectProcessor(EffectKind.StereoDelay, 48000.0);
	rwDly[SLOT_StereoDelay_time_l_ms] = 1.0; rwDly[SLOT_StereoDelay_time_r_ms] = 1.0;
	rwDly[SLOT_StereoDelay_feedback] = 0.0; rwDly[SLOT_StereoDelay_mix] = 1.0;
	i64 rwFx = gRew.addEffect(rwDly);
	i64 rwOut = gRew.addOutput();
	gRew.connect(rwBuf, rwFx); gRew.connect(rwFx, rwOut);
	gRew.prepare(32);
	rwInL[0] = 1.0; rwInR[0] = 1.0;
	MemoryRange<f32> rwOutL = MemoryRange.allocate<f32>(32); MemoryRange<f32> rwOutR = MemoryRange.allocate<f32>(32);
	gRew.processBlock(rwOutL, rwOutR, 32);
	bool rwBlk1Silent = rwOutL[0] == 0.0 && rwOutL[31] == 0.0;
	gRew.rewindBufferInputs();
	rwInL.fill(0.0); rwInR.fill(0.0);
	gRew.processBlock(rwOutL, rwOutR, 32);
	bool rwTailKept = Math.absFloat(f64(rwOutL[16]) - 1.0) < 0.001 && Math.absFloat(f64(rwOutR[16]) - 1.0) < 0.001;
	// Refill input after second rewind to verify BufferInput cursor truly restarted at index 0.
	gRew.rewindBufferInputs();
	rwInL[0] = 0.5; rwInR[0] = 0.5;
	gRew.processBlock(rwOutL, rwOutR, 32);
	gRew.rewindBufferInputs();
	rwInL.fill(0.0); rwInR.fill(0.0);
	gRew.processBlock(rwOutL, rwOutR, 32);
	bool rwRewound = Math.absFloat(f64(rwOutL[16]) - 0.5) < 0.001 && Math.absFloat(f64(rwOutR[16]) - 0.5) < 0.001;
	Console.print(rwBlk1Silent && rwTailKept && rwRewound);
}}
""")
        self.assertEqual(lines, ["true"] * 8)

    def test_wav_and_flac_codecs(self):
        lines = _run_audio("""import Library.Audio.FlacCodec;
import Library.Audio.Formats;
import Library.Audio.WavCodec;
import Library.Core.Bytes.CodecOps;
import Library.Core.Error;
import Library.Core.Math;
import Library.Core.MemoryRange;
import Library.Core.Vector;

bool expectWavFail(MemoryRange<u8> raw) {
	try { WavCodec.decode(raw); return false; } catch (FormatError e) { return true; }
}
bool expectFlacFail(MemoryRange<u8> raw) {
	try { FlacCodec.decode(raw); return false; } catch (FormatError e) { return true; }
}

void main() {
	// 1. WAV round-trip (I16, I24, F32) + malformed input rejection.
	MemoryRange<f32> chL = MemoryRange.allocate<f32>(32);
	MemoryRange<f32> chR = MemoryRange.allocate<f32>(32);
	for (i64 i = 0; i < 32; i += 1) {
		chL[i] = f32(Math.sin(Math.tau() * f64(i) / 32.0) * 0.75);
		chR[i] = f32(Math.cos(Math.tau() * f64(i) / 32.0) * 0.5);
	}
	chL[0] = 0.0; chL[1] = 0.5; chL[2] = -0.5; chL[3] = -1.0;
	Vector<MemoryRange<f32>> stereo = [chL, chR];

	MemoryRange<u8> wav16 = WavCodec.encode(WavAudio(44100, SampleFormat.I16, stereo));
	WavAudio dec16 = WavCodec.decode(wav16);
	bool ok16 = dec16.sampleRate == 44100 && dec16.channels == 2 && dec16.frameCount == 32 && dec16.format == SampleFormat.I16;
	for (i64 i = 0; i < 32; i += 1) {
		if (Math.absFloat(f64(dec16.channelData[0][i] - chL[i])) > 0.0002 || Math.absFloat(f64(dec16.channelData[1][i] - chR[i])) > 0.0002) { ok16 = false; }
	}
	Console.print(ok16 && dec16.channelData[0][1] == 0.5 && dec16.channelData[0][3] == -1.0);

	WavAudio dec24 = WavCodec.decode(WavCodec.encode(WavAudio(48000, SampleFormat.I24, stereo)));
	WavAudio dec32 = WavCodec.decode(WavCodec.encode(WavAudio(96000, SampleFormat.F32, stereo)));
	bool ok2432 = dec24.format == SampleFormat.I24 && dec32.format == SampleFormat.F32;
	for (i64 i = 0; i < 32; i += 1) {
		if (Math.absFloat(f64(dec24.channelData[0][i] - chL[i])) > 0.000002
			|| Math.f32ToBits(dec32.channelData[0][i]) != Math.f32ToBits(chL[i])
			|| Math.f32ToBits(dec32.channelData[1][i]) != Math.f32ToBits(chR[i])) { ok2432 = false; }
	}
	Console.print(ok2432);

	MemoryRange<u8> badMagic = MemoryRange.allocate<u8>(wav16.length); badMagic.copyFrom(wav16); badMagic[0] = u8(0x58);
	MemoryRange<u8> hugeChunk = MemoryRange.allocate<u8>(wav16.length); hugeChunk.copyFrom(wav16); CodecOps.writeU32LE(hugeChunk, 40, u32(0x7FFFFFFF));
	MemoryRange<u8> badCh = MemoryRange.allocate<u8>(wav16.length); badCh.copyFrom(wav16); CodecOps.writeU16LE(badCh, 22, u16(0));
	Console.print(expectWavFail(badMagic) && expectWavFail(wav16.slice(0, 20)) && expectWavFail(hugeChunk) && expectWavFail(badCh));

	// 2. FLAC 16-bit & 24-bit round-trip + BLOCKER 1 (160 frames linear O(N) encode & 2-byte UTF-8 frame numbers).
	MemoryRange<i32> pcmL = MemoryRange.allocate<i32>(2560);
	MemoryRange<i32> pcmR = MemoryRange.allocate<i32>(2560);
	for (i64 i = 0; i < 2560; i += 1) { pcmL[i] = i < 32 ? 1234 : i32(((i * 777) % 30000) - 15000); pcmR[i] = i32(-((i * 513) % 28000) + 14000); }
	MemoryRange<u8> flacMulti = FlacCodec.encode(FlacAudio(48000, 16, [pcmL, pcmR]), 16);
	FlacAudio fMulti = FlacCodec.decode(flacMulti);
	bool flac16Ok = fMulti.sampleRate == 48000 && fMulti.channels == 2 && fMulti.bitsPerSample == 16 && fMulti.frameCount == 2560;
	for (i64 i = 0; i < 2560; i += 1) { if (fMulti.channelPcm[0][i] != pcmL[i] || fMulti.channelPcm[1][i] != pcmR[i]) { flac16Ok = false; } }
	Console.print(flac16Ok);

	MemoryRange<i32> pcm24 = MemoryRange.allocate<i32>(16);
	for (i64 i = 0; i < 16; i += 1) { pcm24[i] = i32((i - 8) * 500000); }
	MemoryRange<u8> flac24Bytes = FlacCodec.encode(FlacAudio(96000, 24, [pcm24]), 16);
	FlacAudio fDec24 = FlacCodec.decode(flac24Bytes);
	Console.print(fDec24.bitsPerSample == 24 && fDec24.channelPcm[0][0] == -4000000 && fDec24.channelPcm[0][15] == 3500000);

	// 3. BLOCKER 2 (untrusted totalSamples DoS) + MAJOR 13 (sampleRate > 655350, reserved sync/header bits, overlong UTF-8, PCM range).
	MemoryRange<i32> badPcm = MemoryRange.allocate<i32>(4); badPcm[0] = 40000;
	bool rejPcmRange = false; try { FlacAudio(48000, 16, [badPcm]); } catch (InvalidArgumentError e) { rejPcmRange = true; }

	// Patch STREAMINFO streamPacked (offset 18..25) to declare 1,000,000,000 samples (BLOCKER 2 DoS).
	MemoryRange<u8> dosBuf = MemoryRange.allocate<u8>(flac24Bytes.length); dosBuf.copyFrom(flac24Bytes);
	u64 origPacked = CodecOps.readU64BE(dosBuf, 18);
	CodecOps.writeU64BE(dosBuf, 18, (origPacked & ~u64(0xFFFFFFFFF)) | u64(1000000000));

	// Patch STREAMINFO sampleRate = 700000 (> 655350) -> must throw FormatError (MAJOR 13).
	MemoryRange<u8> badSr = MemoryRange.allocate<u8>(flac24Bytes.length); badSr.copyFrom(flac24Bytes);
	CodecOps.writeU64BE(badSr, 18, (origPacked & ~(u64(0xFFFFF) << 44)) | (u64(700000) << 44));

	// Patch frame header reserved sync bit (offset 43: 0xF8 -> 0xFA), srCode (offset 44), ssCode/reserved (offset 45), CRC tamper.
	MemoryRange<u8> badSync = MemoryRange.allocate<u8>(flac24Bytes.length); badSync.copyFrom(flac24Bytes); badSync[43] = u8(0xFA);
	MemoryRange<u8> badSrCode = MemoryRange.allocate<u8>(flac24Bytes.length); badSrCode.copyFrom(flac24Bytes); badSrCode[44] = u8(0x71);
	MemoryRange<u8> badResBit = MemoryRange.allocate<u8>(flac24Bytes.length); badResBit.copyFrom(flac24Bytes); badResBit[45] = badResBit[45] | u8(0x01);
	MemoryRange<u8> badSsCode = MemoryRange.allocate<u8>(flac24Bytes.length); badSsCode.copyFrom(flac24Bytes); badSsCode[45] = badSsCode[45] | u8(0x02);
	MemoryRange<u8> overlongUtf8 = MemoryRange.allocate<u8>(flac24Bytes.length + 1);
	overlongUtf8.copyRange(0, flac24Bytes, 0, 46);
	overlongUtf8[46] = u8(0xC0); overlongUtf8[47] = u8(0x80);
	overlongUtf8.copyRange(48, flac24Bytes, 47, flac24Bytes.length - 47);
	MemoryRange<u8> badCrc = MemoryRange.allocate<u8>(flac24Bytes.length); badCrc.copyFrom(flac24Bytes);
	badCrc[badCrc.length - 1] = badCrc[badCrc.length - 1] ^ u8(0xFF);

	Console.print(rejPcmRange && expectFlacFail(dosBuf) && expectFlacFail(badSr)
		&& expectFlacFail(badSync) && expectFlacFail(badSrCode) && expectFlacFail(badResBit)
		&& expectFlacFail(badSsCode) && expectFlacFail(overlongUtf8) && expectFlacFail(badCrc));
}
""")
        self.assertEqual(lines, ["true"] * 6)

    def test_midi_mpe_and_transport(self):
        lines = _run_audio("""import Library.Audio.Midi;
import Library.Audio.MidiTables;
import Library.Audio.Transport;
import Library.Core.Bytes.Ascii;
import Library.Core.Bytes.Bytes;
import Library.Core.Error;
import Library.Core.Math;
import Library.Core.MemoryRange;
import Library.Core.Vector;

void main() {
	// 1. VLQ edge cases round-trip + overflow rejection.
	Vector<i64> vlqVals = [0, 1, 127, 128, 16383, 16384, 2097151, 2097152, 268435455];
	bool vlqOk = true;
	for v in vlqVals {
		ByteBuffer bb = ByteBuffer(8);
		MidiFile.encodeVlq(v, bb);
		MemoryRange<u8> raw = bb.toMemoryRange();
		var (decoded, nextOff) = MidiFile.decodeVlq(raw, 0);
		if (decoded != v || nextOff != raw.length) { vlqOk = false; }
	}
	MemoryRange<u8> badVlq = MemoryRange.allocate<u8>(5);
	badVlq[0] = 0x81; badVlq[1] = 0x81; badVlq[2] = 0x81; badVlq[3] = 0x81; badVlq[4] = 0x01;
	bool caughtVlq = false; try { MidiFile.decodeVlq(badVlq, 0); } catch (FormatError e) { caughtVlq = true; }
	Console.print(vlqOk && caughtVlq);

	// 2. SMF Type 1 round-trip (properties, non-mutation of caller's unsorted track - MAJOR 14).
	MidiFile mf = MidiFile(1, 480);
	MidiTrack tempoTrk = MidiTrack();
	tempoTrk.addEvent(MidiEvent.setTempoBpm(480, 60.0));
	tempoTrk.addEvent(MidiEvent.setTempoBpm(0, 120.0));
	mf.addTrack(tempoTrk);
	MidiTrack noteTrk = MidiTrack();
	noteTrk.addEvent(MidiEvent.noteOff(960, 2, 69, 64));
	noteTrk.addEvent(MidiEvent.controlChange(0, 2, u8(7), 110));
	noteTrk.addEvent(MidiEvent.noteOn(0, 2, 69, 100));
	noteTrk.addEvent(MidiEvent.pitchBend(240, 2, 4096));
	noteTrk.addEvent(MidiEvent.pitchBend(360, 2, -8192));
	mf.addTrack(noteTrk);

	MemoryRange<u8> encoded = mf.encode();
	bool callerUntouched = tempoTrk.events[0].tick == 480 && noteTrk.events[0].tick == 960;
	MidiFile rt = MidiFile.decode(encoded);
	MidiTrack rtNotes = rt.tracks[1];
	MidiEvent evCC = rtNotes.events[0]; MidiEvent evOn = rtNotes.events[1];
	MidiEvent evPb1 = rtNotes.events[2]; MidiEvent evPb2 = rtNotes.events[3]; MidiEvent evOff = rtNotes.events[4];
	Console.print(callerUntouched && rt.formatType == u16(1) && rt.division == u16(480) && rt.tracks.length == 2
		&& evCC.kind == MidiStatus.ControlChange && evCC.data1 == u8(7) && evCC.data2 == u8(110)
		&& evOn.kind == MidiStatus.NoteOn && evOn.channel == 2 && evOn.data1 == u8(69)
		&& evPb1.pitchBendValue == 4096 && evPb2.pitchBendValue == -8192 && evOff.tick == 960);

	// 3. BLOCKER 5 + MAJOR 14 + MAJOR 15 regressions (zero tempoMicros, NaN/Inf/huge secondsToTick, format-0 2 tracks, high-bit data byte, MidiTables NaN).
	MidiEvent zeroTempo = MidiEvent(0, MIDI_STATUS_META, u8(0), u8(0), u8(MidiMetaType.SetTempo), MemoryRange.allocate<u8>(3));
	MidiFile zeroMf = MidiFile(0, 480); MidiTrack zt = MidiTrack(); zt.addEvent(zeroTempo); zeroMf.addTrack(zt);
	bool blk5Ok = zeroTempo.tempoMicros == 500000 && MidiEvent.setTempoBpm(0, Math.nan()).tempoMicros == 500000
		&& zeroMf.secondsToTick(0.5) == 480 && rt.secondsToTick(Math.nan()) == 0
		&& rt.secondsToTick(Math.inf()) == 0 && rt.secondsToTick(1.0e20) == I64_MAX;
	Console.print(blk5Ok && Math.absFloat(rt.tickToSeconds(480) - 0.5) < 0.0001
		&& Math.absFloat(rt.tickToSeconds(960) - 1.5) < 0.0001 && rt.secondsToTick(1.5) == 960);

	// Running-status decode + format-0 multi-track rejection + high-bit data byte rejection.
	ByteBuffer rs = ByteBuffer(64);
	rs.writeU32BE(0x4D546864); rs.writeU32BE(6); rs.writeU16BE(0); rs.writeU16BE(1); rs.writeU16BE(480);
	rs.writeU32BE(0x4D54726B); rs.writeU32BE(11);
	rs.writeU8(0x00); rs.writeU8(0x90); rs.writeU8(60); rs.writeU8(100);
	rs.writeU8(16); rs.writeU8(64); rs.writeU8(80);
	rs.writeU8(0x00); rs.writeU8(0xFF); rs.writeU8(0x2F); rs.writeU8(0x00);
	MidiEvent rs1 = MidiFile.decode(rs.toMemoryRange()).tracks[0].events[1];

	ByteBuffer badFmt0 = ByteBuffer(32);
	badFmt0.writeU32BE(0x4D546864); badFmt0.writeU32BE(6); badFmt0.writeU16BE(0); badFmt0.writeU16BE(2); badFmt0.writeU16BE(480);
	bool rejFmt0 = false; try { MidiFile.decode(badFmt0.toMemoryRange()); } catch (FormatError e) { rejFmt0 = true; }

	ByteBuffer badData = ByteBuffer(64);
	badData.writeU32BE(0x4D546864); badData.writeU32BE(6); badData.writeU16BE(0); badData.writeU16BE(1); badData.writeU16BE(480);
	badData.writeU32BE(0x4D54726B); badData.writeU32BE(8);
	badData.writeU8(0x00); badData.writeU8(0x90); badData.writeU8(0x90); badData.writeU8(100);
	badData.writeU8(0x00); badData.writeU8(0xFF); badData.writeU8(0x2F); badData.writeU8(0x00);
	bool rejData = false; try { MidiFile.decode(badData.toMemoryRange()); } catch (FormatError e) { rejData = true; }
	Console.print(rs1.tick == 16 && rs1.kind == MidiStatus.NoteOn && rs1.data1 == u8(64) && rs1.data2 == u8(80) && rejFmt0 && rejData);

	Console.print(midiNoteToHz(69) == 440.0 && Math.absFloat(midiNoteToHz(81) - 880.0) < 1.0e-9
		&& midiNoteName(69) == "A4" && midiNoteName(60) == "C4" && Math.absFloat(midiHzToNote(440.0) - 69.0) < 1.0e-9
		&& midiHzToNote(Math.nan()) == 0.0 && midiHzToNote(Math.inf()) == 0.0
		&& midiNoteToHz(69, Math.nan()) == 440.0 && midiNoteToHz(69, Math.inf()) == 440.0
		&& midiCCName(u8(64)) == "Damper Pedal (Sustain)" && midiCCName(u8(74)) == "Brightness / MPE Slide");

	// 4. MPE zone voice allocation, stealing, optional returns (i32?), and NaN setter guards (MAJOR 14).
	MpeZone zone = MpeZone(true, 2, 48);
	i32 chA = zone.allocateChannel(69); i32 chB = zone.allocateChannel(72);
	zone.setChannelPitchBend(chA, 12.0);
	zone.setChannelPitchBend(chA, f32(Math.nan()));
	zone.setChannelTimbre(chA, f32(Math.inf()));
	zone.setChannelPressure(chA, f32(Math.nan()));
	f64 bentHz = zone.channelFrequencyHz(chA);
	i32 chC = zone.allocateChannel(76);
	i32? found76 = zone.channelForNote(76);
	i32? rel72 = zone.releaseNote(72);
	Console.print(chA == 1 && chB == 2 && Math.absFloat(bentHz - 880.0) < 1.0e-5
		&& chC == 1 && found76 != null && found76 == 1 && rel72 != null && rel72 == 2 && zone.channelForNote(72) == null);

	// 5. AudioTransport beat/bar/tick, loop wrapping, computed properties, and MAJOR 12 bounds/overflow regression.
	bool trRejSr = false; try { AudioTransport(1.0e9, 120.0); } catch (InvalidArgumentError e) { trRejSr = true; }
	bool trRejBpm = false; try { AudioTransport(48000.0, 0.5); } catch (InvalidArgumentError e) { trRejBpm = true; }
	AudioTransport tr = AudioTransport(48000.0, 120.0, 4, 4, 480);
	tr.setSampleRate(1.0e9);
	var (bar1, beat1, tick1) = tr.sampleToBarBeatTick(0);
	var (bar2, beat2, tick2) = tr.sampleToBarBeatTick(108000);
	var (sPos, sWraps) = tr.advance(512);
	Console.print(trRejSr && trRejBpm && tr.sampleRate == 48000.0 && tr.samplesPerBeat == 24000.0 && tr.samplesPerBar == 96000.0
		&& tr.beatToSample(2.0) == 48000 && tr.beatToSample(1.0e30) == I64_MAX && tr.secondsToSample(1.0e30) == I64_MAX
		&& bar1 == 1 && beat1 == 1 && tick1 == 0 && bar2 == 2 && beat2 == 1 && tick2 == 240 && sPos == 0 && sWraps == 0);

	tr.setLoop(24000, 72000, true); tr.seekSample(60000); tr.play();
	var (p1, w1) = tr.advance(20000);
	var (p2, w2) = tr.advance(96000);
	var (pMax, wMax) = tr.advance(I64_MAX);
	tr.setLoop(0, 0, false); tr.seekSample(100);
	var (pSat, wSat) = tr.advance(I64_MAX);
	tr.record();
	Console.print(p1 == 32000 && w1 == 1 && p2 == 32000 && w2 == 2 && pMax >= 24000 && pMax < 72000 && wMax > 0
		&& pSat == I64_MAX && wSat == 0 && tr.state == TransportState.Recording);
}
""")
        self.assertEqual(lines, ["true"] * 8)

    def test_realtime_dsp_effect_enforcement(self):
        lines = _run_audio("""import Library.Audio.DSP.Biquad;
import Library.Audio.DSP.Effects;
import Library.Audio.DSP.SignalGraph;
import Library.Audio.DSP.Smoothing;
import Library.Audio.Midi;
import Library.Audio.MidiTables;
import Library.Audio.Realtime.BankSwitch;
import Library.Audio.Realtime.BlockPool;
import Library.Audio.Realtime.MpscRing;
import Library.Audio.Realtime.SpscRing;
import Library.Audio.Transport;
import Library.Core.MemoryRange;

@dsp (f32x4, bool) hotDspCallback(BiquadFilter f, SmoothParam s, EffectChain chain, SignalGraph g, SpscRing<i64> spsc, MpscRing<i64> mpsc, AudioBlockPool pool, BankSwitch<i64> sw, AudioTransport tr, MpeZone mpe, MidiEvent pbEv, MidiEvent tempoEv, MemoryRange<f32> l, MemoryRange<f32> r) {
	f32x4 v = f.processSimd4(f32x4(s.nextSample()));
	chain.processStereo(l, r, 4);
	chain.reset();
	g.processBlock(l, r, 4);
	g.rewindBufferInputs();
	g.reset();
	bool ok = spsc.tryPush(1) && mpsc.tryPush(2);
	i64? blk = pool.tryAcquire();
	if (blk != null) { pool.zeroBlock(blk); pool.tryRelease(blk); }
	i64? b = sw.enter();
	if (b != null) { sw.leave(b); }
	var (pos, _) = tr.advance(4);
	i32 ch = mpe.allocateChannel(69);
	f64 hz = mpe.channelFrequencyHz(ch);
	mpe.releaseNote(69);
	bool midiOk = pbEv.kind == MidiStatus.PitchBend && pbEv.channel == 2 && pbEv.pitchBendValue == 1024 && tempoEv.isTempoEvent && tempoEv.tempoMicros == 500000;
	return (v, ok && blk != null && b != null && pos == 4 && hz == 440.0 && midiOk);
}

void main() {
	BiquadFilter f = BiquadFilter(); SmoothParam s = SmoothParam(0.5, 5.0, 48000.0);
	EffectChain chain = EffectChain(); SignalGraph g = SignalGraph(48000.0); g.prepare(4);
	AudioTransport tr = AudioTransport(48000.0, 120.0); tr.play();
	MemoryRange<f32> l = MemoryRange.allocate<f32>(4); MemoryRange<f32> r = MemoryRange.allocate<f32>(4);
	var (out, ok) = hotDspCallback(f, s, chain, g, SpscRing<i64>(8), MpscRing<i64>(8), AudioBlockPool(2, 2, 4), BankSwitch<i64>([1, 2], true), tr, MpeZone(), MidiEvent.pitchBend(0, 2, 1024), MidiEvent.setTempoBpm(0, 120.0), l, r);
	Console.print(out.x == 0.5 && ok);
}
""")
        self.assertEqual(lines, ["true"])

        with tempfile.TemporaryDirectory() as raw:
            td = Path(raw)
            pkg = td / "BadDsp"
            pkg.mkdir()
            (pkg / "package.btrd").write_text("package BadDsp;\ndependency Library.Core;\ndependency Library.Audio;\n")
            (pkg / "Main.btrc").write_text(
                "import Library.Audio.WavCodec;\nimport Library.Core.MemoryRange;\n"
                "@dsp void illegal(MemoryRange<u8> raw) { WavCodec.decode(raw); }\nvoid main() {}\n"
            )
            res = build(pkg, td / "store", jobs=2)
            self.assertTrue(any("E0136" in d for d in res.diagnostics), res.diagnostics)


if __name__ == "__main__":
    unittest.main()
