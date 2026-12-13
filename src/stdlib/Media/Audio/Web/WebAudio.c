/* WebAudio AudioWorklet backend for Library.Media.Audio.
 *
 * Uses a single canonical AudioWorkletProcessor script (returned by
 * btrcWebAudioWorkletSource) running on the browser's dedicated audio thread:
 * - When SharedArrayBuffer is available (crossOriginIsolated), output and
 *   optional capture PCM flow through a preallocated power-of-two lock-free
 *   SPSC ring with Atomics control words and zero allocations per quantum.
 * - When SharedArrayBuffer is unavailable, the same AudioWorkletProcessor
 *   recycles a fixed pool of transferable Float32Array chunks over MessagePort.
 * - On native hosts (outside Emscripten), the same C11 session state machine,
 *   entry-barrier stop, latency accounting, and quantum renderer run directly
 *   for strict C11 and ASan/UBSan testing alongside Node.js worklet verification. */
#include "WebAudio.h"

#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

enum BtrcWebAudioStatus {
    WebAudioOK = 0,
    WebAudioInvalid = 1,
    WebAudioStale = 2,
    WebAudioMissing = 3,
    WebAudioFormat = 4,
    WebAudioDenied = 5,
    WebAudioUnavailable = 6,
    WebAudioWrongState = 7,
    WebAudioBusy = 8,
    WebAudioFailed = 9,
    WebAudioIndeterminate = 10
};

enum {
    WebAudioInputGap = 1u,
    WebAudioOutputGap = 2u,
    WebAudioMaxSessions = 16
};

struct BtrcWebAudioSession {
    int slot;
    int inputs;
    int outputs;
    int rate;
    int frames;
    int inputLatencyFrames;
    int outputLatencyFrames;
    unsigned long long epoch;
    BtrcWebAudioCallback callback;
    atomic_int running;
    atomic_int activeCallbacks;
    atomic_int fault;
    atomic_ullong inputFrame;
    atomic_ullong outputFrame;
    float *inputScratch;
    float *outputScratch;
};

static atomic_ullong g_nextEpoch = 1;
static struct BtrcWebAudioSession *g_sessions[WebAudioMaxSessions];

static int g_testOverride = 0;
static double g_testBaseLatency = 0.0;
static double g_testOutputLatency = 0.0;

/* Canonical AudioWorkletProcessor source shared by Emscripten Blob registration
 * and host-side Node.js worklet verification. */
static const char kWorkletSourcePartA[] =
    "class BtrcAudioWorkletProcessor extends AudioWorkletProcessor {\n"
    "  constructor(options) {\n"
    "    super();\n"
    "    const opt = (options && options.processorOptions) || {};\n"
    "    this.mode = opt.mode || 'port';\n"
    "    this.outCh = opt.outputChannels || 2;\n"
    "    this.inCh = opt.inputChannels || 0;\n"
    "    this.stopped = false;\n"
    "    if (this.mode === 'sab' && opt.sab) {\n"
    "      this.ringFrames = opt.ringFrames || 2048;\n"
    "      this.mask = this.ringFrames - 1;\n"
    "      this.ctrl = new Int32Array(opt.sab, 0, 8);\n"
    "      this.outRing = new Float32Array(opt.sab, 32, this.ringFrames * this.outCh);\n"
    "      const inByteOffset = 32 + this.ringFrames * this.outCh * 4;\n"
    "      this.inRing = this.inCh > 0 ? new Float32Array(opt.sab, inByteOffset, this.ringFrames * this.inCh) : null;\n"
    "    } else {\n"
    "      this.queue = [];\n"
    "      this.head = null;\n"
    "      this.headFrame = 0;\n"
    "      this.headFrames = 0;\n"
    "      this.port.onmessage = (e) => {\n"
    "        const msg = e.data;\n"
    "        if (!msg) return;\n"
    "        if (msg.type === 'stop') { this.stopped = true; this.queue.length = 0; this.head = null; return; }\n"
    "        if (msg.type === 'chunk' && msg.pcm) { this.queue.push(msg.pcm); }\n"
    "      };\n"
    "    }\n"
    "  }\n";

static const char kWorkletSourcePartB[] =
    "  process(inputs, outputs) {\n"
    "    const out = outputs && outputs[0];\n"
    "    const frames = out && out[0] ? out[0].length : 128;\n"
    "    const chCount = out ? out.length : 0;\n"
    "    if (this.stopped) {\n"
    "      for (let c = 0; c < chCount; c++) out[c].fill(0);\n"
    "      return false;\n"
    "    }\n"
    "    if (this.mode === 'sab') {\n"
    "      if (Atomics.load(this.ctrl, 3) !== 0) {\n"
    "        this.stopped = true;\n"
    "        for (let c = 0; c < chCount; c++) out[c].fill(0);\n"
    "        return false;\n"
    "      }\n"
    "      const write = Atomics.load(this.ctrl, 0);\n"
    "      let read = Atomics.load(this.ctrl, 1);\n"
    "      const avail = (write - read) & this.mask;\n"
    "      const take = avail < frames ? avail : frames;\n"
    "      const outCh = this.outCh;\n"
    "      const mask = this.mask;\n"
    "      const ring = this.outRing;\n"
    "      for (let f = 0; f < take; f++) {\n"
    "        const base = ((read + f) & mask) * outCh;\n"
    "        for (let c = 0; c < chCount; c++) {\n"
    "          out[c][f] = c < outCh ? ring[base + c] : 0;\n"
    "        }\n"
    "      }\n"
    "      if (take < frames) {\n"
    "        for (let c = 0; c < chCount; c++) out[c].fill(0, take);\n"
    "        Atomics.add(this.ctrl, 2, 1);\n"
    "      }\n"
    "      if (take > 0) Atomics.store(this.ctrl, 1, (read + take) & mask);\n"
    "      if (this.inRing && inputs && inputs[0] && inputs[0].length > 0) {\n"
    "        const inp = inputs[0];\n"
    "        const inW = Atomics.load(this.ctrl, 4);\n"
    "        const inR = Atomics.load(this.ctrl, 5);\n"
    "        const free = (inR - inW - 1) & mask;\n"
    "        const put = free < frames ? free : frames;\n"
    "        const inCh = this.inCh;\n"
    "        for (let f = 0; f < put; f++) {\n"
    "          const base = ((inW + f) & mask) * inCh;\n"
    "          for (let c = 0; c < inCh; c++) {\n"
    "            this.inRing[base + c] = c < inp.length ? inp[c][f] : 0;\n"
    "          }\n"
    "        }\n"
    "        if (put < frames) Atomics.add(this.ctrl, 6, 1);\n"
    "        if (put > 0) Atomics.store(this.ctrl, 4, (inW + put) & mask);\n"
    "      }\n"
    "      return true;\n"
    "    }\n";

static const char kWorkletSourcePartC[] =
    "    let written = 0;\n"
    "    const outCh = this.outCh;\n"
    "    while (written < frames) {\n"
    "      if (!this.head) {\n"
    "        if (this.queue.length === 0) break;\n"
    "        this.head = this.queue.shift();\n"
    "        this.headFrame = 0;\n"
    "        this.headFrames = Math.floor(this.head.length / outCh);\n"
    "      }\n"
    "      const rem = this.headFrames - this.headFrame;\n"
    "      const need = frames - written;\n"
    "      const take = rem < need ? rem : need;\n"
    "      for (let f = 0; f < take; f++) {\n"
    "        const base = (this.headFrame + f) * outCh;\n"
    "        for (let c = 0; c < chCount; c++) {\n"
    "          out[c][written + f] = c < outCh ? this.head[base + c] : 0;\n"
    "        }\n"
    "      }\n"
    "      this.headFrame += take;\n"
    "      written += take;\n"
    "      if (this.headFrame >= this.headFrames) {\n"
    "        const done = this.head;\n"
    "        this.head = null;\n"
    "        this.port.postMessage({ type: 'recycle', pcm: done }, [done.buffer]);\n"
    "      }\n"
    "    }\n"
    "    if (written < frames) {\n"
    "      for (let c = 0; c < chCount; c++) out[c].fill(0, written);\n"
    "      this.port.postMessage({ type: 'underrun' });\n"
    "    }\n"
    "    return true;\n"
    "  }\n"
    "}\n"
    "registerProcessor('btrc-audio-worklet', BtrcAudioWorkletProcessor);\n";

static char g_workletJoined[sizeof(kWorkletSourcePartA) + sizeof(kWorkletSourcePartB) + sizeof(kWorkletSourcePartC)];
static atomic_int g_workletReady = 0;

const char *btrcWebAudioWorkletSource(void) {
    if (atomic_load_explicit(&g_workletReady, memory_order_acquire) == 0) {
        size_t a = sizeof(kWorkletSourcePartA) - 1;
        size_t b = sizeof(kWorkletSourcePartB) - 1;
        size_t c = sizeof(kWorkletSourcePartC) - 1;
        memcpy(g_workletJoined, kWorkletSourcePartA, a);
        memcpy(g_workletJoined + a, kWorkletSourcePartB, b);
        memcpy(g_workletJoined + a + b, kWorkletSourcePartC, c);
        g_workletJoined[a + b + c] = '\0';
        atomic_store_explicit(&g_workletReady, 1, memory_order_release);
    }
    return g_workletJoined;
}

#ifdef __EMSCRIPTEN__
#include <emscripten.h>

static struct BtrcWebAudioSession *lookupSlot(int slot) {
    if (slot < 0 || slot >= WebAudioMaxSessions)
        return NULL;
    return g_sessions[slot];
}

EMSCRIPTEN_KEEPALIVE float *btrcWebAudioInputScratchPtr(int slot) {
    struct BtrcWebAudioSession *s = lookupSlot(slot);
    return s ? s->inputScratch : NULL;
}

EMSCRIPTEN_KEEPALIVE float *btrcWebAudioOutputScratchPtr(int slot) {
    struct BtrcWebAudioSession *s = lookupSlot(slot);
    return s ? s->outputScratch : NULL;
}

EMSCRIPTEN_KEEPALIVE int btrcWebAudioRenderForJs(int slot, int frames, double currentTimeSeconds, unsigned flags) {
    struct BtrcWebAudioSession *s = lookupSlot(slot);
    if (!s || frames <= 0 || frames > s->frames)
        return 0;
    return btrcWebAudioDriveQuantum(s, s->inputs > 0 ? s->inputScratch : NULL, s->outputScratch,
                                    frames, currentTimeSeconds, flags);
}

EMSCRIPTEN_KEEPALIVE void btrcWebAudioReportFaultFromJs(int slot, int faultCode) {
    struct BtrcWebAudioSession *s = lookupSlot(slot);
    if (s && faultCode > WebAudioOK)
        atomic_store_explicit(&s->fault, faultCode, memory_order_release);
}

EM_JS(int, btrcWebAudioJsSampleRate, (void), {
    var Ctor = typeof AudioContext !== "undefined" ? AudioContext
        : (typeof webkitAudioContext !== "undefined" ? webkitAudioContext : null);
    if (!Ctor)
        return 48000;
    try {
        if (!globalThis.__btrcAudioCtx)
            globalThis.__btrcAudioCtx = new Ctor();
        var rate = Number(globalThis.__btrcAudioCtx.sampleRate || 48000);
        return (rate >= 8000 && rate <= 768000) ? Math.round(rate) : 48000;
    } catch (e) {
        return 48000;
    }
});

EM_JS(double, btrcWebAudioJsBaseLatency, (void), {
    var Ctor = typeof AudioContext !== "undefined" ? AudioContext
        : (typeof webkitAudioContext !== "undefined" ? webkitAudioContext : null);
    if (!Ctor)
        return 128.0 / 48000.0;
    try {
        if (!globalThis.__btrcAudioCtx)
            globalThis.__btrcAudioCtx = new Ctor();
        var v = Number(globalThis.__btrcAudioCtx.baseLatency || 0);
        return (v > 0 && isFinite(v)) ? v : (128.0 / (globalThis.__btrcAudioCtx.sampleRate || 48000.0));
    } catch (e) {
        return 128.0 / 48000.0;
    }
});

EM_JS(double, btrcWebAudioJsOutputLatency, (void), {
    if (!globalThis.__btrcAudioCtx)
        return 0.0;
    var v = Number(globalThis.__btrcAudioCtx.outputLatency || 0);
    return (v > 0 && isFinite(v)) ? v : 0.0;
});

EM_JS(int, btrcWebAudioJsInputSupported, (void), {
    return (typeof navigator !== "undefined" && navigator.mediaDevices &&
            typeof navigator.mediaDevices.getUserMedia === "function") ? 1 : 0;
});

EM_JS(int, btrcWebAudioJsStartSession, (int slot, int inputs, int outputs, int rate, int blockFrames, const char *workletSrcPtr), {
    var Ctor = typeof AudioContext !== "undefined" ? AudioContext
        : (typeof webkitAudioContext !== "undefined" ? webkitAudioContext : null);
    if (!Ctor)
        return 6;
    if (!globalThis.__btrcAudioSessions)
        globalThis.__btrcAudioSessions = {};
    try {
        var ctx = globalThis.__btrcAudioCtx;
        if (!ctx || ctx.state === "closed") {
            ctx = new Ctor({ latencyHint: "interactive", sampleRate: rate });
            globalThis.__btrcAudioCtx = ctx;
        }
        if (!ctx.audioWorklet || typeof AudioWorkletNode === "undefined")
            return 6;
        var workletSrc = UTF8ToString(workletSrcPtr);
        var state = {
            active: true,
            node: null,
            inputNode: null,
            mediaStream: null,
            timer: null,
            mode: "port",
            ctrl: null,
            outRing: null,
            inRing: null,
            ringFrames: 2048,
            pool: [],
            underruns: 0,
            overruns: 0
        };
        globalThis.__btrcAudioSessions[slot] = state;

        var ringFrames = 2048;
        while (ringFrames < blockFrames * 4) ringFrames *= 2;
        state.ringFrames = ringFrames;
        var useSab = typeof SharedArrayBuffer !== "undefined" && globalThis.crossOriginIsolated === true;
        var sab = null;
        if (useSab) {
            var totalBytes = 32 + ringFrames * (outputs + inputs) * 4;
            sab = new SharedArrayBuffer(totalBytes);
            state.mode = "sab";
            state.ctrl = new Int32Array(sab, 0, 8);
            state.outRing = new Float32Array(sab, 32, ringFrames * outputs);
            if (inputs > 0)
                state.inRing = new Float32Array(sab, 32 + ringFrames * outputs * 4, ringFrames * inputs);
        } else {
            for (var p = 0; p < 6; p++)
                state.pool.push(new Float32Array(blockFrames * outputs));
        }

        if (!ctx.__btrcWorkletReady) {
            var blob = new Blob([workletSrc], { type: "application/javascript" });
            var url = URL.createObjectURL(blob);
            ctx.__btrcWorkletReady = ctx.audioWorklet.addModule(url).then(function() {
                URL.revokeObjectURL(url);
            }, function(err) {
                URL.revokeObjectURL(url);
                ctx.__btrcWorkletReady = null;
                throw err;
            });
        }

        var pumpOnce = function() {
            if (!state.active || !state.node)
                return;
            if (ctx.state === "suspended" && typeof ctx.resume === "function")
                ctx.resume().catch(function() {});
            var outPtr = Module._btrcWebAudioOutputScratchPtr(slot);
            if (!outPtr)
                return;
            var inPtr = inputs > 0 ? Module._btrcWebAudioInputScratchPtr(slot) : 0;
            var targetLead = blockFrames * 2;
            if (targetLead < 512) targetLead = 512;

            if (state.mode === "sab") {
                var mask = state.ringFrames - 1;
                var w = Atomics.load(state.ctrl, 0);
                var r = Atomics.load(state.ctrl, 1);
                var queued = (w - r) & mask;
                var free = (r - w - 1) & mask;
                while (queued < targetLead && free >= blockFrames && state.active) {
                    var flags = 0;
                    var u = Atomics.exchange(state.ctrl, 2, 0);
                    if (u > 0) flags |= 2;
                    if (inputs > 0 && state.inRing && inPtr) {
                        var inW = Atomics.load(state.ctrl, 4);
                        var inR = Atomics.load(state.ctrl, 5);
                        var inAvail = (inW - inR) & mask;
                        var ov = Atomics.exchange(state.ctrl, 6, 0);
                        if (ov > 0 || inAvail < blockFrames) flags |= 1;
                        var inHeap = HEAPF32.subarray(inPtr >> 2, (inPtr >> 2) + blockFrames * inputs);
                        var copyIn = inAvail < blockFrames ? inAvail : blockFrames;
                        for (var f = 0; f < copyIn; f++) {
                            var srcOff = ((inR + f) & mask) * inputs;
                            for (var c = 0; c < inputs; c++)
                                inHeap[f * inputs + c] = state.inRing[srcOff + c];
                        }
                        if (copyIn < blockFrames)
                            inHeap.fill(0, copyIn * inputs);
                        if (copyIn > 0)
                            Atomics.store(state.ctrl, 5, (inR + copyIn) & mask);
                    }
                    if (!Module._btrcWebAudioRenderForJs(slot, blockFrames, ctx.currentTime || 0, flags))
                        break;
                    var outHeap = HEAPF32.subarray(outPtr >> 2, (outPtr >> 2) + blockFrames * outputs);
                    for (var f2 = 0; f2 < blockFrames; f2++) {
                        var dstOff = ((w + f2) & mask) * outputs;
                        for (var c2 = 0; c2 < outputs; c2++)
                            state.outRing[dstOff + c2] = outHeap[f2 * outputs + c2];
                    }
                    w = (w + blockFrames) & mask;
                    Atomics.store(state.ctrl, 0, w);
                    queued += blockFrames;
                    free -= blockFrames;
                }
            } else {
                while (state.pool.length > 0 && state.active) {
                    var flags2 = state.underruns > 0 ? 2 : 0;
                    state.underruns = 0;
                    if (inputs > 0) flags2 |= 1;
                    if (!Module._btrcWebAudioRenderForJs(slot, blockFrames, ctx.currentTime || 0, flags2))
                        break;
                    var chunk = state.pool.pop();
                    var srcHeap = HEAPF32.subarray(outPtr >> 2, (outPtr >> 2) + blockFrames * outputs);
                    chunk.set(srcHeap);
                    state.node.port.postMessage({ type: "chunk", pcm: chunk }, [chunk.buffer]);
                }
            }
        };

        ctx.__btrcWorkletReady.then(function() {
            if (!state.active)
                return;
            var node = new AudioWorkletNode(ctx, "btrc-audio-worklet", {
                numberOfInputs: inputs > 0 ? 1 : 0,
                numberOfOutputs: 1,
                outputChannelCount: [outputs],
                processorOptions: {
                    mode: state.mode,
                    outputChannels: outputs,
                    inputChannels: inputs,
                    ringFrames: state.ringFrames,
                    sab: sab
                }
            });
            state.node = node;
            if (state.mode === "port") {
                node.port.onmessage = function(ev) {
                    var m = ev.data;
                    if (!m) return;
                    if (m.type === "recycle" && m.pcm) {
                        if (state.active) {
                            state.pool.push(m.pcm);
                            pumpOnce();
                        }
                    } else if (m.type === "underrun") {
                        state.underruns++;
                    }
                };
            }
            node.connect(ctx.destination);
            if (inputs > 0 && navigator.mediaDevices && navigator.mediaDevices.getUserMedia) {
                navigator.mediaDevices.getUserMedia({ audio: { channelCount: inputs, echoCancellation: false, noiseSuppression: false, autoGainControl: false } })
                    .then(function(mediaStream) {
                        if (!state.active) {
                            mediaStream.getTracks().forEach(function(t) { t.stop(); });
                            return;
                        }
                        state.mediaStream = mediaStream;
                        state.inputNode = ctx.createMediaStreamSource(mediaStream);
                        state.inputNode.connect(node);
                    }, function() {
                        if (Module._btrcWebAudioReportFaultFromJs)
                            Module._btrcWebAudioReportFaultFromJs(slot, 5);
                    });
            }
            if (ctx.state === "suspended" && typeof ctx.resume === "function")
                ctx.resume().catch(function() {});
            pumpOnce();
            var intervalMs = Math.max(2, Math.floor((blockFrames * 500) / rate));
            state.timer = setInterval(pumpOnce, intervalMs);
        }, function() {
            if (Module._btrcWebAudioReportFaultFromJs)
                Module._btrcWebAudioReportFaultFromJs(slot, 6);
        });
        return 0;
    } catch (e) {
        return 9;
    }
});

EM_JS(void, btrcWebAudioJsStopSession, (int slot), {
    var map = globalThis.__btrcAudioSessions;
    if (!map || !map[slot])
        return;
    var state = map[slot];
    state.active = false;
    if (state.timer !== null) {
        clearInterval(state.timer);
        state.timer = null;
    }
    if (state.ctrl)
        Atomics.store(state.ctrl, 3, 1);
    if (state.node) {
        try {
            if (state.mode === "port")
                state.node.port.postMessage({ type: "stop" });
            state.node.disconnect();
        } catch (e) {}
        state.node = null;
    }
    if (state.inputNode) {
        try { state.inputNode.disconnect(); } catch (e) {}
        state.inputNode = null;
    }
    if (state.mediaStream) {
        try {
            state.mediaStream.getTracks().forEach(function(t) { t.stop(); });
        } catch (e) {}
        state.mediaStream = null;
    }
    delete map[slot];
});
#endif

void btrcWebAudioTestSetLatency(double baseSeconds, double outputSeconds) {
    g_testOverride = 1;
    g_testBaseLatency = baseSeconds > 0.0 ? baseSeconds : 0.0;
    g_testOutputLatency = outputSeconds > 0.0 ? outputSeconds : 0.0;
}

void btrcWebAudioTestResetLatency(void) {
    g_testOverride = 0;
    g_testBaseLatency = 0.0;
    g_testOutputLatency = 0.0;
}

int btrcWebAudioSampleRate(void) {
#ifdef __EMSCRIPTEN__
    return btrcWebAudioJsSampleRate();
#else
    return 48000;
#endif
}

double btrcWebAudioBaseLatencySeconds(void) {
    if (g_testOverride)
        return g_testBaseLatency;
#ifdef __EMSCRIPTEN__
    return btrcWebAudioJsBaseLatency();
#else
    return 128.0 / 48000.0;
#endif
}

double btrcWebAudioOutputLatencySeconds(void) {
    if (g_testOverride)
        return g_testOutputLatency;
#ifdef __EMSCRIPTEN__
    return btrcWebAudioJsOutputLatency();
#else
    return 0.0;
#endif
}

int btrcWebAudioInputSupported(void) {
#ifdef __EMSCRIPTEN__
    return btrcWebAudioJsInputSupported();
#else
    return 0;
#endif
}

int btrcWebAudioOpen(int inputs, int outputs, int rate, int frames, int exclusive,
                     unsigned long long *epoch, BtrcWebAudioSessionRef *result) {
    if (!result || !epoch)
        return WebAudioInvalid;
    *result = NULL;
    *epoch = 0;
    if (exclusive != 0)
        return WebAudioFormat;
    if (inputs < 0 || inputs > 256 || outputs < 1 || outputs > 256 ||
        rate < 8000 || rate > 768000 || frames < 16 || frames > 8192)
        return WebAudioInvalid;

    int slot = -1;
    for (int i = 0; i < WebAudioMaxSessions; i++) {
        if (g_sessions[i] == NULL) {
            slot = i;
            break;
        }
    }
    if (slot < 0)
        return WebAudioBusy;

    struct BtrcWebAudioSession *s = (struct BtrcWebAudioSession *)calloc(1, sizeof(*s));
    if (!s)
        return WebAudioFailed;
    s->slot = slot;
    s->inputs = inputs;
    s->outputs = outputs;
    s->rate = rate;
    s->frames = frames;
    double baseSec = btrcWebAudioBaseLatencySeconds();
    double outSec = btrcWebAudioOutputLatencySeconds();
    int baseFrames = baseSec > 0.0 ? (int)(baseSec * (double)rate + 0.5) : 0;
    int outFrames = outSec > 0.0 ? (int)(outSec * (double)rate + 0.5) : 0;
    s->inputLatencyFrames = inputs > 0 ? baseFrames : 0;
    s->outputLatencyFrames = baseFrames + outFrames;
    atomic_init(&s->running, 0);
    atomic_init(&s->activeCallbacks, 0);
    atomic_init(&s->fault, WebAudioOK);
    atomic_init(&s->inputFrame, 0);
    atomic_init(&s->outputFrame, 0);

    size_t outCount = (size_t)frames * (size_t)outputs;
    s->outputScratch = (float *)calloc(outCount, sizeof(float));
    if (!s->outputScratch) {
        free(s);
        return WebAudioFailed;
    }
    if (inputs > 0) {
        size_t inCount = (size_t)frames * (size_t)inputs;
        s->inputScratch = (float *)calloc(inCount, sizeof(float));
        if (!s->inputScratch) {
            free(s->outputScratch);
            free(s);
            return WebAudioFailed;
        }
    }

    unsigned long long epochValue = atomic_load_explicit(&g_nextEpoch, memory_order_relaxed);
    while (epochValue && !atomic_compare_exchange_weak_explicit(&g_nextEpoch, &epochValue, epochValue + 1,
                                                                memory_order_relaxed, memory_order_relaxed)) {
    }
    if (!epochValue) {
        free(s->inputScratch);
        free(s->outputScratch);
        free(s);
        return WebAudioFailed;
    }
    s->epoch = epochValue;
    g_sessions[slot] = s;
    *epoch = epochValue;
    *result = s;
    return WebAudioOK;
}

int btrcWebAudioSetCallback(BtrcWebAudioSessionRef session, const void *data, unsigned size) {
    if (!session || !data || size != sizeof(BtrcWebAudioCallback) || session->callback.process)
        return WebAudioInvalid;
    memcpy(&session->callback, data, sizeof(session->callback));
    return WebAudioOK;
}

int btrcWebAudioStart(BtrcWebAudioSessionRef session) {
    if (!session || !session->callback.process)
        return WebAudioWrongState;
    int expected = 0;
    if (!atomic_compare_exchange_strong_explicit(&session->running, &expected, 1,
                                                 memory_order_acq_rel, memory_order_acquire))
        return WebAudioWrongState;
#ifdef __EMSCRIPTEN__
    int status = btrcWebAudioJsStartSession(session->slot, session->inputs, session->outputs,
                                            session->rate, session->frames, btrcWebAudioWorkletSource());
    if (status != WebAudioOK) {
        atomic_store_explicit(&session->running, 0, memory_order_release);
        return status;
    }
#endif
    return WebAudioOK;
}

int btrcWebAudioStop(BtrcWebAudioSessionRef session) {
    if (!session)
        return WebAudioInvalid;
    atomic_store_explicit(&session->running, 0, memory_order_release);
#ifdef __EMSCRIPTEN__
    btrcWebAudioJsStopSession(session->slot);
#endif
    return WebAudioOK;
}

int btrcWebAudioFault(BtrcWebAudioSessionRef session) {
    if (!session)
        return WebAudioInvalid;
    return atomic_load_explicit(&session->fault, memory_order_acquire);
}

unsigned long long btrcWebAudioEpoch(BtrcWebAudioSessionRef session) {
    return session ? session->epoch : 0;
}

int btrcWebAudioInputLatencyFrames(BtrcWebAudioSessionRef session) {
    return session && session->inputLatencyFrames > 0 ? session->inputLatencyFrames : 0;
}

int btrcWebAudioOutputLatencyFrames(BtrcWebAudioSessionRef session) {
    return session && session->outputLatencyFrames > 0 ? session->outputLatencyFrames : 0;
}

int btrcWebAudioClose(BtrcWebAudioSessionRef session) {
    if (!session)
        return WebAudioOK;
    if (atomic_load_explicit(&session->running, memory_order_acquire) != 0)
        btrcWebAudioStop(session);
    if (atomic_load_explicit(&session->activeCallbacks, memory_order_acquire) != 0)
        return WebAudioBusy;
    if (session->slot >= 0 && session->slot < WebAudioMaxSessions && g_sessions[session->slot] == session)
        g_sessions[session->slot] = NULL;
    free(session->inputScratch);
    free(session->outputScratch);
    free(session);
    return WebAudioOK;
}

int btrcWebAudioDriveQuantum(BtrcWebAudioSessionRef session, const float *input, float *output,
                             int frames, double currentTimeSeconds, unsigned flags) {
    if (!session || !output || frames <= 0)
        return 0;
    memset(output, 0, (size_t)frames * (size_t)session->outputs * sizeof(float));
    atomic_fetch_add_explicit(&session->activeCallbacks, 1, memory_order_acq_rel);
    int rendered = 0;
    if (atomic_load_explicit(&session->running, memory_order_acquire) == 1 &&
        session->callback.process != NULL &&
        atomic_load_explicit(&session->fault, memory_order_acquire) == WebAudioOK) {
        unsigned long long baseHostNs = currentTimeSeconds > 0.0
            ? (unsigned long long)(currentTimeSeconds * 1000000000.0)
            : 0ULL;
        for (int offset = 0; offset < frames; offset += session->frames) {
            int sliceFrames = frames - offset;
            if (sliceFrames > session->frames)
                sliceFrames = session->frames;
            unsigned long long outPos = atomic_fetch_add_explicit(&session->outputFrame,
                                                                  (unsigned long long)sliceFrames,
                                                                  memory_order_relaxed);
            unsigned long long inPos = session->inputs > 0
                ? atomic_fetch_add_explicit(&session->inputFrame,
                                            (unsigned long long)sliceFrames,
                                            memory_order_relaxed)
                : 0ULL;
            BtrcWebAudioPeriod period;
            period.input = (session->inputs > 0 && input != NULL)
                ? input + (size_t)offset * (size_t)session->inputs
                : NULL;
            period.output = output + (size_t)offset * (size_t)session->outputs;
            period.frames = sliceFrames;
            period.inputChannels = session->inputs;
            period.outputChannels = session->outputs;
            period.flags = offset == 0 ? flags : 0u;
            period.inputFrame = inPos;
            period.outputFrame = outPos;
            period.hostNanoseconds = baseHostNs + (unsigned long long)offset * 1000000000ULL / (unsigned long long)session->rate;
            session->callback.process(session->callback.context, &period);
            rendered += sliceFrames;
        }
    }
    atomic_fetch_sub_explicit(&session->activeCallbacks, 1, memory_order_release);
    return rendered;
}
