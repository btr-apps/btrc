#ifndef BTRC_UNIX_PATH_OPERATIONS_H
#define BTRC_UNIX_PATH_OPERATIONS_H

#include <errno.h>
#include <unistd.h>

static inline int btrcUnixHardLink(const char *existing, const char *created) {
    return link(existing, created) == 0 ? 0 : errno;
}

#endif
