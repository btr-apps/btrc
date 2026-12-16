/* The composite views of WebDomViews.h. The views' state lives here; under
 * Emscripten the page (the EM_JS functions below) draws it with semantic
 * HTML and reports what the person does through the functions WebDomViews.h
 * lists under "What the page reports". Built for a host, the drawing calls
 * do nothing and a test reports in the page's place.
 *
 * A table keeps its cells in a ring of row slots, a power of two at least
 * four times the rows on screen, the slot of row r at r mod the ring. Cell
 * storage stays bounded and selection uses one bit per row. The page keeps a fixed pool of
 * <tr>s, the row r in the pool's slot r mod its size, and rebinds a <tr>
 * only when its row or that row's cells changed, once a frame. */
#include "WebDomViews.h"
#include "WebDom.h"
#include "../SymbolDrawings.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef __EMSCRIPTEN__
#include <emscripten.h>
#define BTRC_WEB_KEEPALIVE EMSCRIPTEN_KEEPALIVE
#else
#define BTRC_WEB_KEEPALIVE
#endif

#ifdef __EMSCRIPTEN__
char* btrcWebDomJsScratchPtr(void);
#endif

enum {
	VIEW_LIMIT = 256,
	HOST_LIMIT = 512,
	KIND_TOOLBAR = 1,
	KIND_SPLIT,
	KIND_TABLE,
	KIND_POPOVER,
	KIND_DIALOG,
	KIND_TABS,
	ITEM_BUTTON = 0,
	ITEM_TOGGLE,
	ITEM_MENU,
	ITEM_SEARCH,
	ITEM_SPACE,
	ITEM_SEPARATOR,
	TABLE_CHECK_BOX = 8,
	TABLE_EDITABLE = 4,
	TABLE_SORTABLE = 2,
	MOD_SHIFT = 1,
	MOD_CTRL = 2,
	MOD_META = 8,
	KEY_RETURN = 13,
	KEY_SPACE = 32,
	KEY_PAGE_UP = 33,
	KEY_PAGE_DOWN = 34,
	KEY_END = 35,
	KEY_HOME = 36,
	KEY_UP = 38,
	KEY_DOWN = 40,
	BACKDROP_NONE = 0
};

typedef struct Item {
	int id;
	int kind;
	int menu;
	bool enabled;
	bool checked;
	char* label;
} Item;

typedef struct NavItem {
	int id;
	int parent;
	char* label;
	char* symbol;
} NavItem;

typedef struct Column {
	int id;
	unsigned int flags;
	double width;
	char* title;
} Column;

typedef struct Cell {
	char* text;
	char* symbol;
	bool checked;
} Cell;

typedef struct RowSlot {
	int row;
	bool stale;
	int depth;
	bool expandable;
	bool expanded;
	Cell* cells;
	int cellCount;
} RowSlot;

typedef struct Tab {
	int id;
	int host;
	bool closable;
} Tab;

typedef struct View {
	int element;
	int kind;
	int window;
	/* Toolbar. */
	Item* items;
	int itemCount;
	/* Split. */
	int panes;
	int hosts[3];
	double minimum[3];
	double preferred[3];
	double maximum[3];
	double chosen[3];
	double laid[3];
	double reported[3];
	bool collapsed[3];
	bool folded[3];
	bool overlay;
	bool decided;
	double width;
	NavItem* nav;
	int navCount;
	int selectedItem;
	/* Table. */
	bool outline;
	Column* columns;
	int columnCount;
	int rowCount;
	RowSlot* ring;
	int ringSize;
	unsigned char* selection;
	int selectionBytes;
	int selectedCount;
	int firstSelectedByte;
	int lastSelectedByte;
	/* selectedRows() reads ascending indices. Resume after the last answer. */
	int nextSelectedIndex;
	int nextSelectedRow;
	int anchor;
	int sortColumn;
	bool ascending;
	int shownFirst;
	int shownCount;
	int direction;
	int askedFirst;
	int askedCount;
	/* Popover and dialog. */
	double popoverWidth;
	double popoverHeight;
	bool shown;
	int content;
	char* buttons[3];
	int defaultButton;
	/* Tabs. */
	int style;
	Tab* tabs;
	int tabCount;
	int selectedTab;
	bool addButton;
} View;

typedef struct Host {
	int element;
	int owner;
	int key;
	double width;
	double height;
} Host;

static View views[VIEW_LIMIT];
static Host hosts[HOST_LIMIT];
static char limitation[160];

_Static_assert(BTRC_WEB_DOM_VIEW_HOST_RESIZED == 53 && BTRC_WEB_DOM_VIEW_TAB_ADD_REQUESTED == 72, "the event numbers of ../Shim/Shim.h");

static char* copied(const char* text) {
	if (text == NULL) { return NULL; }
	size_t length = strlen(text) + 1u;
	char* copy = malloc(length);
	if (copy != NULL) { memcpy(copy, text, length); }
	return copy;
}

static void replace(char** slot, const char* text) {
	char* copy = copied(text);
	free(*slot);
	*slot = copy;
}

static View* viewOf(int element, int kind) {
	if (element <= 0) { return NULL; }
	for (int index = 0; index < VIEW_LIMIT; index++) {
		if (views[index].element == element && (kind == 0 || views[index].kind == kind)) { return &views[index]; }
	}
	return NULL;
}

static View* viewNew(int kind) {
	for (int index = 0; index < VIEW_LIMIT; index++) {
		if (views[index].element == 0) {
			int element = btrcWebDomElementCreate(BTRC_WEB_DOM_ELEMENT_CONTAINER, "");
			if (element == 0) { return NULL; }
			View* view = &views[index];
			memset(view, 0, sizeof *view);
			view->element = element;
			view->kind = kind;
			view->selectedItem = -1;
			view->selectedTab = -1;
			view->sortColumn = -1;
			view->anchor = -1;
			view->askedFirst = -1;
			view->defaultButton = -1;
			return view;
		}
	}
	return NULL;
}

static void push(View* view, int type, int data1, int data2, double x, double y, int down, const char* text) {
	(void)btrcWebDomPushEvent(BTRC_WEB_DOM_EVENT_VIEW, view->element, x, y, 0.0, 0.0, data1, data2, down, 0.0, type, text == NULL ? "" : text);
}

static Host* hostOf(int element) {
	if (element <= 0) { return NULL; }
	for (int index = 0; index < HOST_LIMIT; index++) {
		if (hosts[index].element == element) { return &hosts[index]; }
	}
	return NULL;
}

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
	el.addEventListener("keydown", function(ev) {
		if (ev.key !== "ArrowLeft" && ev.key !== "ArrowRight" && ev.key !== "Home" && ev.key !== "End") return;
		if (ev.target.tagName === "INPUT") return;
		var items = Array.prototype.filter.call(el.querySelectorAll("button,input"), function(x) { return !x.disabled; });
		var at = items.indexOf(document.activeElement);
		var next = ev.key === "Home" ? 0 : ev.key === "End" ? items.length - 1 : at + (ev.key === "ArrowRight" ? 1 : -1);
		if (next < 0 || next >= items.length) return;
		items.forEach(function(x) { x.tabIndex = -1; });
		items[next].tabIndex = 0;
		items[next].focus();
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
	if (focusable) node.tabIndex = el.querySelector("[tabindex=\"0\"]") ? -1 : 0;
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
						var moved = e.clientX - startX;
						Module._btrcWebDomSplitDragged(split, pane, startW + (pane === 0 ? moved : -moved));
					}
					function up() { d.removeEventListener("pointermove", move); d.removeEventListener("pointerup", up); }
					d.addEventListener("pointermove", move);
					d.addEventListener("pointerup", up);
				});
				d.addEventListener("keydown", function(ev) {
					var step = ev.key === "ArrowRight" ? 16 : ev.key === "ArrowLeft" ? -16 : 0;
					if (!step) return;
					var now = w.nodes[ids[pane]].getBoundingClientRect().width;
					Module._btrcWebDomSplitDragged(split, pane, now + (pane === 0 ? step : -step));
					ev.preventDefault();
				});
			})(p, divider);
			el.appendChild(divider);
		}
	}
	var scrim = document.createElement("div");
	scrim.className = "btrc-scrim";
	scrim.hidden = true;
	scrim.addEventListener("click", function() {
		for (var p = 0; p < panes; p++) if (p !== 1) Module._btrcWebDomSplitToggled(split, p, 1);
	});
	el.appendChild(scrim);
	el.addEventListener("keydown", function(ev) {
		if (ev.key !== "Escape" || !el.classList.contains("btrc-overlay")) return;
		for (var p = 0; p < panes; p++) if (p !== 1) Module._btrcWebDomSplitToggled(split, p, 1);
	});
	if (w.views.observer) w.views.observer.observe(el);
});

EM_JS(void, btrcJsSplitApply, (int split, int overlay, int h0, int h1, int h2, double w0, double w1, double w2, int collapsed), {
	var w = window.__btrcWebDom;
	var el = w.nodes[split];
	if (!el) return;
	el.classList.toggle("btrc-overlay", !!overlay);
	var ids = [h0, h1, h2];
	var widths = [w0, w1, w2];
	var total = el.getBoundingClientRect().width;
	var x = 0;
	var open = false;
	var dividers = el.querySelectorAll(".btrc-divider");
	for (var p = 0; p < 3; p++) {
		var host = w.nodes[ids[p]];
		if (!host) continue;
		var hidden = p !== 1 && ((collapsed >> p) & 1) === 1;
		host.style.width = widths[p] + "px";
		host.inert = hidden;
		host.setAttribute("aria-hidden", hidden ? "true" : "false");
		if (overlay) {
			if (p === 1) { host.style.left = "0px"; host.style.transform = ""; }
			else {
				host.style.left = p === 0 ? "0px" : (total - widths[p]) + "px";
				host.style.transform = hidden ? "translateX(" + (p === 0 ? -105 : 105) + "%)" : "";
				open = open || !hidden;
			}
		} else {
			host.style.transform = "";
			host.style.visibility = hidden ? "hidden" : "";
			if (p === 0) { host.style.left = "0px"; if (!hidden) x = widths[0]; }
			else if (p === 1) { host.style.left = x + "px"; x += widths[1]; }
			else host.style.left = x + "px";
		}
	}
	for (var i = 0; i < dividers.length; i++) {
		var d = dividers[i];
		var pane = Number(d.dataset.pane);
		var hiddenPane = ((collapsed >> pane) & 1) === 1;
		d.hidden = !!overlay || hiddenPane;
		d.style.left = (pane === 0 ? widths[0] : total - widths[pane]) + "px";
		d.setAttribute("aria-valuenow", String(Math.round(widths[pane])));
	}
	el.querySelector(".btrc-scrim").hidden = !open;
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
	var s = { id: table, outline: !!outline, el: el, table: t, headRow: headRow, body: body, rows: 0, columns: [], pool: [], rowHeight: 0, first: -1, lastTop: 0, scheduled: false, dirty: true, binds: 0, made: 0 };
	v.tables[table] = s;
	s.measure = function() {
		var coarse = window.matchMedia && window.matchMedia("(pointer: coarse)").matches;
		s.rowHeight = coarse ? 48 : 32;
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
		tr.btrc = { row: -1, texts: [], symbols: [], checks: [], selected: null, outline: -1 };
		s.made++;
		tr.addEventListener("click", function(ev) {
			var td = ev.target.closest("td");
			var col = td ? Number(td.dataset.col) : 0;
			if (ev.target.closest(".btrc-expander")) { Module._btrcWebDomTableExpandAsked(table, tr.btrc.row); return; }
			if (ev.target.tagName === "INPUT" && ev.target.type === "checkbox") { Module._btrcWebDomTableToggled(table, tr.btrc.row, s.columns[col].id); return; }
			if (ev.target.tagName === "INPUT") return;
			var mods = (ev.shiftKey ? 1 : 0) | (ev.ctrlKey ? 2 : 0) | (ev.altKey ? 4 : 0) | (ev.metaKey ? 8 : 0);
			Module._btrcWebDomTableClicked(table, tr.btrc.row, s.columns[col] ? s.columns[col].id : 0, mods, ev.detail >= 2 ? 2 : 1);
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
		tr.btrc = { row: -1, texts: [], symbols: [], checks: [], selected: null, outline: -1 };
		s.columns.forEach(function(c, i) {
			var td = document.createElement("td");
			td.setAttribute("role", "gridcell");
			td.dataset.col = String(i);
			td.style.width = c.width + "px";
			if (i === 0 && s.outline) {
				var ex = document.createElement("button");
				ex.className = "btrc-expander";
				ex.type = "button";
				ex.tabIndex = -1;
				ex.setAttribute("aria-hidden", "true");
				var glyph = v.svg(chevron);
				if (glyph) ex.appendChild(glyph);
				td.appendChild(ex);
			}
			if (c.flags & 8) {
				var box = document.createElement("input");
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
		});
	};
	/* Binds a pooled row to `row`, setting only what differs. */
	s.bind = function(tr, row) {
		var b = tr.btrc;
		if (b.row !== row) {
			b.row = row;
			tr.id = "btrc-table-" + table + "-row-" + row;
			tr.style.transform = "translateY(" + row * s.rowHeight + "px)";
			tr.setAttribute("aria-rowindex", String(row + 2));
		}
		s.binds++;
		var tds = tr.children;
		for (var i = 0; i < s.columns.length; i++) {
			var td = tds[i];
			var textPtr = Module._btrcWebDomTableCellText(table, row, s.columns[i].id);
			var text = textPtr ? UTF8ToString(textPtr) : "";
			if (b.texts[i] !== text) {
				b.texts[i] = text;
				var label = td.querySelector(".btrc-cell-text");
				label.textContent = text;
				var box0 = td.querySelector("input[type=checkbox]");
				if (box0) box0.setAttribute("aria-label", text || s.columns[i].title || "Check");
			}
			var symbol = Module._btrcWebDomTableCellSymbolDrawing(table, row, s.columns[i].id);
			if (b.symbols[i] !== symbol) {
				b.symbols[i] = symbol;
				var holder = td.querySelector(".btrc-cell-icon");
				holder.textContent = "";
				var icon = v.svg(symbol);
				if (icon) holder.appendChild(icon);
			}
			var checked = Module._btrcWebDomTableCellChecked(table, row, s.columns[i].id) ? true : false;
			var box = td.querySelector("input[type=checkbox]");
			if (box && b.checks[i] !== checked) { b.checks[i] = checked; box.checked = checked; }
		}
		var selected = Module._btrcWebDomTableRowSelected(table, row) ? true : false;
		if (b.selected !== selected) { b.selected = selected; tr.setAttribute("aria-selected", selected ? "true" : "false"); }
		if (s.outline) {
			var o = Module._btrcWebDomTableRowOutline(table, row);
			if (b.outline !== o) {
				b.outline = o;
				var depth = o & 65535;
				tr.setAttribute("aria-level", String(depth + 1));
				if (o & 65536) tr.setAttribute("aria-expanded", (o & 131072) ? "true" : "false");
				else tr.removeAttribute("aria-expanded");
				var first = tds[0];
				if (first) {
					first.style.paddingInlineStart = (12 + depth * 16) + "px";
					var ex = first.querySelector(".btrc-expander");
					if (ex) ex.style.visibility = (o & 65536) ? "" : "hidden";
				}
			}
		}
		tr.classList.toggle("btrc-anchor", s.anchor === row);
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
		var visible = Math.max(1, Math.ceil(height / s.rowHeight) + 1);
		var size = Math.min(s.rows, visible + 8);
		if (s.pool.length !== size) {
			if (s.editor) s.editor.finish(true);
			while (s.pool.length < size) { var tr = s.slot(); s.cells(tr); s.pool.push(tr); }
			while (s.pool.length > size) s.pool.pop().remove();
			s.dirty = true;
		}
		var top = el.scrollTop;
		var first = Math.max(0, Math.min(s.rows - visible, Math.floor(top / s.rowHeight)));
		if (first < 0) first = 0;
		var direction = top > s.lastTop ? 1 : top < s.lastTop ? -1 : 0;
		s.lastTop = top;
		var start = Math.max(0, Math.min(first - 4, s.rows - size));
		if (s.editor && (s.editor.row < start || s.editor.row >= start + size)) s.editor.finish(true);
		s.anchor = Module._btrcWebDomTableAnchor(table);
		for (var r = start; r < start + size; r++) {
			var tr2 = s.pool[r % size];
			if (s.dirty || tr2.btrc.row !== r) s.bind(tr2, r);
		}
		/* A recycled row must stop being the active descendant when it
		 * no longer represents the keyboard anchor. */
		var active = s.anchor >= start && s.anchor < start + size ? s.pool[s.anchor % size].id : "";
		if (active !== s.active) {
			s.active = active;
			if (active) s.table.setAttribute("aria-activedescendant", active);
			else s.table.removeAttribute("aria-activedescendant");
		}
		s.dirty = false;
		if (first !== s.first || visible !== s.visible || direction === 0) {
			s.first = first;
			s.visible = visible;
			Module._btrcWebDomTableShown(table, first, Math.min(visible, s.rows - first), direction);
		}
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
		var top = row * s.rowHeight;
		var headH = s.headRow.parentNode.offsetHeight || 0;
		var view = el.clientHeight - headH;
		if (top < el.scrollTop) el.scrollTop = top;
		else if (top + s.rowHeight > el.scrollTop + view) el.scrollTop = top + s.rowHeight - view;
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
	var a;
	if (anchor) {
		var node = w.nodes[anchor];
		if (!node || !node.isConnected) return 0;
		a = node.getBoundingClientRect();
	} else {
		var root = w.nodes[win];
		if (!root || !root.isConnected) return 0;
		var r = root.getBoundingClientRect();
		a = { left: r.left + x, top: r.top + y, right: r.left + x + width, bottom: r.top + y + height, width: width, height: height };
	}
	var vw = window.innerWidth, vh = window.innerHeight, gap = 4, margin = 8;
	var rtl = getComputedStyle(document.documentElement).direction === "rtl";
	var px, py;
	if (edge <= 1) {
		var below = edge === 0;
		if (below && a.bottom + gap + popH > vh && a.top - gap - popH >= 0) below = false;
		else if (!below && a.top - gap - popH < 0 && a.bottom + gap + popH <= vh) below = true;
		py = below ? a.bottom + gap : a.top - gap - popH;
		px = a.left + a.width / 2 - popW / 2;
	} else {
		var left = (edge === 2) !== rtl;
		if (left && a.left - gap - popW < 0 && a.right + gap + popW <= vw) left = false;
		else if (!left && a.right + gap + popW > vw && a.left - gap - popW >= 0) left = true;
		px = left ? a.left - gap - popW : a.right + gap;
		py = a.top + a.height / 2 - popH / 2;
	}
	px = Math.max(margin, Math.min(px, vw - margin - popW));
	py = Math.max(margin, Math.min(py, vh - margin - popH));
	el.style.left = px + "px";
	el.style.top = py + "px";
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
		var all = Array.prototype.slice.call(list.querySelectorAll("[role=tab]"));
		var at = all.indexOf(document.activeElement);
		if (at < 0) return;
		var next = ev.key === "ArrowRight" ? at + 1 : ev.key === "ArrowLeft" ? at - 1 : ev.key === "Home" ? 0 : ev.key === "End" ? all.length - 1 : -1;
		if (ev.key === "Delete" && all[at].dataset.closable) { Module._btrcWebDomTabsCloseAsked(tabs, Number(all[at].dataset.tab)); ev.preventDefault(); return; }
		if (next < 0 || next >= all.length) return;
		all[next].focus();
		Module._btrcWebDomTabsChose(tabs, Number(all[next].dataset.tab));
		ev.preventDefault();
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
			var all = list.querySelectorAll("[role=tab]");
			var rtl = getComputedStyle(list).direction === "rtl";
			var index = 0;
			for (var i = 0; i < all.length; i++) {
				if (all[i] === dragged) continue;
				var r = all[i].getBoundingClientRect();
				if (rtl ? ev.clientX > r.left + r.width / 2 : ev.clientX < r.left + r.width / 2) break;
				index++;
			}
			Module._btrcWebDomTabsMoved(tabs, Number(dragged.dataset.tab), index);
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
	el.querySelectorAll(":scope > .btrc-tablist > [role=tab]").forEach(function(b) {
		var on = Number(b.dataset.tab) === tab;
		b.setAttribute("aria-selected", on ? "true" : "false");
		b.tabIndex = on ? 0 : -1;
	});
	el.querySelectorAll(":scope > .btrc-page > [role=tabpanel]").forEach(function(p) {
		var on = p === w.nodes[host];
		p.inert = !on;
		p.style.visibility = on ? "" : "hidden";
	});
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
static double btrcJsElementSize(int element, int which) {
	Host* host = hostOf(element);
	return host == NULL ? 0.0 : which ? host->height : host->width;
}
static void btrcJsToolbarCreate(int toolbar) { (void)toolbar; }
static void btrcJsToolbarAdd(int toolbar, int kind, int item, const char* label, const char* svg, const char* extra, int flag) {
	(void)toolbar; (void)kind; (void)item; (void)label; (void)svg; (void)extra; (void)flag;
}
static void btrcJsToolbarSet(int toolbar, int item, int what, int flag, const char* label) { (void)toolbar; (void)item; (void)what; (void)flag; (void)label; }
static void btrcJsSplitCreate(int split, int panes, int h0, int h1, int h2, double top) { (void)split; (void)panes; (void)h0; (void)h1; (void)h2; (void)top; }
static void btrcJsSplitApply(int split, int overlay, int h0, int h1, int h2, double w0, double w1, double w2, int collapsed) {
	(void)split; (void)overlay; (void)collapsed;
	int ids[3] = {h0, h1, h2};
	double widths[3] = {w0, w1, w2};
	for (int pane = 0; pane < 3; pane++) {
		Host* host = hostOf(ids[pane]);
		if (host != NULL) { btrcWebDomHostResized(host->element, widths[pane], host->height > 0.0 ? host->height : 600.0); }
	}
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

/* ---- Hosts ---------------------------------------------------------- */

static int hostNew(View* owner, int key) {
	for (int index = 0; index < HOST_LIMIT; index++) {
		if (hosts[index].element != 0) { continue; }
		int element = btrcWebDomElementCreate(BTRC_WEB_DOM_ELEMENT_CONTAINER, "");
		if (element == 0) { return 0; }
		hosts[index] = (Host){element, owner->element, key, 0.0, 0.0};
		return element;
	}
	return 0;
}

static void hostDrop(int element) {
	Host* host = hostOf(element);
	if (host == NULL) { return; }
	host->element = 0;
	btrcWebDomElementDestroy(element);
}

double btrcWebDomHostWidth(int host) { return btrcJsElementSize(host, 0); }

double btrcWebDomHostHeight(int host) { return btrcJsElementSize(host, 1); }

BTRC_WEB_KEEPALIVE void btrcWebDomHostResized(int element, double width, double height) {
	Host* host = hostOf(element);
	View* owner = host == NULL ? viewOf(element, KIND_POPOVER) : viewOf(host->owner, 0);
	if (owner == NULL) { return; }
	if (host != NULL) {
		if (host->width == width && host->height == height) { return; }
		host->width = width;
		host->height = height;
	}
	push(owner, BTRC_WEB_DOM_VIEW_HOST_RESIZED, host == NULL ? 0 : host->key, 0, width, height, 0, NULL);
}

/* ---- Toolbar -------------------------------------------------------- */

int btrcWebDomToolbarCreate(int window) {
	if (window <= 0) { return 0; }
	for (int index = 0; index < VIEW_LIMIT; index++) {
		if (views[index].element != 0 && views[index].kind == KIND_TOOLBAR && views[index].window == window) { return 0; }
	}
	btrcJsViewsInstall();
	View* view = viewNew(KIND_TOOLBAR);
	if (view == NULL) { return 0; }
	view->window = window;
	btrcWebDomElementAppendChild(window, view->element);
	btrcJsToolbarCreate(view->element);
	return view->element;
}

static Item* itemOf(View* view, int item) {
	for (int index = 0; view != NULL && index < view->itemCount; index++) {
		if (view->items[index].id == item) { return &view->items[index]; }
	}
	return NULL;
}

static void toolbarAdd(int toolbar, int kind, int item, const char* label, const char* symbol, const char* extra, bool flag, int menu) {
	View* view = viewOf(toolbar, KIND_TOOLBAR);
	if (view == NULL) { return; }
	if (kind != ITEM_SPACE && kind != ITEM_SEPARATOR) {
		if (itemOf(view, item) != NULL) { return; }
		Item* items = realloc(view->items, ((size_t)view->itemCount + 1u) * sizeof *items);
		if (items == NULL) { return; }
		view->items = items;
		items[view->itemCount++] = (Item){item, kind, menu, true, flag, copied(label == NULL ? "" : label)};
	}
	btrcJsToolbarAdd(toolbar, kind, item, label == NULL ? "" : label, btrcSymbolDrawing(symbol), extra, flag ? 1 : 0);
}

void btrcWebDomToolbarAddButton(int toolbar, int item, const char* label, const char* symbol, const char* toolTip) { toolbarAdd(toolbar, ITEM_BUTTON, item, label, symbol, toolTip, false, 0); }

void btrcWebDomToolbarAddToggle(int toolbar, int item, const char* label, const char* symbol, bool checked) { toolbarAdd(toolbar, ITEM_TOGGLE, item, label, symbol, NULL, checked, 0); }

void btrcWebDomToolbarAddMenu(int toolbar, int item, const char* label, const char* symbol, int menu) { toolbarAdd(toolbar, ITEM_MENU, item, label, symbol, NULL, false, menu); }

void btrcWebDomToolbarAddSearch(int toolbar, int item, const char* placeholder) { toolbarAdd(toolbar, ITEM_SEARCH, item, placeholder, NULL, placeholder, false, 0); }

void btrcWebDomToolbarAddSpace(int toolbar, bool flexible) { toolbarAdd(toolbar, ITEM_SPACE, -1, "", NULL, NULL, flexible, 0); }

void btrcWebDomToolbarAddSeparator(int toolbar) { toolbarAdd(toolbar, ITEM_SEPARATOR, -1, "", NULL, NULL, false, 0); }

void btrcWebDomToolbarSetItemEnabled(int toolbar, int item, bool enabled) {
	Item* found = itemOf(viewOf(toolbar, KIND_TOOLBAR), item);
	if (found == NULL || found->enabled == enabled) { return; }
	found->enabled = enabled;
	btrcJsToolbarSet(toolbar, item, 0, enabled, NULL);
}

void btrcWebDomToolbarSetItemChecked(int toolbar, int item, bool checked) {
	Item* found = itemOf(viewOf(toolbar, KIND_TOOLBAR), item);
	if (found == NULL || found->checked == checked) { return; }
	found->checked = checked;
	btrcJsToolbarSet(toolbar, item, 1, checked, NULL);
}

void btrcWebDomToolbarFocusSearch(int toolbar, int item) {
	Item* found = itemOf(viewOf(toolbar, KIND_TOOLBAR), item);
	if (found != NULL && found->kind == ITEM_SEARCH) { btrcJsToolbarSet(toolbar, item, 4, false, NULL); }
}

void btrcWebDomToolbarSetSearchText(int toolbar, int item, const char* text) {
	Item* found = itemOf(viewOf(toolbar, KIND_TOOLBAR), item);
	if (found != NULL && found->kind == ITEM_SEARCH) { btrcJsToolbarSet(toolbar, item, 3, false, text); }
}

void btrcWebDomToolbarSetItemLabel(int toolbar, int item, const char* label) {
	Item* found = itemOf(viewOf(toolbar, KIND_TOOLBAR), item);
	if (found == NULL || strcmp(found->label, label == NULL ? "" : label) == 0) { return; }
	replace(&found->label, label == NULL ? "" : label);
	btrcJsToolbarSet(toolbar, item, 2, false, found->label);
}

double btrcWebDomToolbarContentInset(int toolbar) {
	if (viewOf(toolbar, KIND_TOOLBAR) == NULL) { return 0.0; }
#ifdef __EMSCRIPTEN__
	return btrcJsElementSize(toolbar, 1);
#else
	return 48.0;
#endif
}

BTRC_WEB_KEEPALIVE void btrcWebDomToolbarActivated(int toolbar, int element) {
	View* view = viewOf(toolbar, KIND_TOOLBAR);
	Item* item = itemOf(view, element);
	if (item == NULL || !item->enabled) { return; }
	if (item->kind == ITEM_TOGGLE) {
		item->checked = !item->checked;
		btrcJsToolbarSet(toolbar, item->id, 1, item->checked, NULL);
		push(view, BTRC_WEB_DOM_VIEW_TOOLBAR_TOGGLE, item->id, item->checked ? 1 : 0, 0.0, 0.0, 0, NULL);
	} else if (item->kind == ITEM_BUTTON) {
		push(view, BTRC_WEB_DOM_VIEW_TOOLBAR_ITEM, item->id, 0, 0.0, 0.0, 0, NULL);
	}
}

void btrcWebDomToolbarSearched(int toolbar, int element, const char* text) {
	View* view = viewOf(toolbar, KIND_TOOLBAR);
	Item* item = itemOf(view, element);
	if (item != NULL && item->kind == ITEM_SEARCH) { push(view, BTRC_WEB_DOM_VIEW_TOOLBAR_SEARCH, item->id, 0, 0.0, 0.0, 0, text); }
}

/* A menu item's menu, shown under it (x and y in the window's CSS pixels). */
BTRC_WEB_KEEPALIVE void btrcWebDomToolbarMenuFromPage(int toolbar, int element, double x, double y) {
	Item* item = itemOf(viewOf(toolbar, KIND_TOOLBAR), element);
	if (item != NULL && item->kind == ITEM_MENU && item->enabled && item->menu > 0) { (void)btrcWebDomMenuShowContext(item->menu, toolbar, x, y); }
}

#ifdef __EMSCRIPTEN__
/* The text the page left in the scratch buffer. */
BTRC_WEB_KEEPALIVE void btrcWebDomToolbarSearchedFromPage(int toolbar, int element) { btrcWebDomToolbarSearched(toolbar, element, btrcWebDomJsScratchPtr()); }
#endif

/* ---- Split ---------------------------------------------------------- */

static bool side(const View* view, int pane) { return pane != 1 && pane >= 0 && pane < view->panes; }

static double clampWidth(const View* view, int pane, double wanted, double available) {
	double high = view->maximum[pane] < available ? view->maximum[pane] : available;
	double low = view->minimum[pane] < available ? view->minimum[pane] : available;
	return wanted < low ? low : wanted > high ? high : wanted;
}

/* The panes' widths for the split's width: side by side when every minimum fits, otherwise overlays over the content.
 * A layout the program's setters cause is `quiet`: it reports no width, since a setter raises no event. */
static void splitLayout(View* view, bool quiet) {
	double needed = 0.0;
	for (int pane = 0; pane < view->panes; pane++) { needed += view->minimum[pane]; }
	bool narrow = view->width < needed;
	if (!view->decided || narrow != view->overlay) {
		bool first = !view->decided;
		view->decided = true;
		view->overlay = narrow;
		for (int pane = 0; pane < view->panes; pane++) {
			if (side(view, pane) && narrow && !view->collapsed[pane]) {
				view->collapsed[pane] = true;
				view->folded[pane] = true;
				if (!first && !quiet) { push(view, BTRC_WEB_DOM_VIEW_SPLIT_COLLAPSED, pane, 1, 0.0, 0.0, 0, NULL); }
			} else if (!narrow && view->folded[pane]) {
				view->folded[pane] = false;
				view->collapsed[pane] = false;
				if (!quiet) { push(view, BTRC_WEB_DOM_VIEW_SPLIT_COLLAPSED, pane, 0, 0.0, 0.0, 0, NULL); }
			}
		}
	}
	double sides = 0.0;
	for (int pane = 0; pane < view->panes; pane++) {
		if (!side(view, pane)) { continue; }
		double limit = view->overlay ? view->width - 56.0 : view->width - sides - view->minimum[1];
		if (!view->overlay && pane == 0 && view->panes == 3 && !view->collapsed[2]) { limit -= view->minimum[2]; }
		double wanted = view->chosen[pane] > 0.0 ? view->chosen[pane] : view->preferred[pane] > 0.0 ? view->preferred[pane] : view->minimum[pane];
		view->laid[pane] = clampWidth(view, pane, wanted, limit < 0.0 ? 0.0 : limit);
		if (!view->overlay && !view->collapsed[pane]) { sides += view->laid[pane]; }
	}
	view->laid[1] = view->overlay ? view->width : (view->width - sides < 0.0 ? 0.0 : view->width - sides);
	int collapsed = 0;
	for (int pane = 0; pane < view->panes; pane++) {
		if (side(view, pane) && view->collapsed[pane]) { collapsed |= 1 << pane; }
	}
	btrcJsSplitApply(view->element, view->overlay, view->hosts[0], view->hosts[1], view->panes == 3 ? view->hosts[2] : 0, view->laid[0], view->laid[1], view->laid[2], collapsed);
	for (int pane = 0; pane < view->panes; pane++) {
		double now = side(view, pane) && view->collapsed[pane] ? 0.0 : view->laid[pane];
		if (now != view->reported[pane]) {
			view->reported[pane] = now;
			if (!quiet) { push(view, BTRC_WEB_DOM_VIEW_SPLIT_RESIZED, pane, 0, now, 0.0, 0, NULL); }
		}
	}
}

int btrcWebDomSplitCreate(int window, int panes) {
	if (window <= 0 || panes < 2 || panes > 3) { return 0; }
	for (int index = 0; index < VIEW_LIMIT; index++) {
		if (views[index].element != 0 && views[index].kind == KIND_SPLIT && views[index].window == window) { return 0; }
	}
	btrcJsViewsInstall();
	View* view = viewNew(KIND_SPLIT);
	if (view == NULL) { return 0; }
	view->window = window;
	view->panes = panes;
	const double minimum[3] = {200.0, 320.0, 240.0};
	const double preferred[3] = {280.0, 0.0, 300.0};
	const double maximum[3] = {400.0, 1.0e9, 420.0};
	for (int pane = 0; pane < 3; pane++) {
		view->minimum[pane] = minimum[pane];
		view->preferred[pane] = preferred[pane];
		view->maximum[pane] = maximum[pane];
		view->reported[pane] = -1.0;
	}
	for (int pane = 0; pane < panes; pane++) {
		view->hosts[pane] = hostNew(view, pane);
		if (view->hosts[pane] == 0) {
			btrcWebDomViewDestroy(view->element);
			return 0;
		}
		btrcWebDomElementAppendChild(view->element, view->hosts[pane]);
	}
	double top = 0.0;
	for (int index = 0; index < VIEW_LIMIT; index++) {
		if (views[index].element != 0 && views[index].kind == KIND_TOOLBAR && views[index].window == window) { top = btrcWebDomToolbarContentInset(views[index].element); }
	}
	btrcWebDomElementAppendChild(window, view->element);
	btrcJsSplitCreate(view->element, panes, view->hosts[0], view->hosts[1], panes == 3 ? view->hosts[2] : 0, top);
	return view->element;
}

int btrcWebDomSplitPane(int split, int pane) {
	View* view = viewOf(split, KIND_SPLIT);
	return view == NULL || pane < 0 || pane >= view->panes ? 0 : view->hosts[pane];
}

void btrcWebDomSplitSetWidths(int split, int pane, double minimum, double preferred, double maximum) {
	View* view = viewOf(split, KIND_SPLIT);
	if (view == NULL || pane < 0 || pane >= view->panes) { return; }
	view->minimum[pane] = minimum < 0.0 ? 0.0 : minimum;
	view->preferred[pane] = preferred;
	view->maximum[pane] = maximum <= 0.0 ? 1.0e9 : (maximum < view->minimum[pane] ? view->minimum[pane] : maximum);
	view->chosen[pane] = 0.0;
	if (view->width > 0.0) { splitLayout(view, true); }
}

static void splitCollapse(View* view, int pane, bool collapsed, bool person) {
	if (!side(view, pane)) { return; }
	view->folded[pane] = false;
	if (view->collapsed[pane] == collapsed) { return; }
	view->collapsed[pane] = collapsed;
	if (person) { push(view, BTRC_WEB_DOM_VIEW_SPLIT_COLLAPSED, pane, collapsed ? 1 : 0, 0.0, 0.0, 0, NULL); }
	splitLayout(view, !person);
}

void btrcWebDomSplitSetCollapsed(int split, int pane, bool collapsed) {
	View* view = viewOf(split, KIND_SPLIT);
	if (view != NULL) { splitCollapse(view, pane, collapsed, false); }
}

bool btrcWebDomSplitCollapsed(int split, int pane) {
	View* view = viewOf(split, KIND_SPLIT);
	return view != NULL && side(view, pane) && view->collapsed[pane];
}

double btrcWebDomSplitWidth(int split, int pane) {
	View* view = viewOf(split, KIND_SPLIT);
	if (view == NULL || pane < 0 || pane >= view->panes || (side(view, pane) && view->collapsed[pane])) { return 0.0; }
	return view->laid[pane];
}

/* JSON for the page, grown as it is written; null when memory ran out. */
typedef struct Json {
	char* text;
	size_t length;
	size_t capacity;
	bool failed;
} Json;

static void jsonRoom(Json* json, size_t more) {
	if (json->failed || json->length + more < json->capacity) { return; }
	size_t capacity = json->capacity == 0u ? 256u : json->capacity;
	while (json->length + more >= capacity) { capacity *= 2u; }
	char* grown = realloc(json->text, capacity);
	if (grown == NULL) {
		json->failed = true;
		return;
	}
	json->text = grown;
	json->capacity = capacity;
}

static void jsonRaw(Json* json, const char* raw) {
	size_t length = strlen(raw);
	jsonRoom(json, length + 1u);
	if (json->failed) { return; }
	memcpy(json->text + json->length, raw, length + 1u);
	json->length += length;
}

/* `text` as a JSON string, quotes included. */
static void jsonString(Json* json, const char* text) {
	jsonRaw(json, "\"");
	for (const unsigned char* at = (const unsigned char*)(text == NULL ? "" : text); *at != 0u && !json->failed; at++) {
		jsonRoom(json, 8u);
		if (json->failed) { return; }
		if (*at == '"' || *at == '\\') {
			json->text[json->length++] = '\\';
			json->text[json->length++] = (char)*at;
		} else if (*at < 0x20u) {
			json->length += (size_t)snprintf(json->text + json->length, 8u, "\\u%04x", (unsigned int)*at);
		} else {
			json->text[json->length++] = (char)*at;
		}
		json->text[json->length] = '\0';
	}
	jsonRaw(json, "\"");
}

static void splitNav(View* view) {
	Json json = {0};
	char head[96];
	jsonRaw(&json, "[");
	for (int index = 0; index < view->navCount; index++) {
		const NavItem* item = &view->nav[index];
		snprintf(head, sizeof head, "%s{\"id\":%d,\"parent\":%d,\"label\":", index == 0 ? "" : ",", item->id, item->parent);
		jsonRaw(&json, head);
		jsonString(&json, item->label);
		jsonRaw(&json, ",\"svg\":");
		const char* svg = btrcSymbolDrawing(item->symbol);
		if (svg == NULL) { jsonRaw(&json, "null"); }
		else { jsonString(&json, svg); }
		jsonRaw(&json, "}");
	}
	jsonRaw(&json, "]");
	if (!json.failed) { btrcJsSplitNav(view->element, view->hosts[0], json.text, view->selectedItem); }
	free(json.text);
}

void btrcWebDomSplitAddItem(int split, int item, int parent, const char* label, const char* symbol) {
	View* view = viewOf(split, KIND_SPLIT);
	if (view == NULL) { return; }
	for (int index = 0; index < view->navCount; index++) {
		if (view->nav[index].id == item) {
			replace(&view->nav[index].label, label == NULL ? "" : label);
			splitNav(view);
			return;
		}
	}
	NavItem* nav = realloc(view->nav, ((size_t)view->navCount + 1u) * sizeof *nav);
	if (nav == NULL) { return; }
	view->nav = nav;
	nav[view->navCount++] = (NavItem){item, parent, copied(label == NULL ? "" : label), copied(symbol)};
	splitNav(view);
}

void btrcWebDomSplitSelectItem(int split, int item) {
	View* view = viewOf(split, KIND_SPLIT);
	if (view == NULL || view->selectedItem == item) { return; }
	view->selectedItem = item;
	splitNav(view);
}

BTRC_WEB_KEEPALIVE void btrcWebDomSplitResized(int split, double width) {
	View* view = viewOf(split, KIND_SPLIT);
	if (view == NULL || (view->decided && view->width == width)) { return; }
	view->width = width;
	splitLayout(view, false);
}

BTRC_WEB_KEEPALIVE void btrcWebDomSplitDragged(int split, int pane, double width) {
	View* view = viewOf(split, KIND_SPLIT);
	if (view == NULL || !side(view, pane) || view->overlay) { return; }
	view->chosen[pane] = clampWidth(view, pane, width, view->width - view->minimum[1]);
	splitLayout(view, false);
}

BTRC_WEB_KEEPALIVE void btrcWebDomSplitToggled(int split, int pane, bool collapsed) {
	View* view = viewOf(split, KIND_SPLIT);
	if (view != NULL) { splitCollapse(view, pane, collapsed, true); }
}

BTRC_WEB_KEEPALIVE void btrcWebDomSplitChose(int split, int item) {
	View* view = viewOf(split, KIND_SPLIT);
	if (view == NULL) { return; }
	btrcWebDomSplitSelectItem(split, item);
	push(view, BTRC_WEB_DOM_VIEW_SPLIT_ITEM, item, 0, 0.0, 0.0, 0, NULL);
	if (view->overlay) { splitCollapse(view, 0, true, true); }
}

/* ---- Table ---------------------------------------------------------- */

static void cellsFree(RowSlot* slot) {
	for (int index = 0; index < slot->cellCount; index++) {
		free(slot->cells[index].text);
		free(slot->cells[index].symbol);
	}
	free(slot->cells);
	slot->cells = NULL;
	slot->cellCount = 0;
}

static bool ringGrow(View* view, int wanted) {
	int size = 256;
	while (size < wanted) { size <<= 1; }
	if (size <= view->ringSize) { return true; }
	RowSlot* ring = calloc((size_t)size, sizeof *ring);
	if (ring == NULL) { return false; }
	for (int index = 0; index < size; index++) { ring[index].row = -1; }
	for (int index = 0; index < view->ringSize; index++) {
		RowSlot* old = &view->ring[index];
		if (old->row >= 0 && ring[old->row & (size - 1)].row < 0) {
			ring[old->row & (size - 1)] = *old;
		} else {
			cellsFree(old);
		}
	}
	free(view->ring);
	view->ring = ring;
	view->ringSize = size;
	return true;
}

static int columnIndex(const View* view, int column) {
	for (int index = 0; index < view->columnCount; index++) {
		if (view->columns[index].id == column) { return index; }
	}
	return -1;
}

static RowSlot* slotOf(View* view, int row) {
	if (view->ringSize == 0 || row < 0) { return NULL; }
	RowSlot* slot = &view->ring[row & (view->ringSize - 1)];
	return slot->row == row ? slot : NULL;
}

/* The slot for `row`, taken from the far row that held it; null for a row too far from the screen to keep. */
static RowSlot* slotClaim(View* view, int row) {
	if (row < 0 || row >= view->rowCount || (view->ringSize == 0 && !ringGrow(view, 256))) { return NULL; }
	int centre = view->shownFirst + view->shownCount / 2;
	int distance = row > centre ? row - centre : centre - row;
	if (distance >= view->ringSize / 2) { return NULL; }
	RowSlot* slot = &view->ring[row & (view->ringSize - 1)];
	if (slot->row != row) {
		cellsFree(slot);
		slot->row = row;
		slot->stale = false;
		slot->depth = 0;
		slot->expandable = false;
		slot->expanded = false;
	}
	if (slot->cellCount < view->columnCount) {
		Cell* cells = realloc(slot->cells, (size_t)view->columnCount * sizeof *cells);
		if (cells == NULL) { return NULL; }
		memset(cells + slot->cellCount, 0, (size_t)(view->columnCount - slot->cellCount) * sizeof *cells);
		slot->cells = cells;
		slot->cellCount = view->columnCount;
	}
	return slot;
}

static void tableColumns(View* view) {
	Json json = {0};
	char head[160];
	jsonRaw(&json, "[");
	for (int index = 0; index < view->columnCount; index++) {
		const Column* column = &view->columns[index];
		const char* sort = column->id != view->sortColumn ? "none" : view->ascending ? "ascending" : "descending";
		snprintf(head, sizeof head, "%s{\"id\":%d,\"flags\":%u,\"width\":%.3f,\"sort\":\"%s\",\"title\":", index == 0 ? "" : ",", column->id, column->flags, column->width, sort);
		jsonRaw(&json, head);
		jsonString(&json, column->title);
		jsonRaw(&json, "}");
	}
	jsonRaw(&json, "]");
	if (!json.failed) { btrcJsTableColumns(view->element, json.text); }
	free(json.text);
}

int btrcWebDomTableCreate(bool outline) {
	btrcJsViewsInstall();
	View* view = viewNew(KIND_TABLE);
	if (view == NULL) { return 0; }
	view->outline = outline;
	view->ascending = true;
	if (!ringGrow(view, 256)) {
		btrcWebDomViewDestroy(view->element);
		return 0;
	}
	btrcJsTableCreate(view->element, outline, btrcSymbolDrawing("chevron-right"));
	return view->element;
}

void btrcWebDomTableAddColumn(int table, int column, const char* title, double width, unsigned int flags) {
	View* view = viewOf(table, KIND_TABLE);
	if (view == NULL || columnIndex(view, column) >= 0) { return; }
	Column* columns = realloc(view->columns, ((size_t)view->columnCount + 1u) * sizeof *columns);
	if (columns == NULL) { return; }
	view->columns = columns;
	columns[view->columnCount++] = (Column){column, flags, width > 0.0 ? width : 120.0, copied(title == NULL ? "" : title)};
	tableColumns(view);
}

static void trimSelection(View* view) {
	view->nextSelectedIndex = 0;
	if (view->selectedCount == 0) { return; }
	while (view->selection[view->firstSelectedByte] == 0u) { view->firstSelectedByte++; }
	while (view->selection[view->lastSelectedByte] == 0u) { view->lastSelectedByte--; }
}

static void selectionResize(View* view) {
	int tail = view->rowCount % 8;
	int bytes = view->rowCount / 8 + (tail != 0);
	/* Shrinking can remove selected rows even within the same byte. */
	if (view->selectedCount != 0 && view->lastSelectedByte >= view->rowCount / 8) {
		int boundary = view->rowCount / 8;
		for (int byte = view->lastSelectedByte; byte >= boundary && byte >= view->firstSelectedByte; byte--) {
			unsigned int keep = byte == boundary ? (1u << tail) - 1u : 0u;
			unsigned int removed = view->selection[byte] & ~keep;
			for (; removed != 0u; removed &= removed - 1u) { view->selectedCount--; }
			view->selection[byte] &= (unsigned char)keep;
		}
		trimSelection(view);
	}
	if (bytes != view->selectionBytes) {
		unsigned char* selection = realloc(view->selection, bytes == 0 ? 1u : (size_t)bytes);
		if (selection != NULL) { view->selection = selection; }
		if (bytes > view->selectionBytes) {
			if (selection == NULL) { return; }
			memset(selection + view->selectionBytes, 0, (size_t)(bytes - view->selectionBytes));
		}
		view->selectionBytes = bytes;
	}
}

static bool selected(const View* view, int row) { return row >= 0 && row < view->rowCount && row / 8 < view->selectionBytes && (view->selection[row / 8] >> (row % 8) & 1u) != 0u; }

static bool selectRow(View* view, int row, bool on) {
	int byte = row / 8;
	if (row < 0 || row >= view->rowCount || byte >= view->selectionBytes || selected(view, row) == on) { return false; }
	view->selection[byte] ^= (unsigned char)(1u << (row % 8));
	view->nextSelectedIndex = 0;
	if (on) {
		if (view->selectedCount == 0 || byte < view->firstSelectedByte) { view->firstSelectedByte = byte; }
		if (view->selectedCount == 0 || byte > view->lastSelectedByte) { view->lastSelectedByte = byte; }
		view->selectedCount++;
	} else {
		view->selectedCount--;
		trimSelection(view);
	}
	return true;
}

static void selectNone(View* view) {
	if (view->selectedCount == 0) { return; }
	memset(view->selection + view->firstSelectedByte, 0, (size_t)(view->lastSelectedByte - view->firstSelectedByte + 1));
	view->nextSelectedIndex = 0;
	view->selectedCount = 0;
}

static bool selectRange(View* view, int low, int high) {
	if (view->selectedCount == high - low + 1) {
		int at = low;
		while (at <= high && selected(view, at)) { at++; }
		if (at > high) { return false; }
	}
	selectNone(view);
	for (int at = low; at <= high; at++) { selectRow(view, at, true); }
	return true;
}

void btrcWebDomTableSetRowCount(int table, int rows) {
	View* view = viewOf(table, KIND_TABLE);
	if (view == NULL) { return; }
	view->rowCount = rows < 0 ? 0 : rows;
	selectionResize(view);
	for (int index = 0; index < view->ringSize; index++) {
		if (view->ring[index].row >= view->rowCount) {
			cellsFree(&view->ring[index]);
			view->ring[index].row = -1;
		}
	}
	if (view->anchor >= view->rowCount) { view->anchor = -1; }
	view->askedFirst = -1;
	btrcJsTableRows(table, view->rowCount);
}

void btrcWebDomTableSetCell(int table, int row, int column, const char* text, const char* symbol, bool checked) {
	View* view = viewOf(table, KIND_TABLE);
	if (view == NULL) { return; }
	int index = columnIndex(view, column);
	RowSlot* slot = index < 0 ? NULL : slotClaim(view, row);
	if (slot == NULL) { return; }
	Cell* cell = &slot->cells[index];
	if (cell->text == NULL || strcmp(cell->text, text == NULL ? "" : text) != 0) { replace(&cell->text, text == NULL ? "" : text); }
	const char* wanted = symbol != NULL && symbol[0] != '\0' ? symbol : NULL;
	if ((cell->symbol == NULL) != (wanted == NULL) || (wanted != NULL && strcmp(cell->symbol, wanted) != 0)) { replace(&cell->symbol, wanted); }
	cell->checked = checked;
	slot->stale = false;
	btrcJsTableInvalidate(table);
}

void btrcWebDomTableReloadRows(int table, int first, int count) {
	View* view = viewOf(table, KIND_TABLE);
	if (view == NULL || count <= 0) { return; }
	/* A data source change can invalidate millions of rows. Visit at most
	 * the slots that could still hold one of those rows. */
	long long end = (long long)first + count;
	if (count >= view->ringSize) {
		for (int index = 0; index < view->ringSize; index++) {
			RowSlot* slot = &view->ring[index];
			if (slot->row >= 0 && slot->row >= first && slot->row < end) { slot->stale = true; }
		}
	} else {
		for (int row = first < 0 ? 0 : first; row < end && row < view->rowCount; row++) {
			RowSlot* slot = slotOf(view, row);
			if (slot != NULL) { slot->stale = true; }
		}
	}
	view->askedFirst = -1;
	btrcWebDomTableShown(table, view->shownFirst, view->shownCount, 0);
}

void btrcWebDomTableSetOutline(int table, int row, int depth, bool expandable, bool expanded) {
	View* view = viewOf(table, KIND_TABLE);
	RowSlot* slot = view == NULL ? NULL : slotClaim(view, row);
	if (slot == NULL) { return; }
	slot->depth = depth < 0 ? 0 : depth;
	slot->expandable = expandable;
	slot->expanded = expanded;
	btrcJsTableInvalidate(table);
}

void btrcWebDomTableSetSelection(int table, int first, int count, bool extend) {
	View* view = viewOf(table, KIND_TABLE);
	if (view == NULL) { return; }
	if (!extend) { selectNone(view); view->anchor = -1; }
	for (int row = first < 0 ? 0 : first; row < (long long)first + count && row < view->rowCount; row++) { selectRow(view, row, true); }
	if (count > 0 && first >= 0 && first < view->rowCount) { view->anchor = first; }
	btrcJsTableInvalidate(table);
}

int btrcWebDomTableSelectedCount(int table) {
	View* view = viewOf(table, KIND_TABLE);
	return view == NULL ? 0 : view->selectedCount;
}

int btrcWebDomTableSelected(int table, int index) {
	View* view = viewOf(table, KIND_TABLE);
	if (view == NULL || index < 0 || index >= view->selectedCount) { return -1; }
	int first = view->firstSelectedByte * 8;
	if (view->nextSelectedIndex != 0 && index >= view->nextSelectedIndex) {
		first = view->nextSelectedRow;
		index -= view->nextSelectedIndex;
	} else {
		view->nextSelectedIndex = 0;
	}
	for (int byte = first / 8; byte <= view->lastSelectedByte; byte++) {
		if (view->selection[byte] == 0u) { continue; }
		for (int bit = byte == first / 8 ? first % 8 : 0; bit < 8; bit++) {
			if ((view->selection[byte] >> bit & 1u) == 0u) { continue; }
			view->nextSelectedIndex++;
			if (index-- == 0) {
				int row = byte * 8 + bit;
				view->nextSelectedRow = row + 1;
				return row;
			}
		}
	}
	return -1;
}

void btrcWebDomTableScrollToRow(int table, int row) {
	View* view = viewOf(table, KIND_TABLE);
	if (view != NULL && row >= 0 && row < view->rowCount) { btrcJsTableReveal(table, row); }
}

void btrcWebDomTableSetSort(int table, int column, bool ascending) {
	View* view = viewOf(table, KIND_TABLE);
	if (view == NULL || (column == view->sortColumn && ascending == view->ascending)) { return; }
	view->sortColumn = column;
	view->ascending = ascending;
	btrcJsTableSort(table, column, ascending);
}

/* Asks BTRC for the rows on screen and a screenful ahead, when one of them is missing or stale. */
BTRC_WEB_KEEPALIVE void btrcWebDomTableShown(int table, int first, int count, int direction) {
	View* view = viewOf(table, KIND_TABLE);
	if (view == NULL || view->rowCount == 0 || count <= 0) { return; }
	view->shownFirst = first;
	view->shownCount = count;
	if (direction != 0) { view->direction = direction; }
	if (count * 4 > view->ringSize) { (void)ringGrow(view, count * 4); }
	int from = view->direction < 0 ? first - count : first;
	int to = view->direction > 0 ? first + 2 * count : first + count;
	if (from < 0) { from = 0; }
	if (to > view->rowCount) { to = view->rowCount; }
	bool missing = false;
	for (int row = from; row < to && !missing; row++) {
		RowSlot* slot = slotOf(view, row);
		missing = slot == NULL || slot->stale;
	}
	if (!missing || (from == view->askedFirst && to - from == view->askedCount)) { return; }
	view->askedFirst = from;
	view->askedCount = to - from;
	push(view, BTRC_WEB_DOM_VIEW_TABLE_VISIBLE, from, to - from, 0.0, 0.0, 0, NULL);
}

/* A click selects the row alone, extends to it with Shift and adds or removes it with Ctrl or Command; a double click activates it. */
BTRC_WEB_KEEPALIVE void btrcWebDomTableClicked(int table, int row, int column, int modifiers, int clicks) {
	View* view = viewOf(table, KIND_TABLE);
	if (view == NULL || row < 0 || row >= view->rowCount) { return; }
	(void)column;
	bool changed;
	int previousAnchor = view->anchor;
	if ((modifiers & MOD_SHIFT) != 0 && view->anchor >= 0) {
		int low = view->anchor < row ? view->anchor : row;
		int high = view->anchor < row ? row : view->anchor;
		changed = selectRange(view, low, high);
	} else if ((modifiers & (MOD_CTRL | MOD_META)) != 0) {
		changed = selectRow(view, row, !selected(view, row));
		view->anchor = row;
	} else {
		changed = selectRange(view, row, row);
		view->anchor = row;
	}
	if (changed || previousAnchor != view->anchor) { btrcJsTableInvalidate(table); }
	if (changed) { push(view, BTRC_WEB_DOM_VIEW_TABLE_SELECTION, 0, 0, 0.0, 0.0, 0, NULL); }
	if (clicks >= 2) { push(view, BTRC_WEB_DOM_VIEW_TABLE_ACTIVATED, row, 0, 0.0, 0.0, 0, NULL); }
}

/* The grid's keys: the arrows, Home, End and the page keys move the selection (Shift extends it), Enter activates, Space toggles the first check box. */
BTRC_WEB_KEEPALIVE int btrcWebDomTableKey(int table, int key, int modifiers) {
	View* view = viewOf(table, KIND_TABLE);
	if (view == NULL || view->rowCount == 0) { return -2; }
	int at = view->anchor < 0 ? 0 : view->anchor;
	int page = view->shownCount > 1 ? view->shownCount - 1 : 1;
	int next;
	switch (key) {
		case KEY_UP: next = at - 1; break;
		case KEY_DOWN: next = view->anchor < 0 ? 0 : at + 1; break;
		case KEY_HOME: next = 0; break;
		case KEY_END: next = view->rowCount - 1; break;
		case KEY_PAGE_UP: next = at - page; break;
		case KEY_PAGE_DOWN: next = page >= view->rowCount - at ? view->rowCount - 1 : at + page; break;
		case KEY_RETURN:
			if (view->anchor >= 0) { push(view, BTRC_WEB_DOM_VIEW_TABLE_ACTIVATED, view->anchor, 0, 0.0, 0.0, 0, NULL); }
			return -1;
		case KEY_SPACE:
			for (int index = 0; index < view->columnCount && view->anchor >= 0; index++) {
				if ((view->columns[index].flags & TABLE_CHECK_BOX) != 0u) {
					btrcWebDomTableToggled(table, view->anchor, view->columns[index].id);
					break;
				}
			}
			return -1;
		default:
			return -2;
	}
	if (next < 0) { next = 0; }
	if (next >= view->rowCount) { next = view->rowCount - 1; }
	bool extend = (modifiers & MOD_SHIFT) != 0 && view->anchor >= 0;
	bool changed = extend ? selectRow(view, next, true) : selectRange(view, next, next);
	if (changed || view->anchor != next) { btrcJsTableInvalidate(table); }
	view->anchor = next;
	if (changed) { push(view, BTRC_WEB_DOM_VIEW_TABLE_SELECTION, 0, 0, 0.0, 0.0, 0, NULL); }
	return next;
}

BTRC_WEB_KEEPALIVE void btrcWebDomTableToggled(int table, int row, int column) {
	View* view = viewOf(table, KIND_TABLE);
	if (view == NULL || row < 0 || row >= view->rowCount) { return; }
	int index = columnIndex(view, column);
	if (index < 0 || (view->columns[index].flags & TABLE_CHECK_BOX) == 0u) { return; }
	RowSlot* slot = slotOf(view, row);
	bool now = !(slot != NULL && index < slot->cellCount && slot->cells[index].checked);
	if (slot != NULL && index < slot->cellCount) { slot->cells[index].checked = now; }
	btrcJsTableInvalidate(table);
	push(view, BTRC_WEB_DOM_VIEW_TABLE_TOGGLED, row, column, 0.0, 0.0, now ? 1 : 0, NULL);
}

void btrcWebDomTableEdited(int table, int row, int column, const char* text) {
	View* view = viewOf(table, KIND_TABLE);
	if (view == NULL || row < 0 || row >= view->rowCount) { return; }
	int index = columnIndex(view, column);
	if (index < 0 || (view->columns[index].flags & TABLE_EDITABLE) == 0u) { return; }
	push(view, BTRC_WEB_DOM_VIEW_TABLE_EDITED, row, column, 0.0, 0.0, 0, text);
}

#ifdef __EMSCRIPTEN__
/* The text the page left in the scratch buffer. */
BTRC_WEB_KEEPALIVE void btrcWebDomTableEditedFromPage(int table, int row, int column) { btrcWebDomTableEdited(table, row, column, btrcWebDomJsScratchPtr()); }
#endif

BTRC_WEB_KEEPALIVE void btrcWebDomTableExpandAsked(int table, int row) {
	View* view = viewOf(table, KIND_TABLE);
	RowSlot* slot = view == NULL ? NULL : slotOf(view, row);
	if (slot != NULL && slot->expandable) { push(view, BTRC_WEB_DOM_VIEW_TABLE_EXPANDED, row, slot->expanded ? 0 : 1, 0.0, 0.0, 0, NULL); }
}

BTRC_WEB_KEEPALIVE void btrcWebDomTableHeaderClicked(int table, int column) {
	View* view = viewOf(table, KIND_TABLE);
	int index = view == NULL ? -1 : columnIndex(view, column);
	if (index < 0 || (view->columns[index].flags & TABLE_SORTABLE) == 0u) { return; }
	bool ascending = column == view->sortColumn ? !view->ascending : true;
	push(view, BTRC_WEB_DOM_VIEW_TABLE_SORT, column, ascending ? 1 : 0, 0.0, 0.0, 0, NULL);
}

static const Cell* cellOf(int table, int row, int column) {
	View* view = viewOf(table, KIND_TABLE);
	int index = view == NULL ? -1 : columnIndex(view, column);
	RowSlot* slot = index < 0 ? NULL : slotOf(view, row);
	return slot == NULL || slot->stale || index >= slot->cellCount ? NULL : &slot->cells[index];
}

BTRC_WEB_KEEPALIVE const char* btrcWebDomTableCellText(int table, int row, int column) {
	const Cell* cell = cellOf(table, row, column);
	return cell == NULL ? NULL : cell->text;
}

BTRC_WEB_KEEPALIVE const char* btrcWebDomTableCellSymbol(int table, int row, int column) {
	const Cell* cell = cellOf(table, row, column);
	return cell == NULL ? NULL : cell->symbol;
}

/* The drawing of a cell's symbol, for the page: one pointer a symbol, so the page compares pointers. */
BTRC_WEB_KEEPALIVE const char* btrcWebDomTableCellSymbolDrawing(int table, int row, int column) { return btrcSymbolDrawing(btrcWebDomTableCellSymbol(table, row, column)); }

BTRC_WEB_KEEPALIVE bool btrcWebDomTableCellChecked(int table, int row, int column) {
	const Cell* cell = cellOf(table, row, column);
	return cell != NULL && cell->checked;
}

BTRC_WEB_KEEPALIVE bool btrcWebDomTableRowSelected(int table, int row) {
	View* view = viewOf(table, KIND_TABLE);
	return view != NULL && selected(view, row);
}

BTRC_WEB_KEEPALIVE int btrcWebDomTableAnchor(int table) {
	View* view = viewOf(table, KIND_TABLE);
	return view == NULL ? -1 : view->anchor;
}

BTRC_WEB_KEEPALIVE int btrcWebDomTableRowOutline(int table, int row) {
	View* view = viewOf(table, KIND_TABLE);
	RowSlot* slot = view == NULL ? NULL : slotOf(view, row);
	if (slot == NULL) { return 0; }
	return (slot->depth & 0xFFFF) | (slot->expandable ? 1 << 16 : 0) | (slot->expanded ? 1 << 17 : 0);
}

BTRC_WEB_KEEPALIVE const char* btrcWebDomSymbolDrawing(const char* name) { return btrcSymbolDrawing(name); }

/* ---- Popover -------------------------------------------------------- */

int btrcWebDomPopoverCreate(void) {
	btrcJsViewsInstall();
	View* view = viewNew(KIND_POPOVER);
	if (view == NULL) { return 0; }
	view->popoverWidth = 320.0;
	view->popoverHeight = 240.0;
	btrcJsPopoverCreate(view->element);
	return view->element;
}

void btrcWebDomPopoverSetSize(int popover, double width, double height) {
	View* view = viewOf(popover, KIND_POPOVER);
	if (view == NULL) { return; }
	view->popoverWidth = width > 1.0 ? width : 1.0;
	view->popoverHeight = height > 1.0 ? height : 1.0;
}

bool btrcWebDomPopoverShow(int popover, int anchor, int window, double x, double y, double width, double height, int edge) {
	View* view = viewOf(popover, KIND_POPOVER);
	if (view == NULL || (anchor <= 0 && window <= 0)) { return false; }
	/* A previous window may have closed and its element id been reused. */
	if (window > 0 && (!view->shown || view->window != window)) {
		btrcWebDomElementAppendChild(window, popover);
		view->window = window;
	}
	if (!btrcJsPopoverShow(popover, anchor, window, x, y, width, height, view->popoverWidth, view->popoverHeight, edge < 0 || edge > 3 ? 0 : edge)) { return false; }
	view->shown = true;
#ifndef __EMSCRIPTEN__
	btrcWebDomHostResized(popover, view->popoverWidth, view->popoverHeight);
#endif
	return true;
}

/* Closed by the program, it says nothing; dismissed by the person, it says so. */
void btrcWebDomPopoverClose(int popover) {
	View* view = viewOf(popover, KIND_POPOVER);
	if (view == NULL || !view->shown) { return; }
	view->shown = false;
	btrcJsPopoverHide(popover);
}

void btrcWebDomPopoverDismissed(int popover) {
	View* view = viewOf(popover, KIND_POPOVER);
	if (view == NULL || !view->shown) { return; }
	view->shown = false;
	btrcJsPopoverHide(popover);
	push(view, BTRC_WEB_DOM_VIEW_POPOVER_CLOSED, 1, 0, 0.0, 0.0, 0, NULL);
}

BTRC_WEB_KEEPALIVE void btrcWebDomPopoverClosedFromPage(int popover) { btrcWebDomPopoverDismissed(popover); }

/* ---- Dialog --------------------------------------------------------- */

int btrcWebDomDialogCreate(int window, const char* title) {
	if (window <= 0) { return 0; }
	btrcJsViewsInstall();
	View* view = viewNew(KIND_DIALOG);
	if (view == NULL) { return 0; }
	view->window = window;
	view->content = hostNew(view, 0);
	if (view->content == 0) {
		btrcWebDomViewDestroy(view->element);
		return 0;
	}
	btrcWebDomElementAppendChild(view->element, view->content);
	btrcJsDialogCreate(view->element, view->content, title == NULL ? "" : title);
	return view->element;
}

void btrcWebDomDialogSetButtons(int dialog, const char* primary, const char* secondary, const char* close, int defaultButton) {
	View* view = viewOf(dialog, KIND_DIALOG);
	if (view == NULL) { return; }
	replace(&view->buttons[1], primary);
	replace(&view->buttons[2], secondary);
	replace(&view->buttons[0], close);
	view->defaultButton = defaultButton;
	btrcJsDialogButtons(dialog, primary, secondary, close, defaultButton);
}

int btrcWebDomDialogContent(int dialog) {
	View* view = viewOf(dialog, KIND_DIALOG);
	return view == NULL ? 0 : view->content;
}

bool btrcWebDomDialogShow(int dialog) {
	View* view = viewOf(dialog, KIND_DIALOG);
	if (view == NULL || !btrcJsDialogShow(dialog, view->window)) { return false; }
	view->shown = true;
#ifndef __EMSCRIPTEN__
	btrcWebDomHostResized(view->content, 448.0, 200.0);
#endif
	return true;
}

void btrcWebDomDialogClose(int dialog) {
	View* view = viewOf(dialog, KIND_DIALOG);
	if (view == NULL || !view->shown) { return; }
	view->shown = false;
	btrcJsDialogHide(dialog);
}

BTRC_WEB_KEEPALIVE void btrcWebDomDialogAnswered(int dialog, int button) {
	View* view = viewOf(dialog, KIND_DIALOG);
	if (view == NULL || !view->shown || button < 0 || button > 2 || (button != 0 && view->buttons[button] == NULL)) { return; }
	view->shown = false;
	btrcJsDialogHide(dialog);
	push(view, BTRC_WEB_DOM_VIEW_DIALOG_CLOSED, button, 0, 0.0, 0.0, 0, NULL);
}

/* ---- Tabs ----------------------------------------------------------- */

static Tab* tabOf(View* view, int tab) {
	for (int index = 0; view != NULL && index < view->tabCount; index++) {
		if (view->tabs[index].id == tab) { return &view->tabs[index]; }
	}
	return NULL;
}

int btrcWebDomTabsCreate(int style) {
	btrcJsViewsInstall();
	View* view = viewNew(KIND_TABS);
	if (view == NULL) { return 0; }
	view->style = style == 1 ? 1 : 0;
	btrcJsTabsCreate(view->element, view->style, btrcSymbolDrawing("add"));
	return view->element;
}

static void tabsShow(View* view, int tab) {
	Tab* found = tabOf(view, tab);
	if (found == NULL || view->selectedTab == tab) { return; }
	view->selectedTab = tab;
	btrcJsTabsSelect(view->element, tab, found->host);
}

int btrcWebDomTabsInsert(int tabs, int index, int tab, const char* label, const char* symbol, bool closable) {
	View* view = viewOf(tabs, KIND_TABS);
	if (view == NULL) { return 0; }
	Tab* existing = tabOf(view, tab);
	if (existing != NULL) { return existing->host; }
	Tab* grown = realloc(view->tabs, ((size_t)view->tabCount + 1u) * sizeof *grown);
	if (grown == NULL) { return 0; }
	view->tabs = grown;
	int host = hostNew(view, tab);
	if (host == 0) { return 0; }
	int at = index < 0 ? 0 : index > view->tabCount ? view->tabCount : index;
	memmove(&grown[at + 1], &grown[at], (size_t)(view->tabCount - at) * sizeof *grown);
	grown[at] = (Tab){tab, host, closable && view->style == 0};
	view->tabCount++;
	btrcWebDomElementAppendChild(tabs, host);
	btrcJsTabsInsert(tabs, at, tab, host, label == NULL ? "" : label, btrcSymbolDrawing(symbol), btrcSymbolDrawing("close"), closable && view->style == 0, view->style == 0);
	if (view->selectedTab < 0) { tabsShow(view, tab); }
	return host;
}

void btrcWebDomTabsRemove(int tabs, int tab) {
	View* view = viewOf(tabs, KIND_TABS);
	Tab* found = tabOf(view, tab);
	if (found == NULL) { return; }
	int at = (int)(found - view->tabs);
	int host = found->host;
	memmove(&view->tabs[at], &view->tabs[at + 1], (size_t)(view->tabCount - at - 1) * sizeof *view->tabs);
	view->tabCount--;
	btrcJsTabsRemove(tabs, tab);
	hostDrop(host);
	if (view->selectedTab == tab) {
		view->selectedTab = -1;
		if (view->tabCount > 0) { tabsShow(view, view->tabs[at < view->tabCount ? at : view->tabCount - 1].id); }
	}
}

void btrcWebDomTabsSelect(int tabs, int tab) { tabsShow(viewOf(tabs, KIND_TABS), tab); }

void btrcWebDomTabsSetLabel(int tabs, int tab, const char* label) {
	if (tabOf(viewOf(tabs, KIND_TABS), tab) != NULL) { btrcJsTabsLabel(tabs, tab, label == NULL ? "" : label); }
}

void btrcWebDomTabsSetAddButton(int tabs, bool shown) {
	View* view = viewOf(tabs, KIND_TABS);
	if (view == NULL || view->addButton == shown) { return; }
	view->addButton = shown;
	btrcJsTabsAddButton(tabs, shown);
}

BTRC_WEB_KEEPALIVE void btrcWebDomTabsChose(int tabs, int tab) {
	View* view = viewOf(tabs, KIND_TABS);
	if (view == NULL || tabOf(view, tab) == NULL || view->selectedTab == tab) { return; }
	tabsShow(view, tab);
	push(view, BTRC_WEB_DOM_VIEW_TAB_SELECTED, tab, 0, 0.0, 0.0, 0, NULL);
}

BTRC_WEB_KEEPALIVE void btrcWebDomTabsCloseAsked(int tabs, int tab) {
	View* view = viewOf(tabs, KIND_TABS);
	Tab* found = tabOf(view, tab);
	if (found != NULL && found->closable) { push(view, BTRC_WEB_DOM_VIEW_TAB_CLOSE_REQUESTED, tab, 0, 0.0, 0.0, 0, NULL); }
}

BTRC_WEB_KEEPALIVE void btrcWebDomTabsMoved(int tabs, int tab, int index) {
	View* view = viewOf(tabs, KIND_TABS);
	if (view == NULL || view->style != 0 || index < 0 || index >= view->tabCount) { return; }
	Tab* found = tabOf(view, tab);
	if (found == NULL) { return; }
	int at = (int)(found - view->tabs);
	if (at == index) { return; }
	Tab moved = *found;
	if (at < index) {
		memmove(found, found + 1, (size_t)(index - at) * sizeof *found);
	} else {
		memmove(&view->tabs[index + 1], &view->tabs[index], (size_t)(at - index) * sizeof *found);
	}
	view->tabs[index] = moved;
	btrcJsTabsMove(tabs, tab, index + 1 < view->tabCount ? view->tabs[index + 1].id : -1);
	push(view, BTRC_WEB_DOM_VIEW_TAB_MOVED, tab, index, 0.0, 0.0, 0, NULL);
}

BTRC_WEB_KEEPALIVE void btrcWebDomTabsAddAsked(int tabs) {
	View* view = viewOf(tabs, KIND_TABS);
	if (view != NULL && view->addButton) { push(view, BTRC_WEB_DOM_VIEW_TAB_ADD_REQUESTED, 0, 0, 0.0, 0.0, 0, NULL); }
}

/* ---- Backdrop and destruction --------------------------------------- */

bool btrcWebDomWindowSetBackdrop(int window, int kind) {
	limitation[0] = '\0';
	if (window <= 0) {
		snprintf(limitation, sizeof limitation, "no window");
		return false;
	}
	if (kind == BACKDROP_NONE) { return true; }
	snprintf(limitation, sizeof limitation, "a web page has no window materials: the browser shows nothing of what is behind it");
	return false;
}

const char* btrcWebDomBackdropLimitation(void) { return limitation; }

void btrcWebDomViewDestroy(int element) {
	View* view = viewOf(element, 0);
	if (view == NULL) { return; }
	btrcJsViewForget(element);
	for (int index = 0; index < view->itemCount; index++) { free(view->items[index].label); }
	free(view->items);
	for (int index = 0; index < view->navCount; index++) {
		free(view->nav[index].label);
		free(view->nav[index].symbol);
	}
	free(view->nav);
	for (int index = 0; index < view->columnCount; index++) { free(view->columns[index].title); }
	free(view->columns);
	for (int index = 0; index < view->ringSize; index++) { cellsFree(&view->ring[index]); }
	free(view->ring);
	free(view->selection);
	for (int index = 0; index < 3; index++) { free(view->buttons[index]); }
	for (int index = 0; index < view->tabCount; index++) { hostDrop(view->tabs[index].host); }
	free(view->tabs);
	for (int pane = 0; pane < view->panes; pane++) { hostDrop(view->hosts[pane]); }
	hostDrop(view->content);
	memset(view, 0, sizeof *view);
	btrcWebDomElementDestroy(element);
}
