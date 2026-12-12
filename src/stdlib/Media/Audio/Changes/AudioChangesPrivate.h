#ifndef BTRC_AUDIO_CHANGES_PRIVATE_H
#define BTRC_AUDIO_CHANGES_PRIVATE_H
#include "AudioChanges.h"

/* What each platform supplies. Start and stop run under the feed's lock, on
 * the thread of the first and the last watcher. A listener calls
 * btrcAudioChangesReport from any thread; it never waits. */
int btrcPlatformAudioChangesStart(void);
void btrcPlatformAudioChangesStop(void);
void btrcAudioChangesReport(void);

#endif
