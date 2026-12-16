/* WebAudio AudioWorklet backend for Library.Media.Audio.
 *
 * Uses a single canonical AudioWorkletProcessor script (returned by
 * btrcWebAudioWorkletSource) running on the browser's dedicated audio thread:
 * - When SharedArrayBuffer is available (crossOriginIsolated), output and
 *   optional capture PCM flow through a preallocated power-of-two lock-free
 *   SPSC ring with Atomics control words and zero allocations per quantum.
 * - When SharedArrayBuffer is unavailable, the same AudioWorkletProcessor
 *   recycles a fixed pool of transferable Float32Array chunks over MessagePort.
 * - On native hosts (outside Emscripten), the same btrc session state machine,
 *   entry-barrier stop, latency accounting, and quantum renderer run directly
 *   for strict C11 and ASan/UBSan testing alongside Node.js worklet verification. */
#include "WebAudio.h"

#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include <stdbool.h>

/* The session and the callback gate are one allocation. Only this boundary
 * touches atomics, calls the C function pointer or enters the browser. */
typedef struct {
    BtrcWebAudioCallback callback;
    atomic_int running, active, fault;
    atomic_ullong frame;
} WebGate;

static atomic_ullong nextEpoch = 1;
static unsigned long long webEpochLoad(void) { return atomic_load_explicit(&nextEpoch, memory_order_relaxed); }
static bool webEpochClaim(unsigned long long *value) {
    return atomic_compare_exchange_weak_explicit(&nextEpoch, value, *value + 1, memory_order_relaxed, memory_order_relaxed);
}
static bool webBound(WebGate *gate) { return gate->callback.process != NULL; }
static unsigned webCallbackSize(void) { return (unsigned)sizeof(BtrcWebAudioCallback); }
static void webInstall(WebGate *gate, const void *data) { memcpy(&gate->callback, data, sizeof(gate->callback)); }
static bool webAdmit(WebGate *gate) {
    int idle = 0;
    return atomic_compare_exchange_strong_explicit(&gate->running, &idle, 1, memory_order_acq_rel, memory_order_acquire);
}
static bool webRunning(WebGate *gate) { return atomic_load_explicit(&gate->running, memory_order_acquire) != 0; }
static void webSuspend(WebGate *gate) { atomic_store_explicit(&gate->running, 0, memory_order_release); }
static void webEnter(WebGate *gate) { atomic_fetch_add_explicit(&gate->active, 1, memory_order_acq_rel); }
static void webLeave(WebGate *gate) { atomic_fetch_sub_explicit(&gate->active, 1, memory_order_release); }
static bool webBusy(WebGate *gate) { return atomic_load_explicit(&gate->active, memory_order_acquire) != 0; }
static int webFault(WebGate *gate) { return atomic_load_explicit(&gate->fault, memory_order_acquire); }
static void webSetFault(WebGate *gate, int code) { atomic_store_explicit(&gate->fault, code, memory_order_release); }
static unsigned long long webAdvance(WebGate *gate, int frames) {
    return atomic_fetch_add_explicit(&gate->frame, (unsigned long long)frames, memory_order_relaxed);
}
static void webProcess(WebGate *gate, const float *input, float *output, int frames, int inputs, int outputs,
                       unsigned flags, unsigned long long inputFrame, unsigned long long outputFrame,
                       unsigned long long host) {
    BtrcWebAudioPeriod period = {input, output, frames, inputs, outputs, flags, inputFrame, outputFrame, host};
    gate->callback.process(gate->callback.context, &period);
}
static BtrcWebAudioSessionRef webAllocate(void);
static double webMetric(int field);
struct WebRegistry;
struct WebWorklet;
static struct WebRegistry *webRegistry(void);
static int webStartWorklet(const struct BtrcWebAudioSession *, const struct WebWorklet *);
static void webStopWorklet(int);
#include "WebAudioPolicy.generated.h"

static WebRegistry registry;
static WebRegistry *webRegistry(void) { return &registry; }
static BtrcWebAudioSessionRef webAllocate(void) {
    struct { BtrcWebAudioSession session; WebGate gate; } *owner = calloc(1, sizeof(*owner));
    if (!owner) return NULL;
    atomic_init(&owner->gate.running, 0);
    atomic_init(&owner->gate.active, 0);
    atomic_init(&owner->gate.fault, WEB_OK);
    atomic_init(&owner->gate.frame, 0);
    owner->session.gate = &owner->gate;
    return &owner->session;
}

/* Canonical AudioWorkletProcessor source shared by Emscripten Blob registration
 * and host-side Node.js worklet verification. */
#define WORKLET_SETUP \
    "class BtrcAudioWorkletProcessor extends AudioWorkletProcessor {\n" \
    "  constructor(options) {\n" \
    "    super();\n" \
    "    const opt = (options && options.processorOptions) || {};\n" \
    "    this.mode = opt.mode || 'port';\n" \
    "    this.outCh = opt.outputChannels || 2;\n" \
    "    this.inCh = opt.inputChannels || 0;\n" \
    "    this.stopped = false;\n" \
    "    if (this.mode === 'sab' && opt.sab) {\n" \
    "      this.ringFrames = opt.ringFrames || 2048;\n" \
    "      this.mask = this.ringFrames - 1;\n" \
    "      const controlBytes = opt.controlBytes || 32;\n" \
    "      this.ctrl = new Int32Array(opt.sab, 0, controlBytes >>> 2);\n" \
    "      this.outRing = new Float32Array(opt.sab, controlBytes, this.ringFrames * this.outCh);\n" \
    "      const inByteOffset = opt.inputOffset || controlBytes + this.outRing.byteLength;\n" \
    "      this.inRing = this.inCh > 0 ? new Float32Array(opt.sab, inByteOffset, this.ringFrames * this.inCh) : null;\n" \
    "    } else {\n" \
    "      this.queue = new Array(opt.chunks || 6);\n" \
    "      this.recycle = { type: 'recycle', pcm: null };\n" \
    "      this.transfer = [null];\n" \
    "      this.underrun = { type: 'underrun' };\n" \
    "      this.read = 0;\n" \
    "      this.pending = 0;\n" \
    "      this.head = null;\n" \
    "      this.headFrame = 0;\n" \
    "      this.headFrames = 0;\n" \
    "      this.port.onmessage = (e) => {\n" \
    "        const msg = e.data;\n" \
    "        if (!msg) return;\n" \
    "        if (msg.type === 'stop') { this.stopped = true; this.pending = 0; this.head = null; return; }\n" \
    "        if (msg.type === 'chunk' && msg.pcm && this.pending < this.queue.length) {\n" \
    "          this.queue[(this.read + this.pending) % this.queue.length] = msg.pcm;\n" \
    "          this.pending++;\n" \
    "        }\n" \
    "      };\n" \
    "    }\n" \
    "  }\n"

#define WORKLET_RING \
    "  process(inputs, outputs) {\n" \
    "    const out = outputs && outputs[0];\n" \
    "    const frames = out && out[0] ? out[0].length : 128;\n" \
    "    const chCount = out ? out.length : 0;\n" \
    "    if (this.stopped) {\n" \
    "      for (let c = 0; c < chCount; c++) out[c].fill(0);\n" \
    "      return false;\n" \
    "    }\n" \
    "    if (this.mode === 'sab') {\n" \
    "      if (Atomics.load(this.ctrl, 3) !== 0) {\n" \
    "        this.stopped = true;\n" \
    "        for (let c = 0; c < chCount; c++) out[c].fill(0);\n" \
    "        return false;\n" \
    "      }\n" \
    "      const write = Atomics.load(this.ctrl, 0);\n" \
    "      let read = Atomics.load(this.ctrl, 1);\n" \
    "      const avail = (write - read) & this.mask;\n" \
    "      const take = avail < frames ? avail : frames;\n" \
    "      const outCh = this.outCh;\n" \
    "      const mask = this.mask;\n" \
    "      const ring = this.outRing;\n" \
    "      for (let f = 0; f < take; f++) {\n" \
    "        const base = ((read + f) & mask) * outCh;\n" \
    "        for (let c = 0; c < chCount; c++) {\n" \
    "          out[c][f] = c < outCh ? ring[base + c] : 0;\n" \
    "        }\n" \
    "      }\n" \
    "      if (take < frames) {\n" \
    "        for (let c = 0; c < chCount; c++) out[c].fill(0, take);\n" \
    "        Atomics.add(this.ctrl, 2, 1);\n" \
    "      }\n" \
    "      if (take > 0) Atomics.store(this.ctrl, 1, (read + take) & mask);\n" \
    "      if (this.inRing && inputs && inputs[0] && inputs[0].length > 0) {\n" \
    "        const inp = inputs[0];\n" \
    "        const inW = Atomics.load(this.ctrl, 4);\n" \
    "        const inR = Atomics.load(this.ctrl, 5);\n" \
    "        const free = (inR - inW - 1) & mask;\n" \
    "        const put = free < frames ? free : frames;\n" \
    "        const inCh = this.inCh;\n" \
    "        for (let f = 0; f < put; f++) {\n" \
    "          const base = ((inW + f) & mask) * inCh;\n" \
    "          for (let c = 0; c < inCh; c++) {\n" \
    "            this.inRing[base + c] = c < inp.length ? inp[c][f] : 0;\n" \
    "          }\n" \
    "        }\n" \
    "        if (put < frames) Atomics.add(this.ctrl, 6, 1);\n" \
    "        if (put > 0) Atomics.store(this.ctrl, 4, (inW + put) & mask);\n" \
    "      }\n" \
    "      return true;\n" \
    "    }\n"

#define WORKLET_PORT \
    "    let written = 0;\n" \
    "    const outCh = this.outCh;\n" \
    "    while (written < frames) {\n" \
    "      if (!this.head) {\n" \
    "        if (this.pending === 0) break;\n" \
    "        this.head = this.queue[this.read];\n" \
    "        this.queue[this.read] = null;\n" \
    "        this.read = (this.read + 1) % this.queue.length;\n" \
    "        this.pending--;\n" \
    "        this.headFrame = 0;\n" \
    "        this.headFrames = Math.floor(this.head.length / outCh);\n" \
    "      }\n" \
    "      const rem = this.headFrames - this.headFrame;\n" \
    "      const need = frames - written;\n" \
    "      const take = rem < need ? rem : need;\n" \
    "      for (let f = 0; f < take; f++) {\n" \
    "        const base = (this.headFrame + f) * outCh;\n" \
    "        for (let c = 0; c < chCount; c++) {\n" \
    "          out[c][written + f] = c < outCh ? this.head[base + c] : 0;\n" \
    "        }\n" \
    "      }\n" \
    "      this.headFrame += take;\n" \
    "      written += take;\n" \
    "      if (this.headFrame >= this.headFrames) {\n" \
    "        const done = this.head;\n" \
    "        this.head = null;\n" \
    "        this.recycle.pcm = done;\n" \
    "        this.transfer[0] = done.buffer;\n" \
    "        this.port.postMessage(this.recycle, this.transfer);\n" \
    "      }\n" \
    "    }\n" \
    "    if (written < frames) {\n" \
    "      for (let c = 0; c < chCount; c++) out[c].fill(0, written);\n" \
    "      this.port.postMessage(this.underrun);\n" \
    "    }\n" \
    "    return true;\n" \
    "  }\n" \
    "}\n" \
    "registerProcessor('btrc-audio-worklet', BtrcAudioWorkletProcessor);\n"

/* Keep each fragment within the C11 portable limit. Store the bytes contiguously,
 * with just one terminator, so simultaneous callers never build a shared buffer. */
static const struct {
    char setup[sizeof(WORKLET_SETUP) - 1];
    char ring[sizeof(WORKLET_RING) - 1];
    char port[sizeof(WORKLET_PORT)];
} worklet = {WORKLET_SETUP, WORKLET_RING, WORKLET_PORT};

_Static_assert(sizeof(worklet) == sizeof(WORKLET_SETUP) + sizeof(WORKLET_RING) + sizeof(WORKLET_PORT) - 2,
               "WebAudio worklet layout");
#undef WORKLET_SETUP
#undef WORKLET_RING
#undef WORKLET_PORT
const char *btrcWebAudioWorkletSource(void) { return (const char *)&worklet; }

#ifdef __EMSCRIPTEN__
#include <emscripten.h>

EMSCRIPTEN_KEEPALIVE int btrcWebAudioRefillForJs(int slot, int write, int read) {
    return webRefillBlocks(webLookup(&registry, slot), write, read);
}
EMSCRIPTEN_KEEPALIVE int btrcWebAudioRenderForJs(int slot, double seconds, int captured, int overruns, int underruns) {
    return webDriveScratch(webLookup(&registry, slot), seconds, captured, overruns, underruns);
}
EMSCRIPTEN_KEEPALIVE void btrcWebAudioReportFaultFromJs(int slot, int code) {
    webReport(webLookup(&registry, slot), code);
}

EM_JS(double, btrcWebAudioJsMetric, (int field), {
    try {
        var ctx = globalThis.__btrcAudioCtx;
        if (!ctx && field !== 2) {
            var Ctor = typeof AudioContext !== "undefined" ? AudioContext
                : (typeof webkitAudioContext !== "undefined" ? webkitAudioContext : null);
            if (Ctor) ctx = globalThis.__btrcAudioCtx = new Ctor();
        }
        if (!ctx) return 0;
        var v = Number(field === 0 ? ctx.sampleRate : field === 1 ? ctx.baseLatency : ctx.outputLatency);
        return isFinite(v) ? v : 0;
    } catch (e) {
        return 0;
    }
});

EM_JS(int, btrcWebAudioJsInputSupported, (void), {
    return (typeof navigator !== "undefined" && navigator.mediaDevices &&
            typeof navigator.mediaDevices.getUserMedia === "function") ? 1 : 0;
});

EM_JS(int, btrcWebAudioJsStartSession, (int slot, int inputs, int outputs, int rate, int blockFrames, int ringFrames, float *inPtr, float *outPtr, int intervalMs, int chunks, int controlBytes, int inputOffset, int totalBytes, const char *workletSrcPtr), {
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
            ringFrames: ringFrames,
            pool: [],
            post: { type: "chunk", pcm: null },
            transfer: [null],
            underruns: 0,
            overruns: 0
        };
        globalThis.__btrcAudioSessions[slot] = state;

        var useSab = typeof SharedArrayBuffer !== "undefined" && globalThis.crossOriginIsolated === true;
        var sab = null;
        if (useSab) {
            sab = new SharedArrayBuffer(totalBytes);
            state.mode = "sab";
            state.ctrl = new Int32Array(sab, 0, controlBytes >>> 2);
            state.outRing = new Float32Array(sab, controlBytes, ringFrames * outputs);
            if (inputs > 0)
                state.inRing = new Float32Array(sab, inputOffset, ringFrames * inputs);
        } else {
            for (var p = 0; p < chunks; p++)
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
            var ctrl = state.ctrl;
            var mask = ringFrames - 1;
            var w = ctrl ? Atomics.load(ctrl, 0) : 0;
            var blocks = ctrl ? Module._btrcWebAudioRefillForJs(slot, w, Atomics.load(ctrl, 1)) : state.pool.length;
            var inBase = inPtr >>> 2, outBase = outPtr >>> 2;
            while (blocks-- > 0 && state.active) {
                var underruns = ctrl ? Atomics.exchange(ctrl, 2, 0) : state.underruns;
                state.underruns = 0;
                var copied = 0, overruns = 0;
                if (state.inRing) {
                    var inW = Atomics.load(ctrl, 4), inR = Atomics.load(ctrl, 5);
                    overruns = Atomics.exchange(ctrl, 6, 0);
                    copied = Math.min(blockFrames, (inW - inR) & mask);
                    for (var f = 0; f < copied; f++) {
                        var src = ((inR + f) & mask) * inputs;
                        for (var c = 0; c < inputs; c++)
                            HEAPF32[inBase + f * inputs + c] = state.inRing[src + c];
                    }
                    if (copied) Atomics.store(ctrl, 5, (inR + copied) & mask);
                }
                if (!Module._btrcWebAudioRenderForJs(slot, ctx.currentTime || 0, copied, overruns, underruns) || !state.active)
                    break;
                if (ctrl) {
                    for (var frame = 0; frame < blockFrames; frame++) {
                        var dst = ((w + frame) & mask) * outputs;
                        for (var ch = 0; ch < outputs; ch++)
                            state.outRing[dst + ch] = HEAPF32[outBase + frame * outputs + ch];
                    }
                    w = (w + blockFrames) & mask;
                    Atomics.store(ctrl, 0, w);
                } else {
                    var chunk = state.pool.pop();
                    for (var i = 0; i < chunk.length; i++) chunk[i] = HEAPF32[outBase + i];
                    state.post.pcm = chunk;
                    state.transfer[0] = chunk.buffer;
                    state.node.port.postMessage(state.post, state.transfer);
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
                    chunks: chunks,
                    controlBytes: controlBytes,
                    inputOffset: inputOffset,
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
                        if (state.active && Module._btrcWebAudioReportFaultFromJs)
                            Module._btrcWebAudioReportFaultFromJs(slot, 5);
                    });
            }
            if (ctx.state === "suspended" && typeof ctx.resume === "function")
                ctx.resume().catch(function() {});
            pumpOnce();
            state.timer = setInterval(pumpOnce, intervalMs);
        }, function() {
            if (state.active && Module._btrcWebAudioReportFaultFromJs)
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

static int webStartWorklet(const BtrcWebAudioSession *session, const WebWorklet *plan) {
#ifdef __EMSCRIPTEN__
    return btrcWebAudioJsStartSession(session->slot, session->inputs, session->outputs, session->rate,
                                      session->frames, plan->ringFrames, session->input, session->output, plan->intervalMs,
                                      plan->chunks, plan->controlBytes, plan->inputOffset, plan->totalBytes,
                                      btrcWebAudioWorkletSource());
#else
    (void)session;
    (void)plan;
    return WEB_OK;
#endif
}
static void webStopWorklet(int slot) {
#ifdef __EMSCRIPTEN__
    btrcWebAudioJsStopSession(slot);
#else
    (void)slot;
#endif
}
static double webMetric(int field) {
#ifdef __EMSCRIPTEN__
    return btrcWebAudioJsMetric(field);
#else
    (void)field;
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
