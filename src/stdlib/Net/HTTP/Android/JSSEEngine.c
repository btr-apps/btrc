#include "JSSEEngine.h"
#include "../../../Interop/Java/JNI.h"
#include <stdlib.h>
#include <string.h>

#include <stdbool.h>

static int jsseHandshakeStatus(void *state);
static int jsseTask(void *state);
static int jsseTransform(void *state, bool encrypt, char *from, int count, char *to, int space, int *consumed, int *produced);
static int jsseWireRead(void *state, char *data, int size);
static int jsseWireWrite(void *state, char *data, int size);
static int jsseWireRemaining(void *state);
#include "JSSEEnginePolicy.generated.h"

int btrcJSSEPeerParameters(JNIEnv *env, jobject peer, jclass type) {
    jclass parameters = (*env)->FindClass(env, "javax/net/ssl/SSLParameters");
    if (!parameters) return ERROR;
    jmethodID get = (*env)->GetMethodID(env, type, "getSSLParameters", "()Ljavax/net/ssl/SSLParameters;");
    if (!get) return ERROR;
    jobject config = (*env)->CallObjectMethod(env, peer, get);
    if ((*env)->ExceptionCheck(env) || !config) return ERROR;
    jmethodID identity = (*env)->GetMethodID(env, parameters, "setEndpointIdentificationAlgorithm", "(Ljava/lang/String;)V");
    if (!identity) return ERROR;
    jstring algorithm = (*env)->NewStringUTF(env, "HTTPS");
    if (!algorithm) return ERROR;
    (*env)->CallVoidMethod(env, config, identity, algorithm);
    if ((*env)->ExceptionCheck(env)) return ERROR;
    /* The first-party HTTPExchange frames HTTP/1.1, including on factories
     * whose embedding application normally negotiates HTTP/2. */
    jmethodID protocols = (*env)->GetMethodID(env, parameters, "setApplicationProtocols", "([Ljava/lang/String;)V");
    if (!protocols) return ERROR;
    jclass string = (*env)->FindClass(env, "java/lang/String");
    if (!string) return ERROR;
    jstring http1 = (*env)->NewStringUTF(env, "http/1.1");
    if (!http1) return ERROR;
    jobjectArray offers = (*env)->NewObjectArray(env, 1, string, http1);
    if (!offers) return ERROR;
    (*env)->CallVoidMethod(env, config, protocols, offers);
    if ((*env)->ExceptionCheck(env)) return ERROR;
    jmethodID set = (*env)->GetMethodID(env, type, "setSSLParameters", "(Ljavax/net/ssl/SSLParameters;)V");
    if (!set) return ERROR;
    (*env)->CallVoidMethod(env, peer, set, config);
    if ((*env)->ExceptionCheck(env)) return ERROR;
    return 0;
}

struct BtrcJSSEEngine {
    JNIEnv *env;
    jobject engine;
    jmethodID handshake, task, runTask, wrap, unwrap, status, consumed, produced, enumName;
    struct BtrcJSSEWire wire;
    EngineBuffers buffers;
};

static int stateOf(struct BtrcJSSEEngine *e, jobject value) {
    JNIEnv *env = e->env;
    jstring name = (*env)->CallObjectMethod(env, value, e->enumName);
    if ((*env)->ExceptionCheck(env) || !name) return UNKNOWN;
    const char *text = (*env)->GetStringUTFChars(env, name, NULL);
    if (!text) return UNKNOWN;
    int result = jsseState(text);
    (*env)->ReleaseStringUTFChars(env, name, text);
    (*env)->DeleteLocalRef(env, name);
    return result;
}

static int jsseHandshakeStatus(void *opaque) {
    struct BtrcJSSEEngine *e = opaque;
    JNIEnv *env = e->env;
    jobject value = (*env)->CallObjectMethod(env, e->engine, e->handshake);
    if ((*env)->ExceptionCheck(env) || !value) return UNKNOWN;
    int state = stateOf(e, value);
    (*env)->DeleteLocalRef(env, value);
    return state;
}

static int jsseTransform(void *opaque, bool encrypt, char *from, int count, char *to, int space, int *consumed, int *produced) {
    struct BtrcJSSEEngine *e = opaque;
    int result = UNKNOWN;
    JNIEnv *env = e->env;
    if ((*env)->PushLocalFrame(env, 12) != JNI_OK) return result;
    jobject input = (*env)->NewDirectByteBuffer(env, from, count);
    if (!input) goto finish;
    jobject output = (*env)->NewDirectByteBuffer(env, to, space);
    if (!output) goto finish;
    jobject step = (*env)->CallObjectMethod(env, e->engine, encrypt ? e->wrap : e->unwrap, input, output);
    if ((*env)->ExceptionCheck(env) || !step) goto finish;
    *consumed = (*env)->CallIntMethod(env, step, e->consumed);
    if ((*env)->ExceptionCheck(env)) goto finish;
    *produced = (*env)->CallIntMethod(env, step, e->produced);
    if ((*env)->ExceptionCheck(env)) goto finish;
    jobject status = (*env)->CallObjectMethod(env, step, e->status);
    if ((*env)->ExceptionCheck(env) || !status) goto finish;
    result = stateOf(e, status);
finish:
    (*env)->PopLocalFrame(env, NULL);
    return result;
}

static int jsseTask(void *opaque) {
    struct BtrcJSSEEngine *e = opaque;
    JNIEnv *env = e->env;
    jobject task = (*env)->CallObjectMethod(env, e->engine, e->task);
    if ((*env)->ExceptionCheck(env) || !task) return ERROR;
    (*env)->CallVoidMethod(env, task, e->runTask);
    int failed = (*env)->ExceptionCheck(env);
    (*env)->DeleteLocalRef(env, task);
    return failed ? ERROR : 0;
}

static int jsseWireRead(void *state, char *data, int size) {
    struct BtrcJSSEEngine *e = state;
    return e->wire.read(e->wire.state, data, size);
}

static int jsseWireWrite(void *state, char *data, int size) {
    struct BtrcJSSEEngine *e = state;
    return e->wire.write(e->wire.state, data, size);
}

static int jsseWireRemaining(void *state) {
    struct BtrcJSSEEngine *e = state;
    return e->wire.remaining(e->wire.state);
}

int btrcJSSEEngineOpen(JNIEnv *env, jobject context, const char *host, int port, struct BtrcJSSEWire wire, struct BtrcJSSEEngine **out) {
    if (!context) return ERROR;
    struct BtrcJSSEEngine *e = calloc(1, sizeof *e);
    if (!e) return ERROR;
    *out = e;
    e->env = env;
    e->wire = wire;
    jclass ssl = (*env)->FindClass(env, "javax/net/ssl/SSLContext");
    if (!ssl) return ERROR;
    jmethodID create = (*env)->GetMethodID(env, ssl, "createSSLEngine", "(Ljava/lang/String;I)Ljavax/net/ssl/SSLEngine;");
    if (!create) return ERROR;
    jstring name = btrcJavaNewString(env, host);
    if (!name) return ERROR;
    e->engine = (*env)->CallObjectMethod(env, context, create, name, port);
    if ((*env)->ExceptionCheck(env) || !e->engine) return ERROR;
    jclass type = (*env)->FindClass(env, "javax/net/ssl/SSLEngine");
    if (!type) return ERROR;
    jmethodID client = (*env)->GetMethodID(env, type, "setUseClientMode", "(Z)V");
    if (!client) return ERROR;
    (*env)->CallVoidMethod(env, e->engine, client, JNI_TRUE);
    if ((*env)->ExceptionCheck(env) || btrcJSSEPeerParameters(env, e->engine, type)) return ERROR;
    jclass result = (*env)->FindClass(env, "javax/net/ssl/SSLEngineResult");
    if (!result) return ERROR;
    jclass object = (*env)->FindClass(env, "java/lang/Enum");
    if (!object) return ERROR;
    jclass task = (*env)->FindClass(env, "java/lang/Runnable");
    if (!task) return ERROR;
    const char *buffers = "(Ljava/nio/ByteBuffer;Ljava/nio/ByteBuffer;)Ljavax/net/ssl/SSLEngineResult;";
    if (!(e->wrap = (*env)->GetMethodID(env, type, "wrap", buffers)) ||
        !(e->unwrap = (*env)->GetMethodID(env, type, "unwrap", buffers)) ||
        !(e->handshake = (*env)->GetMethodID(env, type, "getHandshakeStatus", "()Ljavax/net/ssl/SSLEngineResult$HandshakeStatus;")) ||
        !(e->task = (*env)->GetMethodID(env, type, "getDelegatedTask", "()Ljava/lang/Runnable;")) ||
        !(e->runTask = (*env)->GetMethodID(env, task, "run", "()V")) ||
        !(e->consumed = (*env)->GetMethodID(env, result, "bytesConsumed", "()I")) ||
        !(e->produced = (*env)->GetMethodID(env, result, "bytesProduced", "()I")) ||
        !(e->status = (*env)->GetMethodID(env, result, "getStatus", "()Ljavax/net/ssl/SSLEngineResult$Status;")) ||
        !(e->enumName = (*env)->GetMethodID(env, object, "name", "()Ljava/lang/String;"))) return ERROR;
    jmethodID begin = (*env)->GetMethodID(env, type, "beginHandshake", "()V");
    if (!begin) return ERROR;
    (*env)->CallVoidMethod(env, e->engine, begin);
    if ((*env)->ExceptionCheck(env)) return ERROR;
    return jsseDrive(e, &e->buffers, NEGOTIATE, NULL, 0);
}

int btrcJSSEEngineRead(struct BtrcJSSEEngine *engine, char *data, int count) { return jsseDrive(engine, &engine->buffers, RECEIVE, data, count); }
int btrcJSSEEngineWrite(struct BtrcJSSEEngine *engine, char *data, int count) { return jsseDrive(engine, &engine->buffers, SEND, data, count); }
void btrcJSSEEngineFree(struct BtrcJSSEEngine *engine) { free(engine); }
