/* btrc-native-justification: abi - selects the glibc and FUSE kernel declarations Linux.LinuxUserspace binds, and adapts the three calls whose argument shapes no projection expresses: mount's options travel as const void*, and the two backing ioctls take a record pointer and a scalar out pointer through one variadic tail. */
#pragma once

#include <errno.h>
#include <fcntl.h>
#include <linux/fuse.h>
#include <stdint.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <unistd.h>

static inline int btrcFuseMountWithOptions(const char *source, const char *directory, const char *type, unsigned long flags, const char *options) {
	return mount(source, directory, type, flags, options);
}

static inline int btrcFuseBackingOpen(int device, int descriptor) {
	struct fuse_backing_map map = {.fd = descriptor};
	return ioctl(device, FUSE_DEV_IOC_BACKING_OPEN, &map);
}

static inline int btrcFuseBackingClose(int device, int id) {
	uint32_t value = (uint32_t)id;
	return ioctl(device, FUSE_DEV_IOC_BACKING_CLOSE, &value);
}
