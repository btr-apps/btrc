/* The UIKit shim's controls; ../Shim/ShimControls.h is the contract. Each is
 * the system's own control (UIButton, UILabel, UITextField, UISlider,
 * UIActivityIndicatorView, UIProgressView, UIImageView) in a slot that
 * clips it to its ancestors and cuts out the drawn content placed after it.
 * A select is a button that opens a list; a scroll bar is drawn here, for a
 * view the provider scrolls itself. */
#import "UIKitShimPrivate.h"

#include <math.h>
#include <stdlib.h>

static void uikitControlEvent(void* control, unsigned int type, int data, double value) {
	btrcUIKitPushControl(control, type, data, value, nil);
}
static void uikitSetDrag(void* slider, bool tracking, bool cancelled, double grabbed) {
	BtrcUIKitControl* control = slider;
	control->tracking = tracking;
	control->cancelledDrag = cancelled;
	control->grabbed = grabbed;
}
static void* uikitWindowOf(void* control) {
	return ((BtrcUIKitControl*)control)->window;
}
struct UIKitBox;
static bool uikitItemEnabled(void* control, int index) {
	return ((BtrcUIKitControl*)control)->itemEnabled[(NSUInteger)index].boolValue;
}
static int uikitPlacementKind(void* context, int index);
static void uikitDetachMissing(void* context);
static void uikitOrderSlot(void* context, int index, size_t position);
static double uikitMeasureItem(void* context, size_t index);
static void uikitPlaceSlot(void* context, int index, const struct UIKitBox* frame, const struct UIKitBox* clip, const struct UIKitBox* holes, int count);
#include "UIKitControlsPolicy.generated.h"

static UIKitBox uikitBox(CGRect rect) {
	return boxInPoints(rect.origin.x, rect.origin.y, rect.size.width, rect.size.height);
}

static CGRect uikitRect(const UIKitBox* box) {
	return CGRectMake(box->x, box->y, box->width, box->height);
}

static UIColor* uikitColor(int red, int green, int blue, int alpha) {
	UIKitColor color = controlColor(red, green, blue, alpha);
	return [UIColor colorWithRed:color.red green:color.green blue:color.blue alpha:color.alpha];
}

static UIKitInteractions btrcUIKitInput;

static void btrcUIKitSelectClose(BtrcUIKitControl* control, BOOL report, BOOL escaped);

@interface BtrcUIKitControl (Events) <UITextFieldDelegate>
- (void)activated:(id)sender;
- (void)switchChanged:(UISwitch*)sender;
- (void)textChanged:(UITextField*)field;
- (void)textBegan:(UITextField*)field;
- (void)textEnded:(UITextField*)field;
- (void)selectPressed:(id)sender;
- (void)selectBackdrop:(id)sender;
@end

@interface BtrcUIKitPictureView : UIImageView {
	UIImage* _sourceImage;
	CALayer* _cropLayer;
	UIKitCrop _crop;
}
- (void)btrcSetSourceRectActive:(BOOL)active x:(double)x y:(double)y width:(double)width height:(double)height;
@end

@implementation BtrcUIKitPictureView

- (void)dealloc {
	[_cropLayer removeFromSuperlayer];
	[_cropLayer release];
	[_sourceImage release];
	[super dealloc];
}

- (UIImage*)image { return _sourceImage; }

- (void)btrcSyncCropLayer {
	if (!_crop.active) {
		if (_cropLayer != nil) {
			[CATransaction begin];
			[CATransaction setDisableActions:YES];
			_cropLayer.hidden = YES;
			_cropLayer.contents = nil;
			[CATransaction commit];
		}
		return;
	}
	if (_cropLayer == nil) {
		_cropLayer = [[CALayer alloc] init];
		_cropLayer.contentsGravity = kCAGravityResize;
		_cropLayer.masksToBounds = YES;
		[self.layer addSublayer:_cropLayer];
	}
	[CATransaction begin];
	[CATransaction setDisableActions:YES];
	CGImageRef cg = _sourceImage.CGImage;
	if (cg == NULL) {
		_cropLayer.hidden = YES;
		_cropLayer.contents = nil;
	} else {
		_cropLayer.contents = (id)cg;
		CGSize size = self.bounds.size;
		UIKitBox frame = fitCrop(&_crop, CGImageGetWidth(cg), CGImageGetHeight(cg), size.width, size.height);
		if (frame.width > 0.0 && frame.height > 0.0) {
			_cropLayer.frame = uikitRect(&frame);
			_cropLayer.contentsRect = uikitRect(&_crop.source);
			_cropLayer.hidden = NO;
		} else {
			_cropLayer.hidden = YES;
		}
	}
	[CATransaction commit];
}

- (void)setImage:(UIImage*)image {
	if (image != _sourceImage) {
		[image retain];
		[_sourceImage release];
		_sourceImage = image;
	}
	if (_crop.active) {
		[super setImage:nil];
		[self btrcSyncCropLayer];
	} else {
		[super setImage:image];
	}
}

- (void)layoutSubviews {
	[super layoutSubviews];
	if (_crop.active) { [self btrcSyncCropLayer]; }
}

- (void)btrcSetSourceRectActive:(BOOL)active x:(double)x y:(double)y width:(double)width height:(double)height {
	BOOL wasActive = _crop.active;
	if (!changeCrop(&_crop, active, x, y, width, height)) { return; }
	if (!wasActive) { [super setImage:nil]; }
	[self btrcSyncCropLayer];
	if (!active) { [super setImage:_sourceImage]; }
}

@end

/* Slots. */

@implementation BtrcUIKitSlot {
	UIKitMask _region;
@public
	bool included;
}

- (void)dealloc {
	releaseMask(&_region);
	[super dealloc];
}

- (void)applyMask {
	CGMutablePathRef path = CGPathCreateMutable();
	for (int index = 0; index < _region.count; index++) {
		UIKitBox piece = maskPiece(&_region, index);
		CGPathAddRect(path, NULL, uikitRect(&piece));
	}
	CAShapeLayer* mask = (CAShapeLayer*)self.layer.mask;
	if (mask == nil) {
		mask = [CAShapeLayer layer];
		self.layer.mask = mask;
	}
	mask.path = path;
	CGPathRelease(path);
}

- (void)showWithin:(CGRect)clip cutting:(const CGRect*)holes count:(int)count {
	UIKitBox bounds = uikitBox(clip);
	if (!beginMask(&_region, &bounds, count)) { return; }
	for (int index = 0; index < count; index++) {
		UIKitBox hole = uikitBox(holes[index]);
		cutMask(&_region, &hole);
	}
	[self applyMask];
}

- (void)showFrame:(const UIKitBox*)frame clip:(const UIKitBox*)clip holes:(const UIKitBox*)holes count:(int)count {
	if (slotMask(&_region, frame, clip, holes, count)) { [self applyMask]; }
}

/* The slot is never a touch's own: what does not belong to its control goes
 * to whatever lies behind. A transparent button draws nothing and still
 * takes touches, which UIKit would deny a view it cannot see. */
- (UIView*)hitTest:(CGPoint)point withEvent:(UIEvent*)event {
	if (!maskContains(&_region, point.x, point.y)) { return nil; }
	UIView* hit = [super hitTest:point withEvent:event];
	if (hit != nil && hit != self) { return hit; }
	if (owner != nil && owner->transparent && [owner->view isKindOfClass:UIControl.class] && ((UIControl*)owner->view).enabled && CGRectContainsPoint(owner->view.frame, point)) { return owner->view; }
	return nil;
}
@end

@implementation BtrcUIKitControl
- (void)dealloc {
	[view release];
	[slot release];
	[toolTip release];
	[title release];
	[items release];
	[itemEnabled release];
	[list release];
	free(shapes);
	[super dealloc];
}

/* Buttons. */

- (void)activated:(id)sender {
	(void)sender;
	btrcUIKitPushControl(self, BTRC_SHIM_EVENT_CONTROL_ACTIVATED, 0, 0.0, nil);
}

- (void)switchChanged:(UISwitch*)sender {
	btrcUIKitPushControl(self, BTRC_SHIM_EVENT_CONTROL_ACTIVATED, sender.isOn ? 1 : 0, 0.0, nil);
}

- (void)segmentedChanged:(UISegmentedControl*)sender {
	activateSegment(self, sender.selectedSegmentIndex, sender.numberOfSegments);
}

/* Text fields. UIKit owns the editing; what it leaves is reported. */

- (void)textChanged:(UITextField*)field {
	btrcUIKitPushControl(self, BTRC_SHIM_EVENT_CONTROL_TEXT_CHANGED, field.markedTextRange != nil ? 1 : 0, 0.0, field.text != nil ? field.text : @"");
}

- (void)textBegan:(UITextField*)field {
	(void)field;
	fieldFocus(&btrcUIKitInput, self, true);
}

- (void)textEnded:(UITextField*)field {
	(void)field;
	fieldFocus(&btrcUIKitInput, self, false);
}

/* Return in the field, from any keyboard. The field keeps the keyboard. */
- (BOOL)textFieldShouldReturn:(UITextField*)field {
	(void)field;
	btrcUIKitPushControl(self, BTRC_SHIM_EVENT_CONTROL_TEXT_ACTIVATED, 0, 0.0, nil);
	return NO;
}
@end

/* A button's symbol: lines, triangles, rectangles and circles, drawn as a
 * template so that it takes the title's colour. */
static UIImage* btrcUIKitSymbol(BtrcUIKitControl* control) {
	if (control->symbolSize <= 0.0 || control->shapeCount == 0) { return nil; }
	CGSize size = CGSizeMake((CGFloat)control->symbolSize, (CGFloat)control->symbolSize);
	UIGraphicsImageRenderer* renderer = [[UIGraphicsImageRenderer alloc] initWithSize:size];
	UIImage* image = [renderer imageWithActions:^(UIGraphicsImageRendererContext* context) {
		(void)context;
		[UIColor.blackColor set];
		for (int index = 0; index < control->shapeCount; index++) {
			UIKitPath shape = symbolPath(control->shapes, control->shapeCount, index);
			UIBezierPath* path = nil;
			switch (shape.kind) {
			case UIKIT_LINE:
			case UIKIT_TRIANGLE:
				path = [UIBezierPath bezierPath];
				[path moveToPoint:CGPointMake(shape.x, shape.y)];
				[path addLineToPoint:CGPointMake(shape.x1, shape.y1)];
				if (shape.kind == UIKIT_LINE) { path.lineCapStyle = kCGLineCapRound; }
				else {
					[path addLineToPoint:CGPointMake(shape.x2, shape.y2)];
					[path closePath];
				}
				break;
			case UIKIT_RECTANGLE:
				path = [UIBezierPath bezierPathWithRoundedRect:CGRectMake(shape.x, shape.y, shape.x1, shape.y1) cornerRadius:shape.radius];
				break;
			case UIKIT_CIRCLE:
				path = [UIBezierPath bezierPathWithArcCenter:CGPointMake(shape.x, shape.y) radius:shape.radius startAngle:0.0 endAngle:2.0 * M_PI clockwise:YES];
				break;
			}
			if (shape.stroke > 0.0) {
				path.lineWidth = shape.stroke;
				[path stroke];
			} else {
				[path fill];
			}
		}
	}];
	[renderer release];
	return [image imageWithRenderingMode:UIImageRenderingModeAlwaysTemplate];
}

static UIFont* btrcUIKitFont(BtrcUIKitControl* control) {
	CGFloat size = control->fontSize > 0.0 ? (CGFloat)control->fontSize : UIFont.labelFontSize;
	UIFontWeight weight = control->bold ? UIFontWeightSemibold : UIFontWeightRegular;
	if (control->monospacedDigits) { return [UIFont monospacedDigitSystemFontOfSize:size weight:weight]; }
	return [UIFont systemFontOfSize:size weight:weight];
}

/* A button and a select's button are their configuration, made whole from
 * what the program last said of them. */
static void btrcUIKitShowButton(BtrcUIKitControl* control) {
	UIButton* button = (UIButton*)control->view;
	BOOL select = control->kind == BTRC_UIKIT_SELECT;
	UIButtonConfiguration* configuration;
	UIFont* font = btrcUIKitFont(control);
	UIKitButtonStyle style = buttonStyle(select, control->bordered, control->selected, control->centered,
		control->transparent, control->role, font.pointSize);
	switch (style.kind) {
	case UIKIT_PLAIN: configuration = [UIButtonConfiguration plainButtonConfiguration]; break;
	case UIKIT_FILLED: configuration = [UIButtonConfiguration filledButtonConfiguration]; break;
	case UIKIT_DESTRUCTIVE:
		configuration = [UIButtonConfiguration filledButtonConfiguration];
		configuration.baseBackgroundColor = UIColor.systemRedColor;
		break;
	case UIKIT_TINTED: configuration = [UIButtonConfiguration tintedButtonConfiguration]; break;
	default: configuration = [UIButtonConfiguration grayButtonConfiguration]; break;
	}
	NSAttributedString* text = [[NSAttributedString alloc] initWithString:control->title != nil ? control->title : @"" attributes:@{NSFontAttributeName : font}];
	configuration.attributedTitle = text;
	[text release];
	configuration.titleLineBreakMode = NSLineBreakByTruncatingTail;
	configuration.contentInsets = NSDirectionalEdgeInsetsMake(6.0, 12.0, 6.0, 12.0);
	if (select) {
		configuration.image = [UIImage systemImageNamed:@"chevron.up.chevron.down"];
		configuration.imagePlacement = NSDirectionalRectEdgeTrailing;
		configuration.preferredSymbolConfigurationForImage = [UIImageSymbolConfiguration configurationWithPointSize:style.symbolSize];
	} else {
		configuration.image = btrcUIKitSymbol(control);
	}
	configuration.imagePadding = 6.0;
	if (style.emphasize) { configuration.baseForegroundColor = UIColor.labelColor; }
	button.configuration = configuration;
	button.contentHorizontalAlignment = style.centered ? UIControlContentHorizontalAlignmentCenter : UIControlContentHorizontalAlignmentLeading;
	button.selected = control->selected;
	button.alpha = style.alpha;
}

/* Sliders. A slider shows the value it is given and never changes it itself:
 * the drag is read here, from a touch anywhere along the slider, and what a
 * person asks for is reported. UISlider's own gestures, which would move the
 * thumb by themselves, are left out of it. */

static void btrcUIKitShowSlider(BtrcUIKitControl* control) {
	UISlider* slider = (UISlider*)control->view;
	slider.minimumValue = (float)control->minimum;
	slider.maximumValue = (float)sliderLimit(control->minimum, control->maximum);
	slider.value = (float)control->value;
}

static void btrcUIKitSliderRelease(BtrcUIKitControl* control) {
	releaseSlide(&btrcUIKitInput, control, control->tracking);
	btrcUIKitShowSlider(control);
}

@interface BtrcUIKitSlider : UISlider {
@public
	BtrcUIKitControl* owner;
}
@end

@implementation BtrcUIKitSlider
- (void)addGestureRecognizer:(UIGestureRecognizer*)recognizer {
	recognizer.enabled = NO;
	[super addGestureRecognizer:recognizer];
}

/* The value whose thumb would be centred at `x`, less where the thumb was grabbed. */
- (void)requestValueAt:(CGFloat)x {
	CGRect track = [self trackRectForBounds:self.bounds];
	CGFloat low = CGRectGetMidX([self thumbRectForBounds:self.bounds trackRect:track value:self.minimumValue]);
	CGFloat high = CGRectGetMidX([self thumbRectForBounds:self.bounds trackRect:track value:self.maximumValue]);
	requestSlide(owner, x, owner->grabbed, low, high, owner->minimum, owner->maximum);
}

- (BOOL)beginTrackingWithTouch:(UITouch*)touch withEvent:(UIEvent*)event {
	(void)event;
	if (owner == nil) { return NO; }
	CGPoint at = [touch locationInView:self];
	CGRect thumb = [self thumbRectForBounds:self.bounds trackRect:[self trackRectForBounds:self.bounds] value:self.value];
	int action = startSlide(&btrcUIKitInput, owner, owner->tracking, owner->cancelledDrag, at.x,
		CGRectGetMinX(thumb), CGRectGetMaxX(thumb), CGRectGetMidX(thumb));
	if (action == UIKIT_SLIDE_JUMP) { [self requestValueAt:at.x]; }
	return action != UIKIT_SLIDE_IGNORE;
}

- (BOOL)continueTrackingWithTouch:(UITouch*)touch withEvent:(UIEvent*)event {
	(void)event;
	if (owner == nil) { return NO; }
	if (owner->tracking) { [self requestValueAt:[touch locationInView:self].x]; }
	/* After Escape the finger is still down, and still nobody else's. */
	return owner->tracking || owner->cancelledDrag;
}

- (void)endTrackingWithTouch:(UITouch*)touch withEvent:(UIEvent*)event {
	(void)touch;
	(void)event;
	if (owner != nil) { btrcUIKitSliderRelease(owner); }
}

- (void)cancelTrackingWithEvent:(UIEvent*)event {
	(void)event;
	if (owner != nil) { btrcUIKitSliderRelease(owner); }
}
@end

/* A scroll bar for a view the program scrolls itself: it shows where the
 * view is, and reports where a person drags it to. */
@interface BtrcUIKitScrollbar : UIView {
@public
	BtrcUIKitControl* owner;
}
@end

@implementation BtrcUIKitScrollbar
- (UIKitScrollTrack)track {
	CGSize size = self.bounds.size;
	return scrollTrack(owner->vertical, size.width, size.height, owner->viewport, owner->content, owner->offset);
}

- (void)drawRect:(CGRect)rect {
	(void)rect;
	if (owner == nil) { return; }
	UIKitScrollTrack track = [self track];
	if (track.bar.width <= 0.0 || track.bar.height <= 0.0) { return; }
	CGRect bar = uikitRect(&track.bar);
	[[UIColor colorWithWhite:0.5 alpha:0.4] setFill];
	[[UIBezierPath bezierPathWithRoundedRect:bar cornerRadius:3.0] fill];
}

- (void)trackTouches:(NSSet<UITouch*>*)touches began:(BOOL)began {
	if (owner == nil) { return; }
	CGPoint at = [touches.anyObject locationInView:self];
	owner->grabbed = scrollDrag(owner, [self track], began, at.x, at.y, owner->grabbed);
}

- (void)touchesBegan:(NSSet<UITouch*>*)touches withEvent:(UIEvent*)event {
	(void)event;
	[self trackTouches:touches began:YES];
}

- (void)touchesMoved:(NSSet<UITouch*>*)touches withEvent:(UIEvent*)event {
	(void)event;
	[self trackTouches:touches began:NO];
}

- (void)touchesEnded:(NSSet<UITouch*>*)touches withEvent:(UIEvent*)event {
	(void)touches;
	(void)event;
}

- (void)touchesCancelled:(NSSet<UITouch*>*)touches withEvent:(UIEvent*)event {
	(void)touches;
	(void)event;
}
@end

/* A select's list: its items in a table over the window, under the button
 * where there is room. Its keys are read by the window (btrcUIKitControlsKeyDown),
 * so that what a person steps to and chooses is the same with any keyboard. */
@interface BtrcUIKitSelectList : UIView <UITableViewDataSource, UITableViewDelegate> {
@public
	BtrcUIKitControl* owner;
	UITableView* table;
}
@end

@implementation BtrcUIKitSelectList
- (void)dealloc {
	[table release];
	[super dealloc];
}

- (NSInteger)tableView:(UITableView*)tableView numberOfRowsInSection:(NSInteger)section {
	(void)tableView;
	(void)section;
	return owner == nil ? 0 : (NSInteger)owner->items.count;
}

- (UITableViewCell*)tableView:(UITableView*)tableView cellForRowAtIndexPath:(NSIndexPath*)path {
	UITableViewCell* cell = [tableView dequeueReusableCellWithIdentifier:@"item"];
	if (cell == nil) { cell = [[[UITableViewCell alloc] initWithStyle:UITableViewCellStyleDefault reuseIdentifier:@"item"] autorelease]; }
	if (owner == nil || path.row < 0 || (NSUInteger)path.row >= owner->items.count) { return cell; }
	BOOL enabled = enabledItem(owner, path.row, owner->itemEnabled.count);
	UIListContentConfiguration* content = [UIListContentConfiguration cellConfiguration];
	content.text = owner->items[(NSUInteger)path.row];
	content.textProperties.color = enabled ? UIColor.labelColor : UIColor.tertiaryLabelColor;
	cell.contentConfiguration = content;
	cell.accessoryType = path.row == owner->candidate ? UITableViewCellAccessoryCheckmark : UITableViewCellAccessoryNone;
	cell.selectionStyle = enabled ? UITableViewCellSelectionStyleDefault : UITableViewCellSelectionStyleNone;
	cell.backgroundColor = UIColor.clearColor;
	return cell;
}

- (NSIndexPath*)tableView:(UITableView*)tableView willSelectRowAtIndexPath:(NSIndexPath*)path {
	(void)tableView;
	return owner != nil && enabledItem(owner, path.row, owner->itemEnabled.count) ? path : nil;
}

- (void)tableView:(UITableView*)tableView didSelectRowAtIndexPath:(NSIndexPath*)path {
	(void)tableView;
	BtrcUIKitControl* control = owner;
	if (control == nil || !chooseItem(control, path.row, control->itemEnabled.count)) { return; }
	btrcUIKitSelectClose(control, NO, NO);
}
@end

static void btrcUIKitSelectClose(BtrcUIKitControl* control, BOOL report, BOOL escaped) {
	if (control->list == nil) { return; }
	UIView* backdrop = control->list;
	control->list = nil;
	for (UIView* part in backdrop.subviews) {
		if ([part isKindOfClass:BtrcUIKitSelectList.class]) { ((BtrcUIKitSelectList*)part)->owner = nil; }
	}
	[backdrop removeFromSuperview];
	[backdrop release];
	closeSelect(&btrcUIKitInput, control, report, escaped);
}

static void btrcUIKitSelectOpen(BtrcUIKitControl* control) {
	if (!canOpenSelect(control->list != nil, control->window != nil, control->items.count)) { return; }
	if (btrcUIKitInput.opened != NULL) { btrcUIKitSelectClose(btrcUIKitInput.opened, YES, NO); }
	UIView* root = btrcUIKitPresenter(control->window).view;
	/* Everything outside the list is the backdrop: a touch there closes it. */
	UIControl* backdrop = [[UIControl alloc] initWithFrame:root.bounds];
	backdrop.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
	[backdrop addTarget:control action:@selector(selectBackdrop:) forControlEvents:UIControlEventTouchDown];
	UIKitBox anchor = uikitBox([control->view convertRect:control->view.bounds toView:root]);
	UIKitBox safe = uikitBox(root.safeAreaLayoutGuide.layoutFrame);
	UIKitBox frame = selectFrame(&anchor, &safe, control->items.count);
	BtrcUIKitSelectList* list = [[BtrcUIKitSelectList alloc] initWithFrame:uikitRect(&frame)];
	list->owner = control;
	list.backgroundColor = UIColor.secondarySystemBackgroundColor;
	list.layer.cornerRadius = 12.0;
	list.layer.shadowColor = UIColor.blackColor.CGColor;
	list.layer.shadowOpacity = 0.25f;
	list.layer.shadowRadius = 12.0;
	list.layer.shadowOffset = CGSizeMake(0.0, 4.0);
	list->table = [[UITableView alloc] initWithFrame:list.bounds style:UITableViewStylePlain];
	list->table.rowHeight = UIKIT_SELECT_ROW;
	list->table.backgroundColor = UIColor.clearColor;
	list->table.layer.cornerRadius = 12.0;
	list->table.clipsToBounds = YES;
	list->table.dataSource = list;
	list->table.delegate = list;
	list->table.alwaysBounceVertical = NO;
	[list addSubview:list->table];
	[backdrop addSubview:list];
	[list release];
	[root addSubview:backdrop];
	control->list = backdrop;
	control->candidate = openSelect(&btrcUIKitInput, control, control->marked, control->items.count);
	if (control->candidate >= 0) { [list->table scrollToRowAtIndexPath:[NSIndexPath indexPathForRow:control->candidate inSection:0] atScrollPosition:UITableViewScrollPositionMiddle animated:NO]; }
}

@implementation BtrcUIKitControl (Select)
- (void)selectPressed:(id)sender {
	(void)sender;
	btrcUIKitSelectOpen(self);
}

- (void)selectBackdrop:(id)sender {
	(void)sender;
	btrcUIKitSelectClose(self, YES, NO);
}
@end

static UITableView* btrcUIKitSelectTable(BtrcUIKitControl* control) {
	for (UIView* part in control->list.subviews) {
		if ([part isKindOfClass:BtrcUIKitSelectList.class]) { return ((BtrcUIKitSelectList*)part)->table; }
	}
	return nil;
}

/* What the window's event observation asks of the controls. */

BOOL btrcUIKitControlsKeyDown(BtrcUIKitWindow* window, unsigned int key) {
	BtrcUIKitControl* cancelled = cancelSlide(&btrcUIKitInput, key);
	if (cancelled != nil) { btrcUIKitShowSlider(cancelled); }
	BtrcUIKitControl* select = controlInWindow(btrcUIKitInput.opened, window);
	UIKitChoice choice = controlKey(&btrcUIKitInput, window, key, select,
		select == nil ? -1 : select->candidate, select == nil ? 0u : select->itemEnabled.count);
	switch (choice.action) {
	case UIKIT_CANDIDATE: {
		select->candidate = choice.index;
		UITableView* table = btrcUIKitSelectTable(select);
		for (UITableViewCell* cell in table.visibleCells) {
			NSIndexPath* path = [table indexPathForCell:cell];
			cell.accessoryType = path != nil && path.row == choice.index ? UITableViewCellAccessoryCheckmark : UITableViewCellAccessoryNone;
		}
		[table scrollToRowAtIndexPath:[NSIndexPath indexPathForRow:choice.index inSection:0] atScrollPosition:UITableViewScrollPositionNone animated:NO];
		break;
	}
	case UIKIT_CHOOSE: btrcUIKitSelectClose(select, NO, NO); break;
	case UIKIT_DISMISS: btrcUIKitSelectClose(select, YES, YES); break;
	}
	return choice.action != UIKIT_PASS;
}

void btrcUIKitControlsTouchDown(void) { resetSlide(&btrcUIKitInput); }

void btrcUIKitControlsTouchUp(void) {
	if (btrcUIKitInput.dragging != NULL) { btrcUIKitSliderRelease(btrcUIKitInput.dragging); }
}

void btrcUIKitControlsLeave(BtrcUIKitWindow* window) {
	BtrcUIKitControl* select = controlInWindow(btrcUIKitInput.opened, window);
	if (select != nil) { btrcUIKitSelectClose(select, YES, NO); }
}

BOOL btrcUIKitControlsTextFocused(BtrcUIKitWindow* window) {
	BtrcUIKitControl* field = controlInWindow(btrcUIKitInput.editing, window);
	return field != nil && field->view.isFirstResponder;
}

/* Making and unmaking. */

static BtrcUIKitControl* btrcUIKitControlWrap(int kind, unsigned int identifier, UIView* view) {
	BtrcUIKitControl* control = [[BtrcUIKitControl alloc] init];
	control->identifier = identifier;
	control->kind = kind;
	control->view = [view retain];
	control->bordered = YES;
	control->marked = -1;
	control->candidate = -1;
	control->maximum = 1.0;
	control->slot = [[BtrcUIKitSlot alloc] initWithFrame:CGRectZero];
	control->slot->owner = control;
	[control->slot addSubview:view];
	return control;
}

BtrcShimControl* btrcUIKitControlAdopt(int kind, unsigned int identifier, UIView* view) { return (BtrcShimControl*)(void*)btrcUIKitControlWrap(kind, identifier, view); }

static BtrcShimControl* btrcUIKitControlNew(int kind, unsigned int identifier, const char* text, const char* more, bool flag) {
	__block BtrcUIKitControl* made = nil;
	NSString* first = btrcUIKitString(text);
	NSString* second = btrcUIKitString(more);
	btrcUIKitOnMain(^{
		UIView* view = nil;
		switch (kind) {
		case BTRC_UIKIT_BUTTON:
		case BTRC_UIKIT_SELECT:
			view = [UIButton buttonWithType:UIButtonTypeSystem];
			break;
		case BTRC_UIKIT_LABEL: {
			UILabel* label = [[[UILabel alloc] initWithFrame:CGRectZero] autorelease];
			label.text = first;
			label.numberOfLines = 1;
			label.lineBreakMode = NSLineBreakByTruncatingTail;
			label.userInteractionEnabled = NO;
			view = label;
			break;
		}
		case BTRC_UIKIT_SPINNER: {
			UIActivityIndicatorView* spinner = [[[UIActivityIndicatorView alloc] initWithActivityIndicatorStyle:UIActivityIndicatorViewStyleMedium] autorelease];
			spinner.hidesWhenStopped = YES;
			spinner.userInteractionEnabled = NO;
			view = spinner;
			break;
		}
		case BTRC_UIKIT_LEVEL: {
			UIProgressView* level = [[[UIProgressView alloc] initWithProgressViewStyle:UIProgressViewStyleDefault] autorelease];
			level.userInteractionEnabled = NO;
			view = level;
			break;
		}
		case BTRC_UIKIT_SLIDER:
			view = [[[BtrcUIKitSlider alloc] initWithFrame:CGRectZero] autorelease];
			break;
		case BTRC_UIKIT_TEXT: {
			UITextField* field = [[[UITextField alloc] initWithFrame:CGRectZero] autorelease];
			field.borderStyle = UITextBorderStyleRoundedRect;
			field.text = first;
			field.placeholder = second;
			/* The text is the person's as typed: a field of program data, not prose. */
			field.autocapitalizationType = UITextAutocapitalizationTypeNone;
			field.autocorrectionType = UITextAutocorrectionTypeNo;
			field.spellCheckingType = UITextSpellCheckingTypeNo;
			field.smartQuotesType = UITextSmartQuotesTypeNo;
			field.smartDashesType = UITextSmartDashesTypeNo;
			field.smartInsertDeleteType = UITextSmartInsertDeleteTypeNo;
			field.inlinePredictionType = UITextInlinePredictionTypeNo;
			field.returnKeyType = UIReturnKeyDone;
			view = field;
			break;
		}
		case BTRC_UIKIT_PICTURE: {
			BtrcUIKitPictureView* picture = [[[BtrcUIKitPictureView alloc] initWithFrame:CGRectZero] autorelease];
			picture.contentMode = UIViewContentModeScaleAspectFit;
			picture.userInteractionEnabled = NO;
			view = picture;
			break;
		}
		case BTRC_UIKIT_FILL:
			view = [[[UIView alloc] initWithFrame:CGRectZero] autorelease];
			view.userInteractionEnabled = NO;
			break;
		case BTRC_UIKIT_SCROLLBAR:
			view = [[[BtrcUIKitScrollbar alloc] initWithFrame:CGRectZero] autorelease];
			view.opaque = NO;
			view.backgroundColor = UIColor.clearColor;
			view.contentMode = UIViewContentModeRedraw;
			break;
		case BTRC_UIKIT_SWITCH: {
			UISwitch* sw = [[[UISwitch alloc] initWithFrame:CGRectZero] autorelease];
			sw.on = flag ? YES : NO;
			view = sw;
			break;
		}
		case BTRC_UIKIT_SEGMENTED: {
			UISegmentedControl* seg = [[[UISegmentedControl alloc] initWithFrame:CGRectZero] autorelease];
			view = seg;
			break;
		}
		default:
			return;
		}
		made = btrcUIKitControlWrap(kind, identifier, view);
		switch (kind) {
		case BTRC_UIKIT_BUTTON:
			made->title = [first copy];
			[(UIButton*)view addTarget:made action:@selector(activated:) forControlEvents:UIControlEventPrimaryActionTriggered];
			btrcUIKitShowButton(made);
			break;
		case BTRC_UIKIT_SELECT:
			made->title = [[NSString alloc] init];
			made->items = [[NSMutableArray alloc] init];
			made->itemEnabled = [[NSMutableArray alloc] init];
			[(UIButton*)view addTarget:made action:@selector(selectPressed:) forControlEvents:UIControlEventPrimaryActionTriggered];
			btrcUIKitShowButton(made);
			break;
		case BTRC_UIKIT_SLIDER:
			((BtrcUIKitSlider*)view)->owner = made;
			for (UIGestureRecognizer* own in view.gestureRecognizers) { own.enabled = NO; }
			break;
		case BTRC_UIKIT_TEXT:
			[(UITextField*)view addTarget:made action:@selector(textChanged:) forControlEvents:UIControlEventEditingChanged];
			[(UITextField*)view addTarget:made action:@selector(textBegan:) forControlEvents:UIControlEventEditingDidBegin];
			[(UITextField*)view addTarget:made action:@selector(textEnded:) forControlEvents:UIControlEventEditingDidEnd];
			((UITextField*)view).delegate = made;
			break;
		case BTRC_UIKIT_SCROLLBAR:
			((BtrcUIKitScrollbar*)view)->owner = made;
			made->vertical = flag ? YES : NO;
			break;
		case BTRC_UIKIT_SWITCH:
			[(UISwitch*)view addTarget:made action:@selector(switchChanged:) forControlEvents:UIControlEventValueChanged];
			break;
		case BTRC_UIKIT_SEGMENTED:
			[(UISegmentedControl*)view addTarget:made action:@selector(segmentedChanged:) forControlEvents:UIControlEventValueChanged];
			break;
		default:
			break;
		}
	});
	[first release];
	[second release];
	return (BtrcShimControl*)(void*)made;
}

static void (*btrcUIKitListForgetHook)(UIView*) = NULL;

void btrcUIKitSetListForget(void (*forget)(UIView* view)) { btrcUIKitListForgetHook = forget; }

void btrcShimControlDestroy(BtrcShimControl* handle) {
	if (handle == NULL) { return; }
	BtrcUIKitControl* control = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		btrcUIKitSelectClose(control, NO, NO);
		forgetControl(&btrcUIKitInput, control);
		if ([control->view isKindOfClass:UIControl.class]) { [(UIControl*)control->view removeTarget:control action:NULL forControlEvents:UIControlEventAllEvents]; }
		if (control->kind == BTRC_UIKIT_TEXT) { ((UITextField*)control->view).delegate = nil; }
		if (control->kind == BTRC_UIKIT_SLIDER) { ((BtrcUIKitSlider*)control->view)->owner = nil; }
		if (control->kind == BTRC_UIKIT_SCROLLBAR) { ((BtrcUIKitScrollbar*)control->view)->owner = nil; }
		if (control->kind == BTRC_UIKIT_LIST && btrcUIKitListForgetHook != NULL) { btrcUIKitListForgetHook(control->view); }
		if (control->window != nil) { [control->window->placed removeObject:control->slot]; }
		control->slot->owner = nil;
		[control->slot removeFromSuperview];
		[control->view removeFromSuperview];
		[control release];
	});
}

void btrcShimControlSetEnabled(BtrcShimControl* handle, bool enabled) {
	BtrcUIKitControl* control = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		if ([control->view isKindOfClass:UIControl.class]) { ((UIControl*)control->view).enabled = enabled; }
		else if ([control->view isKindOfClass:UILabel.class]) { ((UILabel*)control->view).enabled = enabled; }
	});
}

/* Help shown when a pointer rests on the control; a finger has none. */
void btrcShimControlSetToolTip(BtrcShimControl* handle, const char* text) {
	BtrcUIKitControl* control = btrcUIKitControl(handle);
	NSString* help = btrcUIKitString(text);
	btrcUIKitOnMain(^{
		if (control->toolTip != nil) {
			[control->view removeInteraction:control->toolTip];
			[control->toolTip release];
			control->toolTip = nil;
		}
		if (help.length > 0u) {
			control->toolTip = [[UIToolTipInteraction alloc] initWithDefaultToolTip:help];
			[control->view addInteraction:control->toolTip];
		}
	});
	[help release];
}

void btrcShimControlSetAccessibilityLabel(BtrcShimControl* handle, const char* label) {
	BtrcUIKitControl* control = btrcUIKitControl(handle);
	NSString* text = btrcUIKitString(label);
	btrcUIKitOnMain(^{ control->view.accessibilityLabel = text.length > 0u ? text : nil; });
	[text release];
}

void btrcShimControlFocus(BtrcShimControl* handle) {
	BtrcUIKitControl* control = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{ [control->view becomeFirstResponder]; });
}

void btrcShimControlSetFont(BtrcShimControl* handle, double size, bool bold) {
	BtrcUIKitControl* control = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		control->fontSize = size;
		control->bold = bold ? YES : NO;
		if (control->kind == BTRC_UIKIT_BUTTON || control->kind == BTRC_UIKIT_SELECT) { btrcUIKitShowButton(control); }
		else if ([control->view isKindOfClass:UILabel.class]) { ((UILabel*)control->view).font = btrcUIKitFont(control); }
		else if ([control->view isKindOfClass:UITextField.class]) { ((UITextField*)control->view).font = btrcUIKitFont(control); }
	});
}

typedef struct {
	NSArray<NSString*>* items;
	NSDictionary* attributes;
} UIKitMeasure;

static double uikitMeasureItem(void* context, size_t index) {
	UIKitMeasure* measure = context;
	return [measure->items[index] sizeWithAttributes:measure->attributes].width;
}

static UIKitSize btrcUIKitNatural(BtrcShimControl* handle, int forWidth) {
	BtrcUIKitControl* control = btrcUIKitControl(handle);
	__block UIKitSize size = {0};
	btrcUIKitOnMain(^{
		int mode = UIKIT_FIT;
		switch (control->kind) {
		case BTRC_UIKIT_SCROLLBAR: mode = UIKIT_FIT_SCROLLBAR; break;
		case BTRC_UIKIT_SLIDER:
		case BTRC_UIKIT_LEVEL: mode = UIKIT_FIT_TRACK; break;
		case BTRC_UIKIT_SELECT: mode = UIKIT_FIT_SELECT; break;
		case BTRC_UIKIT_SEGMENTED: mode = UIKIT_FIT_SEGMENTS; break;
		}
		int width = measureWidth(mode, forWidth);
		CGSize measured = CGSizeZero;
		if (mode != UIKIT_FIT_SCROLLBAR) {
			measured = [control->view sizeThatFits:CGSizeMake(width > 0 ? (CGFloat)width : CGFLOAT_MAX, CGFLOAT_MAX)];
		}
		UIKitMeasure measure = {control->items, nil};
		CGFloat shown = 0.0;
		if (mode == UIKIT_FIT_SELECT) {
			measure.attributes = @{NSFontAttributeName : btrcUIKitFont(control)};
			shown = [control->title sizeWithAttributes:measure.attributes].width;
		}
		size = naturalSize(mode, control->vertical, width, measured.width, measured.height, &measure, shown, measure.items.count);
	});
	return size;
}

int btrcShimControlNaturalWidth(BtrcShimControl* control) { return btrcUIKitNatural(control, 0).width; }

int btrcShimControlNaturalHeight(BtrcShimControl* control) { return btrcUIKitNatural(control, 0).height; }

int btrcShimControlNaturalHeightFor(BtrcShimControl* control, int forWidth) { return btrcUIKitNatural(control, forWidth).height; }

/* Placement. The program's thread gathers one, and it crosses to the main thread whole. */

void btrcShimWindowBeginPlacement(BtrcShimWindow* window) { btrcUIKitWindow(window)->placingCount = 0; }

static void btrcUIKitPlace(BtrcUIKitWindow* window, BtrcUIKitControl* control, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight) {
	int index = window->placingCount;
	int capacity = placementCapacity(index, window->placingCapacity);
	if (capacity == 0) { return; }
	if (capacity != window->placingCapacity) {
		BtrcUIKitControl** controls = realloc(window->placing, (size_t)capacity * sizeof *controls);
		if (controls == NULL) { return; }
		window->placing = controls;
		double* rectangles = growPlacements(window->rectangles, capacity);
		if (rectangles == NULL) { return; }
		window->rectangles = rectangles;
		window->placingCapacity = capacity;
	}
	if (!recordPlacement(window->rectangles, capacity, index, x, y, width, height, clipX, clipY, clipWidth, clipHeight)) { return; }
	window->placing[index] = control;
	window->placingCount++;
}

void btrcShimWindowPlace(BtrcShimWindow* window, BtrcShimControl* control, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight) {
	btrcUIKitPlace(btrcUIKitWindow(window), btrcUIKitControl(control), x, y, width, height, clipX, clipY, clipWidth, clipHeight);
}

void btrcShimWindowPlaceHole(BtrcShimWindow* window, double x, double y, double width, double height, double clipX, double clipY, double clipWidth, double clipHeight) {
	btrcUIKitPlace(btrcUIKitWindow(window), nil, x, y, width, height, clipX, clipY, clipWidth, clipHeight);
}

typedef struct {
	BtrcUIKitWindow* window;
	NSArray<UIView*>* children;
} UIKitPlacement;

static int uikitPlacementKind(void* context, int index) {
	BtrcUIKitControl* control = ((UIKitPlacement*)context)->window->placing[index];
	if (control == nil) { return UIKIT_HOLE; }
	return control->kind == BTRC_UIKIT_MATERIAL ? UIKIT_MATERIAL : UIKIT_CONTROL;
}

static void uikitPlaceSlot(void* context, int index, const UIKitBox* frame, const UIKitBox* clip, const UIKitBox* holes, int count) {
	UIKitPlacement* placement = context;
	BtrcUIKitWindow* window = placement->window;
	BtrcUIKitControl* control = window->placing[index];
	BtrcUIKitSlot* slot = control->slot;
	if (control->window != window) {
		if (control->window != nil) {
			[control->window->placed removeObject:slot];
			[slot removeFromSuperview];
		}
		control->window = window;
	}
	CGRect bounds = uikitRect(frame);
	if (!CGRectEqualToRect(slot.frame, bounds)) { slot.frame = bounds; }
	CGRect inside = CGRectMake(0.0, 0.0, frame->width, frame->height);
	if (!CGRectEqualToRect(control->view.frame, inside)) { control->view.frame = inside; }
	[slot showFrame:frame clip:clip holes:holes count:count];
	slot->included = true;
}

static void uikitDetachMissing(void* context) {
	BtrcUIKitWindow* window = ((UIKitPlacement*)context)->window;
	for (BtrcUIKitSlot* slot in window->placed) {
		if (slot->included) { continue; }
		if (slot->owner != nil) {
			if (slot->owner == btrcUIKitInput.opened) { btrcUIKitSelectClose(slot->owner, YES, NO); }
			slot->owner->window = nil;
		}
		[slot removeFromSuperview];
	}
	[window->placed removeAllObjects];
}

static void uikitOrderSlot(void* context, int index, size_t position) {
	UIKitPlacement* placement = context;
	BtrcUIKitWindow* window = placement->window;
	BtrcUIKitSlot* slot = window->placing[index]->slot;
	slot->included = false;
	[window->placed addObject:slot];
	if (slot.superview == window->content) {
		if (placement->children == nil) { placement->children = window->content.subviews; }
		if (position < placement->children.count && placement->children[position] == slot) { return; }
	}
	[window->content insertSubview:slot atIndex:(NSInteger)position];
	placement->children = nil;
}

static void btrcUIKitFlushPlacement(BtrcUIKitWindow* window) {
	btrcUIKitOnMain(^{
		[CATransaction begin];
		[CATransaction setDisableActions:YES];
		UIKitPlacement placement = {window, nil};
		placeControls(&placement, window->rectangles, window->placingCount, window->placingCapacity);
		[CATransaction commit];
	});
}

static void btrcUIKitBatch(BtrcShimWindow* handle, int action) {
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	if (window == nil) { return; }
	UIKitBatch state = placementBatch(window->batchDepth, window->batchPlacementPending, action);
	window->batchDepth = state.depth;
	window->batchPlacementPending = state.pending;
	if (state.flush) { btrcUIKitFlushPlacement(window); }
}

void btrcShimWindowEndPlacement(BtrcShimWindow* handle) { btrcUIKitBatch(handle, UIKIT_END_PLACEMENT); }

void btrcShimWindowBeginBatchUpdates(BtrcShimWindow* handle) { btrcUIKitBatch(handle, UIKIT_BEGIN_BATCH); }

void btrcShimWindowEndBatchUpdates(BtrcShimWindow* handle) { btrcUIKitBatch(handle, UIKIT_END_BATCH); }

/* The controls as UIKit draws them, laid over a picture of the content. */
bool btrcShimWindowDrawControls(BtrcShimWindow* handle, unsigned char* pixels, int pixelWidth, int pixelHeight) {
	UIKitRaster raster = controlRaster(pixelWidth, pixelHeight);
	if (pixels == NULL || raster.bytes == 0u) { return false; }
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	__block bool drawn = false;
	btrcUIKitOnMain(^{
		CGSize size = window->content.bounds.size;
		if (size.width <= 0.0 || size.height <= 0.0) { return; }
		CGColorSpaceRef space = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
		CGContextRef context = CGBitmapContextCreate(NULL, (size_t)pixelWidth, (size_t)pixelHeight, 8u, raster.stride, space, (CGBitmapInfo)kCGImageAlphaPremultipliedLast | kCGBitmapByteOrder32Big);
		CGColorSpaceRelease(space);
		if (context == NULL) { return; }
		/* UIKit's points from the top left, onto the picture's pixels. */
		CGContextTranslateCTM(context, 0.0, (CGFloat)pixelHeight);
		CGContextScaleCTM(context, (CGFloat)pixelWidth / size.width, -(CGFloat)pixelHeight / size.height);
		[window->content layoutIfNeeded];
		UIGraphicsPushContext(context);
		[window->native.traitCollection performAsCurrentTraitCollection:^{
			for (BtrcUIKitSlot* slot in window->placed) {
				/* A material lies beneath the frame: the picture already shows what is over it. */
				if (slot->owner != nil && slot->owner->kind == BTRC_UIKIT_MATERIAL) { continue; }
				CGContextSaveGState(context);
				CGContextTranslateCTM(context, slot.frame.origin.x, slot.frame.origin.y);
				[slot layoutIfNeeded];
				[slot.layer renderInContext:context];
				CGContextRestoreGState(context);
			}
		}];
		UIGraphicsPopContext();
		const unsigned char* over = CGBitmapContextGetData(context);
		size_t stride = CGBitmapContextGetBytesPerRow(context);
		drawn = compositeControls(pixels, over, stride, raster);
		CGContextRelease(context);
	});
	return drawn;
}

/* The kinds. */

BtrcShimControl* btrcShimButtonCreate(unsigned int id, const char* title) { return btrcUIKitControlNew(BTRC_UIKIT_BUTTON, id, title, "", false); }

void btrcShimButtonSetTitle(BtrcShimControl* handle, const char* title) {
	BtrcUIKitControl* button = btrcUIKitControl(handle);
	NSString* text = btrcUIKitString(title);
	btrcUIKitOnMain(^{
		[button->title release];
		button->title = [text copy];
		btrcUIKitShowButton(button);
	});
	[text release];
}

void btrcShimButtonSetCentered(BtrcShimControl* handle, bool centered) {
	BtrcUIKitControl* button = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		button->centered = centered ? YES : NO;
		btrcUIKitShowButton(button);
	});
}

void btrcShimButtonBeginSymbol(BtrcShimControl* handle, double size) {
	BtrcUIKitControl* button = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		button->symbolSize = size;
		button->shapeCount = 0;
		btrcUIKitShowButton(button);
	});
}

static void btrcUIKitShape(BtrcShimControl* handle, int kind, double a, double b, double c, double d, double e, double f) {
	BtrcUIKitControl* button = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		if (!appendSymbol(&button->shapes, &button->shapeCount, kind, a, b, c, d, e, f)) { return; }
		btrcUIKitShowButton(button);
	});
}

void btrcShimButtonSymbolLine(BtrcShimControl* button, double x0, double y0, double x1, double y1, double width) { btrcUIKitShape(button, UIKIT_LINE, x0, y0, x1, y1, width, 0.0); }

void btrcShimButtonSymbolTriangle(BtrcShimControl* button, double x0, double y0, double x1, double y1, double x2, double y2) { btrcUIKitShape(button, UIKIT_TRIANGLE, x0, y0, x1, y1, x2, y2); }

void btrcShimButtonSymbolRectangle(BtrcShimControl* button, double x, double y, double width, double height, double radius, double stroke) { btrcUIKitShape(button, UIKIT_RECTANGLE, x, y, width, height, radius, stroke); }

void btrcShimButtonSymbolCircle(BtrcShimControl* button, double centerX, double centerY, double radius, double stroke) { btrcUIKitShape(button, UIKIT_CIRCLE, centerX, centerY, radius, stroke, 0.0, 0.0); }

void btrcShimButtonSetBordered(BtrcShimControl* handle, bool bordered) {
	BtrcUIKitControl* button = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		button->bordered = bordered ? YES : NO;
		btrcUIKitShowButton(button);
	});
}

void btrcShimButtonSetSelected(BtrcShimControl* handle, bool selected) {
	BtrcUIKitControl* button = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		button->selected = selected ? YES : NO;
		btrcUIKitShowButton(button);
	});
}

void btrcShimButtonSetTransparent(BtrcShimControl* handle, bool transparent) {
	BtrcUIKitControl* button = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		button->transparent = transparent ? YES : NO;
		btrcUIKitShowButton(button);
	});
}

void btrcShimButtonSetRole(BtrcShimControl* handle, int role) {
	BtrcUIKitControl* button = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		button->role = buttonRole(role);
		if (button->role == UIKIT_DESTRUCTIVE_ROLE) { button->view.tintColor = UIColor.systemRedColor; }
		else { button->view.tintColor = nil; }
		btrcUIKitShowButton(button);
	});
}

BtrcShimControl* btrcShimLabelCreate(unsigned int id, const char* text) { return btrcUIKitControlNew(BTRC_UIKIT_LABEL, id, text, "", false); }

void btrcShimLabelSetText(BtrcShimControl* handle, const char* text) {
	BtrcUIKitControl* label = btrcUIKitControl(handle);
	NSString* string = btrcUIKitString(text);
	btrcUIKitOnMain(^{ ((UILabel*)label->view).text = string; });
	[string release];
}

void btrcShimLabelSetSecondary(BtrcShimControl* handle, bool secondary) {
	BtrcUIKitControl* label = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{ ((UILabel*)label->view).textColor = secondary ? UIColor.secondaryLabelColor : UIColor.labelColor; });
}

void btrcShimLabelSetCentered(BtrcShimControl* handle, bool centered) {
	BtrcUIKitControl* label = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{ ((UILabel*)label->view).textAlignment = centered ? NSTextAlignmentCenter : NSTextAlignmentNatural; });
}

void btrcShimLabelSetWrapping(BtrcShimControl* handle, bool wrapping) {
	BtrcUIKitControl* label = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		((UILabel*)label->view).numberOfLines = wrapping ? 0 : 1;
		((UILabel*)label->view).lineBreakMode = wrapping ? NSLineBreakByWordWrapping : NSLineBreakByTruncatingTail;
	});
}

void btrcShimLabelSetMonospacedDigits(BtrcShimControl* handle, bool enabled) {
	BtrcUIKitControl* label = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		label->monospacedDigits = enabled ? YES : NO;
		((UILabel*)label->view).font = btrcUIKitFont(label);
	});
}

void btrcShimLabelSetColor(BtrcShimControl* handle, bool custom, int red, int green, int blue, int alpha) {
	BtrcUIKitControl* label = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		((UILabel*)label->view).textColor = custom
			? uikitColor(red, green, blue, alpha)
			: UIColor.labelColor;
	});
}

void btrcShimLabelSetAlignment(BtrcShimControl* handle, int alignment) {
	BtrcUIKitControl* label = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		((UILabel*)label->view).textAlignment = alignment == 1 ? NSTextAlignmentCenter : (alignment == 2 ? NSTextAlignmentRight : NSTextAlignmentNatural);
	});
}

BtrcShimControl* btrcShimSpinnerCreate(unsigned int id) { return btrcUIKitControlNew(BTRC_UIKIT_SPINNER, id, "", "", false); }

void btrcShimSpinnerSetRunning(BtrcShimControl* handle, bool running) {
	BtrcUIKitControl* spinner = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		if (running) { [(UIActivityIndicatorView*)spinner->view startAnimating]; }
		else { [(UIActivityIndicatorView*)spinner->view stopAnimating]; }
	});
}

void btrcShimSpinnerSetColor(BtrcShimControl* handle, bool custom, int red, int green, int blue, int alpha) {
	BtrcUIKitControl* spinner = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		((UIActivityIndicatorView*)spinner->view).color = custom
			? uikitColor(red, green, blue, alpha)
			: nil;
	});
}

BtrcShimControl* btrcShimLevelCreate(unsigned int id, double warning, double critical) {
	BtrcShimControl* handle = btrcUIKitControlNew(BTRC_UIKIT_LEVEL, id, "", "", false);
	if (handle != NULL) {
		btrcUIKitControl(handle)->warning = warning;
		btrcUIKitControl(handle)->critical = critical;
	}
	return handle;
}

void btrcShimLevelSetValue(BtrcShimControl* handle, double value) {
	BtrcUIKitControl* level = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		UIKitLevel shown = levelReading(value, level->warning, level->critical);
		UIProgressView* bar = (UIProgressView*)level->view;
		bar.progressTintColor = shown.band == UIKIT_CRITICAL ? UIColor.systemRedColor : shown.band == UIKIT_WARNING ? UIColor.systemOrangeColor : UIColor.systemGreenColor;
		bar.progress = (float)shown.value;
	});
}

BtrcShimControl* btrcShimSliderCreate(unsigned int id) { return btrcUIKitControlNew(BTRC_UIKIT_SLIDER, id, "", "", false); }

void btrcShimSliderSet(BtrcShimControl* handle, double minimum, double maximum, double step, double value) {
	(void)step;
	BtrcUIKitControl* slider = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		slider->minimum = minimum;
		slider->maximum = maximum;
		slider->value = value;
		btrcUIKitShowSlider(slider);
	});
}

void btrcShimSliderSetAccentColor(BtrcShimControl* handle, bool custom, int red, int green, int blue, int alpha) {
	BtrcUIKitControl* slider = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		((UISlider*)slider->view).minimumTrackTintColor = custom
			? uikitColor(red, green, blue, alpha)
			: nil;
	});
}

void btrcShimSliderSetTrackColor(BtrcShimControl* handle, bool custom, int red, int green, int blue, int alpha) {
	BtrcUIKitControl* slider = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		((UISlider*)slider->view).maximumTrackTintColor = custom
			? uikitColor(red, green, blue, alpha)
			: nil;
	});
}

BtrcShimControl* btrcShimSelectCreate(unsigned int id) { return btrcUIKitControlNew(BTRC_UIKIT_SELECT, id, "", "", false); }

void btrcShimSelectClear(BtrcShimControl* handle) {
	BtrcUIKitControl* select = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		btrcUIKitSelectClose(select, YES, NO);
		[select->items removeAllObjects];
		[select->itemEnabled removeAllObjects];
		select->marked = -1;
	});
}

void btrcShimSelectAppend(BtrcShimControl* handle, const char* title, bool enabled) {
	BtrcUIKitControl* select = btrcUIKitControl(handle);
	NSString* item = btrcUIKitString(title);
	btrcUIKitOnMain(^{
		[select->items addObject:item];
		[select->itemEnabled addObject:@(enabled)];
	});
	[item release];
}

void btrcShimSelectShow(BtrcShimControl* handle, int selected, const char* shown, bool available) {
	BtrcUIKitControl* select = btrcUIKitControl(handle);
	NSString* text = btrcUIKitString(shown);
	btrcUIKitOnMain(^{
		select->marked = selectedIndex(selected, select->items.count);
		[select->title release];
		select->title = [text copy];
		btrcUIKitShowButton(select);
		((UIButton*)select->view).enabled = available;
	});
	[text release];
}

void btrcShimSelectDismiss(BtrcShimControl* handle) {
	BtrcUIKitControl* select = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{ btrcUIKitSelectClose(select, YES, NO); });
}

int btrcShimSelectNaturalWidth(BtrcShimControl* select) { return btrcShimControlNaturalWidth(select); }

BtrcShimControl* btrcShimTextCreate(unsigned int id, const char* text, const char* placeholder) { return btrcUIKitControlNew(BTRC_UIKIT_TEXT, id, text, placeholder, false); }

/* The program's own text: not an edit, so not reported. The caret goes to its end. */
void btrcShimTextSet(BtrcShimControl* handle, const char* text) {
	BtrcUIKitControl* field = btrcUIKitControl(handle);
	NSString* string = btrcUIKitString(text);
	btrcUIKitOnMain(^{
		UITextField* view = (UITextField*)field->view;
		if (![view.text isEqualToString:string]) { view.text = string; }
	});
	[string release];
}

void btrcShimTextSetPlaceholder(BtrcShimControl* handle, const char* placeholder) {
	BtrcUIKitControl* field = btrcUIKitControl(handle);
	NSString* string = btrcUIKitString(placeholder);
	btrcUIKitOnMain(^{ ((UITextField*)field->view).placeholder = string; });
	[string release];
}

void btrcShimTextSetAlignment(BtrcShimControl* handle, int alignment) {
	BtrcUIKitControl* field = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		((UITextField*)field->view).textAlignment = alignment == 1 ? NSTextAlignmentCenter : (alignment == 2 ? NSTextAlignmentRight : NSTextAlignmentNatural);
	});
}

void btrcShimTextSetBorderless(BtrcShimControl* handle, bool borderless) {
	BtrcUIKitControl* field = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		UITextField* view = (UITextField*)field->view;
		view.borderStyle = borderless ? UITextBorderStyleNone : UITextBorderStyleRoundedRect;
		view.backgroundColor = borderless ? UIColor.clearColor : nil;
	});
}

BtrcShimControl* btrcShimPictureCreate(unsigned int id) { return btrcUIKitControlNew(BTRC_UIKIT_PICTURE, id, "", "", false); }

/* RGBA rows, not premultiplied; NULL shows nothing. */
void btrcShimPictureSet(BtrcShimControl* handle, const unsigned char* pixels, int width, int height) {
	BtrcUIKitControl* picture = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		UIImage* image = nil;
		UIKitRaster raster = controlRaster(width, height);
		if (pixels != NULL && raster.bytes > 0u) {
			CFDataRef data = CFDataCreate(kCFAllocatorDefault, pixels, (CFIndex)raster.bytes);
			CGDataProviderRef provider = data == NULL ? NULL : CGDataProviderCreateWithCFData(data);
			CGColorSpaceRef space = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
			CGImageRef bitmap = provider == NULL ? NULL : CGImageCreate((size_t)width, (size_t)height, 8u, 32u, raster.stride, space, (CGBitmapInfo)kCGImageAlphaLast | kCGBitmapByteOrder32Big, provider, NULL, false, kCGRenderingIntentDefault);
			if (bitmap != NULL) {
				image = [UIImage imageWithCGImage:bitmap scale:1.0 orientation:UIImageOrientationUp];
				CGImageRelease(bitmap);
			}
			CGColorSpaceRelease(space);
			if (provider != NULL) { CGDataProviderRelease(provider); }
			if (data != NULL) { CFRelease(data); }
		}
		((UIImageView*)picture->view).image = image;
	});
}

void btrcShimPictureSetSourceRect(BtrcShimControl* handle, bool active, double x, double y, double width, double height) {
	BtrcUIKitControl* picture = btrcUIKitControl(handle);
	if (picture == NULL) { return; }
	btrcUIKitOnMain(^{
		if ([picture->view isKindOfClass:[BtrcUIKitPictureView class]]) {
			[(BtrcUIKitPictureView*)picture->view btrcSetSourceRectActive:(active ? YES : NO) x:x y:y width:width height:height];
		}
	});
}

BtrcShimControl* btrcShimFillCreate(unsigned int id) { return btrcUIKitControlNew(BTRC_UIKIT_FILL, id, "", "", false); }

void btrcShimFillSet(BtrcShimControl* handle, int red, int green, int blue, int alpha, double radius) {
	BtrcUIKitControl* fill = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		fill->view.backgroundColor = uikitColor(red, green, blue, alpha);
		fill->view.layer.cornerRadius = (CGFloat)radius;
	});
}

void btrcShimFillSetBorder(BtrcShimControl* handle, int red, int green, int blue, int alpha, double width) {
	BtrcUIKitControl* fill = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		fill->view.layer.borderWidth = (CGFloat)(width > 0.0 ? width : 0.0);
		fill->view.layer.borderColor = uikitColor(red, green, blue, alpha).CGColor;
	});
}

BtrcShimControl* btrcShimScrollbarCreate(unsigned int id, bool vertical) { return btrcUIKitControlNew(BTRC_UIKIT_SCROLLBAR, id, "", "", vertical); }

void btrcShimScrollbarSet(BtrcShimControl* handle, double offset, double viewport, double content) {
	BtrcUIKitControl* bar = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		bar->offset = offset;
		bar->viewport = viewport;
		bar->content = content;
		[bar->view setNeedsDisplay];
	});
}

BtrcShimControl* btrcShimSwitchCreate(unsigned int id, bool on) {
	return btrcUIKitControlNew(BTRC_UIKIT_SWITCH, id, "", "", on);
}

void btrcShimSwitchSet(BtrcShimControl* handle, bool on) {
	BtrcUIKitControl* control = btrcUIKitControl(handle);
	btrcUIKitOnMain(^{
		UISwitch* sw = (UISwitch*)control->view;
		if (sw.isOn != (on ? YES : NO)) { [sw setOn:(on ? YES : NO) animated:NO]; }
	});
}

BtrcShimControl* btrcShimSegmentedCreate(unsigned int id) {
	return btrcUIKitControlNew(BTRC_UIKIT_SEGMENTED, id, "", "", false);
}

void btrcShimSegmentedClear(BtrcShimControl* handle) {
	BtrcUIKitControl* control = btrcUIKitControl(handle);
	if (control == NULL) { return; }
	btrcUIKitOnMain(^{
		[(UISegmentedControl*)control->view removeAllSegments];
	});
}

void btrcShimSegmentedAppend(BtrcShimControl* handle, const char* label, const char* symbol, bool enabled) {
	BtrcUIKitControl* control = btrcUIKitControl(handle);
	if (control == NULL) { return; }
	NSString* title = btrcUIKitString(label);
	NSString* sym = btrcUIKitString(symbol);
	btrcUIKitOnMain(^{
		UISegmentedControl* seg = (UISegmentedControl*)control->view;
		NSUInteger index = seg.numberOfSegments;
		UIImage* img = nil;
		if (sym.length > 0u) {
			if (@available(iOS 13.0, *)) { img = [UIImage systemImageNamed:sym]; }
		}
		if (img != nil && title.length == 0u) {
			[seg insertSegmentWithImage:img atIndex:index animated:NO];
		} else {
			[seg insertSegmentWithTitle:title atIndex:index animated:NO];
		}
		[seg setEnabled:(enabled ? YES : NO) forSegmentAtIndex:index];
	});
	[title release];
	[sym release];
}

void btrcShimSegmentedSetSelected(BtrcShimControl* handle, int index) {
	BtrcUIKitControl* control = btrcUIKitControl(handle);
	if (control == NULL) { return; }
	btrcUIKitOnMain(^{
		UISegmentedControl* seg = (UISegmentedControl*)control->view;
		NSInteger target = selectedIndex(index, seg.numberOfSegments);
		if (seg.selectedSegmentIndex != target) { seg.selectedSegmentIndex = target; }
	});
}

void btrcShimSegmentedSetSegmentIcon(BtrcShimControl* handle, int index, const char* symbol) {
	BtrcUIKitControl* control = btrcUIKitControl(handle);
	if (control == NULL) { return; }
	NSString* sym = btrcUIKitString(symbol);
	btrcUIKitOnMain(^{
		UISegmentedControl* seg = (UISegmentedControl*)control->view;
		if (selectedIndex(index, seg.numberOfSegments) < 0) { return; }
		if (sym.length > 0u) {
			if (@available(iOS 13.0, *)) {
				UIImage* img = [UIImage systemImageNamed:sym];
				if (img != nil) { [seg setImage:img forSegmentAtIndex:(NSUInteger)index]; }
			}
		}
	});
	[sym release];
}

void btrcShimSegmentedSetSegmentEnabled(BtrcShimControl* handle, int index, bool enabled) {
	BtrcUIKitControl* control = btrcUIKitControl(handle);
	if (control == NULL) { return; }
	btrcUIKitOnMain(^{
		UISegmentedControl* seg = (UISegmentedControl*)control->view;
		if (selectedIndex(index, seg.numberOfSegments) >= 0) {
			[seg setEnabled:(enabled ? YES : NO) forSegmentAtIndex:(NSUInteger)index];
		}
	});
}
