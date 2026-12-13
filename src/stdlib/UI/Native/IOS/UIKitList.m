/* The shim's list family over UIKit (../Shim/ShimViews.h): a
 * UICollectionView with a plain list layout and a cell registration per row
 * kind, so UIKit pools cells per kind, scrolls them, and reads them to
 * VoiceOver. A cell asks for its row when it is about to show
 * (LIST_BIND) and lets it go when it stops (LIST_UNBIND); the program places
 * the controls of the row's slot in the cell's content view.
 *
 * The program's thread stages rows and gathers a cell's placement; both
 * cross to the main thread whole, as a window's placement does
 * (UIKitControls.m). */
#import "UIKitShimPrivate.h"
#include "../Shim/ShimViews.h"
#include <stdlib.h>
#include <string.h>

@class BtrcUIKitList;

/* A cell, numbered from 1 for the list's life; it shows rows of one kind. */
@interface BtrcUIKitListCell : UICollectionViewListCell {
@public
	NSInteger number;
	NSInteger kind;
	/* The row it shows, or -1. */
	NSInteger row;
	/* Not retained: the list owns its cells. */
	BtrcUIKitList* list;
	/* The slots of the controls placed in it. */
	NSMutableArray<BtrcUIKitSlot*>* slots;
}
@end

@interface BtrcUIKitList : UICollectionView <UICollectionViewDataSource, UICollectionViewDelegate> {
@public
	/* The control around the list; nil once it is destroyed. */
	BtrcUIKitControl* owner;
	/* The rows, on the main thread: each one's kind, its height (not
	 * positive to measure), and its measured height (0 until measured). */
	NSInteger count;
	NSInteger capacity;
	int* kinds;
	double* heights;
	double* measured;
	/* Staged rows, on the program's thread. */
	NSInteger stagedCount;
	NSInteger stagedCapacity;
	int* stagedKinds;
	double* stagedHeights;
	/* A cell's placement, on the program's thread. */
	NSInteger placingCell;
	double placingHeight;
	NSMutableArray<BtrcUIKitControl*>* placing;
	NSMutableData* placingFrames;
	NSMutableArray<UICollectionViewCellRegistration*>* registrations;
	NSMutableArray<BtrcUIKitListCell*>* cells;
	unsigned int generation;
	BOOL layoutPending;
}
- (double)heightOfRow:(NSInteger)row;
@end

@implementation BtrcUIKitListCell
- (void)dealloc {
	[slots release];
	[super dealloc];
}

- (UICollectionViewLayoutAttributes*)preferredLayoutAttributesFittingAttributes:(UICollectionViewLayoutAttributes*)attributes {
	UICollectionViewLayoutAttributes* fitted = [[attributes copy] autorelease];
	if (list != nil) {
		CGRect frame = fitted.frame;
		frame.size.height = [list heightOfRow:attributes.indexPath.item];
		fitted.frame = frame;
	}
	return fitted;
}
@end

static BOOL btrcUIKitListGrow(int** kinds, double** heights, double** measured, NSInteger* capacity, NSInteger needed) {
	if (needed <= *capacity) { return YES; }
	NSInteger grown = *capacity < 64 ? 64 : *capacity;
	while (grown < needed) { grown *= 2; }
	int* newKinds = realloc(*kinds, (size_t)grown * sizeof **kinds);
	if (newKinds == NULL) { return NO; }
	*kinds = newKinds;
	double* newHeights = realloc(*heights, (size_t)grown * sizeof **heights);
	if (newHeights == NULL) { return NO; }
	*heights = newHeights;
	if (measured != NULL) {
		double* newMeasured = realloc(*measured, (size_t)grown * sizeof **measured);
		if (newMeasured == NULL) { return NO; }
		*measured = newMeasured;
	}
	*capacity = grown;
	return YES;
}

@implementation BtrcUIKitList
- (instancetype)initList {
	UICollectionLayoutListConfiguration* configuration = [[[UICollectionLayoutListConfiguration alloc] initWithAppearance:UICollectionLayoutListAppearancePlain] autorelease];
	configuration.showsSeparators = NO;
	UICollectionViewCompositionalLayout* layout = [UICollectionViewCompositionalLayout layoutWithListConfiguration:configuration];
	self = [super initWithFrame:CGRectZero collectionViewLayout:layout];
	if (self == nil) { return nil; }
	registrations = [[NSMutableArray alloc] init];
	cells = [[NSMutableArray alloc] init];
	placing = [[NSMutableArray alloc] init];
	placingFrames = [[NSMutableData alloc] init];
	self.prefetchingEnabled = NO;
	self.dataSource = self;
	self.delegate = self;
	self.backgroundColor = UIColor.clearColor;
	return self;
}

- (void)dealloc {
	for (BtrcUIKitListCell* cell in cells) { cell->list = nil; }
	[cells release];
	[registrations release];
	[placing release];
	[placingFrames release];
	free(kinds);
	free(heights);
	free(measured);
	free(stagedKinds);
	free(stagedHeights);
	[super dealloc];
}

- (double)heightOfRow:(NSInteger)row {
	if (row < 0 || row >= count) { return 44.0; }
	if (heights[row] > 0.0) { return heights[row]; }
	return measured[row] > 0.0 ? measured[row] : 44.0;
}

/* Tells the program about a cell, under the current generation. */
- (void)push:(unsigned int)type cell:(BtrcUIKitListCell*)cell row:(NSInteger)row {
	if (owner == nil) { return; }
	BtrcShimEvent event;
	memset(&event, 0, sizeof event);
	event.type = type;
	event.window = owner->window == nil ? 0u : owner->window->identifier;
	event.control = owner->identifier;
	event.data1 = (int)cell->number;
	event.data2 = (int)row;
	event.x = (float)cell.bounds.size.width;
	event.y = (float)cell.bounds.size.height;
	event.clicks = generation;
	btrcUIKitPush(&event, NULL);
}

- (void)unbindCell:(BtrcUIKitListCell*)cell {
	if (cell->row < 0) { return; }
	NSInteger row = cell->row;
	cell->row = -1;
	[self push:BTRC_SHIM_EVENT_LIST_UNBIND cell:cell row:row];
}

- (void)bindCell:(BtrcUIKitListCell*)cell row:(NSInteger)row {
	if (cell->row >= 0 && cell->row != row) { [self unbindCell:cell]; }
	cell->row = row;
	[self push:BTRC_SHIM_EVENT_LIST_BIND cell:cell row:row];
}

/* A registration for every kind of the rows; UIKit wants them made before
 * any cell is asked for. */
- (void)registerKinds {
	for (NSInteger row = 0; row < count; row++) {
		while ((NSInteger)registrations.count <= kinds[row]) {
			NSInteger kind = (NSInteger)registrations.count;
			BtrcUIKitList* list = self;
			UICollectionViewCellRegistration* registration = [UICollectionViewCellRegistration registrationWithCellClass:BtrcUIKitListCell.class configurationHandler:^(__kindof UICollectionViewCell* made, NSIndexPath* path, id item) {
				(void)path;
				(void)item;
				BtrcUIKitListCell* cell = (BtrcUIKitListCell*)made;
				if (cell->number != 0) { return; }
				[list->cells addObject:cell];
				cell->number = (NSInteger)list->cells.count;
				cell->kind = kind;
				cell->row = -1;
				cell->list = list;
				cell->slots = [[NSMutableArray alloc] init];
			}];
			[registrations addObject:registration];
		}
	}
}

- (NSInteger)collectionView:(UICollectionView*)view numberOfItemsInSection:(NSInteger)section {
	(void)view;
	(void)section;
	return count;
}

- (UICollectionViewCell*)collectionView:(UICollectionView*)view cellForItemAtIndexPath:(NSIndexPath*)path {
	NSInteger kind = path.item < count ? kinds[path.item] : 0;
	if (kind >= (NSInteger)registrations.count) { kind = 0; }
	return [view dequeueConfiguredReusableCellWithRegistration:registrations[(NSUInteger)kind] forIndexPath:path item:@(path.item)];
}

- (void)collectionView:(UICollectionView*)view willDisplayCell:(UICollectionViewCell*)made forItemAtIndexPath:(NSIndexPath*)path {
	(void)view;
	BtrcUIKitListCell* cell = (BtrcUIKitListCell*)made;
	if (cell->row != path.item) { [self bindCell:cell row:path.item]; }
}

- (void)collectionView:(UICollectionView*)view didEndDisplayingCell:(UICollectionViewCell*)made forItemAtIndexPath:(NSIndexPath*)path {
	(void)view;
	(void)path;
	[self unbindCell:(BtrcUIKitListCell*)made];
}

/* After the rows changed: every cell shown is announced under the new
 * generation, and every other cell that showed a row lets it go. */
- (void)announce {
	[self layoutIfNeeded];
	NSArray<UICollectionViewCell*>* shown = self.visibleCells;
	for (BtrcUIKitListCell* cell in cells) {
		if ([shown indexOfObjectIdenticalTo:cell] == NSNotFound) {
			[self unbindCell:cell];
			continue;
		}
		NSIndexPath* path = [self indexPathForCell:cell];
		if (path == nil) {
			[self unbindCell:cell];
			continue;
		}
		if (cell->row >= 0 && cell->row != path.item) { [self unbindCell:cell]; }
		cell->row = path.item;
		[self push:BTRC_SHIM_EVENT_LIST_BIND cell:cell row:path.item];
	}
}

- (NSInteger)firstShown {
	NSInteger first = NSIntegerMax;
	for (NSIndexPath* path in self.indexPathsForVisibleItems) {
		if (path.item < first) { first = path.item; }
	}
	return first == NSIntegerMax ? -1 : first;
}

/* The row at the top and how far into it the top is; -1 at the very top. */
- (NSInteger)anchorInto:(double*)into {
	*into = 0.0;
	double top = self.contentOffset.y + self.adjustedContentInset.top;
	if (top <= 0.0) { return -1; }
	NSInteger row = [self firstShown];
	if (row < 0) { return -1; }
	UICollectionViewLayoutAttributes* attributes = [self.collectionViewLayout layoutAttributesForItemAtIndexPath:[NSIndexPath indexPathForItem:row inSection:0]];
	if (attributes == nil) { return -1; }
	*into = self.contentOffset.y - attributes.frame.origin.y;
	return row;
}

- (void)keepAnchor:(NSInteger)row into:(double)into {
	if (row < 0 || row >= count) { return; }
	[self layoutIfNeeded];
	UICollectionViewLayoutAttributes* attributes = [self.collectionViewLayout layoutAttributesForItemAtIndexPath:[NSIndexPath indexPathForItem:row inSection:0]];
	if (attributes == nil) { return; }
	double limit = self.contentSize.height + self.adjustedContentInset.bottom - self.bounds.size.height;
	double offset = attributes.frame.origin.y + into;
	if (offset > limit) { offset = limit; }
	if (offset < -self.adjustedContentInset.top) { offset = -self.adjustedContentInset.top; }
	self.contentOffset = CGPointMake(self.contentOffset.x, offset);
}

- (void)invalidateHeights {
	layoutPending = NO;
	if (owner == nil) { return; }
	[self.collectionViewLayout invalidateLayout];
}
@end

static BtrcUIKitList* btrcUIKitList(BtrcShimControl* handle) { return (BtrcUIKitList*)btrcUIKitControl(handle)->view; }

static void btrcUIKitListForget(UIView* view) {
	BtrcUIKitList* list = (BtrcUIKitList*)view;
	list->owner = nil;
	[NSObject cancelPreviousPerformRequestsWithTarget:list];
	for (BtrcUIKitListCell* cell in list->cells) {
		cell->row = -1;
		for (BtrcUIKitSlot* slot in cell->slots) {
			if (slot->owner != nil) { slot->owner->window = nil; }
			[slot removeFromSuperview];
		}
		[cell->slots removeAllObjects];
	}
	list.dataSource = nil;
	list.delegate = nil;
}

BtrcShimControl* btrcShimListCreate(unsigned int id) {
	btrcUIKitSetListForget(btrcUIKitListForget);
	__block BtrcShimControl* made = NULL;
	btrcUIKitOnMain(^{
		BtrcUIKitList* list = [[BtrcUIKitList alloc] initList];
		if (list == nil) { return; }
		made = btrcUIKitControlAdopt(BTRC_UIKIT_LIST, id, list);
		list->owner = btrcUIKitControl(made);
		[list release];
	});
	return made;
}

void btrcShimListStage(BtrcShimControl* handle, int kind, double height) {
	if (handle == NULL || kind < 0) { return; }
	BtrcUIKitList* list = btrcUIKitList(handle);
	if (!btrcUIKitListGrow(&list->stagedKinds, &list->stagedHeights, NULL, &list->stagedCapacity, list->stagedCount + 1)) { return; }
	list->stagedKinds[list->stagedCount] = kind;
	list->stagedHeights[list->stagedCount] = height;
	list->stagedCount++;
}

/* Takes `count` staged rows into rows [index, index + count), opening a gap
 * first when `insert`. Main thread. */
static BOOL btrcUIKitListTake(BtrcUIKitList* list, NSInteger index, NSInteger count, BOOL insert) {
	if (list->stagedCount < count) { return NO; }
	NSInteger total = insert ? list->count + count : list->count;
	if (!btrcUIKitListGrow(&list->kinds, &list->heights, &list->measured, &list->capacity, total)) { return NO; }
	if (insert && index < list->count) {
		size_t moved = (size_t)(list->count - index);
		memmove(list->kinds + index + count, list->kinds + index, moved * sizeof *list->kinds);
		memmove(list->heights + index + count, list->heights + index, moved * sizeof *list->heights);
		memmove(list->measured + index + count, list->measured + index, moved * sizeof *list->measured);
	}
	for (NSInteger at = 0; at < count; at++) {
		list->kinds[index + at] = list->stagedKinds[at];
		list->heights[index + at] = list->stagedHeights[at];
		list->measured[index + at] = 0.0;
	}
	list->count = total;
	[list registerKinds];
	return YES;
}

static NSArray<NSIndexPath*>* btrcUIKitListPaths(NSInteger first, NSInteger count) {
	NSMutableArray<NSIndexPath*>* paths = [NSMutableArray arrayWithCapacity:(NSUInteger)count];
	for (NSInteger row = first; row < first + count; row++) { [paths addObject:[NSIndexPath indexPathForItem:row inSection:0]]; }
	return paths;
}

void btrcShimListReload(BtrcShimControl* handle, int count) {
	if (handle == NULL || count < 0) { return; }
	BtrcUIKitList* list = btrcUIKitList(handle);
	btrcUIKitOnMain(^{
		list->count = 0;
		if (!btrcUIKitListTake(list, 0, count, YES)) { list->count = 0; }
		list->generation++;
		[list reloadData];
		[list announce];
	});
	list->stagedCount = 0;
}

void btrcShimListReloadRows(BtrcShimControl* handle, int first, int count) {
	if (handle == NULL) { return; }
	BtrcUIKitList* list = btrcUIKitList(handle);
	btrcUIKitOnMain(^{
		if (first < 0 || count <= 0 || first + count > list->count) { return; }
		NSMutableArray<NSIndexPath*>* replaced = [NSMutableArray array];
		for (NSInteger at = 0; at < count && at < list->stagedCount; at++) {
			NSInteger row = first + at;
			if (list->kinds[row] != list->stagedKinds[at]) { [replaced addObject:[NSIndexPath indexPathForItem:row inSection:0]]; }
		}
		if (!btrcUIKitListTake(list, first, count, NO)) { return; }
		list->generation++;
		if (replaced.count > 0) { [list reloadItemsAtIndexPaths:replaced]; }
		[list.collectionViewLayout invalidateLayout];
		[list announce];
	});
	list->stagedCount = 0;
}

void btrcShimListInsert(BtrcShimControl* handle, int index, int count) {
	if (handle == NULL) { return; }
	BtrcUIKitList* list = btrcUIKitList(handle);
	btrcUIKitOnMain(^{
		if (index < 0 || index > list->count || count <= 0) { return; }
		double into = 0.0;
		NSInteger anchor = [list anchorInto:&into];
		if (!btrcUIKitListTake(list, index, count, YES)) { return; }
		list->generation++;
		[list performBatchUpdates:^{ [list insertItemsAtIndexPaths:btrcUIKitListPaths(index, count)]; } completion:nil];
		if (anchor >= 0) { [list keepAnchor:anchor >= index ? anchor + count : anchor into:into]; }
		[list announce];
	});
	list->stagedCount = 0;
}

void btrcShimListRemove(BtrcShimControl* handle, int index, int count) {
	if (handle == NULL) { return; }
	BtrcUIKitList* list = btrcUIKitList(handle);
	btrcUIKitOnMain(^{
		if (index < 0 || count <= 0 || index + count > list->count) { return; }
		double into = 0.0;
		NSInteger anchor = [list anchorInto:&into];
		size_t moved = (size_t)(list->count - index - count);
		memmove(list->kinds + index, list->kinds + index + count, moved * sizeof *list->kinds);
		memmove(list->heights + index, list->heights + index + count, moved * sizeof *list->heights);
		memmove(list->measured + index, list->measured + index + count, moved * sizeof *list->measured);
		list->count -= count;
		list->generation++;
		[list performBatchUpdates:^{ [list deleteItemsAtIndexPaths:btrcUIKitListPaths(index, count)]; } completion:nil];
		if (anchor >= 0) {
			NSInteger kept = anchor;
			if (anchor >= index + count) {
				kept = anchor - count;
			} else if (anchor >= index) {
				kept = index;
				into = 0.0;
			}
			if (kept >= list->count) { kept = list->count - 1; }
			[list keepAnchor:kept into:into];
		}
		[list announce];
	});
}

void btrcShimListMove(BtrcShimControl* handle, int from, int to) {
	if (handle == NULL) { return; }
	BtrcUIKitList* list = btrcUIKitList(handle);
	btrcUIKitOnMain(^{
		if (from < 0 || from >= list->count || to < 0 || to >= list->count || from == to) { return; }
		double into = 0.0;
		NSInteger anchor = [list anchorInto:&into];
		int kind = list->kinds[from];
		double height = list->heights[from];
		double measured = list->measured[from];
		NSInteger step = from < to ? 1 : -1;
		for (NSInteger row = from; row != to; row += step) {
			list->kinds[row] = list->kinds[row + step];
			list->heights[row] = list->heights[row + step];
			list->measured[row] = list->measured[row + step];
		}
		list->kinds[to] = kind;
		list->heights[to] = height;
		list->measured[to] = measured;
		list->generation++;
		[list performBatchUpdates:^{ [list moveItemAtIndexPath:[NSIndexPath indexPathForItem:from inSection:0] toIndexPath:[NSIndexPath indexPathForItem:to inSection:0]]; } completion:nil];
		if (anchor >= 0) {
			NSInteger kept = anchor;
			if (anchor == from) {
				kept = to;
			} else if (from < to && anchor > from && anchor <= to) {
				kept = anchor - 1;
			} else if (from > to && anchor >= to && anchor < from) {
				kept = anchor + 1;
			}
			[list keepAnchor:kept into:into];
		}
		[list announce];
	});
}

void btrcShimListScrollToRow(BtrcShimControl* handle, int row, int alignment) {
	if (handle == NULL) { return; }
	BtrcUIKitList* list = btrcUIKitList(handle);
	btrcUIKitOnMain(^{
		if (row < 0 || row >= list->count) { return; }
		NSIndexPath* path = [NSIndexPath indexPathForItem:row inSection:0];
		UICollectionViewScrollPosition position = UICollectionViewScrollPositionTop;
		if (alignment == BTRC_SHIM_LIST_CENTER) {
			position = UICollectionViewScrollPositionCenteredVertically;
		} else if (alignment == BTRC_SHIM_LIST_END) {
			position = UICollectionViewScrollPositionBottom;
		} else if (alignment == BTRC_SHIM_LIST_NEAREST) {
			[list layoutIfNeeded];
			UICollectionViewLayoutAttributes* attributes = [list.collectionViewLayout layoutAttributesForItemAtIndexPath:path];
			CGRect visible = UIEdgeInsetsInsetRect(list.bounds, list.adjustedContentInset);
			if (attributes != nil && CGRectContainsRect(visible, attributes.frame)) { return; }
			position = attributes != nil && attributes.frame.origin.y < visible.origin.y ? UICollectionViewScrollPositionTop : UICollectionViewScrollPositionBottom;
		}
		[list scrollToItemAtIndexPath:path atScrollPosition:position animated:NO];
		[list layoutIfNeeded];
	});
}

int btrcShimListFirstVisible(BtrcShimControl* handle) {
	if (handle == NULL) { return 0; }
	BtrcUIKitList* list = btrcUIKitList(handle);
	__block int first = 0;
	btrcUIKitOnMain(^{
		NSInteger shown = [list firstShown];
		first = shown < 0 ? 0 : (int)shown;
	});
	return first;
}

int btrcShimListEndVisible(BtrcShimControl* handle) {
	if (handle == NULL) { return 0; }
	BtrcUIKitList* list = btrcUIKitList(handle);
	__block int end = 0;
	btrcUIKitOnMain(^{
		NSInteger last = -1;
		for (NSIndexPath* path in list.indexPathsForVisibleItems) {
			if (path.item > last) { last = path.item; }
		}
		end = (int)(last + 1);
	});
	return end;
}

void btrcShimListBeginPlacement(BtrcShimControl* handle, int cell, double height) {
	if (handle == NULL) { return; }
	BtrcUIKitList* list = btrcUIKitList(handle);
	list->placingCell = cell;
	list->placingHeight = height;
	[list->placing removeAllObjects];
	[list->placingFrames setLength:0];
}

void btrcShimListPlace(BtrcShimControl* handle, int cell, BtrcShimControl* control, double x, double y, double width, double height) {
	if (handle == NULL || control == NULL) { return; }
	BtrcUIKitList* list = btrcUIKitList(handle);
	if (cell != list->placingCell) { return; }
	CGRect frame = CGRectMake(x, y, width, height);
	[list->placing addObject:btrcUIKitControl(control)];
	[list->placingFrames appendBytes:&frame length:sizeof frame];
}

void btrcShimListEndPlacement(BtrcShimControl* handle, int number) {
	if (handle == NULL) { return; }
	BtrcUIKitList* list = btrcUIKitList(handle);
	if (number != list->placingCell) { return; }
	NSArray<BtrcUIKitControl*>* controls = [[list->placing copy] autorelease];
	NSData* frames = [[list->placingFrames copy] autorelease];
	double height = list->placingHeight;
	btrcUIKitOnMain(^{
		if (list->owner == nil || number < 1 || number > (NSInteger)list->cells.count) { return; }
		BtrcUIKitListCell* cell = list->cells[(NSUInteger)(number - 1)];
		UIView* content = cell.contentView;
		const CGRect* rectangles = (const CGRect*)frames.bytes;
		NSMutableArray<BtrcUIKitSlot*>* now = [NSMutableArray arrayWithCapacity:controls.count];
		[CATransaction begin];
		[CATransaction setDisableActions:YES];
		for (NSUInteger index = 0; index < controls.count; index++) {
			BtrcUIKitControl* control = controls[index];
			BtrcUIKitSlot* slot = control->slot;
			if (control->window != nil) { [control->window->placed removeObject:slot]; }
			control->window = list->owner->window;
			if (slot.superview != content) { [content addSubview:slot]; }
			CGRect frame = rectangles[index];
			if (!CGRectEqualToRect(slot.frame, frame)) { slot.frame = frame; }
			CGRect inside = CGRectMake(0.0, 0.0, frame.size.width, frame.size.height);
			if (!CGRectEqualToRect(control->view.frame, inside)) { control->view.frame = inside; }
			[slot showWithin:inside cutting:NULL count:0];
			[now addObject:slot];
		}
		for (BtrcUIKitSlot* slot in cell->slots) {
			if ([now indexOfObjectIdenticalTo:slot] == NSNotFound && slot.superview == content) {
				if (slot->owner != nil) { slot->owner->window = nil; }
				[slot removeFromSuperview];
			}
		}
		[cell->slots setArray:now];
		[CATransaction commit];
		NSInteger row = cell->row;
		if (row >= 0 && row < list->count && list->heights[row] <= 0.0 && list->measured[row] != height) {
			list->measured[row] = height;
			if (!list->layoutPending) {
				list->layoutPending = YES;
				[list performSelector:@selector(invalidateHeights) withObject:nil afterDelay:0.0];
			}
		}
	});
}

int btrcShimListAccessibleRowCount(BtrcShimControl* handle) {
	if (handle == NULL) { return 0; }
	BtrcUIKitList* list = btrcUIKitList(handle);
	__block int rows = 0;
	btrcUIKitOnMain(^{ rows = (int)[list numberOfItemsInSection:0]; });
	return rows;
}
