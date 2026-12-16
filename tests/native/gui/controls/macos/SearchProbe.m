#import "SearchProbe.h"

static NSTextView *editor;
static NSRange selection;

@implementation SearchProbe
+ (BOOL)systemStyle:(NSView *)view {
	if (![view isKindOfClass:NSSearchField.class]) return NO;
	NSSearchField *field = (NSSearchField *)view;
	NSSearchFieldCell *cell = field.cell;
	NSSearchField *reference = [[NSSearchField alloc] initWithFrame:field.frame];
	reference.controlSize = field.controlSize;
	BOOL matches = [cell isKindOfClass:NSSearchFieldCell.class] && cell.searchButtonCell && cell.cancelButtonCell
		&& field.isBezeled && NSHeight(field.frame) == field.fittingSize.height
		&& [field.font isEqual:reference.font] && [field.accessibilityLabel isEqualToString:@"Library search"];
	[reference release];
	return matches;
}

+ (BOOL)typeDraft:(NSView *)view {
	editor = (NSTextView *)[(NSSearchField *)view currentEditor];
	if (!editor) return NO;
	[editor insertText:@"ocean" replacementRange:NSMakeRange(0, editor.string.length)];
	selection = NSMakeRange(1, 2);
	editor.selectedRange = selection;
	return [editor.string isEqualToString:@"ocean"];
}

+ (BOOL)sameEditor:(NSView *)view {
	NSSearchField *field = (NSSearchField *)view;
	NSSearchFieldCell *cell = field.cell;
	NSAppearanceName appearance = [field.window.appearance.name isEqualToString:NSAppearanceNameDarkAqua]
		? NSAppearanceNameAqua : NSAppearanceNameDarkAqua;
	field.window.appearance = [NSAppearance appearanceNamed:appearance];
	if (![field.effectiveAppearance.name isEqualToString:appearance]) return NO;
	NSRect text = [cell searchTextRectForBounds:field.bounds];
	NSRect cancel = [cell cancelButtonRectForBounds:field.bounds];
	return field.currentEditor == editor && NSEqualRanges(editor.selectedRange, selection)
		&& [editor.string isEqualToString:@"ocean"] && [field.accessibilityLabel isEqualToString:@"Library search"]
		&& NSWidth(text) >= 3 * NSHeight(field.frame) && NSContainsRect(field.bounds, cancel)
		&& NSHeight(view.frame) == view.fittingSize.height && NSMidY(view.frame) == NSMidY(view.superview.bounds);
}

+ (BOOL)clear:(NSView *)view {
	NSSearchField *field = (NSSearchField *)view;
	NSSearchFieldCell *cell = field.cell;
	[cell.cancelButtonCell performClick:field];
	return field.stringValue.length == 0;
}

+ (BOOL)command:(NSView *)view submit:(BOOL)submit {
	NSSearchField *field = (NSSearchField *)view;
	NSTextView *active = (NSTextView *)field.currentEditor;
	return active && [field.delegate control:field textView:active
		doCommandBySelector:submit ? @selector(insertNewline:) : @selector(cancelOperation:)];
}

+ (BOOL)customStyle:(NSView *)view {
	NSSearchField *field = (NSSearchField *)view;
	NSSearchFieldCell *cell = field.cell;
	for (NSView *child in field.superview.subviews) {
		if (!NSContainsRect(field.superview.bounds, child.frame)) return NO;
	}
	return NSWidth(field.frame) > 0 && !field.isBezeled && !cell.searchButtonCell && !cell.cancelButtonCell;
}
@end
