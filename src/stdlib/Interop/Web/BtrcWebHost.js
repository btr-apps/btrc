// btrc-native-justification: abi — WebAssembly reaches the DOM, WebGPU, Web Audio and every other browser API only through JavaScript imports.
//
// The fixed, reflective host behind Library.Interop.Web. It keeps JavaScript
// values in an integer handle table and offers a small generic surface over
// it: property access, method calls with typed arguments, byte copies,
// listeners, timers and promise settlement delivered into btrc, and two
// Asyncify waits. It knows nothing of widgets, apps or any one browser API.
// The only dedicated code is the AudioWorklet processor, which runs in the
// audio rendering thread's global scope where the module is not instantiated.
//
// Linked as an Emscripten JS library (--js-library). Every import lives in
// the "env" module under the name btrc declares with @wasmImport.

addToLibrary({
	$BtrcWeb__deps: ["$UTF8ArrayToString", "$stringToUTF8Array", "$lengthBytesUTF8"],
	$BtrcWeb: {
		// Slot 0 is null and undefined; slot 1 is globalThis and never released.
		refs: [undefined, globalThis],
		free: [],
		args: [],
		failed: false,
		error: undefined,
		wakePending: false,
		waiter: null,
		decoder: typeof TextDecoder !== "undefined" ? new TextDecoder("utf-8") : null,
		encoder: typeof TextEncoder !== "undefined" ? new TextEncoder() : null,
		views: [Int8Array, Uint8Array, Int16Array, Uint16Array, Int32Array, Uint32Array, Float32Array, Float64Array, Uint8ClampedArray],

		put(value) {
			if (value === undefined || value === null) return 0;
			var slot = BtrcWeb.free.length ? BtrcWeb.free.pop() : BtrcWeb.refs.length;
			BtrcWeb.refs[slot] = value;
			return slot;
		},
		get(slot) {
			return BtrcWeb.refs[slot];
		},
		release(slot) {
			if (slot <= 1 || slot >= BtrcWeb.refs.length || BtrcWeb.refs[slot] === undefined) return;
			BtrcWeb.refs[slot] = undefined;
			BtrcWeb.free.push(slot);
		},
		text(pointer, length) {
			if (!length) return "";
			if (BtrcWeb.decoder) return BtrcWeb.decoder.decode(HEAPU8.subarray(pointer, pointer + length));
			return UTF8ArrayToString(HEAPU8, pointer, length);
		},
		// Writes as much of value as fits and returns its whole UTF-8 length,
		// so the caller can grow its buffer and ask again.
		writeText(value, pointer, capacity) {
			var whole = lengthBytesUTF8(value);
			if (capacity > 0) {
				if (BtrcWeb.encoder && whole <= capacity) {
					BtrcWeb.encoder.encodeInto(value, HEAPU8.subarray(pointer, pointer + capacity));
				} else {
					// stringToUTF8Array writes a terminator, so give it one byte more
					// than it may fill and never let it cut a code point in half.
					var scratch = new Uint8Array(whole + 1);
					stringToUTF8Array(value, scratch, 0, whole + 1);
					HEAPU8.set(scratch.subarray(0, Math.min(whole, capacity)), pointer);
				}
			}
			return whole;
		},
		// Runs one operation, recording a throw instead of unwinding the caller.
		guard(operation, fallback) {
			BtrcWeb.failed = false;
			try {
				return operation();
			} catch (error) {
				BtrcWeb.failed = true;
				BtrcWeb.error = error;
				return fallback;
			}
		},
		takeArgs(mark) {
			var args = BtrcWeb.args.slice(mark);
			BtrcWeb.args.length = mark;
			return args;
		},
		view(kind, pointer, bytes, copy) {
			var View = BtrcWeb.views[kind] || Uint8Array;
			var count = Math.floor(bytes / View.BYTES_PER_ELEMENT);
			var live = new View(HEAPU8.buffer, pointer, count);
			return copy ? live.slice() : live;
		},
		bytesOf(value) {
			if (value instanceof ArrayBuffer || (typeof SharedArrayBuffer !== "undefined" && value instanceof SharedArrayBuffer)) {
				return new Uint8Array(value);
			}
			if (ArrayBuffer.isView(value)) return new Uint8Array(value.buffer, value.byteOffset, value.byteLength);
			return null;
		},
		dispatchFunction() {
			if (typeof wasmExports !== "undefined" && wasmExports && wasmExports["btrcWebDispatch"]) return wasmExports["btrcWebDispatch"];
			return Module["_btrcWebDispatch"];
		},
		// Hands one value to btrc. The slot lives for the call only: btrc
		// retains it to keep it. The flags btrc returns say what to do with an
		// event and whether to wake a waiter.
		dispatch(channel, value, kind, number) {
			var slot = BtrcWeb.put(value);
			var flags = 0;
			try {
				flags = BtrcWeb.dispatchFunction()(channel, slot, kind, number) | 0;
			} finally {
				BtrcWeb.release(slot);
			}
			if (flags & 8) BtrcWeb.wake();
			return flags;
		},
		wake() {
			BtrcWeb.wakePending = true;
			var waiter = BtrcWeb.waiter;
			if (waiter) {
				BtrcWeb.waiter = null;
				waiter();
			}
		},
	},

	btrcWebRelease__deps: ["$BtrcWeb"],
	btrcWebRelease: (slot) => BtrcWeb.release(slot),
	btrcWebRetain__deps: ["$BtrcWeb"],
	btrcWebRetain: (slot) => BtrcWeb.put(BtrcWeb.get(slot)),
	btrcWebTypeOf__deps: ["$BtrcWeb"],
	btrcWebTypeOf: (slot) => {
		var value = BtrcWeb.get(slot);
		switch (typeof value) {
			case "undefined": return 0;
			case "boolean": return 1;
			case "number": return 2;
			case "string": return 3;
			case "object": return value === null ? 0 : 4;
			case "function": return 5;
			default: return 6;
		}
	},
	btrcWebSame__deps: ["$BtrcWeb"],
	btrcWebSame: (left, right) => Object.is(BtrcWeb.get(left), BtrcWeb.get(right)),
	btrcWebInstanceOf__deps: ["$BtrcWeb"],
	btrcWebInstanceOf: (slot, constructor) => BtrcWeb.guard(() => {
		var type = BtrcWeb.get(constructor);
		return typeof type === "function" && BtrcWeb.get(slot) instanceof type;
	}, false),

	btrcWebMakeNumber__deps: ["$BtrcWeb"],
	btrcWebMakeNumber: (value) => BtrcWeb.put(value),
	btrcWebMakeBool__deps: ["$BtrcWeb"],
	btrcWebMakeBool: (value) => BtrcWeb.put(!!value),
	btrcWebMakeString__deps: ["$BtrcWeb"],
	btrcWebMakeString: (pointer, length) => BtrcWeb.put(BtrcWeb.text(pointer, length)),
	btrcWebMakeObject__deps: ["$BtrcWeb"],
	btrcWebMakeObject: () => BtrcWeb.put({}),
	btrcWebMakeArray__deps: ["$BtrcWeb"],
	btrcWebMakeArray: () => BtrcWeb.put([]),
	btrcWebMakeBytes__deps: ["$BtrcWeb"],
	btrcWebMakeBytes: (kind, pointer, bytes) => BtrcWeb.put(BtrcWeb.view(kind, pointer, bytes, true)),

	btrcWebToNumber__deps: ["$BtrcWeb"],
	btrcWebToNumber: (slot) => BtrcWeb.guard(() => Number(BtrcWeb.get(slot)), NaN),
	btrcWebToBool__deps: ["$BtrcWeb"],
	btrcWebToBool: (slot) => !!BtrcWeb.get(slot),
	btrcWebToString__deps: ["$BtrcWeb"],
	btrcWebToString: (slot, pointer, capacity) => BtrcWeb.guard(() => {
		var value = BtrcWeb.get(slot);
		return value === undefined || value === null ? -1 : BtrcWeb.writeText(String(value), pointer, capacity);
	}, -1),

	btrcWebGet__deps: ["$BtrcWeb"],
	btrcWebGet: (slot, pointer, length) => BtrcWeb.guard(() => BtrcWeb.put(BtrcWeb.get(slot)[BtrcWeb.text(pointer, length)]), 0),
	btrcWebGetNumber__deps: ["$BtrcWeb"],
	btrcWebGetNumber: (slot, pointer, length) => BtrcWeb.guard(() => {
		var value = BtrcWeb.get(slot)[BtrcWeb.text(pointer, length)];
		return value === undefined || value === null ? NaN : Number(value);
	}, NaN),
	btrcWebGetBool__deps: ["$BtrcWeb"],
	btrcWebGetBool: (slot, pointer, length) => BtrcWeb.guard(() => !!BtrcWeb.get(slot)[BtrcWeb.text(pointer, length)], false),
	btrcWebGetString__deps: ["$BtrcWeb"],
	btrcWebGetString: (slot, pointer, length, output, capacity) => BtrcWeb.guard(() => {
		var value = BtrcWeb.get(slot)[BtrcWeb.text(pointer, length)];
		return value === undefined || value === null ? -1 : BtrcWeb.writeText(String(value), output, capacity);
	}, -1),
	btrcWebGetIndex__deps: ["$BtrcWeb"],
	btrcWebGetIndex: (slot, index) => BtrcWeb.guard(() => BtrcWeb.put(BtrcWeb.get(slot)[index]), 0),
	btrcWebGetIndexNumber__deps: ["$BtrcWeb"],
	btrcWebGetIndexNumber: (slot, index) => BtrcWeb.guard(() => {
		var value = BtrcWeb.get(slot)[index];
		return value === undefined || value === null ? NaN : Number(value);
	}, NaN),
	btrcWebHas__deps: ["$BtrcWeb"],
	btrcWebHas: (slot, pointer, length) => BtrcWeb.guard(() => {
		var value = BtrcWeb.get(slot);
		return value !== undefined && value !== null && (Object(value)[BtrcWeb.text(pointer, length)] !== undefined);
	}, false),

	btrcWebSet__deps: ["$BtrcWeb"],
	btrcWebSet: (slot, pointer, length, value) => BtrcWeb.guard(() => { BtrcWeb.get(slot)[BtrcWeb.text(pointer, length)] = value ? BtrcWeb.get(value) : null; }),
	btrcWebSetNumber__deps: ["$BtrcWeb"],
	btrcWebSetNumber: (slot, pointer, length, value) => BtrcWeb.guard(() => { BtrcWeb.get(slot)[BtrcWeb.text(pointer, length)] = value; }),
	btrcWebSetBool__deps: ["$BtrcWeb"],
	btrcWebSetBool: (slot, pointer, length, value) => BtrcWeb.guard(() => { BtrcWeb.get(slot)[BtrcWeb.text(pointer, length)] = !!value; }),
	btrcWebSetString__deps: ["$BtrcWeb"],
	btrcWebSetString: (slot, pointer, length, textPointer, textLength) => BtrcWeb.guard(() => {
		BtrcWeb.get(slot)[BtrcWeb.text(pointer, length)] = BtrcWeb.text(textPointer, textLength);
	}),
	btrcWebSetIndex__deps: ["$BtrcWeb"],
	btrcWebSetIndex: (slot, index, value) => BtrcWeb.guard(() => { BtrcWeb.get(slot)[index] = value ? BtrcWeb.get(value) : null; }),
	btrcWebDelete__deps: ["$BtrcWeb"],
	btrcWebDelete: (slot, pointer, length) => BtrcWeb.guard(() => { delete BtrcWeb.get(slot)[BtrcWeb.text(pointer, length)]; }),

	// Arguments wait on a stack until a call takes every one above its mark,
	// so a call built while another is half built leaves the outer one intact.
	btrcWebArgMark__deps: ["$BtrcWeb"],
	btrcWebArgMark: () => BtrcWeb.args.length,
	btrcWebArgRef__deps: ["$BtrcWeb"],
	btrcWebArgRef: (slot) => { BtrcWeb.args.push(slot ? BtrcWeb.get(slot) : null); },
	btrcWebArgUndefined__deps: ["$BtrcWeb"],
	btrcWebArgUndefined: () => { BtrcWeb.args.push(undefined); },
	btrcWebArgNumber__deps: ["$BtrcWeb"],
	btrcWebArgNumber: (value) => { BtrcWeb.args.push(value); },
	btrcWebArgBool__deps: ["$BtrcWeb"],
	btrcWebArgBool: (value) => { BtrcWeb.args.push(!!value); },
	btrcWebArgString__deps: ["$BtrcWeb"],
	btrcWebArgString: (pointer, length) => { BtrcWeb.args.push(BtrcWeb.text(pointer, length)); },
	// A typed array over Wasm memory, valid until the call returns.
	btrcWebArgView__deps: ["$BtrcWeb"],
	btrcWebArgView: (kind, pointer, bytes) => { BtrcWeb.args.push(BtrcWeb.view(kind, pointer, bytes, false)); },
	// A typed array holding a copy, for calls that keep their argument.
	btrcWebArgCopy__deps: ["$BtrcWeb"],
	btrcWebArgCopy: (kind, pointer, bytes) => { BtrcWeb.args.push(BtrcWeb.view(kind, pointer, bytes, true)); },

	btrcWebCall__deps: ["$BtrcWeb"],
	btrcWebCall: (slot, pointer, length, mark) => {
		var args = BtrcWeb.takeArgs(mark);
		return BtrcWeb.guard(() => {
			var target = BtrcWeb.get(slot);
			return BtrcWeb.put(target[BtrcWeb.text(pointer, length)].apply(target, args));
		}, 0);
	},
	btrcWebCallNumber__deps: ["$BtrcWeb"],
	btrcWebCallNumber: (slot, pointer, length, mark) => {
		var args = BtrcWeb.takeArgs(mark);
		return BtrcWeb.guard(() => {
			var target = BtrcWeb.get(slot);
			var value = target[BtrcWeb.text(pointer, length)].apply(target, args);
			return value === undefined || value === null ? NaN : Number(value);
		}, NaN);
	},
	btrcWebCallBool__deps: ["$BtrcWeb"],
	btrcWebCallBool: (slot, pointer, length, mark) => {
		var args = BtrcWeb.takeArgs(mark);
		return BtrcWeb.guard(() => {
			var target = BtrcWeb.get(slot);
			return !!target[BtrcWeb.text(pointer, length)].apply(target, args);
		}, false);
	},
	btrcWebInvoke__deps: ["$BtrcWeb"],
	btrcWebInvoke: (slot, mark) => {
		var args = BtrcWeb.takeArgs(mark);
		return BtrcWeb.guard(() => BtrcWeb.put(BtrcWeb.get(slot).apply(undefined, args)), 0);
	},
	btrcWebNew__deps: ["$BtrcWeb"],
	btrcWebNew: (slot, mark) => {
		var args = BtrcWeb.takeArgs(mark);
		return BtrcWeb.guard(() => BtrcWeb.put(Reflect.construct(BtrcWeb.get(slot), args)), 0);
	},
	btrcWebFailed__deps: ["$BtrcWeb"],
	btrcWebFailed: () => BtrcWeb.failed,
	btrcWebTakeError__deps: ["$BtrcWeb"],
	btrcWebTakeError: () => {
		var error = BtrcWeb.error;
		BtrcWeb.error = undefined;
		BtrcWeb.failed = false;
		return BtrcWeb.put(error);
	},

	btrcWebByteLength__deps: ["$BtrcWeb"],
	btrcWebByteLength: (slot) => {
		var bytes = BtrcWeb.bytesOf(BtrcWeb.get(slot));
		return bytes ? bytes.length : -1;
	},
	// Offsets are doubles so ranges past 4 GiB stay exact.
	btrcWebReadBytes__deps: ["$BtrcWeb"],
	btrcWebReadBytes: (slot, offset, pointer, capacity) => BtrcWeb.guard(() => {
		var bytes = BtrcWeb.bytesOf(BtrcWeb.get(slot));
		if (!bytes || offset < 0 || offset >= bytes.length) return 0;
		var count = Math.min(capacity, bytes.length - offset);
		HEAPU8.set(bytes.subarray(offset, offset + count), pointer);
		return count;
	}, 0),
	btrcWebWriteBytes__deps: ["$BtrcWeb"],
	btrcWebWriteBytes: (slot, offset, pointer, length) => BtrcWeb.guard(() => {
		var bytes = BtrcWeb.bytesOf(BtrcWeb.get(slot));
		if (!bytes || offset < 0 || offset >= bytes.length) return 0;
		var count = Math.min(length, bytes.length - offset);
		bytes.set(HEAPU8.subarray(pointer, pointer + count), offset);
		return count;
	}, 0),

	// options: 1 capture, 2 passive, 4 once. Returns the listener function.
	btrcWebListen__deps: ["$BtrcWeb"],
	btrcWebListen: (slot, pointer, length, channel, options) => BtrcWeb.guard(() => {
		var listener = (event) => {
			var flags = BtrcWeb.dispatch(channel, event, 0, typeof event.timeStamp === "number" ? event.timeStamp : 0);
			if ((flags & 1) && event.cancelable !== false) event.preventDefault();
			if (flags & 4) event.stopImmediatePropagation();
			else if (flags & 2) event.stopPropagation();
		};
		BtrcWeb.get(slot).addEventListener(BtrcWeb.text(pointer, length), listener, {capture: !!(options & 1), passive: !!(options & 2), once: !!(options & 4)});
		return BtrcWeb.put(listener);
	}, 0),
	btrcWebUnlisten__deps: ["$BtrcWeb"],
	btrcWebUnlisten: (slot, pointer, length, listener, options) => BtrcWeb.guard(() => {
		BtrcWeb.get(slot).removeEventListener(BtrcWeb.text(pointer, length), BtrcWeb.get(listener), {capture: !!(options & 1)});
	}),
	// A function value that hands its arguments to btrc as an array.
	btrcWebCallback__deps: ["$BtrcWeb"],
	btrcWebCallback: (channel) => BtrcWeb.put(function() {
		BtrcWeb.dispatch(channel, Array.prototype.slice.call(arguments), 5, 0);
	}),
	btrcWebSettle__deps: ["$BtrcWeb"],
	btrcWebSettle: (slot, channel) => BtrcWeb.guard(() => {
		Promise.resolve(BtrcWeb.get(slot)).then(
			(value) => BtrcWeb.dispatch(channel, value, 1, 0),
			(error) => BtrcWeb.dispatch(channel, error, 2, 0));
	}),
	btrcWebTimeout__deps: ["$BtrcWeb"],
	btrcWebTimeout: (channel, delay) => setTimeout(() => BtrcWeb.dispatch(channel, undefined, 3, performance.now()), Math.max(0, delay)),
	btrcWebInterval__deps: ["$BtrcWeb"],
	btrcWebInterval: (channel, period) => setInterval(() => BtrcWeb.dispatch(channel, undefined, 3, performance.now()), Math.max(0, period)),
	btrcWebClearTimer: (id) => { clearTimeout(id); clearInterval(id); },
	btrcWebAnimationFrame__deps: ["$BtrcWeb"],
	btrcWebAnimationFrame: (channel) => {
		if (typeof requestAnimationFrame !== "function") return 0;
		return requestAnimationFrame((time) => BtrcWeb.dispatch(channel, undefined, 4, time));
	},
	btrcWebCancelAnimationFrame: (id) => {
		if (typeof cancelAnimationFrame === "function") cancelAnimationFrame(id);
	},
	btrcWebNow: () => (typeof performance !== "undefined" && performance.now ? performance.now() : Date.now()),

	btrcWebWake__deps: ["$BtrcWeb"],
	btrcWebWake: () => BtrcWeb.wake(),
	// Returns to the browser until a delivery asks to wake, btrcWebWake runs or
	// timeoutMs passes (never, when negative). True when something woke it.
	btrcWebWait__deps: ["$BtrcWeb", "$Asyncify"],
	btrcWebWait__async: true,
	btrcWebWait: (timeout) => Asyncify.handleAsync(() => {
		if (BtrcWeb.wakePending) {
			BtrcWeb.wakePending = false;
			return Promise.resolve(true);
		}
		return new Promise((resolve) => {
			var timer = 0;
			BtrcWeb.waiter = () => {
				if (timer) clearTimeout(timer);
				BtrcWeb.wakePending = false;
				resolve(true);
			};
			if (timeout >= 0) {
				timer = setTimeout(() => {
					BtrcWeb.waiter = null;
					resolve(false);
				}, timeout);
			}
		});
	}),
	// Waits for a promise. A rejection sets btrcWebFailed and keeps the reason.
	btrcWebAwait__deps: ["$BtrcWeb", "$Asyncify"],
	btrcWebAwait__async: true,
	btrcWebAwait: (slot) => Asyncify.handleAsync(() => Promise.resolve(BtrcWeb.get(slot)).then(
		(value) => { BtrcWeb.failed = false; return BtrcWeb.put(value); },
		(error) => { BtrcWeb.failed = true; BtrcWeb.error = error; return 0; })),

	// The AudioWorklet processor. It runs on the audio rendering thread, where
	// the module is absent, so it moves PCM between the node and btrc through
	// a SharedArrayBuffer ring or, without cross-origin isolation, a pool of
	// transferred chunks. Returns a URL for audioWorklet.addModule.
	btrcWebAudioWorkletModule__deps: ["$BtrcWeb"],
	btrcWebAudioWorkletModule: () => BtrcWeb.guard(() => {
		var source = String.raw`
class BtrcAudioWorkletProcessor extends AudioWorkletProcessor {
	constructor(options) {
		super();
		const opt = (options && options.processorOptions) || {};
		this.mode = opt.mode || "port";
		this.outCh = opt.outputChannels || 2;
		this.inCh = opt.inputChannels || 0;
		this.stopped = false;
		if (this.mode === "sab" && opt.sab) {
			this.ringFrames = opt.ringFrames || 2048;
			this.mask = this.ringFrames - 1;
			const controlBytes = opt.controlBytes || 32;
			this.ctrl = new Int32Array(opt.sab, 0, controlBytes >>> 2);
			this.outRing = new Float32Array(opt.sab, controlBytes, this.ringFrames * this.outCh);
			const inByteOffset = opt.inputOffset || controlBytes + this.outRing.byteLength;
			this.inRing = this.inCh > 0 ? new Float32Array(opt.sab, inByteOffset, this.ringFrames * this.inCh) : null;
		} else {
			this.queue = new Array(opt.chunks || 6);
			this.recycle = {type: "recycle", pcm: null};
			this.transfer = [null];
			this.underrun = {type: "underrun"};
			this.read = 0;
			this.pending = 0;
			this.head = null;
			this.headFrame = 0;
			this.headFrames = 0;
			this.port.onmessage = (e) => {
				const msg = e.data;
				if (!msg) return;
				if (msg.type === "stop") { this.stopped = true; this.pending = 0; this.head = null; return; }
				if (msg.type === "chunk" && msg.pcm && this.pending < this.queue.length) {
					this.queue[(this.read + this.pending) % this.queue.length] = msg.pcm;
					this.pending++;
				}
			};
		}
	}
	process(inputs, outputs) {
		const out = outputs && outputs[0];
		const frames = out && out[0] ? out[0].length : 128;
		const chCount = out ? out.length : 0;
		if (this.stopped) {
			for (let c = 0; c < chCount; c++) out[c].fill(0);
			return false;
		}
		if (this.mode === "sab") {
			if (Atomics.load(this.ctrl, 3) !== 0) {
				this.stopped = true;
				for (let c = 0; c < chCount; c++) out[c].fill(0);
				return false;
			}
			const write = Atomics.load(this.ctrl, 0);
			const read = Atomics.load(this.ctrl, 1);
			const avail = (write - read) & this.mask;
			const take = avail < frames ? avail : frames;
			const outCh = this.outCh;
			const mask = this.mask;
			const ring = this.outRing;
			for (let f = 0; f < take; f++) {
				const base = ((read + f) & mask) * outCh;
				for (let c = 0; c < chCount; c++) out[c][f] = c < outCh ? ring[base + c] : 0;
			}
			if (take < frames) {
				for (let c = 0; c < chCount; c++) out[c].fill(0, take);
				Atomics.add(this.ctrl, 2, 1);
			}
			if (take > 0) Atomics.store(this.ctrl, 1, (read + take) & mask);
			if (this.inRing && inputs && inputs[0] && inputs[0].length > 0) {
				const inp = inputs[0];
				const inW = Atomics.load(this.ctrl, 4);
				const inR = Atomics.load(this.ctrl, 5);
				const free = (inR - inW - 1) & mask;
				const put = free < frames ? free : frames;
				const inCh = this.inCh;
				for (let f = 0; f < put; f++) {
					const base = ((inW + f) & mask) * inCh;
					for (let c = 0; c < inCh; c++) this.inRing[base + c] = c < inp.length ? inp[c][f] : 0;
				}
				if (put < frames) Atomics.add(this.ctrl, 6, 1);
				if (put > 0) Atomics.store(this.ctrl, 4, (inW + put) & mask);
			}
			return true;
		}
		let written = 0;
		const outCh = this.outCh;
		while (written < frames) {
			if (!this.head) {
				if (this.pending === 0) break;
				this.head = this.queue[this.read];
				this.queue[this.read] = null;
				this.read = (this.read + 1) % this.queue.length;
				this.pending--;
				this.headFrame = 0;
				this.headFrames = Math.floor(this.head.length / outCh);
			}
			const rem = this.headFrames - this.headFrame;
			const need = frames - written;
			const take = rem < need ? rem : need;
			for (let f = 0; f < take; f++) {
				const base = (this.headFrame + f) * outCh;
				for (let c = 0; c < chCount; c++) out[c][written + f] = c < outCh ? this.head[base + c] : 0;
			}
			this.headFrame += take;
			written += take;
			if (this.headFrame >= this.headFrames) {
				const done = this.head;
				this.head = null;
				this.recycle.pcm = done;
				this.transfer[0] = done.buffer;
				this.port.postMessage(this.recycle, this.transfer);
			}
		}
		if (written < frames) {
			for (let c = 0; c < chCount; c++) out[c].fill(0, written);
			this.port.postMessage(this.underrun);
		}
		return true;
	}
}
registerProcessor("btrc-audio-worklet", BtrcAudioWorkletProcessor);
`;
		return BtrcWeb.put(URL.createObjectURL(new Blob([source], {type: "application/javascript"})));
	}, 0),
});
