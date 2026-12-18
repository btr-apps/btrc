/* btrc-native-justification: abi - builds the command line and UTF-16 environment
 * block with the runtime's shared Windows launch policy from char* tables (gap G3)
 * and hands CreateProcessW a handle-list attribute, an opaque self-sized record
 * no projection can hold. */
#ifndef BTRC_SYSTEM_PROCESS_DETACHED_LAUNCH_H
#define BTRC_SYSTEM_PROCESS_DETACHED_LAUNCH_H

#include <stddef.h>
#include <windows.h>

/* A command line and environment block ready for CreateProcessW. The
 * DetachedProcess binding owns it as a unique resource. */
typedef struct BtrcDetachedPlanStorage *BtrcDetachedPlan;

/* Packed lists: each entry is followed by one NUL. The first argument is the
 * program's own name. NULL only when memory runs out. */
BtrcDetachedPlan btrcDetachedPlanCreate(const void *arguments, size_t argumentsLength, const void *overrides,
	size_t overridesLength, const void *unset, size_t unsetLength);
void btrcDetachedPlanRelease(BtrcDetachedPlan plan);
/* 0 when the plan is ready, otherwise the Windows error that stopped it. */
DWORD btrcDetachedPlanError(BtrcDetachedPlan plan);
/* Starts the plan with DETACHED_PROCESS in its own process group, handing the
 * program only its three standard handles, and closes the returned process
 * and thread handles. An empty directory is the caller's. Returns 0 with
 * *processId, or the Windows error with *stage: 4 when the handle list cannot
 * be built, 5 when CreateProcessW fails. */
DWORD btrcDetachedPlanStart(BtrcDetachedPlan plan, LPCWSTR image, LPCWSTR directory, HANDLE input, HANDLE output,
	HANDLE error, BOOL breakaway, DWORD *processId, int *stage);

#endif
