#import "AppKitRecycledTable.h"
#import <objc/message.h>

/* Compiled without ARC, like the other first-party Objective-C sources. */

/* A cell: the view NSTableView reuses for rows of one kind. It holds the
 * program's slot for its life. Flipped, so the slot's frames count from the
 * top like the program's. */
@interface BTRCRecycledCell : NSTableCellView {
@public
	NSInteger number;
	NSInteger kind;
	/* The row it shows, or -1. */
	NSInteger row;
	/* YES while stored in BTRCRecycledTable's per-kind idle pool. */
	BOOL pooled;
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
	NSSize lastLaidOutSize;
}
@end

@interface BTRCRecycledTable () <NSTableViewDataSource, NSTableViewDelegate> {
	BTRCRecycledScrollView *_scroll;
	NSTableView *_table;
	NSTableColumn *_column;
	/* Every cell made, by number - 1. */
	NSMutableArray<BTRCRecycledCell *> *_cells;
	/* Per-kind idle pools of unbound cells reused across reloadData and scrolling. */
	NSMutableDictionary<NSNumber *, NSMutableArray<BTRCRecycledCell *> *> *_idleByKind;
	NSInteger _rows;
	NSInteger _request;
	NSInteger _requestCell;
	NSInteger _requestRow;
	NSInteger _requestKind;
	double _requestWidth;
	double _requestHeight;
	NSInteger _answeredKind;
	double _answeredHeight;
	/* How deep requests nest, and rows whose heights changed meanwhile. */
	NSInteger _depth;
	NSMutableIndexSet *_changedHeights;
	BOOL _closed;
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
	lastLaidOutSize = NSZeroSize;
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
		lastLaidOutSize = NSZeroSize;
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
	if (row >= 0 && table != nil && !NSEqualSizes(before, size)) [table cell:self resizedTo:size];
}
@end

@implementation BTRCRecycledTable
- (instancetype)init {
	self = [super init];
	if (self == nil) return nil;
	_cells = [[NSMutableArray alloc] init];
	_idleByKind = [[NSMutableDictionary alloc] init];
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
	[_idleByKind release];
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
- (void)send:(NSInteger)request cell:(NSInteger)cell row:(NSInteger)row kind:(NSInteger)kind width:(double)width height:(double)height {
	id target = self.target;
	SEL action = self.action;
	if (_closed || target == nil || action == NULL) return;
	NSInteger savedRequest = _request, savedCell = _requestCell, savedRow = _requestRow, savedKind = _requestKind;
	double savedWidth = _requestWidth, savedHeight = _requestHeight;
	_request = request;
	_requestCell = cell;
	_requestRow = row;
	_requestKind = kind;
	_requestWidth = width;
	_requestHeight = height;
	_depth++;
	((void (*)(id, SEL, id))objc_msgSend)(target, action, self);
	_depth--;
	_request = savedRequest;
	_requestCell = savedCell;
	_requestRow = savedRow;
	_requestKind = savedKind;
	_requestWidth = savedWidth;
	_requestHeight = savedHeight;
	if (_depth == 0 && [_changedHeights count] > 0) [self performSelector:@selector(flushHeights) withObject:nil afterDelay:0.0];
}

- (NSInteger)kindOfRow:(NSInteger)row {
	_answeredKind = 0;
	[self send:BtrcRecycledRequestKind cell:0 row:row kind:0 width:0.0 height:0.0];
	return _answeredKind < 0 ? 0 : _answeredKind;
}

- (void)unbindCell:(BTRCRecycledCell *)cell {
	if (cell->row < 0) return;
	cell->row = -1;
	[self send:BtrcRecycledRequestUnbind cell:cell->number row:-1 kind:cell->kind width:0.0 height:0.0];
}

- (void)poolCell:(BTRCRecycledCell *)cell {
	if (_closed || cell == nil || cell->pooled) return;
	cell->hostRowView = nil;
	[self unbindCell:cell];
	/* Detach from the NSTableRowView immediately so AppKit never reuses a
	 * pooled NSTableRowView with a stale column-0 cell still attached (which
	 * would skip tableView:viewForTableColumn:row: on scroll/reload). */
	if ([cell superview] != nil) [cell removeFromSuperview];
	NSNumber *key = [NSNumber numberWithInteger:cell->kind];
	NSMutableArray<BTRCRecycledCell *> *bucket = [_idleByKind objectForKey:key];
	if (bucket == nil) {
		bucket = [[NSMutableArray alloc] init];
		[_idleByKind setObject:bucket forKey:key];
		[bucket release];
	}
	cell->pooled = YES;
	[bucket addObject:cell];
}

- (nullable BTRCRecycledCell *)popPooledCellForKind:(NSInteger)kind {
	NSNumber *key = [NSNumber numberWithInteger:kind];
	NSMutableArray<BTRCRecycledCell *> *bucket = [_idleByKind objectForKey:key];
	if (bucket == nil || [bucket count] == 0) return nil;
	BTRCRecycledCell *cell = [[[bucket lastObject] retain] autorelease];
	[bucket removeLastObject];
	cell->pooled = NO;
	cell->hostRowView = nil;
	if ([cell superview] != nil) [cell removeFromSuperview];
	return cell;
}

- (void)cell:(BTRCRecycledCell *)cell resizedTo:(NSSize)size {
	[self send:BtrcRecycledRequestLayout cell:cell->number row:cell->row kind:cell->kind width:size.width height:size.height];
}

- (NSInteger)numberOfRowsInTableView:(NSTableView *)tableView {
	(void)tableView;
	return _rows;
}

- (CGFloat)tableView:(NSTableView *)tableView heightOfRow:(NSInteger)row {
	(void)tableView;
	_answeredHeight = 44.0;
	[self send:BtrcRecycledRequestHeight cell:0 row:row kind:0 width:0.0 height:0.0];
	return _answeredHeight > 0.0 ? _answeredHeight : 1.0;
}

- (nullable NSView *)tableView:(NSTableView *)tableView viewForTableColumn:(nullable NSTableColumn *)tableColumn row:(NSInteger)row {
	(void)tableColumn;
	NSInteger kind = [self kindOfRow:row];
	/* The cell the row shows now, when it is replaced in-place by reloadRowsFrom:. */
	BTRCRecycledCell *shown = (BTRCRecycledCell *)[tableView viewAtColumn:0 row:row makeIfNecessary:NO];
	BTRCRecycledCell *cell = [self popPooledCellForKind:kind];
	if (cell == nil) {
		cell = [[[BTRCRecycledCell alloc] initWithFrame:NSMakeRect(0.0, 0.0, [_column width], [tableView rectOfRow:row].size.height)] autorelease];
		/* Omit NSUserInterfaceItemIdentifier so BTRCRecycledTable owns cell
		 * pooling exclusively in _idleByKind across reloadData and scrolling
		 * without colliding with AppKit's private reuse queue (#367). */
		cell->kind = kind;
		cell->row = -1;
		cell->pooled = NO;
		cell->hostRowView = nil;
		cell->table = self;
		[_cells addObject:cell];
		cell->number = (NSInteger)[_cells count];
		[self send:BtrcRecycledRequestCreate cell:cell->number row:row kind:kind width:0.0 height:0.0];
	}
	if (shown != nil && shown != cell && [shown isKindOfClass:[BTRCRecycledCell class]] && shown->row == row) {
		NSView *shownSuper = [shown superview];
		NSTableRowView *existingRowView = [shownSuper isKindOfClass:[NSTableRowView class]] ? (NSTableRowView *)shownSuper : nil;
		[self poolCell:shown];
		cell->hostRowView = existingRowView;
	}
	[self unbindCell:cell];
	NSRect frame = [tableView rectOfRow:row];
	if (!NSEqualSizes([cell frame].size, frame.size)) [cell setFrameSize:frame.size];
	cell->row = row;
	[self send:BtrcRecycledRequestBind cell:cell->number row:row kind:kind width:frame.size.width height:frame.size.height];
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
		if (view != nil && [view isKindOfClass:[BTRCRecycledCell class]] && ((BTRCRecycledCell *)view)->row >= 0) ((BTRCRecycledCell *)view)->row = row;
	}];
}

/* The row at the top, and how far into it the top is; -1 at the very top,
 * where rows inserted above show. */
- (NSInteger)anchorInto:(double *)into {
	NSRect visible = [_table visibleRect];
	*into = 0.0;
	if (NSMinY(visible) <= 0.0) return -1;
	NSInteger row = [_table rowAtPoint:NSMakePoint(NSMinX(visible), NSMinY(visible))];
	*into = row >= 0 ? NSMinY(visible) - NSMinY([_table rectOfRow:row]) : 0.0;
	return row;
}

- (BOOL)scrollToTop:(double)top {
	NSClipView *clip = [_scroll contentView];
	NSRect bounds = [clip bounds];
	double limit = NSHeight([_table frame]) - NSHeight(bounds);
	if (top > limit) top = limit;
	if (top < 0.0) top = 0.0;
	if (fabs(top - NSMinY(bounds)) < 0.5) return NO;
	[clip scrollToPoint:NSMakePoint(0.0, top)];
	[_scroll reflectScrolledClipView:clip];
	return YES;
}

- (void)keepAnchor:(NSInteger)row into:(double)into {
	if (row < 0 || row >= _rows) return;
	[self scrollToTop:NSMinY([_table rectOfRow:row]) + into];
}

- (void)setRowCount:(NSInteger)count {
	_rows = count < 0 ? 0 : count;
	[_changedHeights removeAllIndexes];
	/* Unbind, detach, and pool every existing cell before reloadData discards
	 * the previous row views so the next layout reuses slots in place (#367). */
	for (BTRCRecycledCell *cell in _cells) [self poolCell:cell];
	[_table reloadData];
}

- (void)reloadRowsFrom:(NSInteger)first count:(NSInteger)count {
	if (first < 0 || count <= 0 || first + count > _rows) return;
	NSMutableIndexSet *replaced = [NSMutableIndexSet indexSet];
	NSMutableIndexSet *resized = [NSMutableIndexSet indexSet];
	for (NSInteger row = first; row < first + count; row++) {
		NSView *view = [_table viewAtColumn:0 row:row makeIfNecessary:NO];
		if (view != nil && [view isKindOfClass:[BTRCRecycledCell class]] && ((BTRCRecycledCell *)view)->kind != [self kindOfRow:row]) [replaced addIndex:(NSUInteger)row];
		CGFloat expected = [self tableView:_table heightOfRow:row];
		if (fabs((double)expected - (double)NSHeight([_table rectOfRow:row])) >= 0.5) [resized addIndex:(NSUInteger)row];
	}
	if ([resized count] > 0) [_table noteHeightOfRowsWithIndexesChanged:resized];
	if ([replaced count] > 0) [_table reloadDataForRowIndexes:replaced columnIndexes:[NSIndexSet indexSetWithIndex:0]];
}

- (void)insertRowsAt:(NSInteger)index count:(NSInteger)count {
	if (index < 0 || index > _rows || count <= 0) return;
	double into = 0.0;
	NSInteger anchor = [self anchorInto:&into];
	_rows += count;
	[_table insertRowsAtIndexes:[NSIndexSet indexSetWithIndexesInRange:NSMakeRange((NSUInteger)index, (NSUInteger)count)] withAnimation:NSTableViewAnimationEffectNone];
	[self renumber];
	if (anchor >= 0) [self keepAnchor:anchor >= index ? anchor + count : anchor into:into];
}

- (void)removeRowsAt:(NSInteger)index count:(NSInteger)count {
	if (index < 0 || count <= 0 || index + count > _rows) return;
	double into = 0.0;
	NSInteger anchor = [self anchorInto:&into];
	_rows -= count;
	[_table removeRowsAtIndexes:[NSIndexSet indexSetWithIndexesInRange:NSMakeRange((NSUInteger)index, (NSUInteger)count)] withAnimation:NSTableViewAnimationEffectNone];
	[self renumber];
	if (anchor >= 0) {
		NSInteger moved = anchor;
		if (anchor >= index + count) {
			moved = anchor - count;
		} else if (anchor >= index) {
			moved = index;
			into = 0.0;
		}
		if (moved >= _rows) moved = _rows - 1;
		[self keepAnchor:moved into:into];
	}
}

- (void)moveRowFrom:(NSInteger)from to:(NSInteger)to {
	if (from < 0 || from >= _rows || to < 0 || to >= _rows || from == to) return;
	double into = 0.0;
	NSInteger anchor = [self anchorInto:&into];
	[_table moveRowAtIndex:from toIndex:to];
	[self renumber];
	if (anchor >= 0) {
		NSInteger moved = anchor;
		if (anchor == from) {
			moved = to;
		} else if (from < to && anchor > from && anchor <= to) {
			moved = anchor - 1;
		} else if (from > to && anchor >= to && anchor < from) {
			moved = anchor + 1;
		}
		[self keepAnchor:moved into:into];
	}
}

- (void)scrollToRow:(NSInteger)row alignment:(NSInteger)alignment {
	if (row < 0 || row >= _rows) return;
	NSClipView *clip = [_scroll contentView];
	NSRect clipBounds = [clip bounds];
	double height = NSHeight(clipBounds);
	double currentTop = NSMinY(clipBounds);
	NSRect rect = [_table rectOfRow:row];
	double top = currentTop;
	switch (alignment) {
	case BtrcRecycledAlignCenter: top = NSMinY(rect) - (height - NSHeight(rect)) / 2.0; break;
	case BtrcRecycledAlignEnd: top = NSMaxY(rect) - height; break;
	case BtrcRecycledAlignNearest:
		if (NSMinY(rect) < currentTop) {
			top = NSMinY(rect);
		} else if (NSMaxY(rect) > currentTop + height) {
			top = NSMaxY(rect) - height;
		} else {
			return;
		}
		break;
	default: top = NSMinY(rect); break;
	}
	if ([self scrollToTop:top]) [self layoutRows];
}

- (void)setPreferredWidth:(double)width height:(double)height {
	NSSize next = NSMakeSize(width > 0.0 ? (CGFloat)width : NSViewNoIntrinsicMetric,
	                         height > 0.0 ? (CGFloat)height : NSViewNoIntrinsicMetric);
	if (NSEqualSizes(_scroll->preferredSize, next)) return;
	_scroll->preferredSize = next;
	[_scroll invalidateIntrinsicContentSize];
}

- (void)scrollViewDidLayout {
	if (_closed || _depth > 0) return;
	NSSize size = [_scroll contentSize];
	if (size.width <= 0.0 || size.height <= 0.0) return;
	if (fabs((double)size.width - (double)[_column width]) >= 0.5) [_column setWidth:size.width];
	if (!NSEqualSizes(_scroll->lastLaidOutSize, size)) {
		_scroll->lastLaidOutSize = size;
		[_table layoutSubtreeIfNeeded];
	}
}

- (void)layoutRows {
	if (_closed) return;
	[_scroll layoutSubtreeIfNeeded];
	NSSize size = [_scroll contentSize];
	if (size.width > 0.0 && fabs((double)size.width - (double)[_column width]) >= 0.5) [_column setWidth:size.width];
	if (size.width > 0.0 && size.height > 0.0) _scroll->lastLaidOutSize = size;
	[_table layoutSubtreeIfNeeded];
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
	if (_closed || [_changedHeights count] == 0) return;
	NSIndexSet *rows = [[_changedHeights copy] autorelease];
	[_changedHeights removeAllIndexes];
	[_table noteHeightOfRowsWithIndexesChanged:rows];
}

- (void)noteHeightChangedForRow:(NSInteger)row {
	if (row < 0 || row >= _rows) return;
	[_changedHeights addIndex:(NSUInteger)row];
	if (_depth == 0) [self flushHeights];
}

/* VoiceOver reads the row count as AXRowCount, and the rows as AXRows. */
- (NSInteger)accessibleRowCount {
	NSInteger count = [_table accessibilityRowCount];
	if (count > 0 || _rows == 0) return count;
	return (NSInteger)[[_table accessibilityRows] count];
}

- (NSInteger)rowCount {
	return _rows;
}

- (NSView *)cellView:(NSInteger)cell {
	if (cell < 1 || cell > (NSInteger)[_cells count]) return _table;
	return [_cells objectAtIndex:(NSUInteger)(cell - 1)];
}

- (NSInteger)takeRequest {
	return _request;
}

- (NSInteger)requestCell {
	return _requestCell;
}

- (NSInteger)requestRow {
	return _requestRow;
}

- (NSInteger)requestKind {
	return _requestKind;
}

- (double)requestWidth {
	return _requestWidth;
}

- (double)requestHeight {
	return _requestHeight;
}

- (void)answerKind:(NSInteger)kind {
	_answeredKind = kind;
}

- (void)answerHeight:(double)height {
	_answeredHeight = height;
}

- (void)close {
	if (_closed) return;
	for (BTRCRecycledCell *cell in _cells) {
		cell->hostRowView = nil;
		cell->pooled = NO;
		[self unbindCell:cell];
	}
	[_idleByKind removeAllObjects];
	_closed = YES;
	_scroll->owner = nil;
	[NSObject cancelPreviousPerformRequestsWithTarget:self];
	[_table setDataSource:nil];
	[_table setDelegate:nil];
	self.target = nil;
	self.action = NULL;
}
@end
