/* btrc-native-justification: abi — supplies the POSIX <regex.h> interface MinGW lacks, backed by RegexPolicy.btrc. */
/* First-party POSIX <regex.h> for the MinGW-w64 Windows rows (windows-x86_64,
   windows-aarch64). MinGW-w64 ships no regular-expression engine.

   RegexPolicy.btrc generates the engine with internal linkage. A compiled
   expression can be matched and released by any translation unit.

   Matching follows the C locale every btrc program runs in: each byte is one
   character, and character classes and REG_ICASE cover ASCII only. */
#pragma once

#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef ptrdiff_t regoff_t;

typedef struct re_pattern_buffer {
	size_t re_nsub;
	void *__opaque, *__padding[4];
	size_t __nsub2;
	char __padding2;
} regex_t;

typedef struct {
	regoff_t rm_so;
	regoff_t rm_eo;
} regmatch_t;

#define REG_EXTENDED    1
#define REG_ICASE       2
#define REG_NEWLINE     4
#define REG_NOSUB       8

#define REG_NOTBOL      1
#define REG_NOTEOL      2

#define REG_OK          0
#define REG_NOMATCH     1
#define REG_BADPAT      2
#define REG_ECOLLATE    3
#define REG_ECTYPE      4
#define REG_EESCAPE     5
#define REG_ESUBREG     6
#define REG_EBRACK      7
#define REG_EPAREN      8
#define REG_EBRACE      9
#define REG_BADBR       10
#define REG_ERANGE      11
#define REG_ESPACE      12
#define REG_BADRPT      13

#define REG_ENOSYS      -1

#include "btrc_win_match_bytes.h"
#include "RegexPolicy.generated.h"

_Static_assert(sizeof(regoff_t) == sizeof(int64_t), "Windows regex offset width");

static inline int btrc_win_regcomp(regex_t *restrict re, const char *restrict pattern, int flags)
{
	if (!re || !pattern) return REG_BADPAT;
	memset(re, 0, sizeof *re);
	btrc_win_rx_program *rx = NULL;
	size_t nsub = 0;
	int status = btrc_win_rx_compile(&rx, &nsub, pattern, flags);
	if (status) return status;
	re->re_nsub = nsub;
	re->__opaque = (void *)rx;
	return 0;
}

static inline int btrc_win_regexec(const regex_t *restrict re, const char *restrict subject,
                                   size_t count, regmatch_t *restrict matches, int flags)
{
	if (!re) return REG_BADPAT;
	return btrc_win_rx_exec((const btrc_win_rx_program *)re->__opaque, subject, count, matches, flags);
}

static inline void btrc_win_regfree(regex_t *re)
{
	if (!re) return;
	btrc_win_rx_free((btrc_win_rx_program *)re->__opaque);
	re->__opaque = NULL;
}

/* C-locale diagnostic messages and POSIX regerror buffer-sizing semantics. */
static inline size_t btrc_win_regerror(int code, const regex_t *restrict compiled,
                                       char *restrict buffer, size_t capacity)
{
	static const char *const btrc_win_regex_diagnostics[] = {
		[REG_OK] = "No error",
		[REG_NOMATCH] = "No match",
		[REG_BADPAT] = "Invalid regexp",
		[REG_ECOLLATE] = "Unknown collating element",
		[REG_ECTYPE] = "Unknown character class name",
		[REG_EESCAPE] = "Trailing backslash",
		[REG_ESUBREG] = "Invalid back reference",
		[REG_EBRACK] = "Missing ']'",
		[REG_EPAREN] = "Missing ')'",
		[REG_EBRACE] = "Missing '}'",
		[REG_BADBR] = "Invalid contents of {}",
		[REG_ERANGE] = "Invalid character range",
		[REG_ESPACE] = "Out of memory",
		[REG_BADRPT] = "Repetition not preceded by valid expression",
	};
	(void)compiled;
	const char *description = (unsigned int)code <= REG_BADRPT ? btrc_win_regex_diagnostics[code] : "Unknown error";
	size_t length = strlen(description);
	if (capacity) {
		size_t copied = length < capacity ? length : capacity - 1;
		memcpy(buffer, description, copied);
		buffer[copied] = 0;
	}
	return length + 1;
}

#define regcomp btrc_win_regcomp
#define regexec btrc_win_regexec
#define regfree btrc_win_regfree
#define regerror btrc_win_regerror
