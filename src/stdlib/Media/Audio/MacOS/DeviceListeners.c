/* CoreAudio's reports for AudioDeviceWatcher: property listeners on the
 * system object's device list and its default input and output. The HAL
 * calls them on its own notification thread. */
#include "../Changes/AudioChangesPrivate.h"
#include <CoreAudio/CoreAudio.h>

static const AudioObjectPropertyAddress watched[] = {
    {kAudioHardwarePropertyDevices, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain},
    {kAudioHardwarePropertyDefaultInputDevice, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain},
    {kAudioHardwarePropertyDefaultOutputDevice, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain},
};
enum { WatchedCount = (int)(sizeof watched / sizeof watched[0]) };

static OSStatus reported(AudioObjectID object, UInt32 count, const AudioObjectPropertyAddress *addresses,
                         void *context) {
    (void)object;
    (void)count;
    (void)addresses;
    (void)context;
    btrcAudioChangesReport();
    return noErr;
}

int btrcPlatformAudioChangesStart(void) {
    for (int index = 0; index < WatchedCount; index++) {
        if (AudioObjectAddPropertyListener(kAudioObjectSystemObject, &watched[index], reported, NULL) != noErr) {
            while (index-- > 0) AudioObjectRemovePropertyListener(kAudioObjectSystemObject, &watched[index], reported, NULL);
            return 0;
        }
    }
    return 1;
}

void btrcPlatformAudioChangesStop(void) {
    for (int index = 0; index < WatchedCount; index++)
        AudioObjectRemovePropertyListener(kAudioObjectSystemObject, &watched[index], reported, NULL);
}
