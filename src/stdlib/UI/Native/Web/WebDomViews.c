/* WebDomViewsPolicy owns the composite view state and interactions. The
 * Emscripten page draws semantic HTML and reports native events back through
 * WebDomViews.h. Host builds use the same policy with no browser attached. */
#include "WebDomViews.h"
#include "WebDom.h"
#include "../SymbolDrawings.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef __EMSCRIPTEN__
#include <emscripten.h>
char* btrcWebDomJsScratchPtr(void);

/* The page calls these provider entry points directly. */
struct PopupPosition;
struct Tab;
EMSCRIPTEN_KEEPALIVE int btrcWebDomViewFocus(int element, int at, int key);
EMSCRIPTEN_KEEPALIVE int btrcWebDomSplitAdjust(int split, int pane, double width, double delta, int key);
EMSCRIPTEN_KEEPALIVE void btrcWebDomSplitDismiss(int split);
EMSCRIPTEN_KEEPALIVE const struct PopupPosition* btrcWebDomPopoverPosition(int popover, double x, double y, double width, double height, double viewportWidth, double viewportHeight, int edge, int rtl);
EMSCRIPTEN_KEEPALIVE struct Tab* btrcWebDomTabsMeasure(int tabs, int count);
EMSCRIPTEN_KEEPALIVE void btrcWebDomTabsDrop(int tabs, int tab, double x, int rtl);
EMSCRIPTEN_KEEPALIVE void btrcWebDomHostResized(int element, double width, double height);
EMSCRIPTEN_KEEPALIVE void btrcWebDomToolbarActivated(int toolbar, int element);
EMSCRIPTEN_KEEPALIVE void btrcWebDomToolbarMenuFromPage(int toolbar, int element, double x, double y);
EMSCRIPTEN_KEEPALIVE void btrcWebDomSplitResized(int split, double width);
EMSCRIPTEN_KEEPALIVE void btrcWebDomSplitDragged(int split, int pane, double width);
EMSCRIPTEN_KEEPALIVE void btrcWebDomSplitToggled(int split, int pane, bool collapsed);
EMSCRIPTEN_KEEPALIVE void btrcWebDomSplitChose(int split, int item);
struct TableFrame;
EMSCRIPTEN_KEEPALIVE int btrcWebDomTableRowHeight(int coarse);
EMSCRIPTEN_KEEPALIVE const struct TableFrame* btrcWebDomTableFrame(int table, double top, int height, int rowHeight, int dirty, int editing);
EMSCRIPTEN_KEEPALIVE double btrcWebDomTableRevealTop(int row, int rowHeight, int height, double scroll);
EMSCRIPTEN_KEEPALIVE int btrcWebDomTableKey(int table, int key, int modifiers);
EMSCRIPTEN_KEEPALIVE void btrcWebDomTableToggled(int table, int row, int column);
EMSCRIPTEN_KEEPALIVE void btrcWebDomTableExpandAsked(int table, int row);
EMSCRIPTEN_KEEPALIVE void btrcWebDomTableHeaderClicked(int table, int column);
EMSCRIPTEN_KEEPALIVE const char* btrcWebDomTableCellText(int table, int row, int column);
EMSCRIPTEN_KEEPALIVE const char* btrcWebDomTableCellSymbol(int table, int row, int column);
EMSCRIPTEN_KEEPALIVE const char* btrcWebDomTableCellSymbolDrawing(int table, int row, int column);
EMSCRIPTEN_KEEPALIVE bool btrcWebDomTableCellChecked(int table, int row, int column);
EMSCRIPTEN_KEEPALIVE bool btrcWebDomTableRowSelected(int table, int row);
EMSCRIPTEN_KEEPALIVE int btrcWebDomTableAnchor(int table);
EMSCRIPTEN_KEEPALIVE int btrcWebDomTableRowOutline(int table, int row);
EMSCRIPTEN_KEEPALIVE const char* btrcWebDomSymbolDrawing(const char* name);
EMSCRIPTEN_KEEPALIVE void btrcWebDomPopoverClosedFromPage(int popover);
EMSCRIPTEN_KEEPALIVE void btrcWebDomDialogAnswered(int dialog, int button);
EMSCRIPTEN_KEEPALIVE void btrcWebDomTabsChose(int tabs, int tab);
EMSCRIPTEN_KEEPALIVE void btrcWebDomTabsCloseAsked(int tabs, int tab);
EMSCRIPTEN_KEEPALIVE void btrcWebDomTabsMoved(int tabs, int tab, int index);
EMSCRIPTEN_KEEPALIVE void btrcWebDomTabsAddAsked(int tabs);
#endif

/* ---- The page ------------------------------------------------------- */

#ifdef __EMSCRIPTEN__

/* Each EM_JS body becomes one C string. Keep the style groups and table
 * helpers separately below C11's guaranteed 4095-character limit. */
EM_JS(void, btrcJsNavigationStyles, (void), {
	window.__btrcWebDom.views.style(
		".btrc-toolbar{position:absolute;left:0;right:0;top:0;display:flex;align-items:center;gap:2px;padding:4px 8px;min-height:48px;box-sizing:border-box;background:var(--btrc-surface,#fff);color:var(--btrc-fg,#1d1d1f);border-bottom:1px solid var(--btrc-border,#d2d2d7);font:13px system-ui,sans-serif;z-index:2;}" +
		".btrc-toolbar button{min-width:40px;min-height:40px;display:inline-flex;align-items:center;justify-content:center;gap:6px;padding:0 8px;border:0;border-radius:8px;background:transparent;color:inherit;font:inherit;}" +
		".btrc-toolbar button:hover{background:color-mix(in srgb,currentColor 10%,transparent);}" +
		".btrc-toolbar button[aria-pressed=true]{background:color-mix(in srgb,var(--btrc-accent,#0a84ff) 22%,transparent);}" +
		".btrc-toolbar button:disabled{opacity:0.38;}" +
		".btrc-toolbar input[type=search]{min-height:32px;min-width:120px;flex:0 1 220px;padding:0 10px;border-radius:8px;border:1px solid var(--btrc-border,#d2d2d7);background:var(--btrc-bg,#f5f5f7);color:inherit;font:inherit;}" +
		".btrc-toolbar [role=separator]{width:1px;align-self:stretch;margin:6px 4px;background:var(--btrc-border,#d2d2d7);}" +
		".btrc-toolbar svg,.btrc-tabs svg,.btrc-grid svg,.btrc-nav svg{width:20px;height:20px;flex:none;}" +
		"@media (pointer:coarse){.btrc-toolbar button,.btrc-tabs [role=tab],.btrc-tabs button,.btrc-nav button{min-width:48px;min-height:48px;}.btrc-grid tbody tr{height:48px!important;}}" +
		".btrc-split{position:absolute;left:0;right:0;bottom:0;overflow:hidden;}" +
		".btrc-pane{position:absolute;top:0;bottom:0;overflow:hidden;background:var(--btrc-bg,#f5f5f7);}" +
		".btrc-pane.btrc-side{background:var(--btrc-surface,#fff);}" +
		".btrc-split.btrc-overlay .btrc-side{box-shadow:0 8px 32px rgba(0,0,0,0.3);z-index:2;transition:transform 0.3s cubic-bezier(0.2,0,0,1);}" +
		".btrc-scrim{position:absolute;inset:0;background:rgba(0,0,0,0.32);z-index:1;}" +
		".btrc-divider{position:absolute;top:0;bottom:0;width:12px;margin-left:-6px;cursor:col-resize;z-index:1;touch-action:none;}" +
		".btrc-divider::after{content:\"\";position:absolute;left:5.5px;top:0;bottom:0;width:1px;background:var(--btrc-border,#d2d2d7);}" +
		".btrc-divider:focus-visible::after{width:3px;left:4.5px;background:var(--btrc-accent,#0a84ff);}" +
		".btrc-nav{position:absolute;inset:0;overflow:auto;padding:8px;font:14px system-ui,sans-serif;color:var(--btrc-fg,#1d1d1f);}" +
		".btrc-nav ul{list-style:none;margin:0;padding:0;}.btrc-nav summary{padding:8px 12px;font-weight:600;opacity:0.7;cursor:default;}" +
		".btrc-nav button{width:100%;min-height:40px;display:flex;align-items:center;gap:12px;padding:0 16px;border:0;border-radius:999px;background:transparent;color:inherit;font:inherit;text-align:start;}" +
		".btrc-nav button[aria-current=page]{background:color-mix(in srgb,var(--btrc-accent,#0a84ff) 22%,transparent);font-weight:600;}");
});

EM_JS(void, btrcJsDataStyles, (void), {
	window.__btrcWebDom.views.style(
		".btrc-grid{position:absolute;inset:0;overflow:auto;contain:strict;font:14px system-ui,sans-serif;color:var(--btrc-fg,#1d1d1f);background:var(--btrc-surface,#fff);outline:none;}" +
		".btrc-grid table{border-collapse:collapse;table-layout:fixed;display:block;}" +
		".btrc-grid thead{display:block;position:sticky;top:0;z-index:1;background:var(--btrc-surface,#fff);border-bottom:1px solid var(--btrc-border,#d2d2d7);}" +
		".btrc-grid tbody{display:block;position:relative;}" +
		".btrc-grid tr{display:flex;align-items:center;}" +
		".btrc-grid tbody tr{position:absolute;left:0;right:0;top:0;will-change:transform;contain:layout paint;}" +
		".btrc-grid th,.btrc-grid td{display:flex;align-items:center;gap:8px;padding:0 12px;box-sizing:border-box;flex:none;overflow:hidden;white-space:nowrap;text-overflow:ellipsis;}" +
		".btrc-grid th{height:36px;font-weight:600;text-align:start;}" +
		".btrc-grid th button{all:unset;display:flex;align-items:center;gap:4px;cursor:default;}" +
		".btrc-grid tbody tr[aria-selected=true]{background:color-mix(in srgb,var(--btrc-accent,#0a84ff) 20%,transparent);}" +
		".btrc-grid table:focus-visible tbody tr.btrc-anchor{outline:2px solid var(--btrc-accent,#0a84ff);outline-offset:-2px;}" +
		".btrc-grid .btrc-expander{all:unset;width:24px;height:24px;display:inline-flex;align-items:center;justify-content:center;transition:transform 0.15s;}" +
		".btrc-grid tr[aria-expanded=true] .btrc-expander{transform:rotate(90deg);}" +
		".btrc-tabs{display:flex;flex-direction:column;}" +
		".btrc-tablist{display:flex;align-items:stretch;min-height:44px;border-bottom:1px solid var(--btrc-border,#d2d2d7);background:var(--btrc-surface,#fff);overflow-x:auto;scrollbar-width:none;font:14px system-ui,sans-serif;}" +
		".btrc-tablist [role=tab]{position:relative;display:flex;align-items:center;gap:6px;min-height:44px;padding:0 4px 0 14px;border:0;background:transparent;color:inherit;font:inherit;opacity:0.72;}" +
		".btrc-tablist [role=tab][aria-selected=true]{opacity:1;}" +
		".btrc-tablist [role=tab][aria-selected=true]::after{content:\"\";position:absolute;left:8px;right:8px;bottom:0;height:3px;border-radius:3px 3px 0 0;background:var(--btrc-accent,#0a84ff);}" +
		".btrc-tablist .btrc-tab-close,.btrc-tablist .btrc-tab-add{all:unset;min-width:32px;min-height:32px;display:inline-flex;align-items:center;justify-content:center;border-radius:6px;}" +
		".btrc-tablist .btrc-tab-close:hover,.btrc-tablist .btrc-tab-add:hover{background:color-mix(in srgb,currentColor 10%,transparent);}" +
		".btrc-tabs .btrc-page{position:relative;flex:1;}" +
		".btrc-tabs .btrc-page[inert]{visibility:hidden;}");
});

EM_JS(void, btrcJsDialogStyles, (void), {
	window.__btrcWebDom.views.style(
		"[popover].btrc-popover{position:fixed;inset:auto;margin:0;padding:0;border:1px solid var(--btrc-border,#d2d2d7);border-radius:12px;background:var(--btrc-surface,#fff);color:var(--btrc-fg,#1d1d1f);box-shadow:0 12px 32px rgba(0,0,0,0.24);overflow:hidden;}" +
		"dialog.btrc-dialog{padding:0;border:0;border-radius:16px;min-width:320px;background:var(--btrc-surface,#fff);color:var(--btrc-fg,#1d1d1f);box-shadow:0 24px 48px rgba(0,0,0,0.3);font:14px system-ui,sans-serif;}" +
		"dialog.btrc-dialog::backdrop{background:rgba(0,0,0,0.4);}" +
		"dialog.btrc-dialog h2{margin:0;padding:20px 24px 8px;font-size:18px;}" +
		"dialog.btrc-dialog .btrc-dialog-content{position:relative;width:448px;max-width:calc(100vw - 48px);height:200px;}" +
		"dialog.btrc-dialog footer{display:flex;justify-content:flex-end;gap:8px;padding:12px 24px 20px;}" +
		"dialog.btrc-dialog footer button{min-height:40px;min-width:72px;padding:0 16px;border-radius:999px;border:1px solid var(--btrc-border,#d2d2d7);background:transparent;color:inherit;font:inherit;}" +
		"dialog.btrc-dialog footer button.btrc-default{background:var(--btrc-accent,#0a84ff);border-color:transparent;color:#fff;}");
});

EM_JS(int, btrcJsViewHelpers, (void), {
	if (typeof document === "undefined" || !window.__btrcWebDom || window.__btrcWebDom.views) return 0;
	var w = window.__btrcWebDom;
	var v = {
		style: function(css) {
			var st = document.createElement("style");
			st.textContent = css;
			(document.head || document.documentElement).appendChild(st);
		},
		tables: Object.create(null),
		observer: typeof ResizeObserver === "undefined" ? null : new ResizeObserver(function(entries) {
			for (var i = 0; i < entries.length; i++) {
				var el = entries[i].target;
				var id = Number(el.dataset.btrcId || 0);
				var box = entries[i].contentRect;
				if (el.dataset.btrcSplit) Module._btrcWebDomSplitResized(id, box.width);
				else if (id) Module._btrcWebDomHostResized(id, box.width, box.height);
			}
		}),
		svg: function(ptr) {
			if (!ptr) return null;
			var t = document.createElement("template");
			t.innerHTML = UTF8ToString(ptr);
			var s = t.content.firstElementChild;
			if (s) { s.setAttribute("aria-hidden", "true"); s.setAttribute("focusable", "false"); }
			return s;
		},
		text: function(ptr) { return ptr ? UTF8ToString(ptr) : ""; },
		scratch: function(text) { w.writeScratch(text, false); }
	};
	w.views = v;
	return 1;
});

static void btrcJsViewsInstall(void) {
	if (!btrcJsViewHelpers()) { return; }
	btrcJsNavigationStyles();
	btrcJsDataStyles();
	btrcJsDialogStyles();
}

EM_JS(double, btrcJsElementSize, (int element, int which), {
	var w = window.__btrcWebDom;
	var el = w && w.nodes[element];
	if (!el) return 0;
	var box = el.getBoundingClientRect();
	return which ? box.height : box.width;
});

/* Toolbar: a role="toolbar" across the top of the window, one tab stop, arrow keys between its items. */
EM_JS(void, btrcJsToolbarCreate, (int toolbar), {
	var w = window.__btrcWebDom;
	var el = w.nodes[toolbar];
	el.className = "btrc-toolbar";
	el.setAttribute("role", "toolbar");
	el.setAttribute("aria-label", document.title || "Toolbar");
	el.style.position = "absolute";
	el.btrcCommands = [];
	el.addEventListener("keydown", function(ev) {
		if (ev.target.tagName === "INPUT") return;
		var next = Module._btrcWebDomViewFocus(toolbar, el.btrcCommands.indexOf(document.activeElement), w.keyCodeFromEvent(ev));
		if (next < 0) return;
		if (el.btrcStop) el.btrcStop.tabIndex = -1;
		var target = el.btrcCommands[next];
		el.btrcStop = target;
		target.tabIndex = 0;
		target.focus();
		ev.preventDefault();
	});
});

EM_JS(void, btrcJsToolbarAdd, (int toolbar, int kind, int item, const char* label, const char* svg, const char* extra, int flag), {
	var w = window.__btrcWebDom;
	var v = w.views;
	var el = w.nodes[toolbar];
	var text = v.text(label);
	var node;
	if (kind === 4) {
		node = document.createElement("span");
		node.style.flex = flag ? "1" : "none";
		node.style.width = flag ? "" : "12px";
	} else if (kind === 5) {
		node = document.createElement("div");
		node.setAttribute("role", "separator");
		node.setAttribute("aria-orientation", "vertical");
	} else if (kind === 3) {
		node = document.createElement("input");
		node.type = "search";
		node.placeholder = v.text(extra);
		node.setAttribute("aria-label", text || "Search");
		node.addEventListener("input", function() { v.scratch(node.value); Module._btrcWebDomToolbarSearchedFromPage(toolbar, item); });
	} else {
		node = document.createElement("button");
		node.type = "button";
		var icon = v.svg(svg);
		if (icon) node.appendChild(icon);
		var span = document.createElement("span");
		span.className = "btrc-label";
		span.textContent = text;
		if (icon) { node.setAttribute("aria-label", text); span.hidden = true; }
		node.appendChild(span);
		var tip = v.text(extra);
		node.title = tip || text;
		if (kind === 1) node.setAttribute("aria-pressed", flag ? "true" : "false");
		if (kind === 2) {
			node.setAttribute("aria-haspopup", "menu");
			node.addEventListener("click", function() {
				var r = node.getBoundingClientRect();
				var root = el.parentElement ? el.parentElement.getBoundingClientRect() : { left: 0, top: 0 };
				Module._btrcWebDomToolbarMenuFromPage(toolbar, item, r.left - root.left, r.bottom - root.top);
			});
		} else {
			node.addEventListener("click", function() { Module._btrcWebDomToolbarActivated(toolbar, item); });
		}
	}
	node.dataset.btrcItem = String(item);
	var focusable = node.tagName === "BUTTON" || node.tagName === "INPUT";
	if (focusable) {
		el.btrcCommands.push(node);
		node.tabIndex = el.btrcStop ? -1 : 0;
		if (!el.btrcStop) el.btrcStop = node;
	}
	el.appendChild(node);
});

EM_JS(void, btrcJsToolbarSet, (int toolbar, int item, int what, int flag, const char* label), {
	var w = window.__btrcWebDom;
	var node = w.nodes[toolbar] && w.nodes[toolbar].querySelector("[data-btrc-item=\"" + item + "\"]");
	if (!node) return;
	if (what === 0) node.disabled = !flag;
	else if (what === 1) node.setAttribute("aria-pressed", flag ? "true" : "false");
	else if (what === 3) {
		var query = w.views.text(label);
		if (node.value !== query) node.value = query;
	} else if (what === 4) {
		if (!node.disabled) node.focus();
	} else {
		var text = w.views.text(label);
		if (node.type === "search") node.placeholder = text;
		var span = node.querySelector(".btrc-label");
		if (span && span.textContent !== text) span.textContent = text;
		if (node.hasAttribute("aria-label")) node.setAttribute("aria-label", text);
	}
});

/* Split: absolutely placed panes, dividers that are role="separator" sliders, and an overlay with a scrim when narrow. */
EM_JS(void, btrcJsSplitCreate, (int split, int panes, int h0, int h1, int h2, double top), {
	var w = window.__btrcWebDom;
	var el = w.nodes[split];
	el.className = "btrc-split";
	el.style.top = top + "px";
	el.dataset.btrcSplit = "1";
	el.btrcDividers = [];
	var ids = [h0, h1, h2];
	var labels = ["Sidebar", "Content", "Inspector"];
	for (var p = 0; p < panes; p++) {
		var host = w.nodes[ids[p]];
		host.className = "btrc-pane" + (p === 1 ? "" : " btrc-side");
		host.style.position = "absolute";
		host.setAttribute("role", p === 1 ? "region" : "complementary");
		host.setAttribute("aria-label", labels[p]);
		if (w.views.observer) w.views.observer.observe(host);
		if (p !== 1) {
			var divider = document.createElement("div");
			divider.className = "btrc-divider";
			divider.setAttribute("role", "separator");
			divider.setAttribute("aria-orientation", "vertical");
			divider.setAttribute("aria-label", "Resize " + labels[p]);
			divider.tabIndex = 0;
			divider.dataset.pane = String(p);
			(function(pane, d) {
				d.addEventListener("pointerdown", function(ev) {
					d.setPointerCapture(ev.pointerId);
					var startX = ev.clientX;
					var startW = w.nodes[ids[pane]].getBoundingClientRect().width;
					function move(e) {
						Module._btrcWebDomSplitAdjust(split, pane, startW, e.clientX - startX, 0);
					}
					function up() { d.removeEventListener("pointermove", move); d.removeEventListener("pointerup", up); }
					d.addEventListener("pointermove", move);
					d.addEventListener("pointerup", up);
				});
				d.addEventListener("keydown", function(ev) {
					var key = w.keyCodeFromEvent(ev);
					if (key && Module._btrcWebDomSplitAdjust(split, pane, w.nodes[ids[pane]].getBoundingClientRect().width, 0, key)) ev.preventDefault();
				});
			})(p, divider);
			el.btrcDividers[p] = divider;
			el.appendChild(divider);
		}
	}
	var scrim = document.createElement("div");
	scrim.className = "btrc-scrim";
	scrim.hidden = true;
	el.btrcScrim = scrim;
	scrim.addEventListener("click", function() { Module._btrcWebDomSplitDismiss(split); });
	el.appendChild(scrim);
	el.addEventListener("keydown", function(ev) {
		if (ev.key === "Escape") Module._btrcWebDomSplitDismiss(split);
	});
	if (w.views.observer) w.views.observer.observe(el);
});

EM_JS(void, btrcJsSplitApply, (int split, int overlay, const void* frames, int count, int scrim), {
	var w = window.__btrcWebDom;
	var el = w.nodes[split];
	if (!el) return;
	el.classList.toggle("btrc-overlay", !!overlay);
	for (var pane = 0, at = frames >>> 2; pane < count; pane++, at += 10) {
		var host = w.nodes[HEAP32[at + 6]];
		if (!host) continue;
		var hidden = !!HEAP32[at + 7], shift = HEAP32[at + 8];
		host.style.width = HEAPF64[at >> 1] + "px";
		host.style.left = HEAPF64[(at >> 1) + 1] + "px";
		host.style.transform = shift ? "translateX(" + shift + "%)" : "";
		host.style.visibility = hidden && !overlay ? "hidden" : "";
		host.inert = hidden;
		host.setAttribute("aria-hidden", hidden ? "true" : "false");
		var divider = el.btrcDividers[pane];
		if (divider) {
			divider.hidden = !!overlay || hidden;
			divider.style.left = HEAPF64[(at >> 1) + 2] + "px";
			divider.setAttribute("aria-valuenow", String(HEAP32[at + 9]));
		}
	}
	el.btrcScrim.hidden = !scrim;
});

/* The sidebar's navigation: a <nav> of <details> sections, each a list of buttons; the chosen one is aria-current="page". */
EM_JS(void, btrcJsSplitNav, (int split, int host, const char* json, int selected), {
	var w = window.__btrcWebDom;
	var pane = w.nodes[host];
	if (!pane) return;
	var items = JSON.parse(UTF8ToString(json));
	var nav = pane.querySelector(".btrc-nav");
	if (!nav) {
		nav = document.createElement("nav");
		nav.className = "btrc-nav";
		nav.setAttribute("aria-label", "Sidebar");
		pane.appendChild(nav);
	}
	nav.textContent = "";
	var parents = Object.create(null);
	items.forEach(function(it) { parents[it.parent] = true; });
	function entry(it) {
		var li = document.createElement("li");
		var b = document.createElement("button");
		b.type = "button";
		var icon = null;
		if (it.svg) {
			var t = document.createElement("template");
			t.innerHTML = it.svg;
			icon = t.content.firstElementChild;
			if (icon) icon.setAttribute("aria-hidden", "true");
		}
		if (icon) b.appendChild(icon);
		var s = document.createElement("span");
		s.textContent = it.label;
		b.appendChild(s);
		if (it.id === selected) b.setAttribute("aria-current", "page");
		b.addEventListener("click", function() { Module._btrcWebDomSplitChose(split, it.id); });
		li.appendChild(b);
		return li;
	}
	function list(parent) {
		var ul = document.createElement("ul");
		items.forEach(function(it) {
			if (it.parent !== parent) return;
			if (parents[it.id]) {
				var li = document.createElement("li");
				var d = document.createElement("details");
				d.open = true;
				var sm = document.createElement("summary");
				sm.textContent = it.label;
				d.appendChild(sm);
				d.appendChild(list(it.id));
				li.appendChild(d);
				ul.appendChild(li);
			} else ul.appendChild(entry(it));
		});
		return ul;
	}
	nav.appendChild(list(-1));
});

/* Table: a <table role="grid"> in a scroller; the <tbody> is as tall as every row, and a pool of <tr>s is placed by transform. */
EM_JS(void, btrcJsTableBuild, (int table, int outline), {
	var w = window.__btrcWebDom;
	var v = w.views;
	var el = w.nodes[table];
	el.classList.add("btrc-grid");
	el.tabIndex = -1;
	var t = document.createElement("table");
	t.tabIndex = 0;
	el.btrcLabelTarget = t;
	el.addEventListener("focus", function() { t.focus({preventScroll: true}); });
	t.setAttribute("role", outline ? "treegrid" : "grid");
	t.setAttribute("aria-multiselectable", "true");
	var head = document.createElement("thead");
	head.setAttribute("role", "rowgroup");
	var headRow = document.createElement("tr");
	headRow.setAttribute("role", "row");
	headRow.setAttribute("aria-rowindex", "1");
	head.appendChild(headRow);
	var body = document.createElement("tbody");
	body.setAttribute("role", "rowgroup");
	t.appendChild(head);
	t.appendChild(body);
	el.appendChild(t);
	var s = { id: table, outline: !!outline, el: el, table: t, headRow: headRow, body: body, rows: 0, columns: [], pool: [], rowHeight: 0, first: -1, scheduled: false, dirty: true, binds: 0, made: 0 };
	v.tables[table] = s;
	s.measure = function() {
		var coarse = window.matchMedia && window.matchMedia("(pointer: coarse)").matches;
		s.rowHeight = Module._btrcWebDomTableRowHeight(coarse ? 1 : 0);
	};
	s.measure();
});

EM_JS(void, btrcJsTableActions, (int table), {
	var v = window.__btrcWebDom.views;
	var s = v.tables[table];
	var el = s.el;
	s.slot = function() {
		var tr = document.createElement("tr");
		tr.setAttribute("role", "row");
		tr.style.height = s.rowHeight + "px";
		tr.btrc = { row: -1, fields: [], selected: null, level: 0, expanded: -2 };
		s.made++;
		tr.addEventListener("click", function(ev) {
			var td = ev.target.closest("td");
			var col = td ? Number(td.dataset.col) : 0;
			if (ev.target.closest(".btrc-expander")) { Module._btrcWebDomTableExpandAsked(table, tr.btrc.row); return; }
			if (ev.target.tagName === "INPUT" && ev.target.type === "checkbox") { Module._btrcWebDomTableToggled(table, tr.btrc.row, s.columns[col].id); return; }
			if (ev.target.tagName === "INPUT") return;
			var mods = (ev.shiftKey ? 1 : 0) | (ev.ctrlKey ? 2 : 0) | (ev.altKey ? 4 : 0) | (ev.metaKey ? 8 : 0);
			Module._btrcWebDomTableClicked(table, tr.btrc.row, s.columns[col] ? s.columns[col].id : 0, mods, ev.detail);
		});
		tr.addEventListener("dblclick", function(ev) {
			var td = ev.target.closest("td");
			var col = td ? Number(td.dataset.col) : 0;
			if (!td || ev.target.tagName === "INPUT" || !s.columns[col] || !(s.columns[col].flags & 4)) return;
			if (s.editor) s.editor.finish(true);
			var row = tr.btrc.row;
			var column = s.columns[col].id;
			var input = document.createElement("input");
			input.type = "text";
			input.value = td.querySelector(".btrc-cell-text").textContent;
			input.setAttribute("aria-label", s.columns[col].title || "Edit");
			input.style.cssText = "position:absolute;inset:2px;font:inherit;";
			td.style.position = "relative";
			td.appendChild(input);
			/* The row element can be recycled while the editor still has focus. */
			var editor = { row: row, finish: finish };
			function finish(keep) {
				if (s.editor !== editor) return;
				s.editor = null;
				if (keep && v.tables[table] === s && row < s.rows) { v.scratch(input.value); Module._btrcWebDomTableEditedFromPage(table, row, column); }
				input.remove();
			}
			s.editor = editor;
			input.addEventListener("keydown", function(e) {
				if (e.key === "Enter" || e.key === "Escape") {
					e.preventDefault();
					finish(e.key === "Enter");
					s.table.focus({preventScroll: true});
				}
				e.stopPropagation();
			});
			input.addEventListener("blur", function() { finish(true); });
			input.focus();
			input.select();
		});
		s.body.appendChild(tr);
		return tr;
	};
});

EM_JS(void, btrcJsTableCells, (int table, const char* chevron), {
	var v = window.__btrcWebDom.views;
	var s = v.tables[table];
	s.cells = function(tr) {
		tr.textContent = "";
		tr.btrc = { row: -1, fields: [], selected: null, level: 0, expanded: -2 };
		s.columns.forEach(function(c, i) {
			var td = document.createElement("td");
			td.setAttribute("role", "gridcell");
			td.dataset.col = String(i);
			td.style.width = c.width + "px";
			var ex = null, box = null;
			if (i === 0 && s.outline) {
				ex = document.createElement("button");
				ex.className = "btrc-expander";
				ex.type = "button";
				ex.tabIndex = -1;
				ex.setAttribute("aria-hidden", "true");
				var glyph = v.svg(chevron);
				if (glyph) ex.appendChild(glyph);
				td.appendChild(ex);
			}
			if (c.flags & 8) {
				box = document.createElement("input");
				box.type = "checkbox";
				box.tabIndex = -1;
				td.appendChild(box);
			}
			var icon = document.createElement("span");
			icon.className = "btrc-cell-icon";
			td.appendChild(icon);
			var label = document.createElement("span");
			label.className = "btrc-cell-text";
			td.appendChild(label);
			tr.appendChild(td);
			tr.btrc.fields.push({ label: label, icon: icon, check: box, expander: ex, text: null, symbol: -1, checked: -1 });
		});
	};
	s.bind = function(record, cells) {
		var row = HEAP32[record + 2];
		var tr = s.pool[HEAP32[record + 3]];
		var b = tr.btrc;
		if (b.row !== row) {
			b.row = row;
			tr.id = "btrc-table-" + table + "-row-" + row;
			tr.style.transform = "translateY(" + HEAPF64[record >> 1] + "px)";
			tr.setAttribute("aria-rowindex", String(HEAPU32[record + 9]));
		}
		s.binds++;
		for (var i = 0; i < b.fields.length; i++, cells += 3) {
			var field = b.fields[i];
			var text = v.text(HEAPU32[cells]);
			if (field.text !== text) {
				field.text = text;
				field.label.textContent = text;
				if (field.check) field.check.setAttribute("aria-label", text || s.columns[i].title || "Check");
			}
			var symbol = HEAPU32[cells + 1];
			if (field.symbol !== symbol) {
				field.symbol = symbol;
				field.icon.textContent = "";
				var icon = v.svg(symbol);
				if (icon) field.icon.appendChild(icon);
			}
			var checked = HEAP32[cells + 2];
			if (field.check && field.checked !== checked) {
				field.checked = checked;
				field.check.checked = !!checked;
			}
		}
		var selected = HEAP32[record + 4];
		if (b.selected !== selected) { b.selected = selected; tr.setAttribute("aria-selected", selected ? "true" : "false"); }
		if (s.outline) {
			var level = HEAP32[record + 5], expanded = HEAP32[record + 6];
			if (b.level !== level) {
				b.level = level;
				tr.setAttribute("aria-level", String(level));
				if (tr.firstChild) tr.firstChild.style.paddingInlineStart = HEAP32[record + 7] + "px";
			}
			if (b.expanded !== expanded) {
				b.expanded = expanded;
				if (expanded < 0) tr.removeAttribute("aria-expanded");
				else tr.setAttribute("aria-expanded", expanded ? "true" : "false");
				if (b.fields.length) b.fields[0].expander.style.visibility = expanded < 0 ? "hidden" : "";
			}
		}
		tr.classList.toggle("btrc-anchor", !!HEAP32[record + 8]);
	};
});

EM_JS(void, btrcJsTableFrames, (int table), {
	var w = window.__btrcWebDom;
	var v = w.views;
	var s = v.tables[table];
	var el = s.el;
	/* Once a frame: the pool sized to the view, every <tr> on the row its slot holds now. */
	s.frame = function() {
		s.scheduled = false;
		if (v.tables[table] !== s) return;
		var height = el.clientHeight - (s.headRow.parentNode.offsetHeight || 0);
		var frame = Module._btrcWebDomTableFrame(table, el.scrollTop, height, s.rowHeight, s.dirty ? 1 : 0, s.editor ? s.editor.row : -1) >>> 2;
		if (!frame) return;
		var size = HEAP32[frame], activeSlot = HEAP32[frame + 1];
		if (HEAP32[frame + 2] && s.editor) s.editor.finish(true);
		while (s.pool.length < size) { var tr = s.slot(); s.cells(tr); s.pool.push(tr); }
		while (s.pool.length > size) s.pool.pop().remove();
		s.anchor = HEAP32[frame + 3];
		s.first = HEAP32[frame + 4];
		s.visible = HEAP32[frame + 5];
		var count = HEAP32[frame + 6];
		var records = HEAPU32[frame + 7] >>> 2;
		var cells = HEAPU32[frame + 9] >>> 2;
		for (var i = 0; i < count; i++) s.bind(records + i * 10, cells + i * s.columns.length * 3);
		var active = activeSlot < 0 ? "" : s.pool[activeSlot].id;
		if (active !== s.active) {
			s.active = active;
			if (active) s.table.setAttribute("aria-activedescendant", active);
			else s.table.removeAttribute("aria-activedescendant");
		}
		s.dirty = false;
	};
	s.schedule = function(dirty) {
		if (dirty) s.dirty = true;
		if (!s.scheduled && v.tables[table] === s) { s.scheduled = true; s.request = requestAnimationFrame(s.frame); }
	};
	el.addEventListener("scroll", function() { s.schedule(false); }, { passive: true });
	el.addEventListener("keydown", function(ev) {
		/* Enter and Space activate the focused control, not the selected row. */
		if ((ev.key === "Enter" || ev.key === " ") && ev.target.closest("button,input")) return;
		var k = w.keyCodeFromEvent(ev);
		var mods = (ev.shiftKey ? 1 : 0) | (ev.ctrlKey ? 2 : 0) | (ev.altKey ? 4 : 0) | (ev.metaKey ? 8 : 0);
		var reveal = Module._btrcWebDomTableKey(table, k, mods);
		if (reveal === -2) return;
		ev.preventDefault();
		if (reveal >= 0) s.reveal(reveal);
	});
	s.reveal = function(row) {
		var height = el.clientHeight - (s.headRow.parentNode.offsetHeight || 0);
		var target = Module._btrcWebDomTableRevealTop(row, s.rowHeight, height, el.scrollTop);
		if (target !== el.scrollTop) el.scrollTop = target;
		s.schedule(true);
	};
	if (v.observer) {
		s.observer = new ResizeObserver(function() {
			/* Resize runs after animation callbacks. Reconcile before this paint,
			 * consuming any pending scroll or data changes in the same pass. */
			if (s.scheduled) cancelAnimationFrame(s.request);
			s.frame();
		});
		s.observer.observe(el);
	}
});

static void btrcJsTableCreate(int table, int outline, const char* chevron) {
	btrcJsTableBuild(table, outline);
	btrcJsTableActions(table);
	btrcJsTableCells(table, chevron);
	btrcJsTableFrames(table);
}

EM_JS(void, btrcJsTableColumns, (int table, const char* json), {
	var w = window.__btrcWebDom;
	var s = w.views.tables[table];
	if (!s) return;
	if (s.editor) s.editor.finish(true);
	s.columns = JSON.parse(UTF8ToString(json));
	s.headRow.textContent = "";
	var total = 0;
	s.columns.forEach(function(c) {
		var th = document.createElement("th");
		th.setAttribute("role", "columnheader");
		th.scope = "col";
		th.style.width = c.width + "px";
		total += c.width;
		if (c.flags & 2) {
			var b = document.createElement("button");
			b.type = "button";
			b.textContent = c.title;
			b.addEventListener("click", function() { Module._btrcWebDomTableHeaderClicked(table, c.id); });
			th.appendChild(b);
			th.setAttribute("aria-sort", c.sort || "none");
		} else th.textContent = c.title;
		s.headRow.appendChild(th);
	});
	s.table.setAttribute("aria-colcount", String(s.columns.length));
	s.table.style.width = total + "px";
	s.body.style.width = total + "px";
	s.pool.forEach(function(tr) { s.cells(tr); });
	s.schedule(true);
});

/* A sort indicator changes no cells. Keep the focused header and row pool. */
EM_JS(void, btrcJsTableSort, (int table, int column, int ascending), {
	var s = window.__btrcWebDom.views.tables[table];
	if (!s) return;
	s.columns.forEach(function(c, index) {
		if (!(c.flags & 2)) return;
		var order = c.id !== column ? "none" : ascending ? "ascending" : "descending";
		if (c.sort === order) return;
		c.sort = order;
		s.headRow.children[index].setAttribute("aria-sort", order);
	});
});

EM_JS(void, btrcJsTableRows, (int table, int rows), {
	var s = window.__btrcWebDom.views.tables[table];
	if (!s) return;
	s.rows = rows;
	if (s.editor && s.editor.row >= rows) s.editor.finish(false);
	s.table.setAttribute("aria-rowcount", String(rows + 1));
	s.body.style.height = rows * s.rowHeight + "px";
	s.schedule(true);
});

EM_JS(void, btrcJsTableInvalidate, (int table), {
	var s = window.__btrcWebDom.views && window.__btrcWebDom.views.tables[table];
	if (s) s.schedule(true);
});

EM_JS(void, btrcJsTableReveal, (int table, int row), {
	var s = window.__btrcWebDom.views && window.__btrcWebDom.views.tables[table];
	if (s) s.reveal(row);
});

/* Popover: a [popover] element in the top layer, light-dismissed, placed beside its anchor and flipped when it does not fit. */
EM_JS(void, btrcJsPopoverCreate, (int popover), {
	var w = window.__btrcWebDom;
	var el = w.nodes[popover];
	el.setAttribute("popover", "auto");
	el.className = "btrc-popover";
	el.setAttribute("role", "dialog");
	el.style.position = "fixed";
	el.addEventListener("toggle", function(ev) {
		/* A queued close can arrive after a new popover has reused this id. */
		if (ev.newState === "closed" && w.nodes[popover] === el && !el.matches(":popover-open")) {
			Module._btrcWebDomPopoverClosedFromPage(popover);
		}
	});
	if (w.views.observer) w.views.observer.observe(el);
});

EM_JS(int, btrcJsPopoverShow, (int popover, int anchor, int win, double x, double y, double width, double height, double popW, double popH, int edge), {
	var w = window.__btrcWebDom;
	var el = w.nodes[popover];
	var target = w.nodes[anchor || win];
	if (!target || !target.isConnected) return 0;
	var rect = target.getBoundingClientRect();
	var rtl = getComputedStyle(document.documentElement).direction === "rtl";
	var point = Module._btrcWebDomPopoverPosition(popover, rect.left + (anchor ? 0 : x), rect.top + (anchor ? 0 : y),
		anchor ? rect.width : width, anchor ? rect.height : height, window.innerWidth, window.innerHeight, edge, rtl ? 1 : 0) >>> 3;
	if (!point) return 0;
	el.style.left = HEAPF64[point] + "px";
	el.style.top = HEAPF64[point + 1] + "px";
	el.style.width = popW + "px";
	el.style.height = popH + "px";
	if (!el.isConnected) document.body.appendChild(el);
	if (!el.matches(":popover-open")) el.showPopover();
	return 1;
});

EM_JS(void, btrcJsPopoverHide, (int popover), {
	var el = window.__btrcWebDom.nodes[popover];
	if (el && el.matches(":popover-open")) el.hidePopover();
});

/* Dialog: a <dialog> shown modal, with its title, a content host and a footer of buttons. */
EM_JS(void, btrcJsDialogCreate, (int dialog, int content, const char* title), {
	var w = window.__btrcWebDom;
	var old = w.nodes[dialog];
	var d = document.createElement("dialog");
	d.className = "btrc-dialog";
	d.dataset.btrcId = String(dialog);
	var h = document.createElement("h2");
	h.id = "btrc-dialog-title-" + dialog;
	h.textContent = UTF8ToString(title);
	d.setAttribute("aria-labelledby", h.id);
	d.appendChild(h);
	var body = w.nodes[content];
	body.className = "btrc-dialog-content";
	body.style.position = "relative";
	d.appendChild(body);
	var footer = document.createElement("footer");
	d.appendChild(footer);
	if (old && old.parentNode) old.parentNode.replaceChild(d, old);
	w.nodes[dialog] = d;
	d.addEventListener("cancel", function(ev) { ev.preventDefault(); Module._btrcWebDomDialogAnswered(dialog, 0); });
	if (w.views.observer) w.views.observer.observe(body);
});

EM_JS(void, btrcJsDialogButtons, (int dialog, const char* primary, const char* secondary, const char* close, int preferred), {
	var w = window.__btrcWebDom;
	var d = w.nodes[dialog];
	var footer = d.querySelector("footer");
	footer.textContent = "";
	[[2, secondary], [0, close], [1, primary]].forEach(function(pair) {
		if (!pair[1]) return;
		var b = document.createElement("button");
		b.type = "button";
		b.textContent = UTF8ToString(pair[1]);
		b.dataset.button = String(pair[0]);
		if (pair[0] === preferred) { b.classList.add("btrc-default"); b.autofocus = true; }
		b.addEventListener("click", function() { Module._btrcWebDomDialogAnswered(dialog, pair[0]); });
		footer.appendChild(b);
	});
});

EM_JS(int, btrcJsDialogShow, (int dialog, int win), {
	var w = window.__btrcWebDom;
	var d = w.nodes[dialog];
	var root = w.nodes[win];
	if (!d || !root || !root.isConnected) return 0;
	if (d.parentNode !== root) root.appendChild(d);
	if (!d.open) d.showModal();
	var preferred = d.querySelector(".btrc-default");
	if (preferred) preferred.focus();
	return 1;
});

EM_JS(void, btrcJsDialogHide, (int dialog), {
	var d = window.__btrcWebDom.nodes[dialog];
	if (d && d.open) d.close();
});

/* Tabs: a role="tablist" of role="tab" buttons over role="tabpanel" hosts; arrow keys move between tabs. */
EM_JS(void, btrcJsTabsCreate, (int tabs, int style, const char* addSvg), {
	var w = window.__btrcWebDom;
	var el = w.nodes[tabs];
	el.classList.add("btrc-tabs");
	el.style.display = "flex";
	var list = document.createElement("div");
	list.className = "btrc-tablist";
	list.setAttribute("role", "tablist");
	el.btrcLabelTarget = list;
	var add = document.createElement("button");
	add.type = "button";
	add.className = "btrc-tab-add";
	add.setAttribute("aria-label", "New tab");
	add.hidden = true;
	var plus = w.views.svg(addSvg);
	if (plus) add.appendChild(plus);
	add.addEventListener("click", function() { Module._btrcWebDomTabsAddAsked(tabs); });
	list.appendChild(add);
	var pages = document.createElement("div");
	pages.className = "btrc-page";
	el.appendChild(list);
	el.appendChild(pages);
	list.addEventListener("keydown", function(ev) {
		var active = document.activeElement;
		if (!active || active.getAttribute("role") !== "tab") return;
		var at = Array.prototype.indexOf.call(list.children, active);
		var next = Module._btrcWebDomViewFocus(tabs, at, w.keyCodeFromEvent(ev));
		if (next === -1) return;
		ev.preventDefault();
		if (next < 0) return;
		list.children[next].focus();
		Module._btrcWebDomTabsChose(tabs, Number(list.children[next].dataset.tab));
	});
	if (style === 0) {
		var dragged = null;
		list.addEventListener("dragstart", function(ev) {
			dragged = ev.target.closest("[role=tab]");
			if (!dragged) return;
			ev.dataTransfer.effectAllowed = "move";
			ev.dataTransfer.setData("text/x-btrc-tab", dragged.dataset.tab);
		});
		list.addEventListener("dragend", function() { dragged = null; });
		list.addEventListener("dragover", function(ev) { if (dragged) ev.preventDefault(); });
		list.addEventListener("drop", function(ev) {
			if (!dragged || dragged.parentNode !== list) return;
			ev.preventDefault();
			var count = list.children.length - 1;
			var slots = Module._btrcWebDomTabsMeasure(tabs, count) >>> 3;
			if (!slots) return;
			for (var i = 0; i < count; i++) {
				var rect = list.children[i].getBoundingClientRect();
				HEAPF64[slots + i * 3 + 2] = rect.left + rect.width / 2;
			}
			var rtl = getComputedStyle(list).direction === "rtl";
			Module._btrcWebDomTabsDrop(tabs, Number(dragged.dataset.tab), ev.clientX, rtl ? 1 : 0);
			dragged = null;
		});
	}
});

EM_JS(void, btrcJsTabsInsert, (int tabs, int index, int tab, int host, const char* label, const char* svg, const char* closeSvg, int closable, int draggable), {
	var w = window.__btrcWebDom;
	var el = w.nodes[tabs];
	var list = el.querySelector(".btrc-tablist");
	var pages = el.querySelector(".btrc-page");
	var b = document.createElement("div");
	b.setAttribute("role", "tab");
	b.id = "btrc-tab-" + tabs + "-" + tab;
	b.dataset.tab = String(tab);
	b.tabIndex = -1;
	b.setAttribute("aria-selected", "false");
	b.setAttribute("aria-controls", "btrc-page-" + host);
	var icon = w.views.svg(svg);
	if (icon) b.appendChild(icon);
	var span = document.createElement("span");
	span.className = "btrc-label";
	span.id = b.id + "-label";
	span.textContent = UTF8ToString(label);
	b.appendChild(span);
	b.setAttribute("aria-labelledby", span.id);
	if (closable) {
		b.dataset.closable = "1";
		var x = document.createElement("button");
		x.type = "button";
		x.className = "btrc-tab-close";
		x.tabIndex = -1;
		x.setAttribute("aria-label", "Close " + span.textContent);
		var glyph = w.views.svg(closeSvg);
		if (glyph) x.appendChild(glyph);
		x.addEventListener("click", function(ev) { ev.stopPropagation(); Module._btrcWebDomTabsCloseAsked(tabs, tab); });
		b.appendChild(x);
	}
	b.draggable = !!draggable;
	b.addEventListener("click", function() { Module._btrcWebDomTabsChose(tabs, tab); });
	var all = list.querySelectorAll("[role=tab]");
	list.insertBefore(b, index < all.length ? all[index] : list.querySelector(".btrc-tab-add"));
	var page = w.nodes[host];
	page.id = "btrc-page-" + host;
	page.setAttribute("role", "tabpanel");
	page.setAttribute("aria-labelledby", b.id);
	page.style.position = "absolute";
	page.style.inset = "0";
	page.inert = true;
	page.style.visibility = "hidden";
	pages.appendChild(page);
	if (w.views.observer) w.views.observer.observe(page);
});

EM_JS(void, btrcJsTabsRemove, (int tabs, int tab), {
	var el = window.__btrcWebDom.nodes[tabs];
	var b = el && el.querySelector("#btrc-tab-" + tabs + "-" + tab);
	if (el && el.btrcTab === b) { el.btrcTab = null; el.btrcPage = null; }
	if (b) b.remove();
});

EM_JS(void, btrcJsTabsMove, (int tabs, int tab, int before), {
	var el = window.__btrcWebDom.nodes[tabs];
	var list = el.querySelector(".btrc-tablist");
	var b = list.querySelector("#btrc-tab-" + tabs + "-" + tab);
	var next = list.querySelector(before < 0 ? ".btrc-tab-add" : "#btrc-tab-" + tabs + "-" + before);
	var focus = b.contains(document.activeElement) ? document.activeElement : null;
	list.insertBefore(b, next);
	if (focus) focus.focus({preventScroll: true});
});

EM_JS(void, btrcJsTabsSelect, (int tabs, int tab, int host), {
	var w = window.__btrcWebDom;
	var el = w.nodes[tabs];
	if (!el) return;
	if (el.btrcTab) {
		el.btrcTab.setAttribute("aria-selected", "false");
		el.btrcTab.tabIndex = -1;
	}
	if (el.btrcPage) {
		el.btrcPage.inert = true;
		el.btrcPage.style.visibility = "hidden";
	}
	var button = document.getElementById("btrc-tab-" + tabs + "-" + tab) || el.querySelector("#btrc-tab-" + tabs + "-" + tab);
	var page = w.nodes[host];
	el.btrcTab = button;
	el.btrcPage = page;
	if (button) { button.setAttribute("aria-selected", "true"); button.tabIndex = 0; }
	if (page) { page.inert = false; page.style.visibility = ""; }
});

EM_JS(void, btrcJsTabsLabel, (int tabs, int tab, const char* label), {
	var el = window.__btrcWebDom.nodes[tabs];
	var b = el && el.querySelector("#btrc-tab-" + tabs + "-" + tab);
	if (!b) return;
	var text = UTF8ToString(label);
	var span = b.querySelector(".btrc-label");
	if (span.textContent !== text) span.textContent = text;
	var x = b.querySelector(".btrc-tab-close");
	if (x) x.setAttribute("aria-label", "Close " + text);
});

EM_JS(void, btrcJsTabsAddButton, (int tabs, int shown), {
	var el = window.__btrcWebDom.nodes[tabs];
	var add = el && el.querySelector(".btrc-tab-add");
	if (add) add.hidden = !shown;
});

EM_JS(void, btrcJsViewForget, (int view), {
	var w = window.__btrcWebDom;
	if (!w || !w.views) return;
	var el = w.nodes[view];
	if (el && w.views.observer) w.views.observer.unobserve(el);
	if (el && el.tagName === "DIALOG" && el.open) el.close();
	if (el && el.matches && el.hasAttribute("popover") && el.matches(":popover-open")) el.hidePopover();
	var table = w.views.tables[view];
	if (table) {
		if (table.editor) table.editor.finish(false);
		if (table.scheduled) cancelAnimationFrame(table.request);
		if (table.observer) table.observer.disconnect();
	}
	delete w.views.tables[view];
});

#else

static void btrcJsViewsInstall(void) {}
static double btrcJsElementSize(int element, int which) { (void)element; (void)which; return 0.0; }
static void btrcJsToolbarCreate(int toolbar) { (void)toolbar; }
static void btrcJsToolbarAdd(int toolbar, int kind, int item, const char* label, const char* svg, const char* extra, int flag) {
	(void)toolbar; (void)kind; (void)item; (void)label; (void)svg; (void)extra; (void)flag;
}
static void btrcJsToolbarSet(int toolbar, int item, int what, int flag, const char* label) { (void)toolbar; (void)item; (void)what; (void)flag; (void)label; }
static void btrcJsSplitCreate(int split, int panes, int h0, int h1, int h2, double top) { (void)split; (void)panes; (void)h0; (void)h1; (void)h2; (void)top; }
static void btrcJsSplitApply(int split, int overlay, const void* frames, int count, int scrim) {
	(void)split; (void)overlay; (void)frames; (void)count; (void)scrim;
}
static void btrcJsSplitNav(int split, int host, const char* json, int selected) { (void)split; (void)host; (void)json; (void)selected; }
static void btrcJsTableCreate(int table, int outline, const char* chevron) { (void)table; (void)outline; (void)chevron; }
static void btrcJsTableColumns(int table, const char* json) { (void)table; (void)json; }
static void btrcJsTableSort(int table, int column, int ascending) { (void)table; (void)column; (void)ascending; }
static void btrcJsTableRows(int table, int rows) { (void)table; (void)rows; }
static void btrcJsTableInvalidate(int table) { (void)table; }
static void btrcJsTableReveal(int table, int row) { (void)table; (void)row; }
static void btrcJsPopoverCreate(int popover) { (void)popover; }
static int btrcJsPopoverShow(int popover, int anchor, int win, double x, double y, double width, double height, double popW, double popH, int edge) {
	(void)popover; (void)x; (void)y; (void)width; (void)height; (void)popW; (void)popH; (void)edge;
	return anchor > 0 || win > 0;
}
static void btrcJsPopoverHide(int popover) { (void)popover; }
static void btrcJsDialogCreate(int dialog, int content, const char* title) { (void)dialog; (void)content; (void)title; }
static void btrcJsDialogButtons(int dialog, const char* primary, const char* secondary, const char* close, int preferred) {
	(void)dialog; (void)primary; (void)secondary; (void)close; (void)preferred;
}
static int btrcJsDialogShow(int dialog, int win) { (void)dialog; return win > 0; }
static void btrcJsDialogHide(int dialog) { (void)dialog; }
static void btrcJsTabsCreate(int tabs, int style, const char* addSvg) { (void)tabs; (void)style; (void)addSvg; }
static void btrcJsTabsInsert(int tabs, int index, int tab, int host, const char* label, const char* svg, const char* closeSvg, int closable, int draggable) {
	(void)tabs; (void)index; (void)tab; (void)host; (void)label; (void)svg; (void)closeSvg; (void)closable; (void)draggable;
}
static void btrcJsTabsRemove(int tabs, int tab) { (void)tabs; (void)tab; }
static void btrcJsTabsMove(int tabs, int tab, int before) { (void)tabs; (void)tab; (void)before; }
static void btrcJsTabsSelect(int tabs, int tab, int host) { (void)tabs; (void)tab; (void)host; }
static void btrcJsTabsLabel(int tabs, int tab, const char* label) { (void)tabs; (void)tab; (void)label; }
static void btrcJsTabsAddButton(int tabs, int shown) { (void)tabs; (void)shown; }
static void btrcJsViewForget(int view) { (void)view; }

#endif

/* ---- Host ABI ------------------------------------------------------- */

static struct WebRegistry* webRegistry(void);

static bool webHasPage(void) {
#ifdef __EMSCRIPTEN__
	return true;
#else
	return false;
#endif
}

static int webCreateContainer(void) {
	return btrcWebDomElementCreate(BTRC_WEB_DOM_ELEMENT_CONTAINER, "");
}

static void webPushEvent(int element, int type, int data1, int data2, double x, double y, int down, const char* text) {
	(void)btrcWebDomPushEvent(BTRC_WEB_DOM_EVENT_VIEW, element, x, y, 0.0, 0.0, data1, data2, down, 0.0, type, text == NULL ? "" : text);
}

#include "WebDomViewsPolicy.generated.h"

#ifdef __EMSCRIPTEN__
/* The DOM reader uses word offsets into live WASM memory for a single paint. */
_Static_assert(sizeof(PaneFrame) == 40 && offsetof(PaneFrame, host) == 24 && offsetof(PaneFrame, value) == 36, "web pane layout");
_Static_assert(sizeof(Tab) == 24 && offsetof(Tab, midpoint) == 16, "web tab layout");
_Static_assert(sizeof(PopupPosition) == 16 && offsetof(PopupPosition, y) == 8, "web popover layout");
_Static_assert(sizeof(BoundCell) == 12 && offsetof(BoundCell, checked) == 8, "web cell layout");
_Static_assert(sizeof(BoundRow) == 40 && offsetof(BoundRow, row) == 8 && offsetof(BoundRow, ariaIndex) == 36, "web row layout");
_Static_assert(offsetof(TableFrame, rows) == 28 && offsetof(TableFrame, cells) == 36, "web frame layout");
#endif

static WebRegistry* webRegistry(void) {
	static WebRegistry registry;
	return &registry;
}

_Static_assert((int)BTRC_WEB_DOM_VIEW_HOST_RESIZED == (int)VIEW_HOST_RESIZED &&
	(int)BTRC_WEB_DOM_VIEW_TAB_ADD_REQUESTED == (int)VIEW_TAB_ADD_REQUESTED, "the event numbers of ../Shim/Shim.h");

#ifdef __EMSCRIPTEN__
EMSCRIPTEN_KEEPALIVE void btrcWebDomToolbarSearchedFromPage(int toolbar, int element) {
	btrcWebDomToolbarSearched(toolbar, element, btrcWebDomJsScratchPtr());
}

EMSCRIPTEN_KEEPALIVE void btrcWebDomTableEditedFromPage(int table, int row, int column) {
	btrcWebDomTableEdited(table, row, column, btrcWebDomJsScratchPtr());
}

EMSCRIPTEN_KEEPALIVE
#endif
void btrcWebDomTableClicked(int table, int row, int column, int modifiers, int clicks) {
	(void)column;
	webTableClicked(table, row, modifiers, clicks);
}
