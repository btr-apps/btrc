#include "Session.h"
#include "CloudApi.h"
#include <pthread.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>

enum { FETCH = 1, CANCEL, CLOSED, RENAMED, DELETED, RESCAN, CAPACITY = 64 };
typedef struct {
    BtrcCloudNote note;
    char path[CLOUD_PATH], previous[CLOUD_PATH], image[CLOUD_PATH], identity[CLOUD_IDENTITY];
} Event;
typedef struct {
    long long token, transfer, request, next, end, size;
} Pending;
struct BtrcCloudSession {
    pthread_mutex_t lock;
    wchar_t root[CLOUD_PATH];
    CloudConnection connection;
    int signal[2], connected, closing, head, count, rescan;
    Event queue[CAPACITY], current;
    Pending active[CAPACITY];
};
static _Atomic long long nextToken = 1;

static int execute(CloudConnection connection, Pending request, const char *data, long long length) {
    CloudOperation op = {.size = sizeof(op),
                         .type = CF_TRANSFER_DATA,
                         .connection = connection,
                         .transfer = request.transfer,
                         .request = request.request};
    CloudTransfer transfer = {
        .size = sizeof(transfer),
        .data = {.status = data ? 0 : CF_FAILURE, .buffer = data, .offset = request.next, .length = length}};
    return cloudApi()->execute(&op, &transfer) >= 0;
}

static int validPath(wchar_t *path) {
    wchar_t *component = path;
    for (wchar_t *p = path;; ++p) {
        if (*p == L'/')
            *p = L'\\';
        if (!*p || *p == L'\\') {
            if (p == component || p[-1] == L'.' || p[-1] == L' ')
                return 0;
            if (!*p)
                return 1;
            component = p + 1;
        } else if (*p < 32 || wcschr(L":*?\"<>|", *p))
            return 0;
    }
}

static int rootPath(const char *path, wchar_t *root) {
    if (!cloudWide(path, root, CLOUD_PATH))
        return 0;
    if (!((root[0] >= L'A' && root[0] <= L'Z') || (root[0] >= L'a' && root[0] <= L'z')) || root[1] != L':' ||
        (root[2] != L'\\' && root[2] != L'/'))
        return 0;
    root[2] = L'\\';
    return validPath(root + 3);
}

static int relative(BtrcCloudHost host, const wchar_t *path, char *target) {
    /* NormalizedPath and SourcePath are absolute from the volume root. */
    const wchar_t *prefix = host->root + 2;
    size_t length = wcslen(prefix);
    if (!path || wcslen(path) <= length || path[length] != L'\\' || !cloudPrefix(path, prefix, length) ||
        !cloudUtf8(path + length + 1, target, CLOUD_PATH))
        return 0;
    for (char *p = target; *p; ++p)
        if (*p == '\\')
            *p = '/';
    return *target != 0;
}

static Pending *find(BtrcCloudHost host, long long token) {
    for (int i = 0; i < CAPACITY; ++i)
        if (host->active[i].token == token)
            return &host->active[i];
    return NULL;
}

/* The signal stays readable until the consumer drains the queue. */
static void push(BtrcCloudHost host, const Event *event) {
    if (!host->count && !host->rescan)
        cloudSignalSet(host->signal, 1);
    if (!event || host->count == CAPACITY)
        host->rescan = 1;
    else
        host->queue[(host->head + host->count++) % CAPACITY] = *event;
}

/* Transfers are page aligned except for the final page at EOF. */
static Pending pages(Pending part) {
    part.next &= ~4095LL;
    if (part.end >= part.size || part.end > INT64_MAX - 4095)
        part.end = part.size;
    else {
        part.end = (part.end + 4095) & ~4095LL;
        if (part.end > part.size)
            part.end = part.size;
    }
    return part;
}

static int enqueue(BtrcCloudHost host, Event *event, Pending part) {
    Pending *slot = find(host, 0);
    if (!slot || host->count == CAPACITY)
        return 0;
    part.token = atomic_fetch_add(&nextToken, 1);
    *slot = part;
    event->note.kind = FETCH;
    event->note.token = part.token;
    event->note.offset = part.next;
    event->note.length = part.end - part.next;
    push(host, event);
    return 1;
}

static void receive(const CloudInfo *info, const CloudParameters *params, int kind) {
    if (!info || info->size < offsetof(CloudInfo, priority) || !info->context || !params)
        return;
    if (params->size < 2 * sizeof(uint32_t) ||
        ((kind == FETCH || kind == CANCEL) && params->size < 2 * sizeof(uint32_t) + 2 * sizeof(int64_t)) ||
        (kind == RENAMED && params->size < sizeof(uint32_t) + sizeof(params->renamed)))
        return;
    BtrcCloudHost host = info->context;
    Event event = {0};
    BtrcCloudNote *note = &event.note;
    note->kind = kind;
    note->flags = (int)params->flags;
    note->size = info->fileSize;
    note->fileId = info->fileId;
    note->transferKey = info->transfer;
    note->requestKey = info->size >= sizeof(*info) ? info->request : 0;
    note->pid = -1;
    if (info->size >= offsetof(CloudInfo, request) && info->process) {
        const CloudProcess *process = info->process;
        if (process->size >= offsetof(CloudProcess, image))
            note->pid = process->id;
        if (process->size >= sizeof(*process) && process->image && !cloudUtf8(process->image, event.image, CLOUD_PATH))
            event.image[0] = 0;
    }
    int valid = relative(host, info->path, event.path) && info->identityBytes <= CLOUD_IDENTITY &&
                (!info->identityBytes || info->identity);
    if (valid && info->identityBytes) {
        note->identityLength = (int)info->identityBytes;
        memcpy(event.identity, info->identity, info->identityBytes);
    }
    if (kind == RENAMED && !relative(host, params->renamed.source, event.previous))
        valid = 0;
    if (kind == CLOSED && (params->flags & CF_CLOSE_DELETED))
        note->kind = DELETED;
    if (kind == FETCH || kind == CANCEL) {
        note->offset = params->range.offset;
        note->length = params->range.length;
        if (note->offset < 0)
            return;
        if (note->length == -1 && note->size > note->offset)
            note->length = note->size - note->offset;
        if (note->length <= 0 || note->offset > INT64_MAX - note->length)
            return;
    }
    Pending part = {0, note->transferKey, note->requestKey, note->offset, note->offset + note->length, note->size};
    Pending failed[CAPACITY * 2];
    int failures = 0;

    pthread_mutex_lock(&host->lock);
    if (kind == FETCH) {
        part = pages(part);
        if (host->closing || !valid || part.end <= part.next || !enqueue(host, &event, part)) {
            if (part.end <= part.next)
                part.end = note->offset + note->length;
            failed[failures++] = part;
        }
    } else if (!host->closing) {
        push(host, valid ? &event : NULL);
        if (kind == CANCEL) {
            /* A cancellation can cover the middle of a request. Retire the
             * original token before issuing fresh work for either edge. */
            long long frontier = atomic_load(&nextToken);
            event.note.flags = 0;
            for (int i = 0; i < CAPACITY; ++i) {
                Pending old = host->active[i];
                if (!old.token || old.token >= frontier || old.transfer != part.transfer ||
                    old.request != part.request || old.next >= part.end || old.end <= part.next)
                    continue;
                host->active[i].token = 0;
                Pending edges[] = {{0, old.transfer, old.request, old.next, part.next, old.size},
                                   {0, old.transfer, old.request, part.end, old.end, old.size}};
                for (int j = 0; j < 2; ++j) {
                    if (edges[j].next >= edges[j].end)
                        continue;
                    edges[j] = pages(edges[j]);
                    if (j && edges[0].end > old.next && edges[j].next < edges[0].end) {
                        edges[j].next = edges[0].end;
                        if (edges[j].next >= edges[j].end)
                            continue;
                    }
                    if (!valid || !enqueue(host, &event, edges[j]))
                        failed[failures++] = edges[j];
                }
            }
        }
    }
    pthread_mutex_unlock(&host->lock);
    /* CfExecute may reenter the provider. Never call it with the queue locked. */
    for (int i = 0; i < failures; ++i)
        execute(info->connection, failed[i], NULL, failed[i].end - failed[i].next);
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
    if (!identity || length < 1 || length > 65536 || !rootPath(root, path) || !cloudWide(provider, name, 256) ||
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
    if (!identity || length < 1 || length > 65536 || !rootPath(root, path))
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
    if (!cloudSignalOpen(host->signal)) {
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
    host->connected = 1;
    return host;
}

int btrcCloudHandle(BtrcCloudHost host) { return host->connected ? host->signal[0] : -1; }
int btrcCloudCreate(BtrcCloudHost host, const char *path, const char *identity, int length, long long size,
                    long long modifiedSeconds, int directory) {
    wchar_t relativePath[CLOUD_PATH];
    if (!host->connected || !identity || length < 1 || length > CLOUD_IDENTITY || size < 0 || (directory && size) ||
        !cloudWide(path, relativePath, CLOUD_PATH) || !validPath(relativePath) || modifiedSeconds < -11644473600LL ||
        modifiedSeconds > INT64_MAX / 10000000 - 11644473600LL)
        return CF_INVALID;
    int64_t stamp = (modifiedSeconds + 11644473600LL) * 10000000;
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
    if (!host->connected || n + 2 >= CLOUD_PATH)
        return 0;
    wcscpy(full, host->root);
    full[n++] = L'\\';
    return cloudWide(path, full + n, CLOUD_PATH - (int)n) && validPath(full + n);
}

int btrcCloudInspect(BtrcCloudHost host, const char *path, BtrcCloudNote *note) {
    wchar_t full[CLOUD_PATH];
    if (!resolve(host, path, full))
        return 0;
    *note = (BtrcCloudNote){.kind = CLOSED,
                            .pid = -1,
                            .path = path,
                            .identity = host->current.identity,
                            .previousPath = "",
                            .processPath = ""};
    return cloudInspect(full, note, host->current.identity);
}

BtrcCloudSource btrcCloudOpenDirty(BtrcCloudHost host, const char *path, long long fileId, long long size,
                                   long long modifiedTicks) {
    wchar_t full[CLOUD_PATH];
    if (!fileId || size < 0 || !resolve(host, path, full))
        return NULL;
    return cloudOpen(full, fileId, size, modifiedTicks);
}

int btrcCloudNext(BtrcCloudHost host, BtrcCloudNote *note) {
    if (!host->connected)
        return 0;
    pthread_mutex_lock(&host->lock);
    int ready = 0;
    int signalled = host->count || host->rescan;
    Event *event = &host->current;
    while (host->count) {
        *event = host->queue[host->head];
        host->head = (host->head + 1) % CAPACITY;
        --host->count;
        if (event->note.kind != FETCH || find(host, event->note.token)) {
            ready = 1;
            break;
        }
    }
    if (!ready && host->rescan) {
        *event = (Event){.note = {.kind = RESCAN, .pid = -1}};
        host->rescan = 0;
        ready = 1;
    }
    if (signalled && !host->count && !host->rescan)
        cloudSignalSet(host->signal, 0);
    pthread_mutex_unlock(&host->lock);
    if (!ready)
        return 0;
    *note = event->note;
    note->path = event->path;
    note->previousPath = event->previous;
    note->processPath = event->image;
    note->identity = event->identity;
    if (note->kind == CLOSED || note->kind == RENAMED)
        note->dirty = cloudDirty(host->root, note->path, &note->directory, &note->modifiedTicks);
    return 1;
}

int btrcCloudTransfer(BtrcCloudHost host, long long token, long long offset, const char *data, int length) {
    if (!host->connected || !token || !data || length <= 0 || (offset & 4095))
        return 0;
    pthread_mutex_lock(&host->lock);
    Pending *slot = find(host, token);
    if (!slot || offset != slot->next || length > slot->end - offset ||
        ((length & 4095) && length != slot->size - offset)) {
        pthread_mutex_unlock(&host->lock);
        return 0;
    }
    Pending pending = *slot;
    pthread_mutex_unlock(&host->lock);
    if (!execute(host->connection, pending, data, length))
        return 0;
    pthread_mutex_lock(&host->lock);
    slot = find(host, token);
    if (slot)
        slot->next += length;
    pthread_mutex_unlock(&host->lock);
    return slot != NULL;
}

int btrcCloudComplete(BtrcCloudHost host, long long token, int status) {
    if (!host->connected || !token)
        return 0;
    pthread_mutex_lock(&host->lock);
    Pending *slot = find(host, token);
    if (!slot || (status == 0) != (slot->next == slot->end)) {
        pthread_mutex_unlock(&host->lock);
        return 0;
    }
    Pending pending = *slot;
    slot->token = 0;
    pthread_mutex_unlock(&host->lock);
    return !status || execute(host->connection, pending, NULL, pending.end - pending.next);
}

int btrcCloudDisconnect(BtrcCloudHost host) {
    if (!host->connected)
        return 0;
    pthread_mutex_lock(&host->lock);
    host->closing = 1;
    pthread_mutex_unlock(&host->lock);
    int status = cloudApi()->disconnect(host->connection);
    pthread_mutex_lock(&host->lock);
    if (status < 0) {
        host->closing = 0;
        push(host, NULL);
    } else
        host->connected = 0;
    pthread_mutex_unlock(&host->lock);
    return status < 0 ? status : 0;
}

void btrcCloudRelease(BtrcCloudHost host) {
    /* On failure Windows can still call this context. Explicit disconnect
     * preserves ownership for retry. Never free a registered callback target. */
    if (!host || btrcCloudDisconnect(host))
        return;
    cloudSignalClose(host->signal);
    pthread_mutex_destroy(&host->lock);
    free(host);
}
