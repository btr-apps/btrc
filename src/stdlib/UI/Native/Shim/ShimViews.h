/* btrc-native-justification: abi — the shim's C contract, which every platform toolkit implements and the BTRC providers bind. */
#ifndef BTRC_SHIM_VIEWS_H
#define BTRC_SHIM_VIEWS_H
/* Composite native views (docs/design/native-and-themed-ui.md, section
 * 8.7): hosts, toolbars, split views, tables, popovers, content dialogs and
 * tab views, window backdrops, and recycling lists. Each group is an
 * optional family of ShimToolkit.h; without it, its creators answer null and its queries zero,
 * false or an empty string.
 *
 * Every object made here is a BtrcShimControl made with the caller's `id`,
 * destroyed by btrcShimControlDestroy, and its events carry that id in
 * `control`. The rules of Shim.h hold: no callbacks, since BTRC polls
 * events; a setter raises no event; strings are UTF-8 and borrowed for the
 * call; everything runs on the thread that called btrcShimInit. Sizes and
 * positions are points.
 *
 * A `symbol` names a glyph of BTRC's symbol set (Library.UI.Icons), as
 * "play.fill"; a toolkit shows its own glyph for the name, or the label
 * alone where it has none. Null or "" means no symbol. */
#include <stdbool.h>
#include "Shim.h"
#include "ShimControls.h"
#include "Menu.h"

/* Hosts. A host is a control in which BTRC places controls absolutely, as
 * it places them in a window. Split panes, popovers, dialogs and tab pages
 * are hosts; a control placed in a host leaves the window or host it was
 * placed in before. BTRC_SHIM_EVENT_HOST_RESIZED reports a new size: its
 * `control` is the id of the view the host belongs to, data1 the pane or
 * tab (0 for a popover or a dialog), x and y the width and height.
 * A toolkit that routes the window's pointer through hosts also reports
 * moves and visibility changes here. For split panes and tab pages,
 * data2 is 1 when the host takes input, -1 when hidden or covered, and
 * wheelX and wheelY carry its origin relative to the window (split) or
 * tab view (page). A size-only event has data2 zero. */
void btrcShimHostBeginPlacement(BtrcShimControlRef host);
void btrcShimHostPlace(BtrcShimControlRef host, BtrcShimControlRef control, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight);
void btrcShimHostPlaceHole(BtrcShimControlRef host, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight);
void btrcShimHostEndPlacement(BtrcShimControlRef host);
double btrcShimHostWidth(BtrcShimControlRef host);
double btrcShimHostHeight(BtrcShimControlRef host);

/* A window's toolbar (command bar), one per window, across the top of its
 * content. Items have the caller's numbers. Events: TOOLBAR_ITEM (data1 the
 * item), TOOLBAR_TOGGLE (data1 the item, data2 1 when checked) and
 * TOOLBAR_SEARCH (data1 the item, `text` the search text). */
BtrcShimControlRef btrcShimToolbarCreate(BtrcShimWindowRef window, unsigned int id);
void btrcShimToolbarAddButton(BtrcShimControlRef toolbar, int item, const char* label, const char* symbol, const char* toolTip);
void btrcShimToolbarAddToggle(BtrcShimControlRef toolbar, int item, const char* label, const char* symbol, bool checked);
/* `menu` is shown from the item; it stays the caller's. */
void btrcShimToolbarAddMenu(BtrcShimControlRef toolbar, int item, const char* label, const char* symbol, BtrcShimMenuRef menu);
void btrcShimToolbarAddSearch(BtrcShimControlRef toolbar, int item, const char* placeholder);
void btrcShimToolbarAddSpace(BtrcShimControlRef toolbar, bool flexible);
void btrcShimToolbarAddSeparator(BtrcShimControlRef toolbar);
void btrcShimToolbarSetItemEnabled(BtrcShimControlRef toolbar, int item, bool enabled);
void btrcShimToolbarSetItemChecked(BtrcShimControlRef toolbar, int item, bool checked);
/* Replace an existing field's query, preserving its placeholder. No edit event. */
void btrcShimToolbarSetSearchText(BtrcShimControlRef toolbar, int item, const char* text);
/* Request focus without changing the current query or sending an edit. */
void btrcShimToolbarFocusSearch(BtrcShimControlRef toolbar, int item);
void btrcShimToolbarSetItemLabel(BtrcShimControlRef toolbar, int item, const char* label);
/* The points the bar takes from the top of the window's content. */
double btrcShimToolbarContentInset(BtrcShimControlRef toolbar);

/* A split view filling a window's content, with 2 panes (sidebar, content)
 * or 3 (sidebar, content, inspector). Events: SPLIT_RESIZED (data1 the pane,
 * x its width), SPLIT_COLLAPSED (data1 the pane, data2 1 when collapsed) and
 * SPLIT_ITEM (data1 the sidebar item chosen). */
BtrcShimControlRef btrcShimSplitCreate(BtrcShimWindowRef window, unsigned int id, int panes);
/* The pane's host, owned by the split. */
BtrcShimControlRef btrcShimSplitPane(BtrcShimControlRef split, int pane);
void btrcShimSplitSetWidths(BtrcShimControlRef split, int pane, double minimum, double preferred, double maximum);
void btrcShimSplitSetCollapsed(BtrcShimControlRef split, int pane, bool collapsed);
bool btrcShimSplitCollapsed(BtrcShimControlRef split, int pane);
double btrcShimSplitWidth(BtrcShimControlRef split, int pane);
/* Makes the sidebar a navigation list in place of its host. `parent` is an
 * item added before, or -1 for the top level. */
void btrcShimSplitAddItem(BtrcShimControlRef split, int item, int parent, const char* label, const char* symbol);
void btrcShimSplitSelectItem(BtrcShimControlRef split, int item);

/* btrcShimTableAddColumn's flags. */
enum BtrcShimTableColumnFlag {
	BTRC_SHIM_TABLE_RESIZABLE = 1,
	BTRC_SHIM_TABLE_SORTABLE = 2,
	BTRC_SHIM_TABLE_EDITABLE = 4,
	BTRC_SHIM_TABLE_CHECK_BOX = 8
};

/* A table, list or outline whose rows BTRC keeps: the toolkit asks for the
 * rows it shows with TABLE_VISIBLE (data1 the first row, data2 the count),
 * and BTRC answers with btrcShimTableSetCell for those rows. Other events:
 * TABLE_SELECTION, TABLE_ACTIVATED (data1 the row), TABLE_SORT (data1 the
 * column, data2 1 when ascending), TABLE_EXPANDED (data1 the row, data2 1
 * when expanded), TABLE_EDITED (data1 the row, data2 the column, `text`)
 * and TABLE_TOGGLED (data1 the row, data2 the column, `down` 1 when
 * checked). */
BtrcShimControlRef btrcShimTableCreate(unsigned int id, bool outline);
void btrcShimTableAddColumn(BtrcShimControlRef table, int column, const char* title, double width, unsigned int flags);
void btrcShimTableSetRowCount(BtrcShimControlRef table, int rows);
void btrcShimTableSetCell(BtrcShimControlRef table, int row, int column, const char* text, const char* symbol, bool checked);
/* Asks again for rows whose cells changed. */
void btrcShimTableReloadRows(BtrcShimControlRef table, int first, int count);
void btrcShimTableSetOutline(BtrcShimControlRef table, int row, int depth, bool expandable, bool expanded);
/* Selects `count` rows from `first`, or adds them when `extend`; a count of
 * 0 without `extend` clears the selection. */
void btrcShimTableSetSelection(BtrcShimControlRef table, int first, int count, bool extend);
int btrcShimTableSelectedCount(BtrcShimControlRef table);
/* The selected row at `index`, in ascending order; -1 past the end. */
int btrcShimTableSelected(BtrcShimControlRef table, int index);
void btrcShimTableScrollToRow(BtrcShimControlRef table, int row);
void btrcShimTableSetSort(BtrcShimControlRef table, int column, bool ascending);

/* btrcShimPopoverShow's preferred edge. */
enum BtrcShimEdge {
	BTRC_SHIM_EDGE_BOTTOM = 0,
	BTRC_SHIM_EDGE_TOP,
	BTRC_SHIM_EDGE_LEADING,
	BTRC_SHIM_EDGE_TRAILING
};

/* A popover (flyout): a host shown next to a control or a rectangle of a
 * window. POPOVER_CLOSED reports that it closed, data1 1 when the person
 * dismissed it. */
BtrcShimControlRef btrcShimPopoverCreate(unsigned int id);
void btrcShimPopoverSetSize(BtrcShimControlRef popover, double width, double height);
/* Anchors to `anchor`, or to the rectangle of `window` when `anchor` is
 * null. False when it cannot show. */
bool btrcShimPopoverShow(BtrcShimControlRef popover, BtrcShimControlRef anchor, BtrcShimWindowRef window, double x, double y, double width, double height, int edge);
void btrcShimPopoverClose(BtrcShimControlRef popover);

/* DIALOG_CLOSED's data1: the button that closed the dialog. */
enum BtrcShimDialogButton {
	BTRC_SHIM_DIALOG_CLOSE = 0,
	BTRC_SHIM_DIALOG_PRIMARY,
	BTRC_SHIM_DIALOG_SECONDARY
};

/* A content dialog, modal to its window without a nested event loop: the
 * window takes no input while it is shown. DIALOG_CLOSED reports the
 * button (BtrcShimDialogButton); dismissing it is CLOSE. */
BtrcShimControlRef btrcShimDialogCreate(BtrcShimWindowRef window, unsigned int id, const char* title);
/* A null label omits that button. `defaultButton` is a BtrcShimDialogButton. */
void btrcShimDialogSetButtons(BtrcShimControlRef dialog, const char* primary, const char* secondary, const char* close, int defaultButton);
/* The dialog's content host, owned by the dialog. */
BtrcShimControlRef btrcShimDialogContent(BtrcShimControlRef dialog);
bool btrcShimDialogShow(BtrcShimControlRef dialog);
void btrcShimDialogClose(BtrcShimControlRef dialog);

/* btrcShimTabsCreate's style. */
enum BtrcShimTabsStyle {
	/* Closable, reorderable document tabs. */
	BTRC_SHIM_TABS_DOCUMENTS = 0,
	/* Fixed pages. */
	BTRC_SHIM_TABS_PAGES
};

/* A tab view: a bar of tabs over the selected tab's host. Tabs have the
 * caller's numbers. Events: TAB_SELECTED (data1 the tab),
 * TAB_CLOSE_REQUESTED (data1 the tab), TAB_MOVED (data1 the tab, data2 its
 * new index) and TAB_ADD_REQUESTED. */
BtrcShimControlRef btrcShimTabsCreate(unsigned int id, int style);
/* The tab's host, owned by the tab view. */
BtrcShimControlRef btrcShimTabsInsert(BtrcShimControlRef tabs, int index, int tab, const char* label, const char* symbol, bool closable);
void btrcShimTabsRemove(BtrcShimControlRef tabs, int tab);
void btrcShimTabsSelect(BtrcShimControlRef tabs, int tab);
void btrcShimTabsSetLabel(BtrcShimControlRef tabs, int tab, const char* label);
void btrcShimTabsSetAddButton(BtrcShimControlRef tabs, bool shown);

/* A window's system backdrop. */
enum BtrcShimBackdrop {
	BTRC_SHIM_BACKDROP_NONE = 0,
	/* The window's base material (Mica on Windows). */
	BTRC_SHIM_BACKDROP_BASE,
	/* The base material for tabbed windows (Mica Alt). */
	BTRC_SHIM_BACKDROP_ALTERNATE,
	/* The material of transient surfaces (acrylic). */
	BTRC_SHIM_BACKDROP_TRANSIENT
};

/* Sets a window's backdrop (BtrcShimBackdrop). False where the toolkit
 * cannot, and btrcShimBackdropLimitation says why. */
bool btrcShimWindowSetBackdrop(BtrcShimWindowRef window, int kind);
const char* btrcShimBackdropLimitation(void);

/* btrcShimListScrollToRow's alignment. */
enum BtrcShimListAlignment {
	BTRC_SHIM_LIST_START = 0,
	BTRC_SHIM_LIST_CENTER,
	BTRC_SHIM_LIST_END,
	/* Wherever it moves least to be fully visible. */
	BTRC_SHIM_LIST_NEAREST
};

/* A recycling list whose rows show BTRC's own controls: a UICollectionView
 * with a list layout on iOS. The toolkit keeps a pool of cells per row kind
 * and each row's kind and height. BTRC describes rows before each call that
 * adds or replaces them: btrcShimListStage describes the next row, and that
 * call takes the staged rows in order. A kind is a small number from 0.
 *
 * Cells have the toolkit's numbers, from 1, kept for the list's life, and a
 * cell only ever shows rows of one kind. LIST_BIND asks BTRC to show a row
 * in a cell: data1 the cell, data2 the row, x and y the cell's width and
 * height, clicks the generation. BTRC answers by placing the controls of
 * the row in the cell with btrcShimListBeginPlacement, btrcShimListPlace
 * and btrcShimListEndPlacement, in the cell's points; a control placed in a
 * cell leaves the window or cell it was placed in before. The height given
 * to btrcShimListBeginPlacement is the row's, which a row staged with a
 * height that is not positive takes.
 * LIST_UNBIND says a cell no longer shows a row: data1 the cell, data2 the
 * row it showed, clicks the generation.
 *
 * The generation counts, from 0, the calls that add, remove, move or replace
 * rows. Each such call announces every cell still shown with LIST_BIND under
 * the new generation, and LIST_UNBIND for every cell that showed a row and
 * no longer does, so BIND events of an older generation can be dropped. */
BtrcShimControlRef btrcShimListCreate(unsigned int id);
void btrcShimListStage(BtrcShimControlRef list, int kind, double height);
/* Replaces every row with `count` staged rows. */
void btrcShimListReload(BtrcShimControlRef list, int count);
/* Replaces `count` rows from `first` with as many staged rows; their cells
 * are asked for again. */
void btrcShimListReloadRows(BtrcShimControlRef list, int first, int count);
/* Inserts `count` staged rows at `index`. Each of these three keeps the row
 * at the top of the list where it is. */
void btrcShimListInsert(BtrcShimControlRef list, int index, int count);
void btrcShimListRemove(BtrcShimControlRef list, int index, int count);
void btrcShimListMove(BtrcShimControlRef list, int from, int to);
/* `alignment` is a BtrcShimListAlignment. */
void btrcShimListScrollToRow(BtrcShimControlRef list, int row, int alignment);
/* The first row shown, and one past the last; both 0 when none is. */
int btrcShimListFirstVisible(BtrcShimControlRef list);
int btrcShimListEndVisible(BtrcShimControlRef list);
void btrcShimListBeginPlacement(BtrcShimControlRef list, int cell, double height);
void btrcShimListPlace(BtrcShimControlRef list, int cell, BtrcShimControlRef control, double x, double y, double width, double height);
void btrcShimListEndPlacement(BtrcShimControlRef list, int cell);
/* How many rows the list reports to assistive technology. */
int btrcShimListAccessibleRowCount(BtrcShimControlRef list);
#endif
