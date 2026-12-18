/* btrc-native-justification: abi — supplies the POSIX <fnmatch.h> interface MinGW lacks, backed by FnmatchPolicy.btrc. */
/* POSIX shell patterns for the Windows overlay, operating on C-locale bytes. */
#pragma once

#define FNM_PATHNAME    0x1
#define FNM_NOESCAPE    0x2
#define FNM_PERIOD      0x4
#define FNM_LEADING_DIR 0x8
#define FNM_CASEFOLD    0x10
#define FNM_FILE_NAME   FNM_PATHNAME

#define FNM_NOMATCH 1
#define FNM_NOSYS   (-1)

#include "btrc_win_match_bytes.h"

#include "FnmatchPolicy.generated.h"

#define fnmatch btrc_win_fnmatch
