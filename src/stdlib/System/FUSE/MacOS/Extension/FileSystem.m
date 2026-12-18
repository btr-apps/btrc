/* btrc-native-justification: abi - the FSKit module is an app extension FSKit instantiates from Service.swift: it subclasses FSUnaryFileSystem, FSVolume and FSItem, adopts five FSVolume operation protocols, and answers every operation through a reply block FSKit passes in, none of which the Objective-C binding sections express; its policy is FSKitVolumePolicy.btrc. */
#import "FileSystem.h"
#include "../Session.h"
#include <fcntl.h>
#include <sys/stat.h>
static int fsBadData(void) { return EIO; }
static int fsInvalid(void) { return EINVAL; }
static int fsTooLarge(void) { return ERANGE; }
static int fsNoMemory(void) { return ENOMEM; }
static int fsNoEntry(void) { return ENOENT; }
static int fsStale(void) { return ESTALE; }
static int fsOpenFlags(bool writing) { return writing ? O_WRONLY : O_RDONLY; }

static const char *fsMagic(void) { return BTRC_FSKIT_MAGIC; }
static int fsUnrecognized(void) { return ENODEV; }
static int fsBadDescriptor(void) { return EBADF; }
static int fsFileTooLarge(void) { return EFBIG; }
static int fsLastError(void) { return errno; }
static int fsOpenDirectory(const char *path) { return open(path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC); }
static int fsOpenSession(int dir) { return openat(dir, "session", O_RDONLY | O_NONBLOCK | O_NOFOLLOW | O_CLOEXEC); }
static bool fsStatus(int fd, long *length, unsigned *mode, unsigned *owner, bool *regular) {
    struct stat st;
    if (fstat(fd, &st)) return false;
    *length = st.st_size;
    *mode = st.st_mode;
    *owner = st.st_uid;
    *regular = S_ISREG(st.st_mode);
    return true;
}
static size_t fsReadBlock(void *device, void *bytes, size_t length) {
    FSBlockDeviceResource *disk = (__bridge FSBlockDeviceResource *)device;
    NSError *error = nil;
    return [disk readInto:bytes startingAt:0 length:length error:&error];
}
static int fsSocket(void) { return socket(AF_INET, SOCK_STREAM, 0); }
static int fsDial(int fd, unsigned short port) {
    fcntl(fd, F_SETFD, FD_CLOEXEC);
    int yes = 1;
    setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &yes, sizeof(yes));
    struct sockaddr_in address = {.sin_len = sizeof(address),
                                  .sin_family = AF_INET,
                                  .sin_port = port,
                                  .sin_addr = {htonl(INADDR_LOOPBACK)}};
    return connect(fd, (struct sockaddr *)&address, sizeof(address)) ? errno : 0;
}

static int fsSyncAt(const BtrcFSKitResource *session, void *items, size_t index);
static bool fsPack(void *volume, void *packer, const BtrcFSDirEntry *row, const BtrcFSReply *found);
static bool fsValidName(const char *name) { return [NSString stringWithUTF8String:name] != nil; }
static void fsAddXattr(void *names, const char *name, size_t length) {
    [(__bridge NSMutableArray *)names addObject:[FSFileName nameWithBytes:name length:length]];
}

#include "FSKitVolumePolicy.generated.h"

static NSError *failure(int code) {
    return code ? [NSError errorWithDomain:NSPOSIXErrorDomain code:code userInfo:nil] : nil;
}
static int descriptor(FSResource *resource, BtrcFSKitResource *out) {
    if ([resource isKindOfClass:FSBlockDeviceResource.class]) {
        FSBlockDeviceResource *disk = (FSBlockDeviceResource *)resource;
        return fsLoadBlock((__bridge void *)disk, disk.blockSize, out);
    }
    if (@available(macOS 26.0, *)) {
        if ([resource isKindOfClass:FSPathURLResource.class]) {
            NSURL *url = ((FSPathURLResource *)resource).url;
            BOOL scoped = [url startAccessingSecurityScopedResource];
            int error = fsLoadPath(url.fileSystemRepresentation, out);
            if (scoped) [url stopAccessingSecurityScopedResource];
            return error;
        }
    }
    return ENODEV;
}

@interface BtrcItem : FSItem {
@public
    FSKitItem state;
}
@property(readonly) long node;
- (FSKitHandles)openHandles;
@property FSItemType type;
@end
@implementation BtrcItem
- (long)node { return state.node; }
- (FSKitHandles)openHandles {
    @synchronized(self) { return state.handles; }
}
@end

static int fsSyncAt(const BtrcFSKitResource *session, void *items, size_t index) {
    NSArray<BtrcItem *> *snapshot = (__bridge NSArray *)items;
    BtrcItem *item = snapshot[index];
    @synchronized(item) { return fsSyncItem(session, &item->state); }
}

static FSItemType typeOf(int kind) {
    switch (kind) {
    case 1:
        return FSItemTypeFIFO;
    case 2:
        return FSItemTypeCharDevice;
    case 4:
        return FSItemTypeDirectory;
    case 6:
        return FSItemTypeBlockDevice;
    case 8:
        return FSItemTypeFile;
    case 10:
        return FSItemTypeSymlink;
    case 12:
        return FSItemTypeSocket;
    default:
        return FSItemTypeUnknown;
    }
}
static FSItemID itemID(long node) { return (FSItemID)fsItemID(node, FSItemIDInvalid); }
@interface BtrcVolume : FSVolume <FSVolumeOperations, FSVolumeOpenCloseOperations, FSVolumeReadWriteOperations,
                                  FSVolumeXattrOperations, FSVolumeAccessCheckOperations> {
@protected
    BtrcFSKitResource _session;
}
@property BtrcFSKitResource session;
@property(strong) NSMutableDictionary<NSNumber *, BtrcItem *> *items;
@end
API_AVAILABLE(macos(27.0))
@interface BtrcCoherentVolume
    : BtrcVolume <FSVolumeDataCacheHandler, FSVolumeSeekRegionHandler, FSVolumeAccessCheckHandler>
@end
@implementation BtrcFileSystem
- (void)probeResource:(FSResource *)resource replyHandler:(void (^)(FSProbeResult *, NSError *))reply {
    BtrcFSKitResource r;
    if (descriptor(resource, &r)) {
        reply(FSProbeResult.notRecognizedProbeResult, nil);
        return;
    }
    NSUUID *uuid = [[NSUUID alloc] initWithUUIDBytes:r.uuid];
    reply([FSProbeResult usableProbeResultWithName:[NSString stringWithUTF8String:r.name]
                                       containerID:[[FSContainerIdentifier alloc] initWithUUID:uuid]],
          nil);
}
- (void)loadResource:(FSResource *)resource
             options:(FSTaskOptions *)options
        replyHandler:(void (^)(FSVolume *, NSError *))reply {
    (void)options;
    BtrcFSKitResource r;
    int e = descriptor(resource, &r);
    if (e) {
        reply(nil, failure(e));
        return;
    }
    NSUUID *uuid = [[NSUUID alloc] initWithUUIDBytes:r.uuid];
    Class volumeClass = BtrcVolume.class;
    if (@available(macOS 27.0, *))
        volumeClass = BtrcCoherentVolume.class;
    BtrcVolume *volume = [[volumeClass alloc] initWithVolumeID:[[FSVolumeIdentifier alloc] initWithUUID:uuid]
                                                    volumeName:[FSFileName nameWithCString:r.name]];
    volume.session = r;
    volume.items = [NSMutableDictionary dictionary];
    reply(volume, nil);
}
- (void)unloadResource:(FSResource *)resource options:(FSTaskOptions *)options replyHandler:(void (^)(NSError *))reply {
    (void)resource;
    (void)options;
    reply(nil);
}
@end
@implementation BtrcVolume
- (void)perform:(void (^)(void))body {
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), body);
}
- (int)named:(int)operation node:(long)node otherNode:(long)otherNode
        name:(FSFileName *)name other:(FSFileName *)other result:(BtrcFSReply *)result {
    NSData *n = name.data, *o = other.data;
    return fsNamed(&_session, operation, node, otherNode, name.string ? n.bytes : NULL, n.length,
                   other.string ? o.bytes : NULL, o.length, result);
}
- (int)readValue:(int)operation node:(long)node name:(FSFileName *)name bytes:(NSData **)bytes {
    NSData *n = name.data;
    FSKitBytes output;
    int e = fsReadValue(&_session, operation, node, name.string ? n.bytes : NULL, n.length, &output);
    if (!e) {
        *bytes = output.length ? [NSData dataWithBytesNoCopy:output.bytes length:(NSUInteger)output.length freeWhenDone:YES]
                               : [NSData data];
    }
    return e;
}
- (BtrcItem *)item:(long)node type:(FSItemType)type acquired:(BOOL)owned {
    @synchronized(self.items) {
        BtrcItem *item = self.items[@(node)];
        if (!item) {
            item = [BtrcItem new];
            item.type = type;
            fsTrack(&item->state, node, owned);
            self.items[@(node)] = item;
        } else {
            fsTrack(&item->state, node, owned);
        }
        return item;
    }
}
- (FSItemAttributes *)attributes:(BtrcFSAttributes)a node:(long)node {
    uint64_t allocation = fsVisibleAttributes(&a, &_session, node);
    FSItemAttributes *v = [FSItemAttributes new];
    v.type = typeOf(a.kind);
    v.mode = a.permissions;
    v.uid = a.user;
    v.gid = a.group;
    v.fileID = itemID(node);
    v.linkCount = a.links;
    v.size = a.size;
    v.allocSize = allocation;
    v.changeTime = (struct timespec){a.changed, a.changedNanos};
    v.modifyTime = (struct timespec){a.modified, a.modifiedNanos};
    v.accessTime = (struct timespec){a.accessed, a.accessedNanos};
    return v;
}
- (BOOL)isAccessCheckInhibited {
    return _session.kernelPermissions;
}
- (void)setAccessCheckInhibited:(BOOL)value {
    (void)value;
}
- (void)checkAccessToItem:(FSItem *)item
          requestedAccess:(FSAccessMask)access
             replyHandler:(void (^)(BOOL, NSError *))reply {
    (void)item;
    (void)access;
    reply(fsAllows(&_session, -1), nil);
}
- (NSInteger)maximumLinkCount {
    return LONG_MAX;
}
- (NSInteger)maximumNameLength {
    return 255;
}
- (BOOL)restrictsOwnershipChanges {
    return YES;
}
- (BOOL)truncatesLongNames {
    return NO;
}
- (NSInteger)maximumXattrSize {
    return BtrcFSMaxData;
}
- (uint64_t)maximumFileSize {
    return LONG_MAX;
}
- (FSVolumeSupportedCapabilities *)supportedVolumeCapabilities {
    FSVolumeSupportedCapabilities *c = [FSVolumeSupportedCapabilities new];
    c.supports64BitObjectIDs = YES;
    c.supports2TBFiles = YES;
    c.caseFormat = FSVolumeCaseFormatSensitive;
    c.supportsHardLinks = _session.links;
    c.supportsSymbolicLinks = _session.links;
    return c;
}
- (FSStatFSResult *)volumeStatistics {
    FSStatFSResult *s = [[FSStatFSResult alloc] initWithFileSystemTypeName:@"btrcfs"];
    BtrcFSReply r;
    long used;
    if (fsStatistics(&_session, &r, &used)) {
        s.blockSize = r.attributes.blockSize;
        s.ioSize = r.attributes.blockSize;
        s.totalBlocks = r.blocks;
        s.availableBlocks = r.blocksAvailable;
        s.freeBlocks = r.blocksFree;
        s.usedBlocks = used;
        s.totalFiles = r.nodes;
        s.freeFiles = r.nodesFree;
    }
    return s;
}
- (void)activateWithOptions:(FSTaskOptions *)options replyHandler:(void (^)(FSItem *, NSError *))reply {
    (void)options;
    reply([self item:1 type:FSItemTypeDirectory acquired:NO], nil);
}
- (void)deactivateWithOptions:(FSDeactivateOptions)options replyHandler:(void (^)(NSError *))reply {
    (void)options;
    reply(nil);
}
- (void)mountWithOptions:(FSTaskOptions *)options replyHandler:(void (^)(NSError *))reply {
    (void)options;
    reply(nil);
}
- (void)unmountWithReplyHandler:(void (^)(void))reply {
    [self perform:^{
      fsSimple(&self->_session, BtrcFSKitDetach, 0, 0, 0, 0, NULL);
      reply();
    }];
}
- (void)synchronizeWithFlags:(FSSyncFlags)flags replyHandler:(void (^)(NSError *))reply {
    (void)flags;
    [self perform:^{
      NSArray<BtrcItem *> *items = nil;
      if (self->_session.writable) {
          @synchronized(self.items) { items = self.items.allValues; }
      }
      int e = fsSyncAll(&self->_session, (__bridge void *)items, items.count);
      reply(failure(e));
    }];
}
- (void)reclaimItem:(BtrcItem *)item replyHandler:(void (^)(NSError *))reply {
    [self perform:^{
      long count;
      @synchronized(self.items) {
          count = fsTakeReferences(&item->state);
          if (self.items[@(item.node)] == item)
              [self.items removeObjectForKey:@(item.node)];
      }
      int e = fsForget(&self->_session, item.node, count);
      reply(failure(e));
    }];
}
- (void)lookupItemNamed:(FSFileName *)name
            inDirectory:(BtrcItem *)dir
           replyHandler:(void (^)(FSItem *, FSFileName *, NSError *))reply {
    [self perform:^{
      BtrcFSReply r;
      int e = [self named:BTRC_FS_LOOKUP node:dir.node otherNode:0 name:name other:nil result:&r];
      reply(e ? nil : [self item:r.node type:typeOf(r.attributes.kind) acquired:YES], e ? nil : name, failure(e));
    }];
}
- (void)getAttributes:(FSItemGetAttributesRequest *)desired
               ofItem:(BtrcItem *)i
         replyHandler:(void (^)(FSItemAttributes *, NSError *))reply {
    (void)desired;
    [self perform:^{
      BtrcFSReply r;
      int e = fsSimple(&self->_session, BTRC_FS_ATTRIBUTES, i.node, 0, 0, 0, &r);
      reply(e ? nil : [self attributes:r.attributes node:i.node], failure(e));
    }];
}
- (FSItemAttribute)collectAttributes:(FSItemSetAttributesRequest *)v change:(FSKitChange *)change {
    FSItemAttribute mask = 0;
    if ([v isValid:FSItemAttributeMode]) {
        change->setMode = true;
        change->attributes.permissions = v.mode;
        mask |= FSItemAttributeMode;
    }
    if ([v isValid:FSItemAttributeUID]) {
        change->setUser = true;
        change->attributes.user = v.uid;
        mask |= FSItemAttributeUID;
    }
    if ([v isValid:FSItemAttributeGID]) {
        change->setGroup = true;
        change->attributes.group = v.gid;
        mask |= FSItemAttributeGID;
    }
    if ([v isValid:FSItemAttributeSize]) {
        change->setSize = true;
        change->size = v.size;
        mask |= FSItemAttributeSize;
    }
    if ([v isValid:FSItemAttributeAccessTime]) {
        change->setAccessed = true;
        change->attributes.accessed = v.accessTime.tv_sec;
        change->attributes.accessedNanos = v.accessTime.tv_nsec;
        mask |= FSItemAttributeAccessTime;
    }
    if ([v isValid:FSItemAttributeModifyTime]) {
        change->setModified = true;
        change->attributes.modified = v.modifyTime.tv_sec;
        change->attributes.modifiedNanos = v.modifyTime.tv_nsec;
        mask |= FSItemAttributeModifyTime;
    }
    return mask;
}
- (void)setAttributes:(FSItemSetAttributesRequest *)values
               onItem:(BtrcItem *)i
         replyHandler:(void (^)(FSItemAttributes *, NSError *))reply {
    [self perform:^{
      BtrcFSReply r;
      FSKitChange change = {0};
      FSItemAttribute mask = [self collectAttributes:values change:&change];
      int e = fsChange(&self->_session, i.node, &change, &r);
      if (!e) values.consumedAttributes |= mask;
      reply(e ? nil : [self attributes:r.attributes node:i.node], failure(e));
    }];
}
- (void)createItemNamed:(FSFileName *)name
                   type:(FSItemType)type
            inDirectory:(BtrcItem *)dir
             attributes:(FSItemSetAttributesRequest *)a
           replyHandler:(void (^)(FSItem *, FSFileName *, NSError *))reply {
    [self perform:^{
      if (type != FSItemTypeFile && type != FSItemTypeDirectory) {
          reply(nil, nil, failure(ENOTSUP));
          return;
      }
      FSKitChange change = {0};
      FSItemAttribute mask = [self collectAttributes:a change:&change];
      NSData *bytes = name.data;
      long node = 0;
      int e = fsCreateItem(&self->_session, dir.node, name.string ? bytes.bytes : NULL, bytes.length,
                           type == FSItemTypeFile, (int)a.mode, O_CREAT | O_RDWR, &change, &node);
      if (!e) a.consumedAttributes |= mask;
      reply(e ? nil : [self item:node type:type acquired:YES], e ? nil : name, failure(e));
    }];
}
- (void)createSymbolicLinkNamed:(FSFileName *)name
                    inDirectory:(BtrcItem *)dir
                     attributes:(FSItemSetAttributesRequest *)a
                   linkContents:(FSFileName *)contents
                   replyHandler:(void (^)(FSItem *, FSFileName *, NSError *))reply {
    (void)a;
    [self perform:^{
      BtrcFSReply r;
      int e = [self named:BTRC_FS_SYMLINK node:dir.node otherNode:0 name:name other:contents result:&r];
      reply(e ? nil : [self item:r.node type:FSItemTypeSymlink acquired:YES], e ? nil : name, failure(e));
    }];
}
- (void)readSymbolicLink:(BtrcItem *)i replyHandler:(void (^)(FSFileName *, NSError *))reply {
    [self perform:^{
      NSData *data = nil;
      int e = [self readValue:BTRC_FS_READLINK node:i.node name:nil bytes:&data];
      reply(e ? nil : [FSFileName nameWithData:data], failure(e));
    }];
}
- (void)createLinkToItem:(BtrcItem *)i
                   named:(FSFileName *)name
             inDirectory:(BtrcItem *)dir
            replyHandler:(void (^)(FSFileName *, NSError *))reply {
    [self perform:^{
      int e = [self named:BTRC_FS_LINK node:i.node otherNode:dir.node name:name other:nil result:NULL];
      reply(e ? nil : name, failure(e));
    }];
}
- (void)renameItem:(BtrcItem *)i
       inDirectory:(BtrcItem *)src
             named:(FSFileName *)name
         toNewName:(FSFileName *)newName
       inDirectory:(BtrcItem *)dest
          overItem:(BtrcItem *)over
      replyHandler:(void (^)(FSFileName *, NSError *))reply {
    (void)i;
    (void)over;
    [self perform:^{
      int e = [self named:BTRC_FS_RENAME node:src.node otherNode:dest.node name:name other:newName result:NULL];
      reply(e ? nil : newName, failure(e));
    }];
}
- (void)removeItem:(BtrcItem *)i
             named:(FSFileName *)name
     fromDirectory:(BtrcItem *)dir
      replyHandler:(void (^)(NSError *))reply {
    [self perform:^{
      int e = [self named:i.type == FSItemTypeDirectory ? BTRC_FS_RMDIR : BTRC_FS_REMOVE
                     node:dir.node otherNode:0 name:name other:nil result:NULL];
      reply(failure(e));
    }];
}
- (void)enumerateDirectory:(BtrcItem *)dir
          startingAtCookie:(FSDirectoryCookie)cookie
                  verifier:(FSDirectoryVerifier)verifier
       providingAttributes:(FSItemGetAttributesRequest *)wanted
               usingPacker:(FSDirectoryEntryPacker *)packer
              replyHandler:(void (^)(FSDirectoryVerifier, NSError *))reply {
    [self perform:^{
      FSKitListing listing = {.volume = (__bridge void *)self, .packer = (__bridge void *)packer,
                              .node = dir.node, .attributes = wanted != nil};
      uint64_t version = 1;
      int e = fsEnumerate(&self->_session, &listing, cookie, verifier, &version);
      reply((FSDirectoryVerifier)version, failure(e));
    }];
}
- (void)openItem:(BtrcItem *)i withModes:(FSVolumeOpenModes)modes replyHandler:(void (^)(NSError *))reply {
    [self perform:^{
      int e;
      @synchronized(i) {
          e = fsAcquire(&self->_session, i.node, &i->state.handles,
                        (modes & FSVolumeOpenModesRead) != 0, (modes & FSVolumeOpenModesWrite) != 0);
      }
      reply(failure(e));
    }];
}
- (void)closeItem:(BtrcItem *)i keepingModes:(FSVolumeOpenModes)modes replyHandler:(void (^)(NSError *))reply {
    [self perform:^{
      int e;
      @synchronized(i) {
          e = fsReleaseModes(&self->_session, i.node, &i->state.handles,
                             (modes & FSVolumeOpenModesRead) != 0, (modes & FSVolumeOpenModesWrite) != 0);
      }
      reply(failure(e));
    }];
}
- (void)readFromFile:(BtrcItem *)i
              offset:(off_t)offset
              length:(size_t)length
          intoBuffer:(FSMutableFileDataBuffer *)buffer
        replyHandler:(void (^)(size_t, NSError *))reply {
    [self perform:^{
      size_t done;
      int e = fsFileIO(&self->_session, i.node, [i openHandles], false, offset, buffer.mutableBytes,
                       NULL, length, buffer.length, &done);
      reply(done, failure(e));
    }];
}
- (void)writeContents:(NSData *)data
               toFile:(BtrcItem *)i
             atOffset:(off_t)offset
         replyHandler:(void (^)(size_t, NSError *))reply {
    [self perform:^{
      size_t done;
      int e = fsFileIO(&self->_session, i.node, [i openHandles], true, offset, NULL, data.bytes,
                       data.length, data.length, &done);
      reply(done, failure(e));
    }];
}
- (BOOL)xattrOperationsInhibited {
    return !_session.xattrs;
}
- (void)setXattrOperationsInhibited:(BOOL)value {
    (void)value;
}
- (void)getXattrNamed:(FSFileName *)name ofItem:(BtrcItem *)i replyHandler:(void (^)(NSData *, NSError *))reply {
    [self perform:^{
      NSData *data = nil;
      int e = [self readValue:BTRC_FS_GET_XATTR node:i.node name:name bytes:&data];
      reply(data, failure(e));
    }];
}
- (void)setXattrNamed:(FSFileName *)name
               toData:(NSData *)value
               onItem:(BtrcItem *)i
               policy:(FSSetXattrPolicy)policy
         replyHandler:(void (^)(NSError *))reply {
    [self perform:^{
      NSData *n = name.data;
      int e = fsSetXattr(&self->_session, i.node, name.string ? n.bytes : NULL, n.length, value.bytes,
                         value.length, (int)policy, policy == FSSetXattrPolicyDelete);
      reply(failure(e));
    }];
}
- (void)listXattrsOfItem:(BtrcItem *)i replyHandler:(void (^)(NSArray<FSFileName *> *, NSError *))reply {
    [self perform:^{
      NSMutableArray *names = [NSMutableArray array];
      int e = fsListXattrs(&self->_session, i.node, (__bridge void *)names);
      reply(e ? nil : names, failure(e));
    }];
}
@end

static bool fsPack(void *volume, void *packer, const BtrcFSDirEntry *row, const BtrcFSReply *found) {
    @autoreleasepool {
        BtrcVolume *owner = (__bridge BtrcVolume *)volume;
        FSDirectoryEntryPacker *output = (__bridge FSDirectoryEntryPacker *)packer;
        FSFileName *name = [FSFileName nameWithCString:row->name];
        long node = found ? found->node : row->node;
        FSItemAttributes *attr = found ? [owner attributes:found->attributes node:node] : nil;
        return [output packEntryWithName:name
                               itemType:found ? attr.type : typeOf(row->kind)
                                 itemID:itemID(node)
                             nextCookie:(FSDirectoryCookie)row->next
                             attributes:attr];
    }
}

@implementation BtrcCoherentVolume
- (void)openItem:(BtrcItem *)i
           modes:(FSVolumeOpenModes)modes
       cacheMode:(FSDataCacheMode)mode
         context:(FSContext *)context
    replyHandler:(void (^)(FSOpenItemResult *, NSError *))reply {
    (void)mode;
    (void)context;
    [self openItem:i
           withModes:modes
        replyHandler:^(NSError *error) {
          reply(error ? nil : [[FSOpenItemResult alloc] initWithGrantedCoherency:FSKernelCacheCoherencyTypeNoCache],
                error);
        }];
}
- (void)closeItem:(BtrcItem *)i context:(FSContext *)context replyHandler:(void (^)(void))reply {
    (void)context;
    [self closeItem:i
        keepingModes:0
        replyHandler:^(NSError *error) {
          (void)error;
          reply();
        }];
}
- (void)upgradeItem:(BtrcItem *)i
          cacheMode:(FSDataCacheMode)mode
            context:(FSContext *)context
       replyHandler:(void (^)(FSUpgradeItemResult *, NSError *))reply {
    (void)i;
    (void)mode;
    (void)context;
    reply([[FSUpgradeItemResult alloc] initWithGrantedCoherency:FSKernelCacheCoherencyTypeNoCache], nil);
}
- (void)checkAccessToItem:(FSItem *)item
          requestedAccess:(FSAccessMask)access
                  context:(FSContext *)context
             replyHandler:(void (^)(FSCheckAccessResult *, NSError *))reply {
    (void)item;
    (void)access;
    BOOL allowed = fsAllows(&_session, context.effectiveUserID);
    reply([[FSCheckAccessResult alloc] initWithAccessAllowed:allowed], nil);
}
- (void)seekWithinItem:(BtrcItem *)i
            fromOffset:(off_t)offset
                region:(FSSeekRegion)region
               context:(FSContext *)context
          replyHandler:(void (^)(FSSeekRegionResult *, NSError *))reply {
    (void)context;
    [self perform:^{
      long position;
      int e = fsSeek(&self->_session, i.node, [i openHandles], offset, region == FSSeekRegionHole, &position);
      reply(e ? nil : [[FSSeekRegionResult alloc] initWithReturnedOffset:position], failure(e));
    }];
}
@end
