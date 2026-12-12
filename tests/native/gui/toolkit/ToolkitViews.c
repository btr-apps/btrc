/* The composite view families (Shim/ShimViews.h) of a real toolkit module,
 * through the dispatcher (Shim/ShimDispatch.c) with a fake linked-in
 * toolkit, in a private headless session. Run as `ToolkitViews <toolkit>`
 * with BTRC_UI_TOOLKIT_PATH naming where the module is. A person's input
 * comes from the conformance suite's probe (probes/shim/ShimProbe.c): real
 * pointer and keyboard input through the compositor, which only a private
 * session (.github/ci/headless-session.sh) allows. Each family prints
 * one PASS line; a failure says what on stderr. The optional "local" mode
 * runs the table, outline, appearance and capture checks without input. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "FakeToolkit.h"
#include "Shim/ShimSelection.h"
#include "Shim/ShimSurface.h"
#include "../conformance/probes/ConformanceProbe.h"
#include "../conformance/probes/shim/ShimProbe.h"

const BtrcShimToolkit btrcShimBuiltinToolkit = {
	.size = sizeof(BtrcShimToolkit),
	.abiVersion = BTRC_SHIM_TOOLKIT_ABI,
	.name = "fake",
	.probe = NULL,
	.core = &fakeCore,
	.controls = &fakeControls,
	.surface = &fakeSurface,
	.canvas = &fakeCanvas,
	.material = NULL,
	.sharedFrame = &fakeSharedFrame,
	.accessibility = NULL,
	.external = NULL,
	.portal = &fakePortal,
};

static int failures = 0;

static void expect(bool condition, const char* what) {
	if (!condition) {
		fprintf(stderr, "FAIL: %s\n", what);
		failures++;
	}
}

/* Events seen since the last forget, by type. */
enum { SEEN_CAPACITY = 512 };
static BtrcShimEvent seen[SEEN_CAPACITY];
static int seenCount = 0;

static void forget(void) { seenCount = 0; }

static void note(const BtrcShimEvent* event) {
	if (getenv("BTRC_VIEWS_TRACE") != NULL && event->type >= BTRC_SHIM_EVENT_CONTROL_ACTIVATED) { fprintf(stderr, "event %u window %u control %u data %d %d x %.0f y %.0f down %d\n", event->type, event->window, event->control, event->data1, event->data2, event->x, event->y, event->down); }
	if (seenCount < SEEN_CAPACITY) {
		seen[seenCount] = *event;
		seen[seenCount].text = NULL;
		seenCount++;
	}
}

static void pump(int milliseconds) {
	unsigned long long until = btrcShimTicksNS() + (unsigned long long)milliseconds * 1000000ull;
	BtrcShimEvent event;
	while (btrcShimTicksNS() < until) {
		if (btrcShimWaitEvent(&event, 20) > 0) { note(&event); }
	}
}

/* The first event of `type` from `control` seen, waiting up to the time
 * given for it; data1 must match unless it is -1, and with `sized` its x
 * must be positive. */
static const BtrcShimEvent* awaitEvent(unsigned int type, unsigned int control, int data1, bool sized, int milliseconds) {
	unsigned long long until = btrcShimTicksNS() + (unsigned long long)milliseconds * 1000000ull;
	for (;;) {
		for (int index = 0; index < seenCount; index++) {
			const BtrcShimEvent* event = &seen[index];
			if (event->type == type && event->control == control && (data1 < 0 || event->data1 == data1) && (!sized || event->x > 0.0f)) { return event; }
		}
		if (btrcShimTicksNS() >= until) { return NULL; }
		BtrcShimEvent event;
		if (btrcShimWaitEvent(&event, 20) > 0) { note(&event); }
	}
}

static const BtrcShimEvent* await(unsigned int type, unsigned int control, int data1, int milliseconds) { return awaitEvent(type, control, data1, false, milliseconds); }

/* A host's first size may be empty until its view is laid out. */
static const BtrcShimEvent* awaitSize(unsigned int control, int data1, int milliseconds) { return awaitEvent(BTRC_SHIM_EVENT_HOST_RESIZED, control, data1, true, milliseconds); }

static bool none(unsigned int type, unsigned int control) {
	pump(300);
	return await(type, control, -1, 0) == NULL;
}

/* The probe waits for the pointer to arrive before it releases, which
 * holds the button longer than a click if the pointer does not move: then a
 * list takes it as a press and hold. The release is a point over, as a
 * person's hand moves. */
static void click(unsigned int window, const char* title, double x, double y) {
	if (getenv("BTRC_VIEWS_TRACE") != NULL) { fprintf(stderr, "click %.0f %.0f\n", x, y); }
	expect(shimProbeButton(window, title, x, y, 1) == 1, "the probe presses");
	expect(shimProbeButton(window, title, x + 1.0, y, 0) == 1, "the probe releases");
}

/* Waits for the window to be shown at its size. */
static BtrcShimWindow* openWindow(const char* title) {
	BtrcShimWindow* window = btrcShimWindowCreate(title, 640, 480);
	expect(window != NULL && btrcShimWindowShow(window), "a window opens");
	for (int turn = 0; turn < 100 && btrcShimWindowWidth(window) <= 0; turn++) { pump(20); }
	pump(200);
	return window;
}

static void placeIn(BtrcShimControl* host, BtrcShimControl* control, double x, double y, double width, double height) {
	btrcShimHostBeginPlacement(host);
	btrcShimHostPlace(host, control, x, y, width, height, 0.0, 0.0, 1.0e6, 1.0e6);
	btrcShimHostEndPlacement(host);
}

static void placeWhole(BtrcShimWindow* window, BtrcShimControl* control) {
	btrcShimWindowBeginPlacement(window);
	btrcShimWindowPlace(window, control, 0.0, 0.0, btrcShimWindowWidth(window), btrcShimWindowHeight(window), 0.0, 0.0, 1.0e6, 1.0e6);
	btrcShimWindowEndPlacement(window);
}

/* A software capture draws the label over black. Compare the text between
 * themes without depending on either toolkit's exact palette. */
static int labelBrightness(BtrcShimWindow* window, bool dark) {
	btrcShimWindowSetDarkAppearance(window, dark);
	pump(300);
	int width = 0;
	int height = 0;
	unsigned char* pixels = btrcShimCaptureWindowRgba(btrcShimWindowId(window), &width, &height);
	expect(pixels != NULL && width > 0 && height > 0, "a software window captures its native controls");
	if (pixels == NULL) { return -1; }
	int brightest = 0;
	int trailing = 0;
	for (int y = 0; y < height; y++) {
		for (int x = 0; x < width; x++) {
			const unsigned char* pixel = pixels + ((size_t)y * (size_t)width + (size_t)x) * 4u;
			int light = pixel[0] + pixel[1] + pixel[2];
			if (light > brightest) { brightest = light; }
			if (x >= width / 2 && light > trailing) { trailing = light; }
		}
	}
	btrcShimFreePixels(pixels);
	/* The gap in the label extends past the window. Only the ellipsis
	 * can put ink in the trailing half. */
	if (dark && strcmp(btrcShimToolkitName(), "gtk") == 0) { expect(trailing > 0, "a long GTK label ends in an ellipsis"); }
	return brightest;
}

static void appearanceAndCapture(void) {
	BtrcShimWindow* window = openWindow("Views appearance");
	char text[300];
	snprintf(text, sizeof text, "Title%256s", "end");
	BtrcShimControl* label = btrcShimLabelCreate(70u, text);
	btrcShimControlSetFont(label, 20.0, true);
	placeWhole(window, label);
	int light = labelBrightness(window, false);
	int dark = labelBrightness(window, true);
	expect(dark > light, "an existing label switches to lighter text in dark mode");
	btrcShimWindowInheritAppearance(window);

	/* Once the renderer owns the surface, the driver needs an offscreen
	 * render. A controls-only image would hide the GPU content. */
	BtrcGpuSurfaceSource surface;
	expect(btrcShimWindowSurfaceSource(window, &surface) && surface.kind == BTRC_GPU_SURFACE_WAYLAND, "a Wayland GPU surface is available");
	int width = -1;
	int height = -1;
	unsigned char* pixels = btrcShimCaptureWindowRgba(btrcShimWindowId(window), &width, &height);
	expect(pixels == NULL && width == 0 && height == 0, "capturing a GPU window defers to the renderer");
	if (pixels != NULL) { btrcShimFreePixels(pixels); }
	btrcShimControlDestroy(label);
	btrcShimWindowDestroy(window);
	pump(100);
	puts("PASS: native labels follow the theme and captures defer to the GPU renderer");
}

static void toolbarAndSplit(void) {
	const char* title = "Views split";
	BtrcShimWindow* window = openWindow(title);
	unsigned int windowId = btrcShimWindowId(window);

	BtrcShimControl* toolbar = btrcShimToolbarCreate(window, 10u);
	expect(toolbar != NULL, "a toolbar is made");
	btrcShimToolbarAddButton(toolbar, 1, "Refresh", "refresh", "Reload the list");
	btrcShimToolbarAddToggle(toolbar, 2, "Bold", NULL, false);
	btrcShimToolbarAddSeparator(toolbar);
	btrcShimToolbarAddSearch(toolbar, 3, "Find");
	btrcShimToolbarAddSpace(toolbar, true);
	btrcShimToolbarAddButton(toolbar, 4, "Share", "square.and.arrow.up", NULL);
	btrcShimToolbarSetItemChecked(toolbar, 2, true);
	btrcShimToolbarSetItemEnabled(toolbar, 4, false);
	btrcShimToolbarSetItemLabel(toolbar, 1, "Reload");
	expect(btrcShimToolbarContentInset(toolbar) == 0.0, "the bar takes nothing from the content");
	expect(none(BTRC_SHIM_EVENT_TOOLBAR_TOGGLE, 10u), "checking an item reports nothing");
	puts("PASS: a toolbar takes its items");

	BtrcShimControl* split = btrcShimSplitCreate(window, 20u, 3);
	expect(split != NULL, "a split view is made");
	BtrcShimControl* panes[3] = {btrcShimSplitPane(split, 0), btrcShimSplitPane(split, 1), btrcShimSplitPane(split, 2)};
	expect(panes[0] != NULL && panes[1] != NULL && panes[2] != NULL && btrcShimSplitPane(split, 3) == NULL, "each pane is a host");
	btrcShimSplitSetWidths(split, 0, 150.0, 180.0, 300.0);
	btrcShimSplitSetWidths(split, 2, 120.0, 150.0, 260.0);
	for (int pane = 0; pane < 3; pane++) {
		const BtrcShimEvent* resized = awaitSize(20u, pane, 3000);
		expect(resized != NULL && resized->y > 0.0f && resized->window == windowId, "each pane reports its size");
	}
	expect(btrcShimSplitWidth(split, 0) > 0.0 && btrcShimHostWidth(panes[1]) > 0.0, "the panes have widths");
	BtrcShimControl* button = btrcShimButtonCreate(101u, "Open");
	placeIn(panes[1], button, 10.0, 10.0, 120.0, 32.0);
	pump(300);
	forget();
	click(windowId, title, btrcShimSplitWidth(split, 0) + 30.0, 26.0);
	const BtrcShimEvent* activated = await(BTRC_SHIM_EVENT_CONTROL_ACTIVATED, 101u, -1, 3000);
	expect(activated != NULL && activated->window == windowId, "a control in a pane takes a click and reports through the window");
	forget();
	btrcShimSplitSetCollapsed(split, 2, true);
	expect(btrcShimSplitCollapsed(split, 2) && !btrcShimSplitCollapsed(split, 0), "a pane collapses");
	expect(none(BTRC_SHIM_EVENT_SPLIT_COLLAPSED, 20u), "collapsing reports nothing");
	btrcShimSplitSetCollapsed(split, 2, false);
	expect(!btrcShimSplitCollapsed(split, 2), "a pane opens again");
	puts("PASS: a split view hosts controls in its panes");

	btrcShimSplitAddItem(split, 1, -1, "Inbox", "folder");
	btrcShimSplitAddItem(split, 2, 1, "Today", "calendar");
	btrcShimSplitAddItem(split, 3, -1, "Archive", NULL);
	btrcShimSplitSelectItem(split, 3);
	expect(none(BTRC_SHIM_EVENT_SPLIT_ITEM, 20u), "selecting an item reports nothing");
	forget();
	click(windowId, title, 40.0, 20.0);
	const BtrcShimEvent* item = await(BTRC_SHIM_EVENT_SPLIT_ITEM, 20u, -1, 3000);
	expect(item != NULL && item->data1 == 1, "a click on the sidebar's first row chooses its item");
	puts("PASS: a split view's sidebar navigates");

	btrcShimControlDestroy(button);
	btrcShimControlDestroy(split);
	btrcShimControlDestroy(toolbar);
	pump(100);
	btrcShimWindowDestroy(window);
	pump(100);
}

/* A focused row can stay bound far from the viewport. Its request may
 * arrive first, but no request may span all the intervening rows. */
static bool awaitTableRow(unsigned int control, int row) {
	unsigned long long until = btrcShimTicksNS() + 3000000000ULL;
	int index = 0;
	while (btrcShimTicksNS() < until) {
		pump(20);
		while (index < seenCount) {
			const BtrcShimEvent* event = &seen[index++];
			if (event->type != BTRC_SHIM_EVENT_TABLE_VISIBLE || event->control != control) { continue; }
			expect(event->data2 > 0 && event->data2 < 1000, "the table asks for a bounded run of rows");
			if (event->data1 <= row && row - event->data1 < event->data2) { return true; }
		}
	}
	return false;
}

static void table(bool local) {
	const char* title = "Views table";
	BtrcShimWindow* window = openWindow(title);
	unsigned int windowId = btrcShimWindowId(window);
	BtrcShimControl* rows = btrcShimTableCreate(30u, false);
	expect(rows != NULL, "a table is made");
	btrcShimTableAddColumn(rows, 0, "Name", 240.0, BTRC_SHIM_TABLE_RESIZABLE | BTRC_SHIM_TABLE_SORTABLE);
	btrcShimTableAddColumn(rows, 1, "Done", 80.0, BTRC_SHIM_TABLE_CHECK_BOX);
	btrcShimTableSetRowCount(rows, 100000);
	placeWhole(window, rows);
	const BtrcShimEvent* visible = await(BTRC_SHIM_EVENT_TABLE_VISIBLE, 30u, -1, 3000);
	expect(visible != NULL && visible->data1 == 0 && visible->data2 > 0 && visible->data2 < 1000, "the table asks for the rows it shows, and only those");
	int shown = visible == NULL || visible->data2 >= 1000 ? 0 : visible->data2;
	for (int row = 0; row < shown; row++) {
		char text[32];
		snprintf(text, sizeof text, "Row %d", row);
		btrcShimTableSetCell(rows, row, 0, text, row % 2 == 0 ? "document" : NULL, false);
		btrcShimTableSetCell(rows, row, 1, "", NULL, row % 3 == 0);
	}
	forget();
	btrcShimTableSetSelection(rows, 2, 3, false);
	expect(btrcShimTableSelectedCount(rows) == 3 && btrcShimTableSelected(rows, 0) == 2 && btrcShimTableSelected(rows, 2) == 4 && btrcShimTableSelected(rows, 3) == -1, "a selection is set and read");
	btrcShimTableSetSort(rows, 0, false);
	expect(none(BTRC_SHIM_EVENT_TABLE_SELECTION, 30u) && none(BTRC_SHIM_EVENT_TABLE_SORT, 30u), "setting the selection and the sort reports nothing");
	if (!local) {
		click(windowId, title, 60.0, 120.0);
		expect(await(BTRC_SHIM_EVENT_TABLE_SELECTION, 30u, -1, 3000) != NULL, "a click on a row selects it");
		forget();
		click(windowId, title, 60.0, 12.0);
		const BtrcShimEvent* sort = await(BTRC_SHIM_EVENT_TABLE_SORT, 30u, -1, 3000);
		expect(sort != NULL && sort->data1 == 0, "a click on the sortable column's header asks to sort");
	}
	forget();
	btrcShimTableReloadRows(rows, 1, 1);
	btrcShimTableReloadRows(rows, 5, 1);
	const BtrcShimEvent* first = await(BTRC_SHIM_EVENT_TABLE_VISIBLE, 30u, 1, 3000);
	const BtrcShimEvent* second = await(BTRC_SHIM_EVENT_TABLE_VISIBLE, 30u, 5, 3000);
	expect(first != NULL && second != NULL && first->data2 == 1 && second->data2 == 1, "separate changes leave the rows between them alone");
	btrcShimTableSetCell(rows, 1, 0, "Updated", NULL, false);
	forget();
	btrcShimTableScrollToRow(rows, 90000);
	expect(awaitTableRow(30u, 90000), "scrolling asks for the rows it reaches");
	btrcShimTableSetCell(rows, 90000, 0, "Far row", NULL, false);
	forget();
	btrcShimTableReloadRows(rows, 0, 100000);
	expect(awaitTableRow(30u, 90000), "a full reload asks again for the new viewport");
	forget();
	btrcShimTableScrollToRow(rows, 0);
	expect(awaitTableRow(30u, 1), "returning to the first page requests its recycled cells again");
	btrcShimControlDestroy(rows);
	pump(100);
	puts("PASS: a table asks for the rows it shows");

	BtrcShimControl* outline = btrcShimTableCreate(31u, true);
	btrcShimTableAddColumn(outline, 0, "Folder", 0.0, 0u);
	btrcShimTableSetRowCount(outline, 3);
	btrcShimTableSetOutline(outline, 0, 0, true, false);
	btrcShimTableSetOutline(outline, 1, 0, false, false);
	placeWhole(window, outline);
	expect(await(BTRC_SHIM_EVENT_TABLE_VISIBLE, 31u, 0, 3000) != NULL, "an outline asks for its rows");
	btrcShimControlDestroy(outline);
	pump(100);
	puts("PASS: an outline is a table with depths");
	btrcShimWindowDestroy(window);
	pump(100);
}

static void tabsPopoverDialog(void) {
	const char* title = "Views tabs";
	BtrcShimWindow* window = openWindow(title);
	unsigned int windowId = btrcShimWindowId(window);
	BtrcShimControl* tabs = btrcShimTabsCreate(40u, BTRC_SHIM_TABS_DOCUMENTS);
	expect(tabs != NULL, "a tab view is made");
	placeWhole(window, tabs);
	BtrcShimControl* first = btrcShimTabsInsert(tabs, 0, 1, "One", NULL, true);
	BtrcShimControl* second = btrcShimTabsInsert(tabs, 1, 2, "Two", "document", false);
	expect(first != NULL && second != NULL && btrcShimTabsInsert(tabs, 2, 2, "Again", NULL, true) == NULL, "each tab is a host, and a number is used once");
	btrcShimTabsSetAddButton(tabs, true);
	btrcShimTabsSetLabel(tabs, 1, "First");
	btrcShimTabsSelect(tabs, 2);
	expect(none(BTRC_SHIM_EVENT_TAB_SELECTED, 40u), "selecting a tab reports nothing");
	const BtrcShimEvent* resized = awaitSize(40u, 2, 3000);
	expect(resized != NULL && resized->x > 0.0f && resized->y > 0.0f, "the shown tab's host reports its size");
	BtrcShimControl* button = btrcShimButtonCreate(201u, "Inside");
	placeIn(second, button, 10.0, 10.0, 120.0, 32.0);
	pump(300);
	forget();
	double top = btrcShimWindowHeight(window) - btrcShimHostHeight(second);
	click(windowId, title, 30.0, top + 26.0);
	expect(await(BTRC_SHIM_EVENT_CONTROL_ACTIVATED, 201u, -1, 3000) != NULL, "a control in a tab takes a click");
	btrcShimTabsRemove(tabs, 1);
	expect(none(BTRC_SHIM_EVENT_TAB_CLOSE_REQUESTED, 40u), "removing a tab reports nothing");
	btrcShimControlDestroy(button);
	btrcShimControlDestroy(tabs);
	pump(100);
	puts("PASS: a tab view hosts controls in its tabs");

	BtrcShimControl* popover = btrcShimPopoverCreate(50u);
	expect(popover != NULL, "a popover is made");
	btrcShimPopoverSetSize(popover, 200.0, 100.0);
	forget();
	expect(btrcShimPopoverShow(popover, NULL, window, 100.0, 100.0, 10.0, 10.0, BTRC_SHIM_EDGE_BOTTOM), "a popover shows at a rectangle");
	const BtrcShimEvent* sized = awaitSize(50u, 0, 3000);
	expect(sized != NULL && sized->x >= 199.0f && sized->y >= 99.0f, "the popover's host has the size asked for");
	btrcShimPopoverClose(popover);
	expect(none(BTRC_SHIM_EVENT_POPOVER_CLOSED, 50u), "closing a popover reports nothing");
	expect(btrcShimPopoverShow(popover, NULL, window, 100.0, 100.0, 10.0, 10.0, BTRC_SHIM_EDGE_TRAILING), "a popover shows again");
	pump(300);
	forget();
	expect(shimProbeKey(windowId, title, CONFORMANCE_KEY_ESCAPE) == 1, "the probe presses Escape");
	const BtrcShimEvent* dismissed = await(BTRC_SHIM_EVENT_POPOVER_CLOSED, 50u, -1, 3000);
	expect(dismissed != NULL && dismissed->data1 == 1, "Escape dismisses a popover");
	btrcShimControlDestroy(popover);
	pump(100);
	puts("PASS: a popover hosts content and reports a dismissal");

	BtrcShimControl* dialog = btrcShimDialogCreate(window, 60u, "Rename");
	expect(dialog != NULL && btrcShimDialogContent(dialog) != NULL, "a dialog is made with a content host");
	btrcShimDialogSetButtons(dialog, "Rename", NULL, "Cancel", BTRC_SHIM_DIALOG_PRIMARY);
	BtrcShimControl* host = btrcShimDialogContent(dialog);
	BtrcShimControl* inside = btrcShimButtonCreate(301u, "Inside");
	placeIn(host, inside, 0.0, 0.0, 200.0, 34.0);
	forget();
	expect(btrcShimDialogShow(dialog), "a dialog shows");
	const BtrcShimEvent* content = awaitSize(60u, 0, 3000);
	expect(content != NULL && content->x > 0.0f, "the dialog's content reports its size");
	btrcShimDialogClose(dialog);
	expect(none(BTRC_SHIM_EVENT_DIALOG_CLOSED, 60u), "closing a dialog reports nothing");
	expect(btrcShimDialogShow(dialog), "a dialog shows again");
	pump(400);
	expect(btrcShimDialogContent(dialog) == host && btrcShimHostWidth(host) > 0.0, "reopening keeps the same content host");
	forget();
	expect(shimProbeKey(windowId, title, CONFORMANCE_KEY_ESCAPE) == 1, "the probe presses Escape");
	const BtrcShimEvent* closed = await(BTRC_SHIM_EVENT_DIALOG_CLOSED, 60u, -1, 3000);
	expect(closed != NULL && closed->data1 == BTRC_SHIM_DIALOG_CLOSE, "Escape closes a dialog with its close button");
	forget();
	expect(none(BTRC_SHIM_EVENT_DIALOG_CLOSED, 60u), "Escape closes the dialog only once");
	btrcShimControlDestroy(inside);

	/* Reopen without yielding to the previous close animation. Its events
	 * must not answer the new dialog or change the default response. */
	btrcShimDialogSetButtons(dialog, "Rename", "Copy", "Cancel", BTRC_SHIM_DIALOG_SECONDARY);
	expect(btrcShimDialogShow(dialog), "the dialog shows with a new default");
	btrcShimDialogClose(dialog);
	expect(btrcShimDialogShow(dialog), "a dialog reopens immediately after a programmatic close");
	expect(none(BTRC_SHIM_EVENT_DIALOG_CLOSED, 60u), "a previous close cannot answer the reopened dialog");
	expect(shimProbeKey(windowId, title, CONFORMANCE_KEY_RETURN) == 1, "the probe presses Return");
	closed = await(BTRC_SHIM_EVENT_DIALOG_CLOSED, 60u, -1, 3000);
	expect(closed != NULL && closed->window == windowId && closed->data1 == BTRC_SHIM_DIALOG_SECONDARY, "Return chooses the reopened dialog's default button");
	btrcShimControlDestroy(dialog);
	pump(100);
	puts("PASS: a dialog hosts content and reports its button");

	expect(btrcShimWindowSetBackdrop(window, BTRC_SHIM_BACKDROP_NONE) && !btrcShimWindowSetBackdrop(window, BTRC_SHIM_BACKDROP_BASE), "only the plain backdrop is offered");
	expect(btrcShimBackdropLimitation() != NULL && btrcShimBackdropLimitation()[0] != '\0', "the backdrop's limit is said");
	puts("PASS: a backdrop says what it cannot do");
	btrcShimWindowDestroy(window);
	pump(100);
}

int main(int argc, char** argv) {
	bool local = argc == 3 && strcmp(argv[2], "local") == 0;
	if (argc != 2 && !local) {
		fprintf(stderr, "usage: ToolkitViews <toolkit> [local]\n");
		return 2;
	}
	if (!btrcShimToolkitUse(argv[1]) || !btrcShimInit()) {
		fprintf(stderr, "FAIL: the %s toolkit starts: %s %s\n", argv[1], btrcShimToolkitError(), btrcShimError());
		return 1;
	}
	static const char* const families[] = {"host", "toolbar", "split", "table", "popover", "dialog", "tabs", "backdrop"};
	for (size_t index = 0; index < sizeof families / sizeof families[0]; index++) { expect(btrcShimToolkitHas(families[index]), families[index]); }
	if (!local) { toolbarAndSplit(); }
	table(local);
	if (!local) { tabsPopoverDialog(); }
	appearanceAndCapture();
	return failures == 0 ? 0 : 1;
}
