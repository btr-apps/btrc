#ifndef BTRC_APPKIT_RECYCLED_TABLE_H
#define BTRC_APPKIT_RECYCLED_TABLE_H
/* A view-based NSTableView for RecycledViewList: one column, no header, in
 * its own NSScrollView. Each cell is a BTRCRecycledCell, numbered from 1
 * and kept for the table's life, reused by NSTableView through
 * makeViewWithIdentifier:owner: under an identifier per row kind, so a cell
 * only ever shows rows of one kind.
 *
 * The table asks the program what it needs while AppKit lays rows out: a
 * row's kind and height, a new cell's slot, binding a cell to a row and
 * letting it go. Each request sends `action` to `target` on the main thread,
 * as a control does, and is answered before the send returns: the target
 * reads it with takeRequest and the request... getters, and answers a kind
 * or height with answerKind: or answerHeight:. With no target, rows have
 * kind 0 and height 44 and cells stay empty.
 *
 * The table keeps the row at the top where it is when rows are inserted,
 * removed or moved around it. Row heights it has asked for are kept until
 * noteHeightChangedForRow: or a reload. */
#import <AppKit/AppKit.h>

NS_ASSUME_NONNULL_BEGIN

typedef NS_ENUM(NSInteger, BtrcRecycledRequest) {
	BtrcRecycledRequestNone = 0,
	/* The kind of requestRow; answer with answerKind:. */
	BtrcRecycledRequestKind = 1,
	/* The height of requestRow; answer with answerHeight:. */
	BtrcRecycledRequestHeight = 2,
	/* Make the slot of requestCell, of requestKind, in cellView:. */
	BtrcRecycledRequestCreate = 3,
	/* requestCell shows requestRow at requestWidth by requestHeight. */
	BtrcRecycledRequestBind = 4,
	/* requestCell no longer shows a row. */
	BtrcRecycledRequestUnbind = 5,
	/* requestCell is now requestWidth by requestHeight. */
	BtrcRecycledRequestLayout = 6
};

/* Where scrollToRow:alignment: puts a row, matching RecycledRowAlignment. */
typedef NS_ENUM(NSInteger, BtrcRecycledAlignment) {
	BtrcRecycledAlignStart = 0,
	BtrcRecycledAlignCenter = 1,
	BtrcRecycledAlignEnd = 2,
	BtrcRecycledAlignNearest = 3
};

@interface BTRCRecycledTable : NSObject
@property(nonatomic, assign, nullable) id target;
@property(nonatomic, assign, nullable) SEL action;
/* The scroll view holding the table. */
- (NSView *)view;
/* Replaces every row with `count` rows of kinds and heights asked again. */
- (void)setRowCount:(NSInteger)count;
/* Asks the kinds and heights of rows again; a shown row whose kind changed
 * gets a cell of its new kind. */
- (void)reloadRowsFrom:(NSInteger)first count:(NSInteger)count;
- (void)insertRowsAt:(NSInteger)index count:(NSInteger)count;
- (void)removeRowsAt:(NSInteger)index count:(NSInteger)count;
- (void)moveRowFrom:(NSInteger)from to:(NSInteger)to;
/* `alignment` is a BtrcRecycledAlignment. */
- (void)scrollToRow:(NSInteger)row alignment:(NSInteger)alignment;
/* Lays the rows out now rather than at the next display, so the cells of
 * the rows in view are bound when it returns. */
- (void)layoutRows;
/* Sets the scroll view's preferred intrinsic size for Auto Layout containers. */
- (void)setPreferredWidth:(double)width height:(double)height;
/* The first row with a view, and one past the last; both 0 with none. */
- (NSInteger)firstVisibleRow;
- (NSInteger)endVisibleRow;
/* The row's height changed; the table asks for it again after the request
 * in progress, or at once when none is. */
- (void)noteHeightChangedForRow:(NSInteger)row;
/* How many rows the table reports to assistive technology. */
- (NSInteger)accessibleRowCount;
/* How many rows the table has. */
- (NSInteger)rowCount;
/* A cell's view, which holds its slot. */
- (NSView *)cellView:(NSInteger)cell;
/* The request in progress, a BtrcRecycledRequest. */
- (NSInteger)takeRequest;
- (NSInteger)requestCell;
- (NSInteger)requestRow;
- (NSInteger)requestKind;
- (double)requestWidth;
- (double)requestHeight;
- (void)answerKind:(NSInteger)kind;
- (void)answerHeight:(double)height;
/* Lets every cell go of its row and asks no more. */
- (void)close;
@end

NS_ASSUME_NONNULL_END

#endif
