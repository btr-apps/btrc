/* Test the production queue with CldApi replaced at the DLL boundary.
 * No real registration, sync root, file handles or network activity. */
#include "CloudApi.h"
#include "Session.h"
#include <assert.h>
#include <stdlib.h>
#include <string.h>

static const CloudCallback *callbacks;
static int registered, attached, ready, failDisconnect, executed, failed, created;
static CloudInfo info;
static CloudParameters params;
static const long long offset = 0x100000000LL;
static int64_t lastOffset, lastLength;

int cloudWide(const char *source, wchar_t *dest, int capacity) {
    return mbstowcs(dest, source, (size_t)capacity) < (size_t)capacity;
}
int cloudUtf8(const wchar_t *source, char *dest, int capacity) {
    return wcstombs(dest, source, (size_t)capacity) < (size_t)capacity;
}
int cloudPrefix(const wchar_t *text, const wchar_t *prefix, size_t length) { return !wcsncmp(text, prefix, length); }
int cloudSignalOpen(int pair[2]) {
    pair[0] = 1033;
    pair[1] = 1034;
    return 1;
}
void cloudSignalClose(int pair[2]) {
    assert(pair[1] == 1034);
    ready = 0;
}
void cloudSignalSet(int pair[2], int value) {
    assert(pair[0] == 1033 && value != ready);
    ready = value;
}
int cloudRoot(const wchar_t *root, const char *identity, int length, const wchar_t *provider) {
    assert(!wcscmp(root, L"C:\\Root"));
    if (length != 3 || memcmp(identity, "r\0t", 3))
        return CF_INVALID;
    return registered ? 0 : (provider ? 1 : CF_INVALID);
}
int cloudDirty(const wchar_t *root, const char *path, int *directory, long long *modifiedTicks) {
    (void)root;
    *modifiedTicks = offset + 100;
    *directory = !strcmp(path, "directory");
    return strcmp(path, "clean") != 0;
}
int cloudInspect(const wchar_t *path, BtrcCloudNote *note, char *identity) {
    assert(!wcscmp(path, L"C:\\Root\\file"));
    memcpy(identity, "a\0b", 3);
    note->identityLength = 3;
    note->dirty = 1;
    return 1;
}
struct CloudReader *cloudOpen(const wchar_t *path, long long fileId, long long size, long long modifiedTicks) {
    assert(modifiedTicks == offset + 100);
    assert(cloudSameSnapshot(fileId, size, modifiedTicks, fileId, size, modifiedTicks));
    assert(!cloudSameSnapshot(fileId, size, modifiedTicks + 1, fileId, size, modifiedTicks));
    assert(!cloudSameSnapshot(fileId + 1, size, modifiedTicks, fileId, size, modifiedTicks));
    assert(!wcscmp(path, L"C:\\Root\\file") && fileId == info.fileId && size == info.fileSize);
    return NULL;
}
int cloudCreate(const wchar_t *root, CloudPlaceholder *item) {
    (void)root;
    assert(!wcscmp(item->path, L"folder\\file") && item->identityBytes == 3);
    assert(!memcmp(item->identity, "a\0b", 3) && item->flags == 2 && item->fileSize == offset);
    assert(item->written == 116444736010000000LL);
    return created++ ? CF_INVALID : 0;
}
static int32_t registerRoot(const wchar_t *root, const CloudRegistration *r, const CloudPolicies *p, uint32_t flags) {
    assert(!registered && !flags && *root && *r->name && r->rootBytes == 3 && !memcmp(r->rootIdentity, "r\0t", 3));
    assert(!p->hydration && p->population == 3 && p->inSync == 256);
    registered = 1;
    return 0;
}
static int32_t connectRoot(const wchar_t *root, const CloudCallback *table, const void *context, uint32_t flags,
                           CloudConnection *key) {
    assert(registered && !attached && *root && flags == 14);
    key->value = 0x123456789LL;
    callbacks = table;
    info.context = (void *)context;
    info.connection = *key;
    attached = 1;
    return 0;
}
static void emit(int type) {
    assert(attached);
    for (int i = 0; callbacks[i].callback; ++i) {
        if (callbacks[i].type == type) {
            callbacks[i].callback(&info, &params);
            return;
        }
    }
    abort();
}
static int32_t execute(const CloudOperation *op, CloudTransfer *transfer) {
    assert(op->size == 48 && op->type == 0 && op->connection.value == info.connection.value);
    assert(op->transfer == info.transfer && op->request == info.request);
    assert(transfer->size == 40 && transfer->data.length > 0);
    lastOffset = transfer->data.offset;
    lastLength = transfer->data.length;
    if (transfer->data.status) {
        assert(!transfer->data.buffer && transfer->data.status == CF_FAILURE);
        ++failed;
    } else
        assert(transfer->data.buffer);
    ++executed;
    return 0;
}
static int32_t disconnectRoot(CloudConnection key) {
    assert(attached && key.value == info.connection.value);
    emit(0); /* Windows may call back until disconnect returns. */
    if (failDisconnect)
        return CF_INVALID;
    attached = 0;
    return 0;
}
const CloudApi *cloudApi(void) {
    static const CloudApi api = {
        .registerRoot = registerRoot, .connect = connectRoot, .execute = execute, .disconnect = disconnectRoot};
    return &api;
}
int main(void) {
    const char *root = "C:/Root";
    int status;
    assert(!btrcCloudConnect(root, "r\0t", 3, &status) && status);
    assert(btrcCloudRegister("C:/", "Drive", "1", "r\0t", 3));
    assert(!btrcCloudRegister(root, "Drive", "1", "r\0t", 3));
    assert(!btrcCloudRegister(root, "Drive", "2", "r\0t", 3));
    assert(!btrcCloudConnect(root, "r\0x", 3, &status) && status);
    BtrcCloudHost host = btrcCloudConnect(root, "r\0t", 3, &status);
    assert(host && !status && btrcCloudHandle(host) == 1033);
    assert(!btrcCloudCreate(host, "folder/file", "a\0b", 3, offset, 1, 0));
    assert(btrcCloudCreate(host, "folder/file", "a\0b", 3, offset, 1, 0));
    assert(btrcCloudCreate(host, "folder/../file", "a\0b", 3, offset, 1, 0));
    assert(btrcCloudCreate(host, "other:fork", "a\0b", 3, offset, 1, 0));

    CloudProcess caller = {sizeof(caller), 345, L"C:\\App.exe"};
    char id[] = "a\0b";
    wchar_t path[] = L"\\Root\\folder\\file";
    info.size = sizeof(info);
    info.fileId = offset + 99;
    info.transfer = -(offset + 1);
    info.request = offset + 2;
    info.path = path;
    info.process = &caller;
    info.fileSize = offset + 12291;
    info.identity = id;
    info.identityBytes = 3;
    params.size = sizeof(params);
    params.range.offset = offset;
    params.range.length = 12291;
    emit(0);
    id[0] = 'z';
    path[6] = 'z';
    caller.image = NULL;
    BtrcCloudNote note;
    assert(ready && btrcCloudNext(host, &note) && note.kind == 1 && !ready);
    assert(note.pid == 345 && !strcmp(note.processPath, "C:\\App.exe") && note.offset == offset);
    assert(!memcmp(note.identity, "a\0b", 3) && note.identityLength == 3 && !strcmp(note.path, "folder/file"));
    assert(note.transferKey == info.transfer && note.requestKey == info.request && note.size == info.fileSize);
    long long token = note.token;
    char data[4096] = {0};
    assert(!btrcCloudComplete(host, token, 0));
    assert(!btrcCloudTransfer(host, token, offset + 4096, data, 4096));
    assert(!btrcCloudTransfer(host, token, offset, data, 1));
    assert(btrcCloudTransfer(host, token, offset, data, 4096));
    assert(executed == 1 && lastOffset == offset && lastLength == 4096);
    info.process = NULL;
    params.range.offset = offset + 8192;
    params.range.length = 4096;
    params.flags = 2;
    emit(2);
    assert(!btrcCloudComplete(host, token, 1));
    assert(!btrcCloudTransfer(host, token, offset + 4096, data, 4096));
    assert(btrcCloudNext(host, &note) && note.kind == 2 && note.flags == 2 && note.pid == -1);
    assert(btrcCloudNext(host, &note) && note.kind == 1 && note.offset == offset + 4096 && note.length == 4096);
    assert(btrcCloudComplete(host, note.token, 1) && failed == 1 && lastOffset == note.offset && lastLength == 4096);
    assert(!btrcCloudComplete(host, note.token, 1));
    assert(btrcCloudNext(host, &note) && note.kind == 1 && note.offset == offset + 12288 && note.length == 3);
    assert(btrcCloudTransfer(host, note.token, note.offset, data, 3));
    assert(btrcCloudComplete(host, note.token, 0) && !btrcCloudComplete(host, note.token, 0));
    assert(!ready && !btrcCloudNext(host, &note));

    info.path = L"\\Root\\file";
    params.flags = 0;
    emit(6);
    info.path = L"\\Root\\clean";
    emit(6);
    params.renamed.source = L"\\Root\\file";
    emit(12);
    emit(10);
    assert(btrcCloudNext(host, &note) && note.kind == 3 && note.dirty && !note.directory);
    BtrcCloudNote local;
    assert(!btrcCloudInspect(host, "../file", &local));
    assert(btrcCloudInspect(host, "file", &local) && local.kind == 3 && local.dirty &&
           !memcmp(local.identity, "a\0b", 3));
    assert(!btrcCloudOpenDirty(host, "../file", note.fileId, note.size, note.modifiedTicks));
    assert(!btrcCloudOpenDirty(host, note.path, note.fileId, note.size, note.modifiedTicks));
    assert(btrcCloudNext(host, &note) && note.kind == 3 && !note.dirty);
    assert(btrcCloudNext(host, &note) && note.kind == 4 && !strcmp(note.path, "clean") &&
           !strcmp(note.previousPath, "file"));
    assert(btrcCloudNext(host, &note) && note.kind == 5 && !ready);
    params.range.offset = offset;
    params.range.length = 4096;
    info.path = L"\\Root2\\other";
    emit(0);
    assert(!ready && failed == 2);
    info.path = L"\\Root\\file";
    emit(0);
    emit(2);
    assert(btrcCloudNext(host, &note) && note.kind == 2 && !ready);
    params.range.offset = offset + 4097;
    params.range.length = -1;
    emit(0);
    assert(btrcCloudNext(host, &note) && note.offset == offset + 4096 && note.length == 8195);
    assert(btrcCloudTransfer(host, note.token, note.offset, data, 4096));
    assert(btrcCloudTransfer(host, note.token, note.offset + 4096, data, 4096));
    assert(btrcCloudTransfer(host, note.token, note.offset + 8192, data, 3));
    assert(btrcCloudComplete(host, note.token, 0));
    for (int i = 0; i < 256; ++i)
        emit(10);
    while (btrcCloudNext(host, &note) && note.kind == 5) {
    }
    assert(note.kind == 6 && !ready);
    failDisconnect = 1;
    assert(btrcCloudDisconnect(host) && attached && failed == 3);
    assert(btrcCloudNext(host, &note) && note.kind == 6);
    failDisconnect = 0;
    assert(!btrcCloudDisconnect(host) && !attached && failed == 4 && registered);
    assert(!btrcCloudDisconnect(host) && btrcCloudHandle(host) == -1);
    btrcCloudRelease(host);
    return 0;
}
