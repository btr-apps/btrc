/* btrc-native-justification: abi - Network.framework and NSURLSession deliver every callback on a private dispatch queue, which no callback executor expresses, so the request and stream objects stay in NetworkTLSTransport.m and URLSessionTransport.m behind these typed handles. */
#pragma once

#include <stdint.h>

/* Trust anchors for one request: a CFArray of SecCertificateRef. */
typedef struct BtrcAppleAnchorsStorage *BtrcAppleAnchors;

/* An empty anchor set, or null when memory runs out. */
BtrcAppleAnchors btrcAppleAnchorsCreate(void);
/* Adds one DER certificate; 0 when Security.framework rejects it. */
int btrcAppleAnchorsAdd(BtrcAppleAnchors anchors, const unsigned char *der, int length);
int btrcAppleAnchorsCount(BtrcAppleAnchors anchors);
/* Appends up to `limit` of `source`'s anchors to `target`. */
void btrcAppleAnchorsAppend(BtrcAppleAnchors target, BtrcAppleAnchors source, int limit);
void btrcAppleAnchorsRelease(BtrcAppleAnchors anchors);

/* A Network.framework connection: TCP, then an optional outer TLS hop to an
 * https:// proxy, an optional CONNECT or SOCKS tunnel, then an optional inner
 * TLS hop to the origin. */
typedef struct BtrcAppleTLSStreamStorage *BtrcAppleTLSStream;

/* A stream that is not connected yet, or null when memory runs out. */
BtrcAppleTLSStream btrcAppleTLSCreate(void);

/* Connects before remainingMs runs out. An empty TLS host skips that hop;
 * tunnelKind is 0 for none, 1 HTTP CONNECT, 2 SOCKS4/4a, 3 SOCKS5/5h, and the
 * steps are the tunnel's requests. Null anchors keep the system trust store.
 * 0 on success, -1 timeout, -3 out of memory, -4 TLS or connection failure,
 * -6 proxy or SOCKS handshake failure. */
int btrcAppleTLSOpen(BtrcAppleTLSStream stream, const char *connectHost, int connectPort,
                     const char *outerTlsHost, const char *innerTlsHost, BtrcAppleAnchors _Nullable anchors,
                     int tunnelKind, const unsigned char *step1, int step1Length,
                     const unsigned char *step2, int step2Length,
                     const unsigned char *step3, int step3Length, long long remainingMs);

/* 0 when all bytes were sent, -1 on timeout, -2 on failure. */
int btrcAppleTLSSend(BtrcAppleTLSStream stream, const unsigned char *data, int length, long long remainingMs);

/* The byte count, 0 at a clean end, -1 on timeout, -2 on failure. */
int btrcAppleTLSReceive(BtrcAppleTLSStream stream, unsigned char *buffer, int maximum, long long remainingMs);

/* Cancels the connection and releases the stream. */
void btrcAppleTLSRelease(BtrcAppleTLSStream stream);

/* One NSURLSession request and its response body. */
typedef struct BtrcURLSessionResultStorage *BtrcURLSessionResult;

BtrcURLSessionResult btrcURLSessionCreate(void);

/* Runs one request with redirects, cookies and caches off. `headers` holds
 * field lines ended by CRLF. A proxy port of 0 means no proxy. Returns the
 * HTTP status, -1 timeout, -2 body over `limit`, -3 out of memory, -4 other
 * failure. */
int btrcURLSessionRun(BtrcURLSessionResult result, const char *method, const char *url, const char *headers,
                      const unsigned char *body, int length, int timeoutSeconds, int limit,
                      const char *proxyHost, int proxyPort, BtrcAppleAnchors _Nullable anchors);

const void *btrcURLSessionBody(BtrcURLSessionResult result);
int btrcURLSessionBodyLength(BtrcURLSessionResult result);
void btrcURLSessionRelease(BtrcURLSessionResult result);

/* The first manual HTTP, HTTPS or SOCKS proxy CFNetwork's system settings
 * choose for a URL. */
typedef struct BtrcAppleProxyStorage *BtrcAppleProxy;

/* Null when no usable proxy applies. */
BtrcAppleProxy btrcAppleSystemProxy(const char *url);
/* "http", "https" or "socks5". */
const char *btrcAppleProxyScheme(BtrcAppleProxy proxy);
const char *btrcAppleProxyHost(BtrcAppleProxy proxy);
int btrcAppleProxyPort(BtrcAppleProxy proxy);
void btrcAppleProxyRelease(BtrcAppleProxy proxy);
