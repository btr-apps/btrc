/* The provider's web view; AppKitWeb.h is the contract.
 *
 * Native sources are compiled without ARC, so this file retains and releases
 * what it keeps. */
#import "AppKitWeb.h"
#import <WebKit/WebKit.h>
#import <objc/message.h>

#include <stdlib.h>
#include <string.h>

static void* wkCopy(void* text) { return [(NSString*)text copy]; }
static void wkRelease(void* text) { [(NSString*)text release]; }
static void wkSend(void* web, void* json);
#include "../Apple/WebKitPolicy.generated.h"

static void wkSend(void* web, void* json) {
	NSString* script = [NSString stringWithFormat:@(wkDelivery()), (NSString*)json];
	[(WKWebView*)web evaluateJavaScript:script completionHandler:nil];
}

/* The engine's view. A page that is the program's interface answers the
 * first click in a window that is not the key window, as a button does. */
@interface BtrcWebContent : WKWebView
@end

@implementation BtrcWebContent
- (BOOL)acceptsFirstMouse:(NSEvent *)event {
	(void)event;
	return YES;
}
@end

@interface BtrcWebView ()
- (void)serve:(id<WKURLSchemeTask>)task;
- (BtrcWebNavigation)decide:(WKNavigationAction *)action;
- (void)report:(BtrcWebEventKind)kind outcome:(BtrcWebNavigation)outcome text:(NSString *)text;
- (void)loadStarted;
- (void)loadFinished;
@end

/* What the engine holds on to: its configuration keeps the scheme handler and
 * the message handler for as long as the engine lives, which can be longer
 * than the view. The bridge forwards to the view while there is one and never
 * keeps it. */
@interface BtrcWebBridge : NSObject <WKURLSchemeHandler, WKScriptMessageHandler, WKNavigationDelegate> {
@public
	BtrcWebView *owner;
}
@end

@implementation BtrcWebBridge
- (void)webView:(WKWebView *)webView startURLSchemeTask:(id<WKURLSchemeTask>)task {
	(void)webView;
	if (owner) {
		[owner serve:task];
		return;
	}
	@try {
		[task didFailWithError:[NSError errorWithDomain:NSURLErrorDomain code:NSURLErrorCancelled userInfo:nil]];
	} @catch (NSException *abandoned) {
		(void)abandoned;
	}
}

/* Every task is answered before startURLSchemeTask returns: none is left to stop. */
- (void)webView:(WKWebView *)webView stopURLSchemeTask:(id<WKURLSchemeTask>)task {
	(void)webView;
	(void)task;
}

/* The page's window.btrc.post hands over the JSON of its value. */
- (void)userContentController:(WKUserContentController *)controller didReceiveScriptMessage:(WKScriptMessage *)message {
	(void)controller;
	if ([message.body isKindOfClass:[NSString class]]) {
		[owner report:BtrcWebEventMessage outcome:BtrcWebNavigationAllowed text:message.body];
	}
}

/* Every navigation is decided here, at once. */
- (void)webView:(WKWebView *)webView
	decidePolicyForNavigationAction:(WKNavigationAction *)action
	                decisionHandler:(void (^)(WKNavigationActionPolicy))decisionHandler {
	(void)webView;
	if (!owner) {
		decisionHandler(WKNavigationActionPolicyCancel);
		return;
	}
	BtrcWebView *view = [[owner retain] autorelease];
	NSString *address = action.request.URL.absoluteString;
	BtrcWebNavigation outcome = [view decide:action];
	decisionHandler(outcome == BtrcWebNavigationAllowed ? WKNavigationActionPolicyAllow : WKNavigationActionPolicyCancel);
	[view report:BtrcWebEventNavigation outcome:outcome text:address ? address : @""];
}

- (void)webView:(WKWebView *)webView didStartProvisionalNavigation:(WKNavigation *)navigation {
	(void)webView;
	(void)navigation;
	[owner loadStarted];
}

- (void)webView:(WKWebView *)webView didFinishNavigation:(WKNavigation *)navigation {
	(void)webView;
	(void)navigation;
	[owner loadFinished];
}

/* A load that failed is over too: what was posted goes to the page there is. */
- (void)webView:(WKWebView *)webView didFailProvisionalNavigation:(WKNavigation *)navigation withError:(NSError *)error {
	(void)webView;
	(void)navigation;
	(void)error;
	[owner loadFinished];
}

- (void)webView:(WKWebView *)webView didFailNavigation:(WKNavigation *)navigation withError:(NSError *)error {
	(void)webView;
	(void)navigation;
	(void)error;
	[owner loadFinished];
}
@end

@implementation BtrcWebView {
	WKWebView *_web;
	BtrcWebBridge *_bridge;
	/* The bundle: a directory, or files in memory by their path. */
	NSString *_directory;
	NSMutableDictionary<NSString *, NSData *> *_files;
	WebKitPage _page;
	WebKitQueue _events;
	WebKitMessage _taken;
}

- (instancetype)initWithFrame:(NSRect)frame {
	self = [super initWithFrame:frame];
	if (!self) { return nil; }
	_files = [[NSMutableDictionary alloc] init];
	_bridge = [[BtrcWebBridge alloc] init];
	_bridge->owner = self;
	/* Its own configuration, so that app: means this view's bundle and no
	 * other's, and a store that keeps nothing. */
	WKWebViewConfiguration *configuration = [[WKWebViewConfiguration alloc] init];
	configuration.websiteDataStore = WKWebsiteDataStore.nonPersistentDataStore;
	[configuration setURLSchemeHandler:_bridge forURLScheme:@"app"];
	WKUserScript *script = [[WKUserScript alloc] initWithSource:@(wkBridge())
	                                              injectionTime:WKUserScriptInjectionTimeAtDocumentStart
	                                           forMainFrameOnly:YES];
	[configuration.userContentController addUserScript:script];
	[script release];
	[configuration.userContentController addScriptMessageHandler:_bridge name:@"btrc"];
	_web = [[BtrcWebContent alloc] initWithFrame:self.bounds configuration:configuration];
	[configuration release];
	_web.navigationDelegate = _bridge;
	_web.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;
	[self addSubview:_web];
	return self;
}

- (void)dealloc {
	[self closeWeb];
	[_bridge release];
	[_directory release];
	[_files release];
	[super dealloc];
}

/* The engine fills the view, whatever size the view had before. */
- (void)resizeSubviewsWithOldSize:(NSSize)oldSize {
	(void)oldSize;
	_web.frame = self.bounds;
}

- (void)serveDirectory:(NSString *)directory {
	[_files removeAllObjects];
	[_directory release];
	_directory = [directory copy];
}

- (void)serveFiles {
	[_files removeAllObjects];
	[_directory release];
	_directory = nil;
}

- (void)serveFile:(NSString *)path bytes:(const void *)bytes length:(NSUInteger)length {
	_files[@(wkRelative(path.UTF8String))] = [NSData dataWithBytes:bytes length:length];
}

- (void)allowOrigin:(NSString *)origin {
	if (!_page.closed) { wkAllow(&_page.origins, origin.UTF8String); }
}

- (NSData*)fileAtPath:(NSString*)path {
	const char* bytes = path.UTF8String;
	if (bytes == NULL || strlen(bytes) != [path lengthOfBytesUsingEncoding:NSUTF8StringEncoding]) { return nil; }
	if (_directory == nil) { return _files[@(wkRelative(bytes))]; }
	char* relative = wkDirectoryPath(bytes);
	if (relative == NULL) { return nil; }
	NSString* file = [_directory stringByAppendingPathComponent:@(relative)];
	free(relative);
	return [NSData dataWithContentsOfFile:file];
}

- (void)serve:(id<WKURLSchemeTask>)task {
	NSURL *address = task.request.URL;
	NSString *path = address.path;
	NSData *file = (path && wkBundle(address.absoluteString.UTF8String)) ? [self fileAtPath:path] : nil;
	NSHTTPURLResponse *response = nil;
	if (file) {
		NSDictionary<NSString *, NSString *> *headers = @{
			@"Content-Type" : @(wkMime(path.UTF8String)),
			@"Content-Length" : [NSString stringWithFormat:@"%lu", (unsigned long)file.length],
			@"Content-Security-Policy" : @(wkPolicy(&_page.origins)),
		};
		response = [[[NSHTTPURLResponse alloc] initWithURL:address statusCode:200 HTTPVersion:@"HTTP/1.1" headerFields:headers] autorelease];
	}
	if (!response) {
		@try {
			[task didFailWithError:[NSError errorWithDomain:NSURLErrorDomain code:NSURLErrorFileDoesNotExist userInfo:nil]];
		} @catch (NSException *abandoned) {
			(void)abandoned;
		}
		return;
	}
	/* A task the engine has already given up raises when it is answered. */
	@try {
		[task didReceiveResponse:response];
		[task didReceiveData:file];
		[task didFinish];
	} @catch (NSException *abandoned) {
		(void)abandoned;
	}
}

- (BtrcWebNavigation)decide:(WKNavigationAction*)action {
	NSURL* address = action.request.URL;
	/* AppKit also reports script-generated clicks. A real click has a mouse button. */
	BOOL clicked = action.navigationType == WKNavigationTypeLinkActivated && action.buttonNumber != 0;
	int outcome = wkDecide(&_page.origins, address.absoluteString.UTF8String, action.targetFrame != nil, clicked);
	if (outcome == WK_BUNDLE_EXTERNAL) { [NSWorkspace.sharedWorkspace openURL:address]; }
	return (BtrcWebNavigation)outcome;
}

- (void)loadStarted { wkBegin(&_page, false); }
- (void)loadFinished { wkFinished(&_page, _web); }

- (void)loadEntryPath:(NSString *)entryPath {
	NSString *text = [@(wkOrigin()) stringByAppendingString:@(wkRelative(entryPath.UTF8String))];
	NSURL *address = [NSURL URLWithString:text];
	if (!address) {
		NSString *escaped = [text stringByAddingPercentEncodingWithAllowedCharacters:NSCharacterSet.URLQueryAllowedCharacterSet];
		address = escaped ? [NSURL URLWithString:escaped] : nil;
	}
	wkBegin(&_page, true);
	if (address) { [_web loadRequest:[NSURLRequest requestWithURL:address]]; }
}

- (void)postMessage:(NSString *)json { wkPost(&_page, _web, json); }

- (void)report:(BtrcWebEventKind)kind outcome:(BtrcWebNavigation)outcome text:(NSString *)text {
	if (!_web || !_target || !_action) { return; }
	if (!wkEnqueue(&_events, text, (int)kind, (int)outcome)) { return; }
	[[self retain] autorelease];
	((void (*)(id, SEL, id))objc_msgSend)(_target, _action, self);
}

- (BOOL)takeEvent { return wkTake(&_events, &_taken); }
- (BtrcWebEventKind)eventKind { return (BtrcWebEventKind)_taken.kind; }
- (BtrcWebNavigation)eventOutcome { return _taken.text ? (BtrcWebNavigation)_taken.outcome : BtrcWebNavigationRefused; }
- (NSString *)eventText { return _taken.text ? [[(NSString*)_taken.text retain] autorelease] : @""; }

- (void)closeWeb {
	if (_page.closed) { return; }
	wkClose(&_page);
	wkDisposeQueue(&_events);
	wkRelease(_taken.text);
	_taken = (WebKitMessage){0};
	_bridge->owner = nil;
	[_web stopLoading];
	_web.navigationDelegate = nil;
	[_web.configuration.userContentController removeScriptMessageHandlerForName:@"btrc"];
	[_web removeFromSuperview];
	[_web release];
	_web = nil;
}
@end
