#import "AppKitToolbar.h"

@implementation BTRCWindowToolbar {
	NSToolbar *_toolbar;
	NSMutableDictionary<NSToolbarItemIdentifier, NSToolbarItem *> *_commands;
}

- (BOOL)attachToWindow:(NSWindow *)window {
	if (window.toolbar != nil || _toolbar != nil) { return NO; }
	/* Each window has its own list, independent of other windows and
	 * persisted customization from an earlier run. */
	_toolbar = [[NSToolbar alloc] initWithIdentifier:NSUUID.UUID.UUIDString];
	_commands = [[NSMutableDictionary alloc] init];
	_toolbar.delegate = self;
	_toolbar.displayMode = NSToolbarDisplayModeIconOnly;
	window.toolbar = _toolbar;
	_toolbar.visible = YES;
	return YES;
}

- (void)detachFromWindow:(NSWindow *)window {
	if (window.toolbar == _toolbar) { window.toolbar = nil; }
	_toolbar.delegate = nil;
	[_commands removeAllObjects];
#if !__has_feature(objc_arc)
	[_toolbar release];
#endif
	_toolbar = nil;
}

- (void)dealloc {
	_toolbar.delegate = nil;
#if !__has_feature(objc_arc)
	[_toolbar release];
	[_commands release];
	[super dealloc];
#endif
}

- (NSArray<NSToolbarItemIdentifier> *)toolbarAllowedItemIdentifiers:(NSToolbar *)toolbar {
	(void)toolbar;
	return _commands.allKeys;
}

- (NSArray<NSToolbarItemIdentifier> *)toolbarDefaultItemIdentifiers:(NSToolbar *)toolbar {
	(void)toolbar;
	return @[];
}

- (NSToolbarItem *)toolbar:(NSToolbar *)toolbar itemForItemIdentifier:(NSToolbarItemIdentifier)identifier willBeInsertedIntoToolbar:(BOOL)inserted {
	(void)toolbar;
	(void)inserted;
	return _commands[identifier];
}

- (void)appendItem:(NSToolbarItem *)item {
	item.autovalidates = NO;
	_commands[item.itemIdentifier] = item;
	[_toolbar insertItemWithItemIdentifier:item.itemIdentifier atIndex:(NSInteger)_toolbar.items.count];
}

- (void)appendSpace:(BOOL)flexible {
	[_toolbar insertItemWithItemIdentifier:flexible ? NSToolbarFlexibleSpaceItemIdentifier : NSToolbarSpaceItemIdentifier atIndex:(NSInteger)_toolbar.items.count];
}
@end

@implementation NSToolbarItem (BTRCCommands)
+ (NSToolbarItem *)btrcCommand:(NSString *)identifier label:(NSString *)label image:(NSImage *)image toggle:(BOOL)toggle {
	NSToolbarItem *item;
	if (toggle) {
		/* SelectAny allows a single toggle to turn back off independently
		 * of every other selected item in the same toolbar. */
		item = image ? [NSToolbarItemGroup groupWithItemIdentifier:identifier images:@[image] selectionMode:NSToolbarItemGroupSelectionModeSelectAny labels:@[label] target:nil action:NULL]
		             : [NSToolbarItemGroup groupWithItemIdentifier:identifier titles:@[label] selectionMode:NSToolbarItemGroupSelectionModeSelectAny labels:@[label] target:nil action:NULL];
	} else {
		item = [[NSToolbarItem alloc] initWithItemIdentifier:identifier];
#if !__has_feature(objc_arc)
		[item autorelease];
#endif
		item.image = image;
	}
	[item btrcSetLabel:label];
	return item;
}

+ (NSToolbarItem *)btrcMenu:(NSString *)identifier menu:(NSMenu *)menu {
	NSMenuToolbarItem *item = [[NSMenuToolbarItem alloc] initWithItemIdentifier:identifier];
	item.menu = menu;
#if !__has_feature(objc_arc)
	[item autorelease];
#endif
	return item;
}

+ (NSToolbarItem *)btrcSearch:(NSString *)identifier {
	NSSearchToolbarItem *item = [[NSSearchToolbarItem alloc] initWithItemIdentifier:identifier];
	item.searchField.sendsSearchStringImmediately = YES;
#if !__has_feature(objc_arc)
	[item autorelease];
#endif
	return item;
}

- (NSSearchField *)btrcSearchField {
	return [self isKindOfClass:NSSearchToolbarItem.class] ? ((NSSearchToolbarItem *)self).searchField : nil;
}

- (void)btrcSetLabel:(NSString *)label {
	self.label = label;
	self.paletteLabel = label;
	NSSearchField *field = self.btrcSearchField;
	if (field) {
		field.placeholderString = label;
		field.accessibilityLabel = label;
	} else if ([self isKindOfClass:NSToolbarItemGroup.class]) {
		NSToolbarItem *segment = ((NSToolbarItemGroup *)self).subitems.firstObject;
		segment.label = label;
		if (!segment.image) { segment.title = label; }
	} else if (!self.image) {
		self.title = label;
	}
}

- (BOOL)btrcChecked { return [(NSToolbarItemGroup *)self isSelectedAtIndex:0]; }
- (void)btrcSetChecked:(BOOL)checked { [(NSToolbarItemGroup *)self setSelected:checked atIndex:0]; }
@end
