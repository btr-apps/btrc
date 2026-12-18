/* btrc-native-justification: abi - NSURLSession calls its delegate on a private operation queue and hands each challenge and response a completion block, CFArray anchors need kCFTypeArrayCallBacks by address, and CFNetwork proxy dictionaries hold untyped values; no projection expresses these. */
#import <Foundation/Foundation.h>
#import <TargetConditionals.h>
#import <Security/Security.h>
#import <CFNetwork/CFNetwork.h>
#import <dispatch/dispatch.h>
#include <stdlib.h>
#include <string.h>
#include "AppleTransport.h"

struct BtrcAppleAnchorsStorage {
    CFMutableArrayRef array;
};

BtrcAppleAnchors btrcAppleAnchorsCreate(void) {
    BtrcAppleAnchors anchors = calloc(1, sizeof(*anchors));
    if (!anchors) return NULL;
    anchors->array = CFArrayCreateMutable(NULL, 0, &kCFTypeArrayCallBacks);
    if (!anchors->array) {
        free(anchors);
        return NULL;
    }
    return anchors;
}

int btrcAppleAnchorsAdd(BtrcAppleAnchors anchors, const unsigned char *der, int length) {
    if (!anchors || length <= 0) return 0;
    CFDataRef data = CFDataCreate(NULL, der, (CFIndex)length);
    if (!data) return 0;
    SecCertificateRef certificate = SecCertificateCreateWithData(NULL, data);
    CFRelease(data);
    if (!certificate) return 0;
    CFArrayAppendValue(anchors->array, certificate);
    CFRelease(certificate);
    return 1;
}

int btrcAppleAnchorsCount(BtrcAppleAnchors anchors) { return anchors ? (int)CFArrayGetCount(anchors->array) : 0; }

void btrcAppleAnchorsAppend(BtrcAppleAnchors target, BtrcAppleAnchors source, int limit) {
    CFIndex count = CFArrayGetCount(source->array);
    if (limit < 0) limit = 0;
    if (count > (CFIndex)limit) count = (CFIndex)limit;
    CFArrayAppendArray(target->array, source->array, CFRangeMake(0, count));
}

CFArrayRef btrcAppleAnchorsArray(BtrcAppleAnchors anchors) { return anchors->array; }

void btrcAppleAnchorsRelease(BtrcAppleAnchors anchors) {
    if (!anchors) return;
    CFRelease(anchors->array);
    free(anchors);
}

struct BtrcURLSessionResultStorage {
    void *body;
};

BtrcURLSessionResult btrcURLSessionCreate(void) { return calloc(1, sizeof(struct BtrcURLSessionResultStorage)); }

const void *btrcURLSessionBody(BtrcURLSessionResult result) {
    return result && result->body ? ((__bridge NSData *)result->body).bytes : NULL;
}

int btrcURLSessionBodyLength(BtrcURLSessionResult result) {
    return result && result->body ? (int)((__bridge NSData *)result->body).length : 0;
}

void btrcURLSessionRelease(BtrcURLSessionResult result) {
    if (!result) return;
    if (result->body) {
#if __has_feature(objc_arc)
        NSData *body = (__bridge_transfer NSData *)result->body;
        (void)body;
#else
        [(NSData *)result->body release];
#endif
    }
    free(result);
}

/* Each request owns a serial delegate queue. Only that queue writes the result
 * until completion signals the waiting caller. NSURLSession retains its
 * delegate until invalidation finishes, including when the caller times out. */
@interface BTRCURLSessionResponse : NSObject <NSURLSessionDataDelegate> {
@public
    dispatch_semaphore_t finished;
    CFArrayRef trustAnchors;
    NSMutableData *body;
    int status;
    int error;
    int limit;
}
@end

@implementation BTRCURLSessionResponse
- (instancetype)init {
    self = [super init];
    if (self) {
        finished = dispatch_semaphore_create(0);
        body = [[NSMutableData alloc] init];
    }
    return self;
}
- (void)dealloc {
    if (trustAnchors) CFRelease(trustAnchors);
#if !__has_feature(objc_arc)
    [body release];
    dispatch_release(finished);
    [super dealloc];
#endif
}
- (void)URLSession:(NSURLSession *)session didReceiveChallenge:(NSURLAuthenticationChallenge *)challenge
 completionHandler:(void (^)(NSURLSessionAuthChallengeDisposition, NSURLCredential *))completion {
    (void)session;
    if (!trustAnchors || ![challenge.protectionSpace.authenticationMethod isEqualToString:NSURLAuthenticationMethodServerTrust]) {
        completion(NSURLSessionAuthChallengePerformDefaultHandling, nil);
        return;
    }
    /* URLSession's trust object already carries its TLS policy for the
     * requested hostname. Override only its anchors and keep that policy. */
    SecTrustRef trust = challenge.protectionSpace.serverTrust;
    if (trust && SecTrustSetAnchorCertificates(trust, trustAnchors) == errSecSuccess &&
        SecTrustSetAnchorCertificatesOnly(trust, true) == errSecSuccess &&
        SecTrustEvaluateWithError(trust, NULL)) {
        completion(NSURLSessionAuthChallengeUseCredential, [NSURLCredential credentialForTrust:trust]);
    } else {
        completion(NSURLSessionAuthChallengeCancelAuthenticationChallenge, nil);
    }
}
- (void)URLSession:(NSURLSession *)session dataTask:(NSURLSessionDataTask *)task
didReceiveResponse:(NSURLResponse *)response completionHandler:(void (^)(NSURLSessionResponseDisposition))completion {
    (void)session;
    (void)task;
    if (![response isKindOfClass:[NSHTTPURLResponse class]]) {
        error = -4;
        completion(NSURLSessionResponseCancel);
        return;
    }
    status = (int)((NSHTTPURLResponse *)response).statusCode;
    completion(NSURLSessionResponseAllow);
}
- (void)URLSession:(NSURLSession *)session dataTask:(NSURLSessionDataTask *)task didReceiveData:(NSData *)data {
    (void)session;
    if (error != 0) return;
    if (data.length > (NSUInteger)limit - body.length) {
        error = -2;
        [task cancel];
        return;
    }
    [body appendData:data];
}
- (void)URLSession:(NSURLSession *)session task:(NSURLSessionTask *)task
willPerformHTTPRedirection:(NSHTTPURLResponse *)response newRequest:(NSURLRequest *)redirect
 completionHandler:(void (^)(NSURLRequest *))completion {
    (void)session;
    (void)task;
    (void)response;
    (void)redirect;
    completion(nil);
}
- (void)URLSession:(NSURLSession *)session task:(NSURLSessionTask *)task didCompleteWithError:(NSError *)problem {
    (void)session;
    (void)task;
    if (!error && problem) {
        error = [problem.domain isEqualToString:NSURLErrorDomain] && problem.code == NSURLErrorTimedOut ? -1 : -4;
    }
    dispatch_semaphore_signal(finished);
}
@end

int btrcURLSessionRun(BtrcURLSessionResult answer, const char *method, const char *url, const char *headers,
                      const unsigned char *body, int length, int timeoutSeconds, int limit,
                      const char *proxyHost, int proxyPort, BtrcAppleAnchors _Nullable anchors) {
    if (!answer || answer->body) return -4;
    @autoreleasepool {
        dispatch_time_t deadline = dispatch_time(DISPATCH_TIME_NOW, (int64_t)timeoutSeconds * NSEC_PER_SEC);
        NSURL *address = [NSURL URLWithString:[NSString stringWithUTF8String:url]];
        if (!address) return -4;
        NSMutableURLRequest *request = [NSMutableURLRequest requestWithURL:address];
        request.HTTPMethod = [NSString stringWithUTF8String:method];
        request.timeoutInterval = timeoutSeconds;
        request.HTTPShouldHandleCookies = NO;
        if (length) request.HTTPBody = [NSData dataWithBytes:body length:(NSUInteger)length];
        NSString *fields = [NSString stringWithUTF8String:headers];
        if (!fields) return -4;
        for (NSString *field in [fields componentsSeparatedByString:@"\r\n"]) {
            NSRange colon = [field rangeOfString:@":"];
            if (colon.location == NSNotFound) continue;
            NSString *key = [field substringToIndex:colon.location];
            NSString *value = [[field substringFromIndex:NSMaxRange(colon)]
                stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceCharacterSet]];
            [request addValue:value forHTTPHeaderField:key];
        }
        NSURLSessionConfiguration *config = [NSURLSessionConfiguration ephemeralSessionConfiguration];
        /* The caller has already evaluated HTTPS_PROXY and NO_PROXY, including
         * an explicit bypass. A nil dictionary would consult system settings. */
        if (proxyPort) {
#if TARGET_OS_OSX
            config.connectionProxyDictionary = @{
                (__bridge NSString *)kCFNetworkProxiesHTTPSEnable: @YES,
                (__bridge NSString *)kCFNetworkProxiesHTTPSProxy: [NSString stringWithUTF8String:proxyHost],
                (__bridge NSString *)kCFNetworkProxiesHTTPSPort: @(proxyPort),
                (__bridge NSString *)kCFNetworkProxiesExcludeSimpleHostnames: @NO,
                (__bridge NSString *)kCFNetworkProxiesExceptionsList: @[]
            };
#else
            config.connectionProxyDictionary = @{
                @"HTTPSEnable": @YES,
                @"HTTPSProxy": [NSString stringWithUTF8String:proxyHost],
                @"HTTPSPort": @(proxyPort),
                (__bridge NSString *)kCFNetworkProxiesHTTPEnable: @YES,
                (__bridge NSString *)kCFNetworkProxiesHTTPProxy: [NSString stringWithUTF8String:proxyHost],
                (__bridge NSString *)kCFNetworkProxiesHTTPPort: @(proxyPort)
            };
#endif
        } else {
            config.connectionProxyDictionary = @{};
        }
        config.timeoutIntervalForResource = timeoutSeconds;
        config.URLCache = nil;
        config.URLCredentialStorage = nil;
        config.HTTPCookieStorage = nil;
        BTRCURLSessionResponse *result = [[BTRCURLSessionResponse alloc] init];
        result->limit = limit;
        if (anchors) result->trustAnchors = (CFArrayRef)CFRetain(btrcAppleAnchorsArray(anchors));
        NSURLSession *session = [NSURLSession sessionWithConfiguration:config delegate:result delegateQueue:nil];
        NSURLSessionDataTask *task = [session dataTaskWithRequest:request];
        [task resume];
        int status;
        if (dispatch_semaphore_wait(result->finished, deadline)) {
            status = -1;
            [session invalidateAndCancel];
        } else {
            status = result->error ? result->error : result->status;
            if (!result->error && result->status > 0) {
#if __has_feature(objc_arc)
                answer->body = (__bridge_retained void *)result->body;
#else
                answer->body = [result->body retain];
#endif
            }
            [session finishTasksAndInvalidate];
        }
#if !__has_feature(objc_arc)
        [result release];
#endif
        return status;
    }
}

struct BtrcAppleProxyStorage {
    const char *scheme;
    char *host;
    int port;
};

const char *btrcAppleProxyScheme(BtrcAppleProxy proxy) { return proxy->scheme; }
const char *btrcAppleProxyHost(BtrcAppleProxy proxy) { return proxy->host; }
int btrcAppleProxyPort(BtrcAppleProxy proxy) { return proxy->port; }

void btrcAppleProxyRelease(BtrcAppleProxy proxy) {
    if (!proxy) return;
    free(proxy->host);
    free(proxy);
}

BtrcAppleProxy btrcAppleSystemProxy(const char *url) {
    if (url == NULL || url[0] == '\0') { return NULL; }
    @autoreleasepool {
        NSString *urlString = [NSString stringWithUTF8String:url];
        NSURL *target = urlString ? [NSURL URLWithString:urlString] : nil;
        if (!target) { return NULL; }
        CFDictionaryRef settings = CFNetworkCopySystemProxySettings();
        if (settings == NULL) { return NULL; }
        CFArrayRef proxies = CFNetworkCopyProxiesForURL((__bridge CFURLRef)target, settings);
        CFRelease(settings);
        if (proxies == NULL) { return NULL; }
        BtrcAppleProxy found = NULL;
        CFIndex count = CFArrayGetCount(proxies);
        for (CFIndex i = 0; i < count; i++) {
            CFDictionaryRef entry = (CFDictionaryRef)CFArrayGetValueAtIndex(proxies, i);
            if (entry == NULL) { continue; }
            CFStringRef type = (CFStringRef)CFDictionaryGetValue(entry, kCFProxyTypeKey);
            if (type == NULL || CFEqual(type, kCFProxyTypeNone)) { break; }
            const char *scheme = NULL;
            if (CFEqual(type, kCFProxyTypeHTTP)) { scheme = "http"; }
            else if (CFEqual(type, kCFProxyTypeHTTPS)) { scheme = "https"; }
            else if (CFEqual(type, kCFProxyTypeSOCKS)) { scheme = "socks5"; }
            else { continue; }
            CFStringRef hostRef = (CFStringRef)CFDictionaryGetValue(entry, kCFProxyHostNameKey);
            CFNumberRef portRef = (CFNumberRef)CFDictionaryGetValue(entry, kCFProxyPortNumberKey);
            if (hostRef == NULL || portRef == NULL) { continue; }
            const char *host = ((__bridge NSString *)hostRef).UTF8String;
            int port = 0;
            if (host == NULL || !CFNumberGetValue(portRef, kCFNumberIntType, &port) || port <= 0 || port > 65535) { continue; }
            found = calloc(1, sizeof(*found));
            if (found) {
                found->scheme = scheme;
                found->host = strdup(host);
                found->port = port;
                if (!found->host) {
                    free(found);
                    found = NULL;
                }
            }
            break;
        }
        CFRelease(proxies);
        return found;
    }
}
