"""A method of a C object is bound by its name in the header, `<type>_<method>`: the function in the table that the object
leads to. The header says its place, its parameters and its result, so a manifest only says what a header can't."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from test_interop_safety import Interop  # noqa: E402

RULES = (
    "//! Lamps.\n\n@extends(c) @reader(c)\nconvention box;\n\n"
    '@map(pattern = "^Lamp\\\\s*\\\\*$", name = "Lamp", ownership = "unique", release = "lamp_free")\nhandle lamp;\n'
    '@map(pattern = "^Room\\\\s*\\\\*$", name = "Room", ownership = "unique", release = "room_free")\nhandle room;\n'
    '@map(pattern = "^Plug\\\\s*\\\\*\\\\*$", name = "Plug", ownership = "borrowed")\nhandle plug;\n'
    '@map(pattern = "^Window$", name = "Window", ownership = "borrowed")\nhandle window;\n')

LAMP = """#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
typedef struct Lamp Lamp;
typedef struct Room Room;
typedef void *Window;
typedef struct { int32_t x; int32_t y; } Point;
struct Room { int32_t number; };
typedef struct LampMethods {
	int32_t (*find)(Lamp *lamp, uint32_t kind, void **found);
	uint32_t (*brighter)(Lamp *lamp, uint32_t by);
	int32_t (*room)(Lamp *lamp, Room **room);
	int32_t (*path)(Lamp *lamp, const Point *points, uint32_t count);
	int32_t (*owner)(Lamp *lamp, Window window, Window rest);
	const uint16_t *(*text)(Lamp *lamp);
	uint64_t (*length)(Lamp *lamp);
	void (*say)(Lamp *lamp, const char *format, ...);
} LampMethods;
struct Lamp { const LampMethods *methods; uint32_t level; };
static int32_t lamps, rooms;
static inline Room *room_new(int32_t number) {
	Room *made = malloc(sizeof *made); if (made) { made->number = number; rooms += 1; } return made;
}
static inline void room_free(Room *room) { rooms -= 1; free(room); }
static inline int32_t room_number(Room *room) { return room->number; }
static inline void lamp_free(Lamp *lamp) { lamps -= 1; free(lamp); }
static inline int32_t left(void) { return lamps * 10 + rooms; }
static inline Lamp *lamp_new(uint32_t level);
static inline int32_t find(Lamp *lamp, uint32_t kind, void **found) {
	*found = NULL;
	if (kind == 1) *found = lamp_new(lamp->level + 100);
	if (kind == 2) *found = room_new(7);
	return *found ? 0 : -3;
}
static inline uint32_t brighter(Lamp *lamp, uint32_t by) { return lamp->level += by; }
static inline int32_t room(Lamp *lamp, Room **into) { *into = room_new((int32_t)lamp->level); return 0; }
static inline int32_t path(Lamp *lamp, const Point *points, uint32_t count) {
	int32_t sum = 0; (void)lamp;
	for (uint32_t i = 0; i < count; i += 1) sum += points[i].x * points[i].y;
	return sum;
}
static inline int32_t owner(Lamp *lamp, Window window, Window rest) { (void)lamp; return (int32_t)(uintptr_t)window + (rest != NULL); }
static inline const uint16_t *text(Lamp *lamp) { static const uint16_t said[] = { 65, 66, 67 }; (void)lamp; return said; }
static inline uint64_t length(Lamp *lamp) { (void)lamp; return 6; }
static inline Lamp *lamp_new(uint32_t level) {
	static const LampMethods methods = { find, brighter, room, path, owner, text, length, NULL };
	Lamp *made = malloc(sizeof *made); if (made) { *made = (Lamp){ &methods, level }; lamps += 1; } return made;
}
"""

MANIFEST = """symbols = ["lamp_new", "room_number", "left", "findLamp", "findRoom", "Lamp_brighter", "Lamp_room", "Lamp_path",
	"Lamp_owner", "Lamp_text", "Lamp_length"]

[native.bindings.overrides]
lamp_new = { result = "handle:Lamp" }
findLamp = { of = "Lamp_find", status = "negative", parameters = { arg2 = "out_handle:Lamp" } }
findRoom = { of = "Lamp_find", status = "negative", parameters = { arg2 = "out_handle:Room" } }
Lamp_room = { status = "negative", parameters = { arg1 = "out_handle:Room" } }
Lamp_path = { status = "none", parameters = { arg1 = "raw_buffer" } }
Lamp_owner = { status = "none", parameters = { arg1 = "as:u64", arg2 = "null" } }
Lamp_text = { result = "view:ForeignReadView", length = "Lamp_length" }

[[native.bindings.records]]
name = "Point"
c-type = "Point"
by-value = true
fields = [{ name = "x", type = "i32" }, { name = "y", type = "i32" }]
"""


class Methods(Interop):
    def test_what_the_header_says(self):
        self.prints(
            ["105 7 5", "failed with -3", "44 9 6 67", "0"], MANIFEST, LAMP,
            "void run() {\n\tLamp lamp = lamp_new(5);\n\tLamp other = findLamp(lamp, 1);\n\tRoom room = findRoom(lamp, 2);\n"
            '\tConsole.print(f"{Lamp_brighter(other, 0)} {room_number(room)} {room_number(Lamp_room(lamp))}");\n'
            '\ttry {\n\t\tfindRoom(lamp, 3);\n\t} catch (PlatformError error) {\n\t\tConsole.print(f"failed with {error.code}");\n\t}\n'
            "\tMemoryRange<Point> points = MemoryRange.allocate<Point>(2);\n\tpoints[0] = Point(2, 7);\n\tpoints[1] = Point(5, 6);\n"
            "\tForeignReadView text = Lamp_text(lamp);\n"
            '\tConsole.print(f"{Lamp_path(lamp, points, 2)} {Lamp_owner(lamp, 9)} {text.length()} {text.readByteAt(4)}");\n}\n\n'
            "void main() {\n\trun();\n\tConsole.print(left());\n}\n", RULES)

    def test_an_object_that_is_a_pointer_to_its_table(self):
        self.prints(
            ["42"], 'symbols = ["plug_open", "Plug_plus"]\n',
            "#include <stdint.h>\ntypedef struct Plug { int32_t (*plus)(struct Plug **self, int32_t more); } Plug;\n"
            "typedef struct { const Plug *table; int32_t value; } Own;\n"
            "static inline int32_t plus(Plug **self, int32_t more) { return ((Own *)(void *)self)->value + more; }\n"
            "static inline Plug **plug_open(void) {\n\tstatic const Plug table = { plus };\n\tstatic Own own = { &table, 40 };\n"
            "\treturn (Plug **)(void *)&own;\n}\n",
            "void main() {\n\tPlug? plug = plug_open();\n\tif (plug != null) {\n\t\tConsole.print(Plug_plus(plug, 2));\n\t}\n}\n",
            RULES)

    def test_a_table_that_the_manifest_leads_to(self):
        self.prints(
            ["12"], 'symbols = ["node_open", "node_add"]\n[native.bindings.resources.Node]\ntypes = ["struct node"]\n'
            'ownership = "borrowed"\nnullable = true\n'
            'methods = { record = "struct outer", table = "calls.table", functions = "struct {type}_calls", first = "calls.data" }\n',
            "#include <stdint.h>\nstruct node;\nstruct node_calls { int32_t version; int32_t (*add)(void *data, int32_t more); };\n"
            "struct outer { int32_t kind; struct { const void *table; void *data; } calls; };\n"
            "static inline int32_t add(void *data, int32_t more) { return *(int32_t *)data + more; }\n"
            "static inline struct node *node_open(void) {\n\tstatic const struct node_calls calls = { 0, add };\n"
            "\tstatic int32_t value = 9;\n\tstatic struct outer outer = { 1, { &calls, &value } };\n"
            "\treturn (struct node *)(void *)&outer;\n}\n",
            "void main() {\n\tNode? node = node_open();\n\tif (node != null) {\n\t\tConsole.print(node_add(node, 3));\n\t}\n}\n", RULES)

    def test_the_address_of_a_result_is_no_parameter(self):
        """MinGW's and Microsoft's headers for C have a parameter for the structure that a method returns."""
        built = self.package(
            'symbols = ["Shape_middle"]\n[[native.bindings.records]]\nname = "Point"\nc-type = "Point"\nby-value = true\n'
            'fields = [{ name = "x", type = "i32" }, { name = "y", type = "i32" }]\n',
            "#include <stdint.h>\ntypedef struct { int32_t x; int32_t y; } Point;\ntypedef struct Shape Shape;\n"
            "struct Shape { const struct { Point *(*middle)(Shape *This, Point *__ret, int32_t of); } *lpVtbl; };\n",
            "void main() {}\n", RULES.replace("@extends(c)", "@extends(windows)").replace("^Lamp", "^Shape").replace('"Lamp"', '"Shape"'),
            check_only=True)
        self.assertEqual([], built.diagnostics)
        made = next((self.folder / "App" / "build").rglob("App.Raw.btrc")).read_text()
        self.assertIn("public Point Shape_middle(Shape This, i32 of)", made)

    def test_a_method_that_no_btrc_function_can_be(self):
        for symbol, why in (("Lamp_say", "variadic"), ("Lamp_darker", "not found"), ("Dog_bark", "not found")):
            with self.subTest(symbol):
                built = self.package(f'symbols = ["{symbol}"]\n', LAMP, "void main() {}\n", RULES)
                self.assertIn(why, "\n".join(built.diagnostics))


if __name__ == "__main__":
    unittest.main()
