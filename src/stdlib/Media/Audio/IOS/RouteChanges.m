/* AVAudioSession's reports for AudioDeviceWatcher: a route change (a headset,
 * a USB or Bluetooth device, AirPlay) or a media-services reset. The session
 * posts them on a thread of its own; the observer only counts them. */
#import <AVFAudio/AVFAudio.h>
#import <Foundation/Foundation.h>
#include "../Changes/AudioChangesPrivate.h"

@interface BtrcAudioChangeObserver : NSObject
- (void)changed:(NSNotification *)note;
@end
@implementation BtrcAudioChangeObserver
- (void)changed:(NSNotification *)note {
    (void)note;
    btrcAudioChangesReport();
}
@end

/* One observer for the life of the process: a notification can still be
 * running on the session's thread when removeObserver returns, so it is
 * never released. */
static BtrcAudioChangeObserver *observer;

int btrcPlatformAudioChangesStart(void) {
    @autoreleasepool {
        if (!observer) observer = [[BtrcAudioChangeObserver alloc] init];
        if (!observer) return 0;
        NSNotificationCenter *center = [NSNotificationCenter defaultCenter];
        AVAudioSession *session = [AVAudioSession sharedInstance];
        [center addObserver:observer
                   selector:@selector(changed:)
                       name:AVAudioSessionRouteChangeNotification
                     object:session];
        [center addObserver:observer
                   selector:@selector(changed:)
                       name:AVAudioSessionMediaServicesWereResetNotification
                     object:session];
        return 1;
    }
}

void btrcPlatformAudioChangesStop(void) {
    @autoreleasepool {
        if (observer) [[NSNotificationCenter defaultCenter] removeObserver:observer];
    }
}
