#import "SearchProbe.h"

static NSTextView *editor;
static NSRange selection;

@implementation SearchProbe
+ (BOOL)systemStyle:(NSView *)view {
	if (![view isKindOfClass:NSSearchField.class]) return NO;
	NSSearchField *field = (NSSearchField *)view;
	NSSearchFieldCell *cell = field.cell;
	NSSearchField *reference = [[NSSearchField alloc] initWithFrame:field.frame];
	BOOL matches = [cell isKindOfClass:NSSearchFieldCell.class] && cell.searchButtonCell && cell.cancelButtonCell
		&& field.isBezeled && NSHeight(field.frame) == field.fittingSize.height
		&& [field.font isEqual:reference.font] && [field.accessibilityLabel isEqualToString:@"Library search"];
	[reference release];
	for (NSAppearanceName appearance in @[NSAppearanceNameAqua, NSAppearanceNameDarkAqua]) {
		field.window.appearance = [NSAppearance appearanceNamed:appearance];
		if (![field.effectiveAppearance.name isEqualToString:appearance]) return NO;
	}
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
	return [(NSSearchField *)view currentEditor] == editor && NSEqualRanges(editor.selectedRange, selection)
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
	return !field.isBezeled && !cell.searchButtonCell && !cell.cancelButtonCell;
}
@end
