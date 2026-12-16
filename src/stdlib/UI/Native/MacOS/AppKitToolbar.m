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

- (void)btrcSetLabel:(NSString *)label {
	NSString *previous = self.label;
	NSSearchField *field = [self isKindOfClass:NSSearchToolbarItem.class] ? ((NSSearchToolbarItem *)self).searchField : nil;
	/* Keep automatic help in sync when the locale or action changes.
	 * Preserve custom help, including any keyboard shortcut. */
	if (!field && (!self.toolTip.length || [self.toolTip isEqualToString:previous])) {
		self.toolTip = label;
	}
	/* Keep alternating text actions stable without retaining a history
	 * of every prior localization. AppKit measures the two labels. */
	if (@available(macOS 13.0, *)) {
		if (!field && !self.image && previous.length && ![previous isEqualToString:label]) {
			self.possibleLabels = [NSSet setWithObjects:previous, label, nil];
		}
	}
	self.label = label;
	self.paletteLabel = label;
	if (field) {
		field.placeholderString = label;
		field.accessibilityLabel = label;
	} else if ([self isKindOfClass:NSToolbarItemGroup.class]) {
		NSToolbarItem *segment = ((NSToolbarItemGroup *)self).subitems.firstObject;
		segment.label = label;
		segment.paletteLabel = label;
		segment.toolTip = self.toolTip;
		if (!segment.image) { segment.title = label; }
	} else if (!self.image) {
		self.title = label;
	}
}
@end
