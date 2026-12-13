#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "../../Shim/ShimBuiltinNames.h"
#include "Platform.h"
#include "Client.h"
#include "WirePrivate.h"
#include "../SharedFrame.h"
#include "../DmaBufReceiver.h"
#include "SharedFrameCapture.h"
#include "../../EmbeddedWebHost/BtrcEmbeddedWebHost.h"
#include <errno.h>
#include <fcntl.h>
#include <linux/dma-buf.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

/* A shared frame reaches the screen one of two ways.
 *
 * A linear XRGB or ARGB frame in system memory is mapped and sampled by the
 * software scene, as every other picture is.
 *
 * Any other frame stays where its producer put it. The compositor imports
 * its planes through zwp_linux_dmabuf_v1 and shows them on a child surface
 * over the view's place in the window; no pixel is read or copied here. That
 * needs the compositor to offer the frame's format with its modifier, and
 * wp_viewporter and wl_subcompositor to place it. Without any of those the
 * frame is refused, which is what happened to every such frame before.
 *
 * A capture cannot read the child surface back from the compositor, so it
 * reads the frame itself through the view's reader (SharedFrameCapture.c)
 * and draws it where the scene places the view.
 *
 * A frame with a release point (DmaBufReceiver.h) is released once nothing
 * reads it: the view has a newer frame, and the compositor has released the
 * wl_buffer it was last committed in, or the software scene has unmapped it.
 *
 * Application thread throughout. */

/* DRM fourcc numbers are little-endian even on big-endian hosts. */
enum { XRGB8888 = 0x34325258, ARGB8888 = 0x34325241 };
/* Frames held for a handler that has been told about them and not shown yet,
 * compositor buffers kept for one view, and how long a compositor answer is
 * waited for. */
enum { HELD_LIMIT = 2, BUFFER_LIMIT = 8, ANSWER_MS = 1000 };

/* ---- What the compositor imports ---- */

typedef struct {
    uint32_t format;
    uint64_t modifier;
} Pair;

typedef struct {
    Pair *items;
    size_t count, capacity;
} Pairs;

/* One connection's zwp_linux_dmabuf_v1. Version 3 lists each format with
 * each modifier as an event on the global. Version 4 sends feedback instead:
 * a table of pairs in shared memory and tranches of indices into it, closed
 * by `done`, and sent again whenever the compositor's answer changes. */
static struct {
    BtrcWaylandDisplay *display;
    bool searched;
    uint32_t registry, name, version, global, feedback;
    Pairs offered, arriving;
    void *table;
    size_t tableSize;
} imports;

static void addPair(Pairs *pairs, uint32_t format, uint64_t modifier) {
    for (size_t i = 0; i < pairs->count; i++) {
        if (pairs->items[i].format == format && pairs->items[i].modifier == modifier) { return; }
    }
    if (pairs->count == pairs->capacity) {
        size_t capacity = pairs->capacity ? pairs->capacity * 2 : 64;
        Pair *grown = reallocarray(pairs->items, capacity, sizeof *grown);
        if (!grown) { return; }
        pairs->items = grown;
        pairs->capacity = capacity;
    }
    pairs->items[pairs->count++] = (Pair){format, modifier};
}

static void forgetImports(void) {
    free(imports.offered.items);
    free(imports.arriving.items);
    if (imports.table) { munmap(imports.table, imports.tableSize); }
    memset(&imports, 0, sizeof imports);
}

static bool dmabufEvent(void *owner, uint32_t id, unsigned opcode, BtrcWaylandEvent *event) {
    (void)owner;
    (void)id;
    uint32_t format = btrcWaylandUint(event);
    if (opcode == 0) { return event->valid; } /* format: says nothing about modifiers */
    if (opcode != 1) { return false; }
    uint64_t high = btrcWaylandUint(event), low = btrcWaylandUint(event);
    if (!event->valid) { return false; }
    addPair(&imports.offered, format, high << 32 | low);
    return true;
}

static bool feedbackEvent(void *owner, uint32_t id, unsigned opcode, BtrcWaylandEvent *event) {
    (void)owner;
    (void)id;
    if (opcode == 0) { /* done: the round that just arrived replaces the last */
        Pairs previous = imports.offered;
        imports.offered = imports.arriving;
        previous.count = 0;
        imports.arriving = previous;
        return true;
    }
    if (opcode == 1) { /* format_table */
        int fd = btrcWaylandFd(event);
        uint32_t size = btrcWaylandUint(event);
        if (!event->valid || fd < 0) { if (fd >= 0) { close(fd); } return false; }
        if (imports.table) { munmap(imports.table, imports.tableSize); imports.table = NULL; imports.tableSize = 0; }
        void *table = size ? mmap(NULL, size, PROT_READ, MAP_PRIVATE, fd, 0) : MAP_FAILED;
        close(fd);
        if (table != MAP_FAILED) { imports.table = table; imports.tableSize = size; }
        return true;
    }
    if (opcode == 2 || opcode == 4) { /* main_device, tranche_target_device */
        uint32_t size;
        (void)btrcWaylandArray(event, &size);
        return event->valid;
    }
    if (opcode == 3) { return true; } /* tranche_done: every tranche is importable */
    if (opcode == 5) { /* tranche_formats: 16-bit indices of 16-byte table entries */
        uint32_t size;
        const unsigned char *indices = btrcWaylandArray(event, &size);
        if (!event->valid) { return false; }
        for (uint32_t i = 0; indices && i + 2 <= size; i += 2) {
            uint16_t index;
            memcpy(&index, indices + i, sizeof index);
            if (((size_t)index + 1) * 16 > imports.tableSize) { continue; }
            const unsigned char *entry = (const unsigned char *)imports.table + (size_t)index * 16;
            uint32_t format;
            uint64_t modifier;
            memcpy(&format, entry, sizeof format);
            memcpy(&modifier, entry + 8, sizeof modifier);
            addPair(&imports.arriving, format, modifier);
        }
        return true;
    }
    if (opcode == 6) { (void)btrcWaylandUint(event); return event->valid; } /* tranche_flags */
    return false;
}

static bool importRegistryEvent(void *owner, uint32_t id, unsigned opcode, BtrcWaylandEvent *event) {
    (void)owner;
    (void)id;
    uint32_t name = btrcWaylandUint(event);
    if (opcode == 1) { /* global_remove: the compositor stopped importing */
        if (name == imports.name) { imports.name = 0; imports.offered.count = 0; }
        return event->valid;
    }
    if (opcode) { return false; }
    const char *interface = btrcWaylandString(event);
    uint32_t version = btrcWaylandUint(event);
    if (!event->valid) { return false; }
    if (strcmp(interface, "zwp_linux_dmabuf_v1") || imports.global || version < 3) { return true; }
    BtrcWaylandWire *wire = event->wire;
    imports.version = version < 4 ? version : 4;
    uint32_t global = btrcWaylandObject(wire, "zwp_linux_dmabuf_v1", NULL, dmabufEvent, 0);
    if (!global || !btrcWaylandSend(wire, imports.registry, 0, "usuu", name, "zwp_linux_dmabuf_v1", imports.version, global)) { return true; }
    imports.global = global;
    imports.name = name;
    if (imports.version >= 4) {
        /* format_table carries a descriptor. */
        imports.feedback = btrcWaylandObject(wire, "zwp_linux_dmabuf_feedback_v1", NULL, feedbackEvent, 1u << 1);
        if (!imports.feedback || !btrcWaylandSend(wire, imports.global, 2, "u", imports.feedback)) { imports.feedback = 0; }
    }
    return true;
}

static bool answered(void *owner, uint32_t id, unsigned opcode, BtrcWaylandEvent *event) {
    if (opcode != 0) { return false; }
    (void)btrcWaylandUint(event);
    *(bool *)owner = true;
    btrcWaylandRetire(event->wire, id);
    return true;
}

/* Wait until the compositor has answered everything sent so far. A wake from
 * another thread that arrives meanwhile is raised again for the event loop. */
static bool settle(BtrcWaylandWire *wire) {
    bool done = false, woken = false;
    uint32_t callback = btrcWaylandObject(wire, "wl_callback", &done, answered, 0);
    if (!callback || !btrcWaylandSend(wire, 1, 0, "u", callback)) { return false; }
    long long deadline = btrcWaylandMilliseconds() + ANSWER_MS;
    while (!done) {
        long long remaining = deadline - btrcWaylandMilliseconds();
        int result = remaining > 0 ? btrcWaylandPoll(wire, (int)remaining) : -1;
        if (result < 0) { btrcWaylandRetire(wire, callback); break; }
        if (result == 2) { woken = true; }
    }
    if (woken) { btrcWaylandWake(wire); }
    return done;
}

/* Learn once per connection what the compositor imports. Its own registry
 * lists the global; a second answer carries the pairs. */
static void negotiate(BtrcWaylandDisplay *display) {
    if (imports.display != display) { forgetImports(); imports.display = display; }
    if (imports.searched) { return; }
    imports.searched = true;
    BtrcWaylandWire *wire = display->wire;
    imports.registry = btrcWaylandObject(wire, "wl_registry", NULL, importRegistryEvent, 0);
    if (!imports.registry || !btrcWaylandSend(wire, 1, 1, "u", imports.registry) || !settle(wire)) { return; }
    if (imports.global) { settle(wire); }
}

static bool offered(BtrcWaylandDisplay *display, const BtrcDmaBufHeader *header) {
    negotiate(display);
    if (!imports.global || !imports.name) { return false; }
    for (size_t i = 0; i < imports.offered.count; i++) {
        if (imports.offered.items[i].format == header->fourcc && imports.offered.items[i].modifier == header->modifier) { return true; }
    }
    return false;
}

/* ---- One view ---- */

typedef struct Buffer {
    struct Buffer *next;
    uint32_t object;
    BtrcDmaBufHeader layout;
    ino_t inode[4];
    /* Plane zero, held so the kernel cannot give its inode to another buffer. */
    int descriptor;
    /* Committed and not yet released by the compositor, and the release
     * point of the frame last committed in it, held until then. */
    bool busy;
    BtrcDmaBufLease *lease;
    bool refused;
    unsigned long used;
} Buffer;

typedef struct ReadMapping {
    void *memory;
    size_t length;
    int descriptor;
    BtrcDmaBufLease *lease;
    int refs;
} ReadMapping;

struct BtrcLinuxFrameView {
    struct BtrcLinuxFrameView *next;
    BtrcShimControl *picture;
    unsigned id;
    BtrcDmaBufReceiver *receiver;
    int width, height;
    unsigned long long bufferId;
    /* Announcing: frames read ahead for the handler, oldest first. */
    bool announcing;
    unsigned window, announcements;
    BtrcDmaBufFrame held[HELD_LIMIT];
    int heldCount;
    /* Current linear mapping kept for late-attaching zero-copy mirrors. */
    ReadMapping *linearMapping;
    BtrcDmaBufHeader linearHeader;
    /* Zero-copy mirror tree: mirrors share the primary's backing memory or DMA-BUF lease. */
    struct BtrcLinuxFrameView *mirrorSource;
    struct BtrcLinuxFrameView *mirrors;
    struct BtrcLinuxFrameView *nextMirror;
    /* The frame the compositor reads, kept so it can be imported again when
     * the view moves to another window. `fresh` says it has not been
     * committed yet. */
    bool direct, fresh;
    /* An accepted datagram might still fail import or presentation. */
    bool skipped;
    BtrcDmaBufFrame current;
    /* The child surface and the window it belongs to. */
    BtrcWaylandDisplay *display;
    uint32_t hostId, hostSurface;
    uint32_t surface, subsurface, viewport;
    /* When the child surface was made: a new subsurface goes above its
     * siblings, so a later one stacks higher. */
    unsigned long long stacking;
    Buffer *buffers, *attached;
    unsigned long clock;
    bool placed;
    int x, y, wide, high;
    int32_t sourceX, sourceY, sourceWide, sourceHigh;
    BtrcLinuxFrameReader reader;
};

static BtrcLinuxFrameView *views;
/* Every announcing view's socket, armed for one report. The set itself is a
 * member of the wire's auxiliary set, which the event loop sleeps on. */
static int watch = -1;
static bool pumping;

static void destroyObject(BtrcWaylandWire *wire, uint32_t *object) {
    if (*object) { btrcWaylandSend(wire, *object, 0, ""); btrcWaylandRetire(wire, *object); }
    *object = 0;
}

static void freeBuffer(BtrcLinuxFrameView *view, Buffer *buffer, bool send) {
    Buffer **where = &view->buffers;
    while (*where && *where != buffer) { where = &(*where)->next; }
    if (*where) { *where = buffer->next; }
    if (view->attached == buffer) { view->attached = NULL; }
    if (send) { destroyObject(view->display->wire, &buffer->object); }
    if (buffer->descriptor >= 0) { close(buffer->descriptor); }
    btrcDmaBufLetGo(buffer->lease);
    free(buffer);
}

/* wl_buffer.release: the compositor has stopped reading the planes. */
static bool bufferEvent(void *owner, uint32_t id, unsigned opcode, BtrcWaylandEvent *event) {
    (void)id;
    (void)event;
    if (opcode) { return false; }
    Buffer *buffer = owner;
    if (!buffer) { return true; }
    buffer->busy = false;
    btrcDmaBufLetGo(buffer->lease);
    buffer->lease = NULL;
    return true;
}

/* zwp_linux_buffer_params_v1.failed: the compositor could not import. */
static bool paramsEvent(void *owner, uint32_t id, unsigned opcode, BtrcWaylandEvent *event) {
    (void)id;
    if (opcode == 0) { (void)btrcWaylandUint(event); return event->valid; }
    if (opcode != 1) { return false; }
    *(bool *)owner = true;
    return true;
}

/* wl_surface: outputs and preferred scale, which the toplevel already tracks. */
static bool childEvent(void *owner, uint32_t id, unsigned opcode, BtrcWaylandEvent *event) {
    (void)owner;
    (void)id;
    if (opcode > 3) { return false; }
    (void)btrcWaylandUint(event);
    return true;
}

/* Let go of the child surface and every buffer. `send` is false when the
 * connection the objects lived on has closed. */
static void dropChild(BtrcLinuxFrameView *view, bool send) {
    while (view->buffers) { freeBuffer(view, view->buffers, send); }
    if (send && view->surface) {
        BtrcWaylandWire *wire = view->display->wire;
        destroyObject(wire, &view->viewport);
        destroyObject(wire, &view->subsurface);
        destroyObject(wire, &view->surface);
    }
    view->surface = view->subsurface = view->viewport = 0;
    view->display = NULL;
    view->hostId = view->hostSurface = 0;
    view->placed = false;
}

static bool sameConnection(const BtrcLinuxFrameView *view) {
    return view->display && view->display == btrcWaylandPlatformDisplay();
}

static void hide(BtrcLinuxFrameView *view) {
    if (!view->surface || !view->placed) { return; }
    BtrcWaylandWire *wire = view->display->wire;
    btrcWaylandSend(wire, view->surface, 1, "uii", 0u, 0, 0);
    btrcWaylandSend(wire, view->surface, 6, "");
    view->attached = NULL;
    view->placed = false;
}

static void releaseCurrent(BtrcLinuxFrameView *view) {
    if (view->direct) { btrcDmaBufRelease(&view->current); }
    view->direct = view->fresh = false;
}

/* Stop showing a direct frame. */
static void leaveDirect(BtrcLinuxFrameView *view) {
    releaseCurrent(view);
    if (!view->surface) { return; }
    if (sameConnection(view)) { hide(view); }
    else { dropChild(view, false); }
}

static bool sameBuffer(const Buffer *buffer, const BtrcDmaBufFrame *frame, const ino_t inode[4]) {
    const BtrcDmaBufHeader *a = &buffer->layout, *b = &frame->header;
    if (a->width != b->width || a->height != b->height || a->fourcc != b->fourcc ||
        a->modifier != b->modifier || a->planes != b->planes) { return false; }
    for (uint32_t i = 0; i < a->planes; i++) {
        if (a->plane[i].stride != b->plane[i].stride || a->plane[i].offset != b->plane[i].offset ||
            buffer->inode[i] != inode[i]) { return false; }
    }
    return true;
}

/* The compositor's buffer for the frame's planes: the one made for the same
 * planes before, or a new one. A producer that draws into a few buffers in
 * turn costs one import each, then nothing. */
static Buffer *bufferFor(BtrcLinuxFrameView *view, const BtrcDmaBufFrame *frame, bool *waiting) {
    *waiting = false;
    ino_t inode[4] = {0};
    for (uint32_t i = 0; i < frame->header.planes; i++) {
        struct stat info;
        if (fstat(frame->fd[i], &info)) { return NULL; }
        inode[i] = info.st_ino;
    }
    size_t count = 0;
    Buffer *oldest = NULL;
    for (Buffer *buffer = view->buffers; buffer; buffer = buffer->next) {
        if (sameBuffer(buffer, frame, inode)) { return buffer->refused ? NULL : buffer; }
        count++;
        if (!buffer->busy && buffer != view->attached && (!oldest || buffer->used < oldest->used)) { oldest = buffer; }
    }
    /* Reserve a slot before importing, including for a cached refusal. If
     * every slot is busy, keep the child visible. The event loop retries
     * the latest complete frame after wl_buffer.release. */
    if (count >= BUFFER_LIMIT) {
        if (!oldest) { *waiting = true; return NULL; }
        freeBuffer(view, oldest, true);
    }
    BtrcWaylandWire *wire = view->display->wire;
    Buffer *buffer = calloc(1, sizeof *buffer);
    if (!buffer) { return NULL; }
    buffer->layout = frame->header;
    memcpy(buffer->inode, inode, sizeof inode);
    buffer->descriptor = fcntl(frame->fd[0], F_DUPFD_CLOEXEC, 0);
    buffer->next = view->buffers;
    view->buffers = buffer;
    bool failed = false;
    uint32_t params = btrcWaylandObject(wire, "zwp_linux_buffer_params_v1", &failed, paramsEvent, 0);
    bool sent = buffer->descriptor >= 0 && params && btrcWaylandSend(wire, imports.global, 1, "u", params);
    for (uint32_t i = 0; sent && i < frame->header.planes; i++) {
        sent = btrcWaylandSend(wire, params, 1, "huuuuu", frame->fd[i], i, frame->header.plane[i].offset,
                               frame->header.plane[i].stride, (uint32_t)(frame->header.modifier >> 32),
                               (uint32_t)frame->header.modifier);
    }
    if (sent) {
        buffer->object = btrcWaylandObject(wire, "wl_buffer", buffer, bufferEvent, 0);
        sent = buffer->object && btrcWaylandSend(wire, params, 3, "uiiuu", buffer->object, (int32_t)frame->header.width,
                                                 (int32_t)frame->header.height, frame->header.fourcc, 0u);
    }
    /* A compositor that cannot import says so on the parameters. Hear it
     * before the buffer is attached to anything. */
    bool heard = sent && settle(wire);
    if (params) { destroyObject(wire, &params); }
    if (!heard) { freeBuffer(view, buffer, true); return NULL; }
    buffer->used = ++view->clock;
    if (failed) {
        /* Remember the planes so the next frame in them is not tried again. */
        buffer->refused = true;
        destroyObject(wire, &buffer->object);
        return NULL;
    }
    return buffer;
}

static bool makeChild(BtrcLinuxFrameView *view, BtrcWaylandDisplay *display, BtrcWaylandWindow *parent) {
    BtrcWaylandWire *wire = display->wire;
    if (!display->compositor || !display->viewporter || !display->subcompositorName) { return false; }
    if (!display->subcompositor) {
        uint32_t id = btrcWaylandObject(wire, "wl_subcompositor", display, NULL, 0);
        if (!id || !btrcWaylandSend(wire, display->registry, 0, "usuu", display->subcompositorName, "wl_subcompositor", 1u, id)) { return false; }
        display->subcompositor = id;
    }
    view->display = display;
    view->hostId = parent->id;
    view->hostSurface = parent->surface;
    static unsigned long long childrenMade;
    view->stacking = ++childrenMade;
    view->surface = btrcWaylandObject(wire, "wl_surface", view, childEvent, 0);
    bool made = view->surface && btrcWaylandSend(wire, display->compositor, 0, "u", view->surface);
    if (made) {
        view->subsurface = btrcWaylandObject(wire, "wl_subsurface", view, NULL, 0);
        made = view->subsurface && btrcWaylandSend(wire, display->subcompositor, 1, "uuu", view->subsurface, view->surface, parent->surface) &&
               btrcWaylandSend(wire, view->subsurface, 5, ""); /* frames commit without the parent */
    }
    if (made) {
        /* An empty input region: the pointer goes to the window underneath. */
        uint32_t region = btrcWaylandObject(wire, "wl_region", NULL, NULL, 0);
        made = region && btrcWaylandSend(wire, display->compositor, 1, "u", region) && btrcWaylandSend(wire, view->surface, 5, "u", region);
        destroyObject(wire, &region);
    }
    if (made) {
        view->viewport = btrcWaylandObject(wire, "wp_viewport", view, NULL, 0);
        made = view->viewport && btrcWaylandSend(wire, display->viewporter, 1, "uu", view->viewport, view->surface);
    }
    if (!made) { dropChild(view, true); }
    return made;
}

static int32_t fixed(double value) { return (int32_t)lround(value * 256.0); }
static int32_t within(int32_t value, int32_t least, int32_t most) { return value < least ? least : value > most ? most : value; }

/* damage_buffer uses the producer's buffer coordinates, even when the
 * viewport crops or scales them. Older wl_surface versions only accept
 * destination coordinates, so keep the full destination update there. */
static bool damageChild(BtrcLinuxFrameView *view, bool resized, int wide, int high) {
    BtrcWaylandWire *wire = view->display->wire;
    const BtrcDmaBufFrame *frame = &view->current;
    if (view->display->compositorVersion < 4) {
        return btrcWaylandSend(wire, view->surface, 2, "iiii", 0, 0, wide, high);
    }
    if (resized || !frame->header.damageCount) {
        return btrcWaylandSend(wire, view->surface, 9, "iiii", 0, 0, view->width, view->height);
    }
    for (uint32_t i = 0; i < frame->header.damageCount; ++i) {
        const BtrcDmaBufRect *r = &frame->damage[i];
        if (!btrcWaylandSend(wire, view->surface, 9, "iiii", (int)r->x, (int)r->y, (int)r->width, (int)r->height)) { return false; }
    }
    return true;
}

/* Put the direct frame where the scene placed the view: fitted to the view's
 * rectangle with its proportions kept, cut to what the view's ancestors show.
 * Called after each presented frame and on every turn of the event loop, so
 * the child follows the scene. */
static void place(BtrcLinuxFrameView *view) {
    BtrcWaylandDisplay *display = btrcWaylandPlatformDisplay();
    if (view->surface && view->display != display) { dropChild(view, false); }
    if (!view->direct) { return; }
    if (!display) { return; }
    BtrcShimWindow *host = NULL;
    const BtrcWaylandPlacement *where = NULL;
    for (BtrcShimWindow *window = btrcWaylandPlatformWindows(); window && !where; window = window->next) {
        for (size_t i = 0; i < window->visible.count; i++) {
            if (window->visible.items[i].control == view->picture) { host = window; where = &window->visible.items[i]; break; }
        }
    }
    BtrcWaylandWindow *parent = host ? host->native : NULL;
    if (view->surface && (!parent || parent->id != view->hostId || parent->surface != view->hostSurface)) {
        /* The window went away or the view moved: the old child is dead. */
        bool alive = false;
        for (BtrcWaylandWindow *window = display->windows; window; window = window->next) {
            if (window->id == view->hostId && window->surface == view->hostSurface) { alive = true; }
        }
        if (alive) { hide(view); }
        dropChild(view, true);
    }
    if (!parent || !parent->surface || !btrcWaylandWindowMapped(parent)) { return; }
    BtrcWaylandRect frame = where->frame, clip = where->clip;
    double fit = fmin(frame.width / view->width, frame.height / view->height);
    double fitWide = view->width * fit, fitHigh = view->height * fit;
    double fitX = frame.x + (frame.width - fitWide) / 2, fitY = frame.y + (frame.height - fitHigh) / 2;
    double left = fmax(fitX, clip.x), top = fmax(fitY, clip.y);
    double right = fmin(fitX + fitWide, clip.x + clip.width), bottom = fmin(fitY + fitHigh, clip.y + clip.height);
    if (!(fit > 0) || right - left < 1 || bottom - top < 1) { if (view->surface) { hide(view); } return; }
    int x = (int)lround(left), y = (int)lround(top) + parent->barHeight;
    int wide = (int)lround(right - left), high = (int)lround(bottom - top);
    /* The source rectangle in 24.8 fixed point, kept inside the buffer: a
     * compositor ends the connection over one that is not. */
    int32_t limitWide = (int32_t)view->width * 256, limitHigh = (int32_t)view->height * 256;
    int32_t sourceX = within(fixed((left - fitX) / fit), 0, limitWide - 256);
    int32_t sourceY = within(fixed((top - fitY) / fit), 0, limitHigh - 256);
    int32_t sourceWide = within(fixed((right - left) / fit), 256, limitWide - sourceX);
    int32_t sourceHigh = within(fixed((bottom - top) / fit), 256, limitHigh - sourceY);
    bool moved = !view->placed || x != view->x || y != view->y;
    bool resized = !view->placed || wide != view->wide || high != view->high || sourceX != view->sourceX ||
                   sourceY != view->sourceY || sourceWide != view->sourceWide || sourceHigh != view->sourceHigh;
    if (!moved && !resized && !view->fresh) { return; }
    if (!offered(display, &view->current.header)) { leaveDirect(view); return; }
    if (!view->surface && !makeChild(view, display, parent)) { return; }
    BtrcWaylandWire *wire = display->wire;
    bool waiting;
    Buffer *buffer = bufferFor(view, &view->current, &waiting);
    if (waiting) { return; }
    if (!buffer) { leaveDirect(view); view->width = view->height = 0; return; }
    bool attach = view->fresh || !view->placed || view->attached != buffer;
    bool sent = !moved || btrcWaylandSend(wire, view->subsurface, 1, "ii", x, y);
    if (sent && resized) {
        sent = btrcWaylandSend(wire, view->viewport, 1, "iiii", sourceX, sourceY, sourceWide, sourceHigh) &&
               btrcWaylandSend(wire, view->viewport, 2, "ii", wide, high);
    }
    if (sent && attach) {
        sent = btrcWaylandSend(wire, view->surface, 1, "uii", buffer->object, 0, 0) && damageChild(view, resized, wide, high);
    }
    if (!sent || !btrcWaylandSend(wire, view->surface, 6, "")) { leaveDirect(view); view->width = view->height = 0; return; }
    if (attach) {
        buffer->busy = true;
        /* The frame committed before in the same planes is the compositor's
         * until this commit replaces it. */
        btrcDmaBufLetGo(buffer->lease);
        buffer->lease = btrcDmaBufHold(&view->current);
        buffer->used = ++view->clock;
        view->attached = buffer;
        view->fresh = false;
    }
    view->placed = true;
    /* A child's position takes effect when its parent next commits. */
    if (moved && !btrcWaylandSend(wire, parent->surface, 6, "")) { leaveDirect(view); view->width = view->height = 0; return; }
    view->x = x; view->y = y; view->wide = wide; view->high = high;
    view->sourceX = sourceX; view->sourceY = sourceY; view->sourceWide = sourceWide; view->sourceHigh = sourceHigh;
}

/* ---- The software path ---- */

static bool synchronize(int fd, uint64_t action) {
    struct dma_buf_sync sync = {.flags = DMA_BUF_SYNC_READ | action};
    int result;
    do { result = ioctl(fd, DMA_BUF_IOCTL_SYNC, &sync); } while (result < 0 && (errno == EINTR || errno == EAGAIN));
    return result == 0;
}

static void releaseMapping(void *owner) {
    ReadMapping *mapping = owner;
    if (!mapping || --mapping->refs > 0) { return; }
    synchronize(mapping->descriptor, DMA_BUF_SYNC_END);
    munmap(mapping->memory, mapping->length);
    close(mapping->descriptor);
    btrcDmaBufLetGo(mapping->lease);
    free(mapping);
}

static void releaseLinear(BtrcLinuxFrameView *view) {
    if (view->linearMapping) {
        releaseMapping(view->linearMapping);
        view->linearMapping = NULL;
    }
}

static unsigned long long bufferIdentityOf(int fd) {
    struct stat info;
    if (fd < 0 || fstat(fd, &info) != 0) { return 0ULL; }
    unsigned long long h = 14695981039346656037ULL;
    h ^= (unsigned long long)info.st_dev;
    h *= 1099511628211ULL;
    h ^= (unsigned long long)info.st_ino;
    h *= 1099511628211ULL;
    return h == 0ULL ? 1ULL : h;
}

/* Linear GPU resources can expose a CPU mapping of a different backing
 * store, even after a successful DMA_BUF_IOCTL_SYNC. Only sample buffers
 * allocated directly in system memory by these kernel exporters. */
static bool readCpuStorage(int fd) {
    char path[64], line[256];
    snprintf(path, sizeof(path), "/proc/self/fdinfo/%d", fd);
    FILE *info = fopen(path, "re");
    if (!info) { return false; }
    bool supported = false;
    while (fgets(line, sizeof(line), info)) {
        if (!strncmp(line, "exp_name:", 9)) {
            supported = !strcmp(line, "exp_name:\tudmabuf\n") || !strcmp(line, "exp_name:\tsystem\n");
            break;
        }
    }
    fclose(info);
    return supported;
}

/* A producer cycles through a few buffers, so the answer for each is kept,
 * by inode, with a descriptor that keeps the kernel from giving the inode to
 * another buffer: a frame reads /proc only for a buffer it has not seen.
 * Like a view's imports, at most BUFFER_LIMIT are held, and they go when
 * the last view does. */
enum { STORAGE_LIMIT = BUFFER_LIMIT };
static struct { dev_t device; ino_t inode; int fd; bool cpu; unsigned long long used; } storage[STORAGE_LIMIT];
static int storageCount;
static unsigned long long storageClock;

static void forgetStorage(void) {
    for (int i = 0; i < storageCount; i++) { close(storage[i].fd); }
    storageCount = 0;
}

static bool hasCpuStorage(int fd) {
    struct stat info;
    if (fstat(fd, &info)) { return false; }
    for (int i = 0; i < storageCount; i++) {
        if (storage[i].device == info.st_dev && storage[i].inode == info.st_ino) {
            storage[i].used = ++storageClock;
            return storage[i].cpu;
        }
    }
    bool cpu = readCpuStorage(fd);
    int kept = fcntl(fd, F_DUPFD_CLOEXEC, 0);
    if (kept < 0) { return cpu; }
    int slot = storageCount;
    if (storageCount == STORAGE_LIMIT) {
        slot = 0;
        for (int i = 1; i < storageCount; i++) { if (storage[i].used < storage[slot].used) { slot = i; } }
        close(storage[slot].fd);
    } else {
        storageCount++;
    }
    storage[slot].device = info.st_dev;
    storage[slot].inode = info.st_ino;
    storage[slot].fd = kept;
    storage[slot].cpu = cpu;
    storage[slot].used = ++storageClock;
    return cpu;
}

static void applyLinearMapping(BtrcLinuxFrameView *view, ReadMapping *mapping, const BtrcDmaBufHeader *header, const BtrcWaylandDamage *damage, unsigned long long bufferId) {
    enum BtrcWaylandPixelLayout layout = header->fourcc == XRGB8888 ? BTRC_WL_DRM_XRGB : BTRC_WL_DRM_ARGB;
    leaveDirect(view);
    mapping->refs++;
    btrcWaylandPictureStorage(view->picture, (unsigned char *)mapping->memory + header->plane[0].offset,
                              header->plane[0].stride, (int)header->width, (int)header->height,
                              layout, mapping, releaseMapping, damage);
    view->width = (int)header->width;
    view->height = (int)header->height;
    view->bufferId = bufferId;
}

static bool cloneFrameForMirror(const BtrcDmaBufFrame *src, BtrcDmaBufFrame *dst) {
    memset(dst, 0, sizeof *dst);
    dst->header = src->header;
    dst->extension = src->extension;
    dst->wait = src->wait;
    memcpy(dst->damage, src->damage, sizeof dst->damage);
    for (int i = 0; i < 4; i++) { dst->fd[i] = -1; }
    for (uint32_t i = 0; i < src->header.planes && i < 4; i++) {
        dst->fd[i] = fcntl(src->fd[i], F_DUPFD_CLOEXEC, 0);
        if (dst->fd[i] < 0) {
            for (uint32_t j = 0; j < i; j++) { close(dst->fd[j]); dst->fd[j] = -1; }
            return false;
        }
    }
    dst->lease = btrcDmaBufHold(src);
    return true;
}

static bool showDirectFrame(BtrcLinuxFrameView *view, BtrcDmaBufFrame *frame, unsigned long long bufferId) {
    BtrcWaylandDisplay *display = btrcWaylandPlatformDisplay();
    if (!display || !display->viewporter || !display->subcompositorName || !offered(display, &frame->header)) { return false; }
    if (!view->direct || view->fresh || !view->attached ||
        view->current.header.width != frame->header.width || view->current.header.height != frame->header.height ||
        view->current.header.fourcc != frame->header.fourcc || view->current.header.modifier != frame->header.modifier) {
        frame->header.damageCount = 0;
    }
    releaseLinear(view);
    releaseCurrent(view);
    view->current = *frame;
    for (int i = 0; i < 4; i++) { frame->fd[i] = -1; }
    frame->lease = NULL;
    view->direct = view->fresh = true;
    view->width = (int)view->current.header.width;
    view->height = (int)view->current.header.height;
    view->bufferId = bufferId;
    /* The scene stops painting the last software frame under the child. */
    btrcWaylandPictureStorage(view->picture, NULL, 0, 0, 0, BTRC_WL_RGBA, NULL, NULL, NULL);
    place(view);
    return view->direct;
}

static bool presentLinear(BtrcLinuxFrameView *view, BtrcDmaBufFrame *packet, unsigned long long bufferId) {
    BtrcDmaBufHeader *header = &packet->header;
    if (header->modifier || header->planes != 1 ||
        (header->fourcc != XRGB8888 && header->fourcc != ARGB8888)) { return false; }
    uint32_t stride = header->plane[0].stride, offset = header->plane[0].offset;
    uint64_t length = (uint64_t)offset + (uint64_t)(header->height - 1) * stride + (uint64_t)header->width * 4;
    if (stride < header->width * 4 || length > SIZE_MAX || !hasCpuStorage(packet->fd[0])) { return false; }
    ReadMapping *mapping = malloc(sizeof(*mapping));
    if (!mapping) { return false; }
    int fd = packet->fd[0];
    void *memory = mmap(NULL, (size_t)length, PROT_READ, MAP_SHARED, fd, 0);
    if (memory == MAP_FAILED || !synchronize(fd, DMA_BUF_SYNC_START)) {
        if (memory != MAP_FAILED) { munmap(memory, (size_t)length); }
        free(mapping);
        return false;
    }
    *mapping = (ReadMapping){memory, (size_t)length, fd, btrcDmaBufHold(packet), 1};
    packet->fd[0] = -1;
    _Static_assert((int)BTRC_DMABUF_MAX_DAMAGE <= (int)BTRC_WAYLAND_DAMAGE_RECTS, "DMA-BUF damage capacity");
    BtrcWaylandDamage damage;
    damage.count = (int)header->damageCount;
    for (int i = 0; i < damage.count; ++i) {
        BtrcDmaBufRect r = packet->damage[i];
        damage.rects[i] = (BtrcWaylandPixelRect){(int)r.x, (int)r.y, (int)(r.x + r.width), (int)(r.y + r.height)};
    }
    releaseLinear(view);
    view->linearMapping = mapping;
    view->linearHeader = *header;
    applyLinearMapping(view, mapping, header, &damage, bufferId);
    for (BtrcLinuxFrameView *mirror = view->mirrors; mirror; mirror = mirror->nextMirror) {
        bool sameSize = mirror->width == (int)header->width && mirror->height == (int)header->height;
        applyLinearMapping(mirror, mapping, header, sameSize ? &damage : NULL, bufferId);
    }
    return true;
}

/* Show one received frame. The frame's descriptors are the caller's to
 * release afterwards; any this keeps are marked taken. */
static bool show(BtrcLinuxFrameView *view, BtrcDmaBufFrame *frame) {
    if (view->skipped) { frame->header.damageCount = 0; }
    unsigned long long bufferId = bufferIdentityOf(frame->fd[0]);
    if (presentLinear(view, frame, bufferId)) {
        return true;
    }
    if (!showDirectFrame(view, frame, bufferId)) { return false; }
    for (BtrcLinuxFrameView *mirror = view->mirrors; mirror; mirror = mirror->nextMirror) {
        BtrcDmaBufFrame cloned;
        if (cloneFrameForMirror(&view->current, &cloned)) {
            if (!showDirectFrame(mirror, &cloned, bufferId)) { btrcDmaBufRelease(&cloned); }
        }
    }
    return true;
}

/* ---- Hearing the producer ---- */

static void queueWake(BtrcLinuxFrameView *view) {
    BtrcWaylandDisplay *display = btrcWaylandPlatformDisplay();
    if (!display || !view->window || !view->announcements) { return; }
    btrcWaylandQueueEvent(display, (BtrcShimEvent){.type = BTRC_SHIM_EVENT_CONTROL_ACTIVATED, .window = view->window, .control = view->id});
}

/* Arm the view's socket for one report, in a set the event loop sleeps on. */
static void arm(BtrcLinuxFrameView *view) {
    BtrcWaylandDisplay *display = btrcWaylandPlatformDisplay();
    if (!display || !view->receiver) { return; }
    BtrcWaylandWire *wire = display->wire;
    if (watch < 0) { watch = epoll_create1(EPOLL_CLOEXEC); }
    if (wire->auxiliary < 0) { wire->auxiliary = epoll_create1(EPOLL_CLOEXEC); }
    if (watch < 0 || wire->auxiliary < 0) { return; }
    /* The wire's other watchers skip an entry that names no owner. */
    struct epoll_event nested = {.events = EPOLLIN, .data.ptr = NULL};
    if (epoll_ctl(wire->auxiliary, EPOLL_CTL_ADD, watch, &nested) && errno != EEXIST) { return; }
    int fd = btrcDmaBufDescriptor(view->receiver);
    struct epoll_event event = {.events = EPOLLIN | EPOLLONESHOT, .data.ptr = view};
    if (epoll_ctl(watch, EPOLL_CTL_MOD, fd, &event) && errno == ENOENT) { epoll_ctl(watch, EPOLL_CTL_ADD, fd, &event); }
}

/* Read ahead for the handler: count each valid datagram once and hold its
 * frame. With the hold full the socket is left alone, so the kernel's queue
 * fills and the producer's send fails until a frame is presented. */
static void collect(BtrcLinuxFrameView *view) {
    if (!view->announcing || !view->receiver) { return; }
    for (int refused = 0; view->heldCount < HELD_LIMIT && refused < 64;) {
        int taken = btrcDmaBufTake(view->receiver, &view->held[view->heldCount]);
        if (taken == 0) { break; }
        if (taken < 0) { refused++; continue; }
        view->heldCount++;
        view->announcements++;
    }
    if (view->heldCount < HELD_LIMIT) { arm(view); }
}

/* Runs on every turn of the event loop, before it sleeps and after it wakes. */
static int pump(void *context) {
    (void)context;
    if (watch >= 0) {
        struct epoll_event events[8];
        int ready = epoll_wait(watch, events, 8, 0);
        for (int i = 0; i < ready; i++) { collect(events[i].data.ptr); queueWake(events[i].data.ptr); }
    }
    for (BtrcLinuxFrameView *view = views; view; view = view->next) {
        if (view->direct || view->surface) { place(view); }
    }
    return -1;
}

/* The scene asks for the pixels of a direct frame while it draws a capture. */
static enum BtrcWaylandCaptureResult capturePicture(void *owner, BtrcWaylandCapturedPicture *picture) {
    BtrcLinuxFrameView *view = owner;
    if (!view->direct) { return BTRC_WL_CAPTURE_NOTHING; }
    if (!view->reader || !view->reader(&view->current, picture)) { return BTRC_WL_CAPTURE_FAILED; }
    picture->stacking = view->stacking;
    return BTRC_WL_CAPTURE_PIXELS;
}

void btrcLinuxFrameSetReader(BtrcLinuxFrameView *view, BtrcLinuxFrameReader reader) { view->reader = reader; }

bool btrcLinuxSupportsSharedFrames(void) { return true; }

BtrcLinuxFrameView *btrcLinuxFrameCreate(unsigned id) {
    BtrcLinuxFrameView *view = calloc(1, sizeof *view);
    if (!view) { return NULL; }
    view->picture = btrcShimPictureCreate(id);
    if (!view->picture) { free(view); return NULL; }
    view->id = id;
    btrcWaylandPictureCaptureSource(view->picture, capturePicture, view);
    view->next = views;
    views = view;
    if (!pumping) { btrcShimExternalRegisterPoller(pump, NULL); pumping = true; }
    return view;
}

BtrcLinuxFrameView *btrcLinuxFrameCreateMirror(BtrcLinuxFrameView *source, unsigned id) {
    if (!source) { return NULL; }
    if (source->mirrorSource) { source = source->mirrorSource; }
    BtrcLinuxFrameView *mirror = btrcLinuxFrameCreate(id);
    if (!mirror) { return NULL; }
    mirror->reader = source->reader;
    mirror->mirrorSource = source;
    mirror->nextMirror = source->mirrors;
    source->mirrors = mirror;
    if (source->linearMapping) {
        applyLinearMapping(mirror, source->linearMapping, &source->linearHeader, NULL, source->bufferId);
    } else if (source->direct) {
        BtrcDmaBufFrame cloned;
        if (cloneFrameForMirror(&source->current, &cloned)) {
            if (!showDirectFrame(mirror, &cloned, source->bufferId)) { btrcDmaBufRelease(&cloned); }
        }
    }
    return mirror;
}

BtrcShimControl *btrcLinuxFramePicture(BtrcLinuxFrameView *view) { return view->picture; }

static void clearViewFrame(BtrcLinuxFrameView *view) {
    releaseLinear(view);
    leaveDirect(view);
    btrcShimPictureSet(view->picture, NULL, 0, 0);
    view->width = view->height = 0;
    view->bufferId = 0ULL;
}

static void unlinkMirror(BtrcLinuxFrameView *mirror) {
    BtrcLinuxFrameView *source = mirror->mirrorSource;
    if (!source) { return; }
    BtrcLinuxFrameView **where = &source->mirrors;
    while (*where && *where != mirror) { where = &(*where)->nextMirror; }
    if (*where) { *where = mirror->nextMirror; }
    mirror->mirrorSource = NULL;
    mirror->nextMirror = NULL;
}

void btrcLinuxFrameDisconnect(BtrcLinuxFrameView *view) {
    if (view->mirrorSource) {
        unlinkMirror(view);
        clearViewFrame(view);
        return;
    }
    if (view->receiver) { btrcDmaBufDisconnect(view->receiver); view->receiver = NULL; }
    while (view->heldCount > 0) { btrcDmaBufRelease(&view->held[--view->heldCount]); }
    view->announcements = 0;
    view->skipped = false;
    clearViewFrame(view);
    for (BtrcLinuxFrameView *mirror = view->mirrors; mirror; mirror = mirror->nextMirror) {
        clearViewFrame(mirror);
    }
}

void btrcLinuxFrameDestroy(BtrcLinuxFrameView *view) {
    if (!view) { return; }
    if (view->mirrorSource) {
        unlinkMirror(view);
        clearViewFrame(view);
    } else {
        btrcLinuxFrameDisconnect(view);
        while (view->mirrors) {
            BtrcLinuxFrameView *mirror = view->mirrors;
            view->mirrors = mirror->nextMirror;
            mirror->mirrorSource = NULL;
            mirror->nextMirror = NULL;
        }
    }
    if (view->surface) { dropChild(view, sameConnection(view)); }
    BtrcLinuxFrameView **where = &views;
    while (*where && *where != view) { where = &(*where)->next; }
    if (*where) { *where = view->next; }
    btrcShimControlDestroy(view->picture);
    free(view);
    if (!views) { forgetStorage(); }
}

const char *btrcLinuxFrameListen(BtrcLinuxFrameView *view, int producerPid) {
    if (view->mirrorSource) { return NULL; }
    btrcLinuxFrameDisconnect(view);
    view->receiver = btrcDmaBufListen(producerPid);
    if (!view->receiver) { return NULL; }
    if (view->announcing) { arm(view); }
    return btrcDmaBufAddress(view->receiver);
}

bool btrcLinuxFramePresent(BtrcLinuxFrameView *view) {
    if (view->mirrorSource || !view->receiver) { return false; }
    BtrcDmaBufFrame frame;
    /* A frame the handler was told about is shown before a newer one. While
     * announcing, every frame passes through the hold so each is counted. */
    collect(view);
    if (view->heldCount > 0) {
        frame = view->held[0];
        view->heldCount--;
        for (int i = 0; i < view->heldCount; i++) { view->held[i] = view->held[i + 1]; }
        collect(view);
    } else if (view->announcing || btrcDmaBufTake(view->receiver, &frame) != 1) {
        return false;
    }
    bool shown = show(view, &frame);
    view->skipped = !shown;
    btrcDmaBufRelease(&frame);
    queueWake(view);
    return shown;
}

void btrcLinuxFrameAnnounce(BtrcLinuxFrameView *view, bool announcing, unsigned window) {
    view->window = announcing ? window : 0;
    if (announcing != view->announcing) {
        view->announcing = announcing;
        if (!announcing) {
            view->announcements = 0;
            if (view->receiver && watch >= 0) { epoll_ctl(watch, EPOLL_CTL_DEL, btrcDmaBufDescriptor(view->receiver), NULL); }
            return;
        }
    }
    collect(view);
    queueWake(view);
}

bool btrcLinuxFrameTakeAnnouncement(BtrcLinuxFrameView *view) {
    collect(view);
    if (!view->announcements) { return false; }
    view->announcements--;
    return true;
}

int btrcLinuxFrameWidth(BtrcLinuxFrameView *view) { return view->width; }
int btrcLinuxFrameHeight(BtrcLinuxFrameView *view) { return view->height; }
unsigned long long btrcLinuxFrameBufferId(BtrcLinuxFrameView *view) { return view->bufferId; }
bool btrcLinuxFrameDirect(BtrcLinuxFrameView *view) { return view->direct && !view->fresh && view->attached != NULL; }
