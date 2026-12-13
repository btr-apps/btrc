#ifndef BTRC_SYSTEM_PROCESS_DETACHED_SPAWN_H
#define BTRC_SYSTEM_PROCESS_DETACHED_SPAWN_H

/* Starting a program that outlives its parent.
 *
 * The child runs in its own session (POSIX) or process group with no
 * console (Windows), reads the null device, and writes standard output and
 * standard error to the null device or to files opened for appending. No
 * process is left for the caller to wait for: on POSIX an intermediate child
 * starts the program and exits at once, and the caller reaps it before the
 * call returns; on Windows the call closes its process and thread handles.
 *
 * Lists cross as packed text: each entry is followed by one NUL byte, so
 * `length` counts every byte including the NULs. */

/* What a failed call was doing, for btrcDetachedSpawnLastStage. */
enum {
	BTRC_DETACHED_STAGE_NONE = 0,
	BTRC_DETACHED_STAGE_OUTPUT = 1,
	BTRC_DETACHED_STAGE_ERROR = 2,
	BTRC_DETACHED_STAGE_DIRECTORY = 3,
	BTRC_DETACHED_STAGE_START = 4,
	BTRC_DETACHED_STAGE_EXECUTE = 5,
	BTRC_DETACHED_STAGE_ARGUMENTS = 6
};

/* Starts `path` with the packed `arguments` (the first is the program's own
 * name), the inherited environment less the packed `unset` names and with the
 * packed `NAME=value` overrides, in `directory` (empty for the caller's). An
 * empty `outputPath` or `errorPath` is the null device; the same path for both
 * shares one open file. Returns the process id, or 0 with the stage and the
 * system error kept for this thread. Returns only once the program has
 * started: an exec failure is reported here, not by an exit status. */
int btrcDetachedSpawn(const char *path, const char *arguments, int argumentsLength, const char *overrides, int overridesLength, const char *unset, int unsetLength, const char *directory, const char *outputPath, const char *errorPath);
/* The stage of this thread's last failed call, a BTRC_DETACHED_STAGE value. */
int btrcDetachedSpawnLastStage(void);
/* The errno (POSIX) or GetLastError (Windows) value of that failure. */
int btrcDetachedSpawnLastError(void);
/* Text for a system error value from btrcDetachedSpawnLastError. */
const char *btrcDetachedSpawnErrorText(int error);

#endif
