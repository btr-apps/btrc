#import <Foundation/Foundation.h>
#import <TargetConditionals.h>
#import <Security/Security.h>
#import <CFNetwork/CFNetwork.h>
#import <dispatch/dispatch.h>

/* Call the out-of-line dispatch_once so clang 21 arm64 UBSan does not abort on
 * the SDK macro's __builtin_assume(*predicate == ~0l). */
#undef dispatch_once
#include <dirent.h>
#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#include "URLSessionTransport.h"

/* A directory descriptor anchors metadata queries. Nonblocking opens keep
 * a FIFO or device from stalling directory traversal. */
static void *certOpen(const char *path) {
    int fd = open(path, O_RDONLY | O_DIRECTORY | O_NONBLOCK | O_CLOEXEC);
    if (fd < 0) return NULL;
    DIR *directory = fdopendir(fd);
    if (!directory) close(fd);
    return directory;
}

static const char *certNext(void *directory) {
    struct dirent *entry = readdir((DIR *)directory);
    return entry ? entry->d_name : NULL;
}

static int64_t certInfo(void *directory, const char *name, uint64_t *device, uint64_t *inode) {
    struct stat st;
    if (fstatat(dirfd((DIR *)directory), name, &st, 0) != 0 || !S_ISREG(st.st_mode)) return -1;
    *device = (uint64_t)st.st_dev;
    *inode = (uint64_t)st.st_ino;
    return st.st_size;
}

static void certClose(void *directory) { closedir((DIR *)directory); }

static void *anchorCreate(void) {
    return CFArrayCreateMutable(NULL, 0, &kCFTypeArrayCallBacks);
}

static int anchorCount(void *array) { return (int)CFArrayGetCount((CFArrayRef)array); }

static void anchorAppend(void *target, void *source, int count) {
    CFArrayAppendArray((CFMutableArrayRef)target, (CFArrayRef)source, CFRangeMake(0, count));
}

static void anchorRelease(void *array) { CFRelease(array); }

#include "URLSessionPolicy.generated.h"

/* Each request owns a serial delegate queue. Only that queue writes the result
 * until completion signals the waiting caller. NSURLSession retains its
 * delegate until invalidation finishes, including when the caller times out. */
@interface BTRCURLSessionResponse : NSObject <NSURLSessionDataDelegate> {
@public
    dispatch_semaphore_t finished;
    CFArrayRef trustAnchors;
    URLResponseBody responseBody;
}
@end

@implementation BTRCURLSessionResponse
- (instancetype)init {
    self = [super init];
    if (self) finished = dispatch_semaphore_create(0);
    return self;
}
- (void)dealloc {
    free(responseBody.bytes);
    if (trustAnchors) CFRelease(trustAnchors);
#if !__has_feature(objc_arc)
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
        responseBody.error = -4;
        completion(NSURLSessionResponseCancel);
        return;
    }
    responseBody.status = (int)((NSHTTPURLResponse *)response).statusCode;
    completion(NSURLSessionResponseAllow);
}
- (void)URLSession:(NSURLSession *)session dataTask:(NSURLSessionDataTask *)task didReceiveData:(NSData *)data {
    (void)session;
    if (!responseAppend(&responseBody, data.bytes, data.length)) [task cancel];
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
    if (!responseBody.error && problem) {
        responseBody.error = [problem.domain isEqualToString:NSURLErrorDomain] && problem.code == NSURLErrorTimedOut ? -1 : -4;
    }
    dispatch_semaphore_signal(finished);
}
@end

@interface BTRCTrustLoadBox : NSObject {
@public
    CFArrayRef anchors;
}
@end

@implementation BTRCTrustLoadBox
- (void)dealloc {
    if (anchors) CFRelease(anchors);
#if !__has_feature(objc_arc)
    [super dealloc];
#endif
}
@end

/* A CA file or directory can live on a stalled network mount. Bound
 * outstanding reads and share the request deadline with this preflight. A
 * copied block retains its box and paths even if the caller times out. */
int btrcAppleLoadTrustStore(const char *bundlePath, const char *certDirPath,
                            long long remainingMs, void **anchorsOut) {
    *anchorsOut = NULL;
    int hasBundle = bundlePath && *bundlePath;
    int hasDir = certDirPath && *certDirPath;
    if (!hasBundle && !hasDir) return 0;
    if (remainingMs <= 0) return -1;
    @autoreleasepool {
        NSString *bundle = hasBundle ? [NSString stringWithUTF8String:bundlePath] : @"";
        NSString *certDir = hasDir ? [NSString stringWithUTF8String:certDirPath] : @"";
        if (!bundle || !certDir) return -5;

        dispatch_time_t deadline = dispatch_time(DISPATCH_TIME_NOW, remainingMs * NSEC_PER_MSEC);
        static dispatch_semaphore_t slots;
        static dispatch_once_t once;
        dispatch_once(&once, ^{ slots = dispatch_semaphore_create(4); });
        if (dispatch_semaphore_wait(slots, deadline)) return -1;

        BTRCTrustLoadBox *box = [[BTRCTrustLoadBox alloc] init];
        dispatch_group_t group = dispatch_group_create();
        dispatch_group_async(group, dispatch_get_global_queue(DISPATCH_QUEUE_PRIORITY_DEFAULT, 0), ^{
            box->anchors = readTrustStoreSync(hasBundle ? bundle.UTF8String : "", hasDir ? certDir.UTF8String : "");
            dispatch_semaphore_signal(slots);
        });
        long timedOut = dispatch_group_wait(group, deadline);
#if !__has_feature(objc_arc)
        dispatch_release(group);
#endif
        int status;
        if (timedOut) {
            status = -1;
        } else if (box->anchors) {
            *anchorsOut = (void *)box->anchors;
            box->anchors = NULL;
            status = 0;
        } else {
            status = -5;
        }
#if !__has_feature(objc_arc)
        [box release];
#endif
        return status;
    }
}

int btrcURLSessionRequestWithTrust(const char *method, const char *url, const char *headers, const char *body, int length,
                                   int timeoutSeconds, int limit, const char *proxyHost, int proxyPort,
                                   const char *bundle, const char *certDir, char **received, int *receivedLength) {
    *received = NULL;
    *receivedLength = 0;
    @autoreleasepool {
        int64_t totalMs = (int64_t)timeoutSeconds * 1000LL;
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
        result->responseBody.limit = limit;
        if ((bundle && *bundle) || (certDir && *certDir)) {
            void *anchors = NULL;
            int status = btrcAppleLoadTrustStore(bundle, certDir, totalMs, &anchors);
            if (status) {
#if !__has_feature(objc_arc)
                [result release];
#endif
                return status;
            }
            result->trustAnchors = (CFArrayRef)anchors;
        }
        NSURLSession *session = [NSURLSession sessionWithConfiguration:config delegate:result delegateQueue:nil];
        NSURLSessionDataTask *task = [session dataTaskWithRequest:request];
        [task resume];
        int status;
        if (dispatch_semaphore_wait(result->finished, deadline)) {
            status = -1;
            [session invalidateAndCancel];
        } else {
            status = responseTake(&result->responseBody, received, receivedLength);
            [session finishTasksAndInvalidate];
        }
#if !__has_feature(objc_arc)
        [result release];
#endif
        return status;
    }
}

int btrcURLSessionRequest(const char *method, const char *url, const char *headers, const char *body, int length,
                          int timeoutSeconds, int limit, const char *proxyHost, int proxyPort, const char *bundle, char **received, int *receivedLength) {
    return btrcURLSessionRequestWithTrust(method, url, headers, body, length, timeoutSeconds, limit,
                                          proxyHost, proxyPort, bundle, "", received, receivedLength);
}

int btrcAppleSystemProxy(const char *url, char **proxyOut, int *proxyLength) {
    if (proxyOut != NULL) { *proxyOut = NULL; }
    if (proxyLength != NULL) { *proxyLength = 0; }
    if (url == NULL || url[0] == '\0' || proxyOut == NULL || proxyLength == NULL) { return 0; }
    @autoreleasepool {
        NSString *urlString = [NSString stringWithUTF8String:url];
        NSURL *target = urlString ? [NSURL URLWithString:urlString] : nil;
        if (!target) { return 0; }
        CFDictionaryRef settings = CFNetworkCopySystemProxySettings();
        if (settings == NULL) { return 0; }
        CFArrayRef proxies = CFNetworkCopyProxiesForURL((__bridge CFURLRef)target, settings);
        CFRelease(settings);
        if (proxies == NULL) { return 0; }
        int found = 0;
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
            NSString *hostStr = (__bridge NSString *)hostRef;
            int portVal = 0;
            if (!CFNumberGetValue(portRef, kCFNumberIntType, &portVal)) { continue; }
            int status = proxyAddress(scheme, hostStr.UTF8String, portVal, proxyOut, proxyLength);
            if (status == 0) { continue; }
            found = status > 0;
            break;
        }
        CFRelease(proxies);
        return found;
    }
}
