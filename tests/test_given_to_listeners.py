"""What a listener of the program gets from C and has to close."""

import unittest

from test_interop_safety import Interop

DOORS = (
    "#include <stdint.h>\n"
    "typedef struct door { int32_t owners; int32_t open; } door;\ntypedef void (*opened_fn)(void *ctx, door *opened);\n"
    "static door doors[4];\n"
    "static inline void door_ref(door *of) { of->owners++; }\nstatic inline void door_unref(door *of) { of->owners--; }\n"
    "static inline void door_open(int32_t which, opened_fn opened, void *ctx) {\n"
    "\tdoor *of = which < 0 ? 0 : &doors[which];\n\tif (of) { of->owners++; of->open = 1; }\n\topened(ctx, of);\n"
    "\tif (of) of->owners--;\n}\n"
    "static inline void door_shut(door *of) { of->open = 0; }\n"
    "static inline int32_t door_number(door *of) { return (int32_t)(of - doors); }\n"
    "static inline int32_t doors_open(void) { return doors[0].open + doors[1].open + doors[2].open + doors[3].open; }\n"
    "static inline int32_t doors_owned(void) { return doors[0].owners + doors[1].owners + doors[2].owners + doors[3].owners; }\n")
BOUND = (
    'symbols = ["door_number", "door_shut", "doors_open", "doors_owned"]\n'
    '[native.bindings.resources]\nDoor = { types = ["door *"], retain = "door_ref", release = "door_unref", closes = true }\n'
    '[[native.bindings.callbacks]]\nname = "Opened"\nthread = "caller"\n'
    'params = [{ name = "ctx", c-type = "void *", role = "context" }, '
    '{ name = "opened", c-type = "door *", role = "handle", handle = "Door" }]\n'
    'calls = [{ name = "openDoor", symbol = "door_open", fn = "opened", ctx = "ctx", fn-c-type = "opened_fn" }]\n')
CLOSED = """void main() {
	i32 number = 0;
	i32 open = 0;
	i32 owned = 0;
	Opened opened = Opened((door) => {
		open = doors_open();
		owned = doors_owned();
		try {
			number = door != null ? door_number(door) : -1;
			if (door != null) {
				door_shut(door);
			}
		} catch (IError isClosed) {}
	});
	try {
		openDoor(opened, 2);
		Console.print(f"door {number}, {open} open, {owned} owners");
		Console.print(f"{doors_open()} open, {doors_owned()} owners");
		openDoor(opened, -1);
		Console.print(f"door {number}");
	} finally {
		opened.close();
	}
}
"""
KEPT = """class Hall {
	private Door? front = null;
	Hall() {}
	~Hall() {
		Door? front = self.front;
		if (front != null) {
			try {
				door_shut(front);
			} catch (IError isClosed) {}
		}
	}
	void enter() {
		Opened opened = Opened((door) => {
			self.front = door;
		});
		try {
			openDoor(opened, 1);
		} finally {
			opened.close();
		}
		Door? front = self.front;
		Console.print(f"door {front != null ? door_number(front) : -1}, {doors_open()} open, {doors_owned()} owners");
	}
}

void visit() {
	Hall hall = Hall();
	hall.enter();
	hall.enter();
}

void main() {
	visit();
	Console.print(f"{doors_open()} open, {doors_owned()} owners");
}
"""
GIVEN = """import Library.Core.Concurrency.AtomicSlot;

void main() {
	AtomicSlot<Door> slot = AtomicSlot<Door>();
	Opened opened = Opened((door) => {
		if (door != null) {
			slot.tryPut(door);
		}
	});
	try {
		openDoor(opened, 3);
	} finally {
		opened.close();
	}
	Door? door = slot.tryTake();
	if (door != null) {
		door_shut(door);
		Console.print(f"door {door_number(door)}, {doors_open()} open, {doors_owned()} owners");
	}
}
"""


class GivenToListeners(Interop):
    def test_a_listener_closes_what_it_gets(self):
        self.prints(["door 2, 1 open, 2 owners", "0 open, 0 owners", "door -1"], BOUND, DOORS, CLOSED)

    def test_a_listener_keeps_what_it_gets(self):
        """Its class closes it at the end, after C has let go of it."""
        self.prints(["door 1, 1 open, 1 owners", "door 1, 1 open, 1 owners", "0 open, 0 owners"], BOUND, DOORS, KEPT)

    def test_a_listener_hands_what_it_gets_to_another_thread(self):
        """With `closes = false` its class has no `close`, which two threads could call at once, and with `send` any thread can use it."""
        self.prints(["door 3, 0 open, 1 owners"], BOUND.replace("closes = true", "send = true, closes = false"), DOORS, GIVEN)


if __name__ == "__main__":
    unittest.main()
