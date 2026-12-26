"""How a text goes to C: where it is, if C only reads it."""

import unittest

from test_interop_safety import Interop

TEXTS = (
    "#include <stdint.h>\n#include <string.h>\n"
    "static inline int64_t size_of(const char *text) { return text == NULL ? -1 : (int64_t)strlen(text); }\n"
    "static inline int32_t last_of(const char *text) { return text[strlen(text) - 1]; }\n"
    "static inline int64_t all_of(const char *const *texts) { int64_t n = 0; while (*texts) n += size_of(*texts++); return n; }\n"
    "static inline int64_t shout(char *text) { text[0] = '!'; return size_of(text); }\n")
BOUND = (
    'symbols = ["size_of", "last_of", "all_of", "shout"]\n[native.bindings.overrides]\n'
    'size_of = { parameters = { arg0 = "nullable_text" } }\nall_of = { parameters = { arg0 = "str_array" } }\n'
    'shout = { parameters = { arg0 = "text" } }\n')
PROGRAM = """import Library.Core.Memory.Runtime;

/// How many objects a thousand calls with `text` make.
i64 madeFor(string text) {
	i64 sum = 0;
	i64 before = Runtime.allocationCount();
	for (i32 at = 0; at < 1000; at += 1) {
		sum += size_of(text);
	}
	i64 made = Runtime.allocationCount() - before;
	return sum == text.length * 1000 ? made : -1;
}

void main() {
	i64 number = 42;
	string built = f"Song {number}";
	string long = "ab".repeat(5000);
	Console.print(f"literal {madeFor("Songs")}, built {madeFor(built)}, joined {madeFor(built + "!")}, long {madeFor(long)}, empty {madeFor("")}");
	string end = built.slice(5, 7);
	string middle = built.slice(1, 4);
	Console.print(f"end of a slice {last_of(end) - 48}, of one in the middle {last_of(middle) - 97}, {size_of(middle)} long, none {size_of(null)}");
	Console.print(f"together {all_of([built, middle, "", long])}");
	Console.print(f"written into {shout(built)} {shout(middle)} {shout("Songs")}, still {built} {middle}");
	try {
		size_of("a\\0b");
	} catch (NULError e) {
		Console.print("a NUL is refused");
	}
}
"""


class TextsForC(Interop):
    def test_a_text_goes_to_c_where_it_is(self):
        """A string has a 0 behind its bytes. Only a slice that ends before the end, and a text that C writes into, is copied."""
        self.prints([
            "literal 0, built 0, joined 0, long 0, empty 0", "end of a slice 2, of one in the middle 6, 3 long, none -1",
            "together 10010", "written into 7 3 5, still Song 42 ong", "a NUL is refused"], BOUND, TEXTS, PROGRAM)


if __name__ == "__main__":
    unittest.main()
