/* btrc-native-justification: abi — resolves GL, EGL, GLX or CGL entry points from the caller's current GL implementation at run time. */
/* Interoperate with a current desktop GL context without loading a second
 * GL implementation or requiring GL headers in the application. */
#include "SharedGL.h"
#include <stdlib.h>
#include <string.h>
#include <stddef.h>
#include <stdbool.h>
#include <dlfcn.h>

typedef void (*Procedure)(void);
/* The live handle holds only the entry points used after setup. */
typedef struct SharedCalls {
    void *(*current)(void);
    int (*bind)(void *);
    int (*destroy)(void *);
    unsigned (*bindApi)(unsigned);
    unsigned (*queryApi)(void);
    unsigned (*eglBind)(void *, void *, void *, void *);
    unsigned (*eglDestroy)(void *, void *);
    int (*glxBind)(void *, unsigned long, unsigned long, void *);
    void (*glxDestroy)(void *, void *);
    Procedure (*eglProc)(const char *);
    Procedure (*glxProc)(const unsigned char *);
    void *(*fence)(unsigned, unsigned);
    unsigned (*wait)(void *, unsigned, unsigned long long);
    void (*deleteSync)(void *);
    void (*flush)(void);
    void (*finish)(void);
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
} SharedCalls;

struct SharedSetup {
    void *(*format)(void *);
    int (*createCGL)(void *, void *, void **);
    void *(*display)(void);
    unsigned (*queryEGL)(void *, void *, int, int *);
    unsigned (*chooseEGL)(void *, const int *, void **, int, int *);
    void *(*createEGL)(void *, void *, void *, const int *);
    const char *(*extensions)(void *, int);
    int (*direct)(void *, void *);
    int (*queryGLX)(void *, void *, int, int *);
    void **(*chooseGLX)(void *, int, const int *, int *);
    int (*freeConfigs)(void *);
    void *(*createGLX)(void *, void *, void *, int, const int *);
};

static BtrcSharedGLHandle sharedAllocate(void);
static SharedCalls* sharedCalls(BtrcSharedGLHandle owner);
static bool sharedConfigure(BtrcSharedGLHandle owner);

static Procedure symbol(SharedCalls *s, const char *name) {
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

static bool sharedLoadCGL(BtrcSharedGLHandle owner, struct SharedSetup* setup) {
    SharedCalls* s = sharedCalls(owner);
    GET(s->current, "CGLGetCurrentContext");
    GET(s->bind, "CGLSetCurrentContext");
    GET(s->destroy, "CGLDestroyContext");
    GET(setup->format, "CGLGetPixelFormat");
    GET(setup->createCGL, "CGLCreateContext");
    return true;
}

static bool sharedLoadEGL(BtrcSharedGLHandle owner, struct SharedSetup* setup) {
    SharedCalls* s = sharedCalls(owner);
    GET(s->current, "eglGetCurrentContext");
    GET(setup->display, "eglGetCurrentDisplay");
    GET(setup->queryEGL, "eglQueryContext");
    GET(setup->chooseEGL, "eglChooseConfig");
    GET(setup->createEGL, "eglCreateContext");
    GET(s->queryApi, "eglQueryAPI");
    GET(s->bindApi, "eglBindAPI");
    GET(s->eglBind, "eglMakeCurrent");
    GET(s->eglDestroy, "eglDestroyContext");
    GET(setup->extensions, "eglQueryString");
    GET(s->eglProc, "eglGetProcAddress");
    return true;
}

static bool sharedLoadGLX(BtrcSharedGLHandle owner, struct SharedSetup* setup) {
    SharedCalls* s = sharedCalls(owner);
    memset(s, 0, sizeof *s); /* Discard a partial EGL resolution. */
    GET(s->current, "glXGetCurrentContext");
    GET(setup->display, "glXGetCurrentDisplay");
    GET(setup->direct, "glXIsDirect");
    GET(setup->queryGLX, "glXQueryContext");
    GET(setup->chooseGLX, "glXChooseFBConfig");
    GET(s->glxBind, "glXMakeContextCurrent");
    GET(s->glxDestroy, "glXDestroyContext");
    GET(setup->freeConfigs, "XFree");
    GET(s->glxProc, "glXGetProcAddressARB");
    GET(setup->createGLX, "glXCreateContextAttribsARB");
    return true;
}

static bool sharedLoadSync(BtrcSharedGLHandle owner) {
    SharedCalls* s = sharedCalls(owner);
    GET(s->fence, "glFenceSync");
    GET(s->wait, "glClientWaitSync");
    GET(s->deleteSync, "glDeleteSync");
    GET(s->flush, "glFlush");
    GET(s->finish, "glFinish");
    return true;
}

static bool sharedLoadPixels(BtrcSharedGLHandle owner) {
    SharedCalls* s = sharedCalls(owner);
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
    return true;
}

#undef GET

/* Adapters for the platform's typed function pointers. */
#define sharedCurrent(s) sharedCalls(s)->current()
#define sharedDisplay(c) (c)->display()
#define sharedPixelFormat(c, p) (c)->format(p)
#define sharedCreateCGL(c, f, p, w) (c)->createCGL(f, p, w)
#define sharedBindCGL(s, ctx) sharedCalls(s)->bind(ctx)
#define sharedDestroyCGL(s) sharedCalls(s)->destroy((s)->worker)
#define sharedQueryApi(s) sharedCalls(s)->queryApi()
#define sharedBindApi(s, api) sharedCalls(s)->bindApi(api)
#define sharedExtensions(c, d) (c)->extensions(d, 0x3055)
#define sharedQueryEGL(c, d, p, a, v) (c)->queryEGL(d, p, a, v)
#define sharedChooseEGL(c, d, f, cfg, n) (c)->chooseEGL(d, f, cfg, 1, n)
#define sharedCreateEGL(c, d, cfg, p, a) (c)->createEGL(d, cfg, p, a)
#define sharedBindEGL(s, ctx) sharedCalls(s)->eglBind((s)->display, NULL, NULL, ctx)
#define sharedDestroyEGL(s) sharedCalls(s)->eglDestroy((s)->display, (s)->worker)
#define sharedDirect(c, d, p) (c)->direct(d, p)
#define sharedQueryGLX(c, d, p, a, v) (c)->queryGLX(d, p, a, v)
#define sharedChooseGLX(c, d, screen, f, n) (c)->chooseGLX(d, screen, f, n)
#define sharedCreateGLX(c, d, cfg, p, a) (c)->createGLX(d, cfg, p, 1, a)
#define sharedFreeConfigs(c, cfg) (c)->freeConfigs(cfg)
#define sharedBindGLX(s, ctx) sharedCalls(s)->glxBind((s)->display, 0, 0, ctx)
#define sharedDestroyGLX(s) sharedCalls(s)->glxDestroy((s)->display, (s)->worker)
#define sharedFence(s, condition) sharedCalls(s)->fence(condition, 0)
#define sharedWait(s, sync) sharedCalls(s)->wait(sync, 0, 0)
#define sharedDeleteSync(s, sync) sharedCalls(s)->deleteSync(sync)
#define sharedFlush(s) sharedCalls(s)->flush()
#define sharedFinish(s) sharedCalls(s)->finish()
#define sharedError(s) sharedCalls(s)->error()
#define sharedInteger(s, key, value) sharedCalls(s)->integer(key, value)
#define sharedGenBuffer(s, buffer) sharedCalls(s)->gen(1, buffer)
#define sharedDeleteBuffer(s, buffer) sharedCalls(s)->deleteBuffers(1, buffer)
#define sharedBindBuffer(s, target, buffer) sharedCalls(s)->bindBuffer(target, buffer)
#define sharedBufferData(s, target, size, usage) sharedCalls(s)->allocate(target, size, NULL, usage)
#define sharedCopyBuffer(s, target, size, bytes) sharedCalls(s)->copy(target, 0, size, bytes)
#define sharedBindFramebuffer(s, target, fb) sharedCalls(s)->bindFramebuffer(target, fb)
#define sharedReadBuffer(s, source) sharedCalls(s)->readBuffer(source)
#define sharedPixelStore(s, key, value) sharedCalls(s)->pixelStore(key, value)
#define sharedReadPixels(s, w, h) sharedCalls(s)->readPixels(0, 0, w, h, 0x1908, 0x1401, NULL)
#include "SharedGLPolicy.generated.h"

/* The state and GL dispatch table share a single allocation. */
typedef struct SharedStorage {
    BtrcSharedGL owner;
    SharedCalls calls;
} SharedStorage;

static BtrcSharedGLHandle sharedAllocate(void) {
    SharedStorage* storage = calloc(1, sizeof *storage);
    return storage == NULL ? NULL : &storage->owner;
}

static SharedCalls* sharedCalls(BtrcSharedGLHandle owner) {
    return &((SharedStorage*)owner)->calls;
}

static bool sharedConfigure(BtrcSharedGLHandle owner) {
    SharedSetup setup;
#if defined(__APPLE__)
    return sharedAttach(owner, &setup, true);
#else
    return sharedAttach(owner, &setup, false);
#endif
}
