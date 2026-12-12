#ifndef BTRC_ANDROID_COMPOSITE_PROBE_H
#define BTRC_ANDROID_COMPOSITE_PROBE_H

/* The named activity or its own focused popup only. 0 means wait for
 * layout, 1 means sent, -1 means a failed check or refused delivery. */
int androidCompositeAction(const char *title, const char *action, double x, double y);

#endif
