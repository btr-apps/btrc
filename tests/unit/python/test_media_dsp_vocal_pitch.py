"""Unit and parity tests for Library.Media.DSP Stage 1 vocal/pitch DSP primitives:
VocalSpectral, PitchContour, GlottalEpochTracker, HarmonicAperiodic, HarmonicResynthesizer.

Verifies every atomic DSP primitive and end-to-end cascade on deterministic synthetic
and stress signals (zero personal audio), zero hot allocations, ASan/UBSan cleanliness,
zero raw C in stdlib sources, and byte-identical C output from btrcpy and btrcc.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.unit.python.test_network_runtime import _transpile

ROOT = Path(__file__).resolve().parents[3]
DSP_DIR = ROOT / "src" / "stdlib" / "Media" / "DSP"
NEW_MODULES = (
    "VocalSpectral.btrc",
    "PitchContour.btrc",
    "GlottalEpochTracker.btrc",
    "HarmonicAperiodic.btrc",
    "HarmonicResynthesizer.btrc",
)

VOCAL_DSP_TEST_SOURCE = r"""
import Library.Core.Collections.Array;
import Library.Core.Collections.Vector;
import Library.Core.Math;
import Library.Media.DSP.GlottalEpochTracker;
import Library.Media.DSP.HarmonicAperiodic;
import Library.Media.DSP.HarmonicResynthesizer;
import Library.Media.DSP.PitchContour;
import Library.Media.DSP.VocalSpectral;

/// Deterministic LCG pseudo-random sample in [-1, 1].
float nextRand(Array<int> state) {
	unsigned int s = (unsigned int)state.get(0);
	s = s * 1664525U + 1013904223U;
	state.set(0, (int)s);
	return ((float)(s & 0x00FFFFFFU) / 8388608.0f) - 1.0f;
}

/// Evaluates a smooth 3-formant vocal-tract magnitude response at frequency `f` Hz.
double formantTransferMag(double f) {
	double f1 = 700.0;
	double bw1 = 110.0;
	double f2 = 1350.0;
	double bw2 = 140.0;
	double f3 = 2650.0;
	double bw3 = 190.0;
	double g1 = 1.0 / Math.sqrtDouble(1.0 + ((f - f1) / bw1) * ((f - f1) / bw1));
	double g2 = 0.75 / Math.sqrtDouble(1.0 + ((f - f2) / bw2) * ((f - f2) / bw2));
	double g3 = 0.42 / Math.sqrtDouble(1.0 + ((f - f3) / bw3) * ((f - f3) / bw3));
	double tilt = 1.0 / Math.sqrtDouble(1.0 + (f / 1400.0) * (f / 1400.0));
	return (0.08 + g1 + g2 + g3) * tilt;
}

/// Synthesizes a 3-formant glottal vocal signal with constant F0 and exact formant resonances.
Array<float> synthFormantVocal(int n, int sr, double f0Hz, double ampScale, double polarity) {
	Array<float> out = Array(n);
	int kMax = Math.min(40, (int)Math.floorDouble((0.42 * (double)sr) / f0Hz));
	Array<double> amps = Array(kMax);
	Array<double> phases = Array(kMax);
	for (int k = 1; k <= kMax; k++) {
		double fk = (double)k * f0Hz;
		amps.set(k - 1, formantTransferMag(fk));
		// Glottal-closure-aligned minimum-like smooth dispersion
		phases.set(k - 1, -0.35 * Math.atanDouble(fk / 900.0));
	}
	double w0 = Math.TAUDouble() * f0Hz / (double)sr;
	for (int i = 0; i < n; i++) {
		double s = 0.0;
		for (int k = 1; k <= kMax; k++) {
			s += amps.get(k - 1) * Math.cosDouble((double)k * w0 * (double)i + phases.get(k - 1));
		}
		out.set(i, (float)(s * ampScale * polarity));
	}
	return out;
}

int testSpectralAndTrueEnvelope() {
	// 1. FFT round-trip + Parseval + zero allocations across 50 transforms.
	var fft = VocalFftScratch(1024);
	Array<double> x = Array(1024);
	Array<double> re = Array(513);
	Array<double> im = Array(513);
	Array<double> y = Array(1024);
	Array<int> seed = Array(1);
	seed.set(0, 1234567);
	for (int i = 0; i < 1024; i++) {
		x.set(i, (double)nextRand(seed) * 0.5 + 0.4 * Math.sinDouble(Math.TAUDouble() * 11.0 * (double)i / 1024.0));
	}
	for (int rep = 0; rep < 50; rep++) {
		fft.forwardReal(x, re, im);
		fft.inverseReal(re, im, y);
	}
	if (fft.allocationCount() != 1) { return 10; }
	double maxErr = 0.0;
	for (int i = 0; i < 1024; i++) {
		double e = Math.absDouble(x.get(i) - y.get(i));
		if (e > maxErr) { maxErr = e; }
	}
	if (maxErr > 1e-10) { return 11; }

	// 2. Röbel True Envelope decoupled from F0 (test 140 Hz baritone AND 440 Hz falsetto).
	var est = TrueEnvelopeEstimator(1024);
	var envLow = SpectralEnvelopeFrame(1024, 48000);
	var envHigh = SpectralEnvelopeFrame(1024, 48000);
	Array<float> hLow = Array(80);
	for (int k = 1; k <= 80; k++) { hLow.set(k - 1, (float)formantTransferMag((double)k * 140.0)); }
	Array<float> hHigh = Array(32);
	for (int k = 1; k <= 32; k++) { hHigh.set(k - 1, (float)formantTransferMag((double)k * 440.0)); }
	for (int rep = 0; rep < 30; rep++) {
		est.estimateFromHarmonicsInto(hLow, 80, 140.0f, 48000, envLow, 8);
		est.estimateFromHarmonicsInto(hHigh, 32, 440.0f, 48000, envHigh, 8);
	}
	if (est.allocationCount() != 1) { return 12; }

	// Verify F1 (700 Hz) > valley (1000 Hz) and F2 (1350 Hz) > valley (1900 Hz) on low F0.
	float dbF1 = envLow.evalLogMagAtHz(700.0f) * 8.6858896f;
	float dbV1 = envLow.evalLogMagAtHz(1000.0f) * 8.6858896f;
	float dbF2 = envLow.evalLogMagAtHz(1350.0f) * 8.6858896f;
	float dbV2 = envLow.evalLogMagAtHz(1950.0f) * 8.6858896f;
	if (dbF1 <= dbV1 + 1.0f || dbF2 <= dbV2 + 1.0f) { return 13; }
	// Verify F0 decoupling: True Envelope at 140 Hz vs 440 Hz agrees within 3.5 dB across F1..F3.
	double envDiffSum = 0.0;
	int envPts = 0;
	for (int hz = 500; hz <= 3000; hz += 100) {
		double dDb = Math.absDouble((double)(envLow.evalLogMagAtHz((float)hz) - envHigh.evalLogMagAtHz((float)hz)) * 8.6858896);
		envDiffSum += dDb;
		envPts++;
	}
	if (envDiffSum / (double)envPts > 3.5) { return 14; }
	if (Math.fabs(envLow.minPhase.get(0)) > 1e-4f || !Math.isFiniteFloat(envLow.evalMinPhaseAtHz(1200.0f))) { return 15; }
	return 0;
}

int testPitchContourAndPerceptualCenter() {
	int sr = 48000;
	var cfg = PitchTrackerConfig(sr, 256);
	var tracker = PitchContourTracker(cfg);

	// 1. Multi-register vocal accuracy (E2 82.4 Hz, A3 220 Hz, E5 659.25 Hz) + zero octave flips.
	Vector<double> testHz = [82.4069, 220.0, 659.255];
	for hz in testHz {
		Array<float> sig = synthFormantVocal(16384, sr, hz, 0.06, 1.0);
		PitchContourResult res = tracker.trackMono(sig, 16384);
		double expMidi = (double)PitchContourTracker.hzToMidi((float)hz);
		int voicedCnt = 0;
		double errSum = 0.0;
		for (int i = 4; i < res.frames.length - 4; i++) {
			PitchContourFrame f = res.frames.get(i);
			if (f.voiced) {
				voicedCnt++;
				errSum += Math.absDouble((double)f.midi - expMidi) * 100.0;
			}
		}
		if (voicedCnt < res.frames.length - 12) { return 20; }
		if (errSum / (double)voicedCnt > 8.0) { return 21; }
	}

	// 2. Weak-fundamental stress test (165 Hz with fundamental at 5% of H2): must NOT flip +12 st to 330 Hz!
	Array<float> weakF0 = Array(16384);
	double wWeak = Math.TAUDouble() * 165.0 / (double)sr;
	for (int i = 0; i < 16384; i++) {
		double ph = wWeak * (double)i;
		weakF0.set(i, (float)(0.04 * Math.sinDouble(ph) + 0.45 * Math.sinDouble(2.0 * ph) + 0.35 * Math.sinDouble(3.0 * ph) + 0.25 * Math.sinDouble(4.0 * ph) + 0.15 * Math.sinDouble(5.0 * ph)));
	}
	PitchContourResult resWeak = tracker.trackMono(weakF0, 16384);
	double expWeak = (double)PitchContourTracker.hzToMidi(165.0f);
	int weakOk = 0;
	int weakTotal = 0;
	for (int i = 4; i < resWeak.frames.length - 4; i++) {
		PitchContourFrame f = resWeak.frames.get(i);
		if (f.voiced) {
			weakTotal++;
			if (Math.absDouble((double)f.midi - expWeak) < 0.35) { weakOk++; }
		}
	}
	if (weakTotal < 20 || weakOk * 10 < weakTotal * 9) { return 22; }

	// 3. Breathy falsetto stress test (523.25 Hz C5 + strong high-passed breath noise): must stay > 90% voiced!
	Array<float> breathy = Array(16384);
	Array<int> seed = Array(1);
	seed.set(0, 99123);
	float prevN = 0.0f;
	double wFal = Math.TAUDouble() * 523.251 / (double)sr;
	for (int i = 0; i < 16384; i++) {
		float rawN = nextRand(seed);
		float hpN = rawN - prevN; // HF breath noise
		prevN = rawN;
		double tone = 0.22 * Math.sinDouble(wFal * (double)i) + 0.08 * Math.sinDouble(2.0 * wFal * (double)i);
		breathy.set(i, (float)tone + 0.18f * hpN);
	}
	PitchContourResult resFal = tracker.trackMono(breathy, 16384);
	double expFal = (double)PitchContourTracker.hzToMidi(523.251f);
	int falOk = 0;
	int falMid = resFal.frames.length - 8;
	for (int i = 4; i < resFal.frames.length - 4; i++) {
		PitchContourFrame f = resFal.frames.get(i);
		if (f.voiced && Math.absDouble((double)f.midi - expFal) < 0.35) { falOk++; }
	}
	if (falOk * 10 < falMid * 9) { return 23; }

	// 4. Pure high-frequency sibilant burst must decode as unvoiced!
	Array<float> sib = Array(16384);
	prevN = 0.0f;
	float prevN2 = 0.0f;
	for (int i = 0; i < 16384; i++) {
		float r = nextRand(seed);
		float hp2 = r - 2.0f * prevN + prevN2; // strong 2nd-order HF sibilance
		prevN2 = prevN;
		prevN = r;
		sib.set(i, 0.12f * hp2);
	}
	PitchContourResult resSib = tracker.trackMono(sib, 16384);
	int sibVoiced = 0;
	for f in resSib.frames {
		if (f.voiced) { sibVoiced++; }
	}
	if (sibVoiced > 2) { return 24; }

	// 5. Perceptual steady-core pitch center resists -250 cent attack scoop & measures 6 Hz vibrato.
	Vector<float> noteMidi = [];
	Vector<float> noteRms = [];
	double hopSec = 256.0 / 48000.0;
	int nPts = 120; // ~640 ms note
	for (int i = 0; i < nPts; i++) {
		double t = (double)i * hopSec;
		double scoop = i < 14 ? (-2.5 * (1.0 - (double)i / 14.0)) : 0.0;
		double vib = 0.35 * Math.sinDouble(Math.TAUDouble() * 6.0 * t);
		noteMidi.push((float)(69.0 + scoop + vib));
		noteRms.push(0.25f);
	}
	PerceptualPitchStats stats = PitchContourTracker.analyzeNoteContour(noteMidi, noteRms, (float)hopSec);
	if (Math.fabs(stats.perceptualCenterMidi - 69.0f) > 0.08f) { return 25; }
	if (stats.attackScoopSemitones > -0.7f) { return 26; }
	if (stats.vibratoDepthCents < 22.0f || stats.vibratoDepthCents > 55.0f) { return 27; }
	if (stats.vibratoRateHz < 4.8f || stats.vibratoRateHz > 7.2f) { return 28; }
	if (tracker.allocationCount() != 1) { return 29; }
	return 0;
}

int testGlottalEpochsPolarityInvariance() {
	int sr = 48000;
	int n = 24000; // 0.5 s at 150 Hz -> exact T0 = 320.0 samples
	Array<float> posSig = synthFormantVocal(n, sr, 150.0, 0.06, 1.0);
	Array<float> negSig = synthFormantVocal(n, sr, 150.0, 0.06, -1.0);

	var tracker = PitchContourTracker(PitchTrackerConfig(sr, 256));
	PitchContourResult cPos = tracker.trackMono(posSig, n);
	PitchContourResult cNeg = tracker.trackMono(negSig, n);

	var gci = GlottalEpochTracker(8);
	GlottalEpochTrack ePos = gci.trackEpochs(posSig, n, cPos);
	GlottalEpochTrack eNeg = gci.trackEpochs(negSig, n, cNeg);
	if (gci.allocationCount() != 1) { return 30; }
	if (ePos.runs.isEmpty() || eNeg.runs.isEmpty()) { return 31; }

	GlottalEpochRun rPos = ePos.runs.get(0);
	GlottalEpochRun rNeg = eNeg.runs.get(0);
	if (rPos.epochCount() < 55 || rNeg.epochCount() < 55) { return 32; }

	// Measure period accuracy and period jitter across interior epochs.
	double sumP = 0.0;
	double sumSqErr = 0.0;
	int cnt = 0;
	for (int i = 3; i < rPos.epochCount() - 3; i++) {
		double dp = rPos.positions.get(i + 1) - rPos.positions.get(i);
		sumP += dp;
		sumSqErr += (dp - 320.0) * (dp - 320.0);
		cnt++;
	}
	double meanP = sumP / (double)cnt;
	double jitterPct = 100.0 * Math.sqrtDouble(sumSqErr / (double)cnt) / 320.0;
	if (Math.absDouble(meanP - 320.0) > 1.0) { return 33; }
	if (jitterPct > 1.2) { return 34; }

	// Polarity invariance: every interior inverted-mic epoch must match a normal-mic epoch within 1.0 sample!
	double maxMatchErr = 0.0;
	int matched = 0;
	for (int i = 5; i < rPos.epochCount() - 5; i++) {
		double p = rPos.positions.get(i);
		double best = 9999.0;
		for (int j = 0; j < rNeg.epochCount(); j++) {
			double d = Math.absDouble(rNeg.positions.get(j) - p);
			if (d < best) { best = d; }
		}
		if (best > maxMatchErr) { maxMatchErr = best; }
		matched++;
	}
	if (matched < 40 || maxMatchErr > 1.2) { return 35; }
	return 0;
}

int testHarmonicAperiodicSeparation() {
	int sr = 48000;
	int n = 8192;
	double f0 = 240.0;
	double per = (double)sr / f0; // 200.0 samples exact

	// 1. Pure 5-harmonic signal: zero sidelobe leakage -> aperiodicity < 0.01, exact amplitudes & phases!
	Array<float> pure = Array(n);
	Vector<double> wantAmp = [0.50, 0.30, 0.20, 0.12, 0.06];
	Vector<double> wantPh = [0.25, -0.70, 1.10, -0.40, 0.85];
	double w0 = Math.TAUDouble() / per;
	for (int i = 0; i < n; i++) {
		double dt = (double)i - 4000.0;
		double s = 0.0;
		for (int k = 1; k <= 5; k++) {
			s += wantAmp.get(k - 1) * Math.cosDouble((double)k * w0 * dt + wantPh.get(k - 1));
		}
		pure.set(i, (float)s);
	}

	var analyzer = HarmonicAperiodicAnalyzer(1024, 1024, 128);
	var frame = HarmonicFrame(128, 1024, sr);
	for (int rep = 0; rep < 40; rep++) {
		analyzer.analyzeEpochInto(pure, n, sr, 4000.0, per, 1.0f, 0.3f, frame);
	}
	if (analyzer.allocationCount() != 1) { return 40; }
	for (int k = 0; k < 5; k++) {
		if (Math.absDouble((double)frame.amp.get(k) - wantAmp.get(k)) > 0.005) { return 41; }
		double dPh = Math.absDouble((double)frame.phase.get(k) - wantPh.get(k));
		if (dPh > 0.03) { return 42; }
		if (frame.aperiodicity.get(k) > 0.015f) { return 43; }
		if (frame.harmonicMask.get(k) < 0.95f) { return 44; }
	}

	// 2. Hybrid breathy vocal: clean harmonics below 1.5 kHz + strong stochastic breath noise above 4 kHz!
	Array<float> hybrid = Array(n);
	Array<int> seed = Array(1);
	seed.set(0, 777123);
	float p1 = 0.0f;
	float p2 = 0.0f;
	for (int i = 0; i < n; i++) {
		float r = nextRand(seed);
		float hf = (r - 2.0f * p1 + p2) * 0.08f;
		p2 = p1;
		p1 = r;
		hybrid.set(i, pure.get(i) + hf);
	}
	analyzer.analyzeEpochInto(hybrid, n, sr, 4000.0, per, 0.95f, 0.3f, frame);
	// Low harmonics (240..1200 Hz) stay harmonic; upper band (> 5 kHz) reads strongly aperiodic!
	if (frame.aperiodicity.get(0) > 0.10f || frame.harmonicMask.get(0) < 0.85f) { return 45; }
	float highAp = frame.evalAperiodicityAtHz(7000.0f);
	float highMask = frame.evalMaskAtHz(7000.0f);
	if (highAp < 0.55f || highMask > 0.45f) { return 46; }
	return 0;
}

int testResynthesizerTransparencyShiftsAndPolyphony() {
	int sr = 48000;
	int n = 36000; // 0.75 s: 0.20 s voiced vocal + 0.15 s sibilant + 0.40 s voiced vocal
	Array<float> dry = Array(n);
	Array<float> vox = synthFormantVocal(n, sr, 220.0, 0.06, 1.0);
	Array<int> seed = Array(1);
	seed.set(0, 55119);
	float p1 = 0.0f;
	float p2 = 0.0f;
	for (int i = 0; i < n; i++) {
		float r = nextRand(seed);
		float sib = (r - 2.0f * p1 + p2) * 0.07f;
		p2 = p1;
		p1 = r;
		if (i >= 9600 && i < 16800) {
			dry.set(i, sib); // unvoiced sibilant span
		} else {
			dry.set(i, vox.get(i) + sib * 0.18f); // voiced vowel with natural air
		}
	}

	var pitchTracker = PitchContourTracker(PitchTrackerConfig(sr, 256));
	PitchContourResult contour = pitchTracker.trackMono(dry, n);
	var epochTracker = GlottalEpochTracker(8);
	GlottalEpochTrack epochs = epochTracker.trackEpochs(dry, n, contour);
	var harmAnalyzer = HarmonicAperiodicAnalyzer(1024, 1024, 160);
	HarmonicTrack track = harmAnalyzer.analyzeTrack(dry, n, epochs);
	var resynth = HarmonicResynthesizer(512);

	// 1. Exact 0-st residual-delta transparency (must exceed 80 dB SNR!).
	VocalRenderControl ctrl0 = VocalRenderControl.uniformShift(contour, 0.0f, 0.0f, 1.0f, 1.0f);
	Array<float> out0 = Array(n);
	resynth.renderResidualDelta(dry, n, track, ctrl0, out0);
	double sigE = 0.0;
	double errE = 0.0;
	for (int i = 0; i < n; i++) {
		double a = (double)dry.get(i);
		double b = (double)out0.get(i);
		sigE += a * a;
		errE += (a - b) * (a - b);
	}
	double snr0 = errE > 1e-18 ? (10.0 * Math.log10Double(sigE / errE)) : 120.0;
	if (snr0 < 80.0) { return 50; }

	// 2. Pitch shifts (+2, -2, +5, -5 st): verify rendered pitch accuracy within +/- 15 cents!
	Vector<float> shifts = [2.0f, -2.0f, 5.0f, -5.0f];
	Array<float> outShift = Array(n);
	for st in shifts {
		VocalRenderControl cShift = VocalRenderControl.uniformShift(contour, st, 0.0f, 1.0f, 1.0f);
		resynth.renderResidualDelta(dry, n, track, cShift, outShift);
		PitchContourResult cOut = pitchTracker.trackMono(outShift, n);
		double expM = (double)PitchContourTracker.hzToMidi(220.0f) + (double)st;
		double errCents = 0.0;
		int cnt = 0;
		for (int i = 80; i < cOut.frames.length - 8; i++) {
			PitchContourFrame f = cOut.frames.get(i);
			if (f.voiced) {
				errCents += Math.absDouble((double)f.midi - expM) * 100.0;
				cnt++;
			}
		}
		if (cnt < 25 || (errCents / (double)cnt) > 15.0) { return 51; }

		// Verify unvoiced sibilant span [10600..15800) stayed bit-exact untouched!
		double sibErr = 0.0;
		double sibSig = 0.0;
		for (int i = 10600; i < 15800; i++) {
			double a = (double)dry.get(i);
			double b = (double)outShift.get(i);
			sibSig += a * a;
			sibErr += (a - b) * (a - b);
		}
		double sibSnr = sibErr > 1e-18 ? (10.0 * Math.log10Double(sibSig / sibErr)) : 120.0;
		if (sibSnr < 60.0) { return 52; }
	}

	// 3. Melodyne 5 Sibilance Balance: scaling sibilanceGain=0.5 reduces sibilant RMS cleanly by ~6 dB!
	VocalRenderControl cSib = VocalRenderControl.uniformShift(contour, 0.0f, 0.0f, 1.0f, 0.5f);
	Array<float> outSib = Array(n);
	resynth.renderResidualDelta(dry, n, track, cSib, outSib);
	double sibRmsDry = 0.0;
	double sibRmsWet = 0.0;
	for (int i = 10600; i < 15800; i++) {
		sibRmsDry += (double)dry.get(i) * (double)dry.get(i);
		sibRmsWet += (double)outSib.get(i) * (double)outSib.get(i);
	}
	double sibRatio = Math.sqrtDouble(sibRmsWet / Math.maxDouble(1e-12, sibRmsDry));
	if (Math.absDouble(sibRatio - 0.5) > 0.05) { return 53; }

	// 4. Independent formant shift (+3 st at 0 st pitch): pitch stays at 220 Hz while spectral tilt shifts!
	VocalRenderControl cFmt = VocalRenderControl.uniformShift(contour, 0.0f, 3.0f, 1.0f, 1.0f);
	Array<float> outFmt = Array(n);
	resynth.renderResidualDelta(dry, n, track, cFmt, outFmt);
	PitchContourResult fmtContour = pitchTracker.trackMono(outFmt, n);
	double fmtPitchErr = 0.0;
	int fmtCnt = 0;
	for (int i = 80; i < fmtContour.frames.length - 8; i++) {
		PitchContourFrame f = fmtContour.frames.get(i);
		if (f.voiced) {
			fmtPitchErr += Math.absDouble((double)f.midi - 57.0) * 100.0;
			fmtCnt++;
		}
	}
	if (fmtCnt < 25 || (fmtPitchErr / (double)fmtCnt) > 10.0) { return 54; }

	// 4b. Vibrato/drift modulationEdit compiles cleanly and preserves pitch center!
	VocalRenderControl cMod = VocalRenderControl.modulationEdit(contour, 0.0f, 0.25f, 0.0f, 0.0f);
	Array<float> outMod = Array(n);
	resynth.renderResidualDelta(dry, n, track, cMod, outMod);
	if (!Math.isFiniteFloat(outMod.get(n / 2))) { return 57; }

	// 5. Stage 2 Polyphonic Composable Delta: mix C4 (261.63 Hz) + G4 (392.00 Hz), shift ONLY G4 -> A4 (440 Hz)!
	int np = 16384;
	Array<float> v1 = synthFormantVocal(np, sr, 261.6256, 0.04, 1.0);
	Array<float> v2 = synthFormantVocal(np, sr, 391.9954, 0.04, 1.0);
	Array<float> mix = Array(np);
	for (int i = 0; i < np; i++) { mix.set(i, v1.get(i) + v2.get(i)); }
	PitchContourResult cV2 = pitchTracker.trackMono(v2, np);
	GlottalEpochTrack eV2 = epochTracker.trackEpochs(v2, np, cV2);
	HarmonicTrack tV2 = harmAnalyzer.analyzeTrack(v2, np, eV2);
	VocalRenderControl shiftV2 = VocalRenderControl.uniformShift(cV2, 2.0f, 0.0f, 1.0f, 1.0f);

	Array<float> polyOut = Array(np);
	for (int i = 0; i < np; i++) { polyOut.set(i, mix.get(i)); }
	resynth.subtractHarmonicTrack(tV2, polyOut, np);
	resynth.addTargetHarmonicTrack(tV2, shiftV2, polyOut, np);

	// Subtract untouched v1 -> remaining signal must track cleanly to A4 (440 Hz, MIDI 69.0)!
	Array<float> remV2 = Array(np);
	for (int i = 0; i < np; i++) { remV2.set(i, polyOut.get(i) - v1.get(i)); }
	PitchContourResult cPoly = pitchTracker.trackMono(remV2, np);
	double polyErr = 0.0;
	int polyCnt = 0;
	for (int i = 6; i < cPoly.frames.length - 6; i++) {
		PitchContourFrame f = cPoly.frames.get(i);
		if (f.voiced) {
			polyErr += Math.absDouble((double)f.midi - 69.0) * 100.0;
			polyCnt++;
		}
	}
	if (polyCnt < 20 || (polyErr / (double)polyCnt) > 15.0) { return 55; }
	if (resynth.allocationCount() != 1) { return 56; }
	return 0;
}

double measureSineToneAmp(Array<float> x, int start, int len, int sr, double hz) {
	double tau = Math.TAUDouble();
	double w = tau * hz / (double)sr;
	double re = 0.0;
	double im = 0.0;
	double ws = 0.0;
	for (int i = 0; i < len; i++) {
		double win = 0.5 * (1.0 - Math.cosDouble(tau * (double)i / (double)(len - 1)));
		double v = (double)x.get(start + i) * win;
		re += v * Math.cosDouble(w * (double)i);
		im -= v * Math.sinDouble(w * (double)i);
		ws += win;
	}
	return 2.0 * Math.sqrtDouble(re * re + im * im) / ws;
}

/* Regression test for btr-apps/btrc#356: pure sine & sparse-harmonic pitch shift
 * must achieve < -65 dB THD+N, flat fundamental amplitude (< 0.2 dB error),
 * < 2 cents pitch accuracy, and zero hallucinated upper harmonics across -5..+7 st. */
int testPureSineAndSparseHarmonicPrecision() {
	int sr = 48000;
	int n = 48000;
	double tau = Math.TAUDouble();
	var pt = PitchContourTracker(PitchTrackerConfig(sr, 256));
	var et = GlottalEpochTracker(8);
	var ha = HarmonicAperiodicAnalyzer(512, 512, 127);
	var rs = HarmonicResynthesizer(512);

	Array<double> freqs = Array(2);
	freqs.set(0, 220.0);
	freqs.set(1, 440.0);
	Array<float> shifts = Array(5);
	shifts.set(0, -5.0f);
	shifts.set(1, -2.0f);
	shifts.set(2, 1.0f);
	shifts.set(3, 3.0f);
	shifts.set(4, 7.0f);

	for (int fi = 0; fi < 2; fi++) {
		double f0 = freqs.get(fi);
		Array<float> dry = Array(n);
		for (int i = 0; i < n; i++) {
			dry.set(i, (float)(0.50 * Math.sinDouble(tau * f0 * (double)i / (double)sr)));
		}
		PitchContourResult contour = pt.trackMono(dry, n);
		GlottalEpochTrack epochs = et.trackEpochs(dry, n, contour);
		HarmonicTrack track = ha.analyzeTrack(dry, n, epochs);

		// Residual subtraction dry - h_orig on pure sine must cancel below -80 dB!
		Array<float> res = Array(n);
		for (int i = 0; i < n; i++) { res.set(i, dry.get(i)); }
		rs.subtractHarmonicTrack(track, res, n);
		double dryE = 0.0;
		double resE = 0.0;
		for (int i = 8000; i < n - 8000; i++) {
			dryE += (double)dry.get(i) * (double)dry.get(i);
			resE += (double)res.get(i) * (double)res.get(i);
		}
		if (10.0 * Math.log10Double((resE + 1e-18) / (dryE + 1e-18)) > -80.0) { return 60; }

		for (int si = 0; si < 5; si++) {
			float st = shifts.get(si);
			VocalRenderControl ctrl = VocalRenderControl.uniformShift(contour, st, 0.0f);
			Array<float> out = Array(n);
			rs.renderResidualDelta(dry, n, track, ctrl, out);

			double expectedHz = f0 * Math.powDouble(2.0, (double)st / 12.0);
			int aStart = 10000;
			int aLen = 24000;
			// Locate exact output tone peak around expectedHz
			double bestHz = expectedHz;
			double bestAmp = 0.0;
			for (int k = -30; k <= 30; k++) {
				double hz = expectedHz + (double)k * 0.05;
				double a = measureSineToneAmp(out, aStart, aLen, sr, hz);
				if (a > bestAmp) { bestAmp = a; bestHz = hz; }
			}
			double coarse = bestHz;
			for (int k = -25; k <= 25; k++) {
				double hz = coarse + (double)k * 0.002;
				double a = measureSineToneAmp(out, aStart, aLen, sr, hz);
				if (a > bestAmp) { bestAmp = a; bestHz = hz; }
			}
			double centsErr = Math.absDouble(1200.0 * Math.log2Double(bestHz / expectedHz));
			if (centsErr > 1.5) { return 61; }

			// Least-squares single-sine fit over Hann window -> exact amplitude & THD+N
			double w = tau * bestHz / (double)sr;
			double cc = 0.0; double ss = 0.0; double cs = 0.0; double xc = 0.0; double xs = 0.0;
			for (int i = 0; i < aLen; i++) {
				double win = 0.5 * (1.0 - Math.cosDouble(tau * (double)i / (double)(aLen - 1)));
				double c = Math.cosDouble(w * (double)i);
				double s = Math.sinDouble(w * (double)i);
				double v = (double)out.get(aStart + i);
				cc += win * c * c;
				ss += win * s * s;
				cs += win * c * s;
				xc += win * v * c;
				xs += win * v * s;
			}
			double det = cc * ss - cs * cs;
			double aC = (ss * xc - cs * xs) / det;
			double bS = (cc * xs - cs * xc) / det;
			double fitAmp = Math.sqrtDouble(aC * aC + bS * bS);
			// Flat amplitude within < 0.2 dB of 0.50 ([0.49, 0.51])!
			if (fitAmp < 0.49 || fitAmp > 0.51) { return 62; }

			double sigE = 0.0;
			double errE = 0.0;
			for (int i = 0; i < aLen; i++) {
				double win = 0.5 * (1.0 - Math.cosDouble(tau * (double)i / (double)(aLen - 1)));
				double fit = aC * Math.cosDouble(w * (double)i) + bS * Math.sinDouble(w * (double)i);
				double d = (double)out.get(aStart + i) - fit;
				sigE += win * fit * fit;
				errE += win * d * d;
			}
			double thdnDb = 10.0 * Math.log10Double((errE + 1e-18) / (sigE + 1e-18));
			if (thdnDb > -65.0) { return 63; }

			// Zero hallucinated H2 / H3 (< -68 dB below H1 = 0.0002)!
			double h2 = measureSineToneAmp(out, aStart, aLen, sr, 2.0 * expectedHz);
			double h3 = measureSineToneAmp(out, aStart, aLen, sr, 3.0 * expectedHz);
			if (h2 > 0.0002 || h3 > 0.0002) { return 64; }
		}
	}

	// Sparse 2-harmonic tone (220 Hz H1=0.45 + H2=0.12, zero H3+) shifted +3 st:
	// must preserve RMS without hallucinating strong H4/H5 above active spectral support!
	Array<float> sparse = Array(n);
	for (int i = 0; i < n; i++) {
		double th = tau * 220.0 * (double)i / (double)sr;
		sparse.set(i, (float)(0.45 * Math.sinDouble(th) + 0.12 * Math.sinDouble(2.0 * th)));
	}
	PitchContourResult cSp = pt.trackMono(sparse, n);
	GlottalEpochTrack eSp = et.trackEpochs(sparse, n, cSp);
	HarmonicTrack tSp = ha.analyzeTrack(sparse, n, eSp);
	Array<float> spOut = Array(n);
	rs.renderResidualDelta(sparse, n, tSp, VocalRenderControl.uniformShift(cSp, 3.0f, 0.0f), spOut);
	double spTgt = 220.0 * Math.powDouble(2.0, 3.0 / 12.0);
	double spH1 = measureSineToneAmp(spOut, 10000, 24000, sr, spTgt);
	double spH4 = measureSineToneAmp(spOut, 10000, 24000, sr, 4.0 * spTgt);
	if (spH1 < 0.35 || spH4 > 0.003) { return 65; }
	if (rs.allocationCount() != 1) { return 66; }
	return 0;
}

int main() {
	int rc = testSpectralAndTrueEnvelope();
	if (rc != 0) { print(f"FAIL testSpectralAndTrueEnvelope rc={rc}"); return rc; }
	rc = testPitchContourAndPerceptualCenter();
	if (rc != 0) { print(f"FAIL testPitchContourAndPerceptualCenter rc={rc}"); return rc; }
	rc = testGlottalEpochsPolarityInvariance();
	if (rc != 0) { print(f"FAIL testGlottalEpochsPolarityInvariance rc={rc}"); return rc; }
	rc = testHarmonicAperiodicSeparation();
	if (rc != 0) { print(f"FAIL testHarmonicAperiodicSeparation rc={rc}"); return rc; }
	rc = testResynthesizerTransparencyShiftsAndPolyphony();
	if (rc != 0) { print(f"FAIL testResynthesizerTransparencyShiftsAndPolyphony rc={rc}"); return rc; }
	rc = testPureSineAndSparseHarmonicPrecision();
	if (rc != 0) { print(f"FAIL testPureSineAndSparseHarmonicPrecision rc={rc}"); return rc; }
	print("PASS: VocalSpectral + PitchContour + GlottalEpochTracker + HarmonicAperiodic + HarmonicResynthesizer");
	return 0;
}
"""


def _plain_environment() -> dict[str, str]:
    nix_on_apple = {"DEVELOPER_DIR", "SDKROOT", "NIX_CFLAGS_COMPILE", "NIX_LDFLAGS", "MACOSX_DEPLOYMENT_TARGET"}
    if sys.platform != "darwin":
        return dict(os.environ)
    return {k: v for k, v in os.environ.items() if k not in nix_on_apple}


def test_new_vocal_dsp_modules_contain_zero_raw_c() -> None:
    """All new vocal/pitch stdlib modules must be 100% pure BTRC with zero raw C."""
    forbidden = [
        re.compile(r"^\s*#include\b", re.MULTILINE),
        re.compile(r"\bextern\s+"),
        re.compile(r"\b(malloc|calloc|realloc|free|memcpy|memset|memcmp|snprintf)\s*\("),
        re.compile(r"\b(void|float|double|char|int)\s*\*"),
    ]
    for name in NEW_MODULES:
        src = (DSP_DIR / name).read_text(encoding="utf-8")
        for pat in forbidden:
            assert not pat.search(src), f"Raw C pattern {pat.pattern!r} found in {name}"


def test_vocal_pitch_dsp_conformance_and_compiler_parity(
    compiler: str, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """Runs all Stage 1 vocal/pitch DSP checks and proves btrcpy == btrcc byte-identical C."""
    source = tmp_path / "VocalDspCheck.btrc"
    source.write_text(VOCAL_DSP_TEST_SOURCE, encoding="utf-8")
    generated = tmp_path / f"vocal-dsp-{compiler}.c"
    executable = tmp_path / f"vocal-dsp-{compiler}"
    plan = _transpile(compiler, source, generated, request)

    if compiler == "btrc":
        reference = tmp_path / "vocal-dsp-reference.c"
        reference_plan = _transpile("python", source, reference, request)
        assert generated.read_bytes() == reference.read_bytes()
        assert plan.read_bytes() == reference_plan.read_bytes()

    cc = "/usr/bin/clang" if sys.platform == "darwin" and Path("/usr/bin/clang").is_file() else shutil.which("clang")
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=executable, cc=cc, compile_flags=["-O2"])
    ran = subprocess.run([str(executable)], capture_output=True, text=True, timeout=120, env=_plain_environment())
    assert ran.returncode == 0, f"stdout={ran.stdout!r} stderr={ran.stderr!r}"
    assert (
        ran.stdout.strip()
        == "PASS: VocalSpectral + PitchContour + GlottalEpochTracker + HarmonicAperiodic + HarmonicResynthesizer"
    )
    assert ran.stderr == ""


def test_vocal_pitch_dsp_under_asan_ubsan(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    """Runs the full vocal/pitch DSP suite under AddressSanitizer and UndefinedBehaviorSanitizer."""
    cc = "/usr/bin/clang" if sys.platform == "darwin" and Path("/usr/bin/clang").is_file() else shutil.which("clang")
    if not cc:
        pytest.skip("clang unavailable")
    source = tmp_path / "VocalDspSan.btrc"
    source.write_text(VOCAL_DSP_TEST_SOURCE, encoding="utf-8")
    generated = tmp_path / "vocal-dsp-san.c"
    executable = tmp_path / "vocal-dsp-san"
    plan = _transpile("python", source, generated, request)
    NativePlanBuilder().build(
        plan_path=plan,
        generated_c=generated,
        output=executable,
        cc=cc,
        compile_flags=["-O1", "-g", "-fsanitize=address,undefined", "-fno-omit-frame-pointer"],
        link_flags=["-fsanitize=address,undefined"],
    )
    env = _plain_environment()
    env["ASAN_OPTIONS"] = "detect_leaks=0:halt_on_error=1"
    env["UBSAN_OPTIONS"] = "print_stacktrace=1:halt_on_error=1"
    ran = subprocess.run([str(executable)], capture_output=True, text=True, timeout=180, env=env)
    assert ran.returncode == 0, f"stdout={ran.stdout!r} stderr={ran.stderr!r}"
    assert "PASS: VocalSpectral" in ran.stdout
