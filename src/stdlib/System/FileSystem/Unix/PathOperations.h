#ifndef BTRC_UNIX_PATH_OPERATIONS_H
#define BTRC_UNIX_PATH_OPERATIONS_H

#include <unistd.h>

static inline int btrcUnixHardLink(const char *existing, const char *created) {
    return link(existing, created);
}

#endif
