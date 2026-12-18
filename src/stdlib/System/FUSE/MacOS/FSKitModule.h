/* btrc-native-justification: abi - selects the libc identity calls MacOS.FSKitUserspace binds and declares the FSKit availability probe in FSKitModule.m. */
#ifndef BTRC_FSKIT_MODULE_H
#define BTRC_FSKIT_MODULE_H
#include <errno.h>
#include <unistd.h>

/* Bit 0: the BTRC FSKit module is installed and enabled (macOS 15.4 and
 * later). Bit 1: FSKit takes path resources (macOS 26). Bit 2: FSKit
 * reports caller credentials and uncached data (macOS 27). */
int btrcFSKitFeatures(void);
#endif
