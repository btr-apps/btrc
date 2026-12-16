/* Browser DOM and WebGPU <canvas> implementation for Library.UI.Native.Web.
 *
 * Compiled under Emscripten (__EMSCRIPTEN__), this file bridges directly to
 * live browser DOM nodes, event listeners, clipboard, dialogs, Asyncify and
 * promise file/directory pickers, accessible menubars and context menus,
 * offscreen 2D <canvas> text rasterization, DOM + <canvas> capture compositing,
 * <dialog> modal sheets and WebGPU <canvas> elements via EM_JS / EM_ASYNC_JS.
 * Compiled natively as strict C11 for host tests, an in-memory registry,
 * deterministic bitmap text rasterizer, software compositor and picker mock
 * back the same API with zero browser or OS dependencies. */

#include "WebDom.h"
#include "../Shim/ShimTelemetryIO.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#ifdef __EMSCRIPTEN__
#include <emscripten.h>
#include <emscripten/html5.h>
#define BTRC_WEB_KEEPALIVE EMSCRIPTEN_KEEPALIVE
#else
#define BTRC_WEB_KEEPALIVE
#endif

static void webDispatch(void);
static void webJsonInt(void* output, int value) { btrcJsonAppendFmt(output, "%d", value); }
static void webJsonFrame(void* output, double x, double y, double width, double height) {
	btrcJsonAppendFmt(output, "{\"x\":%.2f,\"y\":%.2f,\"w\":%.2f,\"h\":%.2f}", x, y, width, height);
}
#ifdef __EMSCRIPTEN__

/* Shared scratch buffer for JS->C UTF-8 transfers without requiring exported malloc/stackAlloc. */
static char gWebDomJsScratch[16384];
static char gWebDomJsScratchErr[1024];

BTRC_WEB_KEEPALIVE char* btrcWebDomJsScratchPtr(void) { return gWebDomJsScratch; }
BTRC_WEB_KEEPALIVE int btrcWebDomJsScratchCap(void) { return (int)sizeof(gWebDomJsScratch); }
BTRC_WEB_KEEPALIVE char* btrcWebDomJsScratchErrPtr(void) { return gWebDomJsScratchErr; }
BTRC_WEB_KEEPALIVE int btrcWebDomJsScratchErrCap(void) { return (int)sizeof(gWebDomJsScratchErr); }

EM_JS(void, btrcJsInstallStyles, (void), {
	if (typeof document === "undefined" || document.getElementById("btrc-web-dom-styles")) {
		return;
	}
	var st = document.createElement("style");
	st.id = "btrc-web-dom-styles";
	st.textContent =
		"[data-btrc-theme=\"light\"]{color-scheme:light;--btrc-bg:#f5f5f7;--btrc-fg:#1d1d1f;--btrc-surface:#ffffff;--btrc-border:#d2d2d7;--btrc-accent:#0a84ff;}" +
		"[data-btrc-theme=\"dark\"]{color-scheme:dark;--btrc-bg:#1c1c1e;--btrc-fg:#f5f5f7;--btrc-surface:#2c2c2e;--btrc-border:#48484a;--btrc-accent:#0a84ff;}" +
		"[data-btrc-theme=\"system\"]{color-scheme:light dark;--btrc-bg:#f5f5f7;--btrc-fg:#1d1d1f;--btrc-surface:#ffffff;--btrc-border:#d2d2d7;--btrc-accent:#0a84ff;}" +
		"@media (prefers-color-scheme:dark){[data-btrc-theme=\"system\"]{--btrc-bg:#1c1c1e;--btrc-fg:#f5f5f7;--btrc-surface:#2c2c2e;--btrc-border:#48484a;}}" +
		".btrc-menubar{position:fixed;top:0;left:0;right:0;height:28px;display:flex;align-items:center;gap:2px;padding:0 8px;background:var(--btrc-surface,#f0f0f2);color:var(--btrc-fg,#1d1d1f);border-bottom:1px solid var(--btrc-border,#d2d2d7);font:13px system-ui,-apple-system,sans-serif;z-index:9000;user-select:none;}" +
		".btrc-menubar-btn{position:relative;padding:3px 10px;border-radius:4px;cursor:default;}" +
		".btrc-menubar-btn:hover,.btrc-menubar-btn:focus-visible,.btrc-menubar-btn[aria-expanded=\"true\"]{background:var(--btrc-accent,#0a84ff);color:#fff;}" +
		".btrc-menu-popup,.btrc-context-menu{position:fixed;min-width:180px;padding:4px 0;background:var(--btrc-surface,#fff);color:var(--btrc-fg,#1d1d1f);border:1px solid var(--btrc-border,#c8c8cc);border-radius:6px;box-shadow:0 8px 24px rgba(0,0,0,0.22);font:13px system-ui,-apple-system,sans-serif;z-index:10000;user-select:none;}" +
		".btrc-menu-item{display:flex;align-items:center;justify-content:space-between;gap:14px;padding:5px 12px;cursor:default;position:relative;white-space:nowrap;}" +
		".btrc-menu-item:focus,.btrc-menu-item:hover:not([aria-disabled=\"true\"]){background:var(--btrc-accent,#0a84ff);color:#fff;}" +
		".btrc-menu-item[aria-disabled=\"true\"]{opacity:0.42;pointer-events:none;}" +
		".btrc-menu-check{display:inline-block;width:14px;text-align:center;}" +
		".btrc-menu-shortcut{margin-left:auto;opacity:0.72;font-size:12px;}" +
		".btrc-menu-sep{height:1px;margin:4px 8px;background:var(--btrc-border,#d2d2d7);}" +
		"dialog.btrc-sheet{padding:0;border:none;border-radius:10px;background:var(--btrc-surface,#fff);color:var(--btrc-fg,#1d1d1f);box-shadow:0 16px 40px rgba(0,0,0,0.35);overflow:hidden;}" +
		"dialog.btrc-sheet::backdrop{background:rgba(0,0,0,0.45);backdrop-filter:blur(2px);}";
	(document.head || document.documentElement).appendChild(st);
});

EM_JS(void, btrcJsInstallControlStyles, (void), {
	if (typeof document === "undefined" || document.getElementById("btrc-web-control-styles")) {
		return;
	}
	var st = document.createElement("style");
	st.id = "btrc-web-control-styles";
	st.textContent =
		"[data-btrc-id][hidden]{display:none!important;}" +
		/* Inline buttons retain their native hit area, font and focus ring.
		 * Do not restyle an app's explicit borderless or transparent surface. */
		"button[data-btrc-id]:enabled[data-btrc-role=subtle]:not(:hover,:focus-visible,[aria-pressed=true]){background-color:transparent;border-color:transparent;}" +
		"button[data-btrc-id]:enabled[data-btrc-role=record]:not([aria-pressed=true]){background-color:Canvas;color:light-dark(#a72820,#ff8881);}" +
		"button[data-btrc-id]:enabled:is([data-btrc-role=primary],[aria-pressed=true]):not(.btrc-borderless,.btrc-transparent){background-color:#0864c2;background-color:color-mix(in srgb,var(--btrc-accent,#0a84ff) 76%,black);color:#fff;}" +
		"button[data-btrc-id]:enabled:is([data-btrc-role=destructive],[data-btrc-role=record][aria-pressed=true]):not(.btrc-borderless,.btrc-transparent){background-color:#bc3028;color:#fff;}" +
		"button[data-btrc-id]:enabled[aria-pressed=true]:not(.btrc-borderless,.btrc-transparent){border-style:inset;box-shadow:inset 0 0 0 1px currentColor;}" +
		"@media (forced-colors:active){button[data-btrc-id]:enabled[aria-pressed=true]:not(.btrc-borderless,.btrc-transparent){outline:2px solid Highlight;outline-offset:-4px;}button[data-btrc-id]:enabled[aria-pressed=true]:focus-visible{outline-offset:2px;}}" +
		".btrc-borderless{border:none!important;background:transparent!important;outline:none!important;box-shadow:none!important;}" +
		".btrc-progress{accent-color:var(--btrc-spinner-color,var(--btrc-accent,#0a84ff));}" +
		".btrc-slider{appearance:none;-webkit-appearance:none;height:6px;border-radius:999px;background:var(--btrc-slider-bg,var(--btrc-border,#d2d2d7));}";
	(document.head || document.documentElement).appendChild(st);
});

EM_JS(void, btrcJsDomInitState, (void), {
	if (typeof window === "undefined" || typeof document === "undefined" || window.__btrcWebDom) return;
	var te = (typeof TextEncoder !== "undefined") ? new TextEncoder() : null;
	var w = {
		nodes: Object.create(null),
		dialogs: Object.create(null),
		menus: Object.create(null),
		saveHandles: Object.create(null),
		captureLayers: Object.create(null),
		displayLinks: Object.create(null),
		iframeOrigins: Object.create(null),
		menuBarEl: null,
		menuBarId: 0,
		openTopMenu: null,
		contextMenuEl: null,
		contextMenuId: 0,
		clipboard: "",
		modifiers: 0,
		uploadSeq: 0,
		downloadSeq: 0,
		wakeTimerId: 0,
		liveResizeTimerId: 0,
		batchDepthByWindow: Object.create(null),
		writeScratch: function(str, isErr) {
			if (typeof Module === "undefined") return 0;
			var ptr = isErr ? Module._btrcWebDomJsScratchErrPtr() : Module._btrcWebDomJsScratchPtr();
			var cap = isErr ? Module._btrcWebDomJsScratchErrCap() : Module._btrcWebDomJsScratchCap();
			var s = String(str || "");
			if (te && typeof HEAPU8 !== "undefined") {
				if (te.encodeInto && HEAPU8.buffer instanceof ArrayBuffer) {
					var written = te.encodeInto(s, HEAPU8.subarray(ptr, ptr + cap - 1)).written;
					HEAPU8[ptr + written] = 0;
					return written;
				}
				var encoded = te.encode(s);
				var n = Math.min(encoded.length, cap - 1);
				HEAPU8.set(encoded.subarray(0, n), ptr);
				HEAPU8[ptr + n] = 0;
				return n;
			}
			var len = Math.min(s.length, cap - 1);
			for (var i = 0; i < len; i++) HEAPU8[ptr + i] = s.charCodeAt(i) & 0x7f;
			HEAPU8[ptr + len] = 0;
			return len;
		},
		pushEvent: function(kind, id, x, y, dx, dy, btn, key, mods, val, iData, text) {
			if (typeof Module === "undefined" || !Module._btrcWebDomPushEventFromJs) return;
			var useText = 0;
			if (text !== undefined && text !== null && text !== "") {
				w.writeScratch(text, false);
				useText = 1;
			}
			Module._btrcWebDomPushEventFromJs(kind, id, x || 0, y || 0, dx || 0, dy || 0, btn || 0, key || 0, mods || 0, val || 0, iData || 0, useText);
		},
		updateSliderTrack: function(el) {
			var accent = el.dataset.btrcSliderAccent || "";
			var track = el.dataset.btrcSliderTrack || "";
			if (!accent && !track) {
				el.style.removeProperty("--btrc-slider-bg");
				return;
			}
			var mn = parseFloat(el.min || "0");
			var mx = parseFloat(el.max || "100");
			var vl = parseFloat(el.value || "0");
			var pct = (mx > mn) ? Math.max(0, Math.min(100, ((vl - mn) / (mx - mn)) * 100)) : 0;
			var a = accent || "#0a84ff";
			var t = track || "#d2d2d7";
			el.style.setProperty("--btrc-slider-bg", "linear-gradient(to right," + a + " 0%," + a + " " + pct + "%," + t + " " + pct + "%," + t + " 100%)");
		}
	};
	window.__btrcWebDom = w;
});

EM_JS(void, btrcJsDomInitListeners, (void), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var w = window.__btrcWebDom;
	if (w.listenersReady) return;
	w.listenersReady = true;
	w.keyCodeFromEvent = function(ev, exact) {
		var key = ev.key || "", fallback = exact ? 0 : ev.keyCode | 0;
		if (typeof Module === "undefined" || !Module._btrcWebDomKeyCodeFromJs) return fallback;
		if (key.length === 1) {
			var ch = key.charCodeAt(0);
			if (ch > 127) ch = key.toUpperCase().charCodeAt(0);
			return Module._btrcWebDomKeyCodeFromJs(ch, 1, fallback);
		}
		/* Named keys are ASCII. The longest recognized name is ArrowRight. */
		if (key.length > 10) return fallback;
		var ptr = Module._btrcWebDomKeyBufferFromJs();
		for (var i = 0; i < key.length; i++) {
			var code = key.charCodeAt(i);
			if (code > 127) return fallback;
			HEAPU8[ptr + i] = code;
		}
		return Module._btrcWebDomKeyCodeFromJs(0, key.length, fallback);
	};
	window.addEventListener("resize", function() {
		Module._btrcWebDomLiveResizeFromJs(1, window.innerWidth || 0, window.innerHeight || 0, w.modifiers);
		if (w.liveResizeTimerId) {
			window.clearTimeout(w.liveResizeTimerId);
		}
		w.liveResizeTimerId = window.setTimeout(function() {
			w.liveResizeTimerId = 0;
			Module._btrcWebDomLiveResizeFromJs(0, window.innerWidth || 0, window.innerHeight || 0, w.modifiers);
		}, 120);
		if (typeof Module !== "undefined" && Module._btrcWebDomNotifyResize) {
			Module._btrcWebDomNotifyResize(window.innerWidth || 0, window.innerHeight || 0, window.devicePixelRatio || 1.0);
		}
	});
	window.addEventListener("keydown", function(ev) {
		var mods = (ev.shiftKey ? 1 : 0) | (ev.ctrlKey ? 2 : 0) | (ev.altKey ? 4 : 0) | (ev.metaKey ? 8 : 0);
		w.modifiers = mods;
		if (ev.key === "Escape" && w.closeAllPopups) w.closeAllPopups(true);
		if (typeof Module !== "undefined" && Module._btrcWebDomHandleKeyDown) {
			if (Module._btrcWebDomHandleKeyDown(w.keyCodeFromEvent(ev), mods)) ev.preventDefault();
		}
	});
	window.addEventListener("keyup", function(ev) {
		var mods = (ev.shiftKey ? 1 : 0) | (ev.ctrlKey ? 2 : 0) | (ev.altKey ? 4 : 0) | (ev.metaKey ? 8 : 0);
		w.modifiers = mods;
		w.pushEvent(11, 0, 0, 0, 0, 0, 0, w.keyCodeFromEvent(ev), mods, 0, 0, "");
	});
	window.addEventListener("mousedown", function(ev) {
		var t = ev.target;
		if (t && t.closest && (t.closest(".btrc-menubar") || t.closest(".btrc-menu-popup") || t.closest(".btrc-context-menu"))) return;
		if (w.closeAllPopups) w.closeAllPopups(true);
	});
	window.addEventListener("message", function(ev) {
		for (var id in w.nodes) {
			var el = w.nodes[id];
			if (el && el.tagName === "IFRAME" && el.contentWindow === ev.source) {
				var allow = w.iframeOrigins[id] || [];
				var ok = (ev.origin === "null" || ev.origin === "");
				if (!ok && ev.origin) {
					var norm = String(ev.origin).toLowerCase();
					for (var ai = 0; ai < allow.length; ai++) {
						if (allow[ai] === norm) { ok = true; break; }
					}
				}
				if (!ok) break;
				var payload = typeof ev.data === "string" ? ev.data : JSON.stringify(ev.data);
				w.pushEvent(20, parseInt(id, 10), 0, 0, 0, 0, 0, 0, 0, 0, 0, payload);
				break;
			}
		}
	});
});

EM_JS(void, btrcJsInstallPickerFsHelpers, (void), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var w = window.__btrcWebDom;
	if (w.pickerFsReady) return;
	w.pickerFsReady = true;
	w.parseFilters = function(encoded) {
		var types = [];
		var exts = [];
		if (!encoded) return { types: types, accept: "" };
		var lines = encoded.split("\n");
		for (var i = 0; i < lines.length; i++) {
			var line = lines[i];
			if (!line) continue;
			var tab = line.indexOf("\t");
			var desc = tab >= 0 ? line.slice(0, tab) : "Files";
			var list = (tab >= 0 ? line.slice(tab + 1) : line).split(",");
			var dotted = [];
			for (var j = 0; j < list.length; j++) {
				var ext = list[j].trim();
				if (ext) {
					var d = ext.charAt(0) === "." ? ext : ("." + ext);
					dotted.push(d);
					exts.push(d);
				}
			}
			if (dotted.length > 0) types.push({ description: desc, accept: { "application/octet-stream": dotted } });
		}
		return { types: types, accept: exts.join(",") };
	};
	w.cleanSeg = function(name) {
		var s = String(name || "file").split("/").join("_").split(String.fromCharCode(92)).join("_"); while (s.length > 0 && s.charAt(0) === ".") s = s.slice(1); return s || "file";
	};
	w.ensureDir = function(dir) {
		if (typeof FS === "undefined") return;
		if (typeof FS.mkdirTree === "function") { FS.mkdirTree(dir); return; }
		var parts = dir.split("/"), cur = "";
		for (var i = 0; i < parts.length; i++) {
			if (!parts[i]) continue;
			cur += "/" + parts[i];
			try { FS.mkdir(cur); } catch (e) {}
		}
	};
	w.writeMemfs = function(fullPath, bytes) {
		if (typeof FS === "undefined") return;
		var slash = fullPath.lastIndexOf("/");
		if (slash > 0) w.ensureDir(fullPath.slice(0, slash));
		FS.writeFile(fullPath, bytes);
	};
	w.pickInputFallback = function(opts) {
		return new Promise(function(resolve) {
			if (typeof document === "undefined" || !document.body) {
				resolve({ state: 4, paths: [], error: "Browser document is unavailable" });
				return;
			}
			var inp = document.createElement("input");
			inp.type = "file";
			inp.style.display = "none";
			if (opts.multiple) inp.multiple = true;
			if (opts.directory) { inp.webkitdirectory = true; inp.multiple = true; }
			if (opts.accept) inp.accept = opts.accept;
			var done = false;
			function finish(files) {
				if (done) return;
				done = true;
				if (inp.parentNode) inp.parentNode.removeChild(inp);
				if (!files || files.length === 0) { resolve({ state: 2, paths: [], error: "" }); return; }
				var seq = ++w.uploadSeq, base = "/tmp/btrc-uploads/" + seq;
				w.ensureDir(base);
				var jobs = [], outPaths = [], rootDir = "";
				for (var i = 0; i < files.length; i++) {
					(function(file) {
						jobs.push(file.arrayBuffer().then(function(buf) {
							var rel = (opts.directory && file.webkitRelativePath) ? file.webkitRelativePath : w.cleanSeg(file.name);
							while (rel.charAt(0) === "/") rel = rel.slice(1); rel = rel.split("../").join("");
							if (opts.directory && !rootDir) {
								var s = rel.indexOf("/");
								rootDir = base + "/" + (s > 0 ? rel.slice(0, s) : "folder");
							}
							var full = base + "/" + rel;
							w.writeMemfs(full, new Uint8Array(buf));
							if (!opts.directory) outPaths.push(full);
						}));
					})(files[i]);
				}
				Promise.all(jobs).then(function() {
					if (opts.directory) { w.ensureDir(rootDir || base); resolve({ state: 1, paths: [rootDir || base], error: "" }); }
					else resolve({ state: 1, paths: outPaths, error: "" });
				}).catch(function(err) { resolve({ state: 3, paths: [], error: String(err && err.message || err) }); });
			}
			inp.addEventListener("change", function() { finish(inp.files); });
			inp.addEventListener("cancel", function() { finish(null); });
			document.body.appendChild(inp);
			inp.click();
		});
	};
});

EM_JS(void, btrcJsInstallPickerFileApis, (void), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var w = window.__btrcWebDom;
	if (w.pickFiles) return;
	async function walkDir(handle, targetDir, depth) {
		if (depth > 16) return;
		w.ensureDir(targetDir);
		for await (var entry of handle.values()) {
			var childPath = targetDir + "/" + w.cleanSeg(entry.name);
			if (entry.kind === "directory") await walkDir(entry, childPath, depth + 1);
			else if (entry.kind === "file") {
				var file = await entry.getFile();
				w.writeMemfs(childPath, new Uint8Array(await file.arrayBuffer()));
			}
		}
	}
	w.pickDirectory = async function() {
		try {
			if (typeof window.showDirectoryPicker === "function") {
				var handle = await window.showDirectoryPicker();
				var rootDir = "/tmp/btrc-uploads/" + (++w.uploadSeq) + "/" + w.cleanSeg(handle.name || "folder");
				await walkDir(handle, rootDir, 0);
				return { state: 1, paths: [rootDir], error: "" };
			}
			return await w.pickInputFallback({ directory: true, multiple: true, accept: "" });
		} catch (err) {
			if (err && err.name === "AbortError") return { state: 2, paths: [], error: "" };
			return { state: 3, paths: [], error: String(err && err.message || err) };
		}
	};
	w.pickFiles = async function(mode, defaultName, filtersEncoded) {
		if (mode === 3) return w.pickDirectory();
		var parsed = w.parseFilters(filtersEncoded);
		try {
			if (mode === 6) {
				var base = "/tmp/btrc-downloads/" + (++w.downloadSeq);
				w.ensureDir(base);
				if (typeof window.showSaveFilePicker === "function") {
					var opts = { suggestedName: defaultName || undefined };
					if (parsed.types.length > 0) opts.types = parsed.types;
					var handle = await window.showSaveFilePicker(opts);
					var spath = base + "/" + w.cleanSeg(handle.name || defaultName || "download.bin");
					w.saveHandles[spath] = { handle: handle, flushed: false };
					return { state: 1, paths: [spath], error: "" };
				}
				var fpath = base + "/" + w.cleanSeg(defaultName || "download.bin");
				w.saveHandles[fpath] = { handle: null, flushed: false };
				return { state: 1, paths: [fpath], error: "" };
			}
			var multiple = mode === 2;
			if (typeof window.showOpenFilePicker === "function") {
				var openOpts = { multiple: multiple };
				if (parsed.types.length > 0) openOpts.types = parsed.types;
				var handles = await window.showOpenFilePicker(openOpts);
				var ubase = "/tmp/btrc-uploads/" + (++w.uploadSeq);
				w.ensureDir(ubase);
				var paths = [];
				for (var i = 0; i < handles.length; i++) {
					var f = await handles[i].getFile();
					var full = ubase + "/" + w.cleanSeg(f.name);
					w.writeMemfs(full, new Uint8Array(await f.arrayBuffer()));
					paths.push(full);
				}
				return { state: 1, paths: paths, error: "" };
			}
			return await w.pickInputFallback({ directory: false, multiple: multiple, accept: parsed.accept });
		} catch (err) {
			if (err && err.name === "AbortError") return { state: 2, paths: [], error: "" };
			return { state: 3, paths: [], error: String(err && err.message || err) };
		}
	};
	w.choose = async function(request, mode, name, filters, notify) {
		var result = await w.pickFiles(mode, UTF8ToString(name), UTF8ToString(filters));
		w.writeScratch(result.paths.join("\n"), false);
		w.writeScratch(result.error, true);
		Module._btrcWebDomPickerFinishFromJs(request, mode === 3, notify, result.state);
	};
});

EM_JS(void, btrcJsInstallPickerDownloadHelper, (void), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var w = window.__btrcWebDom;
	if (w.flushDownload) return;
	w.flushDownload = function(path) {
		if (typeof FS === "undefined" || !path) return false;
		var bytes;
		try { bytes = FS.readFile(path); } catch (e) { return false; }
		var rec = w.saveHandles[path];
		if (rec) rec.flushed = true;
		var handle = rec ? rec.handle : null;
		if (handle && typeof handle.createWritable === "function") {
			handle.createWritable().then(function(wr) {
				return wr.write(bytes).then(function() { return wr.close(); });
			}).catch(function() {});
			return true;
		}
		if (typeof document === "undefined" || typeof Blob === "undefined" || typeof URL === "undefined") return false;
		var slash = path.lastIndexOf("/");
		var name = slash >= 0 ? path.slice(slash + 1) : path;
		var blob = new Blob([bytes], { type: "application/octet-stream" });
		var url = URL.createObjectURL(blob);
		var a = document.createElement("a");
		a.href = url;
		a.download = name || "download.bin";
		a.style.display = "none";
		document.body.appendChild(a);
		a.click();
		setTimeout(function() {
			if (a.parentNode) a.parentNode.removeChild(a);
			URL.revokeObjectURL(url);
		}, 100);
		return true;
	};
	if (typeof FS !== "undefined" && FS.trackingDelegate) {
		var prevClose = FS.trackingDelegate.onCloseFile;
		FS.trackingDelegate.onCloseFile = function(path) {
			if (prevClose) prevClose(path);
			var rec = path && w.saveHandles[path];
			if (rec && !rec.flushed) w.flushDownload(path);
		};
	}
});

EM_JS(void, btrcJsInstallMenuNavigation, (void), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var w = window.__btrcWebDom;
	if (w.bindMenuKeys) return;
	w.clampPopup = function(el, x, y) {
		el.style.left = Math.max(0, x) + "px";
		el.style.top = Math.max(0, y) + "px";
		var rect = el.getBoundingClientRect();
		var maxX = Math.max(0, (window.innerWidth || 1280) - rect.width - 4);
		var maxY = Math.max(0, (window.innerHeight || 720) - rect.height - 4);
		el.style.left = Math.max(0, Math.min(x, maxX)) + "px";
		el.style.top = Math.max(0, Math.min(y, maxY)) + "px";
	};
	w.closeAllPopups = function(notifyContext) {
		var popups = document.querySelectorAll(".btrc-menu-popup");
		for (var i = 0; i < popups.length; i++) {
			if (popups[i].parentNode) popups[i].parentNode.removeChild(popups[i]);
		}
		if (w.openTopMenu) {
			w.openTopMenu.setAttribute("aria-expanded", "false");
			w.openTopMenu = null;
		}
		var cid = w.contextMenuId, back = w.menuReturnFocus;
		if (w.contextMenuEl && w.contextMenuEl.parentNode) w.contextMenuEl.parentNode.removeChild(w.contextMenuEl);
		w.contextMenuEl = null;
		w.contextMenuId = 0;
		w.menuReturnFocus = null;
		if (back && back.isConnected && document.activeElement === document.body) back.focus({preventScroll:true});
		if (notifyContext && cid > 0 && typeof Module !== "undefined" && Module._btrcWebDomMenuDismissedFromJs) {
			Module._btrcWebDomMenuDismissedFromJs(cid);
		}
	};
	w.bindMenuKeys = function(box, rows, opener) {
		box.tabIndex = -1;
		box.focusItem = function(last) {
			(rows[last ? rows.length - 1 : 0] || box).focus();
		};
		box.addEventListener("keydown", function(ev) {
			if (!box.isConnected) return;
			var row = document.activeElement, index = row.menuIndex;
			var action = Module._btrcWebDomMenuKeyFromJs(w.keyCodeFromEvent(ev, true),
				index === undefined ? -1 : index, rows.length, !!opener, !!row.getAttribute("aria-haspopup"));
			if (!action) return;
			ev.stopPropagation();
			if (action !== -1) ev.preventDefault();
			if (action > 0) (rows[action - 1] || box).focus();
			else if (action === -1) w.closeAllPopups(true);
			else if (action === -2) {
				if (opener) {
					opener.parentNode.closeChild();
					opener.focus();
				} else w.closeAllPopups(true);
			} else if (action === -3) row.click();
		});
	};
});

EM_JS(void, btrcJsInstallMenuPopupBuilder, (void), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var w = window.__btrcWebDom;
	if (w.buildMenuPopup) return;
	w.buildMenuPopup = function(menuId, items, parentRow, isContext, opener) {
		var box = document.createElement("div");
		box.setAttribute("role", "menu");
		box.className = isContext ? "btrc-context-menu" : "btrc-menu-popup";
		var rows = [], childPopup = null;
		box.opener = opener;
		w.bindMenuKeys(box, rows, opener);
		box.closeChild = function() {
			if (!childPopup) return;
			childPopup.closeChild();
			childPopup.opener.setAttribute("aria-expanded", "false");
			if (childPopup.parentNode) childPopup.parentNode.removeChild(childPopup);
			childPopup = null;
		};
		for (var i = 0; i < items.length; i++) {
			var it = items[i];
			if (it.parentRow !== parentRow) continue;
			if (it.kind === 1) {
				var sep = document.createElement("div");
				sep.setAttribute("role", "separator");
				sep.className = "btrc-menu-sep";
				box.appendChild(sep);
				continue;
			}
			(function(item, rowIndex) {
				var row = document.createElement("div");
				row.setAttribute("role", item.checked ? "menuitemcheckbox" : "menuitem");
				row.className = "btrc-menu-item";
				row.setAttribute("aria-label", item.title);
				if (!item.enabled) row.setAttribute("aria-disabled", "true");
				else {
					row.tabIndex = -1;
					row.menuIndex = rows.length;
					rows.push(row);
					row.addEventListener("focus", function() {
						if (childPopup && childPopup.opener !== row) box.closeChild();
					});
					row.addEventListener("mousemove", function() {
						if (document.activeElement !== row) row.focus();
					});
				}
				if (item.checked) row.setAttribute("aria-checked", "true");
				var chk = document.createElement("span");
				chk.className = "btrc-menu-check";
				chk.textContent = item.checked ? String.fromCharCode(0x2713) : "";
				var lbl = document.createElement("span");
				lbl.textContent = item.title;
				row.appendChild(chk);
				row.appendChild(lbl);
				if (item.kind === 2) {
					var arr = document.createElement("span");
					arr.className = "btrc-menu-shortcut";
					arr.textContent = String.fromCharCode(0x25B8);
					row.appendChild(arr);
					row.setAttribute("aria-haspopup", "menu");
					row.setAttribute("aria-expanded", "false");
					function openChild(ev) {
						if (!item.enabled || !box.isConnected) return;
						if (!childPopup || childPopup.opener !== row) {
							box.closeChild();
							childPopup = w.buildMenuPopup(menuId, items, rowIndex + 1, false, row);
							row.setAttribute("aria-expanded", "true");
							document.body.appendChild(childPopup);
							var r = row.getBoundingClientRect();
							w.clampPopup(childPopup, r.right - 2, r.top);
						}
						if (ev.type === "click") childPopup.focusItem();
					}
					row.addEventListener("mouseenter", openChild);
					row.addEventListener("click", openChild);
				} else {
					if (item.shortcut) {
						var sc = document.createElement("span");
						sc.className = "btrc-menu-shortcut";
						sc.textContent = item.shortcut;
						row.appendChild(sc);
					}
					row.addEventListener("mouseenter", box.closeChild);
					row.addEventListener("click", function(ev) {
						ev.stopPropagation();
						if (!item.enabled || !box.isConnected) return;
						w.closeAllPopups(false);
						if (typeof Module !== "undefined" && Module._btrcWebDomMenuActivatedFromJs) {
							Module._btrcWebDomMenuActivatedFromJs(menuId, rowIndex);
						}
					});
				}
				box.appendChild(row);
			})(it, i);
		}
		return box;
	};
});

EM_JS(void, btrcJsInstallMenuPresenters, (void), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var w = window.__btrcWebDom;
	if (w.renderMenuBar) return;
	w.renderMenuBar = function(menuId) {
		var model = w.menus[menuId];
		if (!model || typeof document === "undefined" || !document.body) return;
		if (w.menuBarEl && w.menuBarEl.parentNode) w.menuBarEl.parentNode.removeChild(w.menuBarEl);
		w.closeAllPopups(false);
		var nav = document.createElement("nav");
		nav.setAttribute("role", "menubar");
		nav.className = "btrc-menubar";
		for (var i = 0; i < model.items.length; i++) {
			var it = model.items[i];
			if (it.parentRow !== 0) continue;
			(function(item, rowIndex) {
				var btn = document.createElement("div");
				btn.setAttribute("role", "menuitem");
				btn.setAttribute("aria-haspopup", "true");
				btn.setAttribute("aria-expanded", "false");
				btn.className = "btrc-menubar-btn";
				btn.textContent = item.title;
				if (!item.enabled) btn.setAttribute("aria-disabled", "true");
				else btn.tabIndex = 0;
				function openDrop(last) {
					if (!item.enabled) return;
					w.closeAllPopups(true);
					w.menuReturnFocus = document.activeElement === document.body ? btn : document.activeElement;
					w.openTopMenu = btn;
					btn.setAttribute("aria-expanded", "true");
					var popup = w.buildMenuPopup(menuId, model.items, rowIndex + 1, false);
					document.body.appendChild(popup);
					var r = btn.getBoundingClientRect();
					w.clampPopup(popup, r.left, r.bottom + 1);
					popup.focusItem(last);
				}
				/* Mouse-opened Edit commands must return to the active editor. */
				btn.addEventListener("mousedown", function(ev) { ev.preventDefault(); });
				btn.addEventListener("keydown", function(ev) {
					var direction = Module._btrcWebDomMenuBarKeyFromJs(w.keyCodeFromEvent(ev, true));
					if (!direction) return;
					ev.preventDefault();
					ev.stopPropagation();
					openDrop(direction < 0);
				});
				btn.addEventListener("click", function(ev) {
					ev.stopPropagation();
					if (w.openTopMenu === btn) w.closeAllPopups(false);
					else openDrop();
				});
				btn.addEventListener("mouseenter", function() {
					if (w.openTopMenu && w.openTopMenu !== btn) openDrop();
				});
				nav.appendChild(btn);
			})(it, i);
		}
		document.body.insertBefore(nav, document.body.firstChild);
		w.menuBarEl = nav;
		w.menuBarId = menuId;
	};
	w.showContextMenu = function(menuId, anchorId, x, y) {
		var model = w.menus[menuId];
		if (!model || typeof document === "undefined" || !document.body) return;
		w.closeAllPopups(true);
		var ox = 0, oy = 0;
		var anchor = w.nodes[anchorId];
		if (anchor && typeof anchor.getBoundingClientRect === "function") {
			var r = anchor.getBoundingClientRect();
			ox = r.left;
			oy = r.top;
		}
		var box = w.buildMenuPopup(menuId, model.items, 0, true);
		document.body.appendChild(box);
		w.clampPopup(box, ox + x, oy + y);
		w.contextMenuEl = box;
		w.contextMenuId = menuId;
		w.menuReturnFocus = document.activeElement === document.body ? anchor : document.activeElement;
		box.focusItem();
	};
});

EM_JS(void, btrcJsInstallPointerBindings, (void), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var w = window.__btrcWebDom;
	if (w.bindPointerEvents) return;
	w.bindPointerEvents = function(el, id) {
		function ptr(kindCode, ev) {
			var r = el.getBoundingClientRect();
			var isDirect = (ev.pointerType === "touch") ? 1 : 0;
			w.pushEvent(kindCode, id, ev.clientX - r.left, ev.clientY - r.top, 0, 0, ev.button | 0, 0, w.modifiers, 0, isDirect, "");
		}
		el.addEventListener("pointermove", function(ev) { if (!w.pointerLockOwner) ptr(4, ev); });
		el.addEventListener("pointerdown", function(ev) { ptr(5, ev); });
		el.addEventListener("pointerup", function(ev) { ptr(6, ev); });
		el.addEventListener("pointerenter", function(ev) { ptr(7, ev); });
		el.addEventListener("pointerleave", function(ev) { ptr(8, ev); });
		el.addEventListener("wheel", function(ev) {
			var r = el.getBoundingClientRect();
			if (Module._btrcWebDomWheelFromJs(id, ev.clientX - r.left, ev.clientY - r.top,
				ev.deltaX || 0, ev.deltaY || 0, w.modifiers, ev.deltaMode === 0, ev.ctrlKey)) ev.preventDefault();
		}, { passive: false });
	};
});

EM_JS(void, btrcJsInstallElementBindings, (void), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var w = window.__btrcWebDom;
	if (w.bindElementEvents) return;
	w.bindElementEvents = function(el, id, kind) {
		if (kind === 3) {
			el.addEventListener("click", function() { w.pushEvent(12, id, 0, 0, 0, 0, 0, 0, w.modifiers, 0, 0, ""); });
		} else if (kind === 13) {
			el.addEventListener("change", function() {
				el.setAttribute("aria-checked", el.checked ? "true" : "false");
				w.pushEvent(12, id, 0, 0, 0, 0, 0, 0, w.modifiers, el.checked ? 1 : 0, el.checked ? 1 : 0, "");
			});
		} else if (kind === 5) {
			el.addEventListener("input", function() { w.pushEvent(13, id, 0, 0, 0, 0, 0, 0, w.modifiers, 0, 0, el.value); });
			el.addEventListener("keydown", function(ev) {
				if (ev.key !== "Enter" && ev.key !== "Escape") return;
				w.writeScratch(el.value, false);
				if (Module._btrcWebDomTextActionFromJs(id, ev.key === "Enter" ? 13 : 27, !!el.dataset.btrcSearch, ev.isComposing, w.modifiers)) {
					ev.preventDefault();
					el.value = "";
				}
			});
			el.addEventListener("blur", function() {
				w.writeScratch(el.value, false);
				Module._btrcWebDomTextActionFromJs(id, 0, !!el.dataset.btrcSearch, false, w.modifiers);
			});
		} else if (kind === 10) {
			el.addEventListener("keydown", function() { Module._btrcWebDomSliderFromJs(id, 0, 0, true, w.modifiers); });
			el.addEventListener("input", function() {
				w.updateSliderTrack(el);
				Module._btrcWebDomSliderFromJs(id, 16, parseFloat(el.value || "0"), false, w.modifiers);
			});
			el.addEventListener("change", function() {
				w.updateSliderTrack(el);
				Module._btrcWebDomSliderFromJs(id, 17, parseFloat(el.value || "0"), false, w.modifiers);
			});
			el.addEventListener("dblclick", function() {
				Module._btrcWebDomSliderFromJs(id, 32, 0, false, w.modifiers);
			});
			el.addEventListener("pointerdown", function(ev) {
				if (Module._btrcWebDomSliderFromJs(id, ev.altKey ? 32 : 0, 0, true, w.modifiers)) ev.preventDefault();
			});
		} else if (kind === 11) {
			el.addEventListener("change", function() { w.pushEvent(18, id, 0, 0, 0, 0, 0, 0, w.modifiers, 0, el.selectedIndex | 0, ""); });
		} else if (kind === 2) {
			el.addEventListener("scroll", function() { w.pushEvent(19, id, el.scrollLeft, el.scrollTop, 0, 0, 0, 0, 0, 0, 0, ""); });
		}
		w.bindPointerEvents(el, id);
		if (w.bindGestureEvents) {
			w.bindGestureEvents(el, id);
		}
	};
});

EM_JS(void, btrcJsInstallGestureBindings, (void), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var w = window.__btrcWebDom;
	if (w.bindGestureEvents) return;
	w.bindGestureEvents = function(el, id) {
		function emitGesture(phase, ev) {
			ev.preventDefault();
			var r = el.getBoundingClientRect();
			var scale = typeof ev.scale === "number" ? ev.scale : 1.0;
			Module._btrcWebDomGestureFromJs(id, phase, (ev.clientX || 0) - r.left, (ev.clientY || 0) - r.top, scale, w.modifiers);
		}
		el.addEventListener("gesturestart", function(ev) { emitGesture(1, ev); });
		el.addEventListener("gesturechange", function(ev) { emitGesture(2, ev); });
		el.addEventListener("gestureend", function(ev) { emitGesture(3, ev); });
		function emitTouch(phase, ev) {
			var r = el.getBoundingClientRect();
			var active = ev.touches, changed = ev.changedTouches;
			var at = Module._btrcWebDomTouchBufferFromJs(active.length, changed.length) >> 3;
			if (!at) return;
			for (var i = 0; i < active.length + changed.length; i++) {
				var t = i < active.length ? active[i] : changed[i - active.length];
				HEAPF64[at++] = t.identifier;
				HEAPF64[at++] = t.clientX;
				HEAPF64[at++] = t.clientY;
			}
			Module._btrcWebDomTouchFromJs(id, phase, active.length, changed.length, r.left, r.top,
				r.width, r.height, w.modifiers, ev.timeStamp || 0);
		}
		el.addEventListener("touchstart", function(ev) { emitTouch(0, ev); }, { passive: true });
		el.addEventListener("touchmove", function(ev) { emitTouch(1, ev); }, { passive: true });
		el.addEventListener("touchend", function(ev) { emitTouch(3, ev); }, { passive: true });
		el.addEventListener("touchcancel", function(ev) { emitTouch(4, ev); }, { passive: true });
	};
});

EM_JS(void, btrcJsInstallDisplayLink, (void), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var w = window.__btrcWebDom;
	if (w.setDisplayFrameActive) return;
	w.setDisplayFrameActive = function(windowId, active) {
		var cur = w.displayLinks[windowId];
		if (!active) {
			if (cur) {
				cur.active = false;
				if (cur.rafId && typeof window.cancelAnimationFrame === "function") {
					window.cancelAnimationFrame(cur.rafId);
				}
				delete w.displayLinks[windowId];
			}
			return;
		}
		if (cur && cur.active) return;
		var state = { active: true, rafId: 0 };
		w.displayLinks[windowId] = state;
		function step(nowMs) {
			if (!state.active) return;
			var dpr = window.devicePixelRatio || 1.0;
			if (typeof Module !== "undefined" && Module._btrcWebDomDisplayFrameFromJs) {
				Module._btrcWebDomDisplayFrameFromJs(windowId, nowMs, 0, 0, dpr);
			}
			if (state.active && typeof window.requestAnimationFrame === "function") {
				state.rafId = window.requestAnimationFrame(step);
			}
		}
		if (typeof window.requestAnimationFrame === "function") {
			state.rafId = window.requestAnimationFrame(step);
		}
	};
});

EM_JS(void, btrcJsInstallCapturePrimitives, (void), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var w = window.__btrcWebDom;
	if (w.paintControlLeaf) return;
	w.drawRoundRect = function(ctx, x, y, width, height, radius) {
		var r = Math.max(0, Math.min(radius || 0, Math.min(width, height) * 0.5));
		ctx.beginPath();
		ctx.moveTo(x + r, y);
		ctx.arcTo(x + width, y, x + width, y + height, r);
		ctx.arcTo(x + width, y + height, x, y + height, r);
		ctx.arcTo(x, y + height, x, y, r);
		ctx.arcTo(x, y, x + width, y, r);
		ctx.closePath();
	};
	w.paintControlLeaf = function(ctx, el, cs, rx, ry, rw, rh) {
		var tag = el.tagName;
		if (tag === "BUTTON" || tag === "SPAN" || (tag === "INPUT" && (el.type === "text" || el.type === "search")) || tag === "SELECT") {
			var txt = tag === "INPUT" ? (el.value || el.placeholder || "") : (tag === "SELECT" && el.selectedIndex >= 0 && el.options[el.selectedIndex] ? el.options[el.selectedIndex].text : (el.textContent || ""));
			if (txt) {
				ctx.save();
				ctx.font = (cs && cs.font) ? cs.font : "14px system-ui, sans-serif";
				ctx.fillStyle = (cs && cs.color) ? cs.color : "#1d1d1f";
				ctx.textBaseline = "middle";
				var align = (cs && cs.textAlign) || (tag === "BUTTON" ? "center" : "left");
				ctx.textAlign = align === "right" ? "right" : (align === "center" ? "center" : "left");
				var tx = align === "center" ? (rx + rw * 0.5) : (align === "right" ? (rx + rw - 4) : (rx + 4));
				ctx.fillText(txt, tx, ry + rh * 0.5);
				ctx.restore();
			}
		} else if (tag === "INPUT" && el.type === "range" && rw > 0 && rh > 0) {
			var mn = parseFloat(el.min || "0"), mx = parseFloat(el.max || "100"), vl = parseFloat(el.value || "0");
			var frac = mx > mn ? Math.max(0, Math.min(1, (vl - mn) / (mx - mn))) : 0;
			var ty = ry + rh * 0.5;
			ctx.fillStyle = el.dataset.btrcSliderTrack || "#c8c8cc";
			ctx.fillRect(rx, ty - 2, rw, 4);
			ctx.fillStyle = el.dataset.btrcSliderAccent || "#0a84ff";
			ctx.fillRect(rx, ty - 2, rw * frac, 4);
			ctx.beginPath();
			ctx.arc(rx + rw * frac, ty, 6, 0, Math.PI * 2);
			ctx.fill();
		} else if ((tag === "PROGRESS" || tag === "METER") && rw > 0 && rh > 0) {
			ctx.fillStyle = "#d2d2d7";
			ctx.fillRect(rx, ry + rh * 0.3, rw, Math.max(4, rh * 0.4));
			ctx.fillStyle = el.style.getPropertyValue("--btrc-spinner-color") || "#0a84ff";
			var pfrac = tag === "METER" ? Math.max(0, Math.min(1, (parseFloat(el.value || "0") - parseFloat(el.min || "0")) / Math.max(1e-6, parseFloat(el.max || "1") - parseFloat(el.min || "0")))) : 0.45;
			ctx.fillRect(rx, ry + rh * 0.3, rw * pfrac, Math.max(4, rh * 0.4));
		}
	};
});

EM_JS(void, btrcJsInstallCaptureTreeWalker, (void), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var w = window.__btrcWebDom;
	if (w.paintDomTree) return;
	w.paintDomTree = function(ctx, el, rootRect, dpr) {
		if (!el || el.nodeType !== 1) return;
		var cs = window.getComputedStyle ? window.getComputedStyle(el) : null;
		if (cs && (cs.display === "none" || cs.visibility === "hidden")) return;
		var rect = el.getBoundingClientRect ? el.getBoundingClientRect() : { left: 0, top: 0, width: 0, height: 0 };
		var rx = rect.width > 0 ? (rect.left - rootRect.left) : (parseFloat(el.style.left) || 0);
		var ry = rect.height > 0 ? (rect.top - rootRect.top) : (parseFloat(el.style.top) || 0);
		var rw = rect.width > 0 ? rect.width : (parseFloat(el.style.width) || 0);
		var rh = rect.height > 0 ? rect.height : (parseFloat(el.style.height) || 0);
		var id = parseInt(el.dataset && el.dataset.btrcId || "0", 10);
		var layer = id > 0 ? w.captureLayers[id] : null;
		if (layer && rw > 0 && rh > 0) {
			var tmp = document.createElement("canvas");
			tmp.width = layer.width;
			tmp.height = layer.height;
			var tctx = tmp.getContext("2d");
			if (tctx) {
				tctx.putImageData(new ImageData(new Uint8ClampedArray(layer.pixels), layer.width, layer.height), 0, 0);
				ctx.drawImage(tmp, rx, ry, rw, rh);
			}
			return;
		}
		if (el.tagName === "CANVAS" && rw > 0 && rh > 0) {
			try { ctx.drawImage(el, rx, ry, rw, rh); } catch (e) {}
			return;
		}
		var rad = cs ? (parseFloat(cs.borderRadius) || 0) : 0;
		var bg = cs ? cs.backgroundColor : "";
		if (bg && bg !== "rgba(0, 0, 0, 0)" && bg !== "transparent" && rw > 0 && rh > 0) {
			ctx.save();
			w.drawRoundRect(ctx, rx, ry, rw, rh, rad);
			ctx.fillStyle = bg;
			ctx.fill();
			ctx.restore();
		}
		var bw = cs ? (parseFloat(cs.borderTopWidth) || 0) : 0;
		if (bw > 0 && rw > 0 && rh > 0) {
			ctx.save();
			w.drawRoundRect(ctx, rx + bw * 0.5, ry + bw * 0.5, Math.max(0, rw - bw), Math.max(0, rh - bw), rad);
			ctx.strokeStyle = cs.borderTopColor || "#888";
			ctx.lineWidth = bw;
			ctx.stroke();
			ctx.restore();
		}
		w.paintControlLeaf(ctx, el, cs, rx, ry, rw, rh);
		for (var i = 0; i < el.children.length; i++) {
			w.paintDomTree(ctx, el.children[i], rootRect, dpr);
		}
	};
});

EM_JS(void, btrcJsInstallWindowModes, (void), {
	if (typeof window === "undefined" || typeof document === "undefined" || !window.__btrcWebDom) return;
	var w = window.__btrcWebDom;
	if (w.modes || typeof document.addEventListener !== "function") return;
	var m = { lossTimer: 0 };
	w.modes = m;
	m.windowOf = function(el) {
		if (!el || !el.dataset || !el.dataset.btrcId) return 0;
		var id = parseInt(el.dataset.btrcId, 10);
		return w.nodes[id] === el ? id : 0;
	};
	m.fullscreenElement = function() {
		return document.fullscreenElement || document.webkitFullscreenElement || null;
	};
	m.focused = function() {
		return typeof document.hasFocus !== "function" || document.hasFocus();
	};
	function fullscreenChanged() {
		Module._btrcWebDomModeHolderFromJs(0, m.windowOf(m.fullscreenElement()), 0);
	}
	function fullscreenFailed() {
		Module._btrcWebDomModeErrorFromJs(0);
	}
	document.addEventListener("fullscreenchange", fullscreenChanged);
	document.addEventListener("webkitfullscreenchange", fullscreenChanged);
	document.addEventListener("fullscreenerror", fullscreenFailed);
	document.addEventListener("webkitfullscreenerror", fullscreenFailed);
	document.addEventListener("pointerlockchange", function() {
		w.pointerLockOwner = m.windowOf(document.pointerLockElement);
		var pending = !!m.lossTimer;
		if (pending) window.clearTimeout(m.lossTimer);
		var delay = Module._btrcWebDomPointerLockChangeFromJs(w.pointerLockOwner, !m.focused(), pending);
		m.lossTimer = delay ? window.setTimeout(function() {
			m.lossTimer = 0;
			Module._btrcWebDomModeHolderFromJs(1, 0, !m.focused());
		}, delay) : 0;
	});
	document.addEventListener("pointerlockerror", function() {
		Module._btrcWebDomModeErrorFromJs(1);
	});
});

/* Input under a pointer lock. Movement comes from movementX and movementY of
 * the document's pointer-move events. The browser sends buttons and the wheel
 * to the locked root element, at the place the pointer was held, so the root
 * passes each on to the element under that place, where the ordinary
 * listeners of that element and its ancestors report it. The root's capture
 * listener stops the browser's own event there, so the root reports the
 * passed-on event once and not both. */
EM_JS(void, btrcJsInstallWindowModeInput, (void), {
	if (typeof window === "undefined" || !window.__btrcWebDom || !window.__btrcWebDom.modes) return;
	var w = window.__btrcWebDom;
	var m = w.modes;
	if (m.bindRoot) return;
	document.addEventListener(window.PointerEvent ? "pointermove" : "mousemove", function(ev) {
		var el = w.pointerLockOwner ? w.nodes[w.pointerLockOwner] : null;
		if (!el || document.pointerLockElement !== el) return;
		var dx = ev.movementX || 0;
		var dy = ev.movementY || 0;
		if (dx || dy) Module._btrcWebDomPointerLockMovedFromJs(dx, dy, ev.timeStamp || 0);
	}, true);
	window.addEventListener("blur", function() {
		Module._btrcWebDomDocumentBlurredFromJs();
	});
	m.bindRoot = function(el) {
		function forward(ev) {
			if (!ev.isTrusted || document.pointerLockElement !== el || typeof document.elementFromPoint !== "function") return;
			var hit = document.elementFromPoint(ev.clientX, ev.clientY);
			if (!hit || hit === el || !el.contains(hit)) return;
			var init = {
				bubbles: true, cancelable: true, clientX: ev.clientX, clientY: ev.clientY,
				button: ev.button, buttons: ev.buttons,
				ctrlKey: ev.ctrlKey, shiftKey: ev.shiftKey, altKey: ev.altKey, metaKey: ev.metaKey
			};
			var sent;
			if (ev.type === "wheel") {
				init.deltaX = ev.deltaX;
				init.deltaY = ev.deltaY;
				init.deltaMode = ev.deltaMode;
				sent = new WheelEvent("wheel", init);
			} else {
				init.pointerId = ev.pointerId;
				init.pointerType = ev.pointerType;
				init.isPrimary = ev.isPrimary;
				sent = new PointerEvent(ev.type, init);
			}
			ev.stopImmediatePropagation();
			if (!hit.dispatchEvent(sent)) ev.preventDefault();
		}
		el.addEventListener("pointerdown", forward, true);
		el.addEventListener("pointerup", forward, true);
		el.addEventListener("wheel", forward, { capture: true, passive: false });
	};
});

static void btrcJsDomInit(void) {
	btrcJsInstallStyles();
	btrcJsInstallControlStyles();
	btrcJsDomInitState();
	btrcJsDomInitListeners();
	btrcJsInstallWindowModes();
	btrcJsInstallWindowModeInput();
	btrcJsInstallPickerFsHelpers();
	btrcJsInstallPickerFileApis();
	btrcJsInstallPickerDownloadHelper();
	btrcJsInstallMenuNavigation();
	btrcJsInstallMenuPopupBuilder();
	btrcJsInstallMenuPresenters();
	btrcJsInstallGestureBindings();
	btrcJsInstallDisplayLink();
	btrcJsInstallPointerBindings();
	btrcJsInstallElementBindings();
	btrcJsInstallCapturePrimitives();
	btrcJsInstallCaptureTreeWalker();
}

EM_JS(double, btrcJsViewportWidth, (void), {
	return (typeof window !== "undefined" && window.innerWidth) ? window.innerWidth : 1280.0;
});

EM_JS(double, btrcJsViewportHeight, (void), {
	return (typeof window !== "undefined" && window.innerHeight) ? window.innerHeight : 720.0;
});

EM_JS(double, btrcJsDevicePixelRatio, (void), {
	return (typeof window !== "undefined" && window.devicePixelRatio) ? window.devicePixelRatio : 1.0;
});

EM_JS(int, btrcJsInputModality, (void), {
	if (typeof window === "undefined") return 0;
	var hasTouch = (typeof navigator !== "undefined" && navigator.maxTouchPoints > 0) || ("ontouchstart" in window);
	var hasFine = typeof window.matchMedia === "function" ? window.matchMedia("(any-pointer: fine)").matches : !hasTouch;
	if (hasTouch && hasFine) return 2;
	if (hasTouch) return 1;
	return 0;
});

EM_JS(double, btrcJsSafeAreaInset, (int side), {
	if (typeof document === "undefined" || typeof window === "undefined" || !window.getComputedStyle) return 0.0;
	var probe = window.__btrcSafeAreaProbe;
	if (!probe) {
		probe = document.createElement("div");
		probe.style.position = "fixed";
		probe.style.visibility = "hidden";
		probe.style.pointerEvents = "none";
		probe.style.paddingTop = "env(safe-area-inset-top, 0px)";
		probe.style.paddingBottom = "env(safe-area-inset-bottom, 0px)";
		probe.style.paddingLeft = "env(safe-area-inset-left, 0px)";
		probe.style.paddingRight = "env(safe-area-inset-right, 0px)";
		(document.body || document.documentElement).appendChild(probe);
		window.__btrcSafeAreaProbe = probe;
	}
	var cs = window.getComputedStyle(probe);
	var raw = side === 0 ? cs.paddingTop : (side === 1 ? cs.paddingBottom : (side === 2 ? cs.paddingLeft : cs.paddingRight));
	var val = parseFloat(raw || "0");
	return isFinite(val) && val > 0 ? val : 0.0;
});

EM_JS(void, btrcJsSetDocumentTitle, (const char* titlePtr), {
	if (typeof document !== "undefined") {
		document.title = UTF8ToString(titlePtr);
	}
});

EM_JS(int, btrcJsModifierState, (void), {
	if (typeof window !== "undefined" && window.__btrcWebDom) {
		return window.__btrcWebDom.modifiers | 0;
	}
	return 0;
});

EM_JS(void, btrcJsElementCreate, (int elementId, int kind, const char* textPtr, const char* selectorPtr), {
	if (typeof document === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var tag = "div";
	if (kind === 3) tag = "button";
	else if (kind === 4) tag = "span";
	else if (kind === 5) tag = "input";
	else if (kind === 6) tag = "canvas";
	else if (kind === 7) tag = "canvas";
	else if (kind === 8) tag = "progress";
	else if (kind === 9) tag = "meter";
	else if (kind === 10) tag = "input";
	else if (kind === 11) tag = "select";
	else if (kind === 12) tag = "iframe";
	else if (kind === 13) tag = "input";
	else if (kind === 14) tag = "div";
	var el = document.createElement(tag);
	el.dataset.btrcId = String(elementId);
	el.style.boxSizing = "border-box";
	if (kind === 5) {
		el.type = "text";
		el.value = UTF8ToString(textPtr);
	} else if (kind === 13) {
		el.type = "checkbox";
		el.setAttribute("role", "switch");
		el.setAttribute("aria-checked", "false");
		el.className = "btrc-switch";
	} else if (kind === 14) {
		el.setAttribute("role", "radiogroup");
		el.className = "btrc-segmented";
		el.style.display = "flex";
		el.style.alignItems = "stretch";
		el.style.minHeight = "44px";
	} else if (kind === 8) {
		el.className = "btrc-progress";
	} else if (kind === 10) {
		el.type = "range";
		el.className = "btrc-slider";
	} else if (kind === 6) {
		var sel = UTF8ToString(selectorPtr);
		if (sel.length > 0 && sel.charAt(0) === "#") {
			el.id = sel.slice(1);
		}
	} else if (kind === 3 || kind === 4) {
		el.textContent = UTF8ToString(textPtr);
	}
	if (kind === 1) {
		el.style.position = "relative";
		el.style.overflow = "hidden";
		el.dataset.btrcTheme = "system";
	} else {
		el.style.position = "absolute";
	}
	window.__btrcWebDom.nodes[elementId] = el;
	if (window.__btrcWebDom.bindElementEvents) {
		window.__btrcWebDom.bindElementEvents(el, elementId, kind);
	}
	if (kind === 1 && window.__btrcWebDom.modes && window.__btrcWebDom.modes.bindRoot) {
		window.__btrcWebDom.modes.bindRoot(el);
	}
});

EM_JS(void, btrcJsElementDestroy, (int elementId), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	if (window.__btrcWebDom.setDisplayFrameActive) {
		window.__btrcWebDom.setDisplayFrameActive(elementId, 0);
	}
	delete window.__btrcWebDom.iframeOrigins[elementId];
	var dlg = window.__btrcWebDom.dialogs[elementId];
	if (dlg) {
		if (dlg.open && typeof dlg.close === "function") dlg.close();
		if (dlg.parentNode) dlg.parentNode.removeChild(dlg);
		delete window.__btrcWebDom.dialogs[elementId];
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (el) {
		if (el.parentNode) {
			el.parentNode.removeChild(el);
		}
		delete window.__btrcWebDom.nodes[elementId];
	}
});

EM_JS(void, btrcJsElementMountRoot, (int elementId, int visible), {
	if (typeof document === "undefined" || !window.__btrcWebDom || !document.body) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (!el) {
		return;
	}
	if (visible) {
		if (!el.parentNode) {
			document.body.appendChild(el);
		}
		el.style.display = "";
	} else {
		el.style.display = "none";
	}
});

EM_JS(void, btrcJsWindowPresentSheet, (int windowId, int parentWindowId), {
	if (typeof document === "undefined" || !window.__btrcWebDom || !document.body) {
		return;
	}
	var w = window.__btrcWebDom;
	var el = w.nodes[windowId];
	if (!el) return;
	var parentEl = w.nodes[parentWindowId] || document.body;
	var dlg = w.dialogs[windowId];
	if (!dlg) {
		dlg = document.createElement("dialog");
		dlg.className = "btrc-sheet";
		dlg.dataset.btrcSheetWindow = String(windowId);
		dlg.addEventListener("cancel", function(ev) {
			ev.preventDefault();
			w.pushEvent(24, windowId, 0, 0, 0, 0, 0, 27, 0, 0, 0, "");
		});
		w.dialogs[windowId] = dlg;
	}
	dlg.dataset.btrcSheetFor = String(parentWindowId);
	if (el.dataset.btrcTheme === "system" && parentEl.dataset && parentEl.dataset.btrcTheme) {
		dlg.dataset.btrcTheme = parentEl.dataset.btrcTheme;
	} else if (el.dataset.btrcTheme) {
		dlg.dataset.btrcTheme = el.dataset.btrcTheme;
	}
	if (el.parentNode !== dlg) {
		dlg.appendChild(el);
	}
	el.style.display = "";
	el.style.visibility = "visible";
	var host = (parentEl && parentEl.isConnected) ? parentEl : document.body;
	if (dlg.parentNode !== host) {
		host.appendChild(dlg);
	}
	if (!dlg.open && typeof dlg.showModal === "function") {
		dlg.showModal();
	}
});

EM_JS(void, btrcJsWindowDismissSheet, (int windowId), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var dlg = window.__btrcWebDom.dialogs[windowId];
	if (!dlg) return;
	if (dlg.open && typeof dlg.close === "function") {
		dlg.close();
	}
	if (dlg.parentNode) {
		dlg.parentNode.removeChild(dlg);
	}
});

EM_JS(void, btrcJsWindowSetAppearance, (int elementId, int appearance), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var el = window.__btrcWebDom.nodes[elementId];
	var theme = appearance === 2 ? "dark" : (appearance === 1 ? "light" : "system");
	var scheme = appearance === 2 ? "dark" : (appearance === 1 ? "light" : "light dark");
	if (el) {
		el.dataset.btrcTheme = theme;
		el.style.colorScheme = scheme;
	}
	var dlg = window.__btrcWebDom.dialogs[elementId];
	if (dlg) {
		dlg.dataset.btrcTheme = theme;
		dlg.style.colorScheme = scheme;
	}
	if (typeof document !== "undefined" && document.documentElement) {
		document.documentElement.dataset.btrcTheme = theme;
		document.documentElement.style.colorScheme = scheme;
	}
});

EM_JS(void, btrcJsWindowSetDisplayFrameActive, (int windowId, int active), {
	if (typeof window === "undefined" || !window.__btrcWebDom || !window.__btrcWebDom.setDisplayFrameActive) {
		return;
	}
	window.__btrcWebDom.setDisplayFrameActive(windowId, active);
});

EM_JS(void, btrcJsElementInsertChild, (int parentId, int childId, int index), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var parent = window.__btrcWebDom.nodes[parentId];
	var child = window.__btrcWebDom.nodes[childId];
	if (!parent || !child) {
		return;
	}
	if (index < 0 || index >= parent.children.length) {
		parent.appendChild(child);
	} else {
		parent.insertBefore(child, parent.children[index]);
	}
});

EM_JS(void, btrcJsElementRemoveChild, (int parentId, int childId), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var parent = window.__btrcWebDom.nodes[parentId];
	var child = window.__btrcWebDom.nodes[childId];
	if (parent && child && child.parentNode === parent) {
		parent.removeChild(child);
	}
});

EM_JS(void, btrcJsElementSetRect, (int elementId, double x, double y, double w, double h), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (!el) {
		return;
	}
	el.style.left = x + "px";
	el.style.top = y + "px";
	el.style.width = w + "px";
	el.style.height = h + "px";
});

EM_JS(void, btrcJsElementSetVisible, (int elementId, int visible), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (el) {
		el.style.visibility = visible ? "visible" : "hidden";
	}
});

EM_JS(void, btrcJsElementSetEnabled, (int elementId, int enabled), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (el) {
		el.disabled = !enabled;
		el.style.pointerEvents = enabled ? "" : "none";
	}
});

EM_JS(void, btrcJsElementSetCursor, (int elementId, const char* cssPtr), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (el) {
		el.style.cursor = UTF8ToString(cssPtr);
	}
});

EM_JS(void, btrcJsElementSetFont, (int elementId, double sizePoints, int bold), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (el) {
		el.style.fontSize = sizePoints + "pt";
		el.style.fontWeight = bold ? "700" : "400";
	}
});

EM_JS(void, btrcJsElementSetText, (int elementId, int kind, const char* textPtr), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (!el) {
		return;
	}
	var text = UTF8ToString(textPtr);
	if (kind === 5) {
		el.value = text;
	} else if (kind === 3 && el.dataset.btrcSymbol) {
		var lbl = el.querySelector(".btrc-btn-label");
		if (text) {
			if (!lbl) {
				lbl = document.createElement("span");
				lbl.className = "btrc-btn-label";
				el.appendChild(lbl);
			}
			lbl.textContent = text;
		} else if (lbl && lbl.parentNode) {
			lbl.parentNode.removeChild(lbl);
		}
	} else {
		el.textContent = text;
	}
});

/* Measure a detached button too, without changing the live element's frame,
 * focus or visibility. The caller caches both dimensions until its content changes. */
EM_JS(int, btrcJsButtonSize, (int elementId, int* outW, int* outH), {
	if (typeof document === "undefined" || !document.body || !window.__btrcWebDom) return 0;
	var button = window.__btrcWebDom.nodes[elementId];
	if (!button) return 0;
	var sample = button.cloneNode(true);
	sample.removeAttribute("id");
	sample.hidden = false;
	sample.setAttribute("aria-hidden", "true");
	sample.tabIndex = -1;
	Object.assign(sample.style, {
		position: "absolute", visibility: "hidden", pointerEvents: "none",
		left: "0", top: "0", transform: "none", whiteSpace: "nowrap",
		width: "max-content", height: "max-content"
	});
	document.body.appendChild(sample);
	try {
		var rect = sample.getBoundingClientRect();
		HEAP32[outW >> 2] = Math.ceil(rect.width);
		HEAP32[outH >> 2] = Math.ceil(rect.height);
		return 1;
	} finally {
		sample.remove();
	}
});

EM_JS(void, btrcJsElementSetButtonSymbol, (int elementId, const char* namePtr, const char* svgPtr, const char* titlePtr), {
	if (typeof window === "undefined" || typeof document === "undefined" || !window.__btrcWebDom) return;
	var el = window.__btrcWebDom.nodes[elementId];
	if (!el) return;
	var name = UTF8ToString(namePtr);
	var svg = UTF8ToString(svgPtr);
	var title = UTF8ToString(titlePtr);
	el.dataset.btrcSymbol = name;
	el.style.display = "inline-flex";
	el.style.alignItems = "center";
	el.style.justifyContent = "center";
	el.style.gap = "5px";
	while (el.firstChild) el.removeChild(el.firstChild);
	if (svg) {
		var icon = document.createElement("span");
		icon.className = "btrc-btn-icon";
		icon.setAttribute("aria-hidden", "true");
		icon.style.display = "inline-flex";
		icon.style.alignItems = "center";
		if (typeof DOMParser !== "undefined") {
			var parsed = new DOMParser().parseFromString(svg, "image/svg+xml");
			if (parsed && parsed.documentElement && parsed.documentElement.tagName.toLowerCase() === "svg") {
				icon.appendChild(document.importNode(parsed.documentElement, true));
			}
		}
		el.appendChild(icon);
	}
	if (title) {
		var lbl = document.createElement("span");
		lbl.className = "btrc-btn-label";
		lbl.textContent = title;
		el.appendChild(lbl);
	}
});

EM_JS(void, btrcJsElementSetSearch, (int elementId, int decorated), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var el = window.__btrcWebDom.nodes[elementId];
	if (!el) return;
	el.dataset.btrcSearch = "1";
	el.type = decorated ? "search" : "text";
	if (!decorated) el.setAttribute("role", "searchbox");
	el.setAttribute("enterkeyhint", "search");
});

EM_JS(void, btrcJsElementSetPlaceholder, (int elementId, const char* textPtr), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (el) {
		el.placeholder = UTF8ToString(textPtr);
	}
});

EM_JS(void, btrcJsElementSetTooltip, (int elementId, const char* textPtr), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (el) {
		el.title = UTF8ToString(textPtr);
	}
});

EM_JS(void, btrcJsElementSetAccessibilityLabel, (int elementId, const char* labelPtr), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (!el) {
		return;
	}
	/* Composite wrappers handle geometry. Name the semantic control within. */
	el = el.btrcLabelTarget || el;
	var label = UTF8ToString(labelPtr);
	if (label.length > 0) {
		el.setAttribute("aria-label", label);
	} else {
		el.removeAttribute("aria-label");
	}
});

EM_JS(void, btrcJsElementFocus, (int elementId), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (el && typeof el.focus === "function") {
		el.focus();
	}
});

EM_JS(void, btrcJsElementSetButtonRole, (int elementId, int role), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (!el) {
		return;
	}
	el.dataset.btrcRole = ["default", "primary", "destructive", "subtle", "record"][role];
	el.style.overflow = "hidden";
	el.style.textOverflow = "ellipsis";
	el.style.whiteSpace = "nowrap";
});

EM_JS(void, btrcJsElementSetMonospacedDigits, (int elementId, int enabled), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (el) {
		el.style.fontVariantNumeric = enabled ? "tabular-nums" : "";
	}
});

EM_JS(void, btrcJsElementSetTextColor, (int elementId, int custom, int r, int g, int b, int a), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (el) {
		el.style.color = custom ? ("rgba(" + r + "," + g + "," + b + "," + (a / 255.0) + ")") : "";
	}
});

EM_JS(void, btrcJsElementSetAlignment, (int elementId, int alignment), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (el) {
		el.style.textAlign = alignment === 1 ? "center" : (alignment === 2 ? "right" : "left");
	}
});

EM_JS(void, btrcJsElementSetBordered, (int elementId, int bordered), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (!el) return;
	if (bordered) {
		el.classList.remove("btrc-borderless");
	} else {
		el.classList.add("btrc-borderless");
	}
});

EM_JS(void, btrcJsElementSetTransparent, (int elementId, int transparent), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (el) {
		el.classList.toggle("btrc-transparent", !!transparent);
		el.style.background = transparent ? "transparent" : "";
	}
});

EM_JS(void, btrcJsElementSetInputTransparent, (int elementId, int transparent), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (el) {
		el.style.pointerEvents = transparent ? "none" : "";
	}
});

EM_JS(void, btrcJsElementSetSelected, (int elementId, int selected), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (el) {
		if (el.getAttribute("role") === "switch") {
			el.checked = !!selected;
			el.setAttribute("aria-checked", selected ? "true" : "false");
		} else {
			el.setAttribute("aria-pressed", selected ? "true" : "false");
		}
	}
});

EM_JS(void, btrcJsElementSetWrapping, (int elementId, int wrapping), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (el) {
		el.style.whiteSpace = wrapping ? "normal" : "nowrap";
	}
});

EM_JS(void, btrcJsElementSetSecondary, (int elementId, int secondary), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (el) {
		el.style.opacity = secondary ? "0.68" : "";
	}
});

EM_JS(void, btrcJsElementSetProgressColor, (int elementId, int custom, int r, int g, int b, int a), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var el = window.__btrcWebDom.nodes[elementId];
	if (!el) return;
	if (custom) {
		var css = "rgba(" + r + "," + g + "," + b + "," + (a / 255.0) + ")";
		el.style.setProperty("--btrc-spinner-color", css);
		el.style.accentColor = css;
		el.style.color = css;
	} else {
		el.style.removeProperty("--btrc-spinner-color");
		el.style.accentColor = "";
		el.style.color = "";
	}
});

EM_JS(void, btrcJsElementSetSliderAccentColor, (int elementId, int custom, int r, int g, int b, int a), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var el = window.__btrcWebDom.nodes[elementId];
	if (!el) return;
	if (custom) {
		var css = "rgba(" + r + "," + g + "," + b + "," + (a / 255.0) + ")";
		el.style.accentColor = css;
		el.dataset.btrcSliderAccent = css;
	} else {
		el.style.accentColor = "";
		delete el.dataset.btrcSliderAccent;
	}
	if (window.__btrcWebDom.updateSliderTrack) window.__btrcWebDom.updateSliderTrack(el);
});

EM_JS(void, btrcJsElementSetSliderTrackColor, (int elementId, int custom, int r, int g, int b, int a), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var el = window.__btrcWebDom.nodes[elementId];
	if (!el) return;
	if (custom) {
		el.dataset.btrcSliderTrack = "rgba(" + r + "," + g + "," + b + "," + (a / 255.0) + ")";
	} else {
		delete el.dataset.btrcSliderTrack;
	}
	if (window.__btrcWebDom.updateSliderTrack) window.__btrcWebDom.updateSliderTrack(el);
});

EM_JS(void, btrcJsElementSetPanelBorder, (int elementId, int r, int g, int b, int a, double width), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (!el) {
		return;
	}
	if (width > 0.0) {
		el.style.border = width + "px solid rgba(" + r + "," + g + "," + b + "," + (a / 255.0) + ")";
	} else {
		el.style.border = "none";
	}
});

EM_JS(void, btrcJsElementSetScrollBars, (int elementId, int horizontal, int vertical, int autoHide), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (!el) {
		return;
	}
	el.style.overflowX = horizontal ? (autoHide ? "auto" : "scroll") : "hidden";
	el.style.overflowY = vertical ? (autoHide ? "auto" : "scroll") : "hidden";
});

EM_JS(void, btrcJsElementSetFlexLayout, (int elementId, int vertical, double spacing, int alignment), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (!el) {
		return;
	}
	el.style.display = "flex";
	el.style.flexDirection = vertical ? "column" : "row";
	el.style.gap = spacing + "px";
	el.style.alignItems = alignment === 1 ? "center" : (alignment === 2 ? "flex-end" : "flex-start");
});

EM_JS(void, btrcJsElementSetPadding, (int elementId, double top, double right, double bottom, double left), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (el) {
		el.style.padding = top + "px " + right + "px " + bottom + "px " + left + "px";
	}
});

EM_JS(void, btrcJsElementSetPanelStyle, (int elementId, int r, int g, int b, int a, double radius, int appearance), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (!el) {
		return;
	}
	el.style.backgroundColor = "rgba(" + r + "," + g + "," + b + "," + (a / 255.0) + ")";
	el.style.borderRadius = radius + "px";
	el.style.colorScheme = appearance === 2 ? "dark" : (appearance === 1 ? "light" : "");
	if (appearance === 2) el.dataset.btrcTheme = "dark";
	else if (appearance === 1) el.dataset.btrcTheme = "light";
	else delete el.dataset.btrcTheme;
});

EM_JS(void, btrcJsElementSetGridLayout, (int elementId, int cols, int rows, double colGap, double rowGap), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (!el) {
		return;
	}
	el.style.display = "grid";
	el.style.gridTemplateColumns = "repeat(" + cols + ", auto)";
	el.style.gridTemplateRows = "repeat(" + rows + ", auto)";
	el.style.columnGap = colGap + "px";
	el.style.rowGap = rowGap + "px";
});

EM_JS(void, btrcJsElementSetGridTracks, (int elementId, const char* colsPtr, const char* rowsPtr), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var el = window.__btrcWebDom.nodes[elementId];
	if (!el) return;
	var cols = UTF8ToString(colsPtr);
	var rows = UTF8ToString(rowsPtr);
	el.style.display = "grid";
	if (cols) el.style.gridTemplateColumns = cols;
	if (rows) el.style.gridTemplateRows = rows;
});

EM_JS(void, btrcJsElementSetGridCell, (int elementId, int column, int row, int hidden), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var el = window.__btrcWebDom.nodes[elementId];
	if (!el) return;
	el.style.position = "relative";
	el.style.left = "";
	el.style.top = "";
	el.style.gridColumn = String(column + 1);
	el.style.gridRow = String(row + 1);
	/* Grid visibility is independent of a button, grid or flex layout. */
	el.hidden = !!hidden;
});

EM_JS(void, btrcJsElementSetSliderDefault, (int elementId, int hasDefault, double defaultValue), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var el = window.__btrcWebDom.nodes[elementId];
	if (!el) return;
	el.dataset.btrcHasDefault = hasDefault ? "1" : "0";
	el.dataset.btrcDefaultValue = String(defaultValue);
});

EM_JS(void, btrcJsElementSetScrollOffset, (int elementId, double x, double y), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (el) {
		el.style.overflow = "auto";
		el.scrollLeft = x;
		el.scrollTop = y;
	}
});

EM_JS(void, btrcJsElementSetRange, (int elementId, double minVal, double maxVal, double stepVal), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (el) {
		el.min = String(minVal);
		el.max = String(maxVal);
		el.step = stepVal > 0 ? String(stepVal) : "any";
		if (window.__btrcWebDom.updateSliderTrack) window.__btrcWebDom.updateSliderTrack(el);
	}
});

EM_JS(void, btrcJsElementSetValue, (int elementId, double value), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (el) {
		el.value = String(value);
		if (window.__btrcWebDom.updateSliderTrack) window.__btrcWebDom.updateSliderTrack(el);
	}
});

EM_JS(void, btrcJsElementClearOptions, (int elementId), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (el) {
		el.innerHTML = "";
	}
});

EM_JS(void, btrcJsElementAddOption, (int elementId, const char* keyPtr, const char* titlePtr, int enabled), {
	if (typeof document === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (!el) {
		return;
	}
	if (el.getAttribute("role") === "radiogroup") {
		var segIndex = el.children.length;
		var seg = document.createElement("button");
		seg.type = "button";
		seg.setAttribute("role", "radio");
		seg.setAttribute("aria-checked", "false");
		seg.className = "btrc-segment";
		seg.style.flex = "1 1 0";
		seg.style.minHeight = "44px";
		seg.disabled = !enabled;
		seg.dataset.btrcSegmentIndex = String(segIndex);
		seg.dataset.btrcSegmentLabel = UTF8ToString(titlePtr);
		seg.textContent = seg.dataset.btrcSegmentLabel;
		seg.addEventListener("click", function() {
			if (seg.disabled || el.getAttribute("aria-disabled") === "true") return;
			var chosen = parseInt(seg.dataset.btrcSegmentIndex || "0", 10);
			for (var i = 0; i < el.children.length; i++) {
				var ch = el.children[i];
				var active = i === chosen;
				ch.setAttribute("aria-checked", active ? "true" : "false");
				ch.classList.toggle("btrc-segment-selected", active);
			}
			window.__btrcWebDom.pushEvent(18, elementId, 0, 0, 0, 0, 0, 0, window.__btrcWebDom.modifiers, chosen, chosen, "");
		});
		el.appendChild(seg);
		return;
	}
	var opt = document.createElement("option");
	opt.value = UTF8ToString(keyPtr);
	opt.textContent = UTF8ToString(titlePtr);
	opt.disabled = !enabled;
	el.appendChild(opt);
});

EM_JS(void, btrcJsElementSetSelectedIndex, (int elementId, int index), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (!el) {
		return;
	}
	if (el.getAttribute("role") === "radiogroup") {
		for (var i = 0; i < el.children.length; i++) {
			var ch = el.children[i];
			var active = i === index;
			ch.setAttribute("aria-checked", active ? "true" : "false");
			ch.classList.toggle("btrc-segment-selected", active);
		}
		return;
	}
	el.selectedIndex = index;
});

EM_JS(void, btrcJsElementSetOptionEnabled, (int elementId, int index, int enabled), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (!el || index < 0 || index >= el.children.length) {
		return;
	}
	el.children[index].disabled = !enabled;
});

EM_JS(void, btrcJsElementSetOptionSymbol, (int elementId, int index, const char* symbolPtr, const char* svgPtr), {
	if (typeof document === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (!el || index < 0 || index >= el.children.length) {
		return;
	}
	var seg = el.children[index];
	var sym = UTF8ToString(symbolPtr);
	var svg = UTF8ToString(svgPtr);
	var label = seg.dataset.btrcSegmentLabel || "";
	seg.dataset.btrcSymbol = sym;
	if (svg.length > 0) {
		var iconSpan = document.createElement("span");
		iconSpan.className = "btrc-segment-icon";
		iconSpan.innerHTML = svg;
		seg.textContent = "";
		seg.appendChild(iconSpan);
		if (label.length > 0) {
			var txt = document.createElement("span");
			txt.textContent = label;
			seg.appendChild(txt);
		}
	} else {
		seg.textContent = label;
	}
});

EM_JS(void, btrcJsElementSetImageRGBA, (int elementId, int width, int height, const unsigned char* pixelsPtr), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var el = window.__btrcWebDom.nodes[elementId];
	if (!el || el.tagName !== "CANVAS") return;
	if (width <= 0 || height <= 0 || !pixelsPtr) {
		el.__btrcSourceCanvas = null;
		el.width = 1;
		el.height = 1;
		var clearCtx = el.getContext("2d");
		if (clearCtx) clearCtx.clearRect(0, 0, 1, 1);
		return;
	}
	var srcCanvas = el.__btrcSourceCanvas;
	if (!srcCanvas) {
		srcCanvas = document.createElement("canvas");
		el.__btrcSourceCanvas = srcCanvas;
	}
	srcCanvas.width = width;
	srcCanvas.height = height;
	var srcCtx = srcCanvas.getContext("2d");
	if (srcCtx) {
		var byteLen = width * height * 4;
		var copy = new Uint8ClampedArray(HEAPU8.subarray(pixelsPtr, pixelsPtr + byteLen));
		srcCtx.putImageData(new ImageData(copy, width, height), 0, 0);
	}
	var crop = el.__btrcCrop;
	if (crop && crop.active) {
		var sw = Math.max(1, Math.round(width * crop.w));
		var sh = Math.max(1, Math.round(height * crop.h));
		el.width = sw;
		el.height = sh;
		var cropCtx = el.getContext("2d");
		if (cropCtx) {
			cropCtx.clearRect(0, 0, sw, sh);
			cropCtx.drawImage(srcCanvas, crop.x * width, crop.y * height, crop.w * width, crop.h * height, 0, 0, sw, sh);
		}
		return;
	}
	el.width = width;
	el.height = height;
	var ctx = el.getContext("2d");
	if (ctx) {
		ctx.clearRect(0, 0, width, height);
		ctx.drawImage(srcCanvas, 0, 0);
	}
});

EM_JS(void, btrcJsElementSetImageSourceRect, (int elementId, int active, double x, double y, double width, double height), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var el = window.__btrcWebDom.nodes[elementId];
	if (!el || el.tagName !== "CANVAS") return;
	el.__btrcCrop = active ? { active: true, x: x, y: y, w: width, h: height } : null;
	var srcCanvas = el.__btrcSourceCanvas;
	if (!srcCanvas || srcCanvas.width <= 0 || srcCanvas.height <= 0) return;
	var iw = srcCanvas.width;
	var ih = srcCanvas.height;
	if (active) {
		var sw = Math.max(1, Math.round(iw * width));
		var sh = Math.max(1, Math.round(ih * height));
		el.width = sw;
		el.height = sh;
		var ctx = el.getContext("2d");
		if (ctx) {
			ctx.clearRect(0, 0, sw, sh);
			ctx.drawImage(srcCanvas, x * iw, y * ih, width * iw, height * ih, 0, 0, sw, sh);
		}
	} else {
		el.width = iw;
		el.height = ih;
		var fullCtx = el.getContext("2d");
		if (fullCtx) {
			fullCtx.clearRect(0, 0, iw, ih);
			fullCtx.drawImage(srcCanvas, 0, 0);
		}
	}
});

EM_JS(void, btrcJsElementSetIframeSrcDoc, (int elementId, const char* htmlPtr), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (el) {
		el.setAttribute("sandbox", "allow-scripts");
		el.srcdoc = UTF8ToString(htmlPtr);
	}
});

EM_JS(void, btrcJsElementSetIframeAllowedOrigins, (int elementId, const char* packedPtr), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var packed = UTF8ToString(packedPtr);
	var list = [];
	if (packed) {
		var parts = packed.split("\n");
		for (var i = 0; i < parts.length; i++) {
			var s = parts[i].trim().toLowerCase();
			if (s) list.push(s);
		}
	}
	window.__btrcWebDom.iframeOrigins[elementId] = list;
});

EM_JS(void, btrcJsElementPostIframeMessage, (int elementId, const char* jsonPtr), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return;
	}
	var el = window.__btrcWebDom.nodes[elementId];
	if (el && el.contentWindow) {
		var allow = window.__btrcWebDom.iframeOrigins[elementId] || [];
		var target = (el.src && allow.length === 1) ? allow[0] : "*";
		el.contentWindow.postMessage(UTF8ToString(jsonPtr), target);
	}
});

/* The run loop's wait: resolves on the next event the page queues for the
 * program (btrcJsWakeWaiter), or after timeoutMs when it is not negative.
 * Returns 1 when an event woke it, 0 on the timeout and -1 at once outside
 * a page, where no event can come. */
EM_ASYNC_JS(int, btrcJsWaitForEvents, (double timeoutMs), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return -1;
	var w = window.__btrcWebDom;
	if (w.eventsPending) {
		w.eventsPending = false;
		return 1;
	}
	return await new Promise(function(resolve) {
		var timer = 0;
		w.eventWaiter = function() {
			if (timer) window.clearTimeout(timer);
			w.eventWaiter = null;
			resolve(1);
		};
		if (timeoutMs >= 0) {
			timer = window.setTimeout(function() {
				w.eventWaiter = null;
				resolve(0);
			}, timeoutMs);
		}
	});
});

/* Wakes the run loop's wait, or tells the next wait not to sleep. */
EM_JS(void, btrcJsWakeWaiter, (void), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var w = window.__btrcWebDom;
	if (w.eventWaiter) {
		w.eventWaiter();
	} else {
		w.eventsPending = true;
	}
});

EM_JS(void, btrcJsScheduleWakeAt, (double delayMs), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var w = window.__btrcWebDom;
	if (w.wakeTimerId) window.clearTimeout(w.wakeTimerId);
	w.wakeTimerId = 0;
	if (delayMs < 0) return;
	w.wakeTimerId = window.setTimeout(function() {
		w.wakeTimerId = 0;
		Module._btrcWebDomWakeTimerFromJs(w.modifiers);
	}, Math.ceil(delayMs));
});

EM_JS(void, btrcJsClipboardWrite, (const char* textPtr), {
	var text = UTF8ToString(textPtr);
	if (typeof window !== "undefined" && window.__btrcWebDom) {
		window.__btrcWebDom.clipboard = text;
	}
	if (typeof navigator !== "undefined" && navigator.clipboard && navigator.clipboard.writeText) {
		navigator.clipboard.writeText(text).catch(function() {});
	}
});

EM_JS(void, btrcJsAlert, (const char* titlePtr, const char* msgPtr), {
	if (typeof window !== "undefined" && typeof window.alert === "function") {
		var title = UTF8ToString(titlePtr);
		var message = UTF8ToString(msgPtr);
		window.alert(title ? (title + "\n\n" + message) : message);
	}
});

EM_JS(void, btrcJsWindowSetBatchActive, (int windowId, int active), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var w = window.__btrcWebDom;
	var el = w.nodes[windowId];
	if (!el) return;
	el.style.contain = active ? "layout style" : "";
});

EM_ASYNC_JS(int, btrcJsDialog, (const char* titlePtr, const char* msgPtr, const char* labelsPtr, int count, const char* cancelPtr, const char* defPtr, const char* phPtr), {
	var title = UTF8ToString(titlePtr), message = UTF8ToString(msgPtr);
	var prompt = !!defPtr;
	var labels = prompt ? [UTF8ToString(labelsPtr), UTF8ToString(cancelPtr)] : UTF8ToString(labelsPtr).split(String.fromCharCode(31), count);
	var w = typeof window !== "undefined" && window.__btrcWebDom;
	if (typeof document === "undefined" || !document.body) {
		if (typeof window === "undefined") return -1;
		var text = title ? title + "\n\n" + message : message;
		if (!prompt) return window.confirm ? (window.confirm(text) ? 0 : 1) : -1;
		var answer = window.prompt ? window.prompt(text, UTF8ToString(defPtr)) : null;
		if (answer === null || !w) return -1;
		w.writeScratch(answer, false);
		return 0;
	}
	return await new Promise(function(resolve) {
		var dlg = document.createElement("dialog"), input = null;
		dlg.className = "btrc-sheet";
		dlg.style.cssText = "padding:18px 20px;max-width:460px;font-family:system-ui,-apple-system,sans-serif";
		dlg.style.minWidth = prompt ? "320px" : "300px";
		function block(content, css) {
			var el = document.createElement("div");
			el.style.cssText = css;
			el.textContent = content;
			dlg.appendChild(el);
			return el;
		}
		function finish(index) {
			if (!dlg.parentNode) return;
			if (input && index === 0) w.writeScratch(input.value, false);
			if (dlg.open) dlg.close();
			dlg.parentNode.removeChild(dlg);
			resolve(index);
		}
		if (title) block(title, "font-weight:600;font-size:15px;margin-bottom:8px");
		if (message) block(message, "font-size:13px;white-space:pre-wrap;margin-bottom:" + (prompt ? "12px" : "16px"));
		if (prompt) {
			input = document.createElement("input");
			input.type = "text";
			input.value = UTF8ToString(defPtr);
			input.placeholder = UTF8ToString(phPtr);
			input.style.cssText = "width:100%;box-sizing:border-box;padding:6px 10px;margin-bottom:16px;border-radius:6px;border:1px solid var(--btrc-border,#c8c8cc)";
			input.addEventListener("keydown", function(ev) {
				if (ev.key === "Enter") { ev.preventDefault(); finish(0); }
			});
			dlg.appendChild(input);
		}
		var row = block("", "display:flex;justify-content:flex-end;gap:8px");
		for (let i = labels.length - 1; i >= 0; i--) {
			var btn = document.createElement("button");
			btn.type = "button";
			btn.textContent = labels[i];
			btn.style.cssText = "padding:6px 14px;border-radius:6px;border:1px solid var(--btrc-border,#c8c8cc)";
			if (!prompt) btn.style.cursor = "pointer";
			if (i === 0) {
				btn.style.background = "var(--btrc-accent,#0a84ff)";
				btn.style.color = "#fff";
				if (prompt) btn.style.border = "none";
				else btn.style.borderColor = "transparent";
			}
			btn.addEventListener("click", function() { finish(i); });
			row.appendChild(btn);
		}
		dlg.addEventListener("cancel", function(ev) { ev.preventDefault(); finish(-1); });
		document.body.appendChild(dlg);
		if (typeof dlg.showModal === "function") dlg.showModal();
		else dlg.setAttribute("open", "");
		if (input) { input.focus(); input.select(); }
	});
});

EM_JS(void, btrcJsMenuCreate, (int menuId, int isBar), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	window.__btrcWebDom.menus[menuId] = { isBar: !!isBar, items: [] };
});

EM_JS(void, btrcJsMenuAddItem, (int menuId, int parentRow, int kind, int actionId, const char* titlePtr, int enabled, int checked, const char* shortcutPtr, int standardAction), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var m = window.__btrcWebDom.menus[menuId];
	if (!m) return;
	m.items.push({
		parentRow: parentRow,
		kind: kind,
		actionId: actionId,
		title: UTF8ToString(titlePtr),
		enabled: !!enabled,
		checked: !!checked,
		shortcut: UTF8ToString(shortcutPtr),
		standardAction: standardAction
	});
});

EM_JS(void, btrcJsMenuInstallBar, (int menuId), {
	if (typeof window !== "undefined" && window.__btrcWebDom && window.__btrcWebDom.renderMenuBar) {
		window.__btrcWebDom.renderMenuBar(menuId);
	}
});

EM_JS(void, btrcJsMenuShowContext, (int menuId, int anchorId, double x, double y), {
	if (typeof window !== "undefined" && window.__btrcWebDom && window.__btrcWebDom.showContextMenu) {
		window.__btrcWebDom.showContextMenu(menuId, anchorId, x, y);
	}
});

EM_JS(void, btrcJsMenuDismiss, (int menuId), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var w = window.__btrcWebDom;
	if (w.menuBarId === menuId) {
		w.closeAllPopups(false);
		if (w.menuBarEl && w.menuBarEl.parentNode) w.menuBarEl.parentNode.removeChild(w.menuBarEl);
		w.menuBarEl = null;
		w.menuBarId = 0;
	}
	if (w.contextMenuId === menuId) {
		w.closeAllPopups(false);
	}
});

EM_JS(void, btrcJsMenuDestroy, (int menuId), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	delete window.__btrcWebDom.menus[menuId];
});

EM_JS(int, btrcJsPerformStandardEdit, (int action), {
	if (typeof document === "undefined") return 0;
	var el = document.activeElement;
	var isEditable = el && (el.tagName === "INPUT" || el.tagName === "TEXTAREA");
	if (action === 4) {
		if (isEditable && typeof el.select === "function") { el.select(); return 1; }
		if (typeof document.execCommand === "function") return document.execCommand("selectAll") ? 1 : 0;
		return 0;
	}
	var cmd = action === 1 ? "cut" : (action === 2 ? "copy" : (action === 3 ? "paste" : ""));
	if (!cmd) return 0;
	if (action === 3 && isEditable && typeof navigator !== "undefined" && navigator.clipboard && navigator.clipboard.readText) {
		navigator.clipboard.readText().then(function(txt) {
			var s = el.selectionStart || 0, e = el.selectionEnd || 0;
			el.value = el.value.slice(0, s) + txt + el.value.slice(e);
			el.selectionStart = el.selectionEnd = s + txt.length;
			el.dispatchEvent(new Event("input", { bubbles: true }));
		}).catch(function() {});
		return 1;
	}
	if (typeof document.execCommand === "function" && document.execCommand(cmd)) return 1;
	if ((action === 1 || action === 2) && isEditable) {
		var start = el.selectionStart || 0, end = el.selectionEnd || 0;
		var slice = el.value.slice(start, end);
		if (window.__btrcWebDom) window.__btrcWebDom.clipboard = slice;
		if (typeof navigator !== "undefined" && navigator.clipboard && navigator.clipboard.writeText) {
			navigator.clipboard.writeText(slice).catch(function() {});
		}
		if (action === 1 && end > start) {
			el.value = el.value.slice(0, start) + el.value.slice(end);
			el.selectionStart = el.selectionEnd = start;
			el.dispatchEvent(new Event("input", { bubbles: true }));
		}
		return 1;
	}
	return 0;
});

EM_ASYNC_JS(int, btrcJsChooseFileSync, (int requestId, int mode, const char* defaultNamePtr, const char* filtersPtr), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return 0;
	await window.__btrcWebDom.choose(requestId, mode, defaultNamePtr, filtersPtr, false);
	return 1;
});

EM_JS(int, btrcJsChooseFileAsync, (int requestId, int mode, const char* defaultNamePtr, const char* filtersPtr), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return 0;
	window.__btrcWebDom.choose(requestId, mode, defaultNamePtr, filtersPtr, true);
	return 1;
});

EM_JS(int, btrcJsDownloadFile, (const char* pathPtr), {
	if (typeof window === "undefined" || !window.__btrcWebDom || !window.__btrcWebDom.flushDownload) {
		return 0;
	}
	return window.__btrcWebDom.flushDownload(UTF8ToString(pathPtr)) ? 1 : 0;
});

EM_JS(int, btrcJsMeasureText, (const char* textPtr, const char* familyPtr, double pixelSize, int weight, double* metrics, double* widths), {
	if (typeof document === "undefined" && typeof OffscreenCanvas === "undefined") return 0;
	var canvas = typeof OffscreenCanvas !== "undefined" ? new OffscreenCanvas(1, 1) : document.createElement("canvas");
	var ctx = canvas.getContext("2d");
	if (!ctx) return 0;
	var text = UTF8ToString(textPtr);
	var family = UTF8ToString(familyPtr);
	var prefix = weight + " " + pixelSize + "px ";
	if (widths) {
		var fonts = typeof document !== "undefined" ? document.fonts : globalThis.fonts;
		if (fonts && fonts.check && !fonts.check(prefix + family, text)) return 0;
		var slot = widths >> 3;
		for (var fallback of ["monospace", "serif"]) {
			ctx.font = prefix + fallback;
			HEAPF64[slot++] = ctx.measureText(text).width;
			ctx.font = prefix + family + ", " + fallback;
			HEAPF64[slot++] = ctx.measureText(text).width;
		}
	}
	ctx.font = prefix + family;
	var m = ctx.measureText(text);
	var at = metrics >> 3;
	HEAPF64[at] = m.actualBoundingBoxLeft || 0;
	HEAPF64[at + 1] = m.actualBoundingBoxRight || 0;
	HEAPF64[at + 2] = m.width || 0;
	HEAPF64[at + 3] = m.actualBoundingBoxAscent || 0;
	HEAPF64[at + 4] = m.actualBoundingBoxDescent || 0;
	return 1;
});

EM_JS(int, btrcJsRasterizeTextInto, (const char* textPtr, const char* familyPtr, double pixelSize, int weight, int width, int height, int left, int baseline, unsigned char* dstPtr), {
	if (typeof document === "undefined" && typeof OffscreenCanvas === "undefined") return 0;
	var canvas = typeof OffscreenCanvas !== "undefined" ? new OffscreenCanvas(width, height) : document.createElement("canvas");
	canvas.width = width;
	canvas.height = height;
	var ctx = canvas.getContext("2d", { willReadFrequently: true });
	if (!ctx) return 0;
	var text = UTF8ToString(textPtr);
	ctx.font = weight + " " + pixelSize + "px " + UTF8ToString(familyPtr);
	ctx.fillStyle = "#ffffff";
	ctx.textBaseline = "alphabetic";
	ctx.fillText(text, left, baseline);
	HEAPU8.set(ctx.getImageData(0, 0, width, height).data, dstPtr);
	return 1;
});

EM_JS(void, btrcJsCaptureSetLayer, (int elementId, int width, int height, const unsigned char* pixelsPtr), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	var len = width * height * 4;
	window.__btrcWebDom.captureLayers[elementId] = {
		width: width,
		height: height,
		pixels: new Uint8Array(HEAPU8.subarray(pixelsPtr, pixelsPtr + len))
	};
});

EM_JS(void, btrcJsCaptureClearLayers, (void), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return;
	window.__btrcWebDom.captureLayers = Object.create(null);
});

EM_JS(int, btrcJsCaptureMeasure, (int elementId, double* measurement), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return 0;
	var el = window.__btrcWebDom.nodes[elementId];
	if (!el) return 0;
	var dpr = window.devicePixelRatio || 1.0;
	var r = el.getBoundingClientRect ? el.getBoundingClientRect() : { width: 0, height: 0 };
	var at = measurement >> 3;
	HEAPF64[at] = r.width;
	HEAPF64[at + 1] = r.height;
	HEAPF64[at + 2] = dpr;
	return 1;
});

EM_JS(int, btrcJsCaptureRenderInto, (int elementId, int pxW, int pxH, double dpr, unsigned char* dstPtr), {
	if (typeof window === "undefined" || !window.__btrcWebDom || !window.__btrcWebDom.paintDomTree) return 0;
	var w = window.__btrcWebDom;
	var el = w.nodes[elementId];
	if (!el) return 0;
	var canvas = document.createElement("canvas");
	canvas.width = pxW;
	canvas.height = pxH;
	var ctx = canvas.getContext("2d", { willReadFrequently: true });
	if (!ctx) return 0;
	var r = el.getBoundingClientRect ? el.getBoundingClientRect() : { left: 0, top: 0, width: pxW / dpr, height: pxH / dpr };
	ctx.scale(dpr, dpr);
	w.paintDomTree(ctx, el, r, dpr);
	var data = ctx.getImageData(0, 0, pxW, pxH).data;
	HEAPU8.set(data, dstPtr);
	return 1;
});

EM_JS(int, btrcJsCanvasConfigureWebGPU, (int elementId, int pixelWidth, int pixelHeight, int hdr), {
	if (typeof window === "undefined" || !window.__btrcWebDom) {
		return 0;
	}
	var canvas = window.__btrcWebDom.nodes[elementId];
	if (!canvas) {
		return 0;
	}
	var wantWidth = pixelWidth > 0 ? pixelWidth : 1;
	var wantHeight = pixelHeight > 0 ? pixelHeight : 1;
	if (canvas.width !== wantWidth) { canvas.width = wantWidth; }
	if (canvas.height !== wantHeight) { canvas.height = wantHeight; }
	if (canvas.dataset.btrcCanvasMode !== "2d" && typeof navigator !== "undefined" && navigator.gpu) {
		var ctx = canvas.getContext("webgpu");
		if (ctx) {
			canvas.dataset.btrcWebgpuHdr = hdr ? "1" : "0";
			canvas.dataset.btrcCanvasMode = "webgpu";
			return 2;
		}
	}
	var ctx2d = canvas.getContext("2d");
	if (!ctx2d) {
		return 0;
	}
	canvas.dataset.btrcWebgpuHdr = "0";
	canvas.dataset.btrcCanvasMode = "2d";
	return 1;
});

EM_JS(int, btrcJsCanvasUse2D, (int elementId), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return 0;
	var canvas = window.__btrcWebDom.nodes[elementId];
	if (!canvas || canvas.tagName !== "CANVAS" || canvas.dataset.btrcCanvasMode === "webgpu") return 0;
	if (!canvas.getContext("2d")) return 0;
	canvas.dataset.btrcCanvasMode = "2d";
	return 1;
});

EM_JS(int, btrcJsCanvasClearRGBA, (int elementId, int r, int g, int b, int a), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return 0;
	var canvas = window.__btrcWebDom.nodes[elementId];
	if (!canvas || canvas.tagName !== "CANVAS") return 0;
	var ctx = canvas.getContext("2d");
	if (!ctx) return 1;
	ctx.clearRect(0, 0, canvas.width, canvas.height);
	ctx.fillStyle = "rgba(" + r + "," + g + "," + b + "," + (a / 255.0) + ")";
	ctx.fillRect(0, 0, canvas.width, canvas.height);
	return 1;
});

EM_JS(int, btrcJsCanvasPresentRGBA, (int elementId, int width, int height, const unsigned char* pixelsPtr), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return 0;
	var canvas = window.__btrcWebDom.nodes[elementId];
	if (!canvas || canvas.tagName !== "CANVAS" || width <= 0 || height <= 0 || !pixelsPtr) return 0;
	canvas.width = width;
	canvas.height = height;
	var ctx = canvas.getContext("2d");
	if (!ctx) return 0;
	var copy = new Uint8ClampedArray(HEAPU8.subarray(pixelsPtr, pixelsPtr + width * height * 4));
	ctx.putImageData(new ImageData(copy, width, height), 0, 0);
	return 1;
});

EM_JS(int, btrcJsCanvasSupportsHDR, (void), {
	if (typeof window !== "undefined" && typeof window.matchMedia === "function") {
		return window.matchMedia("(dynamic-range: high)").matches ? 1 : 0;
	}
	return 0;
});

EM_JS(double, btrcJsWebLinearMemoryMb, (void), {
	if (typeof HEAP8 !== "undefined" && HEAP8 && HEAP8.buffer) {
		return HEAP8.buffer.byteLength / 1048576.0;
	}
	if (typeof wasmMemory !== "undefined" && wasmMemory && wasmMemory.buffer) {
		return wasmMemory.buffer.byteLength / 1048576.0;
	}
	return 0.0;
});

EM_JS(void, btrcJsDriverInstall, (void), {
	if (typeof window === "undefined") return;
	window.__btrcDriver = {
		send: function(jsonRpc) {
			var text = (typeof jsonRpc === "string") ? jsonRpc : JSON.stringify(jsonRpc);
			if (typeof Module === "undefined" || !Module._btrcWebDriverHandleJs) {
				return JSON.stringify({ok: false, error: "btrc web driver unavailable"});
			}
			var te = (typeof TextEncoder !== "undefined") ? new TextEncoder() : null;
			var bytes = te ? te.encode(text) : null;
			var len = bytes ? bytes.length : text.length;
			var ptr = Module._malloc(len + 1);
			if (!ptr) return JSON.stringify({ok: false, error: "out of memory"});
			if (bytes && typeof HEAPU8 !== "undefined") {
				HEAPU8.set(bytes, ptr);
				HEAPU8[ptr + len] = 0;
			} else if (typeof stringToUTF8 === "function") {
				stringToUTF8(text, ptr, len + 1);
			}
			var respPtr = Module._btrcWebDriverHandleJs(ptr);
			Module._free(ptr);
			return respPtr ? UTF8ToString(respPtr) : JSON.stringify({ok: false, error: "empty response"});
		}
	};
});

EM_JS(void, btrcJsDriverUninstall, (void), {
	if (typeof window !== "undefined" && window.__btrcDriver) {
		delete window.__btrcDriver;
	}
});

EM_JS(int, btrcJsModeSupported, (int mode), {
	if (typeof window === "undefined" || typeof document === "undefined") return 0;
	if (!window.__btrcWebDom || !window.__btrcWebDom.modes) return 0;
	var fullscreen = !!(document.fullscreenEnabled || document.webkitFullscreenEnabled);
	if (mode === 0) return fullscreen ? 1 : 0;
	if (mode === 1) {
		if (typeof Element === "undefined" || typeof Element.prototype.requestPointerLock !== "function") return 0;
		return typeof document.exitPointerLock === "function" ? 1 : 0;
	}
	if (typeof navigator === "undefined" || !navigator.keyboard) return 0;
	if (typeof navigator.keyboard.lock !== "function" || typeof navigator.keyboard.unlock !== "function") return 0;
	return fullscreen ? 1 : 0;
});

/* Return 1 for an event-based request, 2 for a promise, or 0 if the browser
 * refused the request. The answer is a full-screen or
 * pointer-lock change event, a granted keyboard lock, or a failure told
 * under the request's serial. A pointer lock is asked for without pointer
 * acceleration first, and again as an ordinary lock when the browser says it
 * cannot do that. A keyboard lock is not asked for while the document has no
 * focus, because the keys would not reach the page. */
EM_JS(int, btrcJsModeEnter, (int mode, int windowId, int serial), {
	var w = (typeof window !== "undefined") ? window.__btrcWebDom : null;
	var el = (w && w.modes) ? w.nodes[windowId] : null;
	if (!el) return 0;
	var m = w.modes;
	var p = null;
	try {
		if (mode === 0) {
			var ask = el.requestFullscreen || el.webkitRequestFullscreen;
			if (!ask) return 0;
			p = ask.call(el);
		} else if (mode === 1) {
			if (!el.requestPointerLock) return 0;
			p = el.requestPointerLock({ unadjustedMovement: true });
			if (p && p.then) {
				p = p.catch(function(err) {
					if (!err || err.name !== "NotSupportedError") throw err;
					return el.requestPointerLock();
				});
			}
		} else {
			if (typeof navigator === "undefined" || !navigator.keyboard || !navigator.keyboard.lock || !m.focused()) return 0;
			p = navigator.keyboard.lock();
		}
	} catch (err) {
		return 0;
	}
	var promised = !!(p && p.then);
	if (mode === 2 && !promised) return 0;
	if (promised) {
		p.then(function() {
			if (mode === 2) Module._btrcWebDomModeGrantedFromJs(mode, serial);
		}, function() {
			Module._btrcWebDomModeFailedFromJs(mode, serial);
		});
	}
	return promised ? 2 : 1;
});

/* Ask the browser to turn a mode off for a window that holds it. A full
 * screen or pointer lock that this window's root element no longer holds is
 * left alone and told as a failed exit, so the request does not wait for an
 * answer that never comes: the change event already on its way says what
 * happened. An exit that fails is told under the serial, when it has one. */
EM_JS(int, btrcJsModeLeave, (int mode, int windowId, int serial), {
	var w = (typeof window !== "undefined") ? window.__btrcWebDom : null;
	if (!w || !w.modes || typeof document === "undefined") return 0;
	var m = w.modes;
	var el = w.nodes[windowId];
	function failed() {
		if (serial) Module._btrcWebDomModeFailedFromJs(mode, serial);
	}
	try {
		if (mode === 0) {
			if (!el || m.fullscreenElement() !== el) { failed(); return 0; }
			var leave = document.exitFullscreen || document.webkitExitFullscreen;
			var p = leave.call(document);
			if (p && p.then) p.then(function() {}, failed);
		} else if (mode === 1) {
			if (!el || document.pointerLockElement !== el) { failed(); return 0; }
			document.exitPointerLock();
			return 1;
		} else if (typeof navigator !== "undefined" && navigator.keyboard && navigator.keyboard.unlock) {
			navigator.keyboard.unlock();
		}
	} catch (err) {
		failed();
	}
	return 0;
});

/* Draw the element's cursor from RGBA pixels. At scale 1 the image is the
 * cursor. At another scale the image goes into image-set() with its
 * resolution, so the browser draws it width / scale CSS pixels wide from all
 * of its pixels; a browser that takes neither spelling of image-set() gets
 * the image resampled to that size. The standard cursor follows as the
 * keyword CSS requires after an image. 1 when the browser took a value. */
EM_JS(int, btrcJsElementSetPixelCursor, (int elementId, const unsigned char* pixelsPtr, int width, int height, int drawnWidth, int drawnHeight, int hotX, int hotY, int drawnHotX, int drawnHotY, double scale, const char* fallbackPtr), {
	var w = (typeof window !== "undefined") ? window.__btrcWebDom : null;
	var el = w ? w.nodes[elementId] : null;
	if (!el || typeof document === "undefined") return 0;
	var fallback = UTF8ToString(fallbackPtr);
	var canvas = document.createElement("canvas");
	canvas.width = width;
	canvas.height = height;
	var ctx = canvas.getContext("2d");
	if (!ctx) return 0;
	var copy = new Uint8ClampedArray(HEAPU8.subarray(pixelsPtr, pixelsPtr + width * height * 4));
	ctx.putImageData(new ImageData(copy, width, height), 0, 0);
	var url = canvas.toDataURL("image/png");
	function take(value) {
		el.style.cursor = "";
		el.style.cursor = value;
		return !!el.style.cursor;
	}
	if (scale === 1) {
		return take("url(\"" + url + "\") " + hotX + " " + hotY + ", " + fallback) ? 1 : 0;
	}
	var tail = "(url(\"" + url + "\") " + scale + "x) " + drawnHotX + " " + drawnHotY + ", " + fallback;
	if (take("image-set" + tail) || take("-webkit-image-set" + tail)) return 1;
	var small = document.createElement("canvas");
	small.width = drawnWidth;
	small.height = drawnHeight;
	var smallCtx = small.getContext("2d");
	if (!smallCtx) return 0;
	smallCtx.drawImage(canvas, 0, 0, drawnWidth, drawnHeight);
	return take("url(\"" + small.toDataURL("image/png") + "\") " + drawnHotX + " " + drawnHotY + ", " + fallback) ? 1 : 0;
});

static bool webHasPage(void) { return true; }
static const char* webScratch(void) { return gWebDomJsScratch; }

#else

/* No DOM on a host. The same provider drives the in-memory tree. */
static bool webHasPage(void) { return false; }
static double btrcJsWebLinearMemoryMb(void) { return 0.0; }
static const char* webScratch(void) { return ""; }
static void btrcJsDomInit(void) {}
static double btrcJsViewportWidth(void) { return 0; }
static double btrcJsViewportHeight(void) { return 0; }
static double btrcJsDevicePixelRatio(void) { return 0; }
static int btrcJsInputModality(void) { return 0; }
static double btrcJsSafeAreaInset(int side) { (void)side; return 0; }
static void btrcJsSetDocumentTitle(const char* titlePtr) { (void)titlePtr; }
static int btrcJsModifierState(void) { return 0; }
static void btrcJsElementCreate(int elementId, int kind, const char* textPtr, const char* selectorPtr) { (void)elementId; (void)kind; (void)textPtr; (void)selectorPtr; }
static void btrcJsElementDestroy(int elementId) { (void)elementId; }
static void btrcJsElementMountRoot(int elementId, int visible) { (void)elementId; (void)visible; }
static void btrcJsWindowPresentSheet(int windowId, int parentWindowId) { (void)windowId; (void)parentWindowId; }
static void btrcJsWindowDismissSheet(int windowId) { (void)windowId; }
static void btrcJsWindowSetAppearance(int elementId, int appearance) { (void)elementId; (void)appearance; }
static void btrcJsWindowSetDisplayFrameActive(int windowId, int active) { (void)windowId; (void)active; }
static void btrcJsElementInsertChild(int parentId, int childId, int index) { (void)parentId; (void)childId; (void)index; }
static void btrcJsElementRemoveChild(int parentId, int childId) { (void)parentId; (void)childId; }
static int btrcJsButtonSize(int elementId, int* outW, int* outH) { (void)elementId; (void)outW; (void)outH; return 0; }
static void btrcJsElementFocus(int elementId) { (void)elementId; }
static void btrcJsElementSetGridLayout(int elementId, int cols, int rows, double colGap, double rowGap) { (void)elementId; (void)cols; (void)rows; (void)colGap; (void)rowGap; }
static int btrcJsWaitForEvents(double timeoutMs) { (void)timeoutMs; return 0; }
static void btrcJsWakeWaiter(void) {}
static void btrcJsScheduleWakeAt(double delayMs) { (void)delayMs; }
static void btrcJsClipboardWrite(const char* textPtr) { (void)textPtr; }
static void btrcJsAlert(const char* titlePtr, const char* msgPtr) { (void)titlePtr; (void)msgPtr; }
static void btrcJsWindowSetBatchActive(int windowId, int active) { (void)windowId; (void)active; }
static int btrcJsDialog(const char* titlePtr, const char* msgPtr, const char* labelsPtr, int count, const char* cancelPtr, const char* defPtr, const char* phPtr) {
	(void)titlePtr; (void)msgPtr; (void)labelsPtr; (void)count; (void)cancelPtr; (void)defPtr; (void)phPtr; return -1;
}
static void btrcJsMenuCreate(int menuId, int isBar) { (void)menuId; (void)isBar; }
static void btrcJsMenuAddItem(int menuId, int parentRow, int kind, int actionId, const char* titlePtr, int enabled, int checked, const char* shortcutPtr, int standardAction) { (void)menuId; (void)parentRow; (void)kind; (void)actionId; (void)titlePtr; (void)enabled; (void)checked; (void)shortcutPtr; (void)standardAction; }
static void btrcJsMenuInstallBar(int menuId) { (void)menuId; }
static void btrcJsMenuShowContext(int menuId, int anchorId, double x, double y) { (void)menuId; (void)anchorId; (void)x; (void)y; }
static void btrcJsMenuDismiss(int menuId) { (void)menuId; }
static void btrcJsMenuDestroy(int menuId) { (void)menuId; }
static int btrcJsPerformStandardEdit(int action) { (void)action; return 0; }
static int btrcJsChooseFileSync(int requestId, int mode, const char* defaultNamePtr, const char* filtersPtr) { (void)requestId; (void)mode; (void)defaultNamePtr; (void)filtersPtr; return 0; }
static int btrcJsChooseFileAsync(int requestId, int mode, const char* defaultNamePtr, const char* filtersPtr) { (void)requestId; (void)mode; (void)defaultNamePtr; (void)filtersPtr; return 0; }
static int btrcJsDownloadFile(const char* pathPtr) { (void)pathPtr; return 0; }
static int btrcJsMeasureText(const char* textPtr, const char* familyPtr, double pixelSize, int weight, double* metrics, double* widths) { (void)textPtr; (void)familyPtr; (void)pixelSize; (void)weight; (void)metrics; (void)widths; return 0; }
static int btrcJsRasterizeTextInto(const char* textPtr, const char* familyPtr, double pixelSize, int weight, int width, int height, int left, int baseline, unsigned char* dstPtr) { (void)textPtr; (void)familyPtr; (void)pixelSize; (void)weight; (void)width; (void)height; (void)left; (void)baseline; (void)dstPtr; return 0; }
static void btrcJsCaptureSetLayer(int elementId, int width, int height, const unsigned char* pixelsPtr) { (void)elementId; (void)width; (void)height; (void)pixelsPtr; }
static void btrcJsCaptureClearLayers(void) {}
static int btrcJsCaptureMeasure(int elementId, double* measurement) { (void)elementId; (void)measurement; return 0; }
static int btrcJsCaptureRenderInto(int elementId, int pxW, int pxH, double dpr, unsigned char* dstPtr) { (void)elementId; (void)pxW; (void)pxH; (void)dpr; (void)dstPtr; return 0; }
static int btrcJsCanvasConfigureWebGPU(int elementId, int pixelWidth, int pixelHeight, int hdr) { (void)elementId; (void)pixelWidth; (void)pixelHeight; (void)hdr; return 0; }
static int btrcJsCanvasUse2D(int elementId) { (void)elementId; return 0; }
static int btrcJsCanvasClearRGBA(int elementId, int r, int g, int b, int a) { (void)elementId; (void)r; (void)g; (void)b; (void)a; return 0; }
static int btrcJsCanvasPresentRGBA(int elementId, int width, int height, const unsigned char* pixelsPtr) { (void)elementId; (void)width; (void)height; (void)pixelsPtr; return 0; }
static int btrcJsCanvasSupportsHDR(void) { return 0; }
static int btrcJsModeSupported(int mode) { (void)mode; return 0; }
static int btrcJsModeEnter(int mode, int windowId, int serial) { (void)mode; (void)windowId; (void)serial; return 0; }
static int btrcJsModeLeave(int mode, int windowId, int serial) { (void)mode; (void)windowId; (void)serial; return 0; }
static int btrcJsElementSetPixelCursor(int elementId, const unsigned char* pixelsPtr, int width, int height, int drawnWidth, int drawnHeight, int hotX, int hotY, int drawnHotX, int drawnHotY, double scale, const char* fallbackPtr) { (void)elementId; (void)pixelsPtr; (void)width; (void)height; (void)drawnWidth; (void)drawnHeight; (void)hotX; (void)hotY; (void)drawnHotX; (void)drawnHotY; (void)scale; (void)fallbackPtr; return 0; }

#endif

static struct BtrcWebDomState* webState(void);
static struct WebTelemetry* webTelemetry(void);
static struct BtrcWebDriverState* webDriver(void);
static BtrcShimPostRing* webDestroyRing(void);
static void webInvokeDestroy(int index);

#include "WebDomPolicy.generated.h"
#include "WebElements.generated.h"

/* Check the private provider's IDs against the browser ABI. */
#define WEB_ELEMENT(name) _Static_assert((int)WEB_##name == (int)BTRC_WEB_DOM_ELEMENT_##name, "web element " #name)
WEB_ELEMENT(WINDOW);
WEB_ELEMENT(CONTAINER);
WEB_ELEMENT(BUTTON);
WEB_ELEMENT(LABEL);
WEB_ELEMENT(TEXT_INPUT);
WEB_ELEMENT(CANVAS);
WEB_ELEMENT(IMAGE);
WEB_ELEMENT(PROGRESS);
WEB_ELEMENT(METER);
WEB_ELEMENT(SLIDER);
WEB_ELEMENT(SELECT);
WEB_ELEMENT(IFRAME);
WEB_ELEMENT(SWITCH);
WEB_ELEMENT(SEGMENTED);
#undef WEB_ELEMENT
_Static_assert((int)WEB_LIGHT == (int)BTRC_WEB_DOM_APPEARANCE_LIGHT &&
               (int)WEB_DARK == (int)BTRC_WEB_DOM_APPEARANCE_DARK, "web appearance");
#define WEB_EVENT(name, kind) _Static_assert((int)WEB_##name == (int)BTRC_WEB_DOM_EVENT_##kind, "web event " #name)
WEB_EVENT(MOVE, POINTER_MOVE);
WEB_EVENT(DOWN, POINTER_DOWN);
WEB_EVENT(UP, POINTER_UP);
WEB_EVENT(WHEEL, WHEEL);
WEB_EVENT(KEY_DOWN, KEY_DOWN);
WEB_EVENT(KEY_UP, KEY_UP);
WEB_EVENT(CLICK, CLICK);
WEB_EVENT(MAGNIFY, MAGNIFY);
WEB_EVENT(TOUCH, TOUCH);
WEB_EVENT(COMMIT, COMMIT);
WEB_EVENT(CANCEL, CANCEL);
WEB_EVENT(SLIDER_INPUT, SLIDER_INPUT);
WEB_EVENT(SLIDER_COMMIT, SLIDER_COMMIT);
WEB_EVENT(SLIDER_RESET, SLIDER_RESET);
WEB_EVENT(LIVE_RESIZE_START, LIVE_RESIZE_START);
WEB_EVENT(LIVE_RESIZE_END, LIVE_RESIZE_END);
#undef WEB_EVENT

#define WEB_ID(name, abi) _Static_assert((int)WEB_##name == (int)BTRC_WEB_DOM_##abi, "web " #name)
WEB_ID(CURSOR_DEFAULT, CURSOR_DEFAULT);
WEB_ID(CURSOR_TEXT, CURSOR_TEXT);
WEB_ID(CURSOR_POINTER, CURSOR_POINTER);
WEB_ID(CURSOR_CROSSHAIR, CURSOR_CROSSHAIR);
WEB_ID(CURSOR_RESIZE_EW, CURSOR_RESIZE_EW);
WEB_ID(CURSOR_RESIZE_NS, CURSOR_RESIZE_NS);
WEB_ID(CURSOR_OPEN_HAND, CURSOR_OPEN_HAND);
WEB_ID(CURSOR_CLOSED_HAND, CURSOR_CLOSED_HAND);
WEB_ID(CURSOR_RESIZE_NWSE, CURSOR_RESIZE_NWSE);
WEB_ID(CURSOR_RESIZE_NESW, CURSOR_RESIZE_NESW);
WEB_ID(CURSOR_COPY, CURSOR_COPY);
WEB_ID(CURSOR_MOVE, CURSOR_MOVE);
WEB_ID(CURSOR_NOT_ALLOWED, CURSOR_NOT_ALLOWED);
WEB_ID(CURSOR_NONE, CURSOR_NONE);
WEB_ID(NONE, EVENT_NONE);
WEB_ID(QUIT, EVENT_QUIT);
WEB_ID(WAKE, EVENT_WAKE);
WEB_ID(RESIZE, EVENT_RESIZE);
WEB_ID(INPUT, EVENT_INPUT);
WEB_ID(MENU_CHOSEN, EVENT_MENU_CHOSEN);
WEB_ID(MENU_DISMISSED, EVENT_MENU_DISMISSED);
WEB_ID(FILE_PICKER_DONE, EVENT_FILE_PICKER_DONE);
WEB_ID(DIRECTORY_PICKER_DONE, EVENT_DIRECTORY_PICKER_DONE);
WEB_ID(DISPLAY_FRAME, EVENT_DISPLAY_FRAME);
WEB_ID(WINDOW_MODE_CHANGED, EVENT_WINDOW_MODE_CHANGED);
WEB_ID(POINTER_MOTION_RELATIVE, EVENT_POINTER_MOTION_RELATIVE);
WEB_ID(WINDOW_MODE_FULL_SCREEN, WINDOW_MODE_FULL_SCREEN);
WEB_ID(WINDOW_MODE_POINTER_LOCK, WINDOW_MODE_POINTER_LOCK);
WEB_ID(WINDOW_MODE_KEYBOARD_GRAB, WINDOW_MODE_KEYBOARD_GRAB);
WEB_ID(WINDOW_MODE_REQUESTED, WINDOW_MODE_REQUESTED);
WEB_ID(WINDOW_MODE_USER, WINDOW_MODE_USER);
WEB_ID(WINDOW_MODE_FOCUS_LOST, WINDOW_MODE_FOCUS_LOST);
WEB_ID(WINDOW_MODE_REFUSED, WINDOW_MODE_REFUSED);
WEB_ID(APPEARANCE_SYSTEM, APPEARANCE_SYSTEM);
WEB_ID(MENU_ITEM_ACTION, MENU_ITEM_ACTION);
WEB_ID(MENU_ITEM_SUBMENU, MENU_ITEM_SUBMENU);
WEB_ID(MENU_ITEM_STANDARD_EDIT, MENU_ITEM_STANDARD_EDIT);
WEB_ID(STANDARD_EDIT_CUT, STANDARD_EDIT_CUT);
WEB_ID(STANDARD_EDIT_COPY, STANDARD_EDIT_COPY);
WEB_ID(STANDARD_EDIT_PASTE, STANDARD_EDIT_PASTE);
WEB_ID(STANDARD_EDIT_SELECT_ALL, STANDARD_EDIT_SELECT_ALL);
WEB_ID(PICKER_PENDING, PICKER_PENDING);
WEB_ID(PICKER_SELECTED, PICKER_SELECTED);
WEB_ID(PICKER_CANCELLED, PICKER_CANCELLED);
WEB_ID(PICKER_FAILED, PICKER_FAILED);
WEB_ID(PICKER_UNAVAILABLE, PICKER_UNAVAILABLE);
#undef WEB_ID
_Static_assert(WEB_MODE_CHANGE_CAPACITY > 0 && (WEB_MODE_CHANGE_CAPACITY & (WEB_MODE_CHANGE_CAPACITY - 1)) == 0,
	"the mode change ring needs a power-of-two capacity");

static BtrcWebDomState gWebDomState;
static BtrcWebDomState* webState(void) { return &gWebDomState; }

#ifdef __EMSCRIPTEN__
_Static_assert(sizeof(WebContact) == 3 * sizeof(double), "browser touch record");
BTRC_WEB_KEEPALIVE WebContact* btrcWebDomTouchBufferFromJs(int active, int changed) {
	return webTouchBuffer(active, changed);
}

BTRC_WEB_KEEPALIVE void btrcWebDomTouchFromJs(int id, int phase, int active, int changed,
	double left, double top, double width, double height, int modifiers, double timestampMs) {
	webTouchEvent(id, phase, active, changed, left, top, width, height, modifiers, timestampMs);
}

BTRC_WEB_KEEPALIVE char* btrcWebDomKeyBufferFromJs(void) { return gWebDomState.browserKey; }

BTRC_WEB_KEEPALIVE int btrcWebDomKeyCodeFromJs(int character, int length, int fallback) {
	return webBrowserKey(character, length, fallback);
}

BTRC_WEB_KEEPALIVE void btrcWebDomWakeTimerFromJs(int modifiers) { webWakeTimerFired(modifiers); }

BTRC_WEB_KEEPALIVE void btrcWebDomLiveResizeFromJs(int active, double width, double height, int modifiers) {
	webLiveResize(active != 0, width, height, modifiers);
}

BTRC_WEB_KEEPALIVE int btrcWebDomWheelFromJs(int id, double x, double y, double dx, double dy, int modifiers, int precise, int zoom) {
	return webWheel(id, x, y, dx, dy, modifiers, precise != 0, zoom != 0);
}

BTRC_WEB_KEEPALIVE void btrcWebDomGestureFromJs(int id, int phase, double x, double y, double scale, int modifiers) {
	webGesture(id, phase, x, y, scale, modifiers);
}

BTRC_WEB_KEEPALIVE int btrcWebDomSliderFromJs(int id, int kind, double value, int start, int modifiers) {
	return webSliderEvent(id, kind, value, start != 0, modifiers);
}

BTRC_WEB_KEEPALIVE int btrcWebDomTextActionFromJs(int id, int key, int search, int composing, int modifiers) {
	return webTextAction(id, key, search != 0, composing != 0, modifiers, gWebDomJsScratch);
}

BTRC_WEB_KEEPALIVE void btrcWebDomNotifyResize(double width, double height, double dpr) { webNotifyResize(width, height, dpr); }
BTRC_WEB_KEEPALIVE int btrcWebDomHandleKeyDown(int keyCode, int modifiers) { return webHandleKeyDown(keyCode, modifiers); }
BTRC_WEB_KEEPALIVE int btrcWebDomMenuBarKeyFromJs(int key) { return webMenuBarKey(key); }
BTRC_WEB_KEEPALIVE int btrcWebDomMenuKeyFromJs(int key, int index, int count, int child, int submenu) {
	return webMenuKey(key, index, count, child != 0, submenu != 0);
}
BTRC_WEB_KEEPALIVE void btrcWebDomMenuActivatedFromJs(int menuId, int rowIndex) { webMenuActivatedFromJs(menuId, rowIndex); }
BTRC_WEB_KEEPALIVE void btrcWebDomMenuDismissedFromJs(int menuId) { webMenuDismissedFromJs(menuId); }
BTRC_WEB_KEEPALIVE void btrcWebDomDisplayFrameFromJs(int windowId, double timestampMs, double targetTimestampMs, int refreshRateMillihertz, double displayScale) { webDisplayFrameFromJs(windowId, timestampMs, targetTimestampMs, refreshRateMillihertz, displayScale); }

BTRC_WEB_KEEPALIVE void btrcWebDomPushEventFromJs(
	int kind,
	int targetId,
	double x,
	double y,
	double deltaX,
	double deltaY,
	int button,
	int keyCode,
	int modifiers,
	double value,
	int intData,
	int useScratchText
) {
	const char* text = useScratchText ? gWebDomJsScratch : "";
	(void)btrcWebDomPushEvent(kind, targetId, x, y, deltaX, deltaY, button, keyCode, modifiers, value, intData, text);
}

BTRC_WEB_KEEPALIVE void btrcWebDomPickerFinishFromJs(int requestId, int isDirectory, int notify, int state) {
	webPickerFinish(requestId, isDirectory != 0, notify != 0, state, gWebDomJsScratch, gWebDomJsScratchErr);
}

BTRC_WEB_KEEPALIVE void btrcWebDomModeErrorFromJs(int mode) { webModeError(mode); }

BTRC_WEB_KEEPALIVE int btrcWebDomPointerLockChangeFromJs(int windowId, int focusLost, int pending) {
	return webPointerLockChanged(windowId, focusLost != 0, pending != 0);
}

BTRC_WEB_KEEPALIVE void btrcWebDomModeHolderFromJs(int mode, int windowId, int focusLost) {
	webModeHolderChanged(mode, windowId, focusLost != 0);
}

BTRC_WEB_KEEPALIVE void btrcWebDomModeFailedFromJs(int mode, int serial) {
	webModeRequestFailed(mode, serial);
}

BTRC_WEB_KEEPALIVE void btrcWebDomModeGrantedFromJs(int mode, int serial) {
	webKeyboardLockGranted(mode, serial);
}

BTRC_WEB_KEEPALIVE void btrcWebDomDocumentBlurredFromJs(void) {
	webDocumentBlurred();
}

BTRC_WEB_KEEPALIVE void btrcWebDomPointerLockMovedFromJs(double deltaX, double deltaY, double timeMs) {
	webPointerLockMoved(deltaX, deltaY, timeMs);
}
#else
void btrcWebDomTestSetModeSupport(int modeMask) { webTestSetModeSupport(modeMask); }
void btrcWebDomTestAnswerModeRequest(int mode, bool granted) { webTestAnswerModeRequest(mode, granted); }
void btrcWebDomTestEndMode(int mode) { webTestEndMode(mode); }
void btrcWebDomTestBlurDocument(void) { webTestBlurDocument(); }
void btrcWebDomTestMoveLockedPointer(double deltaX, double deltaY) { webTestMoveLockedPointer(deltaX, deltaY); }
#endif

uint64_t btrcWebDomMonotonicNowNs(void) {
#ifdef __EMSCRIPTEN__
	double ms = emscripten_get_now();
	return ms > 0.0 ? (uint64_t)(ms * 1000000.0) : 0ULL;
#else
	struct timespec ts;
	if (timespec_get(&ts, TIME_UTC) != TIME_UTC) {
		return 0ULL;
	}
	return (uint64_t)ts.tv_sec * 1000000000ULL + (uint64_t)ts.tv_nsec;
#endif
}

int btrcWebDomConfirm(const char* title, const char* message) {
	return btrcWebDomConfirmButtons(title, message, "OK\x1f" "Cancel", 2);
}

static WebTelemetry* webTelemetry(void) {
	static WebTelemetry telemetry;
	return &telemetry;
}

bool btrcWebTelemetryWriteSnapshot(const char* path) {
	if (path == NULL || path[0] == '\0') {
		return false;
	}
	const char* json = btrcWebTelemetrySnapshotJson();
	if (json == NULL) {
		return false;
	}
	FILE* fp = fopen(path, "wb");
	if (fp == NULL) {
		return false;
	}
	size_t len = strlen(json);
	bool ok = (len == 0u || fwrite(json, 1u, len, fp) == len) && fwrite("\n", 1u, 1u, fp) == 1u;
	if (fclose(fp) != 0) {
		ok = false;
	}
	return ok;
}

/* ------------------------------------------------------------------ */
/* Web Driver Host (window.__btrcDriver.send(jsonRpc))                 */
/* ------------------------------------------------------------------ */

static BtrcWebDriverState gWebDriver;
static BtrcWebDriverCommandFn gWebDriverHandler;

static void webDispatch(void) { gWebDriverHandler(); }

bool btrcWebDriverStart(BtrcWebDriverCommandFn handler) {
	if (handler == NULL) { return false; }
	gWebDriverHandler = handler;
#ifdef __EMSCRIPTEN__
	btrcJsDriverInstall();
#endif
	return true;
}

void btrcWebDriverStop(void) {
#ifdef __EMSCRIPTEN__
	if (gWebDriverHandler != NULL) { btrcJsDriverUninstall(); }
#endif
	gWebDriverHandler = NULL;
	webDriverStop(&gWebDriver);
}

bool btrcWebDriverIsRunning(void) { return gWebDriverHandler != NULL; }

static BtrcWebDriverState* webDriver(void) { return &gWebDriver; }

BTRC_WEB_KEEPALIVE const char* btrcWebDriverHandleJs(const char* requestJson) {
	return btrcWebDriverSendJson(requestJson);
}

/* Native callback pointers stay in the adapter. Remove each slot from
 * the ring before calling out because a destructor can post more work. */
typedef struct BtrcWebUiDestroyItem {
	BtrcWebUiDestroyFn fn;
	void* obj;
} BtrcWebUiDestroyItem;

static BtrcWebUiDestroyItem gWebUiDestroyQueue[WEB_DESTROY_CAPACITY];

static BtrcShimPostRing* webDestroyRing(void) {
	static BtrcShimPostRing ring;
	return &ring;
}

static void webInvokeDestroy(int index) {
	BtrcWebUiDestroyItem item = gWebUiDestroyQueue[index];
	item.fn(item.obj);
}

void btrcWebUiDestroyDispatch(BtrcWebUiDestroyFn destroyFn, void* obj) {
	if (destroyFn == NULL) { return; }
	int slot = btrcShimPostSlot(webDestroyRing(), WEB_DESTROY_CAPACITY);
	if (slot < 0) {
		destroyFn(obj);
		return;
	}
	gWebUiDestroyQueue[slot] = (BtrcWebUiDestroyItem){destroyFn, obj};
	(void)btrcWebDomRequestWake();
}
