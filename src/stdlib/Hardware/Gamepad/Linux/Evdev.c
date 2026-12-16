#include "Evdev.h"
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <stdlib.h>
#include <string.h>
#include <sys/inotify.h>
#include <sys/ioctl.h>
#include <unistd.h>

static const char *evEntry(void *directory) {
    struct dirent *entry = readdir(directory);
    return entry ? entry->d_name : NULL;
}

static int evOpen(const char *path, int writable) {
    return open(path, (writable ? O_RDWR : O_RDONLY) | O_NONBLOCK | O_CLOEXEC);
}

int btrcEvdevCanWrite(int fd) {
    int flags = fcntl(fd, F_GETFL);
    return flags >= 0 && (flags & O_ACCMODE) == O_RDWR;
}

int btrcEvdevIdentity(int fd, int field) {
    struct input_id id;
    if (ioctl(fd, EVIOCGID, &id) < 0) return 0;
    return field == 0 ? id.bustype : (field == 1 ? id.vendor : (field == 2 ? id.product : id.version));
}

char *btrcEvdevName(int fd) {
    char name[256];
    memset(name, 0, sizeof name);
    if (ioctl(fd, EVIOCGNAME(sizeof name - 1), name) < 0) return NULL;
    return strdup(name);
}

static int evBits(int fd, int type, int keys, unsigned char *bits, int capacity) {
    return ioctl(fd, keys ? EVIOCGKEY(capacity) : EVIOCGBIT(type, capacity), bits);
}

static int evProperties(int fd, unsigned char *bits) { return ioctl(fd, EVIOCGPROP(4), bits); }

int btrcEvdevAxis(int fd, int code, int *info) {
    struct input_absinfo axis;
    if (ioctl(fd, EVIOCGABS(code), &axis) < 0) return -1;
    info[0] = axis.value;
    info[1] = axis.minimum;
    info[2] = axis.maximum;
    info[3] = axis.fuzz;
    info[4] = axis.flat;
    return 0;
}

static int evRead(int fd, void *batch, int room) {
    ssize_t got = read(fd, batch, (size_t)room * sizeof(struct input_event));
    if (got < 0) return errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR ? 0 : -1;
    return got == 0 ? -1 : (int)((size_t)got / sizeof(struct input_event));
}

static inline void evFields(void *batch, int index, unsigned *type, unsigned *code, unsigned *value) {
    const struct input_event *event = (const struct input_event *)batch + index;
    *type = event->type;
    *code = event->code;
    *value = (unsigned)event->value;
}

int btrcEvdevGrab(int fd, int grab) {
    return ioctl(fd, EVIOCGRAB, grab ? 1 : 0) == 0;
}

static int evPlay(int fd, int effect, int value) {
    struct input_event event;
    memset(&event, 0, sizeof event);
    event.type = EV_FF;
    event.code = (unsigned short)effect;
    event.value = value;
    return write(fd, &event, sizeof event) == (ssize_t)sizeof event;
}

static int evEffect(int fd, int effect, int strong, int weak, int duration) {
    struct ff_effect description = {0};
    description.type = FF_RUMBLE;
    description.id = (short)effect;
    description.replay.length = (unsigned short)duration;
    description.u.rumble.strong_magnitude = (unsigned short)strong;
    description.u.rumble.weak_magnitude = (unsigned short)weak;
    return ioctl(fd, EVIOCSFF, &description) < 0 ? -1 : description.id;
}

static void evRemove(int fd, int effect) { ioctl(fd, EVIOCRMFF, effect); }

static int evWatch(void) { return inotify_init1(IN_NONBLOCK | IN_CLOEXEC); }

static int evMonitor(int watch, const char *path) {
    return inotify_add_watch(watch, path, IN_CREATE | IN_DELETE | IN_ATTRIB);
}

#include "EvdevPolicy.generated.h"

int btrcEvdevRead(int fd, unsigned char *events, int capacity) {
    struct input_event batch[EV_BATCH];
    return evReadBatch(fd, batch, events, capacity);
}
