/* Exercise packet validation without requiring the host to export DMA-BUFs.
 * Only the sync file request is intercepted, after the real rejection tests. */
#include <linux/dma-buf.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stddef.h>
#include <sys/eventfd.h>
#include <sys/ioctl.h>
#include "DmaBufReceiver.h"

static bool enabled;
void enableTestFence(void) { enabled = true; }
size_t frameSize(void) { return sizeof(BtrcDmaBufFrame); }

int __real_ioctl(int fd, unsigned long request, ...);
int __wrap_ioctl(int fd, unsigned long request, ...) {
    va_list args;
    va_start(args, request);
    struct dma_buf_export_sync_file *sync = va_arg(args, struct dma_buf_export_sync_file *);
    va_end(args);
    if (!enabled || request != DMA_BUF_IOCTL_EXPORT_SYNC_FILE) { return __real_ioctl(fd, request, sync); }
    sync->fd = eventfd(1, EFD_CLOEXEC);
    return sync->fd < 0 ? -1 : 0;
}
