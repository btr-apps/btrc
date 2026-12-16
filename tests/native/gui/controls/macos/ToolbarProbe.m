#import "ToolbarProbe.h"

@implementation ToolbarProbe
+ (NSToolbar *)toolbar {
	for (NSWindow *window in NSApp.windows) {
		if ([window.title isEqualToString:@"Toolbar test"]) { return window.toolbar; }
	}
	return nil;
}

+ (BOOL)verifySetup {
	NSToolbar *toolbar = self.toolbar;
	if (!toolbar.visible || toolbar.items.count != 7) { return NO; }
	NSToolbarItem *play = toolbar.items[0], *toggle = toolbar.items[2], *menu = toolbar.items[4], *search = toolbar.items[6];
	if (![search isKindOfClass:NSSearchToolbarItem.class]) { return NO; }
	NSSearchToolbarItem *item = (NSSearchToolbarItem *)search;
	NSSearchField *field = item.searchField;
	return play.image != nil && !play.enabled && [play.label isEqualToString:@"Start"]
	    && [play.toolTip isEqualToString:@"Start playback"] && play.action && play.target
	    && [toggle isKindOfClass:NSToolbarItemGroup.class] && [(NSToolbarItemGroup *)toggle isSelectedAtIndex:0]
	    && [menu isKindOfClass:NSMenuToolbarItem.class] && ((NSMenuToolbarItem *)menu).menu.numberOfItems == 1
	    && field.currentEditor != nil && field.currentEditor == field.window.firstResponder
	    && !item.resignsFirstResponderWithCancel && [field.accessibilityLabel isEqualToString:@"Find songs"]
	    && play.visibilityPriority == NSToolbarItemVisibilityPriorityHigh
	    && search.visibilityPriority > NSToolbarItemVisibilityPriorityHigh
	    && [field.stringValue isEqualToString:@"Restored"]
	    && [field.placeholderString isEqualToString:@"Find songs"];
}

+ (NSSearchToolbarItem *)search {
	return (NSSearchToolbarItem *)self.toolbar.items.lastObject;
}

+ (BOOL)searchOverflowed {
	NSSearchToolbarItem *item = self.search;
	NSMenuItem *find = item.menuFormRepresentation;
	return ![self.toolbar.visibleItems containsObject:item] && item.visibilityPriority == NSToolbarItemVisibilityPriorityLow
	    && find.action && find.target && [find.title isEqualToString:@"Find songs"]
	    && [item.searchField.stringValue isEqualToString:@"Restored"];
}

+ (BOOL)chooseFind {
	NSMenuItem *find = self.search.menuFormRepresentation;
	return find.enabled && find.target && find.action && [NSApp sendAction:find.action to:find.target from:find];
}

+ (BOOL)searchFocused {
	NSSearchToolbarItem *item = self.search;
	NSSearchField *field = item.searchField;
	NSText *editor = field.currentEditor;
	return [self.toolbar.visibleItems containsObject:item] && editor && editor == field.window.firstResponder
	    && editor.frame.size.width > field.frame.size.height
	    && [editor.string isEqualToString:@"Restored"] && [field.stringValue isEqualToString:editor.string]
	    && [field.placeholderString isEqualToString:@"Find songs"];
}

+ (BOOL)queueDraft {
	NSSearchField *field = self.search.searchField;
	if (!field.enabled || !field.target || !field.action) { return NO; }
	field.stringValue = @"Queued draft";
	return [field sendAction:field.action to:field.target];
}

+ (BOOL)searchDisabled {
	NSSearchToolbarItem *item = self.search;
	return !item.enabled && !item.searchField.enabled && !item.menuFormRepresentation.enabled
	    && item.searchField.currentEditor == nil && item.visibilityPriority == NSToolbarItemVisibilityPriorityLow
	    && [item.searchField.stringValue isEqualToString:@"Restored"];
}

+ (BOOL)verifySort:(int)step {
	static uintptr_t originalToolbarItem, originalChoice;
	NSArray<NSToolbarItem *> *items = self.toolbar.items;
	if (items.count < 2) { return NO; }
	NSMenuToolbarItem *sort = (NSMenuToolbarItem *)items[items.count - 2];
	if (![sort isKindOfClass:NSMenuToolbarItem.class]) { return NO; }
	NSMenuItem *choice = sort.menu.itemArray.firstObject;
	uintptr_t item = (uintptr_t)(__bridge void *)sort;
	uintptr_t action = (uintptr_t)(__bridge void *)choice;
	if (step == 0) {
		originalToolbarItem = item;
		originalChoice = action;
		if (!sort.enabled || sort.menu.numberOfItems != 1 || ![choice.title isEqualToString:@"Date"]) { return NO; }
		[sort.menu performActionForItemAtIndex:0];
		return YES;
	}
	if (item != originalToolbarItem) { return NO; }
	if (step == 1) {
		return !sort.enabled && action == originalChoice && choice.state == NSControlStateValueOn
		    && [choice.title isEqualToString:@"Datum"] && choice.target && choice.action;
	}
	if (step == 2) {
		if (!sort.enabled || sort.menu.numberOfItems != 2 || sort.menuFormRepresentation.submenu.numberOfItems != 2) { return NO; }
		NSMenuItem *second = sort.menu.itemArray.lastObject;
		if (![second.title isEqualToString:@"Name"] || !second.target || !second.action) { return NO; }
		[sort.menu performActionForItemAtIndex:1];
		return YES;
	}
	return !choice.target && !choice.action;
}

+ (BOOL)press {
	NSToolbarItem *play = self.toolbar.items.firstObject;
	return play.target && play.action && [NSApp sendAction:play.action to:play.target from:play];
}

+ (BOOL)verifyCancelled {
	NSMenuItem *command = ((NSMenuToolbarItem *)self.toolbar.items[4]).menu.itemArray.firstObject;
	return command.target == nil && command.action == NULL;
}
@end
