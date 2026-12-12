/* The composite views of Shim/ShimViews.h on an Android device: a toolbar,
 * a split view with a navigation sidebar, a table of 100,000 rows that BTRC
 * fills as the table asks, tab pages, a popover and a content dialog.
 * CompositeTouches.java touches them as a person does; this program answers
 * as BTRC would and checks the events that come back. */
#include "Android/AndroidShimPrivate.h"
#include "Shim/Menu.h"
#include "Shim/ShimSelection.h"
#include "Shim/ShimViews.h"

#include <stdio.h>

enum { ROWS = 100000, TOOLBAR_ADD = 1, TOOLBAR_SIDEBAR = 2, TOOLBAR_SEARCH = 3, TOOLBAR_MORE = 4, NAV_LIBRARY = 10, NAV_RECENT = 11, NAV_SHARED = 12 };

static BtrcShimControl* table;
static BtrcShimControl* tabs;
static BtrcShimControl* content;
static int visibleAsks;
static int cellsSet;
static double contentWidth;
static double contentHeight;

/* BTRC's answer to TABLE_VISIBLE: the rows' cells, set by index. */
static void fill(int first, int count) {
	visibleAsks++;
	char text[32];
	for (int row = first; row < first + count && row < ROWS; row++) {
		snprintf(text, sizeof text, "Row %d", row);
		btrcShimTableSetCell(table, row, 0, text, row % 10 == 0 ? "star" : NULL, false);
		btrcShimTableSetCell(table, row, 1, "Done", NULL, row % 3 == 0);
		cellsSet += 2;
	}
}

/* Lays the tabs and the table out in the content pane, as BTRC places controls. */
static void layout(void) {
	if (contentWidth <= 0.0 || contentHeight <= 0.0) { return; }
	double tabsHeight = 160.0;
	btrcShimHostBeginPlacement(content);
	btrcShimHostPlace(content, tabs, 0, 0, contentWidth, tabsHeight, 0, 0, contentWidth, tabsHeight);
	btrcShimHostPlace(content, table, 0, tabsHeight, contentWidth, contentHeight - tabsHeight, 0, tabsHeight, contentWidth, contentHeight - tabsHeight);
	btrcShimHostEndPlacement(content);
}

/* Reads events until one of `type` with `data1` (any when negative) arrives,
 * answering the table and the layout meanwhile. */
static bool await(unsigned int type, int data1, int data2, int milliseconds, BtrcShimEvent* found) {
	unsigned long long deadline = btrcShimTicksNS() + (unsigned long long)milliseconds * 1000000ULL;
	BtrcShimEvent event;
	while (btrcShimTicksNS() < deadline) {
		if (!btrcShimWaitEvent(&event, 20)) { continue; }
		if (event.type == BTRC_SHIM_EVENT_TABLE_VISIBLE) { fill(event.data1, event.data2); }
		if (event.type == BTRC_SHIM_EVENT_HOST_RESIZED && event.control == 300 && event.data1 == 1) {
			contentWidth = event.x;
			contentHeight = event.y;
			layout();
		}
		if (type != 0u && event.type == type && (data1 < 0 || event.data1 == data1) && (data2 < 0 || event.data2 == data2)) {
			if (found != NULL) { *found = event; }
			return true;
		}
	}
	return type == 0u;
}

static jclass touches;
static jmethodID stepMethod;
static jintArray handleArray;

/* One step of CompositeTouches.java; false, with what it said, when it failed. */
static bool step(int number) {
	JNIEnv* env = btrcAndroidEnv();
	jstring problem = (*env)->CallStaticObjectMethod(env, touches, stepMethod, (jint)number, handleArray);
	if (btrcAndroidFailed(env)) {
		printf("step %d threw\n", number);
		return false;
	}
	if (problem == NULL) { return true; }
	const char* text = (*env)->GetStringUTFChars(env, problem, NULL);
	printf("step %d: %s\n", number, text == NULL ? "?" : text);
	if (text != NULL) { (*env)->ReleaseStringUTFChars(env, problem, text); }
	(*env)->DeleteLocalRef(env, problem);
	return false;
}

#define EXPECT(condition, message) \
	do { \
		if (!(condition)) { \
			printf("FAIL %s\n", message); \
			return 10; \
		} \
	} while (0)

int main(int argc, char** argv) {
	(void)argc;
	(void)argv;
	if (!btrcShimInit()) { return 1; }
	EXPECT(btrcShimToolkitUse("android"), "the android toolkit");
	const char* families[] = {"host", "toolbar", "split", "table", "popover", "dialog", "tabs", "backdrop"};
	for (size_t index = 0; index < sizeof families / sizeof families[0]; index++) { EXPECT(btrcShimToolkitHas(families[index]), families[index]); }
	BtrcShimWindow* window = btrcShimWindowCreate("Composites", 400, 700);
	EXPECT(window != NULL, "a window");
	btrcShimWindowShow(window);

	BtrcShimControl* toolbar = btrcShimToolbarCreate(window, 100);
	EXPECT(toolbar != NULL, "a toolbar");
	EXPECT(btrcShimToolbarCreate(window, 101) == NULL, "one toolbar a window");
	BtrcShimMenu* more = btrcShimMenuCreate(72, false);
	EXPECT(more != NULL && btrcShimMenuAdd(more, 0, BTRC_MENU_ACTION, 90, "Export", true, false, "", 0, ""), "a menu");
	btrcShimToolbarAddButton(toolbar, TOOLBAR_ADD, "Add", "add", "Add an item");
	btrcShimToolbarAddToggle(toolbar, TOOLBAR_SIDEBAR, "Sidebar", "sidebar", false);
	btrcShimToolbarAddSeparator(toolbar);
	btrcShimToolbarAddSearch(toolbar, TOOLBAR_SEARCH, "Search");
	btrcShimToolbarAddMenu(toolbar, TOOLBAR_MORE, "More", "more", more);
	btrcShimToolbarSetItemLabel(toolbar, TOOLBAR_ADD, "Add");
	double inset = btrcShimToolbarContentInset(toolbar);
	EXPECT(inset >= 48.0, "a toolbar at least 48 points tall");

	BtrcShimControl* split = btrcShimSplitCreate(window, 300, 2);
	EXPECT(split != NULL, "a split view");
	BtrcShimControl* sidebar = btrcShimSplitPane(split, 0);
	content = btrcShimSplitPane(split, 1);
	EXPECT(sidebar != NULL && content != NULL && btrcShimSplitPane(split, 2) == NULL, "two panes");
	EXPECT(btrcShimSplitPane(split, 1) == content, "the same host for the same pane");
	btrcShimSplitSetWidths(split, 0, 240, 280, 360);
	btrcShimSplitAddItem(split, 1, -1, "Places", NULL);
	btrcShimSplitAddItem(split, NAV_LIBRARY, 1, "Library", "folder");
	btrcShimSplitAddItem(split, NAV_RECENT, 1, "Recent", "clock");
	btrcShimSplitAddItem(split, NAV_SHARED, 1, "Shared", "share");
	btrcShimSplitSelectItem(split, NAV_LIBRARY);

	table = btrcShimTableCreate(400, false);
	EXPECT(table != NULL, "a table");
	btrcShimTableAddColumn(table, 0, "Name", 220, BTRC_SHIM_TABLE_SORTABLE | BTRC_SHIM_TABLE_RESIZABLE);
	btrcShimTableAddColumn(table, 1, "Done", 120, BTRC_SHIM_TABLE_CHECK_BOX);
	btrcShimTableSetRowCount(table, ROWS);
	btrcShimTableSetSort(table, 0, true);

	tabs = btrcShimTabsCreate(500, BTRC_SHIM_TABS_DOCUMENTS);
	EXPECT(tabs != NULL, "a tab view");
	BtrcShimControl* first = btrcShimTabsInsert(tabs, 0, 1, "Notes", "document", true);
	BtrcShimControl* second = btrcShimTabsInsert(tabs, 1, 2, "Photos", "image", true);
	EXPECT(first != NULL && second != NULL && first != second, "two tab pages");
	btrcShimTabsSetAddButton(tabs, true);
	btrcShimTabsSetLabel(tabs, 2, "Pictures");

	/* The first layout, and the first screen of rows. */
	EXPECT(await(BTRC_SHIM_EVENT_HOST_RESIZED, 1, -1, 5000, NULL) || contentWidth > 0.0, "the content pane's size");
	EXPECT(await(BTRC_SHIM_EVENT_TABLE_VISIBLE, -1, -1, 5000, NULL), "the table asking for its rows");
	(void)await(0u, 0, 0, 600, NULL);
	EXPECT(btrcShimHostWidth(content) > 0.0 && btrcShimHostHeight(content) > 0.0, "the content host's size");
	/* On a phone the panes do not fit side by side: the sidebar starts folded away. */
	bool overlay = btrcShimSplitCollapsed(split, 0);

	BtrcShimControl* popover = btrcShimPopoverCreate(600);
	BtrcShimControl* dialog = btrcShimDialogCreate(window, 700, "Save changes?");
	EXPECT(popover != NULL && dialog != NULL, "a popover and a dialog");
	btrcShimDialogSetButtons(dialog, "Save", NULL, "Cancel", BTRC_SHIM_DIALOG_PRIMARY);
	EXPECT(btrcShimDialogContent(dialog) != NULL, "the dialog's content host");

	JNIEnv* env = btrcAndroidEnv();
	touches = (*env)->FindClass(env, "dev/btrc/shim/CompositeTouches");
	stepMethod = touches == NULL ? NULL : (*env)->GetStaticMethodID(env, touches, "step", "(I[I)Ljava/lang/String;");
	jmethodID reportMethod = touches == NULL ? NULL : (*env)->GetStaticMethodID(env, touches, "report", "()Ljava/lang/String;");
	EXPECT(stepMethod != NULL && reportMethod != NULL && !btrcAndroidFailed(env), "the touch driver");
	jint handles[6] = {
		btrcAndroidControlHandle(toolbar), btrcAndroidControlHandle(split), btrcAndroidControlHandle(table),
		btrcAndroidControlHandle(tabs), btrcAndroidControlHandle(popover), btrcAndroidControlHandle(dialog),
	};
	handleArray = (*env)->NewIntArray(env, 6);
	(*env)->SetIntArrayRegion(env, handleArray, 0, 6, handles);
	handleArray = (*env)->NewGlobalRef(env, handleArray);

	BtrcShimEvent event;
	EXPECT(step(0), "the views as the framework shows them");
	EXPECT(step(1) && await(BTRC_SHIM_EVENT_TOOLBAR_ITEM, TOOLBAR_ADD, -1, 3000, &event) && event.control == 100, "a tap on the toolbar's Add button");
	EXPECT(step(2) && await(BTRC_SHIM_EVENT_TOOLBAR_TOGGLE, TOOLBAR_SIDEBAR, 1, 3000, NULL), "a tap on the sidebar toggle");
	EXPECT(step(3) && await(BTRC_SHIM_EVENT_TABLE_SELECTION, -1, -1, 3000, NULL), "a tap on row 3 selecting it");
	EXPECT(await(BTRC_SHIM_EVENT_TABLE_ACTIVATED, 3, -1, 3000, NULL), "a tap on row 3 activating it");
	EXPECT(btrcShimTableSelectedCount(table) == 1 && btrcShimTableSelected(table, 0) == 3 && btrcShimTableSelected(table, 1) == -1, "row 3 alone selected");
	EXPECT(step(4) && await(BTRC_SHIM_EVENT_TABLE_TOGGLED, 1, 1, 3000, &event) && event.down == 1, "a tap on row 1's check box");
	if (overlay) {
		EXPECT(step(5) && await(BTRC_SHIM_EVENT_SPLIT_COLLAPSED, 0, 0, 3000, NULL), "an edge swipe opening the sidebar");
		EXPECT(!btrcShimSplitCollapsed(split, 0), "the sidebar open");
	} else {
		btrcShimSplitSetCollapsed(split, 0, false);
	}
	(void)await(0u, 0, 0, 500, NULL);
	EXPECT(step(6) && await(BTRC_SHIM_EVENT_SPLIT_ITEM, -1, -1, 3000, &event) && (event.data1 == NAV_LIBRARY || event.data1 == NAV_RECENT || event.data1 == NAV_SHARED), "a tap on a navigation item");
	if (overlay) { EXPECT(await(BTRC_SHIM_EVENT_SPLIT_COLLAPSED, 0, 1, 3000, NULL), "the sidebar folding away after a choice"); }
	(void)await(0u, 0, 0, 500, NULL);
	EXPECT(step(7) && await(BTRC_SHIM_EVENT_TAB_SELECTED, 2, -1, 3000, NULL), "a tap on tab 2");
	EXPECT(step(8) && await(BTRC_SHIM_EVENT_TAB_CLOSE_REQUESTED, 1, -1, 3000, NULL), "a tap on tab 1's close button");
	btrcShimTabsRemove(tabs, 1);
	EXPECT(step(9) && await(BTRC_SHIM_EVENT_TAB_ADD_REQUESTED, -1, -1, 3000, NULL), "a tap on the add tab button");

	btrcShimPopoverSetSize(popover, 260, 180);
	EXPECT(btrcShimPopoverShow(popover, table, NULL, 0, 0, 0, 0, BTRC_SHIM_EDGE_BOTTOM), "the popover shown from the table");
	(void)await(0u, 0, 0, 400, NULL);
	EXPECT(step(10) && await(BTRC_SHIM_EVENT_POPOVER_CLOSED, 1, -1, 3000, NULL), "a touch outside dismissing the popover");
	EXPECT(btrcShimPopoverShow(popover, NULL, window, 20, 20, 40, 40, BTRC_SHIM_EDGE_TRAILING), "the popover shown from a rectangle");
	btrcShimPopoverClose(popover);
	EXPECT(!await(BTRC_SHIM_EVENT_POPOVER_CLOSED, -1, -1, 400, NULL), "no event for a popover the program closed");

	EXPECT(btrcShimDialogShow(dialog), "the dialog shown");
	(void)await(0u, 0, 0, 400, NULL);
	EXPECT(step(11) && await(BTRC_SHIM_EVENT_DIALOG_CLOSED, BTRC_SHIM_DIALOG_PRIMARY, -1, 3000, NULL), "a tap on the dialog's Save button");

	bool backdrop = btrcShimWindowSetBackdrop(window, BTRC_SHIM_BACKDROP_BASE);
	EXPECT(backdrop || btrcShimBackdropLimitation()[0] != '\0', "a backdrop, or why not");
	printf("backdrop base: %s%s\n", backdrop ? "yes" : "no, ", backdrop ? "" : btrcShimBackdropLimitation());
	EXPECT(btrcShimWindowSetBackdrop(window, BTRC_SHIM_BACKDROP_NONE), "no backdrop");

	int asksBefore = visibleAsks;
	EXPECT(step(12), "a fling of the table");
	(void)await(0u, 0, 0, 2500, NULL);
	EXPECT(visibleAsks > asksBefore, "the table asking for rows as it scrolls");
	EXPECT(step(13), "the rows bound by index after the fling");
	jstring report = (*env)->CallStaticObjectMethod(env, touches, reportMethod);
	const char* text = report == NULL || btrcAndroidFailed(env) ? NULL : (*env)->GetStringUTFChars(env, report, NULL);
	printf("REPORT fling %s asks=%d cells=%d\n", text == NULL ? "?" : text, visibleAsks, cellsSet);
	if (text != NULL) { (*env)->ReleaseStringUTFChars(env, report, text); }

	/* A full reload refreshes just the rows near the final viewport. */
	asksBefore = visibleAsks;
	int cellsBefore = cellsSet;
	btrcShimTableReloadRows(table, 0, ROWS);
	EXPECT(await(BTRC_SHIM_EVENT_TABLE_VISIBLE, -1, -1, 3000, NULL), "a reload requesting the visible rows");
	EXPECT(visibleAsks > asksBefore && cellsSet > cellsBefore && cellsSet - cellsBefore < 1000, "a bounded reload after the fling");
	EXPECT(step(14), "selection enumeration and accessibility without rebinding the cells");
	btrcShimTableSetSelection(table, 1, 2, false);
	btrcShimTableSetRowCount(table, 2);
	btrcShimTableSetRowCount(table, 3);
	EXPECT(btrcShimTableSelectedCount(table) == 1 && btrcShimTableSelected(table, 0) == 1, "a removed row stays unselected when its index returns");

	btrcShimControlDestroy(dialog);
	btrcShimControlDestroy(popover);
	btrcShimControlDestroy(tabs);
	btrcShimControlDestroy(table);
	btrcShimControlDestroy(split);
	btrcShimControlDestroy(toolbar);
	btrcShimMenuDestroy(more);
	(*env)->DeleteGlobalRef(env, handleArray);
	btrcShimWindowDestroy(window);
	puts("PASS Android composite views");
	return 0;
}
