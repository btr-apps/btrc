"""A handle that something else ends is a value: no call allocates an object for one."""

import subprocess
import unittest

import real_headers
from test_interop_safety import Interop
from btrc import build

PANES = (
    "#include <stddef.h>\n#include <stdint.h>\n"
    "typedef struct pane { struct pane *parent; long width; } pane;\ntypedef struct message { pane *to; int32_t what; } message;\n"
    "typedef int32_t (*seen_fn)(void *ctx, pane *each);\n"
    "static pane root = {NULL, 7};\nstatic pane leaf = {&root, 3};\n"
    "static inline pane *pane_leaf(void) { return &leaf; }\nstatic inline pane *pane_parent(pane *of) { return of->parent; }\n"
    "static inline long pane_width(pane *of) { return of == NULL ? -1 : of->width; }\n"
    "static inline int32_t pane_find(int32_t deep, pane **found) { *found = deep == 0 ? &leaf : &root; return 0; }\n"
    "static inline void message_take(message *into) { into->to = &leaf; into->what = 5; }\n"
    "static inline int32_t pane_each(seen_fn seen, void *ctx) { return seen(ctx, &leaf) + seen(ctx, &root); }\n")
BOUND = (
    'symbols = ["pane_leaf", "pane_parent", "pane_width", "pane_find", "message", "message_take"]\n'
    '[native.bindings.resources]\nPane = { types = ["pane *"], ownership = "borrowed" }\n'
    '[native.bindings.overrides]\npane_leaf = { result = "handle:Pane" }\n'
    'pane_width = { parameters = { arg0 = "nullable" } }\n'
    'pane_find = { status = "nonZero", parameters = { arg1 = "out_handle:Pane" } }\n'
    'message_take = { parameters = { arg0 = "handle:message" } }\n'
    '[[native.bindings.callbacks]]\nname = "Seen"\nthread = "caller"\nc-result = "int32_t"\nresult = "i32"\nclosed-value = -7\n'
    'params = [{ name = "ctx", c-type = "void *", role = "context" }, { name = "each", c-type = "pane *", role = "handle", handle = "Pane" }]\n'
    'calls = [{ name = "forPanes", symbol = "pane_each", fn = "seen", ctx = "ctx", fn-c-type = "seen_fn" }]\n')
COUNTED = "import Library.Core.Memory.Runtime;\n\n"


class LentHandles(Interop):
    def test_no_way_that_c_gives_one_allocates(self):
        """As a result, as one that can be missing, in an out parameter, in a field and to a callback."""
        self.prints(["730 0", "7 -1 7 3 3", "true false true", "10 0"], BOUND, PANES, COUNTED + (
            "class Kept {\n\tpublic Pane? last = null;\n\tpublic Kept() {}\n}\n\n"
            "void main() {\n\tPane leaf = pane_leaf();\n\tKept kept = Kept();\n\tmessage read = message();\n\ti64 sum = 0;\n"
            "\tmessage_take(read);\n\ti64 before = Runtime.allocationCount();\n"
            "\tfor (i32 at = 0; at < 10; at += 1) {\n\t\tPane? above = pane_parent(leaf);\n\t\tkept.last = above;\n"
            "\t\tmessage_take(read);\n"
            "\t\tsum += i64(pane_width(above)) + i64(pane_width(pane_find(0))) + i64(pane_width(pane_find(1)));\n"
            "\t\tsum += i64(pane_width(read.to)) * 10 + i64(pane_width(kept.last)) * 3 + i64(read.what);\n\t}\n"
            "\ti64 made = Runtime.allocationCount() - before;\n\tConsole.print(f\"{sum} {made}\");\n"
            "\tPane? root = pane_parent(leaf);\n"
            "\tConsole.print(f\"{pane_width(root)} {pane_width(null)} {pane_width(kept.last)} {pane_width(read.to)} {pane_width(leaf)}\");\n"
            "\tu64 top = root != null ? root.rawAddress() : 0;\n\tPane? above = root != null ? pane_parent(root) : root;\n"
            "\tConsole.print(f\"{pane_find(1).rawAddress() == top} {leaf.rawAddress() == top} {above == null}\");\n"
            "\ti64 now = 0;\n\tSeen seen = Seen((Pane? each) => {\n\t\ti64 start = Runtime.allocationCount();\n"
            "\t\tPane? again = each;\n\t\tnow += Runtime.allocationCount() - start;\n\t\treturn i32(pane_width(again));\n\t});\n"
            "\ttry {\n\t\ti32 widths = forPanes(seen);\n\t\tConsole.print(f\"{widths} {now}\");\n"
            "\t} finally {\n\t\tseen.close();\n\t}\n}\n"))


WINDOWS = (
    '[package]\nname = "App"\nnative = true\nstdlib = ["Library.Core", "Library.Interop.Windows"]\n\n'
    '[[native.bindings]]\nmodule = "App.RawWindows"\nos = ["windows"]\nsdk-header = ["windows.h", "dwrite.h"]\n'
    'symbols = ["CreateWindowExW", "DestroyWindow", "GetAncestor", "PostMessageW", "PeekMessageW", "MSG", "CreateCompatibleDC",\n'
    '\t"DeleteDC", "SelectObject", "CreateSolidBrush", "DeleteObject", "DWriteCreateFactory", "IDWriteFactory_CreateTextFormat",\n'
    '\t"IDWriteFactory_CreateTextLayout", "IDWriteTextLayout_SetMaxWidth", "IDWriteTextLayout_Release"]\n'
    '[native.bindings.resources]\nHWND = { ownership = "borrowed", nullable = false, send = true }\n'
    'Brush = { types = ["HBRUSH"], release = "DeleteObject" }\nDrawn = { types = ["HGDIOBJ"], ownership = "borrowed" }\n'
    'IDWriteTextLayout = { types = ["IDWriteTextLayout *"], ownership = "borrowed" }\n'
    '[native.bindings.overrides]\n'
    'CreateWindowExW = { status = "nullWin", parameters = { arg1 = "wide_text", arg2 = "wide_text", arg8 = "as:u64", '
    'arg9 = "null", arg10 = "null", arg11 = "null" } }\n'
    'PeekMessageW = { status = "none", blocking = "", parameters = { arg0 = "handle:MSG", arg1 = "null" } }\n'
    'GetAncestor = { status = "none", result = "nullable_handle:HWND" }\nDestroyWindow = { status = "none" }\n'
    'SelectObject = { status = "none", result = "nullable_handle:Drawn", parameters = { arg1 = "as:u64" } }\n'
    'CreateCompatibleDC = { parameters = { arg0 = "nullable" } }\n'
    'DWriteCreateFactory = { parameters = { arg2 = "out_handle:IDWriteFactory" } }\n'
    'IDWriteFactory_CreateTextFormat = { parameters = { arg1 = "wide_text", arg2 = "null", arg7 = "wide_text", '
    'arg8 = "out_handle:IDWriteTextFormat" } }\n'
    'IDWriteFactory_CreateTextLayout = { parameters = { arg1 = "buffer:arg2", arg6 = "out_handle:IDWriteTextLayout" } }\n'
    'IDWriteTextLayout_Release = { status = "none" }\n')


SAID = ["a window's messages: 10, objects: 0", "the window above: 10, objects: 0", "drawn with: 10, objects: 10", "texts: 10, objects: 0"]
PROGRAM = """import App.RawWindows;
import Library.Core.Memory.Runtime;
import Library.Interop.Windows.WideString;

const u32 ABOVE = 1;
const u64 ONLY_MESSAGES = U64_MAX - 2;  // the parent of a window that no screen shows
const GUID IID_IDWriteFactory = GUID(0xb859ee5a, 0xd838, 0x4b5b, [0xa2, 0xe8, 0x1a, 0xdc, 0x7d, 0x93, 0xdb, 0x48]);

void main() {
	HWND window = CreateWindowExW(
		0, utf8ToWideNullTerminated("Static"), utf8ToWideNullTerminated(""), 0, 0, 0, 10, 10, ONLY_MESSAGES);
	MSG message = MSG();
	i64 found = 0;
	i64 before = Runtime.allocationCount();
	for (i32 at = 0; at < 10; at += 1) {
		PostMessageW(window, 1024, 0, 0);
		while (PeekMessageW(message, 1024, 1024, 1) != 0) {
			HWND? to = message.hwnd;
			found += to != null && to.rawAddress() == window.rawAddress() ? 1 : 0;
		}
	}
	i64 made = Runtime.allocationCount() - before;
	Console.print(f"a window's messages: {found}, objects: {made}");

	found = 0;
	before = Runtime.allocationCount();
	for (i32 at = 0; at < 10; at += 1) {
		HWND? above = GetAncestor(window, ABOVE);
		found += above != null && above.rawAddress() != window.rawAddress() ? 1 : 0;
	}
	made = Runtime.allocationCount() - before;
	Console.print(f"the window above: {found}, objects: {made}");
	DestroyWindow(window);

	HDC? context = CreateCompatibleDC(null);
	if (context != null) {
		found = 0;
		before = Runtime.allocationCount();
		for (i32 at = 0; at < 10; at += 1) {
			Brush? brush = CreateSolidBrush(255);
			if (brush != null) {
				Drawn? last = SelectObject(context, brush.rawAddress());
				if (last != null) {
					SelectObject(context, last.rawAddress());
					found += 1;
				}
			}
		}
		made = Runtime.allocationCount() - before;
		Console.print(f"drawn with: {found}, objects: {made}");
		DeleteDC(context);
	}

	MemoryRange<u16> units = MemoryRange.allocate<u16>(2);
	units[0] = 72;
	units[1] = 105;
	IDWriteFactory factory = DWriteCreateFactory(0, IID_IDWriteFactory);
	IDWriteTextFormat format = IDWriteFactory_CreateTextFormat(
		factory, utf8ToWideNullTerminated("Tahoma"), 400, 0, 5, 12.0, utf8ToWideNullTerminated(""));
	found = 0;
	before = Runtime.allocationCount();
	for (i32 at = 0; at < 10; at += 1) {
		IDWriteTextLayout layout = IDWriteFactory_CreateTextLayout(factory, units, format, 1000.0, 1000.0);
		IDWriteTextLayout_SetMaxWidth(layout, 20.0);
		found += IDWriteTextLayout_Release(layout) == 0 ? 1 : 0;
	}
	made = Runtime.allocationCount() - before;
	Console.print(f"texts: {found}, objects: {made}");
}
"""


class LentHandlesOfWindows(Interop):
    def test_a_message_a_window_a_text_and_what_was_drawn_with(self):
        with real_headers.system("windows", self) as windows:
            windows.libraries = [*windows.libraries, "-lgdi32", "-ldwrite"]
            package = self.folder / "App"
            package.mkdir()
            (package / "btrc.toml").write_text(WINDOWS)
            (package / "Program.btrc").write_text(PROGRAM)
            made = build.build(package, self.folder / "store", target="windows", processor="x86_64")
            self.assertEqual([], made.diagnostics)
            ran = real_headers.run_windows(self, windows.link(made.outputs, self.folder, "lent"), self.folder, 60)
            if ran is not None:
                self.assertEqual((0, SAID), (ran.returncode, ran.stdout.splitlines()), ran.stderr)


if __name__ == "__main__":
    unittest.main()
