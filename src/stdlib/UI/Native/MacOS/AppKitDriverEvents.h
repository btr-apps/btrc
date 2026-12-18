/* btrc-native-justification: abi — AppKit runs local event monitors only for
 * events it dequeues itself and has no public constructor for magnify,
 * gesture or phased scroll events, so the in-process app driver interposes
 * the monitor registry and hands monitors stand-in event objects. Policy
 * lives in MacOS/AppKitDriver.btrc. */
#pragma once
#import <AppKit/AppKit.h>
#import <QuartzCore/QuartzCore.h>
#import <Carbon/Carbon.h>
#import <IOKit/hidsystem/IOLLEvent.h>

NS_ASSUME_NONNULL_BEGIN

/* Main thread only. Monitors added before installMonitorHook (the telemetry
 * input counter) never see driver events. */
@interface BtrcDriverEvents : NSObject
+ (void)installMonitorHook;
/* Runs the interposed local monitors for `event` in registration order and
 * reports whether one consumed it. A monitor added during dispatch starts
 * with the next event; one removed during dispatch is skipped at once. */
+ (BOOL)dispatchEvent:(NSEvent *)event mask:(NSEventMask)mask;
/* A stand-in pointer or key event, for when AppKit will not make a real
 * one for the window. */
+ (BOOL)dispatchStandInOfType:(NSEventType)type window:(NSWindow *)window location:(NSPoint)location
	modifierFlags:(NSEventModifierFlags)flags timestamp:(NSTimeInterval)timestamp
	buttonNumber:(NSInteger)button clickCount:(NSInteger)clicks keyCode:(unsigned short)keyCode;
+ (BOOL)dispatchScrollInWindow:(NSWindow *)window location:(NSPoint)location
	modifierFlags:(NSEventModifierFlags)flags timestamp:(NSTimeInterval)timestamp
	deltaX:(double)deltaX deltaY:(double)deltaY precise:(BOOL)precise
	phase:(NSEventPhase)phase momentumPhase:(NSEventPhase)momentumPhase;
+ (BOOL)dispatchMagnifyInWindow:(NSWindow *)window location:(NSPoint)location
	modifierFlags:(NSEventModifierFlags)flags timestamp:(NSTimeInterval)timestamp
	magnification:(double)magnification phase:(NSEventPhase)phase;
/* Two indirect trackpad touches; positions are normalized with the origin
 * at the bottom left, as NSTouch reports them. */
+ (BOOL)dispatchTouchesInWindow:(NSWindow *)window location:(NSPoint)location
	modifierFlags:(NSEventModifierFlags)flags timestamp:(NSTimeInterval)timestamp phase:(NSTouchPhase)phase
	firstIdentity:(long long)firstIdentity firstX:(double)firstX firstY:(double)firstY
	secondIdentity:(long long)secondIdentity secondX:(double)secondX secondY:(double)secondY
	deviceWidth:(double)deviceWidth deviceHeight:(double)deviceHeight;
/* The shared driver key table (DriverKeys.h): the macOS virtual key code,
 * or -1 for an unknown name or a key a Mac keyboard lacks; its USB HID
 * usage; and its canonical name. */
+ (long)keyCodeNamed:(NSString *)name;
+ (long)keyUsageNamed:(NSString *)name;
+ (nullable NSString *)keyCanonicalName:(NSString *)name;
@end

NS_ASSUME_NONNULL_END
