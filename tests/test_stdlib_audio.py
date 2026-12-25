"""End-to-end build, execution, concurrency, DSP parity, and adversarial regression tests for `Library.Audio`.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_stdlib_audio.py
"""

from __future__ import annotations

import subprocess, sys, tempfile, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))
from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402


def _run_audio(code: str) -> list[str]:
    with tempfile.TemporaryDirectory() as raw:
        td = Path(raw)
        pkg = td / "AudioTest"
        pkg.mkdir()
        (pkg / "btrc.toml").write_text(manifest("AudioTest", "Library.Core", "Library.Audio"))
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, td / "store", jobs=2)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = subprocess.run([res.executable], check=True, capture_output=True, text=True, timeout=60)
        return proc.stdout.splitlines()


class TestLibraryAudio(unittest.TestCase):
    def test_formats_and_audio_math_parity(self):
        lines = _run_audio("""import Library.Audio.DSP.AudioMath;
import Library.Audio.SampleFormat;
import Library.Core.Math;

void main() {
	// 1. SampleFormat.
	Console.print(SampleFormat.of(5) == SampleFormat.U8 && SampleFormat.of(6) == null);
	Console.print(sampleFormatBytes(SampleFormat.F32) == 4 && sampleFormatIsFloat(SampleFormat.F32) && sampleFormatBitDepth(SampleFormat.F32) == 32);
	Console.print(sampleFormatBytes(SampleFormat.I24) == 3 && !sampleFormatIsFloat(SampleFormat.I24) && sampleFormatIsSigned(SampleFormat.I24));
	Console.print(sampleFormatBytes(SampleFormat.U8) == 1 && !sampleFormatIsSigned(SampleFormat.U8));

	// 2. Centralized AudioMath: -180 dB floor, constant-power pan law, sanitizeSample, softClip/hardClip.
	var (cL, cR) = equalPowerStereoGains(0.0);
	var (lL, lR) = equalPowerStereoGains(-1.0);
	var (rL, rR) = equalPowerStereoGains(1.0);
	f64 centerPower = f64(cL) * f64(cL) + f64(cR) * f64(cR);
	bool mathOk = dbToLinear(0.0) == 1.0 && dbToLinear(-180.0) == 0.0 && dbToLinear(f32(Math.nan())) == 0.0
		&& Math.absFloat(f64(dbToLinear(-6.0206) - 0.5)) < 0.001
		&& linearToDb(0.0) == AUDIO_MIN_DB && linearToDb(f32(Math.nan())) == AUDIO_MIN_DB
		&& Math.absFloat(f64(linearToDb(1.0))) < 0.001
		&& Math.absFloat(centerPower - 1.0) < 1.0e-5 && Math.absFloat(f64(cL - cR)) < 1.0e-5
		&& lL == 1.0 && lR == 0.0 && rL == 0.0 && rR == 1.0
		&& sanitizeSample(f32(Math.nan())) == 0.0 && sanitizeSample(f32(Math.inf())) == 0.0 && sanitizeSample(1.0e-30) == 0.0
		&& softClip(100.0) == 1.0 && softClip(-100.0) == -1.0 && softClip(f32(Math.nan())) == 0.0
		&& hardClip(5.0) == 1.0 && hardClip(-5.0) == -1.0 && hardClip(f32(Math.inf())) == 0.0;
	Console.print(mathOk);
}
""")
        self.assertEqual(lines, ["true"] * 5)

    def test_a_switch_that_forgets_a_sample_format_names_it(self):
        with self.assertRaisesRegex(AssertionError, "I24"):
            _run_audio("""import Library.Audio.SampleFormat;

f64 loudest(SampleFormat fmt) {
	switch (fmt) {
		case SampleFormat.F32: return 1.0;
		case SampleFormat.F64: return 1.0;
		case SampleFormat.I16: return 32767.0;
		case SampleFormat.I32: return 2147483647.0;
		case SampleFormat.U8: return 127.0;
	}
}

void main() { Console.print(loudest(SampleFormat.I24)); }
""")

    def test_realtime_core_pools_and_audio_blockpool(self):
        lines = _run_audio("""import Library.Audio.Realtime.AudioBlockPool;
import Library.Audio.Realtime.PlanSwitch;
import Library.Core.Concurrency.Atomic;
import Library.Core.MemoryRange;
import Library.Core.Concurrency.MPSCRing;
import Library.Core.Concurrency.SPSCRing;
import Library.Core.Vector;

class ParamSnap {
	public i64 rev;
	public i64 mirror;
	public ParamSnap(i64 rev, i64 mirror) { self.rev = rev; self.mirror = mirror; }
}

void pushRange(MPSCRing<i64> q, i64 start, i64 count) {
	for (i64 i = 0; i < count; i += 1) { while (!q.tryPush(start + i)) {} }
}

void main() {
	// 1. Library.Core.Concurrency.SPSCRing multi-threaded FIFO stress test.
	SPSCRing<i64> spsc = SPSCRing<i64>(64);
	SPSCWriter<i64> spscIn = spsc.takeWriter();
	SPSCReader<i64> spscOut = spsc.takeReader();
	Console.print(spsc.capacity == 64 && spscOut.isEmpty && spscOut.availableRead == 0 && spscIn.availableWrite == 64 && !spscIn.isFull);
	i64 spscCount = 8000;
	var prod = spawn(() => { for (i64 i = 1; i <= spscCount; i += 1) { while (!spscIn.tryPush(i)) {} } });
	var cons = spawn(() => {
		i64 expected = 1; i64 sum = 0; bool ordered = true;
		while (expected <= spscCount) {
			i64? got = spscOut.tryPop();
			if (got != null) {
				if (got != expected) { ordered = false; }
				sum += got; expected += 1;
			}
		}
		return ordered && sum == (spscCount * (spscCount + 1)) / 2;
	});
	prod.join();
	Console.print(cons.join() && spscOut.isEmpty);

	// 2. Library.Core.Concurrency.MPSCRing 4-producer stress test.
	MPSCRing<i64> mpsc = MPSCRing<i64>(128);
	MPSCReader<i64> mpscOut = mpsc.takeReader();
	i64 perProd = 1500;
	var p1 = spawn(() => { pushRange(mpsc, 1, perProd); });
	var p2 = spawn(() => { pushRange(mpsc, perProd + 1, perProd); });
	var p3 = spawn(() => { pushRange(mpsc, 2 * perProd + 1, perProd); });
	var p4 = spawn(() => { pushRange(mpsc, 3 * perProd + 1, perProd); });
	i64 totalItems = 4 * perProd; i64 received = 0; i64 mpscSum = 0;
	while (received < totalItems) {
		i64? v = mpscOut.tryPop();
		if (v != null) { mpscSum += v; received += 1; }
	}
	p1.join(); p2.join(); p3.join(); p4.join();
	Console.print(received == totalItems && mpscSum == (totalItems * (totalItems + 1)) / 2 && mpscOut.isEmpty && mpscOut.availableRead == 0);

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

	// 4. Library.Audio.Realtime.PlanSwitch: whole snapshots, none older than the last one, and in the end the newest.
	PlanSwitch<ParamSnap> swStress = PlanSwitch<ParamSnap>();
	PlanReader<ParamSnap> snaps = swStress.takeReader();
	swStress.publish(ParamSnap(0, 0));
	Atomic<bool> done = Atomic<bool>(false);
	var reader = spawn(() => {
		bool consistent = true; i64 lastRev = -1; bool isLast = false;
		while (!isLast) {
			isLast = done.get(MemoryOrder.Acquire);
			ParamSnap? snap = snaps.take();
			if (snap == null) {
				consistent = false;
			} else {
				if (snap.mirror != snap.rev * 3 || snap.rev < lastRev) { consistent = false; }
				lastRev = snap.rev;
				snap.mirror = -1; // the reader has it alone, so it may change it
				snap.mirror = snap.rev * 3;
				snaps.put(snap);
			}
		}
		return consistent && lastRev == 4000;
	});
	for (i64 r = 1; r <= 4000; r += 1) { swStress.publish(ParamSnap(r, r * 3)); }
	done.set(true, MemoryOrder.Release);
	Console.print(reader.join());
}
""")
        self.assertEqual(lines, ["true"] * 6)

    def test_biquad_smoothing_and_automation_parity(self):
        lines = _run_audio("""import Library.Audio.DSP.BiquadFilter;
import Library.Audio.DSP.SmoothParam;
import Library.Core.Math.Curve;
import Library.Core.Error;
import Library.Core.Math;
import Library.Core.MemoryRange;

void main() {
	// 1. Biquad LowPass, HighPass, Peak, Notch response across 8 kHz, 48 kHz, and 768 kHz + 4-lane f32x4 SIMD exact parity.
	BiquadFilter lpf = BiquadFilter();
	lpf.configure(BiquadType.LowPass, 1000.0, 0.70710678, 0.0, 48000.0);
	Console.print(lpf.magnitudeAt(1.0, 48000.0) > 0.999 && lpf.magnitudeAt(23500.0, 48000.0) < 0.01);
	f32 lpDC = 0.0;
	for (i64 i = 0; i < 400; i += 1) { lpDC = lpf.processSample(1.0); }
	lpf.reset();
	f32 lpNyq = 0.0;
	for (i64 i = 0; i < 400; i += 1) { lpNyq = lpf.processSample((i & 1) == 0 ? 1.0 : -1.0); }
	Console.print(Math.absFloat(f64(lpDC) - 1.0) < 0.002 && Math.absFloat(f64(lpNyq)) < 0.002);

	BiquadFilter hiRateLpf = BiquadFilter();
	hiRateLpf.configure(BiquadType.LowPass, 20000.0, 0.70710678, 0.0, 768000.0);
	BiquadFilter loRateLpf = BiquadFilter();
	loRateLpf.configure(BiquadType.LowPass, 500.0, 0.70710678, 0.0, 8000.0);
	Console.print(hiRateLpf.magnitudeAt(100.0, 768000.0) > 0.999 && hiRateLpf.magnitudeAt(350000.0, 768000.0) < 0.01
		&& loRateLpf.magnitudeAt(20.0, 8000.0) > 0.99 && loRateLpf.magnitudeAt(3800.0, 8000.0) < 0.01);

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

	// 2. Biquad NaN/Inf resilience.
	BiquadFilter safeBq = BiquadFilter();
	safeBq.configure(BiquadType.LowShelf, 200.0, 0.707, 20000.0, 48000.0);
	f64 magExtreme = safeBq.magnitudeAt(100.0, 48000.0);
	safeBq.configure(BiquadType.LowPass, Math.nan(), Math.inf(), 0.0, 48000.0);
	f32 unityPass = safeBq.processSample(0.5);
	safeBq.configure(BiquadType.LowPass, 1000.0, 0.707, 0.0, 48000.0);
	safeBq.processSample(f32(Math.nan()));
	safeBq.processSample(f32(Math.inf()));
	f32 recovered = safeBq.processSample(0.5);
	f32x4 vPoison = safeBq.processSIMD4(f32x4(f32(Math.nan()), f32(Math.inf()), f32(-Math.inf()), 0.5));
	f32x4 vRec = safeBq.processSIMD4(f32x4(0.25));
	Console.print(Math.isFinite(magExtreme) && unityPass == 0.5 && Math.isFinite(f64(recovered))
		&& Math.isFinite(f64(vPoison.x)) && Math.isFinite(f64(vRec.x)) && Math.isFinite(f64(vRec.y))
		&& safeBq.magnitudeAt(Math.nan(), 48000.0) == 0.0);

	// 3. SmoothParam convergence + dynamic sampleRate validation.
	bool badSrRejected = false;
	try { SmoothParam(0.0, 2.0, 0.0); } catch (InvalidArgumentError e) { badSrRejected = true; }
	SmoothParam expS = SmoothParam(0.0, 2.0, 96000.0, SmoothingMode.Exponential);
	expS.targetValue = 1.0;
	f32 prev = -1.0; bool mono = true;
	for (i64 i = 0; i < 2000; i += 1) { f32 cur = expS.nextSample(); if (cur < prev) { mono = false; } prev = cur; }
	SmoothParam linS = SmoothParam(0.0, 1.0, 48000.0, SmoothingMode.Linear);
	linS.targetValue = 1.0;
	MemoryRange<f32> ramp = MemoryRange.allocate<f32>(64);
	linS.processBlock(ramp, 64);
	SmoothParam guardS = SmoothParam(f32(Math.nan()), 1.0e12, 48000.0, SmoothingMode.Linear);
	guardS.targetValue = f32(Math.inf()); guardS.targetValue = 0.5;
	f32 gStep = guardS.nextSample();
	// f64 accumulator prevents f32 ULP stall at 768 kHz with large targets; setTimeMs updates Linear ramp & snaps on 0.
	SmoothParam hiFreqS = SmoothParam(19900.0, 20.0, 768000.0, SmoothingMode.Exponential);
	hiFreqS.targetValue = 20000.0;
	f32 hiStart = hiFreqS.nextSample();
	for (i64 i = 0; i < 16000; i += 1) { hiFreqS.nextSample(); }
	f32 hiMid = hiFreqS.currentValue;
	SmoothParam midLin = SmoothParam(0.0, 100.0, 48000.0, SmoothingMode.Linear);
	midLin.targetValue = 1.0;
	midLin.nextSample();
	midLin.setTimeMs(1.0, 48000.0); // shorten to 48 steps mid-ramp
	for (i64 i = 0; i < 48; i += 1) { midLin.nextSample(); }
	bool midLinDone = midLin.currentValue == 1.0 && !midLin.isSmoothing;
	midLin.setTimeMs(50.0, 48000.0);
	midLin.targetValue = 0.0;
	midLin.nextSample();
	midLin.setTimeMs(0.0, 48000.0); // snap immediately
	bool midLinSnap = midLin.currentValue == 0.0 && !midLin.isSmoothing;
	Console.print(badSrRejected && mono && prev > 0.9999 && ramp[0] > 0.0 && ramp[47] == 1.0 && !linS.isSmoothing
		&& Math.isFinite(f64(gStep)) && hiStart >= 19900.0 && hiMid > 19960.0 && midLinDone && midLinSnap);

	// 4. An automation lane as a Curve over sample numbers: 1x512 vs 8x64 parity, its points, NaN/Inf rejection.
	bool rejNan = false; try { Curve.flat(0.0).with(CurvePoint(0.0, Math.nan())); } catch (InvalidArgumentError e) { rejNan = true; }
	bool rejInf = false; try { Curve.flat(0.0).with(CurvePoint(1.0, Math.inf())); } catch (InvalidArgumentError e) { rejInf = true; }
	Curve lane = Curve.flat(0.1).with(CurvePoint(448.0, 0.5)).with(CurvePoint(128.0, 0.9, CurveShape.Exponential))
		.with(CurvePoint(384.0, 0.8, CurveShape.Step)).with(CurvePoint(256.0, 0.2, CurveShape.Eased));
	CurvePoint pt0 = lane.points[0];
	MemoryRange<f32> oneShot = MemoryRange.allocate<f32>(512);
	lane.fill<f32>(0.0, 1.0, oneShot);
	MemoryRange<f32> chunked = MemoryRange.allocate<f32>(512);
	MemoryRange<f32> tmp = MemoryRange.allocate<f32>(64);
	for (i64 blk = 0; blk < 8; blk += 1) { lane.fill<f32>(f64(blk * 64), 1.0, tmp); chunked.copyRange(blk * 64, tmp, 0, 64); }
	MemoryRange<f32> satOut = MemoryRange.allocate<f32>(4);
	lane.fill<f32>(f64(I64_MAX - 1), 1.0, satOut);
	bool autoExact = satOut[0] == 0.5 && satOut[3] == 0.5 && lane.length == 5 && pt0.x == 0.0 && pt0.y == 0.1;
	for (i64 i = 0; i < 512; i += 1) { if (Math.f32ToBits(oneShot[i]) != Math.f32ToBits(chunked[i])) { autoExact = false; } }
	Console.print(rejNan && rejInf && autoExact && oneShot[400] == 0.8 && Math.absFloat(f64(oneShot[64]) - 0.5) < 0.001);
}
""")
        self.assertEqual(lines, ["true"] * 8)

    def test_composable_processors_effect_chain_and_signal_graph(self):
        lines = _run_audio("""import Library.Audio.DSP.AudioMath;
import Library.Audio.DSP.BiquadFilter;
import Library.Audio.DSP.AudioParameters;
import Library.Audio.DSP.AudioProcessor;
import Library.Audio.DSP.EffectChain;
import Library.Core.Collections.Handle;
import Library.Audio.DSP.Effects;
import Library.Core.Math.ParameterRange;
import Library.Audio.DSP.ReverbDelay;
import Library.Audio.DSP.SignalGraph;
import Library.Core.Error;
import Library.Core.Math;
import Library.Core.MemoryRange;
import Library.Core.Vector;

// Custom user-defined IAudioProcessor proving SignalGraph & EffectChain are open to external DSP nodes.
class CustomDCOffsetProcessor extends AudioProcessorBase {
	public CustomDCOffsetProcessor(f32 offset = 0.0) {
		super([AudioParameter("dc_offset", "", ParameterRange(-1.0, 1.0, 0.0))]);
		self.parameters[0] = offset;
	}

	@exclusive public override IAudioProcessorState newState(f64 sampleRate, i64 maxBlockSize) {
		return CustomDCOffsetState(self.parameters);
	}
}

class CustomDCOffsetState implements IAudioProcessorState {
	private const AudioParameters parameters;

	CustomDCOffsetState(AudioParameters parameters) { self.parameters = parameters; }

	@dsp public void reset() {}

	@dsp public void processBlock(MemoryRange<f32> left, MemoryRange<f32> right, i64 frames) {
		f32 off = self.parameters[0];
		i64 n = frames < left.length ? frames : left.length;
		if (n > right.length) { n = right.length; }
		for (i64 i = 0; i < n; i += 1) {
			if (i < left.length && i < right.length) {
				left[i] = sanitizeSample(left[i] + off);
				right[i] = sanitizeSample(right[i] + off);
			}
		}
	}
}

void fillTestSignal(MemoryRange<f32> l, MemoryRange<f32> r, f64 sr) {
	for (i64 i = 0; i < l.length; i += 1) {
		f64 t = f64(i) / sr;
		l[i] = f32(0.5 * Math.sin(Math.tau() * 330.0 * t) + 0.25 * Math.sin(Math.tau() * 1760.0 * t));
		r[i] = f32(0.45 * Math.cos(Math.tau() * 440.0 * t) + 0.2 * Math.sin(Math.tau() * 2200.0 * t));
	}
}

void main() {
	// 1. Multi-stage EffectChain over HandleTable (add, lookup, bypass, remove, stale handle rejection) + 1x512 vs 8x64 parity.
	EffectChain chain = EffectChain();
	GainProcessor gain = GainProcessor(3.0);
	StereoPannerProcessor panner = StereoPannerProcessor(0.25, 1.2);
	BiquadProcessor eq = BiquadProcessor(BiquadType.LowPass, 1000.0, 1.2, 4.0);
	eq.kind = BiquadType.Peak;
	DynamicsProcessor comp = DynamicsProcessor(-12.0, 4.0, 5.0, 80.0, 4.0, 0.0);
	DelayProcessor delay = DelayProcessor(500.0);
	delay.parameters[DELAY_PARAM_TIME_L_MS] = 2.0; delay.parameters[DELAY_PARAM_TIME_R_MS] = 3.0; delay.parameters[DELAY_PARAM_FEEDBACK] = 0.35; delay.parameters[DELAY_PARAM_MIX] = 0.4;
	WaveshaperProcessor shaper = WaveshaperProcessor(WaveshaperCurve.HardClip, 3.0);
	shaper.curve = WaveshaperCurve.SoftTanh;
	shaper.parameters[WAVESHAPER_PARAM_OVERSAMPLE_2X] = 1.0; // 2x oversample
	ReverbProcessor verb = ReverbProcessor(1.0);
	verb.parameters[REVERB_PARAM_PRE_DELAY_MS] = 1.0; verb.parameters[REVERB_PARAM_MIX] = 0.35;
	LevelMeterProcessor meter = LevelMeterProcessor(200.0, 20.0, 500.0);

	Handle<IAudioProcessor> hGain = chain.add(gain);
	Handle<IAudioProcessor> hPan = chain.add(panner);
	Handle<IAudioProcessor> hEq = chain.add(eq);
	Handle<IAudioProcessor> hComp = chain.add(comp);
	Handle<IAudioProcessor> hDelay = chain.add(delay);
	Handle<IAudioProcessor> hShape = chain.add(shaper);
	Handle<IAudioProcessor> hVerb = chain.add(verb);
	Handle<IAudioProcessor> hMeter = chain.add(meter);
	chain.prepare(48000.0, 512);
	EffectChainPlayer stages = chain.takePlayer();

	MemoryRange<f32> aL = MemoryRange.allocate<f32>(512); MemoryRange<f32> aR = MemoryRange.allocate<f32>(512);
	fillTestSignal(aL, aR, 48000.0);
	stages.processBlock(aL, aR, 512);
	f32 measuredPeak = meter.peakLeft;
	f32 measuredRMS = meter.rmsLeft;
	f32 measuredHold = meter.peakHoldLeft;
	chain.reset();
	MemoryRange<f32> bL = MemoryRange.allocate<f32>(512); MemoryRange<f32> bR = MemoryRange.allocate<f32>(512);
	fillTestSignal(bL, bR, 48000.0);
	for (i64 blk = 0; blk < 8; blk += 1) { stages.processBlock(bL.subrange(blk * 64, 64), bR.subrange(blk * 64, 64), 64); }
	bool parityOk = eq.kind == BiquadType.Peak && shaper.curve == WaveshaperCurve.SoftTanh
		&& chain.length == 8 && chain[hGain] != null && chain.contains(hMeter)
		&& measuredPeak > 0.05 && measuredRMS > 0.01 && measuredHold >= measuredPeak;
	for (i64 i = 0; i < 512; i += 1) {
		if (Math.f32ToBits(aL[i]) != Math.f32ToBits(bL[i]) || Math.f32ToBits(aR[i]) != Math.f32ToBits(bR[i]) || !Math.isFinite(f64(aL[i]))) {
			parityOk = false;
		}
	}
	bool removeOk = chain.setBypassed(hEq, true) && chain.isBypassed(hEq)
		&& chain.remove(hPan) && !chain.contains(hPan) && chain[hPan] == null && chain.length == 7;
	Console.print(parityOk && removeOk);

	// 2. Standardized InvalidArgumentError contracts on DelayLine, CombFilter, AllPassDiffuser, ReverbTank, ParameterRange.
	bool contractsOk = true;
	try { DelayLine(0); contractsOk = false; } catch (InvalidArgumentError e) {}
	try { CombFilter(-4); contractsOk = false; } catch (InvalidArgumentError e) {}
	try { AllPassDiffuser(0); contractsOk = false; } catch (InvalidArgumentError e) {}
	try { ReverbTank(0.0); contractsOk = false; } catch (InvalidArgumentError e) {}
	try { ReverbTank(Math.nan()); contractsOk = false; } catch (InvalidArgumentError e) {}
	try { ReverbTank(48000.0, -1.0); contractsOk = false; } catch (InvalidArgumentError e) {}
	try { AudioParameter("bad", "dB", ParameterRange(10.0, 5.0, 7.0)); contractsOk = false; } catch (InvalidArgumentError e) {}
	// High sample rate (768 kHz) ReverbTank & DelayProcessor work cleanly without hardcoded 48kHz assumptions.
	ReverbTank hiTank = ReverbTank(768000.0, 0.5);
	var (rvL, rvR) = hiTank.processSample(f32(Math.nan()), f32(Math.inf()), 0.5, 0.2, 10.0, 1.0);
	Console.print(contractsOk && Math.isFinite(f64(rvL)) && Math.isFinite(f64(rvR)));

	// 3. Domain physics: DynamicsProcessor brickwall limiting (including 1e38 input) & exact DelayProcessor tap at 96 kHz.
	DynamicsProcessor lim = DynamicsProcessor(-6.0206, 1000.0, 0.0, 50.0, 0.0, 0.0);
	IAudioProcessorState limiting = lim.newState(96000.0, 64);
	MemoryRange<f32> hotL = MemoryRange.allocate<f32>(64); MemoryRange<f32> hotR = MemoryRange.allocate<f32>(64);
	hotL.fill(2.0); hotR.fill(2.0);
	limiting.processBlock(hotL, hotR, 64);
	MemoryRange<f32> hugeL = MemoryRange.allocate<f32>(4); MemoryRange<f32> hugeR = MemoryRange.allocate<f32>(4);
	hugeL.fill(1.0e38); hugeR.fill(-1.0e38);
	limiting.processBlock(hugeL, hugeR, 4);
	DelayProcessor dly96 = DelayProcessor(100.0);
	IAudioProcessorState delaying = dly96.newState(96000.0, 128);
	dly96.parameters[DELAY_PARAM_TIME_L_MS] = 1.0; dly96.parameters[DELAY_PARAM_TIME_R_MS] = 1.0; dly96.parameters[DELAY_PARAM_FEEDBACK] = 0.0; dly96.parameters[DELAY_PARAM_MIX] = 1.0; // 1.0 ms at 96 kHz = 96 samples!
	MemoryRange<f32> impL = MemoryRange.allocate<f32>(128); MemoryRange<f32> impR = MemoryRange.allocate<f32>(128);
	impL[0] = 1.0; impR[0] = 1.0;
	delaying.processBlock(impL, impR, 128);
	Console.print(hotL[32] <= 0.52 && hotL[32] > 0.48 && lim.gainReductionDb > 11.0
		&& Math.isFinite(f64(hugeL[0])) && Math.absFloat(f64(hugeL[0])) <= 0.6
		&& impL[0] == 0.0 && Math.absFloat(f64(impL[96]) - 1.0) < 0.001);

	// 4. SignalGraph on HandleTable + pluggable IAudioProcessor (including custom user processor & node removal!).
	SignalGraph g = SignalGraph(48000.0);
	g.prepare(64);
	Handle<SignalNode> nOsc1 = g.addSineOsc(220.0, 0.4);
	Handle<SignalNode> nOsc2 = g.addSineOsc(330.0, 0.3);
	Handle<SignalNode> nTemp = g.addSineOsc(880.0, 0.2);
	Handle<SignalNode> nMix = g.addMixer(0.8);
	WaveshaperProcessor gShape = WaveshaperProcessor(WaveshaperCurve.SoftTanh, 4.0);
	Handle<SignalNode> nFx = g.addProcessor(gShape);
	CustomDCOffsetProcessor customProc = CustomDCOffsetProcessor(0.05);
	Handle<SignalNode> nCustom = g.addProcessor(customProc);
	Handle<SignalNode> nOut = g.addOutput();
	g.connect(nOsc1, nMix); g.connect(nOsc2, nMix); g.connect(nTemp, nMix);
	g.connect(nMix, nFx); g.connect(nFx, nCustom); g.connect(nCustom, nOut);
	bool removedTemp = g.removeNode(nTemp) && !g.hasNode(nTemp) && g.nodeCount == 6 && g.edgeCount == 5;
	bool staleConnRej = false;
	try { g.connect(nTemp, nMix); } catch (InvalidArgumentError e) { staleConnRej = true; }
	bool selfRej = false; try { g.connect(nFx, nFx); } catch (StateError e) { selfRej = true; }
	bool cycRej = false; try { g.connect(nOut, nMix); } catch (StateError e) { cycRej = true; }
	g.prepare(64);
	Console.print(removedTemp && staleConnRej && selfRej && cycRej);

	Vector<Handle<SignalNode>> topo = g.topologicalOrder();
	u64 d1 = g.digest(); u64 d2 = g.digest();
	gShape.parameters[WAVESHAPER_PARAM_DRIVE] = 6.0;
	u64 d3 = g.digest();
	Console.print(topo.length == 6 && topo.indexOf(nOsc1) < topo.indexOf(nMix) && topo.indexOf(nMix) < topo.indexOf(nFx)
		&& topo.indexOf(nFx) < topo.indexOf(nCustom) && topo.indexOf(nCustom) < topo.indexOf(nOut) && d1 == d2 && d1 != d3);

	var (off512L, off512R) = g.renderOffline(512, 512);
	var (off64L, off64R) = g.renderOffline(512, 64);
	g.prepare(32);
	SignalGraphPlayer nodes = g.takePlayer();
	nodes.reset();
	MemoryRange<f32> rtL = MemoryRange.allocate<f32>(512); MemoryRange<f32> rtR = MemoryRange.allocate<f32>(512);
	for (i64 blk = 0; blk < 16; blk += 1) { nodes.processBlock(rtL.subrange(blk * 32, 32), rtR.subrange(blk * 32, 32), 32); }
	bool gExact = true; bool gAudible = false;
	for (i64 i = 0; i < 512; i += 1) {
		if (Math.f32ToBits(off512L[i]) != Math.f32ToBits(off64L[i]) || Math.f32ToBits(off512R[i]) != Math.f32ToBits(off64R[i])
			|| Math.f32ToBits(off512L[i]) != Math.f32ToBits(rtL[i]) || Math.f32ToBits(off512R[i]) != Math.f32ToBits(rtR[i])) { gExact = false; }
		if (Math.absFloat(f64(off512L[i])) > 0.05) { gAudible = true; }
	}
	Console.print(gExact && gAudible);

	// 5. rewindBufferInputs preserves stateful DSP tails while rewinding BufferInput cursors;
	// edits that weren't published change nothing that plays; NaN inputs are sanitized.
	SignalGraph gRew = SignalGraph(48000.0);
	MemoryRange<f32> rwInL = MemoryRange.allocate<f32>(32); MemoryRange<f32> rwInR = MemoryRange.allocate<f32>(32);
	rwInL[0] = 0.75; rwInR[0] = 0.75;
	rwInL[1] = f32(Math.nan()); rwInR[1] = f32(Math.inf());
	Handle<SignalNode> rwBuf = gRew.addBufferInput(rwInL, rwInR);
	DelayProcessor rwDly = DelayProcessor(100.0);
	rwDly.parameters[DELAY_PARAM_TIME_L_MS] = 1.0; rwDly.parameters[DELAY_PARAM_TIME_R_MS] = 1.0; rwDly.parameters[DELAY_PARAM_FEEDBACK] = 0.0; rwDly.parameters[DELAY_PARAM_MIX] = 1.0;
	Handle<SignalNode> rwFx = gRew.addProcessor(rwDly);
	Handle<SignalNode> rwOut = gRew.addOutput();
	gRew.connect(rwBuf, rwFx); gRew.connect(rwFx, rwOut);
	gRew.prepare(32);
	SignalGraphPlayer rwPlayer = gRew.takePlayer();
	MemoryRange<f32> rwOutL = MemoryRange.allocate<f32>(32); MemoryRange<f32> rwOutR = MemoryRange.allocate<f32>(32);
	rwPlayer.processBlock(rwOutL, rwOutR, 32);
	bool rwBlk1Silent = rwOutL[0] == 0.0 && rwOutL[31] == 0.0;
	gRew.rewindBufferInputs();
	rwPlayer.processBlock(rwOutL, rwOutR, 32);
	bool rwTailKept = Math.absFloat(f64(rwOutL[16]) - 0.75) < 0.001 && Math.absFloat(f64(rwOutR[16]) - 0.75) < 0.001
		&& rwOutL[17] == 0.0 && rwOutR[17] == 0.0;
	// Remove node & reconnect without prepare -> even after digest(), the player goes on with the delay until prepare() runs.
	gRew.removeNode(rwFx);
	gRew.connect(rwBuf, rwOut);
	u64 dUnprepared = gRew.digest();
	gRew.rewindBufferInputs();
	rwOutL.fill(0.9); rwOutR.fill(0.9);
	rwPlayer.processBlock(rwOutL, rwOutR, 32);
	bool unpreparedUnheard = dUnprepared != u64(0) && rwOutL[0] == 0.0 && Math.absFloat(f64(rwOutL[16]) - 0.75) < 0.001
		&& rwOutR[0] == 0.0 && rwOutR[31] == 0.0;
	gRew.prepare(32);
	gRew.rewindBufferInputs();
	rwPlayer.processBlock(rwOutL, rwOutR, 32);
	bool preparedResumed = Math.absFloat(f64(rwOutL[0]) - 0.75) < 0.001 && Math.absFloat(f64(rwOutR[0]) - 0.75) < 0.001 && rwOutL[16] == 0.0;
	Console.print(rwBlk1Silent && rwTailKept && unpreparedUnheard && preparedResumed);
}
""")
        self.assertEqual(lines, ["true"] * 7)

    def test_audio_bus_mixer_hierarchy_ducking_spatial_and_processors(self):
        lines = _run_audio("""import Library.Audio.DSP.AudioMath;
import Library.Audio.DSP.AudioBusMixer;
import Library.Audio.DSP.AudioParameters;
import Library.Audio.DSP.AudioProcessor;
import Library.Audio.DSP.EffectChain;
import Library.Core.Collections.Handle;
import Library.Audio.DSP.Effects;
import Library.Core.Math.ParameterRange;
import Library.Core.Error;
import Library.Core.Math;
import Library.Core.MemoryRange;

class WeakProcProbe {
	@weak public GainProcessor? target = null;
	public WeakProcProbe(GainProcessor p) { self.target = p; }
}

/// How far a compressor on a bus turns a loud block down while the bus above it has a gain of `masterDb`.
f32 childReduction(f32 masterDb) {
	AudioBusMixer mix = AudioBusMixer(48000.0, 64);
	Handle<AudioBus> master = mix.createBus("Master", null, masterDb);
	Handle<AudioBus> child = mix.createBus("Child", master, 0.0);
	DynamicsProcessor compressor = DynamicsProcessor(-12.0, 4.0, 0.0, 50.0, 0.0, 0.0);
	mix.addBusProcessor(child, compressor);
	MemoryRange<f32> loud = MemoryRange.allocate<f32>(64);
	loud.fill(0.8);
	AudioBusMixerPlayer player = mix.takePlayer();
	player.mixVoiceStereo(child, loud, loud, 64, 1.0, 1.0);
	player.processBlock(MemoryRange.allocate<f32>(64), MemoryRange.allocate<f32>(64), 64);
	return compressor.gainReductionDb;
}

void main() {
	// Arbitrary user-defined bus hierarchy: Footsteps -> World -> Master, plus Music -> Master, Dialogue -> Master.
	AudioBusMixer mixer = AudioBusMixer(48000.0, 64);
	Handle<AudioBus> master = mixer.createBus("Master");
	Handle<AudioBus> music = mixer.createBus("Music", master, 0.0);
	Handle<AudioBus> world = mixer.createBus("World", master, 0.0);
	Handle<AudioBus> footsteps = mixer.createBus("Footsteps", world, -6.0206);
	Handle<AudioBus> dialogue = mixer.createBus("Dialogue", master, 0.0);
	u64 d0 = mixer.digest();
	AudioBusMixerPlayer mixerPlayer = mixer.takePlayer();

	bool cycleRej = false;
	try { mixer.setBusParent(master, footsteps); } catch (StateError e) { cycleRej = true; }
	bool treeOk = mixer.busCount == 5 && mixer.busParent(master) == null && mixer.busParent(footsteps) == world
		&& mixer.busName(dialogue) == "Dialogue" && Math.absFloat(f64(mixer.effectiveBusGain(footsteps) - 0.5)) < 1e-3
		&& cycleRej && d0 != u64(0);

	MemoryRange<f32> ones = MemoryRange.allocate<f32>(64);
	ones.fill(0.5);
	MemoryRange<f32> outL = MemoryRange.allocate<f32>(64);
	MemoryRange<f32> outR = MemoryRange.allocate<f32>(64);

	// 1. Hierarchical mix & mute/solo (soloing parent `world` keeps descendant `footsteps` audible while silencing `music`).
	mixerPlayer.mixVoiceStereo(footsteps, ones, ones, 64, 1.0, 1.0); // 0.5 * 0.5 (-6dB) = 0.25
	mixerPlayer.processBlock(outL, outR, 64);
	bool baseOk = Math.absFloat(f64(outL[0] - 0.25)) < 1e-3;

	mixer.setBusMuted(world, true);
	mixerPlayer.mixVoiceStereo(footsteps, ones, ones, 64, 1.0, 1.0);
	mixerPlayer.processBlock(outL, outR, 64);
	bool muteOk = outL[0] == f32(0.0);
	mixer.setBusMuted(world, false);

	mixer.setBusSolo(world, true);
	mixerPlayer.mixVoiceStereo(music, ones, ones, 64, 1.0, 1.0);
	mixerPlayer.mixVoiceStereo(footsteps, ones, ones, 64, 1.0, 1.0);
	mixerPlayer.processBlock(outL, outR, 64);
	bool soloOk = Math.absFloat(f64(outL[0] - 0.25)) < 1e-3;
	mixer.setBusSolo(world, false);

	// 2. Sidechain ducking: Dialogue ducks Music, then recovers; solo-silenced trigger releases duck.
	mixer.addDuckingRule(dialogue, music, -12.0, 0.05, 1.0, 20.0);
	for (i64 b = 0; b < 8; b += 1) {
		mixerPlayer.mixVoiceStereo(dialogue, ones, ones, 64, 1.0, 1.0);
		mixerPlayer.mixVoiceStereo(music, ones, ones, 64, 1.0, 1.0);
		mixerPlayer.processBlock(outL, outR, 64);
	}
	f32 duckedMult = mixer.busDuckMultiplier(music);
	for (i64 b = 0; b < 30; b += 1) {
		mixerPlayer.processBlock(outL, outR, 64);
	}
	f32 recoveredMult = mixer.busDuckMultiplier(music);
	bool duckOk = duckedMult < 0.4 && recoveredMult > 0.7;

	// 3. Post-insert muting silences wet DelayProcessor tails; parent fader never shifts child DynamicsProcessor drive.
	DelayProcessor delay = DelayProcessor(100.0);
	delay.parameters[DELAY_PARAM_TIME_L_MS] = 2.0; delay.parameters[DELAY_PARAM_TIME_R_MS] = 2.0; delay.parameters[DELAY_PARAM_FEEDBACK] = 0.5; delay.parameters[DELAY_PARAM_MIX] = 1.0; // 96 samples at 48 kHz
	mixer.addBusProcessor(world, delay);
	MemoryRange<f32> imp = MemoryRange.allocate<f32>(64);
	imp[0] = 1.0;
	mixerPlayer.mixVoiceStereo(world, imp, imp, 64, 1.0, 1.0);
	mixerPlayer.processBlock(outL, outR, 64);
	mixerPlayer.processBlock(outL, outR, 64);
	bool delayTailOk = Math.absFloat(f64(outL[32]) - 1.0) < 0.01 && mixer.digest() != d0;
	// Muting `world` while its delay feedback tail is ringing MUST immediately silence the tail!
	mixer.setBusMuted(world, true);
	mixerPlayer.processBlock(outL, outR, 64);
	mixerPlayer.processBlock(outL, outR, 64);
	bool muteCutsTail = outL[0] == 0.0 && outL[32] == 0.0 && outR[32] == 0.0;
	mixer.setBusMuted(world, false);

	// Parent fader isolation: another `master` fader must not alter child `DynamicsProcessor` gain reduction.
	f32 grAtUnity = childReduction(0.0);
	f32 grAtMinus18 = childReduction(-18.0);
	bool parentIsolationOk = grAtUnity > 5.0 && Math.absFloat(f64(grAtUnity - grAtMinus18)) < 1e-4;

	// Post-child-summed sidechain trigger: parent submix `sub` triggers ducking on `bed` from child `vox` voices!
	AudioBusMixer scMix = AudioBusMixer(768000.0, 32);
	Handle<AudioBus> scMaster = scMix.createBus("Master");
	Handle<AudioBus> scSub = scMix.createBus("Submix", scMaster, 0.0);
	Handle<AudioBus> scVox = scMix.createBus("Vox", scSub, 0.0);
	Handle<AudioBus> scBed = scMix.createBus("Bed", scMaster, 0.0);
	scMix.addDuckingRule(scSub, scBed, -12.0, 0.05, 0.5, 150.0);
	AudioBusMixerPlayer scMixPlayer = scMix.takePlayer();
	MemoryRange<f32> scSig = MemoryRange.allocate<f32>(32);
	scSig.fill(0.5);
	MemoryRange<f32> scOutL = MemoryRange.allocate<f32>(32);
	MemoryRange<f32> scOutR = MemoryRange.allocate<f32>(32);
	for (i64 b = 0; b < 30; b += 1) {
		scMixPlayer.mixVoiceStereo(scVox, scSig, scSig, 32, 1.0, 1.0);
		scMixPlayer.mixVoiceStereo(scBed, scSig, scSig, 32, 1.0, 1.0);
		scMixPlayer.processBlock(scOutL, scOutR, 32);
	}
	f32 subDucked = scMix.busDuckMultiplier(scBed);
	// Release 1 block at 768 kHz / 32 frames (41.67 us) with 150 ms release must move by ~0.00028, NOT 0.005!
	scMixPlayer.processBlock(scOutL, scOutR, 32);
	f32 subRel1 = scMix.busDuckMultiplier(scBed);
	bool subchainAndHiRateOk = subDucked < 0.4 && subRel1 > subDucked && (subRel1 - subDucked) < 0.001;

	// Subtree height validation in setBusParent: joining depth-31 + height-32 (>= 64) throws StateError.
	AudioBusMixer deepMix = AudioBusMixer(48000.0, 16);
	Handle<AudioBus> aHead = deepMix.createBus("A0");
	Handle<AudioBus> aTail = aHead;
	for (i64 i = 1; i < 32; i += 1) { aTail = deepMix.createBus("A", aTail); }
	Handle<AudioBus> bHead = deepMix.createBus("B0");
	Handle<AudioBus> bTail = bHead;
	for (i64 i = 1; i < 33; i += 1) { bTail = deepMix.createBus("B", bTail); }
	bool joinDepthRejected = false;
	try { deepMix.setBusParent(bHead, aTail); } catch (StateError e) { joinDepthRejected = true; }

	// 4. Spatial 2D/3D panning & attenuation + bus removal safety.
	var (rL, rR) = spatialStereoGains3D(f32x3(0.0, 0.0, 0.0), f32x3(1.0, 0.0, 0.0), f32x3(4.0, 0.0, 0.0), 1.0, 20.0, 1.0);
	var (lL, lR) = spatialStereoGains2D(f32x2(0.0, 0.0), f32x2(-4.0, 0.0), 1.0, 20.0, 1.0);
	f32 farAtt = distanceAttenuation(100.0, 1.0, 50.0, 1.0, AttenuationModel.Linear);
	bool removedOk = mixer.removeBus(world) && !mixer.hasBus(world) && mixer.busParent(footsteps) == master && mixer.busCount == 4;
	// 5. ARC drop regression: parent-child AudioBusMixer & removed buses drop immediately with zero retain cycles.
	WeakProcProbe? wParent = null;
	WeakProcProbe? wChild = null;
	WeakProcProbe? wRemoved = null;
	bool rmDropOk = false;
	{
		AudioBusMixer leakMix = AudioBusMixer(48000.0, 16);
		Handle<AudioBus> pBus = leakMix.createBus("P");
		Handle<AudioBus> cBus = leakMix.createBus("C", pBus);
		Handle<AudioBus> rmBus = leakMix.createBus("Rm", cBus);
		{
			GainProcessor gp = GainProcessor(0.0);
			GainProcessor gc = GainProcessor(0.0);
			GainProcessor gr = GainProcessor(0.0);
			wParent = WeakProcProbe(gp);
			wChild = WeakProcProbe(gc);
			wRemoved = WeakProcProbe(gr);
			leakMix.addBusProcessor(pBus, gp);
			leakMix.addBusProcessor(cBus, gc);
			leakMix.addBusProcessor(rmBus, gr);
		}
		leakMix.removeBus(rmBus);
		rmDropOk = wRemoved != null && wRemoved.target == null && wParent != null && wParent.target != null && wChild != null && wChild.target != null;
	}
	bool arcDropOk = rmDropOk && wParent != null && wParent.target == null && wChild != null && wChild.target == null;
	Console.print(treeOk && baseOk && muteOk && soloOk);
	Console.print(duckOk && delayTailOk && muteCutsTail && parentIsolationOk && subchainAndHiRateOk && joinDepthRejected
		&& rR > rL && lL > lR && farAtt == 0.0 && removedOk && arcDropOk);
}
""")
        self.assertEqual(lines, ["true", "true"])

    def test_wav_and_flac_codecs(self):
        lines = _run_audio("""import Library.Audio.FLACCodec;
import Library.Audio.SampleFormat;
import Library.Audio.WAVCodec;
import Library.Core.Bytes.Bytes;
import Library.Core.Bytes.ByteWriter;
import Library.Core.Error;
import Library.Core.Math;
import Library.Core.MemoryRange;
import Library.Core.Vector;

bool expectWAVFail(MemoryRange<u8> raw) {
	try { WAVCodec.decode(raw); return false; } catch (FormatError e) { return true; }
}
bool expectFLACFail(MemoryRange<u8> raw) {
	try { FLACCodec.decode(raw); return false; } catch (FormatError e) { return true; }
}

void main() {
	// 1. WAV round-trip (I16, I24, F32, including 768 kHz high sample rate) + encapsulated WAVAudio + malformed rejection.
	MemoryRange<f32> chL = MemoryRange.allocate<f32>(32);
	MemoryRange<f32> chR = MemoryRange.allocate<f32>(32);
	for (i64 i = 0; i < 32; i += 1) {
		chL[i] = f32(Math.sin(Math.tau() * f64(i) / 32.0) * 0.75);
		chR[i] = f32(Math.cos(Math.tau() * f64(i) / 32.0) * 0.5);
	}
	chL[0] = 0.0; chL[1] = 0.5; chL[2] = -0.5; chL[3] = -1.0;
	Vector<MemoryRange<f32>> stereo = [chL, chR];

	MemoryRange<u8> wav16 = WAVCodec.encode(WAVAudio(44100, SampleFormat.I16, stereo));
	WAVAudio dec16 = WAVCodec.decode(wav16);
	bool ok16 = dec16.sampleRate == 44100 && dec16.channels == 2 && dec16.frameCount == 32 && dec16.format == SampleFormat.I16;
	for (i64 i = 0; i < 32; i += 1) {
		if (Math.absFloat(f64(dec16.channelData[0][i] - chL[i])) > 0.0002 || Math.absFloat(f64(dec16.channelData[1][i] - chR[i])) > 0.0002) { ok16 = false; }
	}
	Console.print(ok16 && dec16.channelData[0][1] == 0.5 && dec16.channelData[0][3] == -1.0);

	WAVAudio dec24 = WAVCodec.decode(WAVCodec.encode(WAVAudio(48000, SampleFormat.I24, stereo)));
	WAVAudio dec32 = WAVCodec.decode(WAVCodec.encode(WAVAudio(768000, SampleFormat.F32, stereo)));
	bool ok2432 = dec24.format == SampleFormat.I24 && dec32.format == SampleFormat.F32 && dec32.sampleRate == 768000;
	for (i64 i = 0; i < 32; i += 1) {
		if (Math.absFloat(f64(dec24.channelData[0][i] - chL[i])) > 0.000002
			|| Math.f32ToBits(dec32.channelData[0][i]) != Math.f32ToBits(chL[i])
			|| Math.f32ToBits(dec32.channelData[1][i]) != Math.f32ToBits(chR[i])) { ok2432 = false; }
	}
	Console.print(ok2432);

	MemoryRange<u8> badMagic = MemoryRange.allocate<u8>(wav16.length); badMagic.copyFrom(wav16); badMagic[0] = u8(0x58);
	MemoryRange<u8> hugeChunk = MemoryRange.allocate<u8>(wav16.length); hugeChunk.copyFrom(wav16); Bytes.writeU32LE(hugeChunk, 40, u32(0x7FFFFFFF));
	MemoryRange<u8> badCh = MemoryRange.allocate<u8>(wav16.length); badCh.copyFrom(wav16); Bytes.writeU16LE(badCh, 22, u16(0));
	Console.print(expectWAVFail(badMagic) && expectWAVFail(wav16.subrange(0, 20)) && expectWAVFail(hugeChunk) && expectWAVFail(badCh));

	// 2. FLAC 16-bit & 24-bit round-trip + CRC/MD5/DoS validation.
	MemoryRange<i32> pcmL = MemoryRange.allocate<i32>(2560);
	MemoryRange<i32> pcmR = MemoryRange.allocate<i32>(2560);
	for (i64 i = 0; i < 2560; i += 1) { pcmL[i] = i < 32 ? 1234 : i32(((i * 777) % 30000) - 15000); pcmR[i] = i32(-((i * 513) % 28000) + 14000); }
	MemoryRange<u8> flacMulti = FLACCodec.encode(FLACAudio(48000, 16, [pcmL, pcmR]), 16);
	FLACAudio fMulti = FLACCodec.decode(flacMulti);
	bool flac16Ok = fMulti.sampleRate == 48000 && fMulti.channels == 2 && fMulti.bitsPerSample == 16 && fMulti.frameCount == 2560;
	for (i64 i = 0; i < 2560; i += 1) { if (fMulti.channelPCM[0][i] != pcmL[i] || fMulti.channelPCM[1][i] != pcmR[i]) { flac16Ok = false; } }
	Console.print(flac16Ok);

	MemoryRange<i32> pcm24 = MemoryRange.allocate<i32>(16);
	for (i64 i = 0; i < 16; i += 1) { pcm24[i] = i32((i - 8) * 500000); }
	MemoryRange<u8> flac24Bytes = FLACCodec.encode(FLACAudio(96000, 24, [pcm24]), 16);
	FLACAudio fDec24 = FLACCodec.decode(flac24Bytes);
	Console.print(fDec24.bitsPerSample == 24 && fDec24.channelPCM[0][0] == -4000000 && fDec24.channelPCM[0][15] == 3500000);

	MemoryRange<i32> badPCM = MemoryRange.allocate<i32>(4); badPCM[0] = 40000;
	bool rejPCMRange = false; try { FLACAudio(48000, 16, [badPCM]); } catch (InvalidArgumentError e) { rejPCMRange = true; }
	MemoryRange<u8> dosBuf = MemoryRange.allocate<u8>(flac24Bytes.length); dosBuf.copyFrom(flac24Bytes);
	u64 origPacked = Bytes.readU64BE(dosBuf, 18);
	Bytes.writeU64BE(dosBuf, 18, (origPacked & ~u64(0xFFFFFFFFF)) | u64(1000000000));
	MemoryRange<u8> badSr = MemoryRange.allocate<u8>(flac24Bytes.length); badSr.copyFrom(flac24Bytes);
	Bytes.writeU64BE(badSr, 18, (origPacked & ~(u64(0xFFFFF) << 44)) | (u64(700000) << 44));
	MemoryRange<u8> badCrc = MemoryRange.allocate<u8>(flac24Bytes.length); badCrc.copyFrom(flac24Bytes);
	badCrc[badCrc.length - 1] = badCrc[badCrc.length - 1] ^ u8(0xFF);
	Console.print(rejPCMRange && expectFLACFail(dosBuf) && expectFLACFail(badSr) && expectFLACFail(badCrc));
}
""")
        self.assertEqual(lines, ["true"] * 6)

    def test_midi_mpe_and_transport(self):
        lines = _run_audio("""import Library.Audio.MIDI;
import Library.Audio.MIDITables;
import Library.Audio.AudioTransport;
import Library.Core.Bytes.Bytes;
import Library.Core.Bytes.ByteReader;
import Library.Core.Bytes.ByteWriter;
import Library.Core.Error;
import Library.Core.Math;
import Library.Core.MemoryRange;
import Library.Core.Vector;

void main() {
	// 1. VLQ edge cases round-trip + overflow rejection.
	Vector<i64> vlqVals = [0, 1, 127, 128, 16383, 16384, 2097151, 2097152, 268435455];
	bool vlqOk = true;
	for v in vlqVals {
		ByteWriter bb = ByteWriter(8);
		MIDIFile.encodeVLQ(v, bb);
		MemoryRange<u8> raw = bb.toMemoryRange();
		ByteReader source = ByteReader(raw);
		if (MIDIFile.decodeVLQ(source) != v || source.remaining != 0) { vlqOk = false; }
	}
	MemoryRange<u8> badVLQ = MemoryRange.allocate<u8>(5);
	badVLQ[0] = 0x81; badVLQ[1] = 0x81; badVLQ[2] = 0x81; badVLQ[3] = 0x81; badVLQ[4] = 0x01;
	bool caughtVLQ = false; try { MIDIFile.decodeVLQ(ByteReader(badVLQ)); } catch (FormatError e) { caughtVLQ = true; }
	Console.print(vlqOk && caughtVLQ);

	// 2. SMF Type 1 round-trip with encapsulated MIDIFile/MIDITrack/MIDIEvent/TempoEntry.
	MIDIFile mf = MIDIFile(1, 480);
	MIDITrack tempoTrk = MIDITrack();
	tempoTrk.events.push(MIDIEvent.setTempoBPM(480, 60.0));
	tempoTrk.events.push(MIDIEvent.setTempoBPM(0, 120.0));
	mf.tracks.push(tempoTrk);
	MIDITrack noteTrk = MIDITrack();
	noteTrk.events.push(MIDIEvent.noteOff(960, 2, 69, 64));
	noteTrk.events.push(MIDIEvent.controlChange(0, 2, u8(7), 110));
	noteTrk.events.push(MIDIEvent.noteOn(0, 2, 69, 100));
	noteTrk.events.push(MIDIEvent.pitchBend(240, 2, 4096));
	noteTrk.events.push(MIDIEvent.pitchBend(360, 2, -8192));
	mf.tracks.push(noteTrk);

	MemoryRange<u8> encoded = mf.encode();
	bool callerUntouched = tempoTrk.events[0].tick == 480 && noteTrk.events[0].tick == 960;
	MIDIFile rt = MIDIFile.decode(encoded);
	MIDITrack rtNotes = rt.tracks[1];
	MIDIEvent evCC = rtNotes.events[0]; MIDIEvent evOn = rtNotes.events[1];
	MIDIEvent evPb1 = rtNotes.events[2]; MIDIEvent evPb2 = rtNotes.events[3]; MIDIEvent evOff = rtNotes.events[4];
	Console.print(callerUntouched && rt.formatType == u16(1) && rt.division == u16(480) && rt.tracks.length == 2
		&& evCC.kind == MIDIStatus.ControlChange && evCC.data1 == u8(7) && evCC.data2 == u8(110)
		&& evOn.kind == MIDIStatus.NoteOn && evOn.channel == 2 && evOn.data1 == u8(69)
		&& evPb1.pitchBendValue == 4096 && evPb2.pitchBendValue == -8192 && evOff.tick == 960);

	// 3. Tempo map conversions + NaN/Inf guards + MIDITables.
	MIDIEvent zeroTempo = MIDIEvent(0, MIDI_STATUS_META, u8(0), u8(0), u8(MIDIMetaType.SetTempo), MemoryRange.allocate<u8>(3));
	MIDIFile zeroMf = MIDIFile(0, 480); MIDITrack zt = MIDITrack(); zt.events.push(zeroTempo); zeroMf.tracks.push(zt);
	bool tempoOk = zeroTempo.tempoMicros == 500000 && MIDIEvent.setTempoBPM(0, Math.nan()).tempoMicros == 500000
		&& zeroMf.secondsToTick(0.5) == 480 && rt.secondsToTick(Math.nan()) == 0
		&& rt.secondsToTick(Math.inf()) == 0 && rt.secondsToTick(1.0e20) == I64_MAX;
	Console.print(tempoOk && Math.absFloat(rt.tickToSeconds(480) - 0.5) < 0.0001
		&& Math.absFloat(rt.tickToSeconds(960) - 1.5) < 0.0001 && rt.secondsToTick(1.5) == 960);

	Console.print(midiNoteToHz(69) == 440.0 && Math.absFloat(midiNoteToHz(81) - 880.0) < 1.0e-9
		&& midiNoteName(69) == "A4" && midiNoteName(60) == "C4" && Math.absFloat(midiHzToNote(440.0) - 69.0) < 1.0e-9
		&& midiCCName(u8(64)) == "Damper Pedal (Sustain)" && midiCCName(u8(74)) == "Brightness / MPE Slide");

	// 4. Encapsulated MPE zone voice allocation, stealing, and validation.
	bool badMPE = false; try { MPEZone(true, 0, 48); } catch (InvalidArgumentError e) { badMPE = true; }
	MPEZone zone = MPEZone(true, 2, 48);
	i32 chA = zone.allocateChannel(69); i32 chB = zone.allocateChannel(72);
	zone.setChannelPitchBend(chA, 12.0);
	zone.setChannelPitchBend(chA, f32(Math.nan()));
	MPEVoice? vA = zone.voiceAt(chA);
	f64 bentHz = zone.channelFrequencyHz(chA);
	i32 chC = zone.allocateChannel(76);
	MPEVoice? vC = zone.voiceAt(chC);
	i32? found76 = zone.channelForNote(76);
	i32? rel72 = zone.releaseNote(72);
	Console.print(badMPE && vA != null && vA.bend == 12.0 && vC != null && vC.bend == 0.0 && chA == 1 && chB == 2 && Math.absFloat(bentHz - 880.0) < 1.0e-5
		&& chC == 1 && found76 != null && found76 == 1 && rel72 != null && rel72 == 2 && zone.channelForNote(72) == null);

	// 5. AudioTransport dynamic sample rates (48 kHz + 768 kHz) & loop wrapping.
	bool trRejSr = false; try { AudioTransport(1.0e9, 120.0); } catch (InvalidArgumentError e) { trRejSr = true; }
	bool trRejBPM = false; try { AudioTransport(48000.0, 0.5); } catch (InvalidArgumentError e) { trRejBPM = true; }
	AudioTransport tr = AudioTransport(48000.0, 120.0, 4, 4, 480);
	tr.sampleRate = 1.0e9;
	tr.bpm = 140.0;
	bool bpmPropOk = tr.bpm == 140.0;
	tr.bpm = 120.0;
	var (bar1, beat1, tick1) = tr.sampleToBarBeatTick(0);
	var (bar2, beat2, tick2) = tr.sampleToBarBeatTick(108000);
	AudioTransport hiTr = AudioTransport(768000.0, 120.0);
	Console.print(bpmPropOk && trRejSr && trRejBPM && tr.sampleRate == 48000.0 && tr.samplesPerBeat == 24000.0 && tr.samplesPerBar == 96000.0
		&& hiTr.samplesPerBeat == 384000.0 && tr.beatToSample(2.0) == 48000 && tr.beatToSample(1.0e30) == I64_MAX
		&& bar1 == 1 && beat1 == 1 && tick1 == 0 && bar2 == 2 && beat2 == 1 && tick2 == 240);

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
        self.assertEqual(lines, ["true"] * 7)

    def test_realtime_dsp_effect_enforcement(self):
        lines = _run_audio("""import Library.Audio.DSP.BiquadFilter;
import Library.Audio.DSP.AudioBusMixer;
import Library.Audio.DSP.AudioParameters;
import Library.Audio.DSP.AudioProcessor;
import Library.Audio.DSP.EffectChain;
import Library.Core.Collections.Handle;
import Library.Audio.DSP.Effects;
import Library.Core.Math.ParameterRange;
import Library.Audio.DSP.SignalGraph;
import Library.Audio.DSP.SmoothParam;
import Library.Audio.MIDI;
import Library.Audio.MIDITables;
import Library.Audio.Realtime.AudioBlockPool;
import Library.Audio.Realtime.PlanSwitch;
import Library.Audio.AudioTransport;
import Library.Core.MemoryRange;
import Library.Core.Concurrency.MPSCRing;
import Library.Core.Concurrency.SPSCRing;

class Settings {
	public const i64 number;
	public Settings(i64 number) { self.number = number; }
}

@dsp (f32x4, bool) hotDspCallback(BiquadFilter f, SmoothParam s, EffectChainPlayer chain, SignalGraphPlayer g, AudioBusMixerPlayer mixer, SPSCWriter<i64> spsc, MPSCRing<i64> mpsc, AudioBlockPool pool, PlanReader<Settings> sw, AudioTransport tr, MPEZone mpe, MIDIEvent pbEv, MIDIEvent tempoEv, MemoryRange<f32> l, MemoryRange<f32> r) {
	BiquadFilter flt = f;
	SmoothParam sm = s;
	AudioTransport clk = tr;
	f32x4 v = flt.processSIMD4(f32x4(sm.nextSample()));
	chain.processBlock(l, r, 4);
	chain.reset();
	g.processBlock(l, r, 4);
	g.rewindBufferInputs();
	g.reset();
	mixer.processBlock(l, r, 4);
	bool ok = spsc.tryPush(1) && mpsc.tryPush(2);
	i64? blk = pool.tryAcquire();
	if (blk != null) { pool.zeroBlock(blk); pool.tryRelease(blk); }
	Settings? settings = sw.take();
	i64 number = settings == null ? 0 : settings.number;
	if (settings != null) { sw.put(settings); }
	var (pos, _) = clk.advance(4);
	i32 ch = mpe.allocateChannel(69);
	f64 hz = mpe.channelFrequencyHz(ch);
	mpe.releaseNote(69);
	MIDIEvent rtNote = MIDIEvent.noteOn(0, 1, 60, 100);
	MIDIEvent rtPb = MIDIEvent.pitchBend(1, 2, 1024);
	bool midiOk = pbEv.kind == MIDIStatus.PitchBend && pbEv.channel == 2 && pbEv.pitchBendValue == 1024 && tempoEv.isTempoEvent && tempoEv.tempoMicros == 500000
		&& rtNote.kind == MIDIStatus.NoteOn && rtNote.metaBytes == null && rtNote < rtPb && pbEv.pitchBendValue == rtPb.pitchBendValue;
	return (v, ok && blk != null && number == 3 && pos == 4 && hz == 440.0 && midiOk);
}

void main() {
	BiquadFilter f = BiquadFilter(); SmoothParam s = SmoothParam(0.5, 5.0, 48000.0);
	EffectChain chain = EffectChain(); chain.add(GainProcessor(0.0)); chain.prepare(48000.0, 4);
	SignalGraph g = SignalGraph(48000.0); g.prepare(4);
	AudioBusMixer mixer = AudioBusMixer(48000.0, 4); mixer.createBus("Main");
	AudioTransport tr = AudioTransport(48000.0, 120.0); tr.play();
	MemoryRange<f32> l = MemoryRange.allocate<f32>(4); MemoryRange<f32> r = MemoryRange.allocate<f32>(4);
	PlanSwitch<Settings> settings = PlanSwitch<Settings>(); PlanReader<Settings> reader = settings.takeReader(); settings.publish(Settings(3));
	var (out, ok) = hotDspCallback(f, s, chain.takePlayer(), g.takePlayer(), mixer.takePlayer(), SPSCRing<i64>(8).takeWriter(), MPSCRing<i64>(8), AudioBlockPool(2, 2, 4), reader, tr, MPEZone(), MIDIEvent.pitchBend(0, 2, 1024), MIDIEvent.setTempoBPM(0, 120.0), l, r);
	Console.print(out.x == 0.5 && ok);
}
""")
        self.assertEqual(lines, ["true"])

        bad_cases = (
            (
                "WAVCodec.decode in @dsp",
                "import Library.Audio.WAVCodec;\nimport Library.Core.MemoryRange;\n"
                "@dsp void illegal(MemoryRange<u8> raw) { WAVCodec.decode(raw); }\nvoid main() {}\n",
            ),
            (
                "AudioBusMixer.addDuckingRule in @dsp",
                "import Library.Audio.DSP.AudioBusMixer;\nimport Library.Core.Collections.Handle;\n"
                "@dsp void illegal(AudioBusMixer m) { m.addDuckingRule(Handle<AudioBus>(1), Handle<AudioBus>(2)); }\nvoid main() {}\n",
            ),
        )
        for label, src in bad_cases:
            with self.subTest(e0136=label), tempfile.TemporaryDirectory() as raw:
                td = Path(raw)
                pkg = td / "BadDsp"
                pkg.mkdir()
                (pkg / "btrc.toml").write_text(manifest("BadDsp", "Library.Core", "Library.Audio"))
                (pkg / "Main.btrc").write_text(src)
                res = build(pkg, td / "store", jobs=2)
                self.assertTrue(any("E0136" in d for d in res.diagnostics), f"{label}: {res.diagnostics}")


if __name__ == "__main__":
    unittest.main()
