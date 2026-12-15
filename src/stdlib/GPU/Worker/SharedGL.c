/* Interoperate with a current desktop GL context without loading a second
 * GL implementation or requiring GL headers in the application. */
#include "SharedGL.h"
#include <stdlib.h>
#include <string.h>
#include <stddef.h>
#include <dlfcn.h>

typedef void (*Procedure)(void);
typedef struct BtrcSharedGL {
    void *parent, *worker, *display, *sync;
    void *(*current)(void);
#if defined(__APPLE__)
    int (*bind)(void *);
    int (*destroy)(void *);
#else
    unsigned (*bindApi)(unsigned);
    unsigned (*queryApi)(void);
    unsigned previousApi;
    unsigned (*eglBind)(void *, void *, void *, void *);
    unsigned (*eglDestroy)(void *, void *);
    int (*glxBind)(void *, unsigned long, unsigned long, void *);
    void (*glxDestroy)(void *, void *);
    Procedure (*eglProc)(const char *);
    Procedure (*glxProc)(const unsigned char *);
#endif
    void *(*fence)(unsigned, unsigned);
    unsigned (*wait)(void *, unsigned, unsigned long long);
    void (*deleteSync)(void *);
    void (*flush)(void);
    void (*finish)(void);
    unsigned buffer;
    int capacity, length;
    unsigned (*error)(void);
    void (*integer)(unsigned, int *);
    void (*gen)(int, unsigned *);
    void (*deleteBuffers)(int, const unsigned *);
    void (*bindBuffer)(unsigned, unsigned);
    void (*allocate)(unsigned, ptrdiff_t, const void *, unsigned);
    void (*copy)(unsigned, ptrdiff_t, ptrdiff_t, void *);
    void (*bindFramebuffer)(unsigned, unsigned);
    void (*readBuffer)(unsigned);
    void (*pixelStore)(unsigned, int);
    void (*readPixels)(int, int, int, int, unsigned, unsigned, void *);
} Shared;

static Procedure symbol(Shared *s, const char *name) {
    void *address = dlsym(RTLD_DEFAULT, name);
    Procedure proc;
    _Static_assert(sizeof(proc) == sizeof(address), "GL procedure ABI");
    memcpy(&proc, &address, sizeof proc);
#if !defined(__APPLE__)
    if (!proc && s->eglProc) proc = s->eglProc(name);
    if (!proc && s->glxProc) proc = s->glxProc((const unsigned char *)name);
#else
    (void)s;
#endif
    return proc;
}

#define GET(field, name) do { \
    Procedure entry = symbol(s, name); \
    if (!entry) return 0; \
    memcpy(&(field), &entry, sizeof entry); \
} while (0)

#if defined(__APPLE__)
static int share(Shared *s) {
    void *(*format)(void *);
    int (*create)(void *, void *, void **);
    GET(s->current, "CGLGetCurrentContext");
    GET(s->bind, "CGLSetCurrentContext");
    GET(s->destroy, "CGLDestroyContext");
    GET(format, "CGLGetPixelFormat");
    GET(create, "CGLCreateContext");
    s->parent = s->current();
    if (!s->parent) return 0;
    void *pixelFormat = format(s->parent);
    return pixelFormat && create(pixelFormat, s->parent, &s->worker) == 0 && s->worker;
}

static int makeCurrent(Shared *s, void *context) { return s->bind(context) == 0; }
static void release(Shared *s) { s->destroy(s->worker); }
#else
static int shareEGL(Shared *s) {
    void *(*display)(void);
    unsigned (*query)(void *, void *, int, int *);
    unsigned (*choose)(void *, const int *, void **, int, int *);
    void *(*create)(void *, void *, void *, const int *);
    const char *(*extensions)(void *, int);
    GET(s->current, "eglGetCurrentContext");
    GET(display, "eglGetCurrentDisplay");
    GET(query, "eglQueryContext");
    GET(choose, "eglChooseConfig");
    GET(create, "eglCreateContext");
    GET(s->queryApi, "eglQueryAPI");
    GET(s->bindApi, "eglBindAPI");
    GET(s->eglBind, "eglMakeCurrent");
    GET(s->eglDestroy, "eglDestroyContext");
    GET(extensions, "eglQueryString");
    GET(s->eglProc, "eglGetProcAddress");
    s->parent = s->current();
    s->display = display();
    if (!s->parent || !s->display || s->queryApi() != 0x30A2 /* EGL_OPENGL_API */) return 0;
    const char *ext = extensions(s->display, 0x3055);
    if (!ext || !strstr(ext, "EGL_KHR_surfaceless_context")) return 0;
    int id = 0, count = 0;
    void *config = NULL;
    if (!query(s->display, s->parent, 0x3028, &id)) return 0;
    const int filter[] = { id ? 0x3028 : 0x3040, id ? id : 8, 0x3038 };
    if (!choose(s->display, filter, &config, 1, &count) || !count) return 0;
    /* Request low priority only when the driver provides it. */
    const int core[] = { 0x3098, 3, 0x30FB, 3, 0x30FD, 1,
                         strstr(ext, "EGL_IMG_context_priority") ? 0x3100 : 0x3038, 0x3103, 0x3038 };
    s->worker = create(s->display, config, s->parent, core);
    if (!s->worker) s->worker = create(s->display, config, s->parent, NULL);
    return s->worker != NULL;
}

static int shareGLX(Shared *s) {
    void *(*display)(void);
    int (*direct)(void *, void *);
    int (*query)(void *, void *, int, int *);
    void **(*choose)(void *, int, const int *, int *);
    int (*freeConfigs)(void *);
    void *(*create)(void *, void *, void *, int, const int *);
    GET(s->current, "glXGetCurrentContext");
    GET(display, "glXGetCurrentDisplay");
    GET(direct, "glXIsDirect");
    GET(query, "glXQueryContext");
    GET(choose, "glXChooseFBConfig");
    GET(s->glxBind, "glXMakeContextCurrent");
    GET(s->glxDestroy, "glXDestroyContext");
    GET(freeConfigs, "XFree");
    GET(s->glxProc, "glXGetProcAddressARB");
    GET(create, "glXCreateContextAttribsARB");
    s->parent = s->current();
    s->display = display();
    if (!s->parent || !s->display || !direct(s->display, s->parent)) return 0;
    int id = 0, screen = 0, count = 0;
    if (query(s->display, s->parent, 0x8013, &id) || query(s->display, s->parent, 0x800C, &screen)) return 0;
    const int filter[] = { 0x8013, id, 0 };
    void **configs = choose(s->display, screen, filter, &count);
    const int core[] = { 0x2091, 3, 0x2092, 3, 0x9126, 1, 0 };
    if (configs && count) s->worker = create(s->display, configs[0], s->parent, 1, core);
    if (configs) freeConfigs(configs);
    return s->worker != NULL;
}

static int share(Shared *s) {
    if (shareEGL(s)) return 1;
    memset(s, 0, sizeof *s);
    return shareGLX(s);
}

static int makeCurrent(Shared *s, void *context) {
    if (s->glxBind) return s->glxBind(s->display, 0, 0, context);
    if (context) {
        s->previousApi = s->queryApi();
        if (!s->bindApi(0x30A2)) return 0;
    }
    int ok = s->eglBind(s->display, NULL, NULL, context) != 0;
    if (!context || !ok) s->bindApi(s->previousApi);
    return ok;
}

static void release(Shared *s) {
    if (s->glxDestroy) s->glxDestroy(s->display, s->worker);
    else s->eglDestroy(s->display, s->worker);
}
#endif

enum {
    PACK = 0x88EB, PACK_BINDING = 0x88ED, READ_FBO = 0x8CA8, READ_BINDING = 0x8CAA,
    READ_BUFFER = 0x0C02, COMPLETE = 0x9117, SIGNALED = 0x911A, TIMEOUT = 0x911B, SATISFIED = 0x911C
};

static int prepare(Shared *s, int capacity) {
    GET(s->fence, "glFenceSync");
    GET(s->wait, "glClientWaitSync");
    GET(s->deleteSync, "glDeleteSync");
    GET(s->flush, "glFlush");
    GET(s->finish, "glFinish");
    if (!capacity) return 1;
    GET(s->error, "glGetError");
    GET(s->integer, "glGetIntegerv");
    GET(s->gen, "glGenBuffers");
    GET(s->deleteBuffers, "glDeleteBuffers");
    GET(s->bindBuffer, "glBindBuffer");
    GET(s->allocate, "glBufferData");
    GET(s->copy, "glGetBufferSubData");
    GET(s->bindFramebuffer, "glBindFramebuffer");
    GET(s->readBuffer, "glReadBuffer");
    GET(s->pixelStore, "glPixelStorei");
    GET(s->readPixels, "glReadPixels");
    int previous = 0;
    s->integer(PACK_BINDING, &previous);
    s->gen(1, &s->buffer);
    if (!s->buffer) return 0;
    s->bindBuffer(PACK, s->buffer);
    s->allocate(PACK, capacity, NULL, 0x88E1 /* GL_STREAM_READ */);
    s->bindBuffer(PACK, (unsigned)previous);
    s->capacity = capacity;
    return !s->error();
}
#undef GET

BtrcSharedGLHandle btrcSharedGLCreate(int capacity) {
    if (capacity < 0) return NULL;
    Shared *s = calloc(1, sizeof *s);
    if (s && (!share(s) || !prepare(s, capacity))) {
        btrcSharedGLDestroy(s);
        return NULL;
    }
    return s;
}

void btrcSharedGLDestroy(Shared *s) {
    if (!s) return;
    if (s->worker) {
        int rebound = !s->current() && makeCurrent(s, s->worker);
        if (rebound || s->current() == s->parent) {
            if (s->sync) s->deleteSync(s->sync);
            if (s->buffer) s->deleteBuffers(1, &s->buffer);
        }
        if (rebound) makeCurrent(s, NULL);
        release(s);
    }
    free(s);
}

int btrcSharedGLCurrent(Shared *s) { return s && s->current() == s->parent; }
int btrcSharedGLBind(Shared *s) { return s && !s->current() && makeCurrent(s, s->worker); }

int btrcSharedGLPublish(Shared *s) {
    if (!s || s->current() != s->worker) return 0;
    s->sync = s->fence(COMPLETE, 0);
    if (s->sync) s->flush();
    else s->finish(); /* Failure recovery stays on the worker. */
    return makeCurrent(s, NULL) && s->sync;
}

int btrcSharedGLPoll(Shared *s) {
    if (!btrcSharedGLCurrent(s) || !s->sync) return -1;
    unsigned status = s->wait(s->sync, 0, 0);
    if (status == TIMEOUT) return 0;
    s->deleteSync(s->sync);
    s->sync = NULL;
    return status == SIGNALED || status == SATISFIED ? 1 : -1;
}

int btrcSharedGLRead(Shared *s, unsigned framebuffer, unsigned source, int width, int height) {
    if (!btrcSharedGLCurrent(s) || s->sync || !s->buffer || width < 1 || height < 1 ||
        width > s->capacity / 4 / height) return 0;
    /* The read selector belongs to its framebuffer. Save it after binding
     * the source, then restore it before returning to the caller's FBO. */
    static const unsigned packs[] = {0x0D00, 0x0D01, 0x0D02, 0x806C, 0x0D04, 0x0D03, 0x806B, 0x0D05};
    int values[8] = {0}, buffer = 0, previous = 0, selector = 0;
    s->integer(PACK_BINDING, &buffer);
    s->integer(READ_BINDING, &previous);
    s->bindFramebuffer(READ_FBO, framebuffer);
    s->integer(READ_BUFFER, &selector);
    s->readBuffer(source);
    s->bindBuffer(PACK, s->buffer);
    for (int i = 0; i < 8; ++i) {
        s->integer(packs[i], &values[i]);
        s->pixelStore(packs[i], i == 7 ? 1 : 0);
    }
    s->readPixels(0, 0, width, height, 0x1908 /* RGBA */, 0x1401 /* UNSIGNED_BYTE */, NULL);
    for (int i = 0; i < 8; ++i) s->pixelStore(packs[i], values[i]);
    s->bindBuffer(PACK, (unsigned)buffer);
    s->readBuffer((unsigned)selector);
    s->bindFramebuffer(READ_FBO, (unsigned)previous);
    if (s->error()) return 0;
    s->length = width * height * 4;
    s->sync = s->fence(COMPLETE, 0);
    s->flush();
    return s->sync != NULL;
}

int btrcSharedGLCopy(Shared *s, unsigned char *bytes, int length) {
    if (!s || s->current() != s->worker || !bytes || s->length < 1 || length < s->length) return 0;
    int previous = 0;
    s->integer(PACK_BINDING, &previous);
    s->bindBuffer(PACK, s->buffer);
    s->copy(PACK, 0, s->length, bytes);
    s->bindBuffer(PACK, (unsigned)previous);
    return !s->error();
}
