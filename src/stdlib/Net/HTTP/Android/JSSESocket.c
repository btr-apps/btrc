/* A request runs Java's blocking socket on one daemon-attached thread. The
 * caller and socket thread exchange a bounded buffer under a condition. All
 * waits use the transaction's absolute monotonic deadline, including DNS,
 * certificate validation and blocked writes. Closing the raw socket wakes
 * a thread inside network I/O. A resolver still running owns its state until
 * it finishes; at most MAX_CONNECTIONS workers may be outstanding. */
#define _POSIX_C_SOURCE 200809L
#include "JSSESocket.h"
#include "JSSETrust.h"
#include "JSSEEngine.h"
#include "../../../Interop/Java/JNI.h"
#include <stdbool.h>
#include <errno.h>
#include <pthread.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

/* An app's own JNI_OnLoad can adopt the VM itself. A library consisting of
 * generated BTRC code alone also installs a loader entry point. */
#ifdef __ANDROID__
JNIEXPORT __attribute__((weak)) jint JNICALL JNI_OnLoad(JavaVM *machine, void *reserved) {
    (void)reserved;
    return btrcJavaAdopt(machine) == JNI_OK ? JNI_VERSION_1_6 : JNI_ERR;
}
#endif

/* All remaining JNI references belong exclusively to the socket thread. */
struct SocketState {
    JNIEnv *env;
    struct Connection *connection;
    struct BtrcJSSEEngine *inner;
    jobject raw, proxy, secure, input, output, context;
    jbyteArray bytes;
    jmethodID close, read, write;
};

static pthread_once_t initialized = PTHREAD_ONCE_INIT;
static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t changed;
static int initError, active;

static void init(void) {
    pthread_condattr_t attr;
    initError = pthread_condattr_init(&attr);
    if (initError) return;
    initError = pthread_condattr_setclock(&attr, CLOCK_MONOTONIC);
    if (!initError) initError = pthread_cond_init(&changed, &attr);
    pthread_condattr_destroy(&attr);
}

static int *jsseInitialize(void) {
    pthread_once(&initialized, init);
    return initError ? NULL : &active;
}

static long long jsseNowMillis(void) {
    struct timespec now;
    if (clock_gettime(CLOCK_MONOTONIC, &now)) return -1;
    return (long long)now.tv_sec * 1000 + now.tv_nsec / 1000000;
}

static void jsseLock(void) { pthread_mutex_lock(&lock); }
static void jsseUnlock(void) { pthread_mutex_unlock(&lock); }
static void jsseNotify(void) { pthread_cond_broadcast(&changed); }

static void quietClose(JNIEnv *env, jobject socket, jmethodID close) {
    if (socket && close) {
        (*env)->CallVoidMethod(env, socket, close);
        if ((*env)->ExceptionCheck(env)) (*env)->ExceptionClear(env);
    }
}

static void *jsseEnvironment(void) { return btrcJavaEnvironment(); }

static void *jsseLocalSocket(void *environment, void *socket) {
    JNIEnv *env = environment;
    return (*env)->NewLocalRef(env, socket);
}

static void jsseInterrupt(void *environment, void *interrupt) {
    JNIEnv *env = environment;
    if (interrupt) {
        jclass sock = (*env)->FindClass(env, "java/net/Socket");
        jmethodID close = sock ? (*env)->GetMethodID(env, sock, "close", "()V") : NULL;
        quietClose(env, interrupt, close);
        if (sock) (*env)->DeleteLocalRef(env, sock);
        (*env)->DeleteLocalRef(env, interrupt);
    }
    if ((*env)->ExceptionCheck(env)) (*env)->ExceptionClear(env);
}

static bool jsseHasProxy(void *state) { return ((struct SocketState *)state)->proxy != NULL; }
static void *jsseEngine(void *state) { return ((struct SocketState *)state)->inner; }

static void jsseClearException(void *state) {
    JNIEnv *env = ((struct SocketState *)state)->env;
    if ((*env)->ExceptionCheck(env)) (*env)->ExceptionClear(env);
}

static void *jsseGlobalSocket(void *state) {
    struct SocketState *s = state;
    return (*s->env)->NewGlobalRef(s->env, s->raw);
}

static void jsseReleaseSocket(void *state, void *socket) {
    struct SocketState *s = state;
    (*s->env)->DeleteGlobalRef(s->env, socket);
}

static int jsseWait(long long deadline);
static bool jsseStart(void *connection);
static int jsseSetTimeout(void *addresses, int milliseconds);
static int jsseLoadTrust(void *state);
static int jsseSelectRoute(void *state);
static int jsseReadRoute(void *routes, int index, char **host, int *port);
static int jsseConnectAddress(void *state, const char *name, int port, bool *opened);
static void *jsseEndpoint(void *addresses, int index);
static bool jsseDial(void *addresses, void *endpoint, int milliseconds);
static void jsseDiscardSocket(void *state);
static int jsseLayer(void *state, bool proxy, const char *hostname, int port, bool platformTrust);
static int jsseOpenEngine(void *state);
static int jsseWriteChunk(void *state, const char *bytes, int count);
static int jsseReadChunk(void *state, int limit);
static int jsseCopyChunk(void *state, char *bytes, int count);
#include "JSSESocketPolicy.generated.h"

static int jsseWait(long long deadline) {
    struct timespec until = {(time_t)(deadline / 1000), (long)(deadline % 1000) * 1000000L};
    int status = pthread_cond_timedwait(&changed, &lock, &until);
    return status == ETIMEDOUT ? TIMEOUT : status ? ERROR : 0;
}

static int openStreams(struct SocketState *s, jobject socket) {
    JNIEnv *env = s->env;
    jclass type = (*env)->FindClass(env, "java/net/Socket");
    if (!type) return ERROR;
    jmethodID input = (*env)->GetMethodID(env, type, "getInputStream", "()Ljava/io/InputStream;");
    if (!input) return ERROR;
    jmethodID output = (*env)->GetMethodID(env, type, "getOutputStream", "()Ljava/io/OutputStream;");
    if (!output) return ERROR;
    s->input = (*env)->CallObjectMethod(env, socket, input);
    if ((*env)->ExceptionCheck(env) || !s->input) return ERROR;
    s->output = (*env)->CallObjectMethod(env, socket, output);
    return (*env)->ExceptionCheck(env) || !s->output ? ERROR : 0;
}

struct Addresses {
    struct SocketState *state;
    jobjectArray addresses;
    jclass socketAddress, socketClass;
    jobject direct;
    jmethodID initAddress, initSocket, connect, timeout;
    int port;
};

static int jsseSetTimeout(void *opaque, int milliseconds) {
    struct Addresses *a = opaque;
    JNIEnv *env = a->state->env;
    (*env)->CallVoidMethod(env, a->state->raw, a->timeout, milliseconds);
    return (*env)->ExceptionCheck(env) ? ERROR : 0;
}

static void *jsseEndpoint(void *opaque, int index) {
    struct Addresses *a = opaque;
    struct SocketState *s = a->state;
    JNIEnv *env = s->env;
    jobject ip = (*env)->GetObjectArrayElement(env, a->addresses, index);
    if (!ip) return NULL;
    jobject endpoint = (*env)->NewObject(env, a->socketAddress, a->initAddress, ip, a->port);
    (*env)->DeleteLocalRef(env, ip);
    if ((*env)->ExceptionCheck(env) || !endpoint) return NULL;
    s->raw = (*env)->NewObject(env, a->socketClass, a->initSocket, a->direct);
    return (*env)->ExceptionCheck(env) || !s->raw ? NULL : endpoint;
}

static bool jsseDial(void *opaque, void *endpoint, int milliseconds) {
    struct Addresses *a = opaque;
    JNIEnv *env = a->state->env;
    (*env)->CallVoidMethod(env, a->state->raw, a->connect, (jobject)endpoint, milliseconds);
    bool failed = (*env)->ExceptionCheck(env);
    if (failed) (*env)->ExceptionClear(env);
    (*env)->DeleteLocalRef(env, endpoint);
    return !failed;
}

static void jsseDiscardSocket(void *state) {
    struct SocketState *s = state;
    quietClose(s->env, s->raw, s->close);
    (*s->env)->DeleteLocalRef(s->env, s->raw);
    s->raw = NULL;
}

static int connectCandidate(struct Connection *c, struct SocketState *s, const char *name, int port) {
    JNIEnv *env = s->env;
    jclass sock = (*env)->FindClass(env, "java/net/Socket");
    if (!sock) return ERROR;
    jclass address = (*env)->FindClass(env, "java/net/InetAddress");
    if (!address) return ERROR;
    jclass socketAddress = (*env)->FindClass(env, "java/net/InetSocketAddress");
    if (!socketAddress) return ERROR;
    jclass proxy = (*env)->FindClass(env, "java/net/Proxy");
    if (!proxy) return ERROR;
    jfieldID noProxy = (*env)->GetStaticFieldID(env, proxy, "NO_PROXY", "Ljava/net/Proxy;");
    if (!noProxy) return ERROR;
    jobject direct = (*env)->GetStaticObjectField(env, proxy, noProxy);
    if ((*env)->ExceptionCheck(env) || !direct) return ERROR;
    jmethodID initSocket = (*env)->GetMethodID(env, sock, "<init>", "(Ljava/net/Proxy;)V");
    if (!initSocket) return ERROR;
    jmethodID initAddress = (*env)->GetMethodID(env, socketAddress, "<init>", "(Ljava/net/InetAddress;I)V");
    if (!initAddress) return ERROR;
    jmethodID connect = (*env)->GetMethodID(env, sock, "connect", "(Ljava/net/SocketAddress;I)V");
    if (!connect) return ERROR;
    jmethodID timeout = (*env)->GetMethodID(env, sock, "setSoTimeout", "(I)V");
    if (!timeout) return ERROR;
    s->close = (*env)->GetMethodID(env, sock, "close", "()V");
    if (!s->close) return ERROR;
    jmethodID resolve = (*env)->GetStaticMethodID(env, address, "getAllByName", "(Ljava/lang/String;)[Ljava/net/InetAddress;");
    if (!resolve) return ERROR;
    jstring host = btrcJavaNewString(env, name);
    if (!host) return ERROR;
    jobjectArray addresses = (*env)->CallStaticObjectMethod(env, address, resolve, host);
    if ((*env)->ExceptionCheck(env) || !addresses) return ERROR;
    struct Addresses candidates = {s, addresses, socketAddress, sock, direct, initAddress, initSocket, connect, timeout, port};
    return jsseTryAddresses(c, s, &candidates, (*env)->GetArrayLength(env, addresses));
}

static int jsseConnectAddress(void *state, const char *name, int port, bool *opened) {
    struct SocketState *s = state;
    struct Connection *c = s->connection;
    JNIEnv *env = s->env;
    if ((*env)->PushLocalFrame(env, 32) != JNI_OK) return ERROR;
    int result = connectCandidate(c, s, name, port);
    jsseClearException(s);
    if (result != 0 && s->raw) jsseAbandonSocket(c, s);
    s->raw = (*env)->PopLocalFrame(env, s->raw);
    *opened = s->raw != NULL;
    if (result == 0) result = s->raw ? openStreams(s, s->raw) : ERROR;
    jsseClearException(s);
    return result;
}

struct Routes {
    JNIEnv *env;
    jobject list, direct, http, socks;
    jclass inet;
    jmethodID get, kind, address, host, port;
};

static int jsseReadRoute(void *opaque, int index, char **host, int *port) {
    struct Routes *r = opaque;
    JNIEnv *env = r->env;
    if ((*env)->PushLocalFrame(env, 8) != JNI_OK) return ERROR;
    int result = ERROR;
    jobject route = (*env)->CallObjectMethod(env, r->list, r->get, index);
    if ((*env)->ExceptionCheck(env) || !route) goto done;
    jobject type = (*env)->CallObjectMethod(env, route, r->kind);
    if ((*env)->ExceptionCheck(env) || !type) goto done;
    if ((*env)->IsSameObject(env, type, r->direct)) { result = JSSE_DIRECT; goto done; }
    bool socks = (*env)->IsSameObject(env, type, r->socks);
    if (!socks && !(*env)->IsSameObject(env, type, r->http)) { result = JSSE_UNKNOWN; goto done; }
    jobject endpoint = (*env)->CallObjectMethod(env, route, r->address);
    if ((*env)->ExceptionCheck(env) || !endpoint || !(*env)->IsInstanceOf(env, endpoint, r->inet)) goto done;
    jstring name = (*env)->CallObjectMethod(env, endpoint, r->host);
    if ((*env)->ExceptionCheck(env) || !name) goto done;
    *port = (*env)->CallIntMethod(env, endpoint, r->port);
    if ((*env)->ExceptionCheck(env)) goto done;
    *host = btrcJavaCopyString(env, name);
    if (*host) result = socks ? JSSE_SOCKS : JSSE_HTTP;
done:
    (*env)->PopLocalFrame(env, NULL);
    return result;
}

static int jsseSelectRoute(void *state) {
    struct SocketState *s = state;
    struct Connection *c = s->connection;
    JNIEnv *env = s->env;
    jclass policy = (*env)->FindClass(env, "java/net/ProxySelector");
    if (!policy) return ERROR;
    jmethodID getPolicy = (*env)->GetStaticMethodID(env, policy, "getDefault", "()Ljava/net/ProxySelector;");
    if (!getPolicy) return ERROR;
    jobject selector = (*env)->CallStaticObjectMethod(env, policy, getPolicy);
    if ((*env)->ExceptionCheck(env)) return ERROR;
    if (!selector) return JSSE_NO_SELECTOR;
    jclass uri = (*env)->FindClass(env, "java/net/URI");
    if (!uri) return ERROR;
    jmethodID initURI = (*env)->GetMethodID(env, uri, "<init>", "(Ljava/lang/String;)V");
    if (!initURI) return ERROR;
    jstring text = btrcJavaNewString(env, c->proxySelectionUrl);
    if (!text) return ERROR;
    jobject destination = (*env)->NewObject(env, uri, initURI, text);
    if ((*env)->ExceptionCheck(env) || !destination) return ERROR;
    jmethodID select = (*env)->GetMethodID(env, policy, "select", "(Ljava/net/URI;)Ljava/util/List;");
    if (!select) return ERROR;
    jobject routes = (*env)->CallObjectMethod(env, selector, select, destination);
    if ((*env)->ExceptionCheck(env) || !routes) return ERROR;
    jclass list = (*env)->FindClass(env, "java/util/List");
    if (!list) return ERROR;
    jmethodID get = (*env)->GetMethodID(env, list, "get", "(I)Ljava/lang/Object;");
    if (!get) return ERROR;
    jmethodID size = (*env)->GetMethodID(env, list, "size", "()I");
    if (!size) return ERROR;
    jint n = (*env)->CallIntMethod(env, routes, size);
    if ((*env)->ExceptionCheck(env)) return ERROR;
    jclass proxy = (*env)->FindClass(env, "java/net/Proxy");
    if (!proxy) return ERROR;
    jmethodID kind = (*env)->GetMethodID(env, proxy, "type", "()Ljava/net/Proxy$Type;");
    if (!kind) return ERROR;
    jmethodID addr = (*env)->GetMethodID(env, proxy, "address", "()Ljava/net/SocketAddress;");
    if (!addr) return ERROR;
    jclass types = (*env)->FindClass(env, "java/net/Proxy$Type");
    if (!types) return ERROR;
    jfieldID httpType = (*env)->GetStaticFieldID(env, types, "HTTP", "Ljava/net/Proxy$Type;");
    if (!httpType) return ERROR;
    jobject http = (*env)->GetStaticObjectField(env, types, httpType);
    if (!http) return ERROR;
    jfieldID socksType = (*env)->GetStaticFieldID(env, types, "SOCKS", "Ljava/net/Proxy$Type;");
    if (!socksType) return ERROR;
    jobject socks = (*env)->GetStaticObjectField(env, types, socksType);
    if (!socks) return ERROR;
    jfieldID directType = (*env)->GetStaticFieldID(env, types, "DIRECT", "Ljava/net/Proxy$Type;");
    if (!directType) return ERROR;
    jobject direct = (*env)->GetStaticObjectField(env, types, directType);
    if (!direct) return ERROR;
    jclass inet = (*env)->FindClass(env, "java/net/InetSocketAddress");
    if (!inet) return ERROR;
    jmethodID host = (*env)->GetMethodID(env, inet, "getHostString", "()Ljava/lang/String;");
    if (!host) return ERROR;
    jmethodID port = (*env)->GetMethodID(env, inet, "getPort", "()I");
    if (!port) return ERROR;
    struct Routes options = {env, routes, direct, http, socks, inet, get, kind, addr, host, port};
    return jsseConnectRoutes(c, s, &options, n);
}

static int jsseLayer(void *state, bool proxy, const char *host, int port, bool platformTrust) {
    struct SocketState *s = state;
    JNIEnv *env = s->env;
    jobject context = platformTrust ? btrcJSSEContext(env, NULL) : s->context;
    if (!context) return ERROR;
    jclass sslContext = (*env)->GetObjectClass(env, context);
    if (!sslContext) return ERROR;
    jmethodID get = (*env)->GetMethodID(env, sslContext, "getSocketFactory", "()Ljavax/net/ssl/SSLSocketFactory;");
    if (!get) return ERROR;
    jobject factory = (*env)->CallObjectMethod(env, context, get);
    if ((*env)->ExceptionCheck(env) || !factory) return ERROR;
    jclass factoryType = (*env)->FindClass(env, "javax/net/ssl/SSLSocketFactory");
    if (!factoryType) return ERROR;
    jmethodID wrap = (*env)->GetMethodID(env, factoryType, "createSocket", "(Ljava/net/Socket;Ljava/lang/String;IZ)Ljava/net/Socket;");
    if (!wrap) return ERROR;
    jstring hostname = btrcJavaNewString(env, host);
    if (!hostname) return ERROR;
    jobject secure = (*env)->CallObjectMethod(env, factory, wrap, s->raw, hostname, port, JNI_TRUE);
    if ((*env)->ExceptionCheck(env) || !secure) return ERROR;
    jclass ssl = (*env)->FindClass(env, "javax/net/ssl/SSLSocket");
    if (!ssl || !(*env)->IsInstanceOf(env, secure, ssl)) return ERROR;
    if (btrcJSSEPeerParameters(env, secure, ssl)) return ERROR;
    jmethodID start = (*env)->GetMethodID(env, ssl, "startHandshake", "()V");
    if (!start) return ERROR;
    (*env)->CallVoidMethod(env, secure, start);
    if ((*env)->ExceptionCheck(env)) return ERROR;
    if (proxy) s->proxy = secure;
    else s->secure = secure;
    return openStreams(s, secure);
}

static int jsseWriteChunk(void *state, const char *bytes, int count) {
    struct SocketState *s = state;
    JNIEnv *env = s->env;
    (*env)->SetByteArrayRegion(env, s->bytes, 0, count, (const jbyte *)bytes);
    if ((*env)->ExceptionCheck(env)) return ERROR;
    (*env)->CallVoidMethod(env, s->output, s->write, s->bytes, 0, count);
    return (*env)->ExceptionCheck(env) ? ERROR : 0;
}

static int jsseReadChunk(void *state, int limit) {
    struct SocketState *s = state;
    JNIEnv *env = s->env;
    jint n = (*env)->CallIntMethod(env, s->input, s->read, s->bytes, 0, limit);
    return (*env)->ExceptionCheck(env) ? ERROR : n;
}

static int jsseCopyChunk(void *state, char *data, int count) {
    struct SocketState *s = state;
    JNIEnv *env = s->env;
    (*env)->GetByteArrayRegion(env, s->bytes, 0, count, (jbyte *)data);
    return (*env)->ExceptionCheck(env) ? ERROR : count;
}

static int socketTime(void *state) {
    struct SocketState *s = state;
    return timeLeft(s->connection);
}

static int jsseLoadTrust(void *state) {
    struct SocketState *s = state;
    return btrcJSSETrust(s->env, s->connection->bundle, s->connection->directories, &s->context);
}

static int jsseOpenEngine(void *state) {
    struct SocketState *s = state;
    struct BtrcJSSEWire wire = {s, socketRead, socketWrite, socketTime};
    return btrcJSSEEngineOpen(s->env, s->context, s->connection->identity, s->connection->tlsPort, wire, &s->inner);
}

static void *worker(void *context) {
    struct Connection *c = context;
    JNIEnv *env = btrcJavaEnvironment();
    if (!env) { jsseWorkerStopped(c, &active); return NULL; }
    struct SocketState s = {.env = env, .connection = c};
    int framed = (*env)->PushLocalFrame(env, 96) == JNI_OK;
    if (framed) {
        s.bytes = (*env)->NewByteArray(env, BLOCK);
        jclass in = s.bytes ? (*env)->FindClass(env, "java/io/InputStream") : NULL;
        if (in) s.read = (*env)->GetMethodID(env, in, "read", "([BII)I");
        jclass out = s.read ? (*env)->FindClass(env, "java/io/OutputStream") : NULL;
        if (out) s.write = (*env)->GetMethodID(env, out, "write", "([BII)V");
    }
    jsseWork(c, &s, s.write != NULL);
    btrcJSSEEngineFree(s.inner);
    quietClose(env, s.raw, s.close);
    quietClose(env, s.secure, s.close);
    quietClose(env, s.proxy, s.close);
    if (framed) (*env)->PopLocalFrame(env, NULL);
    jsseWorkerStopped(c, &active);
    return NULL;
}

static bool jsseStart(void *connection) {
    pthread_t thread;
    if (pthread_create(&thread, NULL, worker, connection) != 0) return false;
    pthread_detach(thread);
    return true;
}
