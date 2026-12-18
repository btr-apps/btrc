/* btrc-native-justification: abi — part of the first-party Wayland toolkit's C function table behind the shim; the logic lives in the BTRC policy modules it includes. */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "../../Shim/ShimBuiltinNames.h"
#include "Keymap.h"
#include "../../Shim/Shim.h"

#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>

#include "KeysymData.h"
#include "KeysymCaseData.h"

/* The registry headers use anonymous C records. Keep their layouts here. */
static size_t xkbLegacyCount(void) { return sizeof(legacyKeysyms) / sizeof(legacyKeysyms[0]); }
static uint32_t xkbLegacySymbol(size_t i) { return legacyKeysyms[i].symbol; }
static uint32_t xkbLegacyScalar(size_t i) { return legacyKeysyms[i].scalar; }
static size_t xkbNameCount(void) { return sizeof(keysymNames) / sizeof(keysymNames[0]); }
static const char *xkbName(size_t i) { return keysymNames[i].name; }
static uint32_t xkbNamedSymbol(size_t i) { return keysymNames[i].symbol; }
static size_t xkbCaseCount(void) { return sizeof(symbolCases) / sizeof(symbolCases[0]); }
static uint32_t xkbCaseScalar(size_t i) { return symbolCases[i].scalar; }
static uint32_t xkbCaseUpper(size_t i) { return symbolCases[i].upper; }
static int xkbCaseKind(size_t i) { return symbolCases[i].kind; }

static uint32_t xkbKeyCode(uint32_t sym) {
    switch(sym) {
    case 0xff1b: return BTRC_SHIM_KEY_ESCAPE;
    case 0xff0d: return BTRC_SHIM_KEY_RETURN;
    case 0xff8d: return BTRC_SHIM_KEY_KP_ENTER;
    case 0xff80: case ' ': return BTRC_SHIM_KEY_SPACE;
    case 0xff51: case 0xff96: return BTRC_SHIM_KEY_LEFT;
    case 0xff53: case 0xff98: return BTRC_SHIM_KEY_RIGHT;
    case 0xff52: case 0xff97: return BTRC_SHIM_KEY_UP;
    case 0xff54: case 0xff99: return BTRC_SHIM_KEY_DOWN;
    case 0xff09: case 0xff89: case 0xfe20: return BTRC_SHIM_KEY_TAB;
    case 0xff08: return BTRC_SHIM_KEY_BACKSPACE;
    case 0xffff: case 0xff9f: return BTRC_SHIM_KEY_DELETE;
    case 0xff50: case 0xff95: return BTRC_SHIM_KEY_HOME;
    case 0xff55: case 0xff9a: return BTRC_SHIM_KEY_PAGE_UP;
    case 0xff56: case 0xff9b: return BTRC_SHIM_KEY_PAGE_DOWN;
    case 0xffc7: return BTRC_SHIM_KEY_F10;
    case 0xff67: return BTRC_SHIM_KEY_MENU;
    case 0xff57: case 0xff9c: return BTRC_SHIM_KEY_END;
    case 0xffe1: return BTRC_SHIM_KEY_LSHIFT;
    case 0xffe2: return BTRC_SHIM_KEY_RSHIFT;
    case 0xffe9: return BTRC_SHIM_KEY_LALT;
    case 0xffea: return BTRC_SHIM_KEY_RALT;
    case 'a': case 'A': return BTRC_SHIM_KEY_A;
    case 'c': case 'C': return BTRC_SHIM_KEY_C;
    case 'v': case 'V': return BTRC_SHIM_KEY_V;
    default: return 0;
    }
}

static uint32_t xkbScanCode(uint32_t symbol) {
    return symbol < 128 ? symbol : symbol == 0xff51 ? BTRC_SHIM_SCANCODE_LEFT :
        symbol == 0xff57 ? BTRC_SHIM_SCANCODE_END : symbol == 0xff08 ? BTRC_SHIM_SCANCODE_BACKSPACE : 0;
}

#include "KeymapPolicy.generated.h"

BtrcWaylandKeymap *btrcWaylandKeymapRead(int fd, size_t size) {
    struct stat st;
    if (!size || size > 16u*1024u*1024u || fstat(fd,&st) || st.st_size < 0 || (uint64_t)st.st_size < size) { return NULL; }
    char *data = mmap(NULL,size,PROT_READ,MAP_PRIVATE,fd,0);
    if (data == MAP_FAILED) { return NULL; }
    BtrcWaylandKeymap *map = xkbRead(data, size);
    munmap(data, size);
    return map;
}

void btrcWaylandKeymapFree(BtrcWaylandKeymap *map) { xkbFree(map); }

BtrcWaylandKey btrcWaylandKey(BtrcWaylandKeymap *map, uint32_t evdev, uint32_t mods, uint32_t group) {
    BtrcWaylandKey result = {0};
    xkbLookup(map, evdev, mods, group, &result.key, &result.scancode, &result.repeats, result.text);
    return result;
}
