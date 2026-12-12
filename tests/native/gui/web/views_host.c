/* The composite views of src/stdlib/UI/Native/Web/WebDomViews.h without a
 * browser: the state every view keeps and the events it raises, with this
 * program reporting in the page's place. */
#include "WebDom.h"
#include "WebDomViews.h"

#include <stdio.h>
#include <string.h>

static int failures;

#define CHECK(condition) \
	do { \
		if (!(condition)) { \
			printf("FAIL %s:%d %s\n", __FILE__, __LINE__, #condition); \
			failures++; \
		} \
	} while (0)

typedef struct Seen {
	int type;
	int target;
	int data1;
	int data2;
	int down;
	double x;
	char text[64];
} Seen;

static Seen take(void) {
	Seen seen = {0};
	int kind;
	while ((kind = btrcWebDomPollEvent()) != BTRC_WEB_DOM_EVENT_NONE) {
		if (kind != BTRC_WEB_DOM_EVENT_VIEW) { continue; }
		seen.type = btrcWebDomEventIntData();
		seen.target = btrcWebDomEventTarget();
		seen.data1 = btrcWebDomEventButton();
		seen.data2 = btrcWebDomEventKey();
		seen.down = btrcWebDomEventModifiers();
		seen.x = btrcWebDomEventX();
		snprintf(seen.text, sizeof seen.text, "%s", btrcWebDomEventText());
		return seen;
	}
	return seen;
}

/* Takes events until one of `type`; false when none came. */
static bool expect(int type, Seen* found) {
	for (Seen seen = take(); seen.type != 0; seen = take()) {
		if (seen.type == type) {
			if (found != NULL) { *found = seen; }
			return true;
		}
	}
	return false;
}

int main(void) {
	CHECK(btrcWebDomInit());
	/* Present and acquire timings are independent of the GPU execution ring. */
	CHECK(btrcWebTelemetryStart());
	CHECK(strstr(btrcWebTelemetrySnapshotJson(), "\"display_refresh_reported\":false,") != NULL);
	CHECK(strstr(btrcWebTelemetrySnapshotJson(), "\"vsync_budget_ms\":8.3333,") != NULL);
	btrcWebTelemetryRecordRafFrame(1000000, 12.0, 0);
	CHECK(btrcWebTelemetryDisplayRefreshHz() == 120.0);
	CHECK(strstr(btrcWebTelemetrySnapshotJson(), "\"display_refresh_reported\":false,") != NULL);
	CHECK(strstr(btrcWebTelemetrySnapshotJson(), "\"hitches_8ms\":1,\"hitches_16ms\":0,") != NULL);
	btrcWebTelemetryReset();
	btrcWebTelemetryRecordRafFrame(1000000, 8.32, 240000);
	CHECK(btrcWebTelemetryDisplayRefreshHz() == 240.0);
	CHECK(strstr(btrcWebTelemetrySnapshotJson(), "\"display_refresh_reported\":true,") != NULL);
	CHECK(strstr(btrcWebTelemetrySnapshotJson(), "\"hitches_8ms\":0,") != NULL);
	btrcWebTelemetryRecordRafFrame(9333333, 1000.0 / 120.0, 240000);
	CHECK(strstr(btrcWebTelemetrySnapshotJson(), "\"hitches_8ms\":1,") != NULL);
	btrcWebTelemetryRecordGpuAcquire(1000, false);
	btrcWebTelemetryRecordGpuPresent(1.0);
	CHECK(strstr(btrcWebTelemetrySnapshotJson(), "\"gpu_exec_samples\":0,") != NULL);
	btrcWebTelemetryRecordGpuExecution(1.25, false);
	btrcWebTelemetryRecordGpuExecution(-1.0, true);
	CHECK(strstr(btrcWebTelemetrySnapshotJson(), "\"gpu_exec_samples\":1,") != NULL);
	CHECK(btrcWebTelemetryGpuErrorCount() == 1);
	for (int index = 0; index < 2100; index++) { btrcWebTelemetryRecordGpuExecution(0.5, false); }
	const char* snapshot = btrcWebTelemetrySnapshotJson();
	CHECK(strstr(snapshot, "\"gpu_exec_samples\":2048,") != NULL);
	CHECK(strstr(snapshot, "\"gpu_exec_max_ms\":0.5000,") != NULL);
	btrcWebTelemetryReset();
	CHECK(strstr(btrcWebTelemetrySnapshotJson(), "\"hitches_8ms\":0,") != NULL);
	CHECK(strstr(btrcWebTelemetrySnapshotJson(), "\"gpu_exec_samples\":0,") != NULL);
	btrcWebTelemetryStop();
	int window = btrcWebDomElementCreate(BTRC_WEB_DOM_ELEMENT_WINDOW, "Views");
	CHECK(window > 0);
	CHECK(btrcWebDomWindowRefreshRateMillihertz(window) == 0);
	Seen seen;

	/* Toolbar. */
	int toolbar = btrcWebDomToolbarCreate(window);
	CHECK(toolbar > 0);
	CHECK(btrcWebDomToolbarCreate(window) == 0);
	btrcWebDomToolbarAddButton(toolbar, 1, "Add", "add", "Add an item");
	btrcWebDomToolbarAddToggle(toolbar, 2, "Sidebar", "sidebar", false);
	btrcWebDomToolbarAddSeparator(toolbar);
	btrcWebDomToolbarAddSearch(toolbar, 3, "Search");
	CHECK(btrcWebDomToolbarContentInset(toolbar) >= 40.0);
	btrcWebDomToolbarActivated(toolbar, 1);
	CHECK(expect(BTRC_WEB_DOM_VIEW_TOOLBAR_ITEM, &seen) && seen.data1 == 1 && seen.target == toolbar);
	btrcWebDomToolbarActivated(toolbar, 2);
	CHECK(expect(BTRC_WEB_DOM_VIEW_TOOLBAR_TOGGLE, &seen) && seen.data1 == 2 && seen.data2 == 1);
	btrcWebDomToolbarSetItemEnabled(toolbar, 1, false);
	btrcWebDomToolbarActivated(toolbar, 1);
	CHECK(take().type == 0);
	btrcWebDomToolbarSearched(toolbar, 3, "caf\xc3\xa9");
	CHECK(expect(BTRC_WEB_DOM_VIEW_TOOLBAR_SEARCH, &seen) && strcmp(seen.text, "caf\xc3\xa9") == 0);

	/* Split: side by side when wide, an overlay when narrow. */
	int split = btrcWebDomSplitCreate(window, 3);
	CHECK(split > 0 && btrcWebDomSplitPane(split, 0) > 0 && btrcWebDomSplitPane(split, 2) > 0 && btrcWebDomSplitPane(split, 3) == 0);
	btrcWebDomSplitResized(split, 1200.0);
	CHECK(!btrcWebDomSplitCollapsed(split, 0) && btrcWebDomSplitWidth(split, 0) == 280.0 && btrcWebDomSplitWidth(split, 2) == 300.0);
	CHECK(btrcWebDomSplitWidth(split, 1) == 620.0);
	CHECK(expect(BTRC_WEB_DOM_VIEW_SPLIT_RESIZED, &seen) && seen.target == split);
	btrcWebDomSplitDragged(split, 0, 330.0);
	CHECK(btrcWebDomSplitWidth(split, 0) == 330.0 && btrcWebDomSplitWidth(split, 1) == 570.0);
	btrcWebDomSplitDragged(split, 0, 9000.0);
	CHECK(btrcWebDomSplitWidth(split, 0) == 400.0);
	btrcWebDomSplitResized(split, 760.0);
	CHECK(btrcWebDomSplitWidth(split, 0) == 200.0 && btrcWebDomSplitWidth(split, 1) == 320.0 && btrcWebDomSplitWidth(split, 2) == 240.0);
	(void)take();
	while (take().type != 0) {}
	btrcWebDomSplitResized(split, 600.0);
	CHECK(btrcWebDomSplitCollapsed(split, 0) && btrcWebDomSplitCollapsed(split, 2) && btrcWebDomSplitWidth(split, 1) == 600.0);
	CHECK(expect(BTRC_WEB_DOM_VIEW_SPLIT_COLLAPSED, &seen) && seen.data2 == 1);
	while (take().type != 0) {}
	btrcWebDomSplitAddItem(split, 1, -1, "Places", NULL);
	btrcWebDomSplitAddItem(split, 10, 1, "Library \"main\"", "folder");
	btrcWebDomSplitToggled(split, 0, false);
	CHECK(expect(BTRC_WEB_DOM_VIEW_SPLIT_COLLAPSED, &seen) && seen.data1 == 0 && seen.data2 == 0);
	btrcWebDomSplitChose(split, 10);
	CHECK(expect(BTRC_WEB_DOM_VIEW_SPLIT_ITEM, &seen) && seen.data1 == 10);
	CHECK(btrcWebDomSplitCollapsed(split, 0));
	/* A person closed the sidebar. Only the automatically folded inspector reopens. */
	btrcWebDomSplitResized(split, 1200.0);
	CHECK(btrcWebDomSplitCollapsed(split, 0) && !btrcWebDomSplitCollapsed(split, 2));
	while (take().type != 0) {}
	btrcWebDomSplitSetWidths(split, 1, 800.0, 800.0, 900.0);
	CHECK(btrcWebDomSplitCollapsed(split, 2));
	btrcWebDomSplitSetWidths(split, 1, 320.0, 320.0, 900.0);
	CHECK(!btrcWebDomSplitCollapsed(split, 2));
	for (Seen event = take(); event.type != 0; event = take()) { CHECK(event.type == BTRC_WEB_DOM_VIEW_HOST_RESIZED); }

	/* Table: rows asked for by range, kept in a ring, selection by click and key. */
	int table = btrcWebDomTableCreate(false);
	CHECK(table > 0);
	btrcWebDomTableAddColumn(table, 0, "Name", 200.0, 2u);
	btrcWebDomTableAddColumn(table, 1, "Done", 80.0, 8u);
	btrcWebDomTableSetRowCount(table, 10000000);
	btrcWebDomTableShown(table, 0, 20, 0);
	CHECK(expect(BTRC_WEB_DOM_VIEW_TABLE_VISIBLE, &seen) && seen.data1 == 0 && seen.data2 == 20);
	char text[32];
	for (int row = 0; row < 20; row++) {
		snprintf(text, sizeof text, "Row %d", row);
		btrcWebDomTableSetCell(table, row, 0, text, row == 0 ? "star" : NULL, false);
		btrcWebDomTableSetCell(table, row, 1, "", NULL, row % 2 == 0);
	}
	CHECK(btrcWebDomTableCellText(table, 7, 0) != NULL && strcmp(btrcWebDomTableCellText(table, 7, 0), "Row 7") == 0);
	CHECK(btrcWebDomTableCellChecked(table, 4, 1) && !btrcWebDomTableCellChecked(table, 5, 1));
	CHECK(btrcWebDomTableCellSymbol(table, 0, 0) != NULL && btrcWebDomTableCellSymbol(table, 1, 0) == NULL);
	btrcWebDomTableShown(table, 0, 20, 0);
	CHECK(take().type == 0);
	/* A scroll far down asks for the new rows and a screen ahead; far rows' cells are let go. */
	btrcWebDomTableShown(table, 5000000, 20, 1);
	CHECK(expect(BTRC_WEB_DOM_VIEW_TABLE_VISIBLE, &seen) && seen.data1 == 5000000 && seen.data2 == 40);
	btrcWebDomTableSetCell(table, 5000000, 0, "Far", NULL, false);
	btrcWebDomTableSetCell(table, 7, 0, "Ignored", NULL, false);
	/* Row 7 is too far from the screen to take cells; its slot keeps what it had until a nearer row takes it. */
	CHECK(btrcWebDomTableCellText(table, 5000000, 0) != NULL && strcmp(btrcWebDomTableCellText(table, 7, 0), "Row 7") == 0);
	btrcWebDomTableReloadRows(table, 5000000, 1);
	CHECK(btrcWebDomTableCellText(table, 5000000, 0) == NULL);
	CHECK(expect(BTRC_WEB_DOM_VIEW_TABLE_VISIBLE, NULL));
	btrcWebDomTableClicked(table, 5000003, 0, 0, 1);
	CHECK(expect(BTRC_WEB_DOM_VIEW_TABLE_SELECTION, NULL) && take().type == 0);
	/* A repeated click activates without reporting a second selection change. */
	btrcWebDomTableClicked(table, 5000003, 0, 0, 2);
	seen = take();
	CHECK(seen.type == BTRC_WEB_DOM_VIEW_TABLE_ACTIVATED && seen.data1 == 5000003 && take().type == 0);
	btrcWebDomTableClicked(table, 5000005, 0, 1, 1);
	CHECK(btrcWebDomTableSelectedCount(table) == 3 && btrcWebDomTableSelected(table, 0) == 5000003 && btrcWebDomTableSelected(table, 2) == 5000005 && btrcWebDomTableSelected(table, 3) == -1);
	btrcWebDomTableClicked(table, 5000004, 0, 2, 1);
	CHECK(btrcWebDomTableSelectedCount(table) == 2 && !btrcWebDomTableRowSelected(table, 5000004));
	btrcWebDomTableClicked(table, 5000001, 0, 0, 2);
	CHECK(expect(BTRC_WEB_DOM_VIEW_TABLE_ACTIVATED, &seen) && seen.data1 == 5000001);
	CHECK(btrcWebDomTableKey(table, 40, 0) == 5000002 && btrcWebDomTableSelected(table, 0) == 5000002 && btrcWebDomTableSelectedCount(table) == 1);
	CHECK(btrcWebDomTableKey(table, 13, 0) == -1 && expect(BTRC_WEB_DOM_VIEW_TABLE_ACTIVATED, &seen) && seen.data1 == 5000002);
	CHECK(btrcWebDomTableKey(table, 65, 0) == -2);
	btrcWebDomTableToggled(table, 5000000, 1);
	CHECK(expect(BTRC_WEB_DOM_VIEW_TABLE_TOGGLED, &seen) && seen.data1 == 5000000 && seen.data2 == 1 && seen.down == 1);
	btrcWebDomTableHeaderClicked(table, 0);
	CHECK(expect(BTRC_WEB_DOM_VIEW_TABLE_SORT, &seen) && seen.data1 == 0 && seen.data2 == 1);
	btrcWebDomTableSetSort(table, 0, true);
	btrcWebDomTableHeaderClicked(table, 0);
	CHECK(expect(BTRC_WEB_DOM_VIEW_TABLE_SORT, &seen) && seen.data2 == 0);
	btrcWebDomTableHeaderClicked(table, 1);
	CHECK(take().type == 0);
	btrcWebDomTableSetSelection(table, 0, 0, false);
	CHECK(btrcWebDomTableSelectedCount(table) == 0);
	CHECK(btrcWebDomTableKey(table, 13, 0) == -1 && take().type == 0);
	/* A long selection near the end must enumerate in order without
	 * restarting the scan at the first byte for each selected row. */
	btrcWebDomTableSetSelection(table, 9900000, 100000, false);
	CHECK(btrcWebDomTableSelectedCount(table) == 100000);
	for (int index = 0; index < 100000; index++) {
		CHECK(btrcWebDomTableSelected(table, index) == 9900000 + index);
	}
	CHECK(btrcWebDomTableSelected(table, 17) == 9900017);
	CHECK(btrcWebDomTableSelected(table, 3) == 9900003);
	btrcWebDomTableSetSelection(table, 2, 1, true);
	CHECK(btrcWebDomTableSelected(table, 4) == 9900003);
	CHECK(btrcWebDomTableSelected(table, 0) == 2);
	btrcWebDomTableClicked(table, 2, 0, 2, 1);
	CHECK(btrcWebDomTableSelected(table, 1) == 9900001);
	CHECK(expect(BTRC_WEB_DOM_VIEW_TABLE_SELECTION, NULL) && take().type == 0);
	btrcWebDomTableSetCell(table, 5000000, 0, "Renamed", NULL, false);
	btrcWebDomTableReloadRows(table, 0, 10000000);
	CHECK(btrcWebDomTableCellText(table, 5000000, 0) == NULL && btrcWebDomTableCellText(table, 7, 0) == NULL);
	CHECK(expect(BTRC_WEB_DOM_VIEW_TABLE_VISIBLE, NULL));
	btrcWebDomTableSetRowCount(table, 3);
	CHECK(btrcWebDomTableCellText(table, 5000000, 0) == NULL);
	CHECK(btrcWebDomTableSelectedCount(table) == 0 && btrcWebDomTableSelected(table, 0) == -1);
	btrcWebDomTableSetSelection(table, 1, 2, false);
	btrcWebDomTableSetRowCount(table, 2);
	CHECK(btrcWebDomTableSelectedCount(table) == 1 && btrcWebDomTableSelected(table, 0) == 1);
	btrcWebDomTableSetRowCount(table, 3);
	CHECK(!btrcWebDomTableRowSelected(table, 2));
	btrcWebDomTableSetRowCount(table, 24);
	btrcWebDomTableSetSelection(table, 6, 12, false);
	btrcWebDomTableSetRowCount(table, 9);
	CHECK(btrcWebDomTableSelectedCount(table) == 3 && btrcWebDomTableSelected(table, 2) == 8);
	btrcWebDomTableSetRowCount(table, 8);
	CHECK(btrcWebDomTableSelectedCount(table) == 2 && btrcWebDomTableSelected(table, 1) == 7);
	btrcWebDomTableSetRowCount(table, 3);
	btrcWebDomTableToggled(table, 3, 1);
	CHECK(take().type == 0);

	/* Outline. */
	int outline = btrcWebDomTableCreate(true);
	btrcWebDomTableAddColumn(outline, 0, "Name", 200.0, 4u);
	btrcWebDomTableSetRowCount(outline, 10);
	btrcWebDomTableShown(outline, 0, 10, 0);
	btrcWebDomTableSetOutline(outline, 0, 0, true, false);
	btrcWebDomTableSetOutline(outline, 1, 2, false, false);
	CHECK(btrcWebDomTableRowOutline(outline, 0) == 1 << 16 && btrcWebDomTableRowOutline(outline, 1) == 2);
	while (take().type != 0) {}
	btrcWebDomTableExpandAsked(outline, 0);
	CHECK(expect(BTRC_WEB_DOM_VIEW_TABLE_EXPANDED, &seen) && seen.data1 == 0 && seen.data2 == 1);
	btrcWebDomTableExpandAsked(outline, 1);
	CHECK(take().type == 0);
	btrcWebDomTableEdited(outline, 1, 0, "Renamed");
	CHECK(expect(BTRC_WEB_DOM_VIEW_TABLE_EDITED, &seen) && seen.data1 == 1 && strcmp(seen.text, "Renamed") == 0);
	btrcWebDomTableEdited(outline, 10, 0, "Removed");
	CHECK(take().type == 0);

	/* Popover: a person's dismissal is reported, the program's close is not. */
	int popover = btrcWebDomPopoverCreate();
	btrcWebDomPopoverSetSize(popover, 200, 120);
	CHECK(btrcWebDomPopoverShow(popover, table, 0, 0, 0, 0, 0, 0));
	CHECK(expect(BTRC_WEB_DOM_VIEW_HOST_RESIZED, &seen) && seen.target == popover && seen.x == 200.0);
	btrcWebDomPopoverDismissed(popover);
	CHECK(expect(BTRC_WEB_DOM_VIEW_POPOVER_CLOSED, &seen) && seen.data1 == 1);
	CHECK(btrcWebDomPopoverShow(popover, 0, window, 10, 10, 20, 20, 3));
	btrcWebDomPopoverClose(popover);
	/* A window can lose its children before its id is reused. */
	btrcWebDomElementRemoveChild(window, popover);
	int children = btrcWebDomElementChildCount(window);
	CHECK(btrcWebDomPopoverShow(popover, 0, window, 10, 10, 20, 20, 3));
	CHECK(btrcWebDomElementChildCount(window) == children + 1);
	btrcWebDomPopoverClose(popover);
	btrcWebDomPopoverDismissed(popover);
	while ((seen = take()).type != 0) { CHECK(seen.type != BTRC_WEB_DOM_VIEW_POPOVER_CLOSED); }
	CHECK(!btrcWebDomPopoverShow(popover, 0, 0, 0, 0, 0, 0, 0));

	/* Dialog. */
	int dialog = btrcWebDomDialogCreate(window, "Save?");
	CHECK(dialog > 0 && btrcWebDomDialogContent(dialog) > 0);
	btrcWebDomDialogSetButtons(dialog, "Save", NULL, "Cancel", 1);
	CHECK(btrcWebDomDialogShow(dialog));
	btrcWebDomDialogAnswered(dialog, 2);
	CHECK(take().type == BTRC_WEB_DOM_VIEW_HOST_RESIZED && take().type == 0);
	btrcWebDomDialogAnswered(dialog, 1);
	CHECK(expect(BTRC_WEB_DOM_VIEW_DIALOG_CLOSED, &seen) && seen.data1 == 1);
	btrcWebDomDialogAnswered(dialog, 0);
	CHECK(take().type == 0);
	CHECK(btrcWebDomDialogShow(dialog));
	btrcWebDomDialogAnswered(dialog, 0);
	CHECK(expect(BTRC_WEB_DOM_VIEW_DIALOG_CLOSED, &seen) && seen.data1 == 0);

	/* Tabs. */
	int tabs = btrcWebDomTabsCreate(0);
	int first = btrcWebDomTabsInsert(tabs, 0, 1, "Notes", "document", true);
	int second = btrcWebDomTabsInsert(tabs, 1, 2, "Photos", NULL, true);
	CHECK(first > 0 && second > 0 && first != second && btrcWebDomTabsInsert(tabs, 0, 1, "Again", NULL, true) == first);
	btrcWebDomTabsChose(tabs, 2);
	CHECK(expect(BTRC_WEB_DOM_VIEW_TAB_SELECTED, &seen) && seen.data1 == 2);
	btrcWebDomTabsChose(tabs, 2);
	CHECK(take().type == 0);
	btrcWebDomTabsCloseAsked(tabs, 1);
	CHECK(expect(BTRC_WEB_DOM_VIEW_TAB_CLOSE_REQUESTED, &seen) && seen.data1 == 1);
	CHECK(btrcWebDomTabsInsert(tabs, 2, 3, "Drafts", NULL, true) > 0);
	btrcWebDomTabsMoved(tabs, 2, 1);
	btrcWebDomTabsMoved(tabs, 2, -1);
	btrcWebDomTabsMoved(tabs, 2, 3);
	btrcWebDomTabsMoved(tabs, 4, 0);
	CHECK(take().type == 0);
	btrcWebDomTabsMoved(tabs, 2, 0);
	CHECK(expect(BTRC_WEB_DOM_VIEW_TAB_MOVED, &seen) && seen.data1 == 2 && seen.data2 == 0);
	btrcWebDomTabsAddAsked(tabs);
	CHECK(take().type == 0);
	btrcWebDomTabsSetAddButton(tabs, true);
	btrcWebDomTabsAddAsked(tabs);
	CHECK(expect(BTRC_WEB_DOM_VIEW_TAB_ADD_REQUESTED, NULL));
	btrcWebDomTabsRemove(tabs, 2);
	/* Notes follows Photos in the new order. Selecting it again is silent. */
	btrcWebDomTabsChose(tabs, 1);
	CHECK(take().type == 0);
	btrcWebDomTabsMoved(tabs, 1, 1);
	CHECK(expect(BTRC_WEB_DOM_VIEW_TAB_MOVED, &seen) && seen.data1 == 1 && seen.data2 == 1);
	btrcWebDomHostResized(first, 300.0, 200.0);
	CHECK(expect(BTRC_WEB_DOM_VIEW_HOST_RESIZED, &seen) && seen.target == tabs && seen.data1 == 1);
	int pages = btrcWebDomTabsCreate(1);
	btrcWebDomTabsInsert(pages, 0, 5, "General", NULL, true);
	btrcWebDomTabsInsert(pages, 1, 6, "Settings", NULL, true);
	btrcWebDomTabsMoved(pages, 5, 1);
	btrcWebDomTabsCloseAsked(pages, 5);
	CHECK(take().type == 0);

	/* Backdrops: a page has none but no backdrop. */
	CHECK(btrcWebDomWindowSetBackdrop(window, 0));
	CHECK(!btrcWebDomWindowSetBackdrop(window, 1) && btrcWebDomBackdropLimitation()[0] != '\0');

	btrcWebDomViewDestroy(pages);
	btrcWebDomViewDestroy(tabs);
	btrcWebDomViewDestroy(dialog);
	btrcWebDomViewDestroy(popover);
	btrcWebDomViewDestroy(outline);
	btrcWebDomViewDestroy(table);
	btrcWebDomViewDestroy(split);
	btrcWebDomViewDestroy(toolbar);
	CHECK(btrcWebDomToolbarCreate(window) > 0);
	btrcWebDomShutdown();
	if (failures != 0) { return 1; }
	puts("PASS web composite views");
	return 0;
}
