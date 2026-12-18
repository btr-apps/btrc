/* btrc-native-justification: hardware — declarations for AAudio.c, whose
 * realtime data callback no btrc projection can register yet (#420). */
#ifndef BTRC_AAUDIO_PRIVATE_H
#define BTRC_AAUDIO_PRIVATE_H
#include "../Native/DevicePrivate.h"
#include <aaudio/AAudio.h>
#include <stdbool.h>

struct BtrcAAudioRoute {
    int id, channels, rate, burst;
};
struct BtrcAAudioRoute btrcAAudioProbe(int direction, int device);

/* The opaque AudioManager frame is valid only on the calling JNI thread. */
int btrcAudioAndroidCanRecord(void);
int btrcAAudioInventory(void *rows, int count, BtrcAudioInventory devices, bool record);
bool btrcAAudioPush(void *rows);
void btrcAAudioPop(void *rows);
void *btrcAAudioDevice(void *rows, int index, int *id, bool *input, bool *output);
bool btrcAAudioTitle(void *rows, void *device, char *name);
void *btrcAAudioList(void *rows, void *device, bool rates, int *count);
bool btrcAAudioValue(void *rows, void *list, int index, int *value);
#endif
