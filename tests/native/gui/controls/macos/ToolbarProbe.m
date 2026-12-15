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
	return play.image != nil && !play.enabled && [play.label isEqualToString:@"Start"]
	    && [play.toolTip isEqualToString:@"Start playback"] && play.action && play.target
	    && [toggle isKindOfClass:NSToolbarItemGroup.class] && [(NSToolbarItemGroup *)toggle isSelectedAtIndex:0]
	    && [menu isKindOfClass:NSMenuToolbarItem.class] && ((NSMenuToolbarItem *)menu).menu.numberOfItems == 1
	    && [search isKindOfClass:NSSearchToolbarItem.class]
	    && play.visibilityPriority == NSToolbarItemVisibilityPriorityHigh
	    && search.visibilityPriority == NSToolbarItemVisibilityPriorityLow
	    && [((NSSearchToolbarItem *)search).searchField.stringValue isEqualToString:@"Restored"]
	    && [((NSSearchToolbarItem *)search).searchField.placeholderString isEqualToString:@"Find songs"];
}

+ (BOOL)verifyOverflow {
	NSToolbar *toolbar = self.toolbar;
	NSMenuItem *play = toolbar.items.firstObject.menuFormRepresentation;
	NSMenuItem *repeat = toolbar.items[2].menuFormRepresentation;
	NSMenuItem *actions = toolbar.items[4].menuFormRepresentation;
	if (![play.title isEqualToString:@"Start"] || !play.target || !play.action) { return NO; }
	if (repeat.submenu.numberOfItems != 1 || actions.submenu.numberOfItems != 1) { return NO; }
	return toolbar.visibleItems.count > 0 && toolbar.visibleItems.count < toolbar.items.count;
}

+ (BOOL)press {
	NSToolbarItem *play = self.toolbar.items.firstObject;
	return play.target && play.action && [NSApp sendAction:play.action to:play.target from:play];
}

+ (BOOL)sendActions {
	NSToolbar *toolbar = self.toolbar;
	if (!toolbar.items.firstObject.enabled || !self.press) { return NO; }
	NSToolbarItemGroup *toggle = (NSToolbarItemGroup *)toolbar.items[2];
	[toggle.menuFormRepresentation.submenu performActionForItemAtIndex:0];
	if ([toggle isSelectedAtIndex:0]) { return NO; }
	NSSearchField *search = ((NSSearchToolbarItem *)toolbar.items[6]).searchField;
	search.stringValue = @"Guitare";
	if (!search.target || !search.action || ![search sendAction:search.action to:search.target]) { return NO; }
	[((NSMenuToolbarItem *)toolbar.items[4]).menu performActionForItemAtIndex:0];
	return YES;
}

+ (BOOL)verifyCancelled {
	NSMenuItem *command = ((NSMenuToolbarItem *)self.toolbar.items[4]).menu.itemArray.firstObject;
	return command.target == nil && command.action == NULL;
}
@end
