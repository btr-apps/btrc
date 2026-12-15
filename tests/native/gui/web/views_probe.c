/* The browser's half of tests/unit/python/test_ui_web_views.py: a window
 * with a toolbar, a split view whose sidebar is a navigation list, tab pages
 * and a table of 100,000 rows in the content pane, and a popover and a
 * dialog it shows when the test asks. It answers the table's requests for
 * rows as BTRC does and prints every view event it hears; when the test sets
 * window.btrcDone it exits. */
#include "WebDom.h"
#include "WebDomViews.h"

#include <emscripten.h>
#include <stdio.h>

EM_JS(int, probeFlag, (int which), {
	var names = ["btrcDone", "btrcShowPopover", "btrcShowDialog"];
	var on = window[names[which]] ? 1 : 0;
	window[names[which]] = false;
	return on;
})
EM_JS(void, probeReady, (void), { window.btrcReady = true; })

EM_JS(int, cellDisplayed, (int id), {
	return window.getComputedStyle(window.__btrcWebDom.nodes[id]).display !== "none" ? 1 : 0;
})

/* The grid can hide a button before a toolbar measures or updates it. */
static bool checkHiddenButton(int parent) {
	int button = btrcWebDomElementCreate(BTRC_WEB_DOM_ELEMENT_BUTTON, "Options");
	btrcWebDomElementAppendChild(parent, button);
	btrcWebDomElementSetGridCell(button, 0, 0, true);
	int width = 0, height = 0;
	bool measured = btrcWebDomElementButtonSize(button, &width, &height) && width > 0 && height > 0;
	btrcWebDomElementSetButtonSymbol(button, "plus", "<svg xmlns='http://www.w3.org/2000/svg' width='14' height='14'/>");
	bool hidden = !cellDisplayed(button);
	btrcWebDomElementSetButtonSymbol(button, "", "");
	hidden = hidden && !cellDisplayed(button);
	btrcWebDomElementSetGridCell(button, 0, 0, false);
	bool restored = cellDisplayed(button);
	btrcWebDomElementDestroy(button);
	return measured && hidden && restored;
}

enum { ROWS = 100000 };

static int window;
static int toolbar;
static int split;
static int content;
static int table;
static int tabs;
static int popover;
static int dialog;
static int menu;
static bool ready;
static int answered;

static void layout(double width, double height) {
	if (width <= 0.0 || height <= 0.0) { return; }
	btrcWebDomElementSetRect(tabs, 0, 0, width, 120);
	btrcWebDomElementSetRect(table, 0, 120, width, height - 120);
}

static void fill(int first, int count) {
	char text[32];
	for (int row = first; row < first + count && row < ROWS; row++) {
		snprintf(text, sizeof text, "Row %d", row);
		btrcWebDomTableSetCell(table, row, 0, text, row % 10 == 0 ? "star" : NULL, false);
		btrcWebDomTableSetCell(table, row, 1, "Done", NULL, row % 3 == 0);
	}
	answered++;
}

static void tick(void) {
	for (int kind; (kind = btrcWebDomPollEvent()) != BTRC_WEB_DOM_EVENT_NONE;) {
		if (kind == BTRC_WEB_DOM_EVENT_MENU_CHOSEN) { printf("EVENT menu %d\n", btrcWebDomEventIntData()); }
		if (kind != BTRC_WEB_DOM_EVENT_VIEW) { continue; }
		int type = btrcWebDomEventIntData();
		int data1 = btrcWebDomEventButton();
		int data2 = btrcWebDomEventKey();
		if (type == BTRC_WEB_DOM_VIEW_TABLE_VISIBLE) {
			fill(data1, data2);
			printf("EVENT visible %d %d\n", data1, data2);
			if (!ready) {
				ready = true;
				probeReady();
			}
			continue;
		}
		if (type == BTRC_WEB_DOM_VIEW_HOST_RESIZED && btrcWebDomEventTarget() == split && data1 == 1) { layout(btrcWebDomEventX(), btrcWebDomEventY()); }
		if (type == BTRC_WEB_DOM_VIEW_TAB_CLOSE_REQUESTED) { btrcWebDomTabsRemove(tabs, data1); }
		if (type == BTRC_WEB_DOM_VIEW_TABLE_SORT) { btrcWebDomTableSetSort(table, data1, data2 != 0); }
		printf("EVENT %d %d %d %d %s\n", type, data1, data2, btrcWebDomEventModifiers(), btrcWebDomEventText());
	}
	if (probeFlag(1)) { printf("popover shown %d\n", btrcWebDomPopoverShow(popover, toolbar, 0, 0, 0, 0, 0, 0)); }
	if (probeFlag(2)) { printf("dialog shown %d\n", btrcWebDomDialogShow(dialog)); }
	if (probeFlag(0)) {
		emscripten_cancel_main_loop();
		printf("selected %d first %d answered %d\n", btrcWebDomTableSelectedCount(table), btrcWebDomTableSelected(table, 0), answered);
		printf("BTRC_WEB_EXIT 0\n");
	}
}

int main(void) {
	if (!btrcWebDomInit()) {
		printf("no DOM\nBTRC_WEB_EXIT 1\n");
		return 1;
	}
	btrcWebDomSetDocumentTitle("Views");
	window = btrcWebDomElementCreate(BTRC_WEB_DOM_ELEMENT_WINDOW, "Views");
	btrcWebDomElementSetRect(window, 0, 0, btrcWebDomViewportWidth(), btrcWebDomViewportHeight());
	btrcWebDomElementMountRoot(window, true);
	if (!checkHiddenButton(window)) {
		printf("hidden grid button changed size or visibility\nBTRC_WEB_EXIT 1\n");
		return 1;
	}

	toolbar = btrcWebDomToolbarCreate(window);
	menu = btrcWebDomMenuCreate(72, false);
	btrcWebDomMenuAddItem(menu, 0, BTRC_WEB_DOM_MENU_ITEM_ACTION, 90, "Export", true, false, "", 0, "", 0);
	btrcWebDomToolbarAddButton(toolbar, 1, "Add", "add", "Add an item");
	btrcWebDomToolbarAddToggle(toolbar, 2, "Sidebar", "sidebar", false);
	btrcWebDomToolbarAddSeparator(toolbar);
	btrcWebDomToolbarAddSpace(toolbar, true);
	btrcWebDomToolbarAddSearch(toolbar, 3, "Search");
	btrcWebDomToolbarAddMenu(toolbar, 4, "More", "more", menu);

	split = btrcWebDomSplitCreate(window, 2);
	btrcWebDomSplitAddItem(split, 1, -1, "Places", NULL);
	btrcWebDomSplitAddItem(split, 10, 1, "Library", "folder");
	btrcWebDomSplitAddItem(split, 11, 1, "Recent", "clock");
	btrcWebDomSplitSelectItem(split, 10);
	content = btrcWebDomSplitPane(split, 1);

	tabs = btrcWebDomTabsCreate(0);
	btrcWebDomTabsInsert(tabs, 0, 1, "Notes", "document", true);
	btrcWebDomTabsInsert(tabs, 1, 2, "Photos", "image", true);
	btrcWebDomTabsSetAddButton(tabs, true);
	table = btrcWebDomTableCreate(false);
	btrcWebDomTableAddColumn(table, 0, "Name", 220, 2u);
	btrcWebDomTableAddColumn(table, 1, "Done", 120, 8u);
	btrcWebDomTableSetRowCount(table, ROWS);
	btrcWebDomElementAppendChild(content, tabs);
	btrcWebDomElementAppendChild(content, table);
	layout(btrcWebDomHostWidth(content), btrcWebDomHostHeight(content));

	popover = btrcWebDomPopoverCreate();
	btrcWebDomPopoverSetSize(popover, 240, 160);
	dialog = btrcWebDomDialogCreate(window, "Save changes?");
	btrcWebDomDialogSetButtons(dialog, "Save", NULL, "Cancel", 1);
	emscripten_set_main_loop(tick, 0, 0);
	return 0;
}
