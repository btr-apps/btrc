/* btrc-native-justification: hardware - evdev ioctl numbers are function-like
 * macros that encode the size of their argument records, and input_event and
 * ff_effect have kernel-defined layouts, so each request is one adapter over
 * scalars and byte spans. Linux/GamepadProvider.btrc owns every decision. */
#ifndef BTRC_STDLIB_GAMEPAD_EVDEV_H
#define BTRC_STDLIB_GAMEPAD_EVDEV_H
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <sys/inotify.h>
#include <sys/ioctl.h>
#include <unistd.h>

/* The provider decodes input_event records from bytes at these offsets. The
 * timestamp in front of them is as wide as the kernel's time_t. */
_Static_assert(__BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__, "event words are read little-endian");
enum {
    BTRC_EVDEV_EVENT_BYTES = sizeof(struct input_event),
    BTRC_EVDEV_AT_TYPE = offsetof(struct input_event, type),
    BTRC_EVDEV_AT_CODE = offsetof(struct input_event, code),
    BTRC_EVDEV_AT_VALUE = offsetof(struct input_event, value),
    BTRC_EVDEV_WATCH_MASK = IN_CREATE | IN_DELETE | IN_ATTRIB
};

/* A node opened nonblocking and close-on-exec; -errno on failure. */
static inline int btrcEvdevOpen(const char *path, int writable) {
    int fd = open(path, (writable ? O_RDWR : O_RDONLY) | O_NONBLOCK | O_CLOEXEC);
    return fd < 0 ? -errno : fd;
}

/* Bytes read, or -errno. Zero means the device is gone. */
static inline int btrcEvdevDrain(int fd, uint8_t *bytes, int capacity) {
    ssize_t got = read(fd, bytes, (size_t)capacity);
    return got < 0 ? -errno : (int)got;
}

/* EVIOCGID field: 0 bus, 1 vendor, 2 product, 3 version; 0 on failure. */
static inline int btrcEvdevIdentity(int fd, int field) {
    struct input_id id;
    if (ioctl(fd, EVIOCGID, &id) < 0) return 0;
    return field == 0 ? id.bustype : (field == 1 ? id.vendor : (field == 2 ? id.product : id.version));
}

/* The name, NUL-terminated within capacity; negative on failure. */
static inline int btrcEvdevName(int fd, char *name, int capacity) {
    if (capacity <= 1) return -1;
    memset(name, 0, (size_t)capacity);
    return ioctl(fd, EVIOCGNAME(capacity - 1), name);
}

/* EVIOCGBIT of one event type, EVIOCGKEY of held keys and EVIOCGPROP:
 * the bytes the kernel filled, or negative. */
static inline int btrcEvdevBits(int fd, int type, uint8_t *bits, int capacity) {
    return ioctl(fd, EVIOCGBIT(type, capacity), bits);
}

static inline int btrcEvdevKeys(int fd, uint8_t *bits, int capacity) {
    return ioctl(fd, EVIOCGKEY(capacity), bits);
}

static inline int btrcEvdevProperties(int fd, uint8_t *bits, int capacity) {
    return ioctl(fd, EVIOCGPROP(capacity), bits);
}

/* EVIOCGABS as five little-endian 32-bit words: value, minimum, maximum,
 * fuzz, flat; 0 on success. */
static inline int btrcEvdevAxis(int fd, int code, uint8_t *info, int bytes) {
    struct input_absinfo axis;
    if (bytes < 20 || ioctl(fd, EVIOCGABS(code), &axis) < 0) return -1;
    int32_t words[5] = {axis.value, axis.minimum, axis.maximum, axis.fuzz, axis.flat};
    memcpy(info, words, sizeof words);
    return 0;
}

static inline int btrcEvdevGrab(int fd, int grab) {
    return ioctl(fd, EVIOCGRAB, grab ? 1 : 0);
}

/* Uploads an FF_RUMBLE effect, replacing `effect` unless it is -1; the
 * effect id, or negative. Magnitudes and duration are already clamped. */
static inline int btrcEvdevUpload(int fd, int effect, int strong, int weak, int milliseconds) {
    struct ff_effect description;
    memset(&description, 0, sizeof description);
    description.type = FF_RUMBLE;
    description.id = (short)effect;
    description.replay.length = (unsigned short)milliseconds;
    description.u.rumble.strong_magnitude = (unsigned short)strong;
    description.u.rumble.weak_magnitude = (unsigned short)weak;
    return ioctl(fd, EVIOCSFF, &description) < 0 ? -1 : description.id;
}

static inline int btrcEvdevErase(int fd, int effect) {
    return ioctl(fd, EVIOCRMFF, effect);
}

/* Writes one EV_FF event: value 1 plays the effect, 0 stops it. 1 when the
 * whole record was written. */
static inline int btrcEvdevPlay(int fd, int effect, int value) {
    struct input_event event;
    memset(&event, 0, sizeof event);
    event.type = EV_FF;
    event.code = (unsigned short)effect;
    event.value = value;
    return write(fd, &event, sizeof event) == (ssize_t)sizeof event;
}

#endif
