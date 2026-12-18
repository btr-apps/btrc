/* btrc-native-justification: abi — the umbrella of the SDK headers
 * Win32Look.btrc binds, plus ntdll's RtlGetVersion, which only the driver
 * kit's headers declare. */
#ifndef BTRC_WIN32_LOOK_H
#define BTRC_WIN32_LOOK_H

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <dwmapi.h>
#include <uxtheme.h>

/* GetVersionEx answers what the program's manifest claims; ntdll answers
 * what is installed. */
NTSYSAPI LONG NTAPI RtlGetVersion(OSVERSIONINFOW* lpVersionInformation);

#endif
