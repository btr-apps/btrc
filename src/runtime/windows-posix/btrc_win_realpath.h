/* btrc-native-justification: abi — implements POSIX realpath over Win32 handles and wide paths for generated C. */
/* Dynamic, reparse-aware Windows implementation of POSIX realpath. */
#pragma once

#include <direct.h>
#include <errno.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

#include "btrc_win_errors.h"

/* Keep windows.h out of generated translation units. These declarations use
   the exact Win32 ABI types needed by this seam; the supported target is
   x86_64-windows-gnu, where system functions use the platform convention. */
struct _SECURITY_ATTRIBUTES;
void *CreateFileW(const wchar_t *name, unsigned long access,
                  unsigned long sharing, struct _SECURITY_ATTRIBUTES *security,
                  unsigned long creation, unsigned long flags,
                  void *template_file);
unsigned long GetFinalPathNameByHandleW(void *file, wchar_t *path,
                                        unsigned long capacity,
                                        unsigned long flags);
int CloseHandle(void *object);
/* glob.h's existence and GLOB_MARK check; declared here, before any
   windows.h a unit includes, like the declarations around it. */
unsigned long GetFileAttributesW(const wchar_t *name);
/* Platform.programName's source. windows.h spells the module handle
   `struct HINSTANCE__ *`; NULL names the process's own executable. */
struct HINSTANCE__;
wchar_t *GetCommandLineW(void);
unsigned long GetModuleFileNameW(struct HINSTANCE__ *module, wchar_t *path,
                                 unsigned long capacity);
int MultiByteToWideChar(unsigned int code_page, unsigned long flags,
                        const char *input, int input_length,
                        wchar_t *output, int output_length);
int WideCharToMultiByte(unsigned int code_page, unsigned long flags,
                        const wchar_t *input, int input_length,
                        char *output, int output_length,
                        const char *default_character,
                        int *used_default_character);

#define BTRC_WIN_INVALID_HANDLE ((void *)(intptr_t)-1)
#define BTRC_WIN_FILE_READ_ATTRIBUTES 0x00000080UL
#define BTRC_WIN_FILE_SHARE_ALL 0x00000007UL
#define BTRC_WIN_OPEN_EXISTING 3UL
#define BTRC_WIN_FILE_FLAG_BACKUP_SEMANTICS 0x02000000UL

static inline int btrc_win_path_status(void) {
    unsigned long error = BTRC_WIN_GET_LAST_ERROR();
    return error ? (int)error : 87;
}

static inline wchar_t *btrc_win_current_directory(void) { return _wgetcwd(NULL, 1); }
static inline void btrc_win_path_range(void) { errno = ERANGE; }

static inline void *btrc_win_open_directory(const wchar_t *path) {
    void *file = CreateFileW(path, BTRC_WIN_FILE_READ_ATTRIBUTES,
        BTRC_WIN_FILE_SHARE_ALL, NULL, BTRC_WIN_OPEN_EXISTING,
        BTRC_WIN_FILE_FLAG_BACKUP_SEMANTICS, NULL);
    return file == BTRC_WIN_INVALID_HANDLE ? NULL : file;
}

#include "WinPathPolicy.generated.h"
