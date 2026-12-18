/* btrc-native-justification: abi — exposes the C-locale byte sets from MatchBytesPolicy.btrc to the C pattern interfaces. */
/* C-locale byte sets shared by the Windows pattern and regex interfaces. */
#pragma once

#include <stddef.h>
#include <string.h>

typedef struct { unsigned char bits[32]; } btrc_win_byte_set;

enum btrc_win_list_error {
	btrc_win_list_ok, btrc_win_list_unclosed, btrc_win_list_range,
	btrc_win_list_class, btrc_win_list_collate
};

#include "MatchBytesPolicy.generated.h"

static inline enum btrc_win_list_error btrc_win_parse_list(
	const unsigned char **after, btrc_win_byte_set *set, int shell, int fold)
{
	return (enum btrc_win_list_error)btrc_win_parse_byte_list(after, set, shell, fold);
}
