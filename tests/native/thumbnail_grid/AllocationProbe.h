#ifndef BTRC_TEST_THUMBNAIL_ALLOCATION_PROBE_H
#define BTRC_TEST_THUMBNAIL_ALLOCATION_PROBE_H

/* Counts calls into the C allocator while armed: those made by the thread
 * that armed the probe, and those made by every thread. On glibc it replaces
 * malloc and its relatives; on macOS it installs libmalloc's malloc_logger
 * hook. Elsewhere it counts nothing and reports that it is unavailable. */
int thumbnailProbeAvailable(void);
void thumbnailProbeArm(void);
void thumbnailProbeDisarm(void);
long thumbnailProbeThreadCalls(void);
long thumbnailProbeAllCalls(void);

#endif
