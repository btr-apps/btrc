/* btrc-native-justification: abi - declares the FSUnaryFileSystem subclass that Service.swift hands to FSKit. */
#import <FSKit/FSKit.h>
NS_ASSUME_NONNULL_BEGIN
@interface BtrcFileSystem : FSUnaryFileSystem <FSUnaryFileSystemOperations>
@end
NS_ASSUME_NONNULL_END
