#include "WebDomFrame.h"
#include "WebDom.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef __EMSCRIPTEN__
#include <emscripten.h>

/* One listener for the page. It finds the view through
 * btrcWebDomFrameOfferFromJs and keeps the frames the views accepted. */
EM_JS(int, btrcJsFrameInstall, (void), {
	if (typeof window === "undefined" || !window.__btrcWebDom) return 0;
	var w = window.__btrcWebDom;
	if (w.frameHeld) return 1;
	w.frameHeld = Object.create(null);
	w.frameSize = function(frame) {
		if (typeof VideoFrame !== "undefined" && frame instanceof VideoFrame) return [frame.displayWidth, frame.displayHeight];
		if (typeof ImageBitmap !== "undefined" && frame instanceof ImageBitmap) return [frame.width, frame.height];
		return null;
	};
	w.frameDrop = function(elementId) {
		var held = w.frameHeld[elementId];
		if (!held) return;
		for (var i = 0; i < held.length; i++) held[i].close();
		delete w.frameHeld[elementId];
	};
	window.addEventListener("message", function(ev) {
		var data = ev.data;
		if (!data || typeof data !== "object" || typeof data.btrcFrame !== "string") return;
		var size = w.frameSize(data.frame);
		var own = ev.origin === window.location.origin;
		var elementId = 0;
		if (size && data.btrcFrame.length < 48 && typeof Module !== "undefined" && Module._btrcWebDomFrameOfferFromJs) {
			w.writeScratch(data.btrcFrame, false);
			elementId = Module._btrcWebDomFrameOfferFromJs(own ? 1 : 0, size[0], size[1]);
		}
		if (elementId > 0) {
			if (!w.frameHeld[elementId]) w.frameHeld[elementId] = [];
			w.frameHeld[elementId].push(data.frame);
		} else if (size) {
			data.frame.close();
		}
		if (own && ev.source && typeof ev.source.postMessage === "function") {
			try {
				ev.source.postMessage({ btrcFrameReply: data.btrcFrame, accepted: elementId > 0 }, ev.origin);
			} catch (e) {
				/* A source that takes no target origin (a port) gets the same answer without one. */
				try { ev.source.postMessage({ btrcFrameReply: data.btrcFrame, accepted: elementId > 0 }); } catch (e2) {}
			}
		}
	});
	return 1;
});

/* 32 lowercase hex digits of secure randomness into `out`, or 0. */
EM_JS(int, btrcJsFrameRandomHex, (char* out), {
	if (typeof crypto === "undefined" || !crypto.getRandomValues) return 0;
	var bytes = new Uint8Array(16);
	crypto.getRandomValues(bytes);
	var digits = "0123456789abcdef";
	for (var i = 0; i < 16; i++) {
		HEAPU8[out + i * 2] = digits.charCodeAt(bytes[i] >> 4);
		HEAPU8[out + i * 2 + 1] = digits.charCodeAt(bytes[i] & 15);
	}
	HEAPU8[out + 32] = 0;
	return 1;
});

EM_JS(void, btrcJsFrameDrop, (int elementId, int clearPicture), {
	if (typeof window === "undefined" || !window.__btrcWebDom || !window.__btrcWebDom.frameHeld) return;
	var w = window.__btrcWebDom;
	w.frameDrop(elementId);
	var el = w.nodes[elementId];
	if (clearPicture && el && el.tagName === "CANVAS") {
		el.width = 1;
		el.height = 1;
		var ctx = el.getContext("2d");
		if (ctx) ctx.clearRect(0, 0, 1, 1);
	}
});

EM_JS(int, btrcJsFramePresent, (int elementId), {
	if (typeof window === "undefined" || !window.__btrcWebDom || !window.__btrcWebDom.frameHeld) return 0;
	var w = window.__btrcWebDom;
	var held = w.frameHeld[elementId];
	if (!held || held.length === 0) return 0;
	var frame = held.shift();
	var size = w.frameSize(frame);
	var el = w.nodes[elementId];
	var drawn = 0;
	if (size && el && el.tagName === "CANVAS") {
		if (el.width !== size[0]) el.width = size[0];
		if (el.height !== size[1]) el.height = size[1];
		el.style.objectFit = "contain";
		var ctx = el.getContext("2d");
		if (ctx) {
			try {
				ctx.clearRect(0, 0, size[0], size[1]);
				ctx.drawImage(frame, 0, 0, size[0], size[1]);
				drawn = 1;
			} catch (e) {}
		}
	}
	frame.close();
	return drawn;
});

/* Ask again for the wake the full event queue turned away. */
EM_JS(void, btrcJsFrameWakeLater, (int elementId), {
	if (typeof window === "undefined" || typeof Module === "undefined") return;
	window.setTimeout(function() { Module._btrcWebDomFrameWakeFromJs(elementId); }, 4);
});

static bool webHasPage(void) { return true; }

#else

static bool webHasPage(void) { return false; }
static int btrcJsFrameInstall(void) { return 0; }
static int btrcJsFrameRandomHex(char* output) { (void)output; return 0; }
static void btrcJsFrameDrop(int elementId, int clearPicture) { (void)elementId; (void)clearPicture; }
static int btrcJsFramePresent(int elementId) { (void)elementId; return 0; }
static void btrcJsFrameWakeLater(int elementId) { (void)elementId; }

#endif

static int webCreateImage(void) { return btrcWebDomElementCreate(BTRC_WEB_DOM_ELEMENT_IMAGE, ""); }
static bool webFrameWake(int elementId) {
	return btrcWebDomPushEvent(BTRC_WEB_DOM_EVENT_FRAME_AVAILABLE, elementId, 0.0, 0.0, 0.0, 0.0, 0, 0, 0, 0.0, 0, "");
}
static struct FrameStore* frameStore(void);

#include "WebDomFramePolicy.generated.h"

_Static_assert((int)FRAME_VIEW_LIMIT == (int)BTRC_WEB_DOM_FRAME_VIEW_LIMIT &&
	(int)FRAME_HELD_LIMIT == (int)BTRC_WEB_DOM_FRAME_HELD_LIMIT, "frame queue capacity");
_Static_assert(FRAME_HELD_LIMIT > 0 && (FRAME_HELD_LIMIT & (FRAME_HELD_LIMIT - 1)) == 0, "frame ring size must be a power of two");
_Static_assert(ADDRESS_PREFIX_LENGTH == sizeof("btrc-frame-") - 1 && ADDRESS_PREFIX_LENGTH + 33 <= ADDRESS_CAPACITY,
	"room for the session address");

static FrameStore* frameStore(void) {
	static FrameStore store;
	return &store;
}

#ifdef __EMSCRIPTEN__

char* btrcWebDomJsScratchPtr(void);

EMSCRIPTEN_KEEPALIVE int btrcWebDomFrameOfferFromJs(int sameOrigin, int width, int height) {
	return offer(btrcWebDomJsScratchPtr(), sameOrigin != 0, width, height, 0u);
}

EMSCRIPTEN_KEEPALIVE void btrcWebDomFrameWakeFromJs(int elementId) { retryWake(elementId); }

#else

bool btrcWebDomFrameTestDeliver(const char* address, bool sameOrigin, int width, int height, unsigned int rgba) {
	return offer(address, sameOrigin, width, height, rgba) > 0;
}

int btrcWebDomFrameTestOpenFrames(void) { return openFrameCount(); }

#endif
