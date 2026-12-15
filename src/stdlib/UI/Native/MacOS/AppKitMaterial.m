#import <AppKit/AppKit.h>
#import <QuartzCore/QuartzCore.h>
#include "AppKitMaterial.h"

/* NSGlassEffectView's properties, which the macOS 26 SDK declares and
 * older SDKs do not. */
@protocol BTRCGlassEffect <NSObject>
@property CGFloat cornerRadius;
@property (strong) NSView *contentView;
@property BOOL effectIsInteractive;
@property (copy) NSColor *tintColor;
@end

/* Local action frames already use top-left coordinates before the group
 * receives its first size. Keep that origin stable when glass lays out. */
@interface BTRCToolbarContent : NSView
@end
@implementation BTRCToolbarContent
- (BOOL)isFlipped { return YES; }
@end

@implementation BTRCMaterialHost {
	NSView *_material;
	NSView *_toolbarContent;
	BOOL _glass;
}

+ (instancetype)makeViewWithKind:(int)kind {
	if (kind < 0 || kind > 4) { return nil; }
	BTRCMaterialHost *host = [[BTRCMaterialHost alloc] initWithFrame:NSMakeRect(0.0, 0.0, 1.0, 1.0)];
	if (host == nil) { return nil; }
	host.wantsLayer = YES;
	Class glass = NSClassFromString(@"NSGlassEffectView");
	NSView *material = nil;
	if (kind >= 2 && glass != Nil && [glass isSubclassOfClass:[NSView class]]) {
		material = [[glass alloc] initWithFrame:host.bounds];
		host->_glass = material != nil;
	}
	if (material == nil) {
		NSVisualEffectView *effect = [[NSVisualEffectView alloc] initWithFrame:host.bounds];
		if (effect == nil) {
#if !__has_feature(objc_arc)
			[host release];
#endif
			return nil;
		}
		switch (kind) {
		case 0:
			effect.material = NSVisualEffectMaterialUnderWindowBackground;
			effect.blendingMode = NSVisualEffectBlendingModeBehindWindow;
			break;
		case 1:
			effect.material = NSVisualEffectMaterialSidebar;
			effect.blendingMode = NSVisualEffectBlendingModeBehindWindow;
			break;
		case 2:
			effect.material = NSVisualEffectMaterialTitlebar;
			effect.blendingMode = NSVisualEffectBlendingModeWithinWindow;
			break;
		case 3:
			effect.material = NSVisualEffectMaterialPopover;
			effect.blendingMode = NSVisualEffectBlendingModeWithinWindow;
			break;
		default:
			effect.material = NSVisualEffectMaterialSheet;
			effect.blendingMode = NSVisualEffectBlendingModeWithinWindow;
			break;
		}
		/* A window background and a sidebar go flat in an inactive window,
		 * as AppKit's own do; bars, popovers and sheets stay translucent. */
		effect.state = kind <= 1 ? NSVisualEffectStateFollowsWindowActiveState : NSVisualEffectStateActive;
		material = effect;
	}
	material.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;
	[host addSubview:material];
	/* The host keeps the reference alloc returned until it is deallocated. */
	host->_material = material;
#if __has_feature(objc_arc)
	return host;
#else
	return [host autorelease];
#endif
}

+ (instancetype)makeToolbarGroup {
	if (![NSThread isMainThread]) { return nil; }
	BTRCMaterialHost *host = [self makeViewWithKind:2];
	if (!host) { return nil; }
	NSView *content = [[BTRCToolbarContent alloc] initWithFrame:host.bounds];
	if (!content) { return nil; }
	host->_toolbarContent = content;
	if (host->_glass) {
		/* AppKit adjusts the contrast of controls embedded in contentView. */
		id<BTRCGlassEffect> glass = (id<BTRCGlassEffect>)host->_material;
		glass.contentView = content;
		if ([glass respondsToSelector:@selector(setEffectIsInteractive:)]) {
			glass.effectIsInteractive = YES;
		}
	} else {
		content.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;
		[host->_material addSubview:content];
	}
	return host;
}

- (NSView *)toolbarContent { return _toolbarContent; }

- (void)layout {
	[super layout];
	if (_toolbarContent) {
		[self setMaterialCornerRadius:MIN(NSWidth(self.bounds), NSHeight(self.bounds)) * 0.5];
	}
}

#if !__has_feature(objc_arc)
- (void)dealloc {
	[_toolbarContent release];
	[_material release];
	[super dealloc];
}
#endif

+ (void)showThrough:(NSView *)view {
	if (view == nil) { return; }
	view.wantsLayer = YES;
	view.layer.opaque = NO;
}

/* Passive backdrops never intercept events. The interactive variant lets
 * AppKit track the actual controls inside the material. */
- (NSView *)hitTest:(NSPoint)point {
	if (!_toolbarContent) { return nil; }
	return [super hitTest:point];
}

- (BOOL)isGlass {
	return _glass;
}

- (BOOL)setTintRed:(double)red green:(double)green blue:(double)blue alpha:(double)alpha {
	if (!_glass) { return NO; }
	id<BTRCGlassEffect> glass = (id<BTRCGlassEffect>)_material;
	glass.tintColor = alpha <= 0.0 ? nil : [NSColor colorWithSRGBRed:red green:green blue:blue alpha:alpha];
	return YES;
}

- (void)setMaterialCornerRadius:(double)radius {
	CGFloat value = radius > 0.0 ? (CGFloat)radius : 0.0;
	if (_glass) {
		((id<BTRCGlassEffect>)_material).cornerRadius = value;
		return;
	}
	_material.wantsLayer = YES;
	_material.layer.cornerRadius = value;
	_material.layer.masksToBounds = value > 0.0;
}
@end
