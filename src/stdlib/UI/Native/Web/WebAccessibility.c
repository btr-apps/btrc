/* The ARIA mirror and the hidden textarea of WebAccessibility.h. The page
 * keeps their state in window.__btrcAria. */
#include "WebAccessibility.h"

#include "../Shim/ShimAccessibility.h"
#include <stdlib.h>
#include <string.h>

#ifdef __EMSCRIPTEN__
#include <emscripten.h>

EM_JS(void, btrcJsAriaInstallState, (void), {
	if (typeof window === "undefined" || window.__btrcAria) return;
	var a = {
		mirrors: Object.create(null),
		inputs: Object.create(null),
		next: 1,
		actions: [],
		texts: [],
		keys: Object.create(null),
		commands: Object.create(null),
		actionKeys: [],
		wake: function() {
			if (window.__btrcWebDom && window.__btrcWebDom.pushEvent) window.__btrcWebDom.pushEvent(2, 0);
		},
		keyOf: function(lo, hi) { return (hi >>> 0) + ":" + (lo >>> 0); },
		/* UTF-8 bytes in the first `units` UTF-16 units of text. */
		bytes: function(text, units) { return lengthBytesUTF8(text.slice(0, units)); },
		takes: function(el, action) { return (el.btrcActions & (1 << action)) !== 0; },
		queue: function(m, el, action) {
			if (m.syncing || !a.takes(el, action)) return false;
			a.actions.push({mirror: m.id, lo: el.btrcLo, hi: el.btrcHi, action: action});
			a.wake();
			return true;
		},
		bind: function(m, el) {
			el.addEventListener("click", function(ev) {
				ev.stopPropagation();
				a.queue(m, el, 1);
			});
			el.addEventListener("keydown", function(ev) {
				var binding = a.keys[ev.key];
				if (binding && binding.action && a.queue(m, el, binding.action)) {
					ev.preventDefault();
					ev.stopPropagation();
				}
			});
			el.addEventListener("focus", function(ev) {
				ev.stopPropagation();
				a.queue(m, el, 4);
			});
		},
		place: function(m) {
			var canvas = m.element;
			m.root.style.left = canvas.offsetLeft + "px";
			m.root.style.top = canvas.offsetTop + "px";
			m.root.style.width = canvas.offsetWidth + "px";
			m.root.style.height = canvas.offsetHeight + "px";
		},
		ordered: function(m) { return m.root.querySelectorAll("[data-btrc-key]"); },
	};
	window.__btrcAria = a;
});

EM_JS(void, btrcJsBindKey, (const char *key, int action, const char *plain, const char *word, const char *shift, const char *both, const char *shortcut), {
	var a = window.__btrcAria;
	var name = UTF8ToString(key);
	var commands = [UTF8ToString(plain), UTF8ToString(word), UTF8ToString(shift), UTF8ToString(both)];
	a.keys[name] = {action: action, commands: commands, shortcut: UTF8ToString(shortcut)};
	if (commands[0]) a.commands[commands[0]] = name;
	if (action) a.actionKeys[action] = name;
});

/* Shared wasm32 layouts are checked below the generated declarations. */
EM_JS(void, btrcJsAriaInstallAttributes, (void), {
	var a = window.__btrcAria;
	if (a.attributes) return;
	var names = ["aria-disabled", "aria-checked", "aria-pressed", "aria-selected", "aria-expanded", "aria-level", "aria-modal"];
	var values = [null, "false", "true", "mixed", "2"];
	function attr(el, name, value) {
		if (value) {
			if (el.getAttribute(name) !== value) el.setAttribute(name, value);
		} else if (el.hasAttribute(name)) el.removeAttribute(name);
	}
	function string(pool, offset) { return offset ? UTF8ToString(pool + offset) : ""; }
	a.attributes = function(el, ptr, pool) {
		var w = ptr >>> 2, d = ptr >>> 3;
		el.btrcActions = HEAPU32[w + 23];
		attr(el, "tabindex", String(HEAP32[w + 24]));
		attr(el, "data-btrc-role", String(HEAP32[w + 17]));
		attr(el, "role", string(0, HEAPU32[w + 18]));
		attr(el, "aria-label", string(pool, HEAP32[w + 19]));
		attr(el, "aria-description", string(pool, HEAP32[w + 20]));
		var text = string(pool, HEAP32[w + 21]);
		if (text) {
			if (!el.btrcText) {
				el.btrcText = document.createTextNode(text);
				el.insertBefore(el.btrcText, el.firstChild);
			} else if (el.btrcText.data !== text) el.btrcText.data = text;
		} else if (el.btrcText) {
			el.btrcText.remove();
			el.btrcText = null;
		}
		for (var i = 0; i < names.length; i++) attr(el, names[i], values[HEAPU8[ptr + 100 + i]]);
		var numeric = HEAPU8[ptr + 107];
		attr(el, "aria-valuemin", numeric ? String(HEAPF64[d + 5]) : null);
		attr(el, "aria-valuemax", numeric ? String(HEAPF64[d + 6]) : null);
		attr(el, "aria-valuenow", numeric ? String(HEAPF64[d + 7]) : null);
		attr(el, "aria-valuetext", string(pool, HEAP32[w + 22]));
	};
});

static void btrcJsAriaInstall(void) {
	btrcJsAriaInstallState();
	btrcJsAriaInstallAttributes();
}

EM_JS(int, btrcJsAriaOpen, (int elementId), {
	var a = window.__btrcAria;
	var canvas = document.querySelector("[data-btrc-id='" + elementId + "']");
	if (!a || !canvas || !canvas.parentNode) return 0;
	var root = document.createElement("div");
	root.dataset.btrcAria = "mirror";
	root.style.position = "absolute";
	root.style.pointerEvents = "none";
	root.style.opacity = "0";
	root.style.overflow = "visible";
	var polite = document.createElement("div");
	polite.setAttribute("aria-live", "polite");
	var assertive = document.createElement("div");
	assertive.setAttribute("aria-live", "assertive");
	[polite, assertive].forEach(function(live) {
		live.style.position = "absolute";
		live.style.width = "1px";
		live.style.height = "1px";
		live.style.overflow = "hidden";
		root.appendChild(live);
	});
	canvas.parentNode.insertBefore(root, canvas.nextSibling);
	var id = a.next++;
	a.mirrors[id] = {id: id, element: canvas, root: root, polite: polite, assertive: assertive, order: [], pending: [], syncing: false};
	a.place(a.mirrors[id]);
	return id;
});

/* Keep elements in place when document order is unchanged. Live regions
 * precede all mirror children and stay in the tree across commits. */
EM_JS(void, btrcJsAriaCommit, (int mirror, const void *nodes, int count, const char *pool, int focus, const int *removed, int removedCount), {
	var a = window.__btrcAria;
	var m = a && a.mirrors[mirror];
	if (!m) return;
	a.place(m);
	m.syncing = true;
	try {
		var old = m.order, order = m.pending;
		for (var i = 0; i < count; i++) {
			var ptr = nodes + i * 120, w = ptr >>> 2, d = ptr >>> 3;
			var previous = HEAP32[w + 27], sibling = HEAP32[w + 28], changes = HEAP32[w + 29];
			var el = previous < 0 ? null : old[previous];
			if (!el) {
				el = document.createElement("div");
				el.btrcLo = HEAP32[w];
				el.btrcHi = HEAP32[w + 1];
				el.dataset.btrcKey = a.keyOf(el.btrcLo, el.btrcHi);
				el.style.cssText = "position:absolute;box-sizing:border-box;overflow:hidden;white-space:nowrap;color:transparent";
				a.bind(m, el);
			}
			order[i] = el;
			var parentIndex = HEAP32[w + 16];
			var parent = parentIndex < 0 ? m.root : order[parentIndex];
			var preceding = sibling < 0 ? (parentIndex < 0 ? m.assertive : null) : order[sibling];
			var next = preceding ? preceding.nextElementSibling : parent.firstElementChild;
			if (next !== el) parent.insertBefore(el, next);
			if (changes & 1) el.style.left = HEAPF64[d + 1] + "px";
			if (changes & 2) el.style.top = HEAPF64[d + 2] + "px";
			if (changes & 4) el.style.width = HEAPF64[d + 3] + "px";
			if (changes & 8) el.style.height = HEAPF64[d + 4] + "px";
			a.attributes(el, ptr, pool);
		}
		for (var j = 0; j < removedCount; j++) old[HEAP32[(removed >>> 2) + j]].remove();
		m.order = order;
		m.pending = old;
		old.length = 0;
		var active = document.activeElement, focused = m.order[focus];
		var mine = !active || active === document.body || active === m.element || m.root.contains(active);
		if (focused && mine && active !== focused) focused.focus({preventScroll: true});
	} finally {
		m.syncing = false;
	}
});

EM_JS(void, btrcJsAriaAnnounce, (int mirror, const char *text, int assertive), {
	var m = window.__btrcAria && window.__btrcAria.mirrors[mirror];
	if (!m) return;
	var live = assertive ? m.assertive : m.polite;
	live.textContent = UTF8ToString(text);
});

EM_JS(void, btrcJsAriaClose, (int mirror), {
	var a = window.__btrcAria;
	var m = a && a.mirrors[mirror];
	if (!m) return;
	if (m.root.parentNode) m.root.parentNode.removeChild(m.root);
	delete a.mirrors[mirror];
	a.actions = a.actions.filter(function(item) { return item.mirror !== mirror; });
});

EM_JS(int, btrcJsAriaCount, (int mirror), {
	var a = window.__btrcAria;
	var m = a && a.mirrors[mirror];
	return m ? a.ordered(m).length : 0;
});

EM_JS(int, btrcJsAriaRead, (int mirror, int index, void *result), {
	var a = window.__btrcAria;
	var m = a && a.mirrors[mirror];
	var el = m ? a.ordered(m)[index] : null;
	if (!el) return 0;
	var role = el.getAttribute("role") || "text";
	var own = "";
	for (var c = el.firstChild; c; c = c.nextSibling) { if (c.nodeType === 3) own += c.data; }
	var value = own;
	if (el.hasAttribute("aria-valuenow")) value = el.getAttribute("aria-valuenow");
	else if (el.hasAttribute("aria-checked")) value = {"true": "1", "false": "0", "mixed": "2"}[el.getAttribute("aria-checked")];
	var depth = 0;
	for (var p = el.parentNode; p && p !== m.root; p = p.parentNode) { if (p.dataset && p.dataset.btrcKey) depth++; }
	var box = el.getBoundingClientRect();
	var origin = m.root.getBoundingClientRect();
	var roleText = stringToNewUTF8(role);
	var labelText = stringToNewUTF8(el.getAttribute("aria-label") || own);
	var valueText = stringToNewUTF8(String(value));
	var w = result >>> 2, d = result >>> 3;
	HEAPF64[d] = box.left - origin.left;
	HEAPF64[d + 1] = box.top - origin.top;
	HEAPF64[d + 2] = box.width;
	HEAPF64[d + 3] = box.height;
	HEAP32[w + 8] = depth;
	HEAP32[w + 9] = el.getAttribute("aria-disabled") !== "true" ? 1 : 0;
	HEAP32[w + 10] = document.activeElement === el ? 1 : 0;
	HEAPU32[w + 11] = roleText;
	HEAPU32[w + 12] = labelText;
	HEAPU32[w + 13] = valueText;
	return 1;
});

EM_JS(int, btrcJsAriaPerform, (int mirror, int index, int action), {
	var a = window.__btrcAria;
	var m = a && a.mirrors[mirror];
	var el = m ? a.ordered(m)[index] : null;
	if (!el || !a.takes(el, action)) return 0;
	var before = a.actions.length;
	if (action === 1) el.click();
	else if (action === 4) el.focus({preventScroll: true});
	else {
		var key = a.actionKeys[action];
		el.dispatchEvent(new KeyboardEvent("keydown", {key: key, bubbles: true, cancelable: true}));
	}
	if (action === 4 && document.activeElement === el && a.actions.length === before) a.queue(m, el, 4);
	return a.actions.length > before ? 1 : 0;
});

EM_JS(int, btrcJsAriaHit, (int mirror, double x, double y, void *result), {
	var a = window.__btrcAria;
	var m = a && a.mirrors[mirror];
	if (!m) return 0;
	var origin = m.root.getBoundingClientRect(), elements = a.ordered(m);
	for (var i = elements.length - 1; i >= 0; i--) {
		var el = elements[i], box = el.getBoundingClientRect();
		var left = box.left - origin.left, top = box.top - origin.top;
		if (x >= left && y >= top && x < left + box.width && y < top + box.height) {
			HEAP32[(result >>> 2) + 1] = el.btrcLo;
			HEAP32[(result >>> 2) + 2] = el.btrcHi;
			return 1;
		}
	}
	return 0;
});

EM_JS(int, btrcJsAriaTake, (void *result), {
	var a = window.__btrcAria;
	if (!a || !a.actions.length) return 0;
	var item = a.actions.shift(), w = result >>> 2;
	HEAP32[w] = item.mirror;
	HEAP32[w + 1] = item.lo;
	HEAP32[w + 2] = item.hi;
	return item.action;
});

EM_JS(int, btrcJsTextOpen, (int elementId), {
	var a = window.__btrcAria;
	var canvas = document.querySelector("[data-btrc-id='" + elementId + "']");
	if (!a || !canvas || !canvas.parentNode) return 0;
	var area = document.createElement("textarea");
	area.dataset.btrcTextInput = "caret";
	area.setAttribute("autocomplete", "off");
	area.setAttribute("autocorrect", "off");
	area.setAttribute("autocapitalize", "off");
	area.setAttribute("spellcheck", "false");
	area.setAttribute("aria-label", "Text input");
	area.style.position = "absolute";
	area.style.opacity = "0";
	area.style.padding = "0";
	area.style.border = "0";
	area.style.margin = "0";
	area.style.resize = "none";
	area.style.overflow = "hidden";
	area.style.width = "1px";
	area.style.height = "1px";
	area.style.left = canvas.offsetLeft + "px";
	area.style.top = canvas.offsetTop + "px";
	canvas.parentNode.insertBefore(area, canvas.nextSibling);
	var id = a.next++;
	var t = {id: id, element: canvas, area: area, composing: false, selection: null};
	a.inputs[id] = t;
	var report = function(kind, text, start, length) {
		a.texts.push({input: id, kind: kind, text: text, start: start, length: length});
		a.wake();
	};
	area.addEventListener("compositionstart", function() { t.composing = true; });
	area.addEventListener("compositionupdate", function(ev) {
		var data = ev.data || "";
		var selection = t.selection || {start: a.bytes(data, data.length), length: 0};
		t.selection = null;
		report(2, data, selection.start, selection.length);
	});
	area.addEventListener("compositionend", function(ev) {
		t.composing = false;
		report(2, "", 0, 0);
		if (ev.data) report(1, ev.data, 0, 0);
		area.value = "";
	});
	area.addEventListener("input", function(ev) {
		if (ev.isComposing || t.composing || ev.inputType === "insertCompositionText") return;
		if (ev.inputType === "insertLineBreak" || ev.inputType === "insertParagraph") report(3, a.keys.Enter.commands[0], 0, 0);
		else if (ev.inputType === "deleteContentBackward") report(3, a.keys.Backspace.commands[0], 0, 0);
		else if (ev.inputType === "deleteContentForward") report(3, a.keys.Delete.commands[0], 0, 0);
		else if (ev.data) report(1, ev.data, 0, 0);
		area.value = "";
	});
	area.addEventListener("keydown", function(ev) {
		if (ev.isComposing || t.composing) return;
		var binding = a.keys[ev.key];
		if (!binding) return;
		var modifiers = (ev.altKey || ev.ctrlKey ? 1 : 0) | (ev.shiftKey ? 2 : 0);
		var name = (ev.metaKey || ev.ctrlKey) && binding.shortcut ? binding.shortcut : binding.commands[modifiers];
		if (!name) return;
		ev.preventDefault();
		report(3, name, 0, 0);
	});
	return id;
});

EM_JS(int, btrcJsTextActivate, (int input, int active), {
	var t = window.__btrcAria && window.__btrcAria.inputs[input];
	if (!t) return 0;
	if (active) {
		t.area.focus({preventScroll: true});
		return document.activeElement === t.area ? 1 : 0;
	}
	if (t.composing) {
		t.composing = false;
		window.__btrcAria.texts.push({input: input, kind: 2, text: "", start: 0, length: 0});
	}
	t.area.value = "";
	if (document.activeElement === t.area) t.area.blur();
	return 1;
});

EM_JS(int, btrcJsTextIsActive, (int input), {
	var t = window.__btrcAria && window.__btrcAria.inputs[input];
	return t && document.activeElement === t.area ? 1 : 0;
});

EM_JS(void, btrcJsTextSetCaret, (int input, double x, double y, double width, double height), {
	var t = window.__btrcAria && window.__btrcAria.inputs[input];
	if (!t) return;
	t.area.style.left = (t.element.offsetLeft + x) + "px";
	t.area.style.top = (t.element.offsetTop + y) + "px";
	t.area.style.width = width + "px";
	t.area.style.height = height + "px";
	t.area.style.fontSize = height + "px";
	t.area.style.lineHeight = height + "px";
});

EM_JS(void, btrcJsTextClose, (int input), {
	var a = window.__btrcAria;
	var t = a && a.inputs[input];
	if (!t) return;
	if (t.area.parentNode) t.area.parentNode.removeChild(t.area);
	delete a.inputs[input];
	a.texts = a.texts.filter(function(item) { return item.input !== input; });
});

EM_JS(int, btrcJsTextDeliver, (int input, int kind, const char *text, int start, int length, int keyCode), {
	var a = window.__btrcAria;
	var t = a && a.inputs[input];
	if (!t) return 0;
	var data = UTF8ToString(text);
	var area = t.area;
	var before = a.texts.length;
	if (kind === 1) {
		area.value = data;
		area.dispatchEvent(new InputEvent("input", {inputType: "insertText", data: data, bubbles: true}));
	} else if (kind === 2) {
		if (data) {
			if (!t.composing) area.dispatchEvent(new CompositionEvent("compositionstart", {data: "", bubbles: true}));
			t.selection = {start: start, length: length};
			area.value = data;
			area.dispatchEvent(new CompositionEvent("compositionupdate", {data: data, bubbles: true}));
		} else {
			if (!t.composing) return 0;
			area.dispatchEvent(new CompositionEvent("compositionend", {data: "", bubbles: true}));
		}
	} else if (kind === 3) {
		var key = a.commands[data];
		if (!key) return 0;
		area.dispatchEvent(new KeyboardEvent("keydown", {key: key, bubbles: true, cancelable: true}));
	} else {
		var down = new KeyboardEvent("keydown", {key: data, keyCode: keyCode, bubbles: true, cancelable: true});
		var typed = area.dispatchEvent(down);
		if (typed && data.length > 0 && data.charCodeAt(0) >= 32 && !t.composing) {
			area.value = data;
			area.dispatchEvent(new InputEvent("input", {inputType: "insertText", data: data, bubbles: true}));
		}
		area.dispatchEvent(new KeyboardEvent("keyup", {key: data, keyCode: keyCode, bubbles: true}));
	}
	return a.texts.length > before ? 1 : 0;
});

EM_JS(double, btrcJsTextCaret, (int input, int component), {
	var t = window.__btrcAria && window.__btrcAria.inputs[input];
	if (!t) return 0;
	var box = t.area.getBoundingClientRect();
	return [box.left + window.scrollX, box.top + window.scrollY, box.width, box.height][component];
});

EM_JS(int, btrcJsTextTake, (void *result), {
	var a = window.__btrcAria;
	if (!a || !a.texts.length) return 0;
	var item = a.texts.shift(), text = stringToNewUTF8(item.text), w = result >>> 2;
	HEAP32[w] = item.input;
	HEAP32[w + 1] = item.start;
	HEAP32[w + 2] = item.length;
	HEAPU32[w + 3] = text;
	return item.kind;
});

#else

/* Off the web nothing mirrors the tree: the host build links the same
 * bridge and every request finds no browser. */
static int btrcJsAriaOpen(int elementId) { (void)elementId; return 0; }
static void btrcJsBindKey(const char *key, int action, const char *plain, const char *word, const char *shift, const char *both, const char *shortcut) {
	(void)key; (void)action; (void)plain; (void)word; (void)shift; (void)both; (void)shortcut;
}
static void btrcJsAriaCommit(int mirror, const void *nodes, int count, const char *pool, int focus, const int *removed, int removedCount) {
	(void)mirror; (void)nodes; (void)count; (void)pool; (void)focus; (void)removed; (void)removedCount;
}
static void btrcJsAriaAnnounce(int mirror, const char *text, int assertive) { (void)mirror; (void)text; (void)assertive; }
static void btrcJsAriaClose(int mirror) { (void)mirror; }
static int btrcJsAriaCount(int mirror) { (void)mirror; return 0; }
static int btrcJsAriaRead(int mirror, int index, void *result) { (void)mirror; (void)index; (void)result; return 0; }
static int btrcJsAriaPerform(int mirror, int index, int action) { (void)mirror; (void)index; (void)action; return 0; }
static int btrcJsAriaHit(int mirror, double x, double y, void *result) { (void)mirror; (void)x; (void)y; (void)result; return 0; }
static int btrcJsAriaTake(void *result) { (void)result; return 0; }
static int btrcJsTextOpen(int elementId) { (void)elementId; return 0; }
static int btrcJsTextActivate(int input, int active) { (void)input; (void)active; return 0; }
static int btrcJsTextIsActive(int input) { (void)input; return 0; }
static void btrcJsTextSetCaret(int input, double x, double y, double width, double height) { (void)input; (void)x; (void)y; (void)width; (void)height; }
static void btrcJsTextClose(int input) { (void)input; }
static int btrcJsTextDeliver(int input, int kind, const char *text, int start, int length, int keyCode) { (void)input; (void)kind; (void)text; (void)start; (void)length; (void)keyCode; return 0; }
static double btrcJsTextCaret(int input, int component) { (void)input; (void)component; return 0.0; }
static int btrcJsTextTake(void *result) { (void)result; return 0; }
static void btrcJsAriaInstall(void) {}

#endif

static struct AriaPage* ariaPage(void);

#include "WebAccessibilityPolicy.generated.h"

#ifdef __EMSCRIPTEN__
_Static_assert(sizeof(AriaNode) == 120 && offsetof(AriaNode, x) == 8 && offsetof(AriaNode, parent) == 64 &&
	offsetof(AriaNode, roleName) == 72 && offsetof(AriaNode, disabled) == 100 && offsetof(AriaNode, numeric) == 107 &&
	offsetof(AriaNode, previous) == 108 && offsetof(AriaNode, sibling) == 112 && offsetof(AriaNode, changes) == 116,
	"ARIA node layout must match btrcJsAriaCommit and btrcJsAriaInstallAttributes");
_Static_assert(sizeof(AriaReading) == 56 && offsetof(AriaReading, depth) == 32 && offsetof(AriaReading, role) == 44,
	"ARIA reading layout must match btrcJsAriaRead");
_Static_assert(sizeof(AriaAction) == 12 && offsetof(AriaAction, lo) == 4, "ARIA action layout must match btrcJsAriaTake");
_Static_assert(sizeof(TextReport) == 16 && offsetof(TextReport, text) == 12, "Text report layout must match btrcJsTextTake");
#endif

static AriaPage* ariaPage(void) {
	static AriaPage page;
	return &page;
}
