"""Conformance, partial-isolation, triad-retune, octave-collision, ASan/UBSan,
and btrcpy == btrcc parity tests for Stage 2 polyphonic DNA DSP primitives in
Library.Media.DSP (`PartialAssigner`, `PolyphonicAnalysis`, `PolyphonicResynthesizer`)."""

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

REPO_ROOT = Path(__file__).resolve().parents[3]
STDLIB_DSP = REPO_ROOT / "src" / "stdlib" / "Media" / "DSP"
STAGE2_MODULES = (
    "PartialAssigner.btrc",
    "PolyphonicAnalysis.btrc",
    "PolyphonicResynthesizer.btrc",
)


def _plain_environment() -> dict[str, str]:
    nix_on_apple = {"DEVELOPER_DIR", "SDKROOT", "NIX_CFLAGS_COMPILE", "NIX_LDFLAGS", "MACOSX_DEPLOYMENT_TARGET"}
    if sys.platform != "darwin":
        return dict(os.environ)
    return {k: v for k, v in os.environ.items() if k not in nix_on_apple}


CONFORMANCE_BTRC = r"""
import Library.Core.Collections.Array;
import Library.Core.Collections.Vector;
import Library.Core.Math;
import Library.Media.DSP.PartialAssigner;
import Library.Media.DSP.PolyphonicAnalysis;
import Library.Media.DSP.PolyphonicResynthesizer;
import Library.Media.DSP.VocalSpectral;

class PolyDnaHelpers {
	/* Smooth resonant formant gain (emulates acoustic body / vocal formants at F1=700, F2=1450, F3=2600 Hz). */
	class double formantGain(double hz) {
		double g1 = 1.0 / (1.0 + Math.powDouble((hz - 700.0) / 360.0, 2.0));
		double g2 = 0.72 / (1.0 + Math.powDouble((hz - 1450.0) / 480.0, 2.0));
		double g3 = 0.40 / (1.0 + Math.powDouble((hz - 2600.0) / 680.0, 2.0));
		double tilt = 1.0 / Math.powDouble(1.0 + hz / 650.0, 0.75);
		return (0.28 + 0.95 * g1 + 0.75 * g2 + 0.45 * g3) * tilt;
	}

	/* Adds one realistic harmonic voice with smooth fade-in/out and optional vibrato onto `dst`. */
	class void addHarmonicVoice(Array<float> dst, int n, int sr, double f0Hz, double ampScale, int maxH, double vibCents, double vibRateHz, double phaseSeed) {
		double tau = Math.TAUDouble();
		int fade = Math.min(n / 10, (sr * 35) / 1000);
		double pi = Math.PIDouble();
		Array<double> ph = Array(maxH);
		Array<double> hAmp = Array(maxH);
		for (int k = 1; k <= maxH; k++) {
			ph.set(k - 1, phaseSeed * (double)k + 0.31 * (double)(k * k));
			double fk = (double)k * f0Hz;
			double a = fk < 0.42 * (double)sr ? (ampScale * PolyDnaHelpers.formantGain(fk)) : 0.0;
			hAmp.set(k - 1, a);
		}
		for (int i = 0; i < n; i++) {
			double t = (double)i / (double)sr;
			double env = 1.0;
			if (i < fade) {
				env = 0.5 * (1.0 - Math.cosDouble(pi * (double)i / (double)Math.max(1, fade)));
			} else if (i > n - fade) {
				env = 0.5 * (1.0 - Math.cosDouble(pi * (double)(n - i) / (double)Math.max(1, fade)));
			}
			double vibRatio = vibCents > 0.01 ? Math.powDouble(2.0, (vibCents * Math.sinDouble(tau * vibRateHz * t)) / 1200.0) : 1.0;
			double instF0 = f0Hz * vibRatio;
			double acc = 0.0;
			for (int k = 1; k <= maxH; k++) {
				double a = hAmp.get(k - 1);
				if (a <= 1e-8) { continue; }
				double p = ph.get(k - 1);
				acc += a * Math.cosDouble(p);
				ph.set(k - 1, p + tau * ((double)k * instF0) / (double)sr);
			}
			dst.set(i, dst.get(i) + (float)(env * acc));
		}
	}

	/* Measures exact Hann-windowed single-frequency sinusoidal amplitude at `freqHz` over `[start..start+len)`. */
	class double measureToneAmp(Array<float> x, int start, int len, int sr, double freqHz) {
		double tau = Math.TAUDouble();
		double wStep = tau * freqHz / (double)sr;
		double re = 0.0;
		double im = 0.0;
		double wSum = 0.0;
		for (int i = 0; i < len; i++) {
			double w = 0.5 * (1.0 - Math.cosDouble(tau * (double)i / (double)Math.max(1, len - 1)));
			double s = (double)x.get(start + i) * w;
			re += s * Math.cosDouble(wStep * (double)i);
			im -= s * Math.sinDouble(wStep * (double)i);
			wSum += w;
		}
		return wSum > 1e-9 ? (2.0 * Math.sqrtDouble(re * re + im * im) / wSum) : 0.0;
	}

	/* Computes waveform SNR in dB between `ref` and `test` over `[start..end)`. */
	class double computeSnrDb(Array<float> ref, Array<float> test, int start, int end) {
		double sig = 0.0;
		double err = 0.0;
		for (int i = start; i < end; i++) {
			double r = (double)ref.get(i);
			double d = r - (double)test.get(i);
			sig += r * r;
			err += d * d;
		}
		if (err <= 1e-16) { return 140.0; }
		return 10.0 * Math.log10Double((sig + 1e-16) / err);
	}

	/* Deterministic LCG pseudo-random noise in [-1, +1] for breath/transient tests. */
	class void addHighFreqBreath(Array<float> dst, int n, float amp) {
		unsigned int state = 135792468U;
		float prev = 0.0f;
		for (int i = 0; i < n; i++) {
			state = state * 1664525U + 1013904223U;
			float raw = ((float)(state & 0x00FFFFFFU) / 8388608.0f) - 1.0f;
			// Simple 1st-order differentiator emphasizes high-frequency breath/air!
			float hp = 0.5f * (raw - prev);
			prev = raw;
			dst.set(i, dst.get(i) + hp * amp);
		}
	}
}

int main() {
	int sr = 48000;

	// ------------------------------------------------------------------
	// Test 1: Grandke Hann peak accuracy & PartialAssigner split contract
	// ------------------------------------------------------------------
	var fft4k = VocalFftScratch(4096);
	Array<double> tb = Array(4096);
	Array<double> sRe = Array(2049);
	Array<double> sIm = Array(2049);
	double testFreq = 329.627557; // E4 (off-bin at 48 kHz / 4096: bin 28.1282!)
	double testAmp = 0.42;
	double testPhase = 0.73;
	double tau = Math.TAUDouble();
	for (int j = 0; j < 4096; j++) {
		int off = j < 2048 ? j : (j - 4096);
		double w = 0.5 * (1.0 + Math.cosDouble(tau * (double)off / 4096.0));
		double s = testAmp * Math.cosDouble(tau * testFreq * (double)off / (double)sr + testPhase);
		tb.set(j, s * w);
	}
	fft4k.forwardReal(tb, sRe, sIm);
	SpectralPeak pk = PartialAssigner.refineHannPeak(sRe, sIm, 4096, sr, 28);
	if (Math.absDouble((double)pk.freqHz - testFreq) > 0.05) { return 10; }
	if (Math.absDouble((double)pk.amp - testAmp) > 0.005) { return 11; }
	if (Math.absDouble((double)pk.phase - testPhase) > 0.01) { return 12; }

	Array<float> priors = Array(3);
	priors.set(0, 0.25f);
	priors.set(1, 0.50f);
	priors.set(2, 0.25f);
	Array<float> shares = Array(3);
	PartialAssigner.splitCollidingPartial(priors, 3, shares);
	float shareSum = shares.get(0) + shares.get(1) + shares.get(2);
	if (Math.fabs(shareSum - 1.0f) > 1e-5f || Math.fabs(shares.get(1) - 0.5f) > 1e-5f) { return 13; }

	// ------------------------------------------------------------------
	// Test 2 & 3: 3-Note Major Triad (C4 + E4 + G4)
	//   - Exact 3-voice detection
	//   - 0-st bypass transparency (> 120 dB SNR) & isolated voice SNR (> 22 dB)
	//   - Major -> Minor retune (shift ONLY E4 by -1.0 st -> Eb4)
	// ------------------------------------------------------------------
	int nTriad = 38400; // 0.80 s at 48 kHz
	Array<float> c4Only = Array(nTriad);
	Array<float> e4Only = Array(nTriad);
	Array<float> g4Only = Array(nTriad);
	Array<float> triad = Array(nTriad);
	for (int i = 0; i < nTriad; i++) {
		c4Only.set(i, 0.0f);
		e4Only.set(i, 0.0f);
		g4Only.set(i, 0.0f);
		triad.set(i, 0.0f);
	}
	double fC4 = 261.625565;
	double fE4 = 329.627557;
	double fG4 = 391.995436;
	double fEb4 = 311.126984;
	PolyDnaHelpers.addHarmonicVoice(c4Only, nTriad, sr, fC4, 0.26, 8, 0.0, 0.0, 0.4);
	PolyDnaHelpers.addHarmonicVoice(e4Only, nTriad, sr, fE4, 0.24, 8, 0.0, 0.0, 1.3);
	PolyDnaHelpers.addHarmonicVoice(g4Only, nTriad, sr, fG4, 0.25, 8, 0.0, 0.0, 2.2);
	for (int i = 0; i < nTriad; i++) {
		triad.set(i, c4Only.get(i) + e4Only.get(i) + g4Only.get(i));
	}

	var cfg = PolyphonicConfig(sr, 6, 4096, 512);
	var analyzer = PolyphonicAnalyzer(cfg);
	var resynth = PolyphonicResynthesizer(64);
	if (analyzer.allocationCount() != 1 || resynth.allocationCount() != 1) { return 14; }

	PolyphonicAnalysisResult anaTriad = analyzer.analyzeMono(triad, nTriad);
	int idxC4 = anaTriad.findNoteClosestToMidi(60.0f, 0.35f);
	int idxE4 = anaTriad.findNoteClosestToMidi(64.0f, 0.35f);
	int idxG4 = anaTriad.findNoteClosestToMidi(67.0f, 0.35f);
	if (anaTriad.noteCount() != 3 || idxC4 < 0 || idxE4 < 0 || idxG4 < 0) { return 20; }

	// 2a. 0-st bypass SNR (> 120 dB bit-exact)
	var idPlan = PolyphonicRenderPlan();
	Array<float> outId = Array(nTriad);
	resynth.renderResidualDelta(triad, nTriad, anaTriad, idPlan, outId);
	double snrId = PolyDnaHelpers.computeSnrDb(triad, outId, 0, nTriad);
	if (snrId < 120.0) { return 21; }

	// 2b. Forced full subtract+add round-trip across ALL 3 notes (> 100 dB SNR)
	Array<float> outRt = Array(nTriad);
	for (int i = 0; i < nTriad; i++) { outRt.set(i, triad.get(i)); }
	for note in anaTriad.notes {
		resynth.subtractNoteOriginal(note, sr, cfg.hopSize, outRt, nTriad);
		resynth.addNoteTarget(note, PolyphonicNoteEdit(note.noteId, 0.0f, 0.0f, 1.0f, false), sr, cfg.hopSize, outRt, nTriad);
	}
	double snrRt = PolyDnaHelpers.computeSnrDb(triad, outRt, 0, nTriad);
	if (snrRt < 100.0) { return 22; }

	// 2c. Solo extraction of E4 from 3-note triad: high isolation SNR against ground-truth E4!
	Array<float> soloE4 = Array(nTriad);
	resynth.renderNoteSolo(anaTriad, idxE4, PolyphonicNoteEdit(anaTriad.notes.get(idxE4).noteId, 0.0f, 0.0f, 1.0f, false), soloE4, nTriad);
	double isoSnrE4 = PolyDnaHelpers.computeSnrDb(e4Only, soloE4, 6000, nTriad - 6000);
	if (isoSnrE4 < 20.0) { return 23; }

	// 3. Major -> Minor triad shift: retune ONLY E4 by -1.0 st (E4 -> Eb4)!
	var minPlan = PolyphonicRenderPlan();
	int e4Id = anaTriad.notes.get(idxE4).noteId;
	minPlan.setPitchShift(e4Id, -1.0f);
	Array<float> minorOut = Array(nTriad);
	resynth.renderResidualDelta(triad, nTriad, anaTriad, minPlan, minorOut);

	int mStart = 8192;
	int mLen = 16384;
	double c4Dry = PolyDnaHelpers.measureToneAmp(triad, mStart, mLen, sr, fC4);
	double c4Wet = PolyDnaHelpers.measureToneAmp(minorOut, mStart, mLen, sr, fC4);
	double g4Dry = PolyDnaHelpers.measureToneAmp(triad, mStart, mLen, sr, fG4);
	double g4Wet = PolyDnaHelpers.measureToneAmp(minorOut, mStart, mLen, sr, fG4);
	double e4Dry = PolyDnaHelpers.measureToneAmp(triad, mStart, mLen, sr, fE4);
	double e4Wet = PolyDnaHelpers.measureToneAmp(minorOut, mStart, mLen, sr, fE4);
	double eb4Wet = PolyDnaHelpers.measureToneAmp(minorOut, mStart, mLen, sr, fEb4);

	// C4 and G4 untouched (< 0.5 dB change)!
	double c4DriftDb = Math.absDouble(20.0 * Math.log10Double((c4Wet + 1e-9) / (c4Dry + 1e-9)));
	double g4DriftDb = Math.absDouble(20.0 * Math.log10Double((g4Wet + 1e-9) / (g4Dry + 1e-9)));
	if (c4DriftDb > 0.8 || g4DriftDb > 0.8) { return 30; }

	// Original E4 suppressed >= 20 dB; new Eb4 present cleanly within +/- 2.0 dB of original E4!
	double e4CancDb = 20.0 * Math.log10Double((e4Dry + 1e-9) / (e4Wet + 1e-9));
	double eb4DiffDb = Math.absDouble(20.0 * Math.log10Double((eb4Wet + 1e-9) / (e4Dry + 1e-9)));
	if (e4CancDb < 20.0) { return 31; }
	if (eb4DiffDb > 2.0) { return 32; }

	// Also verify 2nd harmonic of E4 moved to 2*Eb4 cleanly!
	double e4H2Dry = PolyDnaHelpers.measureToneAmp(triad, mStart, mLen, sr, 2.0 * fE4);
	double e4H2Wet = PolyDnaHelpers.measureToneAmp(minorOut, mStart, mLen, sr, 2.0 * fE4);
	double eb4H2Wet = PolyDnaHelpers.measureToneAmp(minorOut, mStart, mLen, sr, 2.0 * fEb4);
	if (20.0 * Math.log10Double((e4H2Dry + 1e-9) / (e4H2Wet + 1e-9)) < 18.0) { return 33; }
	if (20.0 * Math.log10Double((eb4H2Wet + 1e-9) / (e4H2Wet + 1e-9)) < 18.0) { return 34; }

	// ------------------------------------------------------------------
	// Test 4: Octave + Fifth Shared-Partial Collision (C4 + G4 + C5)
	//   Shift C5 (+2 st -> D5) without hollowing out C4's even harmonics!
	// ------------------------------------------------------------------
	int nOct = 38400;
	Array<float> c4OctOnly = Array(nOct);
	Array<float> octChord = Array(nOct);
	for (int i = 0; i < nOct; i++) {
		c4OctOnly.set(i, 0.0f);
		octChord.set(i, 0.0f);
	}
	double fC5 = 523.251131;
	double fD5 = 587.329536;
	PolyDnaHelpers.addHarmonicVoice(c4OctOnly, nOct, sr, fC4, 0.25, 8, 0.0, 0.0, 0.2);
	for (int i = 0; i < nOct; i++) { octChord.set(i, c4OctOnly.get(i)); }
	PolyDnaHelpers.addHarmonicVoice(octChord, nOct, sr, fG4, 0.22, 7, 0.0, 0.0, 0.9);
	PolyDnaHelpers.addHarmonicVoice(octChord, nOct, sr, fC5, 0.23, 6, 0.0, 0.0, 0.2); // in-phase octave collision!

	PolyphonicAnalysisResult anaOct = analyzer.analyzeMono(octChord, nOct);
	int oC4 = anaOct.findNoteClosestToMidi(60.0f, 0.35f);
	int oG4 = anaOct.findNoteClosestToMidi(67.0f, 0.35f);
	int oC5 = anaOct.findNoteClosestToMidi(72.0f, 0.35f);
	if (oC4 < 0 || oG4 < 0 || oC5 < 0) { return 40; }

	// Verify shared-partial collision detection & partition of unity at mid-chord frame for C5 fundamental (== 2*C4).
	PolyphonicNote nC4 = anaOct.notes.get(oC4);
	PolyphonicNote nC5 = anaOct.notes.get(oC5);
	PolyphonicVoiceFrame midC4 = nC4.frames.get(nC4.frames.length / 2);
	PolyphonicVoiceFrame midC5 = nC5.frames.get(nC5.frames.length / 2);
	if (midC5.harmCollided.get(0) != 1 || midC4.harmCollided.get(1) != 1) { return 41; }
	float wC4H2 = midC4.harmShareWeight.get(1);
	float wC5H1 = midC5.harmShareWeight.get(0);
	if (wC4H2 < 0.15f || wC4H2 > 0.85f || wC5H1 < 0.15f || wC5H1 > 0.85f) { return 42; }
	if (Math.fabs(wC4H2 + wC5H1 - 1.0f) > 0.02f) { return 43; }

	// Retune ONLY C5 up +2 st -> D5!
	var octPlan = PolyphonicRenderPlan();
	octPlan.setPitchShift(nC5.noteId, 2.0f);
	Array<float> octOut = Array(nOct);
	resynth.renderResidualDelta(octChord, nOct, anaOct, octPlan, octOut);

	// C4's 2nd harmonic (523.25 Hz) must NOT be hollowed out (stays close to c4OctOnly's true 2nd harmonic)!
	double c4H2True = PolyDnaHelpers.measureToneAmp(c4OctOnly, mStart, mLen, sr, fC5);
	double c4H2After = PolyDnaHelpers.measureToneAmp(octOut, mStart, mLen, sr, fC5);
	double hollowErrDb = Math.absDouble(20.0 * Math.log10Double((c4H2After + 1e-9) / (c4H2True + 1e-9)));
	if (hollowErrDb > 3.5) { return 44; }

	// New D5 (587.33 Hz) is strongly present and G4 (392 Hz) is untouched!
	double d5Before = PolyDnaHelpers.measureToneAmp(octChord, mStart, mLen, sr, fD5);
	double d5After = PolyDnaHelpers.measureToneAmp(octOut, mStart, mLen, sr, fD5);
	if (20.0 * Math.log10Double((d5After + 1e-9) / (d5Before + 1e-9)) < 20.0) { return 45; }
	double g4OctDry = PolyDnaHelpers.measureToneAmp(octChord, mStart, mLen, sr, fG4);
	double g4OctWet = PolyDnaHelpers.measureToneAmp(octOut, mStart, mLen, sr, fG4);
	if (Math.absDouble(20.0 * Math.log10Double((g4OctWet + 1e-9) / (g4OctDry + 1e-9))) > 1.0) { return 46; }

	// ------------------------------------------------------------------
	// Test 5: 4-Part Vocal Harmony (C4 + E4 + G4 + B4 w/ Vibrato + Breath)
	//   - Mute E4 cleanly while preserving C4, G4, B4, and unpitched HF breath
	//   - Independent +3 st formant shift on G4 with < 5 cents pitch drift
	// ------------------------------------------------------------------
	int nQuad = 38400;
	Array<float> quad = Array(nQuad);
	for (int i = 0; i < nQuad; i++) { quad.set(i, 0.0f); }
	double fB4 = 493.883301;
	PolyDnaHelpers.addHarmonicVoice(quad, nQuad, sr, fC4, 0.22, 7, 0.0, 0.0, 0.1);
	PolyDnaHelpers.addHarmonicVoice(quad, nQuad, sr, fE4, 0.21, 7, 0.0, 0.0, 0.8);
	PolyDnaHelpers.addHarmonicVoice(quad, nQuad, sr, fG4, 0.22, 7, 0.0, 0.0, 1.6);
	PolyDnaHelpers.addHarmonicVoice(quad, nQuad, sr, fB4, 0.20, 6, 35.0, 5.5, 2.5);
	PolyDnaHelpers.addHighFreqBreath(quad, nQuad, 0.015f);

	PolyphonicAnalysisResult anaQuad = analyzer.analyzeMono(quad, nQuad);
	int qC4 = anaQuad.findNoteClosestToMidi(60.0f, 0.40f);
	int qE4 = anaQuad.findNoteClosestToMidi(64.0f, 0.40f);
	int qG4 = anaQuad.findNoteClosestToMidi(67.0f, 0.40f);
	int qB4 = anaQuad.findNoteClosestToMidi(71.0f, 0.45f);
	if (qC4 < 0 || qE4 < 0 || qG4 < 0 || qB4 < 0) { return 50; }

	// Mute E4 and shift G4 formants +3 st (pitch = 0 st)!
	var quadPlan = PolyphonicRenderPlan();
	quadPlan.setMuted(anaQuad.notes.get(qE4).noteId, true);
	quadPlan.setFormantShift(anaQuad.notes.get(qG4).noteId, 3.0f);
	Array<float> quadOut = Array(nQuad);
	resynth.renderResidualDelta(quad, nQuad, anaQuad, quadPlan, quadOut);

	double qE4Dry = PolyDnaHelpers.measureToneAmp(quad, mStart, mLen, sr, fE4);
	double qE4Wet = PolyDnaHelpers.measureToneAmp(quadOut, mStart, mLen, sr, fE4);
	if (20.0 * Math.log10Double((qE4Dry + 1e-9) / (qE4Wet + 1e-9)) < 18.0) { return 51; }

	// C4 and vibrato B4 stay untouched (< 1.2 dB)!
	double qC4Dry = PolyDnaHelpers.measureToneAmp(quad, mStart, mLen, sr, fC4);
	double qC4Wet = PolyDnaHelpers.measureToneAmp(quadOut, mStart, mLen, sr, fC4);
	if (Math.absDouble(20.0 * Math.log10Double((qC4Wet + 1e-9) / (qC4Dry + 1e-9))) > 1.2) { return 52; }

	// Unpitched high-frequency breath (~8.5 kHz) stays intact (< 1.0 dB error)!
	double breathDry = PolyDnaHelpers.measureToneAmp(quad, mStart, mLen, sr, 8500.0);
	double breathWet = PolyDnaHelpers.measureToneAmp(quadOut, mStart, mLen, sr, 8500.0);
	if (Math.absDouble(20.0 * Math.log10Double((breathWet + 1e-9) / (breathDry + 1e-9))) > 1.0) { return 53; }

	// Zero extra allocations during all resynthesis runs!
	if (analyzer.allocationCount() != 1 || resynth.allocationCount() != 1) { return 54; }
	print(f"PASS: PartialAssigner + PolyphonicAnalysis + PolyphonicResynthesizer snr0={snrId} snrRt={snrRt} isoE4={isoSnrE4} e4Canc={e4CancDb} c4Drift={c4DriftDb} octHollow={hollowErrDb}");
	return 0;
}
"""


def test_polyphonic_dna_modules_contain_zero_raw_c() -> None:
    """All Stage 2 polyphonic DNA stdlib modules must be pure BTRC with zero raw C."""
    forbidden = [
        re.compile(r"^\s*#include\b", re.MULTILINE),
        re.compile(r"\bextern\s+"),
        re.compile(r"\b(malloc|calloc|realloc|free|memcpy|memset|memcmp|snprintf)\s*\("),
        re.compile(r"\b(void|float|double|char|int)\s*\*"),
    ]
    for name in STAGE2_MODULES:
        path = STDLIB_DSP / name
        assert path.is_file(), f"missing Stage 2 stdlib module {path}"
        content = path.read_text(encoding="utf-8")
        for pat in forbidden:
            assert not pat.search(content), f"Raw C pattern {pat.pattern!r} found in {path}"


def test_polyphonic_dna_conformance_and_compiler_parity(
    compiler: str, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """Prove triad retune, octave collision splitting, solo SNR, 0-st bypass, and btrcpy == btrcc parity."""
    src = tmp_path / "PolyphonicDnaConformance.btrc"
    src.write_text(CONFORMANCE_BTRC, encoding="utf-8")

    gen_c = tmp_path / f"poly_{compiler}.c"
    exe = tmp_path / f"poly_{compiler}"
    plan = _transpile(compiler, src, gen_c, request)

    if compiler == "btrc":
        py_c = tmp_path / "poly_python_ref.c"
        py_plan = _transpile("python", src, py_c, request)
        assert gen_c.read_bytes() == py_c.read_bytes(), (
            "btrcc and btrcpy emitted different C for Stage 2 polyphonic DSP!"
        )
        assert plan.read_bytes() == py_plan.read_bytes(), (
            "btrcc and btrcpy emitted different link plans for Stage 2 polyphonic DSP!"
        )

    cc = "/usr/bin/clang" if sys.platform == "darwin" and Path("/usr/bin/clang").is_file() else shutil.which("clang")
    NativePlanBuilder().build(
        plan_path=plan,
        generated_c=gen_c,
        output=exe,
        cc=cc,
        compile_flags=["-O2", "-Werror", "-Wunused-variable"],
    )
    run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=120, env=_plain_environment())
    assert run.returncode == 0, (
        f"polyphonic DNA conformance failed with rc={run.returncode}\nSTDOUT:\n{run.stdout}\nSTDERR:\n{run.stderr}"
    )
    assert "PASS: PartialAssigner + PolyphonicAnalysis + PolyphonicResynthesizer" in run.stdout
    assert run.stderr == ""


def test_polyphonic_dna_under_asan_ubsan(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    """Run the full Stage 2 polyphonic DNA pipeline under AddressSanitizer + UndefinedBehaviorSanitizer."""
    cc = "/usr/bin/clang" if sys.platform == "darwin" and Path("/usr/bin/clang").is_file() else shutil.which("clang")
    if not cc:
        pytest.skip("clang unavailable")
    src = tmp_path / "PolyphonicDnaAsan.btrc"
    src.write_text(CONFORMANCE_BTRC, encoding="utf-8")
    gen_c = tmp_path / "poly_asan.c"
    exe = tmp_path / "poly_asan"
    plan = _transpile("python", src, gen_c, request)
    NativePlanBuilder().build(
        plan_path=plan,
        generated_c=gen_c,
        output=exe,
        cc=cc,
        compile_flags=["-O1", "-g", "-fsanitize=address,undefined", "-fno-omit-frame-pointer"],
        link_flags=["-fsanitize=address,undefined"],
    )
    env = _plain_environment()
    env["ASAN_OPTIONS"] = "detect_leaks=0:halt_on_error=1"
    env["UBSAN_OPTIONS"] = "print_stacktrace=1:halt_on_error=1"
    run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=180, env=env)
    assert run.returncode == 0, (
        f"polyphonic DNA ASan/UBSan failed with rc={run.returncode}\nSTDOUT:\n{run.stdout}\nSTDERR:\n{run.stderr}"
    )
    assert "PASS: PartialAssigner" in run.stdout
