#import "AppKitRecycledTable.h"
#import <objc/message.h>
#include "AppKitRecycledTablePolicy.generated.h"

_Static_assert((int)BtrcRecycledAlignCenter == BTRC_ROW_CENTER &&
	(int)BtrcRecycledAlignEnd == BTRC_ROW_END &&
	(int)BtrcRecycledAlignNearest == BTRC_ROW_NEAREST, "Recycled table alignment ABI");

/* Compiled without ARC, like the other first-party Objective-C sources. */

/* A cell: the view NSTableView reuses for rows of one kind. It holds the
 * program's slot for its life. Flipped, so the slot's frames count from the
 * top like the program's. */
@interface BTRCRecycledCell : NSTableCellView {
@public
	BtrcRowSlot slot;
	/* Not retained: the NSTableRowView currently hosting this cell, if any. */
	NSTableRowView *hostRowView;
	/* Not retained: the table outlives its cells' use. */
	BTRCRecycledTable *table;
}
@end

@class BTRCRecycledTable;

/* Scroll view hosting the recycled table: reports an explicit intrinsic size
 * to Auto Layout stacks and triggers row layout whenever its content bounds
 * change, so RecycledViewList renders rows inside IStack/UI.column containers
 * as well as manual arrange() layouts. */
@interface BTRCRecycledScrollView : NSScrollView {
@public
	/* Not retained: the table owns this scroll view. */
	BTRCRecycledTable *owner;
	NSSize preferredSize;
	BtrcRowLayout rowLayout;
}
@end

@interface BTRCRecycledTable () <NSTableViewDataSource, NSTableViewDelegate> {
	BTRCRecycledScrollView *_scroll;
	NSTableView *_table;
	NSTableColumn *_column;
	/* Every cell made, by number - 1. */
	NSMutableArray<BTRCRecycledCell *> *_cells;
	BtrcRowTable _state;
	NSMutableIndexSet *_changedHeights;
}
- (void)cell:(BTRCRecycledCell *)cell resizedTo:(NSSize)size;
- (void)scrollViewDidLayout;
@end

@implementation BTRCRecycledScrollView
- (instancetype)initWithFrame:(NSRect)frame {
	self = [super initWithFrame:frame];
	if (self == nil) return nil;
	owner = nil;
	preferredSize = NSMakeSize(NSViewNoIntrinsicMetric, NSViewNoIntrinsicMetric);
	rowLayout = (BtrcRowLayout){0};
	return self;
}

- (NSSize)intrinsicContentSize {
	return preferredSize;
}

- (void)layout {
	[super layout];
	if (owner != nil) [owner scrollViewDidLayout];
}

- (void)viewDidMoveToWindow {
	[super viewDidMoveToWindow];
	if ([self window] != nil && owner != nil) {
		rowLayout = (BtrcRowLayout){0};
		[self setNeedsLayout:YES];
	}
}
@end

@implementation BTRCRecycledCell
- (BOOL)isFlipped {
	return YES;
}

- (void)viewDidMoveToWindow {
	[super viewDidMoveToWindow];
	NSWindow *window = [self window];
	if (window != nil) { [window setAcceptsMouseMovedEvents:YES]; }
}

- (void)setFrameSize:(NSSize)size {
	NSSize before = [self frame].size;
	[super setFrameSize:size];
	if (slot.row >= 0 && table != nil && !NSEqualSizes(before, size)) [table cell:self resizedTo:size];
}
@end

@implementation BTRCRecycledTable
- (instancetype)init {
	self = [super init];
	if (self == nil) return nil;
	_cells = [[NSMutableArray alloc] init];
	_changedHeights = [[NSMutableIndexSet alloc] init];
	_scroll = [[BTRCRecycledScrollView alloc] initWithFrame:NSMakeRect(0.0, 0.0, 320.0, 480.0)];
	_scroll->owner = self;
	[_scroll setHasVerticalScroller:YES];
	[_scroll setHasHorizontalScroller:NO];
	[_scroll setAutohidesScrollers:YES];
	[_scroll setAutomaticallyAdjustsContentInsets:NO];
	[_scroll setDrawsBackground:NO];
	_table = [[NSTableView alloc] initWithFrame:NSMakeRect(0.0, 0.0, 320.0, 480.0)];
	_column = [[NSTableColumn alloc] initWithIdentifier:@"btrc.rows"];
	[_column setResizingMask:NSTableColumnAutoresizingMask];
	[_table addTableColumn:_column];
	[_table setHeaderView:nil];
	[_table setColumnAutoresizingStyle:NSTableViewUniformColumnAutoresizingStyle];
	[_table setIntercellSpacing:NSMakeSize(0.0, 0.0)];
	[_table setStyle:NSTableViewStylePlain];
	[_table setBackgroundColor:[NSColor clearColor]];
	[_table setUsesAutomaticRowHeights:NO];
	[_table setAccessibilityLabel:@"Rows"];
	[_table setDataSource:self];
	[_table setDelegate:self];
	[_scroll setDocumentView:_table];
	[_column setWidth:[_scroll contentSize].width];
	return self;
}

- (void)dealloc {
	_scroll->owner = nil;
	[_table setDataSource:nil];
	[_table setDelegate:nil];
	for (BTRCRecycledCell *cell in _cells) {
		cell->table = nil;
		cell->hostRowView = nil;
	}
	[_cells release];
	[_changedHeights release];
	[_column release];
	[_table release];
	[_scroll release];
	[super dealloc];
}

- (NSView *)view {
	return _scroll;
}

/* Sends a request and waits for its answer: the target answers before the
 * send returns. A request made while one is answered keeps the outer one. */
- (BtrcRowAnswer)send:(NSInteger)request cell:(NSInteger)cell row:(NSInteger)row kind:(NSInteger)kind width:(double)width height:(double)height {
	id target = self.target;
	SEL action = self.action;
	BtrcRowRequest previous = btrcRowBegin(&_state, request, cell, row, kind, width, height);
	if (!_state.closed && target != nil && action != NULL) {
		((void (*)(id, SEL, id))objc_msgSend)(target, action, self);
	}
	BtrcRowAnswer answer = btrcRowEnd(&_state, &previous);
	if ([_changedHeights count] > 0 && btrcRowScheduleFlush(&_state)) {
		[self performSelector:@selector(flushHeights) withObject:nil afterDelay:0.0];
	}
	return answer;
}

- (NSInteger)kindOfRow:(NSInteger)row {
	BtrcRowAnswer answer = [self send:BtrcRecycledRequestKind cell:0 row:row kind:0 width:0.0 height:0.0];
	return (NSInteger)answer.kind;
}

- (void)unbindCell:(BTRCRecycledCell *)cell {
	if (!btrcRowUnbind(&cell->slot)) return;
	[self send:BtrcRecycledRequestUnbind cell:cell->slot.number row:-1 kind:cell->slot.kind width:0.0 height:0.0];
}

- (void)poolCell:(BTRCRecycledCell *)cell {
	if (_state.closed || cell == nil || !btrcRowDetach(&cell->slot)) return;
	cell->hostRowView = nil;
	[self unbindCell:cell];
	/* Detach from the NSTableRowView immediately so AppKit never reuses a
	 * pooled NSTableRowView with a stale column-0 cell still attached (which
	 * would skip tableView:viewForTableColumn:row: on scroll/reload). */
	if ([cell superview] != nil) [cell removeFromSuperview];
	if (!_state.closed) btrcRowReturn(&_state.pool, &cell->slot);
}

- (nullable BTRCRecycledCell *)popPooledCellForKind:(NSInteger)kind {
	int64_t number = btrcRowTake(&_state.pool, kind);
	if (number == 0) return nil;
	BTRCRecycledCell *cell = [_cells objectAtIndex:(NSUInteger)(number - 1)];
	cell->hostRowView = nil;
	if ([cell superview] != nil) [cell removeFromSuperview];
	return cell;
}

- (void)cell:(BTRCRecycledCell *)cell resizedTo:(NSSize)size {
	[self send:BtrcRecycledRequestLayout cell:cell->slot.number row:cell->slot.row kind:cell->slot.kind width:size.width height:size.height];
}

- (NSInteger)numberOfRowsInTableView:(NSTableView *)tableView {
	(void)tableView;
	return _state.rows;
}

- (CGFloat)tableView:(NSTableView *)tableView heightOfRow:(NSInteger)row {
	(void)tableView;
	BtrcRowAnswer answer = [self send:BtrcRecycledRequestHeight cell:0 row:row kind:0 width:0.0 height:0.0];
	return answer.height;
}

- (nullable NSView *)tableView:(NSTableView *)tableView viewForTableColumn:(nullable NSTableColumn *)tableColumn row:(NSInteger)row {
	(void)tableColumn;
	NSInteger kind = [self kindOfRow:row];
	/* The cell the row shows now, when it is replaced in-place by reloadRowsFrom:. */
	BTRCRecycledCell *shown = (BTRCRecycledCell *)[tableView viewAtColumn:0 row:row makeIfNecessary:NO];
	BTRCRecycledCell *cell = [self popPooledCellForKind:kind];
	if (cell == nil) {
		cell = [[[BTRCRecycledCell alloc] initWithFrame:NSMakeRect(0.0, 0.0, [_column width], [tableView rectOfRow:row].size.height)] autorelease];
		/* No identifier: only our per-kind pool may recycle these cells. */
		cell->table = self;
		[_cells addObject:cell];
		btrcRowCreate(&cell->slot, (int64_t)[_cells count], kind);
		[self send:BtrcRecycledRequestCreate cell:cell->slot.number row:row kind:kind width:0.0 height:0.0];
	}
	if (shown != nil && shown != cell && [shown isKindOfClass:[BTRCRecycledCell class]] && shown->slot.row == row) {
		NSView *shownSuper = [shown superview];
		NSTableRowView *existingRowView = [shownSuper isKindOfClass:[NSTableRowView class]] ? (NSTableRowView *)shownSuper : nil;
		[self poolCell:shown];
		cell->hostRowView = existingRowView;
	}
	[self unbindCell:cell];
	NSRect frame = [tableView rectOfRow:row];
	if (!NSEqualSizes([cell frame].size, frame.size)) [cell setFrameSize:frame.size];
	cell->slot.row = row;
	[self send:BtrcRecycledRequestBind cell:cell->slot.number row:row kind:kind width:frame.size.width height:frame.size.height];
	return cell;
}

- (void)tableView:(NSTableView *)tableView didAddRowView:(NSTableRowView *)rowView forRow:(NSInteger)row {
	(void)tableView;
	(void)row;
	NSView *view = [rowView numberOfColumns] > 0 ? [rowView viewAtColumn:0] : nil;
	if (view != nil && [view isKindOfClass:[BTRCRecycledCell class]]) {
		((BTRCRecycledCell *)view)->hostRowView = rowView;
	}
}

- (void)tableView:(NSTableView *)tableView didRemoveRowView:(NSTableRowView *)rowView forRow:(NSInteger)row {
	(void)tableView;
	(void)row;
	NSView *view = [rowView numberOfColumns] > 0 ? [rowView viewAtColumn:0] : nil;
	if (view != nil && [view isKindOfClass:[BTRCRecycledCell class]]) {
		BTRCRecycledCell *cell = (BTRCRecycledCell *)view;
		if ([cell superview] == rowView || ([cell superview] == nil && cell->hostRowView == rowView)) {
			[self poolCell:cell];
		}
	}
}

/* Rows that kept their views moved: each cell learns its row again. */
- (void)renumber {
	[_table enumerateAvailableRowViewsUsingBlock:^(NSTableRowView *rowView, NSInteger row) {
		NSView *view = [rowView numberOfColumns] > 0 ? [rowView viewAtColumn:0] : nil;
		if (view != nil && [view isKindOfClass:[BTRCRecycledCell class]] && ((BTRCRecycledCell *)view)->slot.row >= 0) ((BTRCRecycledCell *)view)->slot.row = row;
	}];
}

/* The row at the top, and how far into it the top is; -1 at the very top,
 * where rows inserted above show. */
- (BtrcRowAnchor)anchor {
	NSRect visible = [_table visibleRect];
	BtrcRowAnchor anchor = {-1, 0.0};
	if (NSMinY(visible) <= 0.0) return anchor;
	anchor.row = [_table rowAtPoint:NSMakePoint(NSMinX(visible), NSMinY(visible))];
	if (anchor.row >= 0) anchor.offset = NSMinY(visible) - NSMinY([_table rectOfRow:anchor.row]);
	return anchor;
}

- (BOOL)scrollToTop:(double)top {
	NSClipView *clip = [_scroll contentView];
	NSRect bounds = [clip bounds];
	if (!btrcRowScroll(&top, NSMinY(bounds), NSHeight([_table frame]), NSHeight(bounds))) return NO;
	[clip scrollToPoint:NSMakePoint(0.0, top)];
	[_scroll reflectScrolledClipView:clip];
	return YES;
}

- (void)keepAnchor:(BtrcRowAnchor)anchor {
	if (!btrcRowValid(&_state, anchor.row)) return;
	[self scrollToTop:NSMinY([_table rectOfRow:anchor.row]) + anchor.offset];
}

- (void)setRowCount:(NSInteger)count {
	_state.rows = count < 0 ? 0 : count;
	[_changedHeights removeAllIndexes];
	/* Unbind, detach, and pool every existing cell before reloadData discards
	 * the previous row views so the next layout reuses slots in place (#367). */
	for (BTRCRecycledCell *cell in _cells) [self poolCell:cell];
	[_table reloadData];
}

- (void)reloadRowsFrom:(NSInteger)first count:(NSInteger)count {
	if (!btrcRowRange(&_state, first, count)) return;
	NSMutableIndexSet *replaced = [NSMutableIndexSet indexSet];
	NSMutableIndexSet *resized = [NSMutableIndexSet indexSet];
	for (NSInteger row = first; row < first + count; row++) {
		NSView *view = [_table viewAtColumn:0 row:row makeIfNecessary:NO];
		if (view != nil && [view isKindOfClass:[BTRCRecycledCell class]] && ((BTRCRecycledCell *)view)->slot.kind != [self kindOfRow:row]) [replaced addIndex:(NSUInteger)row];
		CGFloat expected = [self tableView:_table heightOfRow:row];
		if (btrcRowChanged(expected, NSHeight([_table rectOfRow:row]))) [resized addIndex:(NSUInteger)row];
	}
	if ([resized count] > 0) [_table noteHeightOfRowsWithIndexesChanged:resized];
	if ([replaced count] > 0) [_table reloadDataForRowIndexes:replaced columnIndexes:[NSIndexSet indexSetWithIndex:0]];
}

- (void)insertRowsAt:(NSInteger)index count:(NSInteger)count {
	if (!btrcRowInsertable(&_state, index, count)) return;
	BtrcRowAnchor anchor = [self anchor];
	btrcRowsInserted(&_state, &anchor, index, count);
	[_table insertRowsAtIndexes:[NSIndexSet indexSetWithIndexesInRange:NSMakeRange((NSUInteger)index, (NSUInteger)count)] withAnimation:NSTableViewAnimationEffectNone];
	[self renumber];
	[self keepAnchor:anchor];
}

- (void)removeRowsAt:(NSInteger)index count:(NSInteger)count {
	if (!btrcRowRange(&_state, index, count)) return;
	BtrcRowAnchor anchor = [self anchor];
	btrcRowsRemoved(&_state, &anchor, index, count);
	[_table removeRowsAtIndexes:[NSIndexSet indexSetWithIndexesInRange:NSMakeRange((NSUInteger)index, (NSUInteger)count)] withAnimation:NSTableViewAnimationEffectNone];
	[self renumber];
	[self keepAnchor:anchor];
}

- (void)moveRowFrom:(NSInteger)from to:(NSInteger)to {
	if (!btrcRowValid(&_state, from) || !btrcRowValid(&_state, to) || from == to) return;
	BtrcRowAnchor anchor = [self anchor];
	btrcRowMoved(&anchor, from, to);
	[_table moveRowAtIndex:from toIndex:to];
	[self renumber];
	[self keepAnchor:anchor];
}

- (void)scrollToRow:(NSInteger)row alignment:(NSInteger)alignment {
	if (!btrcRowValid(&_state, row)) return;
	NSRect bounds = [[_scroll contentView] bounds];
	NSRect rect = [_table rectOfRow:row];
	double top = btrcRowAlign(alignment, NSMinY(rect), NSHeight(rect), NSMinY(bounds), NSHeight(bounds));
	if ([self scrollToTop:top]) [self layoutRows];
}

- (void)setPreferredWidth:(double)width height:(double)height {
	NSSize next = NSMakeSize(width > 0.0 ? (CGFloat)width : NSViewNoIntrinsicMetric,
	                         height > 0.0 ? (CGFloat)height : NSViewNoIntrinsicMetric);
	if (NSEqualSizes(_scroll->preferredSize, next)) return;
	_scroll->preferredSize = next;
	[_scroll invalidateIntrinsicContentSize];
}

- (void)layoutRowsForced:(BOOL)force {
	if (_state.closed || (!force && _state.depth > 0)) return;
	if (force) [_scroll layoutSubtreeIfNeeded];
	NSSize size = [_scroll contentSize];
	btrcRowLayout(&_scroll->rowLayout, size.width, size.height, [_column width], force);
	BtrcRowLayout layout = _scroll->rowLayout;
	if (layout.resizeColumn) [_column setWidth:size.width];
	if (layout.layoutRows) [_table layoutSubtreeIfNeeded];
}

- (void)scrollViewDidLayout {
	[self layoutRowsForced:NO];
}

- (void)layoutRows {
	[self layoutRowsForced:YES];
}

- (NSInteger)firstVisibleRow {
	NSRange rows = [_table rowsInRect:[_table visibleRect]];
	return rows.length == 0 ? 0 : (NSInteger)rows.location;
}

- (NSInteger)endVisibleRow {
	NSRange rows = [_table rowsInRect:[_table visibleRect]];
	return rows.length == 0 ? 0 : (NSInteger)(rows.location + rows.length);
}

- (void)flushHeights {
	_state.flushPending = false;
	if (_state.closed || [_changedHeights count] == 0) return;
	NSIndexSet *rows = [[_changedHeights copy] autorelease];
	[_changedHeights removeAllIndexes];
	[_table noteHeightOfRowsWithIndexesChanged:rows];
}

- (void)noteHeightChangedForRow:(NSInteger)row {
	if (!btrcRowValid(&_state, row)) return;
	[_changedHeights addIndex:(NSUInteger)row];
	if (_state.depth == 0) [self flushHeights];
}

/* VoiceOver reads the row count as AXRowCount, and the rows as AXRows. */
- (NSInteger)accessibleRowCount {
	NSInteger count = [_table accessibilityRowCount];
	if (count > 0 || _state.rows == 0) return count;
	return (NSInteger)[[_table accessibilityRows] count];
}

- (NSInteger)rowCount {
	return _state.rows;
}

- (NSView *)cellView:(NSInteger)cell {
	if (cell < 1 || cell > (NSInteger)[_cells count]) return _table;
	return [_cells objectAtIndex:(NSUInteger)(cell - 1)];
}

- (NSInteger)takeRequest {
	return _state.current.request;
}

- (NSInteger)requestCell {
	return _state.current.cell;
}

- (NSInteger)requestRow {
	return _state.current.row;
}

- (NSInteger)requestKind {
	return _state.current.kind;
}

- (double)requestWidth {
	return _state.current.width;
}

- (double)requestHeight {
	return _state.current.height;
}

- (void)answerKind:(NSInteger)kind {
	_state.current.answer.kind = kind;
}

- (void)answerHeight:(double)height {
	_state.current.answer.height = height;
}

- (void)close {
	if (_state.closed) return;
	for (BTRCRecycledCell *cell in _cells) {
		cell->hostRowView = nil;
		[self unbindCell:cell];
	}
	_state.pool = (BtrcRowPool){0};
	_state.closed = YES;
	_scroll->owner = nil;
	[NSObject cancelPreviousPerformRequestsWithTarget:self];
	[_table setDataSource:nil];
	[_table setDelegate:nil];
	self.target = nil;
	self.action = NULL;
}
@end
