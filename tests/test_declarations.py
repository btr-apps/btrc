"""`btrc-build bind` writes the C declarations that a binding uses into a file of its package. The file has all that C
needs and nothing else, and it says the same as the header.

From the repository root:
    nix develop -c python3 -B -m unittest discover -s tests
"""

import contextlib
import io
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

from btrc import cli
from btrc.build import build
from manifests import manifest, tables

HEADER = """#ifndef BAND_H
#define BAND_H
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

#define BAND_API extern
#define BAND_NAME_LENGTH 24
#define BAND_VERSION "2.1"
#define BAND_LIMIT (4 * 1024u)
#define band_open band_open_v2

typedef uint32_t BandFlags;
struct band;                          /* a program sees no more of it */
struct tuning;
typedef struct band *Band;
typedef struct Song Song;
typedef struct Album { struct Song *first; const Song *const *songs; } Album;
struct Song { Album *album; char title[BAND_NAME_LENGTH]; Song *next; };

typedef enum BandResult { BAND_OK, BAND_MORE = 5, BAND_BUSY, BAND_LOST = -1, BAND_BROKEN = -2 } BandResult;
typedef enum BandStyle { BAND_SWING, BAND_BEBOP, BAND_COOL } BandStyle;
typedef enum BandMask { BAND_LOW = 1, BAND_ALL = 0xFFFFFFFF } BandMask;
enum { BAND_STRINGS = 6, BAND_FRETS = 24 };

/* A type and a function can have one name, as stat has. */
struct tuning { double strings[BAND_STRINGS]; union { int32_t cents; float ratio; } by; unsigned int open : 1; };
int tuning(const struct tuning *link, size_t index);

typedef void (*BandListener)(Band band, struct setlist *list, BandResult result, void *user);
typedef struct Unused { FILE *file; long double much; } Unused;

BAND_API BandResult band_open_v2(const char *name, BandFlags flags, Band *out);
BAND_API void band_listen(Band band, BandListener listener, void *user);
BAND_API void band_close(Band band);
BAND_API int band_say(Band band, const char *format, ...);
BAND_API Unused *band_unused(void);
#pragma pack(push, 2)
typedef struct Note { char pitch; double length; } Note;
#pragma pack(pop)
typedef struct Chord { char root; double length; } Chord;
BAND_API BandMask band_mask(BandStyle style);
BAND_API int link(int index);
#include "song.h"
static inline int band_twice(int value) { return 2 * value; }
#endif
"""
MANIFEST = """[[native.bindings]]
module = "Band.Raw"
conventions = "c"
header = ["band.h"]
declarations = ["band.toml"]
symbols = ["band_open", "band_close", "band_say", "band_mask", "tuning", "BandStyle", "BAND_VERSION", "BAND_LIMIT",
	"BAND_BUSY", "BAND_ALL", "Album", "Note", "Chord"]

[[native.bindings.callbacks]]
name = "OnBand"
sig-type = "BandListener"
"""

KIT = """#include <stdint.h>
typedef enum KitKind { KIT_KIND_DRUM_INFO = 3, KIT_KIND_CASE_INFO, KIT_KIND_STAND_INFO = 8 } KitKind;
typedef struct KitDrumInfo { KitKind kind; int32_t size; } KitDrumInfo;
typedef struct KitStandInfo { KitKind kind; int32_t height; } KitStandInfo;
struct kit_case { int32_t width; };
extern int32_t kit_play(const KitDrumInfo *drum, const KitStandInfo *stand);
"""
KIT_MANIFEST = """[[native.bindings]]
module = "Band.Kit"
conventions = "c"
header = ["band.h"]
declarations = ["band.toml"]
symbols = ["kit_play", "kit_case"]

[native.bindings.fields]
kind = "own name"

[native.bindings.overrides]
kit_play = { status = "none" }
"""
PAGE = """#include <stddef.h>
#include <stdint.h>
#include <sys/types.h>
#include <time.h>
struct page { off_t start; ssize_t length; int64_t number; uid_t owner; mode_t mode; wchar_t sign; struct timespec changed; };
extern off_t page_seek(off_t offset, size_t size);
extern void page_read(struct page *page);
"""
PAGE_SOURCE = PAGE + """
off_t page_seek(off_t offset, size_t size) { return offset + (off_t)size; }
void page_read(struct page *page) {
	*page = (struct page){ 1, -2, 3, 4, 5, 6, { 7, 8 } };
}
"""
PAGE_MANIFEST = """[[native.bindings]]
module = "Band.Page"
conventions = "posix"
header = ["band.h"]
declarations = ["band.toml"]
symbols = ["page_seek", "page_read"]

[native.bindings.overrides]
page_read = { parameters = { arg0 = "out" } }
"""
PAGE_LIBRARY = """
[[native.libraries]]
modules = ["Band.Page"]
sources = ["page.c"]
"""
PAGE_PROGRAM = """import Band.Page;

void main() {
	page read = page_read();
	Console.print(f"{read.start} {read.length} {read.number} {read.owner} {read.mode} {read.changed.tv_sec} {read.changed.tv_nsec} {page_seek(9, 1)}");
}
"""


class Declarations(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="btrc-test-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.package = self.root / "Band"
        self.package.mkdir()
        (self.package / "btrc.toml").write_text(manifest("Band", "Library.Core", native=True))
        (self.package / "band.h").write_text(HEADER)
        # As GObject's macros do, a second header says a type again. The type keeps its place before what uses it.
        (self.package / "song.h").write_text("typedef struct Song Song;\n")
        self.file = self.package / "band.toml"

    def bind(self, text: str = MANIFEST) -> tuple[int, str]:
        tables(self.package, text)
        said = io.StringIO()
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            status = cli.main(["bind", str(self.package), "--store", str(self.root / "store")])
        return status, said.getvalue()

    def rows(self, text: str = MANIFEST) -> dict[str, str]:
        status, said = self.bind(text)
        self.assertEqual(status, 0, said)
        rows = tomllib.loads(self.file.read_text())
        self.assertEqual(said, f"{self.file}: {len(rows)} declarations\n")
        return rows

    def test_the_file_has_what_the_module_uses_and_nothing_else(self):
        rows = self.rows()
        self.assertEqual(rows, {
            "BandFlags": "typedef uint32_t BandFlags;",
            "Note": '_Pragma("pack(push, 2)") typedef struct Note { char pitch; double length; } Note; '
                    '_Pragma("pack(pop)")',
            "Chord": "typedef struct Chord { char root; double length; } Chord;",
            "struct band": "struct band;",
            "Band": "typedef struct band *Band;",
            "Song": "typedef struct Song Song;",
            "Album": "typedef struct Album { struct Song *first; const Song *const *songs; } Album;",
            "struct Song": "struct Song { Album *album; char title[24]; Song *next; };",
            "BandResult": "typedef enum BandResult { BAND_OK = 0, BAND_BUSY = 6, BAND_LOST = -1 } BandResult;",
            "BandStyle": "typedef enum BandStyle { BAND_SWING = 0, BAND_BEBOP = 1, BAND_COOL = 2 } BandStyle;",
            "BandMask": "typedef enum BandMask { BAND_LOW = 1 } BandMask;",
            "BAND_STRINGS": "enum { BAND_STRINGS = 6 };",
            "struct tuning": "struct tuning { double strings[BAND_STRINGS]; union { int32_t cents; float ratio; } by; "
                             "unsigned int open : 1; };",
            "tuning": "int tuning(const struct tuning *link, size_t index);",
            "BandListener": "struct setlist; typedef void (*BandListener)(Band band, struct setlist *list, "
                            "BandResult result, void *user);",
            "band_open_v2": "extern BandResult band_open_v2(const char *name, BandFlags flags, Band *out);",
            "band_close": "extern void band_close(Band band);",
            "band_say": "extern int band_say(Band band, const char *format, ...);",
            "band_mask": "extern BandMask band_mask(BandStyle style);",
            "band_open": "#define band_open band_open_v2",
            "BAND_VERSION": '#define BAND_VERSION "2.1"',
            "BAND_LIMIT": "#define BAND_LIMIT 4096",
            "BAND_ALL": "#define BAND_ALL 4294967295",
        })

    def test_c_takes_the_file_alone_and_lays_everything_out_as_the_header_does(self):
        rows = self.rows()
        facts = ["sizeof(Album)", "offsetof(Album, songs)", "sizeof(struct Song)", "offsetof(struct Song, title)",
                 "offsetof(struct Song, next)", "sizeof(struct tuning)", "offsetof(struct tuning, by)",
                 "sizeof(BandResult)", "(BandResult)-1 < 0", "sizeof(BandStyle)", "(BandStyle)-1 < 0",
                 "sizeof(BandMask)", "(BandMask)-1 < 0", "sizeof(Band)", "sizeof(Note)", "offsetof(Note, length)",
                 "offsetof(Chord, length)", "sizeof(BAND_VERSION)", "BAND_LIMIT",
                 "BAND_BUSY", "BAND_ALL",
                 "_Generic(&band_open, BandResult (*)(const char *, uint32_t, struct band **): 1)",
                 "_Generic(&tuning, int (*)(const struct tuning *, size_t): 1)"]
        answers = []
        for name, top in (("header", '#include "band.h"\n'), ("file", "\n".join(rows.values()) + "\n")):
            source = self.package / f"{name}.c"
            source.write_text("#include <stddef.h>\n#include <stdint.h>\n#include <stdio.h>\n" + top
                              + "int main(void) {\n" + "".join(f'\tprintf("%lld\\n", (long long)({each}));\n'
                                                               for each in facts) + "\treturn 0;\n}\n")
            program = self.root / name
            # The program only asks for types, so the functions don't have to be there.
            subprocess.run([shutil.which("cc"), "-std=c11", "-pedantic-errors", "-Werror" if name == "file" else "-w",
                            "-Wno-tautological-compare", "-o", str(program), str(source)], check=True)
            answers.append(subprocess.run([str(program)], check=True, capture_output=True, text=True).stdout.split())
        self.assertEqual(dict(zip(facts, answers[0])), dict(zip(facts, answers[1])))
        self.assertEqual(len(answers[0]), len(facts))

    def test_the_first_line_says_where_the_file_comes_from_and_no_place_of_this_computer(self):
        self.rows()
        first = self.file.read_text().splitlines()[0]
        self.assertRegex(first, r"^# `btrc-build bind` wrote this file from band\.h \(SHA-256 [0-9a-f]{64}\)\. "
                                r"Don't edit it\.$")
        self.assertNotIn(str(self.root), self.file.read_text())

    def test_an_enum_keeps_the_value_that_says_which_struct_it_is(self):
        # No function and no field has that value, only a struct's name. And a binding can name a struct by its tag.
        (self.package / "band.h").write_text(KIT)
        self.assertEqual(self.rows(KIT_MANIFEST), {
            "KitKind": "typedef enum KitKind { KIT_KIND_DRUM_INFO = 3, KIT_KIND_STAND_INFO = 8 } KitKind;",
            "KitDrumInfo": "typedef struct KitDrumInfo { KitKind kind; int32_t size; } KitDrumInfo;",
            "KitStandInfo": "typedef struct KitStandInfo { KitKind kind; int32_t height; } KitStandInfo;",
            "struct kit_case": "struct kit_case { int32_t width; };",
            "kit_play": "extern int32_t kit_play(const KitDrumInfo *drum, const KitStandInfo *stand);",
        })

    def test_a_type_that_btrc_knows_has_a_declaration_unless_every_c_file_has_it(self):
        """A binding's C file includes stddef.h and stdint.h, and neither has POSIX's types. The reader has only the file,
        and no convention of its own for `wchar_t`."""
        (self.package / "band.h").write_text(PAGE)
        rows = self.rows(PAGE_MANIFEST)
        self.assertLessEqual({"off_t", "ssize_t", "uid_t", "mode_t", "wchar_t", "struct page", "page_seek"}, {*rows})
        self.assertFalse({"size_t", "int64_t"} & {*rows})
        source, file = self.package / "file.c", "".join(f"{row}\n" for row in rows.values())
        same = "".join(f"_Static_assert(sizeof({name}) == {size} && (({name})-1 < 0) == {sign}, \"{name}\");\n" for name, size, sign in (
            ("off_t", "sizeof(((struct page *)0)->start)", 1), ("ssize_t", "sizeof(size_t)", 1), ("uid_t", 4, 0)))
        # The last header is there because another one of the C file can bring the same types.
        source.write_text(f"#include <stddef.h>\n#include <stdint.h>\n{file}{same}#include <sys/types.h>\n")
        subprocess.run([shutil.which("cc"), "-std=c11", "-pedantic-errors", "-Werror", "-c", "-o", str(self.root / "file.o"),
                        str(source)], check=True)

    def test_a_program_needs_no_header(self):
        """Its C file includes headers that define `struct timespec` too."""
        (self.package / "band.h").write_text(PAGE)
        (self.package / "page.c").write_text(PAGE_SOURCE)
        (self.package / "Main.btrc").write_text(PAGE_PROGRAM)
        self.assertIn("struct timespec", self.rows(PAGE_MANIFEST + PAGE_LIBRARY))
        (self.package / "band.h").unlink()
        made = build(self.package, self.root / "store")
        self.assertEqual([], made.diagnostics)
        ran = subprocess.run([made.executable], capture_output=True, text=True, timeout=60)
        self.assertEqual((ran.returncode, ran.stdout), (0, "1 -2 3 4 5 7 8 10\n"), ran.stderr)

    def test_what_no_library_has_is_an_error_and_writes_nothing(self):
        for name in ("band_twice", "band_away"):
            with self.subTest(name):
                status, said = self.bind(MANIFEST.replace('"tuning"', f'"tuning", "{name}"'))
                self.assertEqual((status, said), (
                    1, f"{self.file}: the headers have no '{name}' that a library could have\n"))
                self.assertFalse(self.file.exists())


if __name__ == "__main__":
    unittest.main()
