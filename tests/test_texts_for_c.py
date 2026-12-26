"""How a text goes to C: where it is, if C only reads it."""

import subprocess
import sys
import unittest

from btrc import build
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
WIDE = (
    "#include <stdint.h>\n"
    "static inline int64_t units_of(const uint16_t *text) { int64_t n = 0; while (text && text[n]) n++; return text ? n : -1; }\n"
    "static inline int32_t unit_at(const uint16_t *text, int64_t at) { return text[at]; }\n"
    "static inline int64_t together(const uint16_t *text, uint32_t length) { return units_of(text) == length ? length : -1; }\n")
BOUND_WIDE = (
    'symbols = ["units_of", "unit_at", "together"]\n[native.bindings.overrides]\n'
    'units_of = { parameters = { arg0 = "nullable_text" } }\nunit_at = { parameters = { arg0 = "text" } }\n'
    'together = { parameters = { text = "text:length" } }\n')
PROGRAM_WIDE = """import Library.Core.Memory.Runtime;

void main() {
	string long = "ab".repeat(5000);
	string row = "Größe\\n Song \\u{1F3B5}".split("\\n")[1];
	i64 before = Runtime.allocationCount();
	i64 sum = 0;
	for (i32 at = 0; at < 1000; at += 1) {
		sum += units_of(row) + units_of("Größe") + together(row);
	}
	i64 made = Runtime.allocationCount() - before;
	Console.print(f"{sum}, {made} objects");
	Console.print(f"{units_of(long)} {unit_at(long, 9999)} {units_of("")} {units_of(null)} {unit_at(row, 6)} {unit_at(row, 7)}");
	Console.print(f"{units_of("a".repeat(255))} {units_of("a".repeat(256))}");
	try {
		units_of("a\\0b");
	} catch (NULError e) {
		Console.print("a NUL is refused");
	}
}
"""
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
	string row = "one\\ntwo\\nthree".split("\\n")[1];
	Console.print(f"a row of a file {madeFor(row)}, a long one {madeFor((long + "\\n").split("\\n")[0])}");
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

APPLE = (
    '[package]\nname = "App"\nstdlib = ["Library.Core"]\n\n[[native.bindings]]\nmodule = "App.RawTexts"\nos = ["macos"]\n'
    'sdk-header = ["Foundation/Foundation.h"]\nsymbols = ["NSMutableString.stringWithCapacity:", "NSMutableString.setString:",\n'
    '\t"NSString.length", "NSString.characterAtIndex:", "CFStringGetLength", "CFStringCompare"]\n'
    '[native.bindings.resources]\nNSMutableString = { types = ["NSMutableString", "NSString"] }\n'
    '[native.bindings.overrides]\n"NSMutableString.setString:" = { parameters = { aString = "text" } }\n'
    'CFStringGetLength = { parameters = { theString = "text" } }\n'
    'CFStringCompare = { parameters = { theString1 = "text", theString2 = "nullable_text" } }\n')
PROGRAM_APPLE = """import App.RawTexts;
import Library.Core.Memory.Runtime;

void main() {
	NSMutableString? made = NSMutableString_stringWithCapacity(64);
	if (made == null) {
		return;
	}
	string row = "Größe\\n Song \\u{1F3B5}".split("\\n")[1];
	i64 sum = 0;
	i64 before = Runtime.allocationCount();
	for (i32 at = 0; at < 1000; at += 1) {
		NSMutableString_setString(made, row);
		sum += i64(NSString_length(made)) + CFStringGetLength("Größe");
	}
	i64 objects = Runtime.allocationCount() - before;
	Console.print(f"{sum}, {objects} objects, {NSString_characterAtIndex(made, 6)} {NSString_characterAtIndex(made, 7)}");
	string broken = "Größe".slice(0, 3);
	NSMutableString_setString(made, broken);
	Console.print(f"{broken.length} bytes, {NSString_length(made)} units, the last is {NSString_characterAtIndex(made, 2)}");
	Console.print(f"{CFStringGetLength("a\\0b")} {CFStringGetLength("")} {CFStringGetLength("ab".repeat(5000))}");
	Console.print(f"{CFStringCompare("b", "a", 0)} {CFStringCompare("a", "a", 0)}");
}
"""


class TextsForC(Interop):
    def test_a_text_goes_to_c_where_it_is(self):
        """A string has a 0 behind its bytes. A slice that ends before the end, and a text that C writes
        into, is copied to the stack, or to new memory if it's long."""
        self.prints([
            "literal 0, built 0, joined 0, long 0, empty 0", "a row of a file 0, a long one 1000",
            "end of a slice 2, of one in the middle 6, 3 long, none -1",
            "together 10010", "written into 7 3 5, still Song 42 ong", "a NUL is refused"], BOUND, TEXTS, PROGRAM)

    def test_a_short_text_for_windows_becomes_utf_16_on_the_stack(self):
        self.prints(["21000, 0 objects", "10000 98 0 -1 55356 57269", "255 256", "a NUL is refused"], BOUND_WIDE, WIDE, PROGRAM_WIDE)

    @unittest.skipUnless(sys.platform == "darwin", "needs macOS")
    def test_a_text_for_objective_c_is_an_object_of_the_system_and_none_of_btrc(self):
        """What is no UTF-8 shows as U+FFFD, and a NUL stays in the text."""
        package = self.folder / "App"
        package.mkdir()
        (package / "btrc.toml").write_text(APPLE)
        (package / "Program.btrc").write_text(PROGRAM_APPLE)
        made = build.build(package, self.folder / "store")
        self.assertEqual([], made.diagnostics)
        ran = subprocess.run([made.executable], capture_output=True, text=True, timeout=60)
        self.assertEqual((0, ["13000, 0 objects, 55356 57269", "3 bytes, 3 units, the last is 65533", "3 0 10000", "1 0"]),
                         (ran.returncode, ran.stdout.splitlines()), ran.stderr)


if __name__ == "__main__":
    unittest.main()
