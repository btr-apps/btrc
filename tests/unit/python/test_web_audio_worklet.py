"""WebAudio AudioWorklet backend verification: web-wasm32 transpilation, strict C11 runtime + ASan/UBSan, and Node.js AudioWorkletProcessor execution."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.harness.native import NativeBindingPackage
from tests.harness.toolchains import HOST_C_COMPILERS

ROOT = Path(__file__).resolve().parents[3]
WEB_AUDIO_DIR = ROOT / "src" / "stdlib" / "Media" / "Audio" / "Web"
WEB_AUDIO_C = WEB_AUDIO_DIR / "WebAudio.c"
CONFORMANCE = ROOT / "tests" / "native" / "audio" / "NativeAudioDeviceConformance.btrc"


def _clean_env() -> dict[str, str]:
    return {
        key: value
        for key, value in os.environ.items()
        if key not in {"SDKROOT", "DEVELOPER_DIR"}
    }


def _build_and_run_c_harness(tmp_path: Path, compiler: str, *, sanitize: bool) -> str:
    harness = tmp_path / "web_audio_harness.c"
    harness.write_text(
        r"""
#include "WebAudio.h"
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <string.h>

typedef struct ToneState {
    int calls;
    unsigned lastFlags;
    unsigned long long lastOutputFrame;
    unsigned long long lastHostNs;
    float gain;
} ToneState;

static int renderTone(void *raw, const BtrcWebAudioPeriod *period) {
    ToneState *state = (ToneState *)raw;
    state->calls++;
    state->lastFlags = period->flags;
    state->lastOutputFrame = period->outputFrame;
    state->lastHostNs = period->hostNanoseconds;
    for (int f = 0; f < period->frames; f++) {
        float inL = (period->input && period->inputChannels > 0) ? period->input[f * period->inputChannels] : 0.0f;
        float base = (float)(period->outputFrame + (unsigned long long)f) * 0.001f;
        for (int c = 0; c < period->outputChannels; c++) {
            period->output[f * period->outputChannels + c] = (base + inL) * state->gain + (float)c * 0.25f;
        }
    }
    return 0;
}

int main(int argc, char **argv) {
    if (argc > 1 && strcmp(argv[1], "--dump-worklet") == 0) {
        fputs(btrcWebAudioWorkletSource(), stdout);
        return 0;
    }

    assert(btrcWebAudioSampleRate() == 48000);
    btrcWebAudioTestSetLatency(0.005, 0.010);
    assert(fabs(btrcWebAudioBaseLatencySeconds() - 0.005) < 1e-9);
    assert(fabs(btrcWebAudioOutputLatencySeconds() - 0.010) < 1e-9);

    /* Exclusive mode must be rejected with AudioFormat (4). */
    unsigned long long epoch = 99ULL;
    BtrcWebAudioSessionRef rejected = NULL;
    assert(btrcWebAudioOpen(0, 2, 48000, 128, 1, &epoch, &rejected) == 4);
    assert(rejected == NULL && epoch == 0ULL);

    /* Invalid channel/rate/frame bounds must fail cleanly. */
    assert(btrcWebAudioOpen(0, 0, 48000, 128, 0, &epoch, &rejected) == 1);
    assert(btrcWebAudioOpen(0, 2, 1000, 128, 0, &epoch, &rejected) == 1);
    assert(btrcWebAudioOpen(0, 2, 48000, 8, 0, &epoch, &rejected) == 1);

    /* Open duplex 2-in/2-out 128-frame session at 48 kHz. */
    BtrcWebAudioSessionRef session = NULL;
    assert(btrcWebAudioOpen(2, 2, 48000, 128, 0, &epoch, &session) == 0);
    assert(session != NULL && epoch > 0ULL && btrcWebAudioEpoch(session) == epoch);
    assert(btrcWebAudioInputLatencyFrames(session) == 240);
    assert(btrcWebAudioOutputLatencyFrames(session) == 720);

    /* Starting before callback registration fails with WrongState (7). */
    assert(btrcWebAudioStart(session) == 7);

    ToneState state = {0, 0u, 0ULL, 0ULL, 1.0f};
    BtrcWebAudioCallback cb = {renderTone, &state};
    assert(btrcWebAudioSetCallback(session, &cb, (unsigned)sizeof(cb)) == 0);
    /* Duplicate callback registration rejected. */
    assert(btrcWebAudioSetCallback(session, &cb, (unsigned)sizeof(cb)) == 1);
    assert(btrcWebAudioStart(session) == 0);
    /* Duplicate start rejected. */
    assert(btrcWebAudioStart(session) == 7);

    /* Drive a 256-frame quantum (slices into two 128-frame periods). */
    float inPcm[512];
    float outPcm[512];
    for (int i = 0; i < 512; i++) {
        inPcm[i] = 0.5f;
        outPcm[i] = -9.0f;
    }
    int rendered = btrcWebAudioDriveQuantum(session, inPcm, outPcm, 256, 1.5, 2u);
    assert(rendered == 256);
    assert(state.calls == 2);
    assert(state.lastOutputFrame == 128ULL);
    assert(state.lastFlags == 0u);
    assert(state.lastHostNs == 1500000000ULL + 128ULL * 1000000000ULL / 48000ULL);
    assert(fabsf(outPcm[0] - 0.5f) < 1e-6f);
    assert(fabsf(outPcm[1] - 0.75f) < 1e-6f);
    assert(fabsf(outPcm[256] - (0.128f + 0.5f)) < 1e-5f);
    assert(fabsf(outPcm[257] - (0.128f + 0.5f + 0.25f)) < 1e-5f);

    /* Stop enforces entry barrier: further quanta write silence and do not call callback. */
    assert(btrcWebAudioStop(session) == 0);
    int callsAfterStop = state.calls;
    for (int i = 0; i < 512; i++) outPcm[i] = 1.0f;
    assert(btrcWebAudioDriveQuantum(session, inPcm, outPcm, 128, 2.0, 0u) == 0);
    assert(state.calls == callsAfterStop);
    for (int i = 0; i < 256; i++) assert(outPcm[i] == 0.0f);

    assert(btrcWebAudioFault(session) == 0);
    assert(btrcWebAudioClose(session) == 0);
    btrcWebAudioTestResetLatency();

    const char *src = btrcWebAudioWorkletSource();
    assert(src != NULL && strstr(src, "registerProcessor('btrc-audio-worklet'") != NULL);
    puts("PASS WebAudioC11");
    return 0;
}
""",
        encoding="utf-8",
    )
    exe = tmp_path / (
        "web_audio_san" if sanitize else f"web_audio_{Path(compiler).name}"
    )
    san = (
        [
            "-fsanitize=address,undefined",
            "-fno-sanitize-recover=all",
            "-fno-omit-frame-pointer",
        ]
        if sanitize
        else []
    )
    built = subprocess.run(
        [
            compiler,
            "-std=c11",
            "-pedantic-errors",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-O2",
            *san,
            f"-I{WEB_AUDIO_DIR}",
            str(harness),
            str(WEB_AUDIO_C),
            "-lm",
            "-o",
            str(exe),
        ],
        cwd=ROOT,
        env=_clean_env(),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert built.returncode == 0, built.stderr
    ran = subprocess.run(
        [str(exe)], env=_clean_env(), capture_output=True, text=True, timeout=30
    )
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert ran.stdout == "PASS WebAudioC11\n"
    dumped = subprocess.run(
        [str(exe), "--dump-worklet"],
        env=_clean_env(),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert dumped.returncode == 0, dumped.stderr
    return dumped.stdout


@pytest.mark.skipif(not HOST_C_COMPILERS, reason="requires GCC or Clang")
@pytest.mark.parametrize("compiler", HOST_C_COMPILERS)
def test_web_audio_c11_engine_compiles_and_passes(
    tmp_path: Path, compiler: str
) -> None:
    worklet_src = _build_and_run_c_harness(tmp_path, compiler, sanitize=False)
    assert "BtrcAudioWorkletProcessor" in worklet_src


@pytest.mark.skipif(
    sys.platform != "darwin", reason="darwin system clang ASan+UBSan verification"
)
def test_web_audio_c11_engine_sanitized_darwin(tmp_path: Path) -> None:
    _build_and_run_c_harness(tmp_path, "/usr/bin/clang", sanitize=True)


@pytest.mark.skipif(
    not HOST_C_COMPILERS or shutil.which("node") is None,
    reason="requires C compiler and node",
)
def test_web_audio_worklet_processor_js_in_node(tmp_path: Path) -> None:
    worklet_src = _build_and_run_c_harness(
        tmp_path, HOST_C_COMPILERS[0], sanitize=False
    )
    worklet_file = tmp_path / "btrc_worklet.js"
    worklet_file.write_text(worklet_src, encoding="utf-8")

    runner = tmp_path / "run_worklet.mjs"
    runner.write_text(
        f"""
import fs from 'node:fs';
import vm from 'node:vm';
import assert from 'node:assert/strict';

const source = fs.readFileSync({json.dumps(str(worklet_file))}, 'utf8');
const registered = {{}};

class AudioWorkletProcessor {{
  constructor() {{
    this.posted = [];
    this.port = {{
      onmessage: null,
      postMessage: (msg, transfer) => {{ this.posted.push({{ msg, transfer }}); }},
    }};
  }}
}}

const sandbox = {{
  AudioWorkletProcessor,
  Atomics,
  Int32Array,
  Float32Array,
  SharedArrayBuffer,
  Math,
  registerProcessor: (name, ctor) => {{ registered[name] = ctor; }},
}};
vm.runInNewContext(source, sandbox);

const Proc = registered['btrc-audio-worklet'];
assert.ok(Proc, 'btrc-audio-worklet must register');

// 1. SharedArrayBuffer lock-free SPSC ring mode (output + duplex capture + underrun + stop).
const ringFrames = 256;
const outCh = 2;
const inCh = 2;
const sab = new SharedArrayBuffer(32 + ringFrames * (outCh + inCh) * 4);
const ctrl = new Int32Array(sab, 0, 8);
const outRing = new Float32Array(sab, 32, ringFrames * outCh);
const inRing = new Float32Array(sab, 32 + ringFrames * outCh * 4, ringFrames * inCh);

for (let f = 0; f < 128; f++) {{
  outRing[f * 2] = (f + 1) * 0.005;
  outRing[f * 2 + 1] = -(f + 1) * 0.0025;
}}
Atomics.store(ctrl, 0, 128);

const sabProc = new Proc({{
  processorOptions: {{ mode: 'sab', outputChannels: outCh, inputChannels: inCh, ringFrames, sab }},
}});

const inL = new Float32Array(128).fill(0.25);
const inR = new Float32Array(128).fill(-0.75);
const outL = new Float32Array(128);
const outR = new Float32Array(128);
assert.equal(sabProc.process([[inL, inR]], [[outL, outR]]), true);
assert.equal(Atomics.load(ctrl, 1), 128);
assert.equal(Atomics.load(ctrl, 2), 0);
assert.equal(Atomics.load(ctrl, 4), 128);
assert.ok(Math.abs(outL[0] - 0.005) < 1e-6);
assert.ok(Math.abs(outR[127] - (-128 * 0.0025)) < 1e-6);
assert.ok(Math.abs(inRing[0] - 0.25) < 1e-6);
assert.ok(Math.abs(inRing[1] - (-0.75)) < 1e-6);

// Empty ring triggers underrun counter and outputs silence.
outL.fill(1.0);
outR.fill(1.0);
assert.equal(sabProc.process([], [[outL, outR]]), true);
assert.equal(Atomics.load(ctrl, 2), 1);
assert.equal(outL[0], 0);
assert.equal(outR[127], 0);

// Atomic stop flag halts worklet cleanly.
Atomics.store(ctrl, 3, 1);
assert.equal(sabProc.process([], [[outL, outR]]), false);

// 2. MessagePort transferable chunk-pool fallback mode.
const portProc = new Proc({{ processorOptions: {{ mode: 'port', outputChannels: 2, inputChannels: 0 }} }});
const chunk = new Float32Array(128 * 2);
for (let f = 0; f < 128; f++) {{
  chunk[f * 2] = 0.5;
  chunk[f * 2 + 1] = -0.5;
}}
portProc.port.onmessage({{ data: {{ type: 'chunk', pcm: chunk }} }});
const pOutL = new Float32Array(128);
const pOutR = new Float32Array(128);
assert.equal(portProc.process([], [[pOutL, pOutR]]), true);
assert.equal(pOutL[0], 0.5);
assert.equal(pOutR[127], -0.5);
assert.equal(portProc.posted.length, 1);
assert.equal(portProc.posted[0].msg.type, 'recycle');

// Empty port queue reports underrun and writes silence.
pOutL.fill(1.0);
assert.equal(portProc.process([], [[pOutL, pOutR]]), true);
assert.equal(pOutL[0], 0);
assert.equal(portProc.posted[1].msg.type, 'underrun');

// Stop message halts processor.
portProc.port.onmessage({{ data: {{ type: 'stop' }} }});
assert.equal(portProc.process([], [[pOutL, pOutR]]), false);

console.log('PASS WebAudioWorkletJS');
""",
        encoding="utf-8",
    )
    ran = subprocess.run(
        ["node", str(runner)], capture_output=True, text=True, timeout=30
    )
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert ran.stdout == "PASS WebAudioWorkletJS\n"


def _stub_emscripten_sysroot(root: Path) -> Path:
    inc = root / "include"
    (inc / "emscripten").mkdir(parents=True, exist_ok=True)
    (inc / "emscripten.h").write_text("/* stub */\n", encoding="utf-8")
    (inc / "emscripten" / "version.h").write_text("/* stub */\n", encoding="utf-8")
    (inc / "stdlib.h").write_text(
        "#pragma once\n#include <stddef.h>\nvoid *calloc(size_t, size_t);\nvoid *malloc(size_t);\nvoid free(void *);\n",
        encoding="utf-8",
    )
    (inc / "string.h").write_text(
        "#pragma once\n#include <stddef.h>\nvoid *memcpy(void *, const void *, size_t);\nvoid *memset(void *, int, size_t);\nint memcmp(const void *, const void *, size_t);\n",
        encoding="utf-8",
    )
    (inc / "errno.h").write_text(
        "#pragma once\n#define EBUSY 16\n#define ENOTSUP 95\n#define ETIMEDOUT 110\n",
        encoding="utf-8",
    )
    (inc / "sched.h").write_text(
        "#pragma once\nint sched_yield(void);\n", encoding="utf-8"
    )
    (inc / "unistd.h").write_text(
        "#pragma once\n#define _SC_NPROCESSORS_ONLN 84\nlong sysconf(int);\n",
        encoding="utf-8",
    )
    (inc / "time.h").write_text(
        "#pragma once\ntypedef long long time_t;\nstruct timespec { time_t tv_sec; long tv_nsec; };\n"
        "#define CLOCK_REALTIME 0\n#define TIME_UTC 1\n"
        "int clock_gettime(int, struct timespec *);\n"
        "int timespec_get(struct timespec *, int);\n"
        "int nanosleep(const struct timespec *, struct timespec *);\n",
        encoding="utf-8",
    )
    (inc / "pthread.h").write_text(
        "#pragma once\n#include <time.h>\n"
        "typedef unsigned long pthread_t;\n"
        "typedef struct { int v; } pthread_mutex_t;\n"
        "typedef struct { int v; } pthread_cond_t;\n"
        "typedef struct { int v; } pthread_attr_t;\n"
        "typedef struct { int v; } pthread_mutexattr_t;\n"
        "typedef struct { int v; } pthread_condattr_t;\n"
        "pthread_t pthread_self(void);\n"
        "int pthread_equal(pthread_t, pthread_t);\n"
        "int pthread_mutex_init(pthread_mutex_t *, const pthread_mutexattr_t *);\n"
        "int pthread_mutex_destroy(pthread_mutex_t *);\n"
        "int pthread_mutex_lock(pthread_mutex_t *);\n"
        "int pthread_mutex_trylock(pthread_mutex_t *);\n"
        "int pthread_mutex_unlock(pthread_mutex_t *);\n"
        "int pthread_cond_init(pthread_cond_t *, const pthread_condattr_t *);\n"
        "int pthread_cond_destroy(pthread_cond_t *);\n"
        "int pthread_cond_wait(pthread_cond_t *, pthread_mutex_t *);\n"
        "int pthread_cond_timedwait(pthread_cond_t *, pthread_mutex_t *, const struct timespec *);\n"
        "int pthread_cond_signal(pthread_cond_t *);\n"
        "int pthread_cond_broadcast(pthread_cond_t *);\n"
        "int pthread_create(pthread_t *, const pthread_attr_t *, void *(*)(void *), void *);\n"
        "int pthread_join(pthread_t, void **);\n"
        "int pthread_detach(pthread_t);\n",
        encoding="utf-8",
    )
    return root


def test_web_audio_provider_transpiles_for_web_wasm32(tmp_path: Path) -> None:
    NativeBindingPackage.require_reader()
    out_c = tmp_path / "web_audio.c"
    out_plan = tmp_path / "web_audio.json"
    web_sysroot = _stub_emscripten_sysroot(tmp_path / "web-sysroot")
    env = {
        **os.environ,
        "BTRC_NATIVE_TARGET": "wasm32-unknown-emscripten",
        "BTRC_NATIVE_SYSROOT": str(web_sysroot),
    }
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "src.compiler.python.main",
            "--no-cache",
            "--strict-imports",
            "--target",
            "web-wasm32",
            str(CONFORMANCE),
            "--emit-link-plan",
            str(out_plan),
            "-o",
            str(out_c),
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    plan = json.loads(out_plan.read_text(encoding="utf-8"))
    unit_paths = [Path(unit["path"]).name for unit in plan.get("units", [])]
    assert "WebAudio.c" in unit_paths, unit_paths
    assert "DeviceChanges.c" in unit_paths, unit_paths
    emitted = out_c.read_text(encoding="utf-8")
    assert "btrcWebAudioOpen" in emitted
    assert "btrcWebAudioStart" in emitted
    assert "btrcWebAudioStop" in emitted
    assert "btrcAudioCopyFrames" in emitted
