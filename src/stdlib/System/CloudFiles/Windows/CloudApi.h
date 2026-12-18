/* btrc-native-justification: abi - MinGW ships no cfapi.h, so this declares the Cloud Files records and function table Win32.c loads from CldApi.dll at run time. */
#ifndef BTRC_CLOUD_API_H
#define BTRC_CLOUD_API_H

/* MinGW lacks cfapi.h. Keep the x64 and ARM64 ABI for the CldApi entry
 * points we use private. Only the active arms of sized unions are sent. */
#include "Session.h"
#include <stddef.h>
#include <stdint.h>
#include <wchar.h>

enum { CLOUD_PATH = 4096, CLOUD_IDENTITY = 4096 };
enum { CF_FETCH = 0, CF_CANCEL = 2, CF_CLOSED = 6, CF_DELETED = 10, CF_RENAMED = 12, CF_END = -1 };
enum { CF_PROCESS_INFO = 2, CF_FULL_PATH = 4, CF_BLOCK_SELF = 8, CF_CLOSE_DELETED = 1, CF_TRANSFER_DATA = 0 };
enum { CF_PARTIAL = 0, CF_ALWAYS_FULL = 3, CF_TRACK_FILE_LAST_WRITE = 256 };
enum { CF_DISABLE_POPULATION = 1, CF_MARK_IN_SYNC = 2, CF_IN_SYNC = 8, CF_PARTIAL_FILE = 16, CF_PARTIAL_DISK = 32 };
#define CF_FAILURE ((int32_t)0xc000cf12)     /* STATUS_CLOUD_FILE_UNSUCCESSFUL */
#define CF_INVALID ((int32_t)0x80070057)     /* E_INVALIDARG */
#define CF_UNAVAILABLE ((int32_t)0x80070032) /* ERROR_NOT_SUPPORTED */
#define CF_NO_MEMORY ((int32_t)0x8007000e)

typedef struct {
    int64_t value;
} CloudConnection;
typedef struct {
    uint32_t size, id;
    const wchar_t *image;
} CloudProcess;
typedef struct {
    uint32_t size;
    CloudConnection connection;
    void *context;
    const wchar_t *volumeGuid, *volumeDos;
    uint32_t serial;
    int64_t rootId;
    const void *rootIdentity;
    uint32_t rootBytes;
    int64_t fileId, fileSize;
    const void *identity;
    uint32_t identityBytes;
    const wchar_t *path;
    int64_t transfer;
    uint8_t priority;
    const void *correlation;
    const CloudProcess *process;
    int64_t request;
} CloudInfo;

typedef struct {
    uint32_t size;
    union {
        struct {
            uint32_t flags;
            int64_t offset, length;
        } range;
        struct {
            uint32_t flags;
            const wchar_t *source;
        } renamed;
        uint32_t flags;
    };
} CloudParameters;

typedef struct {
    int32_t type;
    void (*callback)(const CloudInfo *, const CloudParameters *);
} CloudCallback;
typedef struct {
    uint32_t size, type;
    CloudConnection connection;
    int64_t transfer;
    const void *correlation, *syncStatus;
    int64_t request;
} CloudOperation;
typedef struct {
    uint32_t size;
    struct {
        uint32_t flags;
        int32_t status;
        const void *buffer;
        int64_t offset, length;
    } data;
} CloudTransfer;
typedef struct {
    uint32_t size;
    const wchar_t *name, *version;
    const void *rootIdentity;
    uint32_t rootBytes;
    const void *fileIdentity;
    uint32_t fileBytes;
    uint32_t providerId[4];
} CloudRegistration;
typedef struct {
    uint32_t size;
    uint16_t hydration, hydrationModifier, population, populationModifier;
    uint32_t inSync, hardLink, placeholderManagement;
} CloudPolicies;
typedef struct {
    int64_t id;
    uint16_t hydration, hydrationModifier, population, populationModifier;
    uint32_t inSync, hardLink, status;
    wchar_t name[256], version[256];
    uint32_t length;
    unsigned char identity[65536];
} CloudRootInfo;
typedef struct {
    const wchar_t *path;
    int64_t created, accessed, written, changed;
    uint32_t attributes;
    int64_t fileSize;
    const void *identity;
    uint32_t identityBytes, flags;
    int32_t result;
    int64_t usn;
} CloudPlaceholder;

typedef struct {
    uint32_t pinState, inSync;
    int64_t fileId, rootId;
    uint32_t length;
    unsigned char identity[CLOUD_IDENTITY];
} CloudBasicInfo;

typedef struct {
    int32_t (*registerRoot)(const wchar_t *, const CloudRegistration *, const CloudPolicies *, uint32_t);
    int32_t (*connect)(const wchar_t *, const CloudCallback *, const void *, uint32_t, CloudConnection *);
    int32_t (*disconnect)(CloudConnection);
    int32_t (*execute)(const CloudOperation *, CloudTransfer *);
    int32_t (*create)(const wchar_t *, CloudPlaceholder *, uint32_t, uint32_t, uint32_t *);
    int32_t (*rootInfo)(void *, int32_t, void *, uint32_t, uint32_t *);
    int32_t (*placeholderInfo)(void *, int32_t, void *, uint32_t, uint32_t *);
    uint32_t (*state)(uint32_t, uint32_t);
} CloudApi;

_Static_assert(sizeof(void *) == 8 && offsetof(CloudInfo, request) == 144 && sizeof(CloudInfo) == 152,
               "CF_CALLBACK_INFO");
_Static_assert(offsetof(CloudParameters, range.offset) == 16, "CF_CALLBACK_PARAMETERS");
_Static_assert(sizeof(CloudOperation) == 48 && sizeof(CloudTransfer) == 40, "CF_OPERATION_INFO and TRANSFER_DATA");
_Static_assert(sizeof(CloudRegistration) == 72 && sizeof(CloudPolicies) == 24,
               "CF_SYNC_REGISTRATION and CF_SYNC_POLICIES");
_Static_assert(sizeof(CloudPlaceholder) == 88 && offsetof(CloudPlaceholder, fileSize) == 48,
               "CF_PLACEHOLDER_CREATE_INFO");
#ifdef _WIN32
_Static_assert(offsetof(CloudRootInfo, identity) == 1056, "CF_SYNC_ROOT_STANDARD_INFO");
#endif

static inline int cloudSameSnapshot(uint64_t actualId, uint64_t actualSize, long long actualTime, long long fileId,
                                    long long size, long long modifiedTicks) {
    return actualId == (uint64_t)fileId && actualSize == (uint64_t)size &&
           (!modifiedTicks || actualTime == modifiedTicks);
}

const CloudApi *cloudApi(void);
int cloudWide(const char *source, wchar_t *dest, int capacity);
int cloudUtf8(const wchar_t *source, char *dest, int capacity);
int cloudPrefix(const wchar_t *text, const wchar_t *prefix, size_t length);
int cloudRoot(const wchar_t *root, const char *identity, int length, const wchar_t *provider);
int cloudInspect(const wchar_t *path, BtrcCloudNote *note, char *identity);
struct CloudReader *cloudOpen(const wchar_t *path, long long fileId, long long size, long long modifiedTicks);
int cloudDirty(const wchar_t *root, const char *path, int *directory, long long *modifiedTicks);
int cloudCreate(const wchar_t *root, CloudPlaceholder *item);
int cloudSignalOpen(int pair[2]);
void cloudSignalClose(int pair[2]);
void cloudSignalSet(int pair[2], int ready);
#endif
