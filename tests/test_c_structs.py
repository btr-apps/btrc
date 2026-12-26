"""C structs that a binding makes from the header: values, classes with C's memory, views of what C lends, and the facts
that a manifest adds because no header says them."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from unittest import mock

import manifests
from native_sdks import _script
from test_interop_safety import BOX, ROOT, Interop

from btrc import build

PLAIN = """
#include <stdbool.h>
#include <stdint.h>
typedef enum { RED = 1, BLUE = 2 } Color;
typedef float Length;
typedef struct Pair { double x; Length y; } Pair;
struct mark { uint8_t kind; Pair at; Color color; bool on; Length sides[3]; int64_t type; };
static inline Pair pair_add(Pair a, Pair b) { return (Pair){ a.x + b.x, a.y + b.y }; }
static inline void mark_make(struct mark *out, int kind) {
	*out = (struct mark){ (uint8_t)kind, { 1.5, 2.5f }, BLUE, true, { 1, 2, 3 }, -7 };
}
static inline double mark_sum(const struct mark *m) {
	return m->kind + m->at.x + m->at.y + m->sides[2] + (double)m->type;
}
static inline struct mark mark_moved(struct mark m, double by) { m.at.x += by; return m; }
"""

APPLE = """
[[native.bindings]]
module = "App.RawArtwork"
conventions = "apple"
sdk-header = ["CoreGraphics/CGGeometry.h", "Foundation/NSObject.h", "AppKit/NSImage.h", "MediaPlayer/MPMediaItem.h"]
header = ["room.h"]
symbols = [
	"MPMediaItemArtwork.alloc", "MPMediaItemArtwork.initWithBoundsSize:requestHandler:", "MPMediaItemArtwork.imageWithSize:",
	"NSImage.alloc", "NSImage.initWithSize:", "NSImage.size", "CGRect", "room_in",
]

[native.bindings.resources]
ObjectRef = { types = ["id", "MPMediaItemArtwork", "NSImage"], retain = "CFRetain", release = "CFRelease" }

[native.bindings.overrides]
"MPMediaItemArtwork.initWithBoundsSize:requestHandler:" = { parameters = { requestHandler = "callback_fn:DrawArtwork" } }

[[native.bindings.callbacks]]
name = "DrawArtwork"
thread = "caller"
mode = "objcBlock"
c-result = "id"
result = "nullable_handle:ObjectRef"
params = [{ name = "size", c-type = "CGSize" }]

[[native.bindings.delegates]]
name = "Rooms"
thread = "ui"
super = "NSObject"
protocols = ["RoomGiver"]
handle-pattern = '^room_giver$'
handle-c-type = "room_giver"
methods = [
	{ name = "room", selector = "roomIn:by:", encoding = "{CGRect={CGPoint=dd}{CGSize=dd}}@:{CGRect={CGPoint=dd}{CGSize=dd}}d" },
]
"""

ROOM = """#include <CoreGraphics/CGGeometry.h>
#include <objc/message.h>
#include <objc/runtime.h>
typedef struct room_giver_object *room_giver;
#if defined(__OBJC__)
@protocol RoomGiver
- (CGRect)roomIn:(CGRect)whole by:(CGFloat)by;
@end
#endif
static inline CGRect room_in(room_giver giver, CGRect whole, CGFloat by) {
#if defined(__x86_64__)
	CGRect (*ask)(id, SEL, CGRect, CGFloat) = (CGRect (*)(id, SEL, CGRect, CGFloat))objc_msgSend_stret;
#else
	CGRect (*ask)(id, SEL, CGRect, CGFloat) = (CGRect (*)(id, SEL, CGRect, CGFloat))objc_msgSend;
#endif
	return ask((id)giver, sel_registerName("roomIn:by:"), whole, by);
}
"""

APPLE_PROGRAM = """import App.RawArtwork;

ObjectRef? emptyImage(CGSize size) {
	try {
		ObjectRef? empty = NSImage_alloc();
		return empty == null ? null : NSImage_initWithSize(empty, size);
	} catch (IError error) {
		return null;
	}
}

void showArtwork() {
	DrawArtwork draw = DrawArtwork((size) => emptyImage(CGSize(size.width / 2.0, size.height * 2.0)));
	try {
		ObjectRef? empty = MPMediaItemArtwork_alloc();
		ObjectRef? artwork = empty == null ? null
			: MPMediaItemArtwork_initWithBoundsSize_requestHandler(empty, CGSize(600.0, 400.0), draw);
		ObjectRef? shown = artwork == null ? null : MPMediaItemArtwork_imageWithSize(artwork, CGSize(64.0, 48.0));
		if (shown != null) {
			CGSize size = NSImage_size(shown);
			Console.print(f"{size.width} by {size.height}");
		}
	} finally {
		draw.close();
	}
}

void main() {
	showArtwork();
	Rooms rooms = Rooms((whole, by) => CGRect(CGPoint(whole.origin.x + by, whole.origin.y + by),
		CGSize(whole.size.width - 2.0 * by, whole.size.height - 2.0 * by)));
	try {
		CGRect left = room_in(rooms, CGRect(CGPoint(1.0, 2.0), CGSize(30.0, 40.0)), 0.5);
		Console.print(f"{left.origin.x} {left.origin.y} {left.size.width} {left.size.height}");
	} finally {
		rooms.close();
	}
}
"""

PACKED = """
#include <stdint.h>
#pragma pack(push, 1)
typedef struct Wave { uint32_t rate; uint32_t bytes; uint64_t place; uint16_t more; } Wave;
typedef struct Even { uint32_t a; uint32_t b; } Even;
#pragma pack(push, half, 2)
typedef struct Half { uint8_t a; uint32_t b; uint16_t c; } Half;
#pragma pack(pop, half)
typedef struct WaveMore { Wave wave; uint32_t mask; } WaveMore;
#pragma pack(pop)
typedef struct After { uint8_t a; uint32_t b; } After;
typedef struct __attribute__((packed)) Shut { uint8_t a; uint32_t b; Half c; } Shut;
_Static_assert(sizeof(After) == 8 && sizeof(Shut) == 13, "packed as this test means it");
static inline int wave_rate(const WaveMore *w) { return (int)w->wave.rate; }
static inline int shut_sum(const Shut *s) { return (int)(s->a + s->b + s->c.b); }
static inline int even_sum(Even e) { return (int)(e.a + e.b); }
static inline int after_sum(After a) { return (int)(a.a + a.b); }
"""

LINKED = """
#include <stddef.h>
#include <stdint.h>
#include <string.h>
typedef enum LkStructureType { LK_STRUCTURE_TYPE_OPEN_INFO = 7, LK_STRUCTURE_TYPE_EXTRA = 9 } LkStructureType;
typedef struct LkPoint { float x, y; } LkPoint;
typedef struct LkCode { size_t codeSize; const uint32_t *pWords; } LkCode;
typedef union LkColor { float f[4]; uint32_t u[4]; } LkColor;
typedef struct LkClear { LkColor color; uint32_t tag; } LkClear;
typedef struct LkExtra { LkStructureType kind; const void *pNext; int32_t more; } LkExtra;
typedef struct LkOpenInfo {
	LkStructureType kind;
	const void *pNext;
	uint32_t byteSize;
	const char *pName;
	uint32_t pointCount;
	const LkPoint *pPoints;
	uint32_t nameCount;
	const char *const *ppNames;
	LkCode code;
	LkClear clears[2];
	union { int32_t whole; float part; };
} LkOpenInfo;
static inline int32_t lk_open(const LkOpenInfo *info, const void *pAllocator, float *sum) {
	*sum = 0;
	for (uint32_t i = 0; i < info->pointCount; i++) *sum += info->pPoints[i].x * info->pPoints[i].y;
	const LkExtra *extra = info->pNext;
	return (int32_t)(info->kind * 1000 + (info->byteSize == sizeof *info) * 100
		+ (extra ? extra->kind * 10 + extra->more : 0)
		+ (int32_t)strlen(info->pName) + (int32_t)strlen(info->ppNames[info->nameCount - 1])) + (pAllocator != 0);
}
static inline int32_t lk_total(const LkOpenInfo *infos, uint32_t infoCount) {
	int32_t all = 0;
	for (uint32_t i = 0; i < infoCount; i++)
		all += (int32_t)infos[i].code.codeSize + infos[i].whole + (int32_t)infos[i].clears[1].color.f[2]
			+ (int32_t)(infos[i].code.pWords ? infos[i].code.pWords[1] : 0);
	return all;
}
static inline int32_t lk_many(uint32_t pointCount, const LkPoint *pPoints) {
	float all = 0;
	for (uint32_t i = 0; i < pointCount; i++) all += pPoints[i].x;
	return (int32_t)all;
}
"""
LINKED_MANIFEST = """symbols = ["lk_open", "lk_total", "lk_many", "LkExtra"]
[native.bindings.fields]
kind = "own name"
pNext = "any"
"lk_total.infos" = "count:infoCount"
"p*s" = "count:*Count"
"pp*s" = "count:*Count"
pAllocator = "null"
byteSize = "size"
"LkCode.pWords" = "bytes:codeSize"
[native.bindings.overrides]
lk_open = { parameters = { sum = "out" }, status = "none" }
lk_total = { status = "none" }
lk_many = { status = "none" }
"""

LENT = """
#include <stddef.h>
#include <stdint.h>
#include <string.h>
struct ld_chunk { uint32_t offset, size; };
struct ld_data { uint32_t maxsize; void *data; struct ld_chunk *chunk; };
struct ld_buffer { uint32_t n_datas; struct ld_data *datas; const char *name; };
struct ld_info { int32_t family; const char *name; struct ld_info *next; };
typedef int32_t (*LdRender)(void *context, uint32_t *flags, const struct ld_buffer *buffer, uint32_t frames);
static float samples[2][2] = { { 1, 2 }, { 5, 6 } };
static struct ld_chunk chunks[2] = { { 0, 0 }, { 4, 8 } };
static struct ld_data datas[2] = { { 8, samples[0], &chunks[0] }, { 8, samples[1], NULL } };
static struct ld_buffer buffer = { 2, datas, "first" };
static struct ld_info second = { 6, NULL, NULL }, one = { 4, "one", &second };
static inline struct ld_buffer *ld_take(int32_t wanted) { return wanted ? &buffer : NULL; }
static inline int32_t ld_give(struct ld_buffer *given) { return given == &buffer ? (int32_t)chunks[0].size : -1; }
static inline int32_t ld_run(LdRender render, void *context) {
	uint32_t flags = 3;
	return render(context, &flags, &buffer, 2) + (int32_t)flags;
}
static inline int32_t ld_find(const struct ld_info *hints, const struct ld_info **found) {
	*found = hints && hints->family == 9 ? NULL : &one;
	return 0;
}
"""
LENT_MANIFEST = """symbols = ["ld_take", "ld_give", "ld_find", "ld_info"]
[native.bindings.fields]
"ld_buffer.datas" = "count:n_datas"
"ld_data.data" = "bytes:maxsize"
[native.bindings.overrides]
ld_take = { realtime = true }
ld_give = { status = "none", realtime = true }
ld_find = { status = "none", parameters = { hints = "nullable", found = "out" } }
[[native.bindings.callbacks]]
name = "LdRenderer"
sig-type = "LdRender"
realtime = true
calls = [{ name = "run", symbol = "ld_run", fn = "render", ctx = "context" }]
"""

UNALIGNED = """
#include <stdint.h>
#include <string.h>
typedef struct Odd { int64_t big; struct Odd *next; const char *name; double part; int16_t small; } Odd;
static unsigned char odd_room[64];
static inline Odd *odd_take(void) {
	unsigned char *at = odd_room + ((uintptr_t)odd_room % 2 ? 2 : 1);
	Odd made = { 7, (Odd *)(void *)at, "odd", 0.5, -3 };
	memcpy(at, &made, sizeof made);
	return (Odd *)(void *)at;
}
static inline double odd_sum(const Odd *odd) {
	Odd given;
	memcpy(&given, (const void *)odd, sizeof given);
	return (double)given.big + given.part + given.small;
}
"""

PLACES = """
#include <stdint.h>
typedef struct Node Node;
struct Node { int32_t number; };
static struct Node only = { 5 };
struct base { uint16_t family; char room[14]; };
struct address { int16_t family; uint16_t port; union { uint8_t hidden[4]; uint32_t whole; } where; uint16_t name[3]; };
struct holder { void *owner; void *made; int32_t _used, memory, each, raw; };
static inline Node *node_open(void) { return &only; }
static inline int32_t address_read(const struct base *at) {
	const struct address *a = (const struct address *)at;
	return a->family * 1000 + a->where.hidden[3] * 10 + a->name[1];
}
static inline int32_t hold(struct holder *held) {
	int32_t given = held->owner == &only;
	held->made = &only;
	return given;
}
"""

GIVEN = """
#include <stddef.h>
#include <stdint.h>
typedef struct tFormat { uint16_t tag; uint16_t channels; uint32_t rate; } Format;
typedef struct { Format format; uint32_t mask; } FormatMore;
typedef struct { uint32_t kind; const uint16_t *text; } Property;
struct pod { uint32_t size, type; };
typedef struct { uint32_t all[2]; } __bits_t;
typedef __bits_t bits_t;
static FormatMore more = { { 65534, 2, 48000 }, 3 };
static const uint16_t letters[4] = { 'a', 0xE9, 'c', 0 };
static int32_t ended;
static inline void format_get(Format **out) { *out = &more.format; }
static inline void format_end(void *given) { ended = given == &more; }
static inline int32_t format_ended(void) { return ended; }
static inline void property_get(Property *out) { *out = (Property){ 31, letters }; }
static inline int32_t pods_sum(const struct pod **pods, uint32_t count) {
	int32_t all = 0;
	for (uint32_t i = 0; i < count; i++) all += (int32_t)(pods[i]->size * pods[i]->type);
	return all;
}
static inline void bits_add(bits_t *bits, int32_t at) { bits->all[at / 32] |= 1u << at % 32; }
static inline int32_t bits_first(const bits_t *bits) { return bits ? (int32_t)bits->all[0] : -1; }
"""
GIVEN_MANIFEST = """symbols = [
	"format_get", "format_end", "format_ended", "property_get", "pods_sum", "bits_add", "bits_first",
]
handle-arrays = [{ name = "Pods", handle = "pod", handle-pattern = "^const\\\\s+pod\\\\s*\\\\*\\\\*$" }]
[native.bindings.fields]
"Property.text" = "text"
[native.bindings.overrides]
format_get.parameters = { out = "out_handle:FormatMoreView" }
format_end.parameters = { given = "handle:FormatMoreView" }
format_ended.status = "none"
pods_sum.status = "none"
bits_add.parameters = { bits = "handle:bits_t" }
bits_first = { status = "none", parameters = { bits = "nullable_handle:bits_t" } }
"""


class StructsOfAHeader(Interop):
    def test_a_struct_of_numbers_is_a_value(self):
        self.prints(
            ["4 2.5", "200 1.5 2.5 3 true -7 sum 200", "6.5 1.5 0"],
            'symbols = ["pair_add", "mark_make", "mark_sum", "mark_moved"]\n[native.bindings.overrides]\n'
            'mark_make = { parameters = { out = "out" } }\n', PLAIN,
            'void main() {\n\tPair sum = pair_add(Pair(1.0, 2.0), Pair(3.0, 0.5));\n'
            '\tConsole.print(f"{sum.x} {sum.y}");\n\tmark made = mark_make(200);\n'
            '\tConsole.print(f"{made.kind} {made.at.x} {made.at.y} {made.sides[2]} {made.on} '
            '{made.type} sum {mark_sum(made)}");\n'
            '\tConsole.print(f"{mark_moved(made, 5.0).at.x} {made.at.x} {mark().type}");\n}\n')

    def test_c_gives_a_callback_structs_by_value_and_gets_one(self):
        """A small one, one that is larger than two registers, and one with a tag alone. A closed callback gives zeros."""
        header = (
            "#include <stdint.h>\ntypedef struct spot { double x, y; } spot;\ntypedef struct area { spot from; spot to; int32_t id; } area;\n"
            "struct pair { int32_t a; int32_t b; };\ntypedef spot (*middle_fn)(void *ctx, area of, spot more, struct pair last);\n"
            "typedef area (*grown_fn)(void *ctx, area of, float by);\n"
            "static inline spot middle_of(middle_fn f, void *ctx) { area a = {{1, 2}, {3, 6}, 7}; spot s = {10, 20};\n"
            "\tstruct pair p = {100, 200}; return f(ctx, a, s, p); }\n"
            "static grown_fn kept;\nstatic void *kept_ctx;\n"
            "static inline area grown_again(void) { area a = {{1, 2}, {3, 6}, 7}; return kept(kept_ctx, a, 0.5f); }\n"
            "static inline area grown(grown_fn f, void *ctx) { kept = f; kept_ctx = ctx; return grown_again(); }\n")
        manifest = (
            'symbols = ["grown_again"]\n[[native.bindings.callbacks]]\nname = "Middle"\nsig-type = "middle_fn"\nthread = "caller"\n'
            'calls = [{ name = "middleOf", symbol = "middle_of", fn = "f", ctx = "ctx", fn-c-type = "middle_fn" }]\n'
            '[[native.bindings.callbacks]]\nname = "Grown"\nthread = "caller"\nc-result = "area"\nresult = "area"\n'
            'params = [{ name = "ctx", c-type = "void *", role = "context" }, { name = "of", c-type = "area" }, { name = "by", c-type = "float" }]\n'
            'calls = [{ name = "grownBy", symbol = "grown", fn = "f", ctx = "ctx", fn-c-type = "grown_fn" }]\n')
        self.prints(["12 124, last 200", "0.5 1.5 3.5 6.5 14", "closed: 0 0"], manifest, header, """void main() {
	i32 seen = 0;
	spot found = spot();
	area made = area();
	Middle middle = Middle((of, more, last) => {
		seen = last.b;
		return spot((of.from.x + of.to.x) / 2.0 + more.x, (of.from.y + of.to.y) / 2.0 + more.y + f64(last.a));
	});
	try {
		found = middleOf(middle);
	} finally {
		middle.close();
	}
	Grown grown = Grown((of, by) => {
		f64 more = f64(by);
		return area(spot(of.from.x - more, of.from.y - more), spot(of.to.x + more, of.to.y + more), of.id * 2);
	});
	try {
		made = grownBy(grown);
	} finally {
		grown.close();
	}
	area empty = grown_again();
	Console.print(f"{found.x} {found.y}, last {seen}");
	Console.print(f"{made.from.x} {made.from.y} {made.to.x} {made.to.y} {made.id}");
	Console.print(f"closed: {empty.to.y} {empty.id}");
}
""")

    @unittest.skipUnless(sys.platform == "darwin", "needs macOS")
    def test_objective_c_gives_a_block_and_a_delegate_structs_by_value(self):
        """The player asks for a track's picture of a size, and a method gets and gives a rectangle."""
        named = manifests.manifest("App", folders={"Library.Core": ROOT / "stdlib" / "Core"})
        package = self.folder / "App"
        package.mkdir()
        for name, text in (("btrc.toml", APPLE + named), ("room.h", ROOM), ("Program.btrc", APPLE_PROGRAM)):
            (package / name).write_text(text)
        made = build.build(package, self.folder / "store")
        self.assertEqual([], made.diagnostics)
        ran = subprocess.run([made.executable], capture_output=True, text=True, timeout=60)
        self.assertEqual((0, ["32 by 96", "1.5 2.5 29 39"]), (ran.returncode, ran.stdout.splitlines()), ran.stderr)
        head, _, encoding = APPLE.partition(', encoding = "')
        (package / "btrc.toml").write_text(head + encoding.partition('"')[2] + named)
        self.assertIn("'Rooms.room' has a structure by its value, so it needs an 'encoding'",
                      "\n".join(build.build(package, self.folder / "store", check_only=True).diagnostics))

    def test_an_unnamed_zero_width_field_can_leave_the_layout_unchanged(self):
        self.prints(
            ["7 11"], 'symbols = ["get_pair"]\n[native.bindings.overrides.get_pair.parameters]\narg0 = "out"\n',
            """typedef long Word;
struct Pair { Word a; int : 8 * (sizeof(Word) - sizeof(long)); long b; int : 0; };
static inline void get_pair(struct Pair *p) { p->a = 7; p->b = 11; }
""", 'void main() { Pair pair = get_pair(); Console.print(f"{pair.a} {pair.b}"); }\n')

    def test_a_bit_field_that_changes_the_layout_is_not_an_ordinary_field(self):
        for fields in ("int a; int : 1; int b;", "char a; int : 0; char b;", "int a; int : sizeof(void *); int b;"):
            with self.subTest(fields=fields):
                self.refuses("out override on incompatible",
                             'symbols = ["get_pair"]\n[native.bindings.overrides.get_pair.parameters]\narg0 = "out"\n',
                             f"struct Pair {{ {fields} }};\nvoid get_pair(struct Pair *);\n")

    def test_a_struct_with_pointers_keeps_what_they_go_to(self):
        self.prints(
            ["2 2 true", "7202 14", "too many", "0 0", "empty", "1 1", "outside -1", "outside 2", "24", "10", "14", "4"],
            LINKED_MANIFEST, LINKED,
            "MemoryRange<LkPoint> points(f32 first, f32 second) {\n"
            "\tMemoryRange<LkPoint> made = MemoryRange.allocate<LkPoint>(2);\n\tmade[0] = LkPoint(first, 2.0);\n"
            "\tmade[1] = LkPoint(second, 4.0);\n\treturn made;\n}\n\n"
            "LkOpenInfo keepSecond() {\n"
            "\tLkOpenInfo many = LkOpenInfo(2);\n\tmany[0].whole = 10;\n"
            "\tmany[1].clears[1].color.f = [f32(0.0), 0.0, 2.0, 0.0];\n"
            "\tMemoryRange<u8> words = MemoryRange.allocate<u8>(8);\n\twords[4] = 4;\n"
            "\tconst MemoryRange<u8> given = words;\n\tmany[1].code.pWords = given;\n"
            "\tfor index in [-1, many.length] {\n"
            "\t\ttry { Console.print(many[index].length); }\n"
            '\t\tcatch (IndexError e) { Console.print(f"outside {e.index}"); }\n\t}\n'
            "\tLkOpenInfo kept = many[1];\n"
            '\tConsole.print(f"{lk_total(many)}");\n\tmany.length = 1;\n\tConsole.print(f"{lk_total(many)}");\n'
            "\treturn kept;\n}\n\n"
            'void main() {\n\tLkOpenInfo info = LkOpenInfo();\n\tinfo.pName = "four";\n'
            '\tinfo.ppNames = ["a", "abc"];\n'
            "\tinfo.pPoints = points(1.0, 3.0);\n\tLkExtra extra = LkExtra();\n\textra.more = 5;\n"
            "\tinfo.pNext = extra;\n"
            '\tConsole.print(f"{info.pointCount} {info.nameCount} {info.pName == "four"}");\n'
            '\tvar (code, sum) = lk_open(info);\n\tConsole.print(f"{code} {i32(sum)}");\n'
            "\ttry {\n\t\tinfo.pointCount = 3;\n\t} catch (PlatformError error) {\n"
            '\t\tConsole.print("too many");\n\t}\n'
            "\tLkOpenInfo empty = LkOpenInfo(0);\n"
            "\ttry { Console.print(empty[0].length); }\n"
            '\tcatch (IndexError err) { Console.print(f"{err.index} {err.length}"); }\n'
            "\ttry { empty.length = 1; }\n"
            '\tcatch (PlatformError err) { Console.print("empty"); }\n'
            "\ttry { Console.print(info[1].length); }\n"
            '\tcatch (IndexError err) { Console.print(f"{err.index} {err.length}"); }\n'
            "\tLkOpenInfo kept = keepSecond();\n"
            "\tConsole.print(lk_total(kept));\n"
            '\tConsole.print(f"{lk_many(points(1.5, 2.5))}");\n}\n')

    def test_c_gets_a_copy_of_a_struct_that_is_an_object(self):
        """As the VARIANT of Windows: a kind, and a union with a text in it. What C writes stays in its own copy, and what the object
        owns is still its own after a call, so it ends once."""
        self.prints(
            ["5", "40 2", "0", "half", "14", "close 7", "after"],
            'symbols = ["difference", "kind_of", "text_of", "box_in", "box_open"]\n[native.bindings.fields]\n"Any.text" = "text"\n',
            BOX + "typedef struct tagAny {\n\tuint16_t kind;\n\tuint16_t rest[3];\n"
            "\tunion { int64_t number; double real; const char *text; Box *box; struct { void *a; void *b; } two; };\n} Any;\n"
            "static inline double any_real(Any a) { return a.kind == 1 ? (double)a.number : a.real; }\n"
            "static inline double difference(int32_t scale, Any before, const Any after) {\n"
            "\tdouble made = scale * (any_real(after) - any_real(before));\n\tbefore.number = 99;\n\treturn made + (double)(before.number - 99);\n}\n"
            "static inline uint16_t kind_of(struct tagAny value) { return value.kind; }\n"
            "static inline const char *text_of(Any value) { return value.text; }\n"
            "static inline int32_t box_in(Any value) { return value.box->value; }\n",
            """void twice() {
	Any held = Any();
	held.box = box_open(7);
	Console.print(box_in(held) + box_in(held));
}

void main() {
	Any before = Any();
	before.kind = 1;
	before.number = 40;
	Any after = Any();
	after.kind = 2;
	after.real = 42.5;
	Console.print(difference(2, before, after));
	Console.print(f"{before.number} {kind_of(after)}");
	Console.print(kind_of(Any(0)));
	Any text = Any();
	text.text = "half";
	Console.print(text_of(text) || "none");
	twice();
	Console.print("after");
}
""")

    def test_a_struct_owns_its_utf16_text(self):
        self.prints(
            ["1 72", "0", "true"], 'symbols = ["rich_rec_t"]\n[native.bindings.fields]\n"rich_rec_t.wtitle" = "text"\n',
            "#include <stdint.h>\ntypedef struct {\n    const uint16_t *wtitle;\n} rich_rec_t;\n",
            "void main() {\n\trich_rec_t record = rich_rec_t();\n\tMemoryRange<u16> units = MemoryRange.allocate<u16>(1);\n"
            "\tunits[0] = 72;\n\trecord.wtitle = units;\n\tunits[0] = 0;\n\tMemoryRange<u16>? text = record.wtitle;\n"
            '\tif (text != null) { Console.print(f"{text.length} {text[0]}"); }\n'
            "\trecord.wtitle = MemoryRange.allocate<u16>(0);\n\tMemoryRange<u16>? empty = record.wtitle;\n"
            "\tif (empty != null) { Console.print(empty.length); }\n"
            "\trecord.wtitle = null;\n\tConsole.print(record.wtitle == null);\n}\n")

    def test_a_struct_that_c_lends_is_a_view(self):
        self.prints(
            ["true", "first 2 8 true", "outside -1", "outside 2", "4", "28", "4 one", "6 none", "true"], LENT_MANIFEST, LENT,
            "@realtime @noThrow @send void write(ld_bufferView buffer) {\n\tld_dataView? lent = buffer.datas;\n"
            "\tif (lent == null) {\n\t\treturn;\n\t}\n\tld_dataView data = lent;\n\ti64 count = data.length;\n"
            "\tfor (i64 i = 0; i < count; i += 1) {\n\t\tdata[i].data.writeF32At(4, 9.0);\n"
            "\t\tld_chunkView? chunk = data[i].chunk;\n\t\tif (chunk != null) {\n\t\t\tld_chunkView into = chunk;\n"
            "\t\t\tinto.size = 4;\n\t\t}\n\t}\n}\n\n"
            "@realtime @noThrow @send i32 render(ForeignWriteView flags, ld_bufferView? given, u32 frames) {\n"
            "\tflags.writeU32At(0, 10);\n\tif (given == null) {\n\t\treturn -1;\n\t}\n"
            "\tld_dataView? lent = given.datas;\n\tif (lent == null) {\n\t\treturn -1;\n\t}\n"
            "\tld_dataView data = lent;\n\tf32 sum = 0.0;\n\tfor (i64 i = 0; i < data.length; i += 1) {\n"
            "\t\tsum += data[i].data.readF32At(i64(frames - 1) * 4);\n\t}\n\treturn i32(sum);\n}\n\n"
            'void main() {\n\tConsole.print(f"{ld_take(0) == null}");\n\tld_bufferView? buffer = ld_take(1);\n'
            "\tif (buffer != null) {\n\t\tld_dataView? data = buffer.datas;\n\t\tif (data != null) {\n"
            '\t\t\tConsole.print(f"{buffer.name || "none"} {buffer.n_datas} {data[1].data.length()} '
            '{data[1].chunk == null}");\n\t\t\tfor index in [-1, data.length] {\n'
            "\t\t\t\ttry { Console.print(data[index].maxsize); }\n"
            '\t\t\t\tcatch (PlatformError e) { Console.print(f"outside {index}"); }\n\t\t\t}\n\t\t}\n\t\twrite(buffer);\n\t\tConsole.print(f"{ld_give(buffer)}");\n\t}\n'
            "\tLdRenderer renderer = LdRenderer(render);\n\ttry {\n"
            '\t\tConsole.print(f"{run(renderer)}");\n\t} finally {\n\t\trenderer.close();\n\t}\n'
            "\tvar (_, found) = ld_find(null);\n\tld_infoView? each = found;\n"
            '\t@proven("the list has an end") while (each != null) {\n'
            '\t\tConsole.print(f"{each.family} {each.name || "none"}");\n\t\teach = each.next;\n\t}\n'
            "\tld_info hints = ld_info();\n\thints.family = 9;\n\tvar (_, none) = ld_find(hints.view);\n"
            '\tConsole.print(f"{none == null}");\n}\n')

        self.refuses(
            "'family' has no setter", LENT_MANIFEST, LENT,
            "void change(ld_infoView info) { info.family = 9; }\nvoid main() {}\n")

    def test_a_struct_of_windows_in_capital_letters_is_no_interface(self):
        """INPUT_RECORD, INPUT and ICONINFO begin as the interfaces of COM do, whose names have small letters too."""
        made = self.package(
            'symbols = ["WriteRecords", "FirstRecord", "FirstThing"]\n',
            "#include <stdint.h>\ntypedef int BOOL;\ntypedef uint32_t DWORD;\n"
            "typedef struct _INPUT_RECORD { uint16_t EventType; DWORD Code; } INPUT_RECORD;\ntypedef struct IThing IThing;\n"
            "BOOL WriteRecords(const INPUT_RECORD *records, DWORD count);\nINPUT_RECORD *FirstRecord(void);\nIThing *FirstThing(void);\n",
            "void main() {\n\tINPUT_RECORDView? first = FirstRecord();\n\tif (first != null) {\n\t\tWriteRecords(first, 1);\n\t}\n"
            "\tIThing? thing = FirstThing();\n}\n",
            "//! Box rules.\n\n@extends(windows) @reader(c)\nconvention box;\n", "windows", check_only=True)
        self.assertEqual([], made.diagnostics)

    def test_a_handle_has_no_view(self):
        """The header gives a `NodeRef`, which the module has as a handle, so it doesn't look at the struct behind it."""
        self.refuses(
            "unknown type 'NodeView'", 'symbols = ["node_open"]\n[native.bindings.resources]\n'
            'NodeHandle = { types = ["NodeRef"], ownership = "borrowed" }\n',
            "typedef struct Node { int number; } *NodeRef;\nstatic struct Node only = { 5 };\n"
            "static inline NodeRef node_open(void) { return &only; }\n",
            "void main() {\n\tNodeHandle? node = node_open();\n\tNodeView view = node;\n}\n")

    def test_a_struct_can_be_at_any_address(self):
        """C can lend a struct where its own code couldn't read one: Wine's `getaddrinfo` does. The program ends at the
        first address that isn't aligned for what C reads there."""
        strict = _script(self.folder / "strict", ["cc", "-fsanitize=alignment", "-fno-sanitize-recover=alignment"])
        with mock.patch.dict(os.environ, {"BTRC_CC": strict}):
            self.prints(
                ["7 0.5 -3 odd 7", "4.5", "1000.25"], 'symbols = ["odd_take", "odd_sum"]\n', UNALIGNED,
                "void main() {\n\tOddView? taken = odd_take();\n\tif (taken == null) {\n\t\treturn;\n\t}\n"
                "\tOddView odd = taken;\n\tOddView next = odd.next || odd;\n"
                '\tConsole.print(f"{odd.big} {odd.part} {odd.small} {odd.name || "none"} {next.big}");\n'
                "\tConsole.print(odd_sum(odd));\n\todd.big = 1000;\n\todd.part = 0.75;\n\todd.small = -1;\n"
                "\tConsole.print(odd_sum(odd) + 0.5);\n}\n")

    def test_what_a_manifest_adds_to_a_field(self):
        """`memory` gives a field in place, `handle` the object that a `void *` goes to, and a function that takes one
        struct can take another that begins the same way."""
        self.prints(
            ["7042", "4 3 16", "1 true true 15"],
            'symbols = ["node_open", "address_read", "hold"]\n[native.bindings.resources]\n'
            'NodeHandle = { types = ["Node *"], ownership = "borrowed" }\n[native.bindings.fields]\n'
            '"address.where" = "memory"\n"address.name" = "memory"\n"holder.*" = "handle:NodeHandle"\n'
            '[native.bindings.overrides]\naddress_read = { status = "none", parameters = { at = "handle:address" } }\n'
            'hold = { status = "none" }\n', PLACES,
            "void main() {\n\taddress at = address();\n\tat.family = 7;\n\tat.where[3] = 4;\n\tat.name[1] = 2;\n"
            '\tConsole.print(f"{address_read(at)}");\n'
            '\tConsole.print(f"{at.where.length} {at.name.length} {address.byteSize()}");\n'
            "\tholder held = holder();\n\theld.owner = node_open();\n\tbool before = held.made == null;\n"
            "\theld.used = 1;\n\theld.memory = 2;\n\theld.each = 4;\n\theld.raw = 8;\n"
            "\ti32 given = hold(held);\n\ti32 sum = held.used + held.memory + held.each + held.raw;\n"
            '\tConsole.print(f"{given} {before} {held.made != null} {sum}");\n}\n')

    def test_a_manifest_names_the_struct_that_c_means(self):
        """A `Format **` that gives a longer struct, an array of pointers to structs, a struct that can be missing, and
        a UTF-16 text."""
        self.prints(
            ["65534 2 48000 3", "1", "31 3 233", "26", "5 -1"], GIVEN_MANIFEST, GIVEN,
            "void main() {\n\tFormatMoreView given = format_get();\n"
            '\tConsole.print(f"{given.format.tag} {given.format.channels} {given.format.rate} {given.mask}");\n'
            '\tformat_end(given);\n\tConsole.print(f"{format_ended()}");\n'
            "\tProperty property = Property();\n\tproperty_get(property);\n\tMemoryRange<u16>? text = property.text;\n"
            '\tif (text != null) {\n\t\tConsole.print(f"{property.kind} {text.length} {text[1]}");\n\t}\n'
            "\tPods pods = Pods(2);\n\tpod first = pod();\n\tfirst.size = 2;\n\tfirst.type = 3;\n"
            "\tpod second = pod();\n\tsecond.size = 4;\n\tsecond.type = 5;\n\tpods.set(0, first);\n"
            '\tpods.set(1, second);\n\tConsole.print(f"{pods_sum(pods, 2)}");\n'
            "\tbits_t bits = bits_t();\n\tbits_add(bits, 0);\n\tbits_add(bits, 2);\n"
            '\tConsole.print(f"{bits_first(bits)} {bits_first(null)}");\n}\n')

    def test_a_struct_that_btrc_lays_out_in_another_way_is_refused(self):
        self.refuses(
            "btrc gives Tight another size than C", 'symbols = ["tight_sum"]\n',
            "#include <stdint.h>\ntypedef struct { uint8_t a; _Alignas(16) uint32_t b; } Tight;\n"
            "static inline int tight_sum(Tight t) { return (int)(t.a + t.b); }\n",
            'void main() {\n\tConsole.print(f"{tight_sum(Tight(1, 2))}");\n}\n')

    def test_a_struct_that_c_packs_has_the_memory_of_c(self):
        """`#pragma pack` and the attribute change where the fields are. One that has the same places is a value."""
        self.prints(
            ["18 13 8 22", "13 7 4", "300 2"],
            'symbols = ["wave_rate", "shut_sum", "even_sum", "after_sum"]\n', PACKED,
            "void main() {\n\tWaveMore wave = WaveMore();\n\twave.wave.rate = 13;\n\twave.mask = 7;\n"
            "\tShut shut = Shut();\n\tshut.b = 4;\n"
            '\tConsole.print(f"{Wave.byteSize()} {Shut.byteSize()} {Half.byteSize()} {WaveMore.byteSize()}");\n'
            '\tConsole.print(f"{wave_rate(wave)} {wave.mask} {shut_sum(shut)}");\n'
            '\tConsole.print(f"{even_sum(Even(100, 200))} {after_sum(After(1, 1))}");\n}\n')

    def test_a_fact_that_fits_no_field_is_an_error(self):
        for message, fact in (("no field or parameter is named 'Pair.z'", '"Pair.z" = "memory"'),
                              ("'Pair.x' names 'much', which 'Pair' doesn't have", '"Pair.x" = "count:much"')):
            with self.subTest(fact=fact):
                self.refuses(message, f'symbols = ["pair_add"]\n[native.bindings.fields]\n{fact}\n', PLAIN)
