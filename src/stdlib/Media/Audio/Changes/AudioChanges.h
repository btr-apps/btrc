#ifndef BTRC_AUDIO_CHANGES_H
#define BTRC_AUDIO_CHANGES_H

/* The system's reports that audio devices or defaults may have changed, for
 * an AudioDeviceWatcher's thread. One process-wide count rises with each
 * report; each watcher remembers the count it last saw. The platform's
 * listeners are registered while at least one watcher is watching. */

/* Starts watching and stores the current count in *seen. Returns 1 when the
 * platform will report, 0 when it cannot. Pair every call with one
 * btrcAudioChangesUnwatch, whatever it returned. */
int btrcAudioChangesWatch(unsigned long long *seen);
/* Waits up to timeoutMillis for the count to move past *seen. Returns 1 and
 * stores the new count when it did, 0 on timeout. Never waits on the Web. */
int btrcAudioChangesAwait(unsigned long long *seen, int timeoutMillis);
void btrcAudioChangesUnwatch(void);

#endif
