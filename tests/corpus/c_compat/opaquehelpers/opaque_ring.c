/* Raw C with no btrc declaration, so btrc types none of its results.
 * c_compat/OpaqueCallReturnAcrossOwnedLocal.btrc imports it, which splices it
 * as an #include of its absolute path. */
#ifndef OPAQUE_RING_C
#define OPAQUE_RING_C

#include <stdint.h>
#include <string.h>

struct OpaqueRing {
    size_t pathLength;
    uint32_t capacity;
};

static inline int opaque_ring_create(struct OpaqueRing *ring, const char *path, uint32_t capacity) {
    memset(ring, 0, sizeof(*ring));
    if (!path || capacity < 2u) return 0;
    ring->pathLength = strlen(path);
    ring->capacity = capacity;
    return 1;
}

static inline int opaque_ring_measure(const char *path, uint32_t extra) { return (int)(strlen(path) + extra); }

#endif
