/* btrc-native-justification: abi - the session interface CloudFilesPolicy binds; each call wraps cfapi records and callbacks that run on Cloud Files threads. */
#ifndef BTRC_CLOUD_SESSION_H
#define BTRC_CLOUD_SESSION_H
typedef struct BtrcCloudSession *BtrcCloudHost;
typedef struct CloudReader *BtrcCloudSource;
typedef struct BtrcCloudNote {
    long long fileId, modifiedTicks, token, transferKey, requestKey, pid, offset, length, size;
    int kind, flags, dirty, directory, identityLength;
    const char *path, *previousPath, *processPath, *identity;
} BtrcCloudNote;

int btrcCloudSupported(void);
int btrcCloudRegister(const char *root, const char *provider, const char *version, const char *identity, int length);
BtrcCloudHost btrcCloudConnect(const char *root, const char *identity, int length, int *status);
int btrcCloudHandle(BtrcCloudHost host);
int btrcCloudCreate(BtrcCloudHost host, const char *path, const char *identity, int length, long long size,
                    long long modifiedSeconds, int directory);
int btrcCloudInspect(BtrcCloudHost host, const char *path, BtrcCloudNote *note);
BtrcCloudSource btrcCloudOpenDirty(BtrcCloudHost host, const char *path, long long fileId, long long size,
                                   long long modifiedTicks);
int btrcCloudRead(BtrcCloudSource source, char *data, int amount);
void btrcCloudCloseReader(BtrcCloudSource source);
int btrcCloudNext(BtrcCloudHost host, BtrcCloudNote *note);
int btrcCloudTransfer(BtrcCloudHost host, long long token, long long offset, const char *data, int length);
int btrcCloudComplete(BtrcCloudHost host, long long token, int status);
int btrcCloudDisconnect(BtrcCloudHost host);
void btrcCloudRelease(BtrcCloudHost host);
#endif
