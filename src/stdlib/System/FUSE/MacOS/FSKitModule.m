/* btrc-native-justification: abi - FSClient reports installed modules through a completion block that runs on an FSKit queue with an NSArray<FSModuleIdentity *> payload, and the probe must run on systems and SDKs without FSKit through @available and runtime class lookup; no binding projection expresses an off-executor completion, a generic array payload or an availability check. */
#import <Foundation/Foundation.h>
#include "FSKitModule.h"

@protocol BtrcInstalledModule <NSObject>
@property(readonly, getter=isEnabled) BOOL enabled;
@property(readonly) NSString *bundleIdentifier;
@end
@protocol BtrcFSKitClient <NSObject>
+ (instancetype)sharedInstance;
- (void)fetchInstalledExtensionsWithCompletionHandler:(void (^)(NSArray<id<BtrcInstalledModule>> *, NSError *))handler;
@end

static int moduleEnabled(void) {
    @autoreleasepool {
        if (![[NSBundle bundleWithPath:@"/System/Library/Frameworks/FSKit.framework"] load])
            return 0;
        Class<BtrcFSKitClient> clientClass = NSClassFromString(@"FSClient");
        id<BtrcFSKitClient> client = [clientClass sharedInstance];
        if (!client)
            return 0;
        dispatch_semaphore_t ready = dispatch_semaphore_create(0);
        __block int enabled = 0;
        [client fetchInstalledExtensionsWithCompletionHandler:^(NSArray<id<BtrcInstalledModule>> *modules, NSError *error) {
          (void)error;
          for (id<BtrcInstalledModule> module in modules)
              if (module.enabled && [module.bundleIdentifier isEqualToString:@"org.btrc.Userspace.FSKit"])
                  enabled = 1;
          dispatch_semaphore_signal(ready);
        }];
        dispatch_semaphore_wait(ready, DISPATCH_TIME_FOREVER);
        dispatch_release(ready);
        return enabled;
    }
}

int btrcFSKitFeatures(void) {
    int features = 0;
    if (@available(macOS 15.4, *))
        features |= moduleEnabled();
    if (@available(macOS 26.0, *))
        features |= 2;
    if (@available(macOS 27.0, *))
        features |= 4;
    return features;
}
