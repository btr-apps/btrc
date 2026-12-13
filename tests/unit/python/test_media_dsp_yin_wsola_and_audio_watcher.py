"""Regression tests for btrc#320 (FFT zero-alloc YIN + incremental WSOLA lag search),
btrc#321 (AudioDeviceWatcher.latest/poll @ui-safe), and btrc#322 (Linux AlsaDeviceChanges
IAudioDeviceChanges @blocking(io) effect parity).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.python.abi.generated import TARGET_ROWS
from src.runtime.link_plan.native_plan import NativePlanBuilder, TargetToolchain
from tests.harness.runner import TargetEnvironment

ROOT = Path(__file__).resolve().parents[3]


MEDIA_CHECK_SOURCE = r"""
import Library.Core.Collections.Vector;
import Library.Core.Math;
import Library.Core.Time.Timer;
import Library.Media.Audio.AudioDevice;
import Library.Media.Audio.AudioDeviceWatcher;
import Library.Media.Audio.RealtimeAudio;
import Library.Media.DSP.CPUDSP;
import Library.Media.DSP.Signal;
import Library.Media.Transport.RealtimeClipTransport;

class DummyAudioChanges implements IAudioDeviceChanges {
	public DummyAudioChanges() {}
	@blocking(io)
	private bool probeIo() { return true; }
	@blocking(threadWait, io)
	private bool waitIo(int timeoutMillis) {
		if (timeoutMillis > 0) { Timer.sleepMillis(1); }
		return false;
	}
	public bool watchChanges() { return self.probeIo(); }
	public bool awaitChange(int timeoutMillis) { return self.waitIo(timeoutMillis); }
	public void unwatchChanges() {}
}

class DummyAudioChangeFeed implements IAudioDeviceChangeFeed {
	public DummyAudioChangeFeed() {}
	public IAudioDeviceChanges subscribe() { return DummyAudioChanges(); }
}

class DummyAudioPlatform implements IAudioDevicePlatform {
	public string name() { return "dummy"; }
	public AudioDeviceInventoryResult inventory() {
		Vector<AudioDeviceDescriptor> devices = [
			AudioDeviceDescriptor("out-1", "Monitor", 0, 2, false, true, AudioStreamCapability.unknown())
		];
		return AudioDeviceInventoryResult.Available(AudioDeviceInventory(1ULL, devices));
	}
	public AudioSessionSetup prepare(DuplexAudioOpenRequest request, RealtimeAudioProgram program, AudioDeviceInventory inventory) {
		return AudioSessionSetup.failed(AUDIO_DEVICE_UNAVAILABLE, null);
	}
}

class UiDeviceLog implements IAudioDeviceListener {
	public int readyCount = 0;
	public UiDeviceLog() {}
	public void onAudioInventoryReady(AudioDeviceInventory inventory) { self.readyCount++; }
	public void onAudioDeviceAdded(AudioDeviceDescriptor device) {}
	public void onAudioDeviceRemoved(AudioDeviceDescriptor device) {}
	public void onAudioDefaultDeviceChanged(AudioDeviceDescriptor? input, AudioDeviceDescriptor? output) {}
}

/* Compile-time proof for #321: latest() and poll() MUST be callable directly from @ui
 * without @ui(blocking) on all native platforms. */
@ui
AudioDeviceInventory pollWatcherFromUi(AudioDeviceWatcher watcher, UiDeviceLog listener) {
	watcher.poll(listener);
	return watcher.latest();
}

float directYinMaxDiff(SignalBuffer input, int trackIndex, int startFrame, int windowFrames, int minLag, int maxLag, Vector<float> actual) {
	int frames = input.spec.frames;
	int channels = input.spec.channels;
	float invCh = 1.0f / (float)channels;
	double running = 0.0;
	float worst = 0.0f;
	for (int tau = 1; tau <= maxLag; tau++) {
		double diff = 0.0;
		for (int j = 0; j < windowFrames; j++) {
			int f0 = startFrame + j;
			int f1 = f0 + tau;
			float x0 = 0.0f;
			float x1 = 0.0f;
			if (f0 >= 0 && f0 < frames) {
				for (int c = 0; c < channels; c++) { x0 = x0 + input.at(trackIndex, c, f0); }
				x0 = x0 * invCh;
			}
			if (f1 >= 0 && f1 < frames) {
				for (int c = 0; c < channels; c++) { x1 = x1 + input.at(trackIndex, c, f1); }
				x1 = x1 * invCh;
			}
			double delta = (double)x0 - (double)x1;
			diff = diff + delta * delta;
		}
		running = running + diff;
		if (tau >= minLag) {
			float expected = running > 1.0e-20 ? (float)(diff * (double)tau / running) : 1.0f;
			float got = actual.get(tau - minLag);
			float err = Math.abs(got - expected);
			if (err > worst) { worst = err; }
		}
	}
	return worst;
}

int testAudioWatcherUi() {
	var openedProvider = PlatformAudioDeviceProvider.open(DummyAudioPlatform(), DummyAudioChangeFeed());
	if (!openedProvider.succeeded()) { return 10; }
	var provider = openedProvider.provider();
	var watched = AudioDevices.watch(provider);
	if (!watched.succeeded()) { provider.close(); return 11; }
	var watcher = watched.watcher();
	var log = UiDeviceLog();
	AudioDeviceInventory current = AudioDeviceInventory.empty();
	for (int tries = 0; tries < 500; tries++) {
		current = pollWatcherFromUi(watcher, log);
		if (current.generation() == 1ULL && log.readyCount >= 1) { break; }
		Timer.sleepMillis(2);
	}
	AudioDeviceStatus wClosed = watcher.close();
	AudioDeviceStatus pClosed = provider.close();
	if (wClosed != AUDIO_DEVICE_OK || pClosed != AUDIO_DEVICE_OK) { return 12; }
	if (current.generation() != 1ULL || current.length != 1 || log.readyCount < 1) { return 13; }
	return 0;
}

int testFftYinZeroAlloc() {
	var dsp = CPUDSP(1);
	var spec = SignalSpec(2, 2, 2048, 48000);
	var sig = SignalBuffer(spec);
	float mono[2048];
	for (int f = 0; f < 2048; f++) {
		double t = (double)f / 48000.0;
		float a = (float)(0.5 * Math.sinDouble(6.283185307179586 * 196.0 * t) + 0.25 * Math.sinDouble(6.283185307179586 * 392.0 * t + 0.3));
		float b = (float)(0.4 * Math.sinDouble(6.283185307179586 * 196.0 * t) + 0.15 * Math.sinDouble(6.283185307179586 * 588.0 * t));
		sig.set(0, 0, f, a);
		sig.set(0, 1, f, b);
		mono[f] = (a + b) * 0.5f;
		/* Track 1 stays all zeros (silence edge case). */
	}

	/* 1. Exact numerical parity against direct quadratic reference (interior + tail + silence). */
	Vector<float> fftCurve = dsp.computeYinCmndf(sig, 0, 0, 1200, 34, 801);
	if (fftCurve.length != 768) { return 20; }
	float errMain = directYinMaxDiff(sig, 0, 0, 1200, 34, 801, fftCurve);
	if (errMain > 1.0e-6f) { return 21; }

	/* Tail crossing past buffer end (zero-padded frames). */
	Vector<float> tailCurve = dsp.computeYinCmndf(sig, 0, 1500, 400, 20, 300);
	float errTail = directYinMaxDiff(sig, 0, 1500, 400, 20, 300, tailCurve);
	if (errTail > 1.0e-6f) { return 22; }

	/* Silence returns 1.0f across all lags. */
	Vector<float> silentCurve = dsp.computeYinCmndf(sig, 1, 0, 512, 20, 200);
	for (int i = 0; i < silentCurve.length; i++) {
		if (Math.abs(silentCurve.get(i) - 1.0f) > 1.0e-6f) { return 23; }
	}

	/* 2. Zero-allocation caller-scratch reuse across 200 hops (Vector and Span). */
	var scratch = YinCmndfScratch(1200, 801);
	if (scratch.allocationCount() != 1 || scratch.fftSize() != 2048) { return 24; }
	Vector<float> reusedOut = [];
	float spanOut[768];
	for (int hop = 0; hop < 200; hop++) {
		int nVec = dsp.computeYinCmndfInto(sig, 0, 0, 1200, 34, 801, scratch, reusedOut);
		int nSpan = dsp.computeYinCmndfSpanInto(Span(mono), 1200, 34, 801, scratch, Span(spanOut));
		if (nVec != 768 || nSpan != 768) { return 25; }
	}
	if (scratch.allocationCount() != 1) { return 26; }
	for (int i = 0; i < 768; i++) {
		if (Math.abs(reusedOut.get(i) - fftCurve.get(i)) > 1.0e-6f) { return 27; }
		if (Math.abs(spanOut[i] - fftCurve.get(i)) > 1.0e-6f) { return 28; }
	}
	scratch.close();
	dsp.close();
	return 0;
}

int testIncrementalWsola() {
	int sampleRate = 48000;
	int channels = 2;
	int clipFrames = 24000;

	var fmt = RealtimeAudioFormat(sampleRate, channels);
	var limitsA = RealtimeClipTransportLimits(128, 4, 32, 32, 8, 256, 32);
	var limitsB = RealtimeClipTransportLimits(1024, 4, 32, 32, 8, 2048, 32);

	/* Transport A: 128-frame callbacks (exercises incremental WSOLA lag search). */
	var openA = RealtimeClipTransport.open(RealtimeClipTransportConfiguration(fmt, limitsA, REALTIME_CLIP_RETAIN_AT_END));
	if (!openA.succeeded()) { return 30; }
	var trA = openA.transport();

	/* Transport B: 1024-frame callbacks (exceeds hop size -> synchronous single-block search). */
	var openB = RealtimeClipTransport.open(RealtimeClipTransportConfiguration(fmt, limitsB, REALTIME_CLIP_RETAIN_AT_END));
	if (!openB.succeeded()) { trA.suspend(); trA.close(); return 31; }
	var trB = openB.transport();

	var openedClip = RealtimeClip.open(fmt, (long long)clipFrames);
	if (!openedClip.succeeded()) { trA.suspend(); trA.close(); trB.suspend(); trB.close(); return 32; }
	var clip = openedClip.clip();
	float ch0[24000];
	float ch1[24000];
	for (int i = 0; i < clipFrames; i++) {
		double t = (double)i / 48000.0;
		ch0[i] = (float)(0.45 * Math.sinDouble(6.283185307179586 * 220.0 * t) + 0.25 * Math.sinDouble(6.283185307179586 * 440.0 * t) + 0.1 * Math.sinDouble(6.283185307179586 * 660.0 * t));
		ch1[i] = (float)(0.45 * Math.sinDouble(6.283185307179586 * 220.0 * t + 0.4) + 0.25 * Math.sinDouble(6.283185307179586 * 440.0 * t) + 0.1 * Math.sinDouble(6.283185307179586 * 660.0 * t));
	}
	if (!clip.tryWriteChannel(0, 0LL, Span(ch0)) || !clip.tryWriteChannel(1, 0LL, Span(ch1))) {
		clip.close();
		trA.suspend();
		trA.close();
		trB.suspend();
		trB.close();
		return 32;
	}
	var stA = trA.stage(clip);
	var stB = trB.stage(clip);
	clip.close();
	if (!stA.succeeded() || !stB.succeeded()) { trA.suspend(); trA.close(); trB.suspend(); trB.close(); return 32; }
	var tokA = stA.token();
	var tokB = stB.token();

	if (trA.activate(tokA) != REALTIME_CLIP_TRANSPORT_OK || trB.activate(tokB) != REALTIME_CLIP_TRANSPORT_OK) { trA.suspend(); trA.close(); trB.suspend(); trB.close(); return 33; }
	if (trA.setSpeed(tokA, RealtimePlaybackSpeed(0.5)) != REALTIME_CLIP_TRANSPORT_OK || trB.setSpeed(tokB, RealtimePlaybackSpeed(0.5)) != REALTIME_CLIP_TRANSPORT_OK) { trA.suspend(); trA.close(); trB.suspend(); trB.close(); return 34; }
	if (trA.play(tokA) != REALTIME_CLIP_TRANSPORT_OK || trB.play(tokB) != REALTIME_CLIP_TRANSPORT_OK) { trA.suspend(); trA.close(); trB.suspend(); trB.close(); return 35; }

	Vector<float> outA = [];
	Vector<float> outB = [];
	outA.reserve(16384 * channels);
	outB.reserve(16384 * channels);

	const float emptyIn[1] = {0.0f};
	float blockA[256];
	for (int cb = 0; cb < 128; cb++) {
		struct AudioBlockView blk = {0, channels, 128, (unsigned long long)(cb * 128), 0ULL, 1ULL, 0ULL, 0u};
		RealtimeClipTransport.render(trA.renderer(), blk, Span(emptyIn, (size_t)0), Span(blockA));
		for (int i = 0; i < 256; i++) { outA.push(blockA[i]); }
	}
	float blockB[2048];
	for (int cb = 0; cb < 16; cb++) {
		struct AudioBlockView blk = {0, channels, 1024, (unsigned long long)(cb * 1024), 0ULL, 1ULL, 0ULL, 0u};
		RealtimeClipTransport.render(trB.renderer(), blk, Span(emptyIn, (size_t)0), Span(blockB));
		for (int i = 0; i < 2048; i++) { outB.push(blockB[i]); }
	}

	/* Verify bit-exact audio parity between incremental 128-frame WSOLA and full-hop WSOLA. */
	if (outA.length != outB.length) { trA.suspend(); trA.close(); trB.suspend(); trB.close(); return 38; }
	for (int i = 0; i < outA.length; i++) {
		if (outA.get(i) != outB.get(i)) { trA.suspend(); trA.close(); trB.suspend(); trB.close(); return 39; }
	}

	/* Verify incremental search actually spread lag evaluations across callbacks. */
	var telRes = trA.telemetry();
	if (!telRes.succeeded()) { trA.suspend(); trA.close(); trB.suspend(); trB.close(); return 40; }
	var tel = telRes.telemetry();
	if (tel.wsolaIncrementalHits() < 12ULL) { trA.suspend(); trA.close(); trB.suspend(); trB.close(); return 41; }
	if (tel.wsolaMaxLagsPerCallback() <= 0 || tel.wsolaMaxLagsPerCallback() > 96) { trA.suspend(); trA.close(); trB.suspend(); trB.close(); return 42; }

	/* Verify mid-hop speed change + loop wrap still match bit-for-bit. */
	if (trA.setLoop(tokA, RealtimePlaybackLoop.active(2000LL, 10000LL)) != REALTIME_CLIP_TRANSPORT_OK || trB.setLoop(tokB, RealtimePlaybackLoop.active(2000LL, 10000LL)) != REALTIME_CLIP_TRANSPORT_OK) { trA.suspend(); trA.close(); trB.suspend(); trB.close(); return 43; }
	if (trA.setSpeed(tokA, RealtimePlaybackSpeed(0.75)) != REALTIME_CLIP_TRANSPORT_OK || trB.setSpeed(tokB, RealtimePlaybackSpeed(0.75)) != REALTIME_CLIP_TRANSPORT_OK) { trA.suspend(); trA.close(); trB.suspend(); trB.close(); return 44; }
	for (int cb = 0; cb < 64; cb++) {
		struct AudioBlockView blk = {0, channels, 128, (unsigned long long)(16384 + cb * 128), 0ULL, 1ULL, 0ULL, 0u};
		RealtimeClipTransport.render(trA.renderer(), blk, Span(emptyIn, (size_t)0), Span(blockA));
		for (int i = 0; i < 256; i++) { outA.push(blockA[i]); }
	}
	for (int cb = 0; cb < 8; cb++) {
		struct AudioBlockView blk = {0, channels, 1024, (unsigned long long)(16384 + cb * 1024), 0ULL, 1ULL, 0ULL, 0u};
		RealtimeClipTransport.render(trB.renderer(), blk, Span(emptyIn, (size_t)0), Span(blockB));
		for (int i = 0; i < 2048; i++) { outB.push(blockB[i]); }
	}
	for (int i = 0; i < outA.length; i++) {
		if (outA.get(i) != outB.get(i)) { trA.suspend(); trA.close(); trB.suspend(); trB.close(); return 47; }
	}

	trA.suspend();
	trA.close();
	trB.suspend();
	trB.close();
	return 0;
}

int main() {
	int r1 = testAudioWatcherUi();
	if (r1 != 0) { return r1; }
	int r2 = testFftYinZeroAlloc();
	if (r2 != 0) { return r2; }
	int r3 = testIncrementalWsola();
	if (r3 != 0) { return r3; }
	return 0;
}
"""

LINUX_AUDIO_EFFECT_SOURCE = r"""
import Library.Media.Audio;
import Library.Media.Audio.AudioDevice;
import Library.Media.Audio.AudioDeviceWatcher;

class UiLog implements IAudioDeviceListener {
	public UiLog() {}
	public void onAudioInventoryReady(AudioDeviceInventory inventory) {}
	public void onAudioDeviceAdded(AudioDeviceDescriptor device) {}
	public void onAudioDeviceRemoved(AudioDeviceDescriptor device) {}
	public void onAudioDefaultDeviceChanged(AudioDeviceDescriptor? input, AudioDeviceDescriptor? output) {}
}

@ui
AudioDeviceInventory pollOnUi(AudioDeviceWatcher watcher, UiLog log) {
	watcher.poll(log);
	return watcher.latest();
}

@blocking(io)
int main() {
	var opened = Audio.createDevice();
	if (!opened.succeeded()) { return 0; }
	var provider = opened.provider();
	var watched = AudioDevices.watch(provider);
	if (watched.succeeded()) {
		var watcher = watched.watcher();
		var log = UiLog();
		pollOnUi(watcher, log);
		watcher.close();
	}
	provider.close();
	return 0;
}
"""


def _host_target_label() -> str:
    if sys.platform == "darwin":
        return "macos-aarch64" if os.uname().machine == "arm64" else "macos-x86_64"
    return "linux-x86_64"


def _transpile(source: Path, output_c: Path, target_label: str) -> tuple[subprocess.CompletedProcess, Path]:
    plan_path = output_c.with_suffix(".json")
    cmd = [
        sys.executable,
        "-m",
        "src.compiler.python.main",
        str(source),
        "--strict-imports",
        "--target",
        target_label,
        "--emit-link-plan",
        str(plan_path),
        "--no-cache",
        "-o",
        str(output_c),
    ]
    res = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=120)
    return res, plan_path


@pytest.mark.parametrize("sanitize", [False, True])
def test_fft_yin_incremental_wsola_and_ui_audio_watcher(sanitize: bool, tmp_path: Path) -> None:
    cc = "/usr/bin/clang" if sys.platform == "darwin" and Path("/usr/bin/clang").is_file() else shutil.which("clang")
    if not cc:
        pytest.skip("clang unavailable")
    source = tmp_path / "MediaCheck.btrc"
    source.write_text(MEDIA_CHECK_SOURCE, encoding="utf-8")
    out_c = tmp_path / "MediaCheck.c"
    res, plan_path = _transpile(source, out_c, _host_target_label())
    assert res.returncode == 0, res.stderr

    exe = tmp_path / ("MediaCheck_san" if sanitize else "MediaCheck")
    compile_flags = ["-O1", "-g", "-fsanitize=address,undefined", "-fno-omit-frame-pointer"] if sanitize else ["-O2"]
    link_flags = ["-fsanitize=address,undefined"] if sanitize else []
    NativePlanBuilder().build(
        plan_path=plan_path,
        generated_c=out_c,
        output=exe,
        cc=cc,
        compile_flags=compile_flags,
        link_flags=link_flags,
    )
    nix_on_apple = {"DEVELOPER_DIR", "SDKROOT", "NIX_CFLAGS_COMPILE", "NIX_LDFLAGS", "MACOSX_DEPLOYMENT_TARGET"}
    env = {k: v for k, v in os.environ.items() if sys.platform != "darwin" or k not in nix_on_apple}
    if sanitize:
        env["ASAN_OPTIONS"] = "detect_leaks=0:halt_on_error=1"
        env["UBSAN_OPTIONS"] = "print_stacktrace=1:halt_on_error=1"
    run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60, env=env)
    assert run.returncode == 0, f"exit={run.returncode} stdout={run.stdout!r} stderr={run.stderr!r}"


def test_linux_audio_device_changes_and_ui_watcher_transpile(tmp_path: Path) -> None:
    """Verifies btrc#322 (AlsaDeviceChanges @blocking(io)) and btrc#321 (@ui latest/poll) on linux-x86_64."""
    if not sys.platform.startswith("linux"):
        pytest.skip("linux-x86_64 host headers (<sys/inotify.h>) are only present on Linux hosts")
    source = tmp_path / "LinuxAudioCheck.btrc"
    source.write_text(LINUX_AUDIO_EFFECT_SOURCE, encoding="utf-8")
    linux_row = next(row for row in TARGET_ROWS if row.label == "linux-x86_64")
    with TargetEnvironment(linux_row, TargetToolchain(linux_row), tmp_path / "linux-target").applied():
        res, _ = _transpile(source, tmp_path / "LinuxAudioCheck.c", "linux-x86_64")
        assert res.returncode == 0, res.stderr


def test_fft_yin_wsola_and_ui_watcher_build_for_windows(tmp_path: Path) -> None:
    if not shutil.which("zig"):
        pytest.skip("zig unavailable for Windows build")
    source = tmp_path / "MediaWinCheck.btrc"
    source.write_text(MEDIA_CHECK_SOURCE, encoding="utf-8")
    windows_row = next(row for row in TARGET_ROWS if row.label == "windows-x86_64")
    with TargetEnvironment(windows_row, TargetToolchain(windows_row), tmp_path / "win-target").applied():
        res, plan_path = _transpile(source, tmp_path / "MediaWinCheck.c", "windows-x86_64")
        assert res.returncode == 0, res.stderr
        output = tmp_path / "MediaWinCheck.exe"
        NativePlanBuilder().build(
            plan_path=plan_path,
            generated_c=tmp_path / "MediaWinCheck.c",
            output=output,
            cc=["zig", "cc", "-target", "x86_64-windows-gnu"],
        )
        assert output.is_file() and output.stat().st_size > 0
