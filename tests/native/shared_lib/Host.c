/* A foreign process that loads two btrc shared libraries at run time, the way
 * a Vulkan loader loads a driver: FakeIcd.btrc and Twin.btrc, which declare
 * the same internal names. It calls the exports through dlsym or
 * GetProcAddress, from its main thread and from threads of its own, and
 * checks that the libraries' internal functions are not visible.
 *
 * usage: Host <FakeIcd library> <Twin library>
 * Prints "PASS" and exits 0, or names the first failed check and exits 1. */

#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef void (*VoidFunction)(void);

#if defined(_WIN32)
#include <windows.h>
typedef HMODULE Library;
static Library library_open(const char* path) { return LoadLibraryA(path); }
static VoidFunction lookup(Library library, const char* name) { return (VoidFunction)GetProcAddress(library, name); }
static void library_close(Library library) { FreeLibrary(library); }
typedef HANDLE Thread;
#define THREAD_BODY(name) static DWORD WINAPI name(void* argument)
#define THREAD_RESULT 0
static int thread_start(Thread* thread, LPTHREAD_START_ROUTINE body, void* argument) {
    *thread = CreateThread(NULL, 0, body, argument, 0, NULL);
    return *thread != NULL;
}
static void thread_join(Thread thread) {
    WaitForSingleObject(thread, INFINITE);
    CloseHandle(thread);
}
#else
#include <dlfcn.h>
#include <pthread.h>
typedef void* Library;
static Library library_open(const char* path) { return dlopen(path, RTLD_NOW | RTLD_LOCAL); }
/* dlsym returns an object pointer; C11 has no conversion to a function
 * pointer, so the bits are copied. */
static VoidFunction lookup(Library library, const char* name) {
    void* address = dlsym(library, name);
    VoidFunction function = NULL;
    if (address != NULL) {
        memcpy(&function, &address, sizeof function);
    }
    return function;
}
static void library_close(Library library) { dlclose(library); }
typedef pthread_t Thread;
#define THREAD_BODY(name) static void* name(void* argument)
#define THREAD_RESULT NULL
static int thread_start(Thread* thread, void* (*body)(void*), void* argument) {
    return pthread_create(thread, NULL, body, argument) == 0;
}
static void thread_join(Thread thread) { pthread_join(thread, NULL); }
#endif

typedef int (*Negotiate)(uint32_t*);
typedef VoidFunction (*GetInstanceProcAddr)(void*, const char*);
typedef int (*CreateInstance)(const void*, const void*, void**);
typedef void (*DestroyInstance)(void*, const void*);
typedef int (*EnumerateInstanceVersion)(uint32_t*);
typedef int (*IntOfVoid)(void);
typedef int (*IntOfInt)(int);
typedef int (*IntOfText)(const char*);
typedef const char* (*TextOfVoid)(void);

enum { THREADS = 4, CALLS = 2000 };

static int failures = 0;

static void check(int passed, const char* what) {
    if (!passed && failures++ == 0) {
        printf("FAIL: %s\n", what);
    }
}

static IntOfText count_words;

THREAD_BODY(count_on_own_thread) {
    int* mismatches = (int*)argument;
    for (int call = 0; call < CALLS; call++) {
        if (count_words(" a foreign  thread calls btrc ") != 5) {
            (*mismatches)++;
        }
    }
    return THREAD_RESULT;
}

int main(int argc, char** argv) {
    if (argc != 3) {
        fprintf(stderr, "usage: %s <FakeIcd library> <Twin library>\n", argv[0]);
        return 2;
    }
    Library icd = library_open(argv[1]);
    Library twin = library_open(argv[2]);
    check(icd != NULL && twin != NULL, "both libraries load");
    if (icd == NULL || twin == NULL) {
        return 1;
    }

    Negotiate negotiate = (Negotiate)lookup(icd, "vk_icdNegotiateLoaderICDInterfaceVersion");
    GetInstanceProcAddr get_proc = (GetInstanceProcAddr)lookup(icd, "vk_icdGetInstanceProcAddr");
    IntOfVoid state = (IntOfVoid)lookup(icd, "fake_icd_state");
    TextOfVoid icd_label = (TextOfVoid)lookup(icd, "fake_icd_label");
    count_words = (IntOfText)lookup(icd, "fake_icd_count_words");
    IntOfInt twin_bump = (IntOfInt)lookup(twin, "twin_bump");
    TextOfVoid twin_label = (TextOfVoid)lookup(twin, "twin_label");
    check(negotiate && get_proc && state && icd_label && count_words, "the ICD exports its entry points");
    check(twin_bump && twin_label, "the twin exports its functions");
    if (failures) {
        return 1;
    }

    /* Nothing but the exports is visible: not the functions behind them, not
     * the internal helpers, not the runtime. */
    const char* hidden[] = {"negotiateInterfaceVersion", "getInstanceProcAddr", "commandIndex",
                            "fakeCreateInstance",        "countWords",          "Driver_lookups",
                            "main",                      "__btrc_tls"};
    for (size_t index = 0; index < sizeof hidden / sizeof hidden[0]; index++) {
        check(lookup(icd, hidden[index]) == NULL, hidden[index]);
        check(lookup(twin, hidden[index]) == NULL, hidden[index]);
    }

    /* The loader's handshake, then the commands it looks up by name. */
    uint32_t version = 9;
    check(negotiate(&version) == 0 && version == 7, "negotiation caps the interface version at 7");
    check(get_proc(NULL, "vkNotACommand") == NULL, "an unknown command has no address");
    CreateInstance create = (CreateInstance)get_proc(NULL, "vkCreateInstance");
    DestroyInstance destroy = (DestroyInstance)get_proc(NULL, "vkDestroyInstance");
    EnumerateInstanceVersion enumerate = (EnumerateInstanceVersion)get_proc(NULL, "vkEnumerateInstanceVersion");
    check(create && destroy && enumerate, "the ICD resolves its commands");
    if (failures) {
        return 1;
    }
    void* first = NULL;
    void* second = NULL;
    uint32_t api = 0;
    check(create(NULL, NULL, &first) == 0 && create(NULL, NULL, &second) == 0 && first != second,
          "vkCreateInstance makes distinct instances");
    check(enumerate(&api) == 0 && api == ((1u << 22) | (3u << 12)), "vkEnumerateInstanceVersion reports 1.3");
    destroy(second, NULL);
    /* 4 lookups, 1 live instance, interface version 7. */
    check(state() == 417, "the ICD's statics count lookups and instances");

    /* Same internal names, separate state. */
    check(strcmp(icd_label(), "fake-icd") == 0 && strcmp(twin_label(), "twin") == 0, "each library keeps its label");
    check(twin_bump(3) == 3 && twin_bump(4) == 7, "the twin keeps its own Driver.lookups");
    check(state() == 417, "the twin does not touch the ICD's Driver.lookups");

    /* Runtime work on the main thread, then on threads the host owns. */
    check(count_words("one two  three") == 3, "strings and vectors work on the host's main thread");
    Thread threads[THREADS];
    int mismatches[THREADS] = {0};
    for (int index = 0; index < THREADS; index++) {
        check(thread_start(&threads[index], count_on_own_thread, &mismatches[index]), "a host thread starts");
    }
    for (int index = 0; index < THREADS; index++) {
        thread_join(threads[index]);
        check(mismatches[index] == 0, "strings and vectors work on the host's own threads");
    }

    library_close(twin);
    library_close(icd);
    if (failures) {
        return 1;
    }
    printf("PASS\n");
    return 0;
}
