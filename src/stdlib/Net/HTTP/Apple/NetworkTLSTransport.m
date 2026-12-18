/* btrc-native-justification: abi - Network.framework delivers connection state, send, receive, TLS verification and framer callbacks on a private dispatch queue, the verify block receives a completion block and the framer parse block lends a raw buffer; no callback projection expresses these. */
#import <Foundation/Foundation.h>
#import <Network/Network.h>
#import <Security/Security.h>
#import <dispatch/dispatch.h>

/* Call the out-of-line dispatch_once so clang 21 arm64 UBSan does not abort on
 * the SDK macro's __builtin_assume(*predicate == ~0l). */
#undef dispatch_once
#include <arpa/inet.h>
#include <errno.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "AppleTransport.h"
#include "NetworkTLSPolicy.generated.h"

/* URLSessionTransport.m owns the anchor storage. */
CFArrayRef btrcAppleAnchorsArray(BtrcAppleAnchors anchors);

struct BtrcAppleTLSStreamStorage {
    void *object;
};

/* Retained wrapper around a CFArrayRef of SecCertificateRef anchors so
 * Objective-C blocks manage its lifetime cleanly under both MRC and ARC. */
@interface BTRCAppleAnchors : NSObject {
@public
    CFArrayRef array;
}
@end

@implementation BTRCAppleAnchors
- (void)dealloc {
    if (array) CFRelease(array);
#if !__has_feature(objc_arc)
    [super dealloc];
#endif
}
@end

@interface BTRCAppleOpenBox : NSObject {
@public
    dispatch_semaphore_t done;
    int settled;
    int errorCode;
    _Atomic int framerFailed;
}
@end

@implementation BTRCAppleOpenBox
- (instancetype)init {
    self = [super init];
    if (self) {
        done = dispatch_semaphore_create(0);
        atomic_init(&framerFailed, 0);
    }
    return self;
}
- (void)dealloc {
#if !__has_feature(objc_arc)
    if (done) dispatch_release(done);
    [super dealloc];
#endif
}
@end

@interface BTRCTunnelSpec : NSObject {
@public
    int kind; /* 1=HTTP CONNECT, 2=SOCKS4/4a, 3=SOCKS5/5h */
    NSData *step1;
    NSData *step2;
    NSData *step3;
    BTRCAppleOpenBox *openBox;
}
@end

@implementation BTRCTunnelSpec
- (void)dealloc {
#if !__has_feature(objc_arc)
    [step1 release];
    [step2 release];
    [step3 release];
    [openBox release];
    [super dealloc];
#endif
}
@end

@interface BTRCTunnelState : NSObject {
@public
    TunnelInput input;
}
@end

@implementation BTRCTunnelState
@end

@interface BTRCAppleTLSStream : NSObject {
@public
    nw_connection_t conn;
    dispatch_queue_t queue;
    TlsReadState readState;
}
@end

@implementation BTRCAppleTLSStream
- (void)dealloc {
#if !__has_feature(objc_arc)
    if (conn) nw_release(conn);
    if (queue) dispatch_release(queue);
    [super dealloc];
#endif
}
@end

@interface BTRCAppleSendBox : NSObject {
@public
    dispatch_semaphore_t done;
    int error;
}
@end

@implementation BTRCAppleSendBox
- (instancetype)init {
    self = [super init];
    if (self) done = dispatch_semaphore_create(0);
    return self;
}
- (void)dealloc {
#if !__has_feature(objc_arc)
    if (done) dispatch_release(done);
    [super dealloc];
#endif
}
@end

@interface BTRCAppleReceiveBox : NSObject {
@public
    dispatch_semaphore_t done;
    dispatch_data_t content;
    int isComplete;
    int error;
}
@end

@implementation BTRCAppleReceiveBox
- (instancetype)init {
    self = [super init];
    if (self) done = dispatch_semaphore_create(0);
    return self;
}
- (void)dealloc {
#if !__has_feature(objc_arc)
    if (content) dispatch_release(content);
    if (done) dispatch_release(done);
    [super dealloc];
#endif
}
@end

static int isIpLiteral(const char *host) {
    unsigned char buf[16];
    return inet_pton(AF_INET, host, buf) == 1 || inet_pton(AF_INET6, host, buf) == 1;
}

static int tunnelError(int action) {
    switch (action) {
        case TUNNEL_DENIED: return EACCES;
        case TUNNEL_PROTOCOL: return EPROTO;
        case TUNNEL_RESET: return ECONNRESET;
        case TUNNEL_REFUSED: return ECONNREFUSED;
        default: return EINVAL;
    }
}

static size_t handleTunnelInput(nw_framer_t framer, BTRCTunnelSpec *spec, TunnelInput *input) {
    if (input->action == TUNNEL_READY || input->action < 0) return 0;
    for (;;) {
        size_t want = input->kind == TUNNEL_HTTP ? 4096 : tunnelRemaining(input);
        __block size_t consumed = 0;
        bool ok = nw_framer_parse_input(framer, 1, want, NULL, ^size_t(uint8_t *buffer, size_t length, bool complete) {
            consumed = tunnelConsume(input, buffer, length, complete);
            return consumed;
        });
        if (input->action == TUNNEL_READY) {
            nw_framer_pass_through_input(framer);
            nw_framer_pass_through_output(framer);
            nw_framer_mark_ready(framer);
            return 0;
        }
        if (input->action < 0) {
            atomic_store(&spec->openBox->framerFailed, 1);
            nw_framer_mark_failed_with_error(framer, tunnelError(input->action));
            return 0;
        }
        if (input->action == TUNNEL_AUTH || input->action == TUNNEL_CONNECT) {
            NSData *step = input->action == TUNNEL_AUTH ? spec->step2 : spec->step3;
            input->action = TUNNEL_MORE;
            nw_framer_write_output(framer, step.bytes, step.length);
        }
        if (!ok || consumed == 0) return tunnelRemaining(input);
    }
}

static nw_protocol_definition_t tunnelFramerDefinition(void) {
    static nw_protocol_definition_t definition;
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        definition = nw_framer_create_definition("btrc-http-tunnel", NW_FRAMER_CREATE_FLAGS_DEFAULT, ^nw_framer_start_result_t(nw_framer_t framer) {
            @autoreleasepool {
                nw_protocol_options_t options = nw_framer_copy_options(framer);
                BTRCTunnelSpec *spec = options ? (BTRCTunnelSpec *)nw_framer_options_copy_object_value(options, "spec") : nil;
#if !__has_feature(objc_arc)
                if (options) nw_release(options);
                [spec autorelease];
#endif
                if (!spec || spec->step1.length == 0) {
                    nw_framer_mark_failed_with_error(framer, EINVAL);
                    return nw_framer_start_result_will_mark_ready;
                }
                BTRCTunnelState *state = [[BTRCTunnelState alloc] init];
#if !__has_feature(objc_arc)
                [state autorelease];
#endif
                tunnelBegin(&state->input, spec->kind, spec->step2.length > 0);
                if (state->input.action < 0) {
                    atomic_store(&spec->openBox->framerFailed, 1);
                    nw_framer_mark_failed_with_error(framer, tunnelError(state->input.action));
                    return nw_framer_start_result_will_mark_ready;
                }
                nw_framer_set_input_handler(framer, ^size_t(nw_framer_t f) {
                    return handleTunnelInput(f, spec, &state->input);
                });
                nw_framer_set_output_handler(framer, ^(nw_framer_t f, nw_framer_message_t msg, size_t len, bool isComplete) {
                    (void)msg;
                    (void)isComplete;
                    nw_framer_write_output_no_copy(f, len);
                });
                nw_framer_write_output(framer, (const uint8_t *)spec->step1.bytes, spec->step1.length);
                return nw_framer_start_result_will_mark_ready;
            }
        });
    });
    return definition;
}

static nw_protocol_options_t makeTlsOptions(const char *host, BTRCAppleAnchors *anchors, dispatch_queue_t verifyQueue) {
    nw_protocol_options_t tls = nw_tls_create_options();
    sec_protocol_options_t sec = nw_tls_copy_sec_protocol_options(tls);
    if (!isIpLiteral(host)) {
        sec_protocol_options_set_tls_server_name(sec, host);
    }
    sec_protocol_options_set_min_tls_protocol_version(sec, tls_protocol_version_TLSv12);
    sec_protocol_options_set_peer_authentication_required(sec, true);
    sec_protocol_options_add_tls_application_protocol(sec, "http/1.1");

    NSString *expectedHost = [NSString stringWithUTF8String:host];
    sec_protocol_options_set_verify_block(sec, ^(sec_protocol_metadata_t metadata, sec_trust_t secTrust, sec_protocol_verify_complete_t complete) {
        (void)metadata;
        SecTrustRef trust = sec_trust_copy_ref(secTrust);
        if (!trust || !expectedHost) {
            if (trust) CFRelease(trust);
            complete(false);
            return;
        }
        SecPolicyRef policy = SecPolicyCreateSSL(true, (__bridge CFStringRef)expectedHost);
        BOOL ok = policy != NULL && SecTrustSetPolicies(trust, policy) == errSecSuccess;
        if (ok && anchors && anchors->array) {
            ok = SecTrustSetAnchorCertificates(trust, anchors->array) == errSecSuccess &&
                 SecTrustSetAnchorCertificatesOnly(trust, true) == errSecSuccess;
        }
        if (ok) {
            ok = SecTrustEvaluateWithError(trust, NULL);
        }
        if (policy) CFRelease(policy);
        CFRelease(trust);
        complete(ok);
    }, verifyQueue);
#if !__has_feature(objc_arc)
    sec_release(sec);
#endif
    return tls;
}

BtrcAppleTLSStream btrcAppleTLSCreate(void) {
    return calloc(1, sizeof(struct BtrcAppleTLSStreamStorage));
}

int btrcAppleTLSOpen(BtrcAppleTLSStream handle, const char *connectHost, int connectPort,
                     const char *outerTlsHost, const char *innerTlsHost, BtrcAppleAnchors _Nullable trustAnchors,
                     int tunnelKind, const unsigned char *step1, int step1Length,
                     const unsigned char *step2, int step2Length,
                     const unsigned char *step3, int step3Length, long long remainingMs) {
    if (!handle || handle->object) return -4;
    if (!connectHost || !*connectHost || connectPort <= 0 || connectPort > 65535) return -4;
    if (remainingMs <= 0) return -1;

    @autoreleasepool {
        dispatch_time_t deadline = dispatch_time(DISPATCH_TIME_NOW, remainingMs * NSEC_PER_MSEC);

        BTRCAppleAnchors *anchors = nil;
        if (trustAnchors) {
            anchors = [[BTRCAppleAnchors alloc] init];
            anchors->array = (CFArrayRef)CFRetain(btrcAppleAnchorsArray(trustAnchors));
        }

        dispatch_queue_t queue = dispatch_queue_create("btrc.http.apple.tls", DISPATCH_QUEUE_SERIAL);
        if (!queue) {
#if !__has_feature(objc_arc)
            [anchors release];
#endif
            return -3;
        }

        nw_parameters_t params = nw_parameters_create_secure_tcp(NW_PARAMETERS_DISABLE_PROTOCOL, NW_PARAMETERS_DEFAULT_CONFIGURATION);
        /* Proxy selection has already been performed from environment variables. */
        nw_parameters_set_prefer_no_proxy(params, true);
        nw_protocol_stack_t stack = nw_parameters_copy_default_protocol_stack(params);

        BTRCAppleOpenBox *openBox = [[BTRCAppleOpenBox alloc] init];

        if (outerTlsHost && *outerTlsHost) {
            nw_protocol_options_t outerTls = makeTlsOptions(outerTlsHost, anchors, queue);
            nw_protocol_stack_prepend_application_protocol(stack, outerTls);
#if !__has_feature(objc_arc)
            nw_release(outerTls);
#endif
        }

        if (tunnelKind > 0) {
            BTRCTunnelSpec *spec = [[BTRCTunnelSpec alloc] init];
            spec->kind = tunnelKind;
            spec->step1 = step1Length > 0 ? [[NSData alloc] initWithBytes:step1 length:(NSUInteger)step1Length] : [[NSData alloc] init];
            spec->step2 = step2Length > 0 ? [[NSData alloc] initWithBytes:step2 length:(NSUInteger)step2Length] : [[NSData alloc] init];
            spec->step3 = step3Length > 0 ? [[NSData alloc] initWithBytes:step3 length:(NSUInteger)step3Length] : [[NSData alloc] init];
#if !__has_feature(objc_arc)
            spec->openBox = [openBox retain];
#else
            spec->openBox = openBox;
#endif
            nw_protocol_options_t framerOpts = nw_framer_create_options(tunnelFramerDefinition());
            nw_framer_options_set_object_value(framerOpts, "spec", spec);
            nw_protocol_stack_prepend_application_protocol(stack, framerOpts);
#if !__has_feature(objc_arc)
            nw_release(framerOpts);
            [spec release];
#endif
        }

        if (innerTlsHost && *innerTlsHost) {
            nw_protocol_options_t innerTls = makeTlsOptions(innerTlsHost, anchors, queue);
            nw_protocol_stack_prepend_application_protocol(stack, innerTls);
#if !__has_feature(objc_arc)
            nw_release(innerTls);
#endif
        }

        char portBuf[16];
        snprintf(portBuf, sizeof(portBuf), "%d", connectPort);
        nw_endpoint_t endpoint = nw_endpoint_create_host(connectHost, portBuf);
        nw_connection_t conn = nw_connection_create(endpoint, params);
#if !__has_feature(objc_arc)
        nw_release(endpoint);
        nw_release(stack);
        nw_release(params);
        [anchors release];
#endif
        if (!conn) {
#if !__has_feature(objc_arc)
            [openBox release];
            dispatch_release(queue);
#endif
            return -3;
        }

        nw_connection_set_queue(conn, queue);
        nw_connection_set_state_changed_handler(conn, ^(nw_connection_state_t state, nw_error_t error) {
            (void)error;
            if (openBox->settled != 0) return;
            if (state == nw_connection_state_ready) {
                openBox->settled = 1;
                dispatch_semaphore_signal(openBox->done);
            } else if (state == nw_connection_state_waiting ||
                       state == nw_connection_state_failed ||
                       state == nw_connection_state_cancelled) {
                openBox->settled = -1;
                openBox->errorCode = atomic_load(&openBox->framerFailed) ? -6 : -4;
                dispatch_semaphore_signal(openBox->done);
            }
        });
        nw_connection_start(conn);

        int result = 0;
        if (dispatch_semaphore_wait(openBox->done, deadline) != 0) {
            result = -1;
        } else if (openBox->settled != 1) {
            result = openBox->errorCode ? openBox->errorCode : -4;
        }

        if (result != 0) {
            nw_connection_set_state_changed_handler(conn, NULL);
            nw_connection_cancel(conn);
#if !__has_feature(objc_arc)
            nw_release(conn);
            dispatch_release(queue);
            [openBox release];
#endif
            return result;
        }

        nw_connection_set_state_changed_handler(conn, NULL);
        BTRCAppleTLSStream *stream = [[BTRCAppleTLSStream alloc] init];
        stream->conn = conn;
        stream->queue = queue;
#if !__has_feature(objc_arc)
        [openBox release];
        handle->object = (void *)stream;
#else
        handle->object = (__bridge_retained void *)stream;
#endif
        return 0;
    }
}

int btrcAppleTLSSend(BtrcAppleTLSStream handle, const unsigned char *data, int length, long long remainingMs) {
    void *rawStream = handle ? handle->object : NULL;
    if (!rawStream || length < 0) return -2;
    if (length == 0) return 0;
    if (remainingMs <= 0) return -1;
    @autoreleasepool {
        BTRCAppleTLSStream *stream = (__bridge BTRCAppleTLSStream *)rawStream;
        dispatch_time_t deadline = dispatch_time(DISPATCH_TIME_NOW, remainingMs * NSEC_PER_MSEC);
        dispatch_data_t payload = dispatch_data_create(data, (size_t)length, stream->queue, DISPATCH_DATA_DESTRUCTOR_DEFAULT);
        if (!payload) return -2;
        BTRCAppleSendBox *box = [[BTRCAppleSendBox alloc] init];
        nw_connection_send(stream->conn, payload, NW_CONNECTION_DEFAULT_MESSAGE_CONTEXT, true, ^(nw_error_t error) {
            box->error = error != NULL ? -2 : 0;
            dispatch_semaphore_signal(box->done);
        });
#if !__has_feature(objc_arc)
        dispatch_release(payload);
#endif
        int status;
        if (dispatch_semaphore_wait(box->done, deadline) != 0) {
            nw_connection_cancel(stream->conn);
            status = -1;
        } else {
            status = box->error;
        }
#if !__has_feature(objc_arc)
        [box release];
#endif
        return status;
    }
}

int btrcAppleTLSReceive(BtrcAppleTLSStream handle, unsigned char *buffer, int maximum, long long remainingMs) {
    void *rawStream = handle ? handle->object : NULL;
    if (!rawStream || !buffer || maximum <= 0) return -2;
    @autoreleasepool {
        BTRCAppleTLSStream *stream = (__bridge BTRCAppleTLSStream *)rawStream;
        if (stream->readState.eof) return 0;
        if (stream->readState.failed) return -2;
        if (remainingMs <= 0) return -1;
        dispatch_time_t deadline = dispatch_time(DISPATCH_TIME_NOW, remainingMs * NSEC_PER_MSEC);
        BTRCAppleReceiveBox *box = [[BTRCAppleReceiveBox alloc] init];
        nw_connection_receive(stream->conn, 1, (uint32_t)maximum, ^(dispatch_data_t content, nw_content_context_t context, bool isComplete, nw_error_t error) {
            (void)context;
            if (content) {
#if !__has_feature(objc_arc)
                dispatch_retain(content);
#endif
                box->content = content;
            }
            box->isComplete = isComplete ? 1 : 0;
            box->error = error != NULL ? 1 : 0;
            dispatch_semaphore_signal(box->done);
        });
        int status;
        if (dispatch_semaphore_wait(box->done, deadline) != 0) {
            nw_connection_cancel(stream->conn);
            stream->readState.failed = 1;
            status = -1;
        } else {
            /* Copy directly from each region into the caller's buffer.
             * A fragmented dispatch_data_t needs no contiguous temporary. */
            __block int copied = 0;
            if (box->content) {
                dispatch_data_apply(box->content, ^bool(dispatch_data_t region, size_t offset, const void *bytes, size_t size) {
                    (void)region;
                    (void)offset;
                    copied += tlsCopyInput((char *)buffer + copied, maximum - copied, bytes, size);
                    return copied < maximum;
                });
            }
            status = tlsReadResult(&stream->readState, box->isComplete, box->error, copied);
        }
#if !__has_feature(objc_arc)
        [box release];
#endif
        return status;
    }
}

void btrcAppleTLSRelease(BtrcAppleTLSStream handle) {
    if (!handle) return;
    void *rawStream = handle->object;
    handle->object = NULL;
    if (rawStream) {
        @autoreleasepool {
#if !__has_feature(objc_arc)
            BTRCAppleTLSStream *stream = (BTRCAppleTLSStream *)rawStream;
            nw_connection_set_state_changed_handler(stream->conn, NULL);
            nw_connection_cancel(stream->conn);
            [stream release];
#else
            BTRCAppleTLSStream *stream = (__bridge_transfer BTRCAppleTLSStream *)rawStream;
            nw_connection_set_state_changed_handler(stream->conn, NULL);
            nw_connection_cancel(stream->conn);
            (void)stream;
#endif
        }
    }
    free(handle);
}
