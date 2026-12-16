/* Drawn views on iOS: their elements as UIAccessibilityElements of the
 * window's content view, and their text input through a UITextInput view
 * kept at the drawn caret.
 *
 * After each commit (ShimAccessibility.h) the content view's
 * accessibilityElements are rebuilt on the main thread; an element that
 * stays keeps its object, so VoiceOver's cursor stays on it. An element
 * with children is a semantic group whose accessibilityElements are its
 * children. What VoiceOver asks of an element (activate, increment,
 * decrement, escape, focus) goes onto the queue as ACCESSIBILITY_ACTION.
 *
 * While a drawn field takes text, the input view is first responder: the
 * keyboard's text arrives as insertText:, the composition as
 * setMarkedText:selectedRange: and Delete as deleteBackward, which the view
 * queues as TEXT_INPUT, TEXT_EDITING and TEXT_COMMAND. The input view's
 * document is only the composition: the drawn field owns its text. */
#include "UIKitShimPrivate.h"
#include "../Shim/ShimAccessibility.h"
#include <string.h>

struct UIKitElementDescription;
static bool uikitPublishElement(void* context, unsigned int view, const BtrcShimAccessible* node, const struct UIKitElementDescription* description);
static bool uikitElementContains(void* context, BtrcShimAccessibleView* view, int index, double x, double y);
static unsigned int uikitTextUnit(void* text, size_t index) {
	return [(NSString*)text characterAtIndex:index];
}
#include "UIKitDrawnPolicy.generated.h"

@interface BtrcUIKitDrawnElement : UIAccessibilityElement {
@public
	BtrcUIKitWindow* owner;
	unsigned int view;
	long long key;
	int role;
	unsigned int state;
	BOOL appFocused;
	/* The element's frame in the content view's points. */
	CGRect local;
}
@end

static void btrcUIKitDrawnRequest(BtrcUIKitDrawnElement* element, int action) {
	BtrcShimWindow* window = (BtrcShimWindow*)(void*)element->owner;
	if (element->owner != nil) { btrcShimAccessibilityRequest(window, element->view, element->key, action); }
}

@implementation BtrcUIKitDrawnElement
/* Children of a group have an element, not a view, as their container, so
 * the frame is converted from the content view here rather than through
 * accessibilityFrameInContainerSpace. */
- (CGRect)accessibilityFrame {
	if (owner == nil || owner->content == nil) { return CGRectZero; }
	return UIAccessibilityConvertFrameToScreenCoordinates(local, owner->content);
}

- (void)accessibilityElementDidBecomeFocused { btrcUIKitDrawnRequest(self, BTRC_SHIM_ACCESSIBLE_ACTION_FOCUS); }

- (BOOL)accessibilityActivate {
	BtrcShimAccessible node = {.role = role, .state = state};
	if (!btrcShimAccessibleTakes(&node, BTRC_SHIM_ACCESSIBLE_ACTION_PRESS)) { return NO; }
	btrcUIKitDrawnRequest(self, BTRC_SHIM_ACCESSIBLE_ACTION_PRESS);
	return YES;
}

- (void)accessibilityIncrement { btrcUIKitDrawnRequest(self, BTRC_SHIM_ACCESSIBLE_ACTION_INCREMENT); }

- (void)accessibilityDecrement { btrcUIKitDrawnRequest(self, BTRC_SHIM_ACCESSIBLE_ACTION_DECREMENT); }

- (BOOL)accessibilityPerformEscape {
	BtrcShimAccessible node = {.role = role, .state = state};
	if (!btrcShimAccessibleTakes(&node, BTRC_SHIM_ACCESSIBLE_ACTION_CANCEL)) { return NO; }
	btrcUIKitDrawnRequest(self, BTRC_SHIM_ACCESSIBLE_ACTION_CANCEL);
	return YES;
}
@end

/* The window's elements, in publish order, keyed "view:key". */
static NSMutableDictionary<NSValue*, NSMutableDictionary<NSString*, BtrcUIKitDrawnElement*>*>* btrcUIKitDrawnSets;
static NSMutableDictionary<NSValue*, NSArray<BtrcUIKitDrawnElement*>*>* btrcUIKitDrawnOrder;

static NSValue* btrcUIKitDrawnKey(BtrcUIKitWindow* window) { return [NSValue valueWithPointer:window]; }

static UIKitTraits uikitTraits(void) {
	UIKitTraits traits = {
		.button = UIAccessibilityTraitButton,
		.adjustable = UIAccessibilityTraitAdjustable,
		.text = UIAccessibilityTraitStaticText,
		.link = UIAccessibilityTraitLink,
		.image = UIAccessibilityTraitImage,
		.header = UIAccessibilityTraitHeader,
		.tabs = UIAccessibilityTraitTabBar,
		.updates = UIAccessibilityTraitUpdatesFrequently,
		.disabled = UIAccessibilityTraitNotEnabled,
		.selected = UIAccessibilityTraitSelected
	};
	if (@available(iOS 17.0, *)) { traits.toggle = UIAccessibilityTraitToggleButton; }
	return traits;
}

typedef struct {
	BtrcUIKitWindow* window;
	NSDictionary<NSString*, BtrcUIKitDrawnElement*>* before;
	NSMutableDictionary<NSString*, BtrcUIKitDrawnElement*>* now;
	NSMutableArray<BtrcUIKitDrawnElement*>* order;
	NSMutableArray* tops;
	NSMutableDictionary<NSString*, NSMutableArray*>* children;
	BtrcUIKitDrawnElement* focused;
} UIKitPublication;

static bool uikitPublishElement(void* context, unsigned int view, const BtrcShimAccessible* node, const UIKitElementDescription* description) {
	UIKitPublication* publication = context;
	NSString* name = [[NSString alloc] initWithFormat:@"%u:%lld", view, node->key];
	BtrcUIKitDrawnElement* element = [publication->before[name] retain];
	bool created = element == nil;
	if (created) { element = [[BtrcUIKitDrawnElement alloc] initWithAccessibilityContainer:publication->window->content]; }
	element->owner = publication->window;
	element->view = view;
	element->key = node->key;
	element->role = node->role;
	element->state = node->state;
	if (description->focused && !element->appFocused) { publication->focused = element; }
	element->appFocused = description->focused;
	NSString* label = btrcUIKitString(node->label);
	NSString* value = description->value == NULL ? [[NSString alloc] initWithFormat:@"%g", node->current] : btrcUIKitString(description->value);
	NSString* hint = btrcUIKitString(node->hint);
	element.accessibilityLabel = label;
	element.accessibilityValue = value.length > 0 ? value : nil;
	element.accessibilityHint = hint.length > 0 ? hint : nil;
	element.accessibilityTraits = description->traits;
	element.accessibilityIdentifier = name;
	element->local = CGRectMake(node->x, node->y, node->width, node->height);
	element.accessibilityViewIsModal = description->modal;
	[label release];
	[value release];
	[hint release];
	publication->now[name] = element;
	[publication->order addObject:element];
	if (description->child) {
		NSString* parent = [[NSString alloc] initWithFormat:@"%u:%lld", view, node->parent];
		NSMutableArray* list = publication->children[parent];
		if (list == nil) {
			list = [[NSMutableArray alloc] init];
			publication->children[parent] = list;
			[list release];
		}
		[list addObject:element];
		[parent release];
	} else {
		[publication->tops addObject:element];
	}
	[name release];
	[element release];
	return created;
}

/* Main thread. */
static void btrcUIKitDrawnRebuild(BtrcUIKitWindow* window) {
	if (btrcUIKitDrawnSets == nil) {
		btrcUIKitDrawnSets = [[NSMutableDictionary alloc] init];
		btrcUIKitDrawnOrder = [[NSMutableDictionary alloc] init];
	}
	BtrcShimWindow* handle = (BtrcShimWindow*)(void*)window;
	NSValue* windowKey = btrcUIKitDrawnKey(window);
	NSMutableDictionary<NSString*, BtrcUIKitDrawnElement*>* before = btrcUIKitDrawnSets[windowKey];
	NSMutableDictionary<NSString*, BtrcUIKitDrawnElement*>* now = [[NSMutableDictionary alloc] init];
	NSMutableArray<BtrcUIKitDrawnElement*>* order = [[NSMutableArray alloc] init];
	NSMutableArray* tops = [[NSMutableArray alloc] init];
	NSMutableDictionary<NSString*, NSMutableArray*>* children = [[NSMutableDictionary alloc] init];
	UIKitPublication publication = {window, before, now, order, tops, children, nil};
	UIKitTraits traits = uikitTraits();
	bool structure = publishElements(&publication, handle, btrcShimAccessibleViews(handle), &traits, before.count);
	/* An element with children is a group of them: VoiceOver moves into it. */
	for (BtrcUIKitDrawnElement* element in order) {
		NSArray* inside = children[element.accessibilityIdentifier];
		if (inside.count > 0) {
			element.isAccessibilityElement = NO;
			element.accessibilityContainerType = UIAccessibilityContainerTypeSemanticGroup;
			element.accessibilityElements = inside;
			for (BtrcUIKitDrawnElement* child in inside) { child.accessibilityContainer = element; }
		} else {
			element.isAccessibilityElement = YES;
			element.accessibilityElements = nil;
		}
	}
	for (BtrcUIKitDrawnElement* element in tops) { element.accessibilityContainer = window->content; }
	btrcUIKitDrawnSets[windowKey] = now;
	btrcUIKitDrawnOrder[windowKey] = order;
	window->content.accessibilityElements = tops.count > 0 ? tops : nil;
	[now release];
	[order release];
	[tops release];
	[children release];
	if (structure) { UIAccessibilityPostNotification(UIAccessibilityScreenChangedNotification, nil); }
	UIAccessibilityPostNotification(UIAccessibilityLayoutChangedNotification, publication.focused);
}

void btrcShimAccessibilityPublished(BtrcShimWindow* handle, BtrcShimAccessibleView* view, bool removed) {
	(void)view;
	(void)removed;
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	btrcUIKitOnMain(^{ btrcUIKitDrawnRebuild(window); });
}

/* Called while the window is destroyed, on the main thread. */
void btrcUIKitDrawnForget(BtrcUIKitWindow* window) {
	NSValue* windowKey = btrcUIKitDrawnKey(window);
	for (BtrcUIKitDrawnElement* element in btrcUIKitDrawnOrder[windowKey]) { element->owner = nil; }
	[btrcUIKitDrawnSets removeObjectForKey:windowKey];
	[btrcUIKitDrawnOrder removeObjectForKey:windowKey];
	window->content.accessibilityElements = nil;
}

void btrcShimAccessibilitySpeak(BtrcShimWindow* handle, const char* text, bool assertive) {
	(void)handle;
	NSString* spoken = btrcUIKitString(text);
	btrcUIKitOnMain(^{
		NSAttributedString* announcement = [[NSAttributedString alloc] initWithString:spoken attributes:@{UIAccessibilitySpeechAttributeQueueAnnouncement : @(!assertive)}];
		UIAccessibilityPostNotification(UIAccessibilityAnnouncementNotification, announcement);
		[announcement release];
	});
	[spoken release];
}

bool btrcShimAccessibilityPushAction(BtrcShimWindow* window, unsigned int view, long long key, int action) {
	unsigned long long bits = (unsigned long long)key;
	BtrcShimEvent event;
	memset(&event, 0, sizeof event);
	event.type = BTRC_SHIM_EVENT_ACCESSIBILITY_ACTION;
	event.window = btrcShimWindowId(window);
	event.control = view;
	event.data1 = (int)(unsigned int)(bits & 0xffffffffu);
	event.data2 = (int)(unsigned int)(bits >> 32);
	event.button = (unsigned int)action;
	return btrcUIKitPush(&event, NULL);
}

const char* btrcShimAccessibilityPlatformName(void) { return "UIAccessibility"; }

int btrcShimAccessibilityPlatformCount(BtrcShimWindow* window, BtrcShimAccessibleView* view) {
	(void)window;
	return view->count;
}

/* The element for `index` of `view`, main thread. */
static BtrcUIKitDrawnElement* btrcUIKitDrawnAt(BtrcUIKitWindow* window, BtrcShimAccessibleView* view, int index) {
	if (index < 0 || index >= view->count) { return nil; }
	NSString* name = [[NSString alloc] initWithFormat:@"%u:%lld", view->view, view->nodes[index].key];
	BtrcUIKitDrawnElement* element = btrcUIKitDrawnSets[btrcUIKitDrawnKey(window)][name];
	[name release];
	return element;
}

static const char* btrcUIKitDrawnRole(id element) {
	UIKitTraits traits = uikitTraits();
	BOOL group = ![element isAccessibilityElement] && [element accessibilityContainerType] == UIAccessibilityContainerTypeSemanticGroup;
	return exposedRole(&traits, [element accessibilityTraits], group);
}

/* A frame VoiceOver sees, back in the content view's points. UIKit has no
 * inverse of UIAccessibilityConvertFrameToScreenCoordinates, and the view
 * and window conversions disagree with it by the scene's offset, so this
 * subtracts where that function puts the content view's origin. */
static CGRect btrcUIKitDrawnLocal(UIView* content, CGRect screen) {
	CGPoint origin = UIAccessibilityConvertFrameToScreenCoordinates(CGRectZero, content).origin;
	return CGRectOffset(screen, -origin.x, -origin.y);
}

/* Reads the element through the UIAccessibility protocol: traits, label,
 * value, its container chain and accessibilityFrame, converted to the
 * screen from the frame in the content view. */
bool btrcShimAccessibilityPlatformRead(BtrcShimWindow* handle, BtrcShimAccessibleView* view, int index, BtrcShimExposed* out) {
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	__block bool read = false;
	btrcUIKitOnMain(^{
		BtrcUIKitDrawnElement* element = btrcUIKitDrawnAt(window, view, index);
		if (element == nil) { return; }
		btrcShimAccessibleCopy(out->role, sizeof out->role, btrcUIKitDrawnRole(element));
		btrcShimAccessibleCopy(out->label, sizeof out->label, element.accessibilityLabel.UTF8String);
		btrcShimAccessibleCopy(out->value, sizeof out->value, element.accessibilityValue == nil ? "" : element.accessibilityValue.UTF8String);
		int depth = 0;
		for (id up = element.accessibilityContainer; up != nil && up != window->content && [up isKindOfClass:[UIAccessibilityElement class]]; up = [up accessibilityContainer]) { depth++; }
		out->depth = depth;
		out->enabled = (element.accessibilityTraits & UIAccessibilityTraitNotEnabled) == 0;
		out->focused = element->appFocused;
		CGRect local = btrcUIKitDrawnLocal(window->content, element.accessibilityFrame);
		out->x = local.origin.x;
		out->y = local.origin.y;
		out->width = local.size.width;
		out->height = local.size.height;
		read = true;
	});
	return read;
}

/* Acts through the protocol, as VoiceOver does. */
bool btrcShimAccessibilityPlatformPerform(BtrcShimWindow* handle, BtrcShimAccessibleView* view, int index, int action) {
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	if (index < 0 || index >= view->count || !btrcShimAccessibleTakes(&view->nodes[index], action)) { return false; }
	__block bool done = false;
	btrcUIKitOnMain(^{
		BtrcUIKitDrawnElement* element = btrcUIKitDrawnAt(window, view, index);
		if (element == nil) { return; }
		switch (action) {
		case BTRC_SHIM_ACCESSIBLE_ACTION_PRESS: done = [element accessibilityActivate]; break;
		case BTRC_SHIM_ACCESSIBLE_ACTION_INCREMENT: [element accessibilityIncrement]; done = true; break;
		case BTRC_SHIM_ACCESSIBLE_ACTION_DECREMENT: [element accessibilityDecrement]; done = true; break;
		case BTRC_SHIM_ACCESSIBLE_ACTION_FOCUS: [element accessibilityElementDidBecomeFocused]; done = true; break;
		case BTRC_SHIM_ACCESSIBLE_ACTION_CANCEL: done = [element accessibilityPerformEscape]; break;
		default: break;
		}
	});
	return done;
}

static bool uikitElementContains(void* context, BtrcShimAccessibleView* view, int index, double x, double y) {
	BtrcUIKitWindow* window = context;
	BtrcUIKitDrawnElement* element = btrcUIKitDrawnAt(window, view, index);
	return element != nil && CGRectContainsPoint(btrcUIKitDrawnLocal(window->content, element.accessibilityFrame), CGPointMake(x, y));
}

long long btrcShimAccessibilityPlatformKeyAt(BtrcShimWindow* handle, BtrcShimAccessibleView* view, double x, double y) {
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	__block long long key = -1;
	btrcUIKitOnMain(^{ key = elementKeyAt(window, view, x, y); });
	return key;
}

/* Text input. */

@interface BtrcUIKitTextPosition : UITextPosition {
@public
	NSInteger offset;
}
@end

@implementation BtrcUIKitTextPosition
+ (instancetype)at:(NSInteger)offset {
	BtrcUIKitTextPosition* position = [[[BtrcUIKitTextPosition alloc] init] autorelease];
	position->offset = offset;
	return position;
}
@end

@interface BtrcUIKitTextRange : UITextRange {
@public
	NSInteger from;
	NSInteger to;
}
@end

@implementation BtrcUIKitTextRange
+ (instancetype)from:(NSInteger)from to:(NSInteger)to {
	BtrcUIKitTextRange* range = [[[BtrcUIKitTextRange alloc] init] autorelease];
	range->from = MIN(from, to);
	range->to = MAX(from, to);
	return range;
}
- (UITextPosition*)start { return [BtrcUIKitTextPosition at:from]; }
- (UITextPosition*)end { return [BtrcUIKitTextPosition at:to]; }
- (BOOL)isEmpty { return from == to; }
@end

/* The first responder while a drawn field takes text. Its document is the
 * composition; committed text leaves at once. */
@interface BtrcUIKitTextInputView : UIView <UITextInput> {
@public
	BtrcUIKitWindow* owner;
	NSMutableString* marked;
	NSRange selection;
	UITextInputStringTokenizer* tokenizer;
}
@property (nonatomic, assign) id<UITextInputDelegate> inputDelegate;
@property (nonatomic, copy) NSDictionary<NSAttributedStringKey, id>* markedTextStyle;
@end

static void btrcUIKitTextPush(BtrcUIKitWindow* window, unsigned int type, NSString* text, int data1, int data2) {
	BtrcShimEvent event;
	memset(&event, 0, sizeof event);
	event.type = type;
	event.window = window->identifier;
	event.data1 = data1;
	event.data2 = data2;
	btrcUIKitPush(&event, text.UTF8String);
}

static NSRange uikitRange(UIKitSelection selected) {
	return NSMakeRange(selected.start, selected.length);
}

@implementation BtrcUIKitTextInputView
@synthesize inputDelegate;
@synthesize markedTextStyle;

- (instancetype)initWithFrame:(CGRect)frame {
	self = [super initWithFrame:frame];
	if (self == nil) { return nil; }
	marked = [[NSMutableString alloc] init];
	tokenizer = [[UITextInputStringTokenizer alloc] initWithTextInput:self];
	self.userInteractionEnabled = NO;
	self.backgroundColor = UIColor.clearColor;
	self.isAccessibilityElement = NO;
	return self;
}

- (void)dealloc {
	[marked release];
	[tokenizer release];
	[markedTextStyle release];
	[super dealloc];
}

- (BOOL)canBecomeFirstResponder { return owner != nil && owner->textInput; }

- (UIKeyboardType)keyboardType { return UIKeyboardTypeDefault; }
- (UITextAutocorrectionType)autocorrectionType { return UITextAutocorrectionTypeNo; }

- (void)composition {
	UIKitSelection characters = compositionCharacters(marked, marked.length, selection.location, selection.length);
	btrcUIKitTextPush(owner, BTRC_SHIM_EVENT_TEXT_EDITING, marked, (int)characters.start, (int)characters.length);
}

- (void)commit:(NSString*)text {
	if (marked.length > 0) {
		[marked setString:@""];
		selection = NSMakeRange(0, 0);
		[self composition];
	}
	/* A hardware key's Return, Tab and Delete reach the window as keys,
	 * which ShimWindow turns into the same commands. */
	switch (committedText(text, text.length, btrcUIKitHardwareKeyHeld(owner))) {
	case UIKIT_NEWLINE: btrcUIKitTextPush(owner, BTRC_SHIM_EVENT_TEXT_COMMAND, @"insertNewline:", 0, 0); break;
	case UIKIT_TAB: btrcUIKitTextPush(owner, BTRC_SHIM_EVENT_TEXT_COMMAND, @"insertTab:", 0, 0); break;
	case UIKIT_INSERT: btrcUIKitTextPush(owner, BTRC_SHIM_EVENT_TEXT_INPUT, text, 0, 0); break;
	default: break;
	}
}

- (BOOL)hasText { return marked.length > 0; }
- (void)insertText:(NSString*)text { [self commit:text]; }

- (void)deleteBackward {
	if (marked.length > 0) {
		NSRange last = [marked rangeOfComposedCharacterSequenceAtIndex:marked.length - 1];
		[marked deleteCharactersInRange:last];
		selection = NSMakeRange(marked.length, 0);
		[self composition];
		return;
	}
	if (!btrcUIKitHardwareKeyHeld(owner)) { btrcUIKitTextPush(owner, BTRC_SHIM_EVENT_TEXT_COMMAND, @"deleteBackward:", 0, 0); }
}

- (void)setMarkedText:(NSString*)text selectedRange:(NSRange)range {
	[marked setString:text == nil ? @"" : text];
	selection = uikitRange(boundedSelection(range.location, range.length, marked.length));
	[self composition];
}

- (void)unmarkText {
	NSString* done = [[marked copy] autorelease];
	[self commit:done];
}

- (void)drop {
	if (marked.length == 0) { return; }
	[marked setString:@""];
	selection = NSMakeRange(0, 0);
	[self composition];
}

- (NSString*)textInRange:(UITextRange*)range {
	BtrcUIKitTextRange* r = (BtrcUIKitTextRange*)range;
	return [marked substringWithRange:uikitRange(markedRange(r->from, r->to, marked.length))];
}

- (void)replaceRange:(UITextRange*)range withText:(NSString*)text {
	(void)range;
	[self commit:text];
}

- (UITextRange*)selectedTextRange { return [BtrcUIKitTextRange from:(NSInteger)selection.location to:(NSInteger)(selection.location + selection.length)]; }

- (void)setSelectedTextRange:(UITextRange*)range {
	BtrcUIKitTextRange* r = (BtrcUIKitTextRange*)range;
	selection = uikitRange(markedRange(r->from, r->to, marked.length));
}

- (UITextRange*)markedTextRange { return marked.length == 0 ? nil : [BtrcUIKitTextRange from:0 to:(NSInteger)marked.length]; }
- (UITextPosition*)beginningOfDocument { return [BtrcUIKitTextPosition at:0]; }
- (UITextPosition*)endOfDocument { return [BtrcUIKitTextPosition at:(NSInteger)marked.length]; }

- (UITextRange*)textRangeFromPosition:(UITextPosition*)from toPosition:(UITextPosition*)to {
	return [BtrcUIKitTextRange from:((BtrcUIKitTextPosition*)from)->offset to:((BtrcUIKitTextPosition*)to)->offset];
}

- (UITextPosition*)positionFromPosition:(UITextPosition*)position offset:(NSInteger)offset {
	NSInteger at = movedPosition(((BtrcUIKitTextPosition*)position)->offset, offset, (NSInteger)marked.length);
	return at < 0 ? nil : [BtrcUIKitTextPosition at:at];
}

- (UITextPosition*)positionFromPosition:(UITextPosition*)position inDirection:(UITextLayoutDirection)direction offset:(NSInteger)offset {
	BOOL back = direction == UITextLayoutDirectionLeft || direction == UITextLayoutDirectionUp;
	return [self positionFromPosition:position offset:back ? -offset : offset];
}

- (NSComparisonResult)comparePosition:(UITextPosition*)position toPosition:(UITextPosition*)other {
	NSInteger a = ((BtrcUIKitTextPosition*)position)->offset, b = ((BtrcUIKitTextPosition*)other)->offset;
	return a < b ? NSOrderedAscending : a > b ? NSOrderedDescending : NSOrderedSame;
}

- (NSInteger)offsetFromPosition:(UITextPosition*)from toPosition:(UITextPosition*)to {
	return ((BtrcUIKitTextPosition*)to)->offset - ((BtrcUIKitTextPosition*)from)->offset;
}

- (id<UITextInputTokenizer>)tokenizer { return tokenizer; }

- (UITextPosition*)positionWithinRange:(UITextRange*)range farthestInDirection:(UITextLayoutDirection)direction {
	BtrcUIKitTextRange* r = (BtrcUIKitTextRange*)range;
	BOOL back = direction == UITextLayoutDirectionLeft || direction == UITextLayoutDirectionUp;
	return [BtrcUIKitTextPosition at:back ? r->from : r->to];
}

- (UITextRange*)characterRangeByExtendingPosition:(UITextPosition*)position inDirection:(UITextLayoutDirection)direction {
	NSInteger at = ((BtrcUIKitTextPosition*)position)->offset;
	BOOL back = direction == UITextLayoutDirectionLeft || direction == UITextLayoutDirectionUp;
	return [BtrcUIKitTextRange from:at to:back ? MAX(0, at - 1) : MIN((NSInteger)marked.length, at + 1)];
}

- (NSWritingDirection)baseWritingDirectionForPosition:(UITextPosition*)position inDirection:(UITextStorageDirection)direction {
	(void)position;
	(void)direction;
	return NSWritingDirectionNatural;
}

- (void)setBaseWritingDirection:(NSWritingDirection)direction forRange:(UITextRange*)range {
	(void)direction;
	(void)range;
}

/* The view sits on the drawn caret, so the caret is its bounds. */
- (CGRect)firstRectForRange:(UITextRange*)range {
	(void)range;
	return self.bounds;
}

- (CGRect)caretRectForPosition:(UITextPosition*)position {
	(void)position;
	return CGRectMake(0.0, 0.0, 2.0, self.bounds.size.height);
}

- (NSArray<UITextSelectionRect*>*)selectionRectsForRange:(UITextRange*)range {
	(void)range;
	return @[];
}

- (UITextPosition*)closestPositionToPoint:(CGPoint)point {
	(void)point;
	return [BtrcUIKitTextPosition at:(NSInteger)marked.length];
}

- (UITextPosition*)closestPositionToPoint:(CGPoint)point withinRange:(UITextRange*)range {
	(void)point;
	return range.end;
}

- (UITextRange*)characterRangeAtPoint:(CGPoint)point {
	(void)point;
	return [BtrcUIKitTextRange from:(NSInteger)marked.length to:(NSInteger)marked.length];
}
@end

static NSMutableDictionary<NSValue*, BtrcUIKitTextInputView*>* btrcUIKitTextViews;

/* Main thread. */
static BtrcUIKitTextInputView* btrcUIKitTextView(BtrcUIKitWindow* window) {
	if (btrcUIKitTextViews == nil) { btrcUIKitTextViews = [[NSMutableDictionary alloc] init]; }
	NSValue* key = btrcUIKitDrawnKey(window);
	BtrcUIKitTextInputView* view = btrcUIKitTextViews[key];
	if (view == nil) {
		view = [[BtrcUIKitTextInputView alloc] initWithFrame:CGRectMake(0.0, 0.0, 1.0, 1.0)];
		view->owner = window;
		btrcUIKitTextViews[key] = view;
		[view release];
	}
	if (view.superview != window->content) { [window->content addSubview:view]; }
	return view;
}

void btrcUIKitDrawnTextForget(BtrcUIKitWindow* window) {
	NSValue* key = btrcUIKitDrawnKey(window);
	BtrcUIKitTextInputView* view = btrcUIKitTextViews[key];
	if (view == nil) { return; }
	view->owner = nil;
	[view resignFirstResponder];
	[view removeFromSuperview];
	[btrcUIKitTextViews removeObjectForKey:key];
}

BOOL btrcUIKitDrawnTextActive(BtrcUIKitWindow* window) {
	BtrcUIKitTextInputView* view = btrcUIKitTextViews[btrcUIKitDrawnKey(window)];
	return window->textInput && view != nil && view.isFirstResponder;
}

void btrcShimWindowStartTextInput(BtrcShimWindow* handle) {
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	btrcUIKitOnMain(^{
		window->textInput = YES;
		[btrcUIKitTextView(window) becomeFirstResponder];
	});
}

void btrcShimWindowStopTextInput(BtrcShimWindow* handle) {
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	btrcUIKitOnMain(^{
		BtrcUIKitTextInputView* view = btrcUIKitTextViews[btrcUIKitDrawnKey(window)];
		[view drop];
		window->textInput = NO;
		[view resignFirstResponder];
	});
}

bool btrcShimWindowTextInputActive(BtrcShimWindow* window) { return btrcUIKitWindow(window)->textInput; }

void btrcShimWindowClearComposition(BtrcShimWindow* handle) {
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	btrcUIKitOnMain(^{
		BtrcUIKitTextInputView* view = btrcUIKitTextViews[btrcUIKitDrawnKey(window)];
		if (view != nil && view->marked.length > 0) {
			[view.inputDelegate textWillChange:view];
			[view drop];
			[view.inputDelegate textDidChange:view];
		}
	});
}

/* x, y, width and height in the content view's points. */
void btrcShimWindowSetTextInputArea(BtrcShimWindow* handle, int x, int y, int width, int height) {
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	btrcUIKitOnMain(^{
		BtrcUIKitTextInputView* view = btrcUIKitTextView(window);
		view.frame = CGRectMake(x, y, MAX(1, width), MAX(1, height));
		[view.inputDelegate selectionDidChange:view];
	});
}

/* The deliver calls run the UITextInput methods the keyboard calls. */
static bool btrcUIKitDeliver(BtrcShimWindow* handle, void (^work)(BtrcUIKitTextInputView* view)) {
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	__block bool done = false;
	btrcUIKitOnMain(^{
		if (!window->textInput) { return; }
		work(btrcUIKitTextView(window));
		done = true;
	});
	return done;
}

bool btrcShimWindowDeliverText(BtrcShimWindow* window, const char* text) {
	NSString* value = btrcUIKitString(text);
	bool done = btrcUIKitDeliver(window, ^(BtrcUIKitTextInputView* view) { [view insertText:value]; });
	[value release];
	return done;
}

/* start and length count characters (code points). */
bool btrcShimWindowDeliverComposition(BtrcShimWindow* window, const char* text, int start, int length) {
	NSString* value = btrcUIKitString(text);
	NSRange selection = uikitRange(compositionUnits(value, value.length, start, length));
	bool done = btrcUIKitDeliver(window, ^(BtrcUIKitTextInputView* view) {
		if (value.length == 0) { [view drop]; }
		else { [view setMarkedText:value selectedRange:selection]; }
	});
	[value release];
	return done;
}

bool btrcShimWindowDeliverCommand(BtrcShimWindow* window, const char* name) {
	int command = textCommand(name);
	NSString* value = command == UIKIT_COMMAND ? btrcUIKitString(name) : nil;
	bool done = btrcUIKitDeliver(window, ^(BtrcUIKitTextInputView* view) {
		switch (command) {
		case UIKIT_DELETE: [view deleteBackward]; break;
		case UIKIT_NEWLINE: [view insertText:@"\n"]; break;
		case UIKIT_TAB: [view insertText:@"\t"]; break;
		default: btrcUIKitTextPush(view->owner, BTRC_SHIM_EVENT_TEXT_COMMAND, value, 0, 0); break;
		}
	});
	[value release];
	return done;
}

/* What a hardware key types arrives through insertText: or deleteBackward. */
bool btrcShimWindowDeliverKey(BtrcShimWindow* window, const char* characters, int keyCode) {
	NSString* value = btrcUIKitString(characters);
	bool done = btrcUIKitDeliver(window, ^(BtrcUIKitTextInputView* view) {
		if (keyCode == 42 /* UIKeyboardHIDUsageKeyboardDeleteOrBackspace */) { [view deleteBackward]; }
		else if (value.length > 0) { [view insertText:value]; }
	});
	[value release];
	return done;
}

/* The caret rectangle the keyboard is given, on the screen in points. */
double btrcShimWindowTextInputCaret(BtrcShimWindow* handle, int component) {
	BtrcUIKitWindow* window = btrcUIKitWindow(handle);
	__block CGRect rect = CGRectZero;
	btrcUIKitOnMain(^{
		BtrcUIKitTextInputView* view = btrcUIKitTextView(window);
		CGRect caret = [view firstRectForRange:[BtrcUIKitTextRange from:0 to:0]];
		rect = view.window == nil ? caret : [view convertRect:caret toCoordinateSpace:view.window.screen.coordinateSpace];
	});
	switch (component) {
	case 0: return rect.origin.x;
	case 1: return rect.origin.y;
	case 2: return rect.size.width;
	default: return rect.size.height;
	}
}

const char* btrcShimTextInputPlatformName(void) { return "UITextInput"; }
