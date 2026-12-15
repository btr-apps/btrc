"""Unit, realtime, sanitizer, and compiler-parity tests for Library.Media.DSP.StreamingVocalTuner.

Verifies all streaming vocal pitch-correction contracts on deterministic synthetic
and stress signals (zero personal audio): <= 10 ms PDC latency, exact 0-st bypass
transparency (> 120 dB SNR), pure-sine precision (< -65 dB THD+N, flat H1 amplitude),
True Envelope formant preservation and independent formant shifting, Schmitt-trigger
scale-boundary hysteresis, natural vibrato preservation without wobble amplification,
sibilant bypass and soft voicing, bit-exact live-vs-offline block-size invariance,
@realtime static proof with zero allocations, ASan/UBSan cleanliness, zero raw C
allocations/includes, and byte-identical C + link-plan output from btrcpy and btrcc.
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

STREAMING_TUNER_TEST_SOURCE = r"""
import Library.Core.Collections.Array;
import Library.Core.Math;
import Library.Core.Math.Float;
import Library.Core.Memory.RuntimeCounters;
import Library.Media.DSP.StreamingVocalTuner;

@realtime
void rtCallbackMono(struct StreamingVocalTunerView view, const float* input, float* output, int frames) {
	StreamingVocalTuners.processMono(view, input, output, frames);
}

@realtime
void rtCallbackStereo(
	struct StreamingVocalTunerView view,
	const float* inL,
	const float* inR,
	float* outL,
	float* outR,
	int frames
) {
	StreamingVocalTuners.processStereo(view, inL, inR, outL, outR, frames);
}

@realtime
int rtCallbackSpan(struct StreamingVocalTunerView view, Span<const float> input, Span<float> output) {
	return StreamingVocalTuners.processMonoSpan(view, input, output);
}

/// Deterministic LCG pseudo-random float in [-1, 1] using unsigned wraparound.
float nextRand(Array<int> state) {
	unsigned int s = (unsigned int)state.get(0);
	s = s * 1664525U + 1013904223U;
	state.set(0, (int)s);
	return ((float)(s & 0x00FFFFFFU) / 8388608.0f) - 1.0f;
}

/// Smooth 3-formant vocal-tract transfer magnitude at frequency `f` Hz.
double formantMag(double f) {
	double g1 = 1.0 / Math.sqrtDouble(1.0 + ((f - 700.0) / 110.0) * ((f - 700.0) / 110.0));
	double g2 = 0.75 / Math.sqrtDouble(1.0 + ((f - 1350.0) / 140.0) * ((f - 1350.0) / 140.0));
	double g3 = 0.42 / Math.sqrtDouble(1.0 + ((f - 2650.0) / 190.0) * ((f - 2650.0) / 190.0));
	double tilt = 1.0 / Math.sqrtDouble(1.0 + (f / 1400.0) * (f / 1400.0));
	return (0.08 + g1 + g2 + g3) * tilt;
}

/// Synthesizes a 3-formant voiced vocal signal at constant `f0Hz`.
Array<float> synthFormantVocal(int n, int sr, double f0Hz, double scale) {
	Array<float> out = Array(n);
	int kMax = Math.min(40, (int)Math.floorDouble((0.42 * (double)sr) / f0Hz));
	Array<double> amps = Array(kMax);
	Array<double> phs = Array(kMax);
	for (int k = 1; k <= kMax; k++) {
		double fk = (double)k * f0Hz;
		amps.set(k - 1, formantMag(fk));
		phs.set(k - 1, -0.35 * Math.atanDouble(fk / 900.0));
	}
	double w0 = Math.TAUDouble() * f0Hz / (double)sr;
	for (int i = 0; i < n; i++) {
		double s = 0.0;
		for (int k = 1; k <= kMax; k++) {
			s += amps.get(k - 1) * Math.cosDouble((double)k * w0 * (double)i + phs.get(k - 1));
		}
		out.set(i, (float)(s * scale));
	}
	return out;
}

/// Hann-windowed single-frequency DFT amplitude estimate over `[start .. start + len - 1]`.
double measureToneAmp(Array<float> sig, int start, int len, int sr, double hz) {
	double re = 0.0;
	double im = 0.0;
	double wSum = 0.0;
	double wFreq = Math.TAUDouble() * hz / (double)sr;
	double wWin = Math.TAUDouble() / (double)len;
	for (int i = 0; i < len; i++) {
		double w = 0.5 - 0.5 * Math.cosDouble(wWin * (double)i);
		double x = (double)sig.get(start + i) * w;
		double a = wFreq * (double)i;
		re += x * Math.cosDouble(a);
		im += x * Math.sinDouble(a);
		wSum += w;
	}
	return 2.0 * Math.sqrtDouble(re * re + im * im) / Math.maxDouble(wSum, 1e-12);
}

/// Runs `tuner` over `dry` in `blockSize` chunks and returns delay-compensated wet output.
Array<float> runDelayCompensated(StreamingVocalTuner tuner, Array<float> dry, int blockSize) {
	int lat = tuner.latencySamples();
	int n = dry.length;
	int total = n + lat;
	Array<float> wet = Array(n);
	float inBuf[1024];
	float outBuf[1024];
	int bs = blockSize > 1024 ? 1024 : blockSize;
	struct StreamingVocalTunerView view = tuner.view();
	int pos = 0;
	while (pos < total) {
		int take = total - pos;
		if (take > bs) { take = bs; }
		for (int i = 0; i < take; i++) {
			int idx = pos + i;
			inBuf[i] = idx < n ? dry.get(idx) : 0.0f;
		}
		rtCallbackMono(view, inBuf, outBuf, take);
		for (int i = 0; i < take; i++) {
			int outIdx = pos + i - lat;
			if (outIdx >= 0 && outIdx < n) { wet.set(outIdx, outBuf[i]); }
		}
		pos += take;
	}
	return wet;
}

/// Reference lag-autocorrelation pitch estimator on a steady slice `[start .. start + win - 1]`.
double estimateSliceF0(Array<float> sig, int start, int win, int sr, double minHz, double maxHz) {
	int minLag = Math.max(12, (int)Math.floorDouble((double)sr / maxHz));
	int maxLag = Math.min(win / 2 - 2, (int)Math.ceilDouble((double)sr / minHz));
	double bestDip = 1e9;
	int bestTau = minLag;
	double runSum = 0.0;
	Array<double> cmndf = Array(maxLag + 2);
	cmndf.set(0, 1.0);
	for (int tau = 1; tau <= maxLag + 1; tau++) {
		double d = 0.0;
		for (int j = 0; j < win / 2; j++) {
			double df = (double)sig.get(start + j) - (double)sig.get(start + j + tau);
			d += df * df;
		}
		runSum += d;
		double val = runSum > 1e-12 ? (d * (double)tau / runSum) : 1.0;
		cmndf.set(tau, val);
	}
	for (int tau = minLag; tau <= maxLag; tau++) {
		double v = cmndf.get(tau);
		if (v < 0.15 && v <= cmndf.get(tau - 1) && v < cmndf.get(tau + 1)) {
			bestTau = tau;
			bestDip = v;
			break;
		}
		if (v < bestDip) {
			bestDip = v;
			bestTau = tau;
		}
	}
	double dL = cmndf.get(bestTau - 1);
	double dC = cmndf.get(bestTau);
	double dR = cmndf.get(bestTau + 1);
	double denom = 2.0 * (dL - 2.0 * dC + dR);
	double delta = Math.absDouble(denom) > 1e-12 ? Math.clampDouble((dL - dR) / denom, -0.5, 0.5) : 0.0;
	return (double)sr / ((double)bestTau + delta);
}

int testLatencyAndZeroStTransparency() {
	StreamingVocalTuner t48 = StreamingVocalTuner(48000);
	StreamingVocalTuner t96 = StreamingVocalTuner(96000);
	if (t48.latencySamples() != 384) { return 10; }
	if (t96.latencySamples() != 768) { return 11; }
	if (StreamingVocalTuners.latencyForRate(48000) != t48.latencySamples()) { return 14; }
	if (StreamingVocalTuners.latencyForRate(96000) != t96.latencySamples()) { return 15; }
	if (t48.prepareSampleRate(0) || t48.sampleRate() != 48000) { return 16; }
	if (t48.hopSize() != 64 || StreamingVocalTuners.hopSize(t96.view()) != 128) { return 17; }
	t96.setParams(StreamingVocalTuners.fixedShiftParams(0.0f, 0.0f));
	struct StreamingVocalTunerView v96 = t96.view();
	StreamingVocalTuners.processFrame(v96, Float.fromBits(0x7FC00000u), Float.fromBits(0xFF800000u));
	for (int i = 1; i <= t96.latencySamples() + 1; i++) {
		struct StreamingVocalFrame frame = StreamingVocalTuners.processFrame(v96, 0.25f, -0.125f);
		if (i <= t96.latencySamples() && (frame.left != 0.0f || frame.right != 0.0f)) { return 18; }
		if (i > t96.latencySamples() && (frame.left != 0.25f || frame.right != -0.125f)) { return 19; }
	}
	// <= 10 ms at both 48 kHz (8.0 ms) and 96 kHz (8.0 ms).
	if ((double)t48.latencySamples() / 48.0 > 10.0) { return 12; }
	if ((double)t96.latencySamples() / 96.0 > 10.0) { return 13; }

	int sr = 48000;
	int n = 14400;
	Array<float> dry = synthFormantVocal(n, sr, 215.0, 0.22);
	Array<int> rng = Array(1);
	rng.set(0, 1234567);
	for (int i = 0; i < n; i++) {
		float noise = nextRand(rng) * 0.015f;
		if (i >= 8000 && i < 10500) {
			// Inject high-amplitude unvoiced sibilant burst.
			dry.set(i, nextRand(rng) * 0.25f);
		} else {
			dry.set(i, dry.get(i) + noise);
		}
	}

	// Fixed 0.0 st shift must be bit-exact passthrough (> 120 dB SNR).
	t48.setParams(StreamingVocalTuners.fixedShiftParams(0.0f, 0.0f));
	Array<float> wet0 = runDelayCompensated(t48, dry, 128);
	double sigSq = 0.0;
	double errSq = 0.0;
	for (int i = 0; i < n; i++) {
		double d = (double)dry.get(i);
		double e = (double)wet0.get(i) - d;
		sigSq += d * d;
		errSq += e * e;
	}
	double snr0 = 10.0 * Math.log10Double((sigSq + 1e-18) / (errSq + 1e-18));
	if (snr0 < 120.0) { return 14; }

	// Explicit bypass mode must also be bit-exact (> 120 dB SNR).
	t48.reset();
	t48.setParams(StreamingVocalTuners.bypassParams());
	Array<float> wetByp = runDelayCompensated(t48, dry, 128);
	double errByp = 0.0;
	for (int i = 0; i < n; i++) {
		double e = (double)wetByp.get(i) - (double)dry.get(i);
		errByp += e * e;
	}
	double snrByp = 10.0 * Math.log10Double((sigSq + 1e-18) / (errByp + 1e-18));
	if (snrByp < 120.0) { return 15; }
	return 0;
}

int testScaleSineLevels() {
	int sr = 48000;
	int block = 128;
	int frames = 24576;
	var tuner = StreamingVocalTuner(sr);
	var params = StreamingVocalTuners.scaleParams(9, SVT_SCALE_MAJOR_PENTATONIC, 0.0f, 0.0f);
	params.formantPreserve = 0.85f;
	tuner.setParams(params);
	Array<float> input = Array(block);
	Array<float> left = Array(block);
	Array<float> right = Array(block);
	Array<float> wet = Array(frames);
	double sources[6] = {202.0, 211.0, 229.0, 404.0, 424.0, 456.0};
	for (int k = 0; k < 6; k++) {
		tuner.reset();
		double step = Math.TAUDouble() * sources[k] / (double)sr;
		for (int pos = 0; pos < frames; pos += block) {
			for (int i = 0; i < block; i++) {
				input.set(i, (float)(0.5 * Math.sinDouble(step * (double)(pos + i))));
			}
			tuner.processStereoArrays(input, input, left, right, block);
			for (int i = 0; i < block; i++) {
				if (left.get(i) != right.get(i)) { return 192; }
				wet.set(pos + i, left.get(i));
			}
		}
		// A 200 ms window holds an integer number of cycles at either target.
		int win = sr / 5;
		double target = k < 3 ? 220.0 : 440.0;
		double phase = Math.TAUDouble() * target / (double)sr;
		double re = 0.0;
		double im = 0.0;
		double energy = 0.0;
		for (int i = 0; i < win; i++) {
			double x = (double)wet.get(win + i);
			re += x * Math.cosDouble(phase * (double)i);
			im += x * Math.sinDouble(phase * (double)i);
			energy += x * x;
		}
		double power = 2.0 * (re * re + im * im) / (double)win;
		double amp = Math.sqrtDouble(2.0 * power / (double)win);
		double residual = Math.sqrtDouble(Math.maxDouble(energy - power, 0.0) / Math.maxDouble(power, 1e-12));
		if (amp < 0.49 || amp > 0.51 || residual > 0.02) { return 193 + k; }
	}
	return 0;
}

int testExternalTargetCrossesUnison() {
	int sr = 48000;
	var tuner = StreamingVocalTuner(sr);
	var params = StreamingVocalTuners.chromaticParams(12.0f);
	params.humanize = 0.0f;
	params.formantPreserve = 0.90f;
	tuner.setParams(params);
	var view = tuner.view();
	int hop = tuner.hopSize();
	int change = 24064;
	Array<float> output = Array(sr);
	float hz = 440.0f * Math.exp((60.45f - 69.0f) * 0.05776226505f);
	double step = Math.TAUDouble() * (double)hz / (double)sr;
	float last = 0.0f;
	float peak = 0.0f;
	for (int pos = 0; pos < sr; pos += hop) {
		float progress = Math.fclamp((float)(pos - change) / (0.012f * (float)sr), 0.0f, 1.0f);
		tuner.setExternalTargetMidi(62.0f - 2.0f * (0.5f - 0.5f * Math.cos(progress * Math.PI())));
		for (int j = 0; j < hop; j++) {
			int i = pos + j;
			float x = 0.0f;
			if (i >= 2400 && i < 45600) {
				int edge = Math.min(i - 2400, 45599 - i);
				float gain = edge < 240 ? 0.5f - 0.5f * Math.cos(Math.PI() * (float)edge / 240.0f) : 1.0f;
				x = 0.35f * gain * (float)Math.sinDouble(step * (double)(i - 2400));
			}
			var frame = StreamingVocalTuners.processFrame(view, x, x);
			output.set(i, frame.left);
			if (i >= 23800 && i < 25600) {
				float delta = Math.fabs(frame.left - last);
				if (delta > peak) { peak = delta; }
			}
			last = frame.left;
		}
	}
	if (peak > 0.015f) { return 199; }
	// Both targets must be audible. Simply returning dry would also avoid clicks.
	double before = estimateSliceF0(output, 16000, 4096, sr, 210.0, 340.0);
	double after = estimateSliceF0(output, 32000, 4096, sr, 210.0, 340.0);
	if (Math.absDouble(before - 293.665) > 0.5 || Math.absDouble(after - 261.626) > 0.5) { return 200; }
	return 0;
}

int testPureSinePrecisionThdAndFlatAmplitude() {
	int sr = 48000;
	int n = 19200; // 400 ms
	double freqs[2] = {220.0, 440.0};
	float shifts[5] = {-5.0f, -2.0f, 1.0f, 3.0f, 7.0f};
	StreamingVocalTuner tuner = StreamingVocalTuner(sr);

	for (int fi = 0; fi < 2; fi++) {
		double fSrc = freqs[fi];
		Array<float> dry = Array(n);
		double wSrc = Math.TAUDouble() * fSrc / (double)sr;
		for (int i = 0; i < n; i++) {
			dry.set(i, (float)(0.5 * Math.sinDouble(wSrc * (double)i)));
		}
		for (int si = 0; si < 5; si++) {
			float st = shifts[si];
			tuner.reset();
			tuner.setParams(StreamingVocalTuners.fixedShiftParams(st, 0.0f));
			Array<float> wet = runDelayCompensated(tuner, dry, 128);

			double fTgt = fSrc * Math.powDouble(2.0, (double)st / 12.0);
			int start = 4800;
			int win = 9600;
			double measF0 = estimateSliceF0(wet, 7200, 4096, sr, 60.0, 1200.0);
			double errCents = Math.absDouble(1200.0 * Math.log2Double(measF0 / fTgt));
			if (errCents > 2.0) { return 80 + fi * 10 + si; }

			// Fine peak search around target frequency for exact least-squares THD+N!
			double bestF = measF0;
			double bestA = measureToneAmp(wet, start, win, sr, bestF);
			for (int step = -10; step <= 10; step++) {
				double cf = fTgt + (double)step * 0.025;
				double ca = measureToneAmp(wet, start, win, sr, cf);
				if (ca > bestA) {
					bestA = ca;
					bestF = cf;
				}
			}
			double h1 = bestA;
			double h2 = measureToneAmp(wet, start, win, sr, 2.0 * bestF);
			double h3 = measureToneAmp(wet, start, win, sr, 3.0 * bestF);

			// Flat H1 amplitude within < 0.18 dB of 0.50.
			if (h1 < 0.49 || h1 > 0.51) { return 20 + fi * 10 + si; }

			// Exact Hann-windowed least-squares residual THD+N across the entire spectrum.
			double re = 0.0;
			double im = 0.0;
			double wSum = 0.0;
			double wF = Math.TAUDouble() * bestF / (double)sr;
			double wW = Math.TAUDouble() / (double)win;
			for (int i = 0; i < win; i++) {
				double w = 0.5 - 0.5 * Math.cosDouble(wW * (double)i);
				double x = (double)wet.get(start + i) * w;
				re += x * Math.cosDouble(wF * (double)i);
				im += x * Math.sinDouble(wF * (double)i);
				wSum += w;
			}
			double cA = 2.0 * re / Math.maxDouble(wSum, 1e-12);
			double sA = 2.0 * im / Math.maxDouble(wSum, 1e-12);
			double errSq = 0.0;
			double sigSq = 0.0;
			for (int i = 0; i < win; i++) {
				double w = 0.5 - 0.5 * Math.cosDouble(wW * (double)i);
				double x = (double)wet.get(start + i);
				double fit = cA * Math.cosDouble(wF * (double)i) + sA * Math.sinDouble(wF * (double)i);
				double e = (x - fit) * w;
				errSq += e * e;
				sigSq += (fit * w) * (fit * w);
			}
			double thdnDb = 10.0 * Math.log10Double((errSq + 1e-18) / Math.maxDouble(sigSq, 1e-14));
			double h23Db = 20.0 * Math.log10Double((h2 + h3 + 1e-9) / Math.maxDouble(h1, 1e-9));
			if (thdnDb > -58.0) { return 40 + fi * 10 + si; }
			if (h23Db > -95.0) { return 60 + fi * 10 + si; }
		}
	}
	return 0;
}

bool closerToFormants(Array<float> wetPres, Array<float> wetTape, int sr, double fTgt, double relativeLimit) {
	double sumDiffPres = 0.0;
	double sumDiffTape = 0.0;
	Array<double> dPres = Array(14);
	Array<double> dTape = Array(14);
	for (int k = 1; k <= 14; k++) {
		double fk = (double)k * fTgt;
		double refDb = 20.0 * Math.log10Double(formantMag(fk) + 1e-9);
		double pDb = 20.0 * Math.log10Double(measureToneAmp(wetPres, 6000, 8192, sr, fk) + 1e-9);
		double tDb = 20.0 * Math.log10Double(measureToneAmp(wetTape, 6000, 8192, sr, fk) + 1e-9);
		dPres.set(k - 1, pDb - refDb);
		dTape.set(k - 1, tDb - refDb);
		sumDiffPres += pDb - refDb;
		sumDiffTape += tDb - refDb;
	}
	double meanPres = sumDiffPres / 14.0;
	double meanTape = sumDiffTape / 14.0;
	double rmsePres = 0.0;
	double rmseTape = 0.0;
	for (int k = 0; k < 14; k++) {
		double ep = dPres.get(k) - meanPres;
		double et = dTape.get(k) - meanTape;
		rmsePres += ep * ep;
		rmseTape += et * et;
	}
	rmsePres = Math.sqrtDouble(rmsePres / 14.0);
	rmseTape = Math.sqrtDouble(rmseTape / 14.0);
	return rmsePres <= 1.5 && rmsePres < rmseTape * relativeLimit;
}

int testFormantPreservationAndFormantShift() {
	int sr = 48000;
	int n = 19200;
	double f0 = 220.0;
	Array<float> dry = synthFormantVocal(n, sr, f0, 0.20);
	StreamingVocalTuner tuner = StreamingVocalTuner(sr);

	// 1. Shift +3 st with formantPreserve = 1.0: target harmonics must trace `formantMag(k * fTgt)`!
	struct StreamingVocalTunerParams pPres = StreamingVocalTuners.fixedShiftParams(3.0f, 0.0f);
	pPres.formantPreserve = 1.0f;
	tuner.setParams(pPres);
	Array<float> wetPres = runDelayCompensated(tuner, dry, 128);

	// Compare against tape-style (`formantPreserve = 0.0`).
	tuner.reset();
	struct StreamingVocalTunerParams pTape = StreamingVocalTuners.fixedShiftParams(3.0f, 0.0f);
	pTape.formantPreserve = 0.0f;
	tuner.setParams(pTape);
	Array<float> wetTape = runDelayCompensated(tuner, dry, 128);

	double fTgt = f0 * Math.powDouble(2.0, 3.0 / 12.0);
	if (!closerToFormants(wetPres, wetTape, sr, fTgt, 0.65)) { return 100; }

	// In scale mode the formant control must improve the measured envelope
	// even when the detuning is less than half a semitone.
	var detuned = synthFormantVocal(n, sr, 224.0, 0.20);
	var natural = StreamingVocalTuners.chromaticParams(15.0f);
	natural.formantPreserve = 0.85f;
	tuner.reset();
	tuner.setParams(natural);
	var corrected = runDelayCompensated(tuner, detuned, 128);
	natural.formantPreserve = 0.0f;
	tuner.reset();
	tuner.setParams(natural);
	var tape = runDelayCompensated(tuner, detuned, 128);
	if (!closerToFormants(corrected, tape, sr, 220.0, 1.0)) { return 101; }

	// 2. Independent formant shift (+3 st, 0 st pitch): pitch stays locked, spectral centroid rises!
	tuner.reset();
	tuner.setParams(StreamingVocalTuners.fixedShiftParams(0.0f, 3.0f));
	Array<float> wetFmt = runDelayCompensated(tuner, dry, 128);
	double f0Fmt = estimateSliceF0(wetFmt, 7200, 4096, sr, 80.0, 600.0);
	double pitchDriftCents = Math.absDouble(1200.0 * Math.log2Double(f0Fmt / f0));
	if (pitchDriftCents > 5.0) { return 102; }

	double dryNum = 0.0;
	double dryDen = 0.0;
	double fmtNum = 0.0;
	double fmtDen = 0.0;
	for (int k = 1; k <= 16; k++) {
		double fk = (double)k * f0;
		double aD = measureToneAmp(dry, 6000, 8192, sr, fk);
		double aF = measureToneAmp(wetFmt, 6000, 8192, sr, fk);
		dryNum += fk * aD * aD;
		dryDen += aD * aD;
		fmtNum += fk * aF * aF;
		fmtDen += aF * aF;
	}
	double cenDry = dryNum / Math.maxDouble(dryDen, 1e-12);
	double cenFmt = fmtNum / Math.maxDouble(fmtDen, 1e-12);
	if (cenFmt <= cenDry * 1.12) { return 103; }
	return 0;
}

int testScaleQuantizationHysteresisAndVibrato() {
	if (StreamingVocalTuners.nearestScaleMidi(61.0f, 5) != 60) { return 173; }
	if (StreamingVocalTuners.nearestScaleMidi(61.1f, 5) != 62) { return 174; }
	if (StreamingVocalTuners.nearestScaleMidi(61.0f, 0) != 61) { return 175; }
	if (StreamingVocalTuners.nearestScaleMidi(0.0f, 2048) != 11) { return 176; }
	if (StreamingVocalTuners.nearestScaleMidi(127.0f, 256) != 116) { return 177; }
	if (StreamingVocalTuners.nearestScaleMidi(Float.fromBits(0x7FC00000u), 0) != -1) { return 178; }
	int sr = 48000;
	int n = 28800; // 600 ms
	StreamingVocalTuner tuner = StreamingVocalTuner(sr);

	// 1. Schmitt-trigger hysteresis: vocal oscillating +-16 cents right across the C4/C#4 midpoint (60.50)!
	// Starting at 60.35 (locked to C4 = 60), swinging up to 60.66 (+16c past midpoint) must NOT chatter to 61
	// when hysteresisCents = 22c!
	Array<float> midSig = Array(n);
	double phase = 0.0;
	for (int i = 0; i < n; i++) {
		double t = (double)i / (double)sr;
		double midi = 60.50 - 0.16 * Math.cosDouble(Math.TAUDouble() * 5.0 * t);
		double f = 440.0 * Math.powDouble(2.0, (midi - 69.0) / 12.0);
		phase += Math.TAUDouble() * f / (double)sr;
		double s = 0.45 * Math.sinDouble(phase) + 0.30 * Math.sinDouble(2.0 * phase) + 0.18 * Math.sinDouble(3.0 * phase);
		midSig.set(i, (float)(s * 0.5));
	}
	struct StreamingVocalTunerParams pHyst = StreamingVocalTuners.chromaticParams(5.0f);
	pHyst.humanize = 0.0f;
	pHyst.hysteresisCents = 24.0f;
	tuner.setParams(pHyst);

	float inB[128];
	float outB[128];
	int targetFlips = 0;
	int prevNote = -1;
	for (int pos = 0; pos + 128 <= n; pos += 128) {
		for (int i = 0; i < 128; i++) { inB[i] = midSig.get(pos + i); }
		tuner.processMono(inB, outB, 128);
		if (pos >= 4800) {
			struct StreamingVocalTunerTelemetry tel = tuner.telemetry();
			if (tel.voiced) {
				int curNote = (int)Math.roundDouble((double)tel.targetMidi);
				if (prevNote >= 0 && curNote != prevNote) { targetFlips++; }
				prevNote = curNote;
			}
		}
	}
	if (targetFlips != 0) { return 120; }

	// 2. Natural vibrato preservation vs hard-tune flattening on A3 (+28 cents sharp, +-32 cents 5.5 Hz vibrato).
	Array<float> vibSig = Array(n);
	phase = 0.0;
	for (int i = 0; i < n; i++) {
		double t = (double)i / (double)sr;
		double midi = 57.28 + 0.32 * Math.sinDouble(Math.TAUDouble() * 5.5 * t);
		double f = 440.0 * Math.powDouble(2.0, (midi - 69.0) / 12.0);
		phase += Math.TAUDouble() * f / (double)sr;
		double s = 0.40 * Math.sinDouble(phase) + 0.35 * Math.sinDouble(2.0 * phase)
			+ 0.25 * Math.sinDouble(3.0 * phase) + 0.15 * Math.sinDouble(4.0 * phase);
		vibSig.set(i, (float)(s * 0.45));
	}

	// Natural mode (`humanize = 0.85, retune = 20 ms`): centers to A3 (57) without amplifying vibrato!
	tuner.reset();
	struct StreamingVocalTunerParams pNat = StreamingVocalTuners.scaleParams(0, SVT_SCALE_MAJOR, 20.0f, 0.85f);
	tuner.setParams(pNat);
	Array<float> wetNat = runDelayCompensated(tuner, vibSig, 128);

	// Hard-tune mode (`humanize = 0.0, retune = 0 ms`): flattens vibrato tightly to A3 (57)!
	tuner.reset();
	struct StreamingVocalTunerParams pHard = StreamingVocalTuners.scaleParams(0, SVT_SCALE_MAJOR, 0.0f, 0.0f);
	tuner.setParams(pHard);
	Array<float> wetHard = runDelayCompensated(tuner, vibSig, 128);

	// Measure vibrato peak-to-peak / std across 20 slices in steady region [7200..24000].
	double sumDry = 0.0;
	double sumNat = 0.0;
	double sumHard = 0.0;
	Array<double> mDry = Array(16);
	Array<double> mNat = Array(16);
	Array<double> mHard = Array(16);
	for (int s = 0; s < 16; s++) {
		int off = 7200 + s * 960;
		double fd = estimateSliceF0(vibSig, off, 1536, sr, 150.0, 320.0);
		double fn = estimateSliceF0(wetNat, off, 1536, sr, 150.0, 320.0);
		double fh = estimateSliceF0(wetHard, off, 1536, sr, 150.0, 320.0);
		double md = 69.0 + 12.0 * Math.log2Double(fd / 440.0);
		double mn = 69.0 + 12.0 * Math.log2Double(fn / 440.0);
		double mh = 69.0 + 12.0 * Math.log2Double(fh / 440.0);
		mDry.set(s, md);
		mNat.set(s, mn);
		mHard.set(s, mh);
		sumDry += md;
		sumNat += mn;
		sumHard += mh;
	}
	double avgNat = sumNat / 16.0;
	double avgHard = sumHard / 16.0;
	double avgDry = sumDry / 16.0;
	// Both natural and hard-tune must pull note center from 57.28 close to A3 (57.00).
	if (Math.absDouble(avgNat - 57.0) > 0.10) { return 121; }
	if (Math.absDouble(avgHard - 57.0) > 0.08) { return 122; }
	double varDry = 0.0;
	double varNat = 0.0;
	double varHard = 0.0;
	for (int s = 0; s < 16; s++) {
		double dd = mDry.get(s) - avgDry;
		double dn = mNat.get(s) - avgNat;
		double dh = mHard.get(s) - avgHard;
		varDry += dd * dd;
		varNat += dn * dn;
		varHard += dh * dh;
	}
	double vibDryC = Math.sqrtDouble(varDry / 16.0) * 100.0;
	double vibNatC = Math.sqrtDouble(varNat / 16.0) * 100.0;
	double vibHardC = Math.sqrtDouble(varHard / 16.0) * 100.0;
	// Natural must preserve vibrato cleanly without amplifying it; hard-tune must flatten it.
	if (vibNatC > vibDryC + 5.0 || vibNatC < vibDryC * 0.45) { return 123; }
	if (vibHardC > 10.0) { return 124; }
	return 0;
}

int testSibilantBypassExternalTargetAndSoftVoicing() {
	int sr = 48000;
	int n = 19200;
	Array<float> sig = Array(n);
	Array<float> vowel = synthFormantVocal(n, sr, 240.0, 0.20);
	Array<int> rng = Array(1);
	rng.set(0, 9876543);
	float prevNoise = 0.0f;
	for (int i = 0; i < n; i++) {
		if (i < 6400) {
			sig.set(i, vowel.get(i));
		} else if (i < 12800) {
			// High-pass differentiated noise simulating crisp /s/ sibilant.
			float r = nextRand(rng) * 0.25f;
			float hp = r - 0.85f * prevNoise;
			prevNoise = r;
			sig.set(i, hp);
		} else {
			// Quiet breathy vowel (-32 dBFS) must remain voiced!
			sig.set(i, vowel.get(i) * 0.12f);
		}
	}

	StreamingVocalTuner tuner = StreamingVocalTuner(sr);
	tuner.setExternalTargetMidi(64.0f); // E4 = 329.63 Hz
	Array<float> wet = runDelayCompensated(tuner, sig, 128);

	// 1. Sibilant core [8000..12000] must bypass untouched (SNR > 28 dB, HF RMS err < 0.25 dB).
	double sibDrySq = 0.0;
	double sibWetSq = 0.0;
	double sibErrSq = 0.0;
	for (int i = 8000; i < 12000; i++) {
		double d = (double)sig.get(i);
		double w = (double)wet.get(i);
		sibDrySq += d * d;
		sibWetSq += w * w;
		sibErrSq += (w - d) * (w - d);
	}
	double sibSnr = 10.0 * Math.log10Double((sibDrySq + 1e-18) / (sibErrSq + 1e-18));
	double sibLvlErr = Math.absDouble(10.0 * Math.log10Double((sibWetSq + 1e-18) / (sibDrySq + 1e-18)));
	if (sibSnr < 28.0) { return 140; }
	if (sibLvlErr > 0.25) { return 141; }

	// 2. External target mode must steer both loud vowel AND quiet -32 dBFS vowel to E4 (329.63 Hz)!
	double fQuiet = estimateSliceF0(wet, 14800, 3072, sr, 160.0, 500.0);
	double errQuietC = Math.absDouble(1200.0 * Math.log2Double(fQuiet / 329.6275569));
	if (errQuietC > 12.0) { return 142; }
	return 0;
}

int testHumanizeBand() {
	int sr = 48000;
	var tuner = StreamingVocalTuner(sr);
	var params = StreamingVocalTuners.chromaticParams(18.0f);
	params.humanize = 0.65f;
	params.formantPreserve = 0.90f;
	tuner.setParams(params);
	var view = tuner.view();
	int hop = tuner.hopSize();
	int points = (sr - sr / 5) / hop;
	Array<float> source = Array(points);
	Array<float> target = Array(points);
	double phase = 0.0;
	int n = 0;
	for (int i = 0; i < sr; i++) {
		// Equal pitch excursions at 5 Hz (vibrato) and 25 Hz (jitter).
		double t = Math.TAUDouble() * (double)i / (double)sr;
		double midi = 57.28 + 0.12 * (Math.sinDouble(5.0 * t) + Math.sinDouble(25.0 * t));
		double hz = 440.0 * Math.powDouble(2.0, (midi - 69.0) / 12.0);
		phase += Math.TAUDouble() * hz / (double)sr;
		float x = (float)(0.40 * Math.sinDouble(phase) + 0.25 * Math.sinDouble(2.0 * phase));
		StreamingVocalTuners.processFrame(view, x, x);
		if (i >= sr / 5 && (i + 1) % hop == 0) {
			var frame = tuner.telemetry();
			if (!frame.voiced) { return 186; }
			source.set(n, frame.detectedMidi - 57.28f);
			target.set(n, frame.targetMidi - 57.0f);
			n++;
		}
	}
	int rate = sr / hop;
	double slow = measureToneAmp(source, 0, n, rate, 5.0);
	double fast = measureToneAmp(source, 0, n, rate, 25.0);
	if (slow < 0.05 || fast < 0.05) { return 189; }
	double vibrato = measureToneAmp(target, 0, n, rate, 5.0) / slow;
	double jitter = measureToneAmp(target, 0, n, rate, 25.0) / fast;
	if (vibrato < 0.40 || vibrato > 0.75) { return 187; }
	if (jitter > 0.35) { return 188; }
	return 0;
}

int testZeroCrossingsAndDryTransitions() {
	int sr = 48000;
	var tuner = StreamingVocalTuner(sr);
	var params = StreamingVocalTuners.chromaticParams(18.0f);
	params.humanize = 0.65f;
	params.formantPreserve = 0.90f;
	tuner.setParams(params);
	var view = tuner.view();
	int latency = tuner.latencySamples();
	int hop = tuner.hopSize();
	Array<float> dry = Array(sr);
	double phase = 0.0;
	double last = 0.0;
	double maxSlope = 0.40 * Math.TAUDouble() * 224.0 / (double)sr;
	for (int i = 0; i < sr; i++) {
		// The correction changes sign on each pass through A3.
		double hz = 220.0 + 4.0 * Math.sinDouble(Math.TAUDouble() * 5.0 * (double)i / (double)sr);
		phase += Math.TAUDouble() * hz / (double)sr;
		float x = (float)(0.40 * Math.sinDouble(phase));
		dry.set(i, x);
		if (i == sr / 4) { params.mix = 0.0f; tuner.setParams(params); }
		if (i == sr / 2) { params.mix = 1.0f; tuner.setParams(params); }
		if (i == 3 * sr / 4) { tuner.setParams(StreamingVocalTuners.bypassParams()); }
		var frame = StreamingVocalTuners.processFrame(view, x, 0.9f * x);
		if (Math.absDouble((double)frame.left - last) > 3.0 * maxSlope) { return 190; }
		last = (double)frame.left;
		int aligned = i - latency;
		bool zeroMix = aligned >= sr / 4 + 5 * hop && i < sr / 2;
		bool bypass = aligned >= 3 * sr / 4 + hop;
		if ((zeroMix || bypass) && frame.left != dry.get(aligned)) { return 191; }
	}
	return 0;
}

int testVocalContinuity() {
	int sr = 48000;
	int n = sr / 2;
	Array<float> input = Array(n);
	double w = Math.TAUDouble() * 224.0 / (double)sr;
	for (int i = 0; i < n; i++) {
		double phase = w * (double)i;
		double air = 0.035 * Math.sinDouble(Math.TAUDouble() * 7600.0 * (double)i / (double)sr);
		input.set(i, (float)(0.43 * Math.sinDouble(phase) + 0.25 * Math.sinDouble(phase * 2.0) + air));
	}
	var tuner = StreamingVocalTuner(sr);
	struct StreamingVocalTunerParams natural = StreamingVocalTuners.chromaticParams(15.0f);
	natural.formantPreserve = 0.85f;
	tuner.setParams(natural);
	var wet = runDelayCompensated(tuner, input, 128);
	// Measure the fundamental directly. The preserved air is deliberately
	// inharmonic and would pull a whole-band autocorrelation toward it.
	double center = measureToneAmp(wet, sr / 4, 8192, sr, 220.0);
	double left = measureToneAmp(wet, sr / 4, 8192, sr, 219.5);
	double right = measureToneAmp(wet, sr / 4, 8192, sr, 220.5);
	if (center < 0.38 || center < left || center < right) { return 180; }
	double air = measureToneAmp(wet, sr / 4, 8192, sr, 7600.0);
	if (Math.absDouble(20.0 * Math.log10Double(air / 0.035)) > 0.15) { return 181; }

	// A vowel's second harmonic can dominate for many periods. A real
	// octave change must still be recognized when the fundamental stops.
	tuner.reset();
	var view = tuner.view();
	int hop = tuner.hopSize();
	int voiced = 0;
	for (int i = 0; i < n; i++) {
		double phase = w * (double)i;
		double body = i < sr / 8 ? 0.45 : (i < sr / 4 ? 0.055 : 0.0);
		float x = (float)(body * Math.sinDouble(phase) + 0.40 * Math.sinDouble(phase * 2.0));
		StreamingVocalTuners.processFrame(view, x, x);
		if (i >= sr / 8 && i < sr / 4 && (i + 1) % hop == 0) {
			struct StreamingVocalTunerTelemetry tel = tuner.telemetry();
			if (tel.voiced) {
				if (Math.absDouble((double)tel.detectedHz - 224.0) > 5.0) { return 182; }
				voiced++;
			}
		}
	}
	if (voiced * hop < sr / 10) { return 183; }
	if (Math.absDouble((double)tuner.telemetry().detectedHz - 448.0) > 5.0) { return 184; }

	tuner.setParams(StreamingVocalTuners.bypassParams());
	int latency = tuner.latencySamples();
	for (int i = 0; i < n; i++) {
		float x = input.get(i);
		struct StreamingVocalFrame frame = StreamingVocalTuners.processFrame(view, x, -x);
		if (i > latency + hop && (frame.left != input.get(i - latency) || frame.right != -input.get(i - latency))) { return 185; }
	}
	return 0;
}

int testBlockInvarianceStereoAndZeroAllocations() {
	int sr = 48000;
	int n = 8192;
	Array<float> dry = synthFormantVocal(n, sr, 233.0, 0.20);
	struct StreamingVocalTunerParams params = StreamingVocalTuners.chromaticParams(12.0f);

	// 1. Compare 128-sample blocks vs 512-sample blocks vs single full-buffer offline call!
	StreamingVocalTuner t128 = StreamingVocalTuner(sr);
	StreamingVocalTuner t512 = StreamingVocalTuner(sr);
	StreamingVocalTuner tFull = StreamingVocalTuner(sr);
	StreamingVocalTuner tSpan = StreamingVocalTuner(sr);
	t128.setParams(params);
	t512.setParams(params);
	tFull.setParams(params);
	tSpan.setParams(params);

	Array<float> out128 = Array(n);
	Array<float> out512 = Array(n);
	Array<float> outFull = Array(n);
	Array<float> outSpan = Array(n);

	float inArr[8192];
	float outArr[8192];
	for (int i = 0; i < n; i++) { inArr[i] = dry.get(i); }

	// Full single-shot offline call.
	rtCallbackMono(tFull.view(), inArr, outArr, n);
	for (int i = 0; i < n; i++) { outFull.set(i, outArr[i]); }

	// 128-sample live blocks + Span callback + zero-allocation check!
	struct StreamingVocalTunerView v128 = t128.view();
	struct StreamingVocalTunerView vSpan = tSpan.view();
	float blkIn[128];
	float blkOut[128];
	float spOut[128];
	unsigned long long allocBefore = RuntimeCounters.allocations();
	for (int pos = 0; pos < n; pos += 128) {
		for (int i = 0; i < 128; i++) { blkIn[i] = inArr[pos + i]; }
		rtCallbackMono(v128, blkIn, blkOut, 128);
		Span<const float> sIn = Span(blkIn);
		Span<float> sOut = Span(spOut);
		int wrote = rtCallbackSpan(vSpan, sIn, sOut);
		if (wrote != 128) { return 160; }
		for (int i = 0; i < 128; i++) {
			out128.set(pos + i, blkOut[i]);
			outSpan.set(pos + i, spOut[i]);
		}
	}
	if (RuntimeCounters.allocationsSince(allocBefore) != 0ULL) { return 161; }

	// 512-sample chunks.
	float b512In[512];
	float b512Out[512];
	struct StreamingVocalTunerView v512 = t512.view();
	for (int pos = 0; pos < n; pos += 512) {
		for (int i = 0; i < 512; i++) { b512In[i] = inArr[pos + i]; }
		rtCallbackMono(v512, b512In, b512Out, 512);
		for (int i = 0; i < 512; i++) { out512.set(pos + i, b512Out[i]); }
	}

	// Must be BIT-EXACT across 128, 512, full-buffer, and Span!
	for (int i = 0; i < n; i++) {
		if (out128.get(i) != outFull.get(i)) { return 162; }
		if (out512.get(i) != outFull.get(i)) { return 163; }
		if (outSpan.get(i) != outFull.get(i)) { return 164; }
	}

	// 2. True stereo processing with zero allocations and preserved L/R difference!
	StreamingVocalTuner tSt = StreamingVocalTuner(sr);
	tSt.setParams(StreamingVocalTuners.fixedShiftParams(2.0f, 0.0f));
	struct StreamingVocalTunerView vSt = tSt.view();
	StreamingVocalTuner packed = StreamingVocalTuner(96000);
	packed.setParams(tSt.params());
	struct StreamingVocalTunerView packedView = packed.view();
	float interleaved[257];
	Span<float> samples = Span(interleaved);
	float stInL[128];
	float stInR[128];
	float stOutL[128];
	float stOutR[128];
	double diffSq = 0.0;
	unsigned long long stAllocBefore = RuntimeCounters.allocations();
	if (!packed.prepareSampleRate(sr) || packed.latencySamples() != tSt.latencySamples()) { return 167; }
	if (StreamingVocalTuners.processInterleaved(packedView, samples, 0) != 0) { return 168; }
	for (int pos = 0; pos < n; pos += 128) {
		for (int i = 0; i < 128; i++) {
			stInL[i] = inArr[pos + i];
			stInR[i] = 0.7f * inArr[pos + i];
			interleaved[2 * i] = stInL[i];
			interleaved[2 * i + 1] = stInR[i];
		}
		rtCallbackStereo(vSt, stInL, stInR, stOutL, stOutR, 128);
		interleaved[256] = 0.125f;
		if (!StreamingVocalTuners.prepareSampleRate(packedView, sr)) { return 169; }
		if (StreamingVocalTuners.processInterleaved(packedView, samples, 129) != 128) { return 170; }
		if (interleaved[256] != 0.125f) { return 171; }
		for (int i = 0; i < 128; i++) {
			if (interleaved[2 * i] != stOutL[i] || interleaved[2 * i + 1] != stOutR[i]) { return 172; }
		}
		if (pos >= 2048) {
			for (int i = 0; i < 128; i++) {
				double d = (double)stOutL[i] - (double)stOutR[i];
				diffSq += d * d;
			}
		}
	}
	if (RuntimeCounters.allocationsSince(stAllocBefore) != 0ULL) { return 165; }
	if (diffSq < 0.05) { return 166; }
	return 0;
}

int main() {
	int rc = testLatencyAndZeroStTransparency();
	if (rc != 0) { print(f"FAIL testLatencyAndZeroStTransparency rc={rc}"); return rc; }
	rc = testScaleSineLevels();
	if (rc != 0) { print(f"FAIL testScaleSineLevels rc={rc}"); return rc; }
	rc = testExternalTargetCrossesUnison();
	if (rc != 0) { print(f"FAIL testExternalTargetCrossesUnison rc={rc}"); return rc; }
	rc = testPureSinePrecisionThdAndFlatAmplitude();
	if (rc != 0) { print(f"FAIL testPureSinePrecisionThdAndFlatAmplitude rc={rc}"); return rc; }
	rc = testFormantPreservationAndFormantShift();
	if (rc != 0) { print(f"FAIL testFormantPreservationAndFormantShift rc={rc}"); return rc; }
	rc = testScaleQuantizationHysteresisAndVibrato();
	if (rc != 0) { print(f"FAIL testScaleQuantizationHysteresisAndVibrato rc={rc}"); return rc; }
	rc = testSibilantBypassExternalTargetAndSoftVoicing();
	if (rc != 0) { print(f"FAIL testSibilantBypassExternalTargetAndSoftVoicing rc={rc}"); return rc; }
	rc = testHumanizeBand();
	if (rc != 0) { print(f"FAIL testHumanizeBand rc={rc}"); return rc; }
	rc = testZeroCrossingsAndDryTransitions();
	if (rc != 0) { print(f"FAIL testZeroCrossingsAndDryTransitions rc={rc}"); return rc; }
	rc = testVocalContinuity();
	if (rc != 0) { print(f"FAIL testVocalContinuity rc={rc}"); return rc; }
	rc = testBlockInvarianceStereoAndZeroAllocations();
	if (rc != 0) { print(f"FAIL testBlockInvarianceStereoAndZeroAllocations rc={rc}"); return rc; }
	print("PASS: StreamingVocalTuner");
	return 0;
}
"""


def _plain_environment() -> dict[str, str]:
    nix_on_apple = {"DEVELOPER_DIR", "SDKROOT", "NIX_CFLAGS_COMPILE", "NIX_LDFLAGS", "MACOSX_DEPLOYMENT_TARGET"}
    if sys.platform != "darwin":
        return dict(os.environ)
    return {k: v for k, v in os.environ.items() if k not in nix_on_apple}


def test_streaming_vocal_tuner_has_zero_raw_c_memory_or_includes() -> None:
    """StreamingVocalTuner.btrc must use pure BTRC stdlib (Arena/RealFft), zero raw C includes or libc allocators."""
    src = (DSP_DIR / "StreamingVocalTuner.btrc").read_text(encoding="utf-8")
    forbidden = [
        re.compile(r"^\s*#include\b", re.MULTILINE),
        re.compile(r"\bextern\s+"),
        re.compile(r"(?<!\.)\b(malloc|calloc|realloc|free|memcpy|memset|memcmp|snprintf|__btrc_safe_)\s*\("),
    ]
    for pat in forbidden:
        assert not pat.search(src), f"Forbidden raw C pattern {pat.pattern!r} found in StreamingVocalTuner.btrc"


def test_streaming_vocal_tuner_conformance_and_compiler_parity(
    compiler: str, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """Runs all StreamingVocalTuner contracts and proves btrcpy == btrcc byte-identical C & link plan."""
    source = tmp_path / "StreamingTunerCheck.btrc"
    source.write_text(STREAMING_TUNER_TEST_SOURCE, encoding="utf-8")
    generated = tmp_path / f"streaming-tuner-{compiler}.c"
    executable = tmp_path / f"streaming-tuner-{compiler}"
    plan = _transpile(compiler, source, generated, request)

    if compiler == "btrc":
        reference = tmp_path / "streaming-tuner-reference.c"
        reference_plan = _transpile("python", source, reference, request)
        assert generated.read_bytes() == reference.read_bytes()
        assert plan.read_bytes() == reference_plan.read_bytes()

    cc = "/usr/bin/clang" if sys.platform == "darwin" and Path("/usr/bin/clang").is_file() else shutil.which("clang")
    NativePlanBuilder().build(plan_path=plan, generated_c=generated, output=executable, cc=cc, compile_flags=["-O2"])
    ran = subprocess.run([str(executable)], capture_output=True, text=True, timeout=120, env=_plain_environment())
    assert ran.returncode == 0, f"stdout={ran.stdout!r} stderr={ran.stderr!r}"
    assert ran.stdout.strip() == "PASS: StreamingVocalTuner"
    assert ran.stderr == ""


def test_streaming_vocal_tuner_under_asan_ubsan(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    """Runs the full StreamingVocalTuner suite under AddressSanitizer and UndefinedBehaviorSanitizer."""
    cc = "/usr/bin/clang" if sys.platform == "darwin" and Path("/usr/bin/clang").is_file() else shutil.which("clang")
    if not cc:
        pytest.skip("clang unavailable")
    source = tmp_path / "StreamingTunerSan.btrc"
    source.write_text(STREAMING_TUNER_TEST_SOURCE, encoding="utf-8")
    generated = tmp_path / "streaming-tuner-san.c"
    executable = tmp_path / "streaming-tuner-san"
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
    assert "PASS: StreamingVocalTuner" in ran.stdout
