#include "Session.h"
#include "CloudApi.h"
#include <pthread.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>

/* Keep native wchar_t width and atomic token allocation at the ABI boundary. */
static int cloudUnit(const void *path, int index) { return (int)((const wchar_t *)path)[index]; }
static void cloudSeparator(void *path, int index) { ((wchar_t *)path)[index] = L'\\'; }
static _Atomic long long nextToken = 1;
static long long cloudToken(int reserve) {
    return reserve ? atomic_fetch_add(&nextToken, 1) : atomic_load(&nextToken);
}

struct CloudPending;
static int cloudSubmit(long long key, const struct CloudPending *request, const char *data, long long length);
static int cloudDisconnectRoot(long long key) {
    return cloudApi()->disconnect((CloudConnection){.value = key});
}

#include "CloudFilesPolicy.generated.h"

_Static_assert((int)CLOUD_PATH_LIMIT == (int)CLOUD_PATH, "Cloud callback path capacity");
_Static_assert((int)CLOUD_ID_LIMIT == (int)CLOUD_IDENTITY, "Cloud callback identity capacity");

struct BtrcCloudSession {
    pthread_mutex_t lock;
    wchar_t root[CLOUD_PATH];
    CloudConnection connection;
    CloudQueue queue;
};

static int cloudSubmit(long long key, const CloudPending *request, const char *data, long long length) {
    CloudOperation op = {.size = sizeof(op),
                         .type = CF_TRANSFER_DATA,
                         .connection = {.value = key},
                         .transfer = request->transfer,
                         .request = request->request};
    CloudTransfer transfer = {
        .size = sizeof(transfer),
        .data = {.status = data ? 0 : CF_FAILURE, .buffer = data, .offset = request->next, .length = length}};
    return cloudApi()->execute(&op, &transfer) >= 0;
}

static int rootPath(const char *path, wchar_t *root) {
    return cloudWide(path, root, CLOUD_PATH) && cloudRootPath(root);
}

static int relative(BtrcCloudHost host, const wchar_t *path, char *target) {
    /* NormalizedPath and SourcePath are absolute from the volume root. */
    const wchar_t *prefix = host->root + 2;
    size_t length = wcslen(prefix);
    if (!path || wcslen(path) <= length || path[length] != L'\\' || !cloudPrefix(path, prefix, length) ||
        !cloudUtf8(path + length + 1, target, CLOUD_PATH))
        return 0;
    return cloudRelative(target);
}

static void receive(const CloudInfo *info, const CloudParameters *params, int kind) {
    if (!info || info->size < offsetof(CloudInfo, priority) || !info->context || !params)
        return;
    if (params->size < 2 * sizeof(uint32_t) ||
        ((kind == FETCH || kind == CANCEL) && params->size < 2 * sizeof(uint32_t) + 2 * sizeof(int64_t)) ||
        (kind == RENAMED && params->size < sizeof(uint32_t) + sizeof(params->renamed)))
        return;
    BtrcCloudHost host = info->context;
    CloudEvent event = {0};
    event.kind = kind;
    event.flags = (int)params->flags;
    event.size = info->fileSize;
    event.fileId = info->fileId;
    event.transferKey = info->transfer;
    event.requestKey = info->size >= sizeof(*info) ? info->request : 0;
    event.pid = -1;
    if (info->size >= offsetof(CloudInfo, request) && info->process) {
        const CloudProcess *process = info->process;
        if (process->size >= offsetof(CloudProcess, image))
            event.pid = process->id;
        if (process->size >= sizeof(*process) && process->image && !cloudUtf8(process->image, event.image, CLOUD_PATH))
            event.image[0] = 0;
    }
    int valid = relative(host, info->path, event.path) && info->identityBytes <= CLOUD_IDENTITY &&
                (!info->identityBytes || info->identity);
    if (valid && info->identityBytes) {
        event.identityLength = (int)info->identityBytes;
        memcpy(event.identity, info->identity, info->identityBytes);
    }
    if (kind == RENAMED && !relative(host, params->renamed.source, event.previous))
        valid = 0;
    if (kind == CLOSED && (params->flags & CF_CLOSE_DELETED))
        event.kind = DELETED;
    if (kind == FETCH || kind == CANCEL) {
        event.offset = params->range.offset;
        event.length = params->range.length;
    }
    cloudReceive(&host->queue, info->connection.value, &event, valid);
}

static void fetch(const CloudInfo *i, const CloudParameters *p) { receive(i, p, FETCH); }
static void cancel(const CloudInfo *i, const CloudParameters *p) { receive(i, p, CANCEL); }
static void closed(const CloudInfo *i, const CloudParameters *p) { receive(i, p, CLOSED); }
static void renamed(const CloudInfo *i, const CloudParameters *p) { receive(i, p, RENAMED); }
static void deleted(const CloudInfo *i, const CloudParameters *p) { receive(i, p, DELETED); }
static const CloudCallback callbacks[] = {{CF_FETCH, fetch},     {CF_CANCEL, cancel},   {CF_CLOSED, closed},
                                          {CF_RENAMED, renamed}, {CF_DELETED, deleted}, {CF_END, NULL}};

int btrcCloudSupported(void) { return cloudApi() != NULL; }
int btrcCloudRegister(const char *root, const char *provider, const char *version, const char *identity, int length) {
    wchar_t path[CLOUD_PATH], name[256], release[256];
    if (!btrcCloudSupported())
        return CF_UNAVAILABLE;
    if (!cloudRootIdentity(identity, length) || !rootPath(root, path) || !cloudWide(provider, name, 256) ||
        !cloudWide(version, release, 256) || !*name || !*release)
        return CF_INVALID;
    int status = cloudRoot(path, identity, length, name);
    if (status != 1)
        return status;
    CloudRegistration registration = {.size = sizeof(registration),
                                      .name = name,
                                      .version = release,
                                      .rootIdentity = identity,
                                      .rootBytes = (uint32_t)length};
    CloudPolicies policies = {.size = sizeof(policies),
                              .hydration = CF_PARTIAL,
                              .population = CF_ALWAYS_FULL,
                              .inSync = CF_TRACK_FILE_LAST_WRITE};
    return cloudApi()->registerRoot(path, &registration, &policies, 0);
}

BtrcCloudHost btrcCloudConnect(const char *root, const char *identity, int length, int *status) {
    wchar_t path[CLOUD_PATH];
    *status = CF_UNAVAILABLE;
    if (!btrcCloudSupported())
        return NULL;
    *status = CF_INVALID;
    if (!cloudRootIdentity(identity, length) || !rootPath(root, path))
        return NULL;
    *status = cloudRoot(path, identity, length, NULL);
    if (*status)
        return NULL;
    *status = CF_NO_MEMORY;
    BtrcCloudHost host = calloc(1, sizeof(*host));
    if (!host)
        return NULL;
    wcscpy(host->root, path);
    if (pthread_mutex_init(&host->lock, NULL)) {
        free(host);
        return NULL;
    }
    host->queue.lock = &host->lock;
    if (!cloudSignalOpen(host->queue.signal)) {
        pthread_mutex_destroy(&host->lock);
        free(host);
        return NULL;
    }
    *status =
        cloudApi()->connect(path, callbacks, host, CF_PROCESS_INFO | CF_FULL_PATH | CF_BLOCK_SELF, &host->connection);
    if (*status < 0) {
        btrcCloudRelease(host);
        return NULL;
    }
    host->queue.connected = 1;
    return host;
}

int btrcCloudHandle(BtrcCloudHost host) { return host->queue.connected ? host->queue.signal[0] : -1; }
int btrcCloudCreate(BtrcCloudHost host, const char *path, const char *identity, int length, long long size,
                    long long modifiedSeconds, int directory) {
    wchar_t relativePath[CLOUD_PATH];
    long long stamp = cloudPlaceholderTime(identity, length, size, modifiedSeconds, directory);
    if (!host->queue.connected || stamp < 0 || !cloudWide(path, relativePath, CLOUD_PATH) ||
        !cloudValidPath(relativePath, 0))
        return CF_INVALID;
    CloudPlaceholder item = {.path = relativePath,
                             .created = stamp,
                             .written = stamp,
                             .accessed = stamp,
                             .changed = stamp,
                             .attributes = directory ? 0x10 : 0x80,
                             .fileSize = size,
                             .identity = identity,
                             .identityBytes = (uint32_t)length,
                             .flags = CF_MARK_IN_SYNC | (directory ? CF_DISABLE_POPULATION : 0)};
    return cloudCreate(host->root, &item);
}

static int resolve(BtrcCloudHost host, const char *path, wchar_t *full) {
    size_t n = wcslen(host->root);
    if (!host->queue.connected || n + 2 >= CLOUD_PATH)
        return 0;
    wcscpy(full, host->root);
    full[n++] = L'\\';
    return cloudWide(path, full + n, CLOUD_PATH - (int)n) && cloudValidPath(full, (int)n);
}

int btrcCloudInspect(BtrcCloudHost host, const char *path, BtrcCloudNote *note) {
    wchar_t full[CLOUD_PATH];
    if (!resolve(host, path, full))
        return 0;
    *note = (BtrcCloudNote){.kind = CLOSED,
                            .pid = -1,
                            .path = path,
                            .identity = host->queue.current.identity,
                            .previousPath = "",
                            .processPath = ""};
    return cloudInspect(full, note, host->queue.current.identity);
}

BtrcCloudSource btrcCloudOpenDirty(BtrcCloudHost host, const char *path, long long fileId, long long size,
                                   long long modifiedTicks) {
    wchar_t full[CLOUD_PATH];
    if (!fileId || size < 0 || !resolve(host, path, full))
        return NULL;
    return cloudOpen(full, fileId, size, modifiedTicks);
}

int btrcCloudNext(BtrcCloudHost host, BtrcCloudNote *note) {
    if (!host->queue.connected || !cloudNext(&host->queue))
        return 0;
    CloudEvent *event = &host->queue.current;
    *note = (BtrcCloudNote){.kind = event->kind, .flags = event->flags, .pid = event->pid,
                            .fileId = event->fileId, .size = event->size, .token = event->token,
                            .transferKey = event->transferKey, .requestKey = event->requestKey,
                            .offset = event->offset, .length = event->length, .identityLength = event->identityLength,
                            .path = event->path, .previousPath = event->previous,
                            .processPath = event->image, .identity = event->identity};
    if (note->kind == CLOSED || note->kind == RENAMED)
        note->dirty = cloudDirty(host->root, note->path, &note->directory, &note->modifiedTicks);
    return 1;
}

int btrcCloudTransfer(BtrcCloudHost host, long long token, long long offset, const char *data, int length) {
    return cloudTransfer(&host->queue, host->connection.value, token, offset, data, length);
}

int btrcCloudComplete(BtrcCloudHost host, long long token, int status) {
    return cloudComplete(&host->queue, host->connection.value, token, status);
}

int btrcCloudDisconnect(BtrcCloudHost host) {
    return cloudDisconnect(&host->queue, host->connection.value);
}

void btrcCloudRelease(BtrcCloudHost host) {
    /* On failure Windows can still call this context. Explicit disconnect
     * preserves ownership for retry. Never free a registered callback target. */
    if (!host || btrcCloudDisconnect(host))
        return;
    cloudSignalClose(host->queue.signal);
    pthread_mutex_destroy(&host->lock);
    free(host);
}
