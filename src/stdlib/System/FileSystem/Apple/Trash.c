#include "../Trash.h"
#include <dlfcn.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>

/* Use the precise Objective-C calling convention for each message. */
typedef struct {
    void *foundation;
    void *objc;
    void *pool;
    void *stringClass;
    void *urlClass;
    void *managerClass;
    void *(*push)(void);
    void (*pop)(void *);
    void *(*getClass)(const char *);
    void *(*selector)(const char *);
    void *(*send)(void *, void *);
    void *(*sendString)(void *, void *, const char *);
    void *(*sendObject)(void *, void *, void *);
    unsigned char (*trash)(void *, void *, void *, void **, void **);
    const char *(*text)(void *, void *);
} FoundationRuntime;

static int foundationBind(void *runtime) {
    FoundationRuntime *r = runtime;
    r->foundation = dlopen("/System/Library/Frameworks/Foundation.framework/Foundation", RTLD_LAZY | RTLD_LOCAL);
    r->objc = dlopen("/usr/lib/libobjc.A.dylib", RTLD_LAZY | RTLD_LOCAL);
    if (!r->foundation || !r->objc) return 1;

    void *push = dlsym(r->objc, "objc_autoreleasePoolPush");
    void *pop = dlsym(r->objc, "objc_autoreleasePoolPop");
    void *getClass = dlsym(r->objc, "objc_getClass");
    void *selector = dlsym(r->objc, "sel_registerName");
    void *send = dlsym(r->objc, "objc_msgSend");
    if (!push || !pop || !getClass || !selector || !send) return 2;
    memcpy(&r->push, &push, sizeof(r->push));
    memcpy(&r->pop, &pop, sizeof(r->pop));
    memcpy(&r->getClass, &getClass, sizeof(r->getClass));
    memcpy(&r->selector, &selector, sizeof(r->selector));
    memcpy(&r->send, &send, sizeof(r->send));
    memcpy(&r->sendString, &send, sizeof(r->sendString));
    memcpy(&r->sendObject, &send, sizeof(r->sendObject));
    memcpy(&r->trash, &send, sizeof(r->trash));
    memcpy(&r->text, &send, sizeof(r->text));
    r->pool = r->push();
    r->stringClass = r->getClass("NSString");
    r->urlClass = r->getClass("NSURL");
    r->managerClass = r->getClass("NSFileManager");
    return r->stringClass && r->urlClass && r->managerClass ? 0 : 3;
}

static void *foundationName(void *runtime, const char *path) {
    FoundationRuntime *r = runtime;
    return r->sendString(r->stringClass, r->selector("stringWithUTF8String:"), path);
}

static void *foundationUrl(void *runtime, void *name) {
    FoundationRuntime *r = runtime;
    return r->sendObject(r->urlClass, r->selector("fileURLWithPath:"), name);
}

static void *foundationManager(void *runtime) {
    FoundationRuntime *r = runtime;
    return r->send(r->managerClass, r->selector("defaultManager"));
}

static bool foundationRecycle(void *runtime, void *manager, void *url, void **destination, void **error) {
    FoundationRuntime *r = runtime;
    return r->trash(manager, r->selector("trashItemAtURL:resultingItemURL:error:"), url, destination, error) != 0;
}

static const char *foundationPath(void *runtime, void *destination) {
    FoundationRuntime *r = runtime;
    return r->text(destination, r->selector("fileSystemRepresentation"));
}

static const char *foundationError(void *runtime, void *error) {
    FoundationRuntime *r = runtime;
    void *description = r->send(error, r->selector("localizedDescription"));
    return description ? r->text(description, r->selector("UTF8String")) : NULL;
}

#include "FoundationTrashPolicy.generated.h"

BtrcTrashResult btrcMoveToTrash(const char *path) {
    BtrcTrashResult result = calloc(1, sizeof(*result));
    if (!result) return NULL;
    FoundationRuntime runtime = {0};
    result->fallback = foundationMove(&runtime, path, &result->destination, &result->message);
    if (runtime.pop) runtime.pop(runtime.pool);
    if (runtime.objc) dlclose(runtime.objc);
    if (runtime.foundation) dlclose(runtime.foundation);
    return result;
}
