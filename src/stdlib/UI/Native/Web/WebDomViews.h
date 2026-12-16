#ifndef BTRC_WEB_DOM_VIEWS_H
#define BTRC_WEB_DOM_VIEWS_H
/* The composite views of ../Shim/ShimViews.h in the browser, built from
 * semantic HTML: a toolbar (role="toolbar" of <button>s, aria-pressed
 * toggles and an <input type="search">), a split view whose sidebar is a
 * <nav> of <details> sections, a <table role="grid"> whose rows are a fixed
 * pool of <tr>s bound by index as it scrolls, a [popover] element, a
 * <dialog> shown modal, a tab list (role="tablist", "tab" and "tabpanel")
 * and window backdrops.
 *
 * Every view is an element of WebDom.h, made by its create function and
 * let go with btrcWebDomViewDestroy. A host is an element in which BTRC
 * places elements as it does in a window (btrcWebDomElementAppendChild and
 * btrcWebDomElementSetRect); split panes, popovers, dialog contents and tab
 * pages are hosts. Strings are UTF-8, borrowed for the call. Sizes are CSS
 * pixels.
 *
 * What a person does arrives as BTRC_WEB_DOM_EVENT_VIEW on WebDom's queue:
 * the target is the view's element, intData the event's number in
 * ../Shim/Shim.h (BTRC_WEB_DOM_VIEW_*, below), button its data1, keyCode
 * its data2, modifiers its `down`, x and y its x and y, and text its text,
 * all as ShimViews.h describes them.
 *
 * The state of every view is kept here, in C, for the browser and the host
 * build alike: the page draws it and reports what the person did through
 * the functions under "What the page reports", which a host test calls in
 * the page's place. */

#include <stdbool.h>

/* The numbers of the events in ../Shim/Shim.h, which WebDomViews.c checks. */
enum BtrcWebDomViewEvent {
	BTRC_WEB_DOM_VIEW_HOST_RESIZED = 53,
	BTRC_WEB_DOM_VIEW_TOOLBAR_ITEM = 54,
	BTRC_WEB_DOM_VIEW_TOOLBAR_TOGGLE = 55,
	BTRC_WEB_DOM_VIEW_TOOLBAR_SEARCH = 56,
	BTRC_WEB_DOM_VIEW_SPLIT_RESIZED = 57,
	BTRC_WEB_DOM_VIEW_SPLIT_COLLAPSED = 58,
	BTRC_WEB_DOM_VIEW_SPLIT_ITEM = 59,
	BTRC_WEB_DOM_VIEW_TABLE_VISIBLE = 60,
	BTRC_WEB_DOM_VIEW_TABLE_SELECTION = 61,
	BTRC_WEB_DOM_VIEW_TABLE_ACTIVATED = 62,
	BTRC_WEB_DOM_VIEW_TABLE_SORT = 63,
	BTRC_WEB_DOM_VIEW_TABLE_EXPANDED = 64,
	BTRC_WEB_DOM_VIEW_TABLE_EDITED = 65,
	BTRC_WEB_DOM_VIEW_TABLE_TOGGLED = 66,
	BTRC_WEB_DOM_VIEW_POPOVER_CLOSED = 67,
	BTRC_WEB_DOM_VIEW_DIALOG_CLOSED = 68,
	BTRC_WEB_DOM_VIEW_TAB_SELECTED = 69,
	BTRC_WEB_DOM_VIEW_TAB_CLOSE_REQUESTED = 70,
	BTRC_WEB_DOM_VIEW_TAB_MOVED = 71,
	BTRC_WEB_DOM_VIEW_TAB_ADD_REQUESTED = 72
};

/* Views and hosts. */
void btrcWebDomViewDestroy(int view);
double btrcWebDomHostWidth(int host);
double btrcWebDomHostHeight(int host);

/* A window's toolbar, one a window; 0 when the window has one. */
int btrcWebDomToolbarCreate(int window);
void btrcWebDomToolbarAddButton(int toolbar, int item, const char* label, const char* symbol, const char* toolTip);
void btrcWebDomToolbarAddToggle(int toolbar, int item, const char* label, const char* symbol, bool checked);
/* `menu` is a menu of WebDom.h (btrcWebDomMenuCreate), shown from the item. */
void btrcWebDomToolbarAddMenu(int toolbar, int item, const char* label, const char* symbol, int menu);
void btrcWebDomToolbarAddSearch(int toolbar, int item, const char* placeholder);
void btrcWebDomToolbarAddSpace(int toolbar, bool flexible);
void btrcWebDomToolbarAddSeparator(int toolbar);
void btrcWebDomToolbarSetItemEnabled(int toolbar, int item, bool enabled);
void btrcWebDomToolbarSetItemChecked(int toolbar, int item, bool checked);
void btrcWebDomToolbarFocusSearch(int toolbar, int item);
void btrcWebDomToolbarSetSearchText(int toolbar, int item, const char* text);
void btrcWebDomToolbarSetItemLabel(int toolbar, int item, const char* label);
double btrcWebDomToolbarContentInset(int toolbar);

/* A split view filling a window under its toolbar, of 2 or 3 panes. */
int btrcWebDomSplitCreate(int window, int panes);
int btrcWebDomSplitPane(int split, int pane);
void btrcWebDomSplitSetWidths(int split, int pane, double minimum, double preferred, double maximum);
void btrcWebDomSplitSetCollapsed(int split, int pane, bool collapsed);
bool btrcWebDomSplitCollapsed(int split, int pane);
double btrcWebDomSplitWidth(int split, int pane);
void btrcWebDomSplitAddItem(int split, int item, int parent, const char* label, const char* symbol);
void btrcWebDomSplitSelectItem(int split, int item);

/* A table, list or outline whose rows BTRC keeps. */
int btrcWebDomTableCreate(bool outline);
void btrcWebDomTableAddColumn(int table, int column, const char* title, double width, unsigned int flags);
void btrcWebDomTableSetRowCount(int table, int rows);
void btrcWebDomTableSetCell(int table, int row, int column, const char* text, const char* symbol, bool checked);
void btrcWebDomTableReloadRows(int table, int first, int count);
void btrcWebDomTableSetOutline(int table, int row, int depth, bool expandable, bool expanded);
void btrcWebDomTableSetSelection(int table, int first, int count, bool extend);
int btrcWebDomTableSelectedCount(int table);
int btrcWebDomTableSelected(int table, int index);
void btrcWebDomTableScrollToRow(int table, int row);
void btrcWebDomTableSetSort(int table, int column, bool ascending);

/* A popover, which is its own host. */
int btrcWebDomPopoverCreate(void);
void btrcWebDomPopoverSetSize(int popover, double width, double height);
/* Next to the element `anchor`, or to the rectangle of `window` when
 * `anchor` is 0; `edge` is a BtrcShimEdge. */
bool btrcWebDomPopoverShow(int popover, int anchor, int window, double x, double y, double width, double height, int edge);
void btrcWebDomPopoverClose(int popover);

/* A content dialog, modal to its window. */
int btrcWebDomDialogCreate(int window, const char* title);
void btrcWebDomDialogSetButtons(int dialog, const char* primary, const char* secondary, const char* close, int defaultButton);
int btrcWebDomDialogContent(int dialog);
bool btrcWebDomDialogShow(int dialog);
void btrcWebDomDialogClose(int dialog);

/* A tab view; a tab's host is its page. */
int btrcWebDomTabsCreate(int style);
int btrcWebDomTabsInsert(int tabs, int index, int tab, const char* label, const char* symbol, bool closable);
void btrcWebDomTabsRemove(int tabs, int tab);
void btrcWebDomTabsSelect(int tabs, int tab);
void btrcWebDomTabsSetLabel(int tabs, int tab, const char* label);
void btrcWebDomTabsSetAddButton(int tabs, bool shown);

/* A window's backdrop (BtrcShimBackdrop): a page has no window materials. */
bool btrcWebDomWindowSetBackdrop(int window, int kind);
const char* btrcWebDomBackdropLimitation(void);

/* What the page reports (a host test calls these in its place). */
void btrcWebDomHostResized(int host, double width, double height);
void btrcWebDomToolbarActivated(int toolbar, int item);
void btrcWebDomToolbarSearched(int toolbar, int item, const char* text);
void btrcWebDomSplitResized(int split, double width);
void btrcWebDomSplitDragged(int split, int pane, double width);
void btrcWebDomSplitToggled(int split, int pane, bool collapsed);
void btrcWebDomSplitChose(int split, int item);
/* The rows on screen, first and count; `direction` is 1 down, -1 up, 0 still. */
void btrcWebDomTableShown(int table, int first, int count, int direction);
/* A click on a row: `modifiers` WebDom's mask, `clicks` 2 for a double click. */
void btrcWebDomTableClicked(int table, int row, int column, int modifiers, int clicks);
/* A key on the focused table (WebDom's key codes); the row to show, or -1. */
int btrcWebDomTableKey(int table, int key, int modifiers);
void btrcWebDomTableToggled(int table, int row, int column);
void btrcWebDomTableEdited(int table, int row, int column, const char* text);
void btrcWebDomTableExpandAsked(int table, int row);
void btrcWebDomTableHeaderClicked(int table, int column);
void btrcWebDomPopoverDismissed(int popover);
void btrcWebDomDialogAnswered(int dialog, int button);
void btrcWebDomTabsChose(int tabs, int tab);
void btrcWebDomTabsCloseAsked(int tabs, int tab);
void btrcWebDomTabsMoved(int tabs, int tab, int index);
void btrcWebDomTabsAddAsked(int tabs);

/* What the page reads to draw a table's rows: null for a cell not yet set. */
const char* btrcWebDomTableCellText(int table, int row, int column);
const char* btrcWebDomTableCellSymbol(int table, int row, int column);
bool btrcWebDomTableCellChecked(int table, int row, int column);
bool btrcWebDomTableRowSelected(int table, int row);
/* depth, plus 1 << 16 when expandable and 1 << 17 when expanded. */
int btrcWebDomTableRowOutline(int table, int row);
/* The SVG of a symbol of Library.UI.Icons, by any of its names, or null. */
const char* btrcWebDomSymbolDrawing(const char* name);

#endif
