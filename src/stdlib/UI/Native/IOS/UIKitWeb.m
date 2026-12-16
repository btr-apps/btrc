/* The UIKit shim's web view; ../Shim/ShimWeb.h is the contract. The view is
 * the system's WKWebView, placed among the window's other controls.
 *
 * The program's bundle is the origin app://bundle, which a scheme handler
 * serves; the page and the program exchange JSON through a script message
 * handler. Nothing is kept between runs. */
#import "UIKitShimPrivate.h"
#include "../Shim/ShimWeb.h"

#import <WebKit/WebKit.h>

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

@class BtrcUIKitWebView;

/* What the engine holds on to: its configuration keeps the scheme handler
 * and the message handler for as long as the engine lives, which can be
 * longer than the view. The bridge forwards to the view while there is one
 * and never keeps it. */
@interface BtrcUIKitWebBridge : NSObject <WKURLSchemeHandler, WKScriptMessageHandler, WKNavigationDelegate> {
@public
	BtrcUIKitWebView* owner;
}
@end

@interface BtrcUIKitWebView : UIView {
@public
	BtrcUIKitControl* control;
	WKWebView* web;
	BtrcUIKitWebBridge* bridge;
	/* The bundle: a directory, or files in memory by their path. */
	NSString* directory;
	NSMutableDictionary<NSString*, NSData*>* files;
	WebKitPage page;
}
- (void)serve:(id<WKURLSchemeTask>)task;
- (int)decide:(WKNavigationAction*)action;
- (void)loadFinished;
- (void)closeWeb;
@end

@implementation BtrcUIKitWebBridge
- (void)webView:(WKWebView*)webView startURLSchemeTask:(id<WKURLSchemeTask>)task {
	(void)webView;
	if (owner != nil) {
		[owner serve:task];
		return;
	}
	@try {
		[task didFailWithError:[NSError errorWithDomain:NSURLErrorDomain code:NSURLErrorCancelled userInfo:nil]];
	} @catch (NSException* abandoned) {
		(void)abandoned;
	}
}

/* Every task is answered before startURLSchemeTask returns: none is left to stop. */
- (void)webView:(WKWebView*)webView stopURLSchemeTask:(id<WKURLSchemeTask>)task {
	(void)webView;
	(void)task;
}

/* The page's window.btrc.post hands over the JSON of its value. */
- (void)userContentController:(WKUserContentController*)controller didReceiveScriptMessage:(WKScriptMessage*)message {
	(void)controller;
	if (owner != nil && owner->control != nil && [message.body isKindOfClass:NSString.class]) { btrcUIKitPushControl(owner->control, BTRC_SHIM_EVENT_CONTROL_WEB_MESSAGE, 0, 0.0, message.body); }
}

/* Every navigation is decided here, at once. */
- (void)webView:(WKWebView*)webView decidePolicyForNavigationAction:(WKNavigationAction*)action decisionHandler:(void (^)(WKNavigationActionPolicy))decisionHandler {
	(void)webView;
	if (owner == nil) {
		decisionHandler(WKNavigationActionPolicyCancel);
		return;
	}
	BtrcUIKitWebView* view = [[owner retain] autorelease];
	NSString* address = action.request.URL.absoluteString;
	int outcome = [view decide:action];
	decisionHandler(outcome == BTRC_SHIM_WEB_NAVIGATION_ALLOWED ? WKNavigationActionPolicyAllow : WKNavigationActionPolicyCancel);
	/* Only what a page shows is a navigation: a frame within it is not. */
	if (view->control != nil && (action.targetFrame == nil || action.targetFrame.isMainFrame)) { btrcUIKitPushControl(view->control, BTRC_SHIM_EVENT_CONTROL_WEB_NAVIGATION, outcome, 0.0, address != nil ? address : @""); }
}

- (void)webView:(WKWebView*)webView didStartProvisionalNavigation:(WKNavigation*)navigation {
	(void)webView;
	(void)navigation;
	if (owner != nil) { wkBegin(&owner->page, false); }
}

- (void)webView:(WKWebView*)webView didFinishNavigation:(WKNavigation*)navigation {
	(void)webView;
	(void)navigation;
	[owner loadFinished];
}

/* A load that failed is over too: what was posted goes to the page there is. */
- (void)webView:(WKWebView*)webView didFailProvisionalNavigation:(WKNavigation*)navigation withError:(NSError*)error {
	(void)webView;
	(void)navigation;
	(void)error;
	[owner loadFinished];
}

- (void)webView:(WKWebView*)webView didFailNavigation:(WKNavigation*)navigation withError:(NSError*)error {
	(void)webView;
	(void)navigation;
	(void)error;
	[owner loadFinished];
}
@end

@implementation BtrcUIKitWebView
- (instancetype)initWithFrame:(CGRect)frame {
	self = [super initWithFrame:frame];
	if (self == nil) { return nil; }
	files = [[NSMutableDictionary alloc] init];
	bridge = [[BtrcUIKitWebBridge alloc] init];
	bridge->owner = self;
	/* Its own configuration, so that app: means this view's bundle and no
	 * other's, and a store that keeps nothing. */
	WKWebViewConfiguration* configuration = [[WKWebViewConfiguration alloc] init];
	configuration.websiteDataStore = WKWebsiteDataStore.nonPersistentDataStore;
	[configuration setURLSchemeHandler:bridge forURLScheme:@"app"];
	WKUserScript* script = [[WKUserScript alloc] initWithSource:@(wkBridge()) injectionTime:WKUserScriptInjectionTimeAtDocumentStart forMainFrameOnly:YES];
	[configuration.userContentController addUserScript:script];
	[script release];
	[configuration.userContentController addScriptMessageHandler:bridge name:@"btrc"];
	web = [[WKWebView alloc] initWithFrame:self.bounds configuration:configuration];
	[configuration release];
	web.navigationDelegate = bridge;
	web.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
	/* The page is the program's interface, placed by the program: it does
	 * not slide under the bars by itself. */
	web.scrollView.contentInsetAdjustmentBehavior = UIScrollViewContentInsetAdjustmentNever;
	[self addSubview:web];
	return self;
}

- (void)dealloc {
	[self closeWeb];
	[bridge release];
	[directory release];
	[files release];
	[super dealloc];
}

- (NSData*)fileAtPath:(NSString*)path {
	const char* bytes = path.UTF8String;
	if (bytes == NULL || strlen(bytes) != [path lengthOfBytesUsingEncoding:NSUTF8StringEncoding]) { return nil; }
	if (directory == nil) { return files[@(wkRelative(bytes))]; }
	char* relative = wkDirectoryPath(bytes);
	if (relative == NULL) { return nil; }
	NSString* file = [directory stringByAppendingPathComponent:@(relative)];
	free(relative);
	return [NSData dataWithContentsOfFile:file];
}

- (void)serve:(id<WKURLSchemeTask>)task {
	NSURL* address = task.request.URL;
	NSString* path = address.path;
	NSData* file = (path != nil && wkBundle(address.absoluteString.UTF8String)) ? [self fileAtPath:path] : nil;
	NSHTTPURLResponse* response = nil;
	if (file != nil) {
		NSDictionary<NSString*, NSString*>* headers = @{
			@"Content-Type" : @(wkMime(path.UTF8String)),
			@"Content-Length" : [NSString stringWithFormat:@"%lu", (unsigned long)file.length],
			@"Content-Security-Policy" : @(wkPolicy(&page.origins)),
			@"Cache-Control" : @"no-store",
		};
		response = [[[NSHTTPURLResponse alloc] initWithURL:address statusCode:200 HTTPVersion:@"HTTP/1.1" headerFields:headers] autorelease];
	}
	/* A task the engine has already given up raises when it is answered. */
	@try {
		if (response == nil) {
			[task didFailWithError:[NSError errorWithDomain:NSURLErrorDomain code:NSURLErrorFileDoesNotExist userInfo:nil]];
		} else {
			[task didReceiveResponse:response];
			[task didReceiveData:file];
			[task didFinish];
		}
	} @catch (NSException* abandoned) {
		(void)abandoned;
	}
}

- (int)decide:(WKNavigationAction*)action {
	NSURL* address = action.request.URL;
	int outcome = wkDecide(&page.origins, address.absoluteString.UTF8String, action.targetFrame != nil,
		action.navigationType == WKNavigationTypeLinkActivated);
	if (outcome == WK_BUNDLE_EXTERNAL) {
		[UIApplication.sharedApplication openURL:address options:@{} completionHandler:nil];
	}
	return outcome;
}

- (void)loadFinished { wkFinished(&page, web); }

- (void)loadEntryPath:(NSString*)entryPath {
	NSString* text = [@(wkOrigin()) stringByAppendingString:@(wkRelative(entryPath.UTF8String))];
	NSURL* address = [NSURL URLWithString:text];
	if (address == nil) {
		NSString* escaped = [text stringByAddingPercentEncodingWithAllowedCharacters:NSCharacterSet.URLQueryAllowedCharacterSet];
		address = escaped != nil ? [NSURL URLWithString:escaped] : nil;
	}
	wkBegin(&page, true);
	if (address != nil) { [web loadRequest:[NSURLRequest requestWithURL:address]]; }
}

- (void)postMessage:(NSString*)json { wkPost(&page, web, json); }

- (void)closeWeb {
	if (page.closed) { return; }
	wkClose(&page);
	bridge->owner = nil;
	control = nil;
	[web stopLoading];
	web.navigationDelegate = nil;
	[web.configuration.userContentController removeScriptMessageHandlerForName:@"btrc"];
	[web removeFromSuperview];
	[web release];
	web = nil;
}
@end

static BtrcUIKitWebView* btrcUIKitWeb(BtrcShimControl* handle) { return (BtrcUIKitWebView*)btrcUIKitControl(handle)->view; }

BtrcShimControl* btrcShimWebCreate(unsigned int id) {
	__block BtrcShimControl* made = NULL;
	btrcUIKitOnMain(^{
		BtrcUIKitWebView* view = [[BtrcUIKitWebView alloc] initWithFrame:CGRectZero];
		if (view == nil) { return; }
		made = btrcUIKitControlAdopt(BTRC_UIKIT_WEB, id, view);
		view->control = btrcUIKitControl(made);
		[view release];
	});
	if (made == NULL) { btrcUIKitFail("the system has no web view"); }
	return made;
}

void btrcShimWebServeDirectory(BtrcShimControl* handle, const char* directory) {
	NSString* path = btrcUIKitString(directory);
	btrcUIKitOnMain(^{
		BtrcUIKitWebView* view = btrcUIKitWeb(handle);
		[view->files removeAllObjects];
		[view->directory release];
		view->directory = [path copy];
	});
	[path release];
}

void btrcShimWebServeFiles(BtrcShimControl* handle) {
	btrcUIKitOnMain(^{
		BtrcUIKitWebView* view = btrcUIKitWeb(handle);
		[view->files removeAllObjects];
		[view->directory release];
		view->directory = nil;
	});
}

void btrcShimWebServeFile(BtrcShimControl* handle, const char* path, const unsigned char* bytes, unsigned long long length) {
	NSString* name = btrcUIKitString(path);
	btrcUIKitOnMain(^{ btrcUIKitWeb(handle)->files[@(wkRelative(name.UTF8String))] = [NSData dataWithBytes:bytes length:(NSUInteger)length]; });
	[name release];
}

void btrcShimWebAllowOrigin(BtrcShimControl* handle, const char* origin) {
	btrcUIKitOnMain(^{
		BtrcUIKitWebView* view = btrcUIKitWeb(handle);
		if (!view->page.closed) { wkAllow(&view->page.origins, origin); }
	});
}

void btrcShimWebLoad(BtrcShimControl* handle, const char* entryPath) {
	NSString* path = btrcUIKitString(entryPath);
	btrcUIKitOnMain(^{ [btrcUIKitWeb(handle) loadEntryPath:path]; });
	[path release];
}

void btrcShimWebPost(BtrcShimControl* handle, const char* json) {
	NSString* value = btrcUIKitString(json);
	btrcUIKitOnMain(^{ [btrcUIKitWeb(handle) postMessage:value]; });
	[value release];
}
