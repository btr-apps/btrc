/* btrc-native-justification: abi - selects the POSIX scheduling headers and the
 * configured-route sink for the Linux.LinuxAudioDevice binding. The worker's
 * clock and scheduling policy live in LinuxAudioDevice.btrc. */
#ifndef BTRC_AUDIO_LINUX_AUDIO_WORKER_H
#define BTRC_AUDIO_LINUX_AUDIO_WORKER_H
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif
#include "ConfiguredPcm.h"
#include <pthread.h>
#include <sched.h>
#endif
